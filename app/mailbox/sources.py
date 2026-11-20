from __future__ import annotations

"""Who sent a mail, and what that alone already settles.

Content words are the weak evidence in this mailbox; the sender is the strong
one. 60 days of real mail (4236 messages) split like this: 1800 from LinkedIn,
whose every mail names its own template in its tracking links; ~900 from
application platforms (Workday, Greenhouse, Ashby, Teamtailor ...); a few
hundred job boards and alert services; the rest shops, banks and games.

LinkedIn is decided here, exactly, from the template name -- not from words.
Its 603 rejections ("Your application to X at Y") carry no rejection wording
in the text part at all, only ``email_jobs_application_rejected_01`` in the
links, and every one of them was filed as OTHER by the word-voting engine
this module replaced.
"""

import re
from email.utils import parseaddr

from .models import MailMessage

# --------------------------------------------------------------------------
# LinkedIn
# --------------------------------------------------------------------------

_LINKEDIN_TEMPLATE = re.compile(r"urn%3Ali%3Apage%3Aemail_([a-z0-9_]+?)(?:%3B|&|\b)")

#: Template-name prefix -> category. First match wins, so the specific ones
#: sit above the general ones.
LINKEDIN_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("jobs_application_rejected", "REJECTION"),
    ("application_confirmation", "RECEIVED"),
    ("jobs_job_application_viewed", "STATUS"),
    ("jobs_offsite_application_failure", "INCOMPLETE"),
    ("hire_inmail", "RECRUITER"),
    ("member_message", "RECRUITER"),
    ("job_alert", "JOB_ALERT"),
    ("jobs_facet_suggestions", "JOB_ALERT"),
    ("jobs_saved_job", "JOB_ALERT"),
    ("jobs_weekly_saved_jobs", "JOB_ALERT"),
    ("premium_nba_recommendation", "JOB_ALERT"),
    ("security_", "ACCOUNT"),
)

#: LinkedIn senders whose mail is never about a live application.
_LINKEDIN_SOCIAL_LOCALS = (
    "newsletters-noreply", "invitations", "groups-noreply", "editors-noreply",
    "notifications-noreply", "career-interests-noreply", "linkedin",
    "learning", "events-noreply", "news",
)


def linkedin_template(mail: MailMessage) -> str:
    """The template LinkedIn named in its own tracking links, or ""."""
    if not mail.sender_domain.endswith("linkedin.com"):
        return ""
    for source in (mail.body, " ".join(mail.links)):
        match = _LINKEDIN_TEMPLATE.search(source or "")
        if match:
            return match.group(1)
    return ""


def linkedin_category(mail: MailMessage) -> tuple[str, str]:
    """(category, signal) for a LinkedIn mail; ("", "") when not LinkedIn.

    Unknown templates fall back on the sender: ``security-noreply`` is an
    account mail, ``inmail``/``hit-reply`` is a recruiter, everything else
    LinkedIn sends in bulk is social noise.
    """
    domain = mail.sender_domain
    if not domain.endswith("linkedin.com"):
        return "", ""
    template = linkedin_template(mail)
    for prefix, category in LINKEDIN_TEMPLATES:
        if template.startswith(prefix):
            return category, f"linkedin:{template}"
    local = mail.from_email.partition("@")[0]
    subject = mail.subject.casefold()
    if local.startswith("security"):
        return "ACCOUNT", "linkedin_sender:security"
    if "inmail" in local or "hit-reply" in local:
        return "RECRUITER", "linkedin_sender:inmail"
    if local.startswith("jobs-noreply"):
        # Templates seen without a tracking link still say what they are.
        if "your application was sent" in subject:
            return "RECEIVED", "linkedin_subject:sent"
        if subject.startswith("your application to"):
            return "REJECTION", "linkedin_subject:application_to"
        if "was viewed by" in subject:
            return "STATUS", "linkedin_subject:viewed"
        return "JOB_ALERT", "linkedin_sender:jobs"
    if local.startswith("jobalerts"):
        return "JOB_ALERT", "linkedin_sender:jobalerts"
    return "NEWSLETTER", f"linkedin_sender:{local or domain}"


# --------------------------------------------------------------------------
# Application platforms and job boards
# --------------------------------------------------------------------------

