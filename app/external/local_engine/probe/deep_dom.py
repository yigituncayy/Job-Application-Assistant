"""Run a page script with the shared deep-DOM prelude in front of it.

The prelude (``js/deep_dom.js``) defines ``window.__EAA`` once per document and
returns early on every later injection, so calling this repeatedly costs one
property lookup after the first evaluate on a page.

Every probe in this package goes through :func:`eval_deep`.  Nothing else in
the engine should hand a raw ``document.querySelectorAll`` scan to a live ATS
page: that is the defect this package was created to end.
"""

from __future__ import annotations
from .vendor_frames import app_frames

import hashlib
from pathlib import Path
from typing import Any

from .... import obs

_JS_PATH = Path(__file__).resolve().parent.parent / "js" / "deep_dom.js"
_PRELUDE: str | None = None


def prelude() -> str:
    """The deep-DOM helper source, read once, stamped with its own digest.

    The stamp is what lets an edit to ``deep_dom.js`` reach a browser tab that
    was already open: the installed copy compares build ids and replaces itself
    when they differ, instead of returning early forever.
    """
    global _PRELUDE
    if _PRELUDE is None:
        from .css_escape import INSTALL_JS

        source = _JS_PATH.read_text(encoding="utf-8")
        build = hashlib.sha1(source.encode("utf-8")).hexdigest()[:12]
        # The engine's own escape first: deep_dom.js and every probe body use
        # __eaaEsc, never the page's CSS global (probe/css_escape.py).
        _PRELUDE = INSTALL_JS + "\n" + source.replace("__EAA_BUILD__", build)
    return _PRELUDE


def deep_script(body: str) -> str:
    """Wrap an arrow-function ``body`` so ``window.__EAA`` exists when it runs.

    ``body`` is the ordinary Playwright expression - ``"() => {...}"`` for a
    scope evaluate, ``"(el, arg) => {...}"`` for a locator evaluate.  Arguments
    are forwarded untouched, so both shapes work through the same wrapper.
    """
    return (
        "(...args) => {\n"
        + prelude()
        + "\nreturn ("
        + body.strip()
        + ")(...args);\n}"
    )


def eval_deep(scope: Any, body: str, arg: Any = None, *, default: Any = None) -> Any:
    """Evaluate ``body`` on ``scope`` with the prelude, or return ``default``.

    A probe must never be able to end a run: a detached frame, a page mid
    navigation and a cross-origin document all raise here, and all of them mean
    "cannot tell", not "no form".
    """
    try:
        if arg is None:
            return scope.evaluate(deep_script(body))
        return scope.evaluate(deep_script(body), arg)
    except Exception as exc:  # noqa: BLE001 - probes are advisory
        obs.swallowed(exc, "probe.eval_deep")
        return default


def iter_scopes(page: Any) -> list[Any]:
    """The top document and its child frames, in that order.

    Shadow roots are handled inside the browser; frames are a separate
    JavaScript realm and have to be visited from Python.
    """
    scopes = [page]
    try:
        scopes.extend(
            frame for frame in app_frames(page) if frame is not page.main_frame
        )
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "probe.iter_scopes")
    return scopes


_HAS_SURFACE_JS = "() => Boolean(window.__EAA.surface())"
_BEHIND_DIALOG_JS = "(el) => window.__EAA.inert(el)"


def live_scopes(page: Any) -> list[Any]:
    """:func:`iter_scopes` minus the frames an open modal has made inert.

    An iframe behind a dialog is as unreachable as a button behind it, and
    counting its controls is how a page reads as "still the advert" with the
    application dialog in front of it. Frames inside the dialog stay, and so
    do the frames they contain. Costs nothing extra on a page with no modal.
    """
    scopes = iter_scopes(page)
    if len(scopes) < 2 or not eval_deep(page, _HAS_SURFACE_JS, default=False):
        return scopes
    kept = [scopes[0]]
    dropped: set[int] = set()
    for frame in scopes[1:]:
        parent = getattr(frame, "parent_frame", None)
        behind = parent is not None and id(parent) in dropped
        if not behind:
            handle = None
            try:
                handle = frame.frame_element()
                behind = bool(handle.evaluate(deep_script(_BEHIND_DIALOG_JS)))
            except Exception:  # noqa: BLE001 - cannot tell means keep it
                behind = False
            finally:
                if handle is not None:
                    try:
                        handle.dispose()
                    except Exception:  # noqa: BLE001
                        pass
        if behind:
            dropped.add(id(frame))
        else:
            kept.append(frame)
    return kept
