"""Workday's My Experience page, written out section by section.

LIKE `workday_my_info`, THIS IS DELIBERATELY NOT GENERIC. Everything was read
off Aristocrat's live My Experience step, and everything it writes comes from
the applicant's own record.

What the page is, measured::

    Work Experience   repeatable   workExperience-<n>--jobTitle, --companyName,
                                   --location, --currentlyWorkHere,
                                   --startDate-dateSection{Month,Year}-input,
                                   --endDate-..., --roleDescription
    Education         repeatable   education-<n>--schoolName (a LOOKUP in some
                                   tenants), --degree (listbox),
                                   --fieldOfStudy (PROMPT), --gradeAverage,
                                   --firstYearAttended / --lastYearAttended
    Languages         repeatable   language-<n>--language (listbox) plus three
                                   proficiency listboxes whose ids are GUIDs and
                                   whose only readable identity is the
                                   aria-label: Reading / Speaking / Writing
    Resume/CV                      already attached by the shared uploader

Three things about this page cost a live run each:

* **A section is empty until its own "Add Another" is pressed**, and all three
  buttons share `data-automation-id="add-button"`. The one that belongs to a
  section is the one under its heading, so they are matched by the nearest
  preceding h4 -- not by document order, which changes as rows are added.
* **"Field of Study" advertises nothing.** No role, no aria-haspopup: its whole
  signature is `placeholder="Search"`. It is not a text box -- typing
  "Computer Engineering" and moving on leaves it empty. It has to be typed
  into and then CHOSEN from the list, and the receipt is the chip.
* **The proficiency scale has three rungs**: Advanced / Intermediate /
  Beginner. A level is placed ON the scale and never above it, so C1 is
  Advanced and A1 is Beginner. Claiming otherwise is a false statement about
  the applicant.
"""

from __future__ import annotations

from app import applicant

import re
import time

from playwright.sync_api import Page

from .... import obs
from . import workday_widgets as widgets

#: Workday's three rungs, and where the applicant's documented levels sit.
#: Never above what is held: C1 is Advanced, A1 is Beginner.
_CEFR_TO_RUNG = (
    ("c2", "Advanced"), ("c1", "Advanced"),
    ("b2", "Intermediate"), ("b1", "Intermediate"),
    # A2 is elementary, not beginner: a scale of Elementary / Limited Working /
    # Professional / Native had nothing at "1" and German stayed blank (Astreya).
    ("a2", "Elementary"), ("a1", "Beginner"),
)
_WORD_TO_RUNG = {
    "native": "Advanced", "fluent": "Advanced", "professional": "Advanced",
    "advanced": "Advanced", "proficient": "Advanced",
    "intermediate": "Intermediate", "conversational": "Intermediate",
    "basic": "Beginner", "beginner": "Beginner", "elementary": "Beginner",
}

#: B.Sc. -> the option Workday offers. The list is
#: Select One / High School / Associates / Bachelors / Masters / Doctorate.
_DEGREE_TO_OPTION = (
    ("phd", "Doctorate"), ("doctor", "Doctorate"),
    ("master", "Masters"), ("m.sc", "Masters"), ("msc", "Masters"),
    ("mba", "Masters"),
    ("bachelor", "Bachelors"), ("b.sc", "Bachelors"), ("bsc", "Bachelors"),
    ("b.a", "Bachelors"), ("lisans", "Bachelors"),
    ("associate", "Associates"), ("high school", "High School"),
)

#: What a tenant may call the same degree row, in its own words. An exact
#: English "Bachelors" is tried first; a row CONTAINING one of these words is
#: the fallback (de-DE "Bachelor", "Bachelor-Abschluss").
_DEGREE_ROW_WORDS = {
    "Doctorate": ("doctor", "phd", "promotion", "doktor", "doctorat", "dottorato"),
    "Masters": ("master", "diplom", "magister", "laurea magistrale"),
    "Bachelors": ("bachelor", "licence", "laurea", "grado", "lisans", "licenciatura"),
    "Associates": ("associate",),
    "High School": ("high school", "abitur", "baccalaur", "lise"),
}

_SCIENCE_DEGREE_RX = re.compile(r"b\.?\s?sc|\bbs\b|b\.?eng|science|engineer|mühendis", re.I)
_SCIENCE_BACHELOR = (
    "Bachelor of Science", "Bachelor of Science (BS)", "Bachelor of Science (BSc)",
    "Bachelor of Science (B.Sc.)", "Bachelor of Engineering", "Bachelor of Engineering (BEng)",
    "BSc", "B.Sc.", "BEng", "BS",
)

#: A row that is a science/engineering (or plain) bachelor in the tenant's own
#: shorthand. "B.S." (Best Buy, TELUS) and "Bachelors (ex. Bachelors of Arts or
#: Science)" (McKesson) matched nothing: Degree stayed empty and three
#: applications were given up on My Experience (2026-12-20).
_SCIENCE_ROW_RX = re.compile(r"^\s*b\.?\s?(?:sc?|eng|a\.?\s?sc)\.?(?:\s*(?:\(|-|/|,|in\b).*)?$", re.I)


def _science_bachelor_row(rows) -> str:
    """The bachelor row a science graduate holds; never an arts-only one."""
    rows = [str(r) for r in rows]
    short = next((r for r in rows if _SCIENCE_ROW_RX.match(r)), "")
    if short:
        return short
    for r in rows:
        # A BACCALAUREATE IS A BACHELOR ONLY AS A DEGREE: "Vocational
        # Baccalaureate" (Fastweb+Vodafone) and the French/International
        # baccalauréat are school-leaving exams -- the degree was filed as one.
        low = r.casefold()
        if re.search(r"vocational|international|high ?school|secondary|professionnel|technolog", low) \
                and "bachelor" not in low:
            continue
        if "bachelor" in low or ("baccalaur" in low and "degree" in low):
            if not re.search(r"\barts?\b|\(ba\)|\bfine\b", r, re.I) or re.search(r"science|engineer", r, re.I):
                return r
    local = next((r for r in rows if re.search(
        r"\blaurea(?! *(?:magistrale|specialistica))\b|\blisans\b(?! *[üu]st[üu])|\blicenciatura\b|\bgrado\b|^\s*licence\b", r, re.I)), "")
    if local:
        return local
    return next((r for r in rows if re.match(r"\s*undergraduate (?:degree|diploma)\b(?!.*\bsome\b)", r, re.I)), "")


#: WHEN THE LIST NAMES NO "BACHELORS" AT ALL. A live tenant's Degree list is
#: 225 rows of abbreviations -- BSc, BEng, MSc, LLM, "Advanced Diploma /
#: Associate Degree" -- and the record's word for the applicant's diploma is
#: on none of them. The LEVEL is what the record states, so the row is chosen
#: at that level: the tenant's own generic first, then the abbreviation for
#: it. Nothing here climbs a level.
_DEGREE_ALTERNATIVES = {
    "Doctorate": ("Doctorate", "Doctoral Degree", "PhD", "Ph.D.", "DPhil", "Doctor of Philosophy"),
    "Masters": (
        "Masters", "Master", "Master's Degree", "Masters Degree", "Master Degree",
        "MSc", "M.Sc.", "MEng", "MS", "MA",
    ),
    "Bachelors": (
        "Bachelors", "Bachelor", "Bachelor's Degree", "Bachelors Degree", "Bachelor Degree",
        "BSc", "B.Sc.", "BEng", "BS", "BA",
    ),
    "Associates": (
        "Associates", "Associate", "Associate Degree", "Associate's Degree",
        "Advanced Diploma / Associate Degree",
    ),
    "High School": (
        "High School", "High School Diploma", "Secondary School", "Secondary Education",
    ),
}

#: A section's own title, in the languages tenants write it. Matched on the
#: section group's label (`aria-labelledby="Berufserfahrung-section"`) or the
#: heading above its Add button. English alone left Debeka's (de-DE) Work
#: Experience and Education empty: no Add button was ever pressed.
SECTION_TITLES = {
    "work experience": (
        "work experience", "berufserfahrung", "berufliche erfahrung", "arbeitserfahrung",
        "expérience professionnelle", "experience professionnelle", "werkervaring",
        "esperienza lavorativa", "esperienze lavorative", "experiencia laboral",
        "experiência profissional", "doświadczenie zawodowe", "iş deneyimi",
    ),
    "education": (
        "education", "ausbildung", "bildung", "schulbildung", "formation", "opleiding",
        "istruzione", "formazione", "educación", "formación", "educação", "formação",
        "wykształcenie", "eğitim",
    ),
    # "Language", "Language Skills", "Language Proficiency" (singular
    # headings): matched only as "languages", those tenants got no language
    # row at all (Motorola, Smith+Nephew, 2026-11-16 -- "0 dil").
    "languages": (
        "language", "languages", "sprache", "sprachen", "sprachkenntnisse", "langue", "langues", "taal", "talen",
        "lingua", "lingue", "idioma", "idiomas", "język", "języki", "dil", "diller", "jazyk", "nyelv", "limb",
    ),
}