#: Everything these send concerns an application. Matched as a suffix of the
#: sender domain, so ``group.swedbank.ent.teamtailor-mail.com`` is Teamtailor.
ATS_DOMAINS = (
    "greenhouse.io", "greenhouse-mail.io", "myworkday.com", "workday.com",
    "lever.co", "smartrecruiters.com", "successfactors.com", "successfactors.eu",
    "sapsf.com", "sapsf.eu", "icims.com", "ashbyhq.com", "personio.de",
    "personio.com", "join.com", "teamtailor.com", "teamtailor-mail.com",
    "workable.com", "workablemail.com", "recruitee.com", "recruitee-mail.com",
    "recruitee-email.com", "recruitee-mailbox.com", "recruitee-inbox.com",
    "jobvite.com", "bamboohr.com", "taleo.net", "eightfold.ai", "pinpointhq.com",
    "pinpoint.email", "breezy.hr", "applytojob.com", "rippling.com", "softgarden.io",
    "softgarden.de", "oraclecloud.com", "jobylon.com", "jobtoolz.com", "trustcruit.com",
    "talentlyft.com", "homerun.co", "hirehive.io", "haileyhr.com", "onlyfy.jobs",
    "hibob.com", "erecruiter.pl", "hr-manager.net", "paycomonline.com", "saashr.com",
    "csod.com", "jobs2web.com", "catch-talents.de", "varbi.com", "bizneo.com",
    "on-apply.de", "talentics.app", "dvinci.de", "d-vinci.de", "umantis.com",
    "rexx-systems.com", "concludis.de", "talention.de", "workwise.io", "zohorecruit.com",
    "zohorecruit.eu", "freshteam.com", "manatal.com", "recruitcrm.io", "ceipalmail.com",
    "applyresponse.com", "broadbean.net", "avature.net", "phenompeople.com",
    "brassring.com", "kenexa.com", "ultipro.com", "ukg.com", "adp.com",
    "dayforcehcm.com", "paylocity.com", "jazzhr.com", "apploi.com", "comeet.co",
    "comeet.com", "talentsoft.com", "cornerstoneondemand.com", "beetween.com",
    "flatchr.io", "welcomekit.co", "kenjo.io", "ncoreplat.com", "talentstorm.de",
    "mhm.jobs", "prescreenapp.io", "jobbase.io", "candidatemanager.net",
    "emploisti.com", "hrworks.de", "coveto.de", "interamt.de", "stepstone.de",
    "recruitify.ai", "peoplise.com", "key.work", "alvalabs.io", "teamio.com", "factorial.co",
    "talentview.io", "wizehiremail.com", "trakstar.com", "breezy-mail.com", "cvwarehouse.com",
    "firefishsoftware.com", "hr-on.com", "talexio.com", "datacruit.com", "traffit-mail.com",
    "recruitmail.com", "talemetryservice.com", "darwinbox.in", "gethired.com", "hrapply.com",
    "livehire.com", "employmenthero.com", "martianlogic.com", "clearcompany.com", "recruitis.io",
    "teamdash.com", "onboard.org", "peoplehremails.com", "elevato.net", "talendipank.ee",
    "cvreceived.com", "gotoitcareer.com", "ppfgrouprecruitment.com", "applygateway.com",
)

#: Job boards and alert services: they send listings, not decisions.
JOB_BOARD_DOMAINS = (
    "indeed.com", "glassdoor.com", "monster.com", "xing.com", "kariyer.net",
    "secretcv.com", "jobrapido.com", "ziprecruiter.com", "welcometothejungle.com",
    "careerjet.com.cy", "careerjet.com", "haystack.cv", "remotehunter.com",
    "jobright.com", "jobright.ai", "jobninja.com", "debanensite.nl", "wherewework.com",
    "techcareer.net", "coderspace.io", "talentcoders.co", "heyjobs.co",
    "arbeitnow.com", "jooble.org", "adzuna.com", "simplyhired.com", "talent.com",
    "eurojobs.com", "euraxess", "yenibiris.com", "eleman.net",
    "getclera.com", "clera-talents.com", "jobgether.com", "himalayas.app",
    "wellfound.com", "otta.com", "builtin.com", "dice.com", "jobs.ch", "jobup.ch",
    "karriere.at", "stellenanzeigen.de", "meinestadt.de", "kimeta.de",
    "jobware.de", "absolventa.de", "careerbuilder.com", "totaljobs.com",
    "reed.co.uk", "cv-library.co.uk", "pracuj.pl", "jobs.cz", "profesia.sk",
    "profession.hu", "karrierportal.hu", "infojobs.net", "trabajos.com",
    "nationalevacaturebank.nl", "werkzoeken.nl", "jobbird.com", "stepstone.be",
    "michaelpage.de", "hays.de", "hays.com", "mercor.com", "micro1.ai", "micro1.io", "thesmartjobs.com",
    "instaffo.com", "hosco.com", "jobsik.cz", "remotehunter.com", "adzuna.com.au", "refer.io",
)


