"""Run from the oravi-app folder:  python -m unittest discover -s tests -v   (standard library only)"""
import datetime as dt
import http.cookiejar
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
TMP = tempfile.mkdtemp()
os.environ["ORAVI_DB"] = os.path.join(TMP, "test.db")

import actions      # noqa: E402
import careloop     # noqa: E402
import db           # noqa: E402
import matching     # noqa: E402
import qr           # noqa: E402
import seed         # noqa: E402
import terms        # noqa: E402
import web          # noqa: E402
import app          # noqa: E402,F401  (registers the routes)


class Base(unittest.TestCase):
    def setUp(self):
        seed.build(db.DB_PATH, quiet=True)
        self.con = db.connect()
        u = {r["name"]: dict(r) for r in self.con.execute("SELECT * FROM users")}
        self.nurse, self.doctor, self.lab = u["Nurse Wairimu"], u["Dr Mutua"], u["Lab Tech Achieng"]
        self.records, self.charge = u["Records Officer Patel"], u["Sr Njeri"]

    def tearDown(self):
        self.con.commit()
        self.con.close()

    def pid(self, hid):
        return self.con.execute("SELECT id FROM patients WHERE hospital_id=?", (hid,)).fetchone()["id"]

    def forward(self, minutes):
        db.set_setting(self.con, "clock_offset_min", db.clock_offset(self.con) + minutes)
        return careloop.sweep(self.con)

    def loops(self, kind, pid, status=None):
        rows = self.con.execute("SELECT * FROM loops WHERE kind=? AND patient_id=? ORDER BY id", (kind, pid)).fetchall()
        return [r for r in rows if status is None or r["status"] == status]


class SeedShowsEveryGap(Base):
    def test_six_gaps_are_open_after_seeding(self):
        kinds = {r["kind"] for r in self.con.execute("SELECT kind FROM loops WHERE status IN ('open','escalated')")}
        self.assertEqual(kinds, {"dose", "result", "review", "followup", "attendance", "identity"})

    def test_jane_is_orv_00281(self):
        p = self.con.execute("SELECT * FROM patients WHERE hospital_id='ORV-00281'").fetchone()
        self.assertEqual((p["given"], p["family"], p["ward"], p["bed"]), ("Jane", "Mwangi", "Ward B", "06"))


class Row1Medication(Base):
    def test_unrecorded_dose_is_detected_then_escalated_then_completed(self):
        jane = self.pid("ORV-00281")
        dose = self.con.execute("SELECT d.* FROM doses d JOIN prescriptions r ON r.id=d.prescription_id "
                                "WHERE d.patient_id=? AND r.med_code='MED-PARA1G' ORDER BY d.due_at", (jane,)).fetchone()
        loop = careloop.active_for(self.con, "dose", "doses", dose["id"])[0]
        self.assertEqual(loop["status"], "tracking")
        self.forward(40)
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "open")
        self.forward(31)
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "escalated")
        actions.administer(self.con, self.nurse, dose["id"], "MED-PARA1G", "qr")
        done = careloop.get(self.con, loop["id"])
        self.assertEqual((done["status"], done["resolved_by"]), ("completed", "Nurse Wairimu"))
        events = [e["event"] for e in self.con.execute("SELECT event FROM loop_events WHERE loop_id=? ORDER BY id", (loop["id"],))]
        self.assertEqual(events, ["created", "detected", "notified", "escalated", "completed"])

    def test_acknowledged_loop_is_not_escalated(self):
        joseph = self.pid("ORV-00275")
        loop = self.loops("dose", joseph, "open")[0]
        careloop.acknowledge(self.con, loop["id"], self.nurse)
        self.forward(120)
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "open")

    def test_wrong_medication_is_refused(self):
        jane = self.pid("ORV-00281")
        dose = self.con.execute("SELECT id FROM doses WHERE patient_id=? AND status='due' ORDER BY due_at", (jane,)).fetchone()["id"]
        with self.assertRaisesRegex(actions.ActionError, "does not match"):
            actions.administer(self.con, self.nurse, dose, "MED-AMOX500", "qr")
        self.assertEqual(self.con.execute("SELECT status FROM doses WHERE id=?", (dose,)).fetchone()["status"], "due")
        self.assertTrue(self.con.execute("SELECT 1 FROM audit WHERE action='medication_mismatch'").fetchone())

    def test_no_wristband_check_no_dose(self):
        jane = self.pid("ORV-00281")
        dose = self.con.execute("SELECT id FROM doses WHERE patient_id=? AND status='due' ORDER BY due_at", (jane,)).fetchone()["id"]
        with self.assertRaisesRegex(actions.ActionError, "wristband"):
            actions.administer(self.con, self.nurse, dose, "MED-PARA1G", None)

    def test_double_dose_and_early_dose_are_refused(self):
        jane = self.pid("ORV-00281")
        ds = [r["id"] for r in self.con.execute(
            "SELECT d.id FROM doses d JOIN prescriptions r ON r.id=d.prescription_id "
            "WHERE d.patient_id=? AND r.med_code='MED-PARA1G' ORDER BY d.due_at", (jane,))]
        with self.assertRaisesRegex(actions.ActionError, "Too early"):
            actions.administer(self.con, self.nurse, ds[1], "MED-PARA1G", "qr")
        self.forward(5 * 60 + 10)      # the first dose is recorded 5 hours late
        actions.administer(self.con, self.nurse, ds[0], "MED-PARA1G", "qr")
        with self.assertRaisesRegex(actions.ActionError, "double dose"):   # the next is in its window, but minutes after the last
            actions.administer(self.con, self.nurse, ds[1], "MED-PARA1G", "qr")
        self.forward(3 * 60 + 1)       # half the interval has passed
        actions.administer(self.con, self.nurse, ds[1], "MED-PARA1G", "qr")

    def test_allergy_blocks_prescribing(self):
        with self.assertRaisesRegex(actions.ActionError, "ALLERGY"):
            actions.prescribe(self.con, self.doctor, self.pid("ORV-00281"), "MED-AMOX500", "500 mg", "PO", 8, 3)

    def test_held_dose_cancels_loop_with_reason(self):
        joseph = self.pid("ORV-00275")
        loop = self.loops("dose", joseph, "open")[0]
        actions.hold_dose(self.con, self.nurse, loop["ref_id"], "Blood pressure too low, doctor informed")
        l = careloop.get(self.con, loop["id"])
        self.assertEqual(l["status"], "cancelled")
        self.assertIn("Blood pressure", l["outcome_note"])


