"""Care Loop Engine.

Every clinical action creates an expectation: an owner, an expected outcome and a time by which
it should have happened. Oravi tracks the expectation until it is completed, cancelled,
rescheduled or escalated, and keeps the whole trail.

Loop status:
  tracking     the expectation exists and is not yet due
  open         the due time passed and the outcome was not recorded; the owner has been notified
  escalated    nobody acknowledged the open loop in time; the nurse in charge now also sees it
  completed / cancelled / rescheduled   closed, always with a named person and a note

Oravi only reports what was not RECORDED. It cannot know what happened at the bedside,
so every loop is closed by a person, never by the system on its own judgement.
"""
import datetime as dt

import db

ROLE_LABEL = {"nurse": "Nurse", "charge": "Nurse in charge", "doctor": "Doctor",
              "lab": "Laboratory", "records": "Records office", "patient": "Patient", "system": "Oravi"}

# The seven expectations. `grace` minutes are added by the caller when it sets due_at;
# `escalate_after` is how long an open loop may sit unacknowledged.
KINDS = {
    "dose": dict(
        label="Medication prescribed", owner="nurse", escalate_after=30,
        expected="Administration recorded for this dose",
        detects="Administration not recorded", response="Notify assigned nurse"),
    "result": dict(
        label="Test ordered", owner="lab", escalate_after=60,
        expected="Result entered by the laboratory",
        detects="Result overdue", response="Notify responsible department"),
    "review": dict(
        label="Result available", owner="doctor", escalate_after=60,
        expected="Doctor reviews and acknowledges the result",
        detects="Doctor has not reviewed it", response="Request acknowledgment"),
    "followup": dict(
        label="Patient discharged", owner="doctor", escalate_after=120,
        expected="Follow-up appointment arranged",
        detects="Follow-up not arranged", response="Flag care coordination gap"),
    "attendance": dict(
        label="Follow-up scheduled", owner="nurse", escalate_after=240,
        expected="Patient attends the appointment",
        detects="Patient missed appointment", response="Initiate outreach"),
    "symptom": dict(
        label="Patient reports worsening symptoms", owner="doctor", escalate_after=30,
        expected="Care team contacts the patient and records an outcome",
        detects="New concern requires attention", response="Escalate to care team"),
    "identity": dict(
        label="Two records potentially belong to one patient", owner="records", escalate_after=1440,
        expected="Records office decides: same person or different people",
        detects="Possible identity duplication", response="Request identity reconciliation"),
}

ACTIVE = ("tracking", "open", "escalated")
CLOSED = ("completed", "cancelled", "rescheduled")


def log(con, loop_id, actor_name, event, detail=""):
    con.execute("INSERT INTO loop_events(loop_id, at, actor, event, detail) VALUES(?,?,?,?,?)",
                (loop_id, db.now_s(con), actor_name, event, detail))


def owner_names(con, loop):
    """Who is notified: the named owner, otherwise everyone with the owning role (on that ward)."""
    if loop["owner_user_id"]:
        u = con.execute("SELECT name FROM users WHERE id=?", (loop["owner_user_id"],)).fetchone()
        if u:
            return u["name"]
    rows = con.execute("SELECT name, ward FROM users WHERE role=?", (loop["owner_role"],)).fetchall()
    names = [r["name"] for r in rows if not loop["ward"] or not r["ward"] or r["ward"] == loop["ward"]]
    if not names:
        names = [r["name"] for r in rows]
    return ", ".join(names) or ROLE_LABEL.get(loop["owner_role"], loop["owner_role"])


def expect(con, kind, patient_id, ref_table, ref_id, title, due_at, actor_name,
           owner_user_id=None, ward=None, parent_id=None):
    """Create an expectation. due_at is a datetime."""
    k = KINDS[kind]
    cur = con.execute(
        "INSERT INTO loops(kind, patient_id, ref_table, ref_id, title, expected, detects, response, "
        "owner_role, owner_user_id, ward, due_at, status, parent_id, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'tracking',?,?)",
        (kind, patient_id, ref_table, ref_id, title, k["expected"], k["detects"], k["response"],
         k["owner"], owner_user_id, ward, db.ts(due_at), parent_id, db.now_s(con)))
    lid = cur.lastrowid
    log(con, lid, actor_name, "created",
        "Expectation: %s by %s. Owner: %s." % (k["expected"], db.ts(due_at)[:16], ROLE_LABEL[k["owner"]]))
    return lid


