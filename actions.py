"""Clinical actions. Each one records what a named person did, creates the expectation that
follows from it in the Care Loop Engine, and completes the expectation it satisfies.

Nothing here decides anything clinical. Staff confirm every step.
"""
import datetime as dt
import re
import secrets

import careloop
import db
import matching
import terms

DOSE_GRACE_MIN = 30          # a dose is reported as "not recorded" this long after it was due
DOSE_EARLY_MIN = 60          # a dose cannot be recorded earlier than this before it is due
ATTEND_GRACE_MIN = 120       # an appointment is reported as missed this long after its time
UNMAPPED_TAT_MIN = 120


class ActionError(Exception):
    pass


def _need(actor, *roles):
    if actor["role"] not in roles:
        raise ActionError("Your role (%s) cannot do this." % careloop.ROLE_LABEL.get(actor["role"], actor["role"]))


def _patient(con, pid):
    p = con.execute("SELECT * FROM patients WHERE id=?", (pid,)).fetchone()
    if not p:
        raise ActionError("Patient not found.")
    return p


def full_name(p):
    return "%s %s" % (p["given"], p["family"])


# ---------------------------------------------------------------- identity

def register_patient(con, actor, given, family, dob, sex="", phone="", diagnosis=""):
    _need(actor, "records", "charge", "nurse")
    given, family = (given or "").strip(), (family or "").strip()
    if not given or not family:
        raise ActionError("Given name and family name are both required.")
    try:
        d = dt.datetime.strptime(dob or "", "%Y-%m-%d")
    except ValueError:
        raise ActionError("Date of birth must be a real date, written YYYY-MM-DD.")
    if d > db.now(con):
        raise ActionError("Date of birth cannot be in the future.")
    n = con.execute("SELECT COALESCE(MAX(CAST(SUBSTR(hospital_id, 5) AS INTEGER)), 269) FROM patients").fetchone()[0]
    hid = "ORV-%05d" % (n + 1)
    cur = con.execute(
        "INSERT INTO patients(hospital_id, token, portal_pin, given, family, dob, sex, phone, diagnosis, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (hid, secrets.token_urlsafe(9), "%04d" % secrets.randbelow(10000), given, family, dob,
         sex, (phone or "").strip(), diagnosis, db.now_s(con)))
    pid = cur.lastrowid
    db.audit(con, actor, "register_patient", pid, hid)
    identity_scan(con, pid)
    return pid


def identity_scan(con, pid):
    """Compare one record with all others. Possible duplicates become a care loop for the records office."""
    p = _patient(con, pid)
    others = con.execute("SELECT * FROM patients WHERE id<>?", (pid,)).fetchall()
    made = 0
    for m in matching.findings_for(p, others):
        if m["kind"] != "POSSIBLE_DUPLICATE":
            continue
        a, b = sorted((pid, m["other"]["id"]))
        cur = con.execute("INSERT OR IGNORE INTO identity_pairs(a_id, b_id, score, reasons) VALUES(?,?,?,?)",
                          (a, b, m["score"], "; ".join(m["reasons"])))
        if cur.rowcount:
            careloop.expect(con, "identity", pid, "identity_pairs", cur.lastrowid,
                            "%s and %s may be the same person" % (p["hospital_id"], m["other"]["hospital_id"]),
                            db.now(con), "Oravi")
            made += 1
    return made


def lookalikes(con, p):
    """Different people whose names could be confused with this patient. Computed live, never stored."""
    others = con.execute("SELECT * FROM patients WHERE id<>?", (p["id"],)).fetchall()
    return [m for m in matching.findings_for(p, others) if m["kind"] == "LOOKALIKE"]


def decide_identity(con, actor, pair_id, decision, note):
    _need(actor, "records", "charge")
    pair = con.execute("SELECT * FROM identity_pairs WHERE id=?", (pair_id,)).fetchone()
    if not pair:
        raise ActionError("Identity question not found.")
    if pair["decision"]:
        raise ActionError("This has already been decided.")
    if decision not in ("same_person", "different"):
        raise ActionError("Choose: same person, or different people.")
    note = (note or "").strip()
    if len(note) < 5:
        raise ActionError("Write a short note saying how you checked (at least 5 characters).")
    con.execute("UPDATE identity_pairs SET decision=?, decided_by=?, decided_at=?, note=? WHERE id=?",
                (decision, actor["id"], db.now_s(con), note, pair_id))
    text = ("Same person. Both records are kept and linked for the records office. Nothing was merged. "
            if decision == "same_person" else "Different people. Records stay separate. ")
    careloop.fulfil(con, "identity", "identity_pairs", pair_id, actor["name"], text + note)
    db.audit(con, actor, "identity_decision", pair["a_id"], "%s pair %d" % (decision, pair_id))


