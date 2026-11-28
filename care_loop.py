"""Care Loop Engine: a self-reconciling care journey.

Every clinical action creates an expectation (owner, due time, status).
`derive()` is a pure function: given a snapshot of the records and a
`now`, it returns the expectations and the breached ones (care gaps).
`apply()` writes them to SQLite, auto-closes gaps whose expectation was
met, and audits every change. Staff resolve the rest by hand.
"""
from datetime import timedelta

from db import parse, fmt, audit
import matching

RULES = {
    "med_not_given": {"expected": "Medication prescribed", "detects": "Administration not recorded",
                      "response": "Notify assigned nurse", "owner": "nurse"},
    "result_overdue": {"expected": "Test ordered", "detects": "Result overdue",
                       "response": "Notify responsible department (lab)", "owner": "lab"},
    "result_unreviewed": {"expected": "Result available", "detects": "Doctor has not reviewed it",
                          "response": "Request acknowledgment", "owner": "doctor"},
    "discharge_no_followup": {"expected": "Patient discharged", "detects": "Follow-up not arranged",
                              "response": "Flag care coordination gap", "owner": "coordinator"},
    "missed_followup": {"expected": "Follow-up scheduled", "detects": "Patient missed appointment",
                        "response": "Initiate outreach (draft only)", "owner": "coordinator"},
    "worsening_checkin": {"expected": "Post-discharge check-in", "detects": "Patient reports worsening symptoms",
                          "response": "Escalate to care team", "owner": "doctor"},
    "duplicate_identity": {"expected": "One person, one record", "detects": "Two records may be one patient",
                           "response": "Request identity reconciliation (never merge)", "owner": "records"},
}

# Demo timing rules. These are placeholders and need clinical sign-off.
MED_GRACE = timedelta(minutes=60)
LAB_LATE_HIGH = timedelta(hours=4)
REVIEW_NORMAL = timedelta(hours=2)
REVIEW_ABNORMAL = timedelta(minutes=30)
FOLLOWUP_ARRANGE = timedelta(hours=4)
ATTEND_GRACE = timedelta(hours=2)

ACTIVE = ("open", "acknowledged", "rescheduled", "escalated")


def load_snapshot(conn):
    q = lambda sql: [dict(r) for r in conn.execute(sql).fetchall()]
    return {
        "patients": q("SELECT * FROM patients"),
        "prescriptions": q("SELECT * FROM prescriptions"),
        "administrations": q("SELECT * FROM administrations"),
        "lab_orders": q("SELECT * FROM lab_orders"),
        "lab_results": q("SELECT * FROM lab_results"),
        "followups": q("SELECT * FROM followups"),
        "checkins": q("SELECT * FROM checkins"),
    }


def _exp(ref, kind, pid, role, staff, due, status):
    return {"ref_key": ref, "kind": kind, "patient_id": pid, "owner_role": role,
            "owner_staff_id": staff, "due_at": fmt(due) if due else None, "status": status}


def _gap(rule, exp, severity, title, detail):
    return {"rule": rule, "ref_key": exp["ref_key"], "patient_id": exp["patient_id"],
            "owner_role": exp["owner_role"], "owner_staff_id": exp["owner_staff_id"],
            "severity": severity, "title": title, "detail": detail, "due_at": exp["due_at"]}


