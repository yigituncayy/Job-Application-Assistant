from __future__ import annotations

"""Deterministic triage: what a mail is, and how badly it needs attention.

This runs before -- and independently of -- the model.  Three reasons it is
not simply "ask the AI about every mail":

* an invite that has an actual ``text/calendar`` part is a fact, not a
  judgement, and a fact must not depend on a provider being reachable;
* the mailbox contains hundreds of job alerts, and paying a model to read
  each one is both slow and pointless when ``List-Unsubscribe`` plus a
  no-reply sender already settles it;
* when the model is unavailable, rate limited, or wrong, the report still has
  to be correct about the one thing the user cannot afford to miss.

The model's job is the residue: the mails whose *meaning* is unclear from
their surface, and the one-line Turkish summary of what is being asked.

A note on folding.  CLAUDE.md records three ``normalize_text``
implementations that disagree on Turkish characters.  This is not a fourth of
those: ``fold`` here never has to round-trip a form value or match a select
option, it only lowercases for substring search, so it folds the dotted/undotted
i pair in both directions and leaves everything else alone.  It is deliberately
not imported from either engine, because a change made for a form control must
not silently re-rank somebody's mailbox.
"""

import re
import unicodedata
from datetime import datetime, timedelta

from .models import (
    CATEGORY_ORDER,
    OUTCOME_BY_CATEGORY,
    CalendarEvent,
    MailMessage,
    Triage,
)
from .timezones import local_now, to_local
from .evidence import evidence, normalized

# --------------------------------------------------------------------------
# Text folding
# --------------------------------------------------------------------------

_APOSTROPHE = re.compile(r"['‘’ʼ`]")

_I_MAP = str.maketrans({"ı": "i", "İ": "i", "I": "i", "i": "i"})


def fold(text: str) -> str:
    """Casefold for substring matching, with Turkish i handled both ways."""
    if not text:
        return ""
    lowered = str(text).translate(_I_MAP).casefold()
    decomposed = unicodedata.normalize("NFKD", lowered)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # Contractions are written four ways -- don't, don’t, don`t, dont -- and a
    # vocabulary can only spell one of them. A rejection reading "we don't see
    # a strong match" went uncaught against the needle "dont see a strong
    # match", so the apostrophe is removed on both sides instead of being
    # guessed. Every needle in this module is therefore written without one.
    stripped = _APOSTROPHE.sub("", stripped)
    return re.sub(r"\s+", " ", stripped)


#: One compiled alternation per vocabulary table, built on first use.
_PATTERN_CACHE: dict[int, "re.Pattern[str]"] = {}


def _compile(needles: tuple[str, ...]) -> "re.Pattern[str]":
    parts = []
    for needle in needles:
        escaped = re.escape(needle)
        # Anchor only against word characters, so "take-home" and "e-sign"
        # still match at their real edges.
        if needle[:1].isalnum():
            escaped = r"\b" + escaped
        if needle[-1:].isalnum():
            escaped = escaped + r"\b"
        parts.append(escaped)
    return re.compile("|".join(parts))


def _hit(haystack: str, needles: tuple[str, ...]) -> str:
    """First vocabulary entry present in the text, as a whole word.

    Plain ``in`` was the first implementation and it was wrong in a way only a
    real mailbox shows: the German "termin" is inside the English "determine",
    so an OpenRouter welcome mail was filed as an interview request. "visa"
    inside a Swedish sentence and "eksik" inside longer Turkish words did the
    same. Every needle here is a word or a phrase, never a fragment.
    """
    pattern = _PATTERN_CACHE.get(id(needles))
    if pattern is None:
        pattern = _compile(needles)
        _PATTERN_CACHE[id(needles)] = pattern
    match = pattern.search(haystack)
    return match.group(0) if match else ""


# --------------------------------------------------------------------------
# Vocabulary.  Turkish / English / German / Dutch, because that is where this
# applicant applies (config.json international_countries plus DE).
# --------------------------------------------------------------------------

MEETING_WORDS = (
    "interview", "meeting", "call with", "video call", "phone call",
    "screening call", "intro call", "introductory call", "conversation with",
    "gesprach", "vorstellungsgesprach", "telefoninterview", "termin",
    "kennenlernen", "kennenlerngesprach", "telefonat", "sollicitatiegesprek", "afspraak", "gesprek",
    "gorusme", "mulakat", "toplanti", "roportaj",
)

INVITE_WORDS = (
    "invitation", "invite you", "we would like to invite", "invited to",
    "would like to meet", "would like to speak", "like to schedule",
    "schedule a", "book a time", "pick a time", "choose a slot",
    "available for a", "availability for", "your availability",
    "einladung", "einladen", "laden dich", "laden sie", "laden wir dich", "laden wir sie", "terminvorschlag", "gesprachstermin",
    "uitnodiging", "uitnodigen", "inplannen",
    "davet", "davetiye", "gorusmeye davet", "musaitlik", "uygun oldugunuz",
    "takvim", "randevu",
)

SCHEDULING_HOSTS = (
    "calendly.com", "meetings.hubspot.com", "cal.com", "savvycal.com",
    "youcanbook.me", "doodle.com", "calendar.google.com", "outlook.office.com/book",
    "hire.withgoogle.com/interview", "goodtime.io", "modernloop.io",
    "scheduling.", "book.me", "timetree", "chilipiper.com",
)

MEETING_HOSTS = (
    "meet.google.com", "zoom.us", "teams.microsoft.com", "teams.live.com",
    "webex.com", "whereby.com", "gotomeeting.com", "bluejeans.com",
    "jit.si", "meet.jit.si", "around.co", "hopin.", "riverside.fm",
)

#: Job offers only. The first version carried the bare words for "contract"
#: and "offer" in four languages, and every one of them is ordinary commerce:
#: Microsoft's Turkish terms-of-service update says "Hizmet Sozlesmeniz" and
#: scored 100 as TEKLIF. German "Angebot" and Dutch "aanbod" head every
#: marketing mail ever sent. An offer of employment names the employment.
OFFER_WORDS = (
    "offer letter",
    "employment contract", "offer of employment", "your job offer",
    "letter of employment", "we would like to offer you the position",
    "vertragsangebot", "arbeitsvertrag", "zusage fur die stelle",
    "arbeidsovereenkomst", "arbeidscontract", "aanbieding voor de functie",
    "is teklifi", "teklif mektubu", "is sozlesmesi", "istihdam teklifi",
)