def admit(con, actor, pid, ward, bed):
    _need(actor, "records", "charge", "nurse")
    p = _patient(con, pid)
    if p["stage"] == "admitted":
        raise ActionError("Patient is already admitted.")
    taken = con.execute("SELECT hospital_id FROM patients WHERE stage='admitted' AND ward=? AND bed=?",
                        (ward, bed)).fetchone()
    if taken:
        raise ActionError("That bed is occupied by %s." % taken["hospital_id"])
    con.execute("UPDATE patients SET stage='admitted', ward=?, bed=?, admitted_at=?, discharged_at=NULL WHERE id=?",
                (ward, bed, db.now_s(con), pid))
    db.audit(con, actor, "admit", pid, "%s bed %s" % (ward, bed))


# ---------------------------------------------------------------- medication

def allergy_conflict(con, pid, med):
    groups = [g.strip() for g in (med["allergy_groups"] or "").lower().split(",") if g.strip()]
    groups.append(med["name"].lower())
    for a in con.execute("SELECT * FROM allergies WHERE patient_id=?", (pid,)):
        s = a["substance"].lower().strip()
        if any(s == g or s in g or g in s for g in groups):
            return a
    return None


def prescribe(con, actor, pid, med_code, dose, route, every_hours, n_doses=3, first_due=None):
    _need(actor, "doctor")
    p = _patient(con, pid)
    if p["stage"] != "admitted":
        raise ActionError("Inpatient prescriptions are only for admitted patients.")
    med = con.execute("SELECT * FROM medications WHERE code=?", ((med_code or "").strip().upper(),)).fetchone()
    if not med:
        raise ActionError("Medication not found in the formulary.")
    dose, route = (dose or "").strip(), (route or "").strip()
    try:
        every_hours, n_doses = int(every_hours), int(n_doses)
    except (TypeError, ValueError):
        raise ActionError("Interval and number of doses must be whole numbers.")
    if not dose or not route or not 1 <= every_hours <= 48 or not 1 <= n_doses <= 12:
        raise ActionError("Dose, route, interval (1 to 48 hours) and number of doses (1 to 12) are required.")
    a = allergy_conflict(con, pid, med)
    if a:
        db.audit(con, actor, "prescribe_blocked_allergy", pid, "%s vs %s" % (med["name"], a["substance"]))
        raise ActionError("ALLERGY ALERT: %s has a recorded allergy to %s (%s). %s was not prescribed."
                          % (full_name(p), a["substance"], a["reaction"] or "reaction not recorded", med["name"]))
    cur = con.execute("INSERT INTO prescriptions(patient_id, med_code, dose, route, every_hours, prescriber_id, created_at) "
                      "VALUES(?,?,?,?,?,?,?)", (pid, med["code"], dose, route, every_hours, actor["id"], db.now_s(con)))
    rx = cur.lastrowid
    first = first_due or db.now(con)
    for i in range(n_doses):
        due = first + dt.timedelta(hours=every_hours * i)
        c = con.execute("INSERT INTO doses(prescription_id, patient_id, due_at) VALUES(?,?,?)", (rx, pid, db.ts(due)))
        careloop.expect(con, "dose", pid, "doses", c.lastrowid,
                        "%s %s %s, dose due %s" % (med["name"], dose, route, db.ts(due)[11:16]),
                        due + dt.timedelta(minutes=DOSE_GRACE_MIN), actor["name"], ward=p["ward"])
    db.audit(con, actor, "prescribe", pid, "%s %s %s every %dh x%d" % (med["name"], dose, route, every_hours, n_doses))
    return rx


