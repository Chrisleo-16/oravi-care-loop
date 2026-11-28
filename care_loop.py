"""Care Loop Engine: a self-reconciling care journey.

Every clinical action creates an expectation (owner, due time, status).
`derive()` is a pure function: given a snapshot of the records and a
`now`, it returns the expectations and the breached ones (care gaps).
`apply()` writes them to SQLite, auto-closes gaps whose expectation was
met, upserts frozen `flags` for possible duplicates, and audits every change.
"""
from datetime import timedelta

from db import parse, fmt, audit, display_name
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
    q = lambda sql, *a: [dict(r) for r in conn.execute(sql, a).fetchall()]
    return {
        "patients": q("SELECT * FROM patients"),
        "admissions": q("SELECT * FROM admissions"),
        "med_orders": q("SELECT * FROM med_orders"),
        "med_given": q("SELECT * FROM med_given"),
        "tests": q("SELECT * FROM tests"),
        "test_results": q("SELECT * FROM test_results"),
        "test_reviews": q("SELECT * FROM test_reviews"),
        "followups": q("SELECT * FROM followups"),
        "checkins": q("SELECT * FROM checkins"),
        "flags": q("SELECT * FROM flags"),
    }


def _exp(ref, kind, pid, role, staff, due, status):
    return {"ref_key": ref, "kind": kind, "patient_id": pid, "owner_role": role,
            "owner_staff_id": staff, "due_at": fmt(due) if due else None, "status": status}


def _gap(rule, exp, severity, title, detail):
    return {"rule": rule, "ref_key": exp["ref_key"], "patient_id": exp["patient_id"],
            "owner_role": exp["owner_role"], "owner_staff_id": exp["owner_staff_id"],
            "severity": severity, "title": title, "detail": detail, "due_at": exp["due_at"]}


def _test_due(t):
    return parse(t["ordered_at"]) + timedelta(minutes=int(t["expected_minutes"]))


