"""Verdicts of the form-owner button scan, on labels measured on live forms.

The scan picks the control under the filled fields whatever it is called;
these are the only words that may still veto it (2026-09-15 benchmark: BVI,
Rippling, catch-talents, Lenovo, applytojob).
"""

from app.external.local_engine.probe.form_action import refuse_reason


def test_unknown_forward_labels_are_not_refused():
    for label in ("Register", "zum nächsten Schritt", "Überprüfen & Abschicken", "VERIFY", "Weiter"):
        assert refuse_reason(label, tag="button") == "", label
    # Visualforce draws buttons as <a href="#">.
    assert refuse_reason("Register", "#", tag="a") == ""


def test_controls_that_never_move_a_form_forward_are_refused():
    assert refuse_reason("Exit to job board", "https://ats.rippling.com/whc/jobs", tag="a") == "navigation_link"
    assert refuse_reason("Click to start verification", tag="button", security=True) == "security_widget"
    assert refuse_reason("Log in", tag="button") == "login"
    assert refuse_reason("Zurück", tag="button") == "back"
    assert refuse_reason("Paste resume", tag="button") == "auxiliary"
    assert refuse_reason("Sign Out", tag="a") in {"session_exit", "navigation_link"}
    # BVI code page: "Resend code" was pressed as the step's Next.
    assert refuse_reason("Resend code", tag="button") == "resend_code"
