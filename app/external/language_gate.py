"""Is this job's text English?

User rule (2026-10-18): an application whose form/advert is not in English is
skipped -- the employer is hiring locally and the run only loses time there.
Read by function words, which every advert is full of whatever its subject:
"the/and/you/with" against "und/der/wir/Sie", "de/het/en", "et/les/vous"...
A German title with "(m/w/d)" over an English advert is English.
"""
from __future__ import annotations

from app import applicant

import re

_STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset("the and you with for our are your will this that have from who what we to of in is on as be an or".split()),
    "de": frozenset("und der die das wir sie ihr ihre mit für fur bei eine einen einer ist sind auf von zu den dem des nicht auch oder als wie unsere unser du dich dein deine".split()),
    "nl": frozenset("de het een en van je jij wij we ons onze met voor zijn bij als ook niet naar dat die wat jouw".split()),
    "fr": frozenset("le la les et des une un vous nous pour avec dans sur est sont notre nos votre vos du au aux qui que ce".split()),
    "es": frozenset("el la los las y de del un una para con en por que es son nuestro nuestra tu tus su sus se como".split()),
    "it": frozenset("il lo la gli le e di del della per con un una che sono è nostro nostra tuo tua siamo nel nella".split()),
    "pt": frozenset("o a os as e de do da dos das um uma para com em por que é são nosso nossa você seu sua".split()),
    "pl": frozenset("i w z na do jest się oraz dla od nie to jak że lub przez nasz nasza twoje".split()),
    "sv": frozenset("och att det som en ett för med på är vi du dig vår våra av till inte har".split()),
    "da": frozenset("og at det som en et for med på er vi du dig vores af til ikke har".split()),
    "tr": frozenset("ve bir bu ile için olarak olan en da de çok gibi biz siz sizin bizim veya".split()),
    "cs": frozenset("a v na se je pro s z do že jako nebo jsme naše náš vaše".split()),
    # 2026-12-04: a Finnish form (Norlandia) and a Hungarian one (EURO ONE) were
    # filled and sent in languages the applicant does not speak.
    "fi": frozenset("ja on että tai sekä kanssa meillä meille sinulla sinun olet olemme ovat myös kun jos joka mitä miksi ei".split()),
    "hu": frozenset("és az egy hogy nem vagy van meg mint ezt azt csak kell lesz amely valamint számára munkatárs".split()),
    "no": frozenset("og det som en et for med på er vi du deg vår våre av til ikke har hos".split()),
    "ro": frozenset("și si în pentru cu din este sunt care să sau noi tău ta nostru noastră prin mai".split()),
    "sk": frozenset("a v na sa je pre s z do že ako alebo sme naše náš vaše si".split()),
    "sl": frozenset("in je za na se da smo ki ali ter pri kot naše vaše vaš z v".split()),
    "hr": frozenset("i je za na se da smo koji ili te kao naš vaše u s od".split()),
    "lt": frozenset("ir yra kad su į iš už mes jūsų mūsų arba taip kaip bei".split()),
    "et": frozenset("ja on et või ning meie sinu ei ka kui oma mis kas ole".split()),
    "lv": frozenset("un ir ar no par mēs mūsu jūsu vai kas uz kā lai".split()),
}

#: Words English writes too say nothing about another language: "Do you have
#: a ..." ten times over read as Czech ("a", "do") and dropped an English
#: Taleo form (Targa, 2026-12-25).
_ENGLISH_TOO = frozenset("a an and as at be by do for from he i in is it me no of on or per pro so such the to we".split())
#: ...and they say nothing for English either where that language writes them:
#: Finnish "on" ("is") made a wholly Finnish advert read as 60% English.
_ENGLISH_ONLY = {lang: _STOPWORDS["en"] - stops for lang, stops in _STOPWORDS.items() if lang != "en"}
_STOPWORDS = {lang: stops if lang == "en" else stops - _ENGLISH_TOO for lang, stops in _STOPWORDS.items()}