#: THE TENANT NAMES ITS SECTIONS AS IT LIKES: "Where have you worked?",
#: "Schools Attended", "Fluent Languages" (NCR), "Work History" (Salesforce),
#: "Job History/Work Experience" (OCLC) all went out empty (2026-12-27). Read by
#: meaning when no listed title fits.
_SECTION_NOT = r"certif|licen[cs]e|skill|competen|website|\burl|social|referen|volunt|award|project|attachment|resume|\bcv\b|cover"
SECTION_MEANING = {
    "work experience": (
        r"where have you worked|\b(?:previous|prior|past) employment\b|\b(?:work|working|job|jobs|employment|professional|career|previous|prior|past|relevant)\b.*\b(?:experiences?|history|background|employers?|positions?|jobs?|roles?)\b"
        r"|^(?:experiences?|employment|employers?)\b|^exp[eé]riences?\b|exp[eé]riences? (?:de travail|professionnelles?)|ant[eé]c[eé]dents professionnels|parcours professionnel"
        r"|esperienz\w* (?:di lavoro|profession\w*|lavorativ\w*|precedent\w*)|^esperienze?\b|experiencia (?:laboral|profesional)|do[sś]wiadczenie|werkervaring|berufs(?:erfahrung|praxis)|werdegang"),
    "education": (
        r"schools? attended|^(?:schools?|academic|studies|university|universities|degrees?|major)\b|\beducation\w*\b|[eé]tudes|scolarit|\bstudi\b|titol\w* di studio|\bstudium\b|utbildning|uddannelse"),
    "languages": r"\blanguages?\b(?! (?:test|cert))",
}

#: The applicant's field, and what a list that lacks it most likely calls the
#: nearest one. Searched in this order; the first row that answers is chosen.
_FIELD_ALTERNATIVES = {
    "computer engineering": (
        "Computer Engineering", "Computer Science", "Computer and Information Science",
        "Computer and Information Sciences", "Informatik", "Technische Informatik",
        "Information Technology", "Computer Systems", "Engineering",
    ),
}

#: WHERE A LEVEL SITS, ON WHATEVER SCALE THE TENANT DREW. Measured on a live
#: tenant whose language scale is Beginner / Classroom Study / Intermediate /
#: Fluent: "Advanced" is on no row of it, so every proficiency stayed
#: "Select One" and the required step could not be left. A rung is placed on
#: the offered scale and NEVER rounded up -- C1 English is Intermediate here,
#: and only the applicant's own language, the one marked fluent, is Fluent.
_SCALE_LEVELS = {
    "native": 6, "native or bilingual": 6, "bilingual": 6, "mother tongue": 6,
    "muttersprache": 6, "anadil": 6, "ana dil": 6,
    "fluent": 5, "full professional": 5, "fliessend": 5, "fließend": 5, "c2": 5,
    # Expert sits above Proficient (Manhattan: None / Slight Exposure /
    # Proficient / Expert): C1 English is Proficient, the native one Expert.
    "expert": 5,
    "advanced": 4, "proficient": 4, "professional": 4, "professional working": 4,
    "fortgeschritten": 4, "c1": 4,
    "intermediate": 3, "conversational": 3, "conversant": 3, "working": 3, "mittelstufe": 3,
    "b1": 3, "b2": 3,
    # "Basic / Good / Fluent": the unknown middle rows were skipped and C1
    # English was saved as Basic (Vivicta, 2026-12-25).
    "excellent": 5, "very good": 4, "sehr gut": 4, "business fluent": 4, "negotiation": 4,
    "verhandlungssicher": 4, "upper intermediate": 3, "good": 3, "working knowledge": 3, "competent": 3,
    "classroom study": 2, "classroom": 2, "limited working": 2, "limited": 2,
    "elementary": 2, "grundkenntnisse": 2, "a2": 2,
    # "1 - Foundational ... 5 - Expert": the lowest rung (2026-12-26).
    "foundational": 1, "foundation": 1,
    "slight exposure": 1, "some exposure": 1, "exposure": 1,
    "beginner": 1, "basic": 1, "novice": 1, "anfanger": 1, "anfänger": 1, "a1": 1,
}

#: What the engine's own rung names weigh on that scale.
_RUNG_LEVELS = {"advanced": 4, "intermediate": 3, "elementary": 2, "beginner": 1}

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
    "ocak": 1, "subat": 2, "şubat": 2, "mart": 3, "nisan": 4, "mayis": 5,
    "mayıs": 5, "haziran": 6, "temmuz": 7, "agustos": 8, "ağustos": 8,
    "eylul": 9, "eylül": 9, "ekim": 10, "kasim": 11, "kasım": 11, "aralik": 12,
    "aralık": 12,
}

#: The nearest preceding heading is what a section's Add Another belongs to.
_SECTION_ROWS_JS = """(prefix) => {
  const seen = [];
  document.querySelectorAll('[id]').forEach(el => {
    const m = el.id.match(new RegExp('^(' + prefix + '-\\\\d+)--'));
    if (m && !seen.includes(m[1])) seen.push(m[1]);
  });
  return seen;
}"""

