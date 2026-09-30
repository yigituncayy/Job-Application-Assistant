"""Employment descriptions must not be mistaken for titles."""
import pytest
from app.external.local_engine.form_engine.repeat_rows import RepeatRowsMixin
from app.external.local_engine.models import DetectedField


@pytest.mark.parametrize("label,expected", [
    ("Role description", "description"),
    ("Job description", "description"),
    ("Position responsibilities", "description"),
    ("Job title", "job_title"),
    ("What interests you about this position?", ""),
])
def test_description_precedes_generic_title_words(label, expected):
    field = DetectedField(key="test", fingerprint="test", kind="textarea", label=label)
    assert RepeatRowsMixin._repeat_field_role("work_experience", field) == expected
