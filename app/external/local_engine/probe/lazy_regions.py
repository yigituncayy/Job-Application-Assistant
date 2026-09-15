"""Load the parts of a page that wait to be scrolled to before they exist.

Teamtailor puts the whole application in ``<turbo-frame id="application_form"
loading="lazy" src=...>`` below the job text. Measured on a fresh Orbital job
page: at scrollY 0 the frame is an empty shell 3.8k px down and the page holds
one text input -- the employee login's e-mail box. The extractor read that box
as the application, the e-mail went into it, and the flow walked to "Enviar
solicitud" with the real form still unloaded. Scrolling to the bottom does load
the frame, but the reveal pass re-read the page 120 ms later, long before the
frame's request came back.

A person scrolls down and waits for the form to appear; this does the same,
before the page is read: every lazy frame still waiting for its viewport is
scrolled into view and awaited (Turbo stamps ``complete`` once it has loaded),
then the page goes back to where it was.

Same split as :mod:`form_action`: the page measures, Python decides how long
to wait.
"""

from __future__ import annotations

import time
from typing import Any

from .deep_dom import eval_deep, live_scopes

#: Marks the lazy frames that have not loaded; returns how many.
_MARK_JS = r"""
() => {
  const E = window.__EAA;
  for (const el of E.deepQueryAll('[data-eaa-lazy]')) el.removeAttribute('data-eaa-lazy');
  let count = 0;
  for (const el of E.deepQueryAll('turbo-frame[src][loading="lazy" i]')) {
    if (el.hasAttribute('complete') || el.hasAttribute('disabled')) continue;
    el.setAttribute('data-eaa-lazy', String(count++));
  }
  return count ? {count, x: window.scrollX, y: window.scrollY} : null;
}
"""

#: Brings the first unloaded marked frame into view; returns how many are left.
_STEP_JS = r"""
() => {
  const E = window.__EAA;
  const left = E.deepQueryAll('[data-eaa-lazy]')
    .filter((el) => !el.hasAttribute('complete') && el.isConnected);
  if (left.length && !left[0].hasAttribute('busy')) {
    left[0].scrollIntoView({block: 'center', behavior: 'instant'});
  }
  return left.length;
}
"""

_RESTORE_JS = r"""
(pos) => {
  const E = window.__EAA;
  for (const el of E.deepQueryAll('[data-eaa-lazy]')) el.removeAttribute('data-eaa-lazy');
  window.scrollTo({left: pos.x, top: pos.y, behavior: 'instant'});
  return true;
}
"""


def load_lazy_regions(page: Any, *, timeout_seconds: float = 8.0) -> int:
    """Scroll every unloaded lazy frame into view and wait for it.

    Returns how many frames LOADED -- a frame that never arrives is not
    counted, so a caller that re-reads the page on a non-zero answer cannot
    loop on it. Nothing waiting costs one evaluate per scope.
    """
    loaded = 0
    for scope in live_scopes(page):
        marked = eval_deep(scope, _MARK_JS, default=None)
        if not isinstance(marked, dict) or not marked.get("count"):
            continue
        left = int(marked["count"])
        deadline = time.monotonic() + timeout_seconds
        try:
            while time.monotonic() < deadline:
                left = int(eval_deep(scope, _STEP_JS, default=left) or 0)
                if not left:
                    break
                page.wait_for_timeout(150)
        finally:
            eval_deep(scope, _RESTORE_JS, {"x": marked.get("x", 0), "y": marked.get("y", 0)})
        loaded += int(marked["count"]) - left
    return loaded
