"""Which adverts the applicant does not apply to, by the words in their title.

One list for both gates: the LinkedIn card scan (no page load spent) and the
local apply path (open-tab mode, where no card was read first).
"""

from __future__ import annotations

import re
from typing import Any

#: Default when external_config.json names no list. A senior role asks for
#: years the applicant does not have; an internship is not what he looks for.
DEFAULT_SKIP_TITLE_WORDS: tuple[str, ...] = ("senior", "intern")

#: Spellings of the same level, matched as whole words: "intern" must not
#: catch "International" or "Internal IT".
_WORD_FORMS: dict[str, str] = {
    "senior": r"senior|sr\.?",
    "intern": r"intern|interns|internship|internships|praktikum|praktikant(?:in)?|"
              r"stagiaire|stagiair|tirocinio|tirocinante|stajyer|staj|becario|becaria",
}


def blocked_title_word(title: str, config: dict[str, Any] | None) -> str:
    """The configured word this advert's title carries, or ""."""
    text = " ".join(str(title or "").split())
    if not text:
        return ""
    section = dict((config or {}).get("local_fallback") or {})
    configured = section.get("skip_title_words")
    words = DEFAULT_SKIP_TITLE_WORDS if configured is None else tuple(configured or ())
    for word in words:
        key = str(word or "").strip().casefold()
        if not key:
            continue
        forms = _WORD_FORMS.get(key, re.escape(key))
        if re.search(rf"(?<![\w-])(?:{forms})(?![\w])", text, re.I):
            return key
    return ""

