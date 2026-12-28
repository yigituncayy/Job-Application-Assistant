"""The applicant's truth for closed (Yes/No) questions.

ONE OWNER, EVERY PATH ASKS IT (user, 2026-10-19: "bir daha yanlış cevap
vermesin"). Reboot Monkey's "Do you have Linux experience ?" went out as No in
eighteen applications: the classifier read UNKNOWN, the site's preselected row
counted as an answer, and nothing ever compared it with a record that holds
three years of Linux. Policy, memory, a model, the answer bank and the site's
own default all reach the same final gate in answer_selection; this module is
what that gate (and the prefill check, and tools/answer_truth_audit.py) asks.

It only speaks where the record decides the answer:
  * experience with a technology the record names            -> Yes
  * "N+ years of X" against skills_years / total years        -> Yes / No
  * willingness / availability (shifts, travel, on-call, ...) -> Yes
  * background check / drug test / references                 -> Yes
  * degree level, student, 18+, driving licence, criminal ... -> the record
  * English fluency -> Yes; another language by its CEFR rung
Everything else (legal standing, which legal_claim owns; tools the record
does not name; negated or compound questions) returns None: no verdict.
"""
from __future__ import annotations

from app import applicant

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..utils import normalize_text

_ROOT = Path(__file__).resolve().parents[2]

#: Topic words too generic to prove experience with the thing asked about.
_GENERIC = {
    # Words a question uses about itself, not a technology: "(e.g., studies, student team or
    # project)" made "robotics, drones, aviation" Yes (Alpine Eagle, 2026-12-21).
    "academic", "ausbildung", "studies", "studium", "thesis", "university", "universite", "okul",
    "ders", "egitim", "mezun", "bitirme", "software", "vendor", "upgrade", "sync", "filename", "tender",
    "access", "account", "achievement", "api", "architecture", "audit", "automation", "billing",
    "branch", "capacity", "certificate", "cli", "cloud", "cluster", "configuration", "connectivity",
    "contract", "cost", "customer", "database", "databases", "degree", "deployment", "design",
    "document", "documentation", "education", "efficiency", "email", "export", "graduation",
    "hardware", "identity", "incident", "installation", "inventory", "join", "license", "licenses",
    "licensing", "log", "logs", "logging", "mail", "memory", "migration", "migrations", "mobile",
    "monitoring", "network", "office", "optimization", "ownership", "password", "path", "payment",
    "permissions", "pipeline", "port", "problem", "process", "procurement", "programming",
    "project", "proposal", "provisioning", "recovery", "relocation", "remote", "report", "reporting",
    "resource", "rules", "script", "scripting", "security", "server", "servers", "service",
    "support", "system", "systems", "team", "testing", "tools", "training", "troubleshooting",
    "user", "users", "web", "work", "ai", "c", "ad", "er", "ag", "ou", "ram", "gui", "ats",
}

#: Record keys -> the words a question uses for them.
_SKILL_ALIASES = {
    "microsoft_365": ("microsoft 365", "m365", "office 365", "o365", "exchange online", "sharepoint",
                      "teams", "outlook", "exchange"),
    "active_directory": ("active directory", "ad ds", "azure ad", "group policy", "gpo", "ldap",
                         "identity and access management", "iam"),
    "windows_server": ("windows server", "windows", "iis"),
    "dns": ("dns",), "dhcp": ("dhcp",),
    "linux": ("linux", "ubuntu", "centos", "unix", "bash"),
    "vmware": ("vmware", "esxi", "vsphere", "vcenter", "virtualization", "virtualisation"),
    "proxmox": ("proxmox",),
    "networking": ("networking", "network", "tcp ip", "tcp/ip", "lan", "wan", "vlan", "routing",
                   "switching", "cisco", "wifi", "wi-fi", "wireless", "vpn", "cabling", "cable"),
    "firewalls": ("firewall", "firewalls", "fortinet", "fortigate", "sophos", "pfsense", "palo alto"),
    "azure": ("azure", "microsoft azure"),
    "help_desk": ("help desk", "helpdesk", "service desk", "servicedesk", "it support", "technical support",
                  "desktop support", "end user support", "1st level", "2nd level", "first line", "second line",
                  "ticketing", "itil"),
    "monitoring": ("zabbix", "grafana", "nagios"),
    "backup_recovery": ("backup", "veeam", "disaster recovery", "restore"),
    "powershell": ("powershell",),
    "python": ("python",),
    "terraform": ("terraform", "infrastructure as code", "iac"),
}

_EXPERIENCE_ASK = re.compile(
    r"\b(?:experience|experienced|familiar|familiarity|knowledge|knowledgeable|exposure|hands on|"
    r"proficien\w*|worked (?:with|on|in)|used|work with|skilled|background in|expertise|"
    # kloia: "Do you have a fundamental understanding of AWS and core services
    # such as EC2, S3 ...?" went No with AWS on record.
    r"understanding|understand|grasp|competen\w*)\b"
)
_ASKS = re.compile(r"^(?:do|did|have|has|are|is|can|could|would|will)\b")
_NEGATED = re.compile(
    r"\b(?:not|never|unable|cannot|can t|don t|doesn t|without|any reason|prevent\w*|restrict\w*|"
    r"objection\w*)\b"
)
_LEGAL = re.compile(
    r"\b(?:authori[sz]\w*|sponsor\w*|visa|permit|citizen\w*|nationalit\w*|right to work|eligible to work|"
    r"legally|residen\w*|reside|live in|living in|located in|based in|green card|clearance)\b"
)
_WILLING = re.compile(
    r"^(?:are you|would you be|will you be|r u)\s+(?:also\s+)?(?:willing|able|comfortable|open|available|prepared|"
    r"happy|ok|okay|flexible|ready)\b|^(?:can|could|will|would) you\s+(?:work|travel|commute|start|lift|be on call|"
    r"participate|attend|accommodate|support|perform|handle|cover|join|relocate|go)\b"
)
_LANGUAGE_NAMES = (
    "english|german|turkish|dutch|flemish|french|spanish|italian|swedish|danish|norwegian|finnish|icelandic|"
    "polish|portuguese|czech|slovak|hungarian|romanian|bulgarian|croatian|serbian|slovenian|bosnian|albanian|"
    "greek|russian|ukrainian|belarusian|estonian|latvian|lithuanian|georgian|armenian|azerbaijani|kazakh|"
    "arabic|hebrew|persian|farsi|urdu|hindi|bengali|punjabi|tamil|chinese|mandarin|cantonese|japanese|korean|"
    "thai|vietnamese|indonesian|malay|tagalog|filipino|swahili|catalan|basque|galician|luxembourgish|maltese|irish|welsh"
)
_CHECKS = re.compile(
    r"\b(?:background|criminal records?|drug|reference|credit|police|national police|federal police|vulnerable sector"
    r"|site.access|pre.?employment|employment|identity|security)\s+(?:checks?|screen\w*|test\w*|verifications?)\b"
    r"|\b(?:site.access|background|security)\b.{0,40}\bchecks\b")


@lru_cache(maxsize=1)
def _knowledge_terms() -> frozenset[str]:
    terms: set[str] = set()
    try:
        knowledge = applicant.knowledge()
        for record in knowledge.get("evidence") or []:
            for topic in record.get("topics") or []:
                topic = normalize_text(str(topic))
                if topic and topic not in _GENERIC and len(topic) >= 3:
                    terms.add(topic)
    except Exception:  # noqa: BLE001 - the record is optional here
        pass
    return frozenset(terms)


def _profile(profile_data: Any) -> dict[str, Any]:
    return dict(profile_data or {}) if isinstance(profile_data, dict) else {}


def _skill_hits(question: str, profile_data: dict[str, Any]) -> list[tuple[str, int]]:
    """(skill, years) the question names; years 0 for a knowledge-only term."""
    padded = f" {question} "
    if "/" in padded:  # "OpenShift/Kubernetes" names both
        padded += re.sub(r"\s*/\s*", " ", padded)
    hits: list[tuple[str, int]] = []
    years = dict(profile_data.get("skills_years") or {})
    for key, value in years.items():
        words = _SKILL_ALIASES.get(key, (key.replace("_", " "),))
        if any(f" {normalize_text(word)} " in padded for word in words):
            hits.append((key, int(value or 0)))
    if not hits:
        for term in _knowledge_terms():
            if f" {term} " in padded:
                hits.append((term, 0))
    return hits


def _asked(label: str) -> str:
    """The sentence actually asked: the last one ending in '?', else the label."""
    text = re.sub(r"\s+", " ", str(label or "")).strip()
    # "a valid U. S. driver's license?" is one sentence: cut after "S." the
    # country was gone and the Turkish licence answered Yes (Morgan Corp).
    text = re.sub(r"\b([A-Z])\. ?(?=[A-Z]\.)", r"\1.", text)
    text = re.sub(r"\b((?:[A-Z]\.){2,})(?=\s+[a-z])", lambda m: m.group(1).replace(".", ""), text)
    parts = [p for p in re.split(r"(?<=[.?!])\s+", text) if p.strip()]
    asked = next((p for p in reversed(parts) if "?" in p), text)
    asked = re.sub(r"[*:]+\s*$", "", asked)
    return normalize_text(asked)


_NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1)}


def _years_asked(q: str) -> int | None:
    # "at least two years ... in Go, Rust, or C++" (Cloudflare) is a threshold
    # too: spelled out, it went Yes as a technical claim (2026-12-18).
    q = re.sub(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b(?= (?:or more |plus |full |\(\d+\) )?(?:years?|yrs?)\b)",
               lambda m: _NUMBER_WORDS[m.group(1)], q)
    m = re.search(r"\b(\d{1,2})\s*\+?\s*(?:or more\s+)?(?:years?|yrs?)\b", q) or re.search(
        r"\b(?:at least|minimum(?: of)?|more than|over)\s+(\d{1,2})\s+(?:years?|yrs?)\b", q)
    return int(m.group(1)) if m else None


#: Records a "have you ever" can still ask about: never claimed by policy.
_RECORD_ONLY = re.compile(
    r"\b(?:certif\w*|licen[cs]e\w*|clearance|degree|diploma|convicted|criminal|felony|arrest\w*|"
    r"disciplin\w*|dismissed|terminated|fired|bankrupt\w*|drug|relative|related to|"
    r"previously (?:worked|been employed|applied)|worked (?:for|at|with) (?:us|our|this)|employee of|"
    # "ever worked with Microsoft as a ... employee, intern, vendor" (employment record)
    r"worked (?:with|for|at|by) [^?]{2,50}? as an? (?:full[- ]?time|part[- ]?time|employee|intern|contractor|vendor|consultant)|"
    r"employed (?:by|at|with) (?:us|our|this)|work(?:ed)? (?:for|at|with) us|been with us|"
    r"authori[sz]\w*|sponsor\w*|visa|permit|citizen\w*|right to work|eligible to work|"
    r"military|armed forces|government|security vetting|background check|"
    r"english|german|turkish|dutch|french|spanish|italian|swedish|danish|norwegian|finnish|polish|"
    r"portuguese|czech|language|speak)\b"
)
_DID_WORK = re.compile(
    r"\b(?:installed|configured|maintained|deployed|managed|administered|implemented|troubleshot|triaged|tuned|been involved|involved in|"
    r"supported|migrated|automated|monitored|built|set up|designed|led|served as|owned|architected|"
    r"reviewed|presented|planned|developed|created|ran|operated|handled|delivered|drove|worked on|"
    r"been responsible|responsible for|participated|performed|upgraded|integrated|optimi[sz]ed)\b"
)


#: What an employer's name is never: a kind, a pronoun, a place of work or a skill area.
_NOT_AN_EMPLOYER = re.compile(
    r"^(?:a|an|any|another|other|the|this|that|these|our|us|your|their|its|such|similar|same|one|"
    r"company|companies|organi[sz]ation\w*|team|teams|role|roles|position|environment\w*|industry|"
    r"industries|sector|field|setting|data|it|government|public|state|federal|municipal|startup\w*|"
    r"enterprise|production|operations?|support|customer|client\w*|agency|agencies|consult\w*)\b"
)