#: Question words that exist in one language only. A form's labels are short
#: ("Miksi olisit meille paras vaihtoehto?") and carry almost no function words.
_LABEL_WORDS: dict[str, re.Pattern[str]] = {
    "fi": re.compile(r"(?<!\w)(?:vaaditaan|miksi|olisit|meille|kerro|kuvaile|kokemuksesi|kokemustasi|itsestäsi|mikä|palkkatoiveesi|"
                     r"oletko|olen|lukenut|etunimi|sukunimi|sähköposti|puhelinnumero|saatekirje|hakemus|hyväksyn|kyllä)(?!\w)", re.I),
    "hu": re.compile(r"(?<!\w)(?:név|neve|vezetéknév|keresztnév|üzenet|tárgy|csatolmány|telefonszám|önéletrajz|jelentkezés|"
                     r"hozzájárulok|adatkezelési|megismertem|személyes|kötelező|miért|mikor|milyen|fizetési|igény)(?!\w)", re.I),
}

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def text_language(text: str) -> tuple[str, float]:
    """(language, English share of the counted function words)."""
    words = [w.casefold() for w in _WORD.findall(str(text or ""))]
    counts = {lang: 0 for lang in _STOPWORDS}
    for word in words:
        for lang, stops in _STOPWORDS.items():
            if word in stops:
                counts[lang] += 1
    total = sum(counts.values())
    if total < 25:
        return "", 1.0
    best = max(counts, key=counts.get)
    # ONE LETTER REPEATED IS NOT A LANGUAGE. Targa's English Taleo form read as
    # Czech twice (2026-12-25): lists and "'s" are full of lone letters. Real
    # text uses many different function words, most of them longer.
    if best != "en" and len({w for w in words if len(w) > 1 and w in _STOPWORDS[best]}) < 4:
        return "", 1.0
    english = counts["en"] if best == "en" else sum(1 for w in words if w in _ENGLISH_ONLY[best])
    return best, english / max(1, counts[best])


def non_english_labels(text: str) -> str:
    """A form's question labels: short, so fewer function words decide.

    Country lists (Deutschland, España...) and the applicant's own language
    rows are options too; they carry no function words and do not count.
    """
    # A consent/privacy paragraph is the site's legal text, not the form's
    # questions (Consort: English questions under a French consent box).
    words = [w.casefold() for part in str(text or "").split(" . ")
             for w in _WORD.findall(part)[:40] if len(_WORD.findall(part)) <= 40]
    counts = {lang: sum(1 for w in words if w in stops) for lang, stops in _STOPWORDS.items()}
    joined = " ".join(words)
    for lang, rx in _LABEL_WORDS.items():
        found = {m.group(0) for m in rx.finditer(joined)}
        if len(found) >= 3 and counts["en"] < 2 * len(found):
            return lang
    best = max(counts, key=counts.get)
    if counts[best] < 8 or best in applicant.working_language_codes():
        return ""
    # "Bachelor's", "Master's", "Associate's" in every education row left eight
    # lone "s": Czech (Targa, third time). See text_language.
    if len({w for w in words if len(w) > 1 and w in _STOPWORDS[best]}) < 3:
        return ""
    return best if counts["en"] / max(1, counts[best]) < 0.6 else ""


def non_english(text: str) -> str:
    """The advert's language code when it is clearly not English, else ''."""
    best, en_share = text_language(text)
    # An advert or form in a language the applicant works in can be answered.
    if not best or best in applicant.working_language_codes():
        return ""
    # Function words overlap ("de", "en", "a", "for"): only a clear margin.
    return best if en_share < 0.6 else ""


_REQ_LANGS = (
    "german|dutch|flemish|french|polish|italian|spanish|portuguese|czech|slovak|hungarian|romanian|swedish|"
    "danish|norwegian|finnish|greek|bulgarian|croatian|serbian|slovenian|lithuanian|latvian|estonian|"
    "russian|ukrainian|japanese|korean|mandarin|chinese|cantonese|arabic|hebrew|luxembourgish|turkish"
)
_REQ_RX = re.compile(
    rf"(?:(?:fluen(?:t|cy)|proficien(?:t|cy)|native|excellent|good|strong|very good|full|professional|business|working)"
    rf"(?:\s+(?:command|knowledge|proficiency|skills?|level|written and spoken|spoken and written|verbal and written))?"
    rf"(?:\s+(?:of|in))?(?:\s+the)?(?:\s+(?:english|turkish)\s+(?:and|&|as well as))?\s+({_REQ_LANGS})\b"
    rf"|\b({_REQ_LANGS})(?:\s+language)?(?:\s+skills?)?\s*(?:\(|:|-|,)?\s*(?:is\s+|are\s+)?"
    rf"(?:a must|mandatory|required|essential|minimum|at least|level\s+)?\s*\(?[bc][12]\b"
    rf"|\b({_REQ_LANGS})(?:\s+language)?(?:\s+skills?)?\s+(?:is|are)\s+(?:a must|mandatory|required|essential|necessary)"
    rf"|\b({_REQ_LANGS})[- ]speaking\b)",
    re.I,
)
#: "Knowledge of French and English is required", "Bilingual (English/French)":
#: the pair hid the language from the rule above. 5,231 saved adverts: 17 real
#: demands, 7 of them applied to for nothing (2026-12-26).
_PAIR_RX = re.compile(
    rf"\b(?:({_REQ_LANGS})\s*(?:and|&|/)\s*english|english\s*(?:and|&|/|as well as)\s*({_REQ_LANGS}))\b(?:\s+languages?)?(?:\s+skills?)?"
    rf"[^.;\n]{{0,25}}?\s+(?:is|are)\s+(?:both\s+)?(?:a must|mandatory|required|essential|necessary)\b"
    rf"|\bbilingual(?:ism)?\b\W{{0,3}}(?:in\s+|required\W+)?\(?(?:({_REQ_LANGS})\s*(?:and|&|/|-)\s*english|english\s*(?:and|&|/|-)\s*({_REQ_LANGS}))\b"
    r"(?![^.;\n]{0,20}\bmay be\b)",
    re.I,
)
_OPTIONAL_RX = re.compile(r"(?i)\b(?:plus|nice to have|advantage|advantageous|asset|bonus|preferred|desirable|beneficial|would be|ideally|or english|english or)\b")