def derive(snap, now):
    """Pure function. Returns (expectations, gaps). Does not write flags; apply() does."""
    exps, gaps = [], []
    pts = {p["id"]: p for p in snap["patients"]}
    given = {g["order_id"] for g in snap["med_given"]}
    results = {r["test_id"]: r for r in snap["test_results"]}
    reviews = {r["test_id"]: r for r in snap["test_reviews"]}
    flags_by_pair = {(f["patient_a"], f["patient_b"]): f for f in snap["flags"]}
    adms_by_p = {}
    for a in snap["admissions"]:
        adms_by_p.setdefault(a["patient_id"], []).append(a)

    # 1. Medication ordered -> administration recorded
    for rx in snap["med_orders"]:
        if not rx.get("next_due"):
            continue
        due = parse(rx["next_due"]) + MED_GRACE
        status = "met" if rx["id"] in given else "open"
        e = _exp(f"rx:{rx['id']}", "administration", rx["patient_id"], "nurse", None, due, status)
        exps.append(e)
        if status == "open" and now > due:
            gaps.append(_gap("med_not_given", e, "high",
                             f"{rx['drug']} {rx['dose']} {rx['route']} not recorded",
                             f"Due {rx['next_due']}. No administration recorded. Notify the assigned nurse."))

    # 2. Test ordered -> result returned
    for t in snap["tests"]:
        due = _test_due(t)
        status = "met" if t["status"] in ("ready", "released") or t["id"] in results else "open"
        e = _exp(f"order:{t['id']}", "result", t["patient_id"], "lab", None, due, status)
        exps.append(e)
        if status == "open" and now > due:
            sev = "high" if now - due > LAB_LATE_HIGH else "medium"
            gaps.append(_gap("result_overdue", e, sev, f"{t['name']} result overdue",
                             f"Ordered {t['ordered_at']}, expected after {t['expected_minutes']} minutes. "
                             "Notify the laboratory."))

    # 3. Result available -> doctor review
    for t in snap["tests"]:
        res = results.get(t["id"])
        available = t["status"] in ("ready", "released") or res is not None
        if not available:
            continue
        abnormal = bool(res and res["flag"] == "abnormal")
        resulted_at = (res["resulted_at"] if res else t["updated_at"])
        due = parse(resulted_at) + (REVIEW_ABNORMAL if abnormal else REVIEW_NORMAL)
        reviewed = t["id"] in reviews or t["status"] == "released"
        status = "met" if reviewed else "open"
        e = _exp(f"result:{t['id']}", "review", t["patient_id"], "doctor", None, due, status)
        exps.append(e)
        if status == "open" and now > due:
            gaps.append(_gap("result_unreviewed", e, "high" if abnormal else "medium",
                             f"{t['name']} result not reviewed" + (" (abnormal flag)" if abnormal else ""),
                             f"Result available since {resulted_at}. Request acknowledgment from the ordering doctor."))

    # 4. Patient discharged -> follow-up arranged
    for pid, adms in adms_by_p.items():
        opens = [a for a in adms if not a["discharged_at"]]
        closed = [a for a in adms if a["discharged_at"]]
        if opens or not closed:
            continue
        latest = max(closed, key=lambda a: a["discharged_at"])
        d = parse(latest["discharged_at"])
        due = d + FOLLOWUP_ARRANGE
        arranged = any(f["patient_id"] == pid and f["status"] != "cancelled"
                       and parse(f["created_at"]) >= d - timedelta(days=1) for f in snap["followups"])
        e = _exp(f"discharge:{pid}:{latest['discharged_at']}", "followup_arranged", pid, "coordinator", None,
                 due, "met" if arranged else "open")
        exps.append(e)
        if not arranged and now > due:
            gaps.append(_gap("discharge_no_followup", e, "medium", "Discharged without a follow-up",
                             f"Discharged {latest['discharged_at']}. No follow-up appointment arranged. Care coordination gap."))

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

    # 7. Possible duplicate identity -> reconciliation (flag only, never merge)
    reviewed = {k: f for k, f in flags_by_pair.items() if f["status"] != "open"}
    for m in matching.possible_duplicates(snap["patients"]):
        lo, hi = m.a_id, m.b_id
        flag = flags_by_pair.get((lo, hi))
        done = flag is not None and flag["status"] != "open"
        e = _exp(f"pair:{lo}-{hi}", "identity_reconciliation", lo, "records", None, now,
                 "met" if done else "open")
        exps.append(e)
        if not done:
            na = display_name(pts[lo]) if lo in pts else str(lo)
            # Use hospital_id in the title when present.
            ida = pts[lo].get("hospital_id", lo) if lo in pts else lo
            idb = pts[hi].get("hospital_id", hi) if hi in pts else hi
            gaps.append(_gap("duplicate_identity", e, "medium",
                             f"Possible duplicate: {ida} and {idb}",
                             f"Match score {m.score:.2f}: {', '.join(m.reasons)}. "
                             "Records are never merged automatically; records staff must reconcile."))
    return exps, gaps


def outreach_preview(patient, followup_detail):
    first = patient.get("first_name") or display_name(patient).split()[0]
    return (f"Hello {first}, this is the clinic. We missed you at your follow-up appointment. "
            "Please call the clinic to book a new time. This message contains no medical details.")


def _upsert_flags(conn, snap, now, ts):
    """Write matcher output into the frozen flags table. Never overwrite a reviewed flag."""
    existing = {(f["patient_a"], f["patient_b"]): f for f in snap["flags"]}
    for m in matching.all_pairs(snap["patients"]):
        key = (m.a_id, m.b_id)
        if key in existing:
            continue
        conn.execute(
            "INSERT INTO flags(patient_a,patient_b,kind,score,reasons,status) VALUES(?,?,?,?,?,'open')",
            (m.a_id, m.b_id, m.kind, m.score, "; ".join(m.reasons)))