class Row2And3Laboratory(Base):
    def test_cbc_becomes_fbc_and_full_blood_count(self):
        brian = self.pid("ORV-00279")
        o = self.con.execute("SELECT o.*, c.lab_term, c.patient_term, c.loinc FROM test_orders o JOIN concepts c ON c.id=o.concept_id "
                             "WHERE o.patient_id=?", (brian,)).fetchone()
        self.assertEqual((o["requested_term"], o["lab_term"], o["patient_term"], o["loinc"]), ("CBC", "FBC", "Full blood count", "58410-2"))
        for word in ("cbc", "FBC", "full blood count", "Full Haemogram", "F.B.C."):
            self.assertEqual(terms.resolve(self.con, word)[1], o["concept_id"], word)

    def test_overdue_result_then_unreviewed_result(self):
        brian = self.pid("ORV-00279")
        order = self.con.execute("SELECT * FROM test_orders WHERE patient_id=?", (brian,)).fetchone()
        loop = self.loops("result", brian)[0]
        self.assertEqual(loop["status"], "tracking")
        self.forward(100)
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "open")
        self.assertEqual(careloop.get(self.con, loop["id"])["owner_role"], "lab")
        actions.enter_result(self.con, self.lab, order["id"], "Hb 9.1 g/dL", "abnormal")
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "completed")
        review = self.loops("review", brian)[0]
        self.assertEqual((review["status"], review["owner_user_id"]), ("tracking", self.doctor["id"]))
        self.forward(31)
        self.assertEqual(careloop.get(self.con, review["id"])["status"], "open")
        with self.assertRaisesRegex(actions.ActionError, "abnormal"):
            actions.review_result(self.con, self.doctor, order["id"], "", True)
        actions.review_result(self.con, self.doctor, order["id"], "Start iron, repeat in 2 weeks", True)
        self.assertEqual(careloop.get(self.con, review["id"])["status"], "completed")

    def test_unknown_term_is_held_until_lab_validates(self):
        jane = self.pid("ORV-00281")
        oid, status = actions.order_test(self.con, self.doctor, jane, "Hb A1")
        self.assertEqual(status, "pending")
        self.assertEqual(self.con.execute("SELECT status FROM test_orders WHERE id=?", (oid,)).fetchone()["status"], "needs_mapping")
        t = self.con.execute("SELECT * FROM terms WHERE status='pending'").fetchone()
        suggested = self.con.execute("SELECT code FROM concepts WHERE id=?", (t["concept_id"],)).fetchone()["code"]
        self.assertEqual(suggested, "HBA1C")           # a suggestion only
        with self.assertRaises(actions.ActionError):   # a doctor cannot validate a term
            actions.validate_term(self.con, self.doctor, t["id"], t["concept_id"])
        hb = self.con.execute("SELECT id FROM concepts WHERE code='HB'").fetchone()["id"]
        actions.validate_term(self.con, self.lab, t["id"], hb)     # the lab decides it meant something else
        o = self.con.execute("SELECT * FROM test_orders WHERE id=?", (oid,)).fetchone()
        self.assertEqual((o["status"], o["concept_id"]), ("ordered", hb))
        self.assertEqual(len(careloop.active_for(self.con, "result", "test_orders", oid)), 1)

    def test_rejected_term_cancels_order_and_loop(self):
        oid, _ = actions.order_test(self.con, self.doctor, self.pid("ORV-00281"), "Zzyx panel")
        t = self.con.execute("SELECT * FROM terms WHERE status='pending'").fetchone()
        self.assertIsNone(t["concept_id"])             # nothing similar enough: no suggestion
        actions.validate_term(self.con, self.lab, t["id"], None)
        self.assertEqual(self.con.execute("SELECT status FROM test_orders WHERE id=?", (oid,)).fetchone()["status"], "cancelled")
        self.assertEqual(careloop.active_for(self.con, "result", "test_orders", oid), [])


