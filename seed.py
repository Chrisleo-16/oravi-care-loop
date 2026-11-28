"""Seed synthetic demo data. Every name, number and record here is fictional.

Usage: python seed.py   (wipes and recreates instance/oravi.db)
The demo clock is fixed at DEMO_NOW so the demo is deterministic.
"""
import hashlib
import os
import sys
from datetime import datetime

from db import connect, init_schema, set_now, DEFAULT_DB, audit

DEMO_NOW = datetime(2026, 11, 29, 8, 30)
DEMO_PIN = "1234"


def token(mrn):
    # Opaque and deterministic for the demo. Production must use secrets.token_urlsafe().
    return hashlib.sha256(f"oravi-demo-salt:{mrn}".encode()).hexdigest()[:20]


STAFF = [
    (1, "nurse.akinyi", "Nurse Akinyi (demo)", "nurse", None),
    (2, "dr.omondi", "Dr Omondi (demo)", "doctor", None),
    (3, "lab.wafula", "Lab Wafula (demo)", "lab", None),
    (4, "records.njeri", "Records Njeri (demo)", "records", None),
    (5, "coord.chebet", "Coordinator Chebet (demo)", "coordinator", None),
    (6, "patient.jane", "Jane Mwangi (demo patient)", "patient", 1),
]

# id, mrn, name, dob, sex, phone, village, ward, bed, allergies, stage, discharged_at
PATIENTS = [
    (1, "ORV-00281", "Jane Mwangi", "1988-05-14", "F", "0700 000 101", "Thika", "Ward B", "06", "", "admitted", None),
    (2, "ORV-00301", "Mary Wanjiku", "1984-03-12", "F", "0700 000 102", "Kiambu", "Ward B", "04", "", "admitted", None),
    (3, "ORV-00302", "Mary Wanjiku", "1991-07-30", "F", "0700 000 103", "Nyeri", "Ward C", "02", "Penicillin", "admitted", None),
    (4, "ORV-00303", "John Kamau", "1970-11-02", "M", "0700 000 104", "Murang'a", None, None, "", "discharged", "2026-11-28 15:00"),
    (5, "ORV-00304", "Grace Achieng", "1995-02-20", "F", "0700 000 105", "Kisumu", None, None, "", "discharged", "2026-11-19 11:00"),
    (6, "ORV-00305", "Samuel Mutua", "1962-09-09", "M", "0700 000 106", "Machakos", None, None, "Sulfa drugs", "discharged", "2026-11-26 10:00"),
    (7, "ORV-00306", "Peter Otieno", "1979-01-05", "M", "0700 000 107", "Siaya", "Ward A", "11", "", "admitted", None),
    (8, "ORV-00307", "Otieno Peter", "1979-01-05", "M", "0700-000-107", "Siaya", None, None, "", "returned", None),
]

ENCOUNTERS = [
    (1, "2026-11-27 09:00", None, "Synthetic case: observation after minor surgery.", ""),
    (2, "2026-11-28 20:00", None, "Synthetic case: fever under investigation.", ""),
    (3, "2026-11-28 18:00", None, "Synthetic case: dehydration, rehydrating.", ""),
    (4, "2026-11-25 10:00", "2026-11-28 15:00", "Synthetic case: chest infection, improving.",
     "Finish the oral course as prescribed. Rest. Return if breathing becomes harder."),
    (5, "2026-11-15 08:00", "2026-11-19 11:00", "Synthetic case: post-operative recovery.",
     "Keep the wound clean and dry. Attend the clinic review."),
    (6, "2026-11-22 14:00", "2026-11-26 10:00", "Synthetic case: blood sugar management.",
     "Take medicines as prescribed. Check in every two days. Report if you feel worse."),
    (7, "2026-11-28 22:00", None, "Synthetic case: abdominal pain under review.", ""),
    (8, "2026-10-01 09:00", "2026-10-04 12:00", "Synthetic case: earlier admission.", "Earlier visit care plan."),
    (8, "2026-11-29 06:00", None, "Synthetic case: returned with the same complaint.", ""),
]

# id, patient, drug, dose, route, scheduled_at, prescribed_by, nurse, status
PRESCRIPTIONS = [
    (1, 1, "Paracetamol", "1 g", "oral", "2026-11-29 06:00", 2, 1, "active"),   # administered (control)
    (2, 2, "Paracetamol", "1 g", "oral", "2026-11-29 06:00", 2, 1, "active"),   # RULE 1: not recorded
    (3, 3, "Oral rehydration salts", "200 ml", "oral", "2026-11-29 07:00", 2, 1, "active"),  # RULE 1
    (4, 1, "Paracetamol", "1 g", "oral", "2026-11-29 12:00", 2, 1, "active"),   # due later, no gap yet
]
ADMINISTRATIONS = [(1, 1, "2026-11-29 06:10", 1)]

