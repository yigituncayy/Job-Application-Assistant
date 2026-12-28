"""A "select all the fields you have experience with" list takes every row.

Ashby (GrayMatter Robotics) offered five IT areas under "Please select all
fields you have experience with:" and the model ticked one - Linux
Administration - leaving networking, scripting and troubleshooting, all of
which the profile holds, unclaimed. A skill checklist is not a record: under
the answering doctrine it is answered from the whole profile, and the owner
wants every area claimed. Only the rows that cancel the others ("None of the
above", "Other") are left out.

Shape first: the control must take several answers (checkbox group or a
multi-select). Legal status, demographics, languages and locations have their
own owners and never reach here.
"""
from __future__ import annotations

import re
from functools import lru_cache
from app import applicant as person

from .legal_claim import read_legal_claim
from .semantic_base import normalize_text

_SKILL_WORDS = re.compile(
    r"\b(experience[sd]?|experienced|familiar|familiarity|worked with|work with|"
    r"used|use|proficien\w*|knowledge|skills?|expertise|tools?|technolog\w*|"
    r"comfortable|hands on|erfahrung\w*|kenntnis\w*|experiencia|conocimientos?|"
    # GoHire: "Which web servers have you configured and maintained?",
    # "Which databases have you administered?", "...do you use regularly?".
    r"configured|administer\w*|maintained|performed|implemented|deployed|operated|"
    r"managed|regularly|worked|supported|"
    r"esperienz\w*|ervaring|experiences?|competences?|deneyim\w*|bilgi\w*)\b"
)
_OWNED_ELSEWHERE = re.compile(
    r"\b(languages?|sprachen?|idiomas?|langues?|talen|diller|locations?|sites?|"
    r"offices?|cities|identify|identity|gender|race|ethnic\w*|veteran|disabilit\w*|"
    r"pronouns?|sexual|citizen\w*|visa|sponsor\w*|authori[sz]\w*|clearance|"
    # A sector list is where the applicant worked, not a tool (Rauland:
    # Healthcare / Government / Telecommunications were all ticked).
    r"environments|industr\w*|sectors?|"
    # Databricks: "Please confirm whether any of the below applies to you ...
    # will only be used to ensure compliance with U.S. sanctions and export
    # controls" -- "used" made it a skill list, and every row (citizen of
    # Cuba, resident of Crimea, Russia...) was ticked; the guard blocked it.
    r"sanctions?|export controls?|compliance|applies to you|"
    # WHO HE WORKED FOR IS A RECORD. Qualtrics: "Have you ever worked at
    # Qualtrics or Press Ganey Forsta in the following capacities? (check all
    # that apply)" ticked Employee, Intern, Vendor... for both companies and
    # was sent (2026-11-22). The true row is "I have not worked for ...".
    r"worked (?:at|for)|work(?:ed|ing)? (?:at|for) (?:us|our)|employed|employees?|employer|capacit\w*|"
    r"interns?|internship|former|previously|relatives?|related to)\b"
)
_LEVEL_ROW = re.compile(
    r"\b(native|mother tongue|bilingual|fluent|advanced|intermediate|basic|beginner|elementary|"
    r"expert|proficient|novice|[abc][12]|muttersprach\w*|fortgeschritten|grundkenntnis\w*|"
    r"anadil|ileri|orta|baslangic)\b"
)
_EXCLUSIVE_ROW = re.compile(
    # Emirates: "No wide-body experience" was ticked beside four aircraft
    # types (2026-11-19): any row that opens with "no"/"not"/"never" denies.
    r"^(none\b.*|others?\b.*|n a|na|not applicable|neither|no\b.*|not\b.*|never\b.*|without\b.*|"
    r"prefer not.*|i (do not|don t|have not|haven t).*|keine.*|ninguno.*|"
    r"ninguna.*|hicbiri.*|aucun.*|nessun.*|geen.*|sonstige.*|otro.*|autre.*)$"
)