def administer(con, actor, dose_id, scanned_code, id_method):
    """Record one dose. id_method says how the nurse identified the patient ('qr' or 'typed'),
    and is None when the wristband step and two-identifier check were not done."""
    _need(actor, "nurse", "charge")
    d = con.execute("SELECT d.*, r.med_code, r.dose, r.route, r.every_hours, r.status rx_status "
                    "FROM doses d JOIN prescriptions r ON r.id=d.prescription_id WHERE d.id=?", (dose_id,)).fetchone()
    if not d:
        raise ActionError("Dose not found.")
    p = _patient(con, d["patient_id"])
    med = con.execute("SELECT * FROM medications WHERE code=?", (d["med_code"],)).fetchone()
    if not id_method:
        raise ActionError("Scan the patient's wristband and confirm two identifiers before recording a dose. "
                          "A bed code is not enough: patients change beds.")
    if p["stage"] != "admitted":
        raise ActionError("This patient is not currently admitted.")
    if d["status"] != "due":
        raise ActionError("This dose is already marked %s." % d["status"])
    if d["rx_status"] != "active":
        raise ActionError("This prescription has been stopped.")
    code = (scanned_code or "").strip().upper()
    if not code:
        raise ActionError("Scan or type the barcode on the medication pack.")
    if code != d["med_code"]:
        other = con.execute("SELECT name, strength FROM medications WHERE code=?", (code,)).fetchone()
        what = "%s %s" % (other["name"], other["strength"]) if other else "an unknown barcode (%s)" % code
        db.audit(con, actor, "medication_mismatch", p["id"], "scanned %s, prescribed %s" % (code, d["med_code"]))
        raise ActionError("STOP. Medication does not match. You scanned %s. The prescription for this dose is %s %s. "
                          "Nothing was recorded." % (what, med["name"], med["strength"]))
    a = allergy_conflict(con, p["id"], med)
    if a:
        db.audit(con, actor, "administer_blocked_allergy", p["id"], "%s vs %s" % (med["name"], a["substance"]))
        raise ActionError("STOP. Recorded allergy to %s. Do not give %s. Ask the doctor to review. Nothing was recorded."
                          % (a["substance"], med["name"]))
    now = db.now(con)
    if now < db.parse(d["due_at"]) - dt.timedelta(minutes=DOSE_EARLY_MIN):
        raise ActionError("Too early. This dose is due at %s. Nothing was recorded." % d["due_at"][:16])
    recent = con.execute("SELECT given_at FROM doses WHERE prescription_id=? AND status='given' "
                         "ORDER BY given_at DESC LIMIT 1", (d["prescription_id"],)).fetchone()
    if recent and now - db.parse(recent["given_at"]) < dt.timedelta(hours=d["every_hours"] / 2.0):
        raise ActionError("Possible double dose. The last dose of this medication was recorded at %s. "
                          "Nothing was recorded." % recent["given_at"][:16])
    con.execute("UPDATE doses SET status='given', given_at=?, given_by=?, id_method=? WHERE id=?",
                (db.ts(now), actor["id"], id_method, dose_id))
    careloop.fulfil(con, "dose", "doses", dose_id, actor["name"],
                    "Administration recorded. Patient identified by %s, two identifiers confirmed, pack barcode matched."
                    % ("wristband QR" if id_method == "qr" else "typed hospital ID"))
    db.audit(con, actor, "administer", p["id"], "%s %s %s (dose %d)" % (med["name"], d["dose"], d["route"], dose_id))


