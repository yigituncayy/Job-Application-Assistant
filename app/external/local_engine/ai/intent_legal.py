"""High-confidence question classification and permit wording."""
from __future__ import annotations

import re
from .intent_history import (
    _FORMER_EMPLOYEE_MARKERS,
    asks_current_pay,
    asks_former_employee,
    refers_to_prior_employment,
)
from .intent_profile import (
    _own_profile_intent,
)
from .option_matching import (
    _is_job_location_preference,
    _looks_like_salutation_options,
    _strip_required_decoration,
    looks_like_degree_options,
    looks_like_salutation_options,
)
from .semantic_base import (
    _contains_any,
    normalize_text,
)


_FREE_MOVEMENT_CLAIMS: tuple[str, ...] = (
    # Named permits the applicant does not hold. The Austrian list offered
    # "RWR card / RWR + / EU Blue card / Student work permit / Job seeker
    # Visa" beside the EU-citizen row: every one of them is a claim to hold a
    # document the applicant has never been issued.
    "blue card", "blaue karte", "rwr", "red white red", "rot weiss rot",
    "student work permit", "student permit", "student visa",
    "job seeker visa", "jobseeker visa", "work permit available",
    "permit available", "valid work permit", "hold a work permit",
    "holds a work permit", "have a work permit", "existing work permit",
    "residence permit available", "aufenthaltstitel vorhanden",
    "eu citizen", "eu national", "eu eea", "eea citizen", "eea national",
    "european citizen", "european union citizen", "swiss citizen",
    "citizen of the eu", "citizen of an eu", "eu passport",
    "no need for a work permit", "no need to for work permit",
    "no work permit needed", "no work permit required",
    "do not need a work permit", "don t need a work permit",
    "work permit not required", "no visa required", "no visa needed",
    "permanent resident", "settled status", "indefinite leave",
    "citizen of this country", "national of this country",
    # "Keine Arbeitserlaubnis" alone is NOT the claim: Applitrak's truthful row
    # reads "Nein, ich habe keine Arbeitserlaubnis" (I do not hold one). Only
    # the NEED shape says a permit is unnecessary.
    "keine arbeitserlaubnis erforderlich", "keine arbeitserlaubnis notwendig",
    "keine arbeitserlaubnis notig", "keine arbeitserlaubnis benotigt",
    "benotige keine arbeitserlaubnis", "brauche keine arbeitserlaubnis",
    "arbeitserlaubnis nicht erforderlich", "arbeitserlaubnis nicht notwendig",
    "eu burger", "eu burgerin",
)


# "When is the earliest date that you can start working with us?" (Kuehne+Nagel)
# reached the model as UNKNOWN and came back "1 June 2026" -- a past date.
_START_WHEN_RX = re.compile(
    r"\b(?:when|earliest|soonest|how soon)\b.{0,50}\b(?:can|could|would|will|are you able to|are able to)\b.{0,25}\b(?:start|begin|join|commence)\b"
    r"|\bearliest (?:possible )?(?:date|day)\b"
    # Synmatch: "When are you available to join?" went to a model and got a
    # past work start date, 2024-04-01 (2026-10-28).
    r"|\bwhen (?:are|would|will) you (?:be )?available to (?:start|join|commence|begin)\b"
    r"|\bavailable to (?:join|commence|begin)\b"
)


# "If other, enter School/Institution Name" names its own object: not a country.
_OTHER_OBJECT_RX = re.compile(
    r"\b(?:school|institution|university|college|study|studies|degree|major|discipline|field|language|position|title|"
    r"role|job|source|reason|employer|company|city|state|province|region|skill|certificat\w*|qualification|"
    r"education|gender|race|ethnicity|pronoun\w*)\b"
)


#: A NEGATED CLAIM IS NOT A CLAIM.
#:
#: "If you are NOT an EU citizen, do you require sponsorship?" is answered Yes,
#: and the row "I am not an EU citizen" is the truthful one. Reading either as
#: a claim to EU citizenship would refuse the only honest answer on the page --
#: the mirror image of the failure this whole section exists for.
_NEGATORS: frozenset[str] = frozenset({
    "not", "non", "no", "never", "without", "neither", "nor", "lack", "lacks",
    "don", "dont", "doesn", "didn", "isn", "aren", "haven", "hasn", "cannot",
    "cant", "nicht", "kein", "keine", "keinen", "ohne", "geen", "niet", "zonder",
    "sin", "senza", "bez", "degil", "degilim", "yok", "disinda", "haric",
})


def _negated_before(tokens: list[str], position: int, reach: int = 3) -> bool:
    """True when a negation stands close enough in front to cancel the claim.

    A negation covers its whole clause: in "I am NOT an EU/EEA or Swiss
    citizen" the "not" sits five words before "Swiss" and still denies it;
    read with a three-word reach, Amadeus's truthful row looked like a Swiss
    passport claim and the only honest answer was vetoed. The scope stops at
    a word that opens a new clause ("but I hold a visa").
    """
    start = max(0, position - reach)
    if any(token in _NEGATORS for token in tokens[start:position]):
        return True
    for index in range(position - 1, max(-1, position - 9), -1):
        token = tokens[index]
        if token in {"but", "however", "although", "yet", "while", "whereas"}:
            return False
        if token in _NEGATORS:
            return True
    return False


def _claims_free_movement(option: str) -> bool:
    """True when an option asserts a right to work that does not exist here."""
    probe = normalize_text(option)
    if not probe:
        return False
    if "non eu" in probe or "non eea" in probe or "third country" in probe:
        return False
    # "Citizen of a country OUTSIDE the EU/EEA and Switzerland" (apotea,
    # Swedish+English row) names the EU as what the applicant is not (2026-12-11).
    if re.search(r"\b(?:outside|utanfor|ausserhalb|auserhalb|hors|fuera|buiten|al di fuori|poza|disinda)\b(?: (?:of|de|del|van|the|der|des|la))* (?:the )?(?:eu|eea|ees|ewr|ue|eer|europe\w*|european)", probe):
        return False
    tokens = probe.split()
    # A ROW THAT OPENS WITH "NO" DENIES; ITS PARENTHESIS IS A NOTE. ABB's
    # "No (Any offer of employment ... conditional upon ...)" was refused as
    # a free-movement claim and the application stopped on false_legal_claim.
    if tokens and tokens[0] in {"no", "nein", "hayir", "non", "nee", "nie", "ne", "nej", "ei", "nao"}:
        return False
    for claim in _FREE_MOVEMENT_CLAIMS:
        needle = normalize_text(claim)
        if not needle or needle not in probe:
            continue
        head = needle.split()[0]
        positions = [i for i, token in enumerate(tokens) if token == head]
        # A claim the sentence denies ("I am not an EU citizen") says the
        # opposite of the row this veto exists to reject.
        if positions and all(_negated_before(tokens, index) for index in positions):
            continue
        return True
    return False


