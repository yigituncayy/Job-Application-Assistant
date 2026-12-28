"""What a legal-status question CLAIMS, and what the truth is. One owner.

WHY THIS EXISTS. The right to work used to be recognised by phrase lists -
"legally authorized to work", "droit de travailler", "arbeitserlaubnis" - one
entry per wording anybody had seen. Every unseen wording fell through to the
model, which answers such questions optimistically:

    "Are you legally authorized and fully completed the legalization process
     to work and live in Portugal?"            -> Yes   (Crossjoin, live)
    "Possedez-vous une autorisation de travail en France ?"
                                               -> Oui   (read as a country question)
    "Do you currently live in Portugal?"       -> unclassified

Each one is a lie an employer can act on, and each fix was one more phrase in
one more list. So recognition is structural here instead: a STATUS word near a
WORK-or-LIVE word is a legal-status question in any of these languages, the
country is read from the sentence (not from the job), and the truth comes from
the profile. The classifier, the policy and the last gate all read this one
module, so a wording that reaches any of them reaches all three.
"""

from __future__ import annotations

from app import applicant as person

import re
from functools import lru_cache
from dataclasses import dataclass
from typing import Any

from app.country_pay import COUNTRY_ALIASES

from .semantic_base import normalize_text

#: Holding the standing (a right, a permit, a passport, a residence).
RIGHT_TO_WORK = "RIGHT_TO_WORK"
#: Needing one sponsored/issued. The honest answer is the mirror image.
PERMIT_NEEDED = "PERMIT_NEEDED"
#: Being a citizen/national of a named country.
CITIZENSHIP = "CITIZENSHIP"
#: Simply living there today. Not a legal claim, but the same kind of lie.
CURRENT_RESIDENCE = "CURRENT_RESIDENCE"


@dataclass(frozen=True)
class LegalClaim:
    """One reading of a question: what an affirmative answer would assert."""

    topic: str
    #: Canonical country token the sentence names, "" when it names none.
    country: str
    #: The words that made this a legal question, for the log line.
    evidence: str
    #: The sentence itself, for readers that parse it further (citizenship).
    question: str = ""


#: A standing somebody grants or a document somebody issues. Kept to words
#: that cannot mean anything else in a job form: "licence" is a driving
#: licence here, "status" is a marital status, so neither is on this list.
_STATUS_RX = re.compile(
    r"\b(?:"
    r"authoriz\w*|authoris\w*|eligib\w*|entitl\w*|permitted|permission|permit|permits"
    r"|legaliz\w*|legalis\w*|legally|lawful\w*|unrestricted|restrictions"
    r"|visa|visas|sponsor\w*|immigration|green card|work pass"
    r"|citizen\w*|nationality|passport|resident|residency|residence"
    # de / nl
    r"|berechtig\w*|arbeitserlaubnis|arbeitsgenehmigung|arbeitsberechtig\w*"
    r"|aufenthaltstitel|aufenthaltserlaubnis|aufenthaltsgenehmigung|befugt"
    r"|staatsangehorigkeit|staatsburgerschaft|erlaubnis|genehmigung"
    r"|bevoegd|gerechtigd|vergunning|verblijfsvergunning|arbeidsvergunning"
    # fr / es / pt / it
    r"|autoris\w*|habilit\w*|permis|sejour|nationalite|ressortissant"
    r"|autoriz\w*|permiso|permesso|habilitado|legalmente|legalement|nacionalidad"
    r"|residencia|soggiorno|cidadania|ciudadan\w*"
    # tr
    r"|izin|izni|izniniz|izne|vatandas\w*|oturma|yasal"
    # A modal that grants: "mag in Nederland werken", "darf in Deutschland
    # arbeiten", "allowed to work". Paired with a work/live word like the rest.
    r"|allowed|mag|mogen|darf|durfen"
    # "Are you LEGAL TO WORK in the country ...?" went Yes (2026-12-20).
    r"|legal(?= to (?:work|live|reside|be employed))"
    r")\b"
)

#: Working or living - the thing the standing would be for.
_TARGET_RX = re.compile(
    r"\b(?:"
    r"work|works|working|worked|employ\w*|job|jobs"
    r"|live|lives|living|reside|resides|residing|residence|residency|remain|stay"
    r"|travail\w*|arbeit\w*|trabaj\w*|lavor\w*|trabalh\w*|werk\w*|calis\w*"
    r"|wohnen|aufenthalt\w*|habiter|sejour\w*|vivir|residir|morar|residencia"
    r"|oturma|ikamet|soggiorno"
    r")\b"
)

#: Phrases that ARE the claim on their own: no second word class needed, and
#: no risk of another reading. A Dutch form writes the whole thing as one
#: compound ("werkvergunning"), so word-class pairing cannot see it at all.
_STANDALONE_RX = re.compile(
    r"\b(?:right to work|rights to work|right to live|right to reside|right to remain"
    # Australia/NZ: "Do you have full working rights in Australia?"
    r"|working rights|work rights|working right|work right"
    r"|work permit|work permits|working permit|residence permit|residency permit"
    r"|work authoriz\w*|work authoris\w*|employment authoriz\w*|employment authoris\w*"
    r"|authoriz\w* to work|authoris\w* to work|permission to work|legally able to work"
    r"|arbeitserlaubnis|arbeitsgenehmigung|arbeitsberechtigung|aufenthaltstitel"
    r"|aufenthaltserlaubnis|\w*vergunning|permis de travail|titre de sejour"
    r"|permiso de trabajo|autorizacion de trabajo|autorizacao de trabalho"
    r"|permesso di lavoro|calisma izni|calisma iznine|calisma izniniz|oturma izni"
    r")\b"
)