def hold_dose(con, actor, dose_id, reason):
    _need(actor, "nurse", "charge", "doctor")
    d = con.execute("SELECT * FROM doses WHERE id=?", (dose_id,)).fetchone()
    if not d or d["status"] != "due":
        raise ActionError("Only a dose that is still due can be held.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ActionError("Write why the dose was not given (at least 5 characters).")
    con.execute("UPDATE doses SET status='held', note=? WHERE id=?", (reason, dose_id))
    careloop.cancel_for(con, "dose", "doses", dose_id, actor["name"], "Dose held: " + reason)
    db.audit(con, actor, "hold_dose", d["patient_id"], reason)


# ---------------------------------------------------------------- laboratory

def order_test(con, actor, pid, term):
    _need(actor, "doctor")
    p = _patient(con, pid)
    term = (term or "").strip()
    if not term:
        raise ActionError("Type the test you want.")
    status, cid, _tid = terms.resolve(con, term)
    now = db.now(con)
    if status == "validated":
        c = con.execute("SELECT * FROM concepts WHERE id=?", (cid,)).fetchone()
        due = now + dt.timedelta(minutes=c["tat_min"])
        cur = con.execute("INSERT INTO test_orders(patient_id, requested_term, concept_id, status, ordered_by, ordered_at, due_at) "
                          "VALUES(?,?,?,'ordered',?,?,?)", (pid, term, cid, actor["id"], db.ts(now), db.ts(due)))
        title = "%s (lab: %s) ordered as \"%s\"" % (c["display"], c["lab_term"], term)
    else:
        due = now + dt.timedelta(minutes=UNMAPPED_TAT_MIN)
        cur = con.execute("INSERT INTO test_orders(patient_id, requested_term, status, ordered_by, ordered_at, due_at) "
                          "VALUES(?,?,'needs_mapping',?,?,?)", (pid, term, actor["id"], db.ts(now), db.ts(due)))
        title = "Test ordered as \"%s\" (term awaiting laboratory validation)" % term
    oid = cur.lastrowid
    careloop.expect(con, "result", pid, "test_orders", oid, title, due, actor["name"], ward=p["ward"])
    db.audit(con, actor, "order_test", pid, "%s -> %s" % (term, status))
    return oid, status


def validate_term(con, actor, term_id, concept_id):
    """Laboratory staff confirm what an unfamiliar term means, or reject it (concept_id None)."""
    _need(actor, "lab")
    t = con.execute("SELECT * FROM terms WHERE id=?", (term_id,)).fetchone()
    if not t or t["status"] != "pending":
        raise ActionError("This term is not waiting for validation.")
    now = db.now(con)
    held = con.execute("SELECT * FROM test_orders WHERE status='needs_mapping'").fetchall()
    held = [o for o in held if terms.norm(o["requested_term"]) == t["term_norm"]]
    if concept_id is None:
        con.execute("UPDATE terms SET status='rejected', decided_by=?, decided_at=? WHERE id=?",
                    (actor["id"], db.ts(now), term_id))
        for o in held:
            reason = "Laboratory could not match \"%s\" to a test. Please re-order using a known name." % t["term"]
            con.execute("UPDATE test_orders SET status='cancelled', cancel_reason=? WHERE id=?", (reason, o["id"]))
            careloop.cancel_for(con, "result", "test_orders", o["id"], actor["name"], reason)
        db.audit(con, actor, "term_rejected", None, t["term"])
        return 0
    c = con.execute("SELECT * FROM concepts WHERE id=?", (concept_id,)).fetchone()
    if not c:
        raise ActionError("Choose a test from the list.")
    con.execute("UPDATE terms SET status='validated', concept_id=?, source='staff', decided_by=?, decided_at=? WHERE id=?",
                (c["id"], actor["id"], db.ts(now), term_id))
    for o in held:
        due = now + dt.timedelta(minutes=c["tat_min"])
        con.execute("UPDATE test_orders SET status='ordered', concept_id=?, due_at=? WHERE id=?", (c["id"], db.ts(due), o["id"]))
        for loop in careloop.active_for(con, "result", "test_orders", o["id"]):
            con.execute("UPDATE loops SET title=?, due_at=? WHERE id=?",
                        ("%s (lab: %s) ordered as \"%s\"" % (c["display"], c["lab_term"], o["requested_term"]),
                         db.ts(due), loop["id"]))
            careloop.log(con, loop["id"], actor["name"], "term validated",
                         "\"%s\" means %s. Order released to the laboratory." % (t["term"], c["display"]))
    db.audit(con, actor, "term_validated", None, "%s = %s" % (t["term"], c["code"]))
    return len(held)


def enter_result(con, actor, order_id, value, flag):
    _need(actor, "lab")
    o = con.execute("SELECT * FROM test_orders WHERE id=?", (order_id,)).fetchone()
    if not o or o["status"] != "ordered":
        raise ActionError("This order is not waiting for a result.")
    value = (value or "").strip()
    if not value or flag not in ("normal", "abnormal"):
        raise ActionError("Enter the result and say whether it is normal or abnormal.")
    now = db.now(con)
    con.execute("UPDATE test_orders SET status='resulted', result_value=?, result_flag=?, resulted_at=?, resulted_by=? WHERE id=?",
                (value, flag, db.ts(now), actor["id"], order_id))
    careloop.fulfil(con, "result", "test_orders", order_id, actor["name"], "Result entered (%s)." % flag)
    c = con.execute("SELECT * FROM concepts WHERE id=?", (o["concept_id"],)).fetchone()
    p = _patient(con, o["patient_id"])
    careloop.expect(con, "review", o["patient_id"], "test_orders", order_id,
                    "%s result (%s) awaiting doctor review" % (c["doctor_term"], flag.upper() if flag == "abnormal" else flag),
                    now + dt.timedelta(minutes=30 if flag == "abnormal" else 60), actor["name"],
                    owner_user_id=o["ordered_by"], ward=p["ward"])
    db.audit(con, actor, "enter_result", o["patient_id"], "order %d %s" % (order_id, flag))


def review_result(con, actor, order_id, note, release):
    _need(actor, "doctor")
    o = con.execute("SELECT * FROM test_orders WHERE id=?", (order_id,)).fetchone()
    if not o or o["status"] != "resulted":
        raise ActionError("This result is not waiting for review.")
    note = (note or "").strip()
    if o["result_flag"] == "abnormal" and len(note) < 5:
        raise ActionError("This result is abnormal. Record what you will do about it (at least 5 characters).")
    con.execute("UPDATE test_orders SET status='reviewed', reviewed_at=?, reviewed_by=?, review_note=?, released=? WHERE id=?",
                (db.now_s(con), actor["id"], note, 1 if release else 0, order_id))
    careloop.fulfil(con, "review", "test_orders", order_id, actor["name"],
                    "Reviewed and acknowledged. %s%s" % (note + " " if note else "",
                                                         "Released to the patient." if release else "Not released to the patient."))
    db.audit(con, actor, "review_result", o["patient_id"], "order %d" % order_id)


# ---------------------------------------------------------------- discharge and follow-up

def discharge(con, actor, pid, instructions, followup_at=None, clinic=""):
    """Discharge changes the care stage. It does not end the care journey."""
    _need(actor, "doctor")
    p = _patient(con, pid)
    if p["stage"] != "admitted":
        raise ActionError("Only an admitted patient can be discharged.")
    instructions = (instructions or "").strip()
    if len(instructions) < 5:
        raise ActionError("Write the recovery instructions for the patient.")
    now = db.now(con)
    if followup_at and followup_at <= now:
        raise ActionError("The follow-up appointment must be in the future.")
    con.execute("UPDATE patients SET stage='discharged', discharged_at=?, discharged_by=?, bed=NULL WHERE id=?",
                (db.ts(now), actor["id"], pid))
    con.execute("INSERT OR REPLACE INTO care_plans(patient_id, instructions, created_at, created_by) VALUES(?,?,?,?)",
                (pid, instructions, db.ts(now), actor["id"]))
    for d in con.execute("SELECT id FROM doses WHERE patient_id=? AND status='due' AND due_at>?", (pid, db.ts(now))).fetchall():
        con.execute("UPDATE doses SET status='cancelled', note='Patient discharged' WHERE id=?", (d["id"],))
        careloop.cancel_for(con, "dose", "doses", d["id"], actor["name"], "Patient discharged before this dose was due.")
    con.execute("UPDATE prescriptions SET status='stopped' WHERE patient_id=?", (pid,))
    for label, days in (("Day 2 recovery check-in", 2), ("Day 5 recovery check-in", 5)):
        con.execute("INSERT INTO checkins(patient_id, label, due_at) VALUES(?,?,?)",
                    (pid, label, db.ts(now + dt.timedelta(days=days))))
    careloop.expect(con, "followup", pid, "patients", pid, "Follow-up after discharge on %s" % db.ts(now)[:10],
                    now, actor["name"], owner_user_id=actor["id"], ward=p["ward"])
    db.audit(con, actor, "discharge", pid, "")
    if followup_at:
        schedule_appointment(con, actor, pid, followup_at, clinic)


def schedule_appointment(con, actor, pid, when_at, clinic, parent_loop=None):
    _need(actor, "doctor", "nurse", "charge", "records")
    p = _patient(con, pid)
    if when_at <= db.now(con):
        raise ActionError("The appointment must be in the future.")
    clinic = (clinic or "").strip() or "Outpatient clinic"
    cur = con.execute("INSERT INTO appointments(patient_id, when_at, clinic, created_by, created_at) VALUES(?,?,?,?,?)",
                      (pid, db.ts(when_at), clinic, actor["id"], db.now_s(con)))
    aid = cur.lastrowid
    careloop.fulfil(con, "followup", "patients", pid, actor["name"],
                    "Follow-up arranged: %s on %s." % (clinic, db.ts(when_at)[:16]))
    careloop.expect(con, "attendance", pid, "appointments", aid,
                    "Follow-up at %s on %s" % (clinic, db.ts(when_at)[:16]),
                    when_at + dt.timedelta(minutes=ATTEND_GRACE_MIN), actor["name"], ward=p["ward"],
                    parent_id=parent_loop)
    db.audit(con, actor, "schedule_appointment", pid, "%s %s" % (clinic, db.ts(when_at)[:16]))
    return aid


def mark_attended(con, actor, appt_id):
    _need(actor, "doctor", "nurse", "charge", "records")
    a = con.execute("SELECT * FROM appointments WHERE id=?", (appt_id,)).fetchone()
    if not a or a["status"] not in ("scheduled", "missed"):
        raise ActionError("This appointment cannot be marked as attended.")
    con.execute("UPDATE appointments SET status='attended' WHERE id=?", (appt_id,))
    careloop.fulfil(con, "attendance", "appointments", appt_id, actor["name"], "Patient attended.")
    db.audit(con, actor, "appointment_attended", a["patient_id"], "appointment %d" % appt_id)


def record_checkin(con, pid, checkin_id, answer, note=""):
    """The patient answers a recovery check-in. 'worse' raises a concern for the care team."""
    p = _patient(con, pid)
    c = con.execute("SELECT * FROM checkins WHERE id=? AND patient_id=?", (checkin_id, pid)).fetchone()
    if not c:
        raise ActionError("Check-in not found.")
    if c["answered_at"]:
        raise ActionError("You have already answered this check-in.")
    if answer not in ("better", "same", "worse"):
        raise ActionError("Choose Better, Same or Worse.")
    note = (note or "").strip()[:300]
    con.execute("UPDATE checkins SET answered_at=?, answer=?, note=? WHERE id=?", (db.now_s(con), answer, note, checkin_id))
    actor = {"id": None, "name": "Patient " + p["hospital_id"], "role": "patient"}
    db.audit(con, actor, "checkin", pid, answer)
    if answer == "worse":
        careloop.expect(con, "symptom", pid, "checkins", checkin_id,
                        "Patient reports feeling WORSE (%s)%s" % (c["label"], ": " + note if note else ""),
                        db.now(con), actor["name"], owner_user_id=p["discharged_by"], ward=p["ward"])


# ---------------------------------------------------------------- rescheduling a loop

def reschedule_loop(con, user, loop_id, new_time, reason):
    """Move an expectation to a new time. The old loop closes as 'rescheduled' and a new one starts."""
    loop = careloop.get(con, loop_id)
    if loop["status"] not in careloop.ACTIVE:
        raise ActionError("This loop is already closed.")
    if not careloop.can_act(user, loop):
        raise ActionError("This loop belongs to: %s." % careloop.ROLE_LABEL[loop["owner_role"]])
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ActionError("Write why this is being rescheduled (at least 5 characters).")
    if new_time <= db.now(con):
        raise ActionError("The new time must be in the future.")
    note = "Rescheduled to %s. %s" % (db.ts(new_time)[:16], reason)
    careloop._close(con, loop_id, "rescheduled", user["name"], note)
    if loop["kind"] == "attendance":
        a = con.execute("SELECT * FROM appointments WHERE id=?", (loop["ref_id"],)).fetchone()
        con.execute("UPDATE appointments SET status='rescheduled' WHERE id=?", (a["id"],))
        schedule_appointment(con, user, loop["patient_id"], new_time, a["clinic"], parent_loop=loop_id)
        return
    due = new_time
    title = loop["title"]
    if loop["kind"] == "dose":
        con.execute("UPDATE doses SET due_at=?, note=? WHERE id=? AND status='due'",
                    (db.ts(new_time), "Rescheduled: " + reason, loop["ref_id"]))
        due = new_time + dt.timedelta(minutes=DOSE_GRACE_MIN)
        title = re.sub(r"dose due \d\d:\d\d", "dose due " + db.ts(new_time)[11:16], title)
    careloop.expect(con, loop["kind"], loop["patient_id"], loop["ref_table"], loop["ref_id"], title, due,
                    user["name"], owner_user_id=loop["owner_user_id"], ward=loop["ward"], parent_id=loop_id)
    db.audit(con, user, "reschedule_loop", loop["patient_id"], "loop %d: %s" % (loop_id, note))
