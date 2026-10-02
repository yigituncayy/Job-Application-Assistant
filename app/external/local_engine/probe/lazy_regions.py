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

import re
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


#: A frame small enough to be furniture (chat bubble, pixel, ad slot) is not
#: worth a wait. Measured on werkenbijneelevat.nl: the application frame is
#: 638x1155; the two Drift chat frames beside it are 400x0 and 76x0.
_FORM_FRAME_MIN_WIDTH = 300.0
_FORM_FRAME_MIN_HEIGHT = 200.0


def _frame_url(handle: Any) -> str | None:
    """The document URL inside this iframe element, or None if it has none.

    ``Locator.content_frame`` is a PROPERTY returning a FrameLocator, which has
    no url at all -- reading it as a method raised TypeError, the caller
    swallowed that, and every frame on the page counted as loaded. The Frame
    itself hangs off the element handle.
    """
    try:
        element = handle.element_handle(timeout=1_000)
        frame = element.content_frame() if element is not None else None
    except Exception:
        return None
    url = str(getattr(frame, "url", "") or "").strip()
    if not url or url == "about:blank":
        return None
    return url


def load_pending_frames(page: Any, *, timeout_seconds: float = 8.0) -> int:
    """Wait for the big on-screen iframes that have not loaded yet.

    werkenbijneelevat.nl puts the whole application in a cross-origin iframe
    (AFAS InSite). Measured in Brave, that frame commits 3.7 s after the page
    does -- and the step was read 446 ms in, so the engine saw a page with no
    questions, pressed the apply link again, and paid another slow navigation
    to see the same nothing.

    Returns how many frames LOADED. A frame that never arrives is not counted,
    so a caller that re-reads the page on a non-zero answer cannot loop on it.
    """
    try:
        frames = page.locator("iframe")
        total = min(frames.count(), 12)
    except Exception:
        return 0

    # A FRAME NOBODY CAN SEE IS NOT THE FORM. Recruitee mounts hCaptcha's
    # enclave as a 1910x954 iframe with visibility:hidden whose document never
    # reports a URL; it was waited for 8 s on every read of the step (15 s of
    # a 42 s Effectory run). And a frame that did not arrive once is not
    # waited for again on the same page.
    given_up: set[str] = getattr(page, "_eaa_frames_given_up", None) or set()
    pending: list[Any] = []
    for index in range(total):
        handle = frames.nth(index)
        try:
            src = str(handle.get_attribute("src") or "")
            if not src or src in given_up or re.search(r"captcha|recaptcha|turnstile|challenge", src, re.I):
                continue
            if not handle.evaluate(
                "el => { const s = getComputedStyle(el); return s.visibility !== 'hidden' "
                "&& s.display !== 'none' && Number(s.opacity) > 0.05; }"
            ):
                continue
            box = handle.bounding_box()
            if not box:
                continue
            if (box.get("width") or 0) < _FORM_FRAME_MIN_WIDTH:
                continue
            if (box.get("height") or 0) < _FORM_FRAME_MIN_HEIGHT:
                continue
        except Exception:
            continue
        if _frame_url(handle) is None:
            pending.append(handle)

    if not pending:
        return 0

    # A frame below the fold may be waiting for the viewport, like the lazy
    # regions above; bringing it into view costs nothing when it is not.
    for handle in pending:
        try:
            handle.scroll_into_view_if_needed(timeout=1_000)
        except Exception:
            continue

    loaded = 0
    deadline = time.monotonic() + timeout_seconds
    waiting = list(pending)
    while waiting and time.monotonic() < deadline:
        still: list[Any] = []
        for handle in waiting:
            if _frame_url(handle) is not None:
                loaded += 1
                continue
            still.append(handle)
        waiting = still
        if waiting:
            page.wait_for_timeout(250)
    for handle in waiting:
        try:
            given_up.add(str(handle.get_attribute("src") or ""))
        except Exception:  # noqa: BLE001
            continue
    try:
        setattr(page, "_eaa_frames_given_up", given_up)
    except Exception:  # noqa: BLE001
        pass
    return loaded


def load_deferred_regions(page: Any) -> int:
    """Everything this page has not drawn yet: lazy regions and blank frames."""
    return load_lazy_regions(page) + load_pending_frames(page)
