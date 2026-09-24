"""Repeated history rows read from the page's own structure.

Experience, education and language sections are the same shape everywhere:
N sibling boxes whose controls carry the same labels ("#1 Position /
Arbeitgeber / Startdatum / Enddatum", "#2 ..."). The old resolvers counted
same-INTENT fields to find the row, so they failed whenever the classifier
missed a label in the page's language: ALPLA's German "Startdatum" read as
the applicant's start date (today), all three employment boxes were given
NORTHWIND and the model invented end dates.

Here the row comes from the DOM (which sibling box the control sits in), the
section kind from the labels in that box and the heading above it, and the
field's role from its own label in any of the languages these forms use.
Row N takes profile row N. A row the record has no entry for is left blank
on purpose; nothing is invented to fill it.
"""
from __future__ import annotations

import re
from typing import Any

from .... import obs
from ..ai.form_agent_v2 import language_level_option
from ..models import DetectedField
from ..utils import find_option
from ..utils import normalize_text
from .common import _format_history_date_for_field
from .constants import FormEngineConstants


_REPEAT_ROWS_JS = r"""
() => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const all = sel => (window.__EAA && window.__EAA.deepQueryAll)
    ? window.__EAA.deepQueryAll(sel) : [...document.querySelectorAll(sel)];
  const labelOf = el => {
    let text = '';
    if (el.id) {
      const root = el.getRootNode?.() || document;
      text = root.querySelector?.(`label[for="${CSS.escape(el.id)}"]`)?.innerText || '';
    }
    if (!text) {
      text = el.getAttribute('aria-label') || el.closest('label')?.innerText
        || el.getAttribute('placeholder') || el.getAttribute('name') || '';
    }
    return clean(text).toLowerCase().replace(/[0-9#*:_\[\]().-]+/g, ' ').replace(/\s+/g, ' ').trim();
  };
  const controlsIn = box => [...box.querySelectorAll('[data-eaa-field]')];
  const sigCache = new Map();
  const sig = box => {
    if (!sigCache.has(box)) {
      sigCache.set(box, controlsIn(box).map(labelOf).filter(Boolean).sort().join('|'));
    }
    return sigCache.get(box);
  };
  const headingFor = box => {
    let node = box;
    for (let depth = 0; node && depth < 6; depth += 1, node = node.parentElement) {
      const legend = node.matches?.('fieldset') ? node.querySelector(':scope > legend') : null;
      const text = clean(legend?.innerText);
      if (text && !/^#?\s*\d+$/.test(text)) return text.slice(0, 120);
      let prev = node.previousElementSibling;
      for (let hops = 0; prev && hops < 3; hops += 1, prev = prev.previousElementSibling) {
        const heading = prev.matches?.('h1,h2,h3,h4,h5,legend,[role="heading"]')
          ? prev : prev.querySelector?.('h1,h2,h3,h4,h5,[role="heading"]');
        const said = clean(heading?.innerText);
        if (said) return said.slice(0, 120);
      }
    }
    return '';
  };
  const out = {};
  let groupSeq = 0;
  for (const el of all('[data-eaa-field]')) {
    const key = el.getAttribute('data-eaa-field');
    let node = el;
    for (let depth = 0; depth < 10 && node && node.parentElement; depth += 1) {
      const parent = node.parentElement;
      const mine = sig(node);
      if (mine) {
        const peers = [...parent.children].filter(child =>
          child.tagName === node.tagName && sig(child) === mine
        );
        if (peers.length >= 2) {
          if (!parent.hasAttribute('data-eaa-repeat-group')) {
            groupSeq += 1;
            parent.setAttribute('data-eaa-repeat-group', String(groupSeq));
          }
          const own = controlsIn(node).map(c => ({key: c.getAttribute('data-eaa-field'), label: labelOf(c)}));
          out[key] = {
            group: parent.getAttribute('data-eaa-repeat-group'),
            row: peers.indexOf(node),
            rows: peers.length,
            signature: mine,
            heading: headingFor(parent),
            row_labels: own.map(item => item.label),
          };
          break;
        }
      }
      node = parent;
    }
  }
  document.querySelectorAll('[data-eaa-repeat-group]').forEach(n => n.removeAttribute('data-eaa-repeat-group'));
  return out;
}
"""


