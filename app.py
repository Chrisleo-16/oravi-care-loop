"""Oravi: one patient, one identity, no lost care.

Run:  python seed.py   then   python app.py   then open http://localhost:8000
Standard library only. See README.md.
"""
import datetime as dt
import os

if os.environ.get("VERCEL"):    # serverless: the only writable place is /tmp (set before db.py is imported)
    os.environ.setdefault("ORAVI_DB", "/tmp/oravi.db")
    if not os.environ.get("ORAVI_SECRET"):
        import hashlib
        text = "oravi-demo|" + os.environ.get("VERCEL_PROJECT_ID", "") + "|" + os.environ.get("VERCEL_TEAM_ID", "")
        os.environ["ORAVI_SECRET"] = hashlib.sha256(text.encode()).hexdigest()
import re
import sys
import urllib.parse

import actions
import web
import careloop
import db
import matching
import qr
import terms
from web import (WARD_ROLES, WARD_SESSION_S, Raw, Redirect, age, chip, esc, form, my_loops, page, parse_local, rel, route, serve,
                 table, when, when_rel)

STAFF = ("nurse", "charge", "doctor", "lab", "records")
CLINICAL = ("nurse", "charge", "doctor")
STATUS_CHIP = {"tracking": "blue", "open": "amber", "escalated": "red",
               "completed": "green", "cancelled": "grey", "rescheduled": "grey"}
PIN_TRIES = {}
ID_TRIES_MAX = 5


def pname(p):
    return "%s %s" % (p["given"], p["family"])


def patient_by_token(req, token):
    p = req.con.execute("SELECT * FROM patients WHERE token=?", (token,)).fetchone()
    if not p:
        raise actions.ActionError("That code does not match any patient passport.")
    return p


def plink(p):
    return '<a href="/p/%s">%s</a>' % (esc(p["token"]), esc(pname(p)))


def safe_next(url):
    return url if url and url.startswith("/") and not url.startswith("//") else "/"


# ================================================================ sign in

@route("GET", "/login", public=True)
def login(req):
    nxt = safe_next(req.query.get("next", "/"))
    users = req.con.execute("SELECT * FROM users ORDER BY id").fetchall()
    demo = table(["Demo account", "Role", "Staff ID", "PIN"],
                 [[esc(u["name"]), esc(careloop.ROLE_LABEL[u["role"]] + (" · " + u["ward"] if u["ward"] else "")),
                   "<code>%s</code>" % esc(u["staff_id"] or ""), "<code>%s</code>" % esc(u["pin"])] for u in users])
    body = '<div class="signin-grid">' + form(req, "/login", '<input type="hidden" name="next" value="%s">'
                '<h2>Sign in</h2><p class="muted">Use your staff PIN. Nurses are asked for their staff ID and PIN again '
                'when they scan a wristband or bed code.</p>'
                '<label>Staff PIN <input class="pin-input" name="pin" type="password" inputmode="numeric" '
                'autocomplete="off" autofocus required></label>'
                '<button class="block">Sign in</button>' % esc(nxt), "card narrow")
    body += ('<div class="card"><h2>Demonstration accounts</h2><p class="muted">PIN sign-in is a demo shortcut. '
             'A hospital would connect its own staff sign-in.</p>%s</div></div>' % demo)
    return page(req, "Staff sign-in", body)


@route("POST", "/login", public=True)
def login_post(req):
    u = req.con.execute("SELECT * FROM users WHERE pin=?", (req.f("pin"),)).fetchone()
    if not u:
        db.audit(req.con, req.actor, "login_failed")
        raise actions.ActionError("PIN not recognised.")
    req.session.pop("patient", None)
    if req.session.get("ward_session") and req.session["ward_session"]["uid"] != u["id"]:
        req.end_ward_session("another person signed in")
    if req.session.get("uid") != u["id"]:      # checks made by one person never carry over to the next
        for k in ("scanned", "verified", "confirmed"):
            req.session.pop(k, None)
    req.session["uid"] = u["id"]
    db.audit(req.con, dict(u), "login")
    return Redirect(safe_next(req.f("next", "/")))


@route("GET", "/logout", public=True)
def logout(req):
    if req.user:
        req.end_ward_session("signed out")
    for k in ("uid", "patient", "scanned", "verified", "confirmed", "ward_session"):
        req.session.pop(k, None)
    nxt = req.query.get("next")
    return Redirect(safe_next(nxt) if nxt else "/login")


# ================================================================ ward session
# A bare QR scan never opens a patient. A nurse proves who she is with her staff ID and PIN at the first
# scan in a ward, which starts a fixed window (WARD_SESSION_S) for that ward only. Scans in the same ward
# inside the window skip the prompt. The window is not extended by scanning, and it does not replace the
# two-identifier check that comes before every dose.

def ward_of(p):
    return p["ward"] or "Outpatient follow-up"


def target_ward(con, nxt):
    """Ward a scan target belongs to, worked out on the server (never taken from the form)."""
    path = urllib.parse.urlsplit(nxt).path
    m = re.match(r"^/(?:s|p)/([\w-]+)$", path)
    if m:
        p = con.execute("SELECT * FROM patients WHERE token=?", (m.group(1),)).fetchone()
        return ward_of(p) if p else None
    m = re.match(r"^/bed/([\w-]+)$", path)
    if m:
        b = con.execute("SELECT * FROM beds WHERE code=?", (m.group(1).upper(),)).fetchone()
        return b["ward"] if b else None
    return None


def ward_prompt_url(nxt):
    return "/ward/start?next=" + urllib.parse.quote(nxt, safe="/")