# ---------------------------------------------------------------------------
# "This role requires EU/German citizenship. Do you meet this requirement?"
# ---------------------------------------------------------------------------
#
# Answered **Yes** on a live German form. The sentence names a residence
# permit, so `_asks_whether_a_permit_is_needed` read it as the sponsorship
# question -- and sponsorship IS truthfully answered Yes -- so the bot claimed
# an EU passport it does not hold. One wording, two opposite questions:
#
#     "Do you NEED a permit / sponsorship?"   -> Yes  (VISA_SPONSORSHIP)
#     "Do you HOLD EU/German citizenship?"    -> No   (CITIZENSHIP_REQUIREMENT)
#
# What a Yes would ASSERT is the only thing that separates them, so the
# sentence is read for the status it claims and that claim is checked against
# the applicant's own citizenship. This is not keyword polarity: the same
# table answers Yes to "Are you a Turkish citizen?".

#: Nationality word -> country key. Both directions of one fact: the sentence
#: says "German citizenship", the profile says "Turkiye".
_NATIONALITY_WORDS: dict[str, str] = {
    "turkish": "turkiye", "turk": "turkiye", "turkiye": "turkiye", "turkey": "turkiye",
    "turkische": "turkiye", "turkischer": "turkiye",
    "german": "germany", "germany": "germany", "deutsche": "germany",
    "deutscher": "germany", "deutsches": "germany", "deutschland": "germany",
    "austrian": "austria", "austria": "austria", "osterreich": "austria",
    "osterreichische": "austria",
    "belgian": "belgium", "belgium": "belgium", "belgische": "belgium",
    "bulgarian": "bulgaria", "bulgaria": "bulgaria",
    "croatian": "croatia", "croatia": "croatia",
    "cypriot": "cyprus", "cyprus": "cyprus",
    "czech": "czechia", "czechia": "czechia",
    "danish": "denmark", "denmark": "denmark",
    "dutch": "netherlands", "netherlands": "netherlands", "nederlandse": "netherlands",
    "holland": "netherlands",
    "estonian": "estonia", "estonia": "estonia",
    "finnish": "finland", "finland": "finland",
    "french": "france", "france": "france", "francaise": "france",
    "greek": "greece", "greece": "greece",
    "hungarian": "hungary", "hungary": "hungary",
    "irish": "ireland", "ireland": "ireland",
    "italian": "italy", "italy": "italy", "italiana": "italy",
    "latvian": "latvia", "latvia": "latvia",
    "lithuanian": "lithuania", "lithuania": "lithuania",
    "luxembourgish": "luxembourg", "luxembourg": "luxembourg",
    "maltese": "malta", "malta": "malta",
    "polish": "poland", "poland": "poland",
    "portuguese": "portugal", "portugal": "portugal",
    "romanian": "romania", "romania": "romania",
    "slovak": "slovakia", "slovakia": "slovakia",
    "slovenian": "slovenia", "slovenia": "slovenia",
    "spanish": "spain", "spain": "spain", "espanola": "spain",
    "swedish": "sweden", "sweden": "sweden",
    "norwegian": "norway", "norway": "norway",
    "icelandic": "iceland", "iceland": "iceland",
    "liechtenstein": "liechtenstein",
    "swiss": "switzerland", "switzerland": "switzerland", "schweizer": "switzerland",
    "british": "united kingdom", "britain": "united kingdom",
    "great britain": "united kingdom", "united kingdom": "united kingdom",
    "uk": "united kingdom",
    "american": "united states", "united states": "united states",
    "united states of america": "united states", "usa": "united states",
    "u s": "united states", "us": "united states",
    "canadian": "canada", "canada": "canada",
    "australian": "australia", "australia": "australia",
    "new zealand": "new zealand",
    "indian": "india", "india": "india",
    "ukrainian": "ukraine", "ukraine": "ukraine",
    "serbian": "serbia", "serbia": "serbia",
    "albanian": "albania", "albania": "albania",
}

_EU_MEMBERS: frozenset[str] = frozenset({
    "austria", "belgium", "bulgaria", "croatia", "cyprus", "czechia", "denmark",
    "estonia", "finland", "france", "germany", "greece", "hungary", "ireland",
    "italy", "latvia", "lithuania", "luxembourg", "malta", "netherlands",
    "poland", "portugal", "romania", "slovakia", "slovenia", "spain", "sweden",
})

_EEA_MEMBERS: frozenset[str] = _EU_MEMBERS | {"norway", "iceland", "liechtenstein"}

#: Supranational requirements are met by membership, not by spelling: "EU
#: citizenship" is satisfied by an Irish passport and never by a Turkish one.
_CITIZENSHIP_GROUPS: dict[str, frozenset[str]] = {
    "eu": _EU_MEMBERS,
    "e u": _EU_MEMBERS,
    "european union": _EU_MEMBERS,
    "european": _EU_MEMBERS,
    "eea": _EEA_MEMBERS,
    "eu eea": _EEA_MEMBERS,
    # Turkish forms write the union as AB ("Avrupa Birliği").
    "ab": _EU_MEMBERS,
    "avrupa birligi": _EU_MEMBERS,
    "efta": frozenset({"norway", "iceland", "liechtenstein", "switzerland"}),
    "schengen": _EEA_MEMBERS | {"switzerland"},
}

#: The nouns that turn a country word into a claim about the person. A country
#: standing alone ("Where do you live?") is not one.
_STATUS_NOUNS: frozenset[str] = frozenset({
    "citizen", "citizens", "citizenship", "citizenships",
    "national", "nationals", "nationality", "nationalities",
    "passport", "passports",
    # The same nouns in the languages these forms are written in.
    "staatsburgerschaft", "staatsangehorigkeit", "staatsburger", "staatsangehoriger",
    "reisepass", "nationalite", "ressortissant", "ressortissante", "passeport",
    "nationaliteit", "staatsburgerschap", "paspoort", "ciudadania", "ciudadano",
    "nacionalidad", "pasaporte", "cittadinanza", "cittadino", "nazionalita",
    "passaporto", "vatandas", "vatandasi", "vatandaslik", "vatandasligi",
    "pasaport", "obywatelstwo", "medborgarskap", "statsborgerskap",
    # "EU-Bürger" / "Unionsbürgerin" / "EU-burger" is the word these forms
    # actually use, and it is a status noun exactly like "citizen".
    "burger", "burgerin", "burgern", "unionsburger", "unionsburgerin",
    "staatsburgerin", "eu burger",
})

#: Words that may stand between the nationality and its noun without changing
#: the claim ("citizen of the EU", "a valid German passport").
_CLAIM_FILLERS: frozenset[str] = frozenset({
    "a", "an", "the", "of", "or", "and", "from", "in", "is", "are", "be", "been",
    "valid", "current", "your", "my", "their", "his", "her", "its", "this",
    "that", "with", "hold", "holds", "holding", "have", "has", "having",
    "either", "both", "full", "eine", "einen", "der", "die", "das", "ein",
    "gultige", "gultigen", "een", "geldig", "geldige", "un", "une", "le", "la",
})


def _country_key(value: str) -> str:
    """Normalize a country/nationality word to the key both tables use."""
    probe = normalize_text(value)
    if not probe:
        return ""
    return _NATIONALITY_WORDS.get(probe, probe)


def _claim_key(phrase: str) -> str:
    """The country or group this word names, or "" when it names neither."""
    if phrase in _CITIZENSHIP_GROUPS:
        return phrase
    return _NATIONALITY_WORDS.get(phrase, "")


