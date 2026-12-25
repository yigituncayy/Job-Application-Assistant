"""Type-ahead text controls that commit only on a real suggestion.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..models import DetectedField
from ..utils import normalize_text
from playwright.sync_api import Locator
import re
from .constants import FormEngineConstants
from .silent_lists import SilentLists


#: (host, label) of boxes whose suggestion list never opened.
_SILENT_SUGGESTIONS = SilentLists("silent_suggestions")


class AutocompleteMixin(FormEngineConstants):
    """Type-ahead text controls that commit only on a real suggestion."""

    def _suggestions_known_silent(self, field: DetectedField) -> bool:
        """This box was asked on this site before and never opened a list."""
        from urllib.parse import urlsplit
        return (urlsplit(str(self.page.url or "")).netloc, normalize_text(str(field.label or ""))) in _SILENT_SUGGESTIONS

    def _text_autocomplete_expected(self, target: Locator, field: DetectedField) -> bool:
        """True for text controls that require committing a popup suggestion."""
        semantic = self._semantic_profile_kind(field)
        label = normalize_text(field.label)
        intent = classify_intent(
            field.label,
            field.context_text,
            kind=field.kind,
            options=list(field.options or []),
        )
        searchable_intents = {
            "REFERRAL_SOURCE", "AREA_OF_INTEREST", "PREFERRED_LOCATION",
            "CURRENT_LOCATION", "LOCATION", "RESIDENCE_COUNTRY",
            "RESIDENCE_COUNTRY_DETAIL", "CITIZENSHIP_COUNTRY",
            "CITIZENSHIP_COUNTRY_DETAIL", "NATIONALITY",
            "EDUCATION_SCHOOL", "EDUCATION_DEGREE_NAME",
            "HIGHEST_EDUCATION", "EDUCATION_DISCIPLINE",
            # A repeatable card's own boxes are searchable on the ATSs that
            # build them from a catalogue: SmartRecruiters offers job titles,
            # companies and office locations as suggestion lists that do not
            # exist until something is typed.
            "PROFILE_CITY",
            "WORK_HISTORY_JOB_TITLE", "WORK_HISTORY_EMPLOYER",
            "WORK_HISTORY_LOCATION",
            "EDUCATION_HISTORY_SCHOOL", "EDUCATION_HISTORY_DEGREE",
            "EDUCATION_HISTORY_MAJOR", "EDUCATION_HISTORY_LOCATION",
        }
        try:
            attrs = target.evaluate(self._POPUP_SIGNAL_SCRIPT) or {}
        except Exception:
            attrs = {}
        # A CONTROL THAT ALREADY HAS ITS LIST IS CHOSEN FROM, NOT TYPED INTO.
        #
        # SuccessFactors' "Country/Region of Residence" is a native <select> of
        # 149 rows. Typing a country into one of those cannot select anything,
        # and the spelling ladder wrote Türkiye / Turkiye / Turkei / Turquie /
        # Turchia into a live application form, one after another. Where the
        # options exist, a failed match is a question for the model or the
        # applicant -- never for the keyboard.
        if str(attrs.get("tag") or "").casefold() == "select":
            return False
        if semantic in {"first_name", "last_name", "full_name", "email", "phone", "linkedin"} and not (
            attrs.get("auto") or attrs.get("owns")
            or attrs.get("role") == "combobox"
            or attrs.get("haspopup") in {"listbox", "true"}
        ):
            # A sibling's listbox in the surrounding form does not turn a
            # plain identity input into a searchable picker.
            return False
        # A control that ADVERTISES a popup needs its suggestion committed,
        # whatever its label says. Workday's "Type to Add Skills" is a
        # multiselect that matched none of the intents above, so the engine
        # typed "Microsoft 365" into it, never picked the row that appeared,
        # and the widget still read "0 items selected" -- which the verifier
        # correctly rejected, after which the field was skipped entirely.
        # A Workday prompt advertises NOTHING: no role, no aria-haspopup, no
        # aria-controls, no aria-autocomplete. Read live off the Flex form, its
        # entire signature is placeholder="Search" plus a listbox that appears
        # in its container when clicked. Degree, Field of Study, Skills,
        # Languages and the phone country code are all that control, and all of
        # them were typed into and left uncommitted.
        placeholder = normalize_text(str(attrs.get("placeholder") or ""))
        search_placeholder = placeholder in self._SEARCH_PLACEHOLDERS
        advertises_popup = bool(
            attrs.get("auto")
            or attrs.get("multi")
            or attrs.get("listbox")
            or search_placeholder
            or str(attrs.get("role") or "").casefold() == "combobox"
            or str(attrs.get("haspopup") or "").casefold() in {"listbox", "true", "menu"}
        )
        if (
            semantic not in {"city", "state", "street_address"}
            and "location" not in label
            and intent not in searchable_intents
            and not advertises_popup
        ):
            return False
        hint = normalize_text(" ".join(str(attrs.get(k) or "") for k in attrs))
        # V108: AN INTENT IS NOT A POPUP.
        #
        # A plain <input type="text"> that advertises no listbox is answered by
        # typing the answer, full stop. Ashby asks citizenship in such a box;
        # NATIONALITY is in the searchable set, so the engine spent five
        # spellings of Türkiye and ~15s on a suggestion list that does not
        # exist, committed none of them, and left the value corrupted to 'T'
        # for the answer guard to repair.
        #
        # Location controls keep the old allowance: Lever's city box queries on
        # keystrokes and advertises nothing, and its answer is only real once a
        # row is picked. Every other searchable intent must show a popup
        # signal -- role, aria-autocomplete, a listbox, or a Search placeholder
        # (Workday's prompts) -- before the alias hunt is worth a second.
        # A place box by its QUESTION, not only its English label: Red Bull's
        # "Wohnort" (a places search that clears what was typed until a row is
        # picked) read as PROFILE_CITY, advertised nothing, and the typed
        # "Istanbul" vanished on blur twice.
        return bool(
            advertises_popup
            or semantic in {"city", "state", "street_address"}
            or intent in {"PROFILE_CITY", "CURRENT_LOCATION", "LOCATION"}
            or "location" in label
            or any(x in hint for x in ("autocomplete", "typeahead", "location", "select"))
        )

    def _autocomplete_search_terms(self, answer: str) -> list[str]:
        """Search strings to try, most specific first.

        Turkish forms are the reason for the folded variant: the profile holds
        "Istanbul" while the widget lists "Istanbul, TUR" next to a Turkish
        "Istanbul" spelled with a dotted capital I. Typing either spelling must
        end up selecting the same row.
        """
        terms: list[str] = []

        def add(value: str) -> None:
            text = str(value or "").strip()
            if text and text not in terms:
                terms.append(text)

        # "X, Y" rows are searched by X. Oracle's language list finds
        # "Turkish, Ottoman" for "Turkish" and shows its whole catalogue for
        # the full row text; a place list finds "Istanbul, TUR" for
        # "Istanbul". The row is still picked by the whole answer.
        head = str(answer or "").split(",", 1)[0].strip()
        if "," in str(answer or "") and len(head) >= 3:
            add(head)
        add(answer)
        # A DIAL CODE IS DIGITS; THE PLUS IS PUNCTUATION.
        #
        # Lucca's phone prefix filters its 245 rows by what is typed and
        # answers "+90" with "We couldn't find any results that match your
        # search." Typed as "90" the same list offers Türkiye (+90) -- which is
        # what the applicant saw on screen while the engine reported the field
        # unanswerable. Both spellings now go into the ladder, digits second so
        # nothing that already worked changes order.
        bare = str(answer or "").strip()
        if re.fullmatch(r"\+\d{1,4}", bare):
            add(bare.lstrip("+"))
        # A Turkish widget lists "İstanbul" while the profile says "Istanbul";
        # the ASCII spelling matches no row there, so try the native one early.
        try:
            from app.external.local_engine.utils import turkish_spelling_variants

            for variant in turkish_spelling_variants(answer):
                add(variant)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_autocomplete_search_terms")
        for alias in self._dropdown_aliases(answer):
            add(alias)
        folded = normalize_text(answer)
        if folded:
            add(folded.title())
        first = re.split(r"[,/|]", str(answer or ""))[0].strip()
        add(first)
        for variant in (first, *terms[:1]):
            head = variant.split()[0] if variant.split() else ""
            if len(head) >= 4:
                add(head)
        return terms[:6]

    @classmethod
    def _split_search_term(cls, term: str) -> tuple[str, str]:
        """Split into (assigned head, typed tail)."""
        text = str(term or "")
        if len(text) <= cls.AUTOCOMPLETE_FULL_TYPE_MAX:
            return "", text
        cut = len(text) - cls.AUTOCOMPLETE_TAIL_KEYS
        return text[:cut], text[cut:]

    def _type_keystrokes(self, target: Locator, text: str) -> bool:
        """Send ``text`` as real key events, whatever the Playwright vintage."""
        for method in ("press_sequentially", "type"):
            action = getattr(target, method, None)
            if action is None:
                continue
            try:
                action(text, delay=self.AUTOCOMPLETE_KEY_DELAY_MS)
                return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, f"_type_keystrokes.{method}")
        return False

    def _type_search_term(self, target: Locator, field: DetectedField, term: str) -> bool:
        """Enter ``term`` as keystrokes and confirm the box really holds it.

        ``Locator.fill()`` assigns the value and dispatches a single ``input``
        event. A widget that queries on keystrokes never hears that, which is
        exactly why a pasted city produced no suggestion list on Lever while a
        typed one did: ``input#location-input`` searched, but only for text
        that arrived through the keyboard.
        """
        # A PICKER DRAWN AS A <div role=combobox> TAKES NO TEXT. Rippling's
        # Yes/No list: the search clicked it, failed on fill() and left its menu
        # hanging open over the next question (VB Spine, 2026-12-22).
        try:
            if not target.evaluate(
                "el => el.matches('input,textarea') || el.isContentEditable || !!el.querySelector('input:not([type=hidden]),textarea,[contenteditable=true]')"
            ):
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.editable")
        try:
            self._clear_text_control(field)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.clear")
        # A CLICK ON AN OPEN PICKER CLOSES IT.
        #
        # Measured on Lucca's phone prefix: the panel was open from the last
        # attempt, this click shut it, and the "90" that followed went into a
        # closed control -- the box read 90, no list was ever built, and every
        # spelling after that searched nothing. Focus is enough once the panel
        # is open; the click is only for opening it.
        # An open panel can hold the keyboard (a focus trap), so the term is
        # typed into a control that never sees it. Close it and open it again:
        # that is the state a person types into, and it is the only state in
        # which Lucca's prefix picker filtered its 245 rows at all.
        if str(self._popup_expanded_state(target)) == "true":
            try:
                self._safe_escape()
                self.page.wait_for_timeout(160)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_type_search_term.collapse")
        try:
            target.click(timeout=1500)
        except Exception:
            try:
                target.focus(timeout=800)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_type_search_term.focus")
                return False
        try:
            target.press("Control+A")
            target.press("Delete")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.select_all")

        # Never append a new country spelling to an uncleared previous query.
        # A replaced/readonly control must fail this attempt, not keep typing.
        try:
            target.fill("", timeout=900)
            if target.input_value(timeout=900):
                return False
        except Exception:
            return False

        head, tail = self._split_search_term(term)
        if head:
            try:
                target.fill(head, timeout=900)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_type_search_term.head")
                return False
        if not self._type_keystrokes(target, tail):
            self._restore_search_text(target, term)
            return False

        # A half-typed box searches for the wrong city. Restore the intended
        # text programmatically rather than leaving a truncated one behind.
        try:
            current = str(target.input_value(timeout=900) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.input_value")
            return True
        if normalize_text(current) == normalize_text(term):
            return True
        # A SEARCH BOX THAT EMPTIES ITSELF WHILE IT SEARCHES. Red Bull's
        # "Wohnort" clears its text and lists "Istanbul, İstanbul, Türkiye":
        # the query was taken, the answer is a row. Restoring the text here
        # would start another search; the list that answered is used instead.
        # It also eats keystrokes typed while a search is running ("Is" ->
        # "" -> "nb"), so the whole term is assigned once if typing lost it.
        stem = normalize_text(term)[:4]

        def answered() -> bool:
            rows = self._wait_for_real_dropdown_options(1500, target, term)
            return bool(stem) and any(stem in normalize_text(row) for row in rows or [])

        if not current.strip() and answered():
            return True
        try:
            target.fill(term, timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.assign")
        else:
            try:
                held = str(target.input_value(timeout=900) or "")
            except Exception:  # noqa: BLE001
                held = ""
            if normalize_text(held) == normalize_text(term) or (not held.strip() and answered()):
                return True
        self._restore_search_text(target, term)
        return False

    def _popup_expanded_state(self, target: Locator) -> str:
        """``aria-expanded`` of this control, or "" when it does not say."""
        try:
            return str(target.get_attribute("aria-expanded") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_popup_expanded_state")
            return ""

    def _ensure_popup_open(self, target: Locator) -> bool:
        """Open a picker that says it is closed. A closed list has no rows.

        Only a control that states ``aria-expanded="false"`` is touched: that
        is the widget telling us its list is not on screen, and reading rows
        from it can only produce someone else's menu.
        """
        if self._popup_expanded_state(target) != "false":
            return False
        try:
            target.click(timeout=1200)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_ensure_popup_open")
            return False
        self.page.wait_for_timeout(220)
        if self._popup_expanded_state(target) == "true":
            return True
        # A FOCUSED REACT-SELECT IGNORES THE CLICK; ARROWDOWN OPENS IT.
        # Bending Spoons' "overall level of English": the click left the menu
        # shut, no row was ever visible, four jobs stopped (2026-11-06).
        try:
            target.focus(timeout=800)
            target.press("ArrowDown")
            self.page.wait_for_timeout(250)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_ensure_popup_open.arrow")
            return False
        return self._popup_expanded_state(target) == "true"

    def _restore_search_text(self, target: Locator, term: str) -> None:
        try:
            target.fill(term, timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_restore_search_text")

    def _nudge_autocomplete(self, target: Locator, term: str) -> bool:
        """Ask a silent search box to query again without changing its text.

        Deleting the last character and typing it back produces a fresh
        keydown/input/keyup triple. This is the "click once more" case: the
        box already reads the right city, but the widget never searched for it.
        """
        tail = str(term or "")[-1:]
        if not tail:
            return False
        try:
            target.click(timeout=1200)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_nudge_autocomplete.click")
        try:
            target.press("End")
            target.press("Backspace")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_nudge_autocomplete.backspace")
            return False
        self.page.wait_for_timeout(120)
        if self._type_keystrokes(target, tail):
            return True
        # The character never went back in; do not leave a truncated city.
        self._restore_search_text(target, term)
        return False

    @staticmethod
    def _list_ignored_term(options: list[str], term: str) -> bool:
        """A long list whose top rows do not carry the typed term."""
        stem = normalize_text(term)[:3]
        return bool(
            options and stem and len(options) > 12
            and not any(stem in normalize_text(o) for o in options[:3])
        )

    def _refocus_and_retype(self, target: Locator, term: str) -> list[str]:
        """Leave the control, come back, type again; return the rows it gives.

        Vuetify's autocomplete (Skeeled Country) can sit focused with its
        search switched off: the box read "Turkey", the list stayed on its 54
        unfiltered rows for 8 s, and Escape + click + retype changed nothing.
        Only losing focus resets it -- measured: Escape+click 54 rows, Tab or
        a click outside 1 row. A person does the same: clicks away, clicks
        back, types.
        """
        try:
            target.evaluate("el => el.blur()")
            self.page.wait_for_timeout(250)
            target.click(timeout=1200)
            self.page.wait_for_timeout(120)
            target.fill(term, timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_refocus_and_retype")
            return []
        return self._wait_for_real_dropdown_options(1500, target, term)

    def _submit_search_term(self, target: Locator) -> bool:
        """Press Enter to make a silent prompt run its query.

        Workday's Skills prompt keeps showing the PREVIOUS search's rows until
        the box is submitted: observed live on the Flex form, where typing a
        new term left the old results on screen and one Enter replaced them.
        Enter here only asks the widget to search -- it selects nothing, and
        the caller still has to pick a row from what comes back.
        """
        try:
            target.press("Enter", timeout=900)
            self.page.wait_for_timeout(160)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_submit_search_term")
            return False

    def _owned_list_has_focused_row(self, target: Locator) -> bool:
        try:
            return bool(target.evaluate(
                r"""el => {
                  if (el.getAttribute('aria-activedescendant')) return true;
                  const ids = [el.getAttribute('aria-owns'), el.getAttribute('aria-controls')]
                    .filter(Boolean).flatMap(v => String(v).split(/\s+/));
                  return ids.map(id => document.getElementById(id)).filter(Boolean).some(list =>
                    [...list.querySelectorAll('[role="option"],li')].some(row =>
                      row.getAttribute('aria-selected') === 'true'
                      || /(^|[\s_-])(focus|focused|active|highlight|highlighted)([\s_-]|$)/i.test(String(row.className || ''))));
                }"""
            ))
        except Exception as _obs_exc:  # noqa: BLE001 - unknown: do not press Enter
            obs.swallowed(_obs_exc, "_owned_list_has_focused_row")
            return True

    def _commit_text_autocomplete(self, target: Locator, field: DetectedField, answer: str) -> bool:
        """Type a location, WAIT for the suggestion list, then pick a real row.

        V104. Every attempt now types its term as real keystrokes, the first
        one included. Before this, attempt #0 trusted the ``fill()`` the caller
        had already done and then waited 2.4s for a list the widget had never
        been asked to build -- Lever's location box queries on keystrokes, so
        the assigned value produced no suggestions and an unselected city was
        left behind (``Current location: alan dolu/secili gorunmedi``).
        """
        if not self._text_autocomplete_expected(target, field):
            return False

        # A CONTROL THAT IS ALREADY RIGHT IS ALREADY DONE.
        #
        # The ladder used to run on every pass, including the pass that came
        # after a successful selection: a committed "Istanbul, Turkey" was
        # cleared, retyped and searched for again. Proof of commitment -- the
        # widget's own selected row or value, not the text in the box -- ends
        # the field here.
        if self._dropdown_choice_committed(target, answer):
            return True

        import time as _time

        deadline = _time.monotonic() + (self.AUTOCOMPLETE_TOTAL_BUDGET_MS / 1000.0)
        terms = self._autocomplete_search_terms(answer)
        # A PLAIN BOX HAS NO SECOND SPELLING TO OFFER.
        #
        # City/State/street and anything labelled "location" enter this loop on
        # their label alone, because Lever's city box really does query on
        # keystrokes while advertising nothing. Jobvite's City is a bare
        # <input type="text">: the engine typed Istanbul, waited 2.4s, nudged,
        # pressed Enter into a form with a Submit button, waited again, then did
        # the whole thing over for 'Istanbul' and two more spellings -- twelve
        # seconds and an unrelated Enter keystroke to learn what the first
        # search already knew. When nothing on the control advertises a popup,
        # one empty search is the answer: the typed text stands.
        advertises = self._control_advertises_popup(target)
        # Asked once on this site and never opened: one short look is enough
        # (Paylocity Address + Postal Code cost 11 s each, every job).
        from urllib.parse import urlsplit
        silent_key = (urlsplit(str(self.page.url or "")).netloc, normalize_text(str(field.label or "")))
        # A postal code is typed, not picked: it never earns the long wait.
        known_silent = silent_key in _SILENT_SUGGESTIONS or bool(
            re.search(r"\b(?:zip|postal|post ?code|postcode|plz|postleitzahl)\b", silent_key[1]))
        # Workday prompts search on Enter. Waiting for an empty list first
        # costs several seconds and can select rows from the previous query.
        try:
            enter_search = bool(target.evaluate(
                "el => !!el.closest('[data-automation-id=\"multiselectInputContainer\"]')"
            ))
        except Exception:
            enter_search = False
        answered_lists = 0
        searched_terms = 0
        tried_terms = 0
        for index, term in enumerate(terms):
            self._check_cancelled()
            if index and _time.monotonic() >= deadline:
                # Six spellings against a widget that offers nothing is a
                # minute of nothing. Leave the field to verification/repair.
                print(f"      [AUTOCOMPLETE] {field.label[:60]}: arama bütçesi doldu")
                break
            if index:
                print(f"      [AUTOCOMPLETE] {field.label[:60]}: '{term}' ile yeniden aranıyor")
            if not self._type_search_term(target, field, term):
                return False
            submitted = enter_search and self._submit_search_term(target)
            if enter_search and not submitted:
                return False

            # A widget that advertises a popup is worth waiting on; one that
            # advertises nothing is only here because its LABEL says "city".
            # Lever's box answers in a few hundred ms, so 1.2s is a full
            # chance -- and on a plain <input> it is the whole cost of asking.
            tried_terms += 1
            options = self._wait_for_real_dropdown_options(
                900 if known_silent else (2400 if index == 0 else 1600) if advertises else 1200, target
            )
            # "No options" is the widget saying it searched: the reopen and
            # the nudge below are for a widget that never did.
            said_empty = bool(getattr(self, "_list_said_empty", False))
            # The box reads correctly but the widget never searched. Retype the
            # last character to fire its query once more. Worth one round on
            # the first spellings only; past those the list is simply empty.
            # Lever's box needs exactly this and advertises nothing, so the
            # nudge stays on both paths; it is what a plain-looking control
            # gets before we conclude it has no list to give.
            if not options and not submitted and not said_empty and not known_silent and self._ensure_popup_open(target):
                options = self._wait_for_real_dropdown_options(1200, target, term)
            if not options and not submitted and not said_empty and not known_silent and index < 2:
                if self._nudge_autocomplete(target, term):
                    options = self._wait_for_real_dropdown_options(
                        1600 if advertises else 1200, target
                    )
            # A long list whose top rows ignore the term has not searched YET:
            # Oracle's cx-select debounces ~2 s, and Enter there resets the
            # filter to the whole catalogue. Give the search its time first.
            stem = normalize_text(term)[:3]
            if (
                options and stem and len(options) > 12
                and not any(stem in normalize_text(o) for o in options[:3])
            ):
                options = self._wait_for_real_dropdown_options(3000, target, term) or options
                if self._list_ignored_term(options, term):
                    options = self._refocus_and_retype(target, term) or options
            # A LIST THAT NEVER OPENED WILL NOT OPEN FOR ANOTHER SPELLING.
            # Paylocity's address box searches US addresses only: "Istanbul"
            # drew nothing, and the ladder spent 11 s on a nudge, an Enter and
            # "İstanbul" before leaving the typed text -- which it then kept.
            # Workday prompts search on Enter and still get their turn below.
            # ...except a country's own name: Angular Material (Alter Domus)
            # closes its panel on "Türkiye" and opens it on "Turkey"/"Tur"; the
            # typed "Türkiye" was kept and the required Country stayed empty.
            try:
                from ..country_names import is_home_country as _is_tr
                country_term = bool(_is_tr(str(term))) and len(terms) > 1
            except Exception:  # noqa: BLE001
                country_term = False
            if (
                index == 0 and not options and not said_empty and not submitted
                and not enter_search and self._popup_expanded_state(target) == "false"
                and not country_term
            ):
                print(
                    f"      [AUTOCOMPLETE] {field.label[:60]}: öneri listesi hiç açılmadı; "
                    "yazılan değer kabul edildi"
                )
                _SILENT_SUGGESTIONS.add(silent_key)
                return False
            # Still nothing: some prompts only query on Enter. Workday's Skills
            # box is one, and without this the engine reads the previous
            # search's rows -- or none at all -- and gives the field up.
            if not options and not submitted and advertises and self._submit_search_term(target):
                submitted = True
                options = self._wait_for_real_dropdown_options(1800, target, term)
            if options or getattr(self, "_list_said_empty", False) or said_empty:
                searched_terms += 1
            if not options:
                if not advertises:
                    print(
                        f"      [AUTOCOMPLETE] {field.label[:60]}: öneri listesi yok; "
                        "yazılan değer kabul edildi"
                    )
                    return False
                continue
            # A list that ignored the search (its whole catalogue, top rows
            # unrelated to the term) has not answered this spelling; the
            # ladder goes on. Oracle searches "Turkish" but not "Turkish,
            # Ottoman", and two catalogue reads used to end the attempt.
            stem = normalize_text(term)[:3]
            if not stem or len(options) <= 12 or any(stem in normalize_text(o) for o in options[:3]):
                answered_lists += 1

            # A LIST THAT IS OPEN IS NOT A LIST THAT HAS SEARCHED.
            #
            # Workday's "How Did You Hear About Us?" opens on its TOP LEVEL --
            # Career Websites / Employee Referral / Job Sites -- and runs the
            # typed query only when Enter is pressed; LinkedIn then appears as
            # a row. The Enter was gated behind an EMPTY list, so a prompt that
            # answered with three categories looked like a real list missing
            # the answer: the engine tried every spelling of LinkedIn against
            # three category names and left the field unanswered.
            searched = bool(submitted)
            for _ in range(2):
                picked = self._pick_matching_option(target, answer, term, options)
                if picked is not None:
                    return picked
                # Enter on a list with a FOCUSED row commits that row on an
                # ARIA combobox: SuccessFactors highlights the first match
                # ("Turkmenistan" for "Tur") and Enter selects it. The
                # second-chance search is only for a list nobody points at.
                if (
                    searched or not advertises
                    or self._owned_list_has_focused_row(target)
                    or not self._submit_search_term(target)
                ):
                    break
                searched = True
                options = self._wait_for_real_dropdown_options(1800, target, term)
                if not options:
                    break
                print(
                    f"      [AUTOCOMPLETE] {field.label[:60]}: arama Enter ile "
                    f"çalıştırıldı; {len(options)} satır"
                )
            # A LIST THAT ANSWERED IS A VERDICT, NOT A ROUND.
            #
            # The spelling ladder exists for a widget that returns NOTHING --
            # a Turkish "İstanbul" where the ASCII spelling finds no row. A
            # widget that answered and simply does not hold the answer says the
            # same thing to every spelling: SuccessFactors' country box was
            # asked seven rows deep for Türkiye, Turkiye, Turkei, Turquie and
            # Turchia, each with an Enter into a live application form.
            if answered_lists >= 2:
                print(
                    f"      [AUTOCOMPLETE] {field.label[:60]}: liste cevap verdi "
                    "ama aranan satır yok; yazım denemeleri durduruldu"
                )
                break
        # EVERY SPELLING GOT AN ANSWER, NONE HELD THE ROW. The recovery loop
        # reads this and does not run the same ladder again (Greenhouse
        # School: three identical 8 s rounds for a school the list lacks).
        # WHAT THE WIDGET LOOKED LIKE when no spelling found the row: without
        # it Thermo Fisher's Nationality ("Turquie" left in the box) could not
        # be read back from the log.
        try:
            obs.event("autocomplete.exhausted", label=str(field.label or "")[:80], answer=str(answer)[:60],
                      terms=list(terms)[:6], tried=tried_terms, answered=searched_terms,
                      rows=[str(o)[:50] for o in (locals().get("options") or [])][:8],
                      html=str(target.evaluate(
                          "el => { let n = el; for (let i = 0; i < 4 && n.parentElement; i++) n = n.parentElement;"
                          " return n.outerHTML.slice(0, 5000); }", timeout=1500) or ""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "autocomplete.exhausted")
        if tried_terms and searched_terms >= tried_terms:
            self._search_verdict_keys.add(str(field.key or ""))
        return False
