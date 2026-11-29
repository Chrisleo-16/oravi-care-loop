"""Build a fresh demonstration database. Every person here is fictional.

The seed replays a short history through the same actions the app uses (with the demo clock
set in the past), so the Care Loop Engine starts with real, traceable examples of each gap.
Run it again just before a demonstration: times are relative to the moment you run it.
"""
import base64
import datetime as dt
import hashlib
import os
import sys

import actions
import careloop
import db
import terms

STAFF = [  # name, role, PIN, ward, staff ID (printed on the badge; used with the PIN to open a ward session)
    ("Nurse Wairimu", "nurse", "1111", "Ward B", "RN-1001"),
    ("Nurse Odhiambo", "nurse", "2222", "Ward A", "RN-1002"),
    ("Dr Mutua", "doctor", "3333", None, "DR-2001"),
    ("Lab Tech Achieng", "lab", "4444", None, "LAB-3001"),
    ("Records Officer Patel", "records", "5555", None, "REC-4001"),
    ("Sr Njeri", "charge", "6666", None, "RN-1000"),
]

MEDS = [  # barcode, name, strength, form, allergy groups, high alert
    ("MED-AMOX500", "Amoxicillin", "500 mg", "capsule", "penicillin,penicillins", 0),
    ("MED-PARA1G", "Paracetamol", "1 g", "tablet", "", 0),
    ("MED-CEFT1G", "Ceftriaxone", "1 g", "injection", "cephalosporin,cephalosporins", 0),
    ("MED-MET500", "Metformin", "500 mg", "tablet", "", 0),
    ("MED-ENOX40", "Enoxaparin", "40 mg", "injection", "heparin", 1),
    ("MED-FURO40", "Furosemide", "40 mg", "tablet", "", 0),
    ("MED-INSUL", "Insulin soluble", "100 units/mL", "injection", "", 1),
    ("MED-AL", "Artemether-lumefantrine", "20/120 mg", "tablet", "", 0),
    ("MED-OMEP20", "Omeprazole", "20 mg", "capsule", "", 0),
]

PATIENTS = [  # key, given, family, dob, sex, phone, diagnosis
    ("mary_b", "Mary", "Wanjiku", "1988-04-17", "F", "0700 000 101", "Community-acquired pneumonia"),
    ("mary_a", "Mary", "Wanjiku", "1961-09-02", "F", "0700 000 102", "Type 2 diabetes, poor control"),
    ("peter1", "Peter Otieno", "Ochieng", "1984-03-12", "M", "0700 000 103", "Cellulitis, left leg"),
    ("samuel", "Samuel", "Kiprono", "1975-11-30", "M", "0700 000 104", "Fever, suspected malaria"),
    ("grace", "Grace Achieng", "Odhiambo", "1992-06-21", "F", "0700 000 105", "Day 2 after appendicectomy"),
    ("joseph", "Joseph", "Mutiso", "1950-01-08", "M", "0700 000 106", "Heart failure"),
    ("amina", "Amina", "Hassan", "1999-12-05", "F", "0700 000 107", "Asthma exacerbation"),
    ("david", "David", "Kamau", "1968-07-14", "M", "0700 000 108", "Hypertension, new diagnosis"),
    ("lucy", "Lucy", "Nyambura", "1980-02-27", "F", "0700 000 109", "Pyelonephritis"),
    ("brian", "Brian", "Kiptoo", "2001-08-19", "M", "0700 000 110", "Fractured radius"),
    ("esther", "Esther", "Wambui", "1958-05-03", "F", "0700 000 111", "COPD"),
    ("jane", "Jane", "Mwangi", "1990-10-10", "F", "0700 000 112", "Deep vein thrombosis"),
]



