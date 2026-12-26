"""Workday's own widgets, driven the way Workday actually answers.

The generic pipeline is a vocabulary of shapes that must serve every ATS. Two
Workday controls do not fit it, and each one stopped an application on every
advert until it was driven directly:

* **A listbox BUTTON.** `Phone Device Type` is
  `<button aria-haspopup="listbox">` whose rows do not exist until it is
  opened, and which ignores an untrusted `element.click()` entirely -- the
  control read "Select One" after "Mobile" had been clicked. Opened with a
  real click and answered with a real click on the row, it commits every time.

* **A multiselect PROMPT.** `How Did You Hear About Us?` accepts typed text
  into its box and does NOT treat that as an answer: Workday's own validation
  came back "The field How Did You Hear About Us? is required and must have a
  value" while the box plainly read "LinkedIn". Its answer is a chip
  (`data-automation-id="selectedItem"`), so nothing here believes a value it
  cannot see as one.

Everything measured on Aristocrat's live My Information step. This module
touches only controls it recognises by Workday's own automation ids, and
reports what it committed so the caller can leave those alone.
"""

from __future__ import annotations

import re
import time

from typing import Any

from playwright.sync_api import Page

from .... import obs

#: How long to wait for a popup Workday paints after the click. Measured:
#: rows were absent at 55ms and present at ~600ms.
_POPUP_TIMEOUT_MS = 2_500
_PLACEHOLDER_ROWS = {"select one", "auswahlen", "auswählen", "selecionar um", "seleccionar una", "selectionnez une option"}
#: Buttons whose list held nothing but its placeholder after the long wait.
EMPTY_LISTS: set[str] = set()

#: How far a virtualised list is walked before it is given up on. The
#: Degree list of a live tenant is 225 rows deep.
_MAX_POPUP_SCROLLS = 40

#: How long to wait for the control itself. Workday paints My Information
#: in pieces and the step hook can fire before the phone block exists.
_CONTROL_TIMEOUT_MS = 4_000

_ROWS_JS = """(scope) => {
  const clean = v => String(v || '').split(/\\s+/).join(' ').trim();
  const vis = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.display !== 'none'
      && s.visibility !== 'hidden';
  };
  const out = [];
  const root = (scope && document.querySelector(scope)) || document;
  root.querySelectorAll(
    '[role="option"],[data-automation-id*="promptOption" i],'
    + '[data-automation-id*="menuItem" i]'
  ).forEach(el => {
    // Selected pills of a multiselect (Skills) are role=option too; they are
    // answers already given, not rows of the list that is open.
    if (!vis(el) || el.closest('nav,header,footer,[data-automation-id="selectedItemList"]')) return;
    const t = clean(el.innerText);
    if (t && t.length <= 200) out.push(t);
  });
  return [...new Set(out)];
}"""

_CHIP_JS = """(sel) => {
  const clean = v => String(v || '').split(/\\s+/).join(' ').trim();
  const el = document.querySelector(sel);
  if (!el) return '';
  let owner = el;
  for (let i = 0; i < 4 && owner; i++, owner = owner.parentElement) {
    const chip = owner.querySelector(
      '[data-automation-id="selectedItem"],[data-automation-id*="selectedItem" i]'
    );
    if (chip) return clean(chip.innerText);
  }
  return '';
}"""


_SCROLL_POPUP_JS = r"""() => {
  const row = document.querySelector('[role="option"],[data-automation-id*="promptOption" i]');
  if (!row) return false;
  let box = row.parentElement;
  for (let i = 0; i < 6 && box; i++, box = box.parentElement) {
    if (box.scrollHeight > box.clientHeight + 20) {
      const before = box.scrollTop;
      box.scrollTop += Math.max(80, box.clientHeight * 0.8);
      return box.scrollTop > before;
    }
  }
  return false;
}"""


def _scroll_popup(page: Page) -> bool:
    """Bring the next screenful of a long list into the DOM.

    Measured on a live Education step: the Degree list holds 225 rows and
    renders about thirty at a time, so "BSc" was in no read and the required
    field stayed "Select One" with "The field Degree is required".
    """
    try:
        return bool(page.evaluate(_SCROLL_POPUP_JS))
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.scroll_popup")
        return False


