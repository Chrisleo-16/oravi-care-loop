"""Seed synthetic demo data. Every name, number and record here is fictional.

Usage: python seed.py   (wipes and recreates oravi.db)
The demo clock is fixed at DEMO_NOW so the demo is deterministic.
Includes the brief section 7 hero pair, 12 look-alike pairs, 8 duplicate pairs,
and extra patients that trigger every Care Loop gap type.
"""
import hashlib
import os
import random
import sys
from datetime import datetime, timedelta

from db import connect, init_schema, set_now, DEFAULT_DB, audit, fmt
import matching

DEMO_NOW = datetime(2026, 11, 29, 8, 30, 0)
CREATED = "2026-11-20 09:00:00"


def token(hospital_id):
    # Opaque and deterministic for the demo. Production must use secrets.token_urlsafe().
    return hashlib.sha256(f"oravi-demo-salt:{hospital_id}".encode()).hexdigest()[:20]


def hid(n):
    return f"GNR-{n:06d}"


# frozen staff (brief section 7)
STAFF = [
    (1, "Nurse Wairimu", "nurse", "1111"),
    (2, "Nurse Odhiambo", "nurse", "2222"),
    (3, "Records Officer Patel", "records", "3333"),
    (4, "Dr Mutua", "doctor", "4444"),
]

# Additive Care Loop accounts (not allowed in frozen staff.role)
# Jane Wambui Njeri is patient 41.
CARE_STAFF = [
    (101, "Lab Wafula", "lab", "5555", None),
    (102, "Coordinator Chebet", "coordinator", "6666", None),
    (103, "Jane Wambui Njeri (demo patient)", "patient", "7777", 41),
]


def P(pid, number, first, last, dob, sex, phone, middle=None, sha=None):
    return (pid, hid(number), first, middle, last, sex, dob, phone, sha, 0, CREATED)