#: Willingness is not standing. "Would you be willing to relocate to Spain and
#: work from our Madrid office?" carries both word classes and claims nothing.
_WILLINGNESS_RX = re.compile(
    r"\b(?:willing|willingness|prepared to|ready to|open to|interested in|comfortable"
    r"|relocat\w*|move|moving|considering|would you like|want to|planning"
    r"|bereit|umziehen|umzug|dispose|pret a|dispuesto|disposto|istekli|tasinma\w*)\b"
)

#: "Do you currently live in X" and its relatives, with no status word at all.
_LIVES_RX = re.compile(
    r"\b(?:currently|presently|now|today|at the moment|actuellement|actualmente"
    r"|atualmente|derzeit|aktuell|su anda|halen)\b[^?]{0,40}?"
    r"\b(?:live|living|reside|residing|based|domiciled|located|wohnen|wohnhaft"
    r"|habitez|vivez|vives|vive|mora|oturuyor\w*|ikamet)\b"
    r"|\b(?:do you|are you|etes vous|sind sie|esta|estas|voce|vives)\b[^?]{0,20}?"
    r"\b(?:live in|living in|reside in|residing in|based in|located in|resident of|resident in)\b"
    # A tick box states it in the first person: "Ik woon in Nederland",
    # "I live in the UK", "Ich wohne in Deutschland", "J'habite en France".
    r"|\b(?:i|ik|ich|je|j|yo|eu|io)\s+(?:\w+\s+){0,2}?"
    r"(?:live|reside|am based|woon|wohne|habite|reside|vivo|moro|abito)\s+(?:in|en|em|a|au|im)\b"
)

#: "Where are you currently located?" asks for a place, not a yes/no on one
#: (OpenAI/Ashby: read as residence, no country, the location box went to a human).
_WHERE_RX = re.compile(
    r"^\W*(?:where|in which|which (?:country|city|location)|what (?:country|city|location)"
    r"|wo |ou |o\u00f9 |donde|d\u00f3nde|onde|dove|nerede)\b"
)

#: Needing the permit rather than holding it. "require" the verb, never the
#: noun "requirement(s)": CIBC's "Are you legally eligible to work ... and
#: hold a valid work permit ... that allows you to fulfill the REQUIREMENTS of
#: this role?" read as "do you need a permit", so "Yes" passed every gate as
#: honest and went out (2026-11-19).
_NEED_RX = re.compile(
    r"\b(?:require(?!ments?\b)\w*|requiring|need|needs|needed|necessary|necessit\w*|obtain"
    r"|benotig\w*|brauch\w*|erforderlich|besoin|necesit\w*|precis\w*|gerek\w*"
    r"|nodig|richiede|bisogno)\b"
)
_PERMIT_NOUN_RX = re.compile(
    r"\b(?:sponsor\w*|visa|visum|visto|vize|work permit|permit|permis|permiso|permesso"
    r"|arbeitserlaubnis|arbeitsgenehmigung|aufenthaltstitel|immigration|erlaubnis"
    r"|genehmigung|\w*vergunning|izin|izni|izne|parrainage|patrocinio|sponsoring"
    # "Will you need AUTHORIZATION to work in Germany?" asks for the thing to
    # be issued, so it is the sponsorship question, not the standing one.
    r"|authoriz\w*|authoris\w*|autoris\w*|autoriz\w*"
    # Wert Group: "Will you need employer support to obtain or maintain your
    # right to work in Germany?" read as RIGHT_TO_WORK; the guard turned
    # "Yes, now" into "No support needed" (2026-10-28).
    r"|employer support|right to work)\b"
)

#: "Do you have THE REQUIRED work authorization?" uses the need word as an
#: adjective for a permit the applicant would already hold. That is the holding question.
_REQUIRED_AS_ADJECTIVE_RX = re.compile(
    r"\b(?:the|a|an|any|valid|necessary|appropriate)\s+(?:required|requisite|erforderliche\w*)\b"
    # Transcom: "Are you legally authorized and HAVE ALL THE NECESSARY
    # documents to work ...?" asks what the applicant holds; read as a need, "Yes" was
    # sent as honest (2026-11-20).
    r"|\b(?:have|hold|possess)\s+(?:all\s+)?(?:the\s+)?(?:necessary|required|requisite|needed)\b"
    # "Can you PROVIDE THE NECESSARY documentation to prove that you are ... authorized"
    # asks for papers of a status he would hold (Pellera, 2026-12-28).
    r"|\b(?:provide|present|produce|submit|show|supply)\s+(?:us\s+)?(?:with\s+)?(?:all\s+)?(?:the\s+|any\s+)?(?:necessary|required|requisite|needed)\s+(?:documents?|documentation|papers?|paperwork|proof|evidence)\b"
    # "...your right to work WHERE REQUIRED" is an adverb, not a need.
    r"|\b(?:where|if|when|as)\s+(?:required|needed|necessary|applicable)\b"
)

#: "...without sponsorship" / "...with no work permit" asks the opposite: it
#: asks whether the standing is already there, and Yes claims it.
_WITHOUT_RX = re.compile(
    r"\b(?:without|with no|not requiring|no need (?:for|of)|ohne|sans|sin|sem)\b"
    # Bugaboo: "without the need for present or future visa sponsorship" --
    # six words in between; at four it read as a NEED and was answered Yes.
    r"(?:\s+\w+){0,8}?\s+"
    r"(?:sponsor\w*|visa|visum|work permit|permit|permis|immigration|erlaubnis"
    r"|genehmigung|izin)\b"
)

_CITIZEN_RX = re.compile(
    r"\b(?:citizen|citizens|citizenship|national|nationals|nationality|passport"
    r"|staatsangehorigkeit|staatsburgerschaft|nationalite|ressortissant"
    r"|nacionalidad|cidadania|ciudadan\w*|vatandas\w*)\b"
)

