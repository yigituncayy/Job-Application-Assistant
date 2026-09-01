from __future__ import annotations

"""Strip secrets before they reach a log file that will be kept for weeks.

Teeing stdout means anything the project ever prints becomes durable, and the
project handles material that must not be: DeepSeek/Gemini API keys from
``tools/setup_*_key.ps1``, ATS account passwords created by
``account_flow.py`` and stored in ``credential_vault.py``, and OAuth
authorization URLs -- the Shortlist MCP prints a full authorize URL with its
PKCE challenge and state on every connect.

The filter is intentionally conservative.  It only rewrites text that clearly
looks like a credential, because over-redacting a diagnostic destroys the very
thing the log exists to capture.
"""

import re

PLACEHOLDER = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # key=value / key: value forms for obviously sensitive names
    (
        re.compile(
            r"(?i)\b(api[_-]?key|apikey|secret|token|password|passwd|pwd|authorization|bearer|"
            r"client[_-]?secret|access[_-]?token|refresh[_-]?token|session[_-]?id)"
            r"(\s*[=:]\s*|\s+)"
            r"(['\"]?)([^\s'\",;)]{6,})\3"
        ),
        r"\1\2\3" + PLACEHOLDER + r"\3",
    ),
    # Provider key shapes that leak without a label
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), PLACEHOLDER),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), PLACEHOLDER),
    (re.compile(r"\bghp_[A-Za-z0-9]{30,}\b"), PLACEHOLDER),
    # JWTs
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), PLACEHOLDER),
    # OAuth query parameters, keeping the rest of the URL readable
    (
        re.compile(
            r"(?i)([?&](?:code|code_challenge|state|client_secret|access_token|id_token)=)"
            r"[^&\s]+"
        ),
        r"\1" + PLACEHOLDER,
    ),
)


def scrub(text: str) -> str:
    """Return ``text`` with credential-shaped substrings replaced."""
    if not text:
        return text
    try:
        for pattern, replacement in _PATTERNS:
            text = pattern.sub(replacement, text)
    except Exception:
        return text
    return text
