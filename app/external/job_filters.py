"""Which adverts the applicant does not apply to, by the words in their title.

One list for both gates: the LinkedIn card scan (no page load spent) and the
local apply path (open-tab mode, where no card was read first).
"""

from __future__ import annotations

from app import applicant

import os
import re
from typing import Any

#: Default when external_config.json names no list. A senior role asks for
#: years many applicants do not have; an internship is another kind of search.
DEFAULT_SKIP_TITLE_WORDS: tuple[str, ...] = ("senior", "intern")

#: Spellings of the same level, matched as whole words: "intern" must not
#: catch "International" or "Internal IT".
_WORD_FORMS: dict[str, str] = {
    "senior": r"senior|snr\.?|sr\.?",
    "intern": r"intern|interns|internship|internships|praktikum|praktikant(?:in)?|"
              r"stagiaire|stagiair|tirocinio|tirocinante|stajyer|staj|becario|becaria|"
              # Jobs only a current student may take. "Student Information
              # Systems Administrator" is an ordinary job and stays.
              r"co-?op(?! (?:bank|group|food))|(?:working|summer) (?:student|scholar|analyst)s?|student assistant|"
              r"werkstudent(?:in|:in|enstelle|enjob)?|students?(?=\s*(?:$|[(,|–-]))",
}


#: THE TITLE MUST NAME HIS FIELD. A skip list only removes what someone
#: thought of: "Power System Design Engineer", "BIM Engineer" and "Inspector -
#: Wet Utilities" (Dubai) and a run of security roles were applied to because
#: no skip word caught them (user, 2026-11-17: "just relevant ones stay").
#: A title passes only if it names systems / network / infrastructure / IT
#: support / cloud-DevOps work, in any of the languages their searches return.
#: `local_fallback.required_title_words` (regex fragments) replaces this list;
#: an empty list turns the check off.
DEFAULT_REQUIRED_TITLE_WORDS: tuple[str, ...] = (
    r"it", r"ict", r"i\.t\.", r"it-\w+", r"edv", r"tic",
    r"sys\w*", r"systems?", r"systeem\w*", r"syst[eè]mes?", r"sistem\w*", r"järjestelmä\w*",
    r"net\w*ops", r"network\w*", r"netzwerk\w*", r"netwerk\w*", r"r[ée]seaux?", r"redes", r"rete",
    r"võrgu\w*", r"ağ", r"tietoliikenne\w*", r"telecom\w*", r"telekom\w*", r"voip",
    r"infra\w*", r"cloud\w*", r"(?:dev|ai|git)ops", r"sre", r"site reliability", r"azure", r"aws", r"gcp", r"kubernetes",
    r"microsoft", r"m365", r"o365", r"office ?365", r"intune", r"sccm", r"active directory",
    r"help ?-?desk", r"service ?-?desk", r"desktop", r"deskside", r"end[- ]?user", r"endpoint",
    r"workplace", r"workspace", r"support\w*", r"soporte", r"destek\w*", r"lähituki\w*",
    r"linux", r"unix", r"windows", r"server\w*", r"sysadmin", r"it[- ]admin\w*",
    r"administrat(?:or|ors|ör|eur|ore|ora|ador|orin)\w*", r"administrador\w*",
    r"data ?-?cent(?:er|re)s?", r"datacenter", r"noc",
    # "Technician" alone is no field: electricians, aircraft, cooling and
    # repair jobs were applied to on that one word (2026-12-26).
    # Five of the applicant's own field dropped in one night (2026-12-26).
    r"red ?hat", r"rhel", r"firewalls?", r"(?:m|o|office )?365", r"cisco", r"ipam", r"managed services", r"hpc",
    r"high performance computing",
    r"pc", r"remote hands", r"wireless", r"wi-?fi", r"informati\w*", r"bilgi", r"computer", r"hosting",
    r"vmware", r"virtuali\w*", r"citrix", r"storage", r"backup", r"platform",
    r"unified communications", r"ip", r"ipx", r"voice core", r"directory services?",
    r"cluster", r"hypercare", r"monitoring", r"command cent(?:er|re)", r"deployment",
    r"(?:service )?operations?(?: and| &)?(?: delivery| development)? (?:analyst|engineer|specialist)",
)