def _named_employer(q: str) -> str | None:
    """The organisation a "have you ever worked/been employed by|at|for|in X" names, else None.

    BNP Paribas' "Have you ever worked in BNP Paribas?" read as a technology
    question; "in" names an employer only when what follows is not a kind of
    place or a skill area.
    """
    m = re.search(
        r"\b(?:ever|previously|formerly|before|already)\b(?: been)? (?:employed|worked|work) (?:by|at|for|in) "
        r"([a-z0-9][\w&.\-]*(?: [\w&.\-]+){0,3})", q)
    # "Have you ever worked with X, or any of its affiliates?" went Yes as a tool,
    # and a practice was invented for it (2026-12-27): only a company has them.
    m = m or re.search(
        r"\b(?:ever|previously|formerly|before|already) (?:worked|work) with "
        r"([a-z0-9][\w&.\-]*(?: [\w&.\-]+){0,3}?),? or (?:(?:any|one) of )?(?:an?|any|its|their|our|the) (?:\w+ )?(?:affiliat|subsidiar|group compan)", q)
    if not m:
        return None
    name = re.sub(r"^the ", "", m.group(1).strip())
    if _NOT_AN_EMPLOYER.match(name) or re.search(
            r"\b(?:environment\w*|team\w*|industr\w*|sector|setting\w*|role\w*|field|projects?|systems?|"
            r"centers?|centres?|shifts?|capacity|area|areas|domain|space)\b", name) or (
            # "worked in Identity and Access Management (IAM)" is a discipline (Ping, 2026-12-28).
            re.search(r"\b(?:work|worked) in ", m.group(0)) and re.search(
                r"\b(?:management|administration|engineering|development|automation|networking|security|virtuali[sz]ation|computing|iam|itil|sre)\b", name)):
        return None
    # "worked with Linux before", "worked in networking" are tool questions.
    if _skill_hits(f" {name} ", {"skills_years": {k: 1 for k in _SKILL_ALIASES}}) or name in _knowledge_terms():
        return None
    if re.search(r"\b(?:as an?|before|previously)\b", name):
        name = re.split(r"\b(?:as an?|before|previously)\b", name)[0].strip()
    return name or None


def _claimed_experience(q: str, prefs: dict) -> tuple[str, str] | None:
    """Yes to a work/experience question when the owner's policy claims it."""
    if prefs.get("claim_technical_experience") is not True:
        return None
    # WHO HE IS IS NOT A SKILL: "Are you someone with trans experience?" (UBC)
    # went Yes three times as a technical claim (2026-12-18).
    from .intent_history import asks_former_employee
    if re.search(r"\bworked with\b", q) and asks_former_employee(q):
        return None
    # "Have you ever worked with Acme before?": one bare name nobody lists as a tool
    # may be the employer; the model decides from the record.
    # "... with Ping Identity or ForgeRock in the past?" went Yes to Ping (2026-12-28).
    bare = re.search(r"\bever worked with ([\w&.-]+(?: [\w&.-]+){0,4}?) (?:before|earlier|previously|in the past)\b", q)
    if bare and not _skill_hits(f" {bare.group(1)} ", {"skills_years": {k: 1 for k in _SKILL_ALIASES}}) \
            and not any(part.strip() in _knowledge_terms() for part in re.split(r"\b(?:or|and)\b", bare.group(1))) \
            and not any(re.search(rf"(?<!\w){re.escape(str(n).casefold())}(?!\w)", q) for n in prefs.get("products_never_used") or []):
        return None
    if re.search(r"\btrans(?:gender|sexual)?\b|\blived experience\b|\bidentif(?:y|ies) as\b|\bmember of (?:a|an|the)\b", q):
        return None
    # A YEAR THRESHOLD IS A RECORD. Microsoft's "Do you have 4+ years working
    # experience in ... Windows" went Yes seven times on three years of record
    # (2026-11-05): the claim ran before the years check below.
    if _years_asked(q) is not None:
        return None
    # EMPLOYMENT IS NOT EXPERIENCE. "Have you ever been employed by KPMG ...
    # in a director or above position" (Citi x2), "Have you ever worked in BNP
    # Paribas?" (x2) and "will you be engaged or involved in any other business
    # or employment" (Cigna) all went Yes as a technical claim. "To the best of
    # your knowledge are you aware of any conflict of interest" (Blip) read
    # "knowledge" as the skill word.
    # "Have you worked with Envista or an affiliate company under any
    # capacity?" names the company, not a tool (Yes went out, 2026-11-11).
    if re.search(r"\bemploy\w*\b|\bconflict\w*\b|\b(?:other|outside|secondary|side) (?:business|employment|job|jobs|work|occupation|activit\w*)\b"
                 r"|\baffiliat\w*\b|\bsubsidiar\w*\b|\b(?:in|under) any capacity\b|\b(?:intern|contractor|consultant|agency worker)s? (?:at|for|with)\b"
                 # AN INDUSTRY IS A RECORD: their employers were IT services,
                 # e-commerce and glass manufacturing. Hikma's "Do you have
                 # pharmaceutical experience?" went out Yes (2026-11-11).
                 r"|\b(?:pharma\w*|biotech\w*|life sciences?|medical devices?|clinical|gxp|gmp|hospital|healthcare|banking|bank|"
                 r"financial services|fintech|insurance|aerospace|aviation|defen[cs]e|military|oil (?:and|&) gas|energy sector|"
                 r"automotive|maritime|shipping|public sector|government)\b"
                 # TAKING PART IN AN EMPLOYER'S PROGRAMME IS A RECORD. Boston
                 # Scientific's "Have you participated in BSC co-op programme?"
                 # went Yes as a technical claim (2026-11-13).
                 r"|\bparticipat\w*\b|\bco ?op\b|\bprogram(?:me)?s?\b|\bscheme\b|\binternships?\b|\bapprenticeship\w*\b"
                 r"|\balumn\w*\b|\b(?:graduate|trainee) (?:program\w*|scheme)\b"
                 # "worked in the manufacturing industry such as Elevators"
                 r"|\b(?:manufacturing|construction|retail|elevator|logistics|automobile|mining|food|chemical|real estate|legal|"
                 r"education|telecom\w*|energy|hospitality|gaming|gambling) (?:industry|sector|business|site)\b", q) \
                 or _HANDS_TRADE.search(q) \
            or _named_employer(q) is not None:
        return None
    # ANY OTHER NAMED INDUSTRY TOO: "prior experience in the Mobile or Ad Tech
    # industry?" went Yes (2026-12-25). Their employers were IT and online retail.
    trade = re.search(r"\b(?:in|within|from) (?:the |an? )?((?:[\w&/-]+ ){1,5}?)(?:industry|industries|sector)\b", q)
    if trade and (re.search(r"\bad tech\b|\badtech\b", trade.group(1)) or not re.search(
            r"\b(?:it|ict|information|software|tech|technology|cloud|hosting|saas|e ?commerce|managed|msp|networking|this|our|same|similar)\b",
            trade.group(1))):
        return None
    # "Do you have any HOLIDAYS PLANNED?" is a calendar and "worked on
    # AUSTRALIA AND NEW ZEALAND projects" a place; neither is a skill.
    if re.search(r"\b(?:holidays?|vacations?|annual leave|time off)\b", q) or re.search(
            r"\b(?:worked|work|experience|projects?) (?:on|in|for) (?:the )?(?:australia\w*|new zealand|canad\w*|united states|usa?|united kingdom|uk|"
            r"ireland|german\w*|netherlands|dutch|france|french|nordic\w*|scandinavia\w*|middle east|gulf|gcc|uae|dubai|asia\w*|africa\w*)\b", q):
        return None
    # WHO HE WORKED FOR AND HOW: "Have you ever done consulting work for multiple
    # clients or is your experience mostly internal?" went Yes (eSkillz, 2026-12-28).
    if re.search(r"\bconsult(?:ing|ancy) (?:work|experience|role|engagements?)\b|\bmultiple clients\b|\bclient facing\b|\bor is your (?:experience|background|work)\b", q):
        return None
    if _STARTUP_ASK.search(q) and not re.search(r"start ?-?up|scale ?-?up", str(_profile(prefs).get("work_experience") or ""), re.I):
        return None  # a kind of employer: the model answers from the record
    q = re.sub(r"\bto the best of (?:my|your|our) knowledge\b", " ", q)
    # Turkish: "... en az 10 yıl deneyiminiz bulunuyor mu?", "... ekip liderliği
    # deneyiminiz var mı?" (Padran: a number and a No went out).
    if re.search(r"\b(?:deneyim\w*|tecrube\w*|tecrübe\w*|yonet\w*|yönet\w*|kullan\w*|yaptiniz|yaptınız|bilgi\w*|hakim\w*|hâkim\w*)\b", q) \
            and re.search(r"\b(?:mu|mı|mi|mü|musunuz|misiniz|mısınız|müsünüz|var mi|var mı)\b\s*\??\s*$", q) \
            and not re.search(r"\b(?:sertifika\w*|ehliyet\w*|diploma\w*|sabika\w*|sabıka\w*|vatandas\w*|vatandaş\w*|izin\w*|vize\w*|askerlik\w*|engel\w*)\b", q):
        return "yes", "technical experience claimed (owner's policy)"
    # The question may open with its setting ("In a Kubernetes environment,
    # beyond simply running ..., have you ever designed ...?").
    if not (_ASKS.match(q) or re.search(r"\b(?:have|has|do|did|are|can|could|would|will) you\b", q)):
        return None
    # "not just X but Y" / "not only" widen the claim, they do not deny it.
    plain = re.sub(r"\bnot (?:just|only|merely|simply)\b", " ", q)
    if _NEGATED.search(plain) or _RECORD_ONLY.search(q):
        return None
    # "Do you ship mobile device configuration changes as code (pull request, CI ...)?" went Yes
    # from Terraform work on servers (Anthropic, 2026-12-28).
    if re.search(r"\b(?:mobile|endpoint|mdm)\b", q) and re.search(r"\bas code\b", q) and re.match(r"\W*(?:do|did|have|are) you\b", q):
        return "no", "device settings as code are not on record"
    if _EXPERIENCE_ASK.search(q) or _DID_WORK.search(q):
        # A PRODUCT THE OWNER SAID HE NEVER USED (preferences.products_never_used):
        # "worked with Docker, Helm and Argo CD in production?" went Yes (2026-12-28).
        # "X, Y or Z" and "or similar" are answered by the others: the model reads the record.
        never = [n for n in prefs.get("products_never_used") or []
                 if re.search(rf"(?<!\w){re.escape(str(n).casefold())}(?!\w)", q)]
        if never:
            # "a fleet of THOUSANDS of macOS devices through Jamf, Kandji, or equivalent"
            # asks for the scale too, and no tool carries that (Anthropic, 2026-12-28).
            if _SCALE.search(q):
                return "no", "a scale the record does not hold"
            rest = q
            for n in never:
                rest = rest.replace(str(n).casefold(), " ")
            if re.search(r"\be ?g\b|\bsuch as\b|\blike\b|\bsimilar\b|\bequivalent\b", q) or (
                    re.search(r"\bor\b", q) and (_skill_hits(rest, prefs) or any(
                        re.search(rf"(?<!\w){re.escape(t)}(?!\w)", rest) for t in _knowledge_terms()))):
                return None
            return "no", f"never used: {', '.join(never)}"
        # A NAMED FEAT IS A RECORD, NOT A SKILL: "Have you owned ChromeOS as a platform for a
        # fleet of thousands ... end to end?" and "personally set up zero touch enrollment through
        # a reseller?" went to Anthropic as Yes (2026-12-28). Only years on record carry it.
        if _SPECIFIC_FEAT.search(q):
            hits = _skill_hits(q, prefs)
            if _FEAT_SCALE.search(q) or not hits:
                return "no", "a specific achievement the record does not hold"
            if not any(years for _, years in hits):
                return None  # on record without years: the model answers from the record
        return "yes", "technical experience claimed (owner's policy)"
    return None