def _rows(page: Page, scope: str = "") -> list[str]:
    try:
        return [str(x) for x in (page.evaluate(_ROWS_JS, scope) or [])]
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.rows")
        return []


def _wait_for_rows(page: Page, wanted: str) -> bool:
    """Wait for the popup to paint, and for the row we need to be in it."""
    deadline = _POPUP_TIMEOUT_MS
    step = 150
    target = _norm(wanted)
    while deadline > 0:
        rows = _rows(page)
        if any(_tail(row) == target for row in rows):
            return True
        page.wait_for_timeout(step)
        deadline -= step
    return False


def _tail(value: str) -> str:
    """A row's own words: 'Job Board: LinkedIn' -> 'linkedin'.

    Only a colon OUTSIDE brackets is a path separator. Visa's degree row
    'Bachelor's or Equivalent First-Degree (ISCED 6: BA, BSc, ...)' was cut
    to 'ba, bsc, ...' and no row could be clicked (2026-11-25).
    """
    return re.sub(r"^(?:[^():]*:\s*)+", "", _norm(value)).strip()


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def _click_row(page: Page, wanted: str, scope: str = "") -> bool:
    """A REAL click. Workday ignores the synthetic one on these widgets.

    SEVERAL ROWS MAY SAY THE SAME THING. Fielmann's source search for
    "LinkedIn" answers with three "linkedin.com" rows, one per country branch;
    a rule of "exactly one match" clicked none of them and the required
    question stopped My Information. Same words are the same answer: the
    first row actually on top at its centre is clicked (a copy another row is
    painted over is not).
    """
    target = _norm(wanted)
    for selector in ('[role="option"]', '[data-automation-id*="promptOption" i]', '[data-automation-id*="menuItem" i]'):
        try:
            rows = page.locator(f"{scope} {selector}" if scope else selector)
            matches = rows.evaluate_all(r"""(nodes,wanted)=>nodes.flatMap((el,i)=>{
              const r=el.getBoundingClientRect(),s=getComputedStyle(el);
              const text=(el.innerText||'').replace(/\s+/g,' ').trim().toLowerCase().replace(/^(?:[^():]*:\s*)+/,'').trim();
              if(!(r.width>2&&r.height>2&&s.visibility!=='hidden'&&text===wanted)) return [];
              if(el.closest('[data-automation-id="selectedItemList"]')) return [];
              const hit=document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
              return [{i, onTop: !!hit && (el===hit || el.contains(hit) || hit.contains(el))}];
            })""", target)
            if not matches:
                continue
            ordered = [m["i"] for m in matches if m.get("onTop")] + [
                m["i"] for m in matches if not m.get("onTop")
            ]
            for index in ordered[:3]:
                try:
                    rows.nth(index).click(timeout=2500)
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "workday_widgets.click_row.try")
                    continue
                page.wait_for_timeout(120)
                page.evaluate("()=>new Promise(r=>{requestAnimationFrame(r);setTimeout(r,100)})")
                return True
        except Exception as exc:
            obs.swallowed(exc, "workday_widgets.click_row")
    return False


def _await_control(page: Page, selector: str, *, what: str, timeout_ms: int = _CONTROL_TIMEOUT_MS) -> bool:
    """Wait for a control Workday has not painted yet.

    A run answered the source prompt and the dial code and left Phone Device
    Type on "Select One", and the reason was invisible: `count() == 0` is the
    one exit from these functions that said nothing at all. Workday paints My
    Information in pieces, so a control can simply not be there yet when the
    step hook fires -- and a silent False then looks exactly like a control
    this module chose not to touch.
    """
    try:
        page.locator(selector).first.wait_for(
            state="attached", timeout=timeout_ms
        )
        return True
    except Exception:
        obs.event(
            "workday.control_absent",
            level="WARNING", selector=selector, what=what,
            url=str(page.url or "")[:160],
        )
        return False


