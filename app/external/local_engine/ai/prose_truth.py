"""What a free-text answer says that the applicant's record does not.

The prose counterpart of answer_truth.py (user, 2026-10-19: "serbest metinler
için de"). Every model answer to a text box is read here before it is
accepted; a finding sends the question to the next route, like a leaked
evidence key. tools/prose_audit.py runs the same reader over every answer
already written.

Findings are facts about the TEXT, never guesses about intent:
  * denies_record   -- "I have not used Linux" with Linux on record
  * cautious        -- talks the applicant down ("I am cautious about AI")
  * invented_cert   -- holds/earned a certificate (none are held)
  * invented_metric -- a percentage or money saving (none are recorded)
  * invented_degree -- master's / PhD
  * years_inflated  -- more years of experience than the record's total
  * leak            -- template brackets, evidence keys, status words, foreign links
  * cliche          -- the stock lines the user banned
"""
from __future__ import annotations

from app import applicant

import re
from typing import Any

from ..utils import normalize_text
from .answer_truth import _skill_hits

_DENIAL = re.compile(
    r"\b(?:i (?:have|ve) (?:not|never) (?:yet )?(?:directly |personally |professionally |actually )?(?:used|worked (?:with|on)|had|touched|administered|managed|configured)|"
    r"i (?:do not|don t) have (?:any |much |direct |hands on |practical |professional )*(?:experience|exposure|knowledge)|"
    r"no (?:direct |hands on |practical |professional |production |real )*(?:experience|exposure) (?:with|in|of)|"
    r"(?:not|never) (?:used|worked with) (?:it|them|\w+) in (?:a )?production|"
    r"i am not familiar|i m not familiar|unfamiliar with|limited (?:hands on |practical |direct )?(?:experience|exposure)|"
    r"only (?:basic|theoretical|limited) (?:knowledge|experience|exposure)|my only experience)\b"
)
_LIFE = re.compile(
    r"\bmy (?:own )?(?:apartment|flat|building|neighbou?rs?|neighbou?rhood|landlord|room ?mates?|flat ?mates?|girlfriend|boyfriend|"
    r"wife|husband|brother|sister|kitchen|garden|garage|car|gym|dormitory|local (?:cafe|shop|store|market))\b")
_CAUTIOUS = re.compile(r"\b(?:i am|i m) (?:cautious|hesitant|skeptical|sceptical|wary|reluctant|not comfortable)\b")
_CERT_CLAIM = re.compile(
    r"\b(?:i (?:hold|have|earned|obtained|achieved|passed|completed)|i am|i m|as an?)\b[^.]{0,40}?"
    r"\b(?:certif\w+|ccna|ccnp|mcsa|mcse|az ?\d{3}|comptia|security\+|network\+|a\+|itil|rhcsa|rhce|pmp|lpic|vcp|nse ?\d)\b"
)
_CERT_HONEST = re.compile(r"\b(?:not (?:yet )?(?:taken|sat|passed)|without taking|studied|preparing|plan to take|working towards)\b")
_METRIC = re.compile(r"\b(?:sav(?:ed|ing)|reduc(?:ed|ing)|cut(?:ting)?|increas(?:ed|ing)|improv(?:ed|ing)|boost(?:ed|ing))\b[^.]{0,30}\b(?:by )?\d+"
                     r"|\b(?:zero|no|without(?: any)?) downtime\b")
#: normalize_text drops "%", so a percentage is read from the text as written:
#: "improving scalability by 300%" and "zero downtime" were sent (2026-12-25).
_PERCENT = re.compile(r"\b\d{1,4}(?:[.,]\d+)?\s?(?:%|percent\b)", re.I)
_TIME_SAVED = re.compile(
    r"(?i)\bfrom (?:about |around |roughly |over |several |a few |multiple |many )?(?:\w+ )?(?:minutes?|hours?|days?|weeks?|months?)"
    r" to (?:just |only |about |around |roughly |under |a few |mere )*(?:\w+ )?(?:seconds?|minutes?|hours?|days?|weeks?)\b")