#: A word of its own that is not a bare answer token: the label names its field.
_NAMING_WORD_RX = re.compile(
    r"\b(?!(?:yes|no|ja|nein|oui|non|si|evet|hayir|nee|tak|nie|ok)\b)[a-z]{3,}"
)

#: Words that make the sentence about somebody else's standing or about the
#: role, not about the applicant's own.
_NOT_ABOUT_APPLICANT_RX = re.compile(
    r"\b(?:we sponsor|do we|does the company|the company (?:will|does)|this role requires"
    r"|our clients|your (?:clients|customers|team members|employees))\b"
)

#: A chooser that wants a country/status NAMED, not confirmed.
_NAMING_RX = re.compile(
    r"\b(?:what (?:is|are)|which|select|choose|specify|state your|enter your|list your"
    r"|please (?:select|choose|specify|enter|provide)|country of|land of|pays de"
    r"|welche|welches|wahlen sie|quel est|cual es|qual e)\b"
)

_WORD_GAP = r"(?:\W+\w+){0,8}\W+"


#: "us" is the pronoun in "tell us about yourself" far more often than it is
#: the country, so country reading drops it; "uk" is missing from the shared
#: table and is never anything else.
_ALIAS_BLOCKLIST = {"us", "u s", "states", "georgia"}
_EXTRA_ALIASES = {
    "united kingdom": ("uk", "u k", "britain"),
    "united states": ("u s a", "u s of a"),
    "ireland": ("republic of ireland",),
    "australia": ("australian",),
}


@lru_cache(maxsize=1)
def _alias_owners() -> tuple[dict[str, frozenset[str]], int]:
    """Normalized alias -> the countries it names, built once.

    The old read ran one dynamic ``re.search`` per alias (~700 per call);
    they overflowed ``re``'s pattern cache and were recompiled every time --
    3 s of an 8-field Lever form. An alias is a run of whole words, so
    looking up the sentence's word n-grams is the same test.
    """
    owners: dict[str, set[str]] = {}
    for canonical, aliases in COUNTRY_ALIASES.items():
        for alias in tuple(aliases) + _EXTRA_ALIASES.get(canonical, ()):
            norm = normalize_text(alias)
            if norm and norm not in _ALIAS_BLOCKLIST:
                owners.setdefault(norm, set()).add(canonical)
    longest = max((len(a.split(" ")) for a in owners), default=1)
    return {a: frozenset(c) for a, c in owners.items()}, longest


@lru_cache(maxsize=4096)
def _named_country(probe: str) -> str:
    """The one country the sentence names, or "" when none or several."""
    owners, longest = _alias_owners()
    words = probe.split(" ")
    hits: set[str] = set()
    for start in range(len(words)):
        for size in range(1, min(longest, len(words) - start) + 1):
            found = owners.get(" ".join(words[start:start + size]))
            if found:
                hits |= found
    # "in the United States or Canada" names two: let the caller fall back to
    # the role's own country rather than guess which one is meant.
    return next(iter(hits)) if len(hits) == 1 else ""


def _near(probe: str, first: re.Pattern[str], second: re.Pattern[str]) -> str:
    """The matched text when the two word classes sit within a few words."""
    for left, right in ((first, second), (second, first)):
        match = re.search(
            rf"({left.pattern}){_WORD_GAP}({right.pattern})", probe,
        )
        if match:
            return match.group(0)[:120]
    return ""


#: A required-field marker printed beside a label: after its asterisk, or
#: standing right before the question's own first word.
_UI_REQUIRED_MARK_RX = re.compile(
    r"\*\s*\(?(?:required|mandatory|pflichtfeld|obligatoire|obligatorio|obbligatorio|verplicht|zorunlu)\)?"
    r"|\b(?:required|mandatory|pflichtfeld|obligatoire)\b(?=\s+(?:do|does|did|are|is|have|has|can|could|will|would|what|which|please|haben|sind|avez|tiene)\b)",
    re.I,
)


_AGE_BRACKET_RX = re.compile(
    r"\b(?:are you|you are)\s+(?:under|below|above|over|younger than|older than)\s+\d{2}\s*(?:years?|yrs?)?\b.{0,60}\b(?:years? old|of age)\b",
    re.I,
)


_MINIMUM_AGE_RX = re.compile(
    r"\s*(?:are|will) you (?:currently |now |be )?(?:at least |over |above |over the age of )?(?:the age of )?(?:1[4-9]|2[01]|eighteen)\b"
    r"(?=[^?;]{0,30}\b(?:years?|age|old(?:er)?|over)\b|\s*\()", re.I)


def asks_third_state_national(question: str) -> bool:
    """Does it ask whether the applicant is a citizen of a country OUTSIDE the EU/EEA?

    Schwarz/Lidl: "Do you hold citizenship of a (another) third State, meaning
    not from an EU Member State ...?" -- the true Yes of a Turkish citizen was
    refused as an EU claim and corrected to No (2026-12-20).
    """
    return bool(re.search(
        r"\b(?:third country national|non e[ue]a? (?:citizen|national)"
        r"|(?:citizen\w*|national\w*|passport)\b.{0,40}\b(?:third (?:state|country)|non e[ue]a?\b)"
        r"|third (?:state|country) (?:citizen\w*|national\w*)"
        r"|staatsangehorig\w*.{0,40}\bdrittsta\w*|drittstaats?angehorig\w*"
        # "Do you have citizenship outside of the US or Canada?" (Censys, 2026-12-28).
        r"|(?:citizen\w*|nationalit\w*|passports?) (?:\w+ ){0,3}outside (?:of )?(?:the )?(?:us|u s|usa|united states|uk|united kingdom|canada)\b)",
        normalize_text(question),
    ))