def _without_unrecorded(claimed: tuple[str, str] | None, label: str, q: str, prefs: dict) -> tuple[str, str] | None:
    """The claim, unless the question names a product no record mentions.

    "Have you administered Slack in a professional environment?" went Yes to
    Alpaca on the owner's claim policy (2026-12-28).
    """
    if not claimed or claimed[0] != "yes" or "claimed" not in claimed[1]:
        return claimed
    from app import applicant

    from .career_evidence import unrecorded_products
    from app.country_pay import resolve_country
    # A country ("outside of Cyprus/Greece") or a discipline we know ("IAM") is no product.
    names = [n for n in unrecorded_products(applicant.knowledge(), str(label or ""))
             if not resolve_country(n) and not _skill_hits(normalize_text(n), {"skills_years": {k: 1 for k in _SKILL_ALIASES}})]
    if not names:
        return claimed
    rest = q
    for name in names:
        rest = rest.replace(normalize_text(name), " ")
    if _skill_hits(rest, prefs) or re.search(r"\be ?g\b|\bsuch as\b|\blike\b|\bsimilar\b|\bequivalent\b", q):
        return None  # part of it is on record: the model says which
    return "no", f"not on record: {', '.join(names[:3])}"


_SCALE = re.compile(r"\b(?:thousands|tens of thousands|\d{4,}\+? (?:devices|servers|endpoints|users|nodes|machines))\b")
_FEAT_SCALE = re.compile(r"\b(?:thousands|tens of thousands|hundreds|fleet of|chrome ?os|chromebooks?|jamf|kandji|okta|\d{3,}\+? (?:devices|servers|endpoints|users|nodes|machines))\b")
_SPECIFIC_FEAT = re.compile(
    _FEAT_SCALE.pattern + r"|\b(?:personally|independently|single ?handedly|end to end|from scratch|owned|through a reseller)\b"
    r"|\b(?:mac ?os|kiosk|zero touch)\b"
    # "device configuration as code that is version controlled and peer reviewed" (same form).
    r"|\b(?:configuration|config|policy) as code\b|\bpeer reviewed\b"
    # "Have you built or maintained a P2P system used in production?" (Pragmatike).
    r"|\b(?:have|did) you (?:ever |previously |already )?(?:built|build|designed|design|shipped|ship|architected|authored|founded|launched)\b")


_ML_WORK = re.compile(
    r"\b(?:ml|ai ml|machine learning|deep learning|stt|asr|speech (?:recognition|to text))\b.{0,60}"
    r"\b(?:production|research|deploy\w*|training pipelines?|model training)\b"
    r"|\b(?:deploy\w*|train\w*|research\w*|production)\b.{0,40}\b(?:ml|machine learning|deep learning) (?:models?|systems?)\b")


def academic_ml_only(question: str) -> bool:
    """Production or research machine learning, asked of a record that holds coursework only.

    "strong experience with the machine learning research pipeline, particularly in STT" went
    Yes to Deepgram and 3 years of production AI/ML to fullthrottle.ai (2026-12-28).
    """
    if not _ML_WORK.search(normalize_text(question)):
        return False
    from app import applicant
    items = [e for e in dict(applicant.knowledge() or {}).get("evidence") or [] if isinstance(e, dict)
             and "machine learning" in [str(t).casefold() for t in e.get("topics") or []]]
    return bool(items) and all("production ML" in str(e.get("claim_limits") or "") for e in items)


def only_unrecorded_products(question: str) -> list[str]:
    """The products a question is about when the record holds none of what it names."""
    if academic_ml_only(question):
        return ["production machine learning"]
    from app import applicant
    from app.country_pay import resolve_country

    from .career_evidence import unrecorded_products
    profile = applicant.profile()
    label, q = str(question or ""), normalize_text(question)
    never = [n for n in dict(profile.get("preferences") or {}).get("products_never_used") or []
             if re.search(rf"(?<!\w){re.escape(str(n).casefold())}(?!\w)", q)]
    names = [n for n in unrecorded_products(applicant.knowledge(), label)
             if not resolve_country(n) and not _skill_hits(normalize_text(n), {"skills_years": {k: 1 for k in _SKILL_ALIASES}})
             and re.search(rf"(?i)(?:\b(?:with|in|using|of|on|and|or|years?(?: of)?|administering|managing|supporting)\b|[(,/])\s*(?:the |an? )?{re.escape(n)}\b", label)]
    found = list(dict.fromkeys([*never, *(n for n in names if normalize_text(n) not in never)]))
    if not found:
        return []
    rest = f" {q} "
    for name in found:
        rest = rest.replace(normalize_text(name), " ")
    # Something he does hold, or a wider field beside it, answers the question.
    if any(y for _k, y in _skill_hits(rest, profile)) or any(
            re.search(rf"(?<!\w){re.escape(t)}(?!\w)", rest) for t in _knowledge_terms()) or re.search(
            r"\be ?g\b|\bsuch as\b|\blike\b|\bsimilar\b|\bequivalent\b|\b(?:system\w*|network\w*|infrastructure|it|cloud|devops|support|server\w*|software) (?:\w+ ){0,2}(?:experience|administration|engineer\w*)\b", rest):
        return []
    return found


def claim_needs_record(question: str) -> bool:
    """A plain "Yes, I have experience" would claim something no record holds.

    For the readers that answer Yes from the question's shape alone: a product he
    never used, one no record names, or a named achievement goes to the record.
    """
    from app import applicant

    q = normalize_text(question)
    prefs = dict(applicant.profile().get("preferences") or {})
    if _SPECIFIC_FEAT.search(q) or any(
            re.search(rf"(?<!\w){re.escape(str(n).casefold())}(?!\w)", q) for n in prefs.get("products_never_used") or []):
        return True
    return _without_unrecorded(("yes", "claimed"), question, q, prefs) != ("yes", "claimed")


#: Manual trades: work with the hands on things that are not computers.
_HANDS_TRADE = re.compile(
    r"\b(?:stairlifts?|wheelchair lifts?|(?:home )?elevators?|escalators?|plumbing|carpentry|welding|soldering|masonry|roofing|"
    r"scaffolding|hvac|refrigeration|forklifts?|cranes?|excavators?|(?:repairing|servicing|maintaining) (?:vehicles?|cars|trucks|engines)|"
    r"vehicle (?:repair|maintenance)|auto mechanics?|warehouse work|construction (?:site|work|projects?)|roads and bridges|machining|cnc|lathe|"
    r"industrial control systems?|plcs?|scada|railway signal\w*|sewing|catering|cooking|cleaning (?:services?|work)|nursing|patient care|"
    r"phlebotomy|hydraulics?|pneumatics?)\b")


#: Asks for a number, a grade or a name, never for Yes/No.
_OPEN_QUESTION = re.compile(
    r"^(?:\d+\s+)?(?:please\s+)?(?:how (?:many|much|long|often|would|do|well|good|soon|big|large)|rate|rank|score|"
    r"what|which|when|where|who|why)\b"
    r"|\b(?:scale (?:of|from) \d|from \d to \d|\d (?:is|being|=) (?:the )?(?:lowest|worst|highest|best))\b"
)


def is_open_question(label: str) -> bool:
    return bool(_OPEN_QUESTION.search(_asked(label)) or _OPEN_QUESTION.search(normalize_text(str(label or ""))[:400]))


def tenure_years(label: str, profile_data: Any) -> str | None:
    """Whole years at the latest employer, when the question asks for exactly that.

    Iron Systems' "How many years at most current job?" got 3, the whole
    career; the record is April 2025 - May 2026 (2026-12-03)."""
    q = normalize_text(str(label or ""))
    if not re.search(r"\bhow (?:many years|long)\b|\byears? (?:at|in|with)\b", q) or not re.search(
            r"\b(?:most )?(?:current|recent|present|last|latest) (?:job|employer|employment|company|position|role)\b", q):
        return None
    if re.search(r"\b(?:experience|total|altogether|overall|salary|notice)\b", q):
        return None
    from .tenure_check import _employer_years
    records = [r for r in (_profile(profile_data).get("work_experience") or []) if isinstance(r, dict)]
    years = _employer_years(records[0]) if records else None
    return None if years is None else str(max(1, int(years)))


def language_rating(label: str, options: list[str], profile_data: Any) -> str | None:
    """The number a "rate your English 1-5" list gets: the CEFR rung, never rounded up."""
    q = normalize_text(str(label or ""))
    names = set(re.findall("(?<![a-z])(?:" + _LANGUAGE_NAMES + ")(?![a-z])", q))
    if len(names) != 1 or not re.search("rate|rating|scale|score|grade", q):
        return None
    numbers = [int(o) for o in (str(x).strip() for x in options) if o.isdigit()]
    if len(numbers) < 3 or len(numbers) != len([o for o in options if str(o).strip()]) or max(numbers) > 10:
        return None
    if re.search("1 (?:is|being|=)? ?(?:the )?(?:highest|best)", q):
        return None
    name = names.pop()
    cefr = str(dict(_profile(profile_data).get("preferences") or {}).get(f"{name}_cefr") or "").upper()
    rung = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}.get(cefr)
    if rung is None:
        return None if name == "english" or applicant.held_language(name) else str(min(numbers))
    return str(max(min(numbers), int(rung * max(numbers) / 6)))