_OFF_PROFILE = "off-profile role (no IT/system/network word)"


#: HE DOES NOT WANT SUPPORT-DESK WORK (user, 2026-12-22): IT support, help
#: desk, service desk, desktop / end-user / technical support. A title whose
#: job is administration or system/network/cloud engineering stays, whatever
#: it says about support ("System Engineer - deployment and support").
_SUPPORT_ROLE = re.compile(
    r"support(?!ing|ed|ive)\w*|help[ -]?desk\w*|service[ -]?desk\w*|desk[ -]?side|desktop (?:engineer|technician|analyst)|"
    # "Dedicated Onsite IT Technician": users' machines on the spot (2026-12-27).
    r"\b(?:it|ict|pc|computer|information technology)(?: field| onsite| on-site)? technician|"
    r"end[- ]?user (?:services?|technology|computing)|(?:1st|2nd|first|second)[ -](?:line|level)|"
    r"\bdestek\w*|\bsoporte\b|\bassistenza\b|\bl[äa]hituki\w*|yard[ıi]m masas[ıi]", re.I)
_CORE_ROLE = re.compile(
    r"(?<!desk )(?<!support )(?<!level )administrator\w*|administrador\w*|sys\s?admin|y[öo]neticisi|devops|"
    r"\bsystems? engineer|"
    r"\b(?:network|cloud|infra(?:structure|ops)?|linux)(?:[\s&/,-]+\w+){0,3}[\s&/,-]+(?:engineer|specialist|technician|analyst)", re.I)


def support_desk_role(title: str) -> bool:
    text = " ".join(str(title or "").split())
    return bool(_SUPPORT_ROLE.search(text)) and not _CORE_ROLE.search(text)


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
    if section.get("skip_support_roles") and support_desk_role(text):
        return "support desk role"
    required = section.get("required_title_words")
    needed = tuple(required or ()) if required is not None else (
        DEFAULT_REQUIRED_TITLE_WORDS if applicant.works_in_it() else ())
    # A NETWORK OF PEOPLE IS NOT A COMPUTER NETWORK: "Career Network Specialist
    # - Savings" (an insurer's adviser) was applied to on that word (2026-12-26).
    text = _PEOPLE_NETWORK.sub(" ", text) if needed else text
    # THE TITLE ITSELF NAMES THE OTHER FIELD: "High Lift System Specialist",
    # "Signaling Systems Engineer - ETCS", "DSP System Engineer". The advert
    # check needs the page open; the card already says it.
    if required is None and needed and _OTHER_FIELD_TITLE.search(text) and not _IT_TITLE.search(text):
        return _OFF_PROFILE
    if needed and not re.search(
        r"(?<![\w])(?:" + "|".join(str(w) for w in needed if str(w).strip()) + r")(?![\w])", text, re.I
    ):
        return _OFF_PROFILE
    return ""



_PEOPLE_NETWORK = re.compile(
    r"\b(?:career|dealer(?:ship)?|broker(?:age)?|agent|agency|advis[eo]r|provider|physician|hospital|partner|retail|store|branch|"
    r"franchise|sales|distribution|supplier|alumni|donor|school|social|influencer|affiliate|creator|logistics|transport(?:ation)?|"
    r"supply chain|road|rail|water|sewer|gas|heat(?:ing)?|electricity|ad|media)\s+networks?\b", re.I)