def _choices(wanted) -> list[str]:
    if isinstance(wanted, str):
        return [wanted]
    return [str(item) for item in wanted if str(item).strip()]


def listbox_text(page: Page, selector: str) -> str:
    try:
        return str(page.locator(selector).first.inner_text(timeout=1_500) or "").strip()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.listbox_text")
        return ""


def _own_popup(page: Page, button) -> str:
    """CSS selector of the list this button controls, once it is painted."""
    try:
        ident = str(button.get_attribute("aria-controls", timeout=800) or "").split()
    except Exception:  # noqa: BLE001
        ident = []
    if len(ident) != 1:
        return ""
    selector = '[id="' + ident[0].replace('"', '') + '"]'
    for _ in range(10):
        try:
            if page.locator(selector).first.is_visible(timeout=200):
                return selector
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_widgets.own_popup")
        page.wait_for_timeout(100)
    return ""


def select_listbox_button(page: Page, selector: str, wanted, *, containing=(), choose=None) -> bool:
    """Answer a `<button aria-haspopup="listbox">` chooser.

    Open it with a real click, wait for Workday to paint the rows, then click
    the row. The button's own text is the receipt.

    ``wanted`` may name the same answer in several languages: a de-DE tenant
    writes "Türkei" and "Mobil" where en-US writes "Türkiye" and "Mobile", and
    the English word alone left Debeka's Country and Phone Device Type
    unanswered although both already showed the right German row.

    ``choose`` is for a question whose answer is a POSITION rather than a
    word: the language scale is drawn differently by every tenant (this one
    offers Beginner / Classroom Study / Intermediate / Fluent and no
    "Advanced" at all), so the caller is handed the rows on screen and names
    the one that fits.
    """
    choices = _choices(wanted)
    targets = {_norm(choice) for choice in choices}
    if not choices or not _await_control(page, selector, what="listbox button"):
        return False
    began = time.monotonic()
    marks: dict[str, int] = {}
    def mark(name: str) -> None:
        marks[name] = int((time.monotonic() - began) * 1000)
    try:
        button = page.locator(selector).first
        now = button.inner_text(timeout=1_500)
        if _norm(now) in targets or _tail(now) in targets:
            obs.event("workday.listbox_already", selector=selector, now=str(choices[0])[:40])
            return True
        button.click(timeout=3_000)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.open_listbox")
        return False
    # THE ROWS OF THIS BUTTON'S OWN LIST. Opening the next proficiency box
    # while the previous list was still closing read and clicked the old
    # list's rows: Magna's Turkish row got "Basic", English "Fluent" and the
    # wrong row was ticked. aria-controls names the list this button opened.
    mark("open_ms")
    scope = _own_popup(page, button)
    mark("popup_ms")

    row = ""
    deadline = _POPUP_TIMEOUT_MS
    scrolls = 0
    steady, last_rows = 0, []
    patience = 5_000  # once, for a list that so far shows only "Select One"
    words = [_norm(word) for word in _choices(containing)]
    while deadline > 0 and not row:
        full_rows = [_norm(item) for item in _rows(page, scope)]
        shown_rows = [_tail(item) for item in full_rows]
        shown = set(shown_rows)
        row = next((choice for choice in choices if _norm(choice) in shown), "")
        if not row and words:
            row = next((item for item in shown_rows if any(word in item for word in words)), "")
            if row:
                targets.add(row)
        if row:
            break
        # A long list is walked before it is given up on; the rows below the
        # fold do not exist until it is scrolled.
        if scrolls < _MAX_POPUP_SCROLLS and _scroll_popup(page):
            scrolls += 1
            page.wait_for_timeout(120)
            continue
        # The whole list is on screen now, so a caller that picks by POSITION
        # (the language scale) is looking at all of it.
        if choose is not None and shown_rows:
            # The whole row: "C2: Proficient" is placed by its code.
            row = _tail(choose([item for item in full_rows if item]))
            if row:
                targets.add(row)
                break
        # The same full list three reads in a row has answered: the row is not
        # on it, and the rest of the 2.5 s only delays the next question.
        steady = steady + 1 if len(shown_rows) >= 2 and shown_rows == last_rows else 0
        last_rows = shown_rows
        if steady >= 3:
            break
        page.wait_for_timeout(150)
        deadline -= 150
        if deadline <= 0 and patience and not [r for r in shown_rows if r and r not in _PLACEHOLDER_ROWS]:
            deadline, patience = patience, 0
    if not row:
        EMPTY_LISTS.discard(selector)
        if not patience and not [r for r in last_rows if r and r not in _PLACEHOLDER_ROWS]:
            EMPTY_LISTS.add(selector)
        obs.event(
            "workday.listbox_rows_missing",
            level="WARNING", selector=selector, wanted=str(choices[0])[:40],
            seen=", ".join(_rows(page)[:8])[:200],
        )
        try:
            page.keyboard.press("Escape")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_widgets.listbox_escape")
        return False
    mark("row_ms")
    if not _click_row(page, row, scope):
        return False
    mark("clicked_ms")
    try:
        committed = _norm(page.locator(selector).first.inner_text(timeout=1_500))
    except Exception:
        committed = ""
    wanted = row
    # The button repeats the row in full: "C1: Advanced" is the row "advanced".
    ok = committed in targets or _tail(committed) in targets
    obs.event(
        "workday.listbox_committed" if ok else "workday.listbox_refused",
        level="INFO" if ok else "WARNING",
        selector=selector, wanted=str(wanted)[:40], now=committed[:40], **marks,
    )
    return ok


