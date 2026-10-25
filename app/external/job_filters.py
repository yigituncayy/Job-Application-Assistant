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
    # A TITLE WITH NO IT WORD IS NOT HIS JOB (user, 2026-10-25): a broad
    # search ("jobs remote") offered "Personal Assistant" and the run started
    # it. The title must name the field; word starts, any language listed.
    required = section.get("require_title_words")
    required = DEFAULT_REQUIRE_TITLE_WORDS if required is None else tuple(required or ())
    def _names(word: str) -> bool:
        word = str(word).strip()
        # Short words whole ("IT" is not "Italian", "admin" not "Administrative").
        tail = r"(?![\w])" if len(word) <= 5 else ""
        return bool(re.search(rf"(?<![\w]){re.escape(word)}{tail}", text, re.I))

    if required and not any(_names(w) for w in required if str(w).strip()):
        return "IT dışı unvan"
    return ""


#: An advert title must contain one of these (word start, case-insensitive).
DEFAULT_REQUIRE_TITLE_WORDS: tuple[str, ...] = (
    "IT", "BT", "ICT", "system", "sistem", "network", "ağ ", "netzwerk", "réseau", "infrastructure",
    "infrastruktur", "altyapı", "cloud", "bulut", "devops", "SRE", "site reliability", "platform",
    "security", "güvenlik", "siber", "cyber", "sécurité", "sicherheit", "support", "destek",
    "help desk", "helpdesk", "service desk", "servicedesk", "technician", "teknisyen", "techniker",
    "administrator", "admin", "sysadmin", "engineer", "mühendis", "ingenieur", "ingénieur", "ingeniero",
    "linux", "windows", "azure", "aws", "gcp", "microsoft", "m365", "office 365", "data center",
    "datacenter", "data centre", "veri merkezi", "NOC", "SOC", "server", "sunucu", "virtualization",
    "vmware", "storage", "backup", "DBA", "database", "bilgi işlem", "bilgi teknoloji", "informatik",
    "informatique", "computer", "bilgisayar", "endpoint", "workplace", "desktop", "operations",
    "proxy", "GPU", "compute", "hosting", "telecom", "VoIP", "firewall", "solutions",
)
