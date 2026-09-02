from __future__ import annotations

import re

from .generic import GenericAdapter
from ..models import SubmissionResult
from .... import obs


class WorkdayAdapter(GenericAdapter):
    name = "workday"
    success_patterns = re.compile(
        r"application submitted|thank you for applying|your application has been received|"
        r"vielen dank .* bewerbung|bewerbung .* eingegangen|"
        r"merci pour votre candidature|grazie per .*candidatura",
        re.I,
    )

    #: Workday's apply screen offers three doors and only one of them opens
    #: for an applicant with no Workday account:
    #:
    #:   Autofill with Resume     -- uploads the CV, then still asks to sign in
    #:   Use My Last Application  -- requires an existing account
    #:   Apply Manually           -- the form
    #:
    #: The generic matcher took whichever came first in the DOM, landed on
    #: "Use My Last Application", hit the sign-in wall, and the page supervisor
    #: then read "Back to Job Posting" as the way forward -- straight back to
    #: the posting, where Apply was clicked again. One live run went round that
    #: loop three times in ninety seconds without filling a single field.
    APPLY_MANUALLY = re.compile(
        r"^\s*(?:apply manually|manuell bewerben|manuelle bewerbung|"
        r"postuler manuellement|solliciteer handmatig|candidatura manuale|"
        r"solicitar manualmente|manuel başvur|manuel basvur)\s*$",
        re.I,
    )

    def _click_apply_manually(self) -> bool:
        """Take the one door that does not need an account."""
        try:
            button = self.page.get_by_role("button", name=self.APPLY_MANUALLY).first
            if not button.count():
                button = self.page.get_by_role("link", name=self.APPLY_MANUALLY).first
            if not button.count():
                return False
            if not button.is_visible(timeout=400) or not button.is_enabled(timeout=400):
                return False
            button.click(timeout=2000)
            self.page.wait_for_timeout(600)
            print("      [WORKDAY] Apply Manually seçildi (hesap gerektirmeyen yol)")
            obs.event("workday.apply_manually", url=str(self.page.url or "")[:200])
            return True
        except Exception as _obs_exc:  # noqa: BLE001 - never block the run
            obs.swallowed(_obs_exc, "_click_apply_manually")
            return False

    def run(self) -> SubmissionResult:
        # Workday account/sign-in screens are now handled by the shared
        # AccountFlowManager in GenericAdapter.  This keeps credential/account
        # behavior consistent across Workday and custom ATS sites instead of
        # maintaining a Workday-only manual checkpoint.
        self._click_apply_manually()
        return super().run()

    def before_step(self) -> None:
        """Called by the generic loop before each step is processed."""
        super().before_step()
        url = str(self.page.url or "").casefold()
        # The three-door screen reappears whenever a step bounces back to it.
        if "/apply" in url and "applymanually" not in url:
            self._click_apply_manually()
