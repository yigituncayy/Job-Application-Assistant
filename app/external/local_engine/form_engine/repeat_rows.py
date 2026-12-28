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

from functools import lru_cache
import json
import re
from typing import Any

from .... import obs
from ..ai.form_agent_v2 import language_level_option
from ..ai.option_matching import degree_option
from ..models import DetectedField
from ..utils import find_option
from ..utils import normalize_text
from .common import _format_history_date_for_field
from .constants import FormEngineConstants


#: What a control in a history row calls itself. One copy for both the
#: sibling-row map and the single-editor reader: the editor's own copy still
#: read Breezy's date placeholder "Company", filed the education editor as
#: employment, and wrote NORTHWIND's dates and duties into it.
_CONTROL_NAME_JS = r"""
  const controlName = el => {
    const tidy = v => String(v || '').replace(/\s+/g, ' ').trim();
    // The extractor already named every control; its name wins. The
    // guesses below read Paylocity's "MM/YYYY" placeholders as the names of
    // Start Date and End Date, made them two rows of one group and answered
    // them from the EDUCATION record.
    const known = (typeof NAMES === 'object' && NAMES) ? NAMES[el.getAttribute('data-eaa-field')] : '';
    if (known) return tidy(known);
    let text = '';
    if (el.id) {
      const root = el.getRootNode?.() || document;
      text = root.querySelector?.(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`)?.innerText || '';
    }
    // A date input never paints its placeholder (Breezy: "Company" on both
    // dates of an EDUCATION row). Its name is the caption right before it.
    const dateLike = /^(date|datetime-local|month|week|time)$/i.test(el.getAttribute('type') || '');
    if (!text && dateLike) {
      const prev = el.previousElementSibling;
      const said = tidy(prev?.innerText);
      if (said && said.length <= 40 && !prev.querySelector?.('input,select,textarea')) text = said;
    }
    if (!text) {
      text = el.getAttribute('aria-label') || el.closest('label')?.innerText
        || (dateLike ? '' : el.getAttribute('placeholder')) || el.getAttribute('name') || '';
    }
    return tidy(text);
  };
"""


_REPEAT_ROWS_JS = r"""
(NAMES) => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
""" + _CONTROL_NAME_JS + r"""
  const all = sel => (window.__EAA && window.__EAA.deepQueryAll)
    ? window.__EAA.deepQueryAll(sel) : [...document.querySelectorAll(sel)];
  const labelOf = el => {
    const text = controlName(el);
    // "Company Name (required)" in row 1 and "Company Name" in rows 2-3 are
    // the same box: Paylocity's three Work History rows never matched, no
    // record answered them, and the model wrote the HIRING company into the
    // applicant's first employer.
    return clean(text).toLowerCase().replace(/[0-9#*:_\[\]().-]+/g, ' ')
      .replace(/\b(required|optional|mandatory|pflichtfeld|pflicht|obligatoire|obligatorio|obbligatorio|verplicht|zorunlu|opsiyonel|optionnel|facultatif|freiwillig)\b/g, ' ')
      .replace(/\s+/g, ' ').trim();
  };
  // An open date widget adds transient year/month controls to only one row.
  // Those controls are not employment fields and must not change its signature.
  const controlsIn = box => [...box.querySelectorAll('[data-eaa-field]')]
    .filter(el => !el.closest('.react-datepicker, [role="dialog"][aria-label*="calendar" i]'));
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
    for (let depth = 0; depth < 24 && node && node.parentElement; depth += 1) {
      const parent = node.parentElement;
      const mine = sig(node);
      if (mine) {
        const peers = [...parent.children].filter(child =>
          child.tagName === node.tagName && sig(child) === mine
        );
        // CELLS OF ONE ROW ARE NOT ROWS. CVWarehouse labels both boxes of a
        // language row "Idioma"; the two cells looked like two rows, every
        // added row was "row 1" and Turco was written three times. Rows carry
        // the same control NAMES (index stripped); cells carry different ones
        // ("Language" / "Level").
        const nameSig = box => controlsIn(box)
          .map(c => String(c.getAttribute('name') || '').toLowerCase().replace(/[0-9\[\]_.\-]+/g, ''))
          .sort().join('|');
        const cells = peers.length >= 2 && nameSig(peers[0]).replace(/\|/g, '')
          && peers.some(p => nameSig(p) !== nameSig(peers[0]));
        // One row beside its section's hidden blank copy is row 1 of 1 (Avature:
        // the only degree was "past the record" and stayed blank, 2026-12-27).
        const templated = [...parent.children].some(c => c !== node && c.tagName === node.tagName
          && c.matches('[hidden][aria-hidden="true"], [class*="row--sample"]'));
        if ((peers.length >= 2 || templated) && !cells) {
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
        "azienda", "isveren", "sirket", "job title", "jobtitle", "position", "work experience",
        "employment", "work history", "berufserfahrung", "anstellung", "beschaftigung",
        "werkervaring", "experiencia laboral", "experience professionnelle", "is deneyimi",
    ),
    "education": _words(
        "institution", "school", "university", "universitat", "hochschule", "schule",
        "college", "degree", "abschluss", "grad", "ausbildung", "bildung", "education",
        "opleiding", "onderwijs", "educacion", "formation", "egitim", "universite",
        "field of study", "studienfach", "studiengang",
        "training", "education center", "education centre", "formacao", "formacion",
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
            # Keka / Indian ATS: "Date of Joining" is the row's start (it got
            # the availability date "October 2026" as a question).
            "joining", "date of joining", "joined", "hire date", "date hired", "giris",
        ),
        "end_date": _words(
            "end", "to", "bis", "ende", "enddatum", "tot", "hasta", "fin", "bitis",
            "until", "graduation", "abschlussdatum", "ate", "termino", "fine",
            # Ryanair's parser left "Date Obtained: 1 Sept 2020", the start date.
            "date obtained", "obtained", "date awarded", "date conferred", "award date",
            "year completed", "date completed", "completion date", "completion year", "year of completion",
            # Only the DATE of leaving: "Reason for Leaving" (Flexjet) got "May 2026".
            "date of relieving", "relieving date", "date of leaving", "leaving date", "cikis tarihi",
        ),
        "is_current": _words(
            "current", "currently", "present", "aktuell", "derzeit", "huidig", "actual",
            "actuel", "halen",
            # Dayforce's education "Not completed" tick: Yes = still studying.
            "not completed", "incomplete", "in progress", "ongoing", "still studying",
        ),
        "country": _words(
            "country", "land", "pais", "pays", "paese", "ulke", "staat",
        ),
        "location": _words(
            "location", "ort", "city", "stadt", "standort", "plaats", "ubicacion",
            "lieu", "konum", "sehir",
            # Flexjet's row asks "County"; for Istanbul the province is the city.
            "county", "province", "provincia",
        ),
        "description": _words(
            "description", "beschreibung", "tasks", "aufgaben", "responsibilities",
            "tatigkeit", "omschrijving", "descripcion", "descricao", "funcoes", "aciklama", "summary",
            # Taleo: "Job Duties" got "Immediately" (Scripps).
            "duties", "job duties", "gorevler",
            # DCU (CoreHR): "Overview of Role" got the job title (2026-12-11).
            "overview of role", "role overview", "overview",
        ),
    },
    "work_experience": {
        # Why a job ended is the row's own question, never its end date.
        "leaving_reason": _words(
            "reason for leaving", "reason for relieving", "leaving reason", "reason for departure",
            "grund des ausscheidens", "austrittsgrund", "motivo de salida", "raison du depart", "ayrilma nedeni",
        ),
        # FACTS THE RECORD NEVER HOLDS: a model named a supervisor ("Mr. Ali
        # Kaya at NORTHWIND") and the salary policy wrote 75000 into each row's
        # "Salary" (Dayforce, Venues NSW, 2026-10-28). Silent record = empty.
        "unrecorded": _words(
            "supervisor", "manager name", "manager s name", "line manager", "reporting to",
            "reports to", "reference", "contact person", "may we contact", "salary", "wage",
            "pay", "compensation", "gehalt", "vorgesetzte", "leidinggevende", "maas", "yonetici",
        ),
        # A department the record does not hold stays empty; unmapped,
        # Taleo's "Department" got "Immediately" / today's date (Scripps).
        "department": _words(
            "department", "dept", "abteilung", "afdeling", "departamento", "departement", "dipartimento", "departman",
        ),
        # Before company/title: "Employment Type" names neither.
        "employment_type": _words(
            "employment type", "type of employment", "job type", "work type", "contract type",
            "employment status", "beschaftigungsart", "anstellungsart", "vertragsart",
            "type de contrat", "tipo de contrato", "tipo de empleo", "calisma sekli", "istihdam turu",
        ),
        # The row's line of work, not its title: Government of Alberta (SF)
        # "Function" got "Communications" for an IT support row (2026-12-21).
        "job_function": _words(
            "function", "job function", "job category", "job family", "field of work",
            "area of work", "occupation category", "industry", "sector", "branche",
        ),
        "company": _words(
            "employer", "company", "arbeitgeber", "firma", "unternehmen", "organisation",
            "organization", "werkgever", "bedrijf", "empresa", "entreprise", "employeur",
            "azienda", "isveren", "sirket",
        ),
        "job_title": _words(
            "position", "job title", "title", "role", "rolle", "funktion", "titel",
            "stelle", "berufsbezeichnung", "functie", "puesto", "cargo", "poste",
            "pozisyon", "unvan", "jobtitel", "jobtitle", "job name",
        ),
    },
    "education": {
        "major": _words(
            "field of study", "area of study", "major", "studienfach", "fachrichtung", "subject",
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
            "universite", "okul", "institute", "center", "centre", "education center",
            "centro", "centro de ensino",
        ),
        # The PROGRAMME a school taught: Dstny's "Name education" beside
        # "Name educational institution" got the school's name twice.
        "programme": _words(
            "name education", "education name", "name of education", "programme",
            "program", "course of study", "course", "opleiding", "studie", "studies",
        ),
    },
    "language": {
        "level": _words(
            "level", "niveau", "proficiency", "kenntnis", "kenntnisse", "stufe",
            "beherrschung", "nivel", "seviye", "fluency", "competence",
            "reading", "writing", "speaking", "spoken", "written", "comprehension",
            "lesen", "schreiben", "sprechen", "lezen", "schrijven", "spreken", "overall",
        ),
        "language": _words(
            "language", "sprache", "taal", "idioma", "langue", "lingua", "dil",
        ),
    },
}


_BARE_YEAR = r"(?:year|jahr|annee|anno|ano|jaar|yil)"
_BARE_DATE_PART = rf"(?:{_BARE_YEAR}|month|monat|mois|mese|mes|maand|ay)"


@lru_cache(maxsize=16_384)
def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Word-start match; a short word ("to", "bis", "ort") must be whole.

    Remembered: the same labels meet the same word lists on every turn
    (69,191 calls, 11 s of one form, 2026-12-25).
    """
    for word in words:
        if not word:
            continue
        tail = r"(?!\w)" if len(word) <= 3 else ""
        if re.search(rf"(?<!\w){re.escape(word)}{tail}", text):
            return True
    return False


_NATIVE_LANGUAGE_RX = re.compile(
    r"native language|mother tongue|anyanyelv|muttersprache|moedertaal|lengua materna|"
    r"langue maternelle|lingua madre|ana ?dil", re.I)


_SECTION_TITLE_JS = r"""el => {
  const H = 'h1,h2,h3,h4,legend,[role="heading"]';
  for (let n = el, d = 0; n && d < 30; d += 1) {
    for (let p = n.previousElementSibling, k = 0; p && k < 40; k += 1, p = p.previousElementSibling) {
      const all = p.matches(H) ? [p] : [...p.querySelectorAll(H)];
      const said = (all.pop()?.innerText || '').replace(/\s+/g, ' ').trim();
      if (said) return said.slice(0, 120);
    }
    n = n.parentElement || n.getRootNode()?.host || null;
  }
  return '';
}"""