# ---- identity traps (brief section 7) ----
# ids 1-2 hero; 3-24 look-alikes L2-L12; 25-40 duplicates D1-D8
PATIENTS = [
    # L1 hero
    P(1, 107, "Mohammed", "HASSAN", "1972-03-14", "M", "0712000431", "Ahmed"),
    P(2, 112, "Mohamed", "ALI", "1965-11-02", "M", "0722000118", "Ahmed"),
    # L2 Harpreet Kaur x2
    P(3, 201, "Harpreet", "Kaur", "1988-04-11", "F", "0712000201"),
    P(4, 202, "Harpreet", "Kaur", "1992-09-23", "F", "0712000202"),
    # L3 twins
    P(5, 203, "Wanjiru", "Kamau", "2019-06-02", "F", "0712000203"),
    P(6, 204, "Wambui", "Kamau", "2019-06-02", "F", "0712000204"),
    # L4 mother / baby
    P(7, 205, "Faith", "Odhiambo", "1994-02-02", "F", "0711555000", "Achieng"),
    P(8, 206, "Baby of Faith Achieng", "Odhiambo", "2026-11-27", "F", "0711555000"),
    # L5 Brian / Bryan
    P(9, 207, "Brian", "Kiprop", "1991-01-15", "M", "0712000207", "Kiprono"),
    P(10, 208, "Bryan", "Kiprop", "1987-08-19", "M", "0712000208", "Kiprono"),
    # L6 Fatuma / Fatma
    P(11, 209, "Fatuma", "Abdi", "1986-03-03", "F", "0712000209", "Hassan"),
    P(12, 210, "Fatma", "Abdi", "1979-12-12", "F", "0712000210", "Hasan"),
    # L7 John Mwangi Kamau / Kariuki
    P(13, 211, "John", "Kamau", "1975-05-05", "M", "0712000211", "Mwangi"),
    P(14, 212, "John", "Kariuki", "1982-10-10", "M", "0712000212", "Mwangi"),
    # L8 Aisha / Aysha
    P(15, 213, "Aisha", "Mohamed", "1993-07-21", "F", "0712000213"),
    P(16, 214, "Aysha", "Mohammed", "1989-01-30", "F", "0712000214"),
    # L9 Gurpreet Singh Sandhu / Sohal
    P(17, 215, "Gurpreet", "Sandhu", "1984-06-16", "M", "0712000215", "Singh"),
    P(18, 216, "Gurpreet", "Sohal", "1990-02-28", "M", "0712000216", "Singh"),
    # L10 Mercy Wanjiku / Wanjiru
    P(19, 217, "Mercy", "Wanjiku", "1996-11-11", "F", "0712000217"),
    P(20, 218, "Mercy", "Wanjiru", "1998-04-04", "F", "0712000218"),
    # L11 Peter Otieno Ouma / Owuor
    P(21, 219, "Peter", "Ouma", "1978-08-08", "M", "0712000219", "Otieno"),
    P(22, 220, "Peter", "Owuor", "1983-03-18", "M", "0712000220", "Otieno"),
    # L12 Grace Akinyi / Grace Akini
    P(23, 221, "Grace", "Akinyi", "1993-09-09", "F", "0712000221"),
    P(24, 222, "Grace", "Akini", "1990-12-01", "F", "0712000222"),
    # D1 typo
    P(25, 281, "Wanjiku", "Mwangi", "1985-02-14", "F", "0713000001", "Njeri"),
    P(26, 282, "Wanjku", "Mwangi", "1985-02-14", "F", "0713000002", "Njeri"),
    # D2 name order
    P(27, 283, "Ochieng", "Omondi", "1981-07-07", "M", "0713000003", "Daniel"),
    P(28, 284, "Daniel", "Omondi", "1981-07-07", "M", "0713000004", "Ochieng"),
    # D3 day-month swap, same phone
    P(29, 285, "Halima", "Noor", "1990-04-07", "F", "0713888000", "Yusuf"),
    P(30, 286, "Halima", "Noor", "1990-07-04", "F", "0713888000", "Yusuf"),
    # D4 missing middle name
    P(31, 287, "Rajinder", "Bhamra", "1976-11-20", "F", "0713000005", "Kaur"),
    P(32, 288, "Rajinder", "Bhamra", "1976-11-20", "F", "0713000006"),
    # D5 spelling Hussein / Husein, same DOB
    P(33, 2110, "Hussein", "Farah", "1979-02-11", "M", "0711000000", "Ali"),  # will fix hospital ids below if needed
    P(34, 2880, "Husein", "Farah", "1979-02-11", "M", "0733000000", "Ali"),
    # D6 one-digit DOB, new phone
    P(35, 289, "Kevin", "Rotich", "1988-05-12", "M", "0713000007", "Kipchoge"),
    P(36, 290, "Kevin", "Rotich", "1988-05-13", "M", "0723000008", "Kipchoge"),
    # D7 middle initial
    P(37, 291, "Esther", "Musyoka", "1992-08-08", "F", "0713000009", "Mueni"),
    P(38, 292, "Esther", "Musyoka", "1992-08-08", "F", "0713000010", "M."),
    # D8 same DOB spelling (same person vs look-alike contrast with hero)
    P(39, 293, "Mohamed", "Osman", "1974-06-01", "M", "0713000011", "Abdi"),
    P(40, 294, "Mohammed", "Osman", "1974-06-01", "M", "0723000012", "Abdi"),
    # Care Loop extras
    P(41, 2810, "Jane", "Njeri", "1988-05-14", "F", "0700000101", "Wambui"),
    P(42, 303, "Joseph", "Njoroge", "1970-11-02", "M", "0700000104", "Kariuki"),
    P(43, 304, "Lydia", "Were", "1995-02-20", "F", "0700000105", "Atieno"),
    P(44, 305, "Samuel", "Kyalo", "1962-09-09", "M", "0700000106", "Mutua"),
]

# Fix D5 hospital IDs to be GNR-NNNNNN with 6 digits - P() uses hid(n) so 2110 -> GNR-002110, 2880 -> GNR-002880. Fine.
# Jane was hid(2810)=GNR-002810 so it does not collide with D1 GNR-000281.

GROUND = []
# look-alike groups L1-L12 (pairs)
for i, (a, b, label) in enumerate([
    (1, 2, "hero"), (3, 4, "harpreet"), (5, 6, "twins"), (7, 8, "mother_baby"),
    (9, 10, "brian"), (11, 12, "fatuma"), (13, 14, "john_mwangi"), (15, 16, "aisha"),
    (17, 18, "gurpreet"), (19, 20, "mercy"), (21, 22, "peter_otieno"), (23, 24, "grace"),
], start=1):
    GROUND.append((a, f"L{i}-A", f"L{i}", label))
    GROUND.append((b, f"L{i}-B", f"L{i}", label))
