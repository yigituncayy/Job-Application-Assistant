from __future__ import annotations

import re

from .generic import GenericAdapter
from ..models import SubmissionResult
from .... import obs


class WorkdayAdapter(GenericAdapter):
    name = "workday"
    #: WHAT WORKDAY ACTUALLY SAYS WHEN IT HAS THE APPLICATION.
    #:
    #: The end of the flow is a dialog headed "Congratulations!" over "We've
    #: Received Your Application!", on a URL carrying a Job_Application_ID --
    #: and underneath it an OPTIONAL "Create Account" form. None of the old
    #: wordings matched, so a submitted application read as an unfinished one
    #: and the run asked for a human on the success screen. The account form is
    #: never filled: creating accounts and entering passwords stay refused.
    success_patterns = re.compile(
        r"application submitted|thank you for applying|your application has been received|"
        r"we[''`]?ve received your application|we have received your application|"
        r"congratulations!?\s*(?:we|thank|your)|"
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

    def _answer_workday_widgets(self, depth: int = 0) -> None:
        """Answer My Information from the page's own map, then claim it.

        The plan lives in `workday_my_info`, written control by control against
        this exact page. Nothing here is inferred from a label, because after
        Apply Manually the labels are not drawn yet and the shared extractor
        called three different controls "Phone Number".
        """
        try:
            from . import workday_my_info
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets")
            return

        form = getattr(self, "form", None)
        personal: dict = {}
        try:
            personal = dict(
                getattr(getattr(form, "answer_engine", None), "profile", None).personal
                or {}
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.profile")

        # WHICH WORKDAY STEP IS ON SCREEN. My Experience has its own module;
        # anything this adapter does not recognise still belongs to the
        # generic loop, untouched.
        #
        # AND THE PAGE AFTER A NEXT IS STILL OURS. Pressing Next used to return
        # here, which handed My Experience to the shared pass for one round
        # before this adapter's next turn: it wrote the applicant's SURNAME
        # into "School or University" and invented "Overall Result (GPA) 3.5"
        # -- a fabricated number on a real application. Whatever Next lands on
        # is re-dispatched immediately, so a page this module owns is never
        # answered by anything else first.
        try:
            from . import workday_my_experience
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.experience_import")
            workday_my_experience = None  # type: ignore[assignment]

        # WAIT FOR THE PAGE TO SAY WHICH ONE IT IS.
        #
        # Workday paints a step in pieces and this hook fires the moment the
        # navigation settles. A run asked both questions too early, matched
        # neither, handed My Information to the shared pass -- which opened the
        # real 120-country listbox, could not place "Türkiye" in it, and spent
        # every provider on a field this module answers in one gesture.
        # The other steps (questions, disclosures, account page, review) sat
        # out the whole 4 s every time they were read, three times a job: a
        # page whose own controls are drawn and carry neither step's ids is
        # one of them, and says so twice in a row.
        deadline = 4_000
        other = 0
        while deadline > 0:
            if workday_my_experience is not None and self.page.locator(
                workday_my_experience.SIGNATURE
            ).first.count():
                break
            if self.page.locator(workday_my_info.SIGNATURE).first.count():
                break
            other = other + 1 if self._another_step_is_drawn() else 0
            if other >= 3:
                break
            self.page.wait_for_timeout(250)
            deadline -= 250

        try:
            if workday_my_experience is not None and self.page.locator(
                workday_my_experience.SIGNATURE
            ).first.count():
                self._answer_my_experience(workday_my_experience)
                return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.experience")

        if not self.page.locator(workday_my_info.SIGNATURE).first.count():
            self._answer_workday_dates(personal)
            obs.event(
                "workday.step_not_recognised",
                url=str(self.page.url or "")[:160],
                heading=" | ".join(
                    str(x) for x in (self.page.evaluate(
                        "() => [...document.querySelectorAll('h3')]"
                        ".map(e => (e.innerText || '').trim()).slice(0, 3)"
                    ) or [])
                )[:80],
            )
            return

        try:
            committed, blank = workday_my_info.fill_my_information(self.page, personal)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.fill")
            return

        for dom_id, value in committed.items():
            self._claim_answered(dom_id, value)
        for dom_id in blank:
            self._claim_left_blank(dom_id)

        # And move on. My Information is step one of five; nothing is sent.
        try:
            if workday_my_info.press_next(self.page, committed):
                self._forget_the_previous_step()
                if depth < 3:
                    self._answer_workday_widgets(depth=depth + 1)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_widgets.next")

    def _another_step_is_drawn(self) -> bool:
        """Controls of a step that is neither My Information nor My Experience."""
        try:
            return bool(self.page.evaluate(
                """() => {
                  const mine = '[id^="source--"],[id^="country--"],[id^="name--"],[id^="address--"],[id^="phoneNumber--"],'
                    + '[id^="previousWorker"],[id^="workExperience"],[id^="education"],[id^="language"],[id^="resumeAttachments"],'
                    + '[data-automation-id="file-upload-input-ref"]';
                  if (document.querySelector(mine)) return false;
                  if (document.querySelector('[data-automation-id="pageFooterSubmitButton"],[data-automation-id="createAccountSubmitButton"],'
                    + '[data-automation-id="signInSubmitButton"]')) return true;
                  return [...document.querySelectorAll('input:not([type=hidden]),textarea,button[aria-haspopup="listbox"]')].some(el => {
                    if (el.closest('header,nav,footer') || el.name === 'website') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 2 && r.height > 2;
                  });
                }"""
            ))
        except Exception as _obs_exc:  # noqa: BLE001 - mid-navigation
            obs.swallowed(_obs_exc, "workday.another_step")
            return False

    def _answer_my_experience(self, module) -> None:
        """Fill My Experience from the applicant's record, then advance."""
        form = getattr(self, "form", None)
        profile: dict = {}
        try:
            store = getattr(getattr(form, "answer_engine", None), "profile", None)
            profile = dict(getattr(store, "data", {}) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_my_experience.profile")
        if not profile:
            return
        # DOCUMENTS FIRST, here too. The step's CV upload is required, and the
        # Next below was pressed with it empty: Workday answered "The field
        # Upload a file is required" and the step stood still.
        self._upload_workday_documents()
        try:
            counts = module.fill_my_experience(self.page, profile)
            print(
                "      [WORKDAY] My Experience: "
                f"{counts.get('work', 0)} iş, {counts.get('education', 0)} eğitim, "
                f"{counts.get('languages', 0)} dil"
            )
            moved = module.press_next(self.page)
            if not moved and module.drop_invalid_language_rows(self.page):
                module.fill_my_experience(self.page, profile)
                moved = module.press_next(self.page)
            if moved:
                self._forget_the_previous_step()
                # The page after My Experience is ours too (its dates): a
                # generic pass got it first and typed "Immediately" into Tag,
                # Monat and Jahr.
                self._answer_workday_widgets(depth=3)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_my_experience.fill")

    #: Every Workday date is two or three spinbuttons named by one base id.
    _DATE_GROUPS_JS = r"""() => {
      const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
      return [...document.querySelectorAll('input[id$="-dateSectionYear-input"]')].map(year => {
        const base = year.id.replace(/-dateSectionYear-input$/, '');
        const owner = year.closest('[data-automation-id^="formField-"]') || year.closest('fieldset');
        const label = owner ? owner.querySelector('legend, label') : null;
        const part = name => document.getElementById(base + '-dateSection' + name + '-input');
        const order = ['Day', 'Month', 'Year'].filter(part).sort((a, b) =>
          part(a).compareDocumentPosition(part(b)) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
        return {
          base, label: clean(label ? label.innerText : ''),
          month: !!part('Month'), day: !!part('Day'), order,
          shown: ['Day', 'Month', 'Year'].map(n => (part(n) || {}).value || ''),
        };
      });
    }"""

    _BIRTH_DATE_RX = re.compile(
        r"birth|geburt|naissance|nascita|nacimiento|nascimento|do[gğ]um|urodzenia", re.I
    )
    _GRADUATION_RX = re.compile(
        r"graduat|abschluss|dipl[oô]m|mezuniyet|laurea|titulaci|graduaci", re.I
    )
    _TODAY_RX = re.compile(
        r"today|heutige[sn]? datum|aujourd|fecha de hoy|data odierna|bug[uü]n[uü]n tarihi"
        r"|signature date|date (?:of )?signature|date signed|unterschriftsdatum", re.I
    )
    _START_DATE_RX = re.compile(
        r"start|beginn|eintritt|antritt|verf[uü]gbar|availab|earliest|join|disponib"
        r"|inizio|incorpora|ba[sş]la|entry date|commencement|fr[uü]hest", re.I
    )

    _RELOCATION_DATE_RX = re.compile(
        r"^\W*(?:when|by when|what date)\b.{0,60}\b(?:relocat|mov(?:e|ing) to)|\b(?:relocation|moving) date\b", re.I
    )

    def _answer_workday_dates(self, personal: dict) -> None:
        """Write a Workday date as ONE answer, section by section.

        The shared pass saw "Month", "Day" and "Year" as three questions and
        asked a model for each: Fielmann's "Desired starting date" got month
        01 and year 2026 with the day refused, and Debeka's Geburtsdatum came
        out "17.12.2020" ("Ungültiges Datum"). The question is the fieldset's
        legend; a start date is today, a birth date is the record's. Anything
        else stays with the shared pass.
        """
        from datetime import date, timedelta

        from . import workday_my_experience as experience

        try:
            groups = self.page.evaluate(self._DATE_GROUPS_JS) or []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_workday_dates.read")
            return
        for group in groups:
            base = str(group.get("base") or "")
            label = str(group.get("label") or "")
            if not base or base.startswith(("workExperience-", "education-", "language-")):
                continue
            if self._BIRTH_DATE_RX.search(label):
                raw = str(personal.get("date_of_birth") or "").strip()
                match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
                if not match:
                    continue
                year, month, day = match.group(1), int(match.group(2)), int(match.group(3))
            elif self._GRADUATION_RX.search(label):
                # Morningstar: "INTERN ONLY: What is your (expected) date of
                # graduation?" was read as a start date and got "1" in the
                # Day box six times (2026-11-10). It is the degree's own date.
                try:
                    store = getattr(getattr(getattr(self, "form", None), "answer_engine", None), "profile", None)
                    schools = list((getattr(store, "data", {}) or {}).get("education") or [])
                except Exception:  # noqa: BLE001
                    schools = []
                raw = str((schools[0] if schools else {}).get("end_date") or "").strip()
                match = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", raw)
                if not match:
                    continue
                day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
            elif self._RELOCATION_DATE_RX.search(label):
                # "When will you be relocating to one of the states?" (Ivy Tech,
                # 2026-12-26) asks for a plan: about two months, a move abroad
                # is never tomorrow.
                moved = date.today() + timedelta(days=60)
                year, month, day = str(moved.year), moved.month, moved.day
            elif self._START_DATE_RX.search(label) or self._TODAY_RX.search(label):
                # Morningstar: "If you consent to our data privacy policy,
                # please select today's date below" -- a signature date.
                today = date.today()
                year, month, day = str(today.year), today.month, today.day
            else:
                continue
            values = {"Month": f"{month:02d}", "Day": f"{day:02d}", "Year": year}
            # IN THE ORDER THE TENANT DRAWS THEM. Focusing an empty date
            # sends the caret to its FIRST section: de-DE draws Tag.Monat.Jahr,
            # so the month typed "first" landed in the day and Debeka's
            # Geburtsdatum came out 01.12.2000. Typed from the first section,
            # Workday advances by itself and every locale gets its own order.
            order = [name for name in (group.get("order") or ["Month", "Day", "Year"])
                     if name in values and (name != "Month" or group.get("month"))
                     and (name != "Day" or group.get("day"))]
            parts = [(name, values[name]) for name in order]
            written = self._type_workday_date(base, parts)
            if len(written) != len(parts):
                written = []
                for name, value in parts:
                    dom_id = f"{base}-dateSection{name}-input"
                    if experience._fill_spinbutton(self.page, dom_id, value):
                        written.append((dom_id, value))
            try:
                self.page.keyboard.press("Tab")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_answer_workday_dates.blur")
            shown = "/".join(value for _, value in parts)
            if len(written) == len(parts):
                for dom_id, value in written:
                    self._claim_answered(dom_id, value)
                print(f"      [WORKDAY] {label[:50]}: {shown}")
                obs.event("workday.date_written", label=label[:80], value=shown)
            else:
                print(f"      ! [WORKDAY] {label[:50]}: tarih yazılamadı ({shown})")
                obs.event("workday.date_refused", level="WARNING", label=label[:80], value=shown)

    def _type_workday_date(self, base: str, parts: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Type every section from the first one; return the sections that hold."""
        if not parts:
            return []
        first = f"{base}-dateSection{parts[0][0]}-input"
        try:
            focused = bool(self.page.evaluate(
                "(id) => { const el = document.getElementById(id);"
                " if (!el) return false; el.focus(); return true; }",
                first,
            ))
            if not focused:
                return []
            self.page.wait_for_timeout(90)
            for _name, value in parts:
                self.page.keyboard.type(value, delay=60)
                self.page.wait_for_timeout(120)
            self.page.wait_for_timeout(200)
            held = []
            for name, value in parts:
                dom_id = f"{base}-dateSection{name}-input"
                now = str(self.page.evaluate(
                    "(id) => String(document.getElementById(id)?.value ?? '')", dom_id
                ) or "")
                if now.lstrip("0") == value.lstrip("0"):
                    held.append((dom_id, value))
            return held
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_workday_date")
            return []

    _DOCUMENT_INPUT = 'input[data-automation-id="file-upload-input-ref"]'
    _DOCUMENT_DONE = '[data-automation-id="file-upload-successful"]'

    def _upload_workday_documents(self) -> None:
        """CV into My Experience's uploader, and the cover letter when it asks.

        Debeka's box reads "Lebenslauf, ein Anschreiben, Zeugnisse und weitere
        Dokumente"; Fielmann's only "Resume/CV". The cover letter goes in only
        where the section names one.
        """
        try:
            area = self.page.locator(self._DOCUMENT_INPUT).first
            if not area.count():
                return
            names = " ".join(
                (self.page.locator('[data-automation-id="file-upload-item-name"]')
                 .all_inner_texts() or [])
            ).casefold()
            section = str(self.page.evaluate(
                r"""(sel) => {
                  const input = document.querySelector(sel);
                  const group = input && input.closest('[role="group"]');
                  return (group ? group.innerText : '').replace(/\s+/g, ' ').slice(0, 400);
                }""",
                self._DOCUMENT_INPUT,
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_workday_documents.read")
            return
        from pathlib import Path

        wanted = [("resume", getattr(self.files, "resume", None))]
        cover = getattr(self.files, "cover_letter_file", None)
        if cover and re.search(r"cover letter|anschreiben|motivationsschreiben|lettre de motivation|motivation letter", section, re.I):
            # ANY of the applicant's cover letters already there is the cover
            # letter: a second one (another variant) went up beside it once.
            variants = {p.stem.casefold() for p in Path(str(cover)).parent.glob("*")}
            if not any(Path(name).stem in variants for name in names.split()):
                wanted.append(("cover", cover))
        for slot, document in wanted:
            if not document:
                continue
            path = Path(str(self.form._pdf_twin(document)))
            if not path.is_file() or path.name.casefold() in names:
                continue
            try:
                before = self.page.locator(self._DOCUMENT_DONE).count()
                self.page.locator(self._DOCUMENT_INPUT).first.set_input_files(str(path), timeout=5_000)
                for _ in range(50):
                    self.page.wait_for_timeout(200)
                    if self.page.locator(self._DOCUMENT_DONE).count() > before:
                        break
                print(f"      [WORKDAY] belge yüklendi ({slot}): {path.name}")
                obs.event("workday.document_uploaded", slot=slot, document=path.name)
                names += " " + path.name.casefold()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_upload_workday_documents.set")
        # A SECOND, REQUIRED UPLOAD BOX TAKES THE COVER LETTER. Tobii's
        # "Additional attachments: Upload a file (5MB max)*" sat empty below
        # the CV's and Workday refused Next (2026-11-17).
        if cover:
            try:
                count = self.page.locator(self._DOCUMENT_INPUT).count()
                for index in range(1, min(count, 4)):
                    owner = self.page.locator(self._DOCUMENT_INPUT).nth(index).locator(
                        'xpath=ancestor::*[starts-with(@data-automation-id,"formField")][1]')
                    if not owner.count():
                        continue
                    text = " ".join((owner.first.inner_text(timeout=800) or "").split())
                    has_file = owner.first.locator('[data-automation-id="file-upload-item-name"]').count() > 0
                    if has_file or "*" not in text.split("Drop files")[0]:
                        continue
                    path = Path(str(self.form._pdf_twin(cover)))
                    if not path.is_file():
                        break
                    self.page.locator(self._DOCUMENT_INPUT).nth(index).set_input_files(str(path), timeout=5_000)
                    self.page.wait_for_timeout(2_500)
                    print(f"      [WORKDAY] belge yüklendi (zorunlu ek): {path.name}")
                    obs.event("workday.document_uploaded", slot="required_attachment", document=path.name)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_upload_workday_documents.required_extra")

    def _forget_the_previous_step(self) -> None:
        """The page moved; nothing observed on the old one is still true.

        This adapter presses Workday's own Next, so the step can change under
        a shared pass that already holds fields from the page before. It then
        verifies those: a live run pressed Next twice, landed on Application
        Questions, and spent its retry budget on "Country = Türkiye" -- My
        Information's control, two steps back and no longer in the document.
        """
        self._own_next_pressed = True
        form = getattr(self, "form", None)
        if form is None:
            return
        try:
            # AND TAKE THE MARKERS WITH IT.
            #
            # `data-eaa-field` is stamped per extraction and the keys start at
            # e0 on every page, so a field object held from the step before
            # still RESOLVES here -- to whatever is now first. That is how My
            # Information's "Country" came to be answered against Application
            # Questions' opening Yes/No dropdown: same key, different question,
            # and the run spent its whole AI budget on it. A stale key must
            # find nothing; the next extraction re-stamps what is really here.
            removed = int(self.page.evaluate(
                "() => { const n = document.querySelectorAll('[data-eaa-field]');"
                " n.forEach(el => el.removeAttribute('data-eaa-field'));"
                " return n.length; }"
            ) or 0)
            if removed:
                obs.event("workday.markers_cleared", count=removed)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_forget_the_previous_step.markers")
        try:
            form._invalidate_dom_generation("workday adımı ilerledi")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_forget_the_previous_step")

    def _claim_left_blank(self, dom_id: str) -> None:
        """Tell FormEngine this question was DECIDED to stay empty.

        Silence is not a decision to the coverage gate, and it is not one to
        the shared answer pass either: left unclaimed, "Phone Extension" was
        read as a phone field and received the applicant's subscriber number
        on the live form.
        """
        form = getattr(self, "form", None)
        if form is None:
            return
        try:
            for field in form.extract_fields():
                identity = {
                    str(getattr(field, "dom_id", "") or ""),
                    str(getattr(field, "name", "") or ""),
                }
                if dom_id not in identity:
                    continue
                form._mark_deliberate_blank(field)
                obs.event(
                    "workday.left_blank",
                    dom_id=dom_id[:60], label=str(field.label or "")[:80],
                )
                return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_claim_left_blank")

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
                # A radio group is named, not id'd: workday_my_info addresses
                # it by `name="candidateIsPreviousWorker"` because that is the
                # only stable handle Workday gives it, and extraction reports
                # the chosen input's own generated id.
                identity = {
                    str(getattr(field, "dom_id", "") or ""),
                    str(getattr(field, "name", "") or ""),
                }
                if dom_id not in identity:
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
                if submit_only and "Submit" not in selector and not re.search(
                    r"submit|send|apply|absenden|senden|übermitteln|ubermitteln", label, re.I
                ):
                    continue
                obs.event(
                    "workday.footer_action", selector=selector, label=label[:40]
                )
                return button
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday.find_action")
        return super().find_action(submit_only=submit_only, exclude=exclude)

    #: Every language Workday writes its own way out in. The link sits at the
    #: top-left of the application card, one row above the first question.
    _SEAL_EXIT_JS = r"""
    () => {
      const rx = new RegExp(
        "back to job posting|return to job posting|back to job description"
        + "|zur(u|ü)ck zur stellenanzeige|retour . l.offre"
        + "|volver a la oferta|torna all.offerta|terug naar de vacature"
        + "|ilana geri d(o|ö)n", "i");
      const named = n => String(
        (n.getAttribute && n.getAttribute('aria-label')) || n.innerText
        || n.textContent || '').replace(/\s+/g, ' ').trim();
      const owner = el => {
        for (let n = el, d = 0; n && d < 4; n = n.parentElement, d++) {
          const t = named(n);
          if (t && t.length <= 60 && rx.test(t)) return n;
        }
        return null;
      };
      if (!window.__eaaWorkdayExitSealed) {
        document.addEventListener('click', e => {
          if (!owner(e.target) && !(e.target.closest && e.target.closest(EXIT_ID))) return;
          e.preventDefault();
          e.stopImmediatePropagation();
          window.__eaaWorkdayExitBlocked = (window.__eaaWorkdayExitBlocked || 0) + 1;
        }, true);
        window.__eaaWorkdayExitSealed = 1;
      }
      // AND TAKE THE DOOR OFF ITS HINGES. A listener stops a click that is
      // delivered; pointer-events:none stops the element being the thing a
      // stray coordinate hits at all, which is how this link kept being
      // pressed when nothing had aimed at it.
      // Workday names these controls itself, in every language and tenant.
      // The whole header is site furniture: none of it is ever part of an
      // application, and the run that could not find Next spent its rounds
      // opening the language menu in the top-right corner instead.
      const EXIT_ID = '[data-automation-id="backToJobPosting"],'
        + '[data-automation-id="utilityMenuButton"],'
        + '[data-automation-id="utilityButtonSignIn"],'
        + '[data-automation-id^="navigationItem-"],'
        + '[data-automation-id="hammyMenuIcon"],'
        + '#languageSelectorButton';
      const seal = () => {
        let n = 0;
        const doors = new Set(document.querySelectorAll(EXIT_ID));
        for (const el of document.querySelectorAll('a,button,[role="button"],[role="link"]')) {
          const t = named(el);
          if (!doors.has(el) && (!t || t.length > 60 || !rx.test(t))) continue;
          el.style.pointerEvents = 'none';
          // Not a question either: the extractor read the language menu as a
          // combobox named "English Sign In" and offered it for answering.
          el.setAttribute('aria-disabled', 'true');
          if (el.hasAttribute('href')) {
            el.setAttribute('data-eaa-href', el.getAttribute('href') || '');
            el.removeAttribute('href');
          }
          n++;
        }
        return n;
      };
      const sealed = seal();
      // React replaces the header on every step, and an inline style dies with
      // the node it was written on. Re-seal whatever it puts back.
      if (!window.__eaaWorkdayExitObserver) {
        let pending = 0;
        window.__eaaWorkdayExitObserver = new MutationObserver(() => {
          if (pending) return;
          pending = requestAnimationFrame(() => { pending = 0; seal(); });
        });
        window.__eaaWorkdayExitObserver.observe(
          document.documentElement, {childList: true, subtree: true});
      }
      const blocked = window.__eaaWorkdayExitBlocked || 0;
      window.__eaaWorkdayExitBlocked = 0;
      return {blocked, sealed};
    }
    """

    _exit_sealed_once = False

    def _seal_the_exit(self) -> None:
        """Make "Back to Job Posting" unclickable while a form is on screen.

        THE PAGE ITSELF IS THE LAST GUARD. `safe_click` refuses a control whose
        name is a way out, and the adapters and injected scans refuse to choose
        one -- and four consecutive live runs still ended on the job posting
        with My Information filled in behind them, because a click does not
        have to be aimed at a link to land on it: a forced click on a control
        the framework had just replaced is delivered to whatever occupies that
        point, and on this page the neighbour is that link.

        A capture-phase listener costs nothing, cannot be reached by a stray
        coordinate, and is scoped to Workday's own apply URL. Nothing in an
        application ever needs to go back to the advert.
        """
        try:
            result = self.page.evaluate(self._SEAL_EXIT_JS) or {}
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_seal_the_exit")
            return
        blocked = int(result.get("blocked") or 0)
        sealed = int(result.get("sealed") or 0)
        if not self._exit_sealed_once and sealed:
            self._exit_sealed_once = True
            print(f"      [WORKDAY] çıkış bağlantısı mühürlendi ({sealed})")
            obs.event("workday.exit_sealed", count=sealed)
        if blocked:
            print(f"      [WORKDAY] 'Back to Job Posting' {blocked} kez engellendi")
            obs.event("workday.exit_blocked", level="WARNING", count=blocked)

    _entered_form = False

    def success_evidence(self, *, before=None, submitted: bool = False):
        """THE JOB BOARD WITH A Job_Application_ID IS THE RECEIPT.

        ESET's tenant answers Submit by dropping the applicant on its job list
        (".../ESET_External?source=LinkedIn&Job_Application_ID=<new id>") under
        a small dialog with nothing but a "full list of our open positions"
        link. No wording matched, the run read the job list as a landing page,
        pressed the first job, and the retry pass applied again: 16 runs, 16
        "Thank you for your application to job at ESET" mails. The id is minted
        by the send -- every run of the same posting got a new one -- so the
        board URL carrying it, after this run pressed Submit, is the proof.
        """
        evidence = super().success_evidence(before=before, submitted=submitted)
        if evidence.confirmed or self.page.is_closed():
            return evidence
        if not (submitted or getattr(self, "_submission_attempted", False)):
            return evidence
        url = str(self.page.url or "")
        if re.search(r"[?&]Job_Application_ID=\w{8,}", url) and "/apply" not in url.casefold():
            evidence.score = max(evidence.score, 100)
            evidence.confirmed = True
            evidence.probable = True
            evidence.reasons.append("workday_board_with_application_id")
            self._last_success_evidence = evidence
            obs.event("workday.receipt_board", url=url[:200])
        return evidence

    def before_step(self) -> None:
        """Called by the generic loop before each step is processed."""
        super().before_step()
        url = str(self.page.url or "").casefold()
        # The three-door screen reappears whenever a step bounces back to it.
        # A RELOADED DRAFT LIVES ON ".../apply" TOO. Jabil's refresh landed on
        # /apply with My Experience on screen and no three-door dialog: read as
        # the door screen, the step modules never ran and the shared pass wrote
        # Ukrainian over Turkish. The wizard's own step bar says it is the form.
        in_wizard = False
        if "/apply" in url and "applymanually" not in url:
            # Magna's "Continue Application" painted nothing for over ten
            # seconds; the entry gate gave up on a blank page that became My
            # Information a moment later. Wait for the door or the wizard.
            for _ in range(40):
                if self._wizard_on_screen() or self.page.get_by_role(
                    "button", name=self.APPLY_MANUALLY
                ).count() or self.page.locator(
                    'input[type="password"],[data-automation-id="email"],'
                    '[data-automation-id*="signIn" i],[data-automation-id*="SignInWith" i]'
                ).count():
                    break
                self.page.wait_for_timeout(500)
            in_wizard = not self._click_apply_manually() and self._wizard_on_screen()
        if "/apply" in url and ("applymanually" in url or in_wizard):
            self._entered_form = True
            self._seal_the_exit()
            self._answer_workday_widgets()
            self._sign_today()
        elif self._entered_form and "/apply" not in url:
            self._walk_back_into_the_application()

    def _sign_today(self) -> None:
        """THE SIGNATURE DATE IS TODAY. The CC-305 disability form (Self
        Identify) draws "Date*" as three spin boxes whose only name is
        "Month"/"Day"/"Year"; the id says dateSignedOn. Read as a birth date,
        the model refused it and Semtech stopped (2026-11-20)."""
        try:
            parts = self.page.locator('input[id*="dateSignedOn" i][id$="Month-input"]')
            if not parts.count() or not parts.first.is_visible():
                return
            month = parts.first
            from datetime import date as _date

            today = _date.today()
            values = self.page.evaluate(
                "() => [...document.querySelectorAll('input[id*=\"dateSignedOn\" i]')].map(e => e.value)")
            if values[:3] == [f"{today.month:02d}", f"{today.day:02d}", str(today.year)]:
                return
            # The spin box sits outside the viewport (Workday draws its own
            # display over it): click() waits forever, focus() reaches it.
            month.focus()
            self.page.keyboard.press("Backspace")
            self.page.keyboard.press("Backspace")
            self.page.keyboard.type(f"{today.month:02d}{today.day:02d}{today.year}", delay=60)
            self.page.keyboard.press("Tab")
            self.page.wait_for_timeout(300)
            print(f"      [WORKDAY] imza tarihi bugün: {today.isoformat()}")
            obs.event("workday.signature_date", date=today.isoformat())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday._sign_today")

    def _wizard_on_screen(self) -> bool:
        """Is an application step (not the advert or the door) on screen?"""
        try:
            return bool(self.page.locator(
                '[data-automation-id="progressBar"],[data-automation-id="pageFooterNextButton"],'
                '[data-automation-id="pageFooterSubmitButton"]'
            ).first.count())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_wizard_on_screen")
            return False

    def _walk_back_into_the_application(self) -> None:
        """Back on the advert with a half-filled application behind it.

        WORKDAY KEEPS THE DRAFT SERVER-SIDE, so re-entering costs two clicks
        and loses nothing -- the answers are still there, which is how a later
        run finds the source prompt already chipped. Every earlier version of
        this run treated leaving as terminal: the form was complete except for
        the phone number, the page went back to the posting, and the engine
        spent its whole retry budget on a control that no longer existed on a
        page that no longer held the form.

        Sealing the exit should mean this never fires. It is here because four
        runs proved that something can still get out, and being wrong about
        that must cost two clicks rather than the application.
        """
        try:
            apply_button = self.page.locator(
                'a[data-automation-id="adventureButton"]'
            ).first
            if not apply_button.count():
                return
            print("      [WORKDAY] ilana geri dönülmüş; başvuruya geri giriliyor")
            obs.event("workday.reentered_application", url=str(self.page.url or "")[:160])
            apply_button.click(timeout=6_000)
            self.page.wait_for_timeout(1_500)
            self._click_apply_manually()
            self.page.wait_for_timeout(1_500)
            if "/apply" in str(self.page.url or "").casefold():
                self._seal_the_exit()
                self._answer_workday_widgets()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_walk_back_into_the_application")