class Row4To6AfterDischarge(Base):
    def test_discharge_without_follow_up_flags_gap_and_scheduling_closes_it(self):
        jane = self.pid("ORV-00281")
        actions.discharge(self.con, self.doctor, jane, "Wear the stocking. Take the tablets every evening.")
        careloop.sweep(self.con)
        gap = self.loops("followup", jane)[0]
        self.assertEqual(gap["status"], "open")
        self.assertEqual(gap["response"], "Flag care coordination gap")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM doses WHERE patient_id=? AND status='due' AND due_at>?",
                                          (jane, db.now_s(self.con))).fetchone()[0], 0)
        actions.schedule_appointment(self.con, self.doctor, jane, db.now(self.con) + dt.timedelta(days=7), "Anticoagulation clinic")
        self.assertEqual(careloop.get(self.con, gap["id"])["status"], "completed")
        self.assertEqual(self.loops("attendance", jane)[0]["status"], "tracking")

    def test_missed_appointment_starts_outreach_and_can_be_rescheduled(self):
        david = self.pid("ORV-00277")
        loop = self.loops("attendance", david, "open")[0]
        self.assertEqual(loop["response"], "Initiate outreach")
        appt = self.con.execute("SELECT * FROM appointments WHERE id=?", (loop["ref_id"],)).fetchone()
        self.assertEqual(appt["status"], "missed")
        actions.reschedule_loop(self.con, self.nurse, loop["id"], db.now(self.con) + dt.timedelta(days=2), "Phoned patient, had no transport")
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "rescheduled")
        new = self.loops("attendance", david, "tracking")[0]
        self.assertEqual(new["parent_id"], loop["id"])
        actions.mark_attended(self.con, self.nurse, new["ref_id"])
        self.assertEqual(careloop.get(self.con, new["id"])["status"], "completed")

    def test_worse_check_in_raises_concern_for_care_team(self):
        lucy = self.pid("ORV-00278")
        c = self.con.execute("SELECT id FROM checkins WHERE patient_id=? ORDER BY due_at", (lucy,)).fetchone()["id"]
        actions.record_checkin(self.con, lucy, c, "worse", "Fever is back")
        careloop.sweep(self.con)
        loop = self.loops("symptom", lucy)[0]
        self.assertEqual((loop["status"], loop["owner_role"], loop["owner_user_id"]), ("open", "doctor", self.doctor["id"]))
        with self.assertRaises(careloop.LoopError):          # a note is required to close
            careloop.resolve(self.con, loop["id"], self.doctor, "completed", "")
        with self.assertRaises(careloop.LoopError):          # the lab does not own this loop
            careloop.resolve(self.con, loop["id"], self.lab, "completed", "phoned the patient")
        careloop.resolve(self.con, loop["id"], self.doctor, "completed", "Phoned patient, asked to return today")
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "completed")

    def test_better_check_in_raises_nothing(self):
        lucy = self.pid("ORV-00278")
        c = self.con.execute("SELECT id FROM checkins WHERE patient_id=? ORDER BY due_at", (lucy,)).fetchone()["id"]
        actions.record_checkin(self.con, lucy, c, "better")
        self.assertEqual(self.loops("symptom", lucy), [])

    def test_pending_result_stays_tracked_after_discharge(self):
        lucy = self.pid("ORV-00278")
        self.assertEqual(self.loops("result", lucy)[0]["status"], "open")