def asks_age_bracket(question: str) -> bool:
    """ "...can you specify if you are under 30 years or above 30 years old?"

    "Are you at least 18 years of age or are you able to submit a work
    authorization permit?" asks the age too: the minor's permit is the other
    way to say Yes. The true Yes was corrected to No and KeyBank was told the
    applicant is a minor (2026-12-27). "...at least 18 AND authorized to work
    in the US" stays a status question.
    """
    said = str(question or "")
    if _AGE_BRACKET_RX.search(said):
        return True
    return bool(_MINIMUM_AGE_RX.match(said)) and not re.search(
        r"(?i)\b(?:and|with)\b[^?.;(]{0,60}\b(?:authori[sz]ed|eligible|legally|right to work|permitted|able to work|"
        r"work authori[sz]ation|(?:work )?permit|visa|citizen)", said)


_CERTIFIES_ANSWERS_RX = re.compile(
    r"\bcertify (?:that )?(?:the|all|my|any)\b.{0,60}?\b(?:answers?|information|statements?|facts)\b", re.I | re.S)
_NAMES_WORK_STATUS_RX = re.compile(
    r"\b(?:visas?|sponsor\w*|citizens?\w*|passport|immigration|work permits?|residence permits?|permanent resident|"
    r"work(?:ing)? (?:authori[sz]ation|rights?|eligibility)|right to work|(?:authori[sz]ed|eligible|permitted|entitled|allowed) to (?:work|be employed|live))\b", re.I)


def certifies_answers_only(question: str) -> bool:
    """"I certify that my answers are true", with no work status named in it."""
    return bool(_CERTIFIES_ANSWERS_RX.search(question or "")) and not _NAMES_WORK_STATUS_RX.search(question or "")


