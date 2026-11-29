"""Identity matching. Pure functions, no database access.

Two kinds of finding, and they must not be confused:
  LOOKALIKE           two different people whose names could be mixed up (alert staff)
  POSSIBLE_DUPLICATE  probably one person holding two records (flag for the records office)
Oravi never merges records. A person decides.
"""
import difflib
import re
import unicodedata

NAME_MIN = 0.85        # name similarity needed for either finding
WEAK_NAME_MIN = 0.60   # enough when phone and date of birth both agree


def norm_name(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return [t for t in re.split(r"[^a-z]+", s) if t]


def name_similarity(a, b):
    """0..1. Token order is ignored, so 'Otieno Peter' equals 'Peter Otieno'."""
    ta = sorted(norm_name(a["given"] + " " + a["family"]))
    tb = sorted(norm_name(b["given"] + " " + b["family"]))
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()


def dob_relation(a, b):
    """same, swapped (day and month exchanged), one_digit (a single typing slip) or different."""
    if not a or not b:
        return "different"
    if a == b:
        return "same"
    try:
        ya, ma, da = a.split("-")
        yb, mb, db_ = b.split("-")
    except ValueError:
        return "different"
    if ya == yb and ma == db_ and da == mb:
        return "swapped"
    if len(a) == len(b) and sum(1 for x, y in zip(a, b) if x != y) == 1:
        return "one_digit"
    return "different"


def _digits(p):
    d = re.sub(r"\D", "", p or "")
    return d[-9:] if len(d) >= 9 else ""


def phone_match(a, b):
    return bool(_digits(a)) and _digits(a) == _digits(b)


def compare(a, b):
    """Return None, or a dict with kind, score and plain-language reasons."""
    sim = name_similarity(a, b)
    dob = dob_relation(a["dob"], b["dob"])
    phone = phone_match(a["phone"], b["phone"])
    reasons = []
    if sim >= 0.999:
        reasons.append("same name")
    elif sim >= NAME_MIN:
        reasons.append("very similar name (%d%%)" % round(sim * 100))
    if dob == "same":
        reasons.append("same date of birth")
    elif dob == "swapped":
        reasons.append("day and month of birth look swapped")
    elif dob == "one_digit":
        reasons.append("dates of birth differ by one digit")
    if phone:
        reasons.append("same phone number")

    if sim >= NAME_MIN and (dob != "different" or phone):
        return {"kind": "POSSIBLE_DUPLICATE", "score": round(sim, 3), "reasons": reasons}
    if sim >= WEAK_NAME_MIN and dob == "same" and phone:
        reasons.insert(0, "partly matching name (%d%%)" % round(sim * 100))
        return {"kind": "POSSIBLE_DUPLICATE", "score": round(sim, 3), "reasons": reasons}
    if sim >= NAME_MIN:
        reasons.append("different date of birth and phone")
        return {"kind": "LOOKALIKE", "score": round(sim, 3), "reasons": reasons}
    return None


def findings_for(patient, others):
    out = []
    for o in others:
        if o["id"] == patient["id"]:
            continue
        m = compare(patient, o)
        if m:
            m["other"] = o
            out.append(m)
    return sorted(out, key=lambda m: -m["score"])