class Row7Identity(Base):
    def test_duplicate_is_flagged_never_merged(self):
        before = self.con.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
        pair = self.con.execute("SELECT * FROM identity_pairs").fetchone()
        loop = self.con.execute("SELECT * FROM loops WHERE kind='identity'").fetchone()
        self.assertEqual((loop["status"], loop["owner_role"]), ("open", "records"))
        with self.assertRaises(actions.ActionError):
            actions.decide_identity(self.con, self.nurse, pair["id"], "same_person", "looks the same")
        actions.decide_identity(self.con, self.records, pair["id"], "same_person", "Checked national ID card at the desk")
        self.assertEqual(careloop.get(self.con, loop["id"])["status"], "completed")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM patients").fetchone()[0], before)

    def test_two_mary_wanjikus_are_lookalikes_not_duplicates(self):
        a = self.con.execute("SELECT * FROM patients WHERE hospital_id='ORV-00270'").fetchone()
        b = self.con.execute("SELECT * FROM patients WHERE hospital_id='ORV-00271'").fetchone()
        self.assertEqual(matching.compare(a, b)["kind"], "LOOKALIKE")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM identity_pairs WHERE a_id IN (?,?) OR b_id IN (?,?)",
                                          (a["id"], b["id"], a["id"], b["id"])).fetchone()[0], 0)
        self.assertEqual(len(actions.lookalikes(self.con, a)), 1)

    def test_matcher_cases(self):
        def P(i, given, family, dob, phone=""):
            return {"id": i, "given": given, "family": family, "dob": dob, "phone": phone}
        dup = matching.compare(P(1, "Achieng", "Atieno", "1990-01-02", "0711 111 111"), P(2, "Acheing", "Atieno", "1990-01-02"))
        self.assertEqual(dup["kind"], "POSSIBLE_DUPLICATE")
        self.assertIsNone(matching.compare(P(1, "John", "Kamau", "1990-01-02"), P(2, "Faith", "Chebet", "1990-01-02")))
        self.assertEqual(matching.dob_relation("1984-03-12", "1984-12-03"), "swapped")
        self.assertEqual(matching.dob_relation("1984-03-12", "1984-03-17"), "one_digit")

    def test_new_registration_of_existing_person_opens_a_loop(self):
        actions.register_patient(self.con, self.records, "Jane", "Mwangi", "1990-10-10", "F", "0700 000 112")
        careloop.sweep(self.con)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM loops WHERE kind='identity' AND status='open'").fetchone()[0], 2)


class QrCode(unittest.TestCase):
    def test_sizes_and_finder_pattern(self):
        m = qr.matrix("http://192.168.1.20:8000/s/AbCdEfGhIjKl")
        self.assertEqual(len(m), 29)
        self.assertEqual(m[0][:7], [True] * 7)
        self.assertIn("<svg", qr.svg("x"))
        with self.assertRaises(ValueError):
            qr.matrix("x" * 85)