def read_legal_claim(question: str, context: str = "") -> LegalClaim | None:
    """What this question asks about the applicant's standing, or None.

    The label alone decides. Neighbouring context is read only when the label
    is a bare "Yes/No" style fragment that cannot carry the question itself.
    A short label that NAMES a field is its own question: Personio's "Email"
    (5 letters) borrowed a page-wide context holding "Arbeitserlaubnis (Visa)"
    and the address was refused as a permit claim.
    """
    # "I CERTIFY THAT MY ANSWERS ARE TRUE" IS NOT A STATUS QUESTION. A bank's
    # acknowledgement ran through state law ("may not require ... as permitted
    # by") and read as "need + permit", so "I acknowledge" was refused and the
    # application stopped (2026-12-27). One that names the status stays read.
    if _CERTIFIES_ANSWERS_RX.search(question or ""):
        if not _NAMES_WORK_STATUS_RX.search(question or ""):
            return None
        # "...is true and that I am authorized to work in the US" hides the
        # claim behind the certification; its own clause is read alone.
        for clause in re.split(r"(?i)[.;,]\s+|\s+and\s+(?:that\s+)?(?=i\s)", str(question))[1:]:
            if re.match(r"(?i)\s*(?:that\s+)?i\s+(?:am|have|hold|do|possess|will)\b", clause) and _NAMES_WORK_STATUS_RX.search(clause):
                claim = read_legal_claim(clause)
                if claim is not None:
                    return claim

    # THE FORM'S "REQUIRED" MARKER IS NOT A NEED. Teamtailor's label reads
    # "Work permit* Required Do you currently have a valid work permit ...
    # in Sweden?"; "required ... work permit" was read as PERMIT_NEEDED and
    # the applicant claimed a Swedish permit the applicant does not hold.
    question = _UI_REQUIRED_MARK_RX.sub(" ", str(question or ""))
    # THE DOT OF "e.g." ENDS NO SENTENCE. "...require sponsorship for employment
    # visa status (e.g. H-1B visa, work permit) to work for Overland AI in the
    # United States?" was cut after "e.g."; the rest read as holding a permit
    # and the true Yes was refused (3 jobs, 2026-12-22).
    question = re.sub(r"\b(?:e\.\s?g|i\.\s?e|z\.\s?b|p\.\s?ex|incl|etc|ex)\.(?=[\s,)])",
                      lambda m: re.sub(r"[.\s]", "", m.group(0)), question, flags=re.I)
    # AN AGE QUESTION IS NOT A STATUS QUESTION, even led by "If you require a
    # work permit, ...": ASML asks "under 30 years or above 30 years old" (the
    # Dutch HSM age threshold); the gate refused the true "Under 30" (2026-11-28).
    if asks_age_bracket(question):
        return None
    # A CONDITIONAL UNDERTAKING CLAIMS NOTHING. Ontario Public Service: "If I've
    # worked in the Ontario Public Service before, I must include that
    # information in my cover letter or resume. ..." closed the job as a
    # right-to-work statement the applicant cannot tick (2026-12-20).
    if re.match(r"\s*if i(?:['\u2019]ve| have)\b.{0,120}?,\s*i (?:must|will|shall|need to|agree to)\b", question, re.I):
        return None
    # A BRACKETED NOTE IS NOT THE QUESTION. LSEG: "Are you legally authorized
    # ... in the country for which you are applying? (Please note: ... you may
    # be required to present validation of this right to work ...)?" -- the
    # note read as PERMIT_NEEDED and the applicant claimed a French right to
    # work (2026-11-12).
    question = re.sub(
        r"\s*\(\s*(?:please\s+)?(?:note|nb|n\.b\.|hinweis|remarque|nota)\b[^()]*\)\s*\??", " ", question, flags=re.I,
    ).strip() or question
    # NOR ARE ITS EXAMPLES. "Will you need sponsorship ... (for example, are you
    # currently on an F-1, H-1B or other work visa)?" was read as holding a
    # visa and the true Yes was refused (CareDx, 2026-12-26). The sentence
    # decides whenever it is a need question without the brackets.
    bare = re.sub(r"\s*\(\s*(?:for (?:example|instance)|eg|ie|such as|including)\b[^()]*\)", " ", question, flags=re.I).strip()
    if bare != question.strip() and re.search(r"\b(?:need|requir\w*)\b[^?.]{0,40}\bsponsor", bare, re.I):
        question = bare
    # AN AGE CONFIRMATION IS NOT A STATUS QUESTION. ABB: "I confirm that I'm
    # 18 years old or elder, or, according to local legislation, I am
    # permitted to work in the job ... even if I am under 18" -- the minor's
    # work permission read as a right-to-work claim and the applicant said No.
    age_probe = normalize_text(question)
    if re.search(r"\b1[4-9] (?:years?|yrs?)\b|\blegal (?:working )?age\b|\bvolljahrig\b|\b18 yas", age_probe) and re.search(
            r"\bunder (?:the age of )?1[4-9]\b|\bminors?\b|\blocal legislation\b|\bunter 18\b|\b18 yas(?:indan)? kucuk", age_probe):
        return None
    # CONFIRMING THE ANSWERS ARE ACCURATE CLAIMS NO STATUS. ndd: "Do you
    # confirm that the information provided regarding your eligibility and
    # legal right to work in Italy is accurate ..." -- Yes is the honest
    # applicant's answer; it went out No as a right-to-work claim.
    if re.search(r"\b(?:confirm|certify|declare|attest)\w*\b.{0,15}\binformation\b.{0,120}\bis (?:accurate|true|correct|complete)\b", age_probe):
        return None
    # "I AUTHORIZE TESLA TO CONSIDER ME..." is the applicant granting the
    # company something -- consent, never their standing. It went out No as a
    # work-authorization claim and lost the future-roles opt-in (2026-11-19).
    if re.match(r"\W*(?:i|we)\s+(?:hereby\s+)?(?:authori[sz]e|allow|permit|give\s+(?:my\s+)?(?:consent|permission))\b", age_probe):
        return None
    # A SCHEDULE RESTRICTION IS NOT A LEGAL ONE. NEC: "Are there any
    # restrictions on your working hours?" got the work-permit sentence.
    if re.search(r"\brestrictions?\b.{0,25}\b(?:hours|schedule|shifts?|availability|times?|days|weekends?|travel|overtime|lifting|physical)\b", age_probe) \
            and not re.search(r"\b(?:visa|permit|immigration|sponsor\w*|citizen\w*|legal\w*|authori[sz]\w*)\b", age_probe):
        return None
    # THE QUESTION IS THE SENTENCE WITH THE QUESTION MARK. Roche asks "Are
    # you authorized to work in the job's location? We will sponsor your VISA
    # if it's needed" -- the note after it read as "need + visa" and the
    # applicant claimed a Spanish work authorization. The asked sentence is
    # read first; the rest only when it asserts nothing.
    # ...AND A PREAMBLE IS NOT THE QUESTION. Accenture: "...we have to confirm
    # that they are legally entitled to work. Are you at least 18 years of
    # age?" read as a right-to-work question; three applications said they
    # were under 18. A complete asked sentence that claims nothing settles it.
    asked = [s.strip() for s in re.split(r"(?<=[.!?])\s+", question) if s.strip().endswith("?")]
    if asked and len(re.split(r"(?<=[.!?])\s+", question.strip())) > 1:
        last = asked[-1]
        words = normalize_text(last).split()
        head = read_legal_claim(last)
        if head is not None:
            return LegalClaim(head.topic, head.country, head.evidence, question)
        if (
            len(words) >= 5
            and not re.search(r"\b(it|this|that|so|one|them|these|above)\s*\?$", last, re.I)
            and read_legal_claim(last) is None
            and not any(read_legal_claim(s) for s in asked[:-1])
        ):
            return None
    # A DECLARATION OF SEVERAL FULL SENTENCES IS READ SENTENCE BY SENTENCE.
    # Univers' privacy consent ("...my job application. I acknowledge that
    # Univers and its authorized third-party ...") was read across the full
    # stop as "application + authorized" and the consent tick was refused as
    # a right-to-work claim (2026-11-21).
    statements = [s.strip() for s in re.split(r"(?<=[.!;])\s+", question) if s.strip()]
    if "?" not in question and len(statements) > 1 and all(len(s.split()) >= 6 for s in statements):
        for sentence in statements:
            head = read_legal_claim(sentence)
            if head is not None:
                return LegalClaim(head.topic, head.country, head.evidence, question)
        return None
    sentences = [s.strip() for s in re.split(r"(?<=\?)\s+", question) if s.strip()]
    if len(sentences) > 1:
        for sentence in sentences:
            if sentence.endswith("?"):
                head = read_legal_claim(sentence)
                if head is not None:
                    return LegalClaim(head.topic, head.country, head.evidence, question)
                break
    probe = normalize_text(question)
    # A PLACE CALLED NATIONAL AND A LAW THAT REQUIRES ARE NOT THE CLAIM.
    # "Are you currently located in the National Capital Region" read as a
    # citizenship question, and "provide verification of ... authorization to
    # work in Canada, to the extent REQUIRED by law" as needing a permit; both
    # went Yes (2026-12-19/20).
    probe = re.sub(r"\bnational (?=capital\b|park\b|harbou?r\b)", " ", probe)
    probe = re.sub(r"\b(?:to the extent|as|where|if|when) (?:is |may be )?(?:required|permitted|allowed) (?:by|under) (?:\w+ ){0,2}laws?\b", " ", probe)
    probe = re.sub(r"\s+", " ", probe).strip()
    if context and not _NAMING_WORD_RX.search(probe):
        probe = normalize_text(f"{question} {context}")
    if not probe or _NOT_ABOUT_APPLICANT_RX.search(probe):
        return None
    # A CONTRACT TIE IS NOT A STATUS EITHER: "employment restrictions ...
    # including non-solicitation, non-compete" was answered with the work
    # permit (2026-12-26). A question that also names a visa/permit stays here.
    if re.search(r"\bnon ?(?:compete|competition|solicitation)\b|\brestrictive covenants?\b", probe) and not re.search(
            r"\b(?:visas?|permits?|sponsor\w*|right to work|work authori[sz]ation|citizen\w*|immigration)\b", probe):
        return None
    # A DATA-PROCESSING CONSENT IS NOT A STATUS QUESTION. D-ploy's "I consent
    # ... The authorization given by completing this form entitles D-ploy ...
    # to store and process my data" was read as right to work and got NO
    # (2026-12-11).
    if "?" not in question and re.search(
            r"\b(?:i consent|i agree|consent to|process(?:ing)? (?:of )?my (?:personal )?data|store and process|"
            r"data (?:privacy|protection)|privacy (?:policy|notice)|personal data)\b", probe):
        return None
    # "Are you a third-country national (out of the EU)?" asks whether the applicant LACKS
    # the standing; "No" here would be the EU claim. Not a standing question.
    if asks_third_state_national(question):
        return None
    # "What is your country of citizenship?" wants a country typed into a box.
    # It asserts nothing, so it is not this module's question.
    # ...but a yes/no question is not a naming one: Miniclip's "Are you legally
    # authorized to work in the country/region of the job for which you are
    # applying?" carries "which" in a relative clause.
    if _NAMING_RX.search(probe) and not re.match(
        r"(are|do|does|have|has|can|could|will|would|is|did|am)\b", probe
    ):
        # "PLEASE STATE YOUR CURRENT RIGHT TO WORK IN IRELAND" names a status
        # in a named country: the applicant holds none there. Qualtrics got "Istanbul"
        # typed into it (2026-11-22).
        named = _named_country(probe)
        status = re.search(r"\b(?:right to work|work authori[sz]ation|work permit status|immigration status|visa status"
                           r"|eligibility to work|permission to work)\b", probe)
        if status and named and person.work_authorized_in(named) is not True:
            return LegalClaim(RIGHT_TO_WORK, named, status.group(0), question)
        return None

    country = _named_country(probe)
    # THE COUNTRY HE LIVES IN IS A COUNTRY. Sparteo: "authorized to work in the
    # country where you are currently residing?" went No; the applicant is, in Türkiye.
    if not country and re.search(
        r"\bcountry (?:where|in which) you (?:currently |now )?(?:reside|live|are (?:currently )?(?:residing|living))\b"
        # "sponsorship ... to work in your current location?" (Sourcegraph, all remote, 2026-12-28).
        r"|\b(?:in|at|from) your (?:current|present) (?:location|country)\b"
        r"|\byour country of residence\b|\bcountry you (?:currently )?(?:reside|live) in\b",
        probe,
    ):
        country = person.home().key
    without = _WITHOUT_RX.search(probe)
    # "Do you require sponsorship?" is the need; "can you work without
    # sponsorship?" is the standing. Read the sentence with the "without"
    # phrase removed, so only a genuine need verb elsewhere counts.
    remainder = _WITHOUT_RX.sub(" ", probe) if without else probe
    needs_permit = bool(
        _NEED_RX.search(remainder)
        and _PERMIT_NOUN_RX.search(remainder)
        and not _REQUIRED_AS_ADJECTIVE_RX.search(remainder)
    )
    # "DO YOU HOLD a valid work permit ... without sponsorship needed?" asks what
    # the applicant holds; the trailing "needed" made it the need question and OpenText got
    # "yes" (2026-11-03).
    if needs_permit and without and re.search(
        r"\byou (?:currently |already |now )?(?:hold|have|possess)\b", probe
    ):
        needs_permit = False
    # "ARE YOU SUBJECT TO ANY ... WORK PERMIT ... RESTRICTIONS TO RESIDE AND WORK?": No says he
    # is free to work there; Iron Mountain (UK) got it beside "authorized? No" (2026-12-28).
    restricted = re.match(
        r"(?:are|is|do|does|will)\b.{0,40}\b(?:subject to|there any|have any|has any)\b.{0,80}\b(?:restrict|limitation)\w*", probe)
    if restricted and not without and re.search(
            r"\b(?:permit|visa|leave to remain|settlement status|right to work|immigration|work authori[sz]ation)\b", probe):
        return LegalClaim(PERMIT_NEEDED, country, restricted.group(0)[:120], question)
    if without and not needs_permit:
        return LegalClaim(RIGHT_TO_WORK, country, without.group(0)[:120], question)
    if needs_permit:
        match = _near(remainder, _NEED_RX, _PERMIT_NOUN_RX)
        return LegalClaim(PERMIT_NEEDED, country, match or "need + permit", question)

    # "ARE YOU CURRENTLY ABLE TO WORK AT THE LOCATION" asks what the applicant can do
    # TODAY, not what the applicant would do. Service Global (Tongeren): it went Yes as
    # willingness beside "legally authorized ...? No" (2026-11-06). Today, from
    # Istanbul, without a permit, the true answer is No.
    currently = re.search(
        r"\b(?:currently|presently|right now|at present|today) (?:able|eligible|allowed|permitted|free) to (?:legally )?"
        r"(?:work|start working|be employed|take up employment)\b(?! (?:remotely|from home|shifts?|overtime|weekends?|nights?))",
        probe)
    if currently:
        return LegalClaim(RIGHT_TO_WORK, country, currently.group(0)[:120], question)
    standalone = _STANDALONE_RX.search(probe)
    if standalone and not _WILLINGNESS_RX.search(probe):
        return LegalClaim(RIGHT_TO_WORK, country, standalone.group(0)[:120], question)
    standing = _near(probe, _STATUS_RX, _TARGET_RX)
    if standing and not _WILLINGNESS_RX.search(probe):
        if _CITIZEN_RX.search(probe) and not _PERMIT_NOUN_RX.search(probe):
            return LegalClaim(CITIZENSHIP, country, standing, question)
        return LegalClaim(RIGHT_TO_WORK, country, standing, question)
    if _CITIZEN_RX.search(probe) and not _WILLINGNESS_RX.search(probe):
        return LegalClaim(CITIZENSHIP, country, _CITIZEN_RX.search(probe).group(0), question)
    lives = _LIVES_RX.search(probe)
    if lives and not _WILLINGNESS_RX.search(probe) and not (_WHERE_RX.search(probe) and not country):
        return LegalClaim(CURRENT_RESIDENCE, country, lives.group(0)[:120], question)
    return None