def token_for(hospital_id):
    """Stable opaque passport token, so a fresh seed on another host still matches printed codes."""
    raw = hashlib.sha256(("oravi-demo-token|" + hospital_id).encode()).digest()[:9]
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def build(path=None, quiet=False):
    path = path or db.DB_PATH
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    con = db.connect(path)
    db.init(con)

    def at(**ago):
        """Set the demo clock to a moment in the past."""
        db.set_setting(con, "clock_offset_min", -int(dt.timedelta(**ago).total_seconds() // 60))

    for name, role, pin, ward, staff_id in STAFF:
        con.execute("INSERT INTO users(name, role, pin, ward, staff_id) VALUES(?,?,?,?,?)", (name, role, pin, ward, staff_id))
    user = {u["role"]: dict(u) for u in con.execute("SELECT * FROM users ORDER BY id DESC")}
    nurse_b = dict(con.execute("SELECT * FROM users WHERE name='Nurse Wairimu'").fetchone())
    doctor, lab, records = user["doctor"], user["lab"], user["records"]
    for ward, n in (("Ward A", 6), ("Ward B", 8)):
        for i in range(1, n + 1):
            con.execute("INSERT INTO beds(code, ward, label) VALUES(?,?,?)", ("BED-%s-%02d" % (ward[-1], i), ward, "%02d" % i))
    con.executemany("INSERT INTO medications(code, name, strength, form, allergy_groups, high_alert) VALUES(?,?,?,?,?,?)", MEDS)
    terms.seed(con)

    at(days=12)
    P = {}
    for key, given, family, dob, sex, phone, dx in PATIENTS:
        P[key] = actions.register_patient(con, records, given, family, dob, sex, phone, dx)
    con.execute("INSERT INTO allergies(patient_id, substance, reaction) VALUES(?,?,?)", (P["jane"], "Penicillin", "rash"))
    con.execute("INSERT INTO allergies(patient_id, substance, reaction) VALUES(?,?,?)", (P["esther"], "Aspirin", "wheeze"))
    con.execute("UPDATE patients SET portal_pin='1357' WHERE id=?", (P["jane"],))
    con.execute("UPDATE patients SET portal_pin='2468' WHERE id=?", (P["lucy"],))
    for key, ward, bed in (("david", "Ward B", "07"), ("amina", "Ward B", "08"), ("lucy", "Ward A", "05")):
        actions.admit(con, records, P[key], ward, bed)

    now = dt.datetime.now().replace(microsecond=0)

    # David: discharged 8 days ago with a follow-up that was yesterday. He did not attend. (row 5)
    at(days=8)
    actions.discharge(con, doctor, P["david"], "Take amlodipine every morning. Reduce salt. Return if headaches or chest pain.",
                      now - dt.timedelta(days=1), "Hypertension clinic")
    at(days=6)
    actions.record_checkin(con, P["david"], con.execute("SELECT id FROM checkins WHERE patient_id=? ORDER BY due_at", (P["david"],)).fetchone()["id"], "better")

    # Amina: discharged 3 days ago and nobody arranged follow-up. Nobody acknowledged it either. (row 4, escalated)
    at(days=3)
    actions.discharge(con, doctor, P["amina"], "Use the blue inhaler when wheezy and the brown inhaler twice daily. Return if breathless at rest.")
    careloop.sweep(con)

    # Lucy: discharged 2 days ago with a follow-up in 5 days and one test still outstanding.
    at(days=2, hours=2)
    actions.order_test(con, doctor, P["lucy"], "TSH")
    at(days=2)
    actions.discharge(con, doctor, P["lucy"], "Finish the full antibiotic course. Drink plenty of water. Return if fever or back pain comes back.",
                      now + dt.timedelta(days=5), "Medical outpatient clinic")
    for key, ward, bed in (("mary_b", "Ward B", "04"), ("mary_a", "Ward A", "02"), ("peter1", "Ward A", "03"),
                           ("samuel", "Ward B", "01"), ("grace", "Ward B", "02"), ("joseph", "Ward B", "03"),
                           ("brian", "Ward A", "01"), ("esther", "Ward A", "04"), ("jane", "Ward B", "06")):
        actions.admit(con, records, P[key], ward, bed)

    # Samuel: malaria test ordered 4 hours ago, no result. (row 2)
    at(hours=4)
    actions.order_test(con, doctor, P["samuel"], "BS for MPS")

    # Joseph: furosemide due 2 hours ago, not recorded. (row 1)  Jane: one dose given, one due now.
    at(hours=3)
    actions.prescribe(con, doctor, P["joseph"], "MED-FURO40", "40 mg", "PO", 12, 3, first_due=now - dt.timedelta(hours=2))
    rx = actions.prescribe(con, doctor, P["jane"], "MED-ENOX40", "40 mg", "SC", 24, 2, first_due=now - dt.timedelta(hours=3))
    first = con.execute("SELECT id FROM doses WHERE prescription_id=? ORDER BY due_at", (rx,)).fetchone()["id"]
    actions.administer(con, nurse_b, first, "MED-ENOX40", "qr")
    actions.prescribe(con, doctor, P["jane"], "MED-PARA1G", "1 g", "PO", 6, 4, first_due=now - dt.timedelta(minutes=5))
    actions.prescribe(con, doctor, P["mary_b"], "MED-CEFT1G", "1 g", "IV", 24, 2, first_due=now + dt.timedelta(hours=1))
    actions.prescribe(con, doctor, P["mary_a"], "MED-MET500", "500 mg", "PO", 12, 3, first_due=now + dt.timedelta(hours=2))

    # Grace: abnormal CRP available for 50 minutes, not yet reviewed. (row 3)
    at(hours=2)
    oid, _ = actions.order_test(con, doctor, P["grace"], "CRP")
    at(minutes=50)
    actions.enter_result(con, lab, oid, "148 mg/L (reference: below 10)", "abnormal")
    at(minutes=30)
    actions.order_test(con, doctor, P["brian"], "CBC")

    # A second registration that looks like Peter Otieno Ochieng. (row 7)
    at(minutes=10)
    actions.register_patient(con, records, "Peter Ochieng", "Otieno", "1984-12-03", "M", "0700 000 103", "")

    db.set_setting(con, "clock_offset_min", 0)
    careloop.sweep(con)
    for hid, pid in con.execute("SELECT hospital_id, id FROM patients"):
        con.execute("UPDATE patients SET token=? WHERE id=?", (token_for(hid), pid))
    con.commit()
    if not quiet:
        c = careloop.counts(con)
        print("Seeded %s" % path)
        print("  patients: %d   care loops: %s" % (con.execute("SELECT COUNT(*) FROM patients").fetchone()[0],
                                                  ", ".join("%s %d" % kv for kv in sorted(c.items()))))
        print("  staff PINs: " + ", ".join("%s %s (ID %s)" % (n, p, i) for n, _r, p, _w, i in STAFF))
        print("  patient portal PINs: Jane Mwangi 1357, Lucy Nyambura 2468")
    con.close()


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else None)
