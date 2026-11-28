from datetime import timedelta

import care_loop
from seed import DEMO_NOW


def open_rules(conn):
    return {r["rule"]: r["n"] for r in conn.execute(
        "SELECT rule, COUNT(*) n FROM care_gaps WHERE status!='resolved' GROUP BY rule")}


def test_seed_triggers_all_seven_rules(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    assert set(open_rules(conn)) == set(care_loop.RULES)


def test_rule1_med_not_given_owned_by_nurse(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE ref_key='rx:1'").fetchone()
    assert g["rule"] == "med_not_given" and g["owner_role"] == "nurse" and g["patient_id"] == 1
    # given doses (rx:2 Amlodipine, rx:5 Jane) and future doses do not open gaps
    assert conn.execute("SELECT 1 FROM care_gaps WHERE ref_key IN ('rx:2','rx:4','rx:5','rx:6')").fetchone() is None


def test_rule1_auto_closes_when_administration_recorded(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    conn.execute("INSERT INTO confirmations(id,patient_id,staff_id,method,ok,at) VALUES(99,1,1,'patient_stated',1,'2026-11-29 08:20:00')")
    conn.execute("INSERT INTO med_given(order_id,staff_id,confirmation_id,given_at) VALUES(1,1,99,'2026-11-29 08:20:00')")
    s = care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE ref_key='rx:1'").fetchone()
    assert g["status"] == "resolved" and g["resolution"] == "completed" and s["auto_closed"] >= 1


def test_rule2_result_overdue_lab_owner_and_severity(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='result_overdue'").fetchone()
    assert g["owner_role"] == "lab" and g["patient_id"] == 1
    # 50 min late, grace is expected_minutes, high only after 4 hours
    assert g["severity"] == "medium"


def test_rule3_unreviewed_result_requests_doctor(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='result_unreviewed'").fetchone()
    assert g["owner_role"] == "doctor" and g["patient_id"] == 2 and g["severity"] == "high"


def test_rule4_discharge_without_followup(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='discharge_no_followup'").fetchone()
    assert g["patient_id"] == 42 and g["owner_role"] == "coordinator"
    conn.execute("INSERT INTO followups(patient_id,clinic,scheduled_at,created_at) VALUES(42,'Clinic','2026-12-05 09:00:00','2026-11-29 08:25:00')")
    care_loop.reconcile(conn, DEMO_NOW)
    assert conn.execute("SELECT status FROM care_gaps WHERE id=?", (g["id"],)).fetchone()["status"] == "resolved"


def test_rule5_missed_followup_creates_draft_outreach_only(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='missed_followup'").fetchone()
    assert g["patient_id"] == 43
    o = conn.execute("SELECT * FROM outreach_tasks WHERE gap_id=?", (g["id"],)).fetchone()
    assert o["status"] == "draft_not_sent" and "Lydia" in o["message_preview"]
    care_loop.reconcile(conn, DEMO_NOW)
    assert conn.execute("SELECT COUNT(*) FROM outreach_tasks").fetchone()[0] == 1


def test_rule6_worsening_checkin_escalates_to_care_team(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='worsening_checkin'").fetchone()
    assert g["patient_id"] == 44 and g["severity"] == "high" and g["owner_role"] == "doctor"
    assert conn.execute("SELECT COUNT(*) FROM care_gaps WHERE rule='worsening_checkin'").fetchone()[0] == 1


def test_rule7_duplicates_flagged_never_merged_and_hero_not_duplicate(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gaps = conn.execute("SELECT * FROM care_gaps WHERE rule='duplicate_identity'").fetchall()
    assert len(gaps) == 8
    keys = {g["ref_key"] for g in gaps}
    assert "pair:1-2" not in keys  # hero pair is a look-alike, not a duplicate
    assert "pair:39-40" in keys
    assert conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 44  # nothing merged
    # Frozen flags table also has the planted duplicates
    assert conn.execute("SELECT COUNT(*) FROM flags WHERE kind='POSSIBLE_DUPLICATE' AND status='open'").fetchone()[0] >= 8


def test_derive_is_pure(conn):
    snap = care_loop.load_snapshot(conn)
    a = care_loop.derive(snap, DEMO_NOW)
    b = care_loop.derive(snap, DEMO_NOW)
    assert a == b
    assert conn.execute("SELECT COUNT(*) FROM care_gaps").fetchone()[0] == 0


USER = {"id": 1, "name": "Nurse Wairimu", "role": "nurse", "source": "staff"}


def test_actions_require_confirmation_and_note(conn):
    import pytest
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE ref_key='rx:1'").fetchone()[0]
    with pytest.raises(care_loop.ActionError):
        care_loop.act(conn, gid, "acknowledge", USER, DEMO_NOW, confirmed=False)
    with pytest.raises(care_loop.ActionError):
        care_loop.act(conn, gid, "resolve", USER, DEMO_NOW, outcome="completed", note="", confirmed=True)
    care_loop.act(conn, gid, "resolve", USER, DEMO_NOW, outcome="cancelled", note="Dose withheld per doctor.", confirmed=True)
    g = conn.execute("SELECT * FROM care_gaps WHERE id=?", (gid,)).fetchone()
    assert g["status"] == "resolved" and g["resolution"] == "cancelled" and g["updated_by"] == "Nurse Wairimu"
    assert conn.execute("SELECT 1 FROM audit WHERE action='gap_resolve'").fetchone()


def test_role_cannot_act_on_other_owner_gap(conn):
    import pytest
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE rule='result_overdue'").fetchone()[0]
    with pytest.raises(care_loop.ActionError):
        care_loop.act(conn, gid, "acknowledge", USER, DEMO_NOW, confirmed=True)


def test_reschedule_then_reopen_after_due(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE ref_key='rx:1'").fetchone()[0]
    care_loop.act(conn, gid, "reschedule", USER, DEMO_NOW, new_due="2026-11-29 10:00:00", confirmed=True)
    care_loop.reconcile(conn, DEMO_NOW)
    assert conn.execute("SELECT status FROM care_gaps WHERE id=?", (gid,)).fetchone()[0] == "rescheduled"
    care_loop.reconcile(conn, DEMO_NOW + timedelta(hours=2))
    assert conn.execute("SELECT status FROM care_gaps WHERE id=?", (gid,)).fetchone()[0] == "open"


def test_escalate_moves_to_doctor_high(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE ref_key='rx:3'").fetchone()[0]
    care_loop.act(conn, gid, "escalate", USER, DEMO_NOW, note="Patient refusing", confirmed=True)
    g = conn.execute("SELECT * FROM care_gaps WHERE id=?", (gid,)).fetchone()
    assert g["status"] == "escalated" and g["owner_role"] == "doctor" and g["severity"] == "high"
