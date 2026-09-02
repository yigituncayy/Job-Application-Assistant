from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..action_words import next_regexes
from .generic import GenericAdapter
from ..dom_utils import find_clickable, safe_click
from ..exceptions import ManualCheckpoint
from ..models import SubmissionResult
from .... import obs


class JoinAdapter(GenericAdapter):
    """join.com-specific bootstrap before the generic application engine.

    Join job pages commonly use:
      job page -> right-side Apply now/Jetzt bewerben
      -> /apply/authentication -> email + Continue/Weiter
      -> form / account / verification

    The passive "This page is protected by reCAPTCHA" notice is handled by the
    shared security detector and is not itself treated as a challenge.
    """

    name = "join"

    APPLY_PATTERNS = (
        r"^apply now$", r"^apply$", r"^jetzt bewerben$", r"^bewerben$",
        r"^postuler$", r"^candidati$", r"^solliciteren$", r"^solicitar$",
    )
    #: join.com renders its own wording per locale; the shared vocabulary is
    #: the only list that gets maintained, so this reads from it.
    CONTINUE_PATTERNS = next_regexes()

    def _join_host(self) -> bool:
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        return host == "join.com" or host.endswith(".join.com")

    def _fill_email_gate(self) -> bool:
        try:
            email = self.page.locator('input[type="email"]:visible').first
            if not email.count() or not email.is_visible() or not email.is_enabled():
                return False
            current = ""
            try:
                current = email.input_value()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_fill_email_gate")
            value = str(self.profile.personal.get("email") or "").strip()
            if value and not current.strip():
                email.fill(value)
                self.page.wait_for_timeout(150)
            action = find_clickable(
                self.page,
                self.CONTINUE_PATTERNS,
                exclude=(r"google", r"linkedin", r"apply later", r"sp[aä]ter bewerben"),
                prefer_bottom=True,
            )
            if action is None:
                return False
            self.click_and_wait(action, "join email authentication")
            return True
        except Exception:
            return False

    def run(self) -> SubmissionResult:
        # Bounded Join bootstrap. Once the normal form is reached, the generic
        # engine takes over all fields, accounts, consent and submission.
        for _ in range(8):
            self.handle_cookie_banner()
            self.check_security()
            if self.is_success():
                return SubmissionResult("SUBMITTED", "Join confirmation detected")

            url = str(self.page.url or "")
            path = urlsplit(url).path.casefold()

            if "/apply/authentication" in path or "/authentication" in path:
                if self._fill_email_gate():
                    continue
                # After email, Join may expose password/create-account or a form.
                if self.account_flow.handle_if_needed(self.click_and_wait):
                    continue
                break

            # Initial job description page: prefer the exact right-side CTA.
            if self._join_host() and "/apply/" not in path:
                action = find_clickable(
                    self.page,
                    self.APPLY_PATTERNS,
                    exclude=(r"apply later", r"sp[aä]ter bewerben", r"ask a question", r"frage stellen"),
                )
                if action is None:
                    action = self.find_action(exclude=(r"apply later", r"sp[aä]ter bewerben"))
                if action is None:
                    raise ManualCheckpoint(
                        "Join.com Apply/Jetzt bewerben butonu bulunamadı.",
                        code="join_apply_not_found",
                    )
                self.click_and_wait(action, "join apply")
                continue

            break

        return super().run()