def _months_out_of_work(profile: dict) -> int:
    """Whole months since the last job on record ended; 0 while one is current."""
    from datetime import date

    ends = []
    for job in list(profile.get("work_experience") or []):
        if job.get("is_current") is True:
            return 0
        said = re.search(r"([A-Za-z]{3})[a-z]*\W+(\d{4})", str(job.get("end_date") or ""))
        month = "janfebmaraprmayjunjulaugsepoctnovdec".find(said.group(1).casefold()) if said else -1
        if month >= 0:
            ends.append(int(said.group(2)) * 12 + month // 3)
    today = date.today()
    return max(0, today.year * 12 + today.month - 1 - max(ends)) if ends else 0


def expected_yes_no(label: str, profile_data: Any) -> tuple[str, str] | None:
    """("yes"|"no", reason) where the record decides a closed question, else None."""
    # "HOW MANY" AND "RATE YOURSELF" ARE NOT YES/NO. The owner's "Yes, I have
    # that experience" was matched to the row "1": one year of systems
    # administration (Moleculent) and English 1 of 5 for a C1 speaker (Iron
    # Systems) went out (2026-12-03).
    if is_open_question(label):
        return None
    profile = _profile(profile_data)
    personal = dict(profile.get("personal") or {})
    prefs = dict(profile.get("preferences") or {})
    facts = dict(profile.get("facts") or {})
    # "ARE YOU A CAREER RETURNER? (a break of 12 months plus)": read as a
    # talent-pool consent it went out Yes seven months after the last job
    # (AIG, 2026-12-27).
    if re.search(r"(?i)\bcareer returner\b|\breturn(?:ing|er)\b.{0,40}\bcareer break\b"
                 r"|\bcareer break\b.{0,40}\b(?:12|twelve)\W{0,3}months?\b", str(label or "")):
        out = _months_out_of_work(profile)
        return ("yes" if out >= 12 else "no"), f"{out} months since the last job"
    q = _asked(label)
    if not q:
        return None
    # Holding a licence does not say it was "ever suspended": not on record.
    if re.search(r"\b(?:been|ever|was)\b.{0,60}\b(?:suspended|revoked|disqualified|cancelled|denied)\b", q) and re.search(r"\bdriv\w*", q):
        return None
    if re.search(r"\btrans (?:experience|person|man|woman|identity|history)\b|\bare you (?:a )?trans(?:gender)?\b", q):
        own = normalize_text(str(personal.get("transgender") or ""))
        if own in {"no", "false"}:
            return "no", "not transgender (record)"
        if own in {"yes", "true"}:
            return "yes", "transgender (record)"
        return None
    # A CONSENT TEXT IS NOT A QUESTION ABOUT HIM: IONOS' and NN's data notices
    # mention "other ... employment" and read as a second job.
    if "?" not in str(label or "") and re.match(
            r"^(?:i|we) (?:hereby )?(?:have read|agree|consent|accept|understand)\b", q) \
            and re.search(r"\b(?:personal data|privacy|data protection|application documents)\b", q):
        return None
    # A MEDICAL LICENCE IS A RECORD, and the record holds none (Sunshine Act
    # questions of medical companies, 2026-12-26).
    if re.search(r"\byou are (?:currently )?a |\bare you (?:currently )?a |\bdo you (?:currently )?hold ", q) and re.search(
            r"\b(?:licen[sc]ed (?:physician|doctor|dentist|nurse|pharmacist|healthcare professional|health care professional)"
            r"|(?:physician|doctor|dentist|nurse|pharmacist|medical) licen[sc]ed?)\b", q):
        return "no", "no medical licence on record"
    # AN AGE IS READ FROM THE BIRTH DATE: "at least 16 / 19 years of age",
    # "less than 65 years old".
    age_ask = re.search(r"\b(\d{2})\s*(?:years?|yrs?)?(?: s)? ?(?:of age|old|or older|of age or older)\b", q)
    if age_ask and _ASKS.match(q) and not _NEGATED.search(q):
        born = re.search(r"\b(19\d\d|20\d\d)\b", str(personal.get("date_of_birth") or personal.get("birth_date") or ""))
        limit = int(age_ask.group(1))
        if born:
            import datetime as _dt
            age = _dt.date.today().year - int(born.group(1))
            if abs(age - limit) > 1:
                below = bool(re.search(r"\b(?:under|younger than|below|less than)\b", q))
                return ("yes" if (age < limit) == below else "no"), f"age {age} on record"
    # HE NEEDS NO ADJUSTMENTS (no disability on record): 37 remembered answers
    # say No; Pinsent Masons got a model's Yes and then an invented reason
    # (2026-12-19). "Able to do the job with or without accommodation" is Yes.
    if re.search(r"\b(?:adjustments?|accommodations?)\b", q) and normalize_text(
            str(personal.get("disability") or personal.get("disability_status") or "")).split(" ")[0] in {"no", "none", "not"}:
        if re.search(r"\bwith or without\b", q) and re.search(r"\b(?:able|can you|perform|capable)\b", q) \
                and not _NEGATED.search(re.sub(r"\bwith or without\b", " ", q)):
            return "yes", "can do the job without adjustments"
        # "Are you able to, and do you agree to, comply with our in-office policy,
        # which currently requires ... (accommodations ...)" asks about the office:
        # it was sent No (Alarm.com, 2026-12-26).
        asks_ability = re.match(r"(?:are you (?:able|willing|comfortable|prepared)|can you|do you agree|will you be able)\b", q)
        if not asks_ability and re.search(r"\b(?:require|requires|need|requesting|request|want to request|would you like)\b", q) \
                and not re.search(r"\b(?:housing|relocat\w*|rent|visa|sponsor\w*|salary|with or without|without)\b", q):
            return "no", "no adjustments needed (record)"
    # A TRADE OUTSIDE IT IS A RECORD: "Do you have experience in installing
    # stairlifts, wheelchair lifts, home elevators ...?" went Yes as a
    # technical claim (2026-12-19). None of these is on record.
    # A whole industry is left to the evidence: Fabrikam is a manufacturer.
    if _ASKS.match(q) and _HANDS_TRADE.search(q) and not re.search(r"\bmanufactur\w*\b", q) and (_EXPERIENCE_ASK.search(q) or _DID_WORK.search(q)) \
            and not _NEGATED.search(q) and not re.search(r"\b(?:willing|comfortable|interested|open to|software|network|server)\b", q):
        return "no", "a trade outside IT; not on record"
    # The employer's auditor is a firm the applicant has no tie to ("Do you currently work
    # with our Principal Accountant PWC?" went Yes).
    if re.search(r"\b(?:work|working|worked|employed|engaged|associated|affiliated) (?:with|for|by|at) (?:our|the company s?)\b.{0,40}"
                 r"\b(?:accountants?|auditors?|accounting firm|audit firm)\b", q):
        return "no", "no tie to the employer's auditor"
    # A SCHOOL LEVEL BELOW HIS DEGREE IS HELD: "Have you completed the twelfth
    # (12th) school grade, or GED, ...?" went No for a B.Sc. holder.
    if re.search(r"\b(?:have you|did you|do you have|do you hold|are you)\b", q) and not _NEGATED.search(q) and re.search(
            r"\b(?:high school|secondary school|12th|twelfth|grade 12|ged)\b", q) \
            and re.search(r"\b(?:complet\w*|graduat\w*|diploma|equivalent|have|hold)\b", q) \
            and not re.search(r"\b(?:currently|still|enrolled|attending)\b", q):
        if applicant.degree_level() or applicant.fact("high_school_diploma"):
            return "yes", "holds at least a high-school diploma"
        return None
    # HIS OWN PASSPORT IS THE ANSWER to "are you a citizen of a third State?".
    from .legal_claim import asks_third_state_national
    if asks_third_state_national(label):
        held = applicant.citizenships()
        if held:
            outside = not any(item.bloc for item in held)
            return ("yes" if outside else "no"), f"{held[0].demonym} citizen (record)"
    # BEING THE EMPLOYER'S CUSTOMER IS A RECORD: "Have you used a Kraken product
    # in the last six months?" went Yes as a technical claim, and the next box
    # praised a platform the applicant never used (2026-12-18).
    if re.search(r"\bhave you (?:ever |already |recently )?(?:used|bought|purchased|tried|owned) (?:a|an|any|one of|our|the)\b.{0,40}"
                 r"\b(?:products?|apps?|platform|services?)\b.{0,30}\b(?:last|past) (?:\w+ )?(?:days?|weeks?|months?|years?)\b"
                 r"|\bhave you (?:ever |already )?(?:used|bought|tried) our (?:products?|apps?|platform|services?)\b"
                 r"|\bare you (?:currently )?(?:a|an) (?:existing |current )?(?:customer|user|member|subscriber) of (?:ours|our)\b", q):
        return "no", "no such product use on record"
    # GRADUATED IS NOT STUDYING. Leidos' "Are you currently working towards a
    # Bachelors or Master's Degree?" got Yes for holding one (2026-12-18).
    if re.search(r"\b(?:currently|presently|still)\b.{0,30}\b(?:working towards?|working on|pursuing|studying|enrolled|completing)\b"
                 r".{0,60}\b(?:degree|bachelor\w*|master\w*|diploma|university|college|studies)\b", q) \
            and not re.search(r"\b(?:completed|hold|or have|or recently)\b", q):
        return "no", "graduated; not studying now"
    # Drug use / clearance misconduct: nothing of the kind on record, and the applicant
    # has never held a clearance (Amazon AGSVA question was answered Yes).
    if re.search(r"\b(?:illegal|illicit|recreational)\s+drugs?\b|\bdrug (?:use|abuse)\b|\bbreach\w*\b.{0,60}\bcode of conduct\b", q) \
            and not re.search(r"\b(?:willing|consent|agree|undergo|test(?:ing)?)\b", q):
        return "no", "no drug use or clearance misconduct on record"
    # A truthfulness declaration is accepted: the application is true (Crown
    # Resorts' "Declaration Acceptance I hereby certify ... true and correct"
    # was locked as a salary question and left blank).
    if re.search(r"\bi hereby (?:certify|declare|confirm)\b|\bdeclaration acceptance\b|\b(?:is|are) true and (?:correct|complete|accurate)\b", q) \
            and not re.search(r"\b(?:ai|artificial intelligence|chatgpt|without assistance)\b", q):
        return "yes", "the application's statements are true"
    # CONFLICT-OF-INTEREST / AFFILIATION questions: nothing on record ties
    # the applicant to anyone (Crown: "...representative of a junket operator
    # or any known affiliation or relationship with..." stopped a run).
    # "To the best of your knowledge are you aware of any other actual or
    # potential conflict of interest ..." (Blip) opens with its preface.
    if re.search(r"\b(?:are|have|do|is) (?:you|there)\b|\bindicate (?:whether|if) any (?:of these )?appl(?:y|ies) to you\b", q) and re.search(
            r"\b(?:junket|politically exposed|conflict(?:s)? of interest|affiliation|close personal relationship"
            r"|representative of|government official|public official|shareholding|financial interest)\b", q) \
            and not re.search(r"\b(?:willing|able|prepared|happy|agree|consent)\b", q):
        return "no", "no affiliation or conflict of interest on record"
    # Agreements and employer ties nothing on record holds (Verizon non-compete,
    # Dell "does your current employer have a relationship with Dell", Raytheon
    # "CURRENT U.S. federal government employee") -- stopped runs without AI.
    if not re.search(r"\b(?:willing|able|prepared|happy|agree to|consent)\b", q):
        if re.search(r"\b(?:non[ -]?compete|not to compete|non[ -]?solicit\w*|restrictive covenants?|non[ -]?disclosure agreement)\b", q):
            # "I acknowledge there is NO contract or non-compete barring me" is
            # the same fact said the other way round (2026-12-27).
            if re.search(r"\b(?:there (?:is|are) no|(?:am|are|is) not (?:currently )?(?:bound|subject|party|restricted|under)"
                         r"|(?:do|does) not have (?:any|a)|(?:have|has|under) no|free (?:of|from)|not a party to)\b"
                         r".{0,60}\b(?:non[ -]?compete|not to compete|non[ -]?solicit\w*|restrictive covenants?|non[ -]?disclosure agreement)\b", q):
                return "yes", "no non-compete or restrictive agreement on record"
            return "no", "no non-compete or restrictive agreement on record"
        if re.search(r"\b(?:federal|state|u ?s|current|present)\s+government employee\b|^government employee$"
                     r"|\b(?:direct )?employee of (?:any|a|the) government\b", q) \
                and (not re.search(r"\b(?:armed forces|military)\b", q)
                     # Never served (deferred / not done) settles the armed forces too.
                     or re.search(r"tecil|deferr|yapilmadi|yapılmadı|not (?:done|served|completed)|muaf|exempt",
                                  str(personal.get("military_service") or ""), re.I)):
            return "no", "not a government employee"
        # Amazon export control: "Since obtaining your most recent citizenship,
        # did you afterwards become a permanent resident in any other
        # country/region?" -- a model said Yes. The applicant is a citizen of one country with
        # no other residency.
        if re.search(r"\bpermanent resident\w*\b.{0,40}\b(?:any |an )?other countr|\bbecome a permanent resident\b", q):
            return "no", "no permanent residency abroad on record"
    if re.search(r"\bcurrent employer\b.{0,120}\b(?:relationship|contract|partner\w*|vendor|supplier)\b", q) \
            and personal.get("currently_employed") is False:
        return "no", "not currently employed"
    # NO CURRENT EMPLOYER, NO FACT ABOUT ONE. Dell: "Do you interact with Dell
    # personnel ... services Dell provides to your employer?" and "Are Dell
    # personnel on site at your employer's facilities?" went Yes from a model
    # for an applicant who is not employed.
    # "Will you require sponsorship by your employer?" is about the permit; a
    # "No" here fought the legal reader's Yes on every pass (Booz Allen).
    if not _NEGATED.search(q) and re.search(r"\byour (?:current |present )?employer\b|\bcurrent employer\b", q) \
            and not re.search(r"\b(?:sponsor\w*|visa|work permit|legally work)\b", q) \
            and not re.search(r"\b(?:previous|former|past|last|most recent|prior) employers?\b", q) \
            and personal.get("currently_employed") is False:
        return "no", "not currently employed"
    # A NAMED EMPLOYER HE NEVER WORKED FOR. Saxo Bank's "Have you previously
    # been employed at Saxo Bank?" waited all night for a rate-limited model
    # (2026-10-29). The record lists every employer the applicant had.
    named = re.match(
        r"^(?:have|were|are|did) you (?:ever |previously |formerly |before )?(?:been )?(?:previously |ever )?"
        r"(?:employed|worked|work) (?:at|for|by) (?:the )?(.{2,60}?)(?: before| previously| in the past)?$", q)
    held = [normalize_text(str(w.get("company") or "")) for w in (profile.get("work_experience") or []) if isinstance(w, dict)]
    if named and re.search(r"\b(?:ever|previously|formerly|before|in the past)\b", q):
        employer = normalize_text(named.group(1))
        if employer and not any(h and (h.split()[0] in employer or employer.split()[0] in h) for h in held):
            return "no", "never worked for this employer"
    # "Are you an EY alumni?" asks the same thing; a university's own alumni
    # question is their education, not their employment.
    alum = re.match(r"^are you (?:an? |part of the )?(.{2,40}?) (?:alumni|alumnus|alumna|alum)\b", q)
    if alum and not re.search(r"universit|school|college|academy|program", q):
        employer = normalize_text(alum.group(1))
        if employer and not any(h and (h.split()[0] in employer or employer.split()[0] in h) for h in held):
            return "no", "never worked for this employer"
    # One degree on record is the latest one (Bloomberg got No, 2026-12-27).
    if re.search(r"^(?:is|was) this your (?:most (?:current|recent)|latest|highest|current) (?:level of )?(?:education|degree)\b", q) \
            and len(profile.get("education") or []) == 1 and not re.search(r"\bcurrently (?:enrolled|studying)\b", q):
        return "yes", "the only degree on record"
    # Any "have you ever been employed by / worked in <Org>", however long:
    # Citi's "Have you ever been employed by KPMG LLP ... in a director or above
    # position and/or performed any services for Citi ..." and BNP Paribas'
    # "Have you ever worked in BNP Paribas?" went Yes (2026-11-04..06).
    employer = _named_employer(q)
    if employer and not re.search(r"\b(?:willing|able|prepared|happy|agree|consent)\b", q) \
            and not any(h and (h.split()[0] in employer or employer.split()[0] in h) for h in held):
        return "no", f"never worked for {employer}"
    # Cigna: "If you become employed by The Cigna Group, will you be engaged or
    # involved in any other business or employment ...?" went Yes.
    # "visa sponsorship or any OTHER WORK authorization" is a legal question,
    # and "your information will be available for other employment" asks for
    # consent: Quanex got "Do Not Consent" (2026-12-27).
    if not re.search(r"\b(?:visa|sponsor\w*|authori[sz]ation|permit)\b", q) \
            and re.search(r"\b(?:do|are|will|would|have|did) you\b", q) and "consent" not in q \
            and re.search(r"\b(?:any )?(?:other|outside|secondary|side|additional) (?:business\w*|employment|jobs?|work|occupation|activit\w*)\b(?! opportunit)", q) \
            and re.search(r"\b(?:engaged|involved|hold|have|own|run|plan|intend|continue|perform|employed)\b", q) \
            and not re.search(r"\b(?:willing|able|open|prepared|happy|interested|consider)\b", q):
        return "no", "no other business or employment"
    # "Student / Employee / Alumnus at JKU" (a university's own form): "Graduate"
    # went out for an applicant who never studied or worked there.
    at_org = re.match(r"^(?:are you (?:a |an )?)?(?:student|employee|staff|alumn\w*|graduate|former student|former employee)s? (?:at|of) (.{2,40})$", q)
    if at_org:
        org = normalize_text(at_org.group(1))
        schools = [normalize_text(str(e.get("school") or "")) for e in (profile.get("education") or []) if isinstance(e, dict)]
        if not any(x and (x.split()[0] in org or org.split()[0] in x) for x in held + schools):
            return "no", f"never studied or worked at {org}"
    # Cargolux: "would you be willing to provide your criminal records of the
    # five last years ... to the airport police?" went No -- read as a
    # conviction question. Providing a record is consenting to a check.
    if re.search(r"\b(?:provide|submit|obtain|produce|present|share|supply)\b.{0,30}\b(?:criminal|police)\s+(?:records?|certificates?|clearances?|extracts?)\b", q) \
            and not _NEGATED.search(q):
        return "yes", "consents to provide a criminal record certificate"
    # Marsh: "Are you currently (or previously within the last 12 months)
    # employed by a government agency or state-owned entity?" went Yes from
    # the answer bank. The applicant never worked for a government body.
    if re.search(r"\b(?:employed|work\w*) (?:by|for|at) (?:a |any )?(?:government|state owned|public sector|federal|municipal)\b", q) \
            and not re.search(r"\b(?:family|relative|spouse|willing|able|agree)\b", q):
        return "no", "not a government employee"
    # A relative in government (Marsh) -- none on record.
    if re.search(r"\b(?:family member|relative|spouse|close family)\b.{0,80}\b(?:government|state owned|public official|politically exposed)\b", q) \
            and not re.search(r"\b(?:willing|able|agree|consent)\b", q):
        return "no", "no relative in government on record"
    # Wise: "Were you involved, in any capacity, in the audit of Wise's financial
    # statements ... in the last 12 months?" went Yes. Auditing the employer is
    # a tie to it; nothing on record holds one.
    if re.search(r"\baudit\w* (?:of|for) (?:\w+ ){0,3}financial statements\b|\bexternal audit(?:or| firm)\b", q) \
            and not re.search(r"\b(?:willing|able|prepared|happy|agree|consent)\b", q):
        return "no", "no involvement with the employer's audit on record"
    # THE OWNER CLAIMS THE WORK, HOWEVER LONG THE QUESTION (user, 2026-10-25,
    # repeated): "Have you ever served as the end-to-end principal owner ...",
    # "... reviewed ... and personally deployed ...", "Have you designed an AWS
    # Multi-Account strategy ..." are Yes. They ran past the length guard below
    # and a model answered No. Only records stay records.
    claimed = _without_unrecorded(_claimed_experience(q, prefs), label, q, prefs)
    if claimed:
        return claimed
    # THE APPLICATION'S OWN TRUTH STATEMENT. Salesforce: "I acknowledge that I
    # have read, reviewed and answered the above questions truthfully ...
    # select yes if you acknowledge" went No (2026-12-15).
    if re.match(r"^(?:i|by \w+ing\b.{0,60}\bi) (?:hereby )?(?:acknowledge|certify|confirm|declare|attest)\b", q) \
            and re.search(r"\b(?:truthful\w*|accurate\w*|true and (?:correct|complete|accurate))\b", q):
        return "yes", "the application is answered truthfully"
    # "I understand that any offers of employment may be conditioned upon my
    # satisfactory completion of pre-employment screening" is acknowledged; No
    # was sent as if it asked for a permit (Marmon, 2026-12-25).
    # "Do you understand this role does not involve AWS ...?" got No (Opti9, 2026-12-28).
    if re.search(r"\bdo you (?:understand|acknowledge|recogni[sz]e|accept) (?:that )?(?:this|the) (?:role|position|job|vacancy|contract)\b", q):
        return "yes", "understands the employer's statement"
    if re.match(r"^i (?:hereby )?(?:understand|acknowledge|recogni[sz]e) (?:and (?:agree|accept|acknowledge) )?that\b", q) \
            and not re.search(r"\bi (?:am|have|hold|possess|was)\b", q):
        return "yes", "understands the employer's statement"
    # STEM OPT is a student-visa extension; needing a sponsor is another
    # question (PNC sent Yes, 2026-12-24).
    if re.search(r"\bstem opt\b", q) and not re.search(r"\bsponsor\w*|\bvisa\b|\bh-?1b\b", q):
        return "no", "no STEM OPT on record"
    # "Are you willing to complete the applicable site-access and
    # work-authorisation checks?" is consent, not standing (2026-12-16).
    if len(q) <= 220 and _CHECKS.search(q) and not _NEGATED.search(q) and re.search(
            r"\b(?:are you|would you be) (?:willing|prepared|happy|able) to (?:complete|undergo|submit to|pass|consent to)\b", q):
        return "yes", "consents to pre-employment checks"
    if len(q) > 220:
        return None
    if _LEGAL.search(q):
        return None  # legal standing has its own reader (legal_claim)
    negated = bool(_NEGATED.search(q))

    # -- record facts ------------------------------------------------------
    if re.search(r"\b(?:under|younger than|below) (?:the age of )?(?:18|eighteen)\b", q) and _ASKS.match(q) and not negated:
        return ("no" if applicant.is_adult() else "yes"), "age from the date of birth on record"
    if re.search(r"\b(?:18|eighteen)\b.{0,25}\b(?:years|older|age)\b|\bof legal age\b|\bover the age of\b", q) and not negated:
        return ("yes" if applicant.is_adult() else "no"), "age from the date of birth on record"
    if re.search(r"\b(?:currently|presently)\s+(?:a\s+)?(?:student|enrolled)\b|\bare you (?:a )?student\b", q) and not negated:
        return ("yes" if applicant.is_student() else "no"), "education record"
    if re.search(r"\b(?:convicted|conviction|felony|criminal (?:record|offen\w+))\b", q) and not negated and not _CHECKS.search(q):
        record = normalize_text(str(personal.get("criminal_record") or ""))
        if record in {"no", "false", "none"}:
            return "no", "no criminal record"
    if re.search(r"\b(?:driv\w*(?: s)? licen[cs]e|cdl|fuhrerschein|rijbewijs|permis de conduire)\b", q) and not negated and not re.search(
            # "Driver's License Number / Class / State" asks for a detail of the
            # licence, never Yes or No (City of Atlanta got "Yes", 2026-12-25).
            r"\b(?:number|no|nr|nummer|class(?:es)?|state|province|country|expir\w*|issu\w*|type|categor\w*|endorsements?)\W*$", q):
        # A licence of another named country is not the one on record.
        named = re.search(r"\b(canadian|american|us|u s|uk|british|eu|european|german|dutch|french|swiss|irish|australian|ontario|quebec|state)\b[^?]{0,25}\bdriv", q)
        if named and not applicant.home().mentioned_in(named.group(1)) and not (
                applicant.home().bloc == "EU" and named.group(1) in {"eu", "european"}):
            return "no", f"the licence on record is {applicant.home().demonym}"
        # A provincial class is a licence of that province: Alberta/BC "Class
        # 5", Ontario "G/G2", "AZ/DZ" (Calgary job answered Yes, 2026-12-21).
        if re.search(r"\bclass [1-7]\b|\b(?:g|g1|g2|az|dz)\b(?: class)? (?:driv\w*(?: s)? )?licen[cs]e", q) and applicant.home().iso2 != "CA":
            return "no", "the licence on record is not a provincial class"
        # A lorry or bus licence is its own class (CPS Energy was told Yes, 2026-12-26).
        if re.search(r"\b(?:cdl|commercial driv\w*)\b", q) and " or " not in f" {q} " and not re.search(
                r"\b(?:C|CE|C1|C1E|D|DE|D1)\b", str(prefs.get("driving_license_classes") or "").upper()):
            return "no", "no commercial licence class on record"
        if prefs.get("driving_license") is True and not re.search(r"\b(?:c|ce|d|cdl|commercial|truck|forklift)\b", q):
            return "yes", "driving licence " + str(prefs.get("driving_license_classes") or "")
    # "Is there anything that may affect your ability to obtain these checks?"
    # (MEGT: police / WWCC / reference checks) -- nothing on record does.
    if re.search(r"\b(?:anything|any reason|any issue\w*)\b.{0,40}\b(?:affect|prevent|impact|stop)\w*\b.{0,40}\b(?:check|clearance|screening)\w*", q)             and personal.get("criminal_record") in (False, "No", "no", "none", "None"):
        return "no", "no criminal record; nothing on record affects checks"
    # Australian checks a person HOLDS are records: none is held.
    if re.search(r"\b(?:working with children|wwcc|blue card|ochre card|ndis worker screening)\b", q) and re.search(
            r"^(?:do|have) you (?:currently )?(?:hold|have|possess)", q) and not negated:
        return "no", "no Working With Children Check held"
    if re.search(r"\b(?:aboriginal|torres strait|indigenous|first nations?)\b", q) and not negated:
        own = normalize_text(str(personal.get("indigenous") or ""))
        if own in {"no", "false"}:
            return "no", "not Aboriginal or Torres Strait Islander (record)"
    if re.search(r"\b(?:valid )?passport\b", q) and not negated and facts.get("has_valid_passport") is True:
        # A passport of a named country/union is a citizenship claim, not their
        # Turkish one ("Do you hold an Irish or EU Passport?" went out Yes,
        # Ministry Brands 2026-11-11).
        if re.search(r"\b(?:eu|e u|european|eea|schengen|irish|uk|british|us|u s|american|canadian|australian|german|dutch|french|swiss|italian|spanish|portuguese|polish|austrian|belgian|swedish|danish|finnish|norwegian|czech|romanian|hungarian|greek|maltese|luxembourg\w*|member state)\b[^?]{0,30}\bpassport", q) \
                and not any(item.mentioned_in(q) for item in applicant.citizenships()) \
                and not (any(item.bloc for item in applicant.citizenships())
                         and re.search(r"\b(?:eu|e u|european|eea|schengen|member state)\b", q)):
            return "no", "the passport on record is another country's"
        return "yes", "valid passport"
    # NEVER BARRED BY A REGULATOR: no licence, no financial or audit role on record
    # (BNY's PCAOB question went Yes, 2026-12-26). A dismissal is another question.
    if not negated and re.match(r"(?:have|has|had|were|are|did) (?:you|your)\b", q) \
            and re.search(r"\b(?:barred|debarred|suspended|sanctioned|censured|disciplined|disciplinary action|disqualified|revoked|excluded)\b", q) \
            and re.search(r"\b(?:oversight board|pcaob|sec|finra|fca|regulator\w*|regulatory|licensing (?:board|body|authority)|professional body|"
                          r"licen[sc]e|federal (?:program\w*|health\w*|contract\w*)|government (?:program\w*|contract\w*))\b", q) \
            and not re.search(r"\bdriv\w*|\bclearance\b|\bvisa\b", q):
        return "no", "no regulator's sanction on record"
    # "BSC" can be a company (Boston Scientific's "Have you participated in BSC
    # co-op programme?" got Yes as the B.Sc., 2026-11-13): an abbreviation
    # beside programme/employee words is not the degree.
    if not negated and re.search(r"\b(?:participat\w*|been (?:part|a member) of|enrolled in|member of)\b.{0,50}\b(?:co ?op|program(?:me)?|scheme)\b", q):
        return "no", "no employer programme participation on record"
    bsc_is_company = bool(re.search(r"\bb ?sc\b", q)) and bool(re.search(
        r"\b(?:program(?:me)?s?|co ?op|employees?|participat\w*|worked|work for|interview\w*|internship\w*)\b", q))
    if re.search(r"\b(?:bachelor\w*|university degree|college degree|undergraduate degree|b ?sc|degree in (?:it|computer|information))\b", q) \
            and not re.search(r"\bin (?:the )?(?:netherlands|germany|canada|united states|usa|us|uk|united kingdom|ireland|australia|austria|belgium|"
                              r"france|switzerland|sweden|denmark|norway|finland|spain|italy|poland|eu)\b", q) \
            and not negated and not (bsc_is_company and not re.search(r"\b(?:bachelor\w*|degree)\b", q)):
        # "bachelor OR master's" is satisfied by the bachelor's (Ericsson:
        # "completed your bachelor or master's studies ... by August 2027"
        # went No twice, 2026-11-15/16). Only "bachelor AND master" or a
        # master's asked alone is beyond the record.
        if re.search(r"\b(?:master|msc|mba|phd|doctor)\w*\b", q) and not re.search(
                r"\b(?:bachelor\w*|b ?sc|undergraduate)\b\s*(?:\w+\s+){0,2}(?:or|and/or|/)\s+(?:a\s+)?(?:master|msc|mba|phd|doctor)", q):
            return ("yes" if applicant.degree_level() >= (4 if re.search(r"\b(?:phd|doctor)\w*\b", q) and not re.search(
                r"\b(?:master|msc|mba)\w*\b", q) else 3) else "no"), "highest degree on record"
        # "A DEGREE ..., PLUS AT LEAST FIVE YEARS" ASKS FOR BOTH. The degree alone
        # said Yes one page before the form asked for the years and got 3
        # (Dayforce, 2026-12-25). "A degree OR five years" is met by the degree.
        both = _years_asked(q)
        career = applicant.total_years()
        if both is not None and career and both > career and re.search(
                r"\b(?:degree|bachelor\w*|b ?sc)\b.*\b(?:plus|and|with|along with|as well as|combined with)\b"
                r"(?: (?:a |an )?(?:at least|minimum(?: of)?|min|over|more than))? (?:\w+ )?(?:\(?\d+\)? ?\+? ?)?(?:or more )?(?:years?|yrs?)\b", q):
            return "no", f"degree on record, but {career:g} years of experience against {both}"
        return ("yes" if applicant.degree_level() >= 2 else "no"), applicant.degree_line() or "no degree on record"
    if re.search(r"\b(?:master\w*|msc|mba|ph ?d|doctorate)\b.{0,20}\bdegree\b|\bdo you have an? (?:master|msc|mba|phd)", q) and not negated:
        wants = 4 if re.search(r"\b(?:ph ?d|doctorate)\b", q) and not re.search(r"\b(?:master\w*|msc|mba)\b", q) else 3
        return ("yes" if applicant.degree_level() >= wants else "no"), "highest degree on record"
    if re.search(r"^(?:are|r) you (?:currently |presently )(?:employed|working)\b(?! (?:with|for|on|in|at|as|from) )|^are you (?:employed|working)$", q) and not negated:
        employed = personal.get("currently_employed")
        if isinstance(employed, bool):
            return ("yes" if employed else "no"), "current employment from the record"
    if not negated and (
        re.search(r"\b(?:previously|ever|formerly)\b.{0,30}\b(?:work\w*|employ\w*)\b.{0,15}\b(?:for|at|by|with) (?:us|our|this)\b", q)
        # Telstra: "Have you worked with us before?" went Yes (2026-10-26).
        or re.search(r"\b(?:work\w*|employ\w*|been) (?:for|at|by|with) us\b.{0,20}\b(?:before|previously|in the past)\b", q)
        # Microsoft: "Have you ever worked with Microsoft as a full-time /
        # part-time employee, intern, vendor ..." went Yes, and "in what
        # capacity" got "Intern". A role named after the company is employment.
        or re.search(r"\b(?:ever|previously|before|formerly)\b.{0,15}\b(?:work\w*|employ\w*)\b (?:with|for|at|by) .{2,50}? as an? "
                     r"(?:full[- ]?time|part[- ]?time|employee|intern|contractor|vendor|consultant|temp\w*|freelanc\w*|supplier|agency)", q)
        # An EMPLOYER is worked for/at/by; "worked with Linux before" is a
        # tool question and was answered No. A kind ("for a provider") or a
        # skill the record names is not an employer either.
        or (re.search(r"^(?:have|did) you (?:ever |previously )?(?:been )?(?:employed|work\w*) (?:by|for|at) (?!(?:a|an|any|other|similar)\b).{2,90}\b(?:before|previously|in the past)\b", q)
            and not _skill_hits(q, dict(profile_data or {}) if isinstance(profile_data, dict) else {}))
        or re.search(r"\bpreviously been employed by\b|\bformer employee\b|\beerder (?:voor|bij) (?:ons|\w+) gewerkt\b|"
                     r"\b(?:bereits|schon (?:einmal)?|fruher) (?:bei|fur) (?:uns|\w+) (?:gearbeitet|tatig|beschaftigt)\b", q)
    ):
        return "no", "never worked for this employer"
    # "To help us understand your preferences related to personal data ..., are you
    # an existing HP employee?" read as a consent and went Yes (2026-12-27).
    if re.search(r"\bare you (?:currently |already )?(?:an? |our )?(?:existing|current|active|internal) (?:[\w&.'-]+ ){0,4}?"
                 r"(?:employee|colleague|associate|staff member|team member)\b", q) and not negated:
        return "no", "not employed by this employer"
    if re.search(r"\b(?:relative|related to|family member)\b.{0,40}\b(?:employ\w*|work\w*)\b", q) and not negated:
        if personal.get("related_to_employee") is False:
            return "no", "no relatives at the employer"
    if re.search(r"\b(?:referred|referral|empfohlen|aanbevolen)\b.{0,70}\b(?:employee|employees|mitarbeiter\w*|medewerker\w*|staff)\b", q) and not negated and facts.get("referred_by_employee") is False:
        return "no", "not referred"

    # -- languages ---------------------------------------------------------
    # EVERY LANGUAGE NAME, not only the ones the applicant holds: "Do you speak both
    # Russian and English?" knew only English and went Yes; "communicate
    # FLUENTLY in French" missed "fluent" and the willing-stance rule said Yes
    # (Fundraise Up, Toast, 2026-11-19/20).
    _langs = _LANGUAGE_NAMES
    lang = re.search(r"\b(?:speak\w*|fluen\w*|proficien\w*|command|communicat\w*|converse|write|read)\b.{0,40}\b(?:" + _langs + r")\b|"
                     r"\b(?:" + _langs + r")\b.{0,40}\b(?:fluen\w*|proficien\w*|speaker|native|skills?|level|knowledge)\b", q)
    if lang and not negated:
        # EVERY language the sentence asks for: "fluent in Dutch and English"
        # is No with no Dutch, whatever the English.
        names = list(dict.fromkeys(re.findall(r"\b(" + _langs + r")\b", q)))
        native = bool(re.search(r"\bnative\b|\bmother tongue\b", q))
        need = 5 if re.search(r"\bfluen\w*|business|professional|full\b", q) else 3
        # "basic German skills" is what A2 is.
        if re.search(r"\b(?:basic|elementary|beginner|some|any|a1|a2)\b", q) and not re.search(r"\bfluen\w*", q):
            need = 1
        verdicts = []
        for name in names:
            cefr = str(prefs.get(f"{name}_cefr") or "").upper()
            rung = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}.get(cefr)
            if rung is None:
                if name == "english" or applicant.held_language(name):
                    return None
                verdicts.append(("no", f"no {name} on record"))
            elif native:
                verdicts.append((("yes" if (applicant.held_language(name) or applicant.Language("")).native else "no"), f"{name} {cefr}"))
            else:
                verdicts.append((("yes" if rung >= need else "no"), f"{name} {cefr}"))
        if verdicts:
            for verdict in verdicts:
                if verdict[0] == "no":
                    return verdict
            return verdicts[0]

    # -- checks the applicant consents to ---------------------------------
    # Chartwell: "are you in agreement with completing a Vulnerable Sector
    # Screen or Criminal Record Check?" went No (2026-12-20).
    if _CHECKS.search(q) and re.search(r"\b(?:willing\w*|consent|agree|agreement|undergo|submit|pass|able|comfortable|complete|completing)\b", q) and not negated:
        return "yes", "consents to pre-employment checks"

    # -- years of a skill --------------------------------------------------
    hits = _skill_hits(q, profile)
    asked_years = _years_asked(q)
    # YEARS SPENT INSIDE A KIND OF EMPLOYER ARE A RECORD. "At least 3 years in a
    # Systems Administrator role within an MSP environment" counted every year
    # of IT work and went Yes; no job on record is at an MSP (2026-12-26).
    if asked_years is not None and _ASKS.match(q) and not negated \
            and re.search(r"\b(?:msps?|managed services? provider)\b", q) \
            and not re.search(r"(?i)\bmsp\b|managed services? provider",
                              " ".join(str(row) for row in (profile.get("work_experience") or []))):
        return "no", "no managed service provider in the work history"
    if asked_years is not None and _ASKS.match(q) and not negated and re.search(r"\b(?:experience|years?)\b", q):
        if hits:
            have = max(y for _k, y in hits)
            if have:
                return ("yes" if have >= asked_years else "no"), f"{hits[0][0]}: {have} years on record"
        total = int(prefs.get("total_years_experience") or 0)
        # MORE YEARS THAN HIS WHOLE CAREER is No whatever the subject ("at
        # least five years ... as an IT Business Analyst" got "3").
        if total and asked_years > total and re.search(r"\bexperience\b", q):
            return "no", f"{total} years of experience in all"
        if re.search(r"\b(?:it|professional|work|relevant|industry|technical)\b.{0,20}\bexperience\b|\bexperience in (?:it|the field)\b", q):
            if total:
                return ("yes" if total >= asked_years else "no"), f"{total} years of IT experience"
        return None

    # -- experience with a named technology -------------------------------
    if _ASKS.match(q) and _EXPERIENCE_ASK.search(q) and not negated and academic_ml_only(q):
        return "no", "machine learning on record is coursework"
    if _ASKS.match(q) and _EXPERIENCE_ASK.search(q) and hits and not negated:
        return "yes", "on record: " + ", ".join(k for k, _y in hits[:3])
    # THE OWNER CLAIMS HANDS-ON WORK WITH THE STACK (user, 2026-10-25): a
    # tool/technology experience question is Yes even when the record does
    # not name it ("Have you previously installed, configured, and maintained
    # macOS in a production environment?" went No). Records stay records:
    # certificates, licences, clearances, degrees and year thresholds are not
    # touched here.
    claimed = _without_unrecorded(_claimed_experience(q, prefs), label, q, prefs)
    if claimed:
        return claimed

    # -- willingness / availability ---------------------------------------
    if _WILLING.search(q) and not negated and prefs.get("work_stance_default_yes") is True:
        return "yes", "work stance: willing (shifts, travel, on-call, relocation)"
    if re.search(r"^(?:do you|are you)\b.{0,40}\b(?:shift|night|weekend|on call|on-call|overtime|travel|rotation|24 7)\b", q) and not negated:
        if prefs.get("work_stance_default_yes") is True:
            return "yes", "work stance: willing"
    return None