class Http(Base):
    """Drive the real server over HTTP, as a browser would."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = web.serve("127.0.0.1", 0)
        cls.base = "http://127.0.0.1:%d" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def browser(self):
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get(self, b, path, confirm=True):
        """Fetch a page. By default the "right patient" check is confirmed, as a member of staff would."""
        self.con.commit()
        try:
            r = b.open(self.base + path)
            status, html = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
        m = re.search(r'action="(/p/[\w-]+/confirm)"', html) if confirm else None
        if m:
            csrf = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
            r = b.open(urllib.request.Request(self.base + m.group(1), urllib.parse.urlencode({"csrf": csrf}).encode()))
            status, html = r.status, r.read().decode()
        return status, html

    def test_record_stays_closed_until_staff_confirm_the_patient(self):
        t = self.token("ORV-00281")                       # Jane Mwangi: penicillin allergy, DVT, enoxaparin
        for pin in ("3333", "4444", "5555", "6666"):
            b = self.login(pin)
            _, html = self.get(b, "/p/" + t, confirm=False)
            self.assertIn("This is the right patient", html, pin)
            for word in ("Jane Mwangi", "ORV-00281", "1990-10-10"):
                self.assertIn(word, html, pin)
            for secret in ("Penicillin", "Deep vein", "Enoxaparin", "Paracetamol", "0700 000 112", "Medication round",
                           "Clinical summary", "Registration details", "Discharge patient"):
                self.assertNotIn(secret, html, "%s leaked to %s before confirmation" % (secret, pin))
            _, html = self.get(b, "/p/" + t, confirm=False)      # asking again changes nothing
            self.assertIn("This is the right patient", html)
        b = self.login("3333")
        _, html = self.get(b, "/p/" + t)
        self.assertIn("Clinical summary", html)
        self.assertIn("Penicillin", html)
        _, html = self.get(b, "/p/" + self.token("ORV-00279"), confirm=False)   # confirming Jane does not open Brian
        self.assertIn("This is the right patient", html)
        self.assertNotIn("Clinical summary", html)
        acts = [r["action"] for r in self.con.execute(
            "SELECT action FROM audit WHERE actor='Dr Mutua' AND patient_id=(SELECT id FROM patients WHERE token=?) ORDER BY id", (t,))]
        self.assertEqual(acts[-3:], ["patient_check_shown", "patient_confirmed", "view_passport"])

    def test_check_screen_warns_about_the_other_mary_wanjiku(self):
        b = self.login("3333")
        _, html = self.get(b, "/p/" + self.token("ORV-00270"), confirm=False)
        self.assertIn("SIMILAR NAME", html)
        self.assertIn("ORV-00271", html)
        self.assertIn("1961-09-02", html)
        self.assertNotIn("pneumonia", html)

    def test_confirmation_expires_and_is_not_inherited_by_the_next_person(self):
        t = self.token("ORV-00281")
        b = self.login("3333")
        self.get(b, "/p/" + t)
        real = web.CLOCK
        try:
            web.CLOCK = lambda: real() + web.CONFIRM_VALID_S + 1
            _, html = self.get(b, "/p/" + t, confirm=False)
            self.assertIn("This is the right patient", html)
        finally:
            web.CLOCK = real
        self.get(b, "/p/" + t)
        self.post(b, "/login", referer="/login", pin="4444")     # the laboratory signs in on the same browser
        _, html = self.get(b, "/p/" + t, confirm=False)
        self.assertIn("This is the right patient", html)
        self.assertNotIn("Laboratory view", html)

    def test_confirm_needs_a_signed_in_member_of_staff(self):
        t = self.token("ORV-00281")
        b = self.browser()
        _, html = self.post(b, "/p/%s/confirm" % t, referer="/p/" + t)
        self.assertNotIn("Penicillin", html)
        self.assertNotIn("Medication round", html)

    def post(self, b, path, referer="/", **fields):
        _, html = self.get(b, referer)
        fields["csrf"] = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        req = urllib.request.Request(self.base + path, urllib.parse.urlencode(fields).encode(), {"Referer": self.base + referer})
        try:
            r = b.open(req)
            return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def login(self, pin):
        b = self.browser()
        self.post(b, "/login", referer="/login", pin=pin)
        return b

    def start_ward(self, b, staff_id, pin, nxt):
        return self.post(b, "/ward/start?next=" + nxt, referer="/ward/start?next=" + nxt, next=nxt, staff_id=staff_id, pin=pin)

    def token(self, hid):
        return self.con.execute("SELECT token FROM patients WHERE hospital_id=?", (hid,)).fetchone()["token"]

    def test_pages_need_sign_in_and_code_reveals_nothing(self):
        b = self.browser()
        _, html = self.get(b, "/")
        self.assertIn("Staff PIN", html)
        _, html = self.get(b, "/s/" + self.token("ORV-00281"))
        self.assertNotIn("Jane", html)
        self.assertNotIn("Penicillin", html)

    def test_post_without_csrf_is_refused(self):
        b = self.login("3333")
        req = urllib.request.Request(self.base + "/demo", b"add=60")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            b.open(req)
        self.assertEqual(cm.exception.code, 403)

    def test_same_code_different_view_per_role(self):
        t = self.token("ORV-00281")
        nurse = self.get(self.login("1111"), "/p/" + t)[1]
        doctor = self.get(self.login("3333"), "/p/" + t)[1]
        lab = self.get(self.login("4444"), "/p/" + t)[1]
        records = self.get(self.login("5555"), "/p/" + t)[1]
        self.assertIn("Medication round", nurse)
        self.assertNotIn("Discharge patient", nurse)
        self.assertIn("Discharge patient", doctor)
        self.assertIn("Clinical summary", doctor)
        self.assertNotIn("Medication round", lab)
        self.assertNotIn("Paracetamol", lab)
        self.assertNotIn("Deep vein", records)
        self.assertNotIn("Penicillin", records)
        self.assertIn("Registration details", records)

    def test_nurse_medication_round_end_to_end(self):
        b = self.login("1111")
        t = self.token("ORV-00281")
        _, html = self.get(b, "/p/" + t)                       # opened from a list: no dose form
        self.assertNotIn("Record administration", html)
        self.start_ward(b, "RN-1001", "1111", "/s/" + t)       # first scan in the ward: staff ID and PIN
        _, html = self.get(b, "/s/" + t)                       # wristband scan
        self.assertIn("Confirm two identifiers", html)
        self.assertNotIn("Record administration", html)
        _, html = self.post(b, "/p/%s/verify" % t, referer="/p/" + t, name_ok="1")   # only one identifier
        self.assertIn("Both identifiers must match", html)
        _, html = self.post(b, "/p/%s/verify" % t, referer="/p/" + t, name_ok="1", dob_ok="1")
        self.assertIn("Record administration", html)
        dose = re.search(r"/dose/(\d+)/give", html).group(1)
        _, html = self.post(b, "/dose/%s/give" % dose, referer="/p/" + t, code="MED-AMOX500")
        self.assertIn("Medication does not match", html)
        _, html = self.post(b, "/dose/%s/give" % dose, referer="/p/" + t, code="med-para1g")
        self.assertIn("Administration recorded", html)
        self.assertEqual(self.con.execute("SELECT status FROM doses WHERE id=?", (dose,)).fetchone()["status"], "given")

    def test_bed_code_never_authorises_medication(self):
        b = self.login("1111")
        self.start_ward(b, "RN-1001", "1111", "/bed/BED-B-06")
        _, html = self.post(b, "/scan", code="BED-B-06")
        self.assertIn("Jane Mwangi", html)
        self.assertIn("Scan the wristband before giving any medication", html)
        _, html = self.get(b, "/p/" + self.token("ORV-00281"))
        self.assertNotIn("Record administration", html)

    def test_doctor_orders_cbc_lab_sees_fbc_patient_sees_plain_words(self):
        t = self.token("ORV-00281")
        d = self.login("3333")
        _, html = self.post(d, "/p/%s/order" % t, referer="/p/" + t, term="CBC")
        self.assertIn("Ordered", html)
        lab = self.login("4444")
        _, html = self.get(lab, "/")
        self.assertIn("<strong>FBC</strong>", html)
        oid = self.con.execute("SELECT id FROM test_orders WHERE patient_id=(SELECT id FROM patients WHERE token=?)", (t,)).fetchone()["id"]
        _, html = self.post(lab, "/order/%d/result" % oid, value="Hb 13.2 g/dL, WBC 6.1", flag="normal")
        self.assertIn("Result saved", html)
        self.post(d, "/order/%d/review" % oid, referer="/p/" + t, note="Normal, no action", release="1")
        pat = self.browser()
        _, html = self.post(pat, "/p/%s/pin" % t, referer="/p/" + t, pin="0000")
        self.assertIn("not right", html)
        _, html = self.post(pat, "/p/%s/pin" % t, referer="/p/" + t, pin="1357")
        self.assertIn("Full blood count", html)
        self.assertIn("Hb 13.2", html)
        self.assertNotIn("Medication round", html)
        self.assertNotIn("Enoxaparin", html)

    def test_patient_reports_worse_and_doctor_is_notified(self):
        t = self.token("ORV-00278")
        pat = self.browser()
        _, html = self.post(pat, "/p/%s/pin" % t, referer="/p/" + t, pin="2468")
        self.assertIn("My recovery journey", html)
        self.assertIn("In progress at the laboratory", html)       # unreleased result shows no value
        cid = re.search(r"/checkin/(\d+)", html).group(1)
        _, html = self.post(pat, "/checkin/" + cid, referer="/p/" + t, answer="worse", note="Fever again")
        self.assertIn("Your care team has been told", html)
        _, html = self.get(self.login("3333"), "/loops")
        self.assertIn("Patient reports feeling WORSE", html)
        self.assertEqual(self.get(pat, "/loops")[1].count("Staff PIN"), 1)   # the patient cannot open staff pages

    def test_every_staff_page_renders(self):
        for pin in ("1111", "3333", "4444", "5555", "6666"):
            b = self.login(pin)
            for path in ("/", "/loops", "/loops?view=all", "/loops?view=tracking", "/loops?view=closed", "/terms", "/meds", "/demo",
                         "/loop/3", "/bed/BED-B-06", "/wristband/" + self.token("ORV-00281"),
                         "/p/" + self.token("ORV-00278"), "/p/" + self.token("ORV-00282")):
                status, html = self.get(b, path)
                self.assertEqual(status, 200, "%s as %s" % (path, pin))
                self.assertNotIn("Something went wrong", html)
        for path in ("/identity", "/audit", "/register"):
            self.assertEqual(self.get(self.login("5555"), path)[0], 200)
        self.assertEqual(self.get(self.login("4444"), "/audit")[0], 403)

    def test_demo_clock_escalates_unacknowledged_loops(self):
        b = self.login("6666")
        _, html = self.post(b, "/demo", referer="/demo", add="240")
        self.assertIn("escalated", html)
        self.assertGreaterEqual(self.con.execute("SELECT COUNT(*) FROM loops WHERE status='escalated'").fetchone()[0], 5)


class WardSession(Http):
    """The ward session: ID and PIN at the first scan, then 30 minutes for that ward only."""

    def setUp(self):
        super().setUp()
        self.now = 1_000_000.0
        web.CLOCK = lambda: self.now
        web.SESSIONS.clear()

    def tearDown(self):
        web.CLOCK = __import__("time").time
        super().tearDown()

    def audit_actions(self):
        return [r["action"] for r in self.con.execute("SELECT action FROM audit ORDER BY id")]

    def test_first_scan_prompts_for_id_and_pin(self):
        b = self.login("1111")                       # signed in with a PIN is not enough for a scan
        t = self.token("ORV-00281")
        _, html = self.get(b, "/s/" + t)
        self.assertIn("Start ward session", html)
        self.assertIn('name="staff_id"', html)
        self.assertIn('name="pin"', html)
        self.assertNotIn("Jane", html)
        self.assertNotIn("Penicillin", html)
        # nobody signed in: the same prompt, and still nothing about the patient
        anon = self.browser()
        _, html = self.get(anon, "/bed/BED-B-06")
        self.assertIn('name="staff_id"', html)
        self.assertNotIn("Jane", html)

    def test_wrong_id_or_pin_is_rejected(self):
        b = self.login("1111")
        t = self.token("ORV-00281")
        for sid, pin in (("RN-1001", "9999"), ("RN-9999", "1111"), ("RN-1002", "1111"), ("", "1111")):
            _, html = self.start_ward(b, sid, pin, "/s/" + t)
            self.assertIn("Staff ID or PIN not recognised", html)
            self.assertNotIn("Jane", html)
        _, html = self.get(b, "/s/" + t)
        self.assertIn("Start ward session", html)    # still no session
        self.assertNotIn("ward-chip", html)
        self.assertIn("ward_prompt_failed", self.audit_actions())

    def test_session_starts_and_same_ward_scans_skip_the_prompt(self):
        b = self.browser()
        t6, t7 = self.token("ORV-00281"), self.token("ORV-00275")
        _, html = self.start_ward(b, "rn-1001", "1111", "/s/" + t6)      # staff ID is not case sensitive
        self.assertIn("Jane Mwangi", html)
        self.assertIn("ward-chip", html)
        self.assertIn("Ward B", html)
        self.assertIn("30</span> min left", html)
        self.now += 20 * 60
        for path in ("/s/" + t7, "/bed/BED-B-06", "/s/" + t6):
            _, html = self.get(b, path)
            self.assertNotIn('name="staff_id"', html, path)
            self.assertIn("ward-chip", html)
        self.assertIn("10</span> min left", html)                      # fixed window: scans do not extend it
        a = self.audit_actions()
        self.assertEqual(a.count("ward_session_start"), 1)
        self.assertGreaterEqual(a.count("ward_session_scan"), 3)

    def test_identity_confirmation_is_still_needed_before_a_dose(self):
        b = self.browser()
        t = self.token("ORV-00281")
        self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        _, html = self.get(b, "/p/" + t)
        self.assertIn("Confirm two identifiers", html)
        self.assertNotIn("Record administration", html)

    def test_other_ward_prompts_again(self):
        b = self.browser()
        self.start_ward(b, "RN-1001", "1111", "/s/" + self.token("ORV-00281"))      # Ward B
        lucy = self.token("ORV-00278")                                                # Ward A
        _, html = self.get(b, "/s/" + lucy)
        self.assertIn('name="staff_id"', html)
        self.assertIn("Ward A", html)
        _, html = self.get(b, "/bed/BED-A-05")
        self.assertIn('name="staff_id"', html)
        _, html = self.start_ward(b, "RN-1001", "1111", "/s/" + lucy)               # a second session replaces the first
        self.assertIn("ward-chip", html)
        self.assertIn("ward_session_end", self.audit_actions())

    def test_expired_session_prompts_again(self):
        b = self.browser()
        t = self.token("ORV-00281")
        self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        self.now += 29 * 60
        self.assertNotIn('name="staff_id"', self.get(b, "/s/" + t)[1])
        self.now += 90
        _, html = self.get(b, "/s/" + t)
        self.assertIn('name="staff_id"', html)
        self.assertNotIn("ward-chip", html)
        self.assertIn("ward_session_expired", self.audit_actions())

    def test_end_session_button_and_sign_out_end_it(self):
        b = self.browser()
        t = self.token("ORV-00281")
        self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        self.assertIn("End ward session", self.get(b, "/")[1])
        _, html = self.post(b, "/ward/end", referer="/")
        self.assertIn("Ward session ended", html)
        self.assertNotIn("ward-chip", html)
        self.assertIn('name="staff_id"', self.get(b, "/s/" + t)[1])
        self.assertIn("ward_session_end", self.audit_actions())
        self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        self.get(b, "/logout")
        c = self.audit_actions()
        self.assertEqual(c.count("ward_session_end"), 2)
        self.assertNotIn("ward-chip", self.get(b, "/")[1])

    def test_typed_id_follows_the_same_rule_and_doctors_are_unchanged(self):
        b = self.login("1111")
        _, html = self.post(b, "/scan", code="ORV-00281")
        self.assertIn('name="staff_id"', html)
        d = self.login("3333")
        _, html = self.get(d, "/s/" + self.token("ORV-00281"))
        self.assertIn("Clinical summary", html)
        self.assertNotIn('name="staff_id"', html)

    def test_lockout_after_repeated_wrong_attempts(self):
        b = self.browser()
        t = self.token("ORV-00281")
        for _ in range(5):
            self.start_ward(b, "RN-1001", "0000", "/s/" + t)
        _, html = self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        self.assertIn("Too many wrong attempts", html)



class SignedSession(Http):
    """Sessions live in a signed cookie, so a new process can continue the same walkthrough."""

    def sid_cookie(self, opener):
        jar = None
        for h in opener.handlers:
            if isinstance(h, urllib.request.HTTPCookieProcessor):
                jar = h.cookiejar
        for c in jar:
            if c.name == "sid":
                return c
        return None

    def test_tampered_cookie_is_rejected(self):
        b = self.login("1111")
        _, html = self.get(b, "/")
        self.assertIn("Nurse Wairimu", html)
        c = self.sid_cookie(b)
        self.assertIsNotNone(c)
        good = c.value
        self.assertIsNotNone(web.decode_session(good))
        tampered = good[:-4] + ("AAAA" if good[-4:] != "AAAA" else "BBBB")
        self.assertIsNone(web.decode_session(tampered))
        c.value = tampered
        _, html = self.get(b, "/")
        self.assertIn("Staff PIN", html)
        self.assertNotIn("Sign out", html)
        self.assertNotIn("Nurse Wairimu</strong>", html)

    def test_session_survives_cleared_memory_between_requests(self):
        b = self.login("1111")
        web.reset_ephemeral_state()
        web.SESSIONS.clear()
        _, html = self.get(b, "/")
        self.assertIn("Nurse Wairimu", html)
        self.assertNotIn("Form expired", html)
        # two further POSTs after memory is cleared, as a Vercel instance hop would
        web.reset_ephemeral_state()
        _, html = self.post(b, "/scan", referer="/", code="ORV-00281")
        self.assertNotIn("Form expired", html)
        self.assertIn("Start ward session", html)
        web.reset_ephemeral_state()
        t = self.token("ORV-00281")
        _, html = self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        self.assertNotIn("Form expired", html)
        self.assertIn("ward-chip", html)
        self.assertIn("Jane Mwangi", html)
        web.reset_ephemeral_state()
        _, html = self.post(b, "/p/%s/verify" % t, referer="/p/" + t, name_ok="1", dob_ok="1")
        self.assertNotIn("Form expired", html)
        self.assertIn("Record administration", html)

    def test_cookie_flags_and_https_secure(self):
        b = self.browser()
        class Bag(dict):
            def get(self, k, default=None):
                return dict.get(self, k, default)
        headers = Bag({"Host": "oravi-care-loop.vercel.app", "X-Forwarded-Proto": "https", "Cookie": ""})
        status, ctype, body, extra = web.respond("GET", "/login", headers, lambda: (0, lambda: b""))
        self.assertEqual(status, 200)
        cookie = " ".join(v for k, v in extra if k == "Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("Path=/", cookie)
        token = cookie.split("sid=", 1)[1].split(";", 1)[0]
        self.assertIsNotNone(web.decode_session(token))
        self.assertIsNone(web.decode_session(token[:-2] + "zz"))
        # an issued-at in the far past is rejected
        stale = {"csrf": "abcd", "iat": 1}
        raw_token = web.encode_session(stale)
        # encode_session resets iat if missing but keeps existing iat=1, then decode with real CLOCK rejects it
        self.assertIsNone(web.decode_session(raw_token))

    def test_seed_tokens_are_deterministic(self):
        t1 = self.token("ORV-00281")
        expected = __import__("seed").token_for("ORV-00281")
        self.assertEqual(t1, expected)
        seed.build(db.DB_PATH, quiet=True)
        self.con = db.connect()
        t2 = self.token("ORV-00281")
        self.assertEqual(t1, t2)




class ScanForm(Http):
    """The home and bed scan forms, including an empty value and a full QR URL."""

    def test_form_fields_keeps_the_last_nonempty_value(self):
        fields = web.form_fields("csrf=abc&code=&code=ORV-00281&scan=")
        self.assertEqual(fields["code"], "ORV-00281")
        self.assertEqual(fields["csrf"], "abc")
        self.assertEqual(fields.get("scan"), "")

    def test_typed_scan_form_goes_through_the_ward_gate(self):
        b = self.login("1111")
        _, html = self.post(b, "/scan", referer="/", code="ORV-00281")
        self.assertNotIn('matches ""', html)
        self.assertNotIn("No patient or bed matches", html)
        self.assertIn("Start ward session", html)
        self.assertIn("Ward B", html)
        self.assertIn('name="staff_id"', html)

    def test_bed_code_and_qr_url_and_get_and_scan_field(self):
        b = self.login("1111")
        _, html = self.post(b, "/scan", referer="/", code="BED-B-06")
        self.assertIn("Start ward session", html)
        self.assertIn("Ward B", html)
        t = self.token("ORV-00281")
        _, html = self.post(b, "/scan", referer="/",
                            code="%s/s/%s" % (self.base, t))
        self.assertIn("Start ward session", html)
        _, html = self.get(b, "/scan?scan=ORV-00281")
        self.assertIn("Start ward session", html)
        _, html = self.post(b, "/scan", referer="/", scan="ORV-00281")
        self.assertIn("Start ward session", html)

    def test_empty_scan_has_a_clear_message(self):
        b = self.login("1111")
        _, html = self.post(b, "/scan", referer="/", code="")
        self.assertIn("Enter a hospital ID, bed code or scan a wristband", html)
        self.assertNotIn('matches ""', html)

    def test_after_ward_session_typed_id_opens_the_patient(self):
        b = self.login("1111")
        t = self.token("ORV-00281")
        self.start_ward(b, "RN-1001", "1111", "/s/" + t)
        _, html = self.post(b, "/scan", referer="/", code="ORV-00281")
        self.assertIn("Jane Mwangi", html)
        self.assertNotIn('name="staff_id"', html)

    def test_home_and_bed_pages_offer_the_camera_scanner(self):
        b = self.login("1111")
        _, html = self.get(b, "/")
        self.assertIn("Scan wristband", html)
        self.assertIn("data-scanner", html)
        self.assertIn("Type the code instead", html)
        self.assertIn("/static/app.js", html)
        self.start_ward(b, "RN-1001", "1111", "/bed/BED-B-06")
        _, html = self.get(b, "/bed/BED-B-06")
        self.assertIn("Scan wristband", html)
        self.assertIn("Type the code instead", html)
        _, js = self.get(b, "/static/jsQR.js")
        self.assertIn("jsQR", js)
        self.assertGreater(len(js), 1000)



if __name__ == "__main__":
    unittest.main()