def required_citizenship_tokens(text: str) -> set[str]:
    """Citizenships the sentence requires, as country or group keys.

    Empty when the sentence names no status ("Do you have a valid passport?"
    asserts no nationality) or names one without a nationality ("What is your
    country of citizenship?" asks for a country, it does not claim one).
    """
    probe = normalize_text(text)
    if not probe:
        return set()
    tokens = probe.split()
    found: set[str] = set()
    for index, token in enumerate(tokens):
        if token not in _STATUS_NOUNS:
            continue
        # Four meaningful words either side. Counting raw positions instead
        # let "a", "or" and "of" eat the window: "citizen or permanent
        # resident of the United States" lost its own country.
        carriers = [i for i, word in enumerate(tokens) if word not in _CLAIM_FILLERS]
        window = [i for i in carriers if i < index][-4:] + [i for i in carriers if i > index][:5]
        for position in window:
            word = tokens[position]
            key = _claim_key(word)
            if not key and position + 1 < len(tokens):
                key = _claim_key(f"{word} {tokens[position + 1]}")
            if not key:
                continue
            if _negated_before(tokens, min(position, index)):
                continue
            found.add(key)
    return found


def citizenship_meets_requirement(required: set[str], citizenship: str) -> bool:
    """True only when the applicant's own citizenship satisfies the sentence."""
    own = _country_key(citizenship)
    if not own or not required:
        return False
    for token in required:
        members = _CITIZENSHIP_GROUPS.get(token)
        if members is not None:
            if own in members:
                return True
        elif token == own:
            return True
    return False


#: "Do you meet it / hold it / are you one" -- the shapes that ask the
#: applicant to affirm a status rather than to name a country.
_CITIZENSHIP_CONFIRM_SHAPES: tuple[str, ...] = (
    "do you meet", "meet this requirement", "meet the requirement",
    "meet these requirements", "meet the above", "do you fulfil", "do you fulfill",
    "fulfil this requirement", "fulfill this requirement", "do you qualify",
    "does this apply", "applies to you", "can you confirm", "please confirm",
    "i confirm", "confirm that", "do you have", "do you hold", "do you possess",
    "do you own", "are you a", "are you an", "are you currently", "i am a",
    "i am an", "i have", "i hold", "are you legally", "is required",
    "required for this", "this role requires", "the role requires",
    "this position requires", "must be a", "must be an", "must hold",
    "erfullen sie", "erfullst du", "besitzen sie", "haben sie", "sind sie",
    "verfugen sie", "vorausgesetzt", "erforderlich",
    "beschikt u", "heeft u", "bent u", "avez vous", "etes vous",
    "sahip misiniz", "vatandasi misiniz", "misiniz", "musunuz",
)

#: The opposite question: a chooser that wants the name of a country.
_CITIZENSHIP_NAMING_SHAPES: tuple[str, ...] = (
    "what is your", "which country", "select your", "please select your",
    "country of citizenship", "country of residence", "specify your",
    "list your", "enter your", "state your", "choose your",
    # "Which ... do you hold?" names; "besitzen Sie" alone confirms.
    "which", "welche", "welcher", "welches", "welke", "quelle", "quelles",
    "quel", "cual", "cuales", "quale", "quali", "hangi",
)


def asks_citizenship_requirement(text: str) -> bool:
    """True for a yes/no question whose Yes asserts a named citizenship."""
    probe = normalize_text(text)
    if not required_citizenship_tokens(probe):
        return False
    if _contains_any(probe, _CITIZENSHIP_NAMING_SHAPES):
        return False
    return _contains_any(probe, _CITIZENSHIP_CONFIRM_SHAPES)


_AFFIRMATIVE_OPENERS: frozenset[str] = frozenset({
    "yes", "yeah", "yep", "true", "confirmed", "confirm", "agree", "agreed",
    "ja", "jawohl", "evet", "oui", "si", "sim", "da", "tak", "ano", "kylla",
    "jah", "igen",
})


def is_affirmative_answer(value: str) -> bool:
    """True when this answer says Yes to whatever the question asserted."""
    probe = normalize_text(value)
    if not probe:
        return False
    if probe in {"checked", "check", "1", "on"}:
        return True
    return probe.split()[0] in _AFFIRMATIVE_OPENERS


def answer_claims_unheld_citizenship(
    label: str, context: str, value: str, *, citizenship: str,
) -> bool:
    """Would writing this answer here claim a citizenship the applicant does not hold?

    The last gate before a browser control, so it is deliberately blind to
    intent, provider and confidence: the Yes is read against the sentence it
    would be attached to, whoever produced it.
    """
    if not str(value or "").strip():
        return False
    if _claims_free_movement(value):
        return True
    # THE ROW ITSELF NAMES A CITIZENSHIP. People First Bank's "Please select
    # your residency status:" carries no status words in the label; the model
    # picked "Australian Citizen" and nothing stopped it (2026-10-20).
    said = normalize_text(value)
    if re.search(r"\bcitizen(?:ship)?\b|\bnational\b|\bpassport holder\b", said) and not re.search(
            r"\b(?:not|non|no|none|neither|other than|without|outside|utanfor|ausserhalb|hors|fuera|buiten)\b", said):
        named = required_citizenship_tokens(value)
        if named and not citizenship_meets_requirement(named, citizenship):
            return True
    if not is_affirmative_answer(value):
        return False
    # "Are you a third-country national (out of European Union)?" -> Yes says
    # the applicant is NOT an EU citizen; the EU named in it is what the applicant lacks (Luxair).
    if re.search(
        r"\b(?:third country|third state|non eu|non eea|non european|out of (?:the )?(?:eu|eea|europe\w*)"
        r"|outside (?:of )?(?:the )?(?:eu|eea|europe\w*)"
        # "Do you have citizenship outside of the US or Canada?" (Censys, 2026-12-28).
        r"|(?:citizen\w*|nationalit\w*|passports?) (?:\w+ ){0,3}outside (?:of )?(?:the )?(?:us|u s|usa|united states|uk|united kingdom|canada))\b",
        normalize_text(label),
    ):
        return False
    # "DO YOU REQUIRE A VISA OR WORK PERMIT?" -> YES SAYS HE NEEDS ONE. Voyado's
    # label goes on "... you must either be an EU citizen or hold a permanent
    # work permit"; the true Yes was refused as a citizenship claim and two
    # jobs stopped (2026-12-03). Only the sentence that asks is read.
    asked = re.split(r"\?", str(label or ""))[0]
    if re.search(
        r"\b(?:do|will|would) you\b.{0,60}\b(?:require|need)\b.{0,60}\b(?:visa|permit|sponsor\w*)\b",
        normalize_text(asked),
    ) and not re.search(r"\b(?:citizen\w*|passport|without)\b", normalize_text(asked)):
        return False
    own_required = required_citizenship_tokens(label)
    if own_required and not citizenship_meets_requirement(own_required, citizenship):
        return True
    # The requirement is regularly a paragraph above the control, leaving the
    # control itself labelled "Do you meet this requirement?". Context may
    # answer for it only when the question has that shape -- otherwise a
    # neighbouring citizenship question would veto an unrelated Yes.
    # The shape must be the control's OWN: Personio's page-wide context held
    # "(erforderlich)" markers and an EU-citizen option row, and vetoed the
    # Ja on "Verfuegbar fuer mehr als 50% der Arbeitszeit in Muenchen?".
    if not _contains_any(normalize_text(label), _CITIZENSHIP_CONFIRM_SHAPES):
        return False
    # "DO YOU HAVE ..." POINTS BACK ONLY WHEN IT NAMES NOTHING OF ITS OWN.
    # LiveEO's "Do you have in-depth knowledge of AWS services" borrowed the
    # citizenship line of another question on the page, and the true Yes was
    # refused until the job was dropped (2026-12-07).
    if not re.search(
        r"\b(?:requirement\w*|this|these|that|it|above|following|qualify|apply|applies|confirm\w*|citizen\w*|"
        r"passport\w*|national\w*|status|permit\w*|visa\w*|right\w*|authori\w*|eligib\w*|legal\w*|"
        r"voraussetz\w*|anforder\w*|erford\w*|vorausgesetzt|dies\w*|staats\w*|pass|"
        r"dit|deze|eis\w*|exigenc\w*|ces?|cette|sart\w*|bu|vatandas\w*|pasaport\w*)\b",
        normalize_text(label),
    ):
        return False
    both = f"{label} {str(context or '')[:600]}"
    context_required = required_citizenship_tokens(both)
    if not context_required or citizenship_meets_requirement(context_required, citizenship):
        return False
    return asks_citizenship_requirement(both)