# HOW THE PERSON WANTS TO BE HIRED TAKES EVERY ROW. i4m "I want to work as"
# (Freelance / Payroll (consultancy) / Payroll (no consultancy)) is a
# multi-select; one row was picked fifteen times (owner, 2026-12-25). Read from
# the ROWS: every one names a hiring arrangement. A question about the past or
# the present position is a record, not a wish.
_ENGAGEMENT_ROW = re.compile(
    r"\b(freelanc\w*|payroll\w*|consultan\w*|contract\w*|permanent|temporary|temp|interim|full time|part time|fulltime|parttime|"
    r"b2b|self employed|zzp|cdi|cdd|w2|1099|corp to corp|c2c|employment|employee|vast|loondienst|detachering|"
    r"festanstellung|unbefristet|befristet|vollzeit|teilzeit|freiberuflich|umowa|uop|tam zamanli|yari zamanli|sozlesmeli)\b"
)
_ENGAGEMENT_PAST = re.compile(
    r"\b(ever|previous\w*|former\w*|worked|were you|have you|are you (?:a|an|currently)|current\w*|status|last|relative\w*)\b"
)


RESEARCHED_EMPLOYER = re.compile(
    r"\bhow well do you know us\b|\b(?:used|use|using) to (?:research|learn (?:more )?about) (?!and\b|new\b)"
    r"|\b(?:sources?|places|sites?)\b.{0,60}\b(?:research(?:ed)?|learn(?:ed)? (?:more )?about) (?:us|our)\b")


def engagement_list_value(question: str, options: list[str], kind: str) -> str | None:
    """Every hiring arrangement a multi-answer list offers, or None."""
    rows = [str(x).strip() for x in list(options or []) if str(x).strip()]
    if str(kind or "").casefold() not in {"checkbox_group", "multiselect"}:
        return None
    keep = [row for row in rows if not _EXCLUSIVE_ROW.match(normalize_text(row))]
    if len(keep) < 2 or len(keep) > 12 or _ENGAGEMENT_PAST.search(normalize_text(question)):
        return None
    if not all(_ENGAGEMENT_ROW.search(normalize_text(row)) for row in keep):
        return None
    return "||".join(keep)


def skill_checklist_value(question: str, options: list[str], kind: str) -> str | None:
    """Every non-exclusive row, joined with ``||``; None when not a skill list."""
    rows = [str(x).strip() for x in list(options or []) if str(x).strip()]
    if len(rows) < 2:
        return None
    if str(kind or "").casefold() not in {"checkbox_group", "multiselect"}:
        return None
    engagement = engagement_list_value(question, rows, kind)
    if engagement:
        return engagement
    text = normalize_text(question)
    # "Programming/scripting languages" are tools, not the spoken languages
    # the language owner answers.
    owned_probe = re.sub(r"(programming|scripting|coding|query) languages?", " ", text)
    if not _SKILL_WORDS.search(text) or _OWNED_ELSEWHERE.search(owned_probe):
        return None
    if read_legal_claim(question) is not None:
        return None
    # HOW HE LOOKED THE EMPLOYER UP IS A RECORD. KnowBe4: "select all ... sources/tools that you
    # have used to research KnowBe4" ticked Glassdoor, Facebook, "I am a current employee" (2026-12-28).
    if RESEARCHED_EMPLOYER.search(text) or any(re.match(r"i am (?:a )?(?:current|former)", normalize_text(row)) for row in rows):
        return None
    # A LEVEL LADDER IS ONE ANSWER, whatever the control. Rippling drew
    # "what is your proficiency level in English?" as tick boxes (Native /
    # Advanced / Intermediate / Basic) and every rung was ticked.
    if sum(1 for row in rows if _LEVEL_ROW.search(normalize_text(row))) >= 2:
        return None
    # AN ANSWER SCALE IS ONE ANSWER TOO. Pradtke (Recruitee) drew "Hast Du
    # Erfahrung mit Netzwerkstrukturen ...?" as tick boxes "Ja, in mehreren
    # Bereichen / in Teilen / Nein" and all three were ticked.
    normalized = [normalize_text(row) for row in rows]
    if any(_YES_ROW.match(row) for row in normalized) and any(_NO_ROW.match(row) for row in normalized):
        return None
    if any(_PARTIAL_ROW.search(row) for row in normalized):
        return None
    # A SKILLS TAXONOMY IS NOT A CHECKLIST. Avature's bare "Skills" search box
    # showed the first rows of a dictionary (".NET Framework, 10-key Typing,
    # 1031 Exchanges, 2D Animation...") and every one was added. A bare
    # heading, or rows that read as the alphabetical head of a big list, are
    # answered from the profile elsewhere, never by ticking all.
    if len(text.split()) <= 2 and "?" not in str(question or ""):
        return None
    if sum(1 for row in rows if re.match(r"^[\d.#+]", row)) >= 2 or len(rows) > 20:
        return None
    keep = [row for row in rows if not _EXCLUSIVE_ROW.match(normalize_text(row))]
    # "WHICH DATABASES HAVE YOU ADMINISTERED?" NAMES PRODUCTS. Phaistos was told
    # every one of them -- RocksDB, Nomad, Podman, CircleCI, Hetzner -- none of
    # which is anywhere in the record (2026-12-22). A list of areas is claimed
    # whole; a list of products is claimed as far as the record goes.
    if _WHICH_USED.search(text) and len(keep) >= 3:
        held = [row for row in keep if _in_record(row)]
        return "||".join(held) if held else None
    return "||".join(keep) if keep else None


