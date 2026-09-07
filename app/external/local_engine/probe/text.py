"""The page text a human actually sees, shadow roots included.

``body.innerText`` walks the light tree only.  On a component-based ATS that
means the entire application form is missing from the text this engine reads --
and from the text it sends to the page supervisor, which is why a supervisor
looking at a filled-in SmartRecruiters form answered "landing / click_apply".
"""

from __future__ import annotations

from typing import Any

from .deep_dom import eval_deep

_DEEP_TEXT_JS = r"""
(limit) => {
  const body = document.body;
  if (!body) return '';
  // An unrendered body (a 0x0 tracking iframe) is not something a person can
  // read, and its textContent would be script source. Skip it outright.
  const rect = body.getBoundingClientRect();
  if (rect.width < 1 || rect.height < 1) return '';
  return window.__EAA.deepText(limit);
}
"""


def deep_page_text(scope: Any, limit: int = 120_000) -> str:
    """Rendered text of a page or frame across the composed tree."""
    value = eval_deep(scope, _DEEP_TEXT_JS, int(limit), default="")
    return str(value or "")[:limit]