for i, (a, b, label) in enumerate([
    (25, 26, "dup_typo"), (27, 28, "dup_order"), (29, 30, "dup_dob_swap"),
    (31, 32, "dup_middle"), (33, 34, "dup_spelling"), (35, 36, "dup_one_digit"),
    (37, 38, "dup_initial"), (39, 40, "dup_mohamed"),
], start=1):
    GROUND.append((a, f"D{i}", None, label))
    GROUND.append((b, f"D{i}", None, label))
for pid in (41, 42, 43, 44):
    GROUND.append((pid, f"C{pid}", None, "care_loop"))

# admissions: ward, bed, admitted_at, discharged_at
# Hero: W1 bed 7 and 12, currently admitted
# Some look-alikes admitted as the brief describes
ADM = [
    (1, "W1", "7", "2026-11-27 09:00:00", None),
    (2, "W1", "12", "2026-11-27 10:00:00", None),
    (3, "W2", "3", "2026-11-28 08:00:00", None),
    (4, "W3", "5", "2026-11-28 09:00:00", None),
    (5, "W4", "1", "2026-11-28 11:00:00", None),
    (6, "W4", "2", "2026-11-28 11:00:00", None),
    (7, "W3", "8", "2026-11-27 16:00:00", None),
    (8, "W3", "9", "2026-11-27 18:00:00", None),
    (41, "W2", "6", "2026-11-27 09:00:00", None),  # Jane, admitted (discharge in the demo)
    (42, "W1", "4", "2026-11-25 10:00:00", "2026-11-28 15:00:00"),  # Joseph, discharged, no follow-up
    (43, "W2", "10", "2026-11-15 08:00:00", "2026-11-19 11:00:00"),  # Lydia, missed follow-up
    (44, "W1", "2", "2026-11-22 14:00:00", "2026-11-26 10:00:00"),  # Samuel, worsening check-in
]

ALLERGIES = [
    (1, "Sulfonamides", "rash"),
    (44, "Sulfa drugs", "rash"),
]

DIAGNOSES = [
    (1, "Community-acquired pneumonia", 1),
    (1, "Hypertension", 1),
    (2, "Type 2 diabetes", 1),
    (2, "Diabetic foot ulcer", 1),
    (41, "Observation after minor surgery (synthetic)", 1),
    (42, "Chest infection (synthetic)", 1),
    (43, "Post-operative recovery (synthetic)", 1),
    (44, "Blood sugar management (synthetic)", 1),
]

# med_orders: patient, drug, dose, route, frequency, next_due, high_alert
# Rule 1: Hassan Ceftriaxone due, not given; Ali insulin due, not given
# Control: Hassan Amlodipine already given; Jane Paracetamol already given; Jane future dose no gap
MEDS = [
    (1, 1, "Ceftriaxone", "1 g", "IV", "24-hourly", "2026-11-29 07:00:00", 0),
    (2, 1, "Amlodipine", "5 mg", "PO", "daily", "2026-11-29 06:00:00", 0),
    (3, 2, "Soluble insulin", "10 units", "SC", "with breakfast", "2026-11-29 07:00:00", 1),
    (4, 2, "Metformin", "500 mg", "PO", "daily", "2026-11-29 12:00:00", 0),
    (5, 41, "Paracetamol", "1 g", "oral", "8-hourly", "2026-11-29 06:00:00", 0),
    (6, 41, "Paracetamol", "1 g", "oral", "8-hourly", "2026-11-29 14:00:00", 0),
]

# confirmations + med_given for controls (orders 2 and 5)
CONFS = [
    (1, 1, 1, "patient_stated", None, 1, "2026-11-29 06:05:00"),
    (2, 41, 1, "patient_stated", None, 1, "2026-11-29 06:10:00"),
]
GIVEN = [
    (1, 2, 1, 1, "2026-11-29 06:10:00"),
    (2, 5, 1, 2, "2026-11-29 06:15:00"),
]

