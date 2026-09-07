"""Is this still the application, and is it safe to read?

Runs before anything else looks at the page, on every step.  Three things can
be true of a surface that is not an application any more, and all three are
recoverable rather than fatal:

* a click leaked into a standalone privacy/terms document,
* a policy link opened a child tab that now owns the viewport,
* a security challenge mounted over the form.

None of these are decided by page text alone.  A vendor leaves "VERIFY" mounted
after a solved token, and a careers page footer links to a privacy notice on
every screen; the checks below are structural for that reason.
"""

from __future__ import annotations

from typing import Any

from ...exceptions import ManualCheckpoint
from .outcome import PhaseResult, carry_on, restart

NAME = "surface_guard"


def applies(run: Any) -> bool:
    """Always. A step that skips this can work a page that is not the form."""
    return True


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    adapter.check_cancelled()
    adapter._wait_application_surface()
    adapter._close_child_policy_tabs()

    url = str(getattr(adapter.page, "url", "") or "")
    if adapter._is_policy_document_url(url):
        if adapter._recover_from_policy_navigation(run.safe_url):
            return restart("policy sayfasından geri dönüldü")
        raise ManualCheckpoint(
            "Başvuru akışı bağımsız privacy/terms sayfasına saptı; "
            "güvenli form yüzeyi geri yüklenemedi.",
            code="policy_navigation_trap",
            recoverable=True,
        )
    if url:
        run.safe_url = url

    # A post-Submit CAPTCHA overlays the original form, so a healthy field
    # count is no evidence at all that the page is workable. Check before every
    # step, not only on an actionless landing page.
    adapter.check_security(defer_if_form_unfinished=True)

    if adapter._open_document_method():
        return restart("belge yöntemi seçildi")
    return carry_on()
