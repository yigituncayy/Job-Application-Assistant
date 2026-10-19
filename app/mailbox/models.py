from __future__ import annotations

"""Value types for the mail triage engine.

Deliberately separate from ``app/models.py`` and
``app/external/local_engine/models.py``: this engine shares nothing with the
two apply engines except ``app/obs`` and the AI provider transport, exactly as
CLAUDE.md requires of a third path.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


#: Ordered from "drop everything" to "never look at this".  The index in this
#: tuple is the tie-breaker whenever two mails score the same, so the order is
#: behaviour, not documentation.
CATEGORY_ORDER = (
    "MEETING",      # a calendar invite or a confirmed meeting time
    "OFFER",        # an offer or a contract
    "INTERVIEW",    # they want to meet / please pick a slot
    "ASSESSMENT",   # a test, a coding challenge, a recorded/AI interview to take
    "ACTION",       # documents, a form, a question to answer
    "RECRUITER",    # a person wrote and expects an answer
    "REVIEW",       # job mail the rules could not read; must remain visible
    "INCOMPLETE",   # an application left half way; the portal is nagging
    "STATUS",       # viewed / in review / moved on, no decision
    "RECEIVED",     # receipt: the application arrived
    "REJECTION",    # closed, negative
    "ACCOUNT",      # a code, a password link, an account notice
    "JOB_ALERT",    # job listings and digests
    "NEWSLETTER",   # career marketing, events, social notifications
    "OTHER",        # not about a job at all
)

CATEGORY_LABEL_TR = {
    "MEETING": "GORUSME (SAATLI)",
    "OFFER": "TEKLIF",
    "INTERVIEW": "MULAKAT DAVETI",
    "ASSESSMENT": "TEST / ODEV",
    "ACTION": "ISLEM GEREKIYOR",
    "RECRUITER": "IK MESAJI",
    "REVIEW": "BELIRSIZ",
    "INCOMPLETE": "YARIM BASVURU",
    "STATUS": "DURUM",
    "RECEIVED": "BASVURU ALINDI",
    "REJECTION": "RED",
    "ACCOUNT": "HESAP / KOD",
    "JOB_ALERT": "ILAN ONERISI",
    "NEWSLETTER": "BULTEN / REKLAM",
    "OTHER": "IS DISI",
}

#: Verdicts written by the engine before the 2026-10 rewrite, read back from
#: the store until the next run re-triages them.
LEGACY_CATEGORY = {
    "UPDATE": "RECEIVED",
    "AUTOMATED": "ACCOUNT",
    "ALERT": "JOB_ALERT",
}

#: What happened to the application, in one word. The category says what the
#: mail IS; this says where it leaves you -- which is the question actually
#: being asked of a mailbox full of outcomes.
OUTCOME_BY_CATEGORY = {
    "MEETING": "ILERI",
    "INTERVIEW": "ILERI",
    "OFFER": "ILERI",
    "ASSESSMENT": "ILERI",
    "ACTION": "SENDE",
    "RECRUITER": "SENDE",
    "INCOMPLETE": "SENDE",
    "REVIEW": "BEKLEMEDE",
    "STATUS": "BEKLEMEDE",
    "RECEIVED": "BEKLEMEDE",
    "REJECTION": "RED",
}

OUTCOME_LABEL_TR = {
    "ILERI": "ILERLEDI",
    "SENDE": "SENDE",
    "BEKLEMEDE": "BEKLEMEDE",
    "RED": "RED",
}

#: Anything at or above this is printed in the "bak" section of the report.
WORTH_LOOKING_AT = 55


@dataclass(slots=True)
class MailMessage:
    """One fetched message, already decoded to text.

    ``uid`` is the IMAP UID, unique only within ``folder`` + ``uid_validity``.
    ``message_id`` is the RFC 5322 header and is what the database keys on, so
    the same mail seen in two folders is triaged once.
    """

    uid: int
    folder: str = "INBOX"
    uid_validity: int = 0
    message_id: str = ""
    thread_key: str = ""
    subject: str = ""
    from_name: str = ""
    from_email: str = ""
    to: str = ""
    reply_to: str = ""
    date: datetime | None = None
    body: str = ""
    snippet: str = ""
    seen: bool = False
    answered: bool = False
    has_attachments: bool = False
    attachment_names: list[str] = field(default_factory=list)
    list_unsubscribe: bool = False
    auto_submitted: bool = False
    #: Parsed VEVENTs from any text/calendar part.
    events: list["CalendarEvent"] = field(default_factory=list)
    links: list[str] = field(default_factory=list)

    @property
    def sender_domain(self) -> str:
        _, _, domain = self.from_email.partition("@")
        return domain.casefold()

    def preview(self, limit: int = 600) -> str:
        text = " ".join((self.body or "").split())
        return text[:limit]


@dataclass(slots=True)
class CalendarEvent:
    """A VEVENT lifted out of a text/calendar part.

    ``method`` is the iTIP method: REQUEST is an invitation, CANCEL withdraws
    one, REPLY is somebody answering.  A CANCEL that arrives after the meeting
    matters as much as the REQUEST did.
    """

    summary: str = ""
    start: datetime | None = None
    end: datetime | None = None
    location: str = ""
    organizer: str = ""
    method: str = ""
    url: str = ""
    all_day: bool = False


@dataclass(slots=True)
class Triage:
    """The verdict for one message."""

    category: str = "OTHER"
    score: int = 0
    #: Rule names that fired, in the order they fired.  This is the audit
    #: trail: a mail ranked first must be able to say why.
    signals: list[str] = field(default_factory=list)
    summary: str = ""
    action: str = ""
    company: str = ""
    role: str = ""
    deadline: datetime | None = None
    meeting_at: datetime | None = None
    meeting_link: str = ""
    missed: bool = False
    source: str = "rules"          # rules | rules+ai | ai
    #: Not about a job at all. Never reported, never counted, never ranked.
    off_topic: bool = False
    #: ILERI | SENDE | BEKLEMEDE | RED | "" -- derived, see OUTCOME_BY_CATEGORY.
    outcome: str = ""
    ai_confidence: float = 0.0
    ai_error: str = ""
    #: True when this mail deserved a model call and did not get a usable one
    #: -- budget spent, provider rate limited, response unparseable.  A later
    #: run re-reads it, because otherwise the mail is filed as "already seen"
    #: and never gets the summary it was owed.
    ai_pending: bool = False
    #: The applicant marked it handled in the window. Local only -- the
    #: mailbox itself is never modified -- and survives every re-triage.
    done: bool = False
    #: Working state for the summary, not stored: the request sentences the
    #: evidence pass found, and whether a person (not a system) wrote it.
    requests: list[str] = field(default_factory=list)
    person: bool = False

    @property
    def rank(self) -> tuple[int, int]:
        try:
            order = CATEGORY_ORDER.index(self.category)
        except ValueError:
            order = len(CATEGORY_ORDER)
        return (-self.score, order)

    def to_row(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "score": self.score,
            "signals": ",".join(self.signals),
            "summary": self.summary,
            "action": self.action,
            "company": self.company,
            "role": self.role,
            "deadline": self.deadline.isoformat() if self.deadline else "",
            "meeting_at": self.meeting_at.isoformat() if self.meeting_at else "",
            "meeting_link": self.meeting_link,
            "missed": int(self.missed),
            "source": self.source,
            "off_topic": int(self.off_topic),
            "outcome": self.outcome,
            "ai_confidence": self.ai_confidence,
            "ai_pending": int(self.ai_pending),
        }


@dataclass(slots=True)
class TriagedMail:
    mail: MailMessage
    triage: Triage

    @property
    def sort_key(self) -> tuple[int, int, float]:
        rank = self.triage.rank
        stamp = self.mail.date.timestamp() if self.mail.date else 0.0
        return (rank[0], rank[1], -stamp)
