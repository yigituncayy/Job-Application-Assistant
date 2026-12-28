from __future__ import annotations

from app import applicant

import re
from dataclasses import dataclass
from typing import Any, Callable

from playwright.sync_api import Locator, Page

from .answer_engine import (
    AnswerEngine,
    JobContext,
    ManualIntervention,
    Question,
    find_option,
    normalize_text,
)
from .database import Database
from . import obs


@dataclass(slots=True)
class DetectedField:
    key: str
    signature: str
    kind: str
    label: str
    options: list[str]
    required: bool
    value: str
    valid: bool
    error: str
    order: int

    @property
    def answered(self) -> bool:
        value = normalize_text(
            self.value
        )

        placeholders = {
            "select",
            "select an option",
            "select option",
            "please select",
            "choose an option",
            "selecteer een optie",
            "kies een optie",
            "selecionar opção",
            "selecione uma opção",
            "sélectionner une option",
            "choisir une option",
            "auswählen",
            "bitte wählen",
            "seleziona un opzione",
            "scegli un opzione",
            "seleccione una opción",
            "bir seçenek seç",
            "seçiniz",
        }

        if not value:
            return False

        if value in placeholders:
            return False

        # A live validation message means the site rejected what is in the box,
        # so the question is not answered however full it looks. Choice controls
        # keep their exemption below: LinkedIn leaves a stale red warning on
        # them for a moment after a real selection.
        if self.error and self.kind not in {"radio", "select", "combobox", "checkbox"}:
            return False

        # LinkedIn bazen seçim yapıldıktan sonra eski kırmızı uyarıyı
        # kısa süre DOM'da tutuyor. Radio/select gerçekten seçiliyse,
        # stale validation mesajı yüzünden aynı soruda bekleme.
        if self.kind in {
            "radio",
            "select",
            "combobox",
            "checkbox",
            "checklist",
        }:
            return True

        if self.kind == "number":
            try:
                float(
                    value.replace(
                        ",",
                        ".",
                    )
                )
            except ValueError:
                return False

        return self.valid