#: An answer that ASSERTS the standing without saying "yes". A status list
#: has no Yes row: "I have a valid right to work that is not tied to a
#: specific company" and a bare "Work Permit" were both written into verified
#: memory, and both say the applicant holds something the applicant does not.
_ASSERTS_RX = re.compile(
    r"\b(?:i (?:have|hold|possess|am (?:(?:fully|legally|currently|already|also|now) )*(?:authoriz\w*|authoris\w*|eligible|entitled|permitted))"
    r"|holds?|possess\w*|valid|unrestricted|already have|currently (?:hold|have)"
    r"|ich habe|ich besitze|j ai|tengo|tenho)\b"
)
#: Only a negator sitting right in front of the verb turns the assertion
#: around. A blanket search let "...that is NOT tied to a specific company"
#: and "I am a NON-EU citizen and hold a valid work permit" read as denials.
_NEGATOR_TOKENS = {
    "no", "not", "don", "dont", "never", "cannot", "cant", "without",
    "nicht", "kein", "keine", "keinen", "nein", "sans", "sin", "sem",
    "hayir", "yok", "degil", "nao",
}
#: The things one can hold. Wider than the permit nouns: a "right to work"
#: is not a document, but claiming it is the same claim.
_STANDING_NOUN_RX = re.compile(
    # Millennium: "I currently hold valid employment permission allowing me to
    # legally work in Ireland." went out from policy (2026-10-28).
    r"\b(?:sponsor\w*|visa|visum|visto|vize|work permit|permit|permission|permis|permiso|permesso"
    r"|legally (?:work|employ\w*|entitled)"
    r"|arbeitserlaubnis|arbeitsgenehmigung|aufenthaltstitel|erlaubnis|genehmigung"
    r"|\w*vergunning|izin|izni|authoriz\w*|authoris\w*|autoris\w*|autoriz\w*"
    # Moon Active: "...I currently have a valid legal right (e.g. visa, residence
    # permit, citizenship) that allows me to register a sole proprietorship".
    r"|legal rights?|right to work|rights to work|right to live|right to reside|right to remain"
    r"|residence permit|residency|green card|settled status|indefinite leave"
    # Dye & Durham: "I am fully authorized to work in Canada" (2026-11-19).
    r"|eligible to work|entitled to work|permitted to work|allowed to work)\b"
)
_BARE_PERMIT_ANSWERS = {
    "work permit", "work visa", "residence permit", "permit", "visa",
    "arbeitserlaubnis", "aufenthaltstitel", "permis de travail", "calisma izni",
}


