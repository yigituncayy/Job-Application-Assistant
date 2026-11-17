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


#: THE TITLE MUST NAME HIS FIELD. A skip list only removes what someone
#: thought of: "Power System Design Engineer", "BIM Engineer" and "Inspector -
#: Wet Utilities" (Dubai) and a run of security roles were applied to because
#: no skip word caught them (user, 2026-11-17: "just relevant ones stay").
#: A title passes only if it names systems / network / infrastructure / IT
#: support / cloud-DevOps work, in any of the languages his searches return.
#: `local_fallback.required_title_words` (regex fragments) replaces this list;
#: an empty list turns the check off.
DEFAULT_REQUIRED_TITLE_WORDS: tuple[str, ...] = (
    r"it", r"ict", r"i\.t\.", r"it-\w+", r"edv", r"tic",
    r"sys\w*", r"systems?", r"systeem\w*", r"syst[eè]mes?", r"sistem\w*", r"järjestelmä\w*",
    r"net\w*ops", r"network\w*", r"netzwerk\w*", r"netwerk\w*", r"r[ée]seaux?", r"redes", r"rete",
    r"võrgu\w*", r"ağ", r"tietoliikenne\w*", r"telecom\w*", r"telekom\w*", r"voip",
    r"infra\w*", r"cloud\w*", r"devops", r"azure", r"aws", r"gcp", r"kubernetes",
    r"microsoft", r"m365", r"o365", r"office ?365", r"intune", r"sccm", r"active directory",
    r"help ?-?desk", r"service ?-?desk", r"desktop", r"deskside", r"end[- ]?user", r"endpoint",
    r"workplace", r"workspace", r"support\w*", r"soporte", r"destek\w*", r"lähituki\w*",
    r"linux", r"unix", r"windows", r"server\w*", r"sysadmin", r"it[- ]admin\w*",
    r"administrat(?:or|ors|ör|eur|ore|ora|ador|orin)\w*", r"administrador\w*",
    r"data ?-?cent(?:er|re)s?", r"datacenter", r"noc", r"technician", r"technicien", r"t[ée]cnico",
    r"techniker\w*", r"teknisyen\w*", r"informati\w*", r"bilgi", r"computer", r"hosting",
    r"vmware", r"virtuali\w*", r"citrix", r"storage", r"backup", r"platform",
    r"unified communications", r"ip", r"ipx", r"voice core", r"directory services?",
    r"cluster", r"hypercare", r"monitoring", r"command cent(?:er|re)", r"deployment",
    r"(?:service )?operations?(?: and| &)?(?: delivery| development)? (?:analyst|engineer|specialist)",
)

_OFF_PROFILE = "off-profile role (no IT/system/network word)"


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
    required = section.get("required_title_words")
    needed = DEFAULT_REQUIRED_TITLE_WORDS if required is None else tuple(required or ())
    if needed and not re.search(
        r"(?<![\w])(?:" + "|".join(str(w) for w in needed if str(w).strip()) + r")(?![\w])", text, re.I
    ):
        return _OFF_PROFILE
    return ""

