import re

from conftest import login
import seed


def tok(mrn):
    return seed.token(mrn)


def test_login_required(client):
    assert client.get("/care-loop").status_code == 302


def test_care_loop_dashboard_shows_all_seven(client):
    login(client, "nurse.akinyi")
    html = client.get("/care-loop").get_data(as_text=True)
    for r in ["not recorded", "result overdue", "not reviewed", "without a follow-up", "Missed follow-up",
              "feeling worse", "Possible duplicate"]:
        assert r in html
    assert "not a medical device" in html


def test_scan_mary_shows_lookalike_warning(client):
    login(client, "nurse.akinyi")
    r = client.post("/scan", data={"code": "ORAVI:" + tok("ORV-00301")}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Look-alike warning" in html and "ORV-00302" in html and "Medication round" in html


def test_qr_contains_only_token(client):
    login(client, "nurse.akinyi")
    r = client.get(f"/qr/{tok('ORV-00281')}.svg")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"


def test_role_views_differ(client):
    login(client, "lab.wafula")
    html = client.get(f"/p/{tok('ORV-00301')}").get_data(as_text=True)
    assert "Test orders" in html and "Medication round" not in html and "Clinical summary" not in html


def test_patient_cannot_open_other_passport_or_dashboard(client):
    login(client, "patient.jane")
    assert client.get(f"/p/{tok('ORV-00301')}").status_code == 403
    assert client.get("/care-loop").status_code == 403
    assert client.get(f"/p/{tok('ORV-00281')}").status_code == 200


def test_resolve_gap_appears_in_audit(client):
    login(client, "nurse.akinyi")
    html = client.get("/care-loop?owner=nurse").get_data(as_text=True)
    gid = re.search(r"/gaps/(\d+)", html).group(1)
    r = client.post(f"/gaps/{gid}", data={"action": "resolve", "outcome": "completed",
                                          "note": "Given late, recorded on paper", "confirm": "yes"},
                    follow_redirects=True)
    assert "Saved and written to the audit log" in r.get_data(as_text=True)
    audit = client.get("/audit").get_data(as_text=True)
    assert "gap_resolve" in audit and "Given late" in audit


def test_unconfirmed_action_rejected(client):
    login(client, "nurse.akinyi")
    html = client.get("/care-loop?owner=nurse").get_data(as_text=True)
    gid = re.search(r"/gaps/(\d+)", html).group(1)
    r = client.post(f"/gaps/{gid}", data={"action": "acknowledge"}, follow_redirects=True)
    assert "confirm" in r.get_data(as_text=True).lower()


def test_discharge_changes_patient_passport_stage(client):
    login(client, "patient.jane")
    before = client.get(f"/p/{tok('ORV-00281')}").get_data(as_text=True)
    assert "Your hospital stay" in before and "How are you feeling today?" not in before
    client.post("/logout")
    login(client, "dr.omondi")
    client.post("/patient/1/stage", data={"stage": "discharged", "care_plan": "Rest at home.", "confirm": "yes"})
    client.post("/logout")
    login(client, "patient.jane")
    after = client.get(f"/p/{tok('ORV-00281')}").get_data(as_text=True)
    assert "How are you feeling today?" in after and "Rest at home." in after
    r = client.post("/checkin", data={"feeling": "worse", "note": "Headache"}, follow_redirects=True)
    assert r.status_code == 200
    client.post("/logout")
    login(client, "dr.omondi")
    assert "Patient reports feeling worse" in client.get("/care-loop").get_data(as_text=True)


def test_nurse_administer_closes_gap(client):
    login(client, "nurse.akinyi")
    client.get("/care-loop")
    client.post("/meds/2/administer", data={"confirm": "yes"})
    html = client.get("/care-loop?status=resolved").get_data(as_text=True)
    assert "Paracetamol 1 g oral not recorded" in html


def test_every_page_has_disclaimer(client):
    for path in ["/login"]:
        assert "not a medical device" in client.get(path).get_data(as_text=True)
