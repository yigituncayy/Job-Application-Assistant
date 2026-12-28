"""Dispatch a field write and enter text or dates."""
from __future__ import annotations

from app import applicant

from ..dom_utils import clear_of_cover
from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..models import DetectedField
from ..utils import find_option
from ..utils import normalize_text
from pathlib import Path
from playwright.sync_api import Locator
import re
from .common import _DOTTED_DATE_COUNTRIES, _MONTH_FIRST_COUNTRIES, _MONTH_NAMES, _parse_history_date, _same_calendar_date, date_mask, render_date_mask
from .constants import FormEngineConstants

#: The engine's own decision words; never typed into a page.
STATUS_SENTINEL_RX = re.compile(r"(?:manual[_ ]?required|skip[_ ]?optional|undefined|null)", re.I)


def _without_letterhead(text: str) -> str:
    """The letter from its greeting on, when the box cannot hold all of it.

    Cablenet's box holds 600: a fifth of it went to the name, address and
    phone the form had already asked for (2026-12-25).
    """
    greeting = re.search(r"(?im)^[ \t]*(?:dear|hello|hi|sehr geehrte|say[ıi]n|merhaba)\b", text[:900])
    if not greeting or not greeting.start():
        return text
    head = text[: greeting.start()]
    # Only a letterhead stands before a greeting: an address or number, no prose.
    if not re.search(r"@|\d{3}", head) or re.search(r"[a-zçğıöşü]{3,}[.!?]\s", head.replace("@", " ")):
        return text
    return text[greeting.start():].lstrip()