#: Decisive: these phrases only appear when the answer is no. They outrank an
#: ACTION word, because a rejection that also says "please confirm your data"
#: is still a rejection -- atg-europe's scored 86 as ISLEM GEREKIYOR.
REJECTION_WORDS = (
    "not be moving forward", "not moving forward", "will not be proceeding",
    "decided not to proceed", "not to proceed with your", "unable to proceed",
    "was not successful", "were not successful", "not selected",
    "cannot offer you", "regret to inform", "no longer under consideration",
    "we have decided to move forward with", "we have decided not to",
    "position has been filled", "more closely match", "closer match",
    "leider nicht berucksichtigen", "absage", "abgelehnt", "nicht weiter berucksichtigen",
    "eine andere bewerberin", "einen anderen bewerber", "andere kandidaten",
    "helaas niet", "afwijzing", "andere kandidaat", "niet verder",
    "olumsuz", "uygun bulunmadi", "degerlendirmeye alinamadi",
    "basvurunuz olumsuz", "devam etmeme karari",
)

#: Suggestive only. "other candidates" appears in "we are also speaking with
#: other candidates this week", and "maalesef" starts as many apologies as
#: refusals, so these lose to a concrete ACTION rather than outranking it.
REJECTION_HINTS = (
    "other candidates", "another candidate",
    "keep your cv on file", "keep your details on file",
    "maalesef", "leider", "helaas",
)

#: Regret, in the languages this mailbox receives. On its own each of these
#: is only a tone; paired with "nothing is asked of you" it is the whole of a
#: polite rejection, which is how nearly every firm writes one.
REGRET_WORDS = (
    "unfortunately", "we regret", "regretfully", "sorry to inform",
    "sorry to tell you", "do not have good news", "no good news",
    "not able to offer", "unable to offer", "unable to move forward",
    "unable to proceed", "will not be progressing", "not progressing",
    "not a strong match", "not a match", "no strong match", "not the right fit",
    # Negated forms, spelled out: "strong match" alone is also how a firm
    # says yes, so only the explicit negative belongs in a regret list.
    "dont see a strong match", "do not see a strong match",
    "dont see a match", "do not see a match", "not seeing a match",
    "dont have a match", "do not have a suitable",
    "not a fit for", "other applicants", "more suitable candidates",
    "selection process has revealed", "decided to move forward with",
    "leider", "bedauern", "bedauerlicherweise", "keine guten nachrichten",
    "nicht beruck", "muessen wir ihnen", "mussen wir ihnen",
    "helaas", "spijt", "geen goed nieuws",
    "maalesef", "ne yazik ki", "uzgunuz", "teessufle",
)

REJECTION_SUBJECT_WORDS = (
    "application update", "update on your application", "regarding your application",
    "thank you for your interest",
)

ACKNOWLEDGE_WORDS = (
    "we have received your application", "received your application",
    "thank you for applying", "thanks for applying", "application received",
    "thank you for expressing an interest", "thank you for your interest in the position",
    "that you have applied", "thank you for submitting your application",
    "successfully submitted", "we have your application",
    "your application has been received", "we got your application",
    "currently reviewing", "under review", "being reviewed", "in review",
    "eingang ihrer bewerbung", "eingangsbestatigung", "eingang deiner bewerbung",
    "zusendung deiner bewerbungsunterlagen", "zusendung ihrer bewerbungsunterlagen",
    "ihre bewerbung ist eingegangen", "deine bewerbung ist eingegangen", "bewerbung erhalten", "vielen dank fur ihre bewerbung",
    "we hebben je sollicitatie ontvangen", "bedankt voor je sollicitatie",
    "basvurunuz alinmistir", "basvurunuz alindi", "basvurunuz icin tesekkur",
    "acknowledge receipt of your application", "eingangsbestatigung ihrer bewerbung",
    "degerlendirme asamasinda", "we received your application", "weve received your application",
    "deine bewerbung ist bei uns eingegangen", "dank fur deine bewerbung",
    "submit your application", "wir melden uns", "we will be in touch",
    "basvurunuz kabul edildi", "we will contact you",
)

ACTION_WORDS = (
    "assessment", "online test", "coding challenge", "take-home",
    "start screening", "start assessment", "please click", "please consider completing",
    "self-identification form", "technical test", "hackerrank", "codility", "testgorilla", "codesignal",
    "please complete", "please fill", "please provide", "please confirm",
    "please upload", "action required", "we need", "required document",
    "missing document", "complete your profile", "finish your application",
    "sign the", "e-sign", "docusign", "verify your", "reference check",
    "background check", "work permit", "questionnaire",
    # Bare "visa" matched a LinkedIn newsletter sponsored by the card
    # company and scored it 80. The word only means an action when it
    # names the thing being asked for.
    "visa sponsorship", "work visa", "visa requirement", "visa status",
    "vize sponsorlugu", "calisma vizesi",
    "bitte bestatigen", "bitte ausfullen", "unterlagen", "erforderlich",
    "graag bevestigen", "gelieve", "invullen",
    "tamamlayin", "doldurun", "onaylayin", "belge", "evrak", "eksik",
    "islem gerekli", "yuklemeniz",
)

DEADLINE_WORDS = (
    "deadline", "by the end of", "no later than", "expires", "expiring",
    "within 24 hours", "within 48 hours", "before friday", "asap",
    "as soon as possible", "last day", "closing date", "time sensitive",
    "frist", "bis spatestens", "ablauf",
    "uiterlijk", "deadline is",
    "son tarih", "en gec", "sona eriyor", "acil", "ivedi",
)

QUESTION_WORDS = (
    "could you", "can you", "would you", "are you available",
    "let me know", "let us know", "please reply", "looking forward to your reply",
    "what is your", "when are you", "do you have",
    "konnten sie", "konnen sie", "sind sie", "geben sie uns bescheid",
    "laat me weten", "kun je",
    "musait misiniz", "bize bildirin", "geri donus", "cevap bekliyoruz",
    "iletebilir misiniz", "paylasabilir misiniz",
)