# tests: Hassan FBC in_lab overdue (ordered 50 min ago, expected 45) — rule 2
# Ali HbA1c ready, abnormal, unreviewed — rule 3
# Jane FBC released and reviewed — control
TESTS = [
    (1, 1, "Full blood count (FBC)", "in_lab", "2026-11-29 07:40:00", "2026-11-29 07:50:00", 45),
    (2, 2, "HbA1c", "ready", "2026-11-28 09:00:00", "2026-11-29 05:00:00", 1440),
    (3, 41, "Full blood count (FBC)", "released", "2026-11-28 10:00:00", "2026-11-28 13:00:00", 240),
]
TEST_RESULTS = [
    (2, "Synthetic value outside the demo reference range", "abnormal", "2026-11-29 05:00:00"),
    (3, "Synthetic value within the demo reference range", "normal", "2026-11-28 13:00:00"),
]
TEST_REVIEWS = [
    (3, 4, "2026-11-28 15:00:00"),
]

FOLLOWUPS = [
    (1, 43, "Surgical outpatient clinic", "2026-11-28 10:00:00", "2026-11-19 10:30:00", "scheduled"),
    (2, 44, "Medical outpatient clinic", "2026-12-03 09:00:00", "2026-11-26 09:30:00", "scheduled"),
]
CHECKINS = [
    (1, 44, "2026-11-28 08:00:00", "same", ""),
    (2, 44, "2026-11-29 07:10:00", "worse", "Feeling dizzy since last night."),
]
PLANS = [
    (43, "Keep the wound clean and dry. Attend the clinic review.", "2026-11-19 11:00:00"),
    (44, "Take medicines as prescribed. Check in every two days. Report if you feel worse.", "2026-11-26 10:00:00"),
    (42, "Finish the oral course as prescribed. Rest. Return if breathing becomes harder.", "2026-11-28 15:00:00"),
]


def accuracy(conn):
    """Compare all_pairs() with ground_truth. The matcher does not read this table."""
    patients = [dict(r) for r in conn.execute("SELECT * FROM patients")]
    truth = {r["patient_id"]: dict(r) for r in conn.execute("SELECT * FROM ground_truth")}
    dup_pairs, look_pairs = set(), set()
    by_person, by_look = {}, {}
    for pid, t in truth.items():
        by_person.setdefault(t["person_key"], []).append(pid)
        if t["lookalike_group"]:
            by_look.setdefault(t["lookalike_group"], []).append(pid)
    for ids in by_person.values():
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                # same person_key and not a look-alike group (those are different people)
                if truth[a]["lookalike_group"] and truth[a]["lookalike_group"] == truth[b]["lookalike_group"]:
                    continue
                if truth[a]["person_key"].startswith("D"):
                    dup_pairs.add((a, b))
    for ids in by_look.values():
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                look_pairs.add((a, b))
    found_dup, found_look = set(), set()
    wrong_kind = 0
    unplanned = []
    for m in matching.all_pairs(patients):
        pair = (m.a_id, m.b_id)
        if m.kind == "POSSIBLE_DUPLICATE":
            if pair in dup_pairs:
                found_dup.add(pair)
            elif pair in look_pairs:
                wrong_kind += 1
            else:
                unplanned.append(m)
        elif m.kind == "LOOKALIKE":
            if pair in look_pairs:
                found_look.add(pair)
            elif pair in dup_pairs:
                wrong_kind += 1
            else:
                unplanned.append(m)
    return {
        "dup_caught": len(found_dup), "dup_total": len(dup_pairs),
        "look_caught": len(found_look), "look_total": len(look_pairs),
        "wrong_kind": wrong_kind, "unplanned": len(unplanned),
        "dup_misses": sorted(dup_pairs - found_dup),
        "look_misses": sorted(look_pairs - found_look),
        "dup_recall": (len(found_dup) / len(dup_pairs)) if dup_pairs else 1.0,
        "look_recall": (len(found_look) / len(look_pairs)) if look_pairs else 1.0,
    }