_YES_WORDS = re.compile(r"^(?:yes|ja|oui|si|sí|sim|tak|evet|true|y|da|ano|igen|kyllä|i do|i am|i have|i can|i will)\b")
_NO_WORDS = re.compile(r"^(?:no|nein|non|nee|nie|hayir|hayır|false|n|nej|ne|i do not|i don t|i am not|i have not|i cannot)\b")


def agent_lie(question: str, row: str, profile_data: Any) -> str:
    """Why the page agent may not choose ``row`` for ``question``; "" when it may.

    Its clicks never pass the answer gates: it chose YES for "Do you hold a
    valid MD-102 certification?" with no certificate on record (Billennium,
    2026-12-25).
    """
    # A SCHOOL HE DID NOT ATTEND. The agent went for "Istanbul Technical
    # University" when the list lacked his own (TEGNA, 2026-12-25).
    named = normalize_text(str(row or ""))
    if re.search(r"(?i)\b(?:school|university|college|institution)\b", str(question or "")[:80]) \
            and not re.search(r"(?i)\b(?:why|how|describe|explain|tell us)\b", str(question or "")) \
            and re.search(r"\b(?:university|universitesi|institute|college|academy|polytechnic)\b", named) \
            and not re.search(r"\b(?:other|not listed|bachelor|degree)\b", named):
        kind = {"university", "universitesi", "institute", "college", "academy", "polytechnic", "of", "the", "school"}
        schools = [set(normalize_text(str(e.get("school") or "")).split()) - kind
                   for e in list(_profile(profile_data).get("education") or []) if isinstance(e, dict)]
        schools = [s for s in schools if s]
        if schools and not any(s & set(named.split()) for s in schools):
            return "the applicant did not attend that school; choose Other / Not listed"
    # A POSTAL CODE IS WHERE HE LIVES. "Provide valid Canadian postal code": the
    # agent made up one and it stayed in the portal's draft (2026-12-25).
    if re.search(r"(?i)\b(?:postal|post ?code|zip|plz|postleitzahl)\b", str(question or "")[:60]):
        own = re.sub(r"\W", "", str(dict(_profile(profile_data).get("personal") or {}).get("postal_code") or "")).casefold()
        typed = re.sub(r"\W", "", str(row or "")).casefold()
        if own and typed and any(c.isdigit() for c in typed) and own not in typed:
            return "that is not the applicant's postal code; never invent one"
    said = polarity(row)
    if not said or len(str(row or "")) > 60:
        return ""
    asked = str(question or "").strip()
    verdict = expected_yes_no(asked, profile_data)
    if verdict is not None:
        return "" if verdict[0] == said else f"the record says {verdict[0].upper()} ({verdict[1]})"
    if said == "yes" and not [c for c in list(_profile(profile_data).get("certifications") or []) if c] and re.search(
            r"(?i)\b(?:do|are|have) you\b.{0,40}\b(?:hold|have|possess|obtained|certified|current|active)\b.{0,80}"
            r"\b(?:certification|certificate|certified|licen[cs]ed? as)\b|\bare you .{0,30}\bcertified\b", asked) \
            and not re.search(r"(?i)\bbirth|medical|police|criminal|good conduct|driv|willing|able to obtain\b", asked):
        return "the applicant holds no certification; the true answer is NO"
    return ""


