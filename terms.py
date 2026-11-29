"""Clinical Language Engine.

Each department keeps its own words. Every word points at one validated concept, so a doctor's
"CBC", the laboratory's "FBC" and the patient's "Full blood count" are one linked order.

Unknown words are never guessed silently: Oravi suggests the closest known concept using local
text similarity (no cloud, no AI call at run time) and the order waits until laboratory staff
validate the mapping. Similar names are not always the same test (Hb is not HbA1c).

LOINC codes below are illustrative and must be checked by the laboratory against its own LOINC
release before real use.
"""
import difflib
import re

# code, standard display, LOINC, turnaround minutes, doctor term, lab term, patient term, other validated terms
CONCEPTS = [
    ("FBC", "Complete blood count panel", "58410-2", 120, "CBC", "FBC", "Full blood count",
     ["complete blood count", "full haemogram", "full hemogram", "haemogram", "hemogram", "FHG"]),
    ("UEC", "Renal function panel", "24362-6", 180, "U&E", "UEC", "Kidney function test",
     ["urea and electrolytes", "U/E/C", "UECs", "RFT", "renal function test", "kidney function"]),
    ("LFT", "Hepatic function panel", "24325-3", 180, "LFT", "LFTs", "Liver function test",
     ["liver panel", "hepatic panel", "liver function"]),
    ("HBA1C", "Hemoglobin A1c", "4548-4", 240, "HbA1c", "HbA1c", "Long-term blood sugar test",
     ["A1c", "glycated haemoglobin", "glycated hemoglobin", "glycosylated haemoglobin"]),
    ("HB", "Hemoglobin", "718-7", 60, "Hb", "Hb", "Blood level (haemoglobin)",
     ["Hgb", "haemoglobin", "hemoglobin", "haemoglobin level"]),
    ("RBS", "Glucose, random", "2345-7", 30, "RBS", "Random glucose", "Blood sugar test",
     ["random blood sugar", "blood glucose", "blood sugar"]),
    ("MPS", "Malaria smear", "32700-7", 60, "BS for MPS", "Malaria smear", "Malaria test",
     ["MPS", "malaria parasites", "blood slide", "malaria slide", "BS MPS"]),
    ("CRP", "C-reactive protein", "1988-5", 120, "CRP", "CRP", "Inflammation test",
     ["c reactive protein"]),
    ("UA", "Urinalysis panel", "24356-8", 60, "Urinalysis", "U/A", "Urine test",
     ["urine analysis", "urine dipstick"]),
    ("TSH", "Thyrotropin", "3016-3", 240, "TSH", "TSH", "Thyroid test",
     ["thyroid stimulating hormone", "thyroid function"]),
]

SUGGEST_MIN = 0.72     # below this Oravi offers no suggestion at all


def norm(term):
    return re.sub(r"[^a-z0-9]+", "", (term or "").lower())


def seed(con):
    for code, display, loinc, tat, dterm, lterm, pterm, others in CONCEPTS:
        cur = con.execute("INSERT INTO concepts(code, display, loinc, tat_min, doctor_term, lab_term, patient_term) "
                          "VALUES(?,?,?,?,?,?,?)", (code, display, loinc, tat, dterm, lterm, pterm))
        cid = cur.lastrowid
        for t in [code, display, dterm, lterm, pterm] + others:
            con.execute("INSERT OR IGNORE INTO terms(term, term_norm, concept_id, status, source) "
                        "VALUES(?,?,?,'validated','seed')", (t, norm(t), cid))


def suggest(con, term):
    """Closest validated term, or (None, 0). A suggestion only: a person must validate it."""
    n = norm(term)
    best, best_score = None, 0.0
    for row in con.execute("SELECT term_norm, concept_id FROM terms WHERE status='validated'"):
        s = difflib.SequenceMatcher(None, n, row["term_norm"]).ratio()
        if s > best_score:
            best, best_score = row["concept_id"], s
    if best_score < SUGGEST_MIN:
        return None, round(best_score, 2)
    return best, round(best_score, 2)


def resolve(con, term):
    """Return (status, concept_id, term_id).

    status is 'validated' (safe to order), or 'pending' (held for laboratory validation).
    """
    n = norm(term)
    row = con.execute("SELECT * FROM terms WHERE term_norm=?", (n,)).fetchone()
    if row and row["status"] == "validated":
        return "validated", row["concept_id"], row["id"]
    if row:
        if row["status"] == "rejected":      # asked again: put it back in front of the laboratory
            con.execute("UPDATE terms SET status='pending' WHERE id=?", (row["id"],))
        return "pending", None, row["id"]
    cid, score = suggest(con, term)
    cur = con.execute("INSERT INTO terms(term, term_norm, concept_id, status, source, score) "
                      "VALUES(?,?,?,'pending','suggested',?)", (term.strip(), n, cid, score))
    return "pending", None, cur.lastrowid