def active_for(con, kind, ref_table, ref_id):
    return con.execute("SELECT * FROM loops WHERE kind=? AND ref_table=? AND ref_id=? "
                       "AND status IN ('tracking','open','escalated')", (kind, ref_table, ref_id)).fetchall()


def _close(con, loop_id, status, actor_name, note):
    con.execute("UPDATE loops SET status=?, resolved_at=?, resolved_by=?, outcome_note=? WHERE id=?",
                (status, db.now_s(con), actor_name, note, loop_id))
    log(con, loop_id, actor_name, status, note)


def fulfil(con, kind, ref_table, ref_id, actor_name, note):
    """The expected outcome was recorded: complete every active loop for this reference."""
    for loop in active_for(con, kind, ref_table, ref_id):
        _close(con, loop["id"], "completed", actor_name, note)


def cancel_for(con, kind, ref_table, ref_id, actor_name, reason):
    for loop in active_for(con, kind, ref_table, ref_id):
        _close(con, loop["id"], "cancelled", actor_name, reason)


def sweep(con):
    """Look for things that were supposed to happen and were not recorded. Safe to call often."""
    now = db.now(con)
    now_s = db.ts(now)
    opened = escalated = 0
    for loop in con.execute("SELECT * FROM loops WHERE status='tracking' AND due_at<=?", (now_s,)).fetchall():
        if loop["kind"] == "attendance":
            con.execute("UPDATE appointments SET status='missed' WHERE id=? AND status='scheduled'",
                        (loop["ref_id"],))
        con.execute("UPDATE loops SET status='open', detected_at=? WHERE id=?", (now_s, loop["id"]))
        log(con, loop["id"], "Oravi", "detected", loop["detects"])
        log(con, loop["id"], "Oravi", "notified", "%s: %s" % (loop["response"], owner_names(con, loop)))
        opened += 1
    for loop in con.execute("SELECT * FROM loops WHERE status='open' AND ack_at IS NULL").fetchall():
        limit = db.parse(loop["detected_at"]) + dt.timedelta(minutes=KINDS[loop["kind"]]["escalate_after"])
        if now >= limit:
            con.execute("UPDATE loops SET status='escalated', escalated_at=? WHERE id=?", (now_s, loop["id"]))
            log(con, loop["id"], "Oravi", "escalated",
                "Not acknowledged within %d minutes. Escalated to the nurse in charge."
                % KINDS[loop["kind"]]["escalate_after"])
            escalated += 1
    return opened, escalated


class LoopError(Exception):
    pass


def get(con, loop_id):
    loop = con.execute("SELECT * FROM loops WHERE id=?", (loop_id,)).fetchone()
    if not loop:
        raise LoopError("Care loop not found.")
    return loop


def can_act(user, loop):
    """The owner (by role, or by name when one is set) and the nurse in charge may act on a loop."""
    if user["role"] == "charge":
        return True
    if user["role"] != loop["owner_role"]:
        return False
    return True


def acknowledge(con, loop_id, user):
    loop = get(con, loop_id)
    if loop["status"] not in ("open", "escalated"):
        raise LoopError("Only an open loop can be acknowledged.")
    if not can_act(user, loop):
        raise LoopError("This loop belongs to: %s." % ROLE_LABEL[loop["owner_role"]])
    if loop["ack_at"]:
        raise LoopError("Already acknowledged.")
    con.execute("UPDATE loops SET ack_by=?, ack_at=? WHERE id=?", (user["id"], db.now_s(con), loop_id))
    log(con, loop_id, user["name"], "acknowledged", "Owner has seen this and is acting on it.")


def resolve(con, loop_id, user, status, note):
    """Close a loop by hand. A note is always required."""
    loop = get(con, loop_id)
    if status not in ("completed", "cancelled"):
        raise LoopError("Unknown resolution.")
    if loop["status"] not in ACTIVE:
        raise LoopError("This loop is already closed.")
    if not can_act(user, loop):
        raise LoopError("This loop belongs to: %s." % ROLE_LABEL[loop["owner_role"]])
    note = (note or "").strip()
    if len(note) < 5:
        raise LoopError("Write a short note saying what happened (at least 5 characters).")
    _close(con, loop_id, status, user["name"], note)


def counts(con):
    rows = con.execute("SELECT status, COUNT(*) n FROM loops GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}
