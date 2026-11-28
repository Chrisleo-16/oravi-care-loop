from datetime import timedelta

import care_loop
import db
from seed import DEMO_NOW


def open_rules(conn):
    return {r["rule"]: r["n"] for r in conn.execute(
        "SELECT rule, COUNT(*) n FROM care_gaps WHERE status!='resolved' GROUP BY rule")}


def test_seed_triggers_all_seven_rules(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    assert set(open_rules(conn)) == set(care_loop.RULES)


def test_rule1_med_not_given_owned_by_assigned_nurse(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE ref_key='rx:2'").fetchone()
    assert g["rule"] == "med_not_given" and g["owner_role"] == "nurse" and g["owner_staff_id"] == 1
    # administered dose (rx:1) and future dose (rx:4) do not open gaps
    assert conn.execute("SELECT 1 FROM care_gaps WHERE ref_key IN ('rx:1','rx:4')").fetchone() is None


def test_rule1_auto_closes_when_administration_recorded(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    conn.execute("INSERT INTO administrations(prescription_id,administered_at,staff_id) VALUES(2,'2026-11-29 08:20',1)")
    s = care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE ref_key='rx:2'").fetchone()
    assert g["status"] == "resolved" and g["resolution"] == "completed" and s["auto_closed"] >= 1


def test_rule2_result_overdue_lab_owner_and_severity(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='result_overdue'").fetchone()
    assert g["owner_role"] == "lab" and g["severity"] == "high"  # 4.5 hours late


def test_rule3_unreviewed_result_requests_doctor(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='result_unreviewed'").fetchone()
    assert g["owner_role"] == "doctor" and g["owner_staff_id"] == 2 and g["severity"] == "high"


def test_rule4_discharge_without_followup(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='discharge_no_followup'").fetchone()
    assert g["patient_id"] == 4 and g["owner_role"] == "coordinator"
    conn.execute("INSERT INTO followups(patient_id,clinic,scheduled_at,created_at) VALUES(4,'Clinic','2026-12-05 09:00','2026-11-29 08:25')")
    care_loop.reconcile(conn, DEMO_NOW)
    assert conn.execute("SELECT status FROM care_gaps WHERE id=?", (g["id"],)).fetchone()["status"] == "resolved"


def test_rule5_missed_followup_creates_draft_outreach_only(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='missed_followup'").fetchone()
    assert g["patient_id"] == 5
    o = conn.execute("SELECT * FROM outreach_tasks WHERE gap_id=?", (g["id"],)).fetchone()
    assert o["status"] == "draft_not_sent" and "Grace" in o["message_preview"]
    # reconciling again does not duplicate outreach
    care_loop.reconcile(conn, DEMO_NOW)
    assert conn.execute("SELECT COUNT(*) FROM outreach_tasks").fetchone()[0] == 1


def test_rule6_worsening_checkin_escalates_to_care_team(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    g = conn.execute("SELECT * FROM care_gaps WHERE rule='worsening_checkin'").fetchone()
    assert g["patient_id"] == 6 and g["severity"] == "high" and g["owner_role"] == "doctor"
    # 'same' check-ins do not open gaps
    assert conn.execute("SELECT COUNT(*) FROM care_gaps WHERE rule='worsening_checkin'").fetchone()[0] == 1


def test_rule7_duplicate_flagged_never_merged_and_marys_not_flagged(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gaps = conn.execute("SELECT * FROM care_gaps WHERE rule='duplicate_identity'").fetchall()
    assert [g["ref_key"] for g in gaps] == ["pair:7-8"]
    assert conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 8  # nothing merged


def test_derive_is_pure(conn):
    snap = care_loop.load_snapshot(conn)
    a = care_loop.derive(snap, DEMO_NOW)
    b = care_loop.derive(snap, DEMO_NOW)
    assert a == b
    assert conn.execute("SELECT COUNT(*) FROM care_gaps").fetchone()[0] == 0



USER = {"id": 1, "username": "nurse.akinyi", "role": "nurse"}


def test_actions_require_confirmation_and_note(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE ref_key='rx:2'").fetchone()[0]
    import pytest
    with pytest.raises(care_loop.ActionError):
        care_loop.act(conn, gid, "acknowledge", USER, DEMO_NOW, confirmed=False)
    with pytest.raises(care_loop.ActionError):
        care_loop.act(conn, gid, "resolve", USER, DEMO_NOW, outcome="completed", note="", confirmed=True)
    care_loop.act(conn, gid, "resolve", USER, DEMO_NOW, outcome="cancelled", note="Dose withheld per doctor.", confirmed=True)
    g = conn.execute("SELECT * FROM care_gaps WHERE id=?", (gid,)).fetchone()
    assert g["status"] == "resolved" and g["resolution"] == "cancelled" and g["updated_by"] == "nurse.akinyi"
    assert conn.execute("SELECT 1 FROM audit_log WHERE action='gap_resolve'").fetchone()


def test_role_cannot_act_on_other_owner_gap(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE rule='result_overdue'").fetchone()[0]
    import pytest
    with pytest.raises(care_loop.ActionError):
        care_loop.act(conn, gid, "acknowledge", USER, DEMO_NOW, confirmed=True)


def test_reschedule_then_reopen_after_due(conn):
    care_loop.reconcile(conn, DEMO_NOW)
    gid = conn.execute("SELECT id FROM care_gaps WHERE ref_key='rx:2'").fetchone()[0]
    care_loop.act(conn, gid, "reschedule", USER, DEMO_NOW, new_due="2026-11-29 10:00", confirmed=True)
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