_OTHER_FIELD_TITLE = re.compile(
    r"\b(?:flight|avionics?|aircraft|aerospace|propulsion|hydraulic\w*|high[- ]lift|hypersustentateurs?|carburant|payload|"
    r"spacecraft|satellites?|signal?ling|etcs|ertms|rolling stock|mbse|dsp|fpga|rf|power systems?|scada|plc|hvac|robotics?|"
    r"building systems?|facilit(?:y|ies) systems?|learning (?:management )?systems?|lms|learning technolog(?:y|ies)|mechanical|mechatronic\w*|electrical|electrician|elektroniker|industrial automation|uas|uav|radar|automotive|ups|"
    # Luma "Research Scientist / Engineer", Tensordyne "Systems Performance Modeling" (2026-12-28).
    r"(?:research|data|applied|machine learning|ml|ai) scientists?|performance modell?ing|modell?ing (?:and|&) simulation)\b", re.I)


#: "SYSTEMS ENGINEER" IS ALSO AN AIRCRAFT'S, A TRAIN'S AND A WAFER MACHINE'S.
#: The title alone cannot tell; the advert can. Measured on the 120 sent jobs
#: whose title has no IT word (2026-12-22): every real IT job names at least as
#: many IT terms as engineering ones, 44 of the others at least two fewer
#: (Alstom, Honeywell, Airbus, Lam Research, Hitachi Rail).
_IT_TITLE = re.compile(
    r"\b(?:it|ict|network\w*|cloud\w*|devops|linux|windows|support|help ?desk|service ?desk|infrastructure|administrat\w*|"
    r"azure|aws|data ?cent\w+|desktop|workplace|platform|kubernetes|microsoft|noc|telecom\w*|m365|server|end user|endpoint)\b", re.I)
_IT_TERMS = re.compile(
    r"\b(?:active directory|windows server|linux|vmware|hyper-?v|azure|aws|gcp|kubernetes|docker|terraform|ansible|"
    r"(?:office|microsoft) 365|m365|intune|exchange|dns|dhcp|vpn|firewalls?|cisco|fortinet|routing|switching|lan|wan|tcp/ip|"
    r"ticketing|servicenow|help ?desk|service ?desk|itil|sccm|powershell|bash|virtuali[sz]ation|backup|servers?|ci/cd|"
    r"monitoring|end[- ]?users?|troubleshoot\w*|cloud|sysadmin|system administration|saas|sql|network\w*|python|devops|"
    r"it (?:support|infrastructure|systems|operations|services))\b", re.I)
_ENGINEERING_TERMS = re.compile(
    r"\b(?:aircraft|aerospace|avionics?|flight|spacecraft|satellites?|payload|missile|radar|sonar|weapons?|combat|defen[cs]e|"
    r"military|naval|uav|drones?|rail(?:way)?|rolling stock|signal?ling|etcs|ertms|automotive|vehicles?|mechanical|"
    r"hydraulic\w*|pneumatic\w*|electrical engineering|mechatronic\w*|semiconductor|wafer|fpga|pcb|firmware|embedded|matlab|"
    r"simulink|doors|sysml|mbse|v-model|requirements (?:engineering|management|specification)|verification and validation|v&v|"
    r"do-178\w?|arp4754\w?|iso 26262|en ?5012\d|rf|antenna|thermal|cad|solidworks|catia|robot\w*|plc|scada|hvac|"
    r"medical device|clinical)\b", re.I)


#: "Advanced System Technician" at a cable operator: ladders, pole gaffs and 90
#: pounds, applied to on its title (2026-12-26). The only hit in 5,200 adverts.
_FIELD_TERMS = re.compile(
    r"\b(?:outside plant|bucket trucks?|pole gaffs?|ladders?|energized (?:equipment|lines?)|power lines|customer premises|"
    r"coaxial|inclement weather|underground cable|aerial (?:lift|cable)|scissor lifts?|climbing|lift,? (?:push|carry)\w*|"
    r"conduit|cable pulling|hand tools|power tools)\b", re.I)