def _suffix(domain: str, table: tuple[str, ...]) -> str:
    for entry in table:
        if domain == entry or domain.endswith("." + entry) or domain.endswith(entry):
            return entry
    return ""


def ats_platform(mail: MailMessage) -> str:
    return _suffix(mail.sender_domain, ATS_DOMAINS)


def job_board(mail: MailMessage) -> str:
    return _suffix(mail.sender_domain, JOB_BOARD_DOMAINS)


# --------------------------------------------------------------------------
# Who wrote it: a person, a system, or a list
# --------------------------------------------------------------------------

_MACHINE_LOCAL = re.compile(
    r"(?:^|[._+-])(?:no[-_]?reply|do[-_]?not[-_]?reply|donotreply|noreply\d*|mailer|bounces?|"
    r"notifications?|notify|alerts?|jobalerts?|automated|auto|system|postmaster|"
    r"news(?:letter)?|info|hello|hi|welcome|team|support|help|contact|marketing|promo|"
    r"campaigns?|offers?|deals|digest|updates?|billing|store|shop|membership|community|"
    r"events?|webinars?|careers?|jobs?|recruiting|recruitment|talent|hr|ik|"
    r"iletisim|bilgi|duyuru|kampanya|haber|eposta|destek|kariyer|bewerbung|"
    r"candidates?|applications?|applicants?|workflow|sender|messages?|mail|email|"
    r"account|accounts|security|login|otp|verify|verification|admin|enquir(?:y|ies)|"
    r"mailsystem|replyto|messenger|communications?|connect|employment|people|hrm|personal|"
    r"karriere|personalabteilung|solliciteren|sollicitatie|werving|emploi|empleo|lavoro)(?:$|[._+0-9-])|"
    r"humanresources|peopleandculture|talentacquisition|^user-|[0-9a-f]{12,}"
)


def machine_sender(mail: MailMessage) -> bool:
    """True when the local part names a role or a system rather than a person.

    "careers@" and "recruiting@" are on this list on purpose: a recruiter who
    writes to an applicant personally writes from their own address; the
    shared mailbox is where the receipts come from.
    """
    local = mail.from_email.partition("@")[0]
    if not local:
        return True
    return bool(_MACHINE_LOCAL.search(local))


def _display_tokens(name: str) -> list[str]:
    return [token for token in _ascii(name).split() if len(token) >= 3]


def personal_address(mail: MailMessage) -> bool:
    """The address belongs to the human named in the From line.

    A name is what separates ``msample`` (Mike Sample) and ``vikki`` (Vikki ...)
    from ``sprinklr@myworkday.com``, ``myesi@`` or ``tripod@``, which no list
    of role words can ever finish naming. Without a display name only the
    first.last shape counts.
    """
    local = mail.from_email.partition("@")[0].casefold()
    if not local or machine_sender(mail):
        return False
    squeezed = re.sub(r"[^a-z0-9]", "", _ascii(local))
    tokens = _display_tokens(mail.from_name or "")
    if tokens:
        return any(token in squeezed or squeezed in token for token in tokens)
    return bool(re.fullmatch(r"[a-z]{2,}[._-][a-z]{2,}(?:[._-][a-z]{2,})?(?:\+.*)?", local))


def written_by_person(mail: MailMessage) -> bool:
    """A human address, not on a list, not an application platform's relay."""
    if mail.list_unsubscribe or mail.auto_submitted:
        return False
    if not personal_address(mail):
        return False
    domain = mail.sender_domain
    if _suffix(domain, JOB_BOARD_DOMAINS):
        return False
    if domain.endswith("linkedin.com"):
        return False
    return True


# --------------------------------------------------------------------------
# Company and role
# --------------------------------------------------------------------------

