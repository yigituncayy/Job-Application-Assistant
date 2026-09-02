from __future__ import annotations

"""Gmail triage: a third engine, isolated from the two apply paths.

``app/`` applies through LinkedIn Easy Apply and ``app/external/`` applies
through external ATS platforms.  This one never applies to anything -- it
reads the replies those two produce and says which of them a person needs to
open today.  It shares ``app/obs`` with both, and the OpenAI-compatible
transport under ``app/external/local_engine/ai/`` (see ``ai_review`` for why
that one exception is drawn where it is); it shares no database, no answer
logic and no browser.

Store: ``data/mail_triage.db``.  Logs: ``data/logs/mail/``.
"""

from .models import (
    CATEGORY_LABEL_TR,
    CATEGORY_ORDER,
    CalendarEvent,
    MailMessage,
    Triage,
    TriagedMail,
)

__all__ = [
    "CATEGORY_LABEL_TR",
    "CATEGORY_ORDER",
    "CalendarEvent",
    "MailMessage",
    "Triage",
    "TriagedMail",
]