_NATION = (r"(?P<n{0}>u\.?s\.?|united states|american|canadian|australian|british|uk|new zealand)")
#: A citizenship the advert DEMANDS. Measured on 5231 saved adverts: 61 hits, all
#: outright demands, 20 of them applied to for nothing (2026-12-26).
_CITIZENS_ONLY = re.compile(
    r"\b(?:must|required to|needs? to|have to) (?:be|hold|possess|have)\b[^.;\n]{0,40}?\b" + _NATION.format(1) + r" (?:national )?citizen(?:s|ship)?\b"
    r"|\b" + _NATION.format(2) + r" citizenship\b[^.;\n]{0,140}?\b(?:is|are) (?:absolutely |strictly )?(?:required|necessary|mandatory|essential|a must|a (?:strict )?requirement)\b"
    r"|\b" + _NATION.format(3) + r" citizen(?:s|ship)? (?:only|required)\b"
    r"|\brequires? " + _NATION.format(4) + r" citizenship\b"
    # "Only U.S. citizens are eligible for this role" (CAE, 2026-12-26).
    r"|\bonly " + _NATION.format(5) + r" (?:national )?citizens\b[^.;\n]{0,30}?\b(?:are|is|may|can|will|eligible|considered)\b"
    r"|\b(?:open|limited|restricted|available)(?: only)? to " + _NATION.format(6) + r" (?:national )?citizens\b"
    r"(?![^.;\n]{0,70}\b(?:visa|permits?|authori[sz]ed|right to work)\b)",
    re.I,
)


#: Work INSIDE classified systems needs a clearance, and a clearance needs the
#: citizenship, even where the advert never says "citizen" (2026-12-26).
_CLASSIFIED_WORK = re.compile(
    r"(?<!un)(?<!un-)\bclassified(?: (?:\(siprnet\)|local area))?(?:(?:,? and/or|,? and|,| &)? ?(?:unclassified|cloud|voice[\w ]{0,20}|on[- ]prem\w*|\(niprnet\))){0,3},?(?: and)?"
    r" (?:area|environments?|spaces?|systems?|computing|lab(?:oratory)?|networks?|modes|high[- ]performance computing)\b"
    r"(?![^.;\n]{0,60}\b(?:a plus|preferred|desired|an asset|nice to have|beneficial)\b)", re.I)


#: "Active Secret clearance", "Final DoD Secret security clearance": granted to
#: citizens only. 47 of 5,240 adverts, 15 applied to for nothing (2026-12-26).
_CLEARANCE = re.compile(
    r"\b(?:active|current|final|existing|in-scope|must (?:currently |be able to )?(?:have|hold|possess|maintain|obtain)|requires?|required:?)\b"
    r"[^.;\n]{0,45}\b(?:top[- ]secret|ts/sci|secret|dod)\b[^.;\n]{0,30}\bclearance\b"
    r"|\b(?:top[- ]secret|ts/sci|secret|dod)\b[^.;\n]{0,30}\bclearance\b[^.;\n]{0,40}\b(?:required|mandatory|necessary)\b"
    # SAIC's own header line and a requirement that is nothing but its name.
    r"|\b(?:eligible|able|ability) to (?:obtain|get|receive|hold|maintain)\b[^.;\n]{0,40}\b(?:u\.?s\.?|united states|dod|secret)\b[^.;\n]{0,20}\bclearance\b"
    r"|\bclearance required:?\s+(?:top[- ]secret|ts/sci|secret)\b"
    # "... clearance as required for this role? Note: US Security Clearances are only granted
    # to US citizens" (Ultra Maritime's form, 2026-12-28).
    r"|\bclearance\b[^.;\n]{0,20}\brequired for this (?:role|position|job)\b[^.;\n]{0,70}\bonly granted to\b[^.;\n]{0,20}\bcitizens\b"
    # "Active TS clearance with SCI eligibility", "Active TS/SCI required" (2026-12-27).
    r"|\b(?:active|current|existing)\b[^.;\n]{0,25}(?-i:\b(?:TS/SCI\b|TS\b(?=[^.;\n]{0,30}\b(?:[Cc]learance|SCI|[Pp]oly\w*)\b)))"
    r"|(?<![^\n])[^\w\n]*(?:dod |u\.?s\.? )?(?:top[- ]secret|ts/sci|secret) (?:security )?clearance[^\w\n]*(?![^\n])", re.I)
