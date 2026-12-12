from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

FieldKind = Literal[
    "text",
    "email",
    "tel",
    "url",
    "password",
    "textarea",
    "number",
    "date",
    "file",
    "select",
    "combobox",
    "radio",
    "checkbox",
    "checkbox_group",
]



@dataclass(slots=True)
class JobContext:
    job_id: str
    title: str = ""
    company: str = ""
    location: str = ""
    description: str = ""
    linkedin_url: str = ""
    external_url: str = ""
    ats_name: str = "generic"
    #: Set only when the advert page lists several hiring countries
    #: (country_pay.advert_pay_country); salary is priced there.
    pay_country: str = ""
    #: The location the applicant's LinkedIn search filtered on ("Canada").
    #: Last resort for the pay country, after the advert's own location.
    search_location: str = ""
    #: The posting's own address; a lost SuccessFactors Apply starts over here.
    posting_url: str = ""
    posting_reopened: bool = False
    #: Pay periods the form's own picker offers ("annual,hourly"); set by
    #: the fill loop. No "monthly" in it = the amount box is yearly.
    pay_periods_offered: str = ""

    @property
    def host(self) -> str:
        """External ATS scope; never fall back to the LinkedIn advert's host."""
        try:
            return urlsplit(self.external_url).hostname or ""
        except ValueError:
            return ""


@dataclass(slots=True)
class DetectedField:
    key: str
    fingerprint: str
    kind: FieldKind
    label: str
    options: list[str] = field(default_factory=list)
    required: bool = False
    value: str = ""
    valid: bool = True
    error: str = ""
    context_text: str = ""
    top: float = 0.0
    frame_url: str = ""
    #: The control's own DOM id / automation id, when it has one. Workday's
    #: split date sections are labelled only "Month" and "Year"; the id is the
    #: only thing that says whether they belong to the start or the end date.
    dom_id: str = ""
    #: An upload control's ``accept`` list, so the document can be chosen in a
    #: shape the site will take instead of being refused after the fact.
    accept: str = ""
    #: The control's OWN ``type`` attribute, as opposed to ``kind``, which is
    #: this engine's classification. Only the browser's native date picker
    #: accepts (and requires) an ISO value; a text box that merely LOOKS like a
    #: date must be given the format its label asks for. Code was already
    #: reading ``field.input_type`` for exactly that decision -- and it never
    #: existed, so every native date input was handed "01/15/2000" and refused.
    input_type: str = ""
    #: The control's own placeholder, e.g. a date's "MM/YYYY" format.
    placeholder: str = ""
    #: A native ``<select>`` still on its first option -- the state the page
    #: loads in, which is indistinguishable from "nothing chosen". Kept apart
    #: from ``value`` so a write receipt can still be compared against the live
    #: control; only the answered test consults it.
    default_selection: bool = False
    #: The control takes SEVERAL options (react-select ``--is-multi``, Workday
    #: ``multiselectInputContainer``, ``aria-multiselectable``, ``select[multiple]``).
    #: Its answer is every applicable option joined with ``||``; each one is a
    #: chip, and the field is verified chip by chip.
    multiple: bool = False
    #: "day" / "month" / "year" when this list is one part of a date the page
    #: splits across adjacent selects, read from its OPTIONS. The label is the
    #: whole date's ("Data di nascita"); only this says which piece it takes.
    date_part: str = ""
    #: A text box's character limit (``maxlength`` or the one it prints), set
    #: just before the model is asked so the answer is written to fit.
    max_chars: int = 0

    @property
    def answered(self) -> bool:
        value = " ".join(str(self.value or "").casefold().split())
        placeholders = {
            "",
            "select",
            "select an option",
            "välj ett värde",
            "valj ett varde",
            "select a value",
            "choose a value",
            "select one",
            "choose one",
            "please choose",
            "choose an option",
            "please select",
            "selecteer een optie",
            "kies een optie",
            "selecionar opcao",
            "selecione uma opcao",
            "selectionner une option",
            "choisir une option",
            "auswahlen",
            "bitte wahlen",
            "seleziona un opzione",
            "scegli un opzione",
            "seleccione una opcion",
            "bir secenek sec",
            "seciniz",
        }
        if value in placeholders:
            return False
        if self.kind == "number":
            try:
                float(value.replace(",", "."))
            except ValueError:
                # A numeric control containing non-numeric text is NOT safely
                # answered. Treat it as unresolved so recovery/validation can
                # handle the field instead of masking a classifier/answer bug.
                return False
        if self.kind == "checkbox":
            # An unchecked optional checkbox is a valid final state. Required
            # checkboxes must be checked to count as answered.
            return value in {"yes", "true", "1", "checked"} or not self.required
        if self.kind == "checkbox_group":
            return bool(value) or not self.required
        if self.kind in {"radio", "select", "combobox", "file"}:
            return bool(value)
        return bool(value) and self.valid


@dataclass(slots=True)
class AnswerRequest:
    label: str
    field_type: FieldKind
    options: list[str]
    required: bool
    context_text: str = ""


@dataclass(slots=True)
class SubmissionResult:
    status: str
    message: str = ""
    confirmation: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FileBundle:
    resume: Path
    cover_letter_text: Path
    cover_letter_file: Path | None
    rule: str
    detected_country: str


@dataclass(slots=True)
class ProgressSnapshot:
    url: str
    title: str
    body_hash: str
    field_count: int
    unanswered_required: int
    timestamp: float
    #: The visible text before the press (success text already there is no proof).
    text: str = ""
