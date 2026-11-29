"""Oravi Care Loop: Flask app for one hospital PC on a closed network.

Decision-support and coordination demo. Not a medical device. Synthetic data only.
Aligned with docs/BRIEF.md (frozen schema, matching, audit actions, /p/<hospital_id>).
"""
import io
import os
from datetime import timedelta
from functools import wraps

import vercel_boot  # noqa: F401  (no-op locally; prepares the demo database on Vercel)
import qrcode
import qrcode.image.svg
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for, Response)

import care_loop
import db as dbm
import matching
import passport

SEV_ORDER = {"high": 0, "medium": 1, "low": 2}
BASE_URL = os.environ.get("ORAVI_BASE_URL", "http://localhost:5000").rstrip("/")


def create_app(db_path=None, testing=False):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=os.environ.get("ORAVI_SECRET", "dev-only-change-me"),
                      DB_PATH=db_path or dbm.DEFAULT_DB, TESTING=testing)

    def get_db():
        if "db" not in g:
            g.db = dbm.connect(app.config["DB_PATH"])
        return g.db

    @app.teardown_appcontext
    def close_db(exc):
        conn = g.pop("db", None)
        if conn:
            conn.close()

    def current_user():
        key = session.get("uid")
        if not key:
            return None
        conn = get_db()
        if isinstance(key, str) and key.startswith("c:"):
            row = conn.execute("SELECT * FROM care_loop_staff WHERE id=?", (int(key[2:]),)).fetchone()
            if not row:
                return None
            u = dict(row)
            u["source"] = "care_loop_staff"
            u["display_name"] = u["name"]
            return u
        row = conn.execute("SELECT * FROM staff WHERE id=?", (int(key),)).fetchone()
        if not row:
            return None
        u = dict(row)
        u["source"] = "staff"
        u["display_name"] = u["name"]
        u["patient_id"] = None
        return u

    def login_required(*roles):
        def deco(fn):
            @wraps(fn)
            def inner(*a, **kw):
                u = current_user()
                if not u:
                    return redirect(url_for("login", next=request.path))
                if roles and u["role"] not in roles:
                    dbm.audit(get_db(), _sid(u), "access_denied", None, request.path)
                    get_db().commit()
                    abort(403)
                g.user = u
                return fn(*a, **kw)
            return inner
        return deco

    def _sid(u=None):
        u = u or getattr(g, "user", None)
        if not u:
            return None
        return u["id"] if u.get("source") == "staff" else None

    def log(action, patient_id=None, detail=""):
        dbm.audit(get_db(), _sid(), action, patient_id, detail)
        get_db().commit()

    def enrich(p):
        """Build the passport view model from frozen + additive tables."""
        conn = get_db()
        p = dict(p)
        adms = [dict(r) for r in conn.execute(
            "SELECT * FROM admissions WHERE patient_id=? ORDER BY admitted_at", (p["id"],)).fetchall()]
        p["full_name"] = dbm.display_name(p)
        p["care_stage"] = dbm.care_stage(adms)
        p["ward"], p["bed"] = dbm.current_location(adms)
        p["admissions"] = adms
        tok = conn.execute("SELECT token FROM passport_tokens WHERE patient_id=?", (p["id"],)).fetchone()
        p["passport_token"] = tok["token"] if tok else None
        al = conn.execute("SELECT substance, reaction FROM allergies WHERE patient_id=?", (p["id"],)).fetchall()
        p["allergies"] = "; ".join(f"{a['substance']}" + (f" ({a['reaction']})" if a["reaction"] else "") for a in al)
        p["diagnoses"] = [d["name"] for d in conn.execute(
            "SELECT name FROM diagnoses WHERE patient_id=? AND active=1", (p["id"],)).fetchall()]
        return p

    def find_patient(code):
        """Resolve a hospital_id, a /p/<hospital_id> URL, or an opaque token."""
        raw = (code or "").strip()
        if not raw:
            return None
        if "ORAVI:" in raw:
            raw = raw.split("ORAVI:", 1)[-1].strip()
        # A scanned URL: http://host/p/GNR-000107
        if "/p/" in raw:
            raw = raw.rstrip("/").split("/p/")[-1]
        conn = get_db()
        row = conn.execute("SELECT * FROM patients WHERE hospital_id=?", (raw,)).fetchone()
        if row:
            return dict(row)
        tok = conn.execute("SELECT p.* FROM patients p JOIN passport_tokens t ON t.patient_id=p.id WHERE t.token=?",
                           (raw,)).fetchone()
        return dict(tok) if tok else None

    @app.context_processor
    def inject():
        conn = get_db()
        try:
            clock = dbm.now(conn)
        except Exception:
            clock = None
        return {"user": current_user(), "demo_now": clock, "RULES": care_loop.RULES,
                "STAGE_LABEL": passport.STAGE_LABEL, "SECTION_TITLE": passport.SECTION_TITLE,
                "base_url": BASE_URL}

    # shortcut: PIN login for the demo; use hospital SSO/AD before going live
    @app.route("/login", methods=["GET", "POST"])
    def login():
        conn = get_db()
        staff = [dict(r) for r in conn.execute("SELECT id,name,role FROM staff ORDER BY id")]
        extra = [dict(r) for r in conn.execute("SELECT id,name,role FROM care_loop_staff ORDER BY id")]
        if request.method == "POST":
            who = request.form.get("who", "")
            pin = request.form.get("pin", "")
            row = source = None
            if who.startswith("c:"):
                row = conn.execute("SELECT * FROM care_loop_staff WHERE id=? AND pin=?",
                                   (int(who[2:]), pin)).fetchone()
                source = "care_loop_staff"
            elif who:
                row = conn.execute("SELECT * FROM staff WHERE id=? AND pin=?",
                                   (int(who), pin)).fetchone()
                source = "staff"
            if row:
                session.clear()
                session["uid"] = f"c:{row['id']}" if source == "care_loop_staff" else row["id"]
                sid = row["id"] if source == "staff" else None
                dbm.audit(conn, sid, "login", None, f"actor={row['name']} role={row['role']}")
                conn.commit()
                nxt = request.args.get("next")
                return redirect(nxt if nxt and nxt.startswith("/") else url_for("home"))
            flash("Sign-in failed. Check the account and PIN.", "error")
        return render_template("login.html", staff=staff, extra=extra)

    @app.route("/logout", methods=["POST"])
    def logout():
        u = current_user()
        if u:
            dbm.audit(get_db(), _sid(u), "logout", None, f"actor={u['name']}")
            get_db().commit()
        session.clear()
        return redirect(url_for("login"))

    @app.route("/")
    @login_required()
    def home():
        if g.user["role"] == "patient":
            p = get_db().execute("SELECT hospital_id FROM patients WHERE id=?", (g.user["patient_id"],)).fetchone()
            return redirect(url_for("passport_view", code=p["hospital_id"]))
        return redirect(url_for("care_loop_dashboard"))

    @app.route("/scan", methods=["GET", "POST"])
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def scan():
        if request.method == "POST":
            p = find_patient(request.form.get("code", ""))
            if not p:
                log("scan", None, "no match")
                flash("No patient with this ID. Do not proceed; check the wristband. You can also use search in oravi-app.", "error")
                return redirect(url_for("scan"))
            scanned = session.get("scanned") or {}
            scanned[p["hospital_id"]] = dbm.fmt(dbm.now(get_db()))
            session["scanned"] = scanned
            return redirect(url_for("passport_view", code=p["hospital_id"]))
        return render_template("scan.html")

    def _qr_payload(p):
        # Team default: the QR encodes the hospital-ID URL, not medical data.
        return f"{BASE_URL}/p/{p['hospital_id']}"

    @app.route("/qr/<code>.svg")
    @login_required()
    def qr_svg(code):
        p = find_patient(code)
        if not p:
            abort(404)
        if g.user["role"] == "patient" and g.user["patient_id"] != p["id"]:
            abort(403)
        img = qrcode.make(_qr_payload(p), image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
        buf = io.BytesIO()
        img.save(buf)
        return Response(buf.getvalue(), mimetype="image/svg+xml")

    def load_passport(conn, p):
        pid = p["id"]
        q = lambda sql, *a: [dict(r) for r in conn.execute(sql, a).fetchall()]
        meds = q("SELECT mo.*, (SELECT given_at FROM med_given g WHERE g.order_id=mo.id) AS given_at "
                 "FROM med_orders mo WHERE patient_id=? ORDER BY next_due", pid)
        orders = q("SELECT t.*, r.flag, r.value_text, r.resulted_at, rv.reviewed_at "
                   "FROM tests t LEFT JOIN test_results r ON r.test_id=t.id "
                   "LEFT JOIN test_reviews rv ON rv.test_id=t.id "
                   "WHERE t.patient_id=? ORDER BY t.ordered_at DESC", pid)
        for o in orders:
            o["test_name"] = o["name"]
            o["due_at"] = dbm.fmt(dbm.parse(o["ordered_at"]) + timedelta(minutes=int(o["expected_minutes"])))
            o["result_id"] = o["id"] if (o.get("flag") or o["status"] in ("ready", "released")) else None
        for m in meds:
            m["scheduled_at"] = m["next_due"]
        return {
            "encounters": q("SELECT a.*, dp.care_plan FROM admissions a "
                            "LEFT JOIN discharge_plans dp ON dp.admission_id=a.id "
                            "WHERE a.patient_id=? ORDER BY a.admitted_at DESC", pid),
            "meds": meds, "orders": orders,
            "followups": q("SELECT * FROM followups WHERE patient_id=? ORDER BY scheduled_at", pid),
            "checkins": q("SELECT * FROM checkins WHERE patient_id=? ORDER BY created_at DESC", pid),
            "gaps": q("SELECT * FROM care_gaps WHERE patient_id=? AND status!='resolved' ORDER BY opened_at", pid),
            "identity_gaps": q("SELECT * FROM care_gaps WHERE rule='duplicate_identity' AND "
                               "(ref_key LIKE ? OR ref_key LIKE ?)", f"pair:{pid}-%", f"pair:%-{pid}"),
            "flags": q("SELECT * FROM flags WHERE patient_a=? OR patient_b=?", pid, pid),
        }

    def open_passport(p, scanned=False):
        conn = get_db()
        p = enrich(p)
        if not passport.can_view(g.user, p):
            log("passport_denied", p["id"])
            abort(403)
        care_loop.reconcile(conn, dbm.now(conn))
        all_p = [dict(r) for r in conn.execute("SELECT * FROM patients").fetchall()]
        look = []
        if g.user["role"] != "patient":
            for m in matching.lookalikes_for(p, all_p):
                other_id = m.b_id if m.a_id == p["id"] else m.a_id
                other = enrich(next(x for x in all_p if x["id"] == other_id))
                look.append(other)
        secs = passport.sections(g.user["role"], p["care_stage"])
        data = load_passport(conn, p)
        plans = [e for e in data["encounters"] if e.get("care_plan")]
        data["care_plan_text"] = plans[0]["care_plan"] if plans else ""
        if scanned:
            log("scan", p["id"], p["hospital_id"])
        log("view_patient", p["id"], f"role={g.user['role']} stage={p['care_stage']} sections={','.join(secs)}")
        return render_template("passport.html", p=p, secs=secs, d=data, look=look, qr_payload=_qr_payload(p))

    # merge: in oravi-app this route stores session['scanned'] and redirects to /patient/<hid>.
    # This demo shows the dynamic passport directly so the Care Loop journey can be judged on its own.
    @app.route("/p/<code>")
    @login_required()
    def passport_view(code):
        p = find_patient(code)
        if not p:
            abort(404)
        if g.user["role"] != "patient":
            scanned = session.get("scanned") or {}
            scanned[p["hospital_id"]] = dbm.fmt(dbm.now(get_db()))
            session["scanned"] = scanned
        return open_passport(p, scanned=True)

    @app.route("/patient/<code>")
    @login_required()
    def patient_card(code):
        """Alias used by oravi-app links. In this demo it is the dynamic passport."""
        p = find_patient(code)
        if not p:
            abort(404)
        return open_passport(p)

    def confirmed():
        if request.form.get("confirm") != "yes":
            flash("Please tick the confirmation box before saving.", "error")
            return False
        return True

    def back_to(pid):
        t = get_db().execute("SELECT hospital_id FROM patients WHERE id=?", (pid,)).fetchone()
        return redirect(url_for("passport_view", code=t["hospital_id"]))

    @app.route("/meds/<int:order_id>/administer", methods=["POST"])
    @login_required("nurse")
    def administer(order_id):
        conn = get_db()
        rx = conn.execute("SELECT * FROM med_orders WHERE id=?", (order_id,)).fetchone() or abort(404)
        if g.user.get("source") != "staff":
            flash("Only ward nurses on the frozen staff list can record a dose in this demo.", "error")
            return back_to(rx["patient_id"])
        if confirmed():
            if conn.execute("SELECT 1 FROM med_given WHERE order_id=?", (order_id,)).fetchone():
                flash("Already recorded as administered. Nothing changed.", "error")
            else:
                # shortcut: Care Loop demo writes a confirmation row so med_given satisfies
                # the frozen confirmation_id FK; use the identity-confirm and dose-gate flow
                # in oravi-app before going live.
                cur = conn.execute(
                    "INSERT INTO confirmations(patient_id,staff_id,method,ok,at) VALUES(?,?,?,?,?)",
                    (rx["patient_id"], g.user["id"], "patient_stated", 1, dbm.fmt(dbm.now(conn))))
                conn.execute(
                    "INSERT INTO med_given(order_id,staff_id,confirmation_id,given_at) VALUES(?,?,?,?)",
                    (order_id, g.user["id"], cur.lastrowid, dbm.fmt(dbm.now(conn))))
                log("give_dose", rx["patient_id"], f"order {order_id} {rx['drug']} {rx['dose']}")
                flash("Administration recorded.", "ok")
        return back_to(rx["patient_id"])

    @app.route("/results/<int:test_id>/review", methods=["POST"])
    @login_required("doctor")
    def review_result(test_id):
        conn = get_db()
        t = conn.execute("SELECT * FROM tests WHERE id=?", (test_id,)).fetchone() or abort(404)
        if confirmed():
            ts = dbm.fmt(dbm.now(conn))
            conn.execute("INSERT INTO test_reviews(test_id,staff_id,reviewed_at) VALUES(?,?,?) "
                         "ON CONFLICT(test_id) DO UPDATE SET staff_id=excluded.staff_id, reviewed_at=excluded.reviewed_at",
                         (test_id, _sid(), ts))
            conn.execute("UPDATE tests SET status='released', updated_at=? WHERE id=?", (ts, test_id))
            log("result_reviewed", t["patient_id"], f"test {test_id}")
            flash("Result marked as reviewed.", "ok")
        return back_to(t["patient_id"])

    @app.route("/patient/<int:pid>/stage", methods=["POST"])
    @login_required("doctor")
    def change_stage(pid):
        conn = get_db()
        p = enrich(conn.execute("SELECT * FROM patients WHERE id=?", (pid,)).fetchone() or abort(404))
        new = request.form.get("stage")
        allowed = {"admitted": ["discharged"], "returned": ["discharged"], "discharged": ["returned"]}
        if new not in allowed.get(p["care_stage"], []):
            flash("That stage change is not allowed.", "error")
        elif confirmed():
            ts = dbm.fmt(dbm.now(conn))
            if new == "discharged":
                plan = request.form.get("care_plan", "").strip() or "Follow the instructions from your care team."
                open_adm = conn.execute(
                    "SELECT id FROM admissions WHERE patient_id=? AND discharged_at IS NULL ORDER BY admitted_at DESC",
                    (pid,)).fetchone()
                if open_adm:
                    conn.execute("UPDATE admissions SET discharged_at=? WHERE id=?", (ts, open_adm["id"]))
                    conn.execute("INSERT INTO discharge_plans(admission_id,care_plan,created_at) VALUES(?,?,?) "
                                 "ON CONFLICT(admission_id) DO UPDATE SET care_plan=excluded.care_plan, created_at=excluded.created_at",
                                 (open_adm["id"], plan, ts))
            else:
                conn.execute("INSERT INTO admissions(patient_id,ward,bed,admitted_at) VALUES(?,?,?,?)",
                             (pid, "W1", "1", ts))
            log("care_stage_changed", pid, f"{p['care_stage']} -> {new}")
            flash(f"Care stage changed to {passport.STAGE_LABEL[new].lower()}.", "ok")
        return back_to(pid)

    @app.route("/patient/<int:pid>/followup", methods=["POST"])
    @login_required("coordinator", "doctor")
    def add_followup(pid):
        conn = get_db()
        when = request.form.get("scheduled_at", "").replace("T", " ")
        clinic = request.form.get("clinic", "").strip()
        if confirmed():
            try:
                ok = dbm.parse(when) > dbm.now(conn)
            except ValueError:
                ok = False
            if not ok or not clinic:
                flash("Enter a clinic and a future date and time.", "error")
            else:
                conn.execute("INSERT INTO followups(patient_id,clinic,scheduled_at,created_at) VALUES(?,?,?,?)",
                             (pid, clinic, dbm.fmt(dbm.parse(when)), dbm.fmt(dbm.now(conn))))
                log("followup_scheduled", pid, f"{clinic} {when}")
                flash("Follow-up scheduled.", "ok")
        return back_to(pid)

    @app.route("/checkin", methods=["POST"])
    @login_required("patient")
    def checkin():
        conn = get_db()
        feeling = request.form.get("feeling")
        if feeling not in ("better", "same", "worse"):
            flash("Choose how you are feeling.", "error")
        else:
            conn.execute("INSERT INTO checkins(patient_id,created_at,feeling,note) VALUES(?,?,?,?)",
                         (g.user["patient_id"], dbm.fmt(dbm.now(conn)), feeling, request.form.get("note", "")[:500]))
            log("checkin_submitted", g.user["patient_id"], feeling)
            flash("Thank you. Your care team can see your check-in." +
                  (" If you feel very unwell, go to the nearest health facility now." if feeling == "worse" else ""), "ok")
        return back_to(g.user["patient_id"])

    @app.route("/care-loop")
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def care_loop_dashboard():
        conn = get_db()
        summary = care_loop.reconcile(conn, dbm.now(conn))
        owner = request.args.get("owner", "")
        status = request.args.get("status", "active")
        sql = ("SELECT cg.*, p.first_name, p.middle_name, p.last_name, p.hospital_id FROM care_gaps cg "
               "LEFT JOIN patients p ON p.id=cg.patient_id WHERE 1=1")
        args = []
        if status == "active":
            sql += " AND cg.status!='resolved'"
        elif status == "resolved":
            sql += " AND cg.status='resolved'"
        if owner:
            sql += " AND cg.owner_role=?"
            args.append(owner)
        gaps = [dict(r) for r in conn.execute(sql, args).fetchall()]
        now = dbm.now(conn)
        for gp in gaps:
            gp["full_name"] = dbm.display_name(gp)
            gp["mrn"] = gp["hospital_id"]
            age = now - dbm.parse(gp["due_at"] or gp["opened_at"])
            if age.total_seconds() < 0:
                age = now - now
            gp["age"] = f"{int(age.total_seconds() // 3600)}h {int(age.total_seconds() % 3600 // 60)}m"
        gaps.sort(key=lambda x: (SEV_ORDER[x["severity"]], x["opened_at"]))
        counts = {r["rule"]: r["n"] for r in conn.execute(
            "SELECT rule, COUNT(*) n FROM care_gaps WHERE status!='resolved' GROUP BY rule")}
        by_owner = {r["owner_role"]: r["n"] for r in conn.execute(
            "SELECT owner_role, COUNT(*) n FROM care_gaps WHERE status!='resolved' GROUP BY owner_role")}
        log("care_loop_view", None, f"owner={owner or 'all'} status={status}")
        return render_template("care_loop.html", gaps=gaps, counts=counts, by_owner=by_owner,
                               owner=owner, status=status, summary=summary)

    @app.route("/care-loop/run", methods=["POST"])
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def run_reconciler():
        s = care_loop.reconcile(get_db(), dbm.now(get_db()))
        log("reconciler_run", None, str(s))
        flash(f"Care Loop check complete: {s['opened']} opened, {s['auto_closed']} closed automatically, "
              f"{s['active_gaps']} still need attention.", "ok")
        return redirect(url_for("care_loop_dashboard"))

    @app.route("/gaps/<int:gap_id>", methods=["GET", "POST"])
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def gap_detail(gap_id):
        conn = get_db()
        gap = conn.execute("SELECT cg.*, p.first_name, p.middle_name, p.last_name, p.hospital_id "
                           "FROM care_gaps cg LEFT JOIN patients p ON p.id=cg.patient_id WHERE cg.id=?",
                           (gap_id,)).fetchone()
        if not gap:
            abort(404)
        gap = dict(gap)
        gap["full_name"] = dbm.display_name(gap)
        gap["mrn"] = gap["hospital_id"]
        gap["passport_token"] = gap["hospital_id"]
        if request.method == "POST":
            try:
                care_loop.act(conn, gap_id, request.form.get("action"), g.user, dbm.now(conn),
                              note=request.form.get("note", ""), outcome=request.form.get("outcome"),
                              new_due=(request.form.get("new_due") or "").replace("T", " ") or None,
                              confirmed=request.form.get("confirm") == "yes")
                flash("Saved and written to the audit log.", "ok")
            except care_loop.ActionError as e:
                flash(str(e), "error")
            return redirect(url_for("gap_detail", gap_id=gap_id))
        outreach = conn.execute("SELECT * FROM outreach_tasks WHERE gap_id=?", (gap_id,)).fetchall()
        trail = conn.execute("SELECT a.*, s.name AS actor FROM audit a LEFT JOIN staff s ON s.id=a.staff_id "
                             "WHERE a.detail LIKE ? OR a.detail LIKE ? ORDER BY a.id",
                             (f"gap {gap_id} %", f"% gap {gap_id} %")).fetchall()
        log("gap_view", gap["patient_id"], f"gap {gap_id}")
        return render_template("gap.html", gap=gap, outreach=outreach, trail=trail,
                               can_act=care_loop.can_act(g.user["role"], gap))

    @app.route("/patients")
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def patients():
        rows = []
        for r in get_db().execute("SELECT * FROM patients ORDER BY last_name, first_name, hospital_id"):
            rows.append(enrich(r))
        log("patient_list_view")
        return render_template("patients.html", patients=rows)

    @app.route("/audit")
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def audit_view():
        rows = get_db().execute(
            "SELECT a.*, s.name AS actor, s.role AS role, p.hospital_id AS mrn FROM audit a "
            "LEFT JOIN staff s ON s.id=a.staff_id "
            "LEFT JOIN patients p ON p.id=a.patient_id ORDER BY a.id DESC LIMIT 300").fetchall()
        # Extra-role actions have staff_id NULL; show the actor from detail when present.
        out = []
        for r in rows:
            d = dict(r)
            if not d["actor"] and d.get("detail") and "actor=" in d["detail"]:
                d["actor"] = d["detail"].split("actor=", 1)[1].split()[0]
                d["role"] = d["role"] or ""
            elif not d["actor"]:
                d["actor"] = "system"
                d["role"] = d["role"] or "reconciler"
            out.append(d)
        log("audit_view")
        return render_template("audit.html", rows=out)

    @app.route("/clock/advance", methods=["POST"])
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def advance_clock():
        conn = get_db()
        hours = int(request.form.get("hours", "1"))
        dbm.set_now(conn, dbm.now(conn) + timedelta(hours=max(1, min(hours, 72))))
        log("demo_clock_advanced", None, f"+{hours}h")
        return redirect(request.referrer or url_for("care_loop_dashboard"))

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("error.html", code=403, msg="Your role does not have access to this page."), 403

    @app.errorhandler(404)
    def notfound(e):
        return render_template("error.html", code=404, msg="Not found."), 404

    return app


app = create_app()

if __name__ == "__main__":
    # Bind to 0.0.0.0 so tablets on the closed ward network can reach this PC.
    app.run(host=os.environ.get("ORAVI_HOST", "0.0.0.0"), port=int(os.environ.get("ORAVI_PORT", "5000")), debug=False)