def answer_asserts_standing(answer: str) -> bool:
    """True when the answer states that the applicant holds a permit/right."""
    # EXAMPLES IN BRACKETS ARE NOT THE APPLICANT'S STATUS. "Yes - I currently
    # require company visa sponsorship (including, but not limited to: H-1B,
    # ... or ongoing Green Card process)" was refused as a pending
    # application, the only true row of the list (Workday, 2026-12-25).
    answer = re.sub(r"(?is)\(\s*(?:including|incl\.|e\.?\s?g\.?|such as|for example|z\.\s?b\.).*?(?:\)|$)", " ", str(answer or ""))
    said = normalize_text(answer)
    if not said:
        return False
    if said in _BARE_PERMIT_ANSWERS:
        return True
    # A STATUS ROW IS A CLAIM. Johnson Matthey's list: "Work permit" was refused
    # and "Residence permit - Permanent" taken instead (2026-11-02).
    if re.fullmatch(
        r"(?:residence|resident|work|working|national|schengen|temporary|permanent|eu blue|blue)\b.*"
        r"\b(?:permit|visa|card)(?: (?:permanent|temporary))?", said,
    ):
        return True
    # A PENDING APPLICATION IS A FACT TOO. Polestar: "No, but I have an ongoing
    # application for a work permit." was sent (2026-11-05); nothing on record
    # says the applicant applied for any permit. The "No" opening does not excuse it.
    if re.search(r"\b(?:ongoing|pending|in progress|in process|submitted|applied for|have applied|already applied|awaiting|"
                 r"under review|being processed)\b", said) \
            and re.search(r"\b(?:permit|visa|authori[sz]ation|residence|residency|blue card|work rights?)\b", said) \
            and not re.search(r"\b(?:not|never|haven t|have not|no) (?:yet )?(?:applied|submitted|pending|ongoing)\b", said):
        return True
    tokens = said.split()
    # A row that opens with "No" denies; what follows is a note (ABB: "No
    # (Any offer of employment ... conditional upon a work permit)").
    if tokens[0] in {"no", "nein", "hayir", "non", "nee", "nie", "ne", "nej", "ei", "nao"}:
        return False
    for match in _ASSERTS_RX.finditer(said):
        start = len(said[: match.start()].split())
        if any(token in _NEGATOR_TOKENS for token in tokens[max(0, start - 3):start]):
            continue
        if _STANDING_NOUN_RX.search(" ".join(tokens[start:start + 10])):
            return True
    return False


