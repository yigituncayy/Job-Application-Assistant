"""Is the application going round in a circle?

The per-button counter (``outcome.repeated_click``) sees one shape of loop: the
same label pressed on the same page. The loops that actually burn runs have
other shapes -- Slalom: Continue -> validation errors -> page agent -> recovery
round -> a new adapter -> Continue again, six presses and twenty minutes, each
round with a fresh counter; Cinia: the phone box rewritten every step. What
they share is that the PAGE does not change: the same address, the same values
in the same controls, the same error on screen.

So the ledger is of page states, kept per job (not per adapter, which every
recovery round replaces), and a state that opens a step for the fourth time
ends the job. An oscillation A -> B -> A -> B is the same thing seen twice.
A real change anywhere -- one answer, a new question, a new step -- is a new
state, so a slow but advancing form is never stopped here.
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any

from ..... import obs
from ...exceptions import ManualCheckpoint
from ...probe.deep_dom import eval_deep

#: job id -> {state signature: [times a step began on it, first seen]}
_STATES: dict[str, dict[str, list[float]]] = {}

#: A state seen this often at a step boundary is a loop...
LIMIT = 4
#: ...once it has also stood still this long. A slow single-page app re-reads
#: its empty shell four times in five seconds while it loads (Facq, TaskVerse:
#: "form geç yüklendi"), and that is not a loop.
MIN_SECONDS = 25.0

_STATE_JS = r"""
() => {
  const E = window.__EAA;
  const S = E.surface();
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const controls = E.deepQueryAll(
    'input:not([type="hidden"]),textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
  ).filter(el => E.live(el, 0, 0, S));
  const values = controls.map(el => {
    const type = String(el.type || '').toLowerCase();
    if (type === 'checkbox' || type === 'radio') return el.checked ? '1' : '0';
    if (el.getAttribute && el.getAttribute('aria-checked')) return el.getAttribute('aria-checked');
    if (el.tagName === 'SELECT') return String(el.selectedIndex);
    if (type === 'file') return String((el.files && el.files.length) || 0);
    return clean(el.value).slice(0, 80);
  });
  // A button-drawn select (Workday "Select One") holds its answer as text, and
  // a single-page wizard changes only its step heading: Kyndryl's answered
  // questions and its next step read as the same state and ended the job.
  const buttons = E.deepQueryAll('button[aria-haspopup="listbox"]')
    .filter(el => E.live(el, 0, 0, S)).map(el => clean(el.innerText || el.textContent).slice(0, 60));
  const step = E.deepQueryAll('[aria-current="step"],[data-automation-id="progressBarActiveStep"],h2,h3')
    .filter(el => E.live(el, 0, 0, S)).slice(0, 4).map(el => clean(el.innerText || el.textContent).slice(0, 60)).join('|');
  const errors = E.deepQueryAll('[role="alert"],[aria-invalid="true"],[class*="error" i]')
    .filter(el => E.live(el, 0, 0, S)).map(el => clean(el.innerText || el.textContent).slice(0, 60)).join('|');
  return {n: controls.length, values: values.concat(buttons).join('\u0001') + '\u0002' + step, errors: errors.slice(0, 600),
          dialog: S ? clean(E.surfaceLabel(S)).slice(0, 60) : ''};
}
"""

_TRACKING_RX = re.compile(r"(?i)[?&](utm_[a-z]+|source|src|trk|refId|trackingId|gh_src|lever-source"
    # A counter or a fresh key is not a new page: intervieweb's "back=61&CSRFHash=..."
    # hid 60 presses of one menu link (2026-12-25).
    r"|back|csrf\w*|_csrf|timestamp|ts|nonce|_)=[^&#]*")


def _job_key(adapter: Any) -> str:
    return str(getattr(getattr(adapter, "job", None), "job_id", "") or id(adapter))


def page_state(adapter: Any) -> str:
    """A short fingerprint of what is on screen now, or "" when unreadable."""
    page = getattr(adapter, "page", None)
    if page is None:
        return ""
    url = _TRACKING_RX.sub("", str(getattr(page, "url", "") or "").split("#", 1)[0])
    seen = eval_deep(page, _STATE_JS, default=None)
    if not isinstance(seen, dict):
        return ""
    raw = f"{url}\n{seen.get('n')}\n{seen.get('values')}\n{seen.get('errors')}\n{seen.get('dialog')}"
    # A WIZARD INSIDE A FRAME CHANGES ONLY THE FRAME. University of Calgary
    # (Talemetry iframe): step 4 -> 5 left the top page identical, the job
    # was ended as "same page state 4 times" while the application moved on
    # (2026-12-20).
    try:
        from ...probe.vendor_frames import app_frames

        for frame in app_frames(page):
            if frame is page.main_frame:
                continue
            inner = eval_deep(frame, _STATE_JS, default=None)
            if isinstance(inner, dict) and inner.get("n"):
                raw += f"\n{frame.url}|{inner.get('n')}|{inner.get('values')}|{inner.get('errors')}"
    except Exception as _obs_exc:  # noqa: BLE001 - the top page still speaks
        obs.swallowed(_obs_exc, "page_loop.frames")
    # NEW ANSWERS ARE PROGRESS. UCalgary's Talemetry dialog read the same at
    # every step opening (its contents load after the read) and the job was
    # handed to the page agent as "same page 4 times" while each step wrote
    # new answers (2026-12-21). A real loop rewrites the same ones.
    try:
        raw += f"\nanswered={len(dict(getattr(getattr(adapter, 'form', None), '_completed_operations', {}) or {}))}"
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_loop.answered")
    # A SAVED HISTORY ROW IS PROGRESS. UltiPro closes the editor after each job:
    # same address, same boxes, and opening a row clears its receipts, so the
    # third saved employer read as "same page 4 times" (2026-12-27).
    try:
        rows = dict(getattr(getattr(adapter, "form", None), "_repeatable_expand_attempts", {}) or {})
        raw += f"\nrows={sorted((str(k), str(v)) for k, v in rows.items())}"
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_loop.rows")
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def check(adapter: Any) -> None:
    """Record this step's opening state; raise when it has come round too often."""
    state = page_state(adapter)
    if not state:
        return
    ledger = _STATES.setdefault(_job_key(adapter), {})
    entry = ledger.setdefault(state, [0, time.monotonic()])
    entry[0] += 1
    seen = int(entry[0])
    if seen < LIMIT or time.monotonic() - entry[1] < MIN_SECONDS:
        return
    # A REGISTRATION THE SITE REFUSES BECAUSE THE ACCOUNT EXISTS goes to
    # sign-in, not round again. Siemens' combined Register+CV page answers
    # Continue with "There's an existing record with that email." (2026-11-01).
    try:
        from .submit import _sign_in_if_account_exists

        if _sign_in_if_account_exists(adapter):
            forget(adapter)
            return
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "page_loop.sign_in")
    url = str(getattr(getattr(adapter, "page", None), "url", "") or "")[:160]
    obs.event("flow.page_loop", level="WARNING", url=url, seen=seen, states=len(ledger))
    print(f"      [LOOP] aynı sayfa durumu {seen}. kez (değer/hata/adres değişmedi): {url}")
    raise ManualCheckpoint(
        f"Döngü: sayfa {seen} adımdır aynı durumda, ilerleme yok ({url})",
        code="page_loop", recoverable=False,
    )


def forget(adapter_or_job: Any) -> None:
    """A real rescue or a manual resume starts the count again."""
    key = adapter_or_job if isinstance(adapter_or_job, str) else _job_key(adapter_or_job)
    _STATES.pop(str(key), None)
    if len(_STATES) > 200:
        _STATES.clear()
