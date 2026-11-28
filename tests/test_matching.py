"""MUST cases from docs/BRIEF.md section 6."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import matching
from matching import compare, dob_relation, phone_match


def p(pid, first, last, dob, phone="0712000000", middle=None):
    return {"id": pid, "first_name": first, "middle_name": middle, "last_name": last,
            "dob": dob, "phone": phone}


def test_hero_lookalike_different_dob():
    a = p(1, "Mohammed", "HASSAN", "1972-03-14", "0712000431", "Ahmed")
    b = p(2, "Mohamed", "ALI", "1965-11-02", "0722000118", "Ahmed")
    m = compare(a, b)
    assert m is not None and m.kind == "LOOKALIKE"


def test_same_person_spelling_same_dob_is_duplicate():
    a = p(1, "Mohamed", "Osman", "1980-01-01", "0711000001", "Abdi")
    b = p(2, "Mohammed", "Osman", "1980-01-01", "0722000002", "Abdi")
    m = compare(a, b)
    assert m is not None and m.kind == "POSSIBLE_DUPLICATE"


def test_twins_same_dob_not_duplicate():
    a = p(1, "Wanjiru", "Kamau", "2019-06-02")
    b = p(2, "Wambui", "Kamau", "2019-06-02")
    m = compare(a, b)
    assert m is not None and m.kind == "LOOKALIKE"


def test_mother_baby_same_phone_not_duplicate():
    a = p(1, "Faith", "Odhiambo", "1994-02-02", "0711555000", "Achieng")
    b = p(2, "Baby of Faith Achieng", "Odhiambo", "2026-11-27", "0711555000")
    m = compare(a, b)
    assert m is not None and m.kind == "LOOKALIKE"


def test_common_surname_different_given_names_not_flagged():
    a = p(1, "Gurpreet", "Singh", "1990-01-01", "0711000001")
    b = p(2, "Harpreet", "Singh", "1985-06-06", "0722000002")
    assert compare(a, b) is None


def test_dob_day_month_swap():
    assert dob_relation("1990-04-07", "1990-07-04") == "day_month_swap"


def test_phone_last_nine_digits():
    assert phone_match("0712 000 431", "+254712000431")
    assert not phone_match("0712000431", "0712000432")


def test_name_order_swap_same_dob_is_duplicate():
    a = p(1, "Ochieng", "Omondi", "1985-03-03", "0711000111", "Daniel")
    b = p(2, "Daniel", "Omondi", "1985-03-03", "0722000222", "Ochieng")
    m = compare(a, b)
    assert m is not None and m.kind == "POSSIBLE_DUPLICATE"


def test_never_returns_self():
    a = p(1, "Jane", "Njeri", "1988-05-14")
    assert compare(a, a) is None