#: The advert's own header, "CLEARANCE: Top Secret/SCI". Only the FIRST one
#: speaks for this job: the "similar roles" below carry their own.
_CLEARANCE_HEADER = re.compile(r"(?i)\bclearance\b[^:.;\n]{0,40}:\s*([^\n]{0,40})")
_OPTIONAL_LINE = re.compile(
    r"\b(?:a plus|preferred|desired|desirable|an asset|nice to have|beneficial|advantage\w*|not (?:required|necessary|mandatory)|"
    r"no\b[^.;\n]{0,30}\bclearance|ideally|bonus)\b", re.I)


#: "Positions on military installations require US citizenship": some jobs of
#: the employer, not this one (a credit union's disclosures page, 2026-12-27).
_SOME_JOBS_RX = re.compile(
    r"(?i)(?<!all )(?<!these )(?<!our )\b(?:positions|roles|jobs|assignments|branches|locations|installations)\b(?:(?!\b(?:this|the) (?:role|position|job)\b|\b(?:you|applicants|candidates)\b)[^.;\n]){0,110}$")


def citizens_only(advert: str) -> str:
    """The advert's own words when it hires only citizens of a country the applicant is not one of."""
    from app import applicant

    text = str(advert or "")
    own = {c.key for c in applicant.citizenships()}
    for found in _CITIZENS_ONLY.finditer(text):
        nation = next(v for v in found.groupdict().values() if v).lower().replace(".", "")
        nation = {"american": "united states", "us": "united states", "canadian": "canada", "australian": "australia",
                  "british": "united kingdom", "uk": "united kingdom"}.get(nation, nation)
        named = applicant.country(nation)
        if not own or not named or named.key in own:
            continue
        # "For US candidates: must be a US citizen", "required for all positions with a clearance".
        if re.search(r"(?i)\bfor (?:u\.?s\.?|canadian|uk) (?:based )?(?:candidates|applicants|residents)\W+(?:\w+\W+){0,3}$", text[:found.start()]) \
                or re.match(r"(?i)\W+(?:for|in|at) (?:all|some|certain|many) ", text[found.end():]) \
                or re.search(r"(?i)\b(?:not|never|n't)\s+$", text[:found.start()]) \
                or _SOME_JOBS_RX.search(text[max(0, found.start() - 160):found.start()]) \
                or re.match(r"(?i)[^.;\n]{0,70}\bor\b[^.;\n]{0,50}\b(?:visa|work permit|(?:authori[sz]ed|eligible|able|right) to work)\b",
                            text[found.end():]):
            continue
        return " ".join(text[found.start():found.end() + 40].split())[:140]
    # "Secret U.S. Security Clearance": the dots of U.S. end no sentence.
    text = re.sub(r"\bU\.\s?S\.(?=\s+\w)", "US", text)
    inside = _CLASSIFIED_WORK.search(text) or next(
        (m for m in _CLEARANCE.finditer(text) if not _OPTIONAL_LINE.search(
            text[text.rfind("\n", 0, m.start()) + 1:(text.find("\n", m.end()) + 1 or len(text))])), None)
    if inside is None:
        header = _CLEARANCE_HEADER.search(text)
        if header and re.match(r"(?i)(?:active |dod )?(?:top[- ]secret|ts/sci|ts\b|secret)", header.group(1)):
            inside = header
    if inside and own and not any(re.search(rf"(?i)\b{re.escape(key)}\b", text) for key in own):
        return " ".join(text[max(0, inside.start() - 40):inside.end() + 40].split())[:140]
    return ""


#: "We are unable to sponsor employment visas", "sponsorship is not available",
#: "without the need for employer sponsorship". Every form then asks for the
#: visa and the honest answer ends the application: 44 were sent (2026-12-26).
_NO_SPONSOR = re.compile(
    r"(?i)\b(?:(?:will|do|does|can|is|are) ?(?:not|n[o'\u2019]t)|cannot|can['\u2019]t|won['\u2019]t|unable to|not able to|"
    r"not eligible for|no|without)\b[^.\n]{0,60}\b(?:sponsor(?:ship|ed)?|visa support)\b"
    r"|\bsponsorship\b[^.\n]{0,130}\bnot (?:be )?(?:available|provided|offered|possible)")