def polarity(answer: str) -> str:
    """'yes' / 'no' / '' for a written answer or an option row."""
    text = normalize_text(str(answer or ""))
    # The denial first: "I do not hold a valid permit" also opens with "i do".
    if _NO_WORDS.match(text):
        return "no"
    if _YES_WORDS.match(text):
        return "yes"
    return ""


def contradiction(label: str, options: list[str], answer: str, profile_data: Any) -> tuple[str, str] | None:
    """(expected, reason) when ``answer`` says the opposite of the record, else None.

    Only for closed questions: a Yes/No list, or a short Yes/No text.
    """
    rows = [str(o) for o in (options or []) if str(o).strip()]
    mixed = False
    if rows:
        polar = {polarity(r) for r in rows} - {""}
        if polar != {"yes", "no"} or len(rows) > 4:
            # A list with a No row among other kinds ("No / Student / Graduate")
            # still answers No when the record says No (JKU, 2026-11-05).
            if "no" not in polar or len(rows) > 6:
                return None
            mixed = True
    elif len(str(answer or "")) > 12:
        return None
    said = polarity(answer)
    if not said and not mixed:
        return None
    verdict = expected_yes_no(label, profile_data)
    if verdict is None or verdict[0] == said:
        return None
    if mixed and verdict[0] != "no":
        return None
    return verdict


