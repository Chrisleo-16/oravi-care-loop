"""Identity matching. Flags only. This module never merges records.

Scoring is deliberately simple and explainable so staff can see why two
records were flagged. Thresholds are demo values and need validation.
"""
import re

DUPLICATE_THRESHOLD = 70


def norm_name(name):
    tokens = re.sub(r"[^a-z ]", " ", (name or "").lower()).split()
    return " ".join(sorted(tokens))


def norm_phone(phone):
    return re.sub(r"\D", "", phone or "")


def score(a, b):
    """Return (score, reasons) for two patient dicts."""
    s, reasons = 0, []
    if norm_name(a["full_name"]) == norm_name(b["full_name"]):
        s += 40
        reasons.append("same name (any word order)")
    if a["dob"] == b["dob"]:
        s += 30
        reasons.append("same date of birth")
    if norm_phone(a.get("phone")) and norm_phone(a.get("phone")) == norm_phone(b.get("phone")):
        s += 25
        reasons.append("same phone number")
    if (a.get("village") or "").lower() == (b.get("village") or "").lower() and a.get("village"):
        s += 5
        reasons.append("same village")
    return s, reasons


def possible_duplicates(patients):
    """Pairs that may be one person. Returns list of (a, b, score, reasons)."""
    out = []
    for i, a in enumerate(patients):
        for b in patients[i + 1:]:
            s, r = score(a, b)
            if s >= DUPLICATE_THRESHOLD:
                out.append((a, b, s, r))
    return out


def look_alikes(patient, patients):
    """Other patients with the same name who are NOT likely the same person.
    Shown as a warning at scan time so staff double check identifiers."""
    out = []
    for p in patients:
        if p["id"] == patient["id"]:
            continue
        s, _ = score(patient, p)
        if norm_name(p["full_name"]) == norm_name(patient["full_name"]) and s < DUPLICATE_THRESHOLD:
            out.append(p)
    return out