def derive(snap, now):
    """Pure function. Returns (expectations, gaps)."""
    exps, gaps = [], []
    pts = {p["id"]: p for p in snap["patients"]}
    given = {a["prescription_id"] for a in snap["administrations"]}
    orders = {o["id"]: o for o in snap["lab_orders"]}

    # 1. Medication prescribed -> administration recorded
    for rx in snap["prescriptions"]:
        due = parse(rx["scheduled_at"]) + MED_GRACE
        status = "met" if rx["id"] in given else ("cancelled" if rx["status"] == "stopped" else "open")
        e = _exp(f"rx:{rx['id']}", "administration", rx["patient_id"], "nurse", rx["assigned_nurse_id"], due, status)
        exps.append(e)
        if status == "open" and now > due:
            gaps.append(_gap("med_not_given", e, "high",
                             f"{rx['drug']} {rx['dose']} {rx['route']} not recorded",
                             f"Scheduled {rx['scheduled_at']}. No administration recorded. Notify the assigned nurse."))

    # 2. Test ordered -> result returned
    for o in snap["lab_orders"]:
        due = parse(o["due_at"])
        status = {"resulted": "met", "cancelled": "cancelled"}.get(o["status"], "open")
        e = _exp(f"order:{o['id']}", "result", o["patient_id"], "lab", None, due, status)
        exps.append(e)
        if status == "open" and now > due:
            sev = "high" if now - due > LAB_LATE_HIGH else "medium"
            gaps.append(_gap("result_overdue", e, sev, f"{o['test_name']} result overdue",
                             f"Ordered {o['ordered_at']}, expected by {o['due_at']}. Notify the laboratory."))

    # 3. Result available -> doctor review
    for r in snap["lab_results"]:
        o = orders.get(r["order_id"])
        if not o:
            continue
        abnormal = r["flag"] == "abnormal"
        due = parse(r["resulted_at"]) + (REVIEW_ABNORMAL if abnormal else REVIEW_NORMAL)
        status = "met" if r["reviewed_at"] else "open"
        e = _exp(f"result:{r['id']}", "review", o["patient_id"], "doctor", o["ordered_by"], due, status)
        exps.append(e)
        if status == "open" and now > due:
            gaps.append(_gap("result_unreviewed", e, "high" if abnormal else "medium",
                             f"{o['test_name']} result not reviewed" + (" (abnormal flag)" if abnormal else ""),
                             f"Result available since {r['resulted_at']}. Request acknowledgment from the ordering doctor."))

    # 4. Patient discharged -> follow-up arranged
    for p in snap["patients"]:
        if p["care_stage"] != "discharged" or not p["discharged_at"]:
            continue
        d = parse(p["discharged_at"])
        due = d + FOLLOWUP_ARRANGE
        arranged = any(f["patient_id"] == p["id"] and f["status"] != "cancelled"
                       and parse(f["created_at"]) >= d - timedelta(days=1) for f in snap["followups"])
        e = _exp(f"discharge:{p['id']}:{p['discharged_at']}", "followup_arranged", p["id"], "coordinator", None,
                 due, "met" if arranged else "open")
        exps.append(e)
        if not arranged and now > due:
            gaps.append(_gap("discharge_no_followup", e, "medium", "Discharged without a follow-up",
                             f"Discharged {p['discharged_at']}. No follow-up appointment arranged. Care coordination gap."))

    # 5. Follow-up scheduled -> patient attended
    for f in snap["followups"]:
        due = parse(f["scheduled_at"]) + ATTEND_GRACE
        status = {"attended": "met", "cancelled": "cancelled"}.get(f["status"], "open")
        e = _exp(f"followup:{f['id']}", "attendance", f["patient_id"], "coordinator", None, due, status)
        exps.append(e)
        if status == "open" and (f["status"] == "missed" or now > due):
            gaps.append(_gap("missed_followup", e, "medium", f"Missed follow-up at {f['clinic']}",
                             f"Appointment {f['scheduled_at']} not attended. Outreach drafted; nothing is sent automatically."))

    # 6. Worsening check-in -> care team review
    for c in snap["checkins"]:
        if c["feeling"] != "worse":
            continue
        due = parse(c["created_at"])
        e = _exp(f"checkin:{c['id']}", "clinical_review", c["patient_id"], "doctor", None, due,
                 "met" if c["handled_at"] else "open")
        exps.append(e)
        if not c["handled_at"] and now >= due:
            note = f" Patient note: \"{c['note']}\"" if c["note"] else ""
            gaps.append(_gap("worsening_checkin", e, "high", "Patient reports feeling worse",
                             f"Check-in at {c['created_at']}.{note} Escalate to the care team."))

    # 7. Possible duplicate identity -> reconciliation (flag only)
    for a, b, s, reasons in matching.possible_duplicates(snap["patients"]):
        lo, hi = sorted((a["id"], b["id"]))
        e = _exp(f"pair:{lo}-{hi}", "identity_reconciliation", lo, "records", None, now, "open")
        exps.append(e)
        gaps.append(_gap("duplicate_identity", e, "medium",
                         f"Possible duplicate: {pts[lo]['mrn']} and {pts[hi]['mrn']}",
                         f"Match score {s}: {', '.join(reasons)}. Records are never merged automatically; "
                         "records staff must reconcile."))
    return exps, gaps


def outreach_preview(patient, followup_detail):
    first = patient["full_name"].split()[0]
    return (f"Hello {first}, this is the clinic. We missed you at your follow-up appointment. "
            "Please call the clinic to book a new time. This message contains no medical details.")


