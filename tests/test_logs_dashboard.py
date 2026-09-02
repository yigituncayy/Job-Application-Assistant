from __future__ import annotations

from tools.logs import _dashboard_html, dashboard_summary


def test_dashboard_uses_final_outcomes_and_excludes_personal_data():
    summary = dashboard_summary(iter([
        {"engine": "external", "event": "job.status", "job_id": "1", "status": "IN_PROGRESS", "ats": "workday"},
        {"engine": "external", "event": "field.attempt_failed", "job_id": "1", "kind": "combobox", "label": "Name", "answer": "secret"},
        {"engine": "external", "event": "job.status", "job_id": "1", "status": "LOCAL_SUBMITTED", "ats": "workday"},
        {"engine": "easy", "event": "job.end", "job_id": "2", "outcome": "FAILED", "title": "Private title"},
        {"engine": "easy", "event": "answer.blocked_on_human", "job_id": "2", "label": "Private question"},
        {"engine": "easy", "event": "apply.submit_confirmed", "job_id": "1"},
        {"engine": "external", "event": "form.resolve", "duration_ms": 120},
        {"engine": "external", "event": "form.resolve", "duration_ms": 400},
    ]))
    assert summary["jobs"] == 2
    assert summary["terminal_jobs"] == 2
    assert summary["submitted"] == 1
    assert summary["submission_rate"] == 50.0
    assert summary["by_ats"]["workday"]["LOCAL_SUBMITTED"] == 1
    assert summary["field_failures"]["combobox"] == 1
    assert summary["human_blocks"] == 1
    assert summary["slow"][0]["p95_ms"] == 400.0
    page = _dashboard_html(summary)
    assert "Private title" not in page
    assert "Private question" not in page
    assert "secret" not in page
    assert "workday" in page


def test_every_status_the_engines_actually_write_counts_as_an_outcome():
    """Measured against 36 real runs; the allowlist recognised three of these.

    The panel reported 53 terminal jobs out of 136 and an 86.8% submission
    rate, because the external engine's whole vocabulary -- every SKIPPED
    variant, LOCAL_MANUAL_REQUIRED, LOCAL_UNCONFIRMED, LOCAL_FAILED,
    ALREADY_APPLIED -- fell outside it and the number was really the Easy
    Apply rate with the external engine deleted from the denominator.
    """
    observed = [
        "SUBMITTED", "MANUAL", "ALREADY_APPLIED", "NOT_EASY_APPLY",
        "LOCAL_SUBMITTED", "LOCAL_MANUAL_REQUIRED", "LOCAL_SKIPPED",
        "LOCATION_SKIPPED", "EASY_APPLY_SKIPPED", "APPLY_KIND_UNKNOWN_SKIPPED",
        "COMPANY_SKIPPED", "LOCAL_UNCONFIRMED", "LOCAL_FAILED",
    ]
    summary = dashboard_summary(iter([
        {"engine": "external", "event": "job.status", "job_id": str(i), "status": status}
        for i, status in enumerate(observed)
    ]))
    assert summary["terminal_jobs"] == len(observed)
    # Only a proven send counts: LOCAL_UNCONFIRMED is a submit the engine
    # could not verify, and calling it one would flatter every report.
    assert summary["submitted"] == 2


def test_a_job_still_on_its_way_is_not_an_outcome():
    summary = dashboard_summary(iter([
        {"engine": "external", "event": "job.status", "job_id": "1", "status": "URL_RESOLVING"},
        {"engine": "external", "event": "job.status", "job_id": "2", "status": "LOCAL_IN_PROGRESS"},
        {"engine": "external", "event": "job.status", "job_id": "3", "status": "LOCAL_PENDING"},
        {"engine": "external", "event": "job.status", "job_id": "4", "status": "SHORTLIST_QUEUED"},
    ]))
    assert summary["jobs"] == 4
    assert summary["terminal_jobs"] == 0
    assert summary["submission_rate"] is None