_DEGREE = re.compile(r"\b(?:my |a |an )?(?:master s|masters|msc|m sc|mba|ph ?d|doctorate)\b(?! program)")
_DEGREE_TITLE = re.compile(
    r"\b(?:msc|m sc|ms|master s|masters|master|mba|ph ?d|meng|m eng)\s+(?:degree\s+)?(?:in\s+|of\s+)?"
    r"(?:computer|information|engineering|science|network\w*|cyber\w*|software|it|electrical|electronics|telecom\w*|data|cloud|business)\b"
)
_YEARS = re.compile(r"\b(\d{1,2})\s?\+?\s?(?:years?|yrs?)\b(?:\s+of)?\s+(?:\w+\s+){0,3}?(?:experience|expertise|working)")
_LEAK = re.compile(
    r"\[[^\]\n]{3,}\]|\{\{?[^}]{3,}\}|(?<![\w])[a-z]+(?:_[a-z0-9]+)+\s*[:=]\s*\d|\bmanual_required\b|\bskip_optional\b|"
    r"\bunknown_intent\b|(?:https?://|www\.)(?!" + applicant.own_link_pattern() + r")\S+",
    re.I,
)
_CLICHE = re.compile(r"\bstrong candidate\b|\bfrom day one\b|\bperfect fit\b|\bideal candidate\b|\bhit the ground running\b")


_CLAIM = re.compile(
    r"\bi (?:have |had |ve )?(?:also |personally |directly )?(?:configured|managed|deployed|implemented|set up|administered|"
    r"used|built|maintained|worked (?:with|on)|supported|migrated|automated|integrated|designed|developed|installed|"
    r"operated|monitored|ran|led|rolled out|enforced|created|handled|hands on experience (?:with|in))\b|"
    r"\b(?:responsible for|in charge of|tasked with|including (?:configuring|managing|deploying|setting up))\b|"
    r"\b(?:my |hands on |practical |professional )?experience (?:with|in|using|managing|administering)\b"
)
_LANGS = "(?:" + "|".join(dict.fromkeys((
    "english", "german", "turkish", "dutch", "french", "spanish", "italian", "swedish", "polish", "portuguese",
    *(re.escape(n.casefold()) for n in applicant.language_names())))) + ")"
# A level belongs to the nearest language before it, with no other language between.
_CEFR_RX = re.compile(r"\b(" + _LANGS[3:-1] + r")\b((?:(?!"+_LANGS+r")[^.]){0,40}?)\b([abc][12])\b")


def _knowledge() -> Any:
    return applicant.knowledge()


_KNOWLEDGE: Any = None
#: Capitalised words that are not products: languages, role words, the applicant.
_NOT_PRODUCT_WORDS = {
    "english", "german", "turkish", "dutch", "french", "spanish", "italian", "swedish", "polish",
    "engineer", "administrator", "specialist", "technician", "analyst", "junior",
    "senior", "system", "systems", "network", "integration", "support", "manager", "consultant",
    "benelux", "europe", "european", "emea", "dach", "nordics",
}


def _own_name_words() -> set[str]:
    return set(normalize_text(" ".join(str(applicant.personal(k)) for k in ("first_name", "last_name", "full_name"))).split())


def _unrecorded(sentence: str, company: str) -> list[str]:
    global _KNOWLEDGE
    if _KNOWLEDGE is None:
        _KNOWLEDGE = _knowledge()
    from .career_evidence import unrecorded_products
    skip = {w for w in normalize_text(company).split() if len(w) >= 3} | _NOT_PRODUCT_WORDS | _own_name_words()
    return [n for n in unrecorded_products(_KNOWLEDGE, sentence)
            if not (set(normalize_text(n).split()) & skip)]


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", str(text or "")) if s.strip()]


