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
        import time as _time

        self._join_started = _time.perf_counter()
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
                # Same-tab navigation to /apply/...: the URL is the answer.
                # click_and_wait re-read the whole page every 250 ms for it.
                before_url = url
                try:
                    action.click(timeout=3000)
                except Exception:
                    self.click_and_wait(action, "join apply")
                    continue
                for _wait in range(100):
                    self.page.wait_for_timeout(80)
                    if str(self.page.url or "") != before_url:
                        break
                continue

            break

        # join's application is a fixed row of screens, one per URL. Walked
        # through the generic step machine each screen paid for a supervisor
        # classification, an entry gate (10 s on the CV screen, which has no
        # field at all), hydration and coverage passes before its one button.
        print(
            f"[PERF] join açılış -> {self._join_step() or 'ilan'}: "
            f"{int((_time.perf_counter() - self._join_started) * 1000)}ms"
        )
        driven = self._drive_join_steps()
        print(
            f"[PERF] join toplam: {int((_time.perf_counter() - self._join_started) * 1000)}ms "
            f"-> {driven.status if driven is not None else 'genel motor'}"
        )
        if driven is not None:
            return driven
        return super().run()

    # ------------------------------------------------------------------
    # The join.com application, screen by screen
    # ------------------------------------------------------------------

    #: When set (tools/live_form_health.py --watch), stop on the review screen.
    stop_before_final_submit = False

    _STEP_RX = re.compile(r"/apply/([^/?#]+)", re.I)

    def _join_step(self) -> str:
        match = self._STEP_RX.search(urlsplit(str(self.page.url or "")).path)
        return match.group(1).casefold() if match else ""

    def _screen_heading(self) -> str:
        try:
            return str(self.page.evaluate(
                r"""() => {
                  const h=[...document.querySelectorAll('h1,h2')].find(el=>{
                    const r=el.getBoundingClientRect();
                    return r.width>0 && r.height>0;
                  });
                  return h ? h.innerText.replace(/\s+/g,' ').trim() : '';
                }"""
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "join._screen_heading")
            return ""

    def _screen_button(self, *, final: bool):
        """The screen's own forward button: Weiter, or the send on review."""
        from ..action_words import is_next, is_submit, unecho

        try:
            buttons = self.page.locator("button:visible")
            count = min(buttons.count(), 20)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "join._screen_button")
            return None, ""
        for index in range(count):
            button = buttons.nth(index)
            try:
                label = unecho(button.inner_text(timeout=800))
                enabled = button.is_enabled(timeout=500)
            except Exception:
                continue
            if not enabled or not label:
                continue
            if (is_submit(label) if final else is_next(label)):
                return button, label
        return None, ""

    def _press_screen_button(self, button, label: str) -> bool:
        """Click, then wait for the NEXT screen, not merely the next URL.

        join changes the URL about 120 ms after the click but keeps painting
        the old screen for up to a second; reading it then answered the CV
        screen's heading as the cover-letter screen.
        """
        import time

        before_url = str(self.page.url or "")
        before_heading = self._screen_heading()
        try:
            button.click(timeout=3000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "join._press_screen_button")
            return False
        started = time.perf_counter()
        deadline = started + 10.0
        moved_url = False
        while time.perf_counter() < deadline:
            if self.page.is_closed():
                return True
            if str(self.page.url or "") != before_url:
                moved_url = True
                heading = self._screen_heading()
                if heading and heading != before_heading:
                    break
                if time.perf_counter() - started > 2.5:
                    break
            self.page.wait_for_timeout(60)
        print(
            f"      [JOIN] {label} -> {self._join_step() or self.page.url} "
            f"({int((time.perf_counter() - started) * 1000)}ms)"
        )
        return moved_url

    def _document_on_screen(self) -> bool:
        """The screen already shows an uploaded document (preview + remove)."""
        try:
            return bool(self.page.evaluate(
                r"""() => !!document.querySelector('[data-testid="PDFViewer"]')
                  || [...document.querySelectorAll('button')].some(b =>
                       /datei entfernen|remove file|supprimer le fichier|bestand verwijderen/i
                         .test(b.innerText || ''))"""
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "join._document_on_screen")
            return False

    def _upload_screen_document(self, document) -> bool:
        """Put one document into this screen's file input and wait for its preview."""
        from pathlib import Path

        from ..pdf_writer import pdf_rendition

        if not document:
            return False
        path = self.form._pdf_twin(document)
        if not path.exists():
            return False
        try:
            inputs = self.page.locator('input[type="file"]')
            if not inputs.count():
                return False
            accept = str(inputs.first.get_attribute("accept") or "").casefold()
            if accept and path.suffix.casefold() not in accept:
                if ".pdf" not in accept:
                    return False
                rendered = pdf_rendition(path)
                if rendered is None:
                    return False
                path = rendered
            inputs.first.set_input_files(str(path), timeout=3000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "join._upload_screen_document")
            return False
        for _ in range(60):
            if self._document_on_screen():
                print(f"      [JOIN] belge yüklendi: {path.name}")
                return True
            self.page.wait_for_timeout(100)
        return False

    def _drive_join_steps(self) -> SubmissionResult | None:
        """CV, cover letter, questions, review -- or None for the generic engine."""
        if not self._join_host():
            return None
        from ..exceptions import ManualCheckpoint as _Checkpoint

        last_step, repeats = "", 0
        for _ in range(40):
            self.check_cancelled()
            if self.page.is_closed():
                return None
            step = self._join_step()
            if step.startswith("authentication"):
                # A signed-in applicant is sent on to the CV screen by join
                # itself within a second or two; only a real login stays here.
                for _wait in range(40):
                    self.page.wait_for_timeout(100)
                    step = self._join_step()
                    if not step.startswith("authentication"):
                        break
            if not step or step.startswith("authentication"):
                return None
            if step.startswith("success"):
                return SubmissionResult(
                    "SUBMITTED", "Join: Bewerbung gesendet",
                    confirmation=str(self.page.url or ""),
                    metadata={"success_reasons": ["join_success_screen"]},
                )
            if step != last_step:
                # A screen reached by an option click (no press of ours) is
                # still restoring its saved answer for a moment.
                self.page.wait_for_timeout(150)
            repeats = repeats + 1 if step == last_step else 0
            last_step = step
            if repeats >= 3:
                # The screen would not move: let the generic engine read it.
                return None

            if step == "cv":
                if not self._document_on_screen():
                    self._upload_screen_document(self.files.resume)
            elif step in {"coverletter", "cover-letter"}:
                if not self._document_on_screen():
                    self._upload_screen_document(
                        getattr(self.files, "cover_letter_file", None)
                    )
            elif step == "review":
                if getattr(self, "_submission_attempted", False):
                    # Pressed already and still here: never press the send
                    # twice. Give the confirmation time, then say what we know.
                    for _wait in range(60):
                        self.page.wait_for_timeout(250)
                        if self.page.is_closed() or not self._join_step().startswith("review"):
                            break
                    if not self.page.is_closed() and self._join_step().startswith("review"):
                        return SubmissionResult(
                            "UNCONFIRMED", "Join: Bestätigen & bewerben basıldı, onay ekranı gelmedi",
                        )
                    continue
                self.form.accept_required_consents()
                button, label = self._screen_button(final=True)
                if button is None:
                    return None
                if self.stop_before_final_submit:
                    raise _Checkpoint(
                        f"Live watch stopped before final Submit ({label})",
                        code="watch_before_submit",
                    )
                self._capture_before_transition(label, 99, final=True)
                self._submission_attempted = True
                obs.event("apply.submit_attempted", step=99, label=label)
                # Moved or not, the next turn decides: the guard above waits
                # for the confirmation and never presses the send again.
                self._press_screen_button(button, label)
                continue
            elif self.form._click_today_in_date_grid():
                # "Wann wäre Ihr frühestmögliches Startdatum?": today's cell is
                # the answer; the month/year boxes above it are not questions.
                pass
            else:
                # A question screen. Picking an option can already show the
                # next question, so the screen is read again afterwards.
                before_url = str(self.page.url or "")
                self.form.fill_visible_form()
                if str(self.page.url or "") != before_url:
                    continue

            button, label = self._screen_button(final=False)
            if button is None:
                return None
            # No full-page capture before every Weiter: it was most of the
            # time between two join screens (~0.8 s). The final send keeps it.
            self._press_screen_button(button, label)
        return None