class FieldWriterMixin(FormEngineConstants):
    def _fit_to_max_length(self, field: DetectedField, answer: str) -> str:
        """Cut prose to the control's own ``maxlength`` at a sentence end.

        The browser truncates silently: SmartRecruiters' 1440-character box
        kept "...would require employer sponsorship fo", the verifier compared
        that with the full letter, called the write failed and stopped the run.
        The answer is fitted BEFORE writing so the text ends on a whole
        sentence and the verifier compares what the box can hold.
        """
        if field.kind not in {"text", "textarea"} or not answer:
            return answer
        # PROSE CARRIES NO SEMICOLON. SmartRecruiters (Gcore) refuses ";" in
        # its message box ("This field cannot contain following characters:
        # ;"); Next was pressed three times against it. A comma reads the same.
        if field.kind == "textarea" and ";" in answer:
            answer = re.sub(r"\s*;\s*", ", ", answer)
        answer = self._plain_prose(answer)
        answer = self._fit_to_pattern(field, answer)
        answer = self._fit_to_latin(field, answer)
        limit = self._text_length_limit(field)
        if limit <= 0 or len(answer) <= limit:
            return answer
        if field.kind == "textarea":
            answer = _without_letterhead(answer)
            if len(answer) <= limit:
                return answer
        # A SHORT BOX TAKES THE SAME WORDS ABBREVIATED, not a cut word. Taleo's
        # Job Title holds 25: "System & Network Assistant Specialist" became
        # "System & Network Asst. Spec." rather than "...Assistan".
        if field.kind == "text" and len(answer) <= limit * 2 and "." not in answer.rstrip("."):
            short = answer
            for long_word, abbr in (
                ("Assistant", "Asst."), ("Specialist", "Spec."), ("Engineering", "Eng."),
                ("Engineer", "Eng."), ("Security", "Sec."), ("Network", "Netw."),
                ("Management", "Mgmt."), ("Manager", "Mgr."), ("Administrator", "Admin."),
                ("Infrastructure", "Infra."), ("Information", "Info."), ("Technology", "Tech."),
                ("Software", "SW"), ("System", "Sys."), (" and ", " & "),
            ):
                if len(short) <= limit:
                    break
                short = short.replace(long_word, abbr)
            if len(short) <= limit:
                print(f"      [MAXLENGTH] {str(field.label)[:44]}: {answer!r} -> {short!r} (sınır {limit})")
                return short
            answer = short
        head = answer[:limit]
        cut = max(head.rfind(mark) for mark in (". ", "! ", "? ", ".\n", "!\n", "?\n"))
        if cut >= limit // 2:
            head = head[: cut + 1]
        else:
            # A FIRST SENTENCE LONGER THAN THE BOX. Kuehne+Nagel's 199-character
            # motivation ended "...exactly the work I have been doing at". End
            # on the last clause instead, and close it as a sentence.
            clause = max(head[: limit - 1].rfind(mark) for mark in (", ", "; ", " and ", " because ", " which "))
            if clause >= limit // 2:
                head = head[:clause].rstrip(" ,;") + "."
            else:
                head = head[: head.rfind(" ")] if " " in head else head
        fitted = head.rstrip()
        print(f"      [MAXLENGTH] {str(field.label)[:44]}: {len(answer)} -> {len(fitted)} karakter (sınır {limit})")
        return fitted

    def _plain_prose(self, answer: str) -> str:
        """Typographic characters out, and only the applicant's own number in.

        Computacenter refused a model's "E\u2011Mail" (non-breaking hyphen):
        its box allows letters, digits and common punctuation only. The same
        sentence gave "+90 595 098 73 736" as the phone: a number the model
        made up. A phone-shaped run of 9+ digits that is not the applicant's
        own number is replaced by it.
        """
        text = str(answer or "")
        text = re.sub("[\u2010\u2011\u2012\u2212]", "-", text)
        text = re.sub("[\u00a0\u202f\u2009\u200a\u2007]", " ", text)
        text = text.replace("\u200b", "")
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:  # noqa: BLE001
            personal = {}
        own = re.sub(r"\D+", "", str(personal.get("phone") or "")).lstrip("0")
        cc = re.sub(r"\D+", "", str(personal.get("phone_country_code") or applicant.dial()))
        if len(own) >= 9:
            shown = f"+{cc} {own[:3]} {own[3:6]} {own[6:8]} {own[8:]}".strip()

            def fix(match: re.Match) -> str:
                digits = re.sub(r"\D+", "", match.group(0))
                core = digits[len(cc):] if digits.startswith(cc) else digits
                core = core.lstrip("0")
                if digits.startswith("00"):
                    core = digits[2 + len(cc):] if digits[2:].startswith(cc) else digits[2:]
                return match.group(0) if core == own else shown

            phone_word = re.compile(r"(phone|tel|mobil|handy|whatsapp|call|erreichbar|reach|contact|kontakt|gsm|cell)", re.I)

            def maybe(m: re.Match) -> str:
                said = m.group(0).lstrip()
                if len(re.sub(r"\D+", "", said)) < 9:
                    return m.group(0)
                if not (said.startswith(("+", "00")) or phone_word.search(text[max(0, m.start() - 40):m.start()])):
                    return m.group(0)
                return fix(m)

            text = re.sub(r"(?<![\w/])(?:\+|00)?\d[\d ().-]{7,}\d(?![\w/])", maybe, text)
        return text

    _LATIN_ONLY_RX = re.compile(
        r"(?i)\b(?:only|just)\s+(?:latin|english|ascii|roman)\s+(?:characters|letters)"
        r"|\b(?:latin|english)\s+(?:characters|letters)\s+only\b"
        r"|\bspecial characters (?:are )?not allowed\b|\bnur lateinische\b"
    )

    def _fit_to_latin(self, field: DetectedField, answer: str) -> str:
        """Plain Latin letters when the box says it takes nothing else.

        Eurobank's work rows refuse "NORTHWIND IT and Software A.Ş." and
        "System & Network Assistant Specialist" ("Only Latin characters and
        spaces allowed"); a page agent then invented "Systems Administrator"
        for every row (2026-12-11). The same words, folded, are the answer.
        """
        said = f"{getattr(field, 'error', '') or ''} {getattr(field, 'context_text', '') or ''}"
        if not answer or not self._LATIN_ONLY_RX.search(said):
            return answer
        folded = answer.translate(str.maketrans("ŞşİıĞğÜüÖöÇçÄäßÉéÈèÁáÀàÍíÓóÚúÑñ", "SsIiGgUuOoCcAasEeEeAaAaIiOoUuNn"))
        folded = re.sub(r"\s*&\s*", " and ", folded)
        if re.search(r"(?i)\band spaces\b|\bletters and spaces\b", said):
            folded = re.sub(r"[^A-Za-z ]+", " ", folded.replace(".", ""))
        folded = re.sub(r"\s{2,}", " ", folded).strip()
        if folded != answer:
            print(f"      [LATIN] {str(field.label)[:44]}: {answer!r} -> {folded!r}")
        return folded

    def _fit_to_pattern(self, field: DetectedField, answer: str) -> str:
        """The control's own ``pattern`` decides the answer's shape.

        Michael Page's salary box carries pattern="^[0-9]*$" ("Only numeric
        values accepted"); "70,000 EUR gross" was refused, Jetzt bewerben was
        pressed three times and the job was left as LOOP. A value the pattern
        refuses is reduced to its number when the number fits; otherwise it is
        written as it was (the page's message then reaches the agent).
        """
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            pattern = str(target.evaluate("n => n.getAttribute('pattern') || ''") or "") if target.count() else ""
        except Exception:  # noqa: BLE001
            pattern = ""
        if not pattern and answer and not answer.isdigit() and re.match(r"\D{0,12}\d", answer):
            # The box says it in words, and only once text is in it: the
            # figure is kept for every later pass (Deel, 2026-12-26).
            from ..ats.flow.hard_gate import digits_only_box

            try:
                if digits_only_box(target, str(getattr(self.job, "job_id", "") or ""), str(field.label)):
                    pattern = "^[0-9]*$"
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fit_to_pattern.words")
        if not pattern or not answer:
            return answer
        try:
            rx = re.compile(r"^(?:" + pattern.strip().lstrip("^").rstrip("$") + r")$")
        except re.error:
            return answer
        if rx.match(answer):
            return answer
        found = re.search(r"\d[\d.,'  ]*", answer)
        if not found:
            return answer
        number = found.group(0).strip()
        candidates = [re.sub(r"\D", "", number)]
        # "70.000,50" / "70,000.50": the integer part alone, separators gone.
        whole = re.split(r"[.,](?=\d{1,2}$)", number)[0]
        candidates.append(re.sub(r"\D", "", whole))
        for candidate in candidates:
            if candidate and rx.match(candidate):
                print(f"      [PATTERN] {str(field.label)[:44]}: {answer!r} -> {candidate!r} (pattern {pattern[:30]})")
                return candidate
        return answer

    _PAINTED_SELECT_JS = r"""
    ({key, wanted}) => {
      // A HIDDEN <select> WITH ITS OWN PAINTED LIST. OTYS (i4m.be) keeps the
      // real select in div.select_hider and draws div.option[value] rows above
      // it; the native value was set, the painted list still read "Selecteer
      // een optie" and the person saw an empty form. The painted row whose
      // value is the chosen option is the control to press.
      const node = document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`);
      if (!node || node.tagName !== 'SELECT') return '';
      const norm = v => String(v || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
      const option = [...node.options].find(o => norm(o.text) === norm(wanted));
      if (!option) return '';
      const values = new Set([...node.options].map(o => String(o.value)).filter(Boolean));
      let box = node.parentElement;
      for (let d = 0; box && d < 4; d += 1, box = box.parentElement) {
        const rows = [...box.querySelectorAll('[value],[data-value]')]
          .filter(r => !node.contains(r) && r !== node && r.tagName !== 'OPTION' && r.tagName !== 'INPUT');
        const hits = rows.filter(r => values.has(String(r.getAttribute('value') ?? r.getAttribute('data-value'))));
        if (hits.length >= Math.min(2, values.size)) {
          // THE OPTION PANEL, NOT THE CHIP. A chosen chip carries the same
          // value as its row and comes first in the DOM; taken as the row it
          // was clicked -- its x removes the choice -- and the check read the
          // chip's own text away. The panel is the parent holding most rows.
          const counts = new Map();
          hits.forEach(r => counts.set(r.parentElement, (counts.get(r.parentElement) || 0) + 1));
          const panel = [...counts.entries()].sort((a, b) => b[1] - a[1])[0][0];
          const row = hits.find(r => r.parentElement === panel
            && String(r.getAttribute('value') ?? r.getAttribute('data-value')) === String(option.value));
          if (!row) return '';
          // What the person SEES decides, not the row's class: OTYS marks the
          // row "selected" from the hidden select while its label still says
          // "Selecteer een optie" (Month/Year stayed blank).
          // A closed panel's rows are not rendered text, so the box's own
          // innerText is the chips/label the person sees; an open panel's
          // rows are taken out first. Removing [value] nodes also removed the
          // chips (they carry value too) and a shown choice was clicked again
          // -- a toggle that UNSELECTED it on multi lists.
          // The shown label/chips are the box's text OUTSIDE the option
          // panel and the hidden select, read from its text nodes: innerText
          // depends on the panel being open (open, OTYS hides the label and
          // the shown "English" read as nothing -- clicked again).
          const shown = [];
          const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
          for (let t = walker.nextNode(); t; t = walker.nextNode()) {
            if (panel.contains(t) || node.parentElement.contains(t)) continue;
            shown.push(t.textContent);
          }
          const seen = norm(shown.join(' '));
          const want = norm(option.text);
          if (want && ` ${seen} `.includes(` ${want} `)) return 'synced';
          box.setAttribute('data-eaa-painted-box', key);
          row.setAttribute('data-eaa-painted-row', key);
          return 'click';
        }
      }
      return '';
    }
    """

    def _sync_painted_select(self, field: DetectedField, choice: str) -> bool:
        """Choose in the site's painted list; True when the hidden select now holds it."""
        try:
            verdict = str(self._scope.evaluate(self._PAINTED_SELECT_JS, {"key": field.key, "wanted": choice}) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_sync_painted_select.probe")
            return False
        if verdict == "synced":
            return self._hidden_select_holds(field, choice)
        if verdict != "click":
            return False
        key = str(field.key)
        try:
            # A list left open by the previous field covers this one.
            self._safe_escape()
            self.page.wait_for_timeout(120)
            row = self._scope.locator(f'[data-eaa-painted-row="{key}"]').first

            def press(locator) -> None:
                # A real click first; a sticky header or the widget's own
                # overlay can take it, and these lists listen to the DOM
                # events themselves, so the same events are then sent there.
                locator.evaluate("e => e.scrollIntoView({block: 'center'})")
                try:
                    locator.click(timeout=1500)
                except Exception:  # noqa: BLE001
                    locator.evaluate(
                        "e => ['mousedown','mouseup','click'].forEach(t => "
                        "e.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window})))"
                    )

            if not row.is_visible(timeout=300):
                box = self._scope.locator(f'[data-eaa-painted-box="{key}"]').first
                # The opener is the first VISIBLE part of the widget.
                opener = box.locator(":scope > *:visible").first
                press(opener if opener.count() else box)
                self.page.wait_for_timeout(300)
            press(row)
            self.page.wait_for_timeout(200)
            self._safe_escape()
        except Exception as exc:  # noqa: BLE001
            print(f"      [PAINTED-SELECT] {str(field.label)[:50]}: çizili liste seçilemedi ({type(exc).__name__}: {str(exc).splitlines()[0][:80]} | {[l.strip()[:90] for l in str(exc).splitlines() if 'intercept' in l or 'visible' in l or 'locator(' in l][:3]})")
            obs.swallowed(exc, "_sync_painted_select.click")
            return False
        held = self._hidden_select_holds(field, choice)
        print(f"      [PAINTED-SELECT] {str(field.label)[:50]}: çizili listeden seçildi -> {choice[:40]}"
              + ("" if held else " (gizli select tutmadı; doğrudan yazılacak)"))
        return held

    def _sync_all_painted_selects(self, fields: list[DetectedField]) -> int:
        """Every hidden select that holds a value shows it in its painted list."""
        done = 0
        for field in fields:
            if field.kind != "select":
                continue
            try:
                target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                if not target.count() or target.is_visible(timeout=150):
                    continue
                chosen = [str(t) for t in target.evaluate(
                    "e => [...e.selectedOptions].filter(o => o.value).map(o => o.text)") or []]
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_sync_all_painted_selects.read")
                continue
            # A multi list's row TOGGLES: pressing a row the hidden select
            # already holds takes the choice away (OTYS Availability ended
            # empty). The record is the select; only single lists are drawn.
            if len(chosen) > 1 or target.evaluate("e => e.multiple"):
                continue
            for label in chosen:
                verdict = ""
                try:
                    verdict = str(self._scope.evaluate(self._PAINTED_SELECT_JS, {"key": field.key, "wanted": label}) or "")
                except Exception:  # noqa: BLE001
                    verdict = ""
                if verdict == "click" and self._sync_painted_select(field, label):
                    done += 1
        return done

    def _hidden_select_holds(self, field: DetectedField, choice: str) -> bool:
        try:
            return bool(self._scope.evaluate(
                r"""({key, wanted}) => {
                  const n = document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`);
                  const norm = v => String(v || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
                  return Boolean(n && n.tagName === 'SELECT' && [...n.selectedOptions].some(o => norm(o.text) === norm(wanted)));
                }""",
                {"key": field.key, "wanted": choice},
            ))
        except Exception:  # noqa: BLE001
            return False

    def _text_length_limit(self, field: DetectedField) -> int:
        """The box's character limit: its ``maxlength`` or the one it prints."""
        if field.kind not in {"text", "textarea"}:
            return 0
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            limit = int(target.evaluate("n => n.maxLength") or 0) if target.count() else 0
        except Exception:  # noqa: BLE001
            limit = 0
        written = self._written_length_limit(field)
        if written and (limit <= 0 or written < limit):
            limit = written
        return max(0, limit)

    _WRITTEN_LIMIT_JS = r"""
    (el) => {
      // The limit the page only SAYS: Kuehne+Nagel (Phenom) prints "should NOT
      // be longer than 199 characters" under a textarea with no maxlength, and
      // Submit was pressed three times against it.
      // The climb crosses shadow roots: Red Bull's cosmos-textarea says
      // "Message cannot be longer than 1000 characters." beside its host, in
      // the light DOM, and the 1,300-character letter held Absenden.
      const up = n => n.parentElement || ((n.getRootNode && n.getRootNode().host) || null);
      let box = up(el), text = '', drawn = '';
      for (let d = 0; box && d < 4; d += 1, box = up(box)) {
        const hosted = [...box.querySelectorAll('*')].filter(n => n.shadowRoot
          && n.shadowRoot.querySelector('input,textarea,select')).length;
        if (box.querySelectorAll('input,textarea,select').length + hosted > 1) break;
        text = box.innerText || text;
        drawn = box.textContent || drawn;
      }
      // Laravel's stock message: "must not be greater than 1000 characters"
      // (Net-Connect: three refused submits, 2026-12-22).
      const m = [...text.matchAll(/(?:longer than|greater than|not exceed|exceeds?|more than|maximum(?: of)?|max\.?|at most|up to|no more than|höchstens|maximal|en fazla)\s*(\d{2,5})\s*(?:characters|chars|zeichen|karakter|caractères|caracteres|tekens)/gi)];
      // A counter under the box says it too: "116/50 znak\u016f" (RENOMIA).
      // Oracle hides "53 out of 30 characters" until the box has focus, so the
      // counter is read from the markup too (CSC, 2026-12-22).
      const counter = [...(text + ' \n ' + drawn).matchAll(/\b\d{1,5}\s*(?:\/|out of|of)\s*(\d{2,5})\s*(?:characters|chars|zeichen|znak\u016f|znaku|znak\u00f3w|caratteri|caracteres|caract\u00e8res|tekens|karakter|tecken|tegn|merkki\u00e4)/gi)];
      // Synmatch: "Keep this under 200 characters." under the Headline.
      const under = [...text.matchAll(/(?:under|less than|fewer than|below)\s*(\d{2,5})\s*(?:characters|chars|zeichen|karakter|caractères|caracteres|tekens)/gi)]
        .map(x => [x[0], String(Number(x[1]) - 1)]);
      // SuccessFactors: "Answer size should be 200 characters or less."
      // (PartnerRe: 240 characters written, refused twice, 2026-12-22).
      const orLess = [...text.matchAll(/(\d{2,5})\s*(?:characters|chars)\s*(?:or less|or fewer|max(?:imum)?\b|limit\b)/gi)];
      const all = [...m, ...counter, ...under, ...orLess];
      return all.length ? Math.min(...all.map(x => Number(x[1]))) : 0;
    }
    """

    def _written_length_limit(self, field: DetectedField) -> int:
        if field.kind not in {"text", "textarea"}:
            return 0
        # THE LIMIT IS REMEMBERED. Kuehne+Nagel prints "should NOT be longer
        # than 199 characters" only while the box is too long; once fitted the
        # message vanished, the guard forgot the limit and wrote the 809
        # character answer back.
        memory = getattr(self, "_length_limits", None)
        if not isinstance(memory, dict):
            memory = self._length_limits = {}
        name = normalize_text(str(field.label or ""))[:160]
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            limit = int(target.evaluate(self._WRITTEN_LIMIT_JS) or 0) if target.count() else 0
        except Exception:  # noqa: BLE001
            limit = 0
        # The extractor already read the box's own error: Oracle keeps "Enter a
        # maximum of 30 characters." outside the four levels climbed above, so
        # CSC's salary stood and the job circled its pages (2026-12-22).
        said = re.search(r"(?i)\b(?:maximum(?: of)?|max\.?|longer than|greater than|not exceed|at most|up to|no more than)"
                         r"\s*(\d{2,5})\s*char", str(getattr(field, "error", "") or ""))
        if said and (not limit or int(said.group(1)) < limit):
            limit = int(said.group(1))
        # "Maximum length exceeded" and no number (Bloomberg's Notes line, Avature):
        # the usual 255, then half of whatever was refused.
        if not limit and re.search(r"(?i)max\w* length (?:was |is )?exceeded|\b(?:text|value|answer) is too long",
                                   str(getattr(field, "error", "") or "")):
            held = len(str(field.value or ""))
            # The words stay on screen until the next press: one cut per box.
            limit = int(memory.get(name, 0) or 0) or (250 if held > 255 else max(held // 2, 40) if held else 0)
        if not limit:
            # THE PAGE'S ERROR LIST NAMES THE BOX. Taleo: 'The value in the
            # field "Job Title" exceeds the maximum length allowed (25).'
            try:
                body = str(self.page.evaluate(
                    "() => (document.body && document.body.innerText || '').slice(0, 20000)") or "")
            except Exception:  # noqa: BLE001
                body = ""
            own = re.sub(r"[\s.*:]+$", "", str(field.label or "")).strip().casefold()
            for quoted, number in re.findall(
                r'field\s+["\u201c]([^"\u201d]{1,80})["\u201d][^.\n]{0,40}?max\w*\s+length[^\d\n]{0,20}(\d{1,5})',
                body, re.I,
            ):
                if own and quoted.strip().casefold() == own:
                    limit = int(number)
                    break
            # SuccessFactors: "... below. Please provide further information
            # (e.g. name of publication or job board): has a max length of 100."
            # (SF Alberta, 2026-12-21: the 130-character answer "stood").
            if not limit and own:
                for named, number in re.findall(
                    r"([^\n]{1,200}?)\s*has a max(?:imum)? length of\s*(\d{1,5})", body, re.I,
                ):
                    named = re.sub(r"[\s.*:]+$", "", named).strip().casefold()
                    if named.endswith(own):
                        limit = int(number)
                        break
            # AN ALERT MAY CALL THE BOX BY ANOTHER NAME. SIXT: "The Message to
            # hiring manager field must not be greater than 1000 characters"
            # over a box titled "Let the company know about your interest".
            # The wizard goes back a page, so the number is kept for the run
            # and applies to paragraph boxes only (2026-12-22).
            for number in re.findall(
                r"(?i)\bfield (?:must|may|should) not be (?:greater|longer|more) than\s*(\d{3,5})\s*char", body
            ):
                memory["*alert"] = min(int(number), int(memory.get("*alert", 0) or 0) or int(number))
        if limit:
            memory[name] = limit
            return limit
        if field.kind == "textarea" and name not in memory and memory.get("*alert"):
            return int(memory["*alert"])
        return int(memory.get(name, 0) or 0)

    def fill_field(self, field: DetectedField, answer: str) -> None:
        self._fill_field_core(field, answer)
        self._ui5_commit(field, answer)

    # SAP UI5 KEEPS ITS OWN MODEL. Typed text and a clicked row radio change
    # the DOM; the model behind them changes on the control's change /
    # selectionChange event. Schwarz re-rendered the parser's "+905301234566"
    # over our 5301234566 and rejected the submit ("Please also fill in
    # Telephone number and Consider my application data...", 2026-12-21).
    _UI5_COMMIT_JS = r"""
    (el, answer) => {
      const core = window.sap && sap.ui && sap.ui.getCore && sap.ui.getCore();
      if (!core) return '';
      const inputHost = el.closest && el.closest('.sapMInputBase');
      if (inputHost && el.matches('input,textarea')) {
        const ctl = core.byId(inputHost.id);
        if (ctl && ctl.setValue && ctl.fireChange) {
          ctl.setValue(el.value);
          ctl.fireChange({value: el.value});
          return 'input';
        }
      }
      // A single-choice table (radio per row): the row whose text is the answer.
      const table = el.closest && (el.closest('.sapMList, .sapMListTbl') || el.querySelector?.('.sapMList, .sapMListTbl'));
      if (!table || !answer) return '';
      const norm = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const want = norm(answer).slice(0, 60);
      const row = [...table.querySelectorAll('tr.sapMLIB, li.sapMLIB')].find(r => norm(r.innerText).startsWith(want) || norm(r.innerText).includes(want));
      if (!row) return '';
      let list = null;
      for (let n = table; !list && n; n = n.parentElement) list = n.id ? core.byId(n.id) : null;
      const item = core.byId(row.id);
      if (!list || !item || !list.setSelectedItem) return '';
      list.setSelectedItem(item, true);
      if (list.fireSelectionChange) list.fireSelectionChange({listItem: item, listItems: [item], selected: true});
      return 'list';
    }
    """

    def _ui5_commit(self, field: DetectedField, answer: str = "") -> None:
        if field.kind not in {"text", "textarea", "tel", "email", "number", "radio", "radio_group", ""}:
            return
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return
            done = target.evaluate(self._UI5_COMMIT_JS, str(answer or "") if field.kind in {"radio", "radio_group"} else "")
            if done:
                obs.event("field.ui5_commit", kind=str(field.kind), how=str(done))
        except Exception as _obs_exc:  # noqa: BLE001 - advisory
            obs.swallowed(_obs_exc, "_ui5_commit")

    def _fill_through_search_window(self, target: Locator, answer: str) -> bool:
        """A read-only box whose own link opens a search window (PageUp).

        "Company Name *" cannot be typed: its link opens SearchDialog, a list
        to search, with "Didn't find what you were looking for?" and a text box
        when nothing matches. True once the box shows the answer.
        """
        link = target.locator("xpath=following-sibling::a[contains(@onclick,'SearchDialog')]").first
        wanted = str(answer or "").strip()
        if not wanted or not link.count():
            return False
        with self.page.expect_popup(timeout=10000) as opened:
            link.click(timeout=5000)
        window = opened.value
        try:
            window.wait_for_load_state("domcontentloaded", timeout=15000)
            box = window.locator("input[type=text][id$=SearchText]").first
            box.fill(wanted[: int(box.get_attribute("maxlength") or 50)], timeout=8000)
            window.locator("input[type=submit][id$=SearchButton]").first.click(timeout=8000)
            other = window.locator(".notFoundWrapper input[type=checkbox]").first
            other.wait_for(state="visible", timeout=15000)
            rows = window.locator("select[id$=SearchSelectBox] option")
            same = next((i for i, text in enumerate(rows.all_inner_texts())
                         if normalize_text(text) == normalize_text(wanted)), None)
            if same is not None:
                window.locator("select[id$=SearchSelectBox]").first.select_option(index=same, timeout=5000)
            else:
                other.check(timeout=5000)
                own = window.locator("#OtherEntryText input[type=text]").first
                own.fill(wanted[: int(own.get_attribute("maxlength") or 50)], timeout=5000)
            choose = window.locator("input[type=button][onclick*=SelectButtonPressed]").first
            # The page enables "Select" on the text box's own key event.
            if choose.is_disabled():
                window.locator("#OtherEntryText input[type=text]").first.press("End")
            choose.click(timeout=5000)
            self.page.wait_for_timeout(400)
        finally:
            if not window.is_closed():
                window.close()
        return bool(target.input_value(timeout=2000).strip())

    def _fill_field_core(self, field: DetectedField, answer: str) -> None:
        # OUR OWN STATUS WORDS ARE NEVER AN ANSWER. A model replied
        # "manual_required" as the VALUE of SafeAD's "Average grade of masters
        # studies" and it was typed into the box, one click from Submit.
        if STATUS_SENTINEL_RX.fullmatch(str(answer or "").strip()):
            raise RuntimeError(f"Durum kelimesi cevap değildir; yazılmadı: {answer!r}")
        # A truth-sweep correction outranks whoever writes this question again.
        from .common import TRUTH_OVERRIDES, truth_key
        corrected = TRUTH_OVERRIDES.get(truth_key(field.label, field.options))
        if corrected and normalize_text(corrected) != normalize_text(str(answer or "")):
            print(f"      [TRUTH-SWEEP] {str(field.label or '')[:60]}: {str(answer)[:30]!r} yerine düzeltilmiş cevap {corrected!r}")
            answer = corrected
        # A list left open by the option read is only this write's to use.
        self._close_discovered_list(
            keep_key=str(field.key or "") if self._discovered_list_reusable(field) else ""
        )
        target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
        # A CONTROL IN A SHUT <details> CANNOT BE WRITTEN. jobposting.pro
        # keeps "Describe your motivations" inside "Personalize your message
        # ... click here!": every fill waited 12 s for visibility, failed, and
        # the gate blocked Apply. The disclosure is opened first.
        try:
            if target.count() and target.evaluate(
                "el => { let d = el.closest('details:not([open])'), n = 0;"
                " while (d) { d.open = true; n++; d = d.parentElement && d.parentElement.closest('details:not([open])'); }"
                " return n > 0; }"
            ):
                self.page.wait_for_timeout(150)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "fill_field.open_details")
        if target.count() and not self._write_target_identity_ok(target, field):
            relocated = self._relocate_field(field)
            if relocated is None:
                raise RuntimeError(
                    "Alanın kimliği değişti ve yeniden bulunamadı; yazılmadı."
                )
            # No second guard pass on the relocated node. `_match_field`
            # identified this question on a freshly extracted DOM by
            # fingerprint, then operation identity, then label+kind -- that IS
            # the identity check, done against live data. Asking the stamp
            # comparison again just replayed the failure that sent us here and
            # turned every drift into an unrecoverable checkpoint.
            print(
                f"      [WRITE-GUARD] {str(field.label)[:44]}: işaret başka "
                f"kontrole kaymış; yeniden bulundu ({field.key} -> {relocated.key})"
            )
            obs.event(
                "field.write_target_drifted",
                level="WARNING",
                label=str(field.label or "")[:120],
                old_key=str(field.key or ""),
                new_key=str(relocated.key or ""),
            )
            field = relocated
            target = self._scope.locator(
                f'[data-eaa-field="{relocated.key}"]'
            ).first
            if not target.count():
                raise RuntimeError(
                    "Alanın kimliği doğrulanamadı; yanlış kontrole yazılmadı."
                )
        if target.count() and field.kind != "file" and target.evaluate(
            "el => el.tagName === 'INPUT' && el.readOnly && !!el.parentElement"
            " && !!el.parentElement.querySelector('a[onclick*=\"SearchDialog\"]')"
        ):
            if not self._fill_through_search_window(target, answer):
                raise RuntimeError(f"Arama penceresi cevabı yazmadı: {field.label}")
            print(f"      [SEARCH-WINDOW] {str(field.label)[:44]}: {str(answer)[:60]}")
            return
        if not target.count():
            # A vanished file control is recoverable: the widget replaced it,
            # it did not disappear from the page. Every other kind is a genuine
            # rerender and keeps the original behaviour.
            recovered = None
            if field.kind == "file":
                recovered = self._recover_file_input(field, answer)
                if recovered is None and self._open_upload_menu():
                    recovered = self._recover_file_input(field, answer)
            if recovered is None:
                # A rerender replaces the node and takes data-eaa-field with
                # it, but the QUESTION is still on the page. onlyfy rebuilds
                # its notice-period radio group on every click: the retry
                # reported "the field vanished from the DOM", the run stopped
                # for manual intervention, and the very next pass answered the
                # same question on its first try.
                relocated = self._relocate_field(field)
                if relocated is None:
                    raise RuntimeError("Alan DOM'dan kayboldu.")
                print(
                    f"      [RERENDER] {str(field.label)[:44]}: kontrol "
                    f"yenilendi ({field.key} -> {relocated.key})"
                )
                obs.event(
                    "field.relocated_after_rerender",
                    label=str(field.label or "")[:120],
                    old_key=str(field.key or ""),
                    new_key=str(relocated.key or ""),
                )
                field = relocated
                target = self._scope.locator(
                    f'[data-eaa-field="{relocated.key}"]'
                ).first
                if not target.count():
                    raise RuntimeError("Alan DOM'dan kayboldu.")
            else:
                # ONLY A RECOVERED FILE INPUT IS ONE. These three lines sat
                # outside the branch, so a relocated TEXT field announced
                # "[FILE-RECOVER] Email: yeni file input bulundu" and then had
                # its freshly found target overwritten with None -- every
                # rerendered text box was written through a locator that did
                # not exist. Workday replaces the Phone Number input on blur,
                # which is how it surfaced.
                obs.event(
                    "file.input_recovered",
                    field=str(field.key or ""),
                    label=str(field.label or "")[:120],
                )
                print(
                    f"      [FILE-RECOVER] {str(field.label)[:44]}: "
                    "yeni file input bulundu"
                )
                target = recovered

        if field.kind == "text":
            # A Workday prompt (selectinput) read as text still takes a chip.
            try:
                is_prompt = bool(target.evaluate("el => el.getAttribute('data-uxi-widget-type') === 'selectinput'"))
            except Exception:  # noqa: BLE001
                is_prompt = False
            if is_prompt:
                self._fill_combobox(target, field, answer)
                return
        if field.kind in {"text", "email", "tel", "url", "password", "textarea", "number", "date"}:
            # TEXT IS NEVER TYPED INTO A LIST. Cpl drew its next step while the
            # old First Name was being rewritten; the same key was now the work
            # permit <select>, and the "Y" of the name chose "Yes, I am an
            # Irish citizen" (2026-12-12).
            try:
                other_shape = bool(target.evaluate(
                    "el => el.tagName === 'SELECT' || (el.tagName === 'INPUT' && ['radio','checkbox','file'].includes(el.type))"
                ))
            except Exception:  # noqa: BLE001
                other_shape = False
            if other_shape and field.kind != "date":
                raise RuntimeError("Alan DOM'dan kayboldu.")
            self._fill_textual(target, field, answer)
            return
        if field.kind == "file":
            path = Path(answer)
            if not path.exists():
                raise FileNotFoundError(path)
            accept = str(target.get_attribute("accept") or "").casefold().strip()
            if accept and not self._file_allowed_by_accept(path, accept):
                raise RuntimeError(
                    f"Dosya türü bu upload alanı tarafından kabul edilmiyor: {path.name}; accept={accept}"
                )
            category = self._choose_document_category(target, field)
            self._begin_upload_watch()
            self._set_files_through_trigger(target, path)
            self._note_consumed_upload(target, path)
            self._accept_upload_consent()
            # ONE INPUT FOR EVERY DOCUMENT: once the CV is filed the list drops
            # "CV" and the input reads as a generic optional upload -- Weibel's
            # hr-manager page required a cover letter that was never sent.
            if category and re.match(r"(?i)\s*(cv|resume|curriculum)", category):
                self._upload_cover_by_category()
            if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
                self._finish_image_crop()
            return
        # A UI5 sap.m.Select IS WRITTEN THROUGH ITS CONTROL. Schwarz Digits'
        # apply dialog draws Geschlecht and each document's Kategorie as UI5
        # selects; clicking their popover rows and the Escape after them
        # closed the whole dialog, and the run looped on "Alan DOM'dan
        # kayboldu".
        if field.kind in {"select", "combobox"} and not getattr(field, "multiple", False) \
                and self._write_ui5_select(target, answer):
            return
        # A PAINTED BOX OVER A HIDDEN <select>: THE SELECT IS THE ANSWER.
        # hr-manager's phone prefix is a dselect button over a display:none
        # CountryCodeList; clicking "Turkey[+90]" in the painted list never
        # reached the select the form posts, so the prefix stayed empty.
        if (
            field.kind == "combobox"
            and not getattr(field, "multiple", False)
            and self._write_backing_select(target, answer)
        ):
            # A RADIX TRIGGER IGNORES ITS HIDDEN <select>. onlyfy's Salutation
            # kept data-placeholder after the mirror write and the same write
            # was repeated three times; the painted list is clicked instead.
            # A ROLE=COMBOBOX THAT STILL SHOWS NOTHING did not take it either:
            # Lindner's React list kept an empty box over salutation="0", the
            # form re-rendered the select back and Anrede/Land were "damaged"
            # after every field.
            try:
                still_placeholder = bool(target.evaluate(
                    "el => el.hasAttribute('data-placeholder') || ("
                    "el.getAttribute('role') === 'combobox' && el.tagName !== 'INPUT'"
                    " && el.tagName !== 'BUTTON' && !(el.innerText || '').trim())"
                ))
            except Exception:  # noqa: BLE001
                still_placeholder = False
            if not still_placeholder:
                self._close_discovered_list()
                return
        # SEVERAL ANSWERS, ONE CHIP EACH (multi_select.py). Routed by the
        # control's shape before any single-choice path can clear its chips.
        # "A||B" is several answers whatever the markup says: typed whole
        # into Hibob's Skills it became one chip "Microsoft 365||Active...".
        if (
            field.kind in {"select", "combobox"}
            and ("||" in str(answer) or self._is_multi_select(target, field))
            and not self._is_phone_dial_field_runtime(field)
        ):
            self._fill_multi_select(target, field, answer)
            return
        if field.kind in {"select", "combobox"} and self._is_calendar_part(list(field.options or [])):
            if self._answer_calendar_part(target, field, answer):
                return
        if field.kind == "checkbox":
            self._fill_checkbox(target, answer, field)
            return
        if field.kind == "select" and self._fill_range(target, field, answer):
            # A range list (day/month/year) under a painted list (OTYS) too.
            try:
                if not target.is_visible(timeout=200):
                    chosen = str(target.evaluate("e => e.selectedOptions[0] ? e.selectedOptions[0].text : ''") or "")
                    if chosen:
                        self._sync_painted_select(field, chosen)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "fill_range.painted")
            return
        if field.kind == "select":
            live_options = list(field.options or [])
            if not live_options:
                try:
                    live_options = [
                        str(x) for x in target.locator("option").all_text_contents()
                        if str(x).strip()
                    ]
                except Exception:
                    live_options = []
            choice = find_option(answer, live_options)
            if choice is None:
                # Some libraries expose a native-looking field as a custom
                # select/combobox. Reuse the general option pipeline before AI.
                if self._select_virtualized_dropdown(
                    target,
                    answer=answer,
                    known_options=live_options,
                    phone_dial=self._is_phone_dial_field_runtime(field),
                ):
                    return
                # V66 country fallback for opaque custom/native surrogates:
                # if Turkey/Türkiye is genuinely absent, try a semantic Other
                # option instead of repeating the impossible country literal.
                intent = classify_intent(field.label, field.context_text, kind=field.kind, options=live_options)
                if intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY"}:
                    if self._select_virtualized_dropdown(
                        target, answer="Other", known_options=live_options, phone_dial=False
                    ):
                        print(f"      [FORM-AGENT] country not listed -> selected Other for {field.label[:90]}")
                        return
                raise RuntimeError(
                    f"Select eşleşmedi: {answer}; seçenekler={live_options[:12]}"
                    + (f" ... (+{len(live_options)-12})" if len(live_options) > 12 else "")
                )
            # V101 HIDDEN NATIVE SELECT.
            #
            # Siemens (and other SuccessFactors-style forms) keep the real
            # <select class="... hidden-accessible" aria-hidden="true"> off
            # screen behind a visible autocomplete surrogate. Playwright's
            # actionability check can never pass on it, so every attempt burned
            # its full retry ladder -- the captured failure shows
            # "2 x waiting for element to be visible and enabled ... retrying
            # ... waiting 500ms" repeatedly before giving up on Nationality.
            #
            # When the control is not visible, skip straight to the native
            # value assignment below: it is what the widget actually listens
            # for, and it costs milliseconds instead of seconds.
            try:
                target_visible = bool(target.is_visible(timeout=200))
            except Exception:
                target_visible = False

            # The painted list goes FIRST: pressed like a person would, the
            # site writes its own hidden select; pre-setting the select made
            # OTYS treat the click as a toggle and the list stayed blank.
            if not target_visible and self._sync_painted_select(field, choice):
                return
            try:
                if not target_visible:
                    raise RuntimeError("hidden native select; using direct assignment")
                target.select_option(label=choice, timeout=1500)
            except Exception:
                try:
                    if not target_visible:
                        raise RuntimeError("hidden native select; using direct assignment")
                    target.select_option(value=choice, timeout=1500)
                except Exception:
                    # Styled ATS widgets often keep the real <select> hidden and
                    # render a visible surrogate. Playwright actionability can
                    # reject the hidden element even though setting its native
                    # value + dispatching input/change is exactly what the widget
                    # listens for. Keep this deterministic and option-bounded.
                    applied = self._scope.evaluate(
                        r"""
                        ({key, wanted}) => {
                          const node = document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`);
                          if (!node || node.tagName !== 'SELECT') return false;
                          const norm = value => String(value || '').normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
                          const option = [...node.options].find(opt => norm(opt.text) === norm(wanted));
                          if (!option) return false;
                          node.value = option.value;
                          option.selected = true;
                          node.dispatchEvent(new Event('input', {bubbles:true}));
                          node.dispatchEvent(new Event('change', {bubbles:true}));
                          // jQuery UI selectmenu paints its own button and
                          // only re-reads the select on refresh (rexx: the
                          // select said Turkey, the button still said "---").
                          const jq = window.jQuery;
                          try {
                            if (jq && jq(node).data('ui-selectmenu')) jq(node).selectmenu('refresh');
                          } catch (e) { /* not a selectmenu */ }
                          return true;
                        }
                        """,
                        {"key": field.key, "wanted": choice},
                    )
                    if not applied:
                        raise
            return
        if field.kind == "radio":
            self._fill_radio(field, answer)
            return
        if field.kind == "checkbox_group":
            self._fill_checkbox_group(field, answer)
            return
        if field.kind == "combobox":
            self._fill_combobox(target, field, answer)
            return
        raise RuntimeError(f"Desteklenmeyen alan türü: {field.kind}")

    def _fill_range(self, target: Locator, field: DetectedField, answer: str) -> bool:
        """A slider is answered by its number, set the way a drag sets it.

        Teamtailor's "On a scale of 0 to 5" is an invisible <input type=range>
        under a painted widget; nothing extracted it, it stayed on 0 and the
        form's own "You must select a value" was waiting behind Submit.
        """
        choice = find_option(answer, list(field.options or [])) or str(answer).strip()
        match = re.search(r"-?\d+(?:[.,]\d+)?", str(choice))
        if not match:
            return False
        try:
            return bool(target.evaluate(
                r"""(el, wanted) => {
                  if (!(el.tagName === 'INPUT' && el.type === 'range')) return false;
                  const n = Number(wanted);
                  el.setAttribute('data-eaa-range-set', '1');
                  // The painted slider's own API first: rangeslider-js repaints
                  // the handle on a bare 'input' but only its onSlide callback
                  // tells the page (Teamtailor showed 0 over a value of 3).
                  if (el.rangeSlider && typeof el.rangeSlider.update === 'function') {
                    el.rangeSlider.update({value: n}, true);
                  } else if (el.noUiSlider && typeof el.noUiSlider.set === 'function') {
                    el.noUiSlider.set(n);
                  } else {
                    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                    setter.call(el, wanted);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                  }
                  return String(el.value) === String(n);
                }""",
                match.group(0).replace(",", "."),
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_range")
            return False

    _CALENDAR_DAY_JS = r"""
        (control, day) => {
          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
          const cls=n=>String(n?.className?.baseVal ?? n?.className ?? '');
          const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);
            return r.width>4&&r.height>4&&s.display!=='none'&&s.visibility!=='hidden';};
          const numberOf=el=>clean(el.innerText||el.textContent);
          const dayCells=root=>[...root.querySelectorAll('button,td,[role="gridcell"],[role="button"],div,span,abbr')]
            .filter(el=>visible(el) && /^\d{1,2}$/.test(numberOf(el)));
          // The calendar is the nearest box around the month control that
          // holds a whole month of day numbers.
          let root=control.parentElement, cells=[];
          for(let i=0;i<10&&root;i++,root=root.parentElement){
            cells=dayCells(root);
            if(new Set(cells.map(numberOf)).size>=28) break;
            cells=[];
          }
          if(!cells.length) return {status:'no_grid'};
          // One node per day: the clickable one, not the span inside it.
          const clickable=el=>el.closest('button,td,[role="gridcell"],[role="button"]')||el;
          const days=[...new Set(cells.map(clickable))].filter(el=>root.contains(el)&&/^\d{1,2}$/.test(numberOf(el)));
          const up=(el,test)=>{for(let n=el,i=0;n&&n!==root&&i<3;n=n.parentElement,i++){if(test(n)) return true;} return false;};
          const chosen=el=>up(el,n=>n.getAttribute?.('aria-selected')==='true'||n.getAttribute?.('aria-pressed')==='true'
            ||/(^|[\s_-])(is-)?selected([\s_-]|$)|--selected|day_selected|Mui-selected/i.test(cls(n)));
          if(days.some(chosen)) return {status:'already'};
          if(day<1) return {status:'none_chosen'};
          const outside=el=>up(el,n=>n.disabled||n.getAttribute?.('aria-disabled')==='true'
            ||/outside|other-?month|adjacent|disabled|muted/i.test(cls(n)));
          let pick=days.find(el=>up(el,n=>n.getAttribute?.('aria-current')==='date'||/today/i.test(cls(n))));
          if(!pick){
            const same=days.filter(el=>numberOf(el)===String(day)&&!outside(el));
            // A grid starts with the previous month's last days and ends with
            // the next month's first ones.
            pick=same.length===1?same[0]:(same.length>1?(day>15?same[same.length-1]:same[0]):null);
          }
          if(!pick) return {status:'no_today'};
          document.querySelectorAll('[data-eaa-day-target]').forEach(e=>e.removeAttribute('data-eaa-day-target'));
          pick.setAttribute('data-eaa-day-target','1');
          try{pick.scrollIntoView({block:'nearest'});}catch(_){}
          return {status:'marked', text:numberOf(pick)};
        }
    """

    _ISO_DATE_GRID_JS = r"""
        (iso) => {
          const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);
            return r.width>4&&r.height>4&&s.display!=='none'&&s.visibility!=='hidden';};
          const cells=[...document.querySelectorAll('[data-value]')]
            .filter(el=>/^\d{4}-\d{2}-\d{2}$/.test(el.getAttribute('data-value')||'') && visible(el));
          if(cells.length<20) return {status:'no_grid'};
          const trigger=el=>el.matches('[data-part*="trigger"],button,[role="button"]')
            ? el : (el.querySelector('[data-part*="trigger"],button,[role="button"]')||el);
          const selected=el=>{for(let n=el,i=0;n&&i<3;n=n.parentElement,i++){
            if(n.hasAttribute?.('data-selected')||n.getAttribute?.('aria-selected')==='true'
               ||n.getAttribute?.('aria-pressed')==='true') return true;} return false;};
          const today=cells.filter(el=>el.getAttribute('data-value')===iso
            && !el.hasAttribute('data-outside-range') && !el.hasAttribute('data-disabled'));
          if(today.length){
            const node=trigger(today[today.length-1]);
            if(today.some(selected)) return {status:'already'};
            document.querySelectorAll('[data-eaa-day-target]').forEach(e=>e.removeAttribute('data-eaa-day-target'));
            node.setAttribute('data-eaa-day-target','1');
            return {status:'marked'};
          }
          // The view shows another month (a saved draft): step towards today.
          const shown=cells.map(el=>el.getAttribute('data-value')).sort();
          const middle=shown[Math.floor(shown.length/2)].slice(0,7);
          const forward=middle < iso.slice(0,7);
          const arrows=[...document.querySelectorAll(
            forward ? '[data-part="next-trigger"],[aria-label*="next" i],[aria-label*="nächst" i]'
                    : '[data-part="prev-trigger"],[aria-label*="prev" i],[aria-label*="vorherig" i]'
          )].filter(visible);
          if(!arrows.length) return {status:'no_today'};
          document.querySelectorAll('[data-eaa-month-step]').forEach(e=>e.removeAttribute('data-eaa-month-step'));
          arrows[0].setAttribute('data-eaa-month-step','1');
          return {status:'step'};
        }
    """

    def _click_today_in_date_grid(self) -> str:
        """Click today's cell in a calendar whose days carry ISO dates.

        join.com's start-date question is a Zag date picker: every day is
        ``data-part="table-cell-trigger" data-value="2026-09-14"``. The month
        and year boxes above it were answered as questions (one of them by a
        model), a draft left the view on August, and the application went out
        with 31 August. The date IS the cell; the boxes are furniture.

        Returns "clicked", "already", or "" when there is no such calendar.
        """
        from datetime import date as _date

        iso = _date.today().isoformat()
        clicks = 0
        for _ in range(26):
            try:
                verdict = dict(self._scope.evaluate(self._ISO_DATE_GRID_JS, iso) or {})
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_click_today_in_date_grid")
                return ""
            status = str(verdict.get("status") or "")
            if status == "already":
                if clicks:
                    print(f"      [CALENDAR] bugünün tarihi tıklandı: {iso}")
                    obs.event("field.calendar_day_clicked", day=iso, kind="iso_grid")
                    self._calendar_day_receipt = (str(self.page.url or ""), iso)
                    return "clicked"
                return "already"
            if status == "step":
                try:
                    self._scope.locator('[data-eaa-month-step="1"]').first.click(timeout=1500)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_click_today_in_date_grid.step")
                    return ""
                self.page.wait_for_timeout(120)
                continue
            if status != "marked":
                return ""
            # A picker whose saved answer is still being restored takes a
            # click on that day as "un-choose it": the date left as "Keine
            # Antwort" on join's review. So a click is only done when the
            # cell reads chosen afterwards, and a second click puts it back.
            if clicks >= 2:
                return ""
            clicks += 1
            day = self._scope.locator('[data-eaa-day-target="1"]').first
            point = self._visible_point_of(day)
            try:
                if point is not None:
                    self.page.mouse.click(point[0], point[1])
                else:
                    day.click(timeout=2_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_click_today_in_date_grid.click")
                return ""
            self.page.wait_for_timeout(250)
        return ""

    def _answer_calendar_part(self, target: Locator, field: DetectedField, answer: str) -> bool:
        """A start-date question drawn as a calendar is answered by its day.

        join.com asks "Wann wäre Ihr frühestmögliches Startdatum?" with a month
        box, a year box and a grid of days, and Weiter stays disabled until a
        DAY is clicked. The engine wrote "September" into a month box that
        already said September -- 12 s of dropdown strategies -- and never
        touched the grid, so the step could not move. The month/year box is
        only set when it does not already show the answer; the day is today.
        """
        # A calendar that names its days by date needs neither box.
        if self._click_today_in_date_grid():
            return True
        try:
            shown = normalize_text(str(target.evaluate(
                "el => String(el.tagName === 'SELECT' ? (el.options[el.selectedIndex]?.text || '') "
                ": (el.value || el.innerText || el.textContent || ''))"
            ) or ""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_calendar_part.shown")
            shown = ""
        wanted = normalize_text(str(answer or ""))
        wrote = False
        if wanted and wanted not in shown:
            wrote = True
            if field.kind == "combobox":
                self._fill_combobox(target, field, answer)
            else:
                row = find_option(answer, list(field.options or [])) or answer
                # A HIDDEN <select> IS WRITTEN BY VALUE. OTYS paints Date of
                # birth as div.select over a hidden select; select_option waited
                # 8 s for visibility on Month and Year and gave up.
                try:
                    hidden = not target.is_visible(timeout=200)
                except Exception:  # noqa: BLE001
                    hidden = False
                if hidden:
                    target.evaluate(r'''(el, labels) => {
              const want = labels.map(v => String(v).replace(/\s+/g, ' ').trim().toLowerCase());
              for (const o of el.options) o.selected = want.includes(String(o.text).replace(/\s+/g, ' ').trim().toLowerCase());
              el.dispatchEvent(new Event('input', {bubbles: true}));
              el.dispatchEvent(new Event('change', {bubbles: true}));
              return [...el.selectedOptions].map(o => o.text);
            }''', [row])
                else:
                    target.select_option(label=row)
            self.page.wait_for_timeout(150)
            # Changing the month redraws the calendar: jQuery UI replaces the
            # very select it was changed through.
            if not target.count():
                relocated = self._relocate_field(field)
                if relocated is None:
                    return False
                target = self._scope.locator(f'[data-eaa-field="{relocated.key}"]').first
                if not target.count():
                    return False
        from datetime import date as _date
        try:
            verdict = dict(target.evaluate(self._CALENDAR_DAY_JS, _date.today().day) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_calendar_part.grid")
            return False
        status = str(verdict.get("status") or "")
        if status == "already":
            return True
        if status != "marked":
            # NO GRID: a plain month/year box (Greenhouse education dates).
            # The write above already answered it; returning False sent the
            # same answer through the whole combobox path a second time.
            return wrote
        # Month and year are two controls of ONE calendar. A grid that does not
        # mark its chosen day would be clicked again for the year box, and a
        # toggling picker un-chooses it.
        clicked_here = (str(self.page.url or ""), _date.today().isoformat())
        if getattr(self, "_calendar_day_receipt", None) == clicked_here:
            return True
        day = self._scope.locator('[data-eaa-day-target="1"]').first
        point = self._visible_point_of(day)
        try:
            if point is not None:
                self.page.mouse.click(point[0], point[1])
            else:
                day.click(timeout=2_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_calendar_part.click")
            return False
        self._calendar_day_receipt = clicked_here
        self.page.wait_for_timeout(250)
        print(f"      [CALENDAR] {str(field.label)[:50]}: bugünün günü seçildi ({verdict.get('text')})")
        obs.event("field.calendar_day_clicked", label=str(field.label or "")[:120], day=str(verdict.get("text") or ""))
        return True

    def _retry_refused_date_format(self, target: Locator, field: DetectedField, answer: str, value: str) -> bool:
        """A date box that refused the written date gets the SAME date in the
        other common shapes, first one it keeps wins.

        bpost (Cornerstone): a Belgian advert, so 15/01/2000 was written; the
        box only reads MM/DD/YYYY or ISO, emptied itself, said "Please enter a
        valid date" and the job stopped (2026-11-17). Only a date known
        unambiguously (ISO answer, or a day above 12) is re-shaped.
        """
        try:
            target.page.wait_for_timeout(350)
            state = target.evaluate(
                "el => { let w = el; for (let k = 0; k < 4 && w.parentElement; k++) w = w.parentElement;"
                " return {v: el.value || '', bad: el.getAttribute('aria-invalid') === 'true',"
                " native: ['date', 'month'].includes(el.type), said: (w.innerText || '').slice(0, 400)}; }") or {}
        except Exception:  # noqa: BLE001
            return False
        # THE BROWSER'S OWN DATE BOX HAS ONE FORMAT. It held 1 April correctly;
        # typing "01/04/2025" into its segments made it 4 January, and the
        # right date was never seen again (Happydance form, 2026-12-26).
        if state.get("native"):
            return False
        refused = bool(state.get("bad")) or not str(state.get("v") or "").strip() \
            or bool(re.search(r"(?i)valid date|g[üu]ltiges datum|date valide|fecha v[aá]lida|data valida|geldige datum", str(state.get("said") or "")))
        if not refused:
            return False
        iso = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(answer or "")) or re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(value or ""))
        if iso:
            y, m, d = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
        else:
            parts = re.match(r"\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4})\s*$", str(value or ""))
            if not parts:
                return False
            a, b, y = int(parts.group(1)), int(parts.group(2)), int(parts.group(3))
            if a > 12 and b <= 12:
                d, m = a, b
            elif b > 12 and a <= 12:
                m, d = a, b
            else:
                return False
        tried = {str(value or "").strip()}
        for shape in (f"{m:02d}/{d:02d}/{y}", f"{y}-{m:02d}-{d:02d}", f"{d:02d}.{m:02d}.{y}", f"{d:02d}/{m:02d}/{y}"):
            if shape in tried:
                continue
            tried.add(shape)
            try:
                target.click(timeout=2_000)
                target.fill("")
                target.press_sequentially(shape, delay=25)
                target.press("Tab")
                target.page.wait_for_timeout(500)
                now = target.evaluate(
                    "el => { let w = el; for (let k = 0; k < 4 && w.parentElement; k++) w = w.parentElement;"
                    " return {v: el.value || '', bad: el.getAttribute('aria-invalid') === 'true', said: (w.innerText || '').slice(0, 400)}; }") or {}
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_retry_refused_date_format")
                continue
            if str(now.get("v") or "").strip() and not now.get("bad") and not re.search(
                    r"(?i)valid date|g[üu]ltiges datum|date valide|fecha v[aá]lida|data valida|geldige datum", str(now.get("said") or "")):
                print(f"      [DATE-FORMAT] {str(field.label)[:40]}: kutu {value} kabul etmedi; {shape} yazıldı")
                obs.event("date.format_retry", label=str(field.label)[:80], refused=str(value)[:20], kept=shape)
                return True
        return False

    def _phone_called_invalid(self, target: Locator) -> bool:
        """Does the page itself, beside this very box, refuse the number?"""
        try:
            return bool(target.evaluate(r"""el => {
              const rx = /\b(?:in)?valid\b[^.]{0,30}\b(?:phone|mobile|telephone|number)|\b(?:phone|mobile|telephone|number)\b[^.]{0,30}\b(?:invalid|not valid)\b|g[üu]ltige (?:telefon|handy)|ge[çc]erli bir (?:telefon|cep)/i;
              const shown = n => { const r = n.getBoundingClientRect(), s = getComputedStyle(n);
                return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05; };
              let box = el.parentElement;
              for (let d = 0; box && d < 5; d += 1, box = box.parentElement) {
                const inputs = [...box.querySelectorAll('input,textarea')].filter(n =>
                  !['hidden', 'radio', 'checkbox', 'search'].includes(n.type) && shown(n));
                if (inputs.length > 1) return false;
                for (const n of box.querySelectorAll('*')) {
                  const t = [...n.childNodes].filter(c => c.nodeType === 3).map(c => c.nodeValue).join(' ').trim();
                  if (t && t.length < 160 && rx.test(t) && n.tagName !== 'LABEL' && shown(n)) return true;
                }
              }
              return false;
            }"""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_phone_called_invalid")
            return False

    def _phone_in_stated_shape(self, target: Locator, answer: str) -> str:
        """The number in the shape the page's own example shows, or "".

        PeopleAdmin says "Please follow the provided format Ex: 555-555-5555"
        under the box and refuses "+90..." only on its summary page (2026-12-25).
        """
        try:
            shape = str(target.evaluate(r"""el => {
              const rx = /(?:\bex\b|e\.\s?g|example|format)[^\d(]{0,20}(\(?\d{3}\)?[-. ]?\s?\d{3}[-. ]\d{4})(?!\d)/i;
              // Taleo writes the mask in the label: "Work Phone Number xxx-xxx-xxxx" (Optum, 2026-12-28).
              const mask = /(\(?[x9#]{3}\)?[-. ]\s?[x9#]{3}[-. ][x9#]{4})(?![\w#])/i;
              for (const l of (el.labels || [])) {
                const m = mask.exec(l.innerText || l.textContent || '');
                if (m) return m[1];
              }
              let box = el.parentElement;
              for (let d = 0; box && d < 3; d += 1, box = box.parentElement) {
                if ([...box.querySelectorAll('input,textarea,select')].filter(n => n.type !== 'hidden').length > 1) return '';
                const m = rx.exec(box.innerText || box.textContent || '');
                if (m) return m[1];
              }
              return '';
            }""") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_phone_in_stated_shape")
            return ""
        national = re.sub(r"\D", "", self._format_phone_for_widget(answer, split_prefix=True, leading_zero=False))
        if not shape or len(national) != 10:
            return ""
        digits = iter(national)
        return re.sub(r"[\dxX#]", lambda _m: next(digits), shape)

    def _reshape_sibling_phones(self, written_key: str, answer: str) -> None:
        """The same number in the page's other phone boxes, in their stated shape.

        "Primary Phone" and "Secondary Phone" are one operation; the second
        kept "+90..." and its section stayed refused (PeopleAdmin, 2026-12-25).
        """
        national = re.sub(r"\D", "", self._format_phone_for_widget(answer, split_prefix=True, leading_zero=False))
        for other in self.extract_fields():
            # Whatever the box is called: the CV parser had put the same number into
            # Taleo's "Work Phone", and Save refused the page over it.
            if other.key == written_key or other.kind not in {"tel", "text"}:
                continue
            held = re.sub(r"\D", "", str(other.value or ""))
            if not held or not held.endswith(national):
                continue
            try:
                box = self._scope.locator(f'[data-eaa-field="{other.key}"]').first
                stated = self._phone_in_stated_shape(box, answer)
                if stated and str(other.value).strip() != stated:
                    box.fill(stated, timeout=2_000)
                    box.press("Tab")
                    print("      [PHONE] ikinci telefon kutusu da aynı biçimde yazıldı")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_reshape_sibling_phones")

    def shorten_refused_text(self, said: str) -> bool:
        """The refused Submit names boxes with their limit: cut those answers now.

        SuccessFactors says "<label> has a max length of 100." only after Apply,
        and the message is gone once the page is read again (2026-12-27).
        """
        limits = [(normalize_text(re.sub(r"[\s.*:]+$", "", named)), int(number)) for named, number in re.findall(
            r"(.{3,400}?)\s*:?\s*has a max(?:imum)? length of\s*(\d{1,5})\.?", str(said or ""), re.I | re.S)]
        memory = getattr(self, "_length_limits", None)
        if not isinstance(memory, dict):
            memory = self._length_limits = {}
        done = False
        for field in self.extract_fields() if limits else []:
            own = normalize_text(re.sub(r"[\s.*:]+$", "", str(field.label or "")))
            limit = next((n for named, n in limits if own and named.endswith(own)), 0)
            if field.kind not in {"text", "textarea"} or not field.key or not limit:
                continue
            memory[normalize_text(str(field.label or ""))[:160]] = limit
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            try:
                written = str(target.input_value(timeout=1_500) or "")
                if len(written) <= limit:
                    continue
                target.fill(self._fit_to_max_length(field, written), timeout=3_000)
                target.press("Tab")
                done = True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "shorten_refused_text")
        return done

    def rewrite_refused_phone(self, attempt: int) -> bool:
        """The site refused Next over the phone FORMAT: same number, next notation.

        STERIS (Phenom) checks it only on Next ("Invalid phone number format.");
        the box itself never says a word (2026-12-25).
        """
        done = False
        for field in self.extract_fields():
            if field.kind not in {"tel", "text"} or not field.key or self._operation_key(field) != "phone:number":
                continue
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            try:
                written = str(target.input_value(timeout=1_500) or "").strip()
                national = re.sub(r"\D", "", self._format_phone_for_widget(written, split_prefix=True, leading_zero=False))
                if len(national) != 10:
                    continue
                a, b, c = national[:3], national[3:6], national[6:]
                shapes = [national, f"{a}-{b}-{c}", f"({a}) {b}-{c}", "0" + national]
                shapes = [v for v in shapes if v != written]
                if attempt >= len(shapes):
                    continue
                target.click(timeout=2_000)
                target.press("Control+A")
                target.press("Backspace")
                target.press_sequentially(shapes[attempt], delay=20)
                target.press("Tab")
                done = True
                print(f"      [PHONE] site biçimi reddetti; aynı numara {attempt + 2}. biçimde yazıldı")
                obs.event("phone.format_rewritten", label=str(field.label or "")[:80], attempt=attempt + 1)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "rewrite_refused_phone")
        return done

    def _fill_textual(self, target: Locator, field: DetectedField, answer: str) -> None:
        """Write the box; a phone number the page refuses is offered in its other formats.

        Mission Bank showed "Please enter a valid phone number" under both
        phone boxes while "+90..." read as accepted, and Continue did nothing
        (2026-12-25).
        """
        if field.kind in {"tel", "text"} and self._operation_key(field) == "phone:number":
            stated = self._phone_in_stated_shape(target, answer)
            if stated:
                target.click(timeout=2_000)
                target.fill(stated)
                target.press("Tab")
                print("      [PHONE] numara sayfanın örnek biçiminde yazıldı")
                self._reshape_sibling_phones(field.key, answer)
                return
        self._fill_textual_once(target, field, answer)
        if field.kind not in {"tel", "text"} or self._operation_key(field) != "phone:number":
            return
        target.page.wait_for_timeout(250)
        if not self._phone_called_invalid(target):
            return
        try:
            written = str(target.input_value(timeout=1_000) or "").strip()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_textual.phone_read")
            return
        local = self._format_phone_for_widget(answer, split_prefix=True, leading_zero=False)
        national = re.sub(r"\D", "", local)
        others = [*self._phone_candidates_for_target(target, answer), national]
        if len(national) == 10:
            others.append(f"{national[:3]}-{national[3:6]}-{national[6:]}")
        for value in dict.fromkeys(others):
            if not value or value == written:
                continue
            try:
                target.click(timeout=1_500)
                target.press("Control+A")
                target.press("Backspace")
                target.press_sequentially(value, delay=20)
                target.press("Tab")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_textual.phone_format")
                return
            target.page.wait_for_timeout(350)
            if not self._phone_called_invalid(target):
                print(f"      [PHONE] site numarayı reddetti; kabul ettiği biçim yazıldı: {len(value)} karakter")
                obs.event("phone.format_accepted", label=str(field.label or "")[:80])
                return
        # Refused in every format: the full international number is the true one.
        try:
            target.fill(written)
            target.press("Tab")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_fill_textual.phone_restore")

    def _fill_textual_once(self, target: Locator, field: DetectedField, answer: str) -> None:
        value = answer
        # AN ISO DATE GOES IN THE SHAPE THE BOX NAMES. ClearCompany's CC-305
        # signature box says it in a tooltip ("Signature date is required in
        # MM/DD/YYYY format"); "2026-11-24" was refused and a page agent then
        # typed a wrong day (Sentar, 2026-11-24).
        iso = re.fullmatch(r"\s*(\d{4})-(\d{2})-(\d{2})\s*", str(answer or ""))
        if iso and field.kind in {"text", ""}:
            try:
                named = str(target.evaluate(
                    "n => [n.getAttribute('tooltiptext'), n.getAttribute('title'), n.getAttribute('placeholder'),"
                    " n.getAttribute('data-format'), n.getAttribute('aria-label')].filter(Boolean).join(' ')"
                ) or "")
            except Exception:  # noqa: BLE001
                named = ""
            named = f"{named} {field.label or ''} {field.error or ''}".casefold()
            y, m, d = iso.groups()
            if re.search(r"mm\s*/\s*dd\s*/\s*yyyy", named):
                value = answer = f"{m}/{d}/{y}"
            elif re.search(r"dd\s*[/.]\s*mm\s*[/.]\s*yyyy", named):
                sep = "." if re.search(r"dd\s*\.\s*mm", named) else "/"
                value = answer = f"{d}{sep}{m}{sep}{y}"
        # A CKEDITOR TEXTAREA IS HIDDEN; THE EDITOR OWNS THE TEXT. ELMO's
        # "What motivated you" box: fill() on the display:none textarea did
        # nothing and the required question blocked Next. setData + the
        # editor's change event reach the framework model (Angular ng-model).
        if field.kind == "textarea":
            try:
                written = target.evaluate(
                    """(node, text) => {
                      const ed = node.id && window.CKEDITOR && window.CKEDITOR.instances[node.id];
                      // QUILL: the hidden textarea mirrors .ql-editor (Sapindex/Viterbit).
                      const qlEditor = !ed && node.parentElement && node.parentElement.querySelector('.ql-editor[contenteditable="true"]');
                      if (qlEditor) {
                        const host = qlEditor.closest('.ql-container');
                        const quill = host && (host.__quill || (window.Quill && window.Quill.find && window.Quill.find(host)));
                        if (quill && quill.setText) { quill.setText(String(text)); }
                        else { qlEditor.innerHTML = String(text).split(/\\n{2,}/).map(p => '<p>' + p.replace(/&/g,'&amp;').replace(/</g,'&lt;') + '</p>').join(''); }
                        qlEditor.dispatchEvent(new InputEvent('input', {bubbles: true}));
                        node.value = qlEditor.innerHTML;
                        node.dispatchEvent(new Event('input', {bubbles: true}));
                        node.dispatchEvent(new Event('change', {bubbles: true}));
                        return true;
                      }
                      if (!ed) return false;
                      const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
                      ed.setData(String(text).split(/\\n{2,}/).map(p => '<p>' + esc(p).replace(/\\n/g,'<br>') + '</p>').join(''));
                      ed.updateElement();
                      ed.fire('change');
                      node.dispatchEvent(new Event('input', {bubbles: true}));
                      node.dispatchEvent(new Event('change', {bubbles: true}));
                      return true;
                    }""",
                    str(answer),
                )
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "writing.ckeditor")
                written = False
            if written:
                target.page.wait_for_timeout(150)
                return
        # Taleo draws its phone boxes as type=text: the number is still a
        # phone number, and the page's mask (999-999-9999) still applies.
        # REACT-PHONE-NUMBER-INPUT: COUNTRY FIRST, THEN DIGITS, NEVER CLEARED.
        # Emptying the box resets its country to the default (US) and every
        # typed form became "+1 905301234566" (dLocal / nodi.global). Its own
        # <select> takes TR, the box then shows "+90", and the subscriber
        # digits are appended after it (2026-11-17). The older build (ADP)
        # draws the country as react-responsive-ui's native overlay
        # <select name="phoneCountry" class="rrui__select__native">; unseen,
        # Home Phone kept Canada and "+1 530 123 4567" (2026-12-21).
        if field.kind in {"tel", "text"}:
            try:
                rpni = bool(target.evaluate("n => n.classList.contains('PhoneInputInput')"))
            except Exception:  # noqa: BLE001
                rpni = False
            if rpni:
                digits = self._format_phone_for_widget(answer, split_prefix=True)
                country = target.locator(
                    "xpath=ancestor::*[contains(@class,'PhoneInput')][1]//select[contains(@class,'PhoneInputCountrySelect') or @name='phoneCountry' or contains(@class,'rrui__select__native')]"
                ).first
                if country.count():
                    country.select_option(applicant.phone_country().iso2, timeout=3_000)
                    target.page.wait_for_timeout(300)
                shown = re.sub(r"\D", "", target.input_value(timeout=1_000) or "")
                if shown.endswith(digits):
                    return
                target.click(timeout=3_000)
                if shown not in {"", applicant.dial()}:
                    # Leave only the "+90" the widget owns.
                    target.press("End")
                    for _ in range(len(target.input_value(timeout=1_000) or "")):
                        target.press("Backspace")
                    country.select_option(applicant.phone_country().iso2, timeout=3_000) if country.count() else None
                    target.page.wait_for_timeout(300)
                    target.click(timeout=3_000)
                target.press("End")
                target.press_sequentially(digits, delay=30)
                target.page.wait_for_timeout(300)
                return
        if field.kind == "tel" or (
            field.kind in {"text", "number"} and self._operation_key(field) == "phone:number"
        ):
            candidates = self._phone_candidates_for_target(target, answer)
            op_key = self._operation_key(field)
            candidate_index = min(
                self._phone_fill_attempts.get(op_key, 0),
                max(0, len(candidates) - 1),
            )
            value = candidates[candidate_index] if candidates else str(answer)
            # A NORTH-AMERICAN MASK HOLDS TEN DIGITS. fxinnovation (Ateko):
            # "+905301234566" was shown as "(905) 012-3456" and every "+90"
            # retry was cut the same way; the national number fits the mask.
            if candidate_index:
                try:
                    shown_now = str(target.input_value(timeout=1_000) or "")
                except Exception:  # noqa: BLE001
                    shown_now = ""
                if re.fullmatch(r"\(\d{3}\) \d{3}-\d{4}", shown_now.strip()):
                    national = re.sub(r"\D", "", str(answer))
                    if applicant.is_international(national):
                        national = national[len(applicant.dial()):]
                    national = national.lstrip("0")
                    if len(national) == 10:
                        value = national
            if candidate_index:
                print(
                    f"      ↻ {field.label}: deterministic phone format "
                    f"retry #{candidate_index + 1}"
                )
        if field.kind == "number" and self._operation_key(field) == "phone:number":
            pass  # digits chosen by _phone_candidates_for_target (Piper)
        elif field.kind == "number":
            candidate = answer.strip().replace(",", ".")
            try:
                float(candidate)
            except ValueError as exc:
                # Do not silently type arbitrary text into a genuinely numeric
                # control. Classification has already protected email/tel/url/
                # date/postal fields; if a number still receives non-numeric
                # data, surface a contained field-level error so recovery can
                # retry or route the job to a manual checkpoint.
                raise ValueError(
                    f"Numeric field received a non-numeric answer: {field.label!r}"
                ) from exc
            value = candidate
        # "IMMEDIATELY" INTO A DATE BOX IS TODAY. Hydro's UI5 "Availability to
        # start new position MMM d, yyyy" got the word, the widget refused it,
        # and the page agent "fixed" it with a past date (Jan 1, 2025).
        if re.fullmatch(r"(?i)\s*(?:immediately|asap|as soon as possible|now|right away|sofort|ab sofort|hemen|direct|immédiatement)\.?\s*", str(answer or "")) and (
            field.kind == "date" or (field.kind == "text" and date_mask(
                f"{target.get_attribute('placeholder') or ''} {field.label}".casefold()))
        ):
            import datetime as _dt
            answer = _dt.date.today().isoformat()
            value = answer
        if field.kind == "date":
            input_type = (target.get_attribute("type") or "").casefold()
            placeholder = str(target.get_attribute("placeholder") or "")
            value = self._normalize_date(
                answer,
                input_type,
                placeholder=placeholder,
                label=field.label,
            )
        elif field.kind == "text" and re.fullmatch(r"\s*\d{4}-\d{1,2}-\d{1,2}\s*", str(answer or "")):
            # AN ISO DATE INTO A BOX THAT WRITES ITS OWN MASK. UI5's
            # datetime input on SuccessFactors is plain text labelled
            # "Desired Start Date d MMM yyyy"; "2026-10-11" was parsed as
            # "2026" and refused. Only a box whose mask is readable is touched.
            placeholder = str(target.get_attribute("placeholder") or "")
            if date_mask(f"{placeholder} {field.label}".casefold()):
                value = self._normalize_date(
                    str(answer), "text", placeholder=placeholder, label=field.label,
                )
        # A DATE PICKER DOES NOT WATCH `fill()`.
        #
        # fill() sets the value and fires input/change; a picker widget keeps
        # its own parsed date and rewrites the box from it on blur. Measured on
        # InRecruiting's bootstrap-datepicker: fill("15-01-2000") -- the exact
        # string the widget itself produces -- left the field EMPTY after blur,
        # in both separators, so the run reported "alan dolu/seçili görünmedi"
        # and dropped a birthday it had. The same characters as real key events
        # commit and survive, and the widget normalises the separator itself.
        widget_typed = False
        # A PICKER WITH AN API IS WRITTEN THROUGH IT. ALPLA's flatpickr boxes
        # are readonly: keys do nothing, the calendar opened over the form and
        # the run sat on "Startdatum" until it was stopped. setDate() is the
        # widget's own commit path -- same parse, same format, same events.
        if field.kind == "date" and self._set_date_via_widget_api(target, answer):
            return
        if field.kind in {"date", "text"} and self._pick_react_datepicker_day(target, answer):
            return
        if field.kind in {"date", "text"} and self._pick_litepicker_day(target, answer):
            return
        if field.kind in {"date", "text"} and self._pick_labelled_calendar(target, answer):
            return
        if field.kind == "date" and str(
            getattr(field, "input_type", "") or ""
        ).casefold() not in {"date", "month"}:
            try:
                target.click()
                target.press("Control+A")
                target.press("Delete")
                target.type(value, delay=25)
                widget_typed = True
                try:
                    target.press("Tab")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_textual_date_keys.tab")
                self._retry_refused_date_format(target, field, str(answer), str(value))
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_fill_textual_date_keys")
        if not widget_typed:
            try:
                if target.get_attribute("aria-invalid") == "true":
                    # Replaying the same DOM value is a no-op for some controlled
                    # inputs. Make the repair an actual edit before filling it.
                    target.fill("")
                if field.kind == "tel":
                    # A PHONE WIDGET KEEPS ITS OWN STATE. Vodafone (Eightfold)
                    # took fill()'s value into the box, then the next field's
                    # re-render drew the component's empty number over it;
                    # real keys reach the component (measured: typed survives).
                    target.fill("")
                    # react-international-phone (Lindner) puts its "+49 "
                    # back on fill(""); typed after it, "+90..." lost its plus
                    # and became "+49 905 301234567". Real keys clear it.
                    if str(target.input_value() or "").strip():
                        target.press("Control+A")
                        target.press("Backspace")
                    target.press_sequentially(value, delay=20)
                    # A BOX THAT READS EVERY NUMBER AS INTERNATIONAL
                    # (react-international-phone, Lindner) turned the
                    # national 5301234566 into "+53 01234567" (Cuba): when
                    # the box shows a "+CC" we did not type, the number goes
                    # in again with its own +90.
                    shown = str(target.input_value() or "").strip()
                    if (
                        shown.startswith("+") and not str(value).strip().startswith("+")
                        and not applicant.starts_with_dial(shown)
                    ):
                        international = self._format_phone_for_widget(answer, split_prefix=False)
                        target.press("Control+A")
                        target.press("Backspace")
                        target.press_sequentially(international, delay=20)
                        print(f"      [PHONE] kutu numarayi {shown[:6]}... okudu; {international} yazildi")
                    # A NORTH-AMERICAN MASK CUTS "+90..." TO TEN DIGITS. Ateko
                    # (fxinnovation) sent "(905) 012-3456" (2026-12-21); with
                    # no country control the national number is what fits.
                    shown = str(target.input_value() or "").strip()
                    national = re.sub(r"\D", "", str(answer))
                    if applicant.is_international(national):
                        national = national[len(applicant.dial()):]
                    national = national.lstrip("0")
                    if (
                        re.fullmatch(r"\(\d{3}\) \d{3}-\d{4}", shown)
                        and len(national) == 10 and re.sub(r"\D", "", shown) != national
                        and not self._phone_has_separate_prefix_selector(target)
                    ):
                        target.press("Control+A")
                        target.press("Backspace")
                        target.press_sequentially(national, delay=20)
                        print(f"      [PHONE] maske {shown} gosterdi; ulusal {national} yazildi")
                else:
                    target.fill(value)
                # fill() fires input/change but no key event; a widget that
                # reads its value on keyup (Recruiterflow's intl-tel-input:
                # "Phone number is required" over a full box) never saw it.
                # End is a real key that moves only the caret, and the Tab
                # below lands its keyup on the NEXT control.
                try:
                    target.press("End")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_fill_textual_keyup")
                # A VALIDATOR THAT WATCHES change/blur NEVER SAW THE DATE.
                # Hirebridge (FormValidation): "11/17/2026" sat in the box,
                # marked Required, and Submit stayed disabled (2026-11-17).
                if field.kind == "date":
                    try:
                        target.evaluate("el => { el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));"
                                        " el.dispatchEvent(new Event('blur', {bubbles: true})); }")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_fill_textual_date_commit")
                    self._retry_refused_date_format(target, field, str(answer), str(value))
            except Exception:
                clear_of_cover(target)
                target.click(force=True)
                target.press("Control+A")
                target.type(value)
        committed = False
        suggestion_pending = False
        if field.kind == "text":
            try:
                committed = self._commit_text_autocomplete(target, field, value)
                if committed:
                    print(f"      [AUTOCOMPLETE] committed suggestion: {field.label[:90]} -> {value}")
                else:
                    # V100: a still-open suggestion list means this control wants
                    # a CHOICE, not typed text. Pressing Tab here is what used to
                    # leave an unselected city behind, so report it instead and
                    # let verification/repair handle the field.
                    # Only a control that genuinely needs a popup choice may
                    # block the Tab, and only ITS OWN popup counts: the
                    # document-wide read saw a menu for plain First/Last Name
                    # fields too on option-rich pages (Siemens).
                    try:
                        suggestion_pending = bool(
                            self._text_autocomplete_expected(target, field)
                            and self._visible_dropdown_option_texts(target)
                        )
                    except Exception:
                        suggestion_pending = False
                    if suggestion_pending:
                        print(
                            f"      [AUTOCOMPLETE] {field.label[:70]}: öneri listesi açık ama "
                            "seçilemedi; alan onaylanmadı"
                        )
            except Exception:
                committed = False
        try:
            if not committed and not suggestion_pending:
                target.press("Tab")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_fill_textual")
        # Blur may replace the input. Waiting on its old locator turns an
        # accepted write into a detached-node failure and triggers another write.
        # Two frames let React commit the blur; the fixed 80 ms sleep before
        # them was on top of this, and the verifier polls anyway
        # (_wait_for_field_commit).
        self._scope.evaluate("() => new Promise(resolve => { requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))); setTimeout(() => resolve(true), 120); })")
        if widget_typed and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            self._retype_date_in_local_order(target, value)

    _UI5_SELECT_JS = r"""
    (el, pick) => {
      const core = window.sap && sap.ui && sap.ui.getCore && sap.ui.getCore();
      if (!core) return null;
      let control = null;
      for (let n = el, i = 0; n && i < 6 && !control; i++, n = n.parentElement) {
        const id = n.getAttribute && (n.getAttribute('data-sap-ui') || n.id);
        const c = id ? core.byId(id) : null;
        if (c && typeof c.getItems === 'function' && typeof c.setSelectedItem === 'function') control = c;
      }
      if (!control) return null;
      const items = control.getItems();
      const texts = items.map(i => String(i.getText() || '').trim());
      if (pick === null) return {texts};
      const index = texts.indexOf(pick);
      if (index < 0) return {texts, ok: false};
      control.setSelectedItem(items[index]);
      control.fireChange({selectedItem: items[index]});
      return {texts, ok: control.getSelectedItem() === items[index]};
    }
    """

    def _write_ui5_select(self, target: Locator, answer: str) -> bool:
        try:
            probe = target.evaluate(self._UI5_SELECT_JS, None)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_write_ui5_select.probe")
            return False
        if not probe:
            return False
        texts = [t for t in list(probe.get("texts") or []) if str(t).strip()]
        choice = find_option(str(answer or ""), texts)
        if choice is None:
            # "Lebenslauf *": the row carries its own required star.
            stripped = {re.sub(r"\s*\*\s*$", "", t): t for t in texts}
            hit = find_option(str(answer or ""), list(stripped))
            choice = stripped.get(hit) if hit else None
        if choice is None:
            return False
        try:
            result = target.evaluate(self._UI5_SELECT_JS, choice)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_write_ui5_select.write")
            return False
        if result and result.get("ok"):
            print(f"      [UI5-SELECT] {choice}")
            return True
        return False

    _BACKING_SELECT_JS = r"""
    (el, pick) => {
      const hidden=s=>{const cs=getComputedStyle(s),r=s.getBoundingClientRect();return cs.display==='none'||cs.visibility==='hidden'||r.width<3||r.height<3||/select2-hidden-accessible|bs-select-hidden/.test(s.className||'');};
      const known=el.closest?.('.select2-container,.chosen-container,.dselect-wrapper,.bootstrap-select,.nice-select,.ts-wrapper,.selectize-control,.choices');
      const host=known||el.parentElement;
      if(!host) return null;
      let select=null;
      const inner=host.querySelector?.('select');
      if(inner&&inner!==el&&hidden(inner)) select=inner;
      for(let p=host.previousElementSibling,i=0;!select&&p&&i<3;i++,p=p.previousElementSibling){
        if(p.tagName==='SELECT'&&(known||hidden(p))) select=p;
      }
      if(!select){
        const marked=[...(host.parentElement?.querySelectorAll('select[data-eaa-aux-select="surrogate-backed"]')||[])];
        if(marked.length===1) select=marked[0];
      }
      if(!select) return null;
      const texts=[...select.options].map(o=>String(o.text||'').trim());
      if(pick===null) return {texts};
      const index=texts.indexOf(pick);
      if(index<0) return {texts, ok:false};
      if(select.selectedIndex!==index){
        select.selectedIndex=index;
        select.dispatchEvent(new Event('input',{bubbles:true}));
        select.dispatchEvent(new Event('change',{bubbles:true}));
        try{ if(window.jQuery) window.jQuery(select).trigger('change'); }catch(_){}
      }
      // jQuery UI selectmenu repaints its button only on refresh (rexx:
      // the select said Turkey, the button the applicant sees said "---").
      try{ const jq=window.jQuery; if(jq&&jq(select).data('ui-selectmenu')) jq(select).selectmenu('refresh'); }catch(_){}
      return {texts, ok:select.selectedIndex===index, value:select.value};
    }
    """

    def _write_backing_select(self, target: Locator, answer: str) -> bool:
        """Choose the row in the hidden native <select> a painted box mirrors."""
        try:
            probe = target.evaluate(self._BACKING_SELECT_JS, None)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_write_backing_select.probe")
            return False
        if not probe:
            return False
        texts = [t for t in list(probe.get("texts") or []) if str(t).strip()]
        choice = find_option(str(answer or ""), texts)
        if choice is None:
            return False
        try:
            result = target.evaluate(self._BACKING_SELECT_JS, choice)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_write_backing_select.write")
            return False
        if result and result.get("ok"):
            print(f"      [SELECT-MIRROR] gizli select'e yazıldı: {choice}")
            return True
        return False

    def _choose_document_category(self, target: Locator, field: DetectedField) -> str:
        """Set the "document type" list beside an upload input, before the file.

        hr-manager uploads the moment a file is chosen (onchange), filed under
        whatever the <select> in the same cell says -- "Select" by default.
        The category has to name the slot first: CV for the CV, Cover letter
        for the letter. A list whose rows are not document kinds is left alone.
        """
        try:
            slot = self._file_slot(field)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_choose_document_category.slot")
            return ""
        wanted = {
            "resume": ("cv", "resume", "curriculum vitae", "lebenslauf", "ozgecmis"),
            "cover": ("cover letter", "motivation letter", "anschreiben", "application letter",
                      "ansogning", "sollicitatiebrief"),
            "photo": ("picture", "photo", "foto", "bild"),
        }.get(slot)
        if not wanted:
            return ""
        try:
            chosen = target.evaluate(
                r"""
                (el, wanted) => {
                  const norm = v => String(v || '').toLowerCase().normalize('NFKD')
                    .replace(/[̀-ͯ]/g, '').replace(/\s+/g, ' ').trim();
                  let box = el.parentElement, select = null;
                  for (let d = 0; box && d < 3 && !select; d += 1, box = box.parentElement) {
                    const lists = [...box.querySelectorAll('select')];
                    if (lists.length === 1) select = lists[0];
                  }
                  if (!select) return '';
                  const rows = [...select.options].map(o => ({o, t: norm(o.text)}));
                  const docWords = /\b(cv|resume|cover|letter|document|picture|photo|diploma|certificate|other)\b/;
                  if (rows.filter(r => docWords.test(r.t)).length < 2) return '';
                  const hit = rows.find(r => wanted.some(w => r.t === w || r.t.startsWith(w + ' ') || r.t.includes(w)));
                  if (!hit) return '';
                  if (select.value !== hit.o.value) {
                    select.value = hit.o.value;
                    select.dispatchEvent(new Event('input', {bubbles: true}));
                    select.dispatchEvent(new Event('change', {bubbles: true}));
                  }
                  return hit.o.text;
                }
                """,
                list(wanted),
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_choose_document_category")
            return ""
        if chosen:
            print(f"      [UPLOAD] belge türü seçildi: {chosen}")
        return str(chosen or "")

    _DATE_WIDGET_API_JS = r"""
    (el, ymd) => {
      const [y, m, d] = ymd;
      const when = new Date(y, Math.max(0, m - 1), Math.max(1, d));
      const done = api => ({api, value: String(el.value || '')});
      const fp = el._flatpickr
        || el.parentElement?.querySelector?.('input.flatpickr-input')?._flatpickr;
      if (fp && typeof fp.setDate === 'function') {
        fp.setDate(when, true);
        try { fp.close(); } catch (e) {}
        return done('flatpickr');
      }
      if (el.datepicker && typeof el.datepicker.setDate === 'function') {
        el.datepicker.setDate(when);
        return done('vanillajs-datepicker');
      }
      // AIR DATEPICKER keeps its instance on the REAL input (`_datepicker`)
      // while a readonly twin shows "Apr 2026" (Bizneo): the twin is the
      // control the page labels, the instance sits beside it.
      const airReal = el.closest?.('.air-datepicker-component-wrapper,.air-datepicker-inputs-wrapper')
        ?.querySelector?.('[data-component-datepicker],.air-real-input');
      const air = el.airDatepicker || el._datepicker || airReal?._datepicker || airReal?.airDatepicker;
      if (air && typeof air.selectDate === 'function') {
        air.selectDate(when);
        try { air.hide(); } catch (e) {}
        const real = airReal || el;
        real.dispatchEvent(new Event('input', {bubbles: true}));
        real.dispatchEvent(new Event('change', {bubbles: true}));
        return {api: 'air-datepicker', value: String(real.value || el.value || '')};
      }
      // The jQuery that OWNS this picker: Frequentis loads jQuery 3.3.1 as
      // window.jQuery and the datepicker on a second copy (avajQuery), so the
      // global one had no $.datepicker and "15/01/2000" was typed into a
      // "dd/mm/y" picker that kept today's date.
      const jqs = [window.jQuery, ...Object.keys(window).map(k => { try { return window[k]; } catch (e) { return null; } })
        .filter(v => v && v.fn && v.fn.jquery)];
      const $ = jqs.find(J => J && J.datepicker && J.datepicker._getInst && J.datepicker._getInst(el))
        || jqs.find(J => J && J.fn && J(el).data && J(el).data('datepicker')) || window.jQuery;
      if ($ && $.fn) {
        const $el = $(el);
        if ($el.hasClass('hasDatepicker') && $.datepicker) {
          $el.datepicker('setDate', when); $el.trigger('change');
          return done('jquery-ui');
        }
        if ($el.data('datepicker') && typeof $el.datepicker === 'function') {
          $el.datepicker('update', when); $el.trigger('change');
          return done('bootstrap-datepicker');
        }
        const dtp = $el.data('DateTimePicker');
        if (dtp && typeof dtp.date === 'function') {
          dtp.date(when); $el.trigger('change');
          return done('bootstrap-datetimepicker');
        }
      }
      return null;
    }
    """

    def _set_date_via_widget_api(self, target: Locator, answer: str) -> bool:
        """Write a date through the picker's own API; False when it has none."""
        parsed = _parse_history_date(str(answer or ""))
        if not parsed:
            return False
        year, month, day = parsed
        if not month:
            return False
        try:
            result = target.evaluate(self._DATE_WIDGET_API_JS, [year, month, day or 1])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_set_date_via_widget_api")
            return False
        if not result or not str(result.get("value") or "").strip():
            return False
        # The calendar the API closed may still own the keyboard focus.
        try:
            self._safe_escape()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_set_date_via_widget_api.escape")
        print(f"      [DATE-API] {result.get('api')}: {result.get('value')}")
        return True

    # LITEPICKER keeps no instance on the input (Lindner: a React component
    # owns it) and ignores typed text -- "15.01.2000" typed, the box stayed
    # empty. Its own calendar is driven: year select, month arrows, the day
    # cell whose data-time is the date.
    _LITEPICKER_JS = r"""
    async (el, [y, m, d]) => {
      const sleep = t => new Promise(r => setTimeout(r, t));
      const open = () => [...document.querySelectorAll('.litepicker')]
        .find(x => x.style.display !== 'none' && x.getBoundingClientRect().height > 20);
      if (!open()) { el.click(); await sleep(350); }
      const lp = open();
      if (!lp) return null;
      const shown = () => {
        const it = lp.querySelector('.day-item:not(.is-previous-month):not(.is-next-month)');
        if (!it || !it.dataset.time) return null;
        const t = new Date(+it.dataset.time);
        return [t.getFullYear(), t.getMonth() + 1];
      };
      const ys = lp.querySelector('select.month-item-year');
      if (ys && [...ys.options].some(o => o.value === String(y))) {
        ys.value = String(y); ys.dispatchEvent(new Event('change', {bubbles: true})); await sleep(120);
      }
      const ms = lp.querySelector('select.month-item-name');
      if (ms) { ms.value = String(m - 1); ms.dispatchEvent(new Event('change', {bubbles: true})); await sleep(120); }
      for (let i = 0; i < 400; i++) {
        const now = shown(); if (!now) break;
        const diff = (y - now[0]) * 12 + (m - now[1]); if (diff === 0) break;
        const btn = lp.querySelector(diff > 0 ? '.button-next-month' : '.button-previous-month');
        if (!btn) break;
        btn.click(); await sleep(40);
      }
      const day = [...lp.querySelectorAll('.day-item')].find(x => {
        const t = new Date(+x.dataset.time);
        return t.getFullYear() === y && t.getMonth() === m - 1 && t.getDate() === d;
      });
      if (!day) return null;
      day.click(); await sleep(250);
      return String(el.value || '');
    }
    """

    def _pick_react_datepicker_day(self, target: Locator, answer: str) -> bool:
        """react-datepicker: year/month from its own selects, then the day cell.

        MSC/Explora's Phenom "Date of Birth" (mm/dd/yyyy) opens the calendar on
        click and takes focus off the box: typed keys go nowhere, fill() is
        dropped on blur, and the run stopped on field_unrecoverable.
        """
        parsed = _parse_history_date(str(answer or ""))
        if not parsed or not parsed[1] or not parsed[2]:
            return False
        year, month, day = parsed
        try:
            if not target.evaluate("el => !!el.closest('.react-datepicker__input-container,.react-datepicker-wrapper')"):
                return False
            target.click()
            pop = self._scope.locator(".react-datepicker").last
            pop.wait_for(state="visible", timeout=2000)
            for css, value in ((".react-datepicker__year-select", str(year)),
                               (".react-datepicker__month-select", str(month - 1))):
                box = pop.locator(css)
                if box.count():
                    box.first.select_option(value)
                    self.page.wait_for_timeout(120)
                    continue
                # A CUSTOM HEADER HAS NO CLASS NAMES. STERIS (Phenom) draws its
                # own two lists; neither was set and the day was clicked in
                # the current month: May 2026 became 12/01/2026 (2026-12-25).
                wants_year = "year" in css
                names = [str(year)] if wants_year else [str(n) for n in _MONTH_NAMES[month]]
                lists = pop.locator("select")
                for position in range(min(lists.count(), 4)):
                    texts = [str(t).strip() for t in lists.nth(position).locator("option").all_inner_texts()]
                    row = next((i for i, t in enumerate(texts)
                                if normalize_text(t) in {normalize_text(n) for n in names}), None)
                    if row is None or (not wants_year and len(texts) != 12):
                        continue
                    lists.nth(position).select_option(index=row)
                    self.page.wait_for_timeout(120)
                    break
            cell = pop.locator(
                f".react-datepicker__day--{day:03d}:not(.react-datepicker__day--outside-month)"
                ":not(.react-datepicker__day--disabled)"
            )
            if not cell.count():
                return False
            cell.first.click()
            self.page.wait_for_timeout(200)
            value = str(target.input_value() or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_pick_react_datepicker_day")
            return False
        parts = [int(n) for n in re.findall(r"\d+", value)]
        named = any(normalize_text(str(n)) in normalize_text(value).split() for n in _MONTH_NAMES[month])
        if not value.strip() or year not in parts or not (named or month in parts):
            return False
        print(f"      [DATE-API] react-datepicker: {value}")
        return True

    def _pick_litepicker_day(self, target: Locator, answer: str) -> bool:
        parsed = _parse_history_date(str(answer or ""))
        if not parsed or not parsed[1] or not parsed[2]:
            return False
        try:
            has = bool(target.evaluate(
                "el => typeof window.Litepicker === 'function' || !!document.querySelector('.litepicker')"
            ))
            if not has:
                return False
            value = target.evaluate(self._LITEPICKER_JS, list(parsed))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_pick_litepicker_day")
            return False
        if not str(value or "").strip():
            return False
        print(f"      [DATE-API] litepicker: {value}")
        return True

    _LABELLED_CALENDAR_JS = r"""
    ([year, month, day]) => {
      const all = (window.__EAA && window.__EAA.deepQueryAll)
        ? sel => window.__EAA.deepQueryAll(sel) : sel => [...document.querySelectorAll(sel)];
      const visible = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
        return r.width > 4 && r.height > 4 && s.display !== 'none' && s.visibility !== 'hidden'; };
      const names = [['jan','ocak'],['feb','fév','fev','şub','sub'],['mar','mär','mrz'],['apr','avr','nis'],
        ['may','mai','mayıs','mag'],['jun','juin','haz','giu'],['jul','juil','tem','lug'],['aug','aoû','aou','ağu','ago'],
        ['sep','eyl','set'],['oct','okt','oc','eki','ott'],['nov','kas'],['dec','dez','déc','ara','dic']];
      const read = label => {
        const s = String(label || '').toLowerCase();
        const y = s.match(/\b(19|20)\d{2}\b/);
        if (!y) return null;
        let m = 0;
        for (const word of s.split(/[^a-zçğıöşüéèêûôâäß]+/)) {
          if (word.length < 3) continue;
          const i = names.findIndex(group => group.some(n => word.startsWith(n)));
          if (i >= 0) { m = i + 1; break; }
        }
        if (!m) return null;
        const d = s.replace(y[0], '').match(/\b(\d{1,2})\b/);
        return {y: +y[0], m, d: d ? +d[1] : 0};
      };
      // A picker cell names its whole date ("October 2026", "15 March 2024"):
      // the label is the date, the painted "Oct" is not.
      const cells = all('[role="gridcell"][aria-label],button[aria-label],td[aria-label],[role="button"][aria-label]')
        .filter(visible).map(el => ({el, at: read(el.getAttribute('aria-label'))})).filter(c => c.at);
      if (cells.length < 6) return {status: 'no_grid'};
      const monthGrid = cells.every(c => !c.at.d);
      const disabled = el => el.getAttribute('aria-disabled') === 'true' || el.disabled;
      const hit = cells.find(c => c.at.y === year && c.at.m === month && (monthGrid || c.at.d === (day || 1)) && !disabled(c.el));
      document.querySelectorAll('[data-eaa-cal-target],[data-eaa-cal-step]').forEach(e => {
        e.removeAttribute('data-eaa-cal-target'); e.removeAttribute('data-eaa-cal-step'); });
      if (hit) { hit.el.setAttribute('data-eaa-cal-target', '1'); return {status: 'marked', grid: monthGrid ? 'month' : 'day'}; }
      const shown = cells.map(c => c.at.y * 12 + c.at.m).sort((a, b) => a - b);
      const forward = year * 12 + month > shown[shown.length - 1];
      const box = cells[0].el.closest('[role="dialog"],[role="application"],table') || document.body;
      let scope = box;
      for (let i = 0; i < 6 && scope.parentElement; i++) {
        if ([...scope.querySelectorAll('button,[role="button"]')].some(b => /prev|next|vorher|nächst|önceki|sonraki/i.test(b.getAttribute('aria-label') || b.textContent || ''))) break;
        scope = scope.parentElement;
      }
      const rx = forward ? /next|nächst|weiter|sonraki|suivant|›|»/i : /prev|vorher|zurück|önceki|précédent|‹|«/i;
      const arrow = [...scope.querySelectorAll('button,[role="button"]')].filter(visible)
        .find(b => rx.test(b.getAttribute('aria-label') || '') || rx.test((b.textContent || '').trim()));
      if (!arrow || disabled(arrow)) return {status: 'no_step'};
      arrow.setAttribute('data-eaa-cal-step', '1');
      return {status: 'step'};
    }
    """

    def _pick_labelled_calendar(self, target: Locator, answer: str) -> bool:
        """A readonly date box is answered in the calendar it opens.

        Revolut's education "Start date" is a readonly ``month-input``: keys do
        nothing and its picker is a month grid whose cells are labelled
        "October 2026" under Previous/Next arrows. The run typed 01/01/2020
        into it three times and left the picker open over the dialog, so every
        list after it read one row.
        """
        try:
            if target.get_attribute("readonly") is None:
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_pick_labelled_calendar.readonly")
            return False
        parsed = _parse_history_date(str(answer or ""))
        if not parsed or not parsed[1]:
            return False
        year, month, day = parsed
        try:
            target.click(timeout=2000)
            self.page.wait_for_timeout(250)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_pick_labelled_calendar.open")
            return False
        for _ in range(80):
            try:
                verdict = dict(self._scope.evaluate(self._LABELLED_CALENDAR_JS, [year, month, day or 0]) or {})
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_pick_labelled_calendar.read")
                break
            status = str(verdict.get("status") or "")
            if status == "step":
                try:
                    self._scope.locator('[data-eaa-cal-step="1"]').first.click(timeout=1500)
                    self.page.wait_for_timeout(120)
                    continue
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_pick_labelled_calendar.step")
                    break
            if status == "marked":
                try:
                    self._scope.locator('[data-eaa-cal-target="1"]').first.click(timeout=1500)
                    self.page.wait_for_timeout(300)
                    shown = str(target.input_value(timeout=800) or "").strip()
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_pick_labelled_calendar.pick")
                    shown = ""
                if shown:
                    print(f"      [CALENDAR] {verdict.get('grid')} grid: {shown}")
                    return True
            break
        # Never leave a picker open over the form.
        try:
            self._safe_escape()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_pick_labelled_calendar.escape")
        return False

    def _retype_date_in_local_order(self, target: Locator, value: str) -> None:
        """A text date box with no mask parses in its own locale.

        ISO is kept first because pickers such as Ashby's take it. Celonic's
        GWT DateBox (dd.MM.yyyy) read "2026-09-14" as 20.02.1900 and the start
        date failed verification; the birthday beside it, written day-first
        by the profile formatter, was kept. When the box does not show the
        day it was given, the role's country order is typed instead -- the
        same rule _format_birth_date_for_field uses.
        """
        try:
            shown = str(target.input_value(timeout=500) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_retype_date_in_local_order.read")
            return
        if _same_calendar_date(shown, value):
            return
        year, month, day = value.split("-")
        location = str(getattr(getattr(self, "job", None), "location", "") or "")
        try:
            from app.country_pay import country_of

            country = country_of(location)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_retype_date_in_local_order.country")
            country = ""
        if country in _MONTH_FIRST_COUNTRIES:
            local = f"{month}/{day}/{year}"
        elif country in _DOTTED_DATE_COUNTRIES:
            local = f"{day}.{month}.{year}"
        else:
            local = f"{day}/{month}/{year}"
        try:
            target.click()
            target.press("Control+A")
            target.press("Delete")
            target.type(local, delay=25)
            target.press("Tab")
            self.page.wait_for_timeout(120)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_retype_date_in_local_order.type")
            return
        print(f"      [DATE] kutu ISO'yu {shown!r} okudu; yerel sırayla yazıldı: {local}")

    @staticmethod
    def _normalize_date(
        value: str,
        input_type: str,
        *,
        placeholder: str = "",
        label: str = "",
    ) -> str:
        value = value.strip()
        # THE CONTROL'S OWN MASK OUTRANKS THE FALLBACK ORDER.
        #
        # InRecruiting's birthday box is a bootstrap-datepicker configured
        # dd-mm-yyyy and says so in its placeholder, in Italian:
        # "Data di nascita (gg-mm-aaaa)". Neither spelling was in the hint list
        # here, the day-first fallback wrote 15/01/2000, and the widget held
        # 15-01-2000 -- a different string from the one verification compares.
        mask = date_mask(f"{placeholder} {label}")
        if mask and input_type not in {"date", "month"}:
            order, separator = mask
            iso_value = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", value)
            # A mask that NAMES the month ("d MMM yyyy", UI5) takes the name:
            # "11 10 2026" was read by SuccessFactors as "2026" and refused.
            named = iso_value and render_date_mask(
                f"{placeholder} {label}", iso_value.group(1),
                f"{int(iso_value.group(2)):02d}", f"{int(iso_value.group(3)):02d}",
            )
            if named:
                return named
            if iso_value:
                year, month, day = iso_value.groups()
                parts = {"d": f"{int(day):02d}", "m": f"{int(month):02d}", "y": year}
                return separator.join(parts[part] for part in order)
            # An already-formatted date arrived from the profile formatter,
            # which read the same mask: its ORDER is right and only the
            # separator can be wrong. Re-parsing it would guess the order
            # again, and 01/09/2000 has no safe guess.
            written = re.fullmatch(r"(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})", value)
            if written:
                return separator.join(written.groups())
        months = {
            "january": "01", "february": "02", "march": "03", "april": "04",
            "may": "05", "june": "06", "july": "07", "august": "08",
            "september": "09", "october": "10", "november": "11", "december": "12",
        }
        normalized = normalize_text(value)
        match = re.fullmatch(r"([a-z]+)\s+(\d{4})", normalized)
        if match and match.group(1) in months:
            year = match.group(2)
            month = months[match.group(1)]
            hint_raw = f"{placeholder} {label}".casefold()
            if input_type == "month":
                return f"{year}-{month}"
            if re.search(r"mm\s*[/.-]\s*yyyy", hint_raw):
                return f"{month}/{year}"
            if re.search(r"yyyy\s*[/.-]\s*mm", hint_raw):
                return f"{year}-{month}"
            return f"{year}-{month}-01"

        iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
        if iso:
            year, month, day = iso.groups()
            if input_type == "month":
                return f"{year}-{month}"
            if input_type == "date":
                return f"{year}-{month}-{day}"
            hint_raw = f"{placeholder} {label}".casefold()
            if re.search(r"mm\s*[/.-]\s*dd\s*[/.-]\s*yyyy", hint_raw):
                return f"{month}/{day}/{year}"
            if re.search(r"dd\s*[/.-]\s*mm\s*[/.-]\s*yyyy", hint_raw):
                return f"{day}/{month}/{year}"
            return value

        slash = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", value)
        if slash:
            first, second, year = slash.groups()
            hint_raw = f"{placeholder} {label}".casefold()
            if re.search(r"mm\s*[/.-]\s*dd\s*[/.-]\s*yyyy", hint_raw):
                month, day = first, second
            elif re.search(r"dd\s*[/.-]\s*mm\s*[/.-]\s*yyyy", hint_raw):
                day, month = first, second
            elif int(first) > 12 and int(second) <= 12:
                day, month = first, second
            elif int(second) > 12 and int(first) <= 12:
                month, day = first, second
            else:
                if input_type not in {"date", "month"}:
                    return value
                day, month = first, second

            if input_type == "month":
                return f"{year}-{month}"
            if input_type == "date":
                return f"{year}-{month}-{day}"
            return value

        return value