class RepeatRowsMixin(FormEngineConstants):
    def _extracted_names(self) -> dict[str, str]:
        """{data-eaa-field key: the extractor's label} for the current DOM."""
        cached = getattr(self, "_extract_cache", None)
        fields = cached[1] if cached else []
        names = {str(f.key): str(f.label or "") for f in fields if f.key}
        # An answered box leaves the extractor's list; remember per page that a
        # "Native language" box was there (the numbered rows depend on it).
        # A tick box "This is my native language" is a row's flag, not that
        # box (Sanofi): Turkish was dropped from the rows over it.
        if any(
            _NATIVE_LANGUAGE_RX.search(str(f.label or "")) and f.kind not in {"checkbox", "radio"}
            for f in fields if f.key
        ):
            self._native_language_box_url = str(getattr(self.page, "url", "") or "")
        return names

    def _repeat_row_map(self) -> dict[str, dict[str, Any]]:
        """{field key: its row} for every control inside a repeated sibling box."""
        signature = getattr(self, "_last_dom_signature", None)
        cached = getattr(self, "_repeat_row_cache", None)
        if cached and cached[0] == signature and signature is not None:
            return cached[1]
        try:
            rows = dict(self._scope.evaluate(_REPEAT_ROWS_JS, self._extracted_names()) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_repeat_row_map")
            rows = {}
        self._repeat_row_cache = (signature, rows)
        url = str(getattr(self.page, "url", "") or "")
        seen = getattr(self, "_row_groups_seen", None)
        if not seen or seen[0] != url:
            seen = (url, {})
            self._row_groups_seen = seen
        for info in rows.values():
            if info.get("signature"):
                seen[1][str(info["signature"])] = dict(info)
        return rows

    @classmethod
    def _flat_rows_in(cls, fields: list[DetectedField]) -> dict[str, dict[str, Any]]:
        """Rows of a history drawn as one flat list of boxes, read from its ORDER.

        Moneycorp (Teamtailor) and Supermicro (SuccessFactors) ask "Company Name,
        Position, Start Date, End Date" three times with no box around a job.
        Nothing said which job a date belonged to: every past job was sent as
        starting today (2026-12-24), and the employers were shifted by one.
        """
        def stem(field: DetectedField) -> str:
            return normalize_text(re.sub(r"\([^)]*\)", " ", str(field.label or ""))).strip(" *:")

        out: dict[str, dict[str, Any]] = {}
        for kind, anchor_role, title_role in (
            ("work_experience", "company", "job_title"), ("education", "school", "degree"),
        ):
            anchors = [i for i, f in enumerate(fields)
                       if str(f.kind or "") in {"text", "select", "combobox"} and len(stem(f).split()) <= 5
                       and cls._repeat_field_role(kind, f) == anchor_role]
            if not anchors:
                continue
            # "Position, Company, Start, End": the title opens the row.
            lead = 1 if all(i and cls._repeat_field_role(kind, fields[i - 1]) == title_role for i in anchors) else 0
            starts = [i - lead for i in anchors]
            blocks: list[list[DetectedField]] = []
            for n, start in enumerate(starts):
                limit = min(starts[n + 1] if n + 1 < len(starts) else len(fields), start + 12)
                block: list[DetectedField] = []
                last_role = 0
                for f in fields[start:limit]:
                    # "Month, Year, Month, Year" is one job's from and to.
                    piece = bool(re.fullmatch(_BARE_DATE_PART, stem(f)))
                    if sum(stem(f) == stem(g) for g in block) >= (2 if piece else 1) or "?" in str(f.label or ""):
                        break
                    if block and kind == "work_experience" and cls._repeat_field_role("education", f) == "school":
                        break
                    # ...nor is the job below it the school's: a job got the
                    # university's 2020-2025 as its dates (Dayforce, 2026-12-26).
                    if block and kind == "education" and cls._repeat_field_role(kind, f) == "" \
                            and cls._repeat_field_role("work_experience", f) in {"company", "job_title"}:
                        break
                    block.append(f)
                    # A trailing Country / City is the applicant's own address
                    # (Greenhouse draws it under the school).
                    if piece or cls._repeat_field_role(kind, f) not in {"", "country", "location"}:
                        last_role = len(block)
                # What follows the row's last own box is the next section's.
                blocks.append(block[:last_role])
            # Another section further down (Supermicro asks the last three
            # employers again as questions) counts from the first record.
            groups: list[list[list[DetectedField]]] = []
            ended = -99
            for start, block in zip(starts, blocks):
                if not groups or start - ended > 8:
                    groups.append([])
                groups[-1].append(block)
                ended = start + len(block)
            for group in groups:
                dated = [{cls._repeat_field_role(kind, f) for f in b} & {"start_date", "end_date"}
                         or ({"start_date", "end_date"} if sum(bool(re.fullmatch(_BARE_DATE_PART, stem(f))) for f in b) == 4 else set())
                         for b in group]
                # A referee's employer is not the applicant's.
                if any(re.search(r"\b(?:referees?|references?|referenz\w*|referans\w*)\b", stem(f)) for b in group for f in b):
                    continue
                if not all(dated) or (len(group) == 1 and dated[0] != {"start_date", "end_date"}):
                    continue
                for row, block in enumerate(group):
                    for f in block:
                        out[str(f.key)] = {
                            "flat": kind, "row": row, "of": len(group), "label": stem(f),
                            "row_labels": [str(g.label or "") for g in block],
                        }
        return out

    def _flat_row_info(self, field: DetectedField, boxed: dict[str, Any] | None) -> dict[str, Any] | None:
        """The flat row of this box, unless the page's own boxes already tell the rows apart."""
        url = str(getattr(self.page, "url", "") or "")
        signature = getattr(self, "_last_dom_signature", None)
        cached = getattr(self, "_flat_rows_cache", None)
        if not cached or cached[0] != url or cached[1] != signature or signature is None:
            try:
                # Opening a list changes the page signature, not the rows: the
                # reading that holds this very field is recent enough.
                held = getattr(self, "_extract_cache", None)
                seen = held[1] if held and any(
                    f.key == field.key and f.fingerprint == field.fingerprint for f in held[1]) else self.extract_fields()
                rows = self._flat_rows_in([f for f in seen if f.key])
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_flat_row_info")
                return None
            # An answered box can leave the extractor's list; the fuller
            # reading of the same page keeps the numbering.
            if cached and cached[0] == url and len(cached[2]) > len(rows):
                rows = cached[2]
            cached = (url, signature, rows)
            self._flat_rows_cache = cached
        info = cached[2].get(str(field.key or ""))
        if not info:
            return None
        stem = normalize_text(re.sub(r"\([^)]*\)", " ", str(field.label or ""))).strip(" *:")
        if info["label"] != stem:
            return None
        if info["of"] == 1 and ((boxed and self._repeat_section_kind(boxed)) or self._editor_info(field)):
            return None
        if boxed and self._repeat_section_kind(boxed):
            boxes = self._repeat_row_map()
            told = {(boxes.get(key) or {}).get("row") for key, other in cached[2].items()
                    if other["flat"] == info["flat"] and other["label"] == info["label"] and other["of"] == info["of"]}
            if len(told) >= info["of"] and None not in told:
                return None
        return info

    def _record_of_named_row(self, kind: str, info: dict[str, Any], records: list[Any]) -> int | None:
        """The record for this sibling row, by the employer / school it showed first.

        A CV PARSER'S ORDER IS NOT OURS. Dayforce listed the three parsed jobs
        oldest first; answered by position, the first row became one employer
        with another one's title, dates and duties, and the latest job was
        gone (4464808214, 2026-12-25). Rows it left unnamed take the records
        no other row names, in order. Remembered per page: our own writes
        must not change it.
        """
        if kind == "language" or len(records) < 2 or not info.get("group"):
            return None
        url = str(getattr(self.page, "url", "") or "").split("#")[0]
        memory = self.__dict__.setdefault("_named_rows", {})
        key = (url, kind, str(info.get("signature") or ""), int(info.get("rows") or 0))
        if key not in memory:
            cached = getattr(self, "_extract_cache", None)
            fields = {str(f.key): f for f in (cached[1] if cached else []) if f.key}
            names = [self._record_name(kind, r) for r in records]
            shown: dict[int, int] = {}
            for box, other in self._repeat_row_map().items():
                if other.get("signature") != info.get("signature") or other.get("group") != info.get("group"):
                    continue
                field = fields.get(str(box))
                if field is None or self._repeat_field_role(kind, field) not in {"company", "school"}:
                    continue
                value = normalize_text(str(field.value or ""))
                hit = next((i for i, name in enumerate(names) if name and len(value) >= 4 and (
                    value == name or name.startswith(value) or value.startswith(name))), None)
                if hit is not None:
                    shown.setdefault(int(other.get("row") or 0), hit)
            if len(set(shown.values())) != len(shown):
                shown = {}
            if shown:
                left = iter(i for i in range(len(records)) if i not in shown.values())
                shown = {row: shown[row] if row in shown else next(left, len(records))
                         for row in range(int(info.get("rows") or 0))}
            memory[key] = shown
        return memory[key].get(int(info.get("row") or 0))

    def _row_by_box_number(self, field: DetectedField, kind: str, records: list[Any], row: int) -> int:
        """The record whose name stands in the block with this box's own number.

        Counting same-named boxes slips once an answered one leaves the list:
        the second job's Responsibilities got the first job's (Paylocity,
        2026-12-25). ids say it outright: workHistory.responsibilities.1 sits
        with workHistory.companyName.1.
        """
        number = re.search(r"(\d+)(?!.*\d)", str(getattr(field, "dom_id", "") or ""))
        if kind == "language" or not number:
            return row

        def family(text: str) -> set[str]:
            return {w.casefold() for w in re.findall(r"[A-Za-z]{6,}", text)}

        try:
            every = self._scope.evaluate(
                "() => [...document.querySelectorAll('input:not([type=hidden]),textarea,select')]"
                ".filter(i => i.id).map(i => [i.id, i.type === 'checkbox' ? '' : i.value || '']).slice(0, 600)") or []
            boxes = [b for b in every if b[1]]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_row_by_box_number")
            return row
        names = [normalize_text(self._record_name(kind, r) or "") for r in records]
        found: dict[int, int] = {}
        for box_id, value in boxes:
            shown, at = normalize_text(str(value)), re.search(r"(\d+)(?!.*\d)", str(box_id))
            if at and shown in names and family(str(box_id)) & family(str(field.dom_id)):
                found.setdefault(int(at.group(1)), names.index(shown))
        # One numbered name says nothing about how the page numbers its rows.
        if len(found) >= 2 and len(set(found.values())) == len(found):
            return found.get(int(number.group(1)), row)
        # NO NAMES YET, BUT THE PAGE NUMBERS ITS BLOCKS: dStarted_1_month and
        # dEnded_1_month are one job's two dates. Counted as two "Month"
        # rows, the first job ended on the second job's date (PageUp, 2026-12-25).
        dom_id = str(field.dom_id)
        head, tail = dom_id[: number.start(1)], dom_id[number.end(1):]
        if not re.search(r"(?i)start|ende?d|end_?date|from|until|respons|duties|descri|role|title|reason", head):
            return row
        twins = sorted({int(m.group(1)) for box_id, _v in every
                        if (m := re.fullmatch(re.escape(head) + r"(\d+)" + re.escape(tail), str(box_id)))})
        if len(twins) >= 2 and twins[0] in (0, 1) and twins == list(range(twins[0], twins[0] + len(twins))):
            return int(number.group(1)) - twins[0]
        return row

    def _numbered_row_info(self, field: DetectedField) -> dict[str, Any] | None:
        """A numbered row whose siblings are already answered keeps its group.

        Answered boxes leave the extractor's list. Randstad (traffit): once
        "Language 1/2" were filled, "Language 3" had no sibling left, stopped
        being row 3 of 3 and the collection rule wrote German into it again.
        """
        numbered = re.search(r"(?<!\d)([1-9])\s*\*?\s*$", str(field.label or ""))
        seen = getattr(self, "_row_groups_seen", None)
        if not numbered or not seen or seen[0] != str(getattr(self.page, "url", "") or ""):
            return None
        stem = normalize_text(str(field.label or "")[: numbered.start()])
        for signature, info in seen[1].items():
            if normalize_text(signature) == stem:
                return {**info, "row": int(numbered.group(1)) - 1}
        return None

    def _repeat_rows_shown(self, kind: str) -> int:
        """How many sibling rows of this section the page already draws."""
        try:
            groups: dict[str, int] = {}
            for info in self._repeat_row_map().values():
                if self._repeat_section_kind(info) == kind:
                    group = str(info.get("group") or "")
                    groups[group] = max(groups.get(group, 0), int(info.get("rows") or 0))
            return max(groups.values(), default=0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_repeat_rows_shown")
            return 0

    @staticmethod
    def _certificate_row(info: dict[str, Any]) -> bool:
        """Do these sibling boxes describe one certificate or licence?

        Passports, visas and driving licences have an issuer and a number too:
        those are other records, not a certificate list.
        """
        labels = [normalize_text(str(v or "")) for v in info.get("row_labels") or []]
        said = " | ".join(labels)
        if not 2 <= len(labels) <= 14 or re.search(
                r"\b(?:driv\w*|passport|visa|permit|national id|identity|vehicle|employer|company|school|university|institution|degree)\b", said):
            return False
        named = any(len(v.split()) <= 5 and re.search(r"\b(?:licensure|licen[cs]es?|certificat\w*|zertifikat\w*|sertifika\w*)\b", v)
                    for v in labels)
        details = any(re.search(r"\b(?:issu\w*|expir\w*|valid until|number|no|id)\b", v) for v in labels)
        issuer = any(re.fullmatch(r"(?:certification |licen[cs]e )?(?:issuing|certifying) (?:organi[sz]ation|authority|body|agency|institute)", v)
                     for v in labels)
        return issuer or (named and details)

    @staticmethod
    def _repeat_section_kind(info: dict[str, Any]) -> str:
        # "May We Contact for Reference?" is asked about the EMPLOYER of the row:
        # Paylocity's single job card read as a referee's, was left empty and
        # ticked "Currently Working Here" (Kings III, 2026-12-25).
        labels = normalize_text(" ".join(
            t for t in (str(v or "") for v in info.get("row_labels") or [])
            if not re.match(r"(?i)\W*(?:(?:may|can|could|should) we|ok(?:ay)? to|permission to) (?:contact|call)\b"
                            r"(?!.*\bmy references?\b)(?=.*\b(?:for|as) (?:an? )?references?\b)", t)))
        if info.get("flat"):
            return str(info["flat"])
        heading = normalize_text(str(info.get("heading") or ""))
        # A REFEREE'S ROW IS ANOTHER PERSON'S RECORD. Flexjet's "Reference Name
        # 1 | Email | Company": the Company box read as employment and got
        # Contoso, the model invented "Mr. Ali Vural", contact rescue wrote
        # the applicant's own e-mail. The profile holds no referees: blank.
        if re.search(r"\b(references?|referees?|referenz(?:en|person)?|referans|referencias?|referenties?|referenze)\b", labels):
            return "reference"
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
        # "Area of Study Limit answer TO 50 characters" is no end date: the box got
        # 01/01/2025 and was refused 93 times (Optum, 2026-12-28).
        label = re.sub(r"\b(?:please )?(?:limit\w*|max\w*|up)\b.{0,30}?\d+ (?:characters?|chars?|words?|letters?)\b", " ", label).strip()
        if not label:
            return ""
        # A QUESTION IS NOT A ROW'S BOX. "What interests you about this
        # position?" (Paylocity) read "position" as Job Title and was answered
        # "System & Network Assistant Specialist".
        raw = str(field.label or "").strip()
        # Siemens' row flag "Is current study?" is the row's own box: a short
        # label naming only "current" is not a question (2026-10-28).
        row_flag = (len(label.split()) <= 4 and _has_word(label, _ROLE_WORDS["common"]["is_current"])
                    # Dayforce asks it with a mark: "Reason For Leaving?"
                    or kind == "work_experience" and _has_word(label, _ROLE_WORDS["work_experience"]["leaving_reason"])
                    and len(label.split()) <= 5)
        if not row_flag and ("?" in raw or re.match(
            # Sigma's section heading "APPLY FOR THIS POSITION" labelled every
            # box and the row map typed the job title into First Name.
            r"(?i)^(what|why|how|when|where|which|who|do|does|did|are|is|have|has|can|could|would|will|please|tell|describe|explain|apply)\b",
            raw,
        )):
            return ""
        # "Type TO add skills" IS AN INSTRUCTION, not the row's "To" date: the
        # skills the site had read from the CV became "September 2023" (HPE,
        # 2026-12-25). A skills box belongs to no job or school either.
        if re.search(r"\bskills?\b", label) or re.match(
            r"(?:start |begin )?(?:type|typing|click|press|tap|select|choose|search|enter|drag|drop|upload)\b.*\bto\b", label,
        ):
            return ""
        # "CURRENT LOCATION" IS WHERE THE APPLICANT LIVES, not the row's "still
        # here" tick: a 249-row country list was answered "No" (2026-12-27).
        if re.fullmatch(r"(?:your )?(?:current|present) (?:location|city|country|address|residence|state|province|region)"
                        r"(?: (?:of|and|or) .{2,30})?", label.strip()):
            return ""
        # WHEN HE CAN START HERE IS NOT WHEN A PAST JOB STARTED. "Earliest
        # availability to start" took the last job's "April 2025" (2026-12-27).
        if re.search(r"\b(?:availability|available|notice period|start (?:here|with us|working (?:here|for us|at))|when (?:can|could) you (?:start|begin|join))\b", label):
            return ""
        # THE APPLICANT'S OWN IDENTITY IS NOT A ROW. CoreWeave's "Preferred Last
        # Name (if different from legal last name)" read "from" as the start
        # date and got "April 2025" (2026-11-11).
        if re.search(r"\b(?:first|last|given|family|middle|preferred|legal|full|sur)\s*name\b|\bpronoun|\be ?mail\b|\bphone\b|\bmobile\b", label):
            return ""
        # A MINOR IS A RECORD, and there is none: the model "aligned" Computer
        # Science with the major (MDA Space, 2026-12-20).
        if kind == "education" and re.search(r"\b(?:minors?|second major|nebenfach|yan dal|cift anadal)\b", label):
            return "unrecorded"
        # "Qualification Obtained" / "Grade Obtained" name what was obtained,
        # not when (Moneycorp).
        if kind == "education" and re.match(r"(?:qualification|degree|diploma|title)s? (?:obtained|awarded|achieved|gained)\b", label):
            return "degree"
        if kind == "education" and re.match(r"(?:grade|mark|result|score)s? (?:obtained|awarded|achieved|gained)\b", label):
            return ""
        specific = _ROLE_WORDS.get(kind, {})
        # A BARE "Name" IN AN EDUCATION ROW NAMES THE PROGRAMME. Bizneo's
        # Training row ("Name", "Center") got the applicant's full name.
        if kind == "education" and label in {"name", "nombre", "nome", "nom", "full name", "title", "programme"}:
            return "programme"
        if kind == "language":
            # "This is my native language" ticks the row's language as the
            # mother tongue; it is not the language box.
            # Oracle's row flag is the bare word "Native" (Ford sent Turkish: No).
            if str(field.kind or "") in {"checkbox", "radio"} and (
                    label == "native" or _NATIVE_LANGUAGE_RX.search(label)):
                return "native"
            # Workday: "I am fluent in this language." -- the row's flag.
            if str(field.kind or "") in {"checkbox", "radio"} and re.search(r"\b(fluent|fliessend|courant|fluido)\b", label):
                return "fluent"
            # "Language Ability: Reading / Speaking / Writing" asks WHICH skill the
            # level is for. Read as the language's name, it "offered" none of
            # his languages, all three were struck off and English was never
            # entered (Aristocrat, 2026-12-26).
            if _language_abilities(field):
                return "ability"
            for role in ("level", "language"):
                if _has_word(label, specific[role]):
                    return role
            return ""
        # "Starting Position" / "Starting Compensation" are what the job began
        # WITH, not when: both got "April 2025" (Oracle, 2026-12-25).
        if kind == "work_experience":
            began = re.match(r"(?:start|starting|beginning|initial|end|ending|final|leaving) "
                             r"(?:(?:base|annual|hourly|monthly) )?"
                             r"(?:(compensation|salary|pay|wages?|rate)|(?:job )?(?:position|title|role))\b", label)
            if began:
                return "unrecorded" if began.group(1) else "job_title"
        for role in ("start_date", "end_date", "is_current"):
            if _has_word(label, _ROLE_WORDS["common"][role]):
                # A TYPING BOX IS NOT THE "I WORK HERE" FLAG. hr-manager's
                # "Current position" / "Current employer" are text boxes; read
                # as is_current they got "No", and the employment guard wiped
                # it again every round. Such a box is not a row field at all.
                # Bizneo's "Current/Last role" names the job title: read
                # on, the row's own vocabulary decides.
                # A list called "Current Job Title" (Zoho) is such a box too.
                if role == "is_current" and (str(field.kind or "") in {"text", "textarea"} or (
                        str(field.kind or "") in {"select", "combobox"}
                        and re.search(r"\bcurrent (?:job )?(?:title|position|role|employer|company)\b", label))):
                    # Zscaler's plain "Current Title" beside "Current Company"
                    # asks about NOW: the employment policy answers both
                    # ("Not currently employed"); the row map gave it NORTHWIND's
                    # title (2026-10-28). Only "Current/Last" names a past row.
                    if not re.search(r"\b(last|previous|recent|most recent|former)\b", label):
                        return ""
                    if kind == "work_experience" and _has_word(label, specific.get("job_title", ())):
                        return "job_title"
                    # "Last or Current Employer" in each of three job rows got
                    # "Not currently employed" three times (2026-12-25).
                    if kind == "work_experience" and re.search(r"\b(?:employer|company|organi[sz]ation)\b(?: name)?\W*$", label):
                        return "company"
                    return ""
                return role
        # "Role description" describes duties, not the role's title. Match
        # this compound before the broad title/role/position vocabulary.
        if _has_word(label, _ROLE_WORDS["common"]["description"]):
            return "description"
        # "Company Website" / "Company Phone Number" are the employer's
        # contact details, not its name: both were given "NORTHWIND IT and
        # Software A.Ş." (Paylocity), which the site refused.
        contact_attribute = _has_word(label, _words(
            "website", "web site", "url", "homepage", "phone", "telephone", "fax",
            "email", "e mail", "address", "zip", "postal", "postcode",
            # Oracle's "Employer City" got "Contoso" (2026-10-28).
            "city", "town", "state", "province", "region", "country", "location",
        ))
        # A GRADE IS NOT THE DEGREE. Fortinet's "Average Grade" matched the
        # German "Grad" and got "B.Sc."; marks belong to the GPA rule.
        if kind == "education" and re.search(
            r"\b(?:average grade|grade average|grades?|gpa|cgpa|mark|marks|score|note|noten?durchschnitt|"
            r"abschlussnote|not ortalamasi|ortalama|moyenne|nota media|voto)\b", label,
        ) and not re.search(r"\bgraduat", label):
            return ""
        # WHO ISSUED A CERTIFICATE IS NOT AN EMPLOYER: Targa's "Issuing
        # Organization" got the applicant's employer (2026-12-25).
        if kind == "work_experience" and re.search(
            r"\b(?:issuing|issuer|issued by|certif\w*|licen[cs]\w*)\b", label,
        ):
            return ""
        # "Job Title at Recent employer" (EPAM) names the title; the employer
        # is where it was held. It got "NORTHWIND IT and Software A.Ş." (2026-12-11).
        if kind == "work_experience" and re.match(r"(?:job )?(?:title|position|role)\b.*\b(?:at|with|for)\b", label):
            return "job_title"
        # "College/University Name, Location" got only the city (2026-12-27).
        if kind == "education" and re.search(r"\b(?:school|college|university|institution)\b.{0,4}\bname\b", label):
            return "school"
        for role, words in specific.items():
            if contact_attribute and role in {"company", "school"}:
                continue
            if _has_word(label, words):
                return role
        for role in ("country", "location", "description"):
            if _has_word(label, _ROLE_WORDS["common"][role]):
                return role
        return ""

    def _editor_info(self, field: DetectedField) -> dict[str, Any] | None:
        """The one-row EDITOR a control sits in, when no sibling rows exist.

        Oracle, Workday and SuccessFactors mount a single editor per "Add"
        click. Its box is the smallest ancestor holding three or more
        controls; what is already saved is the page text OUTSIDE that box.
        """
        if not field.key:
            return None
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return None
            return target.evaluate(_EDITOR_JS, self._extracted_names()) or None
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_editor_info")
            return None

    def _history_records(self, kind: str) -> list[Any]:
        if kind == "language":
            # A language the page's complete list does not offer cannot have
            # a row (Astreya's Workday lists 60 languages, no Turkish): its
            # row went to English and the duplicate blocked the step.
            missing = getattr(self, "_languages_not_offered", None) or {}
            url = str(getattr(self.page, "url", "") or "").split("?")[0]
            gone = missing.get(url, set())
            return [row for row in list(self._preferred_language_rows() or [])
                    if normalize_text(str(row[0] if row else "")) not in gone]
        return [
            item for item in list((dict(getattr(self, "profile_data", {}) or {})).get(kind) or [])
            if isinstance(item, dict)
        ]

    @staticmethod
    def _record_name(kind: str, record: Any) -> str:
        if kind == "language":
            return normalize_text(str(record[0] if record else ""))
        key = "company" if kind == "work_experience" else "school"
        return normalize_text(str(record.get(key) or ""))

    @classmethod
    def _record_shown(cls, kind: str, record: Any, text: str) -> bool:
        """Is this record already a card in ``text`` (normalized page text)?

        A compact card shows the title alone: Oracle's narrow timeline tile
        reads "Cyber Security & Network Intern" without "Fabrikam", and the
        company test called the row missing, so it was added again.
        """
        name = cls._record_name(kind, record)
        if name and name in text:
            return True
        if kind == "language" or not isinstance(record, dict):
            return False
        keys = ("job_title", "title") if kind == "work_experience" else ("major", "field", "degree")
        for key in keys:
            value = normalize_text(str(record.get(key) or ""))
            if len(value) >= 8 and value in text:
                return True
        return False

    def _editor_kind(self, field: DetectedField) -> str:
        """work_experience / education / language for a control in a history
        row or editor, else "" -- read from the page, not the classifier."""
        info = self._repeat_row_map().get(str(field.key or "")) or self._editor_info(field)
        if not info:
            return ""
        kind = self._repeat_section_kind(info)
        return kind if kind and self._repeat_field_role(kind, field) else ""

    def _typed_rows(self, field: DetectedField, query: str) -> list[str]:
        """Rows a search-as-you-type list offers for ``query``; box left empty."""
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return []
            # A button-like select (Hibob) cannot be filled: its click opens
            # the list with the list's own search box focused, and the query
            # goes there. Only a typing box is cleared first.
            typing = bool(target.evaluate(
                "el => el.matches('input:not([type=button]):not([type=submit]):not([readonly]),textarea,[contenteditable=\"true\"]')"
            ))
            search_focused = (
                "() => { const a = document.activeElement;"
                " return !!a && a.matches('input:not([type=button]):not([type=submit]),textarea'); }"
            )
            if typing:
                target.click(timeout=2_000)
                target.fill("", timeout=1_500)
            else:
                # Keys typed before the popup's search box has the focus are
                # lost or open the list (a space): "NORTHWIND IT and Software"
                # arrived as "T and Software". A popup already open is not
                # clicked -- the click closes it.
                ready = bool(self.page.evaluate(search_focused))
                for _attempt in range(2):
                    if ready:
                        break
                    target.click(timeout=2_000)
                    for _ in range(8):
                        self.page.wait_for_timeout(150)
                        ready = bool(self.page.evaluate(search_focused))
                        if ready:
                            break
                if not ready:
                    return []
                self.page.keyboard.press("Control+A")
                self.page.keyboard.press("Backspace")
            self.page.keyboard.type(query, delay=40)
            # The popup's own search box owns the list (aria-controls), not
            # the button that opened it.
            reader = target
            if not typing:
                focused = self.page.locator(":focus").first
                try:
                    if focused.count() and focused.evaluate("el => el.matches('input,textarea')"):
                        reader = focused
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_typed_rows.focus")
            rows: list[str] = []
            stem = normalize_text(query)[:3]
            for _ in range(24):
                self.page.wait_for_timeout(250)
                rows = [r for r in self._visible_dropdown_option_texts(reader) if str(r).strip()]
                # The unfiltered list paints first; wait for the search.
                if rows and (any(normalize_text(r) == normalize_text(query) for r in rows) or all(stem in normalize_text(r) for r in rows)):
                    break
            if typing:
                target.fill("", timeout=1_500)
            else:
                for _ in range(len(query)):
                    self.page.keyboard.press("Backspace")
            self._safe_escape()
            return rows
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_typed_rows")
            return []

    def _pick_language_option(self, language: str, options: list[str]) -> str | None:
        """The row of a language list that names this language today.

        Oracle's list has no plain "Turkish" -- only "Turkish, Ottoman" --
        and English/German only as "English (United Kingdom)", "German
        (Germany)". Exact name, then the national variant, then aliases, and
        a historical "X, Ottoman/Old/Middle" row only when nothing else is.
        """
        want = normalize_text(language)
        rows = [(o, normalize_text(o)) for o in options if str(o).strip()]
        for row, norm in rows:
            if norm == want:
                return row
        regional = [row for row, norm in rows if norm.startswith(want + " ") and "(" in row]
        if regional:
            preferred = {
                "english": ("united kingdom", "united states", "ireland"),
                "german": ("germany", "austria", "switzerland"),
                "french": ("france",), "spanish": ("spain",), "dutch": ("netherlands",),
                "portuguese": ("portugal", "brazil"), "italian": ("italy",),
                "turkish": ("turkey", "turkiye"),
            }.get(want, ())
            for region in preferred:
                for row in regional:
                    if region in normalize_text(row):
                        return row
            return regional[0]
        for candidate in self._language_option_aliases(language):
            exact = [row for row, norm in rows if norm == normalize_text(candidate)]
            if exact:
                return exact[0]
        historical = [row for row, norm in rows if norm.startswith(want + " ") or norm.startswith(want + ",")]
        if historical:
            return historical[0]
        for candidate in self._language_option_aliases(language):
            choice = find_option(candidate, [row for row, _ in rows])
            # A row that only MENTIONS the language is another one: "Creoles
            # and pidgins, English based" was taken for English on Oracle.
            if choice and normalize_text(choice).startswith(normalize_text(candidate)):
                return choice
        return None

    def _close_surplus_editor(self, field: DetectedField, target: Any) -> bool:
        """An OPEN row editor has no Delete: Cancel it, then delete the closed card.

        Dayforce reads two Education cards out of the CV -- the real one and a
        junk one it opens for editing. The junk card shows only Update / Cancel,
        so its required Degree and School stayed empty and the step never moved
        (Touchmark, LA Times, 2026-12-25). When the closed card is the one with
        the wrong Major, that card goes and the open editor takes the record.
        """
        try:
            seen = dict(target.evaluate(_SURPLUS_EDITOR_JS) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_surplus_editor.read")
            return False
        if not seen.get("editor"):
            return False
        cards = [str(c) for c in (seen.get("cards") or [])]
        swap = -1
        records = self._history_records("education")
        if len(records) == 1 and re.search(r"(?i)school|degree|major|education", str(seen.get("text") or "")):
            major = set(normalize_text(str(records[0].get("major") or records[0].get("field") or "")).split())
            for index, card in enumerate(cards):
                shown = re.search(r"(?i)\b(?:major|field of study)\s*:?\s*([^\n|]{3,80})", card)
                if shown and major and not major & set(normalize_text(shown.group(1)).split()):
                    swap = index
                    break
        if len(cards) != 1 and swap >= 0:
            swap = -1
        selector = f'[data-eaa-card-delete="{swap}"]' if swap >= 0 else '[data-eaa-editor-cancel="1"]'
        try:
            self._scope.locator(selector).first.click(timeout=1500)
            self.page.wait_for_timeout(500)
            if swap < 0:
                own = self._scope.locator('[data-eaa-surplus-editor="1"]').first
                if own.count():
                    trash = own.locator(
                        'button[aria-label*="delete" i],button[aria-label*="remove" i],button[title*="delete" i]')
                    if trash.count() == 1:
                        trash.first.click(timeout=1500)
                        self.page.wait_for_timeout(400)
            confirm = self.page.locator(
                '[role="dialog"]:visible button,[role="alertdialog"]:visible button,[role="tooltip"]:visible button')
            for index in range(min(confirm.count(), 6)):
                if re.fullmatch(r"(?i)\s*(?:delete|remove|yes|ok|confirm)\s*", confirm.nth(index).inner_text() or ""):
                    confirm.nth(index).click(timeout=1500)
                    self.page.wait_for_timeout(400)
                    break
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_surplus_editor.click")
            return False
        print(f"      [ROW] {field.label[:60]}: "
              + ("yanlış bölümlü kart silindi, açık satır kayıttan doldurulacak" if swap >= 0
                 else "kayıt dışı açık satır kapatıldı ve silindi"))
        obs.event("history.surplus_editor_closed", label=str(field.label or "")[:120], swapped=swap >= 0)
        self._invalidate_dom_generation("surplus history editor closed")
        self._repeat_row_cache = None
        return True

    def _drop_surplus_history_row(self, field: DetectedField) -> bool:
        """Delete a FILLED row the profile has no record for, with its own Delete.

        A CV parser builds rows from whatever it misread: Breezy made a second
        Education row out of the NORTHWIND job ("Research Office CRM -- gradu...").
        No record answers it, so it was either left as the parser's junk or,
        being required, handed to the model. The applicant deletes it; so do
        we. An empty surplus row is left alone, and a row without exactly one
        Delete control of its own is never guessed at.
        """
        if not field.key:
            return False
        # A DELETE THAT DOES NOT STICK IS NOT TRIED AGAIN. SF Alberta (UI5):
        # the 4th "Language" row came back after every Delete, eight times in
        # 25 s, until the loop breaker stopped the job (2026-12-21).
        tries = getattr(self, "_surplus_delete_tries", None)
        if not isinstance(tries, dict):
            tries = self._surplus_delete_tries = {}
        try_key = (str(getattr(self.page, "url", "") or "").split("#")[0], normalize_text(str(field.label or "")))
        if tries.get(try_key, 0) >= 2:
            return False
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return False
            verdict = str(target.evaluate(_SURPLUS_ROW_JS) or "")
            if verdict != "marked" and str(field.key).startswith("s"):
                verdict = str(target.evaluate(_SURPLUS_SHADOW_ROW_JS) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_drop_surplus_history_row.mark")
            return False
        if verdict != "marked":
            tries[try_key] = tries.get(try_key, 0) + 1
            return self._close_surplus_editor(field, target)
        button = self._scope.locator('[data-eaa-row-delete="1"]').first

        def accept(dialog) -> None:
            try:
                dialog.accept()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_drop_surplus_history_row.dialog")

        # "Are you sure?" confirm(): Playwright dismisses dialogs by default,
        # which would answer Cancel.
        self.page.once("dialog", accept)
        try:
            button.click(timeout=1500)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_drop_surplus_history_row.click")
            try:
                self.page.remove_listener("dialog", accept)
            except Exception:  # noqa: BLE001
                pass
            return False
        self.page.wait_for_timeout(450)
        tries[try_key] = tries.get(try_key, 0) + 1
        print(f"      [ROW] {field.label[:60]}: profilde karşılığı olmayan dolu satır silindi")
        obs.event("history.surplus_row_deleted", label=str(field.label or "")[:120])
        self._invalidate_dom_generation("surplus history row deleted")
        self._repeat_row_cache = None
        return True

    def _shadow_row_info(self, field: DetectedField) -> dict | None:
        """The row of a box when the WHOLE row lives in shadow roots.

        Ryanair's UI5 history step: Job Title, Employer, Current Employer?,
        From / To Date three times over, filled by the CV parser. No row was
        seen, so "To Date" took its neighbour's meaning and was overwritten
        with "Not currently employed". The n-th "To Date" belongs to the n-th
        "Employer", and that box names the record.
        """
        cached = getattr(self, "_extract_cache", None)
        fields = [f for f in (list(cached[1]) if cached else []) if str(f.key or "").startswith("s")]
        own = normalize_text(field.label)
        same = [str(f.key) for f in fields if normalize_text(f.label) == own]
        if str(field.key) not in same:
            return None
        row = same.index(str(field.key))
        for kind, role in (("work_experience", "company"), ("education", "school")):
            names = [f for f in fields if self._repeat_field_role(kind, f) == role]
            if len(names) != len(same):
                continue
            shown = normalize_text(str(names[row].value or ""))
            record = next((i for i, r in enumerate(self._history_records(kind))
                           if shown and normalize_text(self._record_name(kind, r) or "") == shown), None)
            if record is not None:
                return {"row": record, "rows": len(same), "row_labels": [str(names[row].label)], "heading": ""}
        return None

    def _row_of_previous_field(self, field: DetectedField) -> tuple[dict | None, bool]:
        """The row of the nearest mapped history box above this one."""
        if not _has_word(normalize_text(field.label), _ROLE_WORDS["common"]["start_date"] + _ROLE_WORDS["common"]["end_date"]):
            return None, False
        # The live order: shadow keys are handed out by position and move
        # when a row is added, so a cached list names another row's box.
        try:
            fields = list(self.extract_fields())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_row_of_previous_field.extract")
            return None, False
        order = sorted((f for f in fields if f.key), key=lambda f: float(getattr(f, "top", 0) or 0))
        try:
            at = next(i for i, f in enumerate(order) if f.key == field.key)
        except StopIteration:
            return None, False
        rows = self._repeat_row_map()
        for prev in reversed(order[:at]):
            if str(prev.key).startswith("s"):
                continue
            info = rows.get(str(prev.key))
            if info and self._repeat_section_kind(info):
                return info, False
            info = self._editor_info(prev)
            if info:
                return info, True
            return None, False
        return None, False

    def _bare_date_role(self, kind: str, field: DetectedField) -> str:
        """The date a row's bare "Month" / "Year" box is a piece of, or "".

        A degree row's only "Year" is the year it was finished: Lincoln
        (SuccessFactors) got this year from the calendar rule (2026-12-25).
        "Month, Year, Month, Year" is from and to: without a role the second
        and third job got the first job's dates (Workday, 2026-12-08).
        """
        year, part = _BARE_YEAR, _BARE_DATE_PART
        if kind not in {"education", "work_experience"} or not re.fullmatch(part, normalize_text(field.label)):
            return ""
        try:
            fields = self.extract_fields()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_bare_date_role")
            return ""
        at = next((i for i, f in enumerate(fields) if f.key == field.key), None)
        if at is None:
            return ""
        bare = [bool(re.fullmatch(part, normalize_text(f.label))) for f in fields]
        first = last = at
        while first and bare[first - 1]:
            first -= 1
        while last + 1 < len(fields) and bare[last + 1]:
            last += 1
        run = [normalize_text(f.label) for f in fields[first:last + 1]]
        if kind == "education" and len(run) == 1 and re.fullmatch(year, run[0]):
            return "end_date"
        half = len(run) // 2
        if len(run) in {2, 4} and run[:half] == run[half:]:
            return "start_date" if at - first < half else "end_date"
        return ""

    def _section_title(self, field: DetectedField) -> str:
        """The heading drawn above the section this box sits in (cached per DOM)."""
        cache = self.__dict__.setdefault("_section_titles", {})
        key = (getattr(self, "_last_dom_signature", None), str(field.key or ""))
        if key not in cache:
            if len(cache) > 400:
                cache.clear()
            try:
                cache[key] = normalize_text(str(self._scope.locator(
                    f'[data-eaa-field="{field.key}"]').first.evaluate(_SECTION_TITLE_JS, timeout=1_000) or ""))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_section_title")
                return ""
        return cache[key]

    def _high_school_box(self, field: DetectedField) -> bool:
        """A box of a HIGH SCHOOL section, when no high school is on record.

        A bank's form has "High School Qualification" above "Academic
        Qualifications": the university, its years and an invented grade were
        written there (2026-12-26). Only the record can name a high school.
        """
        # "Do you have a High School Diploma or equivalent?" is a question about
        # him, not the school's own box: left blank, it looped (2026-12-27).
        if "?" in str(field.label or ""):
            return False
        if field.kind in {"checkbox", "radio", "file"} or not _has_word(
                normalize_text(field.label), _words("school", "degree", "grade", "from", "to", "start", "end", "date", "year", "field", "major", "title")):
            return False
        rx = r"\b(?:high school|secondary (?:school|education)|liceo|lyceum|abitur)\b"
        title = self._section_title(field)
        # "High School / College Education" holds the university too.
        if not re.search(rx, title) or re.search(r"\b(?:college|university|higher|academic)\b", title):
            return False
        return not any(re.search(rx + r"|\blise", normalize_text(json.dumps(r, ensure_ascii=False, default=str)))
                       for r in self._history_records("education"))

    @staticmethod
    def _other_school_box(field: DetectedField) -> bool:
        """A box whose OWN name says a school he never went to.

        A county's table has a row per school: High School, College, Business /
        Trade, Nursing, Graduate. The bachelor's degree went into four of them
        (2026-12-27).
        """
        label = str(field.label or "")
        return "?" not in label and field.kind in {"text", "textarea"} and bool(re.match(
            r"(?i)\W*(?:high school|business,? (?:or |/ ?)?trade|trade (?:or|/) ?(?:technical|vocational)|technical school"
            r"|vocational school|nursing|graduate ?/ ?military|graduate school)\b.{0,60}"
            r"\b(?:name|location|diploma|degree|major|course|credits?)\b", label))

    def _repeat_row_answer(
        self, field: DetectedField, observe_only: bool = False,
    ) -> tuple[str, str] | None:
        """("answer", v), ("blank", "") when the record is silent, ("surplus", "") past the last record, or None."""
        if self._high_school_box(field) or self._other_school_box(field):
            return ("surplus", "")
        if field.kind in {"select", "combobox", "radio"} and re.search(
                r"(?i)\bgraduate from (?:an? |the |this |your )?(?:business,? (?:or |/ ?)?trade|trade|technical|vocational|nursing|medical) ?/?\w* ?(?:or technical )?school\b",
                str(field.label or "")):
            return ("answer", "No")
        info = self._repeat_row_map().get(str(field.key or "")) or self._numbered_row_info(field)
        editor = False
        info = self._flat_row_info(field, info) or info
        # Sibling boxes that name no record (Oracle's Start Date / End Date
        # widgets are two boxes of "Month | Year") are not history rows; the
        # editor around them is.
        if not info or not self._repeat_section_kind(info):
            info = self._editor_info(field)
            editor = bool(info)
        if not info and str(field.key or "").startswith("s"):
            # A DATE PICKER IN A SHADOW ROOT belongs to the row above it.
            # SuccessFactors' UI5 "From Date"/"End Date" live in web
            # components the row scan cannot see; read as an availability
            # question, the education start date became today.
            info, editor = self._row_of_previous_field(field)
            info = info or self._shadow_row_info(field)
        if not info:
            return None
        # A CERTIFICATE BLOCK WITH NO CERTIFICATE ON RECORD IS A SURPLUS ROW. Taleo
        # (Scripps, 2026-12-25) drew one: a model put courses only studied into
        # "Number/ID" and the job's dates and employer went in beside them.
        if self._certificate_row(info):
            held = [c for c in list((getattr(self, "profile_data", None) or {}).get("certifications") or []) if c]
            return None if held else ("surplus", "")
        kind = self._repeat_section_kind(info)
        if not kind:
            return None
        # A REFERENCES SECTION OWNS ONLY BOXES THAT NAME A REFEREE. Bending Spoons'
        # "Common European Framework of Reference" made every question on the
        # page a referee's box, left blank as "no reference on record" (2026-11-03).
        if kind == "reference" and not re.search(
            r"(?i)\b(?:refer\w*|referenz\w*|r[ée]f[ée]rence\w*|referee\w*|empfehl\w*)\b",
            re.sub(r"(?i)framework of reference", " ", str(field.label or "")),
        ) and str(field.kind or "") in {"select", "combobox", "radio", "checkbox", "checkbox_group"}:
            return None
        # A FLAT QUESTION LIST WITH ONE REFERENCES BOX IS NOT A REFEREE ROW.
        # D-ploy (Workable): Nationality, Language skills, Reason for leaving
        # ... sat beside "Please indicate contact details of ... persons for
        # reference" and were all left blank as "no referee on record"; the
        # background-check sentence naming "references" too (2026-12-11).
        if kind == "reference":
            own = re.sub(r"(?i)framework of reference", " ", str(field.label or ""))
            names_ref = re.search(r"(?i)\b(?:refer\w*|referenz\w*|r[ée]f[ée]rence\w*|referee\w*|empfehl\w*)\b", own)
            if (not names_ref and len(list(info.get("row_labels") or [])) > 8) or (
                    names_ref and len(own.split()) > 14
                    and str(field.kind or "") in {"select", "combobox", "radio", "checkbox", "checkbox_group"}):
                return None
        if kind == "reference":
            refs = list((dict(getattr(self, "profile_data", {}) or {})).get("references") or [])
            if not refs:
                return ("reference", "")
            return None
        role = self._repeat_field_role(kind, field)
        role = role or self._bare_date_role(kind, field)
        # The employer's trade is not on record: one memorised answer went under
        # all three jobs ("Consulting Services" for a shop and a glass maker).
        if (not role and kind == "work_experience" and not field.required and re.fullmatch(
                r"(?:type of (?:business|industry|company)|industry(?: type)?|business type|company type|employer type)",
                normalize_text(str(field.label or "")).strip(" *:"))):
            return ("blank", "")
        if not role:
            return None
        records = self._history_records(kind)
        if editor:
            # THE NEXT RECORD THE PAGE DOES NOT SHOW YET. Saved cards carry the
            # company / school / language name; the open editor is for the
            # first profile row missing from them.
            outside = normalize_text(str(info.get("outside") or ""))
            if kind == "language":
                outside = normalize_text(" | ".join(str(v) for v in (info.get("values") or [])))
            # The editor box can hold its section's saved cards too (Oracle):
            # then "outside" misses them, every new row was record 0, and CSC
            # collected three NORTHWIND jobs and eight Turkish rows. Read the
            # cards themselves as well.
            cards = getattr(self, "_saved_card_texts", None)
            on_cards = normalize_text(" ".join(cards(field))) if callable(cards) else ""
            outside += " " + on_cards
            listed_text = normalize_text(str(info.get("cards") or ""))
            # ...unless that "list" is the whole page again.
            if len(listed_text) < 0.7 * max(1, len(normalize_text(str(info.get("outside") or "")))) or len(listed_text) < 400:
                on_cards += " " + listed_text

            # A MAJOR IS SHOWN ONLY ON A CARD. SuccessFactors offers "Computer
            # Engineering" among its suggested skills; the degree was read as
            # already listed and the only education row stayed empty (2026-12-25).
            def shown(record: Any) -> bool:
                if kind != "education":
                    return self._record_shown(kind, record, outside)
                name = self._record_name(kind, record)
                if name and name in outside:
                    return True
                # A skill chip says "Computer Engineering" too (Kyndryl's 150
                # parsed chips): a degree CARD has a year or a degree word by it.
                for key in ("major", "field", "degree"):
                    value = normalize_text(str(record.get(key) or "")) if isinstance(record, dict) else ""
                    if len(value) < 8:
                        continue
                    for hit in re.finditer(re.escape(value), on_cards):
                        near = on_cards[max(0, hit.start() - 80):hit.start()] + " " + on_cards[hit.end():hit.end() + 80]
                        if re.search(r"\b(?:19|20)\d{2}\b|\b(?:bachelor\w*|master\w*|bsc|msc|degree|diploma|universit\w*|school|gpa)\b", near):
                            return True
                return False

            # THE EDITOR REMEMBERS ITS RECORD. Oracle keeps the saved cards
            # inside the editor's own box, so "the first record not shown"
            # was NORTHWIND for every new editor: three identical NORTHWIND rows. A
            # box is stamped with the record it took; a new box takes the
            # first record no earlier box on this page has used.
            if kind != "language":
                outside += " " + normalize_text(str(info.get("cards") or ""))
                outside += " " + str((getattr(self, "_pre_editor_text", None) or {}).get(
                    str(getattr(self.page, "url", "") or "").split("#")[0], ""))
            stamp = str(info.get("stamp") or "")
            # "ADD" MOVED THE RECORD INTO THE LIST AND EMPTIED THE EDITOR. The
            # box keeps its stamp, so it took the same language again
            # (Elevato: English twice, then "unanswered" for ever).
            if (kind == "language" and stamp.isdigit() and info.get("empty")
                    and any(shown(r) for r in records)):
                stamp = ""
            # ...and one editor box serves every job on Taleo's career site: it
            # is saved into the list, emptied and opened again with the same
            # stamp. NORTHWIND went in five times (City of Richmond, 2026-12-22).
            if (kind != "language" and stamp.isdigit() and info.get("empty") and int(stamp) < len(records)
                    and shown(records[int(stamp)])):
                stamp = ""
            used = self._editor_records_used.setdefault(
                (str(getattr(self.page, "url", "") or "").split("#")[0], kind), set()
            )
            # A RECORD IS USED ONLY WHILE A BOX STILL CARRIES ITS STAMP. RINA
            # (SuccessFactors) re-rendered its education editor: the stamp
            # was gone, "used" still held Anadolu, and School / From / End
            # of the only degree were left blank (2026-11-12).
            if used and not observe_only:
                try:
                    live_stamps = {int(v) for v in self._scope.locator("[data-eaa-editor-row]").evaluate_all(
                        "els => els.map(e => e.getAttribute('data-eaa-editor-row'))"
                    ) if str(v).isdigit()}
                    used.intersection_update(live_stamps)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_repeat_row_answer.live_stamps")
            # THE BOX ALREADY NAMES ITS RECORD. A CV parser typed "Anadolu
            # University" into Roche's only education row; read as "shown",
            # Anadolu was skipped and Field of Study was left blank as a
            # second, nonexistent degree. A record whose name is a value of
            # this very box is this box's record.
            held_row = None
            if not stamp.isdigit() and kind != "language":
                try:
                    held = [normalize_text(v) for v in self._scope.locator(
                        '[data-eaa-editor-box="1"]'
                    ).first.evaluate(
                        "el => [...el.querySelectorAll('input,textarea')].map(i => i.value || '')"
                    ) if str(v).strip()]
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_repeat_row_answer.held_values")
                    held = []
                held_row = next(
                    (i for i, record in enumerate(records)
                     if normalize_text(self._record_name(kind, record) or "") in held),
                    None,
                )
            if stamp.isdigit():
                row = int(stamp)
            elif held_row is not None:
                row = held_row
            else:
                row = next(
                    (i for i, record in enumerate(records)
                     if (i not in used or (kind == "language" and info.get("empty")))
                     and self._record_name(kind, record)
                     and not shown(record)),
                    len(records),
                )
                if row < len(records) and not observe_only:
                    used.add(row)
                    try:
                        self._scope.locator('[data-eaa-editor-box="1"]').first.evaluate(
                            "(el, row) => el.setAttribute('data-eaa-editor-row', String(row))", row,
                        )
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_repeat_row_answer.stamp")
        else:
            row = int(info.get("row") or 0)
            named = self._record_of_named_row(kind, info, records)
            if named is not None:
                row = named
            elif role not in {"company", "school"}:
                row = self._row_by_box_number(field, kind, records, row)
        if row >= len(records):
            if editor and kind == "language" and records and info.get("empty"):
                # Every language is listed: the emptied editor asks nothing.
                listed = getattr(self, "_listed_editor_operations", None)
                if not isinstance(listed, set):
                    listed = self._listed_editor_operations = set()
                listed.add(self._operation_key(field))
            # Past the last record: a sibling row is surplus (the caller may
            # delete it); an open editor simply has nothing left to enter.
            return ("surplus", "")  # an open editor is closed by its own Cancel (SmartRecruiters), else left blank
        if kind == "language":
            if observe_only:
                # Reading a language row may open or type into its list. A
                # level box whose rows were already read, and the native tick,
                # need neither: Sanofi's site-default "Beginner" on Turkish
                # read as answered and was never corrected.
                cached = None
                # A language box already showing a name is read against its
                # record without opening it: Workday's parser left "English"
                # in row 1 (Turkish's row) and the duplicate blocked the step.
                if role == "language" and str(field.value or "").strip() and row < len(records):
                    wanted_language = str(records[row][0] or "")
                    if normalize_text(wanted_language) and normalize_text(wanted_language) not in normalize_text(str(field.value)):
                        return ("answer", wanted_language)
                    return ("answer", str(field.value))
                if role == "level" and not field.options:
                    cached = (getattr(self, "_agent_live_option_cache", {}) or {}).get(
                        f"{field.fingerprint}:{normalize_text(field.value)}"
                    )
                    if not cached and field.kind in {"combobox", "select"} and str(field.value or "").strip():
                        # A level the engine never wrote: read its rows once
                        # (cached per box; nothing is chosen).
                        try:
                            cached = list(self._discover_live_options(field) or [])
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "_repeat_row_answer.level_rows")
                            cached = None
                if not (role in {"native", "fluent"} or (role == "level" and (field.options or cached))):
                    return None
                if cached:
                    from dataclasses import replace as _replace

                    field = _replace(field, options=list(cached))
            # A SEPARATE "NATIVE LANGUAGE" BOX OWNS THE MOTHER TONGUE, and a
            # numbered row says which row it is. Randstad (traffit) asks
            # "Native language" and then "Language 1/2/3": each numbered row was
            # its own one-row group, so every one read as row 0 -> Turkish twice
            # and English never.
            self._extracted_names()
            native_box = getattr(self, "_native_language_box_url", None) == str(getattr(self.page, "url", "") or "")
            if native_box and not _NATIVE_LANGUAGE_RX.search(str(field.label or "")):
                records = [r for r in records if not str(r[1] or "").casefold().startswith("native")] or records
            # The shown value is not part of the name: BNP's (Avature) label
            # read "LANGUAGE 2 SELECT AN OPTION", then "LANGUAGE 2 TURKISH"; the
            # number was not at the end, every row read as row 0 -> Turkish x2.
            own_label = str(field.label or "")
            shown = str(field.value or "").strip()
            if shown and own_label.casefold().endswith(shown.casefold()):
                own_label = own_label[: -len(shown)]
            own_label = re.sub(r"(?i)\s*(select an option|select one|please select|choose an option|choose one|select)\s*$", "", own_label)
            numbered = re.search(r"(?<!\d)([1-9])\s*\*?\s*$", own_label)
            if numbered:
                row = int(numbered.group(1)) - 1
            if row >= len(records):
                return ("blank" if editor else "surplus", "")
            language, level, cefr = records[row]
            if role in {"level", "native", "fluent"}:
                # THE LEVEL BELONGS TO THE LANGUAGE ITS ROW SHOWS. Wise
                # (SmartRecruiters): the row's "Languages" box held English
                # and its level got Turkish's "Native" from record 1.
                cached = getattr(self, "_extract_cache", None)
                order = sorted((f for f in (list(cached[1]) if cached else []) if f.key),
                               key=lambda f: float(getattr(f, "top", 0) or 0))
                at = next((i for i, f in enumerate(order) if f.key == field.key), -1)
                for prev in reversed(order[:at] if at > 0 else []):
                    # Vivicta (Workday): "Language Skills: English" = Yes, then
                    # "Select your language skills level:" -- the language is in
                    # that question's LABEL, its value is "Yes"; Turkish's
                    # Native was sent for English (2026-10-29).
                    named = normalize_text(str(prev.label or ""))
                    if re.search(r"\blanguage|\bsprach|\btaal|\bidioma|\blangue|\blingua", named):
                        match = next((r for r in records if normalize_text(str(r[0] or ""))
                                      and re.search(rf"\b{re.escape(normalize_text(str(r[0])))}\b", named)), None)
                        if match is not None:
                            language, level, cefr = match
                            break
                    if self._repeat_field_role("language", prev) != "language":
                        continue
                    shown_language = normalize_text(str(prev.value or ""))
                    match = next((r for r in records if normalize_text(str(r[0] or "")) and (
                        normalize_text(str(r[0])) in shown_language or shown_language in normalize_text(str(r[0])))), None)
                    if shown_language and match is not None:
                        language, level, cefr = match
                    break
            if role == "fluent":
                from ..ai.option_matching import level_is_fluent

                return ("answer", "Yes" if level_is_fluent(normalize_text(str(level or "")), normalize_text(str(cefr or ""))) else "No")
            if role == "ability":
                rows = _language_abilities(field)
                return ("answer", next((o for o in rows if re.search(r"(?i)speak|spoken|oral", o)), rows[0]))
            if role == "native":
                native = str(level or "").casefold().startswith("native") or str(cefr or "").casefold() in {"native", "c2+"}
                return ("answer", "Yes" if native else "No")
            if role == "language" and not str(field.value or "").strip():
                # A LANGUAGE ANOTHER BOX ALREADY HOLDS IS NOT ENTERED AGAIN.
                cached = getattr(self, "_extract_cache", None)
                held = " | ".join(
                    normalize_text(str(f.value or "")) for f in (cached[1] if cached else [])
                    if f.key != field.key and str(f.value or "").strip() and self._is_language_name_field(f))
                if normalize_text(str(language or "")) and normalize_text(str(language)) in held:
                    language, level, cefr = next(
                        (r for r in records if normalize_text(str(r[0] or "")) not in held), records[row])
            if role == "language":
                options = list(field.options or [])
                if not options:
                    try:
                        options = list(self._agent_prepare_field(field).options or [])
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_repeat_row_answer.language_options")
                if not options and field.kind == "select":
                    # A NEW ROW'S LIST ARRIVES AFTER THE ROW. Roche's third
                    # language <select> held only "select one" for ~2 s; read
                    # then, German went to a model that had no list at all.
                    try:
                        target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                        for _ in range(20):
                            rows = target.evaluate(
                                "s => [...(s.options || [])].map(o => (o.text || '').trim()).filter(t => t && !/^(select|choose|--)/i.test(t))"
                            ) or []
                            if len(rows) >= 2:
                                options = [str(r) for r in rows]
                                break
                            self.page.wait_for_timeout(200)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_repeat_row_answer.language_options_wait")
                choice = self._pick_language_option(language, options) if options else None
                # ...and a server sends its list a page at a time: exactly 100 rows is
                # its first page, "Turkish" on the next (Bloomberg, 2026-12-27).
                if choice is None and (len(options) >= 395 or len(options) in {50, 51, 100, 101, 200, 201}) \
                        and field.kind in {"combobox", "text"} and not observe_only:
                    # OUR READER STOPS AT 400 ROWS. Oracle lists ~600 locales;
                    # "Turkish" sits past the cut, was called "not offered" and
                    # the required row looped (Chartwell, 2026-12-20).
                    typed = self._typed_rows(field, language)
                    choice = self._pick_language_option(language, typed) if typed else None
                # A native <select> is always read whole, however short: Slalom
                # offers nine languages, no Turkish, and Turkish's "Native" went
                # onto an English row (English twice, German never).
                # A list that drops the languages already picked still offers
                # them: TalentGlade's second row lacks Turkish because the
                # first row holds it.
                held = normalize_text(" | ".join([str(field.value or "")] + [str(v) for v in ((self._editor_info(field) or {}).get("values") or [])])) \
                    if choice is None else ""
                if choice is None and normalize_text(language) not in held and (
                        len(options) >= 30 or (field.kind == "select" and len(options) >= 3)):
                    # The whole list was read and does not name this language.
                    url = str(getattr(self.page, "url", "") or "").split("?")[0]
                    if not hasattr(self, "_languages_not_offered") or self._languages_not_offered is None:
                        self._languages_not_offered = {}
                    self._languages_not_offered.setdefault(url, set()).add(normalize_text(language))
                    # Rows shift: every cached "already right" verdict is stale.
                    if isinstance(getattr(self, "_prefill_decisions", None), dict):
                        self._prefill_decisions.clear()
                    print(f"      [ROW] {language}: sayfanın dil listesinde yok; satırı kalan dillere kalır")
                    return self._repeat_row_answer(field, observe_only=observe_only)
                if choice is None and field.kind in {"combobox", "text"}:
                    # A long list shows only its first rows until searched.
                    typed = self._typed_rows(field, language)
                    choice = self._pick_language_option(language, typed) if typed else None
                if choice:
                    return ("answer", choice)
                # A list control is never handed the bare name: "English" was
                # matched to "Creoles and pidgins, English based".
                if options or field.kind in {"combobox", "select"}:
                    return None
                return ("answer", language)
            if not field.options and not observe_only and field.kind in {"select", "combobox"}:
                # A level list is placed on its own rows; the generic name
                # ("Professional working proficiency") is not one of them.
                try:
                    from dataclasses import replace as _replace

                    field = _replace(field, options=list(self._agent_prepare_field(field).options or []))
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_repeat_row_answer.level_options")
            candidates = self._proficiency_option_candidates(language, level)
            if field.options:
                # "Speaking Proficiency: Yes / No" has no rungs: the fluent rule
                # answers it. A model said Yes for A2 German (STERIS).
                polar = {str(o).strip().casefold(): str(o) for o in field.options if str(o).strip()}
                if len(polar) <= 4 and {"yes", "no"} <= set(polar) and not re.search(r"[1-9]|[abc][12]\b", " ".join(polar)):
                    from ..ai.option_matching import level_is_fluent

                    return ("answer", polar["yes" if level_is_fluent(
                        normalize_text(str(level or "")), normalize_text(str(cefr or ""))) else "no"])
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
        if role == "unrecorded":
            return ("blank", "")
        if role == "employment_type":
            # SuccessFactors' work rows ask it (optional) and every row stayed
            # empty. The record's title says intern or employee; full time
            # unless the record says otherwise.
            options = list(field.options or [])
            if not options and not observe_only:
                try:
                    options = list(self._agent_prepare_field(field).options or [])
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_repeat_row_answer.employment_type")
            title = normalize_text(f"{record.get('job_title') or record.get('title') or ''} {record.get('employment_type') or ''}")
            part = bool(re.search(r"\b(part time|teilzeit|yari zamanli)\b", title))
            intern = bool(re.search(r"\b(intern|internship|trainee|praktikant|stagiaire|stajyer|co op|werkstudent)", title))
            kind_rx = r"intern|co-?op|trainee|praktik|stage|staj" if intern else r"employee|permanent|regular|full[- ]?time|festanstell|vollzeit|cdi"
            time_rx = r"part[- ]?time|teilzeit" if part else r"full[- ]?time|vollzeit"
            ranked = sorted(
                (o for o in options if re.search(kind_rx, str(o), re.I)),
                key=lambda o: (not re.search(time_rx, str(o), re.I), len(str(o))),
            )
            if not ranked and intern:
                # NO INTERN ROW: AN INTERNSHIP IS TEMPORARY WORK. Government of
                # Alberta (SuccessFactors) lists permanent / temporary / casual
                # only; the Contoso row stopped the job as "sensitive".
                ranked = sorted(
                    (o for o in options if re.search(r"temporar|fixed[- ]?term|befrist|tempor|contract", str(o), re.I)),
                    key=lambda o: (not re.search(r"temporar|fixed[- ]?term|befrist", str(o), re.I),
                                   not re.search(time_rx, str(o), re.I), len(str(o))),
                )
            return ("answer", ranked[0]) if ranked else None
        if role == "job_function":
            # Every role in the record is IT work; the list's IT row says so.
            options = list(field.options or [])
            if not options and not observe_only:
                try:
                    options = list(self._agent_prepare_field(field).options or [])
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_repeat_row_answer.job_function")
            ranked = sorted(
                (o for o in options if re.search(
                    r"information (?:and |& )?(?:communications? )?technolog|\binformation technology\b|\bICT\b|\bIT\b|"
                    r"technology|computer|informatik|software|telecommunication", str(o), re.I)),
                key=lambda o: (not re.search(r"information", str(o), re.I), len(str(o))),
            )
            return ("answer", ranked[0]) if ranked else None
        if role == "is_current":
            current = bool(record.get("is_current"))
            if field.kind == "checkbox":
                return ("answer", "Yes" if current else "No")
            # RINA (SuccessFactors) asks it as "Current" / "Prior".
            rows = [str(o) for o in (field.options or [])]
            named = [o for o in rows if re.match(
                r"(?i)\s*(?:current|present|aktuell)" if current
                else r"(?i)\s*(?:prior|previous|past|former|not current|fr[uü]her)", o)]
            if len(named) == 1:
                return ("answer", named[0])
            return ("answer", "Yes" if current else "No")
        if role == "leaving_reason":
            # An internship ends; that is its reason. Other jobs: the record
            # holds none, so the question goes to the model (Flexjet had
            # "relocate abroad" for both internships).
            title = normalize_text(str(record.get("job_title") or record.get("title") or ""))
            if re.search(r"\b(intern|internship|trainee|stajyer|staj|praktikant|werkstudent|stagiaire)\b", title):
                return ("answer", "Internship completed")
            return None
        source = "location" if role == "country" else role
        value = str(record.get(source) or "").strip()
        if role == "major" and not value:
            value = str(record.get("field") or "").strip()
        if role == "programme" and not value:
            degree = str(record.get("degree") or "").strip()
            subject = str(record.get("major") or record.get("field") or "").strip()
            value = f"{degree} in {subject}" if degree and subject else (subject or degree)
        if role == "country" and value:
            value = value.split(",")[-1].strip()
            # The record says "Türkiye", the list says "Turkey": typed as-is the
            # picker kept the text, committed nothing, and the row's address
            # stayed in US shape (County / State / Zip). Read the list first.
            if field.kind in {"select", "combobox"} and not field.options and not observe_only:
                try:
                    listed = list(self._agent_prepare_field(field).options or [])
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_repeat_row_answer.country_options")
                    listed = []
                choice = find_option(value, listed) if listed else None
                if choice:
                    return ("answer", choice)
        # A City box takes the city of "Istanbul, Türkiye", not the whole place.
        # A DEPARTMENT IS READ FROM THE ROLE when the record has none: Taleo
        # makes it required, and every title on record is IT work.
        if role == "department" and not value:
            title = normalize_text(str(record.get("job_title") or record.get("title") or ""))
            if re.search(r"\b(?:system|systems|network|it|infrastructure|security|cloud|software|devops|helpdesk|support)\b", title):
                value = "IT"
        if role == "location" and value and "," in value and _has_word(
            normalize_text(field.label),
            _words("city", "town", "stadt", "ort", "ville", "ciudad", "citta", "plaats", "sehir", "locality", "county", "province", "provincia"),
        ):
            value = value.split(",")[0].strip()
        if role == "degree" and field.kind == "checkbox":
            # "Graduated" is a tick, not the degree's name (UltiPro, Oracle).
            if re.search(r"(?i)\b(?:graduated|degree (?:obtained|completed|received|earned)|completed)\b", str(field.label or "")):
                return ("answer", "Yes") if value else ("blank", "")
            return None
        if not value:
            # The record says nothing here (no end date on a current job):
            # an empty box is the true answer, not a model's guess.
            return ("blank", "")
        if role in {"start_date", "end_date"}:
            part = _date_part_answer(value, field)
            if part is not None:
                return ("answer", part) if part else None
            section = self._date_section_value(value, field)
            value = section if section is not None else _format_history_date_for_field(value, field)
        if role in _RECORD_NAME_ROLES and field.kind in {"select", "combobox"}:
            # A RECORD IS COPIED, NOT RESEMBLED. Revolut's Company list shows
            # its first nine employers; the editor fell to a model that chose
            # "10x Banking" for all three jobs, and find_option turned
            # "System & Network Assistant Specialist" into "Assistant". The
            # list is searched for the record's own words; a search list
            # offers the typed text itself as a row ("“NORTHWIND…“").
            choice = _record_option(value, list(field.options or []))
            if not choice and field.kind == "combobox" and not observe_only:
                choice = _record_option(value, self._typed_rows(field, value))
                # A LIST THAT KEEPS THE SCHOOL IN ITS OWN LANGUAGE has no row for
                # "<Name> University": the name's own word finds it (Avature
                # lists "<Name> Üniversitesi", the job stopped, 2026-12-28).
                if not choice and role == "school":
                    own_words = [w for w in value.split() if not re.fullmatch(
                        r"(?:universi\w*|college|institute|institut|school|hochschule|academy|of|the|and|for)",
                        normalize_text(w))]
                    if own_words and len(own_words) < len(value.split()):
                        choice = next((row for row in self._typed_rows(field, " ".join(own_words)) if _record_option(
                            value, [re.sub(r"\buniversi\w*", "university", normalize_text(str(row)))])), None)
            if choice and normalize_text(choice) == normalize_text(value):
                # The writer searches the record's words; the painted row
                # wears the list's quotes.
                choice = value
            # THE NEAREST SUBJECT BEFORE "OTHER". Ryanair's list has no
            # "Computer Engineering"; "Other" was kept beside "Computer Science".
            if role == "major" and (not choice or normalize_text(str(choice)) in _OTHER_ROWS) \
                    and re.search(r"(?i)\b(?:comput|software|informati)", value):
                choice = next((o for want in (
                    "computer engineering", "computer science", "computer sciences", "computer science engineering",
                    "computer science it", "computing", "information technology", "informatics", "informatik",
                    "computer science information technology", "engineering",
                ) for o in field.options or [] if normalize_text(str(o)) == want), None) or choice
            if not choice:
                choice = next((o for o in field.options or [] if normalize_text(str(o)) in _OTHER_ROWS), None)
            # A paged list paints its first 100 rows; "Other" is further down and
            # is searched like any other row (SuccessFactors School: the writer
            # was left on "Christian Brothers University", 2026-12-25).
            if not choice and role == "school" and field.kind == "combobox" and not observe_only \
                    and len(field.options or []) >= 50:
                choice = next((o for o in self._typed_rows(field, "Other") if normalize_text(str(o)) in _OTHER_ROWS), None)
            return ("answer", choice) if choice else None
        if role == "degree" and not field.options and str(field.value or "").strip():
            # The list is closed, its shown row is enough: "1st level degree
            # (e.g. Bachelor)" IS the record's B.Sc. placed on the list. Read
            # as "B.Sc." it was rewritten and flagged unanswered every pass.
            if degree_option([str(field.value)], {"education": [record]}, {}) == str(field.value):
                return ("answer", str(field.value))
        if field.options and (field.kind in {"select", "combobox", "radio"} or role == "degree"):
            # A list that does not offer the record's own words is left to the
            # owners that map records onto lists (degree levels, countries).
            choice = find_option(value, list(field.options))
            # A degree list names levels ("Bachelors"), the record its
            # abbreviation ("B.Sc."): SuccessFactors' searchable DEGREE box
            # got "B.Sc." typed and committed nothing. Never above the record.
            if not choice and role == "degree":
                choice = degree_option(list(field.options), {"education": [record]}, {}) or None
                # A long list draws its first 100 rows only; the plain level
                # is found by its word (Avature: "Bachelor Degree (Poland)"
                # was the one bachelor row on screen, 2026-12-25).
                if not choice and not observe_only and field.kind == "combobox" and len(field.options) >= 50 \
                        and re.match(r"(?i)\s*b\.?\s*(?:sc|s|eng|a)\b|\s*bachelor", value):
                    choice = degree_option(self._typed_rows(field, "Bachelor"), {"education": [record]}, {}) or None
                # "BACHELOR OF SCIENCE IN <ANOTHER FIELD>" OF A CUT LIST. Oracle
                # drew 400 rows, the record's own field was not among them and a
                # neighbour's degree was sent (GCI, 2026-12-27): search the field.
                major = str(record.get("major") or record.get("field") or "").strip()
                words = {w for w in normalize_text(major).split() if len(w) > 3 and w != "engineering"}
                if choice and words and not observe_only and field.kind == "combobox" and len(field.options) >= 50 \
                        and re.search(r"(?i)\s(?:in|of)\s.*\s(?:in|of)\s|engineering", choice) \
                        and not words & set(normalize_text(choice).split()):
                    # The whole name may find nothing ("... Network Engineering &
                    # Security" went out again): its telling word is asked next,
                    # then the plain level, before any neighbour's degree.
                    own = ""
                    for query in dict.fromkeys((major, *(w for w in major.split() if normalize_text(w) in words))):
                        named = [row for row in self._typed_rows(field, query) if words & set(normalize_text(row).split())]
                        own = degree_option(named, {"education": [record]}, {})
                        if own:
                            break
                    if not own and re.match(r"(?i)\s*b", value):
                        plain = [row for row in [*field.options, *self._typed_rows(field, "Bachelor of Science")]
                                 if re.fullmatch(r"(?i)\s*bachelor(?:'?s)?(?: of science| degree)?(?: degree)?(?:\s*\([^)]*\))?\s*", str(row))]
                        own = degree_option(plain, {"education": [record]}, {})
                    choice = own or choice
            return ("answer", choice) if choice else None
        # THE BOX HOLDS THE RECORD IN PLAIN LATIN LETTERS. Eurobank refuses
        # "A.Ş." and "&"; the writer folded them, and the record's own spelling
        # rewrote the box every pass (2026-12-11). Same letters = same record.
        shown = str(field.value or "").strip()
        if field.kind in {"text", "textarea"} and self._LATIN_ONLY_RX.search(str(field.error or "")):
            return ("answer", self._fit_to_latin(field, value))
        if shown and field.kind in {"text", "textarea"} and _latin_fold(shown) == _latin_fold(value):
            return ("answer", shown)
        return ("answer", value)


def _latin_fold(text: str) -> str:
    folded = normalize_text(str(text or "")).replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "", folded)


_RECORD_NAME_ROLES = {"company", "job_title", "school", "major", "programme"}
_OTHER_ROWS = {"other", "other not listed", "others", "andere", "sonstige", "diger", "otro", "autre", "altro"}


def _record_option(value: str, options: list[str]) -> str | None:
    """The row that says the record's own words; never a mere relative."""
    want = normalize_text(value)
    if not want:
        return None
    rows = [(o, normalize_text(str(o))) for o in options if str(o).strip()]
    for row, norm in rows:
        if norm == want:
            return row
    words = set(want.split())
    for row, norm in rows:
        have = set(norm.split())
        if have and len(have & words) / max(len(have), len(words)) >= 0.75:
            return row
    return None


_SURPLUS_EDITOR_JS = r"""el => {
  for (const a of ['data-eaa-surplus-editor','data-eaa-editor-cancel','data-eaa-card-delete'])
    document.querySelectorAll('['+a+']').forEach(x => x.removeAttribute(a));
  const say = b => (b.innerText || b.getAttribute('aria-label') || '').replace(/\s+/g,' ').trim();
  for (let box = el.parentElement, d = 0; box && d < 16; d += 1, box = box.parentElement) {
    if (box.matches('body,main')) break;
    const buttons = [...box.querySelectorAll('button')].filter(b => b.getBoundingClientRect().width > 0);
    const cancel = buttons.filter(b => /^cancel$/i.test(say(b)));
    const save = buttons.filter(b => /^(?:update|save)$/i.test(say(b)));
    if (!cancel.length && !save.length) continue;
    if (cancel.length !== 1 || save.length !== 1 || box.querySelector('input[type="file"]')
        || box.querySelectorAll('input:not([type=hidden]),select,textarea').length > 14) return {};
    box.setAttribute('data-eaa-surplus-editor', '1');
    cancel[0].setAttribute('data-eaa-editor-cancel', '1');
    const cards = [];
    for (const card of (box.parentElement ? [...box.parentElement.children] : [])) {
      if (card === box || card.querySelector('input:not([type=hidden]),select,textarea')) continue;
      const trash = [...card.querySelectorAll('button')].filter(b =>
        /delete|remove/i.test((b.getAttribute('aria-label') || b.title || say(b))));
      if (trash.length !== 1) continue;
      trash[0].setAttribute('data-eaa-card-delete', String(cards.length));
      cards.push(card.innerText || '');
    }
    return {editor: true, text: box.innerText || '', cards};
  }
  return {};
}"""

#: The same row drawn with web components (UI5): boxes and Delete sit in
#: shadow roots, so the climb crosses hosts. The row is the smallest box with
#: exactly one Delete, 2-12 boxes, and a sibling Delete further out.
_SURPLUS_SHADOW_ROW_JS = r"""
el => {
  const DELETE = /^(delete|remove|sil|kaldır|löschen|entfernen|verwijderen|supprimer|eliminar|rimuovi|elimina|excluir|remover|usuń|slett|ta bort|fjern)$/i;
  const E = window.__EAA;
  if (!E || !E.deepQueryWithin) return 'no-row';
  const up = n => { const r = n.getRootNode && n.getRootNode(); return n.parentElement || (r && r.nodeType === 11 ? r.host : null); };
  const deletes = box => {
    const all = E.deepQueryWithin(box, 'button,[role=button],[ui5-button]').filter(b =>
      DELETE.test(String(b.innerText || b.getAttribute('accessible-name') || b.getAttribute('aria-label') || '').trim()));
    return all.filter(b => !all.some(o => o !== b && b.getRootNode && b.getRootNode().host === o));
  };
  let row = null, own = null;
  for (let n = up(el), d = 0; n && d < 24 && n !== document.body; d++, n = up(n)) {
    const found = deletes(n);
    if (!found.length) continue;
    if (found.length > 1) {
      if (!row) return 'no-delete';
      document.querySelectorAll('[data-eaa-row-delete]').forEach(x => x.removeAttribute('data-eaa-row-delete'));
      own.setAttribute('data-eaa-row-delete', '1');
      return 'marked';
    }
    if (!row) {
      const boxes = E.deepQueryWithin(n, '[data-eaa-field]').length;
      if (boxes < 2 || boxes > 12) return 'no-row';
      row = n; own = found[0];
    }
  }
  return 'no-row';
}
"""

_SURPLUS_ROW_JS = r"""
el => {
  const DELETE = /^(delete|remove|delete (entry|row|item)|remove (entry|row|item)|sil|kaldir|kaldır|loschen|löschen|entfernen|verwijderen|supprimer|eliminar|borrar|rimuovi|elimina|excluir|remover|usun|usuń|odstranit|poista|slett|ta bort|fjern)$/i;
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  document.querySelectorAll('[data-eaa-row-delete]').forEach(n => n.removeAttribute('data-eaa-row-delete'));
  // AN OPEN EDITOR FOR A RECORD HE DOES NOT HAVE IS CANCELLED. SmartRecruiters
  // parsed the CV into a second Education editor (Major "Research Office CRM",
  // Institution empty, required) under the saved Anadolu card; its own
  // Cancel closes it (2026-12-11).
  const CANCEL = /^(cancel|abbrechen|annuleren|annuler|cancelar|annulla|iptal|vazgec|vazgeç|anuluj|zrušit|peruuta|avbryt|fortryd)$/i;
  const SAVE = /^(save|speichern|opslaan|enregistrer|guardar|salva|kaydet|zapisz|uložit|tallenna|lagre|spara|gem)$/i;
  for (let box = el.parentElement, depth = 0; box && depth < 10; depth += 1, box = box.parentElement) {
    if (box.querySelectorAll('[data-eaa-field]').length > 12) break;
    const buttons = [...box.querySelectorAll('a,button,[role=button]')];
    const said = b => clean(b.innerText || b.getAttribute('aria-label') || b.getAttribute('title'));
    const cancels = buttons.filter(b => CANCEL.test(said(b)));
    // Oracle's editor saves with the section's own name: CANCEL / ADD LICENSE.
    if (cancels.length === 1 && buttons.some(b => SAVE.test(said(b)) || /^add (?:licen[cs]e|certificat\w*|education|experience|language)$/i.test(said(b)))) {
      cancels[0].setAttribute('data-eaa-row-delete', '1');
      return 'marked';
    }
    if (cancels.length > 1) break;
  }
  let node = el;
  for (let depth = 0; depth < 10 && node && node.parentElement; depth += 1) {
    const parent = node.parentElement;
    const peers = [...parent.children].filter(c => c.tagName === node.tagName && c.querySelector('[data-eaa-field]'));
    if (peers.length >= 2 && peers.includes(node)) {
      const filled = [...node.querySelectorAll(
        'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]),textarea'
      )].some(i => clean(i.value));
      const controls = [...node.querySelectorAll('a,button,[role=button]')].filter(b => {
        // Its icon glyph and hidden words come with the text: SuccessFactors'
        // "\ue03d Remove Job experience 2", title "Delete Row". Unread, a CV
        // parser's "Master / Research Office CRM" row was sent (Epiroc).
        const names = [b.innerText, b.getAttribute('aria-label'), b.getAttribute('title')]
          .map(v => clean(String(v || '').replace(/[\ue000-\uf8ff]/g, ' '))).filter(Boolean);
        if (names.some(n => DELETE.test(n))) return true;
        const said = names[0] || '';
        if (said) return said.length <= 60 && DELETE.test(said.split(' ')[0]) && !/document|file|resume|\bcv\b/i.test(said);
        const look = `${b.className || ''} ${b.querySelector('i,svg,span')?.getAttribute('class') || ''}`;
        return /trash|delete|remove/i.test(look);
      });
      // A LINE OF THE ROW IS NOT THE ROW. Eurobank's entry holds From/To
      // lines that are sibling "row" divs; the entry with its own trash icon
      // is one level up (2026-12-11). Climb past peers with no Delete.
      if (!controls.length) { node = parent; continue; }
      // An empty row that DEMANDS answers blocks the submit (EY: School*,
      // Degree*, Major* for a second degree the applicant does not have).
      const demands = !!node.querySelector('[aria-required="true"],[required],.requiredField,[class*="required" i]');
      if (!filled && !demands) return 'empty';
      if (controls.length !== 1) return 'no-delete';
      controls[0].setAttribute('data-eaa-row-delete', '1');
      return 'marked';
    }
    node = parent;
  }
  return 'no-row';
}
"""


_EDITOR_JS = r"""
(el, NAMES) => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
""" + _CONTROL_NAME_JS + r"""
  const labelOf = c => controlName(c).toLowerCase();
  let box = el.parentElement;
  for (let depth = 0; box && depth < 14; depth += 1, box = box.parentElement) {
    const controls = [...box.querySelectorAll('[data-eaa-field]')];
    // A language row is two boxes: the language and its level (Hibob).
    const pairNames = controls.length === 2 ? controls.map(labelOf) : [];
    const languagePair = pairNames.some(t => /^(language|sprache|idioma|langue|taal|lingua|jezyk|dil)\b/.test(t))
      && pairNames.some(t => /(proficien|level|niveau|nivel|livello|seviye|kenntnis|fluency|beherrschung)/.test(t));
    if (controls.length < 3 && !languagePair) continue;
    // Hibob mounts each row editor as its own small <form>; the application
    // form itself is larger, and the identity rule below stops it anyway.
    if (box === document.body || box.matches('main') || (box.matches('form') && controls.length > 12)) return null;
    // A personal-details block is not a history editor.
    const said = controls.map(labelOf).join(' | ');
    // History words count only in a control's NAME. A question's text is
    // not one: "How did you hear about us? ... Company Website" made
    // Paylocity's whole preferences block an employment editor.
    const named = controls.map(labelOf)
      .filter(t => t && t.length <= 40 && !/\?/.test(t)
        && !/^(what|why|how|when|where|which|who|do|does|did|are|is|have|has|can|could|would|will|please|tell|describe|explain)\b/.test(t))
      .join(' | ');
    // TWO identity boxes make a personal block; one bare "Name" does not.
    // Bizneo's Training row is "Name | Center | Date from | Date to" and the
    // extractor calls its "Name" Full Name.
    if (controls.map(labelOf).filter(t => /^((first|last|given|family|full|middle|preferred)( first)?\s*name|e-?mail|(mobile|cell|home|work)?\s*phone|mobile|password|vorname|nachname)\b/.test(t)).length >= 2) return null;
    // Paylocity's single Work History row alone holds 17 controls.
    if (controls.length > 24) return null;
    // A date widget alone ("Month | Year | Month | Year") names no record;
    // keep climbing until the box says whose row it is.
    if (!/employer|company|arbeitgeber|firma|unternehmen|organi[sz]ation|werkgever|empresa|entreprise|job ?title|jobtitel|position|institution|school|university|college|degree|abschluss|hochschule|center|centre|centro|language|sprache|idioma|langue|taal/.test(named)) {
      // Climbing is only for a box of date PARTS (Oracle "Month | Year");
      // a box of ordinary questions is not a history editor. Paylocity's
      // "Available to Start" and salary "to" climbed into the block that
      // holds the former-employee Position, and got NORTHWIND's dates.
      // An address or date sub-block of a row climbs on to its row; a block
      // holding the application's own questions stops here.
      const ownQuestion = /salary|compensation|availab|hear about|referred|skill|notice period|relocat|sponsor|authori[sz]|gehalt|verf(u|ü)gbar/;
      if (controls.map(labelOf).some(t => ownQuestion.test(t))) return null;
      continue;
    }
    // THE ROWS SIT BESIDE IT: this control is the section's own question.
    // Slalom's "Current Position" heads Work Experience above its row list;
    // climbed into the section, it took NORTHWIND as a row and the one real row
    // got Contoso -- NORTHWIND never reached the history.
    const historyRx = /employer|company|arbeitgeber|firma|unternehmen|werkgever|empresa|entreprise|institution|school|university|college|hochschule|language|sprache|idioma|langue|taal/;
    if ([...box.children].some(c => !c.contains(el) && (rows => rows.length >= 3
        && rows.some(r => historyRx.test(labelOf(r))))([...c.querySelectorAll('[data-eaa-field]')]))) return null;
    let heading = '';
    for (let n = box, d = 0; n && d < 5 && !heading; d += 1, n = n.parentElement) {
      let prev = n.previousElementSibling;
      for (let hops = 0; prev && hops < 3 && !heading; hops += 1, prev = prev.previousElementSibling) {
        // Bizneo's heading is <div class="h1">Training</div>.
        const H = 'h1,h2,h3,h4,h5,legend,[role="heading"],[class~="h1"],[class~="h2"],[class~="h3"]';
        const h = prev.matches?.(H) ? prev : prev.querySelector?.(H);
        heading = clean(h?.innerText).slice(0, 120);
      }
    }
    // A <select>'s innerText is EVERY row it offers; only its choice is shown.
    // Slalom: "German" in the other language lists read as a German row
    // already on the page, and the German row was left blank.
    const shownText = root => {
      let t = clean(root.innerText || '');
      for (const s of root.querySelectorAll('select')) {
        const all = clean(s.innerText || '');
        const chosen = s.selectedIndex > 0 ? clean(s.options[s.selectedIndex]?.text || '') : '';
        if (all) t = t.replace(all, ' ' + chosen + ' ');
      }
      return t;
    };
    const inside = shownText(box);
    const page = shownText(document.body);
    document.querySelectorAll('[data-eaa-editor-box]').forEach(n => { if (n !== box) n.removeAttribute('data-eaa-editor-box'); });
    box.setAttribute('data-eaa-editor-box', '1');
    return {
      row_labels: controls.map(labelOf).filter(Boolean),
      heading,
      outside: page.replace(inside, ' ').slice(0, 30000),
      // What the other controls HOLD: a language row is shown only when a box
      // carries it, not when a skill chip says "German" (Slalom).
      values: [...document.querySelectorAll('[data-eaa-field]')].filter(c => !box.contains(c))
        .map(c => c.tagName === 'SELECT' ? (c.selectedIndex > 0 ? clean(c.options[c.selectedIndex]?.text) : '') : clean(c.value || '')).filter(Boolean).slice(0, 400),
      stamp: box.getAttribute('data-eaa-editor-row') || '',
      empty: controls.every(c => c.tagName === 'SELECT' ? c.selectedIndex <= 0
        : (c.matches('input,textarea') ? (/^(checkbox|radio)$/.test(c.type) || !clean(c.value || '')) : false)),
      // Saved cards can sit INSIDE the editor's box (Oracle's timeline): the
      // page's text without what the editor's own controls display.
      cards: (() => {
        let text = page;
        for (const c of controls) {
          const shown = c.matches('input,textarea,select') ? '' : clean(c.innerText || '');
          if (shown) text = text.replace(shown, ' ');
        }
        return text.slice(0, 30000);
      })(),
    };
  }
  return null;
}
"""


def _language_abilities(field: DetectedField) -> list[str]:
    """The rows of a list that names skills (Reading, Speaking...), else []."""
    rows = [str(o).strip() for o in (field.options or []) if str(o).strip()
            and not re.match(r"(?i)(?:select|choose|please|--)", str(o).strip())]
    skill = re.compile(r"(?i)(?:read|speak|writ|listen|spoken|oral|comprehen|understand)\w*(?:\s*(?:and|&|/|,)\s*\w+)*")
    return rows if len(rows) >= 2 and all(skill.fullmatch(o) for o in rows) else []


def _date_part_answer(value: str, field: DetectedField) -> str | None:
    """The month or year piece of a CV date for a "... Month" / "... Year" list.

    None when the control is a whole date; "" when the piece cannot be placed.
    """
    from .common import _MONTH_NAMES, _parse_history_date

    label = normalize_text(field.label)
    month_part = re.search(r"(?<!\w)(month|monat|mois|mese|mes|maand|ay)(?!\w)", label)
    year_part = re.search(r"(?<!\w)(year|jahr|annee|anno|ano|jaar|yil)(?!\w)", label)
    if not month_part and not year_part:
        return None
    # "Start date (Month/Year)" is one whole date, not its month ("April" was
    # typed there and refused on Jacobs, 2026-12-20).
    if month_part and year_part:
        return None
    parsed = _parse_history_date(value)
    if not parsed:
        return ""
    year, month, _day = parsed
    options = list(field.options or [])
    if year_part and not month_part:
        wanted = [f"{year:04d}"]
    else:
        if not month:
            return ""
        wanted = [name.title() for name in _MONTH_NAMES[month][:1]] + [f"{month:02d}", str(month)]
        wanted += list(_MONTH_NAMES[month][1:])
    if not options:
        # A typed month is digits: Workday's MM box dropped "April" and stood
        # empty after the Workday page had filled it.
        if month and not (year_part and not month_part) and field.kind in {"text", "number", "tel"}:
            return f"{month:02d}"
        return wanted[0]
    for candidate in wanted:
        exact = [o for o in options if normalize_text(o) == normalize_text(candidate)]
        if exact:
            return exact[0]
    for candidate in wanted:
        choice = find_option(candidate, options)
        if choice:
            return choice
    return ""