_PERMIT_NEED_VERBS: tuple[str, ...] = (
    "require", "requires", "will you require", "do you require",
    "need", "needs", "do you need", "will you need",
    "benotigen", "benötigen", "brauchen", "nodig", "besoin",
    "gerekiyor", "ihtiyac", "ihtiyaç",
)


_PERMIT_NOUNS: tuple[str, ...] = (
    "work permit", "work visa", "residence permit", "visa",
    "sponsorship", "work authorization", "work authorisation",
    "authorization to work", "authorisation to work", "permission to work",
    "arbeitserlaubnis", "werkvergunning", "calisma izni", "çalışma izni",
    # The sponsored thing, named in the form's own language. The French
    # "parrainage" question above was read as a country question.
    "parrainage", "patrocinio", "sponsorizzazione", "sponsoring",
    "visto", "visum", "viisumi", "wizy", "vize", "sponsorluk", "sponsorlugu",
    "permis de travail", "permiso de trabajo", "permesso di lavoro",
    "aufenthaltstitel", "verblijfsvergunning",
)


#: "Do you HOLD the right to work here" -- one list for the own-label pass and
#: the context pass. Each carried its own copy and neither had "authorization
#: to work", so NAGA's "Do you have current authorization to work in the
#: location where this role is based?" reached the model, which said Yes.
_WORK_AUTH_PHRASES: tuple[str, ...] = (
    "legally authorized to work", "legally authorised to work",
    "authorized to work", "authorised to work", "eligible to work",
    "authorization to work", "authorisation to work", "eligibility to work",
    "permission to work", "permitted to work", "legally allowed to work",
    "allowed to work in", "legally work", "work legally",
    "authorized for employment", "authorised for employment", "employment authorization",
    "right to work", "work permit", "work authorization", "work authorisation",
    "wettelijk bevoegd", "arbeitserlaubnis", "arbeitsberechtigung",
    # North American wordings. An American or Canadian form rarely says
    # "authorized to work" -- it asks whether you are entitled to work, or
    # whether you are a citizen or permanent resident. Both are the same
    # question, and both are answered No from the same policy fact.
    "legally entitled to work", "entitled to work", "entitlement to work", "legal right to work",
    "lawfully authorized to work", "legally able to work",
    "permanent resident", "citizen or permanent resident",
    # THE SAME QUESTION IN THE LANGUAGE THE FORM IS WRITTEN IN.
    #
    # A live French Workday page asked "Etes-vous legalement autorise a
    # travailler dans ce pays ?" and none of the phrases above matched, so the
    # lexicon answered it from the word "pays" and it became a country
    # question. The applicant declared themselves authorised to work in France.
    "autorise a travailler", "autorisee a travailler", "legalement autorise",
    "droit de travailler", "permis de travail", "habilite a travailler",
    "autorizado a trabajar", "autorizada a trabajar", "autorizacion para trabajar",
    "permiso de trabajo", "legalmente autorizado",
    "autorizzato a lavorare", "autorizzata a lavorare", "permesso di lavoro",
    "legalmente autorizzato",
    "autorizado a trabalhar", "autorizacao de trabalho",
    "bevoegd om te werken", "gerechtigd om te werken", "mag u werken",
    "arbeidsvergunning", "werkvergunning",
    "berechtigt zu arbeiten", "arbeitsberechtigt", "arbeitsgenehmigung",
    "calisma iznine sahip", "calisma izniniz var",
)

#: The same claim with an adverb between noun and verb: "authorized currently
#: to work", "eligible without restriction to work".
_WORK_AUTH_RX = re.compile(
    r"\b(?:authori[sz]ed|authori[sz]ation|eligible|eligibility|entitled|permitted)"
    r"(?:\s+(?:currently|presently|now|already|legally|lawfully|fully|still"
    r"|without restriction|unrestricted))+\s+(?:to work|to be employed|for employment)\b"
)


def _asks_work_authorization(text: str) -> bool:
    probe = normalize_text(text)
    if not probe:
        return False
    return (
        any(normalize_text(phrase) in probe for phrase in _WORK_AUTH_PHRASES)
        or bool(_WORK_AUTH_RX.search(probe))
    )


def _asks_whether_a_permit_is_needed(text: str) -> bool:
    """True for "do you NEED a permit", false for "do you HOLD one"."""
    probe = normalize_text(text)
    if not probe:
        return False
    return (
        any(normalize_text(verb) in probe for verb in _PERMIT_NEED_VERBS)
        and any(normalize_text(noun) in probe for noun in _PERMIT_NOUNS)
    )


#: "Are you eligible to work in Canada WITHOUT sponsorship?" asks whether the
#: applicant already holds the right to work, and Yes claims it. The sentence
#: names the sponsorship noun (often a need verb too: "without requiring visa
#: sponsorship"), so the sponsorship rule owned it and wrote that rule's Yes --
#: Kyndryl and Moneris (Canada) forms said the applicant needs no sponsorship.
_WITHOUT_PERMIT_RX = re.compile(
    r"\b(?:without|with no|not requiring|no need (?:for|of))(?: \w+){0,4}? "
    r"(?:sponsor\w*|visa|work permit|immigration)\b"
)


def asks_work_without_sponsorship(text: str) -> bool:
    """True for "can you work here without sponsorship" (a right-to-work claim)."""
    probe = normalize_text(text)
    if not probe or not _WITHOUT_PERMIT_RX.search(probe):
        return False
    # "Will you require sponsorship? (If you can work without it, say No)"
    # still asks the need: read what is left once the phrase is gone.
    return not _asks_whether_a_permit_is_needed(_WITHOUT_PERMIT_RX.sub(" ", probe))