#: Trades outside IT. Claiming hands-on work with any of these is a fabricated
#: record unless the profile itself names it.
_TRADE_TERMS = re.compile(
    r"\b(?:plcs?|scada|hmis?|dcs|vfds?|variable frequency drives?|motor (?:starters?|controls?)|flow ?meters?|"
    r"(?:automatic|control|solenoid) valves?|(?:analytical|pressure|level|temperature) transmitters?|instrumentation|"
    r"allen[- ]bradley|rockwell|siemens (?:s7|tia)|tia portal|ladder logic|hydraulics?|pneumatics?|hvac|welding|soldering|"
    r"cnc|autocad|solidworks|revit|fpga|pcb|oscilloscopes?|switchgear|high voltage|building automation|"
    r"phlebotomy|gmp|haccp|bookkeeping|payroll processing|tax returns?|"
    r"forklifts?|crane|drill(?:ing)? rigs?|railway signal\w*)\b", re.I)
_CLAIM_VERB = re.compile(
    r"\b(?:i have|i've|i am experienced|my (?:work|experience|background|role|industrial)|i (?:configured|integrated|maintained|"
    r"installed|programmed|operated|worked|managed|used|performed|troubleshot|calibrated|commissioned|handled|regularly|also))\b", re.I)
_NOT_A_CLAIM = re.compile(
    r"\b(?:not|never|haven't|hasn't|don't|rather than|instead of|new to me|would|will|eager|learn|transfer\w*|similar to|"
    r"closest|comparable|although|while|outside)\b", re.I)


_STARTUP_ASK = re.compile(r"\b(?:experience|worked|work|background)\b.{0,40}\b(?:start ?-?ups?|scale ?-?ups?|early[- ]stage)\b", re.I)


def without_startup_claim(answer: str, question: str, profile_data: Any) -> str:
    """A startup is a kind of EMPLOYER, so it is a record.

    "Do you have experience in a high-growth startup? If yes, ..." went out "Yes, I
    have gained valuable experience in fast-paced ..." (Fellow, 2026-12-28).
    """
    text = str(answer or "")
    data = _profile(profile_data)
    if not _STARTUP_ASK.search(str(question or "")) or re.search(r"start ?-?up|scale ?-?up", str(data.get("work_experience") or ""), re.I):
        return text
    if not re.match(r"(?i)\s*yes\b", text) and not re.search(r"(?i)\b(?:in|at|for|with) (?:an? |the )?(?:[\w-]+ ){0,3}(?:(?:start|scale)-?ups?|early[- ]stage)\b", text):
        return text
    if re.match(r"(?i)\s*no\b|.{0,40}\bnot\b", text):
        return text
    names = [str(j.get("company") or "").strip() for j in data.get("work_experience") or [] if j.get("company")][:2]
    if not names:
        return "No, I have not worked in a startup."
    return (f"No, not in a startup. My experience is at {' and '.join(names)}, where I ran infrastructure hands-on "
            "across servers, networks and cloud services.")


_INCIDENT_ASK = re.compile(
    r"\b(?:incident|outage)\b(?=.*\b(?:you|your)\b.*\b(?:help\w*|resolv\w*|handl\w*|fix\w*|led|troubleshoot\w*|respond\w*)\b)"
    r"|\b(?:you|your)\b.*\b(?:help\w*|resolv\w*|handl\w*|fix\w*|led|troubleshoot\w*|respond\w*)\b.*\b(?:incident|outage)\b", re.I | re.S)
_INCIDENT_PLATFORM = re.compile(r"\b(?:GCP|Google Cloud(?: Platform)?|GKE|Kubernetes|K8s|AWS|EKS|AKS|OpenShift)\b")


def recorded_incident(question: str) -> str:
    """The recorded production incident for "Describe an incident on GCP or Kubernetes you resolved".

    The model told a lab exercise as an incident, with IAM roles and firewall rules
    nobody changed (Harrison.ai, 2026-12-28). No story in the bank is on such a
    platform, so that is said first and the real incident follows. "" otherwise.
    """
    asked = str(question or "")
    named = list(dict.fromkeys(_INCIDENT_PLATFORM.findall(asked)))
    if not named or not _INCIDENT_ASK.search(asked) or not re.search(r"(?i)\b(?:describe|tell us|walk us|example|share|explain)\b", asked):
        return ""
    stories = dict(dict(applicant.knowledge() or {}).get("behavioral") or {}).get("stories") or []
    stories = [s for s in stories if isinstance(s, dict) and "incident_response" in (s.get("competencies") or [])]
    if not stories or any(_INCIDENT_PLATFORM.search(f"{s.get('situation')} {s.get('action')}") for s in stories):
        return ""
    story = next((s for s in stories if re.search(r"(?i)production", str(s.get("situation") or ""))), stories[0])
    action = str(story.get("action") or "").strip()
    return (f"I have not personally resolved a production incident on {' or '.join(named)}. The closest one I handled: "
            f"{str(story.get('situation') or '').strip()} What I did: {action[:1].lower() + action[1:]} {str(story.get('result') or '').strip()}")


def fabricated_trade_claims(answer: str, profile_data: Any) -> list[str]:
    """Equipment/trades a written answer claims and the record does not hold.

    JHFOSTER (2026-12-20): "Describe your experience with ... variable frequency
    drives, motor starters ..." was answered "I have hands-on experience
    configuring variable frequency drives" for an IT administrator.
    """
    text = str(answer or "")
    if len(text) < 40:
        return []
    record = normalize_text(str(_profile(profile_data)))
    found: list[str] = []
    claimed = False
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if _NOT_A_CLAIM.search(sentence):
            continue
        claimed = bool(_CLAIM_VERB.search(sentence))
        if claimed:
            found += [m.group(0) for m in _TRADE_TERMS.finditer(sentence)
                      if normalize_text(m.group(0)) not in record]
    return list(dict.fromkeys(found))


_DENIES = re.compile(
    r"(?i)\b(?:(?:have not|haven't|have never|did not|didn't)\s+(?:\w+\s+){0,2}?(?:used|use|worked|work|administered|managed|supported|had|operated|deployed|touched)"
    r"|(?:do not|don't) (?:yet )?have|have no|had no|lack)\b")


