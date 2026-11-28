"""Identity matching (docs/BRIEF.md section 6). Pure functions, no database access.

Flags only. This module never merges records. The matcher must never read
the ground_truth table; callers that score accuracy do that themselves.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz
import jellyfish

# Brief section 6 spelling-variant map.
VARIANT_MAP = {
    "mohammed": "mohamed", "muhammad": "mohamed", "mohamad": "mohamed",
    "muhamed": "mohamed", "mohammad": "mohamed",
    "ahmad": "ahmed",
    "husein": "hussein", "hussain": "hussein",
    "fatma": "fatuma",
    "aysha": "aisha", "aisha": "aisha", "ayesha": "aisha",
    "abdulahi": "abdullahi",
    "yusuf": "yusuf", "yussuf": "yusuf",
    "bryan": "brian",
}

COMMON_SURNAMES = {
    "singh", "kaur", "mohamed", "ahmed", "ali", "hassan",
    "otieno", "ochieng", "kamau", "wanjiku", "mwangi", "odhiambo",
    "kiprop", "cheruiyot",
}


@dataclass
class Match:
    a_id: int            # lower patient id
    b_id: int
    kind: str            # "LOOKALIKE" | "POSSIBLE_DUPLICATE"
    score: float         # 0..1
    reasons: list[str]   # human-readable, shown on screen


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def _starts_with_baby_of(s: str | None) -> bool:
    return bool(re.match(r"^\s*baby\s+of\b", s or "", flags=re.I))


def normalize_name(s: str) -> str:
    s = _strip_accents(s or "").lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^baby of\s+", "", s)
    tokens = [VARIANT_MAP.get(t, t) for t in s.split()]
    return " ".join(tokens)


def _tokens(s: str) -> list[str]:
    return [t for t in normalize_name(s).split() if t]


def display_name(p: dict) -> str:
    return " ".join(x for x in (p.get("first_name"), p.get("middle_name"), p.get("last_name")) if x)


def raw_full_name(p: dict) -> str:
    return display_name(p)


def _ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return fuzz.token_sort_ratio(a, b) / 100.0


def name_similarity(a: dict, b: dict) -> float:
    na, nb = normalize_name(raw_full_name(a)), normalize_name(raw_full_name(b))
    ta, tb = na.split(), nb.split()
    given_a, given_b = " ".join(ta[:2]), " ".join(tb[:2])
    first_last_a = " ".join((ta[0], ta[-1]) if len(ta) >= 2 else ta)
    first_last_b = " ".join((tb[0], tb[-1]) if len(tb) >= 2 else tb)
    scores = [
        _ratio(na, nb),
        _ratio(given_a, given_b),
        _ratio(first_last_a, first_last_b),
    ]
    sa, sb = set(jellyfish.metaphone(t) for t in ta if t), set(jellyfish.metaphone(t) for t in tb if t)
    sa, sb = {c for c in sa if c}, {c for c in sb if c}
    if sa and sa == sb:
        scores.append(0.92)
    return max(scores)


def _given_similarity(a: dict, b: dict) -> float:
    ta, tb = _tokens(raw_full_name(a)), _tokens(raw_full_name(b))
    ga = " ".join(ta[:-1]) if len(ta) > 1 else " ".join(ta)
    gb = " ".join(tb[:-1]) if len(tb) > 1 else " ".join(tb)
    return _ratio(ga, gb)


def dob_relation(a: str | None, b: str | None) -> str:
    if not a or not b:
        return "unknown"
    if a == b:
        return "same"
    def compact(d):
        return d.replace("-", "")
    ca, cb = compact(a), compact(b)
    if len(ca) == 8 and len(cb) == 8:
        try:
            ya, ma, da = a.split("-")
            yb, mb, db = b.split("-")
            if ya == yb and ma == db and da == mb and ma != da:
                return "day_month_swap"
        except ValueError:
            pass
        if sum(x != y for x, y in zip(ca, cb)) == 1:
            return "one_digit"
        if a[:4] == b[:4]:
            return "same_year"
    return "different"


def phone_match(a: str | None, b: str | None) -> bool:
    da, db = re.sub(r"\D", "", a or ""), re.sub(r"\D", "", b or "")
    if len(da) < 9 or len(db) < 9:
        return False
    return da[-9:] == db[-9:]


def _last(p: dict) -> str:
    return normalize_name(p.get("last_name") or (_tokens(raw_full_name(p)) or [""])[-1])


def _first(p: dict) -> str:
    return normalize_name(p.get("first_name") or "")


def compare(a: dict, b: dict) -> Match | None:
    if a["id"] == b["id"]:
        return None
    lo, hi = (a, b) if a["id"] < b["id"] else (b, a)
    reasons: list[str] = []
    sim = name_similarity(lo, hi)
    rel = dob_relation(lo.get("dob"), hi.get("dob"))
    same_phone = phone_match(lo.get("phone"), hi.get("phone"))

    if sim >= 0.85 or rel in {"same", "day_month_swap", "one_digit"} or same_phone:
        if normalize_name(raw_full_name(lo)) != normalize_name(raw_full_name(hi)):
            reasons.append(f"spelling variant {raw_full_name(lo)}/{raw_full_name(hi)}")
        else:
            reasons.append("same name (any word order)")
    if rel == "same":
        reasons.append("same date of birth")
    elif rel == "day_month_swap":
        reasons.append("DOB day and month swapped")
    elif rel == "one_digit":
        reasons.append("DOB differs by one digit")
    if same_phone:
        reasons.append("same phone")

    # 1. Twins: same last name, same DOB, first names clearly different.
    # A very high full-name score means the same tokens in a different order, not twins.
    if (_last(lo) and _last(lo) == _last(hi) and rel == "same"
            and _ratio(_first(lo), _first(hi)) < 0.7 and sim < 0.9):
        return Match(lo["id"], hi["id"], "LOOKALIKE", max(sim, 0.8),
                     ["same surname and DOB (twins?)"] + [r for r in reasons if "name" not in r.lower() or "spelling" not in r])

    # 2. Mother/baby, before the duplicate rule (babies often share a phone).
    baby = _starts_with_baby_of(raw_full_name(lo)) ^ _starts_with_baby_of(raw_full_name(hi))
    if baby and sim >= 0.85:
        return Match(lo["id"], hi["id"], "LOOKALIKE", sim, ["mother/baby"] + reasons)

    # 3. Common surname: do not flag on surname alone.
    if _last(lo) and _last(lo) == _last(hi) and _last(lo) in COMMON_SURNAMES:
        if _given_similarity(lo, hi) < 0.85:
            return None

    # 4. Possible duplicate.
    if sim >= 0.85 and (rel in {"same", "day_month_swap", "one_digit"} or same_phone):
        return Match(lo["id"], hi["id"], "POSSIBLE_DUPLICATE", sim, reasons or ["strong name and identifier match"])

    # 5. Look-alike.
    if sim >= 0.80:
        return Match(lo["id"], hi["id"], "LOOKALIKE", sim, reasons or ["similar name"])

    return None


def search(patients: list[dict], name: str, dob: str | None = None,
           phone: str | None = None, limit: int = 10) -> list[tuple[dict, float, list[str]]]:
    parts = (name or "").split()
    query = {
        "id": -1,
        "first_name": parts[0] if parts else "",
        "middle_name": " ".join(parts[1:-1]) if len(parts) > 2 else None,
        "last_name": parts[-1] if len(parts) > 1 else "",
        "dob": dob, "phone": phone,
    }
    out = []
    for p in patients:
        score = name_similarity(query, p)
        reasons = []
        if dob and dob_relation(dob, p.get("dob")) in {"same", "day_month_swap", "one_digit"}:
            score = min(1.0, score + 0.1)
            reasons.append("date of birth matches")
        if phone and phone_match(phone, p.get("phone")):
            score = min(1.0, score + 0.1)
            reasons.append("same phone")
        if score >= 0.6:
            if not reasons:
                reasons.append("name similarity")
            out.append((p, score, reasons))
    out.sort(key=lambda x: x[1], reverse=True)
    return out[:limit]


def lookalikes_for(patient: dict, patients: list[dict]) -> list[Match]:
    out = []
    for p in patients:
        if p["id"] == patient["id"]:
            continue
        m = compare(patient, p)
        if m and m.kind == "LOOKALIKE":
            out.append(m)
    return out


def all_pairs(patients: list[dict]) -> list[Match]:
    out = []
    for i, a in enumerate(patients):
        for b in patients[i + 1:]:
            m = compare(a, b)
            if m:
                out.append(m)
    return out


def possible_duplicates(patients: list[dict]) -> list[Match]:
    """Care Loop rule 7: only POSSIBLE_DUPLICATE pairs. Never merge."""
    return [m for m in all_pairs(patients) if m.kind == "POSSIBLE_DUPLICATE"]