def select_dial_code(page: Page, selector: str, dial: str, names) -> str:
    """Country Phone Code by its number, in whatever language the tenant speaks.

    The chip reads "Türkiye (+90)" on en-US and "Türkei (+90)" on de-DE; the
    number is the one part every locale writes the same. Each country name is
    searched until a row carrying the number appears, and that row is clicked.
    Returns the chip, or "".
    """
    code = f"({dial})"

    def chip() -> str:
        try:
            return str(page.evaluate(_CHIP_JS, selector) or "")
        except Exception:  # noqa: BLE001
            return ""

    if code in chip():
        return chip()
    if not _await_control(page, selector, what="dial prompt"):
        return ""
    box = page.locator(selector).first
    for term in _choices(names):
        try:
            page.keyboard.press("Escape")
            _open_box(page, box)
            page.wait_for_timeout(300)
            box.fill("", timeout=1_000)
            box.press_sequentially(term, delay=35, timeout=4_000)
            box.press("Enter", timeout=1_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_widgets.dial_search")
            continue
        deadline = _POPUP_TIMEOUT_MS
        while deadline > 0:
            if code in chip():
                return chip()
            rows = [row for row in _rows(page) if code in row]
            if rows and _click_row(page, _tail(rows[0])):
                page.wait_for_timeout(300)
                if code in chip():
                    return chip()
            page.wait_for_timeout(200)
            deadline -= 200
    try:
        page.keyboard.press("Escape")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.dial_escape")
    return ""


_SOURCE_ROW_RANK = (
    re.compile(r"\b(?:jobs?|posting|job ad|advert|career)\b"),
    re.compile(r"\b(?:corporate|company|official) page\b"),
)


def _best_containing(rows: list[str]) -> str:
    """One row that says the word; several are ranked, not refused.

    Apex's search for "LinkedIn" leaves "LinkedIn corporate page" and "Saw on
    personal LinkedIn feed" -- no plain "LinkedIn". The job was found through
    LinkedIn's job listings, so a row naming jobs/posting wins, then the
    company page, then the first row.
    """
    if len(rows) <= 1:
        return rows[0] if rows else ""
    for rank in _SOURCE_ROW_RANK:
        hits = [row for row in rows if rank.search(row)]
        if hits:
            return hits[0]
    return rows[0]


def _open_box(page: Page, box: Any) -> None:
    """Click a prompt box; when something covers it, focus it instead.

    Palo Alto's "How Did You Hear About Us?" timed out on every one of ten
    clicks (3 s each) and the page was given up (2026-12-25). What lies over
    the box is written to the log.
    """
    try:
        box.click(timeout=1_500)
        return
    except Exception:  # noqa: BLE001 - the second way in follows
        pass
    over = box.evaluate(
        """e => { e.scrollIntoView({block: 'center'});
            const r = e.getBoundingClientRect();
            const t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
            return `${Math.round(r.width)}x${Math.round(r.height)} ` + (!t ? 'nothing' : t === e ? 'itself'
                : t.tagName + '#' + t.id + ' ' + (t.getAttribute('data-automation-id') || '') + ' ' + (t.innerText || '').slice(0, 60)); }""",
        timeout=2_000,
    )
    obs.event("workday.box_covered", over=str(over)[:160])
    try:
        box.click(timeout=1_500)
    except Exception:  # noqa: BLE001
        box.focus(timeout=1_000)
        page.keyboard.press("Enter")


def search_prompt_for(page: Page, selector: str, term: str) -> str:
    """Type ``term``, press Enter, and return the chip Workday commits, or "".

    THE ONE PATH EVERY TENANT TAKES. The source prompt's tree differs per
    company -- "Job Board > LinkedIn", "Social Media > LinkedIn", a flat
    "LinkedIn Job Posting" -- so a walked path fits some tenants and misses
    the rest. Searching the word and pressing Enter works on all of them
    (the operator's own finding): one match commits on Enter, several leave
    rows, and the row that says the word is clicked. Only the chip counts.
    """
    wanted = _norm(term)
    if not wanted or not _await_control(page, selector, what="prompt"):
        return ""

    def chip() -> str:
        try:
            return str(page.evaluate(_CHIP_JS, selector) or "")
        except Exception:  # noqa: BLE001
            return ""

    if wanted in _norm(chip()):
        return chip()
    try:
        box = page.locator(selector).first
        _open_box(page, box)
        page.wait_for_timeout(250)
        box.fill("", timeout=1_000)
        box.press_sequentially(term, delay=35, timeout=4_000)
        box.press("Enter", timeout=1_000)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.search_prompt")
        return ""
    deadline = _POPUP_TIMEOUT_MS
    while deadline > 0:
        if wanted in _norm(chip()):
            return chip()
        rows = [_tail(row) for row in _rows(page)]
        exact = [row for row in rows if row == wanted]
        containing = [row for row in rows if wanted in row]
        pick = exact[0] if exact else _best_containing(list(dict.fromkeys(containing)))
        if pick and _click_row(page, pick):
            page.wait_for_timeout(250)
            if wanted in _norm(chip()):
                return chip()
        # A COUNTRY ROW OPENS ITS STATUSES. U.S. Bank: "Türkei" expands to
        # "Citizen (Türkei)"; the chip is only made by the row under it.
        elif not containing:
            citizen = next((row for row in rows if row.startswith("citizen")), "")
            if citizen and _click_row(page, citizen):
                page.wait_for_timeout(250)
                if chip():
                    return chip()
        if _norm(chip()).startswith("citizen"):
            return chip()
        page.wait_for_timeout(200)
        deadline -= 200
    return ""


def select_prompt_with_chip(
    page: Page, selector: str, path: list[str], *, search: str = ""
) -> bool:
    """Walk a Workday prompt to a leaf, and believe only the chip.

    TWO THINGS THIS WIDGET IS NOT. It is not a text box: typing "LinkedIn"
    leaves the word on screen and Workday's own validation still answers
    "The field How Did You Hear About Us? is required and must have a value".
    And it is not a flat list: the leaf lives under a category, so the answer
    is a PATH -- "Job Board" and then "LinkedIn" -- which is why searching for
    the leaf alone found nothing to click.

    The receipt is the `selectedItem` chip beside the box, the same thing the
    site reads. Nothing here reports success without seeing one.
    """
    labels = [str(item).strip() for item in path if str(item).strip()]
    if not labels:
        return False
    leaf = labels[-1]
    if not _await_control(page, selector, what="prompt"):
        return False
    try:
        box = page.locator(selector).first
        if _norm(page.evaluate(_CHIP_JS, selector)) == _norm(leaf):
            # Workday keeps the draft server-side, so a later run finds the
            # chip already there. That is an answer, and saying so keeps a
            # restored draft from reading like a control nobody touched.
            obs.event("workday.prompt_already", selector=selector, chip=leaf[:40])
            return True
        _open_box(page, box)
        if search:
            # A LONG LIST IS SEARCHED, A SHORT TREE IS WALKED. The country
            # dial list holds every country; typing narrows it to the rows
            # worth clicking. The source prompt gets no search term, because
            # typing there matches nothing -- its leaves live under a
            # category and the box is not a filter.
            page.wait_for_timeout(400)
            box.fill("", timeout=1000)
            box.press_sequentially(str(search), delay=35, timeout=4_000)
            box.press("Enter", timeout=1000)
            page.wait_for_timeout(600)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.open_prompt")
        return False

    for step, label in enumerate(labels):
        if not _wait_for_rows(page, label):
            # Some tenants search on Enter even while the previous category's
            # rows remain visible. Query the missing leaf once, then re-read.
            if step == len(labels) - 1:
                try:
                    box.fill("", timeout=1000)
                    box.press_sequentially(label, delay=35, timeout=4000)
                    box.press("Enter", timeout=1000)
                    if _wait_for_rows(page, label) and _click_row(page, label):
                        continue
                except Exception as exc:
                    obs.swallowed(exc, "workday_widgets.search_leaf")
            obs.event(
                "workday.prompt_rows_missing",
                level="WARNING", selector=selector, wanted=label[:40], step=step,
                seen=", ".join(_rows(page)[:10])[:240],
            )
            return False
        if not _click_row(page, label):
            obs.event(
                "workday.prompt_row_click_failed",
                level="WARNING", selector=selector, wanted=label[:40], step=step,
            )
            return False

    try:
        chip = str(page.evaluate(_CHIP_JS, selector) or "")
    except Exception:
        chip = ""
    ok = _norm(chip) == _norm(leaf)
    obs.event(
        "workday.prompt_committed" if ok else "workday.prompt_refused",
        level="INFO" if ok else "WARNING",
        selector=selector, wanted=leaf[:40], chip=chip[:40],
        path=" > ".join(labels)[:80],
    )
    return ok


_LINKEDIN_CATEGORY = re.compile(
    r"\b(?:job (?:boards?|sites?|portals?|search)|social (?:media|networks?|networking)|online|internet|"
    r"jobb[öo]rsen?|soziale (?:medien|netzwerke)|web)\b", re.I)


#: A row that names no site, only the kind LinkedIn is ("Local Job Board / Job Portal").
_GENERIC_JOB_SITE = re.compile(
    r"(?:(?:other|local|online|external|internet) )*job ?(?:boards?|portals?|sites?)"
    r"(?: (?:or )?(?:(?:other|local|online|external|internet) )*job ?(?:boards?|portals?|sites?))*(?: other)?")


def select_linkedin_by_category(page: Page, selector: str) -> str:
    """Open the tenant's OWN categories that can hold LinkedIn; the chip or "".

    Vivicta's tree says "Job Sites" and "Social Media" where the fixed path
    knew "Job Board" only: My Information never passed (2026-12-25).
    """
    if not _await_control(page, selector, what="prompt"):
        return ""
    box = page.locator(selector).first

    def chip() -> str:
        return str(page.evaluate(_CHIP_JS, selector) or "").strip()

    def opened() -> list[str]:
        # The walk before this one can leave the list open: a click then CLOSED
        # it and the tree read as empty (Vivicta, second run 2026-12-25).
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        try:
            box.fill("", timeout=1_000)
        except Exception:  # noqa: BLE001 - an empty box is all that is wanted
            pass
        for _ in range(2):
            _open_box(page, box)
            page.wait_for_timeout(900)
            rows = list(_rows(page))
            if rows:
                return rows
        return []

    try:
        top = opened()
        generic: tuple[str, str] | None = None
        obs.event("workday.source_categories", seen=", ".join(top)[:240])
        for category in [row for row in top if _LINKEDIN_CATEGORY.search(row)][:4]:
            if not opened() or not _click_row(page, _tail(category)):
                continue
            page.wait_for_timeout(1_200)
            rows = list(_rows(page))
            obs.event("workday.source_category", category=category[:60], seen=", ".join(rows)[:300])
            leaf = next((row for row in rows if re.search(r"linked[il]n", _norm(row).replace(" ", ""))), "")
            if leaf and _click_row(page, _tail(leaf)):
                page.wait_for_timeout(500)
                if chip():
                    page.keyboard.press("Escape")
                    return chip()
            if generic is None:
                kind = next((row for row in rows if _GENERIC_JOB_SITE.fullmatch(
                    " ".join(re.sub(r"[^a-z ]", " ", _norm(row)).split()))), "")
                generic = (category, kind) if kind and kind not in top else None
        # LinkedIn is a job portal: a row that names only the kind is true.
        if generic and opened() and _click_row(page, _tail(generic[0])):
            page.wait_for_timeout(1_200)
            if _click_row(page, _tail(generic[1])):
                page.wait_for_timeout(500)
                if chip():
                    page.keyboard.press("Escape")
                    return chip()
        # Nowhere in the tree: "Other" is the true row, not another job site.
        other = next((row for row in top if _norm(row) in {"other", "others", "andere", "sonstige", "autre", "otro"}), "")
        career = {_norm(name) for name in CAREER_SITE_CATEGORIES} & {_norm(row) for row in top}
        if other and not career and opened() and _click_row(page, _tail(other)):
            page.wait_for_timeout(1_000)
            if not chip():
                shown = list(_rows(page))
                # Inside "Other" the only row can be another "Other".
                rows = shown if shown != top else []
                obs.event("workday.source_category", category=other[:60], seen=", ".join(rows)[:300])
                leaf = next((row for row in rows if re.search(r"(?i)linkedin|other", row)), "")
                if leaf and _click_row(page, _tail(leaf)):
                    page.wait_for_timeout(500)
            if chip():
                page.keyboard.press("Escape")
                return chip()
        page.keyboard.press("Escape")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "workday_widgets.source_category")
    return ""