# Canada's employment-equity survey (and its French twin) names groups the
# American EEO words never say. These words also turn up in professional
# questions ("experience with Indigenous communities", "supporting LGBTQ+
# youth"), so they count only when the label asks who the applicant IS.
_EQUITY_GROUP_WORDS = (
    "indigenous", "aboriginal", "first nation", "metis", "inuit", "autochtone",
    "visible minorit", "racialized", "racialised", "minorite visible",
    "racial", "ethnic", "lgbt", "transgender", "cisgender", "two spirit",
    "marital status", "civil status", "familienstand", "etat civil",
    "medeni hal", "orientation sexuelle", "identite de genre", "pronom",
    "sexe", "handicap", "a woman", "population group", "hispanic", "latino",
)
_SELF_IDENTITY_RX = re.compile(
    r"\b(?:identify|identifies|self identif\w*|member of|consider yourself"
    r"|describes? (?:you|yourself|your)|vous identifiez|etes vous|appartenez"
    r"|faites vous partie|population group"
    # "Are you comfortable supporting 2SLGBTQIA+ clients?" is not about the
    # applicant: only an article or "a member of" may sit between the words.
    r"|are you (?:an? )?(?:member of (?:the |an? )?)?(?:indigenous|aboriginal"
    r"|first nation|metis|inuit|transgender|cisgender|lgbt\S*|2slgbt\S*"
    r"|racialized|racialised|visible|woman|person with|hispanic|latino))\b"
)


def asks_self_identification(label: str) -> bool:
    """An equity self-identification question, read from its own words."""
    own = normalize_text(label)
    if not own or not any(word in own for word in _EQUITY_GROUP_WORDS):
        return False
    return len(own) <= 40 or bool(_SELF_IDENTITY_RX.search(own))


def _legal_claim_intent(text: str, context: str = "") -> str:
    """The intent of a standing question, read structurally. "" when none.

    Citizenship stays with ``asks_citizenship_requirement`` above: it knows
    demonyms and groups, and it has already had its turn when this runs.
    """
    from .legal_claim import CITIZENSHIP, claim_intent, read_legal_claim

    # THE RAW LABEL, NOT ITS NORMALIZED FORM: normalize_text drops the "?"
    # that tells the reader which sentence is asked. Moneris' preamble
    # "...are eligible for employment with Moneris... Do you have family
    # members working at Moneris?" read as a work-authorization question.
    claim = read_legal_claim(text, context)
    if claim is None or claim.topic == CITIZENSHIP:
        return ""
    return claim_intent(claim)