def findings(answer: str, question: str, profile_data: Any, *, company: str = "") -> list[tuple[str, str]]:
    """[(kind, evidence)] the answer states against the record; [] when clean."""
    text = str(answer or "")
    if len(text.strip()) < 12:
        return []
    out: list[tuple[str, str]] = []
    profile = dict(profile_data or {}) if isinstance(profile_data, dict) else {}
    q = normalize_text(question)
    leak = _LEAK.search(text)
    if leak:
        out.append(("leak", leak.group(0)[:60]))
    # HIS PRIVATE LIFE IS NOT ON RECORD: "a non-computer system you've hacked" was
    # answered with a parcel scheme in "my apartment building" (RevenueCat, 2026-12-28).
    life = _LIFE.search(normalize_text(text))
    if life:
        out.append(("invented_life", life.group(0)))
    for sentence in _sentences(text):
        s = normalize_text(sentence)
        # The original sentence, lower-cased with the same length, so a match
        # position is a position in the sentence itself.
        flat = re.sub(r"[-'’‑]", " ", sentence.lower())
        denial = _DENIAL.search(s)
        if denial:
            # Only what is denied: "I have not used Intune, but my Microsoft
            # 365 work..." denies Intune, not Microsoft 365.
            at = _DENIAL.search(flat)
            rest = flat[at.end():] if at else s[denial.end():]
            denied = re.split(r",|;|\bbut\b|\bhowever\b|\balthough\b|\bwhile\b", rest, maxsplit=1)[0]
            named = _skill_hits(normalize_text(f"{denial.group(0)} {denied}"), profile)
            if named:
                out.append(("denies_record", f"{sentence.strip()[:120]} [record: {', '.join(k for k, _ in named[:3])}]"))
        # A PRODUCT THE RECORD NEVER NAMES, CLAIMED AS DONE: "configured PIM",
        # "managed Okta", "deployed devices using Intune" (prose audit 2026-10-19).
        claim = _CLAIM.search(flat)
        if claim and not denial:
            # Only names AFTER the claim are its object ("...at Fielmann
            # because I bring experience with X": Fielmann is not claimed).
            invented = _unrecorded(sentence[claim.start():], company)
            if invented:
                out.append(("claims_unrecorded", f"{', '.join(invented[:3])}: {sentence.strip()[:110]}"))
        # A LANGUAGE WORKED IN IS A RECORD. "I am comfortable working in Dutch
        # and English environments" went to Indeed for a Dutch B2 job with no
        # Dutch on record (Swiss IT, 2026-11-28). Learning it is not a claim.
        if not re.search(r"\b(?:learn\w*|studying|course|improv\w*|not|no|willing|plan\w*|beginner|basic)\b", s):
            spans = [m.group(0) for m in re.finditer(
                r"\b(?:speak\w*|fluen\w*|proficien\w*|native|bilingual|(?:work\w*|communicat\w*|comfortable|operat\w*|"
                r"support\w*|write|writing|conduct\w*)\s+(?:\w+\s+){0,2}in)\s+(?:both\s+)?"
                + _LANGS + r"(?:\s*(?:,|and|or|as well as)\s*" + _LANGS + r")*\b"
                # "Turkish (Native), German (A2)": a language with its own level is the level check's.
                + r"(?!\s*(?:[abc][12]|basic|elementary|beginner)\b)", s)]
            for lang in dict.fromkeys(re.findall(r"\b(" + _LANGS[3:-1] + r")\b", " ".join(spans))):
                if lang == "english" or (applicant.held_language(lang) or applicant.Language("")).native:
                    continue
                rung = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}.get(
                    str(dict(profile.get("preferences") or {}).get(f"{lang}_cefr") or "").upper(), 0)
                if rung < 3:
                    out.append(("invented_language", f"{lang}: {sentence.strip()[:110]}"))
        for lang, _between, level in _CEFR_RX.findall(s):
            own = str(dict(profile.get("preferences") or {}).get(f"{lang}_cefr") or "").upper()
            if own and own != level.upper():
                out.append(("wrong_level", f"{lang} {level.upper()} (record {own})"))
        if _CAUTIOUS.search(s):
            out.append(("cautious", sentence.strip()[:120]))
        held = _CERT_CLAIM.search(s)
        # "I have no experience as a certified officer" claims no certificate;
        # refused by the filter, it cost Atlanta 50 s of models (2026-12-25).
        if held and not re.search(r"\b(?:no|not|never|zero|none|without)\b",
                                      re.split(r"\b(?:but|however|although|though|while)\b", s[:held.end()])[-1]) \
                and not _CERT_HONEST.search(s) and not profile.get("certifications"):
            out.append(("invented_cert", sentence.strip()[:120]))
        if _DEGREE.search(s) and re.search(r"\bi (?:have|hold|earned|completed|obtained|graduated)\b", s) and not re.search(
                r"\b(?:not|no|never|plan|planning|consider\w*|future|pursue|pursuing|would like)\b", s):
            out.append(("invented_degree", sentence.strip()[:120]))
        # A DEGREE NAMED AS A TITLE IS A CLAIM, VERB OR NOT. Sécheron's
        # Workable "Headline" went out as "Systems Engineer | ... | MSc
        # Computer Engineering" for a B.Sc. holder (2026-11-25).
        elif _DEGREE_TITLE.search(s) and not re.search(r"\b(?:plan|planning|pursue|pursuing|future|would like|not)\b", s) \
                and not re.search(r"master|msc|phd|doctor", normalize_text(str(
                    dict(profile.get("facts") or {}).get("highest_education") or ""))):
            out.append(("invented_degree", sentence.strip()[:120]))
    if _PERCENT.search(text) and not re.search(r"%|percent|how much|how many|number|travel|relocat|availab", str(question or ""), re.I) \
            and not re.search(r"\b\d{1,3}\s?%\s+(?:travel|remote|on.?site|hybrid|willing|committed|available)", text, re.I):
        out.append(("invented_metric", _PERCENT.search(text).group(0)))
    # "exploring the Alt mobile app highlighted ..." (Alt, 2026-12-28): he never opened
    # the employer's product; interest is fine, having tried it is not.
    if company:
        name = re.escape(str(company).split()[0])
        tried = re.search(
            r"(?i)\b(?:after |while |by |from )?(?:exploring|trying|testing|downloading|browsing|(?:i(?: have|'ve)?|having) (?:recently )?"
            r"(?:explored|tried|tested|downloaded|used|browsed))\b.{0,20}\b" + name + r"\b.{0,25}\b(?:app|platform|product|website|demo)\b", text)
        if tried and not re.search(r"(?i)\b(?:not|never|yet)\b", tried.group(0)) and not re.search(
                r"(?i)\b(?:forward to|keen on|interested in|excited (?:about|to)|would|will|plan(?:ning)? (?:to|on)|enjoy|love|like)\W+(?:be )?$",
                text[:tried.start()]):
            out.append(("invented_life", tried.group(0)[:80]))
    # "cut deployment time from hours to minutes" (Tempo, 2026-12-28): the one saving
    # on record is a VM setup, about five minutes to about ten seconds.
    saved = _TIME_SAVED.search(text)
    if saved and not re.search(r"(?i)\bminutes? to (?:about |around |roughly )?(?:ten |10 )?seconds?\b", saved.group(0)):
        out.append(("invented_metric", saved.group(0)[:60]))
    if _METRIC.search(normalize_text(text)) and not re.search(r"%|percent|how much|how many|salary|budget|number", q):
        m = _METRIC.search(normalize_text(text))
        # Salary figures, years and dates are not metrics.
        if m and not re.search(r"\b(?:eur|usd|gbp|chf|sek|pln|salary|gross|net|per (?:year|month)|annual)\b", normalize_text(text)):
            out.append(("invented_metric", m.group(0)[:60]))
    total = int(dict(profile.get("preferences") or {}).get("total_years_experience") or 0)
    for m in _YEARS.finditer(normalize_text(text)):
        if total and int(m.group(1)) > total + 1 and not re.search(r"\b(?:require|requires|required|ask|asks)\b", q):
            out.append(("years_inflated", m.group(0)[:60]))
            break
    if _CLICHE.search(normalize_text(text)):
        out.append(("cliche", _CLICHE.search(normalize_text(text)).group(0)))
    return out