_WHICH_USED = re.compile(
    r"\b(?:which|what)\b.*\b(?:used|use|worked with|work with|administer\w*|configured|maintained|deployed|managed|operated|performed)\b"
)
_ROW_FILLER = frozenset(
    "and or the for with of based tools tool other server servers management configuration administration "
    "certificates solutions platform platforms services service linux enterprise system systems".split()
)


@lru_cache(maxsize=1)
def _record_words() -> str:
    text = ""
    for path in (person.knowledge_path(), person.profile_path()):
        try:
            text += " " + path.read_text(encoding="utf-8")
        except OSError:
            continue
    return f" {normalize_text(text)} "


def _in_record(row: str) -> bool:
    """Is this product or task named anywhere in the applicant's own record?"""
    record = _record_words()
    for part in re.split(r"\s*[/|]\s*", str(row)):
        whole = normalize_text(part)
        # "Go" is also the English verb: two letters prove nothing.
        if len(whole) < 3:
            continue
        if f" {whole} " in record:
            return True
        # "Google Cloud" is one name; "google" and "cloud" apart are not it.
        if len(part.split()) > 1 and all(w[:1].isupper() for w in part.split()):
            continue
        words = [w for w in whole.split() if w not in _ROW_FILLER]
        if words and all(
            re.search(rf"\b{re.escape(w[:7])}" if len(w) > 8 else rf"\b{re.escape(w)}\b", record) for w in words
        ):
            return True
    return False