_ADD_BUTTON_JS = """([titles, meaning, never]) => {
  const clean = v => String(v || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const want = (Array.isArray(titles) ? titles : [titles]).map(clean).filter(Boolean);
  const buttons = [...document.querySelectorAll('[data-automation-id="add-button"]')];
  const titleOf = btn => {
    const group = btn.closest('[role="group"][aria-labelledby]');
    if (group) {
      const ref = group.getAttribute('aria-labelledby') || '';
      const named = document.getElementById(ref);
      const t = clean(named ? named.innerText : ref.replace(/-section$/i, ''));
      if (t) return t;
    }
    // Walk backwards through the document for the closest heading above it.
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    let found = '';
    let node;
    while ((node = walker.nextNode())) {
      if (node === btn) break;
      if (/^h[2-5]$/i.test(node.tagName)) {
        const t = clean(node.innerText);
        if (t && t.length <= 40) found = t;
      }
    }
    return found;
  };
  for (let i = 0; i < buttons.length; i++) {
    const found = titleOf(buttons[i]);
    if (want.some(w => found.startsWith(w))) { buttons[i].setAttribute('data-eaa-add', '1'); return i; }
  }
  if (!meaning) return -1;
  const says = new RegExp(meaning, 'i'), not = new RegExp(never, 'i');
  for (let i = 0; i < buttons.length; i++) {
    const found = titleOf(buttons[i]).slice(0, 80);
    if (says.test(found) && !not.test(found)) { buttons[i].setAttribute('data-eaa-add', '1'); return i; }
  }
  return -1;
}"""


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _month_year(value: str) -> tuple[str, str]:
    """"April 2025" and "01/01/2020" both mean a month and a year."""
    raw = str(value or "").strip()
    if not raw:
        return "", ""
    words = re.match(r"([A-Za-zÇĞİÖŞÜçğıöşü]+)\s+(\d{4})", raw)
    if words:
        return str(_MONTHS.get(_norm(words.group(1)), "") or ""), words.group(2)
    slashed = re.match(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", raw)
    if slashed:
        return str(int(slashed.group(2))), slashed.group(3)
    iso = re.match(r"(\d{4})-(\d{1,2})", raw)
    if iso:
        return str(int(iso.group(2))), iso.group(1)
    year = re.search(r"(\d{4})", raw)
    return "", year.group(1) if year else ""


def _language_rung(level: str, cefr: str) -> str:
    probe = _norm(cefr)
    for code, rung in _CEFR_TO_RUNG:
        if probe.startswith(code):
            return rung
    probe = _norm(level)
    for word, rung in _WORD_TO_RUNG.items():
        if word in probe:
            return rung
    return ""


def _degree_option(degree: str) -> str:
    probe = _norm(degree)
    for token, option in _DEGREE_TO_OPTION:
        if token in probe:
            return option
    return ""


def _fill(page: Page, dom_id: str, value: str) -> bool:
    box = page.locator(f"#{dom_id}").first
    if not box.count() or not value:
        return False
    try:
        box.fill(str(value), timeout=4_000)
        page.wait_for_timeout(90)
        return _norm(box.input_value(timeout=800)) == _norm(value)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.fill")
        return False


_ROW_DATE_SECTIONS_JS = r"""(row) => [...document.querySelectorAll('input[id^="' + row + '--"][id*="dateSection"]')]
  .map(el => ({id: el.id, value: String(el.value || '')}))"""


def _fill_other_row_dates(page: Page, row: str, start: str, end: str) -> int:
    """Any OTHER date this row draws, from the record's own dates.

    Morningstar's education row asks a full "graduation date" (Day / Month /
    Year) beside the attended years; the Day stayed empty, the page agent
    tried six times and the job stopped (2026-11-10). The record stores full
    dates ("01/01/2025"); a start-like name takes the start, anything else
    the end. Only empty sections are written.
    """
    def parts(text: str) -> dict[str, str]:
        m = re.match(r"\s*(\d{1,2})[./-](\d{1,2})[./-](\d{4})", text or "")
        if m:
            return {"Day": m.group(1), "Month": m.group(2), "Year": m.group(3)}
        m = re.match(r"\s*(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", text or "")
        if m:
            return {"Day": m.group(3) or "", "Month": m.group(2), "Year": m.group(1)}
        month, year = _month_year(text)
        return {"Day": "", "Month": str(month or ""), "Year": str(year or "")}

    try:
        sections = page.evaluate(_ROW_DATE_SECTIONS_JS, row) or []
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.row_dates")
        return 0
    written = 0
    for item in sections:
        dom_id, value = str(item.get("id") or ""), str(item.get("value") or "")
        if value.strip() or "firstYearAttended" in dom_id or "lastYearAttended" in dom_id:
            continue
        m = re.search(r"dateSection(Day|Month|Year)-input$", dom_id)
        if not m:
            continue
        source = start if re.search(r"(?i)start|first|from|begin", dom_id) else end
        wanted = parts(source).get(m.group(1), "")
        if wanted and _fill_spinbutton(page, dom_id, wanted):
            written += 1
    if written:
        obs.event("workday.row_dates", row=row, written=written)
    return written


def _fill_spinbutton(page: Page, dom_id: str, value: str) -> bool:
    """A Workday date is two spinbuttons, and neither can be clicked.

    `aria-label="Month"` and `aria-label="Year"` are painted at zero size --
    the visible box is their wrapper -- so `locator.click()` fails on them and
    every date this module wrote stayed at whatever was there before: a live
    row kept 04/2023 -> 09/2009 and Workday answered "Must end after start
    date". Focus is not a click and works on a control with no box, and the
    keystrokes after it are real. Measured: the year moved 2023 -> 2025.
    """
    if not value:
        return False
    try:
        focused = bool(page.evaluate(
            "(id) => { const el = document.getElementById(id);"
            " if (!el) return false; el.focus(); return document.activeElement === el; }",
            dom_id,
        ))
        if not focused:
            return False
        page.wait_for_timeout(90)
        page.keyboard.press("Control+a")
        page.keyboard.type(str(value), delay=55)
        page.wait_for_timeout(160)
        now = str(page.evaluate(
            "(id) => String(document.getElementById(id)?.value ?? '')", dom_id
        ) or "")
        return now.lstrip("0") == str(value).lstrip("0")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.spinbutton")
        return False


_LIST_CONTAINER_JS = """() => {
  const opt = document.querySelector('[role="option"],[data-automation-id="promptOption"]');
  if (!opt) return null;
  let n = opt;
  for (let i = 0; i < 8 && n; i++, n = n.parentElement) {
    if (n.scrollHeight > n.clientHeight + 8) {
      const r = n.getBoundingClientRect();
      return {x: r.x + r.width / 2, y: r.y + r.height / 2,
              atEnd: n.scrollTop + n.clientHeight >= n.scrollHeight - 4};
    }
  }
  return null;
}"""

_VISIBLE_ROW_JS = r"""(wanted) => {
  const want = String(wanted).replace(/\s+/g, ' ').trim().toLowerCase();
  const rows = [...document.querySelectorAll('[role="option"],[data-automation-id="promptOption"]')];
  for (let i = 0; i < rows.length; i++) {
    const el = rows[i];
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    if (r.bottom < 0 || r.top > innerHeight) continue;
    const label = String(el.getAttribute('data-automation-label')
      || el.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase();
    if (label !== want) continue;
    el.setAttribute('data-eaa-pick', '1');
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
  }
  return null;
}"""


def _commit_prompt_with_enter(page: Page, dom_id: str, value: str) -> bool:
    """Choose Field of Study by SCROLLING its list to the row.

    THREE THINGS THIS BOX IS NOT, all measured on the live page:

    * It is not a filter. Typing "Computer Engineering" changes nothing: the
      rendered rows stay at the alphabetical head -- Accounting, Actuarial
      Science, Advertising -- because the list is the site's own lookup ("The
      field will alphabetically return the first 100 results") and it is
      VIRTUALISED, roughly thirty rows at a time.
    * It is not committed by Enter. Workday keeps a row highlighted while you
      type and it is not the row you typed: with "Computer Engineering" in the
      box the highlight sat on "Classics". Enter would file the applicant
      under a degree they do not hold.
    * Its rows are rendered TWICE, and `get_by_role(...).first` picked the copy
      that another row was painted over -- "Computer Systems Analysis
      intercepts pointer events". Only a row that is actually on screen can be
      clicked.

    So: open it, scroll until the row is rendered, click that row, and believe
    only the chip.
    """
    box = page.locator(f"#{dom_id}").first
    if not box.count() or not value:
        return False
    wanted = _norm(value)
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        box.click(timeout=4_000)
        page.wait_for_timeout(700)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.prompt_open")
        return False

    clicked = False
    for _ in range(60):
        try:
            spot = page.evaluate(_VISIBLE_ROW_JS, str(value))
        except Exception:
            spot = None
        if spot:
            try:
                page.locator('[data-eaa-pick="1"]').first.click(timeout=3_000)
                clicked = True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.prompt_click")
            finally:
                try:
                    page.evaluate(
                        "() => document.querySelectorAll('[data-eaa-pick]')"
                        ".forEach(el => el.removeAttribute('data-eaa-pick'))"
                    )
                except Exception:
                    pass
            if clicked:
                break
        try:
            container = page.evaluate(_LIST_CONTAINER_JS)
            if not container:
                break
            page.mouse.move(float(container["x"]), float(container["y"]))
            page.mouse.wheel(0, 300)
            page.wait_for_timeout(180)
            if container.get("atEnd"):
                break
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.prompt_scroll")
            break

    page.wait_for_timeout(700)
    chip = str(page.evaluate(widgets._CHIP_JS, f"#{dom_id}") or "")
    ok = _norm(chip) == wanted
    obs.event(
        "workday.field_of_study" if ok else "workday.field_of_study_refused",
        level="INFO" if ok else "WARNING",
        wanted=str(value)[:40], chip=chip[:40], clicked=clicked,
    )
    if not ok:
        print(f"      ! [WORKDAY] Field of Study seçilemedi: {value}")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
    return ok


def choose_field_of_study(page: Page, dom_id: str, field: str) -> str:
    """Search the applicant's field, then its nearest neighbours; return the chip.

    Workday's Field of Study is its own lookup: the word typed and Enter
    searches it, and a row that says the word is chosen. A tenant that has no
    "Computer Engineering" row usually has "Computer Science" (or, in German,
    "Informatik"), so those are searched next -- a close field is the
    applicant's real subject, an empty box is a required question unanswered.
    The scroll walk stays as the last resort.
    """
    if not page.locator(f"#{dom_id}").first.count():
        return ""
    terms = [field] + [
        term for term in _FIELD_ALTERNATIVES.get(_norm(field), ())
        if _norm(term) != _norm(field)
    ]
    for term in terms:
        chip = widgets.search_prompt_for(page, f"#{dom_id}", term)
        if chip:
            try:
                page.keyboard.press("Escape")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.field_escape")
            if _norm(term) != _norm(field):
                print(f"      [WORKDAY] Field of Study: {field} yok; en yakını seçildi: {chip}")
            obs.event("workday.field_of_study", wanted=field[:40], chip=chip[:40], term=term[:40])
            return chip
    if _commit_prompt_with_enter(page, dom_id, field):
        return field
    return ""


#: What a page calls the school box, in the tenant's own language. The words
#: are matched inside the label, so "School or University" and
#: "Hochschule/Universität" both answer.
_SCHOOL_WORDS = (
    "school", "universit", "college", "hochschule", "schule", "okul",
    "uczelnia", "escola", "escuela", "universidade", "établissement",
    "etablissement", "institution", "akademi", "academy",
)
#: A school lookup that finds nothing offers this instead: the name is then
#: typed into the plain box the checkbox reveals.
_NOT_LISTED_WORDS = (
    "not listed", "nicht aufgef", "nicht gelistet", "nicht in der liste",
    "listede yok", "pas répertorié", "pas repertorie", "no aparece",
    "non elencat", "nao esta na lista", "não está na lista",
)

_ROW_CONTROL_JS = r"""(cfg) => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const words = cfg.words.map(w => w.toLowerCase());
  const labelOf = el => {
    const field = el.closest('[data-automation-id^="formField-"]');
    let text = '';
    if (field) {
      const named = field.querySelector('label, legend');
      text = clean(named ? named.innerText : '');
      if (!text) text = clean(field.getAttribute('data-automation-id')).replace(/^formField-/i, '');
    }
    const by = el.getAttribute('aria-labelledby') || '';
    if (!text && by) {
      text = clean(by.split(/\s+/).map(id => document.getElementById(id))
        .filter(Boolean).map(node => node.innerText).join(' '));
    }
    if (!text) text = clean(el.getAttribute('aria-label'));
    return text.toLowerCase();
  };
  // A PROMPT IS A SHAPE, NOT A NAME. Workday draws the same question as a
  // plain box in one tenant and as a lookup ("Search" + the list icon) in the
  // next; typed text never reaches the second one.
  const isPrompt = el => {
    if (el.tagName === 'BUTTON') return true;
    if (el.getAttribute('aria-haspopup')) return true;
    const ph = clean(el.getAttribute('placeholder')).toLowerCase();
    if (/^(search|suchen|suche|ara|rechercher|buscar|cerca|zoeken)$/.test(ph)) return true;
    const field = el.closest('[data-automation-id^="formField-"]');
    return !!(field && field.querySelector(
      '[data-automation-id="promptIcon"],[data-automation-id="selectShowAll"],'
      + '[data-automation-id="multiSelectContainer"],[data-automation-id="multiselectInputContainer"]'
    ));
  };
  for (const el of document.querySelectorAll('input, textarea, button')) {
    const id = el.id || '';
    if (!id.startsWith(cfg.row + '--')) continue;
    if (el.type === 'hidden' || el.type === 'checkbox' || el.type === 'radio') continue;
    const label = labelOf(el);
    if (!words.some(word => label.includes(word))) continue;
    return {id: id, label: label, prompt: isPrompt(el)};
  }
  return null;
}"""

_ROW_CHECKBOX_JS = r"""(cfg) => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const words = cfg.words.map(w => w.toLowerCase());
  for (const box of document.querySelectorAll('input[type="checkbox"]')) {
    const id = box.id || '';
    if (!id.startsWith(cfg.row + '--')) continue;
    const field = box.closest('[data-automation-id^="formField-"]');
    const named = field ? field.querySelector('label, legend') : null;
    const text = clean(named ? named.innerText : box.getAttribute('aria-label'));
    if (words.some(word => text.includes(word))) return id;
  }
  return '';
}"""

#: The word every school carries; without it what is left names THIS school.
_SCHOOL_GENERIC_RX = re.compile(
    r"\b(university|universitesi|üniversitesi|universität|universitat|universite|"
    r"université|universidad|università|universidade|college|hochschule|schule|"
    r"okulu|okul|academy|akademisi|institute|enstitüsü|enstitusu)\b",
    re.I,
)


def _school_terms(name: str) -> list[str]:
    """The name, then the name without the word that every school carries.

    A lookup holds the school under its own spelling; when the full string
    finds nothing, the distinguishing word does ("Anadolu") and the single
    row that contains it is the school.
    """
    terms = [name]
    shorter = " ".join(_SCHOOL_GENERIC_RX.sub(" ", name).split())
    if shorter and _norm(shorter) != _norm(name):
        terms.append(shorter)
    return terms


def fill_school(page: Page, row: str, name: str) -> bool:
    """Write the school, whatever shape this tenant gave the box.

    Measured on a live Education step: "School or University *" was a lookup,
    not a text box -- `placeholder="Search"` and the list icon, the same
    signature as Field of Study. `fill()` left it empty and the page answered
    "The field School or University is required and must have a value", so
    the name is SEARCHED, the row committed with Enter, and only the chip
    counts. A tenant that keeps a plain box still gets a plain write.
    """
    if not name:
        return False
    control = None
    try:
        control = page.evaluate(_ROW_CONTROL_JS, {"row": row, "words": list(_SCHOOL_WORDS)})
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.school_control")
    dom_id = str((control or {}).get("id") or "") or f"{row}--schoolName"
    if not (control or {}).get("prompt"):
        if _fill(page, dom_id, name):
            return True
        if not page.locator(f"#{dom_id}").first.count():
            return False

    for term in _school_terms(name):
        chip = widgets.search_prompt_for(page, f"#{dom_id}", term)
        if chip:
            try:
                page.keyboard.press("Escape")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.school_escape")
            obs.event("workday.school", wanted=name[:40], chip=chip[:40], term=term[:40])
            return True

    # Nothing in the lookup is this school: the page's own way out is its
    # "my school is not listed" box, which turns the lookup into a text field.
    try:
        checkbox = str(page.evaluate(
            _ROW_CHECKBOX_JS, {"row": row, "words": list(_NOT_LISTED_WORDS)}
        ) or "")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.school_not_listed")
        checkbox = ""
    if checkbox:
        try:
            box = page.locator(f"#{checkbox}").first
            if not box.is_checked(timeout=600):
                box.check(timeout=2_500)
            page.wait_for_timeout(400)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.school_check")
        written = page.evaluate(_ROW_CONTROL_JS, {"row": row, "words": list(_SCHOOL_WORDS)}) or {}
        typed = str(written.get("id") or "")
        if typed and not written.get("prompt") and _fill(page, typed, name):
            print(f"      [WORKDAY] School or University: listede yok, elle yazıldı: {name}")
            return True
    # THE LOOKUP'S OWN "OTHER". BDO: "If you do not find your school listed
    # please type 'Other'" -- no not-listed box, Anadolu University not in the
    # list, the required box stayed empty and Next never moved (2026-11-20).
    for other in ("Other", "Others", "Other School", "Other University", "Andere", "Autre", "Otro", "Diğer"):
        chip = widgets.search_prompt_for(page, f"#{dom_id}", other)
        if chip and re.search(r"(?i)\b(other|andere|autre|otro|diğer|diger)\b", chip):
            try:
                page.keyboard.press("Escape")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.school_other_escape")
            print(f"      [WORKDAY] School or University: listede yok, '{chip}' seçildi")
            obs.event("workday.school_other", wanted=name[:40], chip=chip[:40])
            return True
    print(f"      [WORKDAY] School or University yazılamadı: {name}")
    return False


def _scale_level(row: str) -> int:
    """What this row claims, 1..6, or 0 when it is not a level at all."""
    text = _norm(row)
    if not text:
        return 0
    # "3. INTERMEDIATE OR LOWER" covers every rung below it: it is the row
    # for German A2 (European Energy, 2026-11-20: left blank, then the
    # generic engine wrote "1. Fluent" there).
    if re.search(r"\b(?:or|and) (?:lower|less|below|under)\b|\bor less\b|\bbelow\b", text):
        return 1
    level = _SCALE_LEVELS.get(text, 0)
    if level:
        return level
    # A CEFR code is the row's level; the word beside it is the tenant's own
    # gloss ("A2 - Intermediate", "A1 - Elementary" on Accenture) and read
    # first it put German A2 on A1 and the longer word won.
    cefr = re.search(r"\b([abc][12])\b", text)
    if cefr:
        return _SCALE_LEVELS[cefr.group(1)]
    for phrase in sorted(_SCALE_LEVELS, key=len, reverse=True):
        if phrase in text:
            return _SCALE_LEVELS[phrase]
    return 0


def _scale_choice(rows, wanted_level: int) -> str:
    """The highest offered row the applicant can honestly claim.

    Rows this scale does not name (a stale list left open elsewhere on the
    page paints its own rows into the same query) carry no level and are not
    candidates. If every row on the scale is ABOVE what is held, nothing is
    answered -- overstating a language is a false statement about the
    applicant, and a blank is the honest outcome.
    """
    ranked = [(level, row) for row in rows if (level := _scale_level(row))]
    # LOW / MEDIUM / HIGH, WITH OR WITHOUT "NATIVE" ABOVE (Avon, Citi, Invesco):
    # thirds of the scale. Invesco's "Native / Bilingual" was the only row with
    # a known level, so English and German fitted nowhere.
    worded = {"low": 1, "moderate": 2, "medium": 2, "high": 3}
    rungs = {worded[_norm(row)]: row for row in rows if _norm(row) in worded}
    if len(rungs) == 3 and not (wanted_level >= 6 and ranked):
        return rungs[{1: 1, 2: 1, 3: 2}.get(wanted_level, 3)]
    if not ranked:
        # A NUMBERED SCALE IS A POSITION. Deutsche Bank draws "1 - Low /
        # 2 - Moderate / 3 - High" for Read/Speak/Write; no word was known and
        # the step held. The held level (1..6) maps to the same fraction of
        # the scale, rounded down -- never above what is held.
        numbered = [(int(m.group(1)), row) for row in rows
                    if (m := re.match(r"\s*(\d{1,2})\s*[-–.:)]\s*\S", str(row)))]
        if len(numbered) >= 3:
            top = max(n for n, _ in numbered)
            rung = max(1, (wanted_level * top) // 6)
            hit = [row for n, row in numbered if n == rung]
            return hit[0] if hit else ""
    fitting = [item for item in ranked if item[0] <= wanted_level]
    if not fitting:
        return ""
    best = max(fitting, key=lambda item: item[0])
    if wanted_level - best[0] >= 2:
        obs.event("workday.language_understated", level="WARNING", held=int(wanted_level), chosen=str(best[1])[:60],
                  rows=[str(row)[:60] for row in rows][:14])
    return best[1]


_ROW_LISTBOXES_JS = r"""(row) => {
  const out = [];
  for (const el of document.querySelectorAll('button[id]')) {
    const id = el.id || '';
    // The row's own controls, minus the language picker itself. The
    // proficiency ids are GUIDs; their aria-label is the only name they have
    // ("Comprehension Select One Required"), and how MANY of them a tenant
    // draws is its own decision: three here, five there.
    if (!id.startsWith(row + '--') || id.endsWith('--language')) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 20 || r.height < 12) continue;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') continue;
    const aria = String(el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    out.push({id: id, label: aria.split(' Select One')[0].split(' Required')[0]});
  }
  return out;
}"""


def _row_listboxes(page: Page, row: str) -> list[tuple[str, str]]:
    try:
        found = page.evaluate(_ROW_LISTBOXES_JS, row) or []
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.row_listboxes")
        return []
    return [(str(item.get("id") or ""), str(item.get("label") or "")) for item in found]


def _rows(page: Page, prefix: str) -> list[str]:
    try:
        return [str(x) for x in (page.evaluate(_SECTION_ROWS_JS, prefix) or [])]
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.rows")
        return []


def _ensure_rows(page: Page, prefix: str, heading: str, wanted: int) -> list[str]:
    """Press the section's own Add Another until it has enough rows."""
    rows = _rows(page, prefix)
    guard = 0
    while len(rows) < wanted and guard < wanted + 3:
        guard += 1
        try:
            titles = list(SECTION_TITLES.get(heading, (heading,)))
            if int(page.evaluate(_ADD_BUTTON_JS, [titles, SECTION_MEANING.get(heading, ""), _SECTION_NOT])) < 0:
                if not rows:
                    # Named for the next reading of the log: a section the
                    # words above do not know stays empty in silence.
                    obs.event("workday.section_missing", section=heading, headings=page.evaluate(
                        "() => [...document.querySelectorAll('[data-automation-id=\"add-button\"]')].slice(0, 12).map(b => {"
                        " const g = b.closest('[role=group][aria-labelledby]'); const n = g && document.getElementById(g.getAttribute('aria-labelledby'));"
                        " return (n ? n.innerText : g ? g.getAttribute('aria-labelledby') : b.innerText || '').trim().slice(0, 60); })"))
                break
            button = page.locator('[data-eaa-add="1"]').first
            if not button.count():
                break
            button.click(timeout=5_000)
            page.wait_for_timeout(900)
            page.evaluate(
                "() => document.querySelectorAll('[data-eaa-add]')"
                ".forEach(el => el.removeAttribute('data-eaa-add'))"
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.add_row")
            break
        before, rows = len(rows), _rows(page, prefix)
        if len(rows) <= before:
            page.wait_for_timeout(1_200)
            rows = _rows(page, prefix)
            if len(rows) <= before:
                break  # That button opens another section's row.
    # A ROW THE RECORD DOES NOT HAVE IS DELETED, NOT LEFT BLANK. A draft or an
    # earlier pass left Jabil with "Education 2" empty; its required Degree
    # stopped the step. Surplus rows go from the end, by their own Delete.
    guard = 0
    while len(rows) > wanted and guard < 6:
        guard += 1
        try:
            marked = page.evaluate(_DELETE_ROW_JS, rows[-1])
            button = page.locator('[data-eaa-delete-row="1"]').first
            if not marked or not button.count():
                break
            button.click(timeout=5_000)
            page.wait_for_timeout(900)
            print(f"      [WORKDAY] fazla satır silindi: {rows[-1]}")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.delete_row")
            break
        rows = _rows(page, prefix)
    return rows


_DELETE_ROW_JS = r"""(row) => {
  document.querySelectorAll('[data-eaa-delete-row]').forEach(el => el.removeAttribute('data-eaa-delete-row'));
  const inside = document.querySelector(`[id^="${row}--"]`);
  const words = /^(delete|remove|usu[nń]|l[oö]schen|entfernen|supprimer|eliminar|verwijderen|rimuovi|elimina|odstranit|sil)$/i;
  const prefix = row.replace(/-\d+$/, '-');
  for (let n = inside; n; n = n.parentElement) {
    // Never climb into a box that holds another row of the same section.
    if ([...n.querySelectorAll(`[id^="${prefix}"]`)].some(el => !el.id.startsWith(row + '--'))) return false;
    const button = [...n.querySelectorAll('button')].find(b => words.test((b.innerText || b.getAttribute('aria-label') || '').trim()));
    if (button) {
      button.setAttribute('data-eaa-delete-row', '1');
      return true;
    }
  }
  return false;
}"""


def fill_work_experience(page: Page, history: list[dict]) -> int:
    """Every job the applicant has, internships included."""
    if not history:
        return 0
    rows = _ensure_rows(page, "workExperience", "work experience", len(history))
    done = 0
    for row, job in zip(rows, history):
        title = str(job.get("job_title") or "").strip()
        _fill(page, f"{row}--jobTitle", title)
        _fill(page, f"{row}--companyName", str(job.get("company") or "").strip())
        _fill(page, f"{row}--location", str(job.get("location") or "").strip())
        _fill(page, f"{row}--roleDescription", str(job.get("description") or "").strip())

        start_month, start_year = _month_year(str(job.get("start_date") or ""))
        _fill_spinbutton(page, f"{row}--startDate-dateSectionMonth-input", start_month)
        _fill_spinbutton(page, f"{row}--startDate-dateSectionYear-input", start_year)

        # The record writes "False" as a STRING; truthy, it ticked "I
        # currently work here" on every past job.
        if str(job.get("is_current") or "").strip().casefold() in {"true", "1", "yes"}:
            try:
                box = page.locator(f"#{row}--currentlyWorkHere").first
                if box.count() and not box.is_checked(timeout=600):
                    box.check(timeout=2_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.current")
        else:
            # A PAST JOB IS UNTICKED, not only left alone: the shared pass had
            # ticked Nadara's Fabrikam internship "I currently work here".
            try:
                box = page.locator(f"#{row}--currentlyWorkHere").first
                if box.count() and box.is_checked(timeout=600):
                    box.uncheck(timeout=2_000)
                    page.wait_for_timeout(300)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.not_current")
            end_month, end_year = _month_year(str(job.get("end_date") or ""))
            _fill_spinbutton(page, f"{row}--endDate-dateSectionMonth-input", end_month)
            _fill_spinbutton(page, f"{row}--endDate-dateSectionYear-input", end_year)

        done += 1
        print(f"      [WORKDAY] Work Experience {done}: {title} — {job.get('company')}")
    obs.event("workday.experience_rows", filled=done, wanted=len(history))
    return done


def fill_education(page: Page, education: list[dict]) -> int:
    if not education:
        return 0
    rows = _ensure_rows(page, "education", "education", len(education))
    done = 0
    for row, school in zip(rows, education):
        name = str(school.get("school") or "").strip()
        fill_school(page, row, name)

        option = _degree_option(str(school.get("degree") or ""))
        science = _SCIENCE_DEGREE_RX.search(
            f"{school.get('degree') or ''} {school.get('major') or ''} {school.get('field') or ''}"
        )
        if option == "Bachelors" and science:
            # A B.Sc. IS NOT A B.A. Nadara's list holds "Bachelor of Arts (BA)"
            # above the science row and the word "bachelor" took the first
            # one: a Computer Engineering degree was filed as Arts.
            chosen = widgets.select_listbox_button(
                page, f"#{row}--degree", _SCIENCE_BACHELOR,
                containing=("bachelor of science", "bachelor of engineering", "bsc", "beng"),
                choose=_science_bachelor_row,
            ) or widgets.select_listbox_button(
                page, f"#{row}--degree", ("Bachelors", "Bachelor", "Bachelor's Degree"),
                # Deutsche Bank: "Undergraduate degree obtained" (beside "Some
                # Undergraduate study") is the bachelor row.
                choose=_science_bachelor_row,
            )
            if not chosen:
                print("      ! [WORKDAY] Degree: lisans (bilim/mühendislik) listede bulunamadı")
        elif option:
            chosen = widgets.select_listbox_button(
                page, f"#{row}--degree", _DEGREE_ALTERNATIVES.get(option, (option,)),
                containing=_DEGREE_ROW_WORDS.get(option, ()),
            )
            if not chosen:
                print(f"      ! [WORKDAY] Degree: {option} listede bulunamadı")

        # A REQUIRED LIST WITH NO ROWS CANNOT BE ANSWERED BY ANYBODY. ProMach's
        # Degree offers only "Select One"; the section itself is optional and
        # the degree stands in the CV, so the row is taken out again.
        if f"#{row}--degree" in widgets.EMPTY_LISTS:
            print("      ! [WORKDAY] Degree listesi boş; isteğe bağlı eğitim satırı kaldırılıyor (CV'de yazıyor)")
            obs.event("workday.education_row_dropped", row=row)
            try:
                if page.evaluate(_DELETE_ROW_JS, row):
                    page.locator('[data-eaa-delete-row="1"]').first.click(timeout=5_000)
                    page.wait_for_timeout(900)
                    continue
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.drop_education")

        # Field of Study is a PROMPT: typed, then chosen, and the chip is the
        # only proof. Typing alone leaves it empty on the submitted form.
        field = str(school.get("field") or school.get("major") or "").strip()
        if field:
            chosen = choose_field_of_study(page, f"{row}--fieldOfStudy", field)
            if chosen:
                field = chosen

        # AN INVENTED NUMBER IS WORSE THAN A BLANK. The shared pass answered
        # "Overall Result (GPA)" with 3.5 on this live form; the applicant's
        # record carries no GPA, so nothing may be stated. It is cleared
        # rather than left, because that 3.5 was already on the page.
        grade = str(school.get("gpa") or school.get("grade") or "").strip()
        try:
            box = page.locator(f"#{row}--gradeAverage").first
            if box.count():
                current = str(box.input_value(timeout=600) or "").strip()
                if grade:
                    if current != grade:
                        box.fill(grade, timeout=2_500)
                elif current:
                    box.fill("", timeout=2_500)
                    print("      [WORKDAY] Overall Result (GPA): kayıtta yok, temizlendi")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.gpa")

        _, start_year = _month_year(str(school.get("start_date") or ""))
        _, end_year = _month_year(str(school.get("end_date") or ""))
        _fill_spinbutton(page, f"{row}--firstYearAttended-dateSectionYear-input", start_year)
        _fill_spinbutton(page, f"{row}--lastYearAttended-dateSectionYear-input", end_year)
        _fill_other_row_dates(page, row, str(school.get("start_date") or ""), str(school.get("end_date") or ""))

        done += 1
        print(f"      [WORKDAY] Education {done}: {name} — {option or '?'} — {field}")
    obs.event("workday.education_rows", filled=done, wanted=len(education))
    return done


#: tenant host -> languages its list does not offer (learned when selection fails).
_NOT_OFFERED: dict[str, set[str]] = {}


def fill_languages(page: Page, languages: list[tuple[str, str, bool]]) -> int:
    """(language, rung, fluent) triples.

    "I am fluent in this language." is a separate checkbox (`--native`) and it
    is a statement about the applicant, not a level: it is ticked for the
    applicant's OWN language and left alone for a language they merely speak
    well. English at C1 is Advanced and not a claim of fluency.
    """
    tenant = str(getattr(page, "url", "") or "").split("/")[2] if "//" in str(getattr(page, "url", "") or "") else ""
    languages = [item for item in languages if _norm(item[0]) not in _NOT_OFFERED.get(tenant, set())]
    if not languages:
        return 0
    rows = _ensure_rows(page, "language", "languages", len(languages))
    if not rows:
        try:
            headings = page.evaluate(
                "() => [...document.querySelectorAll('h2,h3,h4,h5,[role=group][aria-labelledby]')]"
                ".map(e => (e.innerText || e.getAttribute('aria-labelledby') || '').trim().slice(0, 40)).filter(Boolean).slice(0, 20)")
        except Exception:  # noqa: BLE001
            headings = []
        print(f"      [WORKDAY] dil bölümü bulunamadı; sayfa başlıkları: {headings}")
        obs.event("workday.languages_section_missing", headings=headings)
    # A ROW ALREADY HOLDING ONE OF THE APPLICANT'S LANGUAGES KEEPS IT. Writing
    # record N into row N over a draft in another order passes through a
    # moment where two rows say the same language; Workday flags both as
    # "Duplicate language entries" and the flag outlives the correction.
    shown: dict[str, str] = {}
    for row in rows:
        try:
            # "Turkish / Türkçe": the name, then the same name in its own language.
            shown[row] = _norm(page.locator(f"#{row}--language").first.inner_text(timeout=800)).split(" / ")[0]
        except Exception:  # noqa: BLE001
            shown[row] = ""
    pending = list(languages)
    paired: dict[str, tuple[str, str, bool]] = {}
    for row in rows:
        hit = next((item for item in pending if _norm(item[0]) == shown.get(row)), None)
        if hit is not None:
            paired[row] = hit
            pending.remove(hit)
    for row in rows:
        if row not in paired and pending:
            paired[row] = pending.pop(0)
    order = [(row, paired[row]) for row in rows if row in paired]
    done = 0
    for row, (name, rung, fluent) in order:
        if not widgets.select_listbox_button(page, f"#{row}--language", name, containing=(f"{name} /",)):
            # A LANGUAGE THE TENANT DOES NOT LIST HAS NO ROW. Astreya offers no
            # Turkish: the empty row blocked Next, was deleted, re-added and
            # blocked again until the job budget ran out (5 runs, 3 jobs).
            print(f"      ! [WORKDAY] Language: {name} seçilemedi; satır siliniyor, bu sitede eklenmeyecek")
            _NOT_OFFERED.setdefault(tenant, set()).add(_norm(name))
            try:
                if page.evaluate(_DELETE_ROW_JS, row):
                    page.locator('[data-eaa-delete-row="1"]').first.click(timeout=5_000)
                    page.wait_for_timeout(900)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.drop_unlisted_language")
            continue
        # The box is a record too: a tick left by a draft or an earlier pass
        # on English/German claims fluency the applicant does not have.
        try:
            box = page.locator(f"#{row}--native").first
            if box.count() and box.is_checked(timeout=600) != bool(fluent):
                identifier = box.get_attribute("id") or ""
                label = page.locator(f'label[for="{identifier}"]').first
                if label.count():
                    label.click(timeout=2_500)
                else:
                    box.set_checked(bool(fluent), timeout=2_500)
                page.wait_for_timeout(200)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.fluent")
        # EVERY SCALE THIS ROW DRAWS, NOT THE THREE ONE TENANT HAD. A live
        # tenant asks Comprehension / Overall / Reading / Speaking / Writing,
        # all required; only three were answered and the step could not be
        # left.
        wanted_level = 6 if fluent else _RUNG_LEVELS.get(_norm(rung), 3)
        placed: list[str] = []
        missed: list[str] = []
        missed_ids: list[str] = []
        no_fit: set[str] = set()

        def scale_row(shown, level=wanted_level, dom=""):
            pick = _scale_choice(shown, level)
            if not pick and sum(1 for item in shown if _scale_level(item)) >= 2:
                no_fit.add(dom)
            return pick

        # A scale whose click did not commit gets ONE more pass after the
        # others (Manhattan: one of five per language stayed "Select One"
        # and the step was blocked until the job budget ran out).
        listboxes = _row_listboxes(page, row)
        for attempt in (0, 1):
          for dom_id, skill in listboxes:
            if attempt and dom_id not in missed_ids:
                continue
            try:
                # The applicant's own language names the top rung first; the
                # word "Advanced" on a scale that also draws "Fluent" was
                # matched before the position rule ever ran. Without either word
                # the position decides ("C2: Proficient", not "C1: Advanced").
                ok = widgets.select_listbox_button(
                    page, f"#{dom_id}", ["Native", "Fluent"] if fluent else rung,
                    choose=lambda shown, dom=dom_id: scale_row(shown, dom=dom),
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.proficiency")
                ok = False
            name_of = (skill or dom_id.split("--")[-1][:8])
            if ok:
                placed.append(name_of)
                if dom_id in missed_ids:
                    missed_ids.remove(dom_id)
                    missed.remove(name_of)
            elif not attempt:
                missed.append(name_of)
                missed_ids.append(dom_id)
          if not missed_ids or set(missed_ids) <= no_fit:
              break
          page.wait_for_timeout(600)
        if missed_ids and set(missed_ids) <= no_fit and not placed:
            # EVERY RUNG OF THIS SCALE CLAIMS MORE THAN IS HELD. Parsons draws
            # Conversant / Fluent: German A2 is neither, the required scale
            # stayed empty and the step could not be left. The row goes.
            print(f"      ! [WORKDAY] Language: {name} — ölçekte karşılığı yok; satır siliniyor")
            obs.event("workday.language_below_scale", language=str(name)[:30])
            _NOT_OFFERED.setdefault(tenant, set()).add(_norm(name))
            try:
                if page.evaluate(_DELETE_ROW_JS, row):
                    page.locator('[data-eaa-delete-row="1"]').first.click(timeout=5_000)
                    page.wait_for_timeout(900)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.drop_below_scale")
            continue
        done += 1
        print(
            f"      [WORKDAY] Language {done}: {name} — {rung}"
            + (" (akıcı)" if fluent else "")
            + (f" — {', '.join(placed)}" if placed else "")
        )
        if missed:
            print(f"      ! [WORKDAY] Language {done}: cevaplanamayan ölçek: {', '.join(missed)}")
        obs.event(
            "workday.language_scale", level=int(wanted_level),
            language=str(name)[:30], placed=placed[:8], missed=missed[:8],
        )
        # What the row SHOWS now (the labels above were read before the
        # writes and can carry a draft's old level).
        try:
            final = [label for _, label in _row_listboxes(page, row)]
            print(f"      [WORKDAY] Language {done} son durum: {', '.join(final)[:200]}")
            obs.event("workday.language_final", language=str(name)[:30], shown=final[:8])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.language_final")
    obs.event("workday.language_rows", filled=done, wanted=len(languages))
    return done


def languages_from_profile(preferences: dict, personal: dict) -> list[tuple[str, str, bool]]:
    """The applicant's languages, in the words Workday's list uses.

    A native language is stated at the top rung this scale offers and is the
    one marked fluent; every other one sits at its recorded level.
    """
    del preferences, personal  # the record is read through its single reader
    out: list[tuple[str, str, bool]] = []
    for item in applicant.languages():
        if item.native:
            out.append((item.name, "Advanced", True))
            continue
        rung = _language_rung(item.level, item.cefr)
        if rung:
            out.append((item.name, rung, False))
    # The shared row writer (repeatables._preferred_language_rows) puts the
    # native language first. Two orders on one page meant every later shared
    # pass rewrote each row into the next one's language -> duplicates.
    out.sort(key=lambda row: not row[2])
    return out


#: The record's skill keys as a person names them in a skills lookup.
_SKILL_NAMES = {
    "microsoft_365": "Microsoft 365", "active_directory": "Active Directory",
    "windows_server": "Windows Server", "linux": "Linux", "vmware": "VMware",
    "proxmox": "Proxmox", "networking": "Networking", "firewalls": "Firewalls",
    "azure": "Azure", "help_desk": "Help Desk", "monitoring": "Monitoring",
    "backup_recovery": "Backup", "powershell": "PowerShell", "python": "Python",
    "terraform": "Terraform",
}
SKILLS_INPUT = '[data-automation-id="formField-skills"] input:not([type="hidden"])'
_SKILL_CHIPS_JS = r"""() => [...document.querySelectorAll(
  '[data-automation-id="formField-skills"] [data-automation-id="selectedItem"]'
)].map(el => String(el.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean)"""


def skills_from_profile(profile: dict) -> list[str]:
    years = dict(profile.get("skills_years") or {})
    ranked = sorted(years, key=lambda key: -float(years.get(key) or 0))
    return [_SKILL_NAMES.get(key, key.replace("_", " ").title()) for key in ranked][:6]


#: Words that name the same skill again. Anything else narrows it to a product
#: the record does not hold: "Microsoft 365" became "Microsoft 365 GCC High",
#: "DNS" became "BIND DNS" (ProMach, 2026-12-25).
_SKILL_FILLER = frozenset(
    "ad microsoft ms amazon google cisco vmware server servers service services administration admin administrator "
    "management software platform platforms system systems operating os technology technologies tool tools "
    "protocol protocols networking network support configuration installation the and of for in language "
    "programming scripting script scripts cloud computing suite office o365 m365 environment environments skills".split()
)


def _same_skill(row: str, wanted: str) -> bool:
    extra = set(re.findall(r"[a-z0-9+#.]+", row)) - set(re.findall(r"[a-z0-9+#.]+", wanted))
    initials = "".join(word[0] for word in wanted.split())
    return all(word in _SKILL_FILLER or word == initials for word in extra)


def _drop_narrowed_chips(page: Page, skills: list[str]) -> list[str]:
    """Take out a chip an older draft saved for a product he never recorded.

    The picker learned to refuse "Microsoft 365 GCC High" and "BIND DNS", but
    the tenant kept them in the profile and every later application to it sent
    them again (ProMach, 2026-12-25). Only a chip that NARROWS one of his own
    skills goes; one he may have added himself is not ours to judge.
    """
    wanted = [_norm(skill) for skill in skills]
    dropped: list[str] = []
    for _ in range(8):
        items = page.locator('[data-automation-id="formField-skills"] [data-automation-id="selectedItem"]')
        try:
            said = [_norm(items.nth(i).inner_text(timeout=800)) for i in range(min(items.count(), 40))]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.skill_chips")
            break
        wrong = next((i for i, chip in enumerate(said) if chip not in dropped
                      and any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", chip) for w in wanted)
                      and not any(_same_skill(chip, w) for w in wanted)), None)
        if wrong is None:
            break
        dropped.append(said[wrong])
        try:
            items.nth(wrong).locator('[data-automation-id="DELETE_charm"]').first.click(timeout=2_000)
            page.wait_for_timeout(350)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.skill_drop")
    if dropped:
        print(f"      [WORKDAY] Skills: kayıtta olmayan eski seçim kaldırıldı: {' | '.join(dropped)[:160]}")
        obs.event("workday.skills_dropped", chips=dropped[:8])
    return dropped


def fill_skills(page: Page, skills: list[str]) -> int:
    """"Type to Add Skills": search each skill, click its row, keep the chip.

    The box was never written: My Experience filled work, education and
    languages and left Skills empty on every tenant that shows it. It is the
    same search prompt as School -- type, Enter, click the row that says the
    word -- but it keeps MANY chips, so each skill is checked among all of
    them. A skill the lookup does not offer is left out, never invented.
    """
    box = page.locator(SKILLS_INPUT).first
    try:
        if not box.count() or not box.is_visible(timeout=600):
            return 0
    except Exception:  # noqa: BLE001
        return 0

    def chips() -> list[str]:
        try:
            return [_norm(x) for x in (page.evaluate(_SKILL_CHIPS_JS) or [])]
        except Exception:  # noqa: BLE001
            return []

    _drop_narrowed_chips(page, skills)
    added = 0
    for skill in skills:
        wanted = _norm(skill)
        if any(wanted in chip for chip in chips()):
            added += 1
            continue
        try:
            box.click(timeout=3_000)
            page.wait_for_timeout(200)
            box.fill("", timeout=1_000)
            box.press_sequentially(skill, delay=20, timeout=4_000)
            box.press("Enter", timeout=1_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.skill_type")
            continue
        before = len(chips())
        ok = False
        last, same = None, 0
        for _ in range(14):
            page.wait_for_timeout(200)
            if len(chips()) > before:
                ok = True
                break
            rows = [_norm(row).split(":")[-1].strip() for row in widgets._rows(page)]
            exact = [row for row in rows if row == wanted]
            words = [row for row in rows if re.search(rf"(?<![a-z0-9]){re.escape(wanted)}(?![a-z0-9])", row)
                     and _same_skill(row, wanted)]
            pick = exact[0] if exact else (min(words, key=len) if words else "")
            if pick and widgets._click_row(page, pick):
                page.wait_for_timeout(400)
                ok = len(chips()) > before
                break
            # The list has answered and does not hold the word: four equal
            # looks are its answer, the other two seconds told nothing more.
            same = same + 1 if rows and rows == last else 0
            last = rows
            if same >= 3 and not pick:
                break
        if ok:
            added += 1
        else:
            print(f"      [WORKDAY] Skills: listede yok, atlandı: {skill}")
        try:
            box.fill("", timeout=800)
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.skill_close")
    if added:
        print(f"      [WORKDAY] Skills: {added}/{len(skills)} -> {' | '.join(chips())[:160]}")
    obs.event("workday.skills", added=added, wanted=len(skills))
    return added


#: HOW TO RECOGNISE AN EMPTY MY EXPERIENCE PAGE.
#:
#: Work Experience is a repeatable section and it is EMPTY until its "Add" is
#: pressed -- so `workExperience-*` matches nothing on a page nobody has
#: touched yet. Using it alone meant a fresh My Experience was not recognised
#: as ours: the shared pass got the first round on it and wrote the
#: applicant's SURNAME into "School or University", their birth year into
#: "From", and an invented "Overall Result (GPA) 3.5". Education renders one
#: row by default and the CV uploader is always there, so either of those
#: identifies the page before anything has been added to it.
SIGNATURE = (
    '[id^="workExperience-"],[id^="education-"],[id^="language-"],'
    '[id^="resumeAttachments"]'
)
NEXT_BUTTON = '[data-automation-id="pageFooterNextButton"]'


def _category_chosen(text: str) -> bool:
    """Does the Category field show a chosen row?

    Drawn either "1 item selected, <row>" or, collapsed, "Minimized <row>";
    clicking the row again on a multi-select removes it.
    """
    rest = re.sub(r"(?i)category\s*\*?|expanded|minimized|0 items? selected|error:.*$", " ", str(text or ""))
    return bool(re.search(r"(?i)\b[1-9]\d* items? selected", text)) or len(rest.strip()) > 2


def fill_attachment_categories(page: Page) -> int:
    """Give every uploaded extra document the category Workday demands.

    Tobii: each file under "Additional attachments" carries a required
    "Category" prompt; the cover letter went up, its category stayed empty
    and Next stood still twice (2026-11-17). The letter is a cover letter
    where the tenant says so, else the tenant's "additional/other documents".
    """
    from . import workday_widgets as widgets

    done = 0
    try:
        ids = [str(x) for x in (page.evaluate(
            "() => [...document.querySelectorAll('input[id^=\"additionalAttachments\"][id$=\"--category\"]')].map(e => e.id)"
        ) or [])]
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.attachment_categories")
        return 0
    for dom_id in ids:
        selector = f'[id="{dom_id}"]'
        # This multi-select shows "1 item selected, <row>" -- no selectedItem
        # chip for the shared reader, so the field's own words are the receipt.
        owner_text = (
            "(sel) => { const e = document.querySelector(sel);"
            " const f = e && e.closest('[data-automation-id^=\"formField\"]');"
            " return f ? f.innerText.replace(/\\s+/g, ' ') : ''; }"
        )
        try:
            if _category_chosen(str(page.evaluate(owner_text, selector) or "")):
                continue
            box = page.locator(selector).first
            box.scroll_into_view_if_needed(timeout=2_000)
            box.click(timeout=3_000)
            page.wait_for_timeout(1_200)
            rows = [r for r in widgets._rows(page) if r.strip()]
            pick = next((r for r in rows if re.search(r"(?i)cover\s*letter|anschreiben|motivation", r)), "") \
                or next((r for r in rows if re.search(r"(?i)\b(additional|other|supporting)\b.*\bdocuments?\b|\bdocuments?\b", r)), "")
            option = page.locator('[data-automation-id="promptOption"]').filter(has_text=pick) if pick else None
            visible = [i for i in range(option.count()) if option.nth(i).is_visible()] if option is not None else []
            if visible:
                option.nth(visible[0]).click(timeout=3_000)
                page.wait_for_timeout(1_000)
            else:
                page.keyboard.press("Escape")
            if pick and _category_chosen(str(page.evaluate(owner_text, selector) or "")):
                done += 1
                print(f"      [WORKDAY] ek belge kategorisi: {pick}")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.attachment_category")
    return done


def press_next(page: Page) -> bool:
    """Advance once Workday itself reports no error on this step.

    Workday validates the step server-side and draws its own "Errors Found"
    panel; that panel is better evidence than any coverage map this engine
    could build, and it is what a person would read before pressing Next.
    """
    if fill_attachment_categories(page):
        # Close the prompt first: an open list swallowed Next's click.
        try:
            page.keyboard.press("Escape")
            page.locator("body").click(position={"x": 5, "y": 5}, timeout=1_500)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.close_category")
        page.wait_for_timeout(800)
    try:
        errors = page.locator('[data-automation-id="errorMessage"]')
        for index in range(min(errors.count(), 8)):
            item = errors.nth(index)
            if item.is_visible(timeout=300):
                text = " ".join((item.inner_text(timeout=500) or "").split())
                print(f"      ! [WORKDAY] Next basılmadı; hata: {text[:70]}")
                obs.event("workday.experience_next_withheld", level="WARNING",
                          error=text[:120])
                return False
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.error_scan")
    try:
        button = page.locator(NEXT_BUTTON).first
        if not button.count() or not button.is_enabled(timeout=800):
            return False
        button.click(timeout=6_000)
        # Workday answers the upload-bearing step slowly: at 2 s the page had
        # not changed yet, "sayfa değişmedi" was reported and the next page's
        # own work (its dates) was skipped although it had moved.
        moved = False
        for _ in range(16):
            page.wait_for_timeout(500)
            if not page.locator(SIGNATURE).first.count():
                moved = True
                break
            if page.locator('[data-automation-id="errorMessage"]').first.count():
                break
        said = ""
        if not moved:
            try:
                said = " | ".join(
                    " ".join(t.split())[:80]
                    for t in page.locator('[data-automation-id="errorMessage"]').all_inner_texts()[:4]
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.next_error")
            # Two jobs of one tenant stood here with no errorMessage on the page:
            # whatever it does say, and how it looks, is kept.
            try:
                if not said:
                    said = " | ".join(page.evaluate(r"""() => {
                      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
                      const named = e => String(e.getAttribute('aria-label') || (e.labels && e.labels[0] && e.labels[0].innerText)
                        || (e.closest('[data-automation-id^="formField"]') || {}).innerText || e.id || '').replace(/\s+/g, ' ').trim().slice(0, 70);
                      const out = [...document.querySelectorAll('[role="alert"],[data-automation-id*="error" i],[data-automation-id*="alert" i]')]
                        .filter(vis).map(e => e.innerText.replace(/\s+/g, ' ').trim().slice(0, 90)).filter(Boolean);
                      for (const e of document.querySelectorAll('[aria-invalid="true"]')) if (vis(e)) out.push('invalid: ' + named(e));
                      return [...new Set(out)].slice(0, 5);
                    }""") or [])
                from pathlib import Path
                shot = Path("data/external_debug/local") / f"workday_next_stuck_{int(time.time())}.png"
                page.screenshot(path=str(shot), full_page=True, timeout=8_000)
                print(f"      [SS] Next sonrası ekran: {shot}")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "workday_my_experience.stuck_evidence")
        print(
            "      [WORKDAY] Next basıldı; sonraki adım"
            if moved else
            "      ! [WORKDAY] Next basıldı ama sayfa değişmedi" + (f"; hata: {said}" if said else "")
        )
        obs.event("workday.experience_next" if moved else "workday.experience_next_stuck",
                  level="INFO" if moved else "WARNING", said=said[:400])
        return moved
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_my_experience.press_next")
        return False


def drop_invalid_language_rows(page: Page) -> int:
    """Delete language rows Workday still flags after they were corrected.

    Jabil: an earlier pass wrote English twice; the rows were set right
    (English / Turkish / German) but kept "Duplicate language entries are not
    allowed" and Next stood still. Deleted and added afresh, the same values
    passed. Returns how many rows went.
    """
    gone = 0
    for row in reversed(_rows(page, "language")):
        try:
            box = page.locator(f'#{row}--language').first
            if not box.count() or box.get_attribute("aria-invalid") != "true":
                continue
            if not page.evaluate(_DELETE_ROW_JS, row):
                continue
            page.locator('[data-eaa-delete-row="1"]').first.click(timeout=5_000)
            page.wait_for_timeout(900)
            gone += 1
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_my_experience.drop_invalid_language")
    if gone:
        print(f"      [WORKDAY] hatalı işaretli {gone} dil satırı silindi; yeniden eklenecek")
        obs.event("workday.language_rows_reset", rows=gone)
    return gone


def fill_my_experience(page: Page, profile: dict) -> dict[str, int]:
    """Answer the whole page from the applicant's record."""
    counts = {
        "work": fill_work_experience(page, list(profile.get("work_experience") or [])),
        "education": fill_education(page, list(profile.get("education") or [])),
        "skills": fill_skills(page, skills_from_profile(profile)),
        "languages": fill_languages(
            page,
            languages_from_profile(
                dict(profile.get("preferences") or {}),
                dict(profile.get("personal") or {}),
            ),
        ),
    }
    obs.event("workday.my_experience_filled", **counts)
    return counts