# id, patient, test, ordered_by, ordered_at, due_at, status
LAB_ORDERS = [
    (1, 2, "Full blood count (FBC)", 2, "2026-11-29 01:00", "2026-11-29 04:00", "ordered"),   # RULE 2 (high, >4h)
    (2, 3, "Urea and electrolytes", 2, "2026-11-28 23:00", "2026-11-29 03:00", "resulted"),   # RULE 3
    (3, 1, "Full blood count (FBC)", 2, "2026-11-28 10:00", "2026-11-28 14:00", "resulted"),  # reviewed (control)
    (4, 6, "HbA1c", 2, "2026-11-25 09:00", "2026-11-27 09:00", "resulted"),                   # reviewed
]
# id, order, value, flag, resulted_at, reviewed_by, reviewed_at
LAB_RESULTS = [
    (1, 2, "Synthetic value outside the demo reference range", "abnormal", "2026-11-29 05:00", None, None),
    (2, 3, "Synthetic value within the demo reference range", "normal", "2026-11-28 13:00", 2, "2026-11-28 15:00"),
    (3, 4, "Synthetic value", "normal", "2026-11-27 08:00", 2, "2026-11-27 10:00"),
]
# id, patient, clinic, scheduled_at, created_at, status
FOLLOWUPS = [
    (1, 5, "Surgical outpatient clinic", "2026-11-28 10:00", "2026-11-19 10:30", "scheduled"),  # RULE 5 missed
    (2, 6, "Medical outpatient clinic", "2026-12-03 09:00", "2026-11-26 09:30", "scheduled"),   # future
]
# id, patient, created_at, feeling, note
CHECKINS = [
    (1, 6, "2026-11-28 08:00", "same", ""),
    (2, 6, "2026-11-29 07:10", "worse", "Feeling dizzy since last night."),  # RULE 6
]
# RULE 4: John Kamau (4) discharged with no follow-up.
# RULE 7: Peter Otieno (7) and Otieno Peter (8): same DOB and phone.
# Look-alike, not duplicate: the two Mary Wanjiku records (2, 3) differ in DOB, phone and village.


def seed(path=None):
    path = path or DEFAULT_DB
    if path != ":memory:" and os.path.exists(path):
        os.remove(path)
    conn = connect(path)
    init_schema(conn)
    for p in PATIENTS:
        conn.execute("INSERT INTO patients(id,mrn,passport_token,full_name,dob,sex,phone,village,ward,bed,allergies,"
                     "care_stage,discharged_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (p[0], p[1], token(p[1]), *p[2:]))
    for s in STAFF:
        conn.execute("INSERT INTO staff(id,username,display_name,role,pin,patient_id) VALUES(?,?,?,?,?,?)",
                     (s[0], s[1], s[2], s[3], DEMO_PIN, s[4]))
    conn.executemany("INSERT INTO encounters(patient_id,admitted_at,discharged_at,summary,care_plan) VALUES(?,?,?,?,?)", ENCOUNTERS)
    conn.executemany("INSERT INTO prescriptions VALUES(?,?,?,?,?,?,?,?,?)", PRESCRIPTIONS)
    conn.executemany("INSERT INTO administrations VALUES(?,?,?,?)", ADMINISTRATIONS)
    conn.executemany("INSERT INTO lab_orders VALUES(?,?,?,?,?,?,?)", LAB_ORDERS)
    conn.executemany("INSERT INTO lab_results VALUES(?,?,?,?,?,?,?)", LAB_RESULTS)
    conn.executemany("INSERT INTO followups VALUES(?,?,?,?,?,?)", FOLLOWUPS)
    conn.executemany("INSERT INTO checkins(id,patient_id,created_at,feeling,note) VALUES(?,?,?,?,?)", CHECKINS)
    set_now(conn, DEMO_NOW)
    audit(conn, "system", "seed", "seeded_demo_data", None, "synthetic data")
    conn.commit()
    return conn


if __name__ == "__main__":
    seed(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f"Seeded synthetic demo data. Demo clock: {DEMO_NOW:%Y-%m-%d %H:%M}. All demo PINs: {DEMO_PIN}")