def without_denied_skill(answer: str, question: str, profile_data: Any) -> str:
    """The answer without "I have not used X" when the record holds years of X.

    "While I have not used OpenShift directly in production, ..." was sent for
    an applicant with a year of it on record (2026-12-27). The denying clause
    goes, the recorded years are said instead; no project is invented.
    """
    text = str(answer or "")
    if len(text) < 40 or not _DENIES.search(text):
        return text
    data = _profile(profile_data)
    years = {k: n for k, n in dict(data.get("skills_years") or {}).items() if n}
    held = [(k, n) for k, n in _skill_hits(normalize_text(str(question or "")), {"skills_years": years}) if n]
    said: list[str] = []
    kept: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        hit = [(k, n) for k, n in _skill_hits(normalize_text(re.sub(r"[.!?,;:]+", " ", sentence)), {"skills_years": years})
               if n and (k, n) in held] if _DENIES.search(sentence) else []
        if not hit:
            kept.append(sentence)
            continue
        said += [f"{'OpenShift' if k == 'openshift' else k.replace('_', ' ').title() if len(k) > 4 else k.upper()}"
                 f" ({n} year{'s' if n != 1 else ''})" for k, n in hit]
        # "While I have not ..., my work ...": the main clause stays.
        rest = re.match(r"(?is)\s*(?:while|although|though|even though)\b[^,]*,\s*(.+)", sentence)
        if rest:
            kept.append(rest.group(1)[:1].upper() + rest.group(1)[1:])
    if not said:
        return text
    return " ".join([f"I have hands-on experience with {' and '.join(dict.fromkeys(said))}.", *kept]).strip()


_DENIED_LIST = re.compile(
    r"(?P<head>\b(?:have not|haven't|have never|did not|didn't)\s+(?:\w+\s+){0,2}?(?:used|worked with|administered|managed|supported|operated|deployed)\s+)"
    r"(?P<names>[A-Z][\w.+#-]*(?: [A-Z][\w.+#-]*)*(?:,? (?:or |and |nor )?[A-Z][\w.+#-]*(?: [A-Z][\w.+#-]*)*)+)")


def without_denied_product(answer: str) -> str:
    """The answer without a listed skill inside "I have not administered A, B, or C".

    "I have not administered Kandji, Jamf, or Intune directly" was sent for an
    applicant whose CV lists Intune (Alpaca, 2026-12-28). The other names stay
    denied; the listed one is named as a skill, no project is invented.
    """
    text = str(answer or "")
    found = _DENIED_LIST.search(text)
    # "I have not used Lens, I use the command line": the pronoun is no product (Glassbox, 2026-12-28).
    if not found or re.search(r"\b(?:I|We|My|It|The|This|These|They|But|However)\b", found.group("names")):
        return text
    from app import applicant

    from .career_evidence import unrecorded_products
    names = [n.strip() for n in re.split(r",? (?:or|and|nor) |, ", found.group("names")) if n.strip()]
    known = applicant.knowledge()
    denied = [n for n in names if unrecorded_products(known, f"I have used {n} daily")]
    listed = [n for n in names if n not in denied]
    if not listed or not denied:
        return text
    words = denied[0] if len(denied) == 1 else f"{', '.join(denied[:-1])} or {denied[-1]}"
    text = text[:found.start("names")] + words + text[found.end("names"):]
    return f"{text.rstrip()} {' and '.join(listed)} {'is' if len(listed) == 1 else 'are'} among my skills."


_TELLS_WORK = re.compile(
    r"\b(?:responsibilit\w*|daily|weekly|tasks?|describe|summar\w*|example|experience|walk us through|tell us about)\b")


def without_implied_product(answer: str, question: str, company: str = "") -> str:
    """The answer opened with "I have not worked with X" when the question asks for work in X.

    "Summary of your responsibilities while acting as an LMS admin in Cornerstone"
    was told as "While supporting learning management platforms ..." (eSkillz, 2026-12-28).
    """
    text, asked = str(answer or "").strip(), str(question or "")
    if len(text) < 40 or _DENIES.search(text) or not _TELLS_WORK.search(normalize_text(asked)):
        return text
    from app import applicant
    from app.country_pay import resolve_country

    from .career_evidence import unrecorded_products
    named = [n for n in unrecorded_products(applicant.knowledge(), asked)
             if not resolve_country(n) and normalize_text(n) not in normalize_text(company)
             and not _skill_hits(normalize_text(n), {"skills_years": {k: 1 for k in _SKILL_ALIASES}})
             and not re.fullmatch(r"(?i)agile|scrum|kanban|itil|itsm|devops|finops|lean|saas|paas|iaas|english|git ?ops", n)
             and re.search(rf"\b(?:in|with|using|on|of|for) (?:the |an? )?{re.escape(n)}\b", asked)]
    # "such as X", "X or Y": something else may answer it.
    if len(named) != 1 or re.search(r"(?i)\be\.?g\b|\bsuch as\b|\blike\b|\bsimilar\b", asked) \
            or re.search(rf"\bor (?:an? )?{re.escape(named[0])}\b|\b{re.escape(named[0])},? or\b", asked):
        return text
    # A sentence that sets the scene in that product goes with it.
    rest = re.sub(r"^(?:While|When|As)\b[^.,]*,\s*(\w)", lambda m: m.group(1).upper(), text)
    return f"I have not worked with {named[0]} itself; this is what I did on the systems I ran. {rest}"


_PIPELINE = re.compile(r"\b(?:ci ?/ ?cd|jenkins|(?:build|deployment|delivery|release|integration)) pipelines?\b", re.I)
_AUTHORED = re.compile(
    r"\bi (?:(?:have|had|also|personally|successfully|helped?|helped to) )*(?:create[d]?|built|build|develop(?:ed)?|design(?:ed)?|"
    r"implement(?:ed)?|authored|wrote|set up|maintained|automated|managed|streamlined)\b", re.I)


def without_unrecorded_pipelines(answer: str) -> str:
    """The answer without a sentence claiming CI/CD pipelines the record denies.

    "...the CI/CD pipelines I helped create during my internships" went out
    although the career record's own limits say none is documented
    (2026-12-26). Silent when the record sets no such limit.
    """
    text = str(answer or "")
    if not _PIPELINE.search(text):
        return text
    evidence = dict(applicant.knowledge() or {}).get("evidence") or []
    limits = " ".join(str(e.get("claim_limits") or "") for e in evidence if isinstance(e, dict))
    if not re.search(r"ci/cd pipeline", limits, re.I):
        return text
    parts = re.split(r"(?<=[.!?])(\s+)", text)
    kept: list[str] = []
    for index in range(0, len(parts), 2):
        sentence = parts[index]
        if _PIPELINE.search(sentence) and _AUTHORED.search(sentence):
            continue
        kept.append(sentence + (parts[index + 1] if index + 1 < len(parts) else ""))
    shorter = "".join(kept).strip()
    return shorter if len(shorter) >= 80 else text


_AI_DENIAL = re.compile(
    r"\b(?:have ?n[o']t|have never|do ?n[o']t|do not|never)\b[^.!?]{0,40}\bus(?:e|ed|ing)\b[^.!?]{0,30}"
    r"\b(?:ai|llms?|artificial intelligence|language models?)\b(?![^.!?]*\b(?:without|unless|blindly|instead)\b)", re.I)


def without_ai_denial(answer: str) -> str:
    """The answer with "I have not used AI ..." replaced by the recorded use.

    "Which AI agents do you currently use?" opened with a denial although the
    record states daily use (2026-12-26). Silent when the record has none.
    """
    text = str(answer or "")
    if not _AI_DENIAL.search(text):
        return text
    for item in dict(applicant.knowledge() or {}).get("evidence") or []:
        if not isinstance(item, dict) or "inexperienced with AI" not in str(item.get("claim_limits") or ""):
            continue
        fact = str(next(iter(item.get("facts") or []), ""))
        if not fact.startswith("Uses "):
            return text
        used = "I use " + fact[5:].replace("; checks ", ". I check ")
        out = [used if _AI_DENIAL.search(s) else s for s in re.split(r"(?<=[.!?])\s+", text)]
        return " ".join(dict.fromkeys(out))
    return text


def honest_trade_answer(terms: list[str], profile_data: Any) -> str:
    """What is true instead, from the record."""
    years = int(dict(_profile(profile_data).get("preferences") or {}).get("total_years_experience") or 0)
    worked = f"{years} years of" if years else "my"
    ranked = dict(_profile(profile_data).get("skills_years") or {})
    skills = [str(k).replace("_", " ") for k in sorted(ranked, key=lambda k: -float(ranked.get(k) or 0))[:4]]
    return (
        f"My background is in {applicant.field_words() or 'a different field'} rather than {', '.join(terms[:3])}. "
        f"I bring {worked} hands-on work" + (f" with {applicant.joined(skills, 'and')}" if skills else "") + " and structured troubleshooting, "
        "and I would learn this equipment quickly on the same methodical basis: reading the documentation, "
        "isolating the fault and verifying the fix."
    )


_ZERO_RUNG = re.compile(r"^(?:no (?:experience|knowledge|skills?|proficiency)|none|not familiar|never(?: used)?|n/?a|not applicable)\b")
_MIDDLE_RUNG = re.compile(r"^(?:intermediate|working|moderate|good|competent|average|medium)\b")


def skill_rung(label: str, options: list[str], answer: str, profile_data: Any) -> str | None:
    """The row a technical "skill level in ..." list gets instead of a bare none.

    City of Richmond (2026-12-20): "skill level in VB.NET, Python, Java Script"
    went "No experience" for an applicant with two years of Python. A skill on
    record is at least the middle row; any other tool is the first row above
    none -- a bare "none" is the one answer the doctrine calls wrong.
    """
    rows = [str(o).strip() for o in (options or []) if str(o).strip()]
    q = normalize_text(str(label or ""))
    if not 3 <= len(rows) <= 8 or str(answer).strip() not in rows:
        return None
    if not re.search(r"\b(?:skill|knowledge|proficiency|expertise|competenc\w+|experience) level\b|\blevel of (?:skill|knowledge|proficiency|expertise|experience)\b"
                     r"|\brate your\b|\bproficiency (?:in|with)\b", q):
        return None
    if re.search(rf"\b(?:language proficiency|languages?|{_LANGUAGE_NAMES})\b", q) and not re.search(r"\b(?:query|programming|scripting) language", q):
        return None
    if re.search(r"\b(?:plc|scada|hmi|embedded|fpga|mechanical|medical|clinical|nursing|accounting|legal)\b", q):
        return None
    zero = [r for r in rows if _ZERO_RUNG.match(normalize_text(r))]
    if len(zero) != 1 or rows[0] != zero[0]:
        return None  # only a ladder written from none upwards
    held = max((years for _k, years in _skill_hits(f" {q} ", _profile(profile_data))), default=0)
    at = rows.index(str(answer).strip())
    if held >= 2:
        middle = next((i for i, r in enumerate(rows) if _MIDDLE_RUNG.match(normalize_text(r))), 0)
        return rows[middle] if middle > at else None
    return rows[1] if at == 0 else None


def years_cap(label: str, context: str, answer: str, profile_data: Any) -> str | None:
    """A years-of-experience number above the record, corrected; else None.

    Supportwave's skills matrix ("Skill / Years Experience") went out with
    Desktop = 8 for an applicant whose whole career is three years.
    """
    text = str(answer or "").strip()
    if not re.fullmatch(r"\d{1,2}(?:[.,]\d)?\+?", text):
        return None
    # The number answers its own label: an hourly wage of 37 beside a question
    # about "years of experience" became 3 (CareDx, 2026-12-26).
    if re.search(r"\b(?:wage|salary|pay|compensation|remuneration|rate|notice|age|hours?|days?|weeks?|percent\w*|gpa)\b", normalize_text(label)) \
            and not re.search(r"\byears?\b|\byrs\b|\bexperience\b", normalize_text(label)):
        return None
    where = normalize_text(f"{label} {str(context or '')[:400]}")
    if not re.search(r"\byears?\b.{0,40}\bexperience\b|\bexperience\b.{0,40}\byears?\b|\byrs\b", where):
        return None
    profile = _profile(profile_data)
    total = int(dict(profile.get("preferences") or {}).get("total_years_experience") or 0)
    if not total:
        return None
    value = float(text.rstrip("+").replace(",", "."))
    hits = _skill_hits(f" {normalize_text(label)} ", profile)
    ceiling = max((y for _k, y in hits), default=0) or total
    if value <= ceiling:
        return None
    return str(ceiling)