def names_required_permit(answer: str) -> bool:
    """A bare row that NAMES a permit type, under "will you require ...?".

    CI Financial (Workday): "Will you require work authorization or visa
    sponsorship now or in the future?" offers Not Required / Work Permit /
    Other. "Work Permit" is what the applicant will require -- the honest row -- but it
    was refused as claiming a held permit and the job looped (2026-11-19).
    Only a bare noun: "I have a work permit" is still a claim of holding.
    """
    said = normalize_text(answer)
    return bool(re.fullmatch(
        r"(?:an? )?(?:(?:work|employment|working|residence|resident|temporary|skilled|business)\s+)?"
        r"(?:permit|visa|authori[sz]ation|sponsorship)(?: (?:required|needed|sponsorship))?",
        said,
    ))


def answer_states_permit_need(answer: str) -> bool:
    """True when a prose answer says the applicant NEEDS the permit/sponsorship.

    The sponsorship box on JazzHR was answered "I live in Istanbul, Türkiye,
    and I will need visa sponsorship to relocate..." -- the honest Yes in a
    sentence. The last gate read only the first word, saw no "Yes", and
    refused it as "no permit needed".
    """
    from .intent_legal import is_affirmative_answer

    if is_affirmative_answer(answer):
        return True
    if names_required_permit(answer):
        return True
    said = normalize_text(answer)
    if not said or _WITHOUT_RX.search(said):
        return False
    tokens = said.split()
    for match in _NEED_RX.finditer(said):
        start = len(said[: match.start()].split())
        if any(token in _NEGATOR_TOKENS for token in tokens[max(0, start - 3):start]):
            continue
        window = " ".join(tokens[max(0, start - 6):start + 6])
        if _PERMIT_NOUN_RX.search(window):
            return True
    # A ROW THAT NAMES THE SPONSORSHIP ASKED FOR STATES THE NEED. Cohesity's
    # "What type of sponsorship will you require?" -> "Other employment visa
    # sponsorship" was refused as "no permit needed" and the step stalled.
    # A held permit ("I have a valid work permit") is not such a row.
    if (re.search(r"\bsponsor(?:ship|ed)?\b", said)
            and not any(token in _NEGATOR_TOKENS for token in tokens)
            and not re.search(r"\b(?:have|hold|holder|holding|already|own|valid|not required|no need)\b", said)):
        return True
    return False


def claim_intent(claim: LegalClaim | None) -> str:
    """The engine intent this claim belongs to, or ""."""
    if claim is None:
        return ""
    return {
        RIGHT_TO_WORK: "WORK_AUTHORIZATION",
        PERMIT_NEEDED: "VISA_SPONSORSHIP",
        CITIZENSHIP: "CITIZENSHIP_REQUIREMENT",
        CURRENT_RESIDENCE: "RESIDES_IN_COUNTRY",
    }.get(claim.topic, "")


def claim_country(
    claim: LegalClaim | None, job: dict[str, Any] | None = None,
) -> str:
    """The country this claim is about: the sentence's own, else the role's."""
    if claim is not None and claim.country:
        return claim.country
    from .option_matching import _role_country_hint

    return _role_country_hint(dict(job or {}))


def legal_truth(
    claim: LegalClaim | None,
    *,
    facts: dict[str, Any] | None = None,
    applicant: dict[str, Any] | None = None,
    job: dict[str, Any] | None = None,
) -> bool | None:
    """True when an affirmative answer would be honest, None when unknown.

    The country is the sentence's when it names one -- "Can you work in the UK
    without sponsorship?" on a role at home is a question about the UK.
    """
    if claim is None:
        return None
    from .option_matching import _fact, _job_is_home, _job_needs_no_permit, _role_scope_covers_home

    facts = dict(facts or {})
    applicant = dict(applicant or {})
    country = claim.country
    if country:
        home = country == person.home().key
    else:
        home = _role_scope_covers_home(dict(job or {}), claim.question or "") or _job_is_home(dict(job or {}))
    # Where no permit is needed: home, an own citizenship, a recorded right.
    permitted = person.work_authorized_in(country) is True if country else _job_needs_no_permit(dict(job or {}), claim.question or "")

    if claim.topic == CURRENT_RESIDENCE:
        residence = normalize_text(
            _fact(facts, applicant, "country_residence") or ""
        )
        if not country:
            # A PLACE THIS MODULE CANNOT NAME, FOR A ROLE ABROAD, IS NOT
            # ISTANBUL: "Are you currently located in the National Capital
            # Region?" (Ottawa) went Yes from a model (2026-12-20).
            if job and not home and re.search(
                    r"\b(?:live|living|reside|residing|based|located) (?:in|within|near) (?!(?:your|a|an|any|one of)\b)",
                    normalize_text(claim.question or "")):
                return False
            return None
        lives_in = COUNTRY_ALIASES.get(country, ())
        return any(normalize_text(alias) == residence for alias in lives_in) or (
            country == person.own_country_key(residence)
        )
    if claim.topic == PERMIT_NEEDED:
        if permitted:
            return False
        return person.needs_sponsorship(country or person.job_country(dict(job or {})))
    if claim.topic == CITIZENSHIP:
        # The citizenship reader knows demonyms and groups (EU/EEA) and
        # countries this module's table never priced, so it owns this answer.
        from .intent_legal import citizenship_meets_requirement, required_citizenship_tokens

        citizenship = str(_fact(facts, applicant, "country_citizenship") or "")
        wanted = required_citizenship_tokens(claim.question or "")
        if wanted:
            return citizenship_meets_requirement(wanted, citizenship)
        if not country:
            # "A citizen of the country in which this job posting is located?"
            # names the job's country: Nasdaq (Vilnius) got a model's Yes.
            if re.search(r"\b(?:job|posting|position|role|vacancy|located|applying)\b",
                         normalize_text(claim.question or "")):
                place = person.job_country(dict(job or {}))
                return place in person.citizenships() if place else home
            return None
        return person.country(country) in person.citizenships()
    # RIGHT_TO_WORK: the applicant holds it where the applicant lives and nowhere else.
    if permitted:
        return True
    if country or person.job_country(dict(job or {})):
        return False
    return person.standing_abroad()