def ward_gate(req, ward, nxt, pid=None):
    """None when this scan may go ahead; otherwise a redirect to the staff ID and PIN prompt."""
    if not req.user or req.user["role"] not in WARD_ROLES:
        return None
    ws = req.ward_session()
    if ws and ws["ward"] == ward:
        left = max(0, int(ws["expires"] - web.CLOCK()))
        db.audit(req.con, req.user, "ward_session_scan", pid, "%s, %d min left" % (ward, (left + 59) // 60))
        return None
    return Redirect(ward_prompt_url(nxt))


@route("GET", "/ward/start", public=True)
def ward_start(req):
    nxt = safe_next(req.query.get("next", "/"))
    ward = target_ward(req.con, nxt)
    if req.user and req.user["role"] in WARD_ROLES and ward:
        ws = req.ward_session()
        if ws and ws["ward"] == ward:
            return Redirect(nxt)
    if ward:
        title = "Start ward session"
        intro = ('<p class="lead">You are opening a patient in <strong>%s</strong>. Enter your staff ID and PIN once. '
                 'Scans in %s will then open without asking again for %d minutes.</p>' % (esc(ward), esc(ward), WARD_SESSION_S // 60))
    else:
        title = "Staff sign-in"
        intro = '<p class="lead">Enter your staff ID and PIN to continue.</p>'
    fields = ('<input type="hidden" name="next" value="%s">' % esc(nxt) + intro +
              '<div class="field"><label for="staff_id">Staff ID</label>'
              '<input id="staff_id" class="pin-input" name="staff_id" autocomplete="off" autocapitalize="characters" '
              'spellcheck="false" placeholder="RN-1001" autofocus required></div>'
              '<div class="field"><label for="pin">PIN</label>'
              '<input id="pin" class="pin-input" name="pin" type="password" inputmode="numeric" autocomplete="off" '
              'placeholder="PIN" required></div>'
              '<button class="block">%s</button>'
              '<p class="muted note">The code you scanned shows nothing until you sign in. The window is fixed: it does not '
              'restart when you scan, and you can end it at any time.</p>' % ("Start ward session" if ward else "Sign in"))
    body = '<div class="prompt-wrap">' + form(req, "/ward/start", fields, "card prompt") + "</div>"
    return page(req, title, body)


@route("POST", "/ward/start", public=True)
def ward_start_post(req):
    nxt = safe_next(req.f("next", "/"))
    ward = target_ward(req.con, nxt)
    back = ward_prompt_url(nxt)
    tries = req.session.get("id_tries", 0)
    if tries >= ID_TRIES_MAX:
        db.audit(req.con, req.actor, "ward_prompt_locked", None, "too many wrong attempts in this browser session")
        req.flash("Too many wrong attempts. Ask the nurse in charge for help.", "err")
        return Redirect(back)
    staff_id = req.f("staff_id").upper()
    u = req.con.execute("SELECT * FROM users WHERE UPPER(staff_id)=? AND pin=?", (staff_id, req.f("pin"))).fetchone()
    if not u or not staff_id:
        req.session["id_tries"] = tries + 1
        db.audit(req.con, req.actor, "ward_prompt_failed", None, "staff ID entered: %s" % staff_id[:20])
        req.flash("Staff ID or PIN not recognised. Check both and try again.", "err")
        return Redirect(back)
    u = dict(u)
    req.session.pop("id_tries", None)
    if req.session.get("uid") != u["id"]:
        for k in ("scanned", "verified", "confirmed"):
            req.session.pop(k, None)
        if req.session.get("ward_session"):
            req.end_ward_session("another person signed in")
    req.session.pop("patient", None)
    req.session["uid"] = u["id"]
    req.user = u
    db.audit(req.con, u, "login", None, "staff ID and PIN")
    if ward and u["role"] in WARD_ROLES:
        req.start_ward_session(ward)
    return Redirect(nxt)


@route("POST", "/ward/end", roles=WARD_ROLES)
def ward_end(req):
    if req.ward_session():
        req.end_ward_session("ended by the nurse")
        req.flash("Ward session ended. The next scan will ask for your staff ID and PIN.", "ok")
    return Redirect("/")


# ================================================================ home

def scan_value(req):
    """Read a scanned or typed code from the form or the query. Accepts several field names so a value is not lost."""
    for src in (req.form, req.query):
        for key in ("scan", "code", "q"):
            val = (src.get(key) or "").strip()
            if val:
                return val
    return ""


def scan_widget(req, action="/scan", input_name="scan", placeholder="ORV-00281",
                camera_label="Scan wristband", typed_label="Hospital ID, bed code or passport link",
                submit_label="Open", cls="card scanbox"):
    """Reusable camera-first scanner. The typed field is a secondary fallback in the same form."""
    inner = (
        '<div class="scanner" data-scanner data-input="%s">'
        '<button type="button" class="scan-start">%s</button>'
        '<div class="scan-panel" hidden>'
        '<div class="scan-stage"><video class="scan-video" playsinline muted autoplay></video>'
        '<div class="scan-frame" aria-hidden="true"></div></div>'
        '<div class="scan-toolbar">'
        '<button type="button" class="scan-torch ghost" hidden>Turn torch on</button>'
        '<button type="button" class="scan-close ghost">Close camera</button></div>'
        '<p class="scan-msg" role="status"></p></div>'
        '<details class="scan-fallback"><summary>Type the code instead</summary>'
        '<label>%s <input class="scan-input" name="%s" autocomplete="off" placeholder="%s"></label>'
        '<button type="submit">%s</button></details></div>'
        % (esc(input_name), esc(camera_label), esc(typed_label), esc(input_name), esc(placeholder), esc(submit_label))
    )
    return form(req, action, inner, cls)


def scan_box(req, label="Hospital ID, bed code or passport link", action="/scan",
             camera_label="Scan wristband"):
    return scan_widget(req, action=action, typed_label=label, camera_label=camera_label)


def alerts_for(req, p, everyone):
    out = ""
    if req.con.execute("SELECT 1 FROM allergies WHERE patient_id=?", (p["id"],)).fetchone():
        out += chip("ALLERGY", "red") + " "
    for m in matching.findings_for(p, everyone):
        if m["kind"] == "LOOKALIKE":
            same = m["other"]["stage"] == "admitted" and m["other"]["ward"] == p["ward"]
            out += chip("SIMILAR NAME" + (" SAME WARD" if same else ""), "red" if same else "amber") + " "
            break
    return out


@route("GET", "/")
def home(req):
    con, u = req.con, req.user
    everyone = con.execute("SELECT * FROM patients").fetchall()
    body = scan_box(req)
    mine = my_loops(con, u)
    if mine:
        body += ('<div class="card warn"><strong>%d care loop(s) need you.</strong> '
                 '<a href="/loops">Open the care loop board</a></div>' % len(mine))

    if u["role"] == "lab":
        rows = []
        for o in con.execute("SELECT o.*, c.lab_term, c.display, c.loinc, p.hospital_id, p.given, p.family, p.token, p.dob "
                             "FROM test_orders o JOIN concepts c ON c.id=o.concept_id JOIN patients p ON p.id=o.patient_id "
                             "WHERE o.status='ordered' ORDER BY o.due_at").fetchall():
            late = db.parse(o["due_at"]) < req.now
            rows.append([
                "<strong>%s</strong><br><span class='muted'>%s · LOINC %s</span>" % (esc(o["lab_term"]), esc(o["display"]), esc(o["loinc"])),
                "%s<br><span class='muted'>%s · born %s</span>" % (plink(o), esc(o["hospital_id"]), esc(o["dob"])),
                "Doctor wrote: <em>%s</em>" % esc(o["requested_term"]),
                (chip("OVERDUE", "red") + " " if late else "") + when_rel(req, o["due_at"]),
                result_form(req, o["id"])])
        body += '<div class="card"><h2>Laboratory worklist</h2>%s</div>' % table(
            ["Test (laboratory name)", "Patient", "As ordered", "Result due", "Enter result"], rows, "No orders waiting.")
        n = con.execute("SELECT COUNT(*) FROM terms WHERE status='pending'").fetchone()[0]
        if n:
            body += ('<div class="card warn"><strong>%d unfamiliar term(s)</strong> are waiting for you to validate. '
                     'Orders using them are on hold. <a href="/terms">Open the language engine</a></div>' % n)
        return page(req, "Laboratory", body, wide=True)

    if u["role"] == "doctor":
        rows = []
        for o in con.execute("SELECT o.*, c.doctor_term, p.hospital_id, p.given, p.family, p.token FROM test_orders o "
                             "JOIN concepts c ON c.id=o.concept_id JOIN patients p ON p.id=o.patient_id "
                             "WHERE o.status='resulted' ORDER BY o.resulted_at").fetchall():
            rows.append([plink(o) + "<br><span class='muted'>%s</span>" % esc(o["hospital_id"]), esc(o["doctor_term"]),
                         chip(o["result_flag"].upper(), "red" if o["result_flag"] == "abnormal" else "green"),
                         when_rel(req, o["resulted_at"]), '<a class="btn" href="/p/%s">Review</a>' % esc(o["token"])])
        body += '<div class="card"><h2>Results waiting for review</h2>%s</div>' % table(
            ["Patient", "Test", "Result", "Available since", ""], rows, "No results waiting.")

    wards = [u["ward"]] if u["role"] == "nurse" and u["ward"] else \
        [r["ward"] for r in con.execute("SELECT DISTINCT ward FROM beds ORDER BY ward")]
    for ward in wards:
        rows = []
        for p in con.execute("SELECT * FROM patients WHERE stage='admitted' AND ward=? ORDER BY bed", (ward,)).fetchall():
            cells = [esc(p["bed"]), plink(p), esc(p["hospital_id"]), alerts_for(req, p, everyone)]
            if u["role"] in CLINICAL:
                due = con.execute("SELECT COUNT(*) n, MIN(due_at) nxt FROM doses WHERE patient_id=? AND status='due'", (p["id"],)).fetchone()
                over = con.execute("SELECT COUNT(*) FROM doses WHERE patient_id=? AND status='due' AND due_at<=?",
                                   (p["id"], db.ts(req.now))).fetchone()[0]
                med = (chip("%d due now" % over, "amber") + " " if over else "") + \
                      ("next " + esc(when(due["nxt"])) if due["nxt"] and not over else "")
                nl = con.execute("SELECT COUNT(*) FROM loops WHERE patient_id=? AND status IN ('open','escalated')", (p["id"],)).fetchone()[0]
                cells += [med or '<span class="muted">none due</span>', chip("%d open" % nl, "amber") if nl else ""]
            rows.append(cells)
        heads = ["Bed", "Patient", "Hospital ID", "Alerts"] + (["Medication", "Care loops"] if u["role"] in CLINICAL else [])
        body += '<div class="card"><h2>%s</h2>%s</div>' % (esc(ward), table(heads, rows, "No patients on this ward."))

    rows = []
    for p in con.execute("SELECT * FROM patients WHERE stage<>'admitted' ORDER BY stage, family").fetchall():
        rows.append([plink(p), esc(p["hospital_id"]), chip(p["stage"], "blue"),
                     esc(when(p["discharged_at"])) if p["discharged_at"] else ""])
    body += '<div class="card"><h2>Not on a ward</h2>%s</div>' % table(["Patient", "Hospital ID", "Care stage", "Discharged"], rows)
    return page(req, "Home", body, wide=True)


@route("GET", "/scan")
@route("POST", "/scan")
def scan(req):
    code = scan_value(req)
    if not code:
        raise actions.ActionError("Enter a hospital ID, bed code or scan a wristband.")
    m = re.search(r"/s/([\w-]+)", code)
    if m:
        return Redirect("/s/" + m.group(1))
    m = re.search(r"(?:/bed/)?(BED-[\w-]+)", code, re.I)
    if m:
        return Redirect("/bed/" + m.group(1).upper())
    m = re.search(r"ORV-?\s*(\d+)", code, re.I)
    if m:
        p = req.con.execute("SELECT * FROM patients WHERE hospital_id=?", ("ORV-%05d" % int(m.group(1)),)).fetchone()
        if p:
            if req.user["role"] in WARD_ROLES:     # same ward-session gate as a QR scan
                return Redirect("/s/%s?m=typed" % p["token"])
            req.mark_scanned(p["id"], "typed")
            db.audit(req.con, req.user, "open_by_typed_id", p["id"])
            return Redirect("/p/" + p["token"])
    if req.con.execute("SELECT 1 FROM medications WHERE code=?", (code.upper(),)).fetchone():
        raise actions.ActionError("That is a medication barcode. Scan the patient's wristband first.")
    raise actions.ActionError("No patient or bed matches \"%s\"." % code[:40])


@route("GET", r"/s/([\w-]+)", public=True)
def scanned(req, token):
    """The link inside the wristband QR code."""
    p = patient_by_token(req, token)
    if req.user:
        typed = req.query.get("m") == "typed"
        gate = ward_gate(req, ward_of(p), "/s/" + token + ("?m=typed" if typed else ""), p["id"])
        if gate:
            return gate
        req.mark_scanned(p["id"], "typed" if typed else "qr")
        db.audit(req.con, req.user, "open_by_typed_id" if typed else "wristband_scan", p["id"])
    return Redirect("/p/" + token)


@route("GET", r"/bed/([\w-]+)", public=True)
def bed(req, code):
    b = req.con.execute("SELECT * FROM beds WHERE code=?", (code.upper(),)).fetchone()
    if not b:
        raise actions.ActionError("Bed code not found.")
    if not req.user:
        return Redirect(ward_prompt_url("/bed/" + b["code"]))
    gate = ward_gate(req, b["ward"], "/bed/" + b["code"])
    if gate:
        return gate
    p = req.con.execute("SELECT * FROM patients WHERE stage='admitted' AND ward=? AND bed=?", (b["ward"], b["label"])).fetchone()
    body = '<div class="card"><h2>%s · Bed %s</h2>' % (esc(b["ward"]), esc(b["label"]))
    if p:
        body += ('<p>The bed list says this bed is occupied by <strong>%s</strong> (%s).</p>'
                 '<p class="stop">A bed code only tells you where to look. Patients change beds. '
                 'Scan the wristband before giving any medication.</p>' % (esc(pname(p)), esc(p["hospital_id"])))
    else:
        body += "<p>The bed list shows this bed as empty.</p>"
    body += "</div>" + scan_box(req, "Now scan the patient's wristband")
    body += '<div class="card"><h2>Bed label</h2>%s<p class="muted">%s</p></div>' % (
        qr.svg("%s/bed/%s" % (req.base_url, b["code"]), scale=4), esc(b["code"]))
    return page(req, "Bed " + b["label"], body)


# ================================================================ the dynamic patient passport

def result_form(req, order_id):
    return form(req, "/order/%d/result" % order_id,
                '<input name="value" placeholder="Result" required> '
                '<select name="flag"><option value="normal">Normal</option><option value="abnormal">Abnormal</option></select> '
                '<button>Save result</button>', "inline")


def orders_for(con, pid):
    return con.execute("SELECT o.*, c.display, c.loinc, c.doctor_term, c.lab_term, c.patient_term FROM test_orders o "
                       "LEFT JOIN concepts c ON c.id=o.concept_id WHERE o.patient_id=? ORDER BY o.ordered_at DESC", (pid,)).fetchall()


def doses_for(con, pid):
    return con.execute("SELECT d.*, m.name, m.strength, m.high_alert, m.code, r.dose rx_dose, r.route, r.every_hours, u.name giver "
                       "FROM doses d JOIN prescriptions r ON r.id=d.prescription_id JOIN medications m ON m.code=r.med_code "
                       "LEFT JOIN users u ON u.id=d.given_by WHERE d.patient_id=? ORDER BY d.due_at", (pid,)).fetchall()


def header_card(req, p, role):
    con = req.con
    allergies = con.execute("SELECT * FROM allergies WHERE patient_id=?", (p["id"],)).fetchall()
    where = "%s · Bed %s" % (p["ward"], p["bed"]) if p["stage"] == "admitted" else \
        ("Discharged " + when(p["discharged_at"]) if p["stage"] == "discharged" else "Not admitted")
    h = '<div class="card passport"><div class="idline"><div>'
    h += '<div class="muted">ORAVI · DIGITAL PATIENT PASSPORT</div><div class="big">%s</div>' % esc(pname(p))
    h += '<div><strong>%s</strong> · born %s (age %s) · %s</div>' % (
        esc(p["hospital_id"]), esc(p["dob"]), age(p["dob"], req.now), esc(p["sex"] or ""))
    h += '<div>%s %s</div>' % (chip(p["stage"].upper(), "green" if p["stage"] == "admitted" else "blue"), esc(where))
    h += '</div><div class="view">View: <strong>%s</strong><br>Care stage: <strong>%s</strong></div></div>' % (
        esc(careloop.ROLE_LABEL.get(role, role)), esc(p["stage"]))
    if role != "records":
        if allergies:
            h += '<div class="stop">ALLERGIES: %s</div>' % esc("; ".join(
                "%s (%s)" % (a["substance"], a["reaction"] or "reaction not recorded") for a in allergies))
        elif role in CLINICAL:
            h += '<div class="muted">No allergies recorded.</div>'
    if role in STAFF:
        for m in actions.lookalikes(con, p):
            o = m["other"]
            h += ('<div class="warnline">SIMILAR NAME: another patient, %s (%s), born %s, %s. '
                  'Confirm two identifiers before you act.</div>' % (
                      esc(pname(o)), esc(o["hospital_id"]), esc(o["dob"]),
                      esc("%s bed %s" % (o["ward"], o["bed"]) if o["stage"] == "admitted" else o["stage"])))
        if con.execute("SELECT 1 FROM identity_pairs WHERE decision IS NULL AND (a_id=? OR b_id=?)", (p["id"], p["id"])).fetchone():
            h += ('<div class="warnline">IDENTITY UNDER REVIEW: this person may have a second record. '
                  'The records office has been asked to check. Nothing has been merged.</div>')
    return h + "</div>"


def loops_card(req, p):
    rows = []
    for l in req.con.execute("SELECT * FROM loops WHERE patient_id=? AND status IN ('open','escalated','tracking') "
                             "ORDER BY CASE status WHEN 'escalated' THEN 0 WHEN 'open' THEN 1 ELSE 2 END, due_at", (p["id"],)).fetchall():
        rows.append([chip(l["status"].upper(), STATUS_CHIP[l["status"]]), esc(l["title"]),
                     esc(careloop.ROLE_LABEL[l["owner_role"]]), when_rel(req, l["due_at"]),
                     '<a href="/loop/%d">Open</a>' % l["id"]])
    return '<div class="card"><h2>Care loops for this patient</h2>%s</div>' % table(
        ["Status", "What is expected", "Owner", "Due", ""], rows, "Nothing outstanding.")


def medication_card(req, p, can_give):
    con = req.con
    method = req.id_method(p["id"])
    out = '<div class="card"><h2>Medication round</h2>'
    if can_give and p["stage"] == "admitted":
        if not req.scan_method(p["id"]):
            out += ('<p class="warnline">To record a dose, scan this patient\'s wristband first '
                    '(Home, then scan). Opening the record from a list or a bed code is not enough.</p>')
        elif not method:
            out += form(req, "/p/%s/verify" % p["token"],
                        '<p><strong>Confirm two identifiers.</strong> Ask the patient to say their full name and date of birth. '
                        'Compare with the wristband and with this screen.</p>'
                        '<label class="check"><input type="checkbox" name="name_ok" value="1"> Name matches: <strong>%s</strong></label>'
                        '<label class="check"><input type="checkbox" name="dob_ok" value="1"> Date of birth matches: <strong>%s</strong></label>'
                        '<button>Identity confirmed</button>' % (esc(pname(p)), esc(p["dob"])), "verify")
        else:
            out += '<p class="okline">Identity confirmed (%s, two identifiers). Valid for 10 minutes.</p>' % (
                "wristband QR" if method == "qr" else "typed hospital ID")
    rows = []
    horizon = db.ts(req.now + dt.timedelta(hours=12))
    for d in doses_for(con, p["id"]):
        if d["status"] == "due" and d["due_at"] > horizon:
            continue
        name = "<strong>%s %s</strong>%s<br><span class='muted'>%s %s · every %d h</span>" % (
            esc(d["name"]), esc(d["strength"]), " " + chip("HIGH ALERT", "red") if d["high_alert"] else "",
            esc(d["rx_dose"]), esc(d["route"]), d["every_hours"])
        if d["status"] == "due":
            late = db.parse(d["due_at"]) <= req.now
            state = chip("DUE", "amber" if late else "blue") + " " + when_rel(req, d["due_at"])
            act = ""
            if can_give and method:
                act = scan_widget(req, "/dose/%d/give" % d["id"],
                                  input_name="code", placeholder="MED-PARA1G",
                                  camera_label="Scan medication barcode",
                                  typed_label="Medication pack barcode",
                                  submit_label="Record administration",
                                  cls="scanbox dose-scan")
                act += form(req, "/dose/%d/hold" % d["id"],
                            '<input name="reason" placeholder="Reason not given" required> <button class="ghost">Hold dose</button>', "inline")
        elif d["status"] == "given":
            state = chip("ADMINISTERED", "green") + " " + esc(when(d["given_at"]))
            act = '<span class="muted">by %s</span>' % esc(d["giver"] or "")
        else:
            state = chip(d["status"].upper(), "grey")
            act = '<span class="muted">%s</span>' % esc(d["note"] or "")
        rows.append([name, state, act])
    out += table(["Medication", "Status", ""], rows, "No medication scheduled.")
    if can_give:
        out += ('<p class="muted">Verify patient identifiers, medication, prescription, dose, route and timing before administration. '
                'Oravi checks the pack barcode against the prescription. It cannot see what is actually given.</p>')
    return out + "</div>"


def results_card(req, p, role):
    rows = []
    for o in orders_for(req.con, p["id"]):
        if role == "lab":
            name = "<strong>%s</strong><br><span class='muted'>%s · LOINC %s</span>" % (
                esc(o["lab_term"] or "?"), esc(o["display"] or "not yet mapped"), esc(o["loinc"] or "-"))
        else:
            name = "<strong>%s</strong><br><span class='muted'>ordered as \"%s\"%s</span>" % (
                esc(o["doctor_term"] or o["requested_term"]), esc(o["requested_term"]),
                " · lab calls it " + esc(o["lab_term"]) if o["lab_term"] else "")
        st = o["status"]
        act = ""
        if st == "needs_mapping":
            state = chip("ON HOLD", "amber") + " term awaiting laboratory validation"
        elif st == "ordered":
            late = db.parse(o["due_at"]) < req.now
            state = (chip("OVERDUE", "red") if late else chip("IN PROGRESS", "blue")) + " due " + when_rel(req, o["due_at"])
            if role == "lab":
                act = result_form(req, o["id"])
        elif st in ("resulted", "reviewed"):
            state = "%s %s" % (esc(o["result_value"]), chip(o["result_flag"].upper(), "red" if o["result_flag"] == "abnormal" else "green"))
            if st == "resulted":
                state += " " + chip("NOT YET REVIEWED", "amber")
                if role == "doctor":
                    act = form(req, "/order/%d/review" % o["id"],
                               '<input name="note" placeholder="What will you do? (required if abnormal)"> '
                               '<label class="check"><input type="checkbox" name="release" value="1"> Release to patient</label> '
                               '<button>Acknowledge result</button>', "inline")
            else:
                state += "<br><span class='muted'>Reviewed %s. %s %s</span>" % (
                    esc(when(o["reviewed_at"])), esc(o["review_note"] or ""),
                    "Released to patient." if o["released"] else "Not released to patient.")
        else:
            state = chip("CANCELLED", "grey") + " " + esc(o["cancel_reason"] or "")
        rows.append([name, state, act])
    return '<div class="card"><h2>Laboratory</h2>%s</div>' % table(["Test", "Status", ""], rows, "No tests ordered.")


def followup_card(req, p, can_edit):
    con = req.con
    out = '<div class="card"><h2>After discharge</h2>'
    plan = con.execute("SELECT * FROM care_plans WHERE patient_id=?", (p["id"],)).fetchone()
    if plan:
        out += "<p><strong>Recovery instructions:</strong> %s</p>" % esc(plan["instructions"])
    rows = []
    for a in con.execute("SELECT * FROM appointments WHERE patient_id=? ORDER BY when_at", (p["id"],)).fetchall():
        act = ""
        if can_edit and a["status"] in ("scheduled", "missed"):
            act = form(req, "/appt/%d/attended" % a["id"], "<button class='ghost'>Mark attended</button>", "inline")
        rows.append([esc(when(a["when_at"])), esc(a["clinic"]),
                     chip(a["status"].upper(), {"missed": "red", "attended": "green", "scheduled": "blue"}.get(a["status"], "grey")), act])
    out += "<h3>Follow-up appointments</h3>" + table(["When", "Clinic", "Status", ""], rows, "No follow-up appointment arranged.")
    rows = []
    for c in con.execute("SELECT * FROM checkins WHERE patient_id=? ORDER BY due_at", (p["id"],)).fetchall():
        if c["answered_at"]:
            ans = chip(c["answer"].upper(), "red" if c["answer"] == "worse" else "green") + " " + esc(c["note"] or "")
        else:
            ans = chip("WAITING FOR PATIENT", "amber") if db.parse(c["due_at"]) <= req.now else chip("NOT YET DUE", "grey")
        rows.append([esc(c["label"]), esc(when(c["due_at"])), ans])
    out += "<h3>Recovery check-ins</h3>" + table(["Check-in", "Due", "Patient's answer"], rows, "No check-ins.")
    if can_edit:
        out += "<h3>Arrange follow-up</h3>" + form(
            req, "/p/%s/appointment" % p["token"],
            '<label>Date and time <input type="datetime-local" name="when" required></label> '
            '<label>Clinic <input name="clinic" value="Medical outpatient clinic"></label> <button>Schedule</button>', "inline")
    return out + "</div>"


def patient_access_card(req, p):
    return ('<div class="card"><h2>Patient access</h2><p>The patient opens their own view by scanning the same code and typing '
            'their PIN: <code>%s</code>. <a href="/wristband/%s">Print wristband and patient card</a></p>'
            '<p><a class="btn" href="/logout?next=/p/%s">Sign out and open the patient view</a></p></div>'
            % (esc(p["portal_pin"]), esc(p["token"]), esc(p["token"])))


def doctor_forms(req, p):
    con = req.con
    out = ""
    if p["stage"] == "admitted":
        meds = "".join('<option value="%s">%s %s (%s)</option>' % (esc(m["code"]), esc(m["name"]), esc(m["strength"]), esc(m["form"]))
                       for m in con.execute("SELECT * FROM medications ORDER BY name"))
        out += '<div class="card"><h2>Prescribe</h2>' + form(
            req, "/p/%s/prescribe" % p["token"],
            '<label>Medication <select name="med">%s</select></label> '
            '<label>Dose <input name="dose" size="8" placeholder="500 mg" required></label> '
            '<label>Route <select name="route"><option>PO</option><option>IV</option><option>IM</option><option>SC</option></select></label> '
            '<label>Every (hours) <input name="every" type="number" min="1" max="48" value="8" size="3"></label> '
            '<label>Doses <input name="n" type="number" min="1" max="12" value="3" size="3"></label> '
            '<button>Prescribe</button>' % meds, "inline") + "</div>"
    out += '<div class="card"><h2>Order a test</h2>' + form(
        req, "/p/%s/order" % p["token"],
        '<label>Test, in your own words <input name="term" placeholder="CBC" required></label> <button>Order</button>', "inline")
    out += ('<p class="muted">Write it the way you normally do. Oravi links it to the laboratory\'s name for the same test. '
            'An unfamiliar name is held until the laboratory validates it.</p></div>')
    if p["stage"] == "admitted":
        out += '<div class="card"><h2>Discharge</h2>' + form(
            req, "/p/%s/discharge" % p["token"],
            '<label>Recovery instructions for the patient<textarea name="instructions" rows="3" required></textarea></label>'
            '<label>Follow-up appointment <input type="datetime-local" name="when"></label> '
            '<label>Clinic <input name="clinic" value="Medical outpatient clinic"></label> '
            '<button>Discharge patient</button>'
            '<p class="muted">Discharge changes the care stage. Pending results and follow-up stay tracked. '
            'If you leave the appointment empty, Oravi flags a care coordination gap.</p>') + "</div>"
    return out


def patient_view(req, p):
    """What the patient sees. Plain words, no staff tools, only results a doctor has released."""
    con = req.con
    body = header_card(req, p, "patient")
    if p["stage"] == "admitted":
        team = con.execute("SELECT name, role FROM users WHERE role='doctor' OR (role='nurse' AND ward=?)", (p["ward"],)).fetchall()
        body += '<div class="card"><h2>Your stay</h2><p>You are on %s, bed %s.</p><p>Your care team: %s.</p></div>' % (
            esc(p["ward"]), esc(p["bed"]), esc(", ".join(t["name"] for t in team)))
    steps = []
    if p["stage"] == "discharged":
        plan = con.execute("SELECT * FROM care_plans WHERE patient_id=?", (p["id"],)).fetchone()
        steps.append((p["discharged_at"], "Discharged",
                      "Care plan: " + esc(plan["instructions"] if plan else "Ask your care team.")))
        for c in con.execute("SELECT * FROM checkins WHERE patient_id=?", (p["id"],)).fetchall():
            if c["answered_at"]:
                txt = "You answered: <strong>%s</strong>." % esc(c["answer"])
                if c["answer"] == "worse":
                    txt += " Your care team has been told and will contact you. If you feel very unwell, go to the nearest emergency department now."
            elif db.parse(c["due_at"]) <= req.now:
                txt = "<p>How are you feeling today?</p>" + form(
                    req, "/checkin/%d" % c["id"],
                    '<input name="note" placeholder="Anything you want to tell us (optional)" maxlength="300">'
                    '<div class="answers"><button name="answer" value="better" class="good">Better</button>'
                    '<button name="answer" value="same">Same</button>'
                    '<button name="answer" value="worse" class="bad">Worse</button></div>')
            else:
                txt = "We will ask how you are feeling."
            steps.append((c["due_at"], c["label"], txt))
        for a in con.execute("SELECT * FROM appointments WHERE patient_id=? AND status IN ('scheduled','missed','attended')", (p["id"],)).fetchall():
            txt = {"scheduled": "Please come to %s." % esc(a["clinic"]),
                   "missed": "We did not see you at %s. The clinic will contact you to arrange a new time." % esc(a["clinic"]),
                   "attended": "You attended %s. Thank you." % esc(a["clinic"])}[a["status"]]
            steps.append((a["when_at"], "Follow-up appointment", txt))
    for o in orders_for(con, p["id"]):
        if o["status"] == "cancelled":
            continue
        nm = o["patient_term"] or "Laboratory test"
        if o["status"] == "reviewed" and o["released"]:
            txt = "Result: <strong>%s</strong>. Your doctor has reviewed this. %s" % (esc(o["result_value"]), esc(o["review_note"] or ""))
            at = o["reviewed_at"]
        elif o["status"] == "reviewed":
            txt, at = "Your doctor has reviewed this result and will discuss it with you.", o["reviewed_at"]
        elif o["status"] == "resulted":
            txt, at = "The result is with your care team for review.", o["resulted_at"]
        else:
            txt, at = "In progress at the laboratory.", o["ordered_at"]
        steps.append((at, nm, txt))
    steps.sort(key=lambda s: s[0])
    items = "".join('<li><div class="t">%s</div><div><strong>%s</strong><div>%s</div></div></li>' % (esc(when(a)), esc(b), c)
                    for a, b, c in steps)
    title = "My recovery journey" if p["stage"] == "discharged" else "My tests"
    body += '<div class="card"><h2>%s</h2>%s</div>' % (title, '<ol class="journey">%s</ol>' % items if items else '<p class="muted">Nothing to show yet.</p>')
    return page(req, "My care", body)


def confirm_page(req, p):
    """Shown before any record: identifiers only, so staff can check they have the right person.

    No allergies, medication, results, diagnosis or phone number appear here. Similar-name alerts do,
    because this is the moment they matter.
    """
    con = req.con
    where = "%s · Bed %s" % (p["ward"], p["bed"]) if p["stage"] == "admitted" else \
        ("Discharged " + when(p["discharged_at"]) if p["stage"] == "discharged" else "Not admitted")
    h = '<div class="card passport"><div class="muted">CHECK THE PATIENT BEFORE THE RECORD OPENS</div>'
    h += '<div class="big">%s</div>' % esc(pname(p))
    h += '<dl><dt>Hospital ID</dt><dd><strong>%s</strong></dd><dt>Date of birth</dt><dd><strong>%s</strong> (age %s)</dd>' % (
        esc(p["hospital_id"]), esc(p["dob"]), age(p["dob"], req.now))
    h += '<dt>Sex</dt><dd>%s</dd><dt>Where</dt><dd>%s</dd></dl>' % (esc(p["sex"] or "not recorded"), esc(where))
    alike = actions.lookalikes(con, p)
    for m in alike:
        o = m["other"]
        h += ('<div class="stop">SIMILAR NAME. There is another patient called %s: %s, born %s, %s. '
              'Check the hospital ID and date of birth, not the name.</div>' % (
                  esc(pname(o)), esc(o["hospital_id"]), esc(o["dob"]),
                  esc("%s bed %s" % (o["ward"], o["bed"]) if o["stage"] == "admitted" else o["stage"])))
    if con.execute("SELECT 1 FROM identity_pairs WHERE decision IS NULL AND (a_id=? OR b_id=?)", (p["id"], p["id"])).fetchone():
        h += ('<div class="warnline">IDENTITY UNDER REVIEW: this person may have a second record. '
              'The records office has been asked to check. Nothing has been merged.</div>')
    h += form(req, "/p/%s/confirm" % p["token"],
              '<p>Compare these details with the wristband, the request form or what the patient tells you.</p>'
              '<button class="block">This is the right patient: open the record</button>')
    h += '<p><a href="/">Not this patient: go back</a></p></div>'
    db.audit(con, req.user, "patient_check_shown", p["id"],
             "identifiers only%s" % (", similar-name alert shown" if alike else ""))
    return page(req, "Confirm the patient", h)


@route("POST", r"/p/([\w-]+)/confirm", roles=STAFF)
def confirm(req, token):
    p = patient_by_token(req, token)
    req.confirm_patient(p["id"])
    db.audit(req.con, req.user, "patient_confirmed", p["id"], "staff confirmed the right patient before the record opened")
    return Redirect("/p/" + token)


@route("GET", r"/p/([\w-]+)", public=True)
def passport(req, token):
    """One code, different experiences: what is shown depends on who is looking and on the care stage."""
    p = patient_by_token(req, token)
    con = req.con
    if not req.user:
        if req.session.get("patient") == p["id"]:
            db.audit(con, {"name": "Patient " + p["hospital_id"], "role": "patient"}, "view_passport", p["id"])
            return patient_view(req, p)
        body = ('<div class="card"><p>This code identifies a patient. It contains no medical information. '
                'Sign in to continue.</p><p><a class="btn" href="%s">Staff sign-in with ID and PIN</a></p></div>'
                % esc(ward_prompt_url("/s/" + token)))
        body += '<div class="card"><h2>I am the patient</h2>' + form(
            req, "/p/%s/pin" % token,
            '<label>Your Oravi PIN <input name="pin" type="password" inputmode="numeric" required></label> <button>Open my care</button>',
            "inline") + "</div>"
        return page(req, "Oravi patient passport", body)

    role = req.user["role"]
    if not req.patient_confirmed(p["id"]):
        return confirm_page(req, p)
    db.audit(con, req.user, "view_passport", p["id"], "%s view, %s stage" % (role, p["stage"]))
    body = header_card(req, p, role)
    if role in ("nurse", "charge"):
        if p["stage"] == "admitted":
            body += medication_card(req, p, True) + loops_card(req, p) + results_card(req, p, role) + patient_access_card(req, p)
        else:
            body += followup_card(req, p, True) + loops_card(req, p) + patient_access_card(req, p)
    elif role == "doctor":
        body += '<div class="card"><h2>Clinical summary</h2><p><strong>Working diagnosis:</strong> %s</p></div>' % esc(p["diagnosis"] or "not recorded")
        body += results_card(req, p, role) + loops_card(req, p)
        if p["stage"] == "discharged":
            body += followup_card(req, p, True)
        else:
            body += medication_card(req, p, False)
        body += doctor_forms(req, p) + patient_access_card(req, p)
    elif role == "lab":
        body += results_card(req, p, role)
        body += '<p class="muted">Laboratory view: identity and test orders only. Medication and clinical notes are not shown.</p>'
    else:  # records office
        body += '<div class="card"><h2>Registration details</h2><p>Phone: %s</p><p>Registered: %s</p></div>' % (
            esc(p["phone"] or "not recorded"), esc(when(p["created_at"])))
        if p["stage"] != "admitted":
            beds = "".join('<option value="%s">%s · bed %s</option>' % (esc(b["code"]), esc(b["ward"]), esc(b["label"]))
                           for b in con.execute("SELECT * FROM beds WHERE NOT EXISTS (SELECT 1 FROM patients x WHERE x.stage='admitted' "
                                                "AND x.ward=beds.ward AND x.bed=beds.label) ORDER BY code"))
            body += '<div class="card"><h2>Admit</h2>' + form(
                req, "/p/%s/admit" % token, '<label>Bed <select name="bed">%s</select></label> <button>Admit</button>' % beds, "inline") + "</div>"
        body += patient_access_card(req, p)
        body += '<p class="muted">Records office view: identity only. Clinical information is not shown.</p>'
    return page(req, "Patient passport", body, wide=True)


@route("POST", r"/p/([\w-]+)/pin", public=True)
def patient_pin(req, token):
    p = patient_by_token(req, token)
    tries_map = req.session.setdefault("pin_tries", {})
    tries = int(tries_map.get(token, 0))
    if tries >= 5:
        raise actions.ActionError("Too many wrong PINs. Ask a member of staff for help.")
    if req.f("pin") != p["portal_pin"]:
        tries_map[token] = tries + 1
        req.session["pin_tries"] = tries_map
        db.audit(req.con, {"name": "Unknown", "role": "public"}, "patient_pin_failed", p["id"])
        raise actions.ActionError("That PIN is not right.")
    tries_map.pop(token, None)
    for k in ("uid", "scanned", "verified", "confirmed", "ward_session"):
        req.session.pop(k, None)
    req.session["patient"] = p["id"]
    return Redirect("/p/" + token)


@route("POST", r"/checkin/(\d+)", public=True)
def checkin(req, cid):
    pid = req.session.get("patient")
    if not pid:
        raise actions.ActionError("Please open your passport with your PIN first.")
    actions.record_checkin(req.con, pid, int(cid), req.f("answer"), req.f("note"))
    careloop.sweep(req.con)
    req.flash("Thank you. Your answer has been sent to your care team.")
    p = req.con.execute("SELECT token FROM patients WHERE id=?", (pid,)).fetchone()
    return Redirect("/p/" + p["token"])


@route("POST", r"/p/([\w-]+)/verify", roles=("nurse", "charge"))
def verify(req, token):
    p = patient_by_token(req, token)
    if not req.scan_method(p["id"]):
        raise actions.ActionError("Scan the wristband first.")
    if not (req.f("name_ok") and req.f("dob_ok")):
        raise actions.ActionError("Both identifiers must match. If either does not, stop and check you have the right patient.")
    req.session.setdefault("verified", {})[str(p["id"])] = __import__("time").time()
    db.audit(req.con, req.user, "identity_confirmed", p["id"], "name and date of birth, via " + req.scan_method(p["id"]))
    return Redirect("/p/" + token)


@route("POST", r"/dose/(\d+)/give", roles=("nurse", "charge"))
def dose_give(req, did):
    d = req.con.execute("SELECT patient_id FROM doses WHERE id=?", (did,)).fetchone()
    if not d:
        raise actions.ActionError("Dose not found.")
    actions.administer(req.con, req.user, int(did), scan_value(req) or req.f("code"), req.id_method(d["patient_id"]))
    req.flash("Administration recorded. Barcode matched the prescription.")
    return Redirect(req.referer)


@route("POST", r"/dose/(\d+)/hold", roles=CLINICAL)
def dose_hold(req, did):
    actions.hold_dose(req.con, req.user, int(did), req.f("reason"))
    req.flash("Dose held and reason recorded.")
    return Redirect(req.referer)


@route("POST", r"/p/([\w-]+)/prescribe", roles=("doctor",))
def prescribe(req, token):
    p = patient_by_token(req, token)
    actions.prescribe(req.con, req.user, p["id"], req.f("med"), req.f("dose"), req.f("route"), req.f("every"), req.f("n"))
    req.flash("Prescribed. Oravi is now tracking each dose until it is recorded.")
    return Redirect("/p/" + token)


@route("POST", r"/p/([\w-]+)/order", roles=("doctor",))
def order(req, token):
    p = patient_by_token(req, token)
    _oid, status = actions.order_test(req.con, req.user, p["id"], req.f("term"))
    if status == "validated":
        req.flash("Ordered. The laboratory sees it under its own name for the same test.")
    else:
        req.flash("\"%s\" is not a term Oravi knows. The order is on hold until the laboratory validates what it means."
                  % req.f("term"), "warn")
    return Redirect("/p/" + token)


@route("POST", r"/order/(\d+)/result", roles=("lab",))
def order_result(req, oid):
    actions.enter_result(req.con, req.user, int(oid), req.f("value"), req.f("flag"))
    req.flash("Result saved. The ordering doctor has been asked to review it.")
    return Redirect(req.referer)


@route("POST", r"/order/(\d+)/review", roles=("doctor",))
def order_review(req, oid):
    actions.review_result(req.con, req.user, int(oid), req.f("note"), bool(req.f("release")))
    req.flash("Result acknowledged.")
    return Redirect(req.referer)


@route("POST", r"/p/([\w-]+)/discharge", roles=("doctor",))
def discharge(req, token):
    p = patient_by_token(req, token)
    w = req.f("when")
    when_at = parse_local(w) if w else None
    if w and not when_at:
        raise actions.ActionError("The follow-up date was not understood.")
    actions.discharge(req.con, req.user, p["id"], req.f("instructions"), when_at, req.f("clinic"))
    careloop.sweep(req.con)
    req.flash("Discharged. The care journey continues: follow-up, check-ins and pending results stay tracked.")
    return Redirect("/p/" + token)


@route("POST", r"/p/([\w-]+)/appointment", roles=("doctor", "nurse", "charge", "records"))
def appointment(req, token):
    p = patient_by_token(req, token)
    when_at = parse_local(req.f("when"))
    if not when_at:
        raise actions.ActionError("Choose a date and time.")
    actions.schedule_appointment(req.con, req.user, p["id"], when_at, req.f("clinic"))
    req.flash("Follow-up scheduled. Oravi will check that the patient attends.")
    return Redirect("/p/" + token)


@route("POST", r"/appt/(\d+)/attended", roles=("doctor", "nurse", "charge", "records"))
def attended(req, aid):
    actions.mark_attended(req.con, req.user, int(aid))
    req.flash("Marked as attended.")
    return Redirect(req.referer)


@route("POST", r"/p/([\w-]+)/admit", roles=("records", "charge", "nurse"))
def admit(req, token):
    p = patient_by_token(req, token)
    b = req.con.execute("SELECT * FROM beds WHERE code=?", (req.f("bed"),)).fetchone()
    if not b:
        raise actions.ActionError("Choose a bed.")
    actions.admit(req.con, req.user, p["id"], b["ward"], b["label"])
    req.flash("Admitted to %s, bed %s. Print the wristband." % (b["ward"], b["label"]))
    return Redirect("/p/" + token)


@route("GET", r"/wristband/([\w-]+)")
def wristband(req, token):
    p = patient_by_token(req, token)
    code = qr.svg("%s/s/%s" % (req.base_url, token), scale=5)
    body = ('<div class="card band"><div>%s</div><div><div class="big">%s</div><div><strong>%s</strong></div>'
            '<div>Born %s · %s</div><div class="muted">The code holds an opaque identifier only. No medical information.</div></div></div>'
            % (code, esc(pname(p)), esc(p["hospital_id"]), esc(p["dob"]), esc(p["sex"] or "")))
    body += ('<div class="card band"><div>%s</div><div><div class="big">Your Oravi card</div><div>%s</div>'
             '<div>Scan the code with your phone camera, then type your PIN: <code>%s</code></div></div></div>'
             % (code, esc(pname(p)), esc(p["portal_pin"])))
    body += '<p class="muted noprint">Link inside the code: <code>%s/s/%s</code>. Use the browser\'s print command.</p>' % (esc(req.base_url), esc(token))
    db.audit(req.con, req.user, "print_wristband", p["id"])
    return page(req, "Wristband", body)


# ================================================================ care loop board

def loop_rows(req, loops):
    rows = []
    for l in loops:
        p = req.con.execute("SELECT * FROM patients WHERE id=?", (l["patient_id"],)).fetchone()
        st = chip(l["status"].upper(), STATUS_CHIP[l["status"]])
        if l["status"] in ("open", "escalated"):
            st += " " + (chip("ACKNOWLEDGED", "green") if l["ack_at"] else chip("NOT ACKNOWLEDGED", "amber"))
        rows.append([st, esc(careloop.KINDS[l["kind"]]["label"]),
                     (plink(p) + "<br><span class='muted'>%s</span>" % esc(p["hospital_id"])) if p else "",
                     esc(l["title"]), esc(l["detects"]) if l["status"] != "tracking" else "<span class='muted'>on track</span>",
                     esc(careloop.owner_names(req.con, l)), when_rel(req, l["due_at"]),
                     '<a class="btn" href="/loop/%d">Open</a>' % l["id"]])
    return table(["Status", "Expected action", "Patient", "Detail", "Oravi detects", "Owner", "Due", ""], rows, "No care loops here.")


@route("GET", "/loops")
def loops(req):
    con = req.con
    view = req.query.get("view", "mine")
    tabs = "".join('<a class="tab%s" href="/loops?view=%s">%s</a>' % (" cur" if view == v else "", v, esc(t)) for v, t in
                   (("mine", "Needs me"), ("all", "All open"), ("tracking", "On track"), ("closed", "Closed")))
    if view == "mine":
        ls = my_loops(con, req.user)
    elif view == "all":
        ls = con.execute("SELECT * FROM loops WHERE status IN ('open','escalated') ORDER BY status, due_at").fetchall()
    elif view == "tracking":
        ls = con.execute("SELECT * FROM loops WHERE status='tracking' ORDER BY due_at").fetchall()
    else:
        ls = con.execute("SELECT * FROM loops WHERE status IN ('completed','cancelled','rescheduled') ORDER BY resolved_at DESC LIMIT 100").fetchall()
    c = careloop.counts(con)
    summary = " ".join(chip("%d %s" % (c.get(s, 0), s), STATUS_CHIP[s]) for s in
                       ("escalated", "open", "tracking", "completed", "cancelled", "rescheduled"))
    body = ('<p>Every care action has an owner, an expected outcome and a traceable resolution. '
            'Oravi keeps each one visible until a person completes, cancels or reschedules it.</p>'
            '<p>%s</p><div class="tabs">%s</div><div class="card">%s</div>' % (summary, tabs, loop_rows(req, ls)))
    return page(req, "Care loop board", body, wide=True)


@route("GET", r"/loop/(\d+)")
def loop_detail(req, lid):
    con = req.con
    l = careloop.get(con, int(lid))
    p = con.execute("SELECT * FROM patients WHERE id=?", (l["patient_id"],)).fetchone()
    k = careloop.KINDS[l["kind"]]
    body = '<div class="card"><h2>%s %s</h2>' % (chip(l["status"].upper(), STATUS_CHIP[l["status"]]), esc(l["title"]))
    body += "<dl>"
    for a, b in (("Patient", "%s · %s" % (plink(p), esc(p["hospital_id"])) if p else ""),
                 ("Action that created this", esc(k["label"])),
                 ("Expected outcome", esc(l["expected"])),
                 ("Owner", esc("%s (%s)" % (careloop.owner_names(con, l), careloop.ROLE_LABEL[l["owner_role"]]))),
                 ("Due", when_rel(req, l["due_at"])),
                 ("If it does not happen", esc("%s. Oravi will: %s." % (l["detects"], l["response"].lower()))),
                 ("Resolution", esc("%s by %s on %s: %s" % (l["status"], l["resolved_by"], when(l["resolved_at"]), l["outcome_note"]))
                  if l["resolved_at"] else "<span class='muted'>still open</span>")):
        body += "<dt>%s</dt><dd>%s</dd>" % (esc(a), b)
    body += "</dl></div>"

    if l["status"] in careloop.ACTIVE and careloop.can_act(req.user, l):
        acts = ""
        if l["kind"] == "identity":
            acts += '<p><a class="btn" href="/identity">Compare the two records and decide</a></p>'
        elif p:
            hint = {"dose": "record the dose", "result": "enter the result", "review": "review the result",
                    "followup": "arrange the follow-up", "attendance": "mark attendance or contact the patient",
                    "symptom": "see the patient's report"}[l["kind"]]
            acts += '<p>The normal way to close this loop is to %s on the <a href="/p/%s">patient passport</a>.</p>' % (hint, esc(p["token"]))
        if l["status"] in ("open", "escalated") and not l["ack_at"]:
            acts += form(req, "/loop/%d/ack" % l["id"], "<button>Acknowledge: I have seen this and I am acting on it</button>")
        if l["kind"] != "identity":
            acts += form(req, "/loop/%d/resolve" % l["id"],
                         '<label>Outcome note <input name="note" size="50" placeholder="What happened?" required></label> '
                         '<button name="status" value="completed">Complete</button> '
                         '<button name="status" value="cancelled" class="ghost">Cancel (no longer needed)</button>', "inline")
            acts += form(req, "/loop/%d/reschedule" % l["id"],
                         '<label>New time <input type="datetime-local" name="when" required></label> '
                         '<label>Reason <input name="reason" size="30" required></label> <button class="ghost">Reschedule</button>', "inline")
        body += '<div class="card"><h2>Act on this loop</h2>%s</div>' % acts
    elif l["status"] in careloop.ACTIVE:
        body += '<p class="muted">This loop belongs to %s. You can see it but not close it.</p>' % esc(careloop.ROLE_LABEL[l["owner_role"]])

    rows = [[esc(when(e["at"])), esc(e["actor"]), chip(e["event"], "grey"), esc(e["detail"])]
            for e in con.execute("SELECT * FROM loop_events WHERE loop_id=? ORDER BY id", (l["id"],))]
    body += '<div class="card"><h2>Trail</h2>%s</div>' % table(["When", "Who", "Event", "Detail"], rows)
    chain = con.execute("SELECT id, status FROM loops WHERE parent_id=? OR id=?", (l["id"], l["parent_id"] or -1)).fetchall()
    if chain:
        body += "<p>Linked loops: %s</p>" % " ".join('<a href="/loop/%d">#%d (%s)</a>' % (c["id"], c["id"], esc(c["status"])) for c in chain)
    return page(req, "Care loop #%d" % l["id"], body, wide=True)


@route("POST", r"/loop/(\d+)/ack")
def loop_ack(req, lid):
    careloop.acknowledge(req.con, int(lid), req.user)
    return Redirect("/loop/" + lid)


@route("POST", r"/loop/(\d+)/resolve")
def loop_resolve(req, lid):
    careloop.resolve(req.con, int(lid), req.user, req.f("status"), req.f("note"))
    l = careloop.get(req.con, int(lid))
    db.audit(req.con, req.user, "loop_" + l["status"], l["patient_id"], "loop %s: %s" % (lid, req.f("note")))
    return Redirect("/loop/" + lid)


@route("POST", r"/loop/(\d+)/reschedule")
def loop_reschedule(req, lid):
    t = parse_local(req.f("when"))
    if not t:
        raise actions.ActionError("Choose the new date and time.")
    actions.reschedule_loop(req.con, req.user, int(lid), t, req.f("reason"))
    req.flash("Rescheduled. A new loop is tracking the new time.")
    return Redirect("/loop/" + lid)


# ================================================================ language engine, identity, register

@route("GET", "/terms")
def terms_page(req):
    con = req.con
    body = ('<p>Each department keeps its own words. Oravi links them to one validated concept, so one order means the same '
            'test to everyone. Unfamiliar words are suggested by local text matching and wait for laboratory validation.</p>')
    rows = []
    concepts = con.execute("SELECT * FROM concepts ORDER BY display").fetchall()
    for t in con.execute("SELECT * FROM terms WHERE status='pending' ORDER BY id").fetchall():
        held = [o for o in con.execute("SELECT * FROM test_orders WHERE status='needs_mapping'").fetchall()
                if terms.norm(o["requested_term"]) == t["term_norm"]]
        sug = next((c for c in concepts if c["id"] == t["concept_id"]), None)
        opts = '<option value="">Choose the test</option>' + "".join(
            '<option value="%d"%s>%s (%s)</option>' % (c["id"], " selected" if sug and c["id"] == sug["id"] else "", esc(c["display"]), esc(c["lab_term"]))
            for c in concepts)
        act = '<span class="muted">Laboratory staff validate terms.</span>'
        if req.user["role"] == "lab":
            act = form(req, "/terms/%d" % t["id"],
                       '<select name="concept">%s</select> <button name="do" value="validate">Validate</button> '
                       '<button name="do" value="reject" class="ghost">Not a test we know</button>' % opts, "inline")
        rows.append(["<strong>%s</strong>" % esc(t["term"]),
                     ("%s <span class='muted'>(%d%% similar, suggestion only)</span>" % (esc(sug["display"]), round((t["score"] or 0) * 100)))
                     if sug else "<span class='muted'>no suggestion</span>",
                     "%d order(s) on hold" % len(held), act])
    body += '<div class="card"><h2>Waiting for validation</h2>%s</div>' % table(
        ["Term as written", "Oravi suggests", "Effect", "Decision"], rows, "No unfamiliar terms waiting.")
    rows = []
    for c in concepts:
        others = [t["term"] for t in con.execute("SELECT term FROM terms WHERE concept_id=? AND status='validated' ORDER BY term", (c["id"],))
                  if t["term"] not in (c["doctor_term"], c["lab_term"], c["patient_term"], c["display"], c["code"])]
        rows.append([esc(c["display"]), "<code>%s</code>" % esc(c["loinc"]), esc(c["doctor_term"]), esc(c["lab_term"]),
                     esc(c["patient_term"]), esc(", ".join(others)), "%d min" % c["tat_min"]])
    body += '<div class="card"><h2>Validated concepts</h2>%s<p class="muted">LOINC codes are illustrative and must be checked by the laboratory before real use.</p></div>' % table(
        ["Standard concept", "LOINC", "Doctor says", "Laboratory says", "Patient sees", "Also accepted", "Turnaround"], rows)
    return page(req, "Clinical language engine", body, wide=True)


@route("POST", r"/terms/(\d+)", roles=("lab",))
def terms_decide(req, tid):
    if req.f("do") == "reject":
        actions.validate_term(req.con, req.user, int(tid), None)
        req.flash("Term rejected. Orders using it were cancelled and the doctor can see why.", "warn")
    else:
        if not req.f("concept").isdigit():
            raise actions.ActionError("Choose the test this term means.")
        n = actions.validate_term(req.con, req.user, int(tid), int(req.f("concept")))
        req.flash("Term validated. %d order(s) released to the worklist." % n)
    return Redirect("/terms")


def record_box(p):
    return ('<div class="rec"><div class="big">%s</div><div><strong>%s</strong></div><div>Born %s · %s</div><div>Phone %s</div>'
            '<div>%s</div><div class="muted">Registered %s</div><div><a href="/p/%s">Open record</a></div></div>'
            % (esc(pname(p)), esc(p["hospital_id"]), esc(p["dob"]), esc(p["sex"] or ""), esc(p["phone"] or "not recorded"),
               esc("%s bed %s" % (p["ward"], p["bed"]) if p["stage"] == "admitted" else p["stage"]), esc(when(p["created_at"])), esc(p["token"])))


@route("GET", "/identity", roles=("records", "charge"))
def identity(req):
    con = req.con
    body = ('<p>Oravi flags records that may belong to one person. It never merges them. You decide, and both records are kept either way.</p>')
    for pr in con.execute("SELECT * FROM identity_pairs WHERE decision IS NULL ORDER BY id").fetchall():
        a = con.execute("SELECT * FROM patients WHERE id=?", (pr["a_id"],)).fetchone()
        b = con.execute("SELECT * FROM patients WHERE id=?", (pr["b_id"],)).fetchone()
        body += '<div class="card"><h2>Possibly the same person</h2><p>Why Oravi flagged this: %s.</p><div class="pair">%s%s</div>' % (
            esc(pr["reasons"]), record_box(a), record_box(b))
        body += form(req, "/identity/%d" % pr["id"],
                     '<label>How did you check? <input name="note" size="50" required placeholder="e.g. phoned the patient, checked ID card"></label> '
                     '<button name="decision" value="same_person">Same person (link, do not merge)</button> '
                     '<button name="decision" value="different" class="ghost">Different people</button>', "inline") + "</div>"
    rows = []
    for pr in con.execute("SELECT i.*, u.name decider FROM identity_pairs i LEFT JOIN users u ON u.id=i.decided_by "
                          "WHERE decision IS NOT NULL ORDER BY decided_at DESC").fetchall():
        a = con.execute("SELECT * FROM patients WHERE id=?", (pr["a_id"],)).fetchone()
        b = con.execute("SELECT * FROM patients WHERE id=?", (pr["b_id"],)).fetchone()
        rows.append(["%s (%s)" % (plink(a), esc(a["hospital_id"])), "%s (%s)" % (plink(b), esc(b["hospital_id"])),
                     chip("SAME PERSON, LINKED" if pr["decision"] == "same_person" else "DIFFERENT PEOPLE", "blue"),
                     esc(pr["decider"]), esc(when(pr["decided_at"])), esc(pr["note"])])
    if not con.execute("SELECT 1 FROM identity_pairs WHERE decision IS NULL").fetchone():
        body += '<p class="muted">No identity questions waiting.</p>'
    body += '<div class="card"><h2>Decided</h2>%s</div>' % table(["Record A", "Record B", "Decision", "By", "When", "Note"], rows, "None yet.")
    return page(req, "Identity reconciliation", body, wide=True)


@route("POST", r"/identity/(\d+)", roles=("records", "charge"))
def identity_decide(req, pid):
    actions.decide_identity(req.con, req.user, int(pid), req.f("decision"), req.f("note"))
    req.flash("Decision recorded. Both records were kept.")
    return Redirect("/identity")


@route("GET", "/register", roles=("records", "charge", "nurse"))
def register(req):
    body = form(req, "/register",
                '<label>Given name(s) <input name="given" required autofocus></label>'
                '<label>Family name <input name="family" required></label>'
                '<label>Date of birth <input name="dob" type="date" required></label>'
                '<label>Sex <select name="sex"><option>F</option><option>M</option></select></label>'
                '<label>Phone <input name="phone" inputmode="tel"></label>'
                '<button>Register and check for existing records</button>', "card narrow")
    body += '<p class="muted">Use fictional details only in this demonstration.</p>'
    return page(req, "Register a patient", body)


@route("POST", "/register", roles=("records", "charge", "nurse"))
def register_post(req):
    pid = actions.register_patient(req.con, req.user, req.f("given"), req.f("family"), req.f("dob"), req.f("sex"), req.f("phone"))
    careloop.sweep(req.con)
    p = req.con.execute("SELECT * FROM patients WHERE id=?", (pid,)).fetchone()
    n = req.con.execute("SELECT COUNT(*) FROM identity_pairs WHERE decision IS NULL AND (a_id=? OR b_id=?)", (pid, pid)).fetchone()[0]
    if n:
        req.flash("Registered as %s. Oravi found %d existing record(s) that may be the same person and has asked the "
                  "records office to check. Nothing was merged." % (p["hospital_id"], n), "warn")
    else:
        req.flash("Registered as %s with a new digital identity." % p["hospital_id"])
    return Redirect("/p/" + p["token"])


# ================================================================ formulary, audit, demo clock

@route("GET", "/meds")
def meds(req):
    rows = [[esc(m["name"]), esc(m["strength"]), esc(m["form"]), "<code>%s</code>" % esc(m["code"]),
             chip("HIGH ALERT", "red") if m["high_alert"] else ""] for m in req.con.execute("SELECT * FROM medications ORDER BY name")]
    body = ('<p>Barcode values for the demonstration packs. A handheld barcode scanner types the value into the box, '
            'or type it yourself.</p><div class="card">%s</div>' % table(["Medication", "Strength", "Form", "Pack barcode", ""], rows))
    rows = [[esc(b["ward"]), esc(b["label"]), '<a href="/bed/%s">%s</a>' % (esc(b["code"]), esc(b["code"]))]
            for b in req.con.execute("SELECT * FROM beds ORDER BY code")]
    body += '<div class="card"><h2>Bed codes</h2>%s</div>' % table(["Ward", "Bed", "Code"], rows)
    return page(req, "Formulary and codes", body)


@route("GET", "/audit", roles=("records", "charge"))
def audit(req):
    rows = []
    for a in req.con.execute("SELECT a.*, p.hospital_id FROM audit a LEFT JOIN patients p ON p.id=a.patient_id ORDER BY a.id DESC LIMIT 300"):
        rows.append([esc(when(a["at"])), esc(a["actor"]), esc(careloop.ROLE_LABEL.get(a["role"], a["role"])), esc(a["action"]),
                     esc(a["hospital_id"] or ""), esc(a["detail"] or "")])
    body = '<p>Every view of a patient record and every action is written here with the person\'s name.</p><div class="card">%s</div>' % table(
        ["When", "Who", "Role", "Action", "Patient", "Detail"], rows)
    return page(req, "Audit trail", body, wide=True)


@route("GET", "/demo")
def demo(req):
    btns = "".join('<button name="add" value="%d">+ %s</button> ' % (m, t) for m, t in
                   ((15, "15 min"), (30, "30 min"), (60, "1 hour"), (240, "4 hours"), (1440, "1 day"), (2880, "2 days")))
    body = ('<div class="card"><p>Care loops depend on time passing. For a demonstration, move Oravi\'s clock forward instead of waiting. '
            'Real deployments leave this at zero.</p><p>Oravi time now: <strong>%s</strong></p>%s</div>' % (
                esc(req.now.strftime("%A %d %B %Y, %H:%M")),
                form(req, "/demo", btns + '<button name="add" value="reset" class="ghost">Back to real time</button>')))
    return page(req, "Demo clock", body)


@route("POST", "/demo")
def demo_post(req):
    add = req.f("add")
    if add == "reset":
        # Going back in time would make trails read out of order, so reset is only for a fresh demo.
        db.set_setting(req.con, "clock_offset_min", 0)
    elif add.isdigit() and int(add) <= 2880:
        db.set_setting(req.con, "clock_offset_min", db.clock_offset(req.con) + int(add))
    db.audit(req.con, req.user, "demo_clock", None, add)
    opened, esc_n = careloop.sweep(req.con)
    req.flash("Clock changed. Oravi checked every expectation: %d newly overdue, %d escalated." % (opened, esc_n))
    return Redirect("/demo")


# WSGI entry point. Hosts that look for an `app` callable (Vercel) find it here; `python app.py` ignores it.
app = web.wsgi
if os.environ.get("VERCEL") and not os.path.exists(db.DB_PATH):    # cold start: seed the demo database in /tmp
    import seed
    seed.build(quiet=True)


def main():
    if not os.path.exists(db.DB_PATH):
        import seed
        seed.build()
    wanted = int(os.environ.get("PORT", "8765"))
    httpd = None
    for port in [wanted] + [p for p in (8765, 8766, 8767, 8780, 8790) if p != wanted]:
        try:
            httpd = serve("0.0.0.0", port)
            break
        except OSError as e:
            print("Port %d is not available (%s). Trying another." % (port, e))
    if httpd is None:
        print("No free port found. Set one yourself, for example:  set PORT=9123  then run again.")
        return 1
    url = "http://127.0.0.1:%d" % port
    print("")
    print("Oravi is running.  Open this address in your browser:  %s" % url)
    print("Type http, not https, and keep the port number.")
    print("Other devices on the same network: http://<this computer's IP address>:%d" % port)
    print("Press Ctrl+C to stop.")
    if not os.environ.get("ORAVI_NO_BROWSER"):
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
