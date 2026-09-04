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

    #: The two controls the generic pipeline cannot answer, and the answers
    #: this applicant gives. Both were measured on a live My Information step;
    #: see workday_widgets for why each needs its own gesture.
    #:
    #: The source prompt is a PATH, not a word: its leaves live under a
    #: category, so "LinkedIn" alone matches no row. The operator found this
    #: by hand -- Job Board, then LinkedIn.
    _SOURCE_PATH = ("Job Board", "LinkedIn")
    _DEVICE_TYPE = "Mobile"
    #: Workday writes the applicant's dial code exactly like this, and the
    #: search term is the country name it filters on.
    _DIAL_CODE = "Türkiye (+90)"
    _DIAL_SEARCH = "Türkiye"

    def _answer_workday_widgets(self) -> None:
        """Answer Workday's own widgets before the generic pass sees them.

        Deliberately narrow: two controls, addressed by Workday's own ids, and
        each verified by the receipt the site itself reads. Anything not
        recognised here is untouched and still belongs to FormEngine.
        """
        try:
            from . import workday_widgets as widgets
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets")
            return

        try:
            if widgets.select_listbox_button(
                self.page, "#phoneNumber--phoneType", self._DEVICE_TYPE
            ):
                print(f"      [WORKDAY] Phone Device Type: {self._DEVICE_TYPE}")
                self._claim_answered("phoneNumber--phoneType", self._DEVICE_TYPE)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.device_type")

        try:
            source = self.page.locator(
                'input[id*="source" i],[data-automation-id*="source" i] input'
            ).first
            if source.count():
                identifier = source.get_attribute("id") or ""
                if identifier and widgets.select_prompt_with_chip(
                    self.page, f'#{identifier}', list(self._SOURCE_PATH)
                ):
                    print(
                        "      [WORKDAY] How Did You Hear About Us: "
                        + " > ".join(self._SOURCE_PATH)
                    )
                    self._claim_answered(identifier, self._SOURCE_PATH[-1])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.source")

        # The dial code is the same shape as the source prompt and the same
        # trap: its answer is a chip, never the typed text. It differs only in
        # being a long searchable list rather than a two-level tree.
        try:
            if widgets.select_prompt_with_chip(
                self.page,
                "#phoneNumber--countryPhoneCode",
                [self._DIAL_CODE],
                search=self._DIAL_SEARCH,
            ):
                print(f"      [WORKDAY] Country Phone Code: {self._DIAL_CODE}")
                self._claim_answered("phoneNumber--countryPhoneCode", self._DIAL_CODE)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.dial_code")

    def _claim_answered(self, dom_id: str, value: str) -> None:
        """Tell FormEngine this control is already answered.

        Without it the generic pass reaches the same control a moment later,
        sees a chooser it cannot read, and asks a model: on a live run that
        replaced a committed "Job Board > LinkedIn" with a paragraph of prose
        typed into Workday's source prompt. A receipt is how every other
        writer in this engine says "leave it alone".
        """
        form = getattr(self, "form", None)
        if form is None:
            return
        try:
            for field in form.extract_fields():
                if str(getattr(field, "dom_id", "") or "") != dom_id:
                    continue
                key = form._operation_key(field)
                form._completed_operations[key] = str(value)
                unresolved = getattr(form, "_unresolved_question_operations", None)
                if isinstance(unresolved, set):
                    unresolved.discard(key)
                obs.event(
                    "workday.receipt_recorded",
                    dom_id=dom_id[:60], value=str(value)[:40],
                    label=str(field.label or "")[:80],
                )
                return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_claim_answered")

    #: Workday names its own step buttons. The generic matcher reads visible
    #: text and ranks candidates; on a step whose only forward control sits in
    #: a sticky footer it answered "Güvenilir Apply/Continue/Next/Submit
    #: butonu bulunamadı" and the run stopped with the page complete. An
    #: automation id the site chose is better evidence than any word list.
    _FOOTER_ACTIONS = (
        '[data-automation-id="pageFooterNextButton"]',
        '[data-automation-id="bottom-navigation-next-button"]',
        '[data-automation-id="pageFooterSubmitButton"]',
        '[data-automation-id="wd-CommandButton_uic_okButton"]',
    )

    def find_action(self, *, submit_only: bool = False, exclude: tuple[str, ...] = ()):
        """Workday's own footer button first, then the shared matcher.

        Only this adapter is affected: the generic pipeline is untouched and
        still decides every other ATS exactly as before.
        """
        for selector in self._FOOTER_ACTIONS:
            try:
                button = self.page.locator(selector).first
                if not button.count():
                    continue
                if not button.is_visible(timeout=400) or not button.is_enabled(timeout=400):
                    continue
                label = " ".join((button.inner_text(timeout=600) or "").split())
                if submit_only and not re.search(
                    r"submit|send|apply|absenden|senden", label, re.I
                ):
                    continue
                obs.event(
                    "workday.footer_action", selector=selector, label=label[:40]
                )
                return button
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday.find_action")
        return super().find_action(submit_only=submit_only, exclude=exclude)

    def before_step(self) -> None:
        """Called by the generic loop before each step is processed."""
        super().before_step()
        url = str(self.page.url or "").casefold()
        # The three-door screen reappears whenever a step bounces back to it.
        if "/apply" in url and "applymanually" not in url:
            self._click_apply_manually()
        elif "/apply" in url:
            self._answer_workday_widgets()