_SUBJECT_COMPANY = (
    # LinkedIn and most platforms
    re.compile(r"\bapplication (?:was )?(?:sent|submitted) to (?P<c>.+)$", re.I),
    re.compile(r"\bapplication was viewed by (?P<c>.+)$", re.I),
    re.compile(r"\byour application to (?P<r>.+?) at (?P<c>.+)$", re.I),
    re.compile(r"\byour application (?:for|as) (?P<r>.+?) at (?P<c>.+)$", re.I),
    re.compile(r"\b(?:thanks|thank you) for (?:applying|your application|your interest) (?:to|at|in|with) (?P<c>.+?)[!.]?$", re.I),
    re.compile(r"\b(?:application|applying) (?:to|at|with) (?P<c>.+?)[!.]?$", re.I),
    re.compile(r"\bupdate on your application (?:to|at|with) (?P<c>.+?)[!.]?$", re.I),
    re.compile(r"\binterest in (?:joining )?(?P<c>.+?)[!.,]?$", re.I),
    re.compile(r"\b(?:bewerbung|kandidatur|position|stelle)\b.{0,60}?\bbei (?:der |die |das |uns, )?(?P<c>.+?)(?:\s+(?:für|fur|als|erhalten|eingegangen)\b.*)?[!.]?$", re.I),
    re.compile(r"\b(?:bewerbung|kandidatur) an (?:der |die |das )?(?P<c>.+?)[!.]?$", re.I),
    re.compile(r"\bcandidatura (?:presso|a|per) (?P<c>.+?)[!.]?$", re.I),
    re.compile(r"\bsollicitatie bij (?P<c>.+?)[!.]?$", re.I),
    re.compile(r"^(?P<c>[^-–|:]{2,40}?)\s*[-–|:]\s*(?:thanks|thank you|your application|application|update|deine bewerbung|ihre bewerbung)", re.I),
)

_SUBJECT_ROLE = (
    re.compile(r"\b(?:application|applying|applied) (?:for|as) (?:the )?(?:position (?:of )?|role (?:of )?)?(?P<r>.+?)(?: at | bei | with | - |$)", re.I),
    re.compile(r"\bbewerbung (?:als|auf|fur|für) (?:die stelle )?(?P<r>.+?)(?: bei | - |$)", re.I),
    re.compile(r"^(?P<r>[^-–|]{4,80}?)\s+[-–|]\s+(?:your application|application received|bewerbung)", re.I),
)

_DISPLAY_NOISE = re.compile(
    r"\s*(?:\bvia\b.*|\bthrough\b.*|\s[-|–/]\s.*$|/.*$|\b(?:recruiting|recruitment|talent acquisition|"
    r"talent team|hiring team|careers?|jobs|hr|human resources|people team|people|"
    r"karriere|personal|recruiting team|team|ik|insan kaynaklari|bewerbermanagement|"
    r"(?:do-?not-?|no-?)reply|notifications?)\b.*)$",
    re.I,
)

_GENERIC_NAMES = {
    "", "workday", "greenhouse", "lever", "smartrecruiters", "ashby", "workable",
    "teamtailor", "personio", "join", "recruitee", "jobvite", "bamboohr", "softgarden",
    "oracle", "successfactors", "noreply", "no reply", "notifications", "careers",
    "recruiting", "linkedin", "jobs", "hr", "info", "team", "talent", "candidate",
    "candidates", "applytojob", "jazzhr", "rippling", "paycom", "adp", "jobylon", "login",
}

_SUBJECT_TAIL = re.compile(r"\s*[!.,;:]+\s*$|\s*[\U0001F300-\U0001FAFF☀-➿]+\s*$")


def _ascii(text: str) -> str:
    import unicodedata
    text = (text or "").replace("ı", "i").replace("İ", "i").casefold()
    return "".join(c for c in unicodedata.normalize("NFKD", text) if c.isalnum() or c == " ")


def _addressee(company: str, mail: MailMessage) -> bool:
    """The applicant's own name opens many subjects ("Yigit - Application
    Next Steps"); it is never the employer."""
    name, address = parseaddr(mail.to or "")
    tokens = _ascii(name).split() + [_ascii(address.partition("@")[0])]
    folded = _ascii(company).strip()
    return bool(folded) and any(
        folded == token or (len(folded) > 3 and token.startswith(folded)) for token in tokens if token
    )