_OTHER_SPONSOR = re.compile(
    # "work remotely from your country of residence (we do not provide visa sponsorship)" suits the applicant.
    r"(?i)from your (?:own |home )?country|country of residence|from anywhere|export|clearance|\b(?:executive|project|programme?|event|clinical|study|security|agency|government) sponsor|"
    r"regardless|\bmay not (?:be|always)\b|\bnot (?:only|just)\b|sponsorship (?:is )?(?:not )?(?:required|needed|necessary)")


def refuses_sponsorship(advert: str) -> str:
    """The advert's own words when it will not sponsor a visa and the applicant would need one."""
    from app import applicant

    text = str(advert or "")
    own = {c.key for c in applicant.citizenships()}
    if not own or any(re.search(rf"(?i)\b{re.escape(key)}\b", text) for key in own):
        return ""
    # Anthropic: "We do sponsor visas! However, we aren't able to successfully sponsor every role" (2026-12-28).
    if re.search(r"(?i)\bwe (?:do|can|will|are able to|are happy to) (?:offer |provide )?(?:visa )?sponsor(?:ship)?\b", text):
        return ""
    for found in _NO_SPONSOR.finditer(text):
        around = text[max(0, found.start() - 40):found.end() + 60]
        if not _OTHER_SPONSOR.search(around):
            return " ".join(around.split())[:140]
    return ""


def off_field_advert(title: str, advert: str) -> str:
    """Why this advert is not for the applicant (citizens only, another field), or "" (also when unsure)."""
    closed = citizens_only(advert)
    if closed:
        return "citizens only: " + closed
    refused = refuses_sponsorship(advert)
    if refused:
        return "no visa sponsorship: " + refused
    if len(str(advert or "")) < 400 or _IT_TITLE.search(str(title or "")):
        return ""
    ours = {m.lower() for m in _IT_TERMS.findall(advert)}
    other = {m.lower() for m in _ENGINEERING_TERMS.findall(advert)}
    outdoor = {m.lower() for m in _FIELD_TERMS.findall(advert)}
    if len(outdoor) >= 4 and len(ours) <= 3:
        return "outdoor field work: " + ", ".join(sorted(outdoor)[:5])
    if len(other) - len(ours) < 2:
        return ""
    return "off-field advert: " + ", ".join(sorted(other)[:5])


#: US federal job sites, and the identity services they hand over to.
_FEDERAL_HOST_RX = re.compile(r"(?i)^(?:https?://)?(?:[\w-]+\.)*(?:(?:usajobs|usastaffing|login)\.gov|id\.me)(?:[:/?#]|$)")


def federal_site(url: str) -> bool:
    """A US federal job (citizens only) or a government identity service.

    The Apply link of an Army advert jumped to login.gov before the host was
    judged, and an identity account was opened there (2026-12-27)."""
    return bool(_FEDERAL_HOST_RX.match(str(url or "").strip()))


_REMOTE_RX = re.compile(
    r"(?i)\b(?:remote|remoto|remota|anywhere|work from home|home ?based|telework|worldwide|wfh|uzaktan)\b"
    r"(?!\s+(?:hands|sites?|locations?|access|support|sensing|monitoring|field))")


def remote_only() -> bool:
    """A run started with EAA_REMOTE_ONLY=1 takes only remote jobs (user, 2026-12-28)."""
    return os.environ.get("EAA_REMOTE_ONLY") == "1"


def not_remote(title: str, place: str) -> bool:
    """True when this run wants remote jobs and the card does not say it is one.

    LinkedIn's own Remote filter still lets on-site cards through."""
    said = f"{title} | {place}"
    return remote_only() and (not _REMOTE_RX.search(said) or bool(re.search(r"(?i)\b(?:hybrid|on-?site)\b", str(place))))