#: A requirements TABLE puts the language and its level in two cells: "Dutch or
#: French" / "Full professional proficiency" (Luxembourg, 2026-12-26).
_TABLE_ROW_RX = re.compile(
    rf"(?:^|\n)[ \t]*((?:{_REQ_LANGS})(?:[ \t]*(?:,|/|&|and|or)[ \t]*(?:{_REQ_LANGS}))*)[ \t]*\n\s*"
    r"(?:full professional|professional working|native|fluent|business fluent|[bc][12]\b|c1/c2)[^\n]*", re.I)


#: A filled language card read back: "German / Reading / Beginner / Speaking / Beginner".
_OWN_CARD_RX = re.compile(
    r"\b[^\W\d_]+(?:[ \t]*\([^)\n]*\))?\s+(?:(?:comprehension|overall|reading|speaking|writing|proficiency|listening)\s*:?\s+"
    r"(?:\d\s*-\s*)?(?:beginner|elementary|basic|intermediate|advanced|fluent|native|proficient)\b\s*){2,}"
    # One scale under a card titled "Language": "Overall Fluent / Language /
    # German / Overall Basic" dropped a finished form on its review (Roche, 2026-12-28).
    r"|\blanguage\s*:?\s+[^\W\d_]+\s+(?:comprehension|overall|proficiency|level)\s*:?\s+"
    r"(?:\d\s*-\s*)?(?:beginner|elementary|basic|intermediate|advanced|fluent|native|proficient)\b", re.I)


def without_own_languages(text: str) -> str:
    """The page's text less the applicant's own language cards.

    A review page's "Writing Fluent / Language / German / Reading Beginner" lost
    its labels and read "Fluent German": a finished form was dropped one press
    before Submit, twice (SouthState Bank, 2026-12-27). So this runs BEFORE any
    label is taken away."""
    return _OWN_CARD_RX.sub("\n;\n", str(text or ""))


def required_language(text: str) -> str:
    """A language the advert REQUIRES that the applicant does not speak, '' otherwise.

    Atos' English Network Engineer advert (Eindhoven) said "Good command of
    the Dutch language (minimum B2 level)"; it was opened and filled
    (2026-12-11). A language named as a plus/advantage, or as an alternative
    to English, does not count."""
    for row in _TABLE_ROW_RX.finditer(str(text or "")):
        names = [name.casefold() for name in re.findall(_REQ_LANGS, row.group(1), re.I)]
        # The end of a form's language list ("Turkish / Ukrainian / Native") is
        # no table row: the line above it is a language too.
        above = str(text)[:row.start()].rstrip().rsplit("\n", 1)[-1]
        if re.fullmatch(rf"\s*(?:{_REQ_LANGS}|english|vietnamese|thai|hindi|urdu)\s*", above, re.I):
            continue
        # "Dutch or French": one the applicant works in would do.
        if names and not _OPTIONAL_RX.search(row.group(0)) and not any(
                applicant.language_code(name) in applicant.working_language_codes() for name in names):
            return names[0]
    for sentence in re.split(r"(?<=[.!?•\n;])\s+|\s+[•·▪]\s+", str(text or "")):
        # The form's own typed answer ("I have a basic proficiency in German
        # (A2)") is no demand; an English-only job was dropped on it (2026-12-25).
        if re.search(r"\b(?:I am|I'm|I have|I've|I speak|I hold|my)\b", sentence) or re.search(r"(?i)\bbasic proficiency\b", sentence):
            continue
        rx = _REQ_RX if _REQ_RX.search(sentence) else _PAIR_RX
        if not rx.search(sentence) or _OPTIONAL_RX.search(sentence) or sentence.rstrip().endswith("?"):
            continue
        # "English and Turkish" names two; one the applicant works in is no bar.
        named = [next(g for g in found.groups() if g).casefold() for found in rx.finditer(sentence)]
        barred = [name for name in named if applicant.language_code(name) not in applicant.working_language_codes()]
        if barred:
            return barred[0]
    return ""