ALERT_WORDS = (
    "job alert", "jobs for you", "new jobs", "recommended for you",
    "jobs matching", "your job alert", "top job picks", "hiring now",
    "newsletter", "webinar", "unsubscribe to stop", "career tips",
    "premium", "upgrade", "you appeared in", "who viewed your profile",
    "people you may know", "trending", "digest",
    "jobbenachrichtigung", "stellenangebote fur sie", "neue jobs",
    "vacatures voor jou", "nieuwe vacatures",
    "is ilanlari", "sana ozel ilanlar", "yeni ilanlar", "is uyarisi",
)

NOREPLY_LOCALS = (
    "noreply", "no-reply", "no_reply", "donotreply", "do-not-reply",
    "notification", "notifications", "notify", "mailer", "bounce",
    "automated", "auto", "alerts", "alert", "news", "newsletter",
    "info", "system", "postmaster",
    # Turkish bulk senders. A bootcamp advertisement from iletisim@ that
    # promised "Mulakat Garantisi" scored 82 as an interview request.
    "iletisim", "bilgi", "duyuru", "kampanya", "haber", "eposta", "destek",
    # Marketing's preferred sender names. A recruiter writing about a live
    # application signs with a name; these send to a list.
    "welcome", "hello", "marketing", "promo", "promotions", "campaign",
    "offers", "deals", "digest", "updates", "billing", "store", "shop",
    "membership", "community", "events", "webinar",
)

#: Sender domains whose mail is almost never a personal message.
#: Does this mail concern a job application at all?
#:
#: The mailbox is a personal one: bank campaigns, shopping receipts, Microsoft
#: service notices and newsletters outnumber the job mail several times over,
#: and every one of them used to be scored, ranked and counted. The user's
#: instruction is to not even consider them.
#:
#: One of these, anywhere in subject or body, is enough. The test is
#: deliberately generous -- a false negative hides a real recruiter, a false
#: positive only costs a row that the score then sends to the bottom.
JOB_WORDS = (
    "application", "applied", "apply", "applicant", "candidate", "candidacy",
    "position", "vacancy", "vacancies", "job", "role", "hiring", "recruit",
    "recruiter", "recruitment", "resume", "cv", "curriculum vitae",
    "interview", "career", "employment", "hiring manager", "talent",
    "shortlist", "onboarding", "offer of employment", "job description",
    # Later stages of a hiring process name the stage, not the application:
    # a background-check request never says "application".
    "background check", "reference check", "work history", "references",
    "assessment", "screening", "probation", "start date", "notice period",
    "bewerbung", "bewerber", "stelle", "stellenangebot", "lebenslauf",
    "vorstellungsgesprach", "personalabteilung", "karriere", "einstellung",
    "sollicitatie", "sollicitant", "vacature", "kandidaat", "werving",
    "basvuru", "basvurdu", "ozgecmis", "mulakat", "pozisyon", "kariyer",
    "ise alim", "is ilani", "aday", "istihdam", "insan kaynaklari",
)

BULK_DOMAINS = (
    "linkedin.com", "indeed.com", "glassdoor.com", "monster.com",
    "xing.com", "stepstone.de", "kariyer.net", "secretcv.com",
    "jobrapido.com", "ziprecruiter.com", "welcometothejungle.com",
)

#: The ATS platforms this project already applies through.  Mail from them is
#: transactional but genuinely about a live application, so it is never noise.
ATS_DOMAINS = (
    "greenhouse.io", "myworkday.com", "workday.com", "lever.co", "hire.lever.co",
    "smartrecruiters.com", "successfactors.com", "sapsf.com", "icims.com", "ashbyhq.com",
    "personio.de", "personio.com", "join.com", "teamtailor.com", "workable.com",
    "recruitee.com", "jobvite.com", "bamboohr.com", "taleo.net", "eightfold.ai",
    "pinpointhq.com", "breezy.hr", "applytojob.com", "rippling.com",
)


# --------------------------------------------------------------------------
# Loose date extraction (the ICS path is exact; this is for prose)
# --------------------------------------------------------------------------

_MONTHS = {
    "jan": 1, "january": 1, "januar": 1, "januari": 1, "ocak": 1,
    "feb": 2, "february": 2, "februar": 2, "februari": 2, "subat": 2,
    "mar": 3, "march": 3, "marz": 3, "maart": 3, "mart": 3,
    "apr": 4, "april": 4, "nisan": 4,
    "may": 5, "mai": 5, "mei": 5, "mayis": 5,
    "jun": 6, "june": 6, "juni": 6, "haziran": 6,
    "jul": 7, "july": 7, "juli": 7, "temmuz": 7,
    "aug": 8, "august": 8, "augustus": 8, "agustos": 8,
    "sep": 9, "sept": 9, "september": 9, "eylul": 9,
    "oct": 10, "october": 10, "oktober": 10, "ekim": 10,
    "nov": 11, "november": 11, "kasim": 11,
    "dec": 12, "december": 12, "dezember": 12, "aralik": 12,
}

_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th|\.)?\s+([a-z]{3,9})\b")
_MONTH_DAY = re.compile(r"\b([a-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?\b")
# A colon is unambiguously a clock.  A dot is not: "15.09.2025" contains
# "15.09", and reading that as 15:09 silently rewrote the time of a meeting
# whose date the same pass had just parsed correctly.  So the dotted form is
# only tried when no colon time exists, and only when neither side of it looks
# like the rest of a date.
_TIME_COLON = re.compile(r"\b(\d{1,2}):(\d{2})\s*(am|pm)?\b")
_TIME_DOT = re.compile(r"(?<![\d./-])(\d{1,2})\.(\d{2})(?![\d./-])\s*(am|pm)?")
_TIME_AMPM = re.compile(r"\b(\d{1,2})\s*(am|pm)\b")


