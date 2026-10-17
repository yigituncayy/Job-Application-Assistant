from __future__ import annotations

"""One row per employer: where each application stands.

The mailbox holds thousands of mails about a few hundred applications --
"your application was sent", "thank you for applying", "we have received",
"unfortunately" -- and read one by one they are noise. Read per employer they
are the job search itself: who received it, who looked, who said no, who
wants to talk.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime

from .models import TriagedMail

#: Which category describes the state of an application, strongest first.
#: The latest mail decides, except that a later receipt never undoes an
#: interview or a rejection (portals re-send "we have your application").
STAGE_RANK = {
    "OFFER": 9,
    "MEETING": 8,
    "INTERVIEW": 7,
    "ASSESSMENT": 6,
    "ACTION": 5,
    "RECRUITER": 5,
    "REJECTION": 4,
    "STATUS": 3,
    "INCOMPLETE": 2,
    "RECEIVED": 1,
}

STAGE_LABEL_TR = {
    "OFFER": "TEKLIF",
    "MEETING": "GORUSME",
    "INTERVIEW": "MULAKAT",
    "ASSESSMENT": "TEST",
    "ACTION": "SENDEN ISLEM",
    "RECRUITER": "IK YAZDI",
    "REJECTION": "RED",
    "STATUS": "INCELENIYOR",
    "INCOMPLETE": "YARIM",
    "RECEIVED": "ALINDI",
}

_LEGAL = re.compile(
    r"\b(?:gmbh|ag|se|kg|co|inc|ltd|llc|plc|bv|b\.v|nv|sa|s\.a|srl|s\.r\.l|spa|s\.p\.a|as|a\.s|ab|oy|"
    r"oyj|sp|z\s?o\.?o|lda|sas|sarl|group|holding|corp|corporation|company|limited|gruppe|"
    r"technologies|solutions)\b\.?",
)


def company_key(name: str) -> str:
    """"Hays", "Hays AG" and "HAYS - Recruiting" are the same employer."""
    text = unicodedata.normalize("NFKD", (name or "").replace("ı", "i").casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.split(r"\s[-|–/]\s|/|:", text)[0]
    text = _LEGAL.sub(" ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


@dataclass(slots=True)
class Application:
    company: str
    key: str
    stage: str = "RECEIVED"
    last_at: datetime | None = None
    roles: list[str] = field(default_factory=list)
    mails: list[TriagedMail] = field(default_factory=list)
    unread: int = 0

    @property
    def stage_label(self) -> str:
        return STAGE_LABEL_TR.get(self.stage, self.stage)

    @property
    def latest(self) -> TriagedMail | None:
        return self.mails[0] if self.mails else None


def _stamp(item: TriagedMail) -> float:
    date = item.mail.date
    if date is None:
        return 0.0
    try:
        return date.timestamp()
    except (OverflowError, OSError, ValueError):
        return 0.0


def build(items: list[TriagedMail]) -> list[Application]:
    """Group application mail by employer, newest activity first."""
    groups: dict[str, Application] = {}
    for item in sorted(items, key=_stamp, reverse=True):
        triage = item.triage
        if triage.off_topic or triage.category not in STAGE_RANK:
            continue
        key = company_key(triage.company)
        if not key:
            continue
        app = groups.get(key)
        if app is None:
            app = groups[key] = Application(company=triage.company, key=key)
            app.last_at = item.mail.date
            app.stage = triage.category
        elif STAGE_RANK[triage.category] > STAGE_RANK.get(app.stage, 0) and app.stage in ("RECEIVED", "STATUS", "INCOMPLETE"):
            # A receipt that arrived after a decision does not undo it, and a
            # decision that arrived after a receipt is the news.
            app.stage = triage.category
        app.mails.append(item)
        if not item.mail.seen:
            app.unread += 1
        role = (triage.role or "").strip()
        if role and role not in app.roles:
            app.roles.append(role)
    return sorted(groups.values(), key=lambda app: (
        -(app.last_at.timestamp() if app.last_at else 0.0),
    ))
