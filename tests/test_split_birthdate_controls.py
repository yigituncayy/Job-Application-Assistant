"""Real Allibo controls: ClientBirthdate_Day/Month/Year, Italian month rows."""
from app.external.local_engine.form_engine.common import _birth_date_part, _format_birth_date_for_field
from app.external.local_engine.models import DetectedField


def test_allibo_dob_parts_get_one_component_not_phone_or_full_date():
    months = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"]
    for part, kind, options, expected in (("Day", "number", [], "19"), ("Month", "select", months, "Luglio"), ("Year", "number", [], "2002")):
        field = DetectedField(part, part, kind, "Date of Birth", options=options, dom_id="ClientBirthdate_" + part)
        assert _birth_date_part(field.dom_id) == part.lower()
        assert _format_birth_date_for_field("2000-01-15", field) == expected


def test_generic_work_history_date_part_is_not_a_birthdate():
    assert _birth_date_part("workExperience--startDate-Year") == ""
    assert _birth_date_part("Month") == ""
