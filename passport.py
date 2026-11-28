"""Dynamic patient passport: what is shown depends on care stage and role.

Default route: /p/<hospital_id> (team decision; the QR encodes this URL).
An opaque token is also issued (passport_tokens) as a privacy improvement for later.
All content is fetched server-side after the viewer signs in, and is filtered here.
"""
STAGES = ("admitted", "discharged", "returned")
ROLES = ("nurse", "doctor", "lab", "records", "coordinator", "patient")

STAGE_LABEL = {"admitted": "Admitted", "discharged": "At home after discharge", "returned": "Returned to hospital"}

_MATRIX = {
    "nurse": {
        "admitted": ["alerts", "meds", "my_tasks"],
        "discharged": ["alerts", "at_home_notice", "followups"],
        "returned": ["alerts", "previous_journey", "meds", "my_tasks"],
    },
    "doctor": {
        "admitted": ["alerts", "clinical_summary", "unreviewed_results", "meds", "lab_orders", "open_gaps"],
        "discharged": ["alerts", "clinical_summary", "unreviewed_results", "followups", "checkins", "open_gaps"],
        "returned": ["alerts", "previous_journey", "clinical_summary", "unreviewed_results", "meds", "lab_orders", "open_gaps"],
    },
    "lab": {s: ["specimen_identity", "lab_orders"] for s in STAGES},
    "records": {s: ["identity", "identity_flags"] for s in STAGES},
    "coordinator": {
        "admitted": ["alerts", "open_gaps"],
        "discharged": ["followups", "checkins", "open_gaps"],
        "returned": ["previous_journey", "followups", "open_gaps"],
    },
    "patient": {
        "admitted": ["my_stay"],
        "discharged": ["care_plan", "followups", "results_notice", "checkin_form"],
        "returned": ["my_stay", "previous_journey_plain"],
    },
}

SECTION_TITLE = {
    "alerts": "Allergies and alerts", "meds": "Medication round", "my_tasks": "Open care tasks",
    "at_home_notice": "Patient is at home", "previous_journey": "Previous care journey",
    "clinical_summary": "Clinical summary", "unreviewed_results": "Results awaiting review",
    "lab_orders": "Test orders", "open_gaps": "Open care gaps", "followups": "Follow-up appointments",
    "checkins": "Recovery check-ins", "specimen_identity": "Specimen labelling identifiers",
    "identity": "Identity record", "identity_flags": "Identity flags", "my_stay": "Your hospital stay",
    "care_plan": "Your care plan", "results_notice": "Your test results",
    "checkin_form": "How are you feeling today?", "previous_journey_plain": "Your earlier visits",
}


def sections(role, stage):
    if role not in _MATRIX:
        raise PermissionError(f"Unknown role: {role}")
    if stage not in STAGES:
        raise ValueError(f"Unknown stage: {stage}")
    return list(_MATRIX[role][stage])


def can_view(user, patient):
    """Staff roles may view any passport on this closed network. A patient may view only their own."""
    if user["role"] == "patient":
        return user.get("patient_id") == patient["id"]
    return user["role"] in ROLES