def seed(path=None):
    path = path or DEFAULT_DB
    if path != ":memory:" and os.path.exists(path):
        os.remove(path)
    conn = connect(path)
    init_schema(conn)
    conn.executemany("INSERT INTO staff(id,name,role,pin) VALUES(?,?,?,?)", STAFF)
    conn.executemany(
        "INSERT INTO patients(id,hospital_id,first_name,middle_name,last_name,sex,dob,phone,sha_number,"
        "is_temporary,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", PATIENTS)
    for p in PATIENTS:
        conn.execute("INSERT INTO passport_tokens(patient_id,token) VALUES(?,?)", (p[0], token(p[1])))
    conn.executemany("INSERT INTO care_loop_staff(id,name,role,pin,patient_id) VALUES(?,?,?,?,?)", CARE_STAFF)
    conn.executemany(
        "INSERT INTO admissions(patient_id,ward,bed,admitted_at,discharged_at) VALUES(?,?,?,?,?)", ADM)
    # discharge plans use admission ids: look up by patient + discharged_at
    for patient_id, plan, at in PLANS:
        row = conn.execute("SELECT id FROM admissions WHERE patient_id=? AND discharged_at IS NOT NULL",
                           (patient_id,)).fetchone()
        if row:
            conn.execute("INSERT INTO discharge_plans(admission_id,care_plan,created_at) VALUES(?,?,?)",
                         (row["id"], plan, at))
    conn.executemany("INSERT INTO allergies(patient_id,substance,reaction) VALUES(?,?,?)", ALLERGIES)
    conn.executemany("INSERT INTO diagnoses(patient_id,name,active) VALUES(?,?,?)", DIAGNOSES)
    conn.executemany(
        "INSERT INTO med_orders(id,patient_id,drug,dose,route,frequency,next_due,high_alert) VALUES(?,?,?,?,?,?,?,?)",
        MEDS)
    conn.executemany(
        "INSERT INTO confirmations(id,patient_id,staff_id,method,second_staff_id,ok,at) VALUES(?,?,?,?,?,?,?)", CONFS)
    conn.executemany(
        "INSERT INTO med_given(id,order_id,staff_id,confirmation_id,given_at) VALUES(?,?,?,?,?)", GIVEN)
    conn.executemany(
        "INSERT INTO tests(id,patient_id,name,status,ordered_at,updated_at,expected_minutes) VALUES(?,?,?,?,?,?,?)",
        TESTS)
    conn.executemany("INSERT INTO test_results(test_id,value_text,flag,resulted_at) VALUES(?,?,?,?)", TEST_RESULTS)
    conn.executemany("INSERT INTO test_reviews(test_id,staff_id,reviewed_at) VALUES(?,?,?)", TEST_REVIEWS)
    conn.executemany("INSERT INTO followups(id,patient_id,clinic,scheduled_at,created_at,status) VALUES(?,?,?,?,?,?)",
                     FOLLOWUPS)
    conn.executemany("INSERT INTO checkins(id,patient_id,created_at,feeling,note) VALUES(?,?,?,?,?)", CHECKINS)
    conn.executemany("INSERT INTO ground_truth(patient_id,person_key,lookalike_group,trap) VALUES(?,?,?,?)", GROUND)
    set_now(conn, DEMO_NOW)
    # After seeding, run all_pairs() and insert flags (brief section 7).
    patients = [dict(r) for r in conn.execute("SELECT * FROM patients")]
    for m in matching.all_pairs(patients):
        conn.execute(
            "INSERT INTO flags(patient_a,patient_b,kind,score,reasons,status) VALUES(?,?,?,?,?,'open')",
            (m.a_id, m.b_id, m.kind, m.score, "; ".join(m.reasons)))
    audit(conn, None, "seeded_demo_data", None, "synthetic data")
    conn.commit()
    return conn


if __name__ == "__main__":
    random.seed(42)
    conn = seed(sys.argv[1] if len(sys.argv) > 1 else None)
    acc = accuracy(conn)
    print(f"Seeded synthetic demo data. Demo clock: {fmt(DEMO_NOW)}. "
          f"Flags: {conn.execute('SELECT COUNT(*) FROM flags').fetchone()[0]}.")
    print(f"Accuracy: duplicates {acc['dup_caught']}/{acc['dup_total']} "
          f"(recall {acc['dup_recall']:.2f}), look-alikes {acc['look_caught']}/{acc['look_total']} "
          f"(recall {acc['look_recall']:.2f}), wrong kind {acc['wrong_kind']}, unplanned {acc['unplanned']}.")
    if acc["dup_misses"]:
        print("  Duplicate misses:", acc["dup_misses"])
    if acc["look_misses"]:
        print("  Look-alike misses:", acc["look_misses"])
    conn.close()