def apply(conn, exps, gaps, now, snap=None):
    ts = fmt(now)
    summary = {"opened": 0, "updated": 0, "auto_closed": 0, "reopened": 0}
    if snap is None:
        snap = load_snapshot(conn)
    _upsert_flags(conn, snap, now, ts)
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
            audit(conn, None, "gap_opened", g["patient_id"], f"{g['rule']} {g['ref_key']}", at=ts)
            if g["rule"] == "missed_followup":
                p = conn.execute("SELECT * FROM patients WHERE id=?", (g["patient_id"],)).fetchone()
                conn.execute("INSERT INTO outreach_tasks(gap_id,patient_id,message_preview,created_at) VALUES(?,?,?,?)",
                             (cur.lastrowid, g["patient_id"], outreach_preview(dict(p), g["detail"]), ts))
        elif row["status"] in ACTIVE:
            if row["status"] == "rescheduled" and row["due_at"] and parse(row["due_at"]) < now:
                conn.execute("UPDATE care_gaps SET status='open', updated_at=?, updated_by='system' WHERE id=?",
                             (ts, row["id"]))
                summary["reopened"] += 1
                audit(conn, None, "gap_reopened", row["patient_id"],
                      f"gap {row['id']} passed rescheduled time", at=ts)
            elif row["status"] != "escalated" and row["severity"] != g["severity"]:
                conn.execute("UPDATE care_gaps SET severity=?, updated_at=? WHERE id=?", (g["severity"], ts, row["id"]))
                summary["updated"] += 1
    status_by_ref = {e["ref_key"]: e["status"] for e in exps}
    for row in conn.execute(f"SELECT * FROM care_gaps WHERE status IN {ACTIVE}").fetchall():
        if (row["rule"], row["ref_key"]) in derived:
            continue
        outcome = "cancelled" if status_by_ref.get(row["ref_key"]) == "cancelled" else "completed"
        conn.execute("UPDATE care_gaps SET status='resolved', resolution=?, resolution_note=?, updated_at=?, "
                     "updated_by='system' WHERE id=?",
                     (outcome, "Expectation met in the record; closed by the reconciler.", ts, row["id"]))
        summary["auto_closed"] += 1
        audit(conn, None, "gap_auto_closed", row["patient_id"], f"gap {row['id']} {outcome}", at=ts)
    conn.commit()
    return summary


def reconcile(conn, now):
    snap = load_snapshot(conn)
    exps, gaps = derive(snap, now)
    s = apply(conn, exps, gaps, now, snap=snap)
    s["active_gaps"] = len(gaps)
    return s


ACTIONS = ("acknowledge", "resolve", "reschedule", "escalate")


class ActionError(ValueError):
    pass


def can_act(role, gap):
    return role in (gap["owner_role"], "doctor", "coordinator") and role != "patient"


def _actor(user):
    # Frozen audit.staff_id only accepts rows from staff. Extra roles go in detail.
    return user["id"] if user.get("source") == "staff" else None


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
                     (ts, user["name"], gap_id))
    elif action == "resolve":
        if outcome not in ("completed", "cancelled"):
            raise ActionError("Choose an outcome: completed or cancelled.")
        if not note.strip():
            raise ActionError("An outcome note is required to resolve a gap.")
        conn.execute("UPDATE care_gaps SET status='resolved', resolution=?, resolution_note=?, updated_at=?, "
                     "updated_by=? WHERE id=?", (outcome, note.strip(), ts, user["name"], gap_id))
        if gap["rule"] == "worsening_checkin":
            cid = int(gap["ref_key"].split(":")[1])
            conn.execute("UPDATE checkins SET handled_at=?, handled_by=? WHERE id=?", (ts, user["id"], cid))
        if gap["rule"] == "duplicate_identity" and gap["ref_key"].startswith("pair:"):
            # shortcut: Care Loop resolve writes flags.status; use /records/flags in oravi-app for the side-by-side review.
            _, pair = gap["ref_key"].split(":", 1)
            a, b = pair.split("-")
            new_status = "escalated" if outcome == "completed" else "not_same"
            conn.execute("UPDATE flags SET status=?, reviewed_by=?, reviewed_at=? WHERE patient_a=? AND patient_b=?",
                         (new_status, _actor(user), ts, int(a), int(b)))
            audit(conn, _actor(user), "flag_review", gap["patient_id"],
                  f"flags {a}-{b} -> {new_status}", at=ts)
    elif action == "reschedule":
        if not new_due or parse(new_due) is None or parse(new_due) <= now:
            raise ActionError("Choose a new due time in the future.")
        conn.execute("UPDATE care_gaps SET status='rescheduled', due_at=?, resolution_note=?, updated_at=?, "
                     "updated_by=? WHERE id=?", (fmt(parse(new_due)), note.strip(), ts, user["name"], gap_id))
    elif action == "escalate":
        conn.execute("UPDATE care_gaps SET status='escalated', severity='high', owner_role='doctor', "
                     "resolution_note=?, updated_at=?, updated_by=? WHERE id=?",
                     (note.strip(), ts, user["name"], gap_id))
    detail = f"gap {gap_id} {gap['rule']} actor={user['name']}"
    if outcome:
        detail += f" outcome={outcome}"
    if note.strip():
        detail += f" note={note.strip()}"
    audit(conn, _actor(user), f"gap_{action}", gap["patient_id"], detail, at=ts)
    conn.commit()