def _words(*items: str) -> tuple[str, ...]:
    return tuple(normalize_text(item) for item in items)


#: What a SECTION is, read from the labels in one row and the heading above.
_SECTION_WORDS: dict[str, tuple[str, ...]] = {
    "work_experience": _words(
        "employer", "company", "arbeitgeber", "firma", "unternehmen", "organisation",
        "organization", "werkgever", "bedrijf", "empresa", "entreprise", "employeur",
        "azienda", "isveren", "sirket", "job title", "position", "work experience",
        "employment", "work history", "berufserfahrung", "anstellung", "beschaftigung",
        "werkervaring", "experiencia laboral", "experience professionnelle", "is deneyimi",
    ),
    "education": _words(
        "institution", "school", "university", "universitat", "hochschule", "schule",
        "college", "degree", "abschluss", "grad", "ausbildung", "bildung", "education",
        "opleiding", "onderwijs", "educacion", "formation", "egitim", "universite",
        "field of study", "studienfach", "studiengang",
    ),
    "language": _words(
        "language", "languages", "sprache", "sprachen", "taal", "talen", "idioma",
        "idiomas", "langue", "langues", "lingua", "lingue", "dil", "diller",
    ),
}

#: A control's ROLE inside its row, by its own label. Dates first: "Startdatum"
#: must not be read as anything else in the row.
_ROLE_WORDS: dict[str, dict[str, tuple[str, ...]]] = {
    "common": {
        "start_date": _words(
            "start", "from", "von", "beginn", "begin", "anfang", "startdatum", "van",
            "desde", "inicio", "debut", "baslangic", "since", "seit",
        ),
        "end_date": _words(
            "end", "to", "bis", "ende", "enddatum", "tot", "hasta", "fin", "bitis",
            "until", "graduation", "abschlussdatum",
        ),
        "is_current": _words(
            "current", "currently", "present", "aktuell", "derzeit", "huidig", "actual",
            "actuel", "halen",
        ),
        "location": _words(
            "location", "ort", "city", "stadt", "standort", "plaats", "ubicacion",
            "lieu", "konum", "sehir", "country", "land",
        ),
        "description": _words(
            "description", "beschreibung", "tasks", "aufgaben", "responsibilities",
            "tatigkeit", "omschrijving", "descripcion", "aciklama", "summary",
        ),
    },
    "work_experience": {
        "company": _words(
            "employer", "company", "arbeitgeber", "firma", "unternehmen", "organisation",
            "organization", "werkgever", "bedrijf", "empresa", "entreprise", "employeur",
            "azienda", "isveren", "sirket",
        ),
        "job_title": _words(
            "position", "job title", "title", "role", "rolle", "funktion", "titel",
            "stelle", "berufsbezeichnung", "functie", "puesto", "cargo", "poste",
            "pozisyon", "unvan", "jobtitel",
        ),
    },
    "education": {
        "major": _words(
            "field of study", "major", "studienfach", "fachrichtung", "subject",
            "studiengang", "richting", "carrera", "bolum", "specialisation",
            "specialization", "discipline",
        ),
        "degree": _words(
            "degree", "grad", "abschluss", "qualification", "diploma", "titel",
            "graad", "titulo", "diplome", "derece",
        ),
        "school": _words(
            "institution", "school", "university", "universitat", "hochschule",
            "schule", "college", "einrichtung", "instelling", "universidad", "ecole",
            "universite", "okul", "institute",
        ),
    },
    "language": {
        "level": _words(
            "level", "niveau", "proficiency", "kenntnis", "kenntnisse", "stufe",
            "beherrschung", "nivel", "seviye", "fluency", "competence",
        ),
        "language": _words(
            "language", "sprache", "taal", "idioma", "langue", "lingua", "dil",
        ),
    },
}


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Word-start match; a short word ("to", "bis", "ort") must be whole."""
    for word in words:
        if not word:
            continue
        tail = r"(?!\w)" if len(word) <= 3 else ""
        if re.search(rf"(?<!\w){re.escape(word)}{tail}", text):
            return True
    return False


class RepeatRowsMixin(FormEngineConstants):
    def _repeat_row_map(self) -> dict[str, dict[str, Any]]:
        """{field key: its row} for every control inside a repeated sibling box."""
        signature = getattr(self, "_last_dom_signature", None)
        cached = getattr(self, "_repeat_row_cache", None)
        if cached and cached[0] == signature and signature is not None:
            return cached[1]
        try:
            rows = dict(self._scope.evaluate(_REPEAT_ROWS_JS) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_repeat_row_map")
            rows = {}
        self._repeat_row_cache = (signature, rows)
        return rows

    @staticmethod
    def _repeat_section_kind(info: dict[str, Any]) -> str:
        labels = normalize_text(" ".join(info.get("row_labels") or []))
        heading = normalize_text(str(info.get("heading") or ""))
        # A row that has an employer is employment whatever the heading says;
        # a row that has an institution is education.
        for kind in ("work_experience", "education"):
            if _has_word(labels, _ROLE_WORDS[kind][
                "company" if kind == "work_experience" else "school"
            ]):
                return kind
        if _has_word(labels, _SECTION_WORDS["language"]):
            return "language"
        for kind in ("work_experience", "education", "language"):
            if _has_word(heading, _SECTION_WORDS[kind]):
                return kind
        return ""

    @staticmethod
    def _repeat_field_role(kind: str, field: DetectedField) -> str:
        label = normalize_text(field.label)
        if not label:
            return ""
        specific = _ROLE_WORDS.get(kind, {})
        if kind == "language":
            for role in ("level", "language"):
                if _has_word(label, specific[role]):
                    return role
            return ""
        for role in ("start_date", "end_date", "is_current"):
            if _has_word(label, _ROLE_WORDS["common"][role]):
                return role
        for role, words in specific.items():
            if _has_word(label, words):
                return role
        for role in ("location", "description"):
            if _has_word(label, _ROLE_WORDS["common"][role]):
                return role
        return ""

    def _repeat_row_answer(self, field: DetectedField) -> tuple[str, str] | None:
        """("answer", value), ("blank", "") for a row past the record, or None."""
        info = self._repeat_row_map().get(str(field.key or ""))
        if not info:
            return None
        kind = self._repeat_section_kind(info)
        if not kind:
            return None
        role = self._repeat_field_role(kind, field)
        if not role:
            return None
        row = int(info.get("row") or 0)
        if kind == "language":
            records = list(self._preferred_language_rows() or [])
        else:
            records = [
                item for item in list((dict(getattr(self, "profile_data", {}) or {})).get(kind) or [])
                if isinstance(item, dict)
            ]
        if row >= len(records):
            return ("blank", "")
        if kind == "language":
            language, level, cefr = records[row]
            if role == "language":
                if field.options:
                    for candidate in self._language_option_aliases(language):
                        choice = find_option(candidate, field.options)
                        if choice:
                            return ("answer", choice)
                    return None
                return ("answer", language)
            candidates = self._proficiency_option_candidates(language, level)
            if field.options:
                placed = language_level_option(list(field.options), level, cefr)
                if placed:
                    return ("answer", placed)
                for candidate in candidates:
                    choice = find_option(candidate, field.options)
                    if choice:
                        return ("answer", choice)
                return None
            return ("answer", candidates[0] if candidates else level)

        record = records[row]
        if role == "is_current":
            return ("answer", "Yes" if bool(record.get("is_current")) else "No")
        value = str(record.get(role) or "").strip()
        if role == "major" and not value:
            value = str(record.get("field") or "").strip()
        if not value:
            # The record says nothing here (no end date on a current job):
            # an empty box is the true answer, not a model's guess.
            return ("blank", "")
        if role in {"start_date", "end_date"}:
            part = self._date_section_value(value, field)
            value = part if part is not None else _format_history_date_for_field(value, field)
        return ("answer", value)