#: Where an advert found on LinkedIn is applied to when a tenant's source tree
#: has no LinkedIn row: the employer's own careers site.
CAREER_SITE_CATEGORIES: tuple[str, ...] = (
    "Career Site", "Careers Site", "Company Website", "Company Career Site",
    "Corporate Website", "Website", "Karriereseite", "Unternehmenswebsite",
)


def select_career_site_source(page: Page, selector: str) -> str:
    """Pick the tenant's own careers-site row; return its chip text or "".

    BD's tree (Job Board: Flexa, Glassdoor, Monster...; Social Network:
    Facebook, Twitter, Xing) has no LinkedIn at all. "LinkedIn" was typed,
    no row committed, and My Information never passed (2026-11-17). The
    application itself is made on the career site, so that row is true.
    """
    if not _await_control(page, selector, what="prompt"):
        return ""
    box = page.locator(selector).first
    for category in CAREER_SITE_CATEGORIES:
        try:
            _open_box(page, box)
            if not _wait_for_rows(page, category):
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
                continue
            top = {_norm(r) for r in _rows(page)}
            if not _click_row(page, category):
                page.keyboard.press("Escape")
                continue
            page.wait_for_timeout(1_200)
            chip = str(page.evaluate(_CHIP_JS, selector) or "")
            if _norm(chip) == _norm(category):
                return chip  # the category was itself a leaf
            leaves = [r for r in _rows(page) if _norm(r) not in top and "(+" not in r]
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            if leaves and select_prompt_with_chip(page, selector, [category, leaves[0]]):
                return leaves[0]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "workday_widgets.career_site_source")
    return ""
