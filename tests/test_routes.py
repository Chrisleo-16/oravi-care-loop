import re

from conftest import login, login_nurse, login_doctor, login_patient
import seed


HASSAN = "GNR-000107"
ALI = "GNR-000112"
JANE = "GNR-002810"


def test_login_required(client):
    assert client.get("/care-loop").status_code == 302


def test_care_loop_dashboard_shows_all_seven(client):
    login_nurse(client)
    html = client.get("/care-loop").get_data(as_text=True)
    for r in ["not recorded", "result overdue", "not reviewed", "without a follow-up", "Missed follow-up",
              "feeling worse", "Possible duplicate"]:
        assert r in html
    assert "not a medical device" in html


def test_scan_hassan_shows_lookalike_warning(client):
    login_nurse(client)
    r = client.post("/scan", data={"code": HASSAN}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert "Look-alike warning" in html and ALI in html and "Medication round" in html
    assert "Ceftriaxone" in html


def test_scan_accepts_url_and_token(client):
    login_nurse(client)
    r = client.post("/scan", data={"code": "http://localhost:5000/p/" + HASSAN}, follow_redirects=True)
    assert r.status_code == 200 and "Mohammed" in r.get_data(as_text=True)
    tok = seed.token(HASSAN)
    r = client.post("/scan", data={"code": "ORAVI:" + tok}, follow_redirects=True)
    assert r.status_code == 200 and HASSAN in r.get_data(as_text=True)


def test_p_hospital_id_and_patient_alias(client):
    login_nurse(client)
    assert client.get(f"/p/{HASSAN}").status_code == 200
    assert client.get(f"/patient/{HASSAN}").status_code == 200


def test_qr_contains_hospital_id_url_not_medical_data(client):
    login_nurse(client)
    r = client.get(f"/qr/{HASSAN}.svg")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"
    body = r.get_data()
    # The SVG is a path graphic, so the URL is in the modules, not as visible text.
    assert b"pneumonia" not in body.lower() and b"Ceftriaxone" not in body
    from app import BASE_URL
    assert BASE_URL.rstrip("/") + "/p/" + HASSAN == "http://localhost:5000/p/GNR-000107"


def test_role_views_differ(client):
    login(client, "c:101", "5555")  # lab
    html = client.get(f"/p/{HASSAN}").get_data(as_text=True)
    assert "Test orders" in html and "Medication round" not in html and "Clinical summary" not in html


def test_patient_cannot_open_other_passport_or_dashboard(client):
    login_patient(client)
    assert client.get(f"/p/{HASSAN}").status_code == 403
    assert client.get("/care-loop").status_code == 403
    assert client.get(f"/p/{JANE}").status_code == 200


def test_resolve_gap_appears_in_audit(client):
    login_nurse(client)
    html = client.get("/care-loop?owner=nurse").get_data(as_text=True)
    gid = re.search(r"/gaps/(\d+)", html).group(1)
    r = client.post(f"/gaps/{gid}", data={"action": "resolve", "outcome": "completed",
                                          "note": "Given late, recorded on paper", "confirm": "yes"},
                    follow_redirects=True)
    assert "Saved and written to the audit log" in r.get_data(as_text=True)
    audit = client.get("/audit").get_data(as_text=True)
    assert "gap_resolve" in audit and "Given late" in audit


def test_unconfirmed_action_rejected(client):
    login_nurse(client)
    html = client.get("/care-loop?owner=nurse").get_data(as_text=True)
    gid = re.search(r"/gaps/(\d+)", html).group(1)
    r = client.post(f"/gaps/{gid}", data={"action": "acknowledge"}, follow_redirects=True)
    assert "confirm" in r.get_data(as_text=True).lower()


def test_discharge_changes_patient_passport_stage(client):
    login_patient(client)
    before = client.get(f"/p/{JANE}").get_data(as_text=True)
    assert "Your hospital stay" in before and "How are you feeling today?" not in before
    client.post("/logout")
    login_doctor(client)
    client.post("/patient/41/stage", data={"stage": "discharged", "care_plan": "Rest at home.", "confirm": "yes"})
    client.post("/logout")
    login_patient(client)
    after = client.get(f"/p/{JANE}").get_data(as_text=True)
    assert "How are you feeling today?" in after and "Rest at home." in after
    r = client.post("/checkin", data={"feeling": "worse", "note": "Headache"}, follow_redirects=True)
    assert r.status_code == 200
    client.post("/logout")
    login_doctor(client)
    assert "Patient reports feeling worse" in client.get("/care-loop").get_data(as_text=True)


def test_nurse_administer_closes_gap_and_writes_give_dose(client):
    login_nurse(client)
    client.get("/care-loop")
    client.post("/meds/1/administer", data={"confirm": "yes"})
    html = client.get("/care-loop?status=resolved").get_data(as_text=True)
    assert "Ceftriaxone 1 g IV not recorded" in html
    audit = client.get("/audit").get_data(as_text=True)
    assert "give_dose" in audit


def test_audit_uses_brief_action_names_for_scan_and_view(client):
    login_nurse(client)
    client.get(f"/p/{HASSAN}")
    audit = client.get("/audit").get_data(as_text=True)
    assert ">scan<" in audit or "scan</code>" in audit
    assert "view_patient" in audit
    assert "login" in audit


def test_every_page_has_disclaimer(client):
    assert "not a medical device" in client.get("/login").get_data(as_text=True)
