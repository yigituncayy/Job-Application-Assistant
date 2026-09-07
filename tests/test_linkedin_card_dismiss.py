from __future__ import annotations

from app.external.linkedin_scanner import ExternalLinkedInScanner


class _ManualTabPage:
    """Minimal /jobs/view page: it has cards but no search template URL."""

    def __init__(self) -> None:
        self.calls: list[object] = []
        self.fronted = False

    def is_closed(self) -> bool:
        return False

    def bring_to_front(self) -> None:
        self.fronted = True

    def wait_for_timeout(self, _milliseconds: int) -> None:
        return

    def evaluate(self, _script: str, _job_id: str):
        self.calls.append(_job_id)
        return {"found": True, "clicked": True} if len(self.calls) == 1 else True


def test_verified_submit_dismisses_card_from_manual_linkedin_tab():
    scanner = ExternalLinkedInScanner.__new__(ExternalLinkedInScanner)
    page = _ManualTabPage()
    scanner.page = page
    scanner.search_page = page
    scanner.search_template_url = ""

    assert scanner._dismiss_linkedin_card("4459507804", reason="verified_success")
    assert page.fronted
    assert page.calls == ["4459507804", "4459507804"]