def _clean_name(text: str) -> str:
    text = " ".join((text or "").split())
    # "Relatech Spa [via ALLIBO]": the relay is not part of the name.
    text = re.sub(r"\s*\[[^\]]*\]?\s*$", "", text)
    # "Protex AI: We've Got It!", "SENSORY-MINDS – IT System Administrator"
    text = re.split(r":\s|\s[–|]\s|\s-\s", text, maxsplit=1)[0]
    text = _SUBJECT_TAIL.sub("", text)
    text = re.sub(r"^(?:the|der|die|das)\s+", "", text, flags=re.I)
    return text.strip(" -|–:\"'")[:70]


def company_and_role(mail: MailMessage) -> tuple[str, str]:
    """Best guess at the employer and the job title, from the subject first.

    The subject is where every receipt and rejection names both; the display
    name is the fallback ("Acme Recruiting via Greenhouse"), and the domain is
    the last resort, never for a platform (my.greenhouse.io names the ATS).
    """
    subject = " ".join((mail.subject or "").split())
    subject = re.sub(r"^(?:re|fwd?|aw|wg)\s*:\s*", "", subject, flags=re.I)
    company = role = ""
    for pattern in _SUBJECT_COMPANY:
        match = pattern.search(subject)
        if match:
            company = _clean_name(match.group("c"))
            if "r" in match.groupdict() and match.group("r"):
                role = _clean_name(match.group("r"))
            if company.casefold() not in _GENERIC_NAMES and not _addressee(company, mail):
                break
            company = ""
    if not role:
        for pattern in _SUBJECT_ROLE:
            match = pattern.search(subject)
            if match:
                role = _clean_name(match.group("r"))
                break
    if not company:
        display = mail.from_name or ""
        # "Alexander from Clera", "Paula Sample-Test - greehill": a person
        # writing for a company names it after the separator.
        parts = re.split(r"\s+(?:from|@|at|bei)\s+|\s+[-|–]\s+", display, maxsplit=1)
        if len(parts) == 2 and (ats_platform(mail) or job_board(mail)) and len(parts[0].split()) in (1, 2, 3):
            display = parts[1]
        name = _DISPLAY_NOISE.sub("", display).strip()
        if name.casefold() not in _GENERIC_NAMES and not re.search(r"@|\d{3,}", name):
            # A person's own name is not a company: "Mila Sample", or
            # "Mona Sample" writing from mona.sample@ through an ATS.
            words = name.split()
            local = mail.from_email.partition("@")[0].casefold()
            personal = len(words) in (2, 3) and (
                written_by_person(mail)
                or any(len(w) > 2 and _ascii(w) in local for w in words)
            )
            if not personal:
                company = _clean_name(name)
    if not company:
        domain = mail.sender_domain
        if domain.endswith("teamtailor-mail.com"):
            # group.swedbank.ent.teamtailor-mail.com -> swedbank
            parts = domain.split(".")
            company = parts[-3] if len(parts) >= 3 else ""
            if parts[0] == "group" and len(parts) >= 4:
                company = parts[1]
            company = company.title()
        elif not (ats_platform(mail) or job_board(mail) or domain.endswith(("gmail.com", "outlook.com", "hotmail.com", "yahoo.com"))):
            parts = [p for p in domain.split(".") if p not in (
                "com", "co", "www", "mail", "email", "e", "m", "msg", "jobs", "careers",
                "career", "de", "uk", "net", "org", "io", "eu", "tr", "nl", "fr", "it",
                "es", "pl", "pt", "at", "ch", "be", "lu", "cz", "hu", "ro", "se", "dk",
                "fi", "no", "gr", "ie", "talent", "recruitment", "workflow", "send",
            )]
            company = (parts[-1] if parts else "").replace("-", " ").title()
    if not company:
        # Workday names the tenant in every link: siemens.wd3.myworkdayjobs.com.
        for link in mail.links:
            match = re.search(r"//([a-z0-9-]+)\.wd\d+\.myworkday(?:jobs)?\.com", link, re.I)
            if match and match.group(1).casefold() not in ("www", "wd3", "impl"):
                company = match.group(1).replace("-", " ").title()
                break
    # "Thank you for your interest in Long View, Yigit!" -- the greeting is
    # not part of the name.
    company = re.sub(r",\s*\w{2,14}$", "", company)
    if role.casefold() in ("a position", "the position", "position", "a role", "the role"):
        role = ""
    if company.casefold() in _GENERIC_NAMES:
        company = ""
    if len(role) > 80 or role.casefold() in ("your application", "application"):
        role = ""
    return company, role
