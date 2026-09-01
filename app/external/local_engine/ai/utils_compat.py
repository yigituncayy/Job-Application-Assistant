"""Small shared helpers for the AI package.

Kept separate so ``replay`` does not import the observer's redaction stack for
one normalisation function.
"""

from __future__ import annotations

import re
import unicodedata


def normalize_repair_text(value: str) -> str:
    """Casefold + strip accents + collapse whitespace.

    Used for matching stored repair targets against current page text, so
    "Continue " and "continue" bind identically while remaining whole-string
    comparisons rather than substring ones.
    """
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    text = re.sub(r"\s+", " ", text)
    return text.strip()
