"""Oravi Care Loop: Flask app for one hospital PC on a closed network.

Decision-support and coordination demo. Not a medical device. Synthetic data only.
"""
import io
import os
from datetime import timedelta
from functools import wraps

import qrcode
import qrcode.image.svg
from flask import (Flask, abort, flash, g, redirect, render_template, request, session, url_for, Response)

import care_loop
import db as dbm
import matching
import passport

SEV_ORDER = {"high": 0, "medium": 1, "low": 2}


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
        uid = session.get("uid")
        if not uid:
            return None
        row = get_db().execute("SELECT * FROM staff WHERE id=?", (uid,)).fetchone()
        return dict(row) if row else None

    def login_required(*roles):
        def deco(fn):
            @wraps(fn)
            def inner(*a, **kw):
                u = current_user()
                if not u:
                    return redirect(url_for("login", next=request.path))
                if roles and u["role"] not in roles:
                    dbm.audit(get_db(), u["username"], u["role"], "access_denied", None, request.path)
                    get_db().commit()
                    abort(403)
                g.user = u
                return fn(*a, **kw)
            return inner
        return deco

    def log(action, patient_id=None, detail=""):
        dbm.audit(get_db(), g.user["username"], g.user["role"], action, patient_id, detail)
        get_db().commit()

    @app.context_processor
    def inject():
        conn = get_db()
        try:
            clock = dbm.now(conn)
        except Exception:
            clock = None
        return {"user": current_user(), "demo_now": clock, "RULES": care_loop.RULES,
                "STAGE_LABEL": passport.STAGE_LABEL, "SECTION_TITLE": passport.SECTION_TITLE}

    # ---------- auth ----------
    @app.route("/login", methods=["GET", "POST"])
    def login():
        conn = get_db()
        if request.method == "POST":
            row = conn.execute("SELECT * FROM staff WHERE username=? AND pin=?",
                               (request.form.get("username", ""), request.form.get("pin", ""))).fetchone()
            if row:
                session.clear()
                session["uid"] = row["id"]
                dbm.audit(conn, row["username"], row["role"], "login")
                conn.commit()
                nxt = request.args.get("next")
                return redirect(nxt if nxt and nxt.startswith("/") else url_for("home"))
            flash("Sign-in failed. Check the username and PIN.", "error")
        users = conn.execute("SELECT username, display_name, role FROM staff ORDER BY id").fetchall()
        return render_template("login.html", users=users)

    @app.route("/logout", methods=["POST"])
    def logout():
        u = current_user()
        if u:
            dbm.audit(get_db(), u["username"], u["role"], "logout")
            get_db().commit()
        session.clear()
        return redirect(url_for("login"))

    @app.route("/")
    @login_required()
    def home():
        if g.user["role"] == "patient":
            p = get_db().execute("SELECT passport_token FROM patients WHERE id=?", (g.user["patient_id"],)).fetchone()
            return redirect(url_for("passport_view", token=p["passport_token"]))
        return redirect(url_for("care_loop_dashboard"))

    # ---------- scan / passport ----------
    @app.route("/scan", methods=["GET", "POST"])
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def scan():
        if request.method == "POST":
            raw = request.form.get("code", "").strip()
            tok = raw.split("ORAVI:", 1)[-1].strip()
            row = get_db().execute("SELECT id FROM patients WHERE passport_token=?", (tok,)).fetchone()
            if not row:
                log("scan_unknown_code", None, "no match")
                flash("No patient matches that code. Do not proceed; check the wristband.", "error")
                return redirect(url_for("scan"))
            log("scan_wristband", row["id"])
            return redirect(url_for("passport_view", token=tok))
        return render_template("scan.html")

    @app.route("/qr/<token>.svg")
    @login_required()
    def qr_svg(token):
        row = get_db().execute("SELECT id FROM patients WHERE passport_token=?", (token,)).fetchone()
        if not row:
            abort(404)
        if g.user["role"] == "patient" and g.user["patient_id"] != row["id"]:
            abort(403)
        img = qrcode.make("ORAVI:" + token, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
        buf = io.BytesIO()
        img.save(buf)
        return Response(buf.getvalue(), mimetype="image/svg+xml")

    def load_passport(conn, p):
        pid = p["id"]
        q = lambda sql, *a: [dict(r) for r in conn.execute(sql, a).fetchall()]
        return {
            "encounters": q("SELECT * FROM encounters WHERE patient_id=? ORDER BY admitted_at DESC", pid),
            "meds": q("SELECT rx.*, (SELECT administered_at FROM administrations a WHERE a.prescription_id=rx.id) AS given_at "
                      "FROM prescriptions rx WHERE patient_id=? ORDER BY scheduled_at", pid),
            "orders": q("SELECT o.*, r.id AS result_id, r.flag, r.value_text, r.resulted_at, r.reviewed_at "
                        "FROM lab_orders o LEFT JOIN lab_results r ON r.order_id=o.id WHERE o.patient_id=? ORDER BY ordered_at DESC", pid),
            "followups": q("SELECT * FROM followups WHERE patient_id=? ORDER BY scheduled_at", pid),
            "checkins": q("SELECT * FROM checkins WHERE patient_id=? ORDER BY created_at DESC", pid),
            "gaps": q("SELECT * FROM care_gaps WHERE patient_id=? AND status!='resolved' ORDER BY opened_at", pid),
            "identity_gaps": q("SELECT * FROM care_gaps WHERE rule='duplicate_identity' AND ref_key LIKE ? OR "
                               "(rule='duplicate_identity' AND ref_key LIKE ?)", f"pair:{pid}-%", f"pair:%-{pid}"),
        }

    @app.route("/p/<token>")
    @login_required()
    def passport_view(token):
        conn = get_db()
        row = conn.execute("SELECT * FROM patients WHERE passport_token=?", (token,)).fetchone()
        if not row:
            abort(404)
        p = dict(row)
        if not passport.can_view(g.user, p):
            log("passport_denied", p["id"])
            abort(403)
        care_loop.reconcile(conn, dbm.now(conn))
        all_p = [dict(r) for r in conn.execute("SELECT * FROM patients").fetchall()]
        look = matching.look_alikes(p, all_p) if g.user["role"] != "patient" else []
        secs = passport.sections(g.user["role"], p["care_stage"])
        data = load_passport(conn, p)
        log("passport_view", p["id"], f"role={g.user['role']} stage={p['care_stage']} sections={','.join(secs)}")
        return render_template("passport.html", p=p, secs=secs, d=data, look=look)

    # ---------- clinical actions that satisfy expectations ----------
    def confirmed():
        if request.form.get("confirm") != "yes":
            flash("Please tick the confirmation box before saving.", "error")
            return False
        return True

    def back_to(pid):
        t = get_db().execute("SELECT passport_token FROM patients WHERE id=?", (pid,)).fetchone()
        return redirect(url_for("passport_view", token=t["passport_token"]))

    @app.route("/meds/<int:rx_id>/administer", methods=["POST"])
    @login_required("nurse")
    def administer(rx_id):
        conn = get_db()
        rx = conn.execute("SELECT * FROM prescriptions WHERE id=?", (rx_id,)).fetchone() or abort(404)
        if confirmed():
            if conn.execute("SELECT 1 FROM administrations WHERE prescription_id=?", (rx_id,)).fetchone():
                flash("Already recorded as administered. Nothing changed.", "error")
            else:
                conn.execute("INSERT INTO administrations(prescription_id,administered_at,staff_id) VALUES(?,?,?)",
                             (rx_id, dbm.fmt(dbm.now(conn)), g.user["id"]))
                log("medication_administered", rx["patient_id"], f"rx {rx_id} {rx['drug']} {rx['dose']}")
                flash("Administration recorded.", "ok")
        return back_to(rx["patient_id"])

    @app.route("/results/<int:result_id>/review", methods=["POST"])
    @login_required("doctor")
    def review_result(result_id):
        conn = get_db()
        r = conn.execute("SELECT r.*, o.patient_id FROM lab_results r JOIN lab_orders o ON o.id=r.order_id WHERE r.id=?",
                         (result_id,)).fetchone() or abort(404)
        if confirmed():
            conn.execute("UPDATE lab_results SET reviewed_by=?, reviewed_at=? WHERE id=?",
                         (g.user["id"], dbm.fmt(dbm.now(conn)), result_id))
            log("result_reviewed", r["patient_id"], f"result {result_id}")
            flash("Result marked as reviewed.", "ok")
        return back_to(r["patient_id"])

    @app.route("/patient/<int:pid>/stage", methods=["POST"])
    @login_required("doctor")
    def change_stage(pid):
        conn = get_db()
        p = conn.execute("SELECT * FROM patients WHERE id=?", (pid,)).fetchone() or abort(404)
        new = request.form.get("stage")
        allowed = {"admitted": ["discharged"], "returned": ["discharged"], "discharged": ["returned"]}
        if new not in allowed[p["care_stage"]]:
            flash("That stage change is not allowed.", "error")
        elif confirmed():
            ts = dbm.fmt(dbm.now(conn))
            if new == "discharged":
                plan = request.form.get("care_plan", "").strip() or "Follow the instructions from your care team."
                conn.execute("UPDATE patients SET care_stage='discharged', discharged_at=?, ward=NULL, bed=NULL WHERE id=?", (ts, pid))
                conn.execute("UPDATE encounters SET discharged_at=?, care_plan=? WHERE patient_id=? AND discharged_at IS NULL",
                             (ts, plan, pid))
            else:
                conn.execute("UPDATE patients SET care_stage='returned', discharged_at=NULL WHERE id=?", (pid,))
                conn.execute("INSERT INTO encounters(patient_id,admitted_at,summary) VALUES(?,?,?)",
                             (pid, ts, "Returned to hospital. Previous journey linked through the same passport."))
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
                             (pid, clinic, when, dbm.fmt(dbm.now(conn))))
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

    # ---------- Care Loop dashboard ----------
    @app.route("/care-loop")
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def care_loop_dashboard():
        conn = get_db()
        summary = care_loop.reconcile(conn, dbm.now(conn))
        owner = request.args.get("owner", "")
        status = request.args.get("status", "active")
        sql = ("SELECT cg.*, p.full_name, p.mrn, p.passport_token, p.care_stage FROM care_gaps cg "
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
        gap = conn.execute("SELECT cg.*, p.full_name, p.mrn, p.passport_token FROM care_gaps cg "
                           "LEFT JOIN patients p ON p.id=cg.patient_id WHERE cg.id=?", (gap_id,)).fetchone()
        if not gap:
            abort(404)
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
        trail = conn.execute("SELECT * FROM audit_log WHERE detail LIKE ? ORDER BY id", (f"gap {gap_id} %",)).fetchall()
        log("gap_view", gap["patient_id"], f"gap {gap_id}")
        return render_template("gap.html", gap=gap, outreach=outreach, trail=trail,
                               can_act=care_loop.can_act(g.user["role"], gap))

    # ---------- patients, audit, clock ----------
    @app.route("/patients")
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def patients():
        rows = get_db().execute("SELECT * FROM patients ORDER BY full_name, mrn").fetchall()
        log("patient_list_view")
        return render_template("patients.html", patients=rows)

    @app.route("/audit")
    @login_required("nurse", "doctor", "lab", "records", "coordinator")
    def audit_view():
        rows = get_db().execute("SELECT a.*, p.mrn FROM audit_log a LEFT JOIN patients p ON p.id=a.patient_id "
                                "ORDER BY a.id DESC LIMIT 300").fetchall()
        log("audit_view")
        return render_template("audit.html", rows=rows)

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
