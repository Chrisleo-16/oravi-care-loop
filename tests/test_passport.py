import pytest

import matching
import passport


@pytest.mark.parametrize("stage", passport.STAGES)
@pytest.mark.parametrize("role", passport.ROLES)
def test_every_role_stage_has_sections(role, stage):
    assert passport.sections(role, stage)


def test_nurse_sees_meds_only_when_on_ward():
    assert "meds" in passport.sections("nurse", "admitted")
    assert "meds" not in passport.sections("nurse", "discharged")
    assert "previous_journey" in passport.sections("nurse", "returned")


def test_doctor_sees_summary_and_unreviewed_results():
    for s in passport.STAGES:
        secs = passport.sections("doctor", s)
        assert "clinical_summary" in secs and "unreviewed_results" in secs


def test_lab_sees_orders_not_clinical_history():
    for s in passport.STAGES:
        secs = passport.sections("lab", s)
        assert "lab_orders" in secs
        assert not {"clinical_summary", "meds", "checkins", "previous_journey"} & set(secs)


def test_records_sees_identity_flags_only():
    assert passport.sections("records", "admitted") == ["identity", "identity_flags"]


def test_patient_plain_language_and_checkin_only_at_home():
    assert "checkin_form" in passport.sections("patient", "discharged")
    assert "checkin_form" not in passport.sections("patient", "admitted")
    assert not {"clinical_summary", "unreviewed_results", "identity_flags"} & set(passport.sections("patient", "discharged"))


def test_unknown_role_rejected():
    with pytest.raises(PermissionError):
        passport.sections("visitor", "admitted")


def test_patient_can_view_only_self():
    assert passport.can_view({"role": "patient", "patient_id": 1}, {"id": 1})
    assert not passport.can_view({"role": "patient", "patient_id": 1}, {"id": 2})


def test_matching_marys_are_lookalikes_not_duplicates():
    a = {"id": 2, "full_name": "Mary Wanjiku", "dob": "1984-03-12", "phone": "0700 000 102", "village": "Kiambu"}
    b = {"id": 3, "full_name": "Mary Wanjiku", "dob": "1991-07-30", "phone": "0700 000 103", "village": "Nyeri"}
    assert matching.possible_duplicates([a, b]) == []
    assert matching.look_alikes(a, [a, b]) == [b]


def test_matching_name_order_and_phone_format():
    a = {"id": 7, "full_name": "Peter Otieno", "dob": "1979-01-05", "phone": "0700 000 107", "village": "Siaya"}
    b = {"id": 8, "full_name": "Otieno Peter", "dob": "1979-01-05", "phone": "0700-000-107", "village": "Siaya"}
    assert len(matching.possible_duplicates([a, b])) == 1
