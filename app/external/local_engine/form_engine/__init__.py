"""The DOM-driven form reader/filler shared by every ATS adapter.

``form_engine.py`` was one 13,756-line module holding one 184-method class, and
an edit anywhere in it could reach anything else.  The class is now composed
from one mixin per responsibility -- see :mod:`engine` for the list -- and this
package re-exports exactly what the old module did, so every importer and every
test keeps working unchanged.
"""

from __future__ import annotations

from pathlib import Path

from .common import (
    COVER_LETTER_INTENTS,
    Scope,
    _browser_script,
    _EMPTY_SELECT_JS,
    _FieldUnrecoverable,
    _format_birth_date_for_field,
    _format_history_date_for_field,
    _JS_DIR,
    _MONTH_FIRST_COUNTRIES,
    _parse_history_date,
    _same_calendar_date,
)
from .engine import FormEngine

#: Every file the engine is made of, in reading order.  Tools that used to
#: read ``form_engine.py`` as one file (the AI patch allowlist, the JavaScript
#: extraction tests) ask for this instead of guessing at a directory.
SOURCE_FILES: tuple[Path, ...] = tuple(
    Path(__file__).resolve().parent / name
    for name in (
        "common.py",
        "constants.py",
        "engine.py",
        "core.py",
        "extraction.py",
        "answers.py",
        "agent.py",
        "writing.py",
        "field_state.py",
        "write_recovery.py",
        "choice_writing.py",
        "dropdowns.py",
        "autocomplete.py",
        "phone.py",
        "repeatables.py",
        "uploads.py",
        "validation.py",
        "consents.py",
        "rescue.py",
        "filler.py",
    )
)


def source_text() -> str:
    """The whole engine as one string, for tools that scan its source."""
    return "\n".join(path.read_text(encoding="utf-8") for path in SOURCE_FILES)


__all__ = [
    "COVER_LETTER_INTENTS",
    "FormEngine",
    "SOURCE_FILES",
    "Scope",
    "source_text",
]