#: Kinds that make an answer unusable (the route is skipped, the next one asked).
#: denies_record stays audit-only: "not used KVM on Red Hat Linux" names Linux.
REJECT = {"invented_life", "cautious", "claims_unrecorded", "wrong_level", "invented_language", "invented_cert", "invented_metric", "invented_degree", "years_inflated", "leak"}


def rejection(answer: str, question: str, profile_data: Any, *, company: str = "") -> str:
    """The first disqualifying finding as text, or ""."""
    # A MODEL'S SENTENCE CLAIMING A STANDING HE LACKS ("I am fully authorized
    # to work in Canada", Dye & Durham 2026-11-19) is refused here, before it
    # reaches the page; the job's location rides in ``company``.
    import re as _re
    from .legal_claim import answer_asserts_standing

    if not applicant.names_own_place(company):
        for sentence in _re.split(r"(?<=[.!?;])\s+", str(answer or "")):
            if answer_asserts_standing(sentence) and not applicant.names_own_place(sentence):
                return f"legal_standing: {sentence.strip()[:100]}"
    for kind, evidence in findings(answer, question, profile_data, company=company):
        if kind in REJECT:
            return f"{kind}: {evidence}"
    return ""


def without_untrue_sentences(answer: str, question: str, job: Any = None) -> str:
    """The same prose minus the sentences the record contradicts, "" when too little is left.

    One invented product in the third sentence threw away a whole good answer
    and the next free model took another 20 s (EOS, 2026-12-25).
    """
    sentences = _sentences(answer)
    if len(sentences) < 3:
        return ""
    kept = [s for s in sentences if not untrue_prose(s, question, job)]
    text = " ".join(s.strip() for s in kept)
    if len(kept) < 2 or len(text) < 0.5 * len(answer) or re.match(
            r"(?i)\W*(?:additionally|also|furthermore|moreover|however|this|these|that|it|there)\b", text):
        return ""
    return "" if untrue_prose(text, question, job) else text


def untrue_prose(answer: str, question: str, job: Any = None) -> str:
    """rejection() with the stored profile and the job's own names (company, title)."""
    names = ""
    if isinstance(job, dict):
        names = " ".join(str(job.get(k) or "") for k in ("company", "title", "location"))
    return rejection(answer, question, applicant.profile(), company=names)
