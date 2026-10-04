"""The engine's own CSS.escape, which no page can take away.

WHY THIS FILE EXISTS.

Every probe that looks up ``label[for="..."]`` or ``#id`` escaped the id with
the page's global ``CSS.escape``. The global belongs to the PAGE. Measured on
fimbank.peoplehr.net (PeopleHR, 2026-09-27): at document start ``window.CSS``
is the native object; after the site's own scripts have run it is a
three-character String -- one of them assigns ``CSS = ...`` without ``var``.
From then on ``CSS.escape`` is undefined, ``labelFor`` in extract_fields.js
threw on the first labelled input, both recovery retries threw the same way,
and the job went to a human with the form never read.

The engine therefore escapes with ``window.__eaaEsc``: the CSSOM
"serialize an identifier" algorithm, written here, installed read-only so a
page cannot overwrite it either. It reaches a document three ways, so no
script can run before it exists:

* ``context.add_init_script`` -- every frame of every later navigation, before
  the page's own scripts (``ensure_css_escape``);
* ``page.evaluate`` on the frames already open when the engine attaches;
* the deep-DOM prelude, for every ``eval_deep``.
"""

from __future__ import annotations
from .vendor_frames import app_frames

from typing import Any

from .... import obs

#: Installs ``window.__eaaEsc`` once per document. Idempotent; read-only.
INSTALL_JS = r"""
(() => {
  if (typeof window.__eaaEsc === 'function') return;
  const esc = (value) => {
    const string = String(value);
    const length = string.length;
    const first = string.charCodeAt(0);
    let result = '';
    if (length === 1 && first === 0x2d) return '\\' + string;
    for (let index = 0; index < length; index += 1) {
      const code = string.charCodeAt(index);
      if (code === 0) { result += '�'; continue; }
      if ((code >= 0x1 && code <= 0x1f) || code === 0x7f
          || (index === 0 && code >= 0x30 && code <= 0x39)
          || (index === 1 && code >= 0x30 && code <= 0x39 && first === 0x2d)) {
        result += '\\' + code.toString(16) + ' ';
        continue;
      }
      if (code >= 0x80 || code === 0x2d || code === 0x5f
          || (code >= 0x30 && code <= 0x39)
          || (code >= 0x41 && code <= 0x5a)
          || (code >= 0x61 && code <= 0x7a)) {
        result += string.charAt(index);
        continue;
      }
      result += '\\' + string.charAt(index);
    }
    return result;
  };
  try {
    Object.defineProperty(window, '__eaaEsc', {
      value: esc, writable: false, configurable: false, enumerable: false,
    });
  } catch (_) {
    window.__eaaEsc = esc;
  }
})();
"""

_REGISTERED_ATTR = "_eaa_css_escape_registered"


def ensure_css_escape(page: Any) -> None:
    """Make ``__eaaEsc`` exist in this page now and in every later document."""
    try:
        context = page.context
        if not getattr(context, _REGISTERED_ATTR, False):
            context.add_init_script(INSTALL_JS)
            setattr(context, _REGISTERED_ATTR, True)
    except Exception as exc:  # noqa: BLE001 - a closed context is not ours to fix
        obs.swallowed(exc, "css_escape.init_script")
    try:
        frames = app_frames(page)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "css_escape.frames")
        frames = []
    for frame in frames:
        try:
            frame.evaluate(INSTALL_JS)
        except Exception as exc:  # noqa: BLE001 - detached/cross-origin frame
            obs.swallowed(exc, "css_escape.install")