class QuestionFormRunner:
    """LinkedIn/Workable soru alanlarını DOM sırasıyla güvenli şekilde işler."""

    def __init__(
        self,
        *,
        page: Page,
        db: Database,
        answer_engine: AnswerEngine,
        root_provider: Callable[[], Locator | None],
        scroll_field: Callable[[Locator, str], None],
        mark_activity: Callable[[str], None],
        consent_detector: Callable[[str], bool],
    ) -> None:
        self.page = page
        self.db = db
        self.answer_engine = answer_engine
        self.root_provider = root_provider
        self.scroll_field = scroll_field
        self.mark_activity = mark_activity
        self.consent_detector = consent_detector

    def _log_form_snapshot(self, fields: list[DetectedField]) -> None:
        """Record the shape of the question panel once per distinct form.

        The widget kind is the part that matters when reading a failure later:
        a label alone does not say whether the site offered a radio group, a
        native select or a virtualised combobox, and those fail in completely
        different ways. Emitted once per fingerprint set, because `fill` calls
        `extract` on every one of its up-to-80 iterations.
        """
        try:
            shape = tuple(sorted(item.signature or item.key for item in fields))
            if shape == getattr(self, "_logged_form_shape", None):
                return
            self._logged_form_shape = shape
            described = [
                {
                    "key": item.key,
                    "kind": item.kind,
                    "label": item.label[:160],
                    "required": bool(item.required),
                    "option_count": len(item.options),
                    "options": [str(o) for o in item.options][:30],
                    "value": str(item.value or "")[:120],
                    "answered": bool(item.answered),
                    "valid": bool(item.valid),
                    "error": str(item.error or "")[:200],
                }
                for item in fields
            ]
            obs.event(
                "form.detected",
                field_count=len(described),
                required_count=sum(1 for d in described if d["required"]),
                unanswered_count=sum(1 for d in described if not d["answered"]),
                kinds=sorted({d["kind"] for d in described}),
                fields=described,
            )
        except Exception as _obs_exc:  # noqa: BLE001 - never break the fill loop
            obs.swallowed(_obs_exc, "_log_form_snapshot")

    def fill(self, root: Locator, job: JobContext, required_only: bool = False) -> None:
        ignored_optional: set[str] = set()
        renewed: set[str] = set()

        for question_no in range(1, 81):
            root = self.root_provider() or root
            fields = self.extract(root)
            self._log_form_snapshot(fields)
            incomplete = [
                field
                for field in fields
                if (not field.answered or (
                    self._written_for_another_job(field, job) and normalize_text(field.label) not in renewed))
                and field.signature not in ignored_optional
                and (field.required or not required_only)
            ]

            if not incomplete:
                missing = self.missing_required(root)
                if missing:
                    names = ", ".join(field.label or field.signature for field in missing)
                    raise ManualIntervention(
                        "Zorunlu sorular hâlâ boş veya geçersiz: " + names
                    )
                print("    Sorular tamamlandı ve doğrulandı.")
                return

            field = incomplete[0]
            renewed.add(normalize_text(field.label))
            if not field.label:
                if field.required:
                    raise ManualIntervention(
                        f"{question_no}. zorunlu sorunun metni okunamadı "
                        f"(alan={field.signature})"
                    )
                ignored_optional.add(field.signature)
                continue

            self.scroll_field(root, field.key)
            options = list(field.options)
            if field.kind == "combobox" and not options:
                options = self._read_combobox_options(root, field.key)

            print(f"      {question_no}. soru: {field.label}")
            if options:
                print("        Seçenekler: " + " | ".join(options))

            question = Question(
                label=field.label,
                field_type=field.kind,
                options=options,
                required=field.required,
            )

            obs.set_current(field=field.key or field.signature)
            if applicant.city() and _is_location_city_label(field.label):
                # Location(city) is an autocomplete, not a free-text/boolean question.
                # Always bypass stale learned DB values such as "skip"/"No".
                answer = f"{applicant.city()}, {applicant.home().name}".strip(", ")
                answer_source = "profile_location"
            elif field.kind == "checkbox" and self.consent_detector(field.label):
                answer = "Yes"
                answer_source = "consent_detector"
            else:
                with obs.timed(
                    "question.resolve",
                    warn_ms=2000,
                    label=field.label,
                    kind=field.kind,
                    required=field.required,
                    option_count=len(options),
                ) as measured:
                    answer = self.answer_engine.answer(question, job)
                    measured["resolved"] = answer is not None
                answer_source = "answer_engine"

            if answer is None:
                obs.event(
                    "question.unanswered",
                    level="WARNING",
                    label=field.label,
                    kind=field.kind,
                    required=field.required,
                    options=options[:20],
                )
                if field.required:
                    raise ManualIntervention(
                        f"Cevap üretilemeyen zorunlu soru: {field.label}"
                    )
                ignored_optional.add(field.signature)
                continue

            self._fill_and_verify(
                root=root,
                field=field,
                answer=answer,
                options=options,
            )

            normalized_label = normalize_text(field.label)
            self.db.save_application_answer(
                job.job_id,
                field.label,
                normalized_label,
                field.kind,
                answer,
            )
            obs.event(
                "question.answered",
                question_no=question_no,
                label=field.label,
                kind=field.kind,
                required=field.required,
                answer=answer,
                source=answer_source,
                options=options[:20],
            )
            print(f"      ✓ {field.label}: {answer}")
            self.mark_activity(f"soru cevaplandı: {field.label}")

        raise ManualIntervention("Bir başvuruda 80'den fazla cevaplanmamış alan bulundu")

    @staticmethod
    def _written_for_another_job(field: DetectedField, job: JobContext) -> bool:
        """LinkedIn fills these boxes with the text of the previous application.

        AmeriSave's cover letter box held "excited to apply ... at EUROPEAN
        DYNAMICS" (2026-12-28).
        """
        if not field.value.strip() or field.kind not in {"text", "textarea", "number"}:
            return False
        label = normalize_text(field.label)
        # A years box holds what an earlier form was told ("Jenkins 2"); the
        # record is asked again.
        if re.search(r"how many years|years of (?:work )?experience|quantos anos|cu[aá]ntos a[nñ]os|"
                     r"combien d|wie viele jahre|quanti anni|ka[cç] y[iı]l", label):
            return True
        if re.fullmatch(r"(?:headline|summary|profile summary)", label):
            return True
        if not re.search(r"cover letter|motivation|on yazi", label) or field.kind != "textarea":
            return False
        company = re.findall(r"\w{3,}", normalize_text(job.company or ""))
        return bool(company) and company[0] not in normalize_text(field.value)

    def has_stale_text(self, root: Locator, job: JobContext) -> bool:
        return any(self._written_for_another_job(field, job) for field in self.extract(root))

    def missing_required(self, root: Locator) -> list[DetectedField]:
        return [field for field in self.extract(root) if field.required and not field.answered]

    def _fill_and_verify(
        self,
        *,
        root: Locator,
        field: DetectedField,
        answer: str,
        options: list[str],
    ) -> None:
        last_error = ""
        current_field = field

        for attempt in range(2):
            current_root = self.root_provider() or root
            if attempt:
                refreshed = self.extract(current_root)
                matched = self._match_field(refreshed, field)
                if matched is None:
                    return
                current_field = matched
                self.scroll_field(current_root, current_field.key)

            try:
                self._fill_field(
                    root=current_root,
                    field=current_field,
                    answer=answer,
                    options=options or current_field.options,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                continue

            self.page.wait_for_timeout(
                260
            )
            verify_root = (
                self.root_provider()
                or current_root
            )
            refreshed = self.extract(
                verify_root
            )
            matched = self._match_field(
                refreshed,
                field,
            )

            if (
                matched is None
                or matched.answered
            ):
                return

            # React state geç güncellenebiliyor; bir kısa yeniden okuma.
            self.page.wait_for_timeout(
                220
            )
            verify_root = (
                self.root_provider()
                or verify_root
            )
            refreshed = self.extract(
                verify_root
            )
            matched = self._match_field(
                refreshed,
                field,
            )

            if (
                matched is None
                or matched.answered
            ):
                return

            last_error = (
                matched.error
                or "alan seçili/dolu görünmedi"
            )

        raise ManualIntervention(
            f"Sorunun cevabı form tarafından kabul edilmedi: {field.label}"
            + (f" — {last_error}" if last_error else "")
        )

    @staticmethod
    def _match_field(
        fields: list[DetectedField],
        original: DetectedField,
    ) -> DetectedField | None:
        exact = [field for field in fields if field.signature == original.signature]
        if exact:
            return exact[0]
        same_label = [
            field
            for field in fields
            if field.kind == original.kind
            and normalize_text(field.label) == normalize_text(original.label)
        ]
        return same_label[0] if same_label else None

    def extract(self, root: Locator) -> list[DetectedField]:
        with obs.timed("dom.extract_questions", warn_ms=250):
            rows = root.evaluate(_EXTRACT_FIELDS_JS)
        return [
            DetectedField(
                key=str(row.get("key") or ""),
                signature=str(row.get("signature") or ""),
                kind=str(row.get("kind") or "text"),
                label=str(row.get("label") or "").strip(),
                options=[str(item) for item in row.get("options", [])],
                required=bool(row.get("required")),
                value=str(row.get("value") or ""),
                valid=bool(row.get("valid", True)),
                error=str(row.get("error") or ""),
                order=int(row.get("order") or 0),
            )
            for row in (rows or [])
            if not row.get("skip")
        ]

    def _fill_field(
        self,
        *,
        root: Locator,
        field: DetectedField,
        answer: str,
        options: list[str],
    ) -> None:
        if field.kind == "radio":
            self._fill_radio(root, field, answer, options)
            return

        if field.kind == "checklist":
            wanted = {normalize_text(part) for part in answer.split("||") if part.strip()}
            for name in options or field.options:
                # React redraws the list after every tick and drops the marks.
                live_root = self.root_provider() or root
                live = self._match_field(self.extract(live_root), field) or field
                boxes = live_root.locator(f'[data-yaa-check-group="{live.key}"]')
                texts = boxes.evaluate_all("ns => ns.map(n => n.getAttribute('data-yaa-option-text') || '')")
                if name not in texts:
                    continue
                box = boxes.nth(texts.index(name))
                if box.is_checked() != (normalize_text(name) in wanted):
                    self._click_checkbox(box)
                    self.page.wait_for_timeout(250)
            return

        target = root.locator(f'[data-yaa-field="{field.key}"]').first
        if not target.count():
            raise RuntimeError(f"Form alanı bulunamadı: {field.label}")

        if applicant.city() and _is_location_city_label(field.label):
            self._fill_location_city(target)
            return

        if field.kind in {"text", "textarea"}:
            target.fill(answer)
            target.press("Tab")
            return

        if field.kind == "number":
            value = answer.strip().replace(",", ".")
            float(value)
            target.fill(value)
            target.press("Tab")
            return

        if field.kind == "select":
            choice = find_option(answer, options or field.options)
            if choice is None:
                raise RuntimeError(
                    f"Seçenek eşleşmedi: {answer}; seçenekler={options or field.options}"
                )
            target.select_option(label=choice)
            return

        if field.kind == "checkbox":
            yes = _boolean_value(answer) == "yes"
            try:
                checked = target.is_checked()
            except Exception:
                checked = target.get_attribute("aria-checked") == "true"
            if checked != yes:
                self._click_checkbox(target)
            return

        if field.kind == "combobox":
            self._fill_combobox(target, answer, options)
            return

        raise RuntimeError(f"Desteklenmeyen alan türü: {field.kind}")

    @staticmethod
    def _click_checkbox(target: Locator) -> None:
        try:
            target.click(force=True, timeout=3000)
        except Exception:  # a 0px input: its drawn label takes the click
            target.evaluate(
                "n => { const l = n.id && n.getRootNode().querySelector("
                "`label[for=\"${CSS.escape(n.id)}\"]`); (l || n).click(); }"
            )

    def _fill_radio(
        self,
        root: Locator,
        field: DetectedField,
        answer: str,
        options: list[str],
    ) -> None:
        available = (
            options
            or field.options
        )
        choice = find_option(
            answer,
            available,
        )

        if choice is None:
            raise RuntimeError(
                f"Radio eşleşmedi: {answer}; "
                f"seçenekler={available}"
            )

        result = root.evaluate(
            r"""
            (el, args) => {
                const {
                    fieldKey,
                    wanted,
                } = args;

                const clean = value =>
                    String(value || '')
                        .replace(/\s+/g, ' ')
                        .trim();

                const norm = value =>
                    clean(value)
                        .toLowerCase()
                        .normalize('NFKD')
                        .replace(
                            /[\u0300-\u036f]/g,
                            ''
                        );

                const booleanValue = value => {
                    const normalized =
                        norm(value);

                    if (
                        [
                            'yes',
                            'evet',
                            'ja',
                            'oui',
                            'si',
                            'sim',
                            'true',
                            '1'
                        ].includes(normalized)
                    ) {
                        return 'yes';
                    }

                    if (
                        [
                            'no',
                            'hayir',
                            'nee',
                            'nein',
                            'non',
                            'nao',
                            'false',
                            '0'
                        ].includes(normalized)
                    ) {
                        return 'no';
                    }

                    return '';
                };

                const radios = [
                    ...el.querySelectorAll(
                        `[data-yaa-radio-group="${CSS.escape(fieldKey)}"]`
                    )
                ];

                const wantedNorm =
                    norm(wanted);
                const wantedBool =
                    booleanValue(wanted);

                let selected = null;

                for (const radio of radios) {
                    const optionText = clean(
                        radio.getAttribute(
                            'data-yaa-option-text'
                        )
                        || radio.getAttribute(
                            'aria-label'
                        )
                        || radio.value
                        || radio.innerText
                    );

                    if (
                        norm(optionText)
                        === wantedNorm
                        || (
                            wantedBool
                            && booleanValue(
                                optionText
                            )
                            === wantedBool
                        )
                    ) {
                        selected = {
                            radio,
                            optionText,
                        };
                        break;
                    }
                }

                if (!selected) {
                    return {
                        ok: false,
                        selected: '',
                        options:
                            radios.map(
                                radio =>
                                    clean(
                                        radio.getAttribute(
                                            'data-yaa-option-text'
                                        )
                                        || radio.getAttribute(
                                            'aria-label'
                                        )
                                        || radio.value
                                        || radio.innerText
                                    )
                            ),
                    };
                }

                const radio =
                    selected.radio;

                let clickable = radio;

                if (radio.id) {
                    clickable =
                        document.querySelector(
                            `label[for="${CSS.escape(radio.id)}"]`
                        )
                        || radio;
                } else {
                    clickable =
                        radio.closest('label')
                        || radio;
                }

                // Önce gerçek kullanıcı click akışı.
                clickable.click();

                if (
                    radio.matches(
                        'input[type="radio"]'
                    )
                    && !radio.checked
                ) {
                    const descriptor =
                        Object.getOwnPropertyDescriptor(
                            HTMLInputElement.prototype,
                            'checked'
                        );

                    descriptor?.set?.call(
                        radio,
                        true
                    );

                    radio.dispatchEvent(
                        new Event(
                            'input',
                            {bubbles: true}
                        )
                    );
                    radio.dispatchEvent(
                        new Event(
                            'change',
                            {bubbles: true}
                        )
                    );
                }

                if (
                    radio.getAttribute('role')
                    === 'radio'
                    && radio.getAttribute(
                        'aria-checked'
                    )
                    !== 'true'
                ) {
                    radio.setAttribute(
                        'aria-checked',
                        'true'
                    );
                    radio.dispatchEvent(
                        new Event(
                            'change',
                            {bubbles: true}
                        )
                    );
                }

                radio.dispatchEvent(
                    new FocusEvent(
                        'blur',
                        {bubbles: true}
                    )
                );

                const checked =
                    radio.matches(
                        'input[type="radio"]'
                    )
                        ? Boolean(
                            radio.checked
                        )
                        : radio.getAttribute(
                            'aria-checked'
                        )
                        === 'true';

                return {
                    ok: checked,
                    selected:
                        selected.optionText,
                    options:
                        radios.map(
                            item =>
                                clean(
                                    item.getAttribute(
                                        'data-yaa-option-text'
                                    )
                                    || item.getAttribute(
                                        'aria-label'
                                    )
                                    || item.value
                                    || item.innerText
                                )
                        ),
                };
            }
            """,
            {
                "fieldKey": field.key,
                "wanted": choice,
            },
        )

        if not result.get("ok"):
            raise RuntimeError(
                f"Radio seçilemedi: {answer}; "
                f"seçenekler="
                f"{result.get('options', [])}"
            )

        self.page.wait_for_timeout(
            220
        )

    def _fill_location_city(self, target: Locator) -> None:
        """Fill LinkedIn/Workable Location (city) autocomplete reliably.

        The field is frequently rendered as a plain text input even though the
        backend requires choosing an autocomplete suggestion. A typed value
        alone therefore fails with "Please enter a valid answer".

        Strategy:
        1) type the applicant's city and wait for suggestions;
        2) click the best visible city + country option;
        3) fall back to keyboard ArrowDown+Enter for portal-based typeaheads;
        4) retry with alternate query spellings;
        5) verify the field contains the city and is not aria-invalid.
        """
        own_city = normalize_text(applicant.city())
        queries = tuple(dict.fromkeys((
            *applicant.city_spellings(),
            applicant.home_place(),
            f"{applicant.city()}, {applicant.home().name}".strip(", "),
        )))

        try:
            target.scroll_into_view_if_needed(timeout=2_500)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_fill_location_city")

        last_value = ""
        last_error = ""

        for query in queries:
            try:
                target.click(force=True, timeout=3_000)
                try:
                    target.press("Control+A")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_fill_location_city")
                target.fill(query, timeout=3_000)
                self.page.wait_for_timeout(650)

                rows = self._visible_location_options()
                selected = False
                for locator, text in rows:
                    normalized = normalize_text(text)
                    if own_city not in normalized:
                        continue
                    # Prefer a country-qualified city option when possible.
                    if applicant.home().named_in(text):
                        locator.click(force=True, timeout=3_000)
                        selected = True
                        break

                if not selected:
                    for locator, text in rows:
                        if own_city in normalize_text(text):
                            locator.click(force=True, timeout=3_000)
                            selected = True
                            break

                if not selected:
                    # Workable/LinkedIn may render the dropdown in a portal that
                    # does not use standard option selectors. Keyboard selection
                    # is the most reliable fallback for those typeaheads.
                    try:
                        target.press("ArrowDown")
                        self.page.wait_for_timeout(120)
                        target.press("Enter")
                        selected = True
                    except Exception as exc:  # noqa: BLE001
                        last_error = str(exc)

                self.page.wait_for_timeout(450)
                try:
                    value = str(target.input_value(timeout=2_000) or "")
                except Exception:
                    value = str(
                        target.get_attribute("value")
                        or target.get_attribute("aria-valuetext")
                        or ""
                    )
                last_value = value

                aria_invalid = str(target.get_attribute("aria-invalid") or "").casefold()
                if own_city in normalize_text(value) and aria_invalid != "true":
                    return

                # Some widgets update validation only after blur.
                try:
                    target.press("Tab")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_fill_location_city")
                self.page.wait_for_timeout(300)
                aria_invalid = str(target.get_attribute("aria-invalid") or "").casefold()
                try:
                    value = str(target.input_value(timeout=1_500) or value)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_fill_location_city")
                last_value = value
                if own_city in normalize_text(value) and aria_invalid != "true":
                    return
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)

        raise RuntimeError(
            "Location (city) autocomplete seçilemedi"
            + (f"; son değer={last_value!r}" if last_value else "")
            + (f"; hata={last_error}" if last_error else "")
        )

    def _visible_location_options(self) -> list[tuple[Locator, str]]:
        """Return visible autocomplete candidates from page-level portals."""
        selectors = (
            '[role="option"], '
            '[role="listbox"] li, '
            '[data-test-listbox-option], '
            '.basic-typeahead__selectable, '
            '.artdeco-typeahead__result, '
            '[class*="typeahead"] [role="option"], '
            '[class*="autocomplete"] [role="option"], '
            '[class*="autocomplete"] li, '
            '[class*="suggestion"]'
        )
        items = self.page.locator(selectors)
        rows: list[tuple[Locator, str]] = []
        seen: set[str] = set()

        count = min(items.count(), 80)
        for index in range(count):
            item = items.nth(index)
            try:
                if not item.is_visible():
                    continue
                if item.get_attribute("aria-disabled") == "true":
                    continue
                text = re.sub(r"\s+", " ", item.inner_text()).strip()
                normalized = normalize_text(text)
                if (
                    not text
                    or normalized in seen
                    or _is_placeholder(text)
                    or normalize_text(applicant.city()) not in normalized
                ):
                    continue
                seen.add(normalized)
                rows.append((item, text))
            except Exception:
                continue

        # Country-qualified values first.
        rows.sort(
            key=lambda row: (
                0
                if applicant.home().named_in(row[1])
                else 1,
                len(row[1]),
            )
        )
        return rows

    def _read_combobox_options(self, root: Locator, key: str) -> list[str]:
        target = root.locator(f'[data-yaa-field="{key}"]').first
        target.click(force=True)
        self.page.wait_for_timeout(250)
        options = self._visible_option_rows()
        try:
            self.page.keyboard.press("Escape")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_read_combobox_options")
        return [text for _, text in options]

    def _fill_combobox(
        self,
        target: Locator,
        answer: str,
        options: list[str],
    ) -> None:
        target.click(force=True)
        self.page.wait_for_timeout(250)
        rows = self._visible_option_rows()
        available = [text for _, text in rows] or options
        choice = find_option(answer, available)
        if choice is None:
            try:
                self.page.keyboard.press("Escape")
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_fill_combobox")
            raise RuntimeError(f"Dropdown eşleşmedi: {answer}; seçenekler={available}")

        for locator, text in rows:
            if normalize_text(text) == normalize_text(choice):
                locator.click(force=True)
                return
        raise RuntimeError(f"Dropdown seçeneği tıklanamadı: {choice}")

    def _visible_option_rows(self) -> list[tuple[Locator, str]]:
        items = self.page.locator(
            '[role="option"], [role="listbox"] li, [data-test-listbox-option]'
        )
        rows: list[tuple[Locator, str]] = []
        for index in range(items.count()):
            item = items.nth(index)
            try:
                if not item.is_visible() or item.get_attribute("aria-disabled") == "true":
                    continue
                text = re.sub(r"\s+", " ", item.inner_text()).strip()
                if text and not _is_placeholder(text):
                    rows.append((item, text))
            except Exception:
                continue
        return rows


