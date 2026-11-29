from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from ..exceptions import ManualCheckpoint
from ..models import SubmissionResult
from .generic import GenericAdapter
from .... import obs


class IndeedApplyAdapter(GenericAdapter):
    """Indeed's own application form (smartapply.indeed.com), screen by screen.

    One module per URL (``/indeedapply/form/<module>``): contact-info,
    resume-selection, questions/N, work-experience, review, post-apply. A
    signed-in applicant with a complete profile lands on the review screen
    at once.

    Measured 2026-11-28 (ie.indeed.com, generic engine): the review screen's
    send was not recognised, and the page agent pressed "Edit", "Change
    country" and then "Save and close", which leaves the application. So the
    forward button is taken structurally per screen, and Indeed's own exits
    (``ExitLinkWithModalComponent-exitButton``, "Report an issue", Edit/Change
    links) are never pressed.
    """

    name = "indeed_apply"

    #: When set (tools/live_form_health.py --watch), stop on the review screen.
    stop_before_final_submit = False

    _MODULE_RX = re.compile(r"/indeedapply/form/([^?#]+)", re.I)
    _EXIT_TESTIDS = ("ExitLinkWithModalComponent", "midApplyFeedbackButton", "JobInfoCard",
                     "email-field-readonly", "resume-", "change", "edit")
    _NOT_FORWARD = re.compile(
        r"\b(?:save and close|speichern und schlie|report an issue|problem melden|edit|bearbeiten|ändern|"
        r"change|wijzig|bewerk|modifier|modifica|editar|edytuj|zmień|upravit|redigera|rediger|muokkaa|"
        r"view|preview|vorschau|anzeigen|show|expand|cancel|abbrechen|back|zurück|terug|retour|indietro|atrás|wstecz|"
        r"skip to main|home|messages|notifications|withdraw)\b", re.I)
    _SUCCESS_RX = re.compile(
        r"your application has been submitted|application submitted|bewerbung wurde (?:gesendet|versendet|übermittelt)|"
        r"ihre bewerbung wurde|sollicitatie is verzonden|je sollicitatie is verstuurd|candidature a été envoyée|"
        r"candidatura è stata inviata|solicitud se ha enviado|candidatura foi enviada|aplikacja została wysłana|"
        r"ansökan har skickats|ansøgning er sendt|hakemus on lähetetty|žádost byla odeslána|jelentkezés elküldve|"
        r"candidatura a fost trimisă|başvurunuz gönderildi", re.I)

    def _module(self) -> str:
        match = self._MODULE_RX.search(urlsplit(str(self.page.url or "")).path)
        return match.group(1).casefold().strip("/") if match else ""

    def is_success(self) -> bool:
        module = self._module()
        if module.startswith("post-apply") or "/post-apply" in str(self.page.url or ""):
            return True
        try:
            text = self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)")
        except Exception:  # noqa: BLE001
            return False
        return bool(self._SUCCESS_RX.search(str(text or "")))

    def _forward_button(self, *, final: bool):
        """The screen's own forward control: its send on review, Continue elsewhere."""
        from ..action_words import is_next, is_submit, unecho

        try:
            rows = self.page.evaluate(
                r"""() => [...document.querySelectorAll('button')]
                  .map((b, i) => {
                    const r = b.getBoundingClientRect();
                    return {i, label: (b.innerText || b.getAttribute('aria-label') || '').trim(),
                            tid: b.getAttribute('data-testid') || '', y: r.top + window.scrollY,
                            vis: r.width > 0 && r.height > 0,
                            off: b.disabled || b.getAttribute('aria-disabled') === 'true',
                            header: !!b.closest('header, nav, footer')};
                  })"""
            ) or []
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._forward_button")
            return None, ""
        seen, candidates = set(), []
        for row in rows:
            if row["i"] in seen or not row["vis"] or row["off"] or row["header"]:
                continue
            seen.add(row["i"])
            label = unecho(str(row["label"] or ""))
            tid = str(row["tid"] or "")
            if not label or any(t.casefold() in tid.casefold() for t in self._EXIT_TESTIDS):
                continue
            if self._NOT_FORWARD.search(label):
                continue
            candidates.append((row, label))
        if not candidates:
            return None, ""
        own_tid = "submit-application-button" if final else "continue-button"
        if True:
            own = [c for c in candidates if c[0]["tid"] == own_tid]
            if own:
                candidates = own
        wanted = is_submit if final else is_next
        named = [c for c in candidates if wanted(c[1])]
        # Unknown wording: the screen's lowest remaining button is its way on
        # (Indeed draws exactly one primary button per module).
        row, label = named[0] if named else max(candidates, key=lambda c: c[0]["y"])
        tid = str(row["tid"] or "")
        if tid in {"continue-button", "submit-application-button"}:
            return self.page.locator(f'button[data-testid="{tid}"]').first, label
        # Tagged, not counted: Playwright's button list is not the DOM's
        # (hidden/shadow buttons shift it) -- nth(i) pressed "Lebenslaufoptionen"
        # instead of "Weiter" and the CV screen never moved (2026-11-28).
        try:
            self.page.evaluate(
                "i => { document.querySelectorAll('[data-eaa-indeed-forward]').forEach(b => b.removeAttribute('data-eaa-indeed-forward'));"
                " const b = document.querySelectorAll('button')[i]; if (b) b.setAttribute('data-eaa-indeed-forward', '1'); }",
                int(row["i"]))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._forward_button.tag")
            return None, ""
        return self.page.locator('button[data-eaa-indeed-forward="1"]').first, label

    def _await_forward_button(self, *, final: bool, seconds: float = 12.0):
        """The module renders after its URL: wait for its forward button."""
        self._close_menus()  # before tagging: closing re-renders the screen
        deadline = time.monotonic() + seconds
        while True:
            button, label = self._forward_button(final=final)
            if button is not None or time.monotonic() > deadline or self.page.is_closed():
                return button, label
            self.page.wait_for_timeout(400)

    def _close_menus(self) -> None:
        """An open menu covers the screen's button (the engine's first pass opens
        "Lebenslaufoptionen"/"Resume options"; Weiter's click then never lands)."""
        try:
            opened = self.page.locator('[aria-expanded="true"][data-testid=ResumeOptionsMenu], '
                                       'button[aria-expanded="true"][aria-haspopup]')
            if opened.count():
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(250)
                if opened.count():
                    opened.first.click(timeout=2000)
                    self.page.wait_for_timeout(250)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._close_menus")

    def _press(self, button, label: str) -> bool:
        before = str(self.page.url or "")
        try:
            button.scroll_into_view_if_needed(timeout=2000)
            try:
                button.click(timeout=4000)
            except Exception:  # noqa: BLE001 - covered: close what covers it, then once more
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(300)
                button.click(timeout=4000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._press")
            print(f"      [INDEED] {label} basılamadı: {type(exc).__name__}: {str(exc)[:120]}")
            return False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.page.is_closed() or str(self.page.url or "") != before:
                break
            self.page.wait_for_timeout(150)
        self.page.wait_for_timeout(900)
        print(f"      [INDEED] {label} -> {self._module() or self.page.url}")
        return str(self.page.url or "") != before

    def _choose_uploaded_resume(self) -> None:
        """Send the PDF CV (the applicant's own layout), not Indeed's generated one."""
        try:
            radio = self.page.locator('input[type=radio][name=resume-selection][value=file]').first
            if radio.count() and not radio.is_checked():
                rid = radio.get_attribute("id")
                label = self.page.locator(f'label[for="{rid}"]').first if rid else None
                if label is not None and label.count():
                    label.click(timeout=3000)
                else:
                    radio.check(timeout=3000, force=True)
                self.page.wait_for_timeout(500)
                print("      [INDEED] CV: yüklenmiş PDF seçildi")
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._choose_uploaded_resume")

    def _raise_zero_to_minimum(self) -> None:
        """A true "none" (0) under Indeed's "Answer must be at least 1".

        Uniphar (2026-11-28): "How many months is your notice period? (if less
        than 1 month, please enter 1)" and "What is your current Annual Salary?"
        (not employed) were both refused at 0 and the screen never moved. Only a
        0 is raised, and only to a minimum of 1; any other figure stays the
        applicant's.
        """
        try:
            boxes = self.page.evaluate(
                r"""() => [...document.querySelectorAll('input[id^="number-input-"]')].map(e => {
                  const err = document.getElementById(String(e.getAttribute('aria-describedby') || '')
                      .split(/\s+/).find(id => id.startsWith('number-question-error-text')) || '');
                  const m = /\bat least\s+(\d+)|mindestens\s+(\d+)|minimaal\s+(\d+)|au moins\s+(\d+)/i.exec(err ? err.innerText : '');
                  return {id: e.id, value: String(e.value || '').trim(), min: m ? Number(m[1] || m[2] || m[3] || m[4]) : 0};
                })"""
            ) or []
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._raise_zero_to_minimum")
            return
        for box in boxes:
            if box.get("min") == 1 and str(box.get("value")) in {"0", "00"}:
                try:
                    field = self.page.locator(f'input[id="{box["id"]}"]').first
                    field.fill("1")
                    field.press("Tab")
                    print(f"      [INDEED] '0' en az 1 istiyor; 1 yazıldı ({box['id']})")
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "indeed._raise_zero_to_minimum.fill")

    def _await_send_ready(self, seconds: float = 12.0) -> None:
        """The review screen's invisible reCAPTCHA token is in before the send.

        A press before it is ready is swallowed by the page: no request, no
        error, the screen stays (Ryanair/Ardee, 2026-11-28).
        """
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                ready = self.page.evaluate(
                    "() => { const t = document.querySelector('textarea[name=\"g-recaptcha-response\"]');"
                    " return !t || String(t.value || '').length > 20; }")
            except Exception:  # noqa: BLE001
                ready = True
            if ready:
                break
            self.page.wait_for_timeout(400)
        self.page.wait_for_timeout(1200)

    def _review_checkbox_captcha(self) -> bool:
        """A visible reCAPTCHA checkbox (anchor size=normal) holds the send;
        the invisible one is the 256x60 badge (size=invisible) and is not this."""
        try:
            return bool(self.page.evaluate(
                r"""() => [...document.querySelectorAll('[data-testid=captcha] iframe, #captcha-wrapper iframe')].some(f => {
                  const r = f.getBoundingClientRect();
                  return /[?&]size=normal\b/.test(f.src || '') && r.width >= 200 && r.height >= 60;
                })"""))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed._review_checkbox_captcha")
            return False

    def _wait_for_person_tick(self):
        """Hold the review screen until a person ticks "I'm not a robot".

        The program never touches the box; it brings the tab forward, keeps the
        unattended watchdog and job budget fed, and returns the send button
        once Indeed enables it. A closed tab ends the wait."""
        from ...unattended import current

        try:
            self.page.bring_to_front()
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed.tick_front")
        print("      [INDEED] 'I'm not a robot' kutusu: tiklemeni bekliyorum (program dokunmaz); tiklenince gönderilir.")
        started = time.monotonic()
        while True:
            guard = current()
            if guard is not None:
                guard.touch()
            self.check_cancelled()
            if self.page.is_closed():
                return None, ""
            button, label = self._forward_button(final=True)
            if button is not None:
                print(f"      [INDEED] CAPTCHA geçildi ({int(time.monotonic() - started)} sn); gönderiliyor.")
                return button, label
            self.page.wait_for_timeout(3000)

    @staticmethod
    def _button_idle(button) -> bool:
        try:
            return bool(button.is_enabled(timeout=1000)) and not bool(button.evaluate(
                "b => b.getAttribute('aria-busy') === 'true' || !!b.querySelector('[role=progressbar], [class*=spinner i], [class*=loading i]')"))
        except Exception:  # noqa: BLE001
            return False

    def _required_empty(self) -> bool:
        try:
            return bool(self.page.evaluate(
                r"""() => [...document.querySelectorAll('input, textarea, select')].some(e => {
                  const r = e.getBoundingClientRect();
                  return r.width > 0 && (e.required || e.getAttribute('aria-required') === 'true')
                    && !['radio', 'checkbox', 'hidden', 'file'].includes(e.type) && !String(e.value || '').trim();
                })"""
            ))
        except Exception:  # noqa: BLE001
            return False

    def run(self) -> SubmissionResult:
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        if not host.endswith("smartapply.indeed.com"):
            return super().run()
        last, repeats = "", 0
        for _ in range(30):
            self.check_cancelled()
            if self.page.is_closed():
                raise ManualCheckpoint("Indeed başvuru sekmesi kapandı", code="tab_closed", recoverable=False)
            if self.is_success():
                return SubmissionResult(
                    "SUBMITTED", "Indeed Apply: başvuru gönderildi",
                    confirmation=str(self.page.url or ""),
                    metadata={"success_reasons": ["indeed_post_apply"]},
                )
            module = self._module()
            host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
            if not host.endswith("smartapply.indeed.com"):
                if getattr(self, "_submission_attempted", False):
                    return SubmissionResult("UNCONFIRMED", f"Indeed: gönderimden sonra {host} açıldı")
                raise ManualCheckpoint(f"Indeed başvuru formundan çıkıldı: {self.page.url}", code="left_form",
                                       recoverable=False)
            repeats = repeats + 1 if module == last else 0
            last = module
            if repeats >= 3:
                raise ManualCheckpoint(f"Indeed ekranı ilerlemiyor: {module}", code="indeed_stuck")
            self.page.wait_for_timeout(400)
            if module.startswith("review"):
                if getattr(self, "_submission_attempted", False):
                    # Indeed's invisible reCAPTCHA can open a picture challenge
                    # after the send (Ardee Coach Trim, 2026-11-28: still on
                    # review, "UNCONFIRMED"). That is the person's step: the
                    # tab stays open as CAPTCHA_PENDING, the send is not pressed again.
                    from .flow.submit import _visible_captcha_challenge

                    pressed_again = False
                    for _wait in range(240):
                        self.page.wait_for_timeout(250)
                        if self.is_success() or not self._module().startswith("review"):
                            break
                        # A SEND THAT NEVER LEFT (Ryanair, Ardee 2026-11-28: no
                        # mail, still on review; the same press by hand went
                        # through). After 25 s with the button idle and
                        # enabled, it is pressed once more; Indeed itself
                        # refuses a second application to one job.
                        if _wait == 100 and not pressed_again:
                            again, again_label = self._forward_button(final=True)
                            if again is not None and self._button_idle(again):
                                pressed_again = True
                                print("      [INDEED] gönderim 25 sn'de sonuç vermedi; bir kez daha basılıyor")
                                obs.event("apply.submit_repressed", label=again_label)
                                self._press(again, again_label)
                        if _visible_captcha_challenge(self.page):
                            obs.event("apply.captcha_after_submit", frame="indeed_review")
                            raise ManualCheckpoint("Indeed: gönderimden sonra CAPTCHA açıldı; çözüp gönder.",
                                                   code="captcha", recoverable=False)
                    if self.is_success():
                        continue
                    if self._module().startswith("review"):
                        return SubmissionResult("UNCONFIRMED", "Indeed: gönder basıldı, onay ekranı gelmedi")
                    continue
                self.form.accept_required_consents()
                button, label = self._await_forward_button(final=True)
                if button is None and self._review_checkbox_captcha():
                    # Indeed's "I'm not a robot" box: the send stays disabled
                    # until a person ticks it (Lidon, Mitie, Life Credit Union
                    # 2026-11-28 were dropped as "no send button"). The
                    # person's step: tab left open as CAPTCHA_PENDING.
                    obs.event("apply.captcha_before_submit", frame="indeed_review")
                    # INDEED'S BOX WAITS FOR THE PERSON (user, 2026-11-29): the
                    # Indeed run holds this tab until it is ticked, then sends.
                    button, label = self._wait_for_person_tick()
                    if button is None:
                        raise ManualCheckpoint("Indeed: inceleme ekranında 'I'm not a robot' kutusu; tikle + gönder.",
                                               code="captcha", recoverable=False)
                if button is None:
                    raise ManualCheckpoint("Indeed inceleme ekranında gönder düğmesi yok", code="action_not_found")
                if self.stop_before_final_submit:
                    raise ManualCheckpoint(f"Live watch stopped before final Submit ({label})",
                                           code="watch_before_submit")
                self._await_send_ready()
                self._capture_before_transition(label, 99, final=True)
                self._submission_attempted = True
                obs.event("apply.submit_attempted", step=99, label=label)
                self._press(button, label)
                continue
            if module.startswith("resume-selection"):
                self._choose_uploaded_resume()
            elif module.startswith("contact-info"):
                if self._required_empty():
                    self.form.fill_visible_form()
            else:
                # Employer questions, work experience, documents: the engine.
                before = str(self.page.url or "")
                self.form.fill_visible_form()
                if str(self.page.url or "") != before:
                    continue
                self._raise_zero_to_minimum()
            button, label = self._await_forward_button(final=False)
            if button is None:
                # A DISABLED CONTINUE IS A WRONG ANSWER ON SCREEN. Indeed's own
                # "Tell Indeed why you're applying" prints its limit only once
                # exceeded ("624 / 500 tekens", Swiss IT 2026-11-28); one more
                # pass reads it and fits the box, then the button is looked for again.
                self.form.fill_visible_form()
                self._raise_zero_to_minimum()
                button, label = self._await_forward_button(final=False, seconds=6.0)
            if button is None:
                raise ManualCheckpoint(f"Indeed ekranında devam düğmesi yok: {module}", code="action_not_found")
            self._press(button, label)
        raise ManualCheckpoint("Indeed başvurusu 30 ekranda bitmedi", code="indeed_stuck")