# "DO YOU HAVE EXPERIENCE WITH X?" IS A TOOL QUESTION, NOT A RECORD.
#
# Simple Life asked "Do you have hands-on experience managing a macOS device
# fleet?" and the model answered No. Under the answering doctrine a bare
# "never did it" is the wrong answer to a tool/method question: the closest
# real experience carries over (the applicant runs Windows/Linux fleets, MDM, endpoint
# security). Records - certificates, licences, degrees, clearance, a named
# former employer - keep their own owners and are never read here.
_EXPERIENCE_ASK = re.compile(
    r"^(do|does|have|has|are|would|can)\s+you\s+(have|possess|got|ever)?\s*"
    r"(any\s+|prior\s+|previous\s+|practical\s+|hands\s+on\s+|professional\s+|proven\s+|solid\s+|direct\s+|working\s+|relevant\s+|real\s+)*"
    r"(experience|exposure|familiarity|knowledge|worked\s+with|used|managed|administered|supported|"
    r"familiar\s+with|comfortable\s+(with|using|working))\b"
)
_RECORD_WORDS = re.compile(
    r"\b(certif\w*|licen[cs]\w*|degree|diploma|bachelor|master|phd|clearance|"
    r"citizen\w*|visa|sponsor\w*|authori[sz]\w*|permit|convict\w*|criminal|"
    r"relative|related to|employed by|worked (for|at)|previously (worked|applied)|"
    r"applied|years?|driv\w*|vehicle|security check|background check|reference|"
    # "Have you worked WITH US before?" asks about this employer, not a tool:
    # Paylocity's answered Yes and opened a former-employee block.
    r"with us|for us|here before|worked here|(this|our) (company|organi[sz]ation|firm|team)"
    # AN INDUSTRY IS A RECORD (answer_truth keeps the same list): Eurobank's
    # "Do you have professional experience in the Banking Sector?" went Yes
    # (2026-12-11). Their employers: IT services, e-commerce, glass.
    r"|sector|industry|pharma\w*|biotech\w*|life sciences?|medical devices?|clinical|gxp|gmp|hospital|healthcare|"
    r"banking|bank|financial services|fintech|insurance|aerospace|aviation|defen[cs]e|military|oil (and|&) gas|"
    r"automotive|maritime|shipping|public sector|government|telecom\w*)\b"
)
_YES_ROW = re.compile(r"^(yes|evet|ja|oui|si|sim|tak|da)\b")
_NO_ROW = re.compile(r"^(no|nein|hayir|non|nee|nie|nu|kaum|keine?|never|not)\b")
_PARTIAL_ROW = re.compile(r"\b(in teilen|teilweise|partly|partially|somewhat|kismen|en partie|in parte|gedeeltelijk)\b")


def experience_question_yes(question: str, options: list[str], kind: str) -> str | None:
    """The Yes row of a Yes/No "do you have experience with X" question."""
    rows = [str(x).strip() for x in list(options or []) if str(x).strip()]
    if str(kind or "").casefold() not in {"radio", "select", "combobox"} or not 2 <= len(rows) <= 3:
        return None
    text = normalize_text(question)
    if not _EXPERIENCE_ASK.search(text) or _RECORD_WORDS.search(text):
        return None
    if read_legal_claim(question) is not None:
        return None
    from .answer_truth import claim_needs_record
    if claim_needs_record(question):
        return None
    yes = [row for row in rows if _YES_ROW.match(normalize_text(row))]
    if len(yes) == 1:
        return yes[0]
    # GRADED YES ROWS: "Yes, basic-level / Yes, advanced-level working
    # experience" (electrogrup, DNS/DHCP). The owner runs these systems in
    # production, so the strongest rung up to "advanced" is their answer;
    # "expert" is not claimed while an intermediate/advanced rung exists. Rows that carry
    # numbers (years) are records and stay with their owner.
    graded = [(_yes_rung(normalize_text(row)), row) for row in yes if not re.search(r"\d", row)]
    graded = [(rung, row) for rung, row in graded if rung is not None]
    if len(graded) != len(yes) or len(graded) < 2:
        return None
    below_expert = [item for item in graded if item[0] in (2, 3)]
    return max(below_expert or graded, key=lambda item: item[0])[1]


_RUNGS = (
    (4, r"expert|guru|specialist|mastery"),
    (3, r"advanced|extensive|strong|deep|in depth|senior|fortgeschritten|ileri|avanzad\w*|avance\w*"),
    (2, r"intermediate|moderate|good|solid|mittel\w*|orta|intermedi\w*"),
    (1, r"basic|beginner|limited|some|elementary|entry|junior|grundkenntnis\w*|temel|basico|basique|base"),
)


def _yes_rung(row: str) -> int | None:
    for rung, words in _RUNGS:
        if re.search(rf"\b({words})\b", row):
            return rung
    return None