def _is_location_city_label(value: str) -> bool:
    normalized = normalize_text(value)
    # Labels are sometimes duplicated by Workable:
    # "Location (city) Location (city)".
    compact = re.sub(r"[^a-z0-9]+", " ", normalized).strip()
    if not compact:
        return False
    return (
        "location city" in compact
        or compact == "city"
        or compact.startswith("city ")
        or compact.endswith(" city")
        or "şehir" in value.casefold()
        or "sehir" in compact
    )


def _boolean_value(value: str) -> str:
    normalized = normalize_text(value)
    yes = {"yes", "evet", "ja", "oui", "si", "sí", "sì", "sim", "true", "1"}
    no = {"no", "hayir", "hayır", "nee", "nein", "non", "não", "nao", "false", "0"}
    if normalized in yes:
        return "yes"
    if normalized in no:
        return "no"
    return ""


def _is_placeholder(value: str) -> bool:
    normalized = normalize_text(value)
    return normalized in {
        "select",
        "select an option",
        "please select",
        "choose an option",
        "selecteer een optie",
        "kies een optie",
        "selecionar opção",
        "selecione uma opção",
        "sélectionner une option",
        "choisir une option",
        "auswählen",
        "bitte wählen",
        "seleziona un opzione",
        "scegli un opzione",
        "seleccione una opción",
        "bir seçenek seç",
        "seçiniz",
    }