def apply(conn, exps, gaps, now):
    ts = fmt(now)
    summary = {"opened": 0, "updated": 0, "auto_closed": 0, "reopened": 0}
    for e in exps:
        conn.execute(
            "INSERT INTO expectations(ref_key,kind,patient_id,owner_role,owner_staff_id,due_at,status,updated_at) "
            "VALUES(:ref_key,:kind,:patient_id,:owner_role,:owner_staff_id,:due_at,:status,:ts) "
            "ON CONFLICT(ref_key) DO UPDATE SET status=excluded.status, due_at=excluded.due_at, updated_at=excluded.updated_at",
            {**e, "ts": ts})
    derived = {(g["rule"], g["ref_key"]) for g in gaps}
    for g in gaps:
        row = conn.execute("SELECT * FROM care_gaps WHERE rule=? AND ref_key=?", (g["rule"], g["ref_key"])).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO care_gaps(rule,ref_key,patient_id,owner_role,owner_staff_id,severity,title,detail,"
                "opened_at,due_at,status,updated_at,updated_by) VALUES(?,?,?,?,?,?,?,?,?,?,'open',?,'system')",
                (g["rule"], g["ref_key"], g["patient_id"], g["owner_role"], g["owner_staff_id"], g["severity"],
                 g["title"], g["detail"], ts, g["due_at"], ts))
            summary["opened"] += 1
            audit(conn, "system", "reconciler", "gap_opened", g["patient_id"], f"{g['rule']} {g['ref_key']}", at=ts)
            if g["rule"] == "missed_followup":
                p = conn.execute("SELECT * FROM patients WHERE id=?", (g["patient_id"],)).fetchone()
                conn.execute("INSERT INTO outreach_tasks(gap_id,patient_id,message_preview,created_at) VALUES(?,?,?,?)",
                             (cur.lastrowid, g["patient_id"], outreach_preview(dict(p), g["detail"]), ts))
        elif row["status"] in ACTIVE:
            if row["status"] == "rescheduled" and row["due_at"] and parse(row["due_at"]) < now:
                conn.execute("UPDATE care_gaps SET status='open', updated_at=?, updated_by='system' WHERE id=?",
                             (ts, row["id"]))
                summary["reopened"] += 1
                audit(conn, "system", "reconciler", "gap_reopened", row["patient_id"],
                      f"gap {row['id']} passed rescheduled time", at=ts)
            elif row["status"] != "escalated" and row["severity"] != g["severity"]:
                conn.execute("UPDATE care_gaps SET severity=?, updated_at=? WHERE id=?", (g["severity"], ts, row["id"]))
                summary["updated"] += 1
    # Auto-close gaps whose expectation has since been met or cancelled.
    status_by_ref = {e["ref_key"]: e["status"] for e in exps}
    for row in conn.execute(f"SELECT * FROM care_gaps WHERE status IN {ACTIVE}").fetchall():
        if (row["rule"], row["ref_key"]) in derived:
            continue
        outcome = "cancelled" if status_by_ref.get(row["ref_key"]) == "cancelled" else "completed"
        conn.execute("UPDATE care_gaps SET status='resolved', resolution=?, resolution_note=?, updated_at=?, "
                     "updated_by='system' WHERE id=?",
                     (outcome, "Expectation met in the record; closed by the reconciler.", ts, row["id"]))
        summary["auto_closed"] += 1
        audit(conn, "system", "reconciler", "gap_auto_closed", row["patient_id"], f"gap {row['id']} {outcome}", at=ts)
    conn.commit()
    return summary


def reconcile(conn, now):
    exps, gaps = derive(load_snapshot(conn), now)
    s = apply(conn, exps, gaps, now)
    s["active_gaps"] = len(gaps)
    return s


# ----- staff actions on a gap -----
ACTIONS = ("acknowledge", "resolve", "reschedule", "escalate")


class ActionError(ValueError):
    pass


def can_act(role, gap):
    return role in (gap["owner_role"], "doctor", "coordinator") and role != "patient"


def act(conn, gap_id, action, user, now, note="", outcome=None, new_due=None, confirmed=False):
    gap = conn.execute("SELECT * FROM care_gaps WHERE id=?", (gap_id,)).fetchone()
    if gap is None:
        raise ActionError("Gap not found.")
    if not confirmed:
        raise ActionError("Please confirm the action before saving.")
    if action not in ACTIONS:
        raise ActionError("Unknown action.")
    if not can_act(user["role"], gap):
        raise ActionError("Your role cannot act on this gap.")
    if gap["status"] == "resolved":
        raise ActionError("This gap is already resolved.")
    ts = fmt(now)
    if action == "acknowledge":
        conn.execute("UPDATE care_gaps SET status='acknowledged', updated_at=?, updated_by=? WHERE id=?",
                     (ts, user["username"], gap_id))
    elif action == "resolve":
        if outcome not in ("completed", "cancelled"):
            raise ActionError("Choose an outcome: completed or cancelled.")
        if not note.strip():
            raise ActionError("An outcome note is required to resolve a gap.")
        conn.execute("UPDATE care_gaps SET status='resolved', resolution=?, resolution_note=?, updated_at=?, "
                     "updated_by=? WHERE id=?", (outcome, note.strip(), ts, user["username"], gap_id))
        if gap["rule"] == "worsening_checkin":
            cid = int(gap["ref_key"].split(":")[1])
            conn.execute("UPDATE checkins SET handled_at=?, handled_by=? WHERE id=?", (ts, user["id"], cid))
    elif action == "reschedule":
        if not new_due or parse(new_due) is None or parse(new_due) <= now:
            raise ActionError("Choose a new due time in the future.")
        conn.execute("UPDATE care_gaps SET status='rescheduled', due_at=?, resolution_note=?, updated_at=?, "
                     "updated_by=? WHERE id=?", (new_due, note.strip(), ts, user["username"], gap_id))
    elif action == "escalate":
        conn.execute("UPDATE care_gaps SET status='escalated', severity='high', owner_role='doctor', "
                     "resolution_note=?, updated_at=?, updated_by=? WHERE id=?",
                     (note.strip(), ts, user["username"], gap_id))
    audit(conn, user["username"], user["role"], f"gap_{action}", gap["patient_id"],
          f"gap {gap_id} {gap['rule']}" + (f" outcome={outcome}" if outcome else "") + (f" note={note.strip()}" if note.strip() else ""),
          at=ts)
    conn.commit()