def find_datetimes(text: str, *, now: datetime | None = None, limit: int = 6) -> list[datetime]:
    """Best-effort date/time candidates from prose, newest-first bias.

    Intentionally conservative: it returns *dates it is sure it read*, pairs
    them with the first plausible clock time in the same text, and lets the
    model handle anything ambiguous.  A wrong date here would move a mail up
    the report for no reason, so silence beats a guess.
    """
    if not text:
        return []
    folded = fold(text)
    now = now or local_now().replace(tzinfo=None)
    found: list[datetime] = []

    def _add(year: int, month: int, day: int) -> None:
        try:
            candidate = datetime(year, month, day)
        except ValueError:
            return
        if abs((candidate - now).days) <= 400 and candidate not in found:
            found.append(candidate)

    for match in _ISO_DATE.finditer(folded):
        _add(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    for match in _NUMERIC_DATE.finditer(folded):
        first, second, year = (int(part) for part in match.groups())
        if year < 100:
            year += 2000
        # Day-first is the European convention and this mailbox is European;
        # a value above 12 settles it either way.
        day, month = (first, second) if first > 12 or second <= 12 else (second, first)
        _add(year, month, day)
    for match in _DAY_MONTH.finditer(folded):
        month = _MONTHS.get(match.group(2))
        if month:
            _add(now.year if month >= now.month else now.year + 1, month, int(match.group(1)))
    for match in _MONTH_DAY.finditer(folded):
        month = _MONTHS.get(match.group(1))
        if month:
            _add(now.year if month >= now.month else now.year + 1, month, int(match.group(2)))

    clock: tuple[int, int] | None = None
    for pattern in (_TIME_COLON, _TIME_DOT):
        time_match = pattern.search(folded)
        if not time_match:
            continue
        hour, minute = int(time_match.group(1)), int(time_match.group(2))
        meridiem = time_match.group(3)
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            clock = (hour, minute)
            break
    if clock is None:
        ampm = _TIME_AMPM.search(folded)
        if ampm:
            hour = int(ampm.group(1))
            if ampm.group(2) == "pm" and hour < 12:
                hour += 12
            elif ampm.group(2) == "am" and hour == 12:
                hour = 0
            if 0 <= hour <= 23:
                clock = (hour, 0)

    if clock:
        found = [moment.replace(hour=clock[0], minute=clock[1]) for moment in found]
    return found[:limit]


# --------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------

def _sender_is_machine(mail: MailMessage) -> bool:
    local = mail.from_email.partition("@")[0]
    return any(token in local for token in NOREPLY_LOCALS)


def _first_link(mail: MailMessage, hosts: tuple[str, ...]) -> str:
    for link in mail.links:
        folded = link.casefold()
        if any(host in folded for host in hosts):
            return link
    return ""


def _live_event(mail: MailMessage) -> CalendarEvent | None:
    """The event this mail is about: the earliest one that has a start."""
    dated = [event for event in mail.events if event.start is not None]
    if not dated:
        return mail.events[0] if mail.events else None
    dated.sort(key=lambda event: to_local(event.start) or datetime.max)
    return dated[0]


def _company_guess(mail: MailMessage) -> str:
    domain = mail.sender_domain
    if not domain or domain in BULK_DOMAINS:
        return ""
    parts = [part for part in domain.split(".") if part not in ("com", "co", "www", "mail", "email")]
    for host in ATS_DOMAINS:
        if domain.endswith(host):
            # my.greenhouse.io tells us the ATS, not the employer; the display
            # name usually does ("Acme Recruiting via Greenhouse").
            name = re.split(r"\s+(?:via|through|at)\s+", mail.from_name, maxsplit=1)[0]
            return name.strip(" -|")[:60]
    return (parts[0] if parts else "").replace("-", " ").title()[:60]


#: Words that name a credential rather than describe a task. Kept separate
#: from ACTION_WORDS on purpose: "verify" alone also appears in "please verify
#: your work history", which IS a task.
_CREDENTIAL_WORDS = (
    "verification code", "confirmation code", "registration code",
    "security code", "access code", "one-time code", "one time code",
    "one-time password", "one-time pass code", "one time pass code",
    "pass code", "passcode", "otp", "verify your account", "verify your email",
    "verify your email to complete", "confirm your email to complete",
    "confirm your identity", "identity verification", "verify your identity",
    "confirm your account", "account verification", "email verification",
    "verify your candidate account", "confirm your email address",
    "activate your account", "account activation", "reset your password",
    "password reset", "forgot your password", "set your password",
    "password setup", "set up your password", "create your password",
    "passwort erstellen", "passwort festlegen", "wachtwoord instellen",
    "sifre olusturun", "sifrenizi belirleyin",
    "bestatigungscode", "verifizierungscode", "sicherheitscode",
    "passwort zurucksetzen", "konto bestatigen", "e-mail bestatigen",
    "verificatiecode", "bevestigingscode", "wachtwoord herstellen",
    "dogrulama kodu", "onay kodu", "guvenlik kodu", "tek kullanimlik",
    "sifre sifirlama", "sifrenizi sifirlayin", "hesabinizi dogrulayin",
    "e-posta adresinizi dogrulayin", "kimliginizi dogrulayin",
    "identitat bestatigen", "identiteit bevestigen",
)

#: A bare code on its own line: 4-8 digits, or 6-8 alphanumerics in caps.
_CODE_SHAPE = re.compile(r"(?:^|\s)(\d{4,8}|[A-Z0-9]{6,8})(?:\s|$)")

#: Senders that exist only to deliver one-time codes.
_OTP_HOSTS = ("otp.workday.com", "otp.", "verify.", "verification.",
              "noreply-otp.", "accounts.")


def automated_credential(mail: MailMessage, subject: str, haystack: str) -> str:
    """Why this mail is a machine credential, or "" when it is real work.

    Two independent routes, because either alone is wrong:

    * the sender exists only for codes (``otp.workday.com``) -- conclusive on
      its own, whatever the body says;
    * a credential phrase in the SUBJECT. The subject is where a transactional
      mail states its purpose; the same phrase buried in a body footer
      ("if you need to reset your password, click here") is boilerplate under
      a real message, so the body alone never decides this.

    A visible code makes the subject route certain but is not required: some
    portals send only a button.
    """
    host = mail.sender_domain
    if any(token in host for token in _OTP_HOSTS):
        return f"credential_sender:{host}"
    hit = _hit(subject, _CREDENTIAL_WORDS)
    if hit:
        opening = ""
    else:
        # Not in the subject, so look at the OPENING of the body only. A
        # transactional mail states its purpose in its first breath --
        # Teamtailor's "Verify your email to complete the application" is the
        # first line under a subject that says only "Complete the application
        # for Systems Engineer". The same phrase 2000 characters down is the
        # footer every mail carries ("if you need to reset your password..."),
        # which is why the whole body is never searched.
        opening = fold(mail.body or "")[:240]
        hit = _hit(opening, _CREDENTIAL_WORDS)
        if hit:
            return f"credential_opening:{hit}"
    if not hit:
        return ""
    if _CODE_SHAPE.search(mail.body or "") or len(fold(mail.body or "")) < 1200:
        # Either a code is visible, or the message is short enough to be
        # nothing but the credential. A long mail with this subject is
        # something else that mentions it.
        return f"credential_subject:{hit}"
    return ""


def is_job_related(mail: MailMessage, haystack: str, *, ats: bool, bulk: bool) -> str:
    """Why this mail concerns a job, or "" when it does not concern one at all.

    The mailbox is a personal one. Bank campaigns, shopping receipts, service
    notices and newsletters outnumber the job mail several times over, and
    every one of them used to be scored, ranked and counted -- a Trendyol
    discount blast came out of this function's absence as REVIEW 61, above
    real applications.

    An ATS or a job board is evidence by itself: everything those platforms
    send concerns an application, including receipts that carry no vocabulary
    of their own. A calendar invite is evidence too -- somebody booked time
    with this person, and hiding a real interview because the invitation said
    only "Let's connect" is not a mistake this report can afford.
    """
    if ats:
        return "job_ats_sender"
    if bulk:
        return "job_board_sender"
    if mail.events:
        return "job_calendar_invite"
    hit = _hit(haystack, JOB_WORDS)
    return f"job_word:{hit}" if hit else ""


def analyze(mail: MailMessage, *, now: datetime | None = None) -> Triage:
    """Score and categorise one message with no network access."""
    now = now or local_now().replace(tzinfo=None)
    subject = fold(mail.subject)
    active_body, requests, future_sentences = evidence(mail.body)
    body = fold(active_body)
    haystack = f"{subject}\n{body}"
    triage = Triage(company=_company_guess(mail))
    signals = triage.signals

    machine = _sender_is_machine(mail)
    bulk = any(mail.sender_domain.endswith(domain) for domain in BULK_DOMAINS)
    ats = any(mail.sender_domain.endswith(domain) for domain in ATS_DOMAINS)

    # A one-time code is not a task. Workday's "Verify your candidate account"
    # and BVI's "Candidate registration code" both scored 86 as ISLEM
    # GEREKIYOR -- above real interview requests -- when the applicant has
    # nothing to do with either: the ATS engine reads these itself
    # (local_engine/email_code.py) and consumes the code without asking. A
    # mail whose entire payload is a credential belongs to the machine.
    #
    # Checked BEFORE the job gate: a code is a code whether or not it mentions
    # a job, and five Oracle "Confirm your identity" mails reached ACTION 86
    # only because their bodies happened to carry job vocabulary.
    automated = automated_credential(mail, subject, haystack)
    if automated:
        triage.category = "AUTOMATED"
        triage.score = _AUTOMATED_SCORE
        signals.append(automated)
        triage.summary = "Otomatik kod/dogrulama - islem gerekmiyor"
        triage.action = ""
        triage.outcome = ""
        return triage

    # Nothing below this line runs for mail that is not about a job. It is not
    # scored low, it is not categorised and it never reaches the report -- it
    # is simply not this tool's business. Shopping receipts, bank campaigns
    # and service notices were all being ranked, and the one that mattered had
    # to compete with them.
    evidence_of_job = is_job_related(mail, haystack, ats=ats, bulk=bulk)
    if not evidence_of_job:
        triage.category = "OTHER"
        triage.score = 0
        triage.off_topic = True
        signals.append("off_topic")
        triage.summary = mail.snippet[:180]
        triage.outcome = ""
        return triage
    signals.append(evidence_of_job)


    meeting_link = _first_link(mail, MEETING_HOSTS)
    scheduling_link = _first_link(mail, SCHEDULING_HOSTS)

    # -- the exact path: an actual calendar invite -------------------------
    event = _live_event(mail)
    if event is not None:
        triage.category = "MEETING"
        triage.score = 95
        triage.meeting_at = to_local(event.start)
        triage.meeting_link = event.url or meeting_link or event.location
        signals.append("ics_invite")
        if event.method == "CANCEL":
            signals.append("ics_cancelled")
            triage.score = 90
            triage.action = "Iptal edildi - takvimden dus"
        elif event.method == "REPLY":
            signals.append("ics_reply")
            triage.score = 60
        if event.method in {"CANCEL", "REPLY"}:
            triage.summary = ("Görüşme iptal edildi: " if event.method == "CANCEL" else "Takvim davetine yanıt: ") + (event.summary or mail.subject)
            if event.method == "REPLY":
                triage.action = "Takvim yanıtını kontrol et"
            return triage
        if triage.meeting_at is not None:
            naive = triage.meeting_at.replace(tzinfo=None)
            delta = naive - now
            if delta < timedelta(0):
                # A past meeting only matters if it was never opened; the
                # missed Meet invite is the whole reason this tool exists.
                if not mail.seen and delta > -timedelta(days=14):
                    triage.missed = True
                    triage.score = 100
                    signals.append("missed_meeting")
                else:
                    triage.score = 20
                    signals.append("meeting_past")
            elif delta <= timedelta(hours=24):
                triage.score = 100
                signals.append("meeting_within_24h")
            elif delta <= timedelta(days=3):
                triage.score = 97
                signals.append("meeting_soon")
        if not triage.action:
            triage.action = "Takvime ekle ve katil"
        # An invite is never sent to the model, so its one-line summary has to
        # be built here or the most important mail in the report would show a
        # raw snippet ("Looking forward to speaking with you.") where every
        # other entry shows a sentence.  The event already carries better
        # material than the body does.
        title = event.summary or mail.subject
        who = triage.company or mail.from_name
        # An invite title usually already names the company ("Intro call -
        # Bynder"), and printing it twice reads like a bug.
        if who and fold(who) in fold(title):
            who = ""
        when_text = ""
        if triage.meeting_at is not None:
            when_text = triage.meeting_at.strftime("%d.%m %H:%M")
        parts = [part for part in (who, title, when_text) if part]
        triage.summary = " - ".join(parts)[:200]
        if event.method == "CANCEL":
            triage.summary = "IPTAL: " + triage.summary
        return _finish(triage, mail, haystack, now)

    # -- everything else is inference --------------------------------------
    votes: dict[str, int] = {}

    def vote(category: str, weight: int, signal: str) -> None:
        votes[category] = max(votes.get(category, 0), weight)
        if signal and signal not in signals:
            signals.append(signal)

    rejection_hit = _hit(haystack, REJECTION_WORDS)
    rejection_hint = "" if rejection_hit else _hit(haystack, REJECTION_HINTS)
    regret_hit = "" if rejection_hit else _hit(haystack, REGRET_WORDS)
    meeting_hit = _hit(haystack, MEETING_WORDS)
    invite_hit = _hit(haystack, INVITE_WORDS)
    offer_hit = _hit(haystack, OFFER_WORDS)
    action_hit = requests[0] if requests else ""
    if _hit(subject, ("action required", "verify email address", "self-identification form")):
        action_hit = action_hit or mail.subject
    ack_hit = _hit(f"{subject} {fold(mail.body)}", ACKNOWLEDGE_WORDS)
    alert_hit = _hit(haystack, ALERT_WORDS)
    deadline_hit = _hit(" ".join(requests), DEADLINE_WORDS)
    question_hit = _hit(haystack, QUESTION_WORDS)
    # Does the message want anything back? ``requests`` is sentence-level and
    # already filtered to imperatives aimed at the reader, which is why regret
    # can lean on it: a rescheduled interview asks, a rejection does not.
    asks_for_anything = bool(
        requests or invite_hit or meeting_link or scheduling_link or mail.events
    )

    marketing = bool(mail.list_unsubscribe and _hit(fold(mail.body), (
        "this is a marketing email", "marketing communication", "promotional email",
    )))
    if marketing and not (event or _hit(haystack, ("your application", "interview invitation", "job offer"))):
        triage.category, triage.score = "ALERT", 5
        triage.signals.append("explicit_marketing")
        triage.summary = "Tanıtım/reklam; başvuruyla ilgili bir talep yok."
        triage.action = "İşlem gerekmiyor"
        return triage
    if offer_hit and not rejection_hit:
        vote("OFFER", 92, f"offer:{offer_hit}")
    if rejection_hit:
        # Above ACTION's 74 on purpose: "we regret to inform you... please
        # confirm your details are up to date" is a rejection with an
        # instruction in it, and it scored 86 as ISLEM GEREKIYOR.
        vote("REJECTION", 78, f"rejection:{rejection_hit}")
    elif regret_hit and not asks_for_anything:
        # The structural rule, and the one that actually catches this mailbox.
        #
        # A phrase list will always lag: eighteen consecutive rejections were
        # missed because each firm writes its own -- "we do not have good
        # news", "we don't see a strong match right now", "the selection
        # process has revealed that we were...", "sorry to inform you that we
        # have decided to". What they share is not wording but shape: a note
        # of regret, and nothing asked of the reader.
        #
        # The second half is what makes the first half safe. "Unfortunately we
        # need to reschedule your interview" regrets something too, and it is
        # the opposite of a rejection -- but it asks. So regret ALONE is a
        # rejection; regret WITH a request is not, and falls through to the
        # request's own category below.
        vote("REJECTION", 76, f"regret:{regret_hit}")
    elif rejection_hint:
        # "We will keep your CV on file" is boilerplate at the end of half the
        # acknowledgements this mailbox receives. When the same message also
        # says the application was received, the received part is the news --
        # 62 "Eingang deiner Online-Bewerbung" mails were filed as things to
        # investigate on the strength of their closing sentence.
        vote("REVIEW", 40 if ack_hit else 65, f"rejection_hint:{rejection_hint}")
    # A Zoom link in bulk mail from a job board is a webinar advertisement,
    # not an appointment. Kariyer.net's marketing mail scored 96 and sat one
    # line below a real confirmed interview because a link plus a date in the
    # text was treated as somebody's calendar.
    personal = not bulk and not (mail.list_unsubscribe and machine)
    # Two different questions, deliberately not one test.
    #
    # "Is this link credible as an appointment?" tolerates a List-Unsubscribe
    # header, because an ATS sends real interview invitations through the same
    # bulk plumbing it sends everything else -- a Greenhouse invite with a
    # Calendly link must survive.
    #
    # "Did a person write to me?" does not tolerate it at all. Nobody
    # unsubscribes from a colleague, and this is the vote marketing was
    # winning: temu@ and welcome@ scored 67 as RECRUITER.
    written_by_a_person = personal and not mail.list_unsubscribe
    if meeting_link and personal and (meeting_hit or invite_hit):
        vote("MEETING", 90, "meeting_link")
        triage.meeting_link = meeting_link
    elif meeting_link:
        signals.append("bulk_meeting_link")
    if scheduling_link and personal and (meeting_hit or invite_hit):
        vote("INTERVIEW", 88, "scheduling_link")
        triage.meeting_link = triage.meeting_link or scheduling_link

    # "We have received your application and will schedule a call if there is
    # a fit" is an acknowledgement that happens to contain an invite word.
    # Two ATS auto-replies scored 92 as interview requests on the first real
    # run. A real invitation carries a link or a calendar part; boilerplate
    # does not.
    direct_invite = _hit(haystack, (
        "we would like to invite you", "please send your availability",
        "please let us know your availability", "please choose a time",
        "wir mochten sie einladen", "laden wir sie", "laden sie herzlich",
        "bitte teilen sie uns mit", "gorusmeye davet ediyoruz",
    ))
    if rejection_hit and direct_invite:
        vote("REVIEW", 93, "conflicting_invite_rejection")
    invite_is_boilerplate = bool(ack_hit) and not (
        scheduling_link or meeting_link or direct_invite
    )
    if not rejection_hit and not invite_is_boilerplate:
        if meeting_hit and invite_hit:
            vote("INTERVIEW", 86, f"invite:{invite_hit}")
        elif meeting_hit and personal:
            vote("REVIEW", 60, f"meeting_word:{meeting_hit}")
    elif invite_is_boilerplate and (meeting_hit or invite_hit):
        signals.append("invite_words_in_acknowledgement")
    if _hit(haystack, ("complete your ai interview", "one-way interview", "recorded interview", "video assessment")):
        vote("ACTION", 74, "assessment_request")
    if action_hit:
        vote("ACTION", 64 if ack_hit else 74, "current_request")
        triage.summary = "İstenen işlem: " + action_hit[:160]
        triage.action = "Mesajdaki isteği incele"
    elif ack_hit and future_sentences:
        signals.append("conditional_future_steps")
    if ack_hit:
        vote("UPDATE", 34, f"acknowledged:{ack_hit}")
    if alert_hit:
        vote("ALERT", 30, f"alert:{alert_hit}")
    # A List-Unsubscribe header is a declaration that this was sent to a list.
    # Treating it as bulk only when the local part also looked automated let
    # marketing through the back door: temu@, welcome@openrouter.ai and
    # welcome@cerebras.net each scored 67-74 as "a recruiter wrote to you",
    # one of them on the strength of the subject "What Can you Build with
    # Cerebras?" matching a question phrase. Nobody unsubscribes from a person.
    if question_hit and written_by_a_person:
        vote("RECRUITER", 62, f"question:{question_hit}")
    if not votes and written_by_a_person:
        # Deliberately below the report's threshold. This vote means "nothing
        # matched", which is ignorance, not evidence -- and at 55 it sat right
        # on the line, so every unrecognised sender became something to look
        # at. On the real mailbox it produced 104 of the 121 entries above the
        # threshold: Yapi Kredi and Is Bankasi campaigns, trendyolgo, groq.co,
        # careerjet -- bulk senders that simply never set List-Unsubscribe.
        #
        # A mail with an actual positive signal (a question, an invitation, a
        # deadline, an action) still clears 55 on its own. One with none stays
        # below, where the model can still lift it by up to _MAX_LIFT: an
        # unrecognised human is exactly the case ``should_review`` exists for,
        # so a real recruiter writing in words this vocabulary does not know
        # is rescued by the model rather than by a guess here.
        # 40, and it must stay under WORTH_LOOKING_AT (55). It was 55 once,
        # which is not "below the threshold" but exactly ON it, and the comment
        # above went on claiming otherwise -- 99 unrecognised mails came back
        # into the report through the same door this paragraph was written to
        # close. The number is named here so the two cannot drift apart again.
        vote("REVIEW", _UNCLASSIFIED_SCORE, "unclassified_personal_mail")
    elif not votes and not written_by_a_person:
        signals.append("bulk_sender")

    if votes:
        # Highest weight wins; ties fall to the more urgent category because
        # CATEGORY_ORDER is ordered by urgency.
        triage.category, triage.score = sorted(
            votes.items(), key=lambda item: (-item[1], CATEGORY_ORDER.index(item[0]))
        )[0]
    else:
        triage.category, triage.score = "OTHER", 25

    # -- adjustments -------------------------------------------------------
    # Caps are collected rather than applied as they are found: the unread
    # bonus runs after them, so a newsletter capped at 25 came out at 31 and
    # a job alert capped at 12 came out at 18. A ceiling is only a ceiling if
    # nothing is added on top of it.
    ceiling = 100

    if deadline_hit and triage.category not in ("REJECTION", "ALERT"):
        triage.score += 10
        signals.append(f"deadline:{deadline_hit}")

    if triage.category in ("ALERT", "OTHER") and (mail.list_unsubscribe and machine):
        ceiling = min(ceiling, 12)
        signals.append("bulk_mail")
    elif mail.list_unsubscribe and machine and triage.category == "UPDATE":
        triage.score -= 8
        signals.append("bulk_update")

    if bulk and triage.category in ("ALERT", "OTHER", "UPDATE"):
        ceiling = min(ceiling, 20)
        signals.append(f"job_board:{mail.sender_domain}")

    # Newsletter vocabulary in bulk mail caps everything except a real
    # appointment. A LinkedIn innovation bulletin scored 80 as ISLEM GEREKIYOR
    # because it mentioned a sponsor by a name that was also an action word:
    # the newsletter signal was present and simply lost the vote.
    if alert_hit and not personal and triage.category not in ("MEETING", "INTERVIEW", "OFFER"):
        ceiling = min(ceiling, 25)
        signals.append("bulk_newsletter")

    if ats:
        signals.append(f"ats:{mail.sender_domain}")
        if triage.category in ("ALERT", "OTHER"):
            # A real application platform is never a newsletter.
            triage.category = "REVIEW"
            triage.score = max(triage.score, 55)
            ceiling = max(ceiling, 55)
            signals.append("unclassified_ats_mail")

    if mail.auto_submitted and triage.category not in ("MEETING", "INTERVIEW", "OFFER"):
        triage.score -= 6
        signals.append("auto_submitted")

    if not machine and not bulk and triage.category in ("INTERVIEW", "ACTION", "RECRUITER", "OFFER"):
        triage.score += 6
        # vote() already records it when a human sender is what produced the
        # category at all; the bonus is separate from the vote, so without
        # this the signal list printed "human_sender" twice.
        if "human_sender" not in signals:
            signals.append("human_sender")

    if not mail.seen and triage.category not in ("ALERT",):
        triage.score += 6
        signals.append("unread")
    if mail.answered:
        triage.score -= 12
        signals.append("already_answered")

    # A person asked something and nobody has replied for days.
    #
    # This is the real shape of "I missed one". The first attempt at it went
    # through the model, which turned a recruiter's "wanted to have a 10
    # minute teams call with you" into a MEETING at midnight and reported a
    # KACIRILDI for an appointment that had never been arranged. The mail did
    # matter -- the applicant confirms he missed it -- but not because a
    # meeting was scheduled: because a question sat unanswered.
    #
    # So the signal is the silence, measured directly, with no time invented:
    # a person wrote, they asked, it is unread and unanswered, and it has been
    # sitting long enough that "I will get to it" is no longer true.
    if (
        written_by_a_person
        and not mail.seen
        and not mail.answered
        and mail.date is not None
        # Narrow on purpose. The first version accepted REVIEW and any
        # invite/meeting WORD, which lifted every "Thanks for applying" in the
        # mailbox to 88 -- fourteen of the top fifteen rows were receipts.
        # Silence only means something when something was actually asked, and
        # an acknowledgement asks nothing however politely it is worded.
        and triage.category in ("RECRUITER", "INTERVIEW", "ACTION", "OFFER")
        and (requests or question_hit)
        and not ack_hit
    ):
        try:
            waiting = (now - mail.date.replace(tzinfo=None)).days
        except (TypeError, ValueError, OverflowError):
            waiting = 0
        if _STALE_AFTER_DAYS <= waiting <= _STALE_UNTIL_DAYS:
            triage.score = max(triage.score, _STALE_SCORE)
            signals.append(f"unanswered_days:{waiting}")
            if not triage.action:
                triage.action = f"{waiting} gundur cevapsiz - geri don"

    triage.score = min(triage.score, ceiling)

    # A date in prose only counts when the mail is about meeting or a deadline.
    if triage.category in ("MEETING", "INTERVIEW", "ACTION") and not triage.meeting_at:
        for candidate in find_datetimes(haystack, now=now):
            if candidate >= now - timedelta(days=1):
                if triage.category == "ACTION":
                    triage.deadline = candidate
                else:
                    triage.meeting_at = candidate
                signals.append("date_in_text")
                break

    return _finish(triage, mail, haystack, now)


def _finish(triage: Triage, mail: MailMessage, haystack: str, now: datetime) -> Triage:
    """Clamp, then fill in the human-facing defaults."""
    if triage.meeting_at is not None and triage.category in ("INTERVIEW", "MEETING"):
        naive = triage.meeting_at.replace(tzinfo=None)
        delta = naive - now
        if timedelta(0) <= delta <= timedelta(hours=48):
            triage.score = max(triage.score, 96)
            if "meeting_within_24h" not in triage.signals:
                triage.signals.append("meeting_imminent")
    if triage.deadline is not None:
        delta = triage.deadline.replace(tzinfo=None) - now
        if timedelta(0) <= delta <= timedelta(days=3):
            triage.score = max(triage.score, 80)
            triage.signals.append("deadline_close")

    if triage.category == "REJECTION":
        # Worth knowing, never worth interrupting a day for.  The vote weight
        # stays high so a decisive rejection phrase still beats a stray
        # "please confirm", but the score is capped below the report's
        # attention threshold: the first live pass scored one at 76 and put a
        # closed application above an open one.
        triage.score = min(triage.score, _REJECTION_CEILING)

    # The 95-100 band is documented as "you are about to miss something", and
    # missing something requires a known time. Without this the band was
    # reachable by stacking: micro1.ai's automated "your application is
    # incomplete" nags carried an invite phrase and the words "as soon as
    # possible", which added up to 100 and put five of them above a real
    # confirmed interview. Wanting attention is not the same as having a clock.
    if (
        triage.meeting_at is None
        and triage.deadline is None
        and not triage.missed
        and triage.score > _NO_CLOCK_CEILING
    ):
        triage.score = _NO_CLOCK_CEILING
        triage.signals.append("no_time_known")

    if "assessment_request" in triage.signals and triage.deadline is None:
        triage.score = min(triage.score, 75)
    triage.score = max(0, min(100, int(triage.score)))
    triage.outcome = OUTCOME_BY_CATEGORY.get(triage.category, "")
    if not triage.action:
        triage.action = _DEFAULT_ACTION.get(triage.category, "")
    if triage.category == "REVIEW" and not triage.summary:
        triage.summary = "Kesin sınıflandırılamadı: " + (mail.snippet or mail.preview(140))[:140]
    if not triage.summary:
        summaries = {
            "UPDATE": "Başvuru alındı/değerlendiriliyor; bu mesaj görüşme daveti veya iş teklifi değil.",
            "INTERVIEW": "Görüşme talebi var; mesajdaki daveti ve istenen yanıtı kontrol et.",
            "REJECTION": "Başvuruyla ilgili olumsuz sonuç bildiriliyor.",
        }
        triage.summary = summaries.get(triage.category, mail.snippet[:180])
    return triage


#: A rejection can score no higher than this, whatever else it contains.
_REJECTION_CEILING = 25

#: Reserved band. Only a mail with an actual date -- a meeting, a deadline, or
#: a meeting already missed -- may score above this.
_NO_CLOCK_CEILING = 94

#: "Nothing matched" is ignorance, not evidence, so it must land BELOW
#: models.WORTH_LOOKING_AT rather than on it.
_UNCLASSIFIED_SCORE = 40

#: A credential is not work. Far below the threshold, but not zero: if one
#: never arrives the applicant may still want to find it.
_AUTOMATED_SCORE = 5

#: An unanswered personal request. Two days is long enough that it was not
#: simply "later today"; after three weeks the moment has passed and saying so
#: is only noise.
_STALE_AFTER_DAYS = 2
_STALE_UNTIL_DAYS = 21
#: High enough to sit with the interview requests, below a confirmed meeting.
_STALE_SCORE = 88


_DEFAULT_ACTION = {
    "MEETING": "Takvime ekle ve katil",
    "INTERVIEW": "Musait saatini bildir",
    "OFFER": "Teklifi incele ve cevap ver",
    "ACTION": "Istenen islemi tamamla",
    "REVIEW": "Orijinal e-postayı kontrol et",
    "RECRUITER": "Cevap yaz",
    "UPDATE": "Bilgi - islem yok",
    "REJECTION": "Islem yok",
    "ALERT": "Islem yok",
    "OTHER": "",
}