_EXTRACT_FIELDS_JS = r"""
root => {
    const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
    const norm = value => clean(value).toLowerCase();
    const visible = node => {
        if (!node) return false;
        const style = getComputedStyle(node);
        const rect = node.getBoundingClientRect();
        return style.display !== 'none'
            && style.visibility !== 'hidden'
            && rect.width > 0
            && rect.height > 0;
    };
    const placeholderRx = /^(select|choose|please select|selecteer|kies|selecionar|selecione|sélectionner|choisir|auswählen|bitte wählen|seleziona|scegli|seleccione|elegir|bir seçenek seç|seçiniz|select an option|selecionar opção|selecteer een optie)$/i;
    const followRx = /(follow .* to stay up to date|follow company|stay up to date with their page|takip et|suivre .* page|folgen|segui .* pagina|volgen)/i;
    // LinkedIn Premium "Mark job as a top choice": an upsell toggle, not a
    // screening question. Left untouched; the step is passed with Next.
    const topChoiceRx = /top choice|top-choice/i;
    const resumeRx = /\.pdf\b/i;
    const numericRx = /(number|numeric|decimal|digit|número|numero|numérico|numerico|nombre|chiffre|zahl|getal|cijfer)/i;

    root.querySelectorAll('[data-yaa-field],[data-yaa-radio-group]').forEach(node => {
        node.removeAttribute('data-yaa-field');
        node.removeAttribute('data-yaa-radio-group');
        node.removeAttribute('data-yaa-option-text');
    });

    const allNodes = [...root.querySelectorAll('*')];
    const orderMap = new Map(allNodes.map((node, index) => [node, index]));
    let keyCounter = 0;
    const nextKey = prefix => `${prefix}${keyCounter++}`;

    const containerFor = node => node.closest(
        'fieldset,[role="radiogroup"],.fb-dash-form-element,'
        + '.jobs-easy-apply-form-section__grouping,[data-test-form-element],'
        + '[class*="form-element"],[class*="question"]'
    ) || node.parentElement;

    const directLabel = (node, container, optionLabels = []) => {
        const ignored = new Set(optionLabels.map(norm));
        const values = [];
        const push = value => {
            const text = clean(value).replace(/\s+required\s*$/i, '').replace(/\s*\*\s*$/, '').trim();
            if (!text || ignored.has(norm(text)) || placeholderRx.test(text)) return;
            if (!values.some(item => norm(item) === norm(text))) values.push(text);
        };

        if (node.id) {
            const label = root.querySelector(`label[for="${CSS.escape(node.id)}"]`);
            if (label) push(label.innerText);
        }
        const ids = clean(node.getAttribute('aria-labelledby')).split(' ').filter(Boolean);
        ids.forEach(id => push(document.getElementById(id)?.innerText));
        push(node.getAttribute('aria-label'));
        push(container?.querySelector(':scope > legend')?.innerText);
        push(container?.querySelector('.fb-dash-form-element__label')?.innerText);
        push(container?.querySelector('.jobs-easy-apply-form-element__label')?.innerText);
        push(container?.querySelector('[data-test-form-element-label]')?.innerText);

        if (!values.length) {
            let anchor = container;
            for (let level = 0; anchor && level < 4; level++, anchor = anchor.parentElement) {
                let sibling = anchor.previousElementSibling;
                for (let step = 0; sibling && step < 4; step++, sibling = sibling.previousElementSibling) {
                    push(sibling.innerText);
                    if (values.length) break;
                }
                if (values.length) break;
            }
        }

        if (!values.length && container) {
            for (const child of container.children) {
                if (child.querySelector('input,select,textarea,[role="radio"],[role="combobox"]')) continue;
                push(child.innerText);
                if (values.length) break;
            }
        }

        const question = values.find(value => value.includes('?'));
        return question || values[0] || '';
    };

    const errorFor = container => {
        if (!container) return '';
        const messages = [];
        for (const selector of ['[role="alert"]','.artdeco-inline-feedback--error','.fb-dash-form-element__error','[class*="error"]']) {
            for (const node of container.querySelectorAll(selector)) {
                if (!visible(node)) continue;
                const text = clean(node.innerText);
                if (text && !messages.includes(text)) messages.push(text);
            }
        }
        return clean(messages.join(' '));
    };

    const optionText = radio => {
        if (radio.id) {
            const label = document.querySelector(`label[for="${CSS.escape(radio.id)}"]`);
            if (label && clean(label.innerText)) return clean(label.innerText);
        }
        // 2026-09 div[role=radio]: aria-label is the QUESTION, the option is
        // its own <p> ("Yes"). Reading aria-label first made both options the
        // question text and the AI "chose" the first row: "Do you live in
        // Athens, Greece?" went out as Yes. Own text wins; aria-label only
        // for a textless wrapper (the CV card: aria-label="<file>.pdf").
        if (!radio.matches('input')) {
            return clean(radio.innerText) || clean(radio.getAttribute('aria-label')) || clean(radio.value);
        }
        // 2026-12: a native input whose aria-label is the QUESTION, the same on
        // every radio of the group; the option ("Yes") is a <p> beside it.
        // The largest box that holds only this radio is its row.
        const aria = clean(radio.getAttribute('aria-label'));
        const group = radio.closest('[role="radiogroup"],fieldset');
        const twins = aria && group
            ? [...group.querySelectorAll('input[type="radio"]')].filter(r => clean(r.getAttribute('aria-label')) === aria)
            : [];
        if (twins.length > 1) {
            let row = radio;
            while (row.parentElement && row.parentElement !== group
                && row.parentElement.querySelectorAll('input[type="radio"]').length === 1) row = row.parentElement;
            const own = clean(row.innerText);
            if (own) return own;
        }
        return clean(aria || radio.closest('label')?.innerText || radio.innerText || radio.value);
    };

    const commonAncestor = nodes => {
        if (!nodes.length) return null;
        let candidate = nodes[0];
        while (candidate && !nodes.every(node => candidate.contains(node))) {
            candidate = candidate.parentElement;
        }
        return candidate;
    };

    const rows = [];
    // 2026-09 modal: a div[role=radio|checkbox][aria-checked] wraps a 0px
    // native input with an EMPTY label; the option text is the div's own <p>.
    // The wrapper is the control; the native input inside it is not a second
    // option (Yes/No groups came out as two copies of the question).
    const wrapped = n => n.matches('input') && n.parentElement?.closest('[role="radio"],[role="checkbox"]');
    const radios = [...root.querySelectorAll('input[type="radio"],[role="radio"]')].filter(n => !wrapped(n));
    const groups = new Map();
    const objectIds = new WeakMap();
    let objectCounter = 0;
    const objectKey = node => {
        if (!objectIds.has(node)) objectIds.set(node, `obj${objectCounter++}`);
        return objectIds.get(node);
    };

    for (const radio of radios) {
        const name = clean(radio.getAttribute('name'));
        const groupNode = radio.closest('[role="radiogroup"],fieldset');
        const fallback = containerFor(radio);
        const token = name ? `name:${name}` : `node:${objectKey(groupNode || fallback)}`;
        if (!groups.has(token)) groups.set(token, []);
        groups.get(token).push(radio);
    }

    for (const [token, groupRadios] of groups.entries()) {
        const options = groupRadios.map(optionText).filter(Boolean);
        const first = groupRadios[0];
        const fieldContainer = containerFor(first);
        const groupContainer = first.closest('[role="radiogroup"],fieldset')
            || commonAncestor(groupRadios)
            || fieldContainer;
        const fullText = clean(groupContainer?.innerText || fieldContainer?.innerText || '');
        if (resumeRx.test(fullText) || options.some(option => resumeRx.test(option))) continue;

        const label = directLabel(
            groupContainer || first,
            groupContainer || fieldContainer,
            options
        );
        const required = groupRadios.some(radio => radio.required || radio.getAttribute('aria-required') === 'true')
            || groupContainer?.getAttribute('aria-required') === 'true'
            || /\*\s*$/.test(clean(label))
            || /\*\s*$/.test(clean(first.closest('[componentkey^="easyApplyFieldFocus"]')?.querySelector('p,label,legend')?.innerText));
        const selected = groupRadios.find(radio => radio.matches('input') ? Boolean(radio.checked) : radio.getAttribute('aria-checked') === 'true');
        const error = errorFor(groupContainer || fieldContainer);
        const key = nextKey('r');
        groupRadios.forEach(radio => {
            radio.setAttribute('data-yaa-radio-group', key);
            radio.setAttribute('data-yaa-option-text', optionText(radio));
        });
        const stable = clean(first.getAttribute('name') || groupContainer?.id || label || token);
        rows.push({
            key,
            signature: `radio:${norm(stable)}:${options.map(norm).join('|')}`,
            kind: 'radio',
            label,
            options,
            required,
            value: selected ? optionText(selected) : '',
            valid: !required || Boolean(selected),
            error,
            order: Math.min(...groupRadios.map(radio => orderMap.get(radio) ?? 999999)),
            skip: false
        });
    }

    const handledRadioSet = new Set(radios);

    // "Select all that apply": the boxes of one fieldset are one question and
    // its rows. Read one by one, each box took the heading as its own label.
    root.querySelectorAll('[data-yaa-check-group]').forEach(n => n.removeAttribute('data-yaa-check-group'));
    for (const set of root.querySelectorAll('fieldset,[role="group"]')) {
        const boxes = [...set.querySelectorAll('input[type="checkbox"]')].filter(b => !handledRadioSet.has(b));
        if (boxes.length < 2 || set.querySelector('fieldset,select,textarea,input[type="text"]')) continue;
        const names = boxes.map(box => {
            const own = box.id && clean(root.querySelector(`label[for="${CSS.escape(box.id)}"]`)?.innerText);
            if (own) return own;
            let row = box;
            while (row.parentElement && row.parentElement !== set
                && row.parentElement.querySelectorAll('input[type="checkbox"]').length === 1) row = row.parentElement;
            return clean(row.innerText) || clean(box.getAttribute('aria-label'));
        });
        if (names.some(n => !n) || new Set(names.map(norm)).size !== names.length) continue;
        const key = nextKey('m');
        const label = directLabel(set, set, names);
        const block = set.closest('[componentkey^="easyApplyFieldFocus"]');
        const picked = names.filter((_, i) => boxes[i].checked);
        boxes.forEach((box, i) => {
            handledRadioSet.add(box);
            box.setAttribute('data-yaa-check-group', key);
            box.setAttribute('data-yaa-option-text', names[i]);
        });
        boxes[0].setAttribute('data-yaa-field', key);
        rows.push({
            key,
            signature: `checklist:${norm(label)}:${names.map(norm).join('|')}`,
            kind: 'checklist',
            label,
            options: names,
            required: boxes.some(b => b.required || b.getAttribute('aria-required') === 'true')
                || set.getAttribute('aria-required') === 'true'
                || /\*\s*$/.test(clean(block?.querySelector('p,label,legend')?.innerText)),
            value: picked.join('||'),
            valid: picked.length > 0,
            error: errorFor(set),
            order: orderMap.get(boxes[0]) ?? 999999,
            skip: false
        });
    }
    for (const node of root.querySelectorAll('input,textarea,select,[role="combobox"],[role="checkbox"]')) {
        const type = norm(node.getAttribute('type'));
        const role = norm(node.getAttribute('role'));
        if (handledRadioSet.has(node) || wrapped(node)) continue;
        if (['hidden','file','submit','radio'].includes(type)) continue;
        if (type === 'button' && role !== 'combobox') continue;
        // A consent box may be a native input drawn by its neighbour (0px or
        // transparent): required, on screen, and never read (Workable, 2026-12-28).
        const painted = type === 'checkbox'
            && [node.closest('label'), node.id && root.querySelector(`label[for="${CSS.escape(node.id)}"]`),
                node.parentElement, node.closest('fieldset')].some(visible);
        if (!visible(node) && !painted) continue;

        const container = containerFor(node);
        const containerText = clean(container?.innerText || '');
        if (type === 'checkbox' && followRx.test(containerText)) continue;
        if ((type === 'checkbox' || role === 'switch' || role === 'checkbox')
            && topChoiceRx.test(containerText)) continue;
        if (resumeRx.test(containerText) && type !== 'checkbox') continue;

        const error = errorFor(container);
        const inputMode = norm(node.getAttribute('inputmode'));
        let kind = 'text';
        if (node.tagName === 'TEXTAREA') kind = 'textarea';
        else if (node.tagName === 'SELECT') kind = 'select';
        else if (role === 'combobox') kind = 'combobox';
        else if (type === 'checkbox' || role === 'checkbox') kind = 'checkbox';
        else if (type === 'number' || ['numeric','decimal'].includes(inputMode) || node.hasAttribute('step') || node.hasAttribute('min') || node.hasAttribute('max') || numericRx.test(error)) kind = 'number';

        let options = [];
        let value = '';
        if (kind === 'select') {
            const optionRows = [...node.options].map(option => ({
                text: clean(option.text),
                value: clean(option.value),
                selected: Boolean(option.selected),
                disabled: Boolean(option.disabled)
            }));
            options = optionRows.filter(option => option.text && option.value && !option.disabled && !placeholderRx.test(option.text)).map(option => option.text);
            const selected = optionRows.find(option => option.selected);
            value = selected && selected.value && !selected.disabled && !placeholderRx.test(selected.text) ? selected.text : '';
        } else if (kind === 'checkbox') {
            value = (node.matches('input') ? node.checked : node.getAttribute('aria-checked') === 'true') ? 'Yes' : '';
        } else if (kind === 'combobox') {
            const displayed = clean(node.getAttribute('aria-valuetext') || node.getAttribute('data-value') || node.value || node.innerText);
            value = placeholderRx.test(displayed) ? '' : displayed;
        } else {
            value = clean(node.value);
        }

        let label = directLabel(node, container, options);
        // A checkbox named only "Confirmed" / "I agree" carries its question
        // in the block above it. Alone, the label reached the AI as the whole
        // question ("Confirmed") and two such boxes looked like one field.
        if (kind === 'checkbox' && label && !label.includes('?') && label.split(/\s+/).length <= 3) {
            for (let a = node.parentElement, i = 0; a && a !== root && i < 6; a = a.parentElement, i++) {
                if ([...a.querySelectorAll('input,select,textarea')].some(x => x.type !== 'checkbox')) break;
                const legend = a.matches('fieldset') ? clean(a.querySelector('legend')?.innerText) : '';
                const context = clean((legend || clean(a.innerText)).replace(label, ''));
                if (context.length > 8) { label = `${context.slice(0, 300)} — ${label}`; break; }
            }
        }
        // The new modal marks "required" only with the "*" of the field's
        // own heading, which directLabel strips.
        const block = node.closest('[componentkey^="easyApplyFieldFocus"]');
        const starred = Boolean(block) && /\*\s*$/.test(clean(block.querySelector('p,label,legend')?.innerText));
        const required = Boolean(node.required) || node.getAttribute('aria-required') === 'true' || /\*\s*$/.test(clean(label)) || starred;
        let valid = node.getAttribute('aria-invalid') !== 'true';
        try { if (typeof node.checkValidity === 'function') valid = valid && node.checkValidity(); } catch (_) {}
        if (error) valid = false;

        const key = nextKey('f');
        node.setAttribute('data-yaa-field', key);
        const stable = clean(node.getAttribute('name') || node.id || label || key);
        rows.push({
            key,
            signature: `${kind}:${norm(stable)}:${options.map(norm).join('|')}`,
            kind,
            label,
            options,
            required,
            value,
            valid,
            error,
            order: orderMap.get(node) ?? 999999,
            skip: false
        });
    }

    rows.sort((a, b) => a.order - b.order);
    return rows;
}
"""