def _own_high_confidence_intent(label: str, kind: str = "", options: list[str] | None = None) -> str:
    """Return intent from the current field's own wording before nearby context.

    Real ATS wrappers frequently include the previous/next question text in a
    field's ``context_text``.  Context is useful only for genuinely ambiguous
    controls; it must never override an explicit current-field label.
    """
    own = _strip_required_decoration(normalize_text(label))
    profile = _own_profile_intent(label, kind)
    if profile:
        return profile

    def has(*needles: str) -> bool:
        # Word-start, like semantic_base._contains_any: "race" is not "wspolpracy".
        return _contains_any(own, needles)

    # "DO YOU HAVE ANY CONCERNS WITH X?" ASKS ABOUT THE OBJECTION, NOT ABOUT X.
    # The words inside the question -- an on-site schedule, a federal
    # background investigation -- otherwise carry the classification and get
    # answered as if the question had asked about them. Both were answered
    # "Yes" on the Devis form: the applicant objecting to the job's own terms.
    if has(
        "any concerns", "have concerns", "any objection", "any objections",
        "any issues with", "any problem with", "any problems with",
        "any hesitation", "any reservations",
    ):
        return "NO_CONCERNS"

    if has("country of citizenship below", "specify your country of citizenship", "citizenship country below", "other citizenship country"):
        return "CITIZENSHIP_COUNTRY_DETAIL"
    # "Welche Nationalitäten besitzen Sie?" names nationalities; as a long
    # label it never reached the short-label rule and went to the model,
    # which left the list empty (Frequentis, 5.8 s).
    if has("nationality", "nationalities", "nationalitat", "nationalitaten", "nationaliteit",
           "nationalite", "staatsangehorigkeit", "staatsangehorigkeiten") and _contains_any(
        own, _CITIZENSHIP_NAMING_SHAPES,
    ):
        return "NATIONALITY"
    if has("specify your country", "country of residence below", "please specify your country", "other country") or (
        has("if you selected other", "if selected other", "if other") and not _OTHER_OBJECT_RX.search(own)
    ):
        return "RESIDENCE_COUNTRY_DETAIL"
    # A NAMED CITIZENSHIP IS NOT THE SPONSORSHIP QUESTION.
    #
    # "This role requires EU/German citizenship (a work or residence permit
    # does not qualify). Do you meet this requirement?" carries a permit noun
    # and a requirement verb, so the sponsorship rule below claimed it and
    # answered its Yes. Yes there means an EU passport. Read first.
    if asks_citizenship_requirement(own):
        return "CITIZENSHIP_REQUIREMENT"
    # ONE READER FOR EVERY STANDING QUESTION (legal_claim). The phrase lists
    # below only recognise wordings somebody has already met; this reads the
    # sentence's shape, so "legally authorized ... to work and live in
    # Portugal" and "Beschikt u over een werkvergunning" are the same question.
    legal = _legal_claim_intent(str(label or ""))
    if legal:
        return legal
    if asks_work_without_sponsorship(own):
        return "WORK_AUTHORIZATION"
    if _asks_whether_a_permit_is_needed(own):
        return "VISA_SPONSORSHIP"
    if has("citizenship employment eligibility", "employment eligibility",
           "citizenship work eligibility", "work eligibility status"):
        return "WORK_AUTHORIZATION"
    if _asks_work_authorization(own) and not has("sponsor", "visa sponsorship", "sponsorship"):
        return "WORK_AUTHORIZATION"
    if has("visa sponsorship", "require sponsorship", "need sponsorship", "sponsorship", "work visa", "employer sponsorship", "visa support", "sponsor you"):
        return "VISA_SPONSORSHIP"
    if has("retain your data", "keep your data", "future opportunities", "future roles", "future vacancies", "this or other opportunities", "about other opportunities", "talent pool", "candidate pool", "for 12 months", "up to 12 months", "bewaren voor toekomstige", "toekomstige vacatures"):
        return "FUTURE_OPPORTUNITIES_CONSENT"
    if has(
        "marketing", "newsletter", "mailing list", "promotional", "promotions",
        "commercial email", "offers and news", "product updates",
        "marketing communications", "nieuwsbrief", "promotionele",
        "nieuws en updates", "summits en kennisevenementen",
        "werbliche informationen",
    ) or re.search(r"(?<![a-z])werb(?:ung|e)\b", own):
        # "werbung" is a WORD here: as a substring it lives inside every
        # "Bewerbung", and "Bewerbungsquelle" became a marketing opt-out.
        return "MARKETING_CONSENT"
    # "... you agree to receive SMS/text messages from <employer> ... see our
    # Privacy Policy" is an offer of messages, not the privacy statement: it
    # was sent Yes (2026-12-26).
    if re.search(r"\breceiv(?:e|ing)\b.{0,40}\b(?:sms|text messages?|mms)\b", own):
        return "MARKETING_CONSENT"
    if has("privacy policy", "privacy notice", "terms and conditions", "terms conditions", "terms of use", "nutzungsbedingungen", "conditions generales", "conditions d utilisation", "data processing", "processing my personal data", "candidate privacy", "application privacy", "agree to the privacy", "consent to processing", "privacy beleid", "privacyverklaring", "datenschutzerklarung", "datenschutzerklärung", "verarbeitung meiner personenbezogenen daten", "kvkk", "kisisel verilerin", "kişisel verilerin", "aviso de privacidade", "politica de privacidade", "aviso de privacidad", "politica de privacidad", "proteccion de datos", "protecao de dados", "informativa sulla privacy", "informativa privacy", "politique de confidentialite", "protection des donnees", "polityka prywatnosci", "ochrana osobnich udaju", "adatvedelmi") and not has("marketing", "newsletter", "future opportunities", "talent pool"):
        return "APPLICATION_PRIVACY_CONSENT"
    if has(
        "disability", "disabled", "medical condition", "health condition", "health information",
        "criminal record", "criminal history", "conviction", "convicted",
        "felony", "misdemeanor", "misdemeanour", "adli sicil", "saglik", "sağlık",
        "ethnicity", "race", "religion", "sexual orientation", "veteran status",
        "government official", "politically exposed", "referred from a government official",
        "related to or in a relationship with anyone who works", "family member close friend",
    ):
        return "SENSITIVE_MANUAL"
    if has("gender", "race", "ethnicity", "veteran", "disability status", "voluntary self identification", "self-identification", "demographic", "sex", "pronoun", "self identify", "hispanic or latino", "aboriginal", "torres strait") or asks_self_identification(own):
        return "VOLUNTARY_DEMOGRAPHICS"
    if has(
        "vocational training in information technology", "vocational training in it",
        "training in information technology", "it education", "education in it",
        "information technology education", "computer science education",
        "computer engineering education", "it qualification", "information technology qualification",
        "degree in information technology", "degree in computer science", "degree in computer engineering",
        "relevant it education", "technical education in it",
    ):
        return "IT_EDUCATION_TRAINING"
    # Education editors frequently use one-word labels. These are explicit
    # profile facts and must not be sent to an LLM merely because the ATS
    # mounted them as a custom combobox.
    # "If other, enter School/Institution Name:" is the same fact typed in:
    # SuccessFactors' school list for Türkiye holds only "Other (Provide Name
    # in Next Field)", and the name box under it went unanswered.
    core = re.sub(
        r"^(?:if (?:you selected |you chose )?other,?\s*)?(?:please\s+)?(?:enter|specify|provide|type|write)?\s*(?:the\s+|your\s+)?",
        "", own,
    ).replace("/", " ").strip(" :*")
    core = re.sub(r"\s+", " ", core)
    if own in {
        "school", "school university", "university", "college",
        "educational institution", "institution name", "school name",
        # BambooHR "College/University" took the degree from its neighbour.
        "college university", "university college", "college or university",
        "university or college",
    } or core in {
        "school institution name", "school institution", "institution name", "school name",
        "name of school", "name of institution", "university name", "school university name",
    } or (has("university or school", "school or university") and not re.search(
        r"^\W*(?:\d+\W+)?(?:have|has|did|do|are|were|was)\s+you\b|\b(?:olympiad|competition|participat|award|prize)", own)):
        return "EDUCATION_SCHOOL"
    if has("degree name", "name of degree", "degree programme", "degree program"):
        return "EDUCATION_DEGREE_NAME"
    if own in {
        "degree", "degree type", "qualification", "academic degree",
        "education degree", "level of degree",
    } or has("degree level", "level of degree"):
        return "HIGHEST_EDUCATION"
    if own in {
        "discipline", "major", "field of study", "study field",
        "education field", "subject", "specialization", "specialisation",
    } or core in {"area of study", "field of study", "major", "discipline", "study field"}:
        return "EDUCATION_DISCIPLINE"
    if has("highest education obtained", "highest level of education", "highest education", "education level", "highest degree", "highest qualification", "highest completed education", "highest education completed", "completed education", "hochster abschluss", "höchster abschluss", "en yuksek egitim", "en yüksek eğitim"):
        return "HIGHEST_EDUCATION"
    language_named = re.search(
        r"\b(english|german|deutsch|french|francais|dutch|nederlands|spanish|espanol|italian|italiano|portuguese|portugues|polish|polski|russian|ukrainian|czech|cesky|slovak|slovenian|croatian|serbian|bosnian|bulgarian|romanian|hungarian|magyar|greek|swedish|svenska|norwegian|danish|dansk|finnish|suomi|estonian|latvian|lithuanian|turkish|turkce|arabic|albanian|macedonian|maltese|irish|icelandic|catalan|basque|flemish)\b",
        own,
    )
    language_ability = has(
        "fluent", "fluency", "comfortably", "comfortable speaking",
        "do you speak", "can you speak", "communicate in",
        "professional proficiency", "working proficiency",
        # A CEFR question ("... proficiency at C1 level or higher?")
        # is a language question too. Without these it fell through
        # to the collection resolver, which answered a Yes/No control
        # with "Professional working proficiency" - a value the
        # widget could never commit.
        "proficiency", "language level", "level of", "sprachniveau",
        "niveau de langue", "nivel de idioma", "livello di",
        "dil seviyesi", "taalniveau", "c1", "c2", "b2",
    )
    if language_named and language_ability:
        return "LANGUAGE_FLUENCY"
    if has("how soon can you start") and has("in days", "days"):
        return "START_DELAY_DAYS"
    if has("hours per week", "weekly hours", "hours are you available", "availability per week")             and not has("salary", "gross", "compensation", "wage", "gehalt", "remuneration"):
        return "WEEKLY_AVAILABILITY_HOURS"
    if has("specific role and background", "role and background", "professional background", "briefly describe your background"):
        return "ROLE_BACKGROUND_SUMMARY"
    if "google sheets" in own and has("daily work", "specifically use", "what do you use"):
        return "GOOGLE_SHEETS_USAGE"
    if "google slides" in own and has("daily work", "specifically use", "what do you use"):
        return "GOOGLE_SLIDES_USAGE"
    if "google docs" in own and has("daily work", "specifically use", "what do you use"):
        return "GOOGLE_DOCS_USAGE"
    if has("when can you start", "start date", "date available", "available date", "available to start", "available from", "availability", "earliest start", "start availability", "wanneer kun je beginnen", "eintrittstermin") or _START_WHEN_RX.search(own):
        return "START_AVAILABILITY"
    # A "TITLE" IS FOUR DIFFERENT QUESTIONS AND THE OPTIONS SAY WHICH.
    #
    # Mr/Mrs is a form of address, DI/Mag./BSc/PhD is an academic degree,
    # "Senior Engineer" is a job, and a free-text box beside First Name is the
    # honorific again. The SALUTATION rule below matches on wording -- "Titel",
    # "Titolo", "Titre" -- so a German tenant offering academic titles under
    # exactly that word would be answered "Herr", find no such option and be
    # left empty. A recognisable degree list wins over any of those words.
    if looks_like_degree_options(options) and not looks_like_salutation_options(options):
        return "ACADEMIC_DEGREE_TITLE"

    # V110 SALUTATION. Measured: "Title", "Salutation", "Anrede", "Titolo",
    # "Titre", "Aanhef" and "Unvan" ALL returned UNKNOWN, so a required
    # "Titolo*" dropdown got action=skip_optional and was left empty. The
    # profile already carries `honorific` and utils already knows how to map
    # Mr/Sig./Herr onto whatever the widget offers - nothing routed to it.
    #
    # "Title" alone is ambiguous (job title), so it only counts when the
    # options look like forms of address. German "Titel" beside "Anrede" is
    # the ACADEMIC title (Dr., Prof.): as a bare substring here it typed "Mr"
    # into Diehl's free-text Titel box. It is salutation only with forms of
    # address for options (the rule just below).
    if has(
            "salutation", "how should we address you", "form of address",
            "anrede", "titolo", "titre de civilite", "civilite",
            "tratamiento", "aanhef", "hitap", "unvan",
        ):
        return "SALUTATION"
    if own in {"title", "titel", "titolo", "titre"} and _looks_like_salutation_options(options):
        return "SALUTATION"
    if has("valid passport", "passport valid", "hold a passport", "have a passport", "passport number", "pasaport", "reisepass", "passeport", "passaporto", "pasaporte"):
        return "PASSPORT"
    if has("driver license", "driver's license", "drivers license", "drivers licence", "driver's licence", "g license", "g licence", "g2 license", "class 5 licen", "class 5 driver", "driver licence", "driving licence", "driving license", "driving permit", "fuhrerschein", "führerschein", "rijbewijs", "ehliyet"):
        return "DRIVER_LICENSE"
    if not re.search(r"\b(?:person|someone|anyone|relative|family member)\b[^?]{0,60}\b(?:employed|works? (?:for|at)|working (?:for|at))\b", own) and has("remote work", "work remotely", "hybrid work", "on-site", "on site", "onsite", "present on site", "be present on site", "work from office", "days per week in our office", "office days", "five days a week"):
        return "WORK_MODE"
    if has(
        "years of experience", "years experience", "how many years",
        "experience with", "experience using", "relevant work experience",
        "relevant experience", "jahr erfahrung", "jahre erfahrung",
        "anni totali di esperienza", "anni di esperienza",
        "esperienza professionale totale", "esperienza lavorativa totale",
    ) or re.search(r"\b(?:at least|minimum(?: of)?)?\s*\d+(?:[.,]\d+)?\+?\s*years?\b.*\bexperience\b", own):
        return "EXPERIENCE_YEARS"
    if own in {"language", "language name", "spoken language", "language spoken", "sprache", "taal"}:
        return "LANGUAGE_NAME"
    if has("english level", "english proficiency", "german level", "german proficiency", "language proficiency", "proficiency level", "language level", "language skills", "sprachkenntnisse"):
        return "LANGUAGE_PROFICIENCY"
    if has(
        "employee refer you", "employee referred you", "referred by an employee",
        "referred you by an employee", "were you referred by", "employee referral",
        "did an employee refer", "did a company employee refer",
    ):
        return "EMPLOYEE_REFERRAL"
    if has(
        "how were you referred", "how did you hear", "where did you hear", "how did you first hear", "where did you first hear", "source of application",
        "how did you find this job", "how did you find out about this job",
        "how did you find out about this vacancy",
        "how did you find out about this position",
        "how did you find out about this opportunity",
        "how did you first find out", "where did you find this vacancy",
        "learn about this job", "referral source", "vacancy source",
        # The Greenhouse wording matched none of the spellings above, so the
        # one question whose answer is always known - the applicant arrived
        # from LinkedIn - was handed to a model instead of the policy.
        "where did you learn of", "where did you learn about",
        "where did you hear about", "how did you learn of",
        "how did you learn about", "how did you come across",
        "how did you find us", "how did you find out about", "where did you find",
        # SuccessFactors/KUKA: "How did you become aware of this position?"
        "become aware of this", "became aware of this", "how did you become aware",
        "comment avez-vous entendu", "comment avez-vous connu",
        "como nos conociste", "donde encontraste esta oferta",
        "hoe heb je ons gevonden", "hoe hoorde je over",
        "onde encontrou esta vaga", "bizi nereden duydunuz",
        "nereden haberdar oldunuz", "ilani nereden buldunuz",
        "skad dowiedziales sie", "jak jste se o nas dozvedeli",
        "job source", "application source", "come hai saputo",
        "come sei venuto a conoscenza", "fonte candidatura",
        "wo sind sie auf unsere stelle aufmerksam geworden",
        "wie haben sie von dieser stelle erfahren",
        "wie sind sie auf uns aufmerksam geworden",
        "wo haben sie diese stellenanzeige gefunden",
    ):
        return "REFERRAL_SOURCE"
    if has(
        "area of interest", "career area", "career field", "field of interest",
        "functional area", "job family", "business area",
        "area it professionale", "area professionale it",
        "settore professionale", "area professionale",
    ):
        return "AREA_OF_INTEREST"
    if has("non compete", "non-compete", "noncompete", "no-compete", "no compete", "non-competition",
           "non competition", "wettbewerbsverbot", "konkurrenzklausel", "non concorrenza", "non-concurrence",
           "restrictive covenant", "employment agreement with another employer"):
        return "NON_COMPETE"
    if has(
        "are you currently an employee", "currently an employee of",
        "are you an employee of", "current employee of",
        "are you currently a r&d employee", "are you currently a r d employee",
        "internal candidate", "internal applicant", "currently employed by", "currently employed at",
        "currently work for", "currently working for",
    ):
        return "CURRENT_TARGET_EMPLOYEE"
    # "Experience managing employee identity, access and accounts" is a skill (OpenSesame got "None", 2026-12-28).
    if refers_to_prior_employment(own) and not re.search(
            r"\bexperience\b.{0,60}\b(?:manag|administ|support|provision|onboard)\w*\b.{0,20}\bemployees?\b", own):
        return "FORMER_EMPLOYEE_DETAIL"
    if asks_former_employee(own):
        return "FORMER_EMPLOYEE"
    if has("country where you currently reside", "country do you currently reside", "country of residence", "residence country", "currently based in which country", "current country", "woonland", "land van verblijf"):
        return "RESIDENCE_COUNTRY"
    if has("country of citizenship", "citizenship country", "country citizenship", "citizen of which country", "staatsburgerschaft", "staatsbürgerschaft"):
        return "CITIZENSHIP_COUNTRY"
    if own in {"nationality", "nationaliteit", "nationalite", "nationalität"}:
        return "NATIONALITY"
    if has("phone country", "country code", "dial code", "calling code", "phone code"):
        return "PHONE_COUNTRY_CODE"
    # "COMMUTE OR RELOCATE" IS A RELOCATION QUESTION: either path is a Yes.
    # Read as today's commute from Istanbul it answered No (Red Bull Austria).
    if has("commutable distance", "commuting distance", "within commute", "commute to", "able to commute", "can you commute") \
            and not has("relocat", "umzuziehen", "umziehen", "umzug", "trasferir", "verhuiz", "demenag"):
        return "COMMUTABLE_DISTANCE"
    # "DO YOU RESIDE WITHIN 50KM OF A LONG VIEW OFFICE?" is the same fact:
    # where the applicant lives now, measured against the office. It matched
    # nothing above, went to a model, and came back Yes for Istanbul vs
    # Calgary. Travel and relocation radii are a different question.
    if (
        has("reside within", "live within", "living within", "located within", "based within")
        or re.search(r"\bwithin \d+\s*(?:km|kms|kilomet\w*|mi|miles?)\b", own)
    ) and not has("travel", "relocat", "willing"):
        return "COMMUTABLE_DISTANCE"
    if has("residential experience", "residence experience", "lived in ireland", "lived in the uk", "lived in united kingdom", "have you lived in ireland", "have you lived in the uk"):
        return "REGIONAL_RESIDENTIAL_EXPERIENCE"
    if has("current job title", "current title", "present job title", "present title", "current position title",
           "current position", "current role", "jelenlegi munkak", "position actuelle", "puesto actual"):
        return "CURRENT_JOB_TITLE"
    if has("preferred position", "desired position", "preferred role", "desired role", "preferred job",
           "elonyben reszesitett pozic", "gewunschte position", "posicion deseada"):
        return "PREFERRED_POSITION"
    if re.search(r"\bnotice\b.{0,60}\b(?:current|present) (?:employer|company)\b", own):
        return "NOTICE_PERIOD"
    if has("current company", "current employer", "present employer", "employer name"):
        return "CURRENT_COMPANY"
    if has("notice period", "notice days", "kundigungsfrist", "kündigungsfrist"):
        return "NOTICE_PERIOD"
    if has("how would you like to be notified", "preferred notification", "notification method", "contact preference", "preferred method of contact", "preferred contact method", "preferred method of communication"):
        return "NOTIFICATION_METHOD"
    if has("notification language", "language for notifications", "preferred communication language",
           "language of application", "application language", "language of your application",
           "language of correspondence", "correspondence language"):
        return "NOTIFICATION_LANGUAGE"
    if has(
        "visibility as candidate", "candidate visibility",
        "make my data accessible to all relevant", "make my data accessible to siemens",
        "consider me for open positions", "consider me only for the job",
    ):
        return "CANDIDATE_VISIBILITY"
    if has("currency salary expectation", "salary expectation currency", "salary currency", "currency of salary"):
        return "SALARY_CURRENCY"
    if has("frequency salary expectation", "salary expectation frequency", "salary frequency", "pay frequency"):
        return "SALARY_FREQUENCY"
    # Benefits the applicant RECEIVES are part of a current job's pay (Three Ireland:
    # "beyond my standard compensation" went out for someone without a job).
    if re.search(r"\b(?:what|which|list|state|confirm|specify)\b.{0,30}\b(?:benefits|bonus\w*)\b.{0,20}\b(?:do you (?:currently )?(?:receive|get)|currently)\b"
                 r"|\b(?:list|state|confirm|specify)\b.{0,30}\b(?:benefits|bonus\w*)\W*$"
                 r"|\bcurrent (?:bonus|benefits)\b", own) \
            and not re.search(r"\b(?:expect\w*|desired|important|looking for|would you|offer\w*|attract\w*|prefer\w*)\b", own):
        return "CURRENT_BENEFITS"
    if re.search(r"\b(?:website|site|platform|portal|channel)\b.{0,20}\b(?:did|have) you (?:apply|applied|use)", own):
        return "REFERRAL_SOURCE"
    if asks_current_pay(own):
        return "CURRENT_SALARY"
    if has(
        "salary", "compensation", "financial expectations", "expected pay",
        "desired pay", "pay expectation", "expected annual", "expected monthly",
        "expected hourly rate", "hourly rate", "pay rate",
        # "What is your desired RATE OF PAY?" (Workday, Detroit) matched
        # nothing here, so a US pay question reached the model and came
        # back as a paragraph in Turkish Lira.
        "rate of pay", "desired rate", "expected rate", "wage", "wages", "minimum pay",
        "remuneration", "how much do you expect", "how much would you like to earn",
        # Invesco: "What would you expect to earn per year" got a model's 50000.
        "expect to earn", "like to earn", "hope to earn", "wish to earn",
        "gehaltsvorstellung", "gehaltswunsch", "wunschgehalt",
        # q.beyond: "Desired monthly gross (number only)" went to a model (3500).
        "desired monthly gross", "desired annual gross", "desired yearly gross", "desired gross",
        "expected gross", "expected monthly gross", "expected annual gross",
    ):
        return "SALARY_EXPECTATION"
    if has("relocat", "relocation", "umzug") and has("which country", "which countries", "which city",
                                                   "which cities", "which location", "where would you",
                                                   "what country", "what city"):
        return "PREFERRED_LOCATION"
    if has("relocat", "relocation", "umzug"):
        return "WILLING_TO_RELOCATE"
    if has("during weekends", "work weekends", "weekend work", "on weekends",
           "public holidays", "bank holidays", "shift work", "shifts",
           "hafta sonu", "wochenendarbeit"):
        return "WEEKEND_WORK"
    if has("willing to travel", "ready to travel", "able to travel", "available to travel", "open to travel",
        "travel requirement", "business travel", "travel willingness",
        "much are you ready to travel", "reisebereitschaft", "seyahat engeli",
        "seyahat edebilir"):
        return "WILLING_TO_TRAVEL"
    if own in {"country", "land", "pays", "pais", "país", "ulke", "ülke"}:
        return "RESIDENCE_COUNTRY"
    # A site picker WITH options is a different question from "where do you
    # live": it asks which offices the applicant accepts. classify_intent could
    # never return JOB_LOCATION_PREFERENCE, so the planner branch that ticks
    # every offered site was unreachable from the deterministic engine and only
    # an LLM could trigger it.
    if options and _is_job_location_preference(own):
        return "JOB_LOCATION_PREFERENCE"
    if has("preferred location", "expected location", "preferred office", "preferred work location"):
        return "PREFERRED_LOCATION"
    if has("current location", "where are you based") and re.search(r"\b(?:country|land|pays|paese|pais|país|kraj|ülke|ulke)\b", own):
        return "RESIDENCE_COUNTRY"
    if has("current location", "current city", "where are you based"):
        return "CURRENT_LOCATION"
    if own in {"location", "office location"}:
        return "LOCATION"
    # A LONG START QUESTION IS STILL A START QUESTION. AIXTRON (softgarden):
    # "When is your earliest possible starting date?" never reached the
    # availability rule (labels over 24 chars are read from the label alone)
    # and the model wrote 01/06/2024, a date already past.
    if has("when can you start", "start date", "starting date", "start day", "earliest start",
           "earliest possible", "available to start", "availability to start", "date available",
           "joining date", "date of joining", "eintrittstermin", "fruhestmoglich",
           "beginndatum", "date de debut", "fecha de inicio", "data di inizio") and not has(
           "employment", "employer", "company", "previous", "worked", "position held", "degree", "study"):
        return "START_AVAILABILITY"
    if re.search(r"\bdate (?:on which |that )?you (?:are|would be|will be|become) available\b|\bavailable for employment\b", own):
        return "START_AVAILABILITY"
    return "UNKNOWN"
