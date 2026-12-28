"""Choose one ordered answer; never write a control or advance the cursor."""
from __future__ import annotations

from app import applicant

import json
import re
from pathlib import Path
from dataclasses import dataclass, replace
from typing import Any, TYPE_CHECKING
from .... import obs
from ..ai.intent_classification import asks_for_detail
from ..ai.form_agent_v2 import (
    STRUCTURED_KINDS, classify_intent, semantic_compatible, not_applicable_option,
    _asks_whether_a_permit_is_needed, answer_claims_unheld_citizenship,
    is_affirmative_answer,
)
from ..ai.legal_claim import (
    PERMIT_NEEDED,
    RIGHT_TO_WORK,
    answer_asserts_standing,
    answer_states_permit_need,
    names_required_permit,
    read_legal_claim,
)
from ..ai.semantic_guard import legal_truth_from_profile, plan_from_profile_object
from ..ai.intent_classification import _is_read_acknowledgement
from ....settings import accepts_arbitration
from ..action_words import ARBITRATION, BOT_QUESTION, SIGNING_LABEL
from ..exceptions import LocationBlocked, ManualCheckpoint
from ..manual_security import is_one_time_code_field
from ..models import DetectedField
from ..ai.option_matching import looks_like_salutation_options as _salutation_rows
from ..utils import bool_value, canonical_gender, checkbox_intent, find_option, normalize_text, stable_hash
from .constants import FormEngineConstants

if TYPE_CHECKING:
    from .engine import FormEngine


@dataclass(frozen=True)
class AnswerDecision:
    field: DetectedField
    answer: str
    metadata: dict[str, Any]
    from_ai: bool


#: The kinds of impairment an equity survey lists one by one under "Are you a
#: person with a disability?" (STERIS: Hearing, Developmental/mental ...).
_IMPAIRMENT_ROW = re.compile(
    r"(?i)\s*(?:non[- ]?visible(?: physical)?|developmental|intellectual|mental(?: health)?|psychiatric|psychological|learning"
    r"|hearing|deaf\w*|vision|visual|sight|seeing|blind\w*|speech|speaking impairment|mobility|co-?ordination|dexterity|agility"
    r"|physical|chronic pain|memory|flexibility)\b[^?]{0,70}")


_LANGUAGE_ROW_FLAG = re.compile(
    r"native|(?:this|it) is my (?:native|first) language|(?:this is )?(?:my )?(?:native language|mother tongue)|"
    r"i am (?:fluent in|a native speaker of) this language")
_CURRENT_JOB_BOX = re.compile(
    r"(?:is )?(?:this )?(?:is )?(?:my |your |the )?(?:current|present) (?:job|position|role|employment|employer)|"
    # Paylocity: a model ticked it on a finished internship and it was sent.
    r"(?:i )?(?:am )?(?:currently|still|presently) (?:work(?:ing)?|employed)(?: (?:here|there|at this (?:company|employer)|in this (?:role|position)))?|"
    r"(?:i )?(?:currently|still) work (?:here|there|in this role|at this company)|"
    # ClearCompany's bare "Present" beside End Date: a model's one "true" ticked
    # three finished jobs and the degree (2026-12-27).
    r"(?:to |until |till )?(?:present|now|current)")


def _impairment_row_answer(field, personal: dict) -> str:
    """No for each listed impairment when the record holds no disability.

    Only a Yes / No / "I do not wish to answer" list: the decline row is what
    makes "Hearing" or "Vision" a survey row and not a benefit or a skill.
    """
    options = [str(o).strip() for o in (field.options or []) if str(o).strip()]
    if not 3 <= len(options) <= 5 or not _IMPAIRMENT_ROW.fullmatch(str(field.label or "").strip(" *")):
        return ""
    declines = any(re.search(r"(?i)\b(?:not (?:wish|want)|prefer not|decline|not to (?:answer|say|disclose))\b", o) for o in options)
    yes = any(o.casefold() == "yes" for o in options)
    no = next((o for o in options if o.casefold() == "no"), "")
    held = normalize_text(str(personal.get("disability") or personal.get("disability_status") or "")).split(" ")[0]
    return no if declines and yes and held in {"no", "none", "not"} else ""


def _applicant_citizenship(engine: FormEngine) -> str:
    personal = dict((engine.profile_data or {}).get("personal") or {})
    personal.update(dict(getattr(engine.answer_engine.profile, "personal", {}) or {}))
    return str(personal.get("country_citizenship") or personal.get("citizenship") or "").strip()


_LANGUAGE_HINTS = (
    ("German", r"[äöüß]|\b(du|dein|deine|ihre|ihr|sie|und|der|die|das|was|wie|bitte|warum|welche)\b"),
    ("French", r"\b(vous|votre|vos|pourquoi|quel|quelle|avez|êtes|est-ce)\b"),
    ("Dutch", r"\b(je|jouw|uw|wat|waarom|hoe|heb|bent|welke)\b"),
    ("Spanish", r"\b(usted|su|tu|por qué|cuál|cual|tienes|eres|experiencia)\b|¿"),
    ("Portuguese", r"\b(você|voce|seu|sua|porque|qual|tem|experiência)\b"),
    ("Italian", r"\b(lei|tuo|tua|perché|quale|hai|sei|esperienza)\b"),
    ("Polish", r"\b(dlaczego|jakie|twoje|pan|pani|doświadczenie)\b"),
)


def _question_language(text: str) -> str:
    low = str(text or "").casefold()
    for name, rx in _LANGUAGE_HINTS:
        if re.search(rx, low):
            return name
    return "English"


def _wrong_language_prose(field: DetectedField, answer: str) -> str:
    """The language the answer should have been in, when a paragraph in the
    applicant's own language answers a question that is not ("" otherwise).

    Pradtke asked "Erzähl von einer IT-Sache ..." and the model wrote a
    Turkish paragraph: the profile's records pulled the language."""
    if str(getattr(field, "kind", "") or "") not in {"text", "textarea"}:
        return ""
    body = str(answer or "")
    if len(body) < 60:
        return ""
    question = f"{field.label} {str(field.context_text or '')[:300]}"
    native = applicant.native_language()
    if native == "Turkish":
        # ı, ş and ğ are Turkish alone (ö/ü are German too, ç French).
        def own_letters(text: str) -> int:
            low = str(text or "").casefold()
            return sum(low.count(ch) for ch in "ışğ")

        if own_letters(body) < 4 or own_letters(question) > 0:
            return ""
        return _question_language(field.label)
    wanted = _question_language(field.label)
    if native in {"", "English"} or wanted == native:
        return ""
    from ...language_gate import text_language

    code, _share = text_language(body)
    return wanted if code == applicant.language_code(native) else ""


def _upload_instruction_answer(field: DetectedField) -> str:
    """A text box whose label only tells the applicant to upload something."""
    label = str(field.label or "")
    if field.kind not in {"text", "textarea"} or list(field.options or []):
        return ""
    if not re.search(r"(?i)\b(hochladen|beif(ü|ue)gen|anh(ä|ae)ngen|upload|attach|t(é|e)l(é|e)charger|joindre|subir|adjuntar|carica|allega|uploaden|toevoegen|prze(ś|s)lij|za(łą|la)cz|y(ü|u)kle)", label):
        return ""
    if "?" in label:
        return ""
    # "conditions ... ATTACHED TO your current authorization" (Dentons) asks
    # for the right to work, not for a file: "Please see the attached
    # documents" went out for documents the applicant does not have (2026-11-24).
    if re.search(r"(?i)\battached to\b|\bright to work\b|\bwork permit\b|\bauthori[sz]ation\b|\bvisa\b", label):
        return ""
    german = re.search(r"(?i)\b(bitte|unter|hochladen|unterlagen|zeugnis)\b", label)
    return "Siehe beigefügte Unterlagen." if german else "Please see the attached documents."


def _offline_prose_answer(engine: FormEngine, field: DetectedField) -> str:
    """Body paragraphs of the job's cover letter for an open prose question."""
    if field.kind != "textarea" or list(field.options or []):
        return ""
    try:
        if not engine._stance_or_open_question(field):
            return ""
        # ONLY A MOTIVATION QUESTION IS ANSWERED BY THE COVER LETTER. Datacom
        # "Have you built an Intune environment? Give examples" and "Describe
        # your MSP experience" got its first paragraphs -- a wrong answer, not
        # a fallback. A specific question waits for a model.
        if not re.search(
            r"(?i)\bwhy\b|motivat|interest(?:s|ed)? you|excite|attract|about yourself|tell us about you"
            r"|cover letter|anything else|additional information|why do you want|what makes you",
            str(field.label or ""),
        ):
            return ""
        intent = classify_intent(field.label, field.context_text, kind=field.kind, options=[])
        if read_legal_claim(str(field.label or "")) is not None or intent.startswith(("PROFILE_", "SALARY", "EDUCATION_", "WORK_HISTORY_")):
            return ""
        job = engine.job
        text = engine.answer_engine.profile.cover_letter_text(
            company=job.company, title=job.title, description=job.description,
            location=getattr(job, "location", ""),
        )
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_offline_prose_answer")
        return ""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", str(text or "")) if len(p.strip()) > 80]
    body = [p for p in paragraphs if not re.match(r"(?i)(dear|hello|hi|to whom|sincerely|kind regards|best regards|yours)", p)]
    answer = ""
    for paragraph in body:
        if len(answer) + len(paragraph) > 700 and answer:
            break
        answer = f"{answer}\n\n{paragraph}".strip()
    return answer


_COMPANY_NOISE = frozenset(
    "the inc ltd pty group web services aws limited llc llp plc gmbh ag kg se sa sas sarl srl spa bv nv ab as oy aps "
    "corp corporation company co holding holdings international global europe emea uk usa us germany deutschland "
    "netherlands nederland ireland spain france poland polska romania italia italy portugal canada australia india".split()
)


def _same_employer(one: str, two: str) -> bool:
    """One employer under two spellings of its name.

    "Bauer Media Group" was read as any company starting with "Bauer", and a
    form asking about earlier applications got a false "Yes" (2026-12-12).
    The distinctive words must agree; a shorter name only counts as the
    start of the longer one from two words up.
    """
    a, b = ([w for w in re.findall(r"[^\W_]+", str(n or "").casefold()) if w not in _COMPANY_NOISE] for n in (one, two))
    if not a or not b:
        return False
    short, long = sorted((a, b), key=len)
    return a == b or (len(short) >= 2 and long[: len(short)] == short)


def _earlier_applications(company: str, job_id: str, title: str = "") -> list[str] | None:
    """Dates of earlier applications to this employer (and role); None when unknown."""
    import sqlite3

    if not str(company or "").strip():
        return None
    db = Path(__file__).resolve().parents[4] / "data" / "external_apply.db"
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute(
                "SELECT company, title, applied_at FROM external_jobs WHERE status IN "
                "('LOCAL_SUBMITTED','SHORTLIST_APPLIED','EASY_APPLIED') AND linkedin_job_id <> ?",
                (job_id,),
            ).fetchall()
        finally:
            conn.close()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_earlier_applications")
        return None
    return sorted(
        str(when or "") for name, role, when in rows
        if _same_employer(company, name) and (not title or normalize_text(role or "") == normalize_text(title))
    )


def _applied_before(company: str, job_id: str, title: str = "") -> bool | None:
    """Did an earlier application to this employer go out? None when unknown."""
    found = _earlier_applications(company, job_id, title)
    return None if found is None else bool(found)


def _first_application_date(company: str, job_id: str) -> str:
    """ISO date (YYYY-MM-DD) of the first application to this employer, or ""."""
    return next((when[:10] for when in _earlier_applications(company, job_id) or [] if when), "")


def _no_permit_needed(job: dict) -> bool:
    from ..ai.option_matching import _job_needs_no_permit

    return bool(_job_needs_no_permit(job))


def _record_contradiction(engine: FormEngine, field: DetectedField, answer: str) -> str:
    """The row (or Yes/No) the record gives when ``answer`` says the opposite, else ""."""
    from ..ai.answer_truth import contradiction
    from ..ai.option_matching import no_option, yes_option

    # A GENDER THE SITE PRESET IS NOT HIS. Factorial's optional "Gender to
    # which you identify as" arrives set to "Female" (its first row) and was
    # counted as answered (icligo, 2026-11-20).
    try:
        from ..utils import canonical_gender

        rows = [str(o) for o in (field.options or [])]
        mine = canonical_gender(str(dict((engine.profile_data or {}).get("personal") or {}).get("gender") or ""))
        said = canonical_gender(str(answer))
        if (rows and mine in {"male", "female"} and said in {"male", "female"} and said != mine
                and re.search(r"(?i)\b(?:gender|sex|geschlecht|genre|sexo|cinsiyet)\b", str(field.label or ""))):
            row = next((r for r in rows if canonical_gender(r) == mine), "")
            if row:
                print(f"      [TRUTH-RECORD] {str(field.label or '')[:70]}: {answer!r} kayda aykırı; -> {row}")
                return row
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_record_contradiction.gender")
    # A RACE ROW HIS RECORD DOES NOT HOLD. BCI's Workday prompt kept a stale
    # "02 - Asian" chip beside "04 - Caucasian" for a record that says White
    # (2026-11-20).
    try:
        race = str(dict((engine.profile_data or {}).get("personal") or {}).get("race") or "").strip()
        said = normalize_text(str(answer))
        # "NOT Hispanic or Latino" denies the group it names; CBRE's honest row
        # was replaced by "White", which its list does not offer (2026-12-12).
        said = re.sub(r"\b(?:not|non)[\s-]+(?:of\s+)?(?:hispanic|latin\w*)(?:[\s/]+(?:or|and)?\s*(?:hispanic|latin\w*))*", " ", said)
        if race and re.search(r"(?i)\b(?:ethnic\w*|race|racial)\b", str(field.label or "")) and said:
            own = normalize_text(race)
            others = re.findall(r"\b(asian|black|african|arab|middle eastern|hispanic|latin\w*|indigenous|aboriginal|"
                                r"first nations|pacific islander|south asian|jewish|mixed|multiple)\b", said)
            if others and not any(o in own for o in others):
                print(f"      [TRUTH-RECORD] {str(field.label or '')[:70]}: {str(answer)[:40]!r} kayda aykırı (race {race}); -> {race}")
                return race
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_record_contradiction.race")
    try:
        options = [str(o) for o in (field.options or [])]
        verdict = contradiction(str(field.label or ""), options, str(answer), dict(getattr(engine, "profile_data", {}) or {}))
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_record_contradiction")
        return ""
    if verdict is None:
        return ""
    want, reason = verdict
    row = (yes_option(options) if want == "yes" else no_option(options)) if options else ("Yes" if want == "yes" else "No")
    if not row:
        return ""
    # The legal gate outranks a record rule: a "correction" it would refuse is
    # not one (the passport rule flipped a blocked 'Yes' back, Ministry Brands).
    try:
        if _false_legal_claim(engine, field, str(row)):
            return ""
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_record_contradiction.legal")
    obs.event("answer.record_contradiction", level="WARNING", label=str(field.label or "")[:160],
              value=str(answer)[:60], corrected=str(row)[:60], reason=reason[:160])
    print(f"      [TRUTH-RECORD] {str(field.label or '')[:70]}: {str(answer)[:20]!r} kayda aykırı ({reason}); -> {row}")
    return str(row)


_LANGUAGE_NAMES = (
    "english", "german", "turkish", "russian", "spanish", "french", "dutch", "italian", "polish",
    "portuguese", "latvian", "lithuanian", "estonian", "hindi", "mandarin", "chinese", "cantonese",
    "arabic", "swedish", "danish", "norwegian", "finnish", "czech", "slovak", "romanian", "hungarian",
    "greek", "japanese", "korean", "ukrainian", "bulgarian", "croatian", "serbian", "slovenian",
    "hebrew", "persian", "urdu", "bengali", "vietnamese", "thai", "indonesian", "malay",
)


def _held_languages_only(engine: FormEngine, field: DetectedField, answer: str) -> str | None:
    """None when this is no language list; else the answer cut to held languages.

    3S Money: "What other languages can you speak fluently?" (Latvian /
    Spanish / Russian / ... / Other), read under the section heading
    "Education & Experience", was ticked "Russian" -- a language the applicant does not
    speak (2026-11-10). A language row is a record: only the profile's
    languages are ticked, else "Other", else nothing.
    """
    options = [str(o) for o in (field.options or []) if str(o).strip()]
    # A CURRENCY LIST IS NO LANGUAGE LIST. Lenovo's "Romanian Leu" was cut to
    # nothing as the language Romanian; the page agent then picked
    # "Australian Dollar" and the application went out with it (2026-11-14).
    _money_row = re.compile(r"(?i)\b(dollar|euro|pound|franc|krona|krone|kroner|zloty|złoty|forint|koruna|leu|lev|lira|peso|rupee|yen|yuan|dinar|dirham|rand|real|ruble|rouble|shekel|sheqel|won|baht|ringgit|dram|manat|afghani)\b")
    if re.search(r"(?i)\b(currency|währung|devise|moneda|valuta|para birimi)\b", str(field.label or "")) or (
        options and sum(bool(_money_row.search(o)) for o in options) * 3 >= len(options)
    ):
        return None
    # Nor is a list of origins: "White (for example: British, German, Greek)"
    # was erased as the language German (Metrolinx, 2026-12-25).
    if re.search(r"(?i)\b(?:race|racial\w*|ethnic\w*|ancestry|descent|nationalit\w*|citizenship)\b", str(field.label or "")) \
            and not re.search(r"(?i)\blanguages?\b|\bspeak\b", str(field.label or "")):
        return None
    lang_rows = [o for o in options if any(re.search(rf"(?i)\b{n}\b", o) for n in _LANGUAGE_NAMES)]
    if len(lang_rows) < 3:
        return None
    prefs = dict((dict(engine.profile_data or {})).get("preferences") or {})
    # The QUESTION says "fluently", not the neighbours: BNP's "LANGUAGE 3"
    # row read "Fluent" from the level list beside it, German A2 was refused
    # and English went into row 3 a second time (2026-11-12).
    label_text = str(field.label or "")
    asks = label_text if not re.search(r"(?i)\?|\b(?:which|what|speak|do you)\b", str(field.context_text or "")[:200]) or "?" in label_text \
        else f"{label_text} {str(field.context_text or '')[:200]}"
    # "Language Fluency" ticked German A2 (2026-12-27).
    fluent_only = bool(re.search(r"(?i)\bfluen(?:t|cy)|fluently|proficient|native\b", asks))
    held = set()
    for name in _LANGUAGE_NAMES:
        level = normalize_text(str(prefs.get(f"{name}_level") or ""))
        cefr = normalize_text(str(prefs.get(f"{name}_cefr") or ""))
        if level in {"", "none", "no"} and not cefr:
            continue
        # "Speak fluently" is not German A2.
        if fluent_only and (level in {"basic", "beginner", "elementary"} or cefr in {"a1", "a2"}):
            continue
        held.add(name)
    picked = [p.strip() for p in re.split(r"\|\||,", answer) if p.strip()]
    def lang_of(text: str) -> str:
        return next((n for n in _LANGUAGE_NAMES if re.search(rf"(?i)\b{n}\b", text)), "")
    if all((not lang_of(p)) or lang_of(p) in held for p in picked):
        return answer
    # A single-language row holds ONE record; the held list is not its answer.
    if not getattr(field, "multiple", False) and field.kind in {"select", "combobox", "radio"}:
        return ""
    # ONE ROW PER LANGUAGE. DLL's 400-row list ticked "English, Old", "Creoles
    # and pidgins, English based" and every English region with it (2026-12-08).
    def row_rank(text: str, name: str) -> int:
        said = normalize_text(text)
        if said == name:
            return 0
        if re.search(r"\b(?:old|middle|ancient|creoles?|pidgins?|based|ottoman|low|swiss|sign)\b", said):
            return 9
        if re.match(rf"{name}\b", said):
            return 1 if re.search(r"united kingdom|\buk\b|germany", said) or applicant.home().named_in(said) else 2
        return 3
    keep = []
    for name in sorted(held, key=_LANGUAGE_NAMES.index):
        rows = sorted((row_rank(o, name), i, o) for i, o in enumerate(lang_rows) if lang_of(o) == name)
        if rows and rows[0][0] < 9:
            keep.append(rows[0][2])
    if not keep:
        other = next((o for o in options if re.fullmatch(r"(?i)\s*other\b.*", o)), "")
        keep = [other] if other and field.kind in {"checkbox_group", "checkbox", "select", "combobox"} else []
    return "||".join(keep)


_REMOTE_ONLY_RX = re.compile(
    r"(?i)(?=.*\b(?:only|exclusively|strictly|nur|uniquement|solo|solamente)\b)(?=.*\b(?:remote(?:ly)?|from home|telework\w*|home.?office)\b)"
)
_MODE_RX = re.compile(r"(?i)hybrid|on.?site|office|in.?person|relocat|flexib|presencial|vor ort")


def _no_experience_row(field: DetectedField) -> str:
    """The one row of an experience list that says he has not done it, else ''."""
    if not re.search(r"(?i)\bexperience\b", str(field.label or "")) or str(field.kind or "") not in {"select", "combobox", "radio"}:
        return ""
    rows = [str(o) for o in (field.options or []) if re.match(
        r"(?i)\W*(?:i (?:have not|haven.?t|have never|have no|do not have|don.?t have)\b|no (?:prior |previous |relevant )?experience\b|none\W*$)", str(o))]
    return rows[0] if len(rows) == 1 else ""


def _without_remote_only(field: DetectedField, answer: str) -> str:
    """The applicant relocates and works hybrid or on site: "only remote" is never their.

    The model added "I would only work remotely" beside "My current country of
    residence" on a SmartRecruiters "Where are you allowed to work?" list
    (Kanz, 2026-12-21). A list answer drops the row; a single answer moves to
    the list's hybrid/on-site row, or is left unanswered when there is none.
    """
    if str(field.kind or "") not in {"select", "combobox", "radio", "radio_group", "checkbox_group"}:
        return answer
    parts = [p.strip() for p in str(answer or "").split("||") if p.strip()]
    if not any(len(p) <= 120 and _REMOTE_ONLY_RX.search(p) for p in parts):
        return answer
    keep = [p for p in parts if not _REMOTE_ONLY_RX.search(p)]
    if keep:
        return "||".join(keep)
    alt = next((str(o) for o in (field.options or [])
                if _MODE_RX.search(str(o)) and not _REMOTE_ONLY_RX.search(str(o))), "")
    return alt


_EMPLOYER_POLICY_RX = re.compile(r"(?i)^\W*i (?:hereby )?(?:understand|acknowledge|recogni[sz]e) (?:and (?:agree|accept|acknowledge) )?that\b")
_STATUS_NOUN_RX = re.compile(
    r"(?i)\b(?:citizen\w*|nationality|passport|visas?|sponsor\w*|immigration|green ?card|residen\w+|(?:work|residence) permit"
    r"|(?:authori[sz]\w+|eligib\w+|right|entitled|permitted|allowed|legally)\s+(?:to\s+)?(?:legally\s+)?(?:work|live|be employed|employment)"
    r"|work authori[sz]ation)\b")


#: "Yes, with company sponsorship" (Invesco, beside "Yes, without restrictions"
#: and "No"): the row that says exactly what is true abroad. "I will require
#: employer sponsorship" beside bare Yes / No is the same row (Jobylon, 2026-12-28).
_SPONSORED_YES_RX = re.compile(
    r"(?i)^\W*i (?:will |would )?(?:require|need)\b(?!.{0,40}\b(?:no|not|without)\b).{0,40}\bsponsor"
    r"|^\s*yes\b(?!.{0,60}\b(?:without|not|no|don.?t)\b)[\s,:;–-]*(?:but\s+|only\s+)?"
    r"(?:with|if|(?:i\s+)?(?:will |would )?(?:need|require)\w*)\b.{0,40}\bsponsor")


def _certification_row(field: DetectedField) -> str:
    """The "I acknowledge" row of a statement that only certifies the answers."""
    from ..ai.legal_claim import certifies_answers_only
    if field.kind not in {"select", "combobox", "radio"} or not certifies_answers_only(str(field.label or "")):
        return ""
    options = [str(o) for o in (field.options or []) if str(o).strip()]
    rows = [o for o in options if re.match(
        r"(?i)\s*(?:yes,? )?i (?:acknowledge|agree|accept|certify|confirm|attest)\b", o) and not re.search(r"(?i)\bnot\b", o)]
    return rows[0] if len(rows) == 1 and len(options) <= 4 else ""


def _false_legal_claim(engine: FormEngine, field: DetectedField, answer: str) -> str:
    """Name the untrue statement this answer would make, or "".

    THE LAST GATE, AND DELIBERATELY THE DUMBEST ONE. It knows nothing about
    which layer produced the answer: policy, local memory, a model or a
    learned row all arrive here, and a legal claim is read from the sentence
    it would be attached to. The live failure it exists for:

        "This role requires EU/German citizenship (EU/German passport
         required - a work or residence permit does not qualify). Do you meet
         this requirement?"   -> Yes

    A permit noun plus a requirement verb made it the sponsorship question,
    whose honest answer IS Yes -- and the Yes landed on a citizenship claim.
    A classifier fix alone would leave the next wording of it unguarded.
    """
    if _SPONSORED_YES_RX.match(str(answer or "")):
        return ""
    label = str(field.label or "")
    context = str(field.context_text or "")
    # "SELECT THE TYPE OF SPONSORSHIP YOU REQUIRE, OR OTHER" already says one is
    # needed: "Other" denies nothing. The named rows (H1-B Transfer, OPT, H4)
    # are statuses he does not hold and stay refused (Arch, 2026-12-27).
    if normalize_text(str(answer or "")) in {"other", "others", "other visa", "other not listed"} and re.search(
            r"(?i)\b(?:type|kind|form) of (?:visa |work |employment |immigration )?(?:sponsorship|visa)\b.{0,20}\b(?:require|need)", label):
        return ""
    # TICKING "I HAVE READ" CLAIMS ONLY THE READING. Saab's privacy notice
    # above it mentioned citizenship; the box was refused three times and
    # the application stopped.
    if _is_read_acknowledgement(label):
        return ""
    # "I UNDERSTAND THAT <the employer's policies>" NAMES NO STATUS OF HIS.
    # "My eligibility for specific terms ... of employment must be confirmed in
    # writing" was read as a work permit and the last page refused (2026-12-26).
    if _EMPLOYER_POLICY_RX.search(label) and not _STATUS_NOUN_RX.search(label):
        return ""
    # AN AGE BRACKET IS NOT A STATUS CLAIM, even led by "If you require a work
    # permit": ASML's "under 30 / above 30" (Dutch HSM threshold, 2026-11-28).
    from ..ai.legal_claim import asks_age_bracket
    if asks_age_bracket(label):
        return ""
    # WHERE HE WILL WORK FROM IS A PLACE, NOT A PASSPORT. Finom's "Which
    # location do you plan to work from?" offers "European Union (EU) / EEA";
    # the relocation answer was refused as a citizenship claim three runs in
    # a row. A question with no status noun asks for a location.
    if re.search(
        r"(?i)\b(plan(?:ning)? to (?:work|be based|live)|work from|be based|location do you|where (?:will|would|do) you (?:work|be based|live)|preferred (?:work )?location)\b",
        label,
    ) and not re.search(r"(?i)\b(citizen|passport|nationality|permit|visa|authori[sz]ed|right to work|eligible)\b", label):
        return ""
    if answer_claims_unheld_citizenship(
        label, context, answer, citizenship=_applicant_citizenship(engine),
    ):
        return "citizenship/passport the applicant does not hold"
    # A STATUS LIST IS ANSWERED BY THE STATUS HE HAS. "Please select your
    # residency status:" (People First Bank) holds no work/live verb, so no
    # claim was read and "Working Visa" / "Permanent Resident" would pass.
    # A row asserting residence, a visa or a permit the applicant lacks is refused.
    if re.search(
        r"(?i)\b(?:residen(?:cy|tial|ce)|immigration|visa|citizenship|work(?:ing)? rights?|work authori[sz]ation)\s+status\b"
        r"|\bstatus\b.{0,30}\b(?:australia|new zealand|canada|united states|united kingdom)\b",
        label,
    ):
        said = normalize_text(answer)
        negative = re.search(
            r"\b(?:none|neither|not|no|non|other|require\w*|need\w*|sponsor\w*|without)\b", said,
        ) or applicant.names_own_place(said)
        if not negative and re.search(
            r"\b(?:citizen\w*|resident|residency|visa|permit|holder|eligible|authori[sz]ed|work rights|working rights)\b", said,
        ):
            return "a residency/visa status the applicant does not hold (status list)"
    # The mirror image: denying a permit the applicant does need. "Do you require
    # sponsorship?" -> No is the same lie told backwards.
    if _asks_whether_a_permit_is_needed(label) and not answer_states_permit_need(answer):
        intent = classify_intent(
            label, context, kind=field.kind, options=list(field.options or []),
        )
        if intent == "VISA_SPONSORSHIP":
            plan = plan_from_profile_object(
                intent, options=list(field.options or []),
                profile=engine.answer_engine.profile, job=engine.job,
                required=field.required, question=label,
                profile_data=dict(engine.profile_data or {}), kind=field.kind,
            )
            expected = str((plan or {}).get("value") or "").strip()
            if expected and is_affirmative_answer(expected) and normalize_text(expected) != normalize_text(answer):
                return "no permit needed, when sponsorship is required"
    # And the claim itself, read from the sentence rather than from whatever
    # intent it was given. Crossjoin's "Are you legally authorized and fully
    # completed the legalization process to work and live in Portugal?" was
    # classified UNKNOWN, so the model named its own intent and answered Yes;
    # a gate that asks the classifier would have agreed with it.
    claim, truth = legal_truth_from_profile(
        label, profile=engine.answer_engine.profile, job=engine.job,
        profile_data=dict(engine.profile_data or {}), context=context,
    )
    if claim is not None and truth is not None:
        # "I agree" under a statement signs the statement (2026-12-27).
        affirmative = is_affirmative_answer(answer) or bool(
            re.match(r"(?i)\s*i (?:agree|acknowledge|accept|certify|confirm|attest)\b", str(answer or "")))
        if claim.topic == PERMIT_NEEDED:
            if truth and affirmative and re.search(
                    r"(?i)\bi (?:do not|don['\u2019]t|will not|won['\u2019]t) (?:currently |now )?(?:require|need)\b"
                    r"(?![^?]*\?)", label):
                return "signs that no sponsorship is needed"
            if truth and not answer_states_permit_need(answer):
                return "no permit needed, when sponsorship is required"
            # NEEDING IT LATER IS NOT HOLDING IT NOW. FLSmidth: "I am
            # authorized to work now, but will require sponsorship in the
            # future." states a need AND a current right the applicant does not have.
            if truth and answer_asserts_standing(answer) and not names_required_permit(answer):
                job_data = {"location": str(getattr(engine.job, "location", "") or "")}
                if not _no_permit_needed(job_data):
                    return "a legal standing the applicant does not hold (authorized now)"
        elif not truth and (affirmative or answer_asserts_standing(answer)):
            # A status list has no Yes row: "I have a valid right to work that
            # is not tied to a specific company" is the same claim in prose.
            return f"a standing the applicant does not hold ({claim.evidence})"
    elif field.options:
        # THE OPTION IS THE SENTENCE. Meat&More asks only "Geschiktheid:"
        # and offers "Ja ik ben toegelaten om te werken in het land waarin ik
        # solliciteer (werkvergunning / visa / burgerschap)"; the label held
        # no claim, a model picked Ja and nothing stopped it.
        own, own_truth = _option_claim(engine, answer)
        if own is not None and own_truth is False and own.topic != PERMIT_NEEDED and is_affirmative_answer(answer):
            return f"a standing the applicant does not hold ({own.evidence}, in the option)"
        # A ROW IS A SENTENCE ABOUT HIM, whatever the label asks. Moon Active's
        # "I currently have a valid legal right ..." and HappyRobot's "Yes, and I
        # already live in the location" were sent for jobs abroad (2026-11-03).
        # "I am located in the EEA/UK and consent ..." beside "I am not located in the
        # EEA/UK": false wherever the job is (RevenueCat, 2026-12-28).
        if _LIVES_IN_REGION.search(str(answer)) and not applicant.names_own_place(answer):
            return "lives there, which he does not (the row itself)"
        job_data = {"location": str(getattr(engine.job, "location", "") or "")}
        if not _no_permit_needed(job_data):
            if answer_asserts_standing(answer):
                return "a legal standing the applicant does not hold (the row itself)"
            # SAP: "Citizen or otherwise authorized to work without visa".
            if re.match(r"(?i)\s*(?:citizen|authori[sz]ed|eligible|permanent resident)\b", str(answer)) and not (
                    re.search(r"(?i)\bnot\b", str(answer)) or applicant.names_own_place(answer)):
                return "a legal standing the applicant does not hold (status row)"
            if re.search(r"(?i)\bi already have an active\b", str(answer)):
                return "something the record does not hold (the row itself)"
            if re.search(r"(?i)\b(?:already|currently)\s+(?:live|reside|based|located)\b", str(answer)) and not re.search(
                r"(?i)\b(?:not|don.?t|do not|outside)\b.{0,20}\b(?:live|reside|based|located)\b"
                r"|\b(?:live|reside|based|located)\s+outside\b", str(answer)):
                return "lives there, which he does not (the row itself)"
    # PROSE SPEAKS FOR HIM TOO, WHATEVER THE BOX ASKS. Dye & Durham's
    # "Additional Details" went out "...I am fully authorized to work in
    # Canada..." from a model (2026-11-19): no legal label, so nothing above
    # read it. A sentence that claims a standing the applicant lacks, or denies the
    # sponsorship the applicant needs, is refused for a job outside Türkiye.
    if not field.options and len(str(answer or "")) >= 25:
        job_data = {"location": str(getattr(engine.job, "location", "") or "")}
        if not _no_permit_needed(job_data):
            said = normalize_text(answer)
            for sentence in re.split(r"(?<=[.!?;])\s+", str(answer)):
                if answer_asserts_standing(sentence) and not applicant.names_own_place(sentence):
                    return f"a legal standing the applicant does not hold (in the text: {sentence.strip()[:80]})"
            if re.search(r"\b(?:do not|don t|dont|will not|won t|would not|never|no longer)\s+(?:require|need)\w*\b.{0,40}\b(?:sponsor\w*|visa|work permit|permit)\b", said):
                return "denies the sponsorship he needs (in the text)"
    return ""


def _without_false_sentences(engine: FormEngine, field: DetectedField, answer: str) -> str:
    """The prose with every sentence the last gate refuses taken out, or ""."""
    kept = [s for s in re.split(r"(?<=[.!?;])\s+", str(answer or "").strip())
            if s.strip() and not _false_legal_claim(engine, field, s if len(s) >= 25 else s + " " * 25)]
    text = " ".join(kept).strip()
    if len(text) < 20 or _false_legal_claim(engine, field, text):
        return ""
    return text


def _option_claim(engine: FormEngine, option: str) -> tuple[Any, bool | None]:
    """The legal claim an option row makes by itself, and whether it is true."""
    return legal_truth_from_profile(
        option, profile=engine.answer_engine.profile, job=engine.job,
        profile_data=dict(engine.profile_data or {}),
    )


#: A question about what the applicant wants to be paid, in any of the words
#: the forms use for it.
#: ISO codes a pay box's currency control shows as its placeholder/label.
_CURRENCY_CODES = frozenset(
    "usd eur gbp try inr aud cad chf pln sek nok dkk czk huf ron aed sgd nzd jpy cny zar brl mxn".split()
)

_PAY_QUESTION_RX = re.compile(
    r"salary|compensation|\bpay\b|\bwage|rate of pay|pay rate|hourly rate"
    r"|remuneration|gehalt|verguetung|vergutung|loon|salaire|stipendio|sueldo"
    r"|salario|maas|ucret",
    re.I,
)
#: Money the applicant would be quoting in somebody else's currency.
_MONEY_TOKENS = {
    "try": ("try", "tl", "turkish lira", "turkish liras", "lira", "₺"),
    "eur": ("eur", "euro", "euros", "€"),
    "gbp": ("gbp", "pound", "pounds", "sterling", "£"),
    "usd": ("usd", "us dollar", "us dollars", "american dollar"),
    "cad": ("cad", "canadian dollar", "canadian dollars"),
    "chf": ("chf", "swiss franc", "swiss francs"),
    "pln": ("pln", "zloty", "zlotych"),
    "sek": ("sek", "swedish krona"),
    "dkk": ("dkk", "danish krone"),
    "nok": ("nok", "norwegian krone"),
    "czk": ("czk", "koruna"),
    "huf": ("huf", "forint"),
    "ron": ("ron", "leu", "lei"),
}


def _quoted_currency(answer: str) -> str:
    """The currency this answer names, or "" when it names none."""
    said = f" {normalize_text(answer)} "
    for code, tokens in _MONEY_TOKENS.items():
        for token in tokens:
            needle = normalize_text(token)
            if needle and f" {needle} " in said:
                return code
    return ""


def _foreign_pay_quote(engine: FormEngine, field: DetectedField, answer: str) -> str:
    """A pay answer denominated in a currency this job does not pay in.

    A Workday help-desk advert in Detroit asked "What is your desired rate of
    pay?", the wording reached no policy, and the model wrote a paragraph
    ending "around 15,000-20,000 Turkish Lira per month" into an American
    application. The figure belongs to app/country_pay.py; whatever writes the
    box, it may not quote another country's money.
    """
    question = f"{field.label} {str(field.context_text or '')[:200]}"
    if not _PAY_QUESTION_RX.search(question):
        return ""
    quoted = _quoted_currency(answer)
    if not quoted:
        return ""
    try:
        from app.country_pay import annual_for, country_of, currency_in_question

        location = str(getattr(engine.job, "location", "") or "")
        local = str(annual_for(country_of(location))[1] or "").casefold()
        asked = str(currency_in_question(question, local_currency=local) or "").casefold()
    except Exception as exc:  # noqa: BLE001 - a guard must never raise
        obs.swallowed(exc, "_foreign_pay_quote")
        return ""
    wanted = asked or local
    if not wanted or quoted == wanted:
        return ""
    return f"pay quoted in {quoted.upper()} on a {wanted.upper()} job"


def _truthful_replacement(engine: FormEngine, field: DetectedField) -> str:
    """The policy's own answer for this question, when it has one."""
    question = str(field.label or "")
    # The row that says the true thing in its own words ("Nee ik ben niet
    # toegelaten...") when the label is no question at all.
    for option in list(field.options or []):
        own, own_truth = _option_claim(engine, str(option))
        if (own is not None and own_truth is False and own.topic != PERMIT_NEEDED
                and not is_affirmative_answer(str(option))
                and not _false_legal_claim(engine, field, str(option))):
            return str(option)
    # A STATUS LIST'S TRUE ROW IS THE ONE THAT NEEDS THE PERMIT. Camunda's
    # "select the status that allows you to work and live in that Country"
    # offers citizen / work visa / "I require sponsorship"; the citizen row
    # was refused and nothing replaced it (2026-11-14).
    status_rows = [str(o) for o in (field.options or [])]
    if len(status_rows) >= 2 and not any(bool_value(r) is not None for r in status_rows):
        for row in status_rows:
            if answer_states_permit_need(row) and not _false_legal_claim(engine, field, row):
                return row
    # THE QUESTION'S OWN TRUTH IS NO: its "No, ..." row says it. team.blue's
    # "legal right to work ... without requiring employer visa sponsorship?"
    # offered "No, I would require visa sponsorship"; that row reads as the
    # permit-need claim, the loop above skipped it and the run stopped.
    if field.options:
        claim, truth = legal_truth_from_profile(
            question, profile=engine.answer_engine.profile, job=engine.job,
            profile_data=dict(engine.profile_data or {}), context=str(field.context_text or ""),
        )
        if claim is not None and truth is False and claim.topic != PERMIT_NEEDED:
            from ..ai.option_matching import no_option
            row = no_option(list(field.options or []))
            if row and not _false_legal_claim(engine, field, str(row)):
                return str(row)
        # HE NEEDS IT NOW. talentglade: "Will you need employer support to
        # obtain or maintain your right to work in Germany?" -- No support
        # needed / Yes, now / Possibly in the future / Not sure. The refused
        # "No" had no replacement and eight applications stopped (2026-11-06).
        if claim is not None and truth is True and claim.topic == PERMIT_NEEDED:
            rows = [str(o) for o in (field.options or [])]
            yes_rows = [r for r in rows if is_affirmative_answer(r) or re.match(r"(?i)\s*(?:yes|ja|oui|s[ií]|evet)\b", r)]
            row = next((r for r in yes_rows if re.search(r"(?i)\b(?:now|currently|immediately|jetzt|sofort|maintenant|ahora)\b", r)), None) \
                or next((r for r in yes_rows if not re.search(r"(?i)\b(?:future|later|maybe|possibly|not sure)\b", r)), None)
            if row and not _false_legal_claim(engine, field, row):
                return row
    intent = classify_intent(
        field.label, field.context_text, kind=field.kind,
        options=list(field.options or []),
    )
    answer = ""
    if intent not in {"UNKNOWN", ""}:
        try:
            plan = plan_from_profile_object(
                intent, options=list(field.options or []),
                profile=engine.answer_engine.profile, job=engine.job,
                required=field.required, question=question,
                profile_data=dict(engine.profile_data or {}), kind=field.kind,
            )
            answer = engine._agent_plan_answer(plan, field) if plan else None
        except Exception as exc:  # noqa: BLE001 - the veto must not raise
            obs.swallowed(exc, "truthful_replacement")
            answer = ""
    if answer and not _false_legal_claim(engine, field, str(answer)):
        return str(answer)
    return _honest_status_row(engine, field)


_LIVES_IN_REGION = re.compile(
    r"(?i)\bi(?: am|['\u2019]m) (?:currently )?(?:located|based|living|resident|residing) in (?:the )?"
    r"(?:e\.?e\.?a|e\.?u\b|european|europe|u\.?k|united|u\.?s\b|canad)")


def _honest_status_row(engine: FormEngine, field: DetectedField) -> str:
    """THE ROW THAT SAYS HE IS NOT AUTHORIZED AND NEEDS SPONSORSHIP.

    Roechling: "Yes, I am citizen / Yes, I have a visa which doesn't require
    sponsorship / No currently / No, i require company sponsorship"; FLSmidth:
    "... authorized ... do not require / authorized now, but will require
    in the future / I am not currently authorized and would require visa
    sponsorship". Both rows were refused, no replacement was found and the
    jobs stopped (2026-11-10). Among the rows the last gate lets through, the
    one denying the right AND naming the sponsorship need is the truth.
    """
    rows = [str(o) for o in (field.options or []) if str(o).strip()
            and not re.fullmatch(r"(?i)\s*(?:select(?: one)?|please select|choose|--+)\s*", str(o))]
    outside = next((r for r in rows if re.search(
        r"(?i)\bi(?: am|['\u2019]m) not (?:currently )?(?:located|based|living|resident|residing) in\b", r)), "")
    if outside and any(_LIVES_IN_REGION.search(r) for r in rows) and not _false_legal_claim(engine, field, outside):
        return outside
    if not rows or not re.search(
        r"(?i)\b(?:visa|sponsor\w*|permit|authori[sz]\w*|right to work|legal(?:ly)?|eligib\w*|citizen\w*)\b",
        f"{field.label} {' '.join(rows)}",
    ):
        return ""
    allowed = [r for r in rows if not _false_legal_claim(engine, field, r)]
    if not allowed:
        return ""
    def score(row: str) -> int:
        said = normalize_text(row)
        points = 0
        if re.search(r"\b(?:not|no|don t|do not|cannot|can t|without)\b", said):
            points += 2
        if re.search(r"\b(?:require\w*|need\w*|sponsor\w*)\b", said):
            points += 2
        # "I am currently located outside the country where this role is based and
        # am seeking relocation" (Pave Bank, 2026-12-28).
        if re.search(r"\b(?:located|based|living|live|reside) outside\b", said):
            points += 3
        if answer_asserts_standing(row):
            points -= 5
        if re.search(r"\b(?:future|later|maybe|possibly|not sure|unsure)\b", said):
            points -= 1
        return points
    best = max(allowed, key=score)
    if score(best) >= 3:
        return best
    # "Italian Citizen / European Union Citizen / Indefinite leave to remain /
    # Student permit / other": every named status is one he does not hold, so
    # the list's own "other" is the true row (Siemens, 2026-12-25).
    other = next((r for r in allowed if re.fullmatch(r"(?i)\W*(?:other|none of (?:the above|these)|sonstige[srn]?|altro|autre|otro)\W*", r)), "")
    return other if other and len(rows) >= 3 and len(rows) - len(allowed) >= 2 else ""


_MONTH_EN = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)


def _date_part_of_field(field: DetectedField) -> str:
    """"day" / "month" / "year" when this control is one piece of a date."""
    part = str(getattr(field, "date_part", "") or "")
    if part:
        return part
    if str(field.kind or "") not in {"select", "combobox", "text"}:
        return ""
    # A label that ENDS IN A WHOLE MASK is a whole date: "Desired Start Date
    # d MMM yyyy" ends in "yyyy" and was cut to the year "2026".
    from .common import date_mask
    if date_mask(str(field.label or "").casefold()):
        return ""
    words = normalize_text(str(field.label or "")).split()
    dom = str(getattr(field, "dom_id", "") or "").casefold()
    for name, vocab in FormEngineConstants._DATE_SECTION_WORDS.items():
        if (words and words[-1] in vocab) or dom.startswith(f"{name}-") or dom.startswith(f"{name}_"):
            return name
    return ""


#: "Please list persons, at least 2, we may contact who know your qualifications."
_PEOPLE_TO_CONTACT_RX = re.compile(
    r"(?i)\b(?:list|provide|name|give|enter)\b.{0,30}\b(?:persons?|people|individuals|contacts)\b.{0,60}\b(?:contact|know|vouch|speak)")


def _date_for_part(field: DetectedField, answer: str) -> str:
    """ONE PART OF A DATE TAKES ONE PART OF THE ANSWER.

    Oracle draws "Date Available" as three pickers (Month / Day / Year). The
    policy's answer is a whole date, and "2026-09-23" was typed into each: the
    month stayed empty, the day showed "2", and Submit was refused.
    """
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(answer or "").strip())
    part = _date_part_of_field(field) if match else ""
    if not part:
        return answer
    year, month, day = (int(x) for x in match.groups())
    wanted = {"year": str(year), "month": _MONTH_EN[month - 1], "day": str(day)}[part]
    options = [str(o) for o in (field.options or []) if str(o).strip()]
    if options:
        for option in options:
            text = normalize_text(option)
            if part == "month" and (text.startswith(_MONTH_EN[month - 1][:3].casefold())
                                    or (text.isdigit() and int(text) == month)):
                return option
            if part != "month" and text.isdigit() and int(text) == int(wanted):
                return option
    # A TYPED MONTH IS A NUMBER; only a list spells it out. Workday's CC-305
    # spin box was already dated today when "December" was typed over the 12:
    # the month went empty and AIG stopped after five minutes (2026-12-27).
    if part == "month" and str(field.kind or "") not in {"select", "combobox"}:
        return f"{month:02d}"
    return wanted


def _link_without_scheme(field: DetectedField) -> str:
    """The parsed CV's "linkedin.com/in/x" as the address the box asks for.

    Oracle refuses "Link 1" without "http://" only at Submit, two pages later
    (2026-12-25).
    """
    value = str(field.value or "").strip()
    if field.kind not in {"text", "url"} or not re.match(
            r"(?i)\W*(?:link|url|website|web site|web page|homepage|portfolio|linkedin|github)\b", str(field.label or "")):
        return ""
    if not re.fullmatch(r"(?i)(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?", value) or "@" in value:
        return ""
    return "https://" + value


def _has_survey_consent_box(fields: list[DetectedField]) -> bool:
    """Is there a tick box consenting to the processing of survey answers?"""
    for other in fields or []:
        if str(getattr(other, "kind", "") or "").casefold() not in {"checkbox", "radio"}:
            continue
        text = normalize_text(str(getattr(other, "label", "") or ""))
        if re.search(r"consent|agree|authori[sz]e|einwillig", text) and re.search(
            r"demographic|survey|self[\s-]*identif|diversity|equal\s+opportunit|\beeo",
            text,
        ):
            return True
    return False


#: "I have no German postcode" -- a box that says the applicant's address is
#: not in the site's country.
_NO_LOCAL_POSTCODE_RX = re.compile(
    r"\b(?:keine?|kein|no|not|don'?t|do not|without|pas de|geen|sin|nessun)\b.{0,40}?"
    r"\b(?:postleitzahl|plz|post ?code|zip(?: code)?|postal code|code postal|c[oó]digo postal|cap)\b",
    re.I,
)
_CONSENT_STATEMENT_RX = re.compile(
    r"\b(?:i\s+)?(?:agree|accept|consent|acknowledge|ga akkoord|akkoord|stimme|einverstanden|acepto|accetto|j'accepte|kabul)",
    re.I,
)
_CONSENT_OBJECT_RX = re.compile(
    r"privacy|terms|conditions|voorwaarden|datenschutz|privacidad|confidentialit|gizlilik|personal data|persoonsgegevens|data protection",
    re.I,
)
#: An opt-in to more mail is not part of an application: job alerts,
#: newsletters, "similar offers by e-mail". The future-roles/talent-pool
#: retention box has its own policy and is not matched here.
_MAIL_OPT_IN_RX = re.compile(
    r"newsletter|marketing|job ?alerts?|(?:similar|ähnliche|vergleichbare)\s+(?:jobs?|job ?offers|jobangebote|stellen\w*|positions|vacatures)"
    r"|(?:jobangebote|stellenangebote|job offers|vacatures|offres)\s+(?:per|by|via|par)\s+e-?mail"
    r"|keep me (?:informed|updated)|receive (?:e-?mails|updates|news)",
    re.I,
)


_NOT_EU_CITIZEN_RX = re.compile(
    r"\b(?:i am|i'm|i\s+am)\s+not\s+(?:an?\s+)?(?:eu|eea|european union|european)\s+(?:citizen|national)"
    r"|nem vagyok eu|kein(?:e)? eu[- ]?b(?:u|ü)rger|ich bin kein(?:e)? eu|je ne suis pas citoyen (?:de l')?ue"
    r"|no soy ciudadano (?:de la )?ue|non sono cittadino (?:dell')?ue|ab vatanda(?:s|ş)[iı] de(?:g|ğ)ilim",
    re.I,
)


_LEGAL_DOCUMENT_RX = re.compile(
    r"kvkk|ayd[ıi]nlatma|r[ıi]za|privacy|gdpr|data protection|datenschutz|consent|terms|policy|einwilligung|"
    r"confidentialit|privacidad|toestemming", re.I)


def _each_box_required(engine: FormEngine, field: DetectedField) -> bool:
    """Every box of the group is marked required on its own.

    Mars Athletic (Peoplise) names two documents, "Aydınlatma Metni" and "Açık
    Rıza Metni", each data-isrequired: the model ticked the first as if they
    were choices of one question (2026-12-25).
    """
    try:
        return bool(engine._scope.evaluate(
            """key => {
              const boxes = [...document.querySelectorAll('[data-eaa-checkbox-group="' + key + '"]')];
              const must = b => b.required || b.getAttribute('aria-required') === 'true'
                || /^true$/i.test(b.getAttribute('data-isrequired') || '');
              return boxes.length >= 2 && boxes.every(must);
            }""",
            str(field.key or ""),
        ))
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_each_box_required")
        return False


def _checkbox_policy(engine: FormEngine, field: DetectedField) -> tuple[str, str] | None:
    """Two boxes the record answers without a model.

    Michael Page: "Ich habe keine deutsche Postleitzahl" stayed unticked under
    a Turkish 34000 (a real German PLZ, Bad Arolsen), and "Ich möchte ähnliche
    Jobangebote per E-Mail erhalten" was ticked by the model.
    """
    label = str(field.label or "")
    # A BOX THAT SAYS "I AGREE TO THE PRIVACY TERMS" IS A CONSENT, in any
    # language. VanRoey's "Privacy" / "Ik ga akkoord met de privacyvoorwaarden"
    # was classified WORK_AUTHORIZATION from the advert around it and answered
    # "No"; the box stayed empty and the job stopped three times.
    said = " ".join([label, *[str(o) for o in (field.options or [])]])
    if (
        _CONSENT_STATEMENT_RX.search(said) and _CONSENT_OBJECT_RX.search(said)
        and not _MAIL_OPT_IN_RX.search(said)
        and not re.search(r"\b(?:do not|don'?t|niet|nicht|no)\s+(?:agree|accept|akkoord|einverstanden|acepto)", said, re.I)
    ):
        if field.options:
            # A "No" row is the refusal, never ticked with the "Yes" (LeoVegas:
            # "Yes||No" on its talent-pool consent).
            keep = [str(o) for o in field.options if not _MAIL_OPT_IN_RX.search(str(o))
                    and not re.match(r"(?i)\s*(no|nein|non|nee|hayir|hayır|nie|ne|i do not|i don'?t|do not|decline|disagree)\b", str(o))]
            if not keep:
                return None
            return "||".join(keep), "APPLICATION_PRIVACY_CONSENT"
        return "Yes", "APPLICATION_PRIVACY_CONSENT"
    if len(field.options or []) >= 2 and _LEGAL_DOCUMENT_RX.search(said) and _each_box_required(engine, field):
        return "||".join(str(o) for o in field.options), "APPLICATION_PRIVACY_CONSENT"
    if field.options:
        return None
    # A BOX THAT DENIES EU CITIZENSHIP IS TRUE FOR HIM. Randstad (traffit):
    # "I am not an EU citizen / Nem vagyok EU állampolgár" stayed unticked; a
    # model answered it with a sentence the box cannot take.
    if _NOT_EU_CITIZEN_RX.search(label):
        citizenship = normalize_text(str(_applicant_citizenship(engine) or ""))
        eu = {"austria", "belgium", "bulgaria", "croatia", "cyprus", "czechia", "czech republic",
              "denmark", "estonia", "finland", "france", "germany", "greece", "hungary", "ireland",
              "italy", "latvia", "lithuania", "luxembourg", "malta", "netherlands", "poland",
              "portugal", "romania", "slovakia", "slovenia", "spain", "sweden"}
        if citizenship:
            return ("No" if citizenship in eu else "Yes"), "NOT_EU_CITIZEN_STATEMENT"
    if _NO_LOCAL_POSTCODE_RX.search(label):
        return ("No" if applicant.names_own_place(label) else "Yes"), "NO_LOCAL_POSTCODE"
    if not field.required and _MAIL_OPT_IN_RX.search(label):
        return "No", "MAIL_OPT_IN_DECLINED"
    return None


_CHECKLIST_QUESTION_RX = re.compile(
    r"\b(which|what)\b.*\b(have you|do you|did you|are you)\b|select all|all that apply|check all|tick all",
    re.I,
)
_CHECKLIST_NONE_RX = re.compile(r"^\s*(none|no(ne)? of (the|these) above|other|n/?a|not applicable|hi[cç]biri)\b", re.I)


#: A practice a tick list names, and the tools in the record that are it.
_CHECKLIST_TOOL_ALIASES = {
    "virtualisation": ("vmware", "proxmox", "hyper-v", "esxi", "vsphere"),
    "virtualization": ("vmware", "proxmox", "hyper-v", "esxi", "vsphere"),
    "networking": ("network", "networks", "dns", "dhcp", "firewall"),
    "monitoring": ("zabbix", "nagios", "grafana", "prometheus"),
    "scripting": ("powershell", "python", "bash"),
    "cloud": ("azure", "aws", "gcp"),
}


def _profile_checklist(engine: FormEngine, field: DetectedField) -> tuple[str, str] | None:
    """A "which of these have you used" list ticks every row the profile names.

    Playson (Ashby): "Which operating systems have you supported in a work
    environment?" macOS / Windows / Linux / None -- the model ticked only
    Windows for an applicant who ran Windows AND Linux servers. A tick list is
    many answers; each row the record names is one of them.
    """
    if field.kind != "checkbox_group" or len(field.options or []) < 2:
        return None
    if not _CHECKLIST_QUESTION_RX.search(str(field.label or "")):
        return None
    # A SKILL LIST TAKES EVERY ROW (owner, 2026-10-25: "bunlar da full"):
    # the skill-checklist policy claims them all; picking only the rows the
    # record names left Ultahost's virtualization list at "Proxmox".
    try:
        from ..ai.skill_checklist import skill_checklist_value
        if skill_checklist_value(str(field.label or ""), list(field.options or []), field.kind):
            return None
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "profile_checklist.skill_list")
    # LANGUAGES ARE NOT A SKILLS LIST. bridge351 "What languages do you
    # speak?" ticked Portuguese/French/Dutch/Spanish: the whole profile names
    # languages in other roles (job locales, preferences). Language lists have
    # their own owner (_language_list_answer) with levels.
    if re.search(r"\blanguage|\bsprache|\bidioma|\blangue|\btaal\b|\bdil\b", str(field.label or ""), re.I):
        return None
    # Nor a list of offices: every site is wanted (policy_location). "Which
    # locations are you applying for?" ticked "Remote" alone (Prior Labs).
    if re.search(r"\b(?:locations?|offices?|cities)\b", str(field.label or ""), re.I):
        return None
    import json as _json

    data = dict(getattr(engine, "profile_data", {}) or {})
    evidence = {
        key: data.get(key) for key in (
            "work_experience", "education", "certifications", "skills", "skills_years",
            "technical_skills", "tools", "summary",
        ) if data.get(key)
    }
    # skills_years keys are snake_case ("windows_server"): Rauland's
    # "Windows Server" row was never ticked for an applicant with 3 years.
    record = normalize_text(_json.dumps(evidence, ensure_ascii=False).replace("_", " "))
    if not record:
        return None

    def named(term: str) -> bool:
        return bool(term) and re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", record) is not None

    picked = []
    for option in field.options:
        text = str(option or "").strip()
        if not text or _CHECKLIST_NONE_RX.search(text):
            continue
        probe = normalize_text(text)
        # A vendor prefix is not the thing ("Microsoft Azure" = Azure), and a
        # practice is named by its tools (Virtualisation = VMware/Proxmox).
        core = re.sub(r"^(?:microsoft|amazon|google|ibm|oracle|cisco)\s+", "", probe)
        tools = _CHECKLIST_TOOL_ALIASES.get(core, ())
        if named(probe) or (core != probe and named(core)) or any(named(t) for t in tools):
            picked.append(text)
    if not picked:
        return None
    return "||".join(picked), "PROFILE_CHECKLIST"


#: Words that name the kind of thing a rating row is about, not the thing.
_RATING_GENERIC = frozenset(
    "and or of the with for in on to based systems system tools tool similar platforms platform "
    "understanding fundamentals knowledge experience skills skill microsoft management "
    "administration services service".split()
)
_STARS_RX = re.compile(r"^[\s⭐★☆️*]+$")


def _rating_ladder(engine: FormEngine, field: DetectedField) -> tuple[str, str] | None:
    """A star scale ("DevOps, ⭐" ... five stars) rated from the record.

    Tally's skills matrix: the model picked the first column -- one star --
    for DevOps, Linux, Ansible and monitoring, the applicant's daily work.
    A row the record names gets the second-highest step; a row it does not
    name gets the second-lowest (some exposure, not none).
    """
    options = [str(o or "") for o in list(field.options or [])]
    if field.kind != "radio" or len(options) < 3:
        return None
    label = str(field.label or "").strip()
    steps = []
    for option in options:
        text = option[len(label):] if label and option.startswith(label) else option
        text = text.strip(" ,:;-")
        if not text or not _STARS_RX.match(text):
            return None
        steps.append(len(re.findall(r"[⭐★]", text)))
    if steps != sorted(steps) or len(set(steps)) != len(steps):
        return None
    import json as _json

    data = dict(getattr(engine, "profile_data", {}) or {})
    record = normalize_text(_json.dumps({
        key: data.get(key) for key in (
            "work_experience", "education", "certifications", "skills", "skills_years",
            "technical_skills", "tools", "summary",
        ) if data.get(key)
    }, ensure_ascii=False))
    every = re.findall(r"[a-z0-9+#.]{3,}", normalize_text(label))
    # "System Administration" is all kind-words: then the kind IS the thing.
    words = [w for w in every if w not in _RATING_GENERIC] or [w for w in every if len(w) > 3]
    if not words or not record:
        return None
    # A practice is named by its tools: the record says Terraform/Ansible,
    # not "DevOps".
    aliases = {"devops": ("terraform", "ansible", "ci/cd", "cloud-init")}
    named = any(
        re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", record)
        for w in words for term in (w, *aliases.get(w, ()))
    )
    index = len(options) - 2 if named else 1
    return options[index], "PROFILE_RATING"


def _skip(ignored_optional: set, field: DetectedField, reason: str) -> None:
    """Every field the pass leaves alone says why, once (no silent skips)."""
    ignored_optional.add(field.fingerprint)
    from .. import trace
    if not trace.enabled():
        return
    seen = _SKIP_SAID.setdefault(field.fingerprint, set())
    if reason not in seen:
        seen.add(reason)
        print(f"      [ALAN-ATLANDI] {str(field.label or '')[:60]}: {reason}")
        obs.event("field.skipped", label=str(field.label or "")[:120], reason=reason,
                  required=bool(field.required), kind=str(field.kind or ""))


_SKIP_SAID: dict[str, set] = {}


_DECLINE_BOX_RX = re.compile(
    r"(?i)^(?:i (?:decline|prefer not|choose not|do not wish|don.t wish)|decline|prefer not)\b.{0,60}$"
)
_COUNTRY_FACT_INTENTS = {"RESIDENCE_COUNTRY", "NATIONALITY", "CITIZENSHIP_COUNTRY"}


def foreign_country_prefill(field: DetectedField) -> bool:
    """A country list holding a country that is not the applicant's, with
    Türkiye nowhere among its rows."""
    from ..country_names import is_home_country

    if field.kind != "select" or not str(field.value or "").strip() or not field.options:
        return False
    if classify_intent(field.label, field.context_text, kind=field.kind,
                       options=list(field.options or [])) not in _COUNTRY_FACT_INTENTS:
        return False
    if is_home_country(str(field.value)):
        return False
    return not any(is_home_country(str(o)) for o in field.options)


def reset_select_to_placeholder(engine, field: DetectedField) -> bool:
    """Put a native <select> back on its empty first row."""
    try:
        target = engine.field_locator(field.key)
        return bool(target.evaluate(r"""el => {
          if (el.tagName !== 'SELECT' || !el.options.length) return false;
          const first = el.options[0];
          const empty = !String(first.value || '').trim() || /^(-|0|-1)$/.test(String(first.value).trim())
            || /select|choose|v(ä|a)lj|w(ä|a)hl|kies|choisi|seleccion|selezion|wybierz|se(ç|c)/i.test(first.text || '');
          if (!empty) return false;
          el.selectedIndex = 0;
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          return el.selectedIndex === 0;
        }"""))
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "reset_select_to_placeholder")
        return False


_CARD_RX = r"(?i)\bposted (?:\d+|an?|one|today|yesterday)\b(?: (?:day|week|month|hour)s?(?: ago)?)?|\+ ?\d+ more\b"


def _record_row_answer(engine: FormEngine, field: DetectedField) -> str:
    """The record's own answer for a few boxes models and calendars got wrong."""
    label = str(field.label or "")
    data = dict(getattr(engine, "profile_data", {}) or {})
    personal = dict(data.get("personal") or {})
    prefs = dict(data.get("preferences") or {})

    def rows() -> list[str]:
        if field.options or field.kind not in {"select", "combobox", "radio"}:
            return [str(o) for o in (field.options or [])]
        try:
            return [str(o) for o in (engine._agent_prepare_field(field).options or [])]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_record_row_answer.rows")
            return []

    def place(*candidates: str) -> str:
        options = rows()
        if not options:
            return str(candidates[0])
        for candidate in candidates:
            row = find_option(str(candidate), options)
            if row:
                return str(row)
        return ""

    # A LIST THAT SAYS "PLANNING TO RELOCATE" SAYS HIS POSITION. Moon Active: "3
    # days in the Warsaw office, which best describes you?" waited for a model.
    if field.kind in {"select", "combobox", "radio"} and re.search(
        r"(?i)\b(?:office|on.?site|hybrid|relocat\w*|commut\w*|based in)\b", label
    ):
        for option in rows():
            if re.search(r"(?i)\b(?:plan\w* to relocate|willing to relocate|open to relocat\w*|would relocate|will relocate)\b", str(option)) \
                    and not re.search(r"(?i)\b(?:not|unable|cannot|no)\b", str(option).split(",")[0]):
                return str(option)
    # bp: "...confirm the country(s) where you hold citizenship" is a place, and the
    # citizenship-requirement rule answered it "No" (refused by the shape gate).
    if field.kind in {"text", "textarea"} and re.search(
        r"(?i)\b(?:country|countries|country\(s\))\b.{0,30}\b(?:hold|have)\b.{0,12}\bcitizenship\b"
        r"|\bcitizenship\b.{0,20}\b(?:country|countries|country\(s\))\b", label,
    ) and not re.search(r"(?i)^\W*(?:are|do|does|is|have|has)\b", label):
        return str(personal.get("country_citizenship") or "") or None
    # The applicant holds one nationality. A required "Additional Nationalities" prompt has
    # no None row (Magnum stopped on it): their own is the only true one.
    if re.search(r"(?i)\b(?:additional|other|second)\s+nationalit", label):
        if not field.required:
            return "__BLANK__"
        return str(personal.get("country_citizenship") or "") or None
    part = re.search(r"(?i)\b(year|month)\s+of\s+birth\b|\bbirth\s+(year|month)\b|\bgeburts(jahr|monat)\b", label)
    birth = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(personal.get("date_of_birth") or ""))
    if part and birth:
        which = (part.group(1) or part.group(2) or part.group(3)).casefold()
        if which in {"year", "jahr"}:
            return place(birth.group(1))
        return place(birth.group(2), str(int(birth.group(2))))
    if re.search(r"(?i)\b(?:year of graduation|graduation year|year (?:you )?graduated|abschlussjahr)\b", label):
        records = [e for e in (data.get("education") or []) if isinstance(e, dict)]
        year = re.search(r"\d{4}", str((records[0] if records else {}).get("end_date") or ""))
        if year:
            return place(year.group(0))
    # "How long ago was your date of graduation?" [<1 year, 1-2 years, 2+ years]
    # is a date on record; it cost two minutes of models (Ciena, 2026-12-25).
    if re.search(r"(?i)\b(?:how long ago|how many years ago|time since)\b.{0,40}\bgraduat", label) and rows():
        import datetime as _dt
        from ..ai.policy_background import _years_band_option

        records = [e for e in (data.get("education") or []) if isinstance(e, dict)]
        done = re.match(r"(\d{2})/(\d{2})/(\d{4})", str((records[0] if records else {}).get("end_date") or ""))
        if done:
            since = (_dt.date.today() - _dt.date(int(done.group(3)), int(done.group(1)), int(done.group(2)))).days / 365.25
            if since >= 0:
                return _years_band_option([str(o) for o in rows()], round(since, 2)) or ""
    if re.search(r"(?i)\b(?:academic|akademisch\w*)\s+(?:title|titel|grad)\b", label):
        for option in rows():
            if re.search(r"(?i)^\W*$|\b(?:none|no title|kein\w*|ohne|n/?a)\b", str(option)):
                return str(option)
        return "__BLANK__" if not field.required or not rows() else ""
    if re.search(r"(?i)\b(?:which|what)\b.{0,25}\bcountry\b.{0,30}\bapply|\bwhere are you applying\b"
                 r"|\bcountry\b.{0,20}\bapplying (?:to|for|in)\b", label) and rows():
        try:
            from app.country_pay import country_of

            country = str(country_of(str(getattr(engine.job, "location", "") or "")) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_record_row_answer.country")
            country = ""
        if country:
            return place(country.title())
    if re.search(r"(?i)^\W*(?:total |relevant |professional )*(?:work |working )?experience(?: in years)?\W*$", label) and rows():
        years = int(prefs.get("total_years_experience") or 0)
        for option in rows():
            span = re.search(r"(\d+)\s*(?:-|–|to)\s*(\d+)", str(option))
            plus = re.search(r"\+\s*(\d+)|(\d+)\s*\+", str(option))
            if years and ((span and int(span.group(1)) <= years <= int(span.group(2)))
                          or (plus and years >= int(plus.group(1) or plus.group(2)))):
                return str(option)
    return ""


def polarity_no(answer: str) -> bool:
    from ..ai.answer_truth import polarity

    return polarity(str(answer or "")) == "no"


_BARE_ANSWER_RX = re.compile(r"\s*(?:yes|no|ja|nein|oui|non|si|sí|evet|hayır|hayir|tak|nie|ano|áno)\.?\s*", re.I)
_JUNK_ANSWER_RX = re.compile(
    r"\s*(?:no (?:matches|results|options|data)(?: found)?|nothing found|keine (?:treffer|ergebnisse)|"
    r"loading\W*|select(?: one| an option)?|please select)\.?\s*", re.I,
)


def misplaced_bare_answer(label: str, kind: str, options: list | None, answer: str) -> bool:
    """A bare Yes/No in a free-text box whose own label does not ask one."""
    if str(kind or "") not in {"text", "textarea"} or options or not _BARE_ANSWER_RX.fullmatch(str(answer or "")):
        return False
    # "Do you hold any Microsoft Certification, if so which one(s)?": the "which"
    # only follows a Yes, so a plain No answers it.
    if polarity_no(answer) and re.search(r"(?i)^\W*(?:are|do|does|did|have|has|had|is|was|were|will|would|can|could)\b.*\bif (?:so|yes)\b", label):
        return False
    # AN EITHER-OR HAS NO YES. VOIS: "Are you eligible to work in Romania, or
    # would you need a work permit?" got "Yes" in a text box (2026-11-05).
    if re.search(r"(?i),?\s+or\s+(?:would|will|do|does|are|is|have|has|can|could|should|must)\s+(?:you|it|we|they)\b", label):
        return True
    return bool(
        not re.search(r"\?\s*\*?\s*$|^\s*\*?\s*(?:are|do|does|did|have|has|had|is|was|were|will|would|can|could|should|may|must)\b"
                      r"|\b(?:willing(?:ness)?|able|available|availability|eligible|eligibility|authori[sz]ed|consent|agree|require|need)\b", label, re.I)
        or re.search(r"(?i)^\W*(?:why|how|what|which|where|when|who)\b"
                     r"|\b(specify|please state|describe|explain|which|what|name of|please name|please provide|please enter|please mention|list)\b",
                     label)
    )


def _bare_yes_as_sentence(label: str, answer: str) -> str:
    """The true Yes, written the way a text box asks for it; "" when not ours.

    360T: "I acknowledge that I apply for an onsite position." and DTN:
    "Please provide sponsorship requirements either currently or in the
    future:" were both answered Yes, refused as a bare word, and never
    written -- both applications stopped there (2026-12-07/08).
    """
    own = re.sub(r"\s+", " ", re.sub(r"[\s*:]+$", "", str(label or ""))).strip()
    # "Please share any potential conflicts of interest or outside activities":
    # their true No is a sentence here (Akamai spent 40 s of models on it).
    if re.fullmatch(r"\s*(?:no|none)\.?\s*", str(answer), re.I) and re.search(r"(?i)\bconflicts? of interest\b", own):
        return "I have no conflicts of interest to declare."
    # The recorded No to "Public or political positions, including being a PEP"
    # was refused as a bare word and a complete form stopped there (2026-12-26).
    if re.fullmatch(r"\s*(?:no|none)\.?\s*", str(answer), re.I) and re.search(
            r"(?i)\bpolitically exposed\b|\b(?:public or political|political or public) (?:positions?|offices?|functions?)\b", own):
        return "None. I hold no public or political position and I am not a politically exposed person."
    if not is_affirmative_answer(answer):
        return ""
    if re.match(r"(?i)I (?:hereby )?(?:acknowledge|confirm|understand|agree|accept|am aware|certify)\b", own) and len(own) <= 300:
        return f"Yes, {own.rstrip('.')}."
    # "We offer visa transfers and relocation assistance. Please confirm your
    # situation" (Mistral, Paris) asks for both, in words.
    visa = bool(re.search(r"(?i)\b(?:visa|sponsor\w*|work permit)\b", own))
    move = bool(re.search(r"(?i)\brelocat\w*\b", own))
    if re.search(r"(?i)\b(?:confirm|describe|explain|share|state|tell us)\b.{0,30}\b(?:situation|status|circumstances)\b", own) and (visa or move):
        return (f"I am {applicant.citizen_phrase()} and I am ready to relocate for this role. "
                "I would need visa sponsorship / a work permit from the employer.")
    # "Please provide more information about the type of sponsorship you
    # require below" stopped a finished Workday form (2026-12-27).
    if re.search(r"(?i)\b(?:type|kind|form|nature) of (?:visa |work |employment |immigration )?sponsorship\b"
                 r"|\b(?:information|details?|describe|explain|specify)\b.{0,40}\bsponsorship\b", own):
        return (f"I am {applicant.citizen_phrase()} and I do not currently hold a work visa or permit for this country, "
                "so I would need a new employer-sponsored work visa, both now and in the future.")
    if re.search(r"(?i)\bsponsorship (?:requirements?|needs?|status|details?)\b", own):
        return (f"I am {applicant.citizen_phrase()}, so I require visa sponsorship / a work permit "
                "from the employer, both now and in the future.")
    return ""


def pre_submit_truth_sweep(engine: FormEngine) -> list[str]:
    """Re-read the finished form and hold every answer to the same gates.

    The gates sit in the answer path, and a value can reach the page around it:
    a prefilled radio, a page-agent write, a rescue. Robin Radar's "background
    check (VOG)" went out No with no source in the log (2026-11-03). What can be
    corrected is corrected here; what cannot is returned and blocks the send.
    """
    unresolved: list[str] = []
    for field in list(engine.extract_fields() or []):
        answer = str(field.value or "").strip()
        if not answer or str(field.kind or "") in {"file", "password", "checkbox", "checkbox_group"} or not_a_question(field):
            continue
        try:
            fix = _record_contradiction(engine, field, answer)
            why = f"kayıtla çelişiyor -> {fix}" if fix else ""
            if not fix and _false_legal_claim(engine, field, answer):
                fix = _truthful_replacement(engine, field)
                if not fix and not field.options:
                    fix = _without_false_sentences(engine, field, answer)
                why = f"yanlış hukuki beyan -> {fix or '?'}"
            bare = misplaced_bare_answer(str(field.label or ""), str(field.kind or ""), list(field.options or []), answer)
            junk = re.fullmatch(r"(?i)\s*no (?:matches|results|options)(?: found)?\.?\s*", answer)
            # A CONDITIONAL BOX THAT DOES NOT APPLY TAKES "N/A", NOT A BARE
            # "No": Vestas' "Vestas Initials (if Current/Previous Employee)"
            # held the send (2026-11-20).
            if bare and not fix and not field.options and re.search(r"(?i)\(\s*if\b|\bif (?:applicable|current|previous|yes|any)\b", str(field.label or "")) \
                    and normalize_text(answer) in {"no", "none", "nein", "non", "nee", "hayir"}:
                fix, why = "N/A", "koşullu kutu uygulanmıyor -> N/A"
            if bare and not fix:
                fix = _bare_yes_as_sentence(str(field.label or ""), answer)
                why = why or "çıplak cevap cümleyle yazılıyor"
            if not why and not bare and not junk:
                continue
            label = str(field.label or "")[:70]
            obs.event("form.truth_sweep", level="WARNING", label=label, answer=answer[:80], fix=str(fix)[:80])
            if fix and normalize_text(fix) != normalize_text(answer):
                print(f"      [TRUTH-SWEEP] {label}: {answer[:40]!r} {why}")
                from .common import TRUTH_OVERRIDES, truth_key
                TRUTH_OVERRIDES[truth_key(field.label, field.options)] = str(fix)
                engine.fill_field(field, str(fix))
                continue
            # AN OPTIONAL TEXT BOX HOLDING A STRAY "Yes" IS EMPTIED. Atlanta's
            # saved profile kept it in "Driver's License Number" and the
            # finished form was held for it (2026-12-25).
            if bare and not fix and not field.required and field.kind in {"text", "textarea", "number", "tel"} \
                    and normalize_text(answer) in {"yes", "no", "true", "false"}:
                box = engine.field_locator(field.key)
                box.fill("", timeout=2_000)
                box.press("Tab", timeout=1_000)
                engine.page.wait_for_timeout(250)
                if not str(box.input_value(timeout=1_000) or "").strip():
                    engine._mark_deliberate_blank(field)
                    print(f"      [TRUTH-SWEEP] {label}: {answer[:40]!r} opsiyonel kutudan silindi")
                    continue
            print(f"      [TRUTH-SWEEP] {label}: {answer[:40]!r} düzeltilemedi")
            unresolved.append(label)
        except ManualCheckpoint:
            raise
        except Exception as _obs_exc:  # noqa: BLE001 - the sweep never breaks a send by itself
            obs.swallowed(_obs_exc, "pre_submit_truth_sweep")
    return unresolved


def answered_by_twin(field: DetectedField, fields: list[DetectedField] | None) -> bool:
    """A file slot whose same-named text box is filled (URL OR upload) is answered."""
    if str(field.kind or "") != "file":
        return False
    own = normalize_text(str(field.label or "")).replace("*", "").strip()
    return bool(own) and any(
        other is not field and str(other.kind or "") != "file"
        and normalize_text(str(other.label or "")).replace("*", "").strip() == own
        and str(other.value or "").strip()
        for other in (fields or [])
    )


def not_a_question(field: DetectedField) -> bool:
    """A control the form draws that asks the applicant nothing.

    Job cards and the job search box (Microsoft), an FAQ accordion (Nebius),
    an uploaded file's own Replace/Remove buttons (Synmatch). The filler skips
    them and the coverage gate does not count them.
    """
    label = str(field.label or "")
    options = [str(o) for o in (field.options or [])]
    if re.match(r"(?i)\W*security question\b", label):
        return False
    return bool(
        re.search(_CARD_RX, label)
        or sum(1 for o in options if re.search(_CARD_RX, o)) >= 2
        or re.match(r"(?i)^\s*search (?:by )?(?:jobs?|job title|keyword)", label)
        # Zoho's chip search beside the skills already read from the CV: a
        # model typed a whole sentence into it (2026-12-25).
        or (not field.required and re.fullmatch(r"(?i)\s*search and add skills\W*", label))
        or (len(options) >= 2 and all(o.strip().endswith("?") for o in options))
        or (len(options) >= 2 and all(re.match(
            r"(?i)^\s*(?:replace|remove|delete|change|upload|view|download|edit)\b.{0,20}"
            r"\b(?:cv|resume|r[ée]sum[ée]|file|document|letter)\s*$", o) for o in options))
    )


def _date_piece_question(engine: Any, field: Any) -> str:
    """The question over one Month / Day / Year box, read from its own legend."""
    try:
        return str(engine._scope.locator(f'[data-eaa-field="{field.key}"]').first.evaluate(r"""el => {
          const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
          let box = el.parentElement;
          for (let d = 0; box && d < 9; d++, box = box.parentElement) {
            if (box.querySelectorAll('input:not([type="hidden"]),select,textarea').length > 3) return '';
            for (const n of box.querySelectorAll('legend,label')) {
              const said = clean(n.innerText);
              if (said && !/^\W*(?:month|day|year|mm|dd|yyyy)\W*$/i.test(said)) return said;
            }
          }
          return '';
        }""", timeout=1500) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "answer_selection.date_piece_question")
        return ""


def _parent_answer(engine: FormEngine, field: DetectedField, fields: list[DetectedField]) -> str:
    """The answer the engine gave the nearest choice question above this box."""
    try:
        index = next(i for i, f in enumerate(fields) if f.key == field.key)
    except StopIteration:
        return ""
    done = dict(getattr(engine, "_completed_operations", {}) or {})
    for prior in reversed(fields[:index]):
        if prior.kind in {"text", "textarea"}:
            continue
        if prior.kind in {"select", "radio", "combobox"}:
            try:
                return str(done.get(engine._operation_key(prior)) or "")
            except Exception:  # noqa: BLE001
                return ""
        break
    return ""


#: "N/A - None of the above", "None of these", "Keine der genannten".
_NONE_ROW = re.compile(r"(?i)^\W*(?:n/?a\W+)?(?:none(?: of (?:the above|these|them))?|not applicable|n/?a|keine(?:r|s)?(?: der (?:oben )?genannten)?|aucun(?:e)?(?: de ces\b.*)?|hi[cç]biri)\W*$")


def without_none_row(answer: str) -> str:
    """ "None of the above" cannot stand beside a real selection.

    A model ticked thirteen networking skills and the "N/A - None of the
    above" under them (Targa, 2026-12-24).
    """
    parts = [part for part in str(answer or "").split("||") if part.strip()]
    real = [part for part in parts if not _NONE_ROW.match(part.strip())]
    return "||".join(real) if len(parts) >= 2 and real and len(real) < len(parts) else str(answer or "")


def major_not_listed(engine: FormEngine, field: DetectedField) -> bool:
    """An optional list of majors that holds neither the record's nor its kin.

    The major is a record: UltiPro offered nine fields without computing, five
    models refused or missed, and the sixth chose "Electrical Engineering"
    after 73 seconds (2026-12-25). Nobody is asked; the box stays empty.
    """
    options = [str(o) for o in (field.options or []) if str(o).strip()]
    if field.required or field.kind != "select" or not 2 <= len(options) <= 40:
        return False
    if classify_intent(str(field.label or ""), "", kind=field.kind, options=options) != "EDUCATION_DISCIPLINE":
        return False
    plan = engine._agent_policy_plan(field) or {}
    rows = [r for r in list((getattr(engine, "profile_data", None) or {}).get("education") or []) if isinstance(r, dict)]
    return bool(rows and (rows[0].get("major") or rows[0].get("field"))) and str(plan.get("action") or "") != "select_option"


def _leave_major_empty(engine: FormEngine, field: DetectedField, ignored_optional: set[str]) -> None:
    if str(field.value or "").strip():
        # A draft kept another field of study: put the list back on its caption.
        try:
            engine._scope.locator(f'[data-eaa-field="{field.key}"]').first.select_option(value="", timeout=2_000)
            print(f"      [TRUTH-RECORD] {str(field.label or '')[:40]}: '{field.value}' kayıtta yok; boşaltıldı")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "major_not_listed.clear")
    _skip(ignored_optional, field, "kayıttaki bölüm listede yok")
    engine._mark_deliberate_blank(field)


def choose_answer(engine: FormEngine, field: DetectedField,
                  fields: list[DetectedField], ignored_optional: set[str]) -> AnswerDecision | None:
    """``_choose_answer``, with the record's word on whatever it returned.

    Its shortcuts return before the record gate at the end: Yale's "Are you
    willing to submit to a background check?" was sent No by the certificate
    rule, which had read "DOT certification" in the note (2026-12-25).
    """
    if major_not_listed(engine, field):
        _leave_major_empty(engine, field, ignored_optional)
        return None
    decision = _choose_answer(engine, field, fields, ignored_optional)
    if decision is not None and "||" in str(decision.answer or ""):
        decision = replace(decision, answer=without_none_row(str(decision.answer)))
    mine = applicant.own_email(decision.answer, decision.field.label) if decision is not None else ""
    if mine:
        print(f"      [TRUTH-RECORD] {str(field.label or '')[:60]}: başkasının e-postası yazılmaz; kayıttaki yazılıyor")
        return replace(decision, answer=mine, from_ai=False, metadata={**dict(decision.metadata or {}), "source": "PROFILE"})
    if decision is None or decision.field.kind not in {"select", "combobox", "radio"}:
        return decision
    fix = _record_contradiction(engine, decision.field, str(decision.answer))
    if not fix or fix == str(decision.answer):
        return decision
    return replace(decision, answer=fix, from_ai=False,
                   metadata={**dict(decision.metadata or {}), "source": "RECORD_TRUTH"})


#: What only somebody who worked or served there can answer.
_NO_SUCH_HISTORY = re.compile(
    r"(?i)\bmilitary (?:discharge|service|enlistment|separation)\b.{0,20}\b(?:date|branch|rank|unit)\b|"
    r"\b(?:discharge|enlistment) date\b|"
    r"^\W*(?:previous|prior|former)\b.{0,60}\bemployment (?:start|end) date\b|"
    r"^\W*(?:previous|prior|former)\b.{0,40}\b(?:department name|employee (?:id|number)|supervisor)\b|"
    # No volunteering is on record; a model wrote two sentences of it (Atlanta).
    r"^\W*(?:(?:please )?(?:describe|list|enter|specify)\b.{0,20})?\bvolunteer(?:ing)? (?:experience|work|activit\w+|history)\b|"
    # Nor any supervisor's title: "I was supervised by the IT Manager" was made
    # up on the first job while the row map blanked the others (Paylocity).
    r"^\W*(?:your )?(?:immediate |direct |last )?(?:supervisor|manager)(?:'?s)? (?:job )?(?:title|position|(?:full )?name|phone(?: number)?|e-?mail(?: address)?)\W*(?:\(?(?:optional|required)\)?)?\W*$|"
    r"\bif (?:you were |you have been )?referred by\b.{0,60}\b(?:employee|colleague|staff|team member)\b"
)

#: A box for the person who referred the applicant: nobody did. A list under
#: the same words asks for the source and is not this. Two minutes of models
#: went into a required one (Paylocity, 2026-12-25).
_REFERRER_BOX = re.compile(r"(?i)^\W*(?:referred by|name of (?:the )?referr(?:er|al)|referr(?:er|al)(?:'s)? name)\W*(?:\(?(?:optional|required)\)?)?\W*$")


def _choose_answer(engine: FormEngine, field: DetectedField,
                   fields: list[DetectedField], ignored_optional: set[str]) -> AnswerDecision | None:
    """None means re-observe; deliberate skips update the pass's ignored set.

    Exceptions preserve the existing manual-checkpoint contract. The caller
    receives the enriched field, origin and answer together, so metadata cannot
    accidentally belong to the previous cursor position.
    """
    chosen: tuple[DetectedField, str] | None = None
    chosen_from_ai = False
    chosen_meta: dict[str, Any] = {"source": "UNKNOWN", "intent": ""}

    # RECOVERY QUESTIONS OF A NEW ACCOUNT. The n-th list takes a row no other
    # list holds; the answer is a random word kept in the vault, never a story
    # about the applicant (Dayforce, 2026-12-25).
    security = re.match(r"(?i)\W*(answer to )?security question\b\D{0,5}(\d*)", str(field.label or ""))
    if security and security.group(1):
        nth = next((i for i, f in enumerate(fields) if f.key == field.key), 0)
        row = str(getattr(fields[nth - 1], "value", "") or "") if nth else ""
        from ..credential_vault import CredentialVault

        vault = CredentialVault(engine.answer_engine.profile.config.path("credential_vault"))
        secret = vault.security_answer(str(engine.page.url or ""), row or str(field.label))
        if secret:
            return AnswerDecision(field, secret, {"source": "PROFILE", "intent": "PROFILE_PASSWORD"}, False)
    elif security and field.kind in {"select", "combobox"}:
        taken = {normalize_text(str(f.value or "")) for f in fields if f.key != field.key}
        rows = [str(o) for o in (field.options or engine._discover_live_options(field) or [])
                if "?" in str(o) and normalize_text(str(o)) not in taken]
        if rows:
            row = rows[min(int(security.group(2) or 1), len(rows)) - 1]
            return AnswerDecision(field, row, {"source": "PROFILE", "intent": "ACCOUNT_SECURITY"}, False)

    # A JOB CARD IS NOT A QUESTION. Microsoft's apply page listed other
    # openings ("Senior Sales Specialist ... Multiple Locations + 1 more Posted
    # 5 days ago"); answered as a location choice, the click opened another job
    # and that one was sent (2026-10-28). The job search box is the same list.
    if not_a_question(field):
        engine._mark_deliberate_blank(field)
        _skip(ignored_optional, field, "is ilani karti / is arama kutusu")
        print(f"      [JOB-CARD] {str(field.label or '')[:60]}: soru değil, dokunulmadı")
        return None

    # A HISTORY HE DOES NOT HAVE IS LEFT EMPTY. Sent 2026-12-22..25: his birth
    # date as "Military Discharge Date", today as "Previous Yale employment
    # start date", his own name as the StepStone employee who referred him.
    # A date drawn as Month/Day/Year lists is the same question: a non-veteran
    # got "December 2026" as his discharge date (UTenn, 2026-12-25).
    if (field.kind in {"text", "textarea", "date"} or (field.kind in {"select", "combobox"} and not field.required)) \
            and (_NO_SUCH_HISTORY.search(str(field.label or ""))
                 or (field.kind in {"text", "textarea"} and _REFERRER_BOX.match(str(field.label or "")))) \
            and not str(field.label or "").strip().endswith("?"):
        if not field.required:
            engine._empty_stale_text(field)
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "kayitta olmayan gecmis")
            print(f"      [NO-HISTORY] {str(field.label or '')[:60]}: kayıtta yok, boş bırakıldı")
            return None
        if field.kind != "date" and not re.search(r"(?i)\bdate\b", str(field.label or "")):
            return AnswerDecision(field, "N/A", {"source": "POLICY", "intent": "NOT_APPLICABLE"}, False)

    linked = _link_without_scheme(field)
    if linked:
        return AnswerDecision(field, linked, {"source": "PROFILE_RECORD", "intent": "PROFILE_LINK"}, False)

    # "Which networking vendors have you worked with?" is in the record.
    if field.kind in {"text", "textarea"} and not field.options:
        from ..ai.record_lists import list_answer

        listed = list_answer(str(field.label or ""))
        # A supervisor's name is not in the record and is never made up: a model
        # wrote "Team Lead" (City of Atlanta, 2026-12-25).
        if not listed and field.required and re.fullmatch(
                r"(?:(?:name of )?(?:your )?(?:immediate |direct |last )?(?:supervisor|manager)(?: s)?(?: full)?(?: name)?)",
                normalize_text(str(field.label or "")).replace("'", " ").strip(" *:")):
            listed = "Available on request"
        if listed:
            print(f"      [RECORD-LIST] {str(field.label or '')[:60]}: {listed[:90]}")
            return AnswerDecision(field, listed, {"source": "PROFILE_RECORD", "intent": "RECORD_LIST"}, False)

    # Goodwill (Paylocity, 2026-12-25): the models timed out on three plain
    # questions and the finished form ran out of time.
    asked_text = str(field.label or "")
    if field.kind in {"text", "textarea"} and re.search(
            r"(?i)\bif no\b,?.{0,20}\b(?:place|enter|write|put|type|indicate|state)\b.{0,12}\bn/?a\b", asked_text) \
            and re.search(r"(?i)\b(?:family member|relatives?|related|same household|significant other)\b", asked_text):
        return AnswerDecision(field, "N/A", {"source": "POLICY", "intent": "NOT_APPLICABLE"}, False)
    if field.kind in {"text", "textarea"} and re.search(
            r"(?i)\bable to (?:meet|perform|fulfil+) (?:all )?(?:of )?(?:the )?(?:essential )?(?:job |position )?(?:requirements|functions|duties)\b",
            asked_text) and re.search(r"(?i)\brespond with yes or no\b", asked_text):
        return AnswerDecision(field, "YES", {"source": "POLICY", "intent": "WORK_STANCE"}, False)
    # "What is your current immigration/work authorization status?" is no Yes/No
    # claim; a bare "No" was refused and the box stayed empty (Foxconn).
    if field.kind in {"text", "textarea"} and not field.options and re.search(
            r"(?i)\b(?:immigration|work authori[sz]ation|visa|work permit|residency)(?:\s*(?:/|or|and)\s*[\w ]{1,25})?\s+status\b",
            asked_text) and applicant.work_authorized_in(applicant.job_country(engine.job)) is not True:
        print(f"      [LEGAL-TEXT] {asked_text[:70]}: çalışma hakkı yok")
        return AnswerDecision(field, (
            f"I do not currently hold work authorization in the country of this role. I am "
            f"{applicant.citizen_phrase('based in')} and would need employer visa sponsorship."
        ), {"source": "LEGAL_CLAIM", "intent": "WORK_AUTHORIZATION"}, False)
    # The salary asked for is the bottom of the posted band, so it never
    # exceeds it (City of Philadelphia stopped here, 2026-12-25).
    if field.options and re.search(
            r"(?i)\bsalary (?:expectations?|requirements?)\b.{0,30}\b(?:exceeds?|above|higher than|over|outside)\b.{0,40}\b(?:range|band|posted|posting)\b",
            asked_text):
        from ..ai.option_matching import no_option

        row = no_option([str(o) for o in field.options])
        if row:
            return AnswerDecision(field, row, {"source": "POLICY", "intent": "SALARY_EXPECTATION"}, False)
    if field.options and re.search(r"(?i)\bunable to work\b", asked_text):
        free = next((str(o) for o in field.options if re.match(r"(?i)\s*(?:open availability|fully available|no restrictions?|none)\b", str(o))), "")
        if free:
            return AnswerDecision(field, free, {"source": "POLICY", "intent": "WORK_STANCE"}, False)

    # "ENTER N/A IF NOT APPLICABLE" UNDER A "NO" IS N/A. Cognizant (Taleo):
    # "Have you been employed by any government agency...?" No, then "2. What
    # was your role? (enter N/A, if not applicable)" got a 300-character
    # NORTHWIND story; the 25-character box looped the job (2026-12-20).
    if field.kind in {"text", "textarea"} and re.search(
            r"(?i)\bn/?a\b[^.]{0,12}\bif (?:it is |this is )?not applicable\b", str(field.label or "")):
        parent = _parent_answer(engine, field, fields)
        if parent and re.match(r"(?i)\s*(?:no|none|not applicable|n/?a)\b", parent):
            print(f"      [N/A] {str(field.label or '')[:60]}: üst soru '{parent[:20]}' -> N/A")
            return AnswerDecision(field, "N/A", {"source": "POLICY", "intent": "NOT_APPLICABLE"}, False)

    # THE DETAILS OF A PERMIT HE DOES NOT HOLD ARE NOT ASKED OF HIM. DKV's
    # optional "Validity of the work permit until (non-EU citizen only)" got
    # "No" (a date box), failed validation and the job timed out three runs;
    # NETGEAR's "If you hold an Irish Residence Permit, please state the
    # Stamp type and expiry" got "Istanbul" (2026-10-28).
    # A date drawn as Month / Day / Year boxes is asked by its legend: "Visa
    # expiry date (if applicable)" got 01, 01 and 2025 from a model (2026-12-26).
    permit_label = str(field.label or "")
    date_piece = chosen is None and bool(re.fullmatch(r"(?i)\W*(?:month|day|year)\W*", permit_label))
    if date_piece:
        permit_label = _date_piece_question(engine, field) or permit_label
    permit_detail = re.search(
        r"(?i)\b(?:valid\w*|expir\w*|until|number|no\.|stamp|type|issue\w*)\b.{0,40}"
        r"\b(?:work permit|residen\w* permit|residence card|visa|permit)\b"
        r"|\b(?:work permit|residen\w* permit|residence card|visa|permit)\b.{0,40}"
        r"\b(?:valid\w* (?:until|to|through)|expir\w*|number|stamp)\b",
        permit_label,
    )
    if permit_detail and date_piece and field.required:
        _skip(ignored_optional, field, "sahip olmadigi iznin tarihi uydurulmaz")
        print(f"      [PERMIT-DETAIL] {permit_label[:60]}: izin yok, tarih uydurulmadı")
        return None
    if chosen is None and permit_detail and (date_piece or field.kind in {"text", "textarea", "date"}) \
            and not re.search(r"(?i)\b(?:do|does|are|will|would|have|require|need)\s+you\b", permit_label):
        if not field.required:
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "sahip olmadigi iznin ayrintisi")
            print(f"      [PERMIT-DETAIL] {permit_label[:60]}: izin yok, boş bırakıldı")
            return None
        if field.kind != "date":
            chosen = (field, "N/A - I do not currently hold this permit.")
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "PERMIT_DETAIL"}
            print(f"      [PERMIT-DETAIL] {str(field.label or '')[:60]}: izin yok (kayıt)")

    # "HAVE YOU FOLLOWED THE STEPS IN HOW TO APPLY?" The steps can be an e-mail
    # with a write-up that nobody sent; a model wrote "Yes, I have followed the
    # steps" (BambooHR, 2026-12-26). Say only what this form proves.
    if chosen is None and field.kind in {"text", "textarea"} and re.search(
        r"(?i)\b(?:have|did) you\b.{0,80}\b(?:follow(?:ed)?|complet(?:ed?|ing)|done)\b.{0,30}\b(?:steps|instructions)\b",
        str(field.label or ""),
    ):
        chosen = (field, "I have read the description and I am applying through this form. "
                         "Please tell me if you need anything further by e-mail.")
        chosen_meta = {"source": "TRUTH_RECORD", "intent": "APPLY_STEPS"}
        print(f"      [APPLY-STEPS] {str(field.label or '')[:60]}: ilanın ayrı adımları olabilir; yapıldı denmedi")

    # AN OPT-OUT IS THE APPLICANT'S OWN CHOICE. A model ticked ADP's "I want to
    # opt out from having my resume reviewed by artificial intelligence"
    # (2026-12-26); an optional opt-out box stays as the site shows it.
    if chosen is None and field.kind == "checkbox" and not field.required and re.search(
        r"(?i)\b(?:opt(?:ing)?[ -]?out|object)\b.{0,90}\b(?:artificial intelligence|a\.?i\.?|automated|algorithm\w*|machine learning)(?=\W|$)",
        str(field.label or ""),
    ):
        engine._mark_deliberate_blank(field)
        _skip(ignored_optional, field, "yapay zeka degerlendirmesinden cikma secimi basvuranindir")
        print(f"      [OPT-OUT] {str(field.label or '')[:60]}: işaretlenmedi")
        return None

    # A CITIZENSHIP HE HOLDS HAS NO END DATE. edara (Oracle): the citizenship
    # card's optional "To Date" got their birth date, Oracle then demanded status
    # "Expired" and the page agent tried to set it (2026-11-18). An end/to
    # date inside a citizenship or nationality block stays empty.
    citizenship_block = re.search(r"(?i)\b(citizenship|nationality|staatsangeh\w*|vatanda[sş]l[ıi]k)\b",
                                  f"{field.label} {str(field.context_text or '')[:300]}")
    if chosen is None and citizenship_block and not field.required and re.search(
            r"(?i)^\W*(?:to|end|until|expir\w*)\s*(?:date)?\b", str(field.label or "")):
        engine._mark_deliberate_blank(field)
        _skip(ignored_optional, field, "vatandaslik bitis tarihi yok")
        print(f"      [CITIZENSHIP] {str(field.label or '')[:60]}: süresiz vatandaşlık, boş bırakıldı")
        return None

    # AN OPTIONAL "IF IT IS DIFFERENT, EXPLAIN" BOX ANSWERS A CONDITION HE DOES
    # NOT MEET. NSPA: "If the present nationality is different from the
    # nationality at birth, provide an explanation" got "Türkiye" -- their
    # nationality never changed. Only nationality/name/citizenship conditions,
    # whose truth the record holds.
    if chosen is None and not field.required and field.kind in {"text", "textarea"} and re.search(
        r"(?i)^\W*if\b.{0,60}\b(?:nationality|citizenship|name|surname)\b.{0,60}\b(?:differ\w*|changed?|not the same)\b",
        str(field.label or ""),
    ):
        engine._mark_deliberate_blank(field)
        _skip(ignored_optional, field, "kosulu kayitta yok (degismemis)")
        print(f"      [CONDITION] {str(field.label or '')[:60]}: koşul sağlanmıyor, boş bırakıldı")
        return None

    # "IF ANY APPLY, PLEASE EXPLAIN" FOLLOWS A LIST HE ANSWERED "NONE". Five
    # models were asked for 65 s what applies, and the job was given up
    # (TD SYNNEX, 2026-12-20).
    if chosen is None and field.kind in {"text", "textarea"} and re.search(
        r"(?i)^\W*if any\b.{0,40}\b(?:appl(?:y|ies)|are (?:selected|checked)|(?:is|are) true)\b", str(field.label or ""),
    ):
        if not field.required:
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "hicbiri gecerli degil")
            print(f"      [CONDITION] {str(field.label or '')[:60]}: hiçbiri geçerli değil, boş bırakıldı")
            return None
        chosen = (field, "Not applicable")
        chosen_meta = {"source": "TRUTH_RECORD", "intent": "EXPLAIN_NONE"}

    # NOBODY REFERRED HIM, AND HE IS NOT AN INSIDER ASKING TO MOVE. NSPA: "If you
    # were referred by an NSPA staff member, please provide the full name of
    # the person that referred you" got their own name; "I am requesting a
    # transfer" (internal staff only) was ticked by a model.
    label_text = str(field.label or "")
    # "Do you have a personal EMAIL NEWSLETTER or blog? Share the link" got his e-mail
    # address (AWeber, 2026-12-28); neither is on record.
    if chosen is None and field.kind in {"text", "textarea"} and re.search(
        r"(?i)\b(?:newsletters?|blogs?)\b", label_text) and re.search(
        r"(?i)\bdo you (?:have|write|run|publish|author)\b", label_text) and not re.search(
        r"(?i)\b(?:github|portfolio|website|linkedin)\b", label_text):
        if not field.required:
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "blog/bulten yok")
            return None
        chosen = (field, "No, I do not have one.")
        chosen_meta = {"source": "TRUTH_RECORD", "intent": "NO_BLOG"}
    # "Employee Referral: Company Employee / External Referral": either row says
    # somebody referred him (Optum, 2026-12-28).
    if chosen is None and field.kind in {"select", "combobox", "radio"} and not field.required and re.fullmatch(
        r"(?i)\W*(?:employee |candidate |job )?referral(?: type| source)?\W*", label_text,
    ) and field.options and not any(re.search(r"(?i)\b(?:no|none|not|n/?a|other)\b", str(o)) for o in field.options):
        engine._mark_deliberate_blank(field)
        _skip(ignored_optional, field, "referans yok")
        print(f"      [REFERRAL] {label_text[:60]}: kimse önermedi, boş bırakıldı")
        return None
    if chosen is None and field.kind in {"text", "textarea"} and re.search(
        r"(?i)\b(?:person|employee|staff member|colleague|someone|who)\b.{0,30}\breferred you\b"
        r"|^\W*if you (?:were|have been|'ve been) referred\b", label_text,
    ):
        if not field.required:
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "referans yok")
            print(f"      [REFERRAL] {label_text[:60]}: kimse önermedi, boş bırakıldı")
            return None
        chosen = (field, "N/A")
        chosen_meta = {"source": "TRUTH_RECORD", "intent": "REFERRER_NAME"}
    if chosen is None and field.kind in {"checkbox", "radio", "select", "combobox"} and re.search(
        r"(?i)\b(?:i am |i'm )?request(?:ing)? (?:a|an internal) transfer\b|\binternal transfer\b", label_text,
    ):
        from ..ai.option_matching import no_option
        options = [str(o) for o in (field.options or []) if str(o).strip()]
        value = "false" if field.kind == "checkbox" else (no_option(options) if options else "No")
        if value:
            chosen = (field, value)
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "TRANSFER_REQUEST"}
            print(f"      [TRANSFER] {label_text[:60]}: iç transfer değil -> {value}")

    # RECORD ROWS THE WORDS OF THE LABEL DECIDE (2026-11-03: "Year of Birth" =
    # 2026, "Year of graduation" = Bachelor's degree, "Academic Title" = Mr,
    # "To which country are you applying?" = Turkiye on a German job).
    if chosen is None and field.kind != "file":
        recorded = _record_row_answer(engine, field)
        if recorded == "__BLANK__":
            engine._mark_deliberate_blank(field)
            engine._deferred_operations.add(engine._operation_key(field))
            print(f"      [PROFILE-RECORD] {str(field.label or '')[:60]}: kayıtta yok, boş")
            return None
        if recorded:
            chosen = (field, recorded)
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "RECORD_ROW"}
            print(f"      [PROFILE-RECORD] {str(field.label or '')[:60]}: {recorded}")

    # THE LAST JOB'S TITLE IS A RECORD. Siemens' "Current / Last position
    # title" waited three times for a rate-limited model (2026-10-29).
    if chosen is None and field.kind in {"text", "textarea"} and re.search(
            r"(?i)\b(?:current\s*/\s*last|last|most recent|latest|previous)\s+(?:position|job|role)?\s*(?:title|position)\b",
            str(field.label or "")) and not re.search(
            # "What did a typical day look like in your most recent position"
            # asks for a story, not for the title (2026-12-27).
            r"(?i)\b(company|employer|salary|why|reason|did|like|aspects?|enjoy\w*|hours?|dut(?:y|ies)|responsibilit\w+|describe|"
            r"leav\w+|left|long|dates?|when|where|supervisor|manager|team|achiev\w+|accomplish\w+)\b", str(field.label or "")):
        records = list((dict(engine.profile_data or {})).get("work_experience") or [])
        title = str((records[0] if records and isinstance(records[0], dict) else {}).get("job_title") or "").strip()
        if title:
            chosen = (field, title)
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "LAST_JOB_TITLE"}
            print(f"      [PROFILE-RECORD] {str(field.label or '')[:60]}: son unvan {title}")

    # HIS MOTHER TONGUE IS A RECORD (Exness, 2026-10-29: waited for a model).
    # "3. Mother Tongue": English / French / Other Language as radios (Taleo).
    if chosen is None and field.kind in {"text", "textarea", "select", "combobox", "radio"} and re.search(
            r"(?i)^[\W\d]*(?:what is your |your )?(?:native language|mother tongue|first language)\W*$", str(field.label or "")):
        native = applicant.native_language()
        if native and field.options:
            native = next((row for row in (find_option(n, list(field.options))
                                           for n in applicant.language_spellings(native)) if row), "") or next(
                (str(row) for row in field.options
                 if re.fullmatch(r"(?i)\W*(?:an)?other(?: languages?)?\W*(?:\(.*\))?\W*", str(row))), "")
        if native:
            chosen = (field, native)
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "NATIVE_LANGUAGE"}

    # A DAY OF THE WEEK IS AN AVAILABILITY TICK: the applicant can work any day. Venues
    # NSW (Dayforce) drew Sunday..Saturday boxes; left empty, coverage asked
    # the model about each and the job timed out (2026-10-28).
    if chosen is None and field.kind == "checkbox" and re.fullmatch(
            r"(?i)\s*(?:sunday|monday|tuesday|wednesday|thursday|friday|saturday|weekends?|weekdays?"
            r"|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)\s*\*?\s*", str(field.label or "")):
        chosen = (field, "Yes")
        chosen_meta = {"source": "AVAILABILITY_POLICY", "intent": "AVAILABILITY_DAY"}

    # A LABEL THAT IS ONLY THE CONTROL'S OWN OPTIONS ASKS NOTHING. Amazon's
    # "Yes No Select an option" was the illegal-drugs clearance question,
    # and "Yes" went out on two applications. With no question there is no
    # answer: optional -> blank, required -> the applicant.
    if field.options and field.kind in {"select", "combobox", "radio"}:
        option_words = set(normalize_text(" ".join(str(o) for o in field.options)).split())
        label_words = normalize_text(str(field.label or "")).split()
        filler = {"select", "an", "a", "option", "choose", "please", "one", "pick"}
        # The label must hold at least two WHOLE options: "Degree" over
        # "Bachelor's degree" rows, or "Gender" over "Gender diverse", is a
        # question whose word the options repeat (2026-10-25: 8 jobs stopped).
        label_n = f" {' '.join(label_words)} "
        whole = [o for o in field.options
                 if normalize_text(str(o)).strip() and f" {normalize_text(str(o)).strip()} " in label_n]
        # ROWS THAT ARE WHOLE STATEMENTS NAME THEIR OWN QUESTION. Hirebridge's
        # OFCCP block "YES I am a veteran / NO I am not a veteran / I choose to
        # not disclose" has no label of its own; skipped as unreadable, the
        # site refused Submit (2026-11-17). Such rows go to the policies.
        statements = sum(1 for o in field.options if len(str(o).split()) >= 3)
        if len(whole) >= 2 and statements < 2 and all(w in option_words or w in filler for w in label_words):
            if not field.required:
                _skip(ignored_optional, field, "etiketsiz secim (yalniz secenekler)")
                engine._mark_deliberate_blank(field)
                return None
            raise ManualCheckpoint(
                f"Sorusu okunamayan zorunlu seçim: {field.label}",
                code="unlabeled_choice", recoverable=False,
            )

    # THE CURRENCY BOX BESIDE A PAY AMOUNT IS THE AMOUNT'S CURRENCY. Keka
    # (Ultahost, İstanbul) left "expectedSalary.currency" empty under 95,000
    # -- its placeholder "USD" is the default -- and the current salary was
    # labelled USD. The amount is priced in the job country's money
    # (app/country_pay), so its box says that currency.
    label_n = normalize_text(str(field.label or "")).strip()
    shows_code = field.kind in {"select", "combobox"} and (
        normalize_text(str(field.value or "")).strip() in _CURRENCY_CODES
        or (len(field.options) >= 3 and sum(
            1 for o in field.options if normalize_text(str(o)).strip()[:3] in _CURRENCY_CODES) >= len(field.options) // 2)
    )
    if (label_n in _CURRENCY_CODES or shows_code
            or re.search(r"\b(?:currency|para birimi|wahrung|devise|moneda|valuta)\b", label_n)) \
            and _PAY_QUESTION_RX.search(f"{field.label} {str(field.context_text or '')[:300]}") \
            and field.kind in {"text", "select", "combobox", ""}:
        try:
            from app.country_pay import annual_for, country_of
            local = str(annual_for(country_of(str(getattr(engine.job, "location", "") or "")))[1] or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "choose_answer.currency_box")
            local = ""
        # "...compensation expectation? Please also specify your currency" asks
        # the amount too: NBCUniversal's box got a bare "EUR".
        # Körber: "What are your salary expectations? (Gross/year including
        # currency)" -- the plural slipped past and "EUR" alone went out
        # (2026-11-06). A free-text box that names the pay asks the amount.
        asks_amount = re.search(r"(?i)\b(?:expectation\w*|expected|desired|requirement\w*|how much|wish\w*)\b", str(field.label or "")) \
            or (not field.options and re.search(
                r"(?i)\b(?:salary|salaries|compensation|pay|wage|gehalt\w*|remuneration|income|ctc)\b", str(field.label or "")))
        if local and not asks_amount:
            row = local
            if field.options:
                row = next((str(o) for o in field.options
                            if re.search(rf"\b{local}\b", str(o), re.I)), "")
            if row and normalize_text(str(field.value or "")) != normalize_text(row):
                print(f"      [PAY-CURRENCY] {str(field.label)[:40]}: {row}")
                return AnswerDecision(field, row, {"source": "PAY_POLICY", "intent": "SALARY_CURRENCY"}, False)

    # ONE CEFR LEVEL PER BOX IS A LEVEL SCALE, NOT SIX QUESTIONS. Hirex
    # (kloia) drew "What is your level of English?" as six loose checkboxes
    # A1..C2; each was answered false and the required level stayed empty.
    # Only the box naming the held level is ticked.
    if field.kind == "checkbox" and re.fullmatch(r"[abc][12]", label_n):
        prefs = dict((engine.profile_data or {}).get("preferences") or {})
        context_n = normalize_text(str(field.context_text or ""))
        language = next((name for name in sorted(_LANGUAGE_NAMES, key=lambda n: n == "english")
                         if name in context_n), "english")
        held = normalize_text(str(prefs.get(f"{language}_cefr") or "")).strip()
        if held:
            want = "true" if label_n == held else "false"
            if (want == "true") != (normalize_text(str(field.value or "")) in {"true", "yes", "on", "checked"}):
                return AnswerDecision(field, want, {"source": "PROFILE_RECORD", "intent": "LANGUAGE_PROFICIENCY"}, False)
            _skip(ignored_optional, field, "CEFR kutusu zaten doğru")
            return None

    # A PAY PERIOD BOX IS NOT THE AMOUNT. Keka's "Monthly" beside the salary
    # (expectedSalary.salaryPeriod) was offered 95000 twice.
    if label_n in {"monthly", "yearly", "annually", "annual", "per month", "per year", "per annum",
                   "hourly", "weekly", "aylik", "yillik", "monatlich", "jahrlich"} \
            and _PAY_QUESTION_RX.search(str(field.context_text or "")[:300]) and not field.options:
        _skip(ignored_optional, field, "maaş dönemi kutusu (tutar değil)")
        engine._mark_deliberate_blank(field)
        return None

    # AN UPLOAD INSTRUCTION IS NOT A QUESTION. Eye-Able's required text box
    # "Abschlusszeugnis bitte unter 'Andere' hochladen" was answered by a
    # model with "I have uploaded my B.Sc. degree certificate" -- untrue.
    if not str(field.value or "").strip():
        instruction = _upload_instruction_answer(field)
        if instruction:
            print(f"      [UPLOAD-NOTE] yükleme talimatı kutusu: {field.label[:70]} -> {instruction}")
            return AnswerDecision(field, instruction, {"source": "POLICY", "intent": "UPLOAD_INSTRUCTION"}, False)

    # A TICK BOX NAMED AFTER A LIST QUESTION IS THAT LIST'S ROW. Workday
    # (Maersk) briefly draws a picker's rows as checkboxes labelled with the
    # question ("Please specify your Gender"); "Male" was written into one
    # and the step stopped. The list itself holds the answer.
    if field.kind == "checkbox" and any(
        other is not field and other.kind in {"select", "combobox", "radio"}
        and normalize_text(str(other.label or "")) == normalize_text(str(field.label or ""))
        for other in (fields or [])
    ):
        _skip(ignored_optional, field, "liste sorusunun satiri")
        return None

    # "ARE YOU AN LLM?" IS A BOT CHECK IN WORDS (Prior Labs): the person's to
    # answer. Skipped, the page agent typed an answer into it (2026-12-26).
    if BOT_QUESTION.match(str(field.label or "")):
        if field.required:
            raise ManualCheckpoint(
                f"kişiye ait bot sorusu: {str(field.label)[:80]}", code="bot_question", recoverable=False)
        _skip(ignored_optional, field, "bot sorusu")
        return None

    # A BINDING ARBITRATION AGREEMENT IS SIGNED BY THE PERSON (Autodesk, 2026-12-28).
    label_text = str(field.label or "")
    if ARBITRATION.search(label_text) or (
            SIGNING_LABEL.match(label_text) and ARBITRATION.search(str(field.context_text or "")[:3000])):
        needed = field.required or not str(field.kind or "").startswith("checkbox")
        if needed and not accepts_arbitration():
            raise ManualCheckpoint(
                f"question left to the user: arbitration agreement ({label_text[:60]})",
                code="arbitration_agreement", recoverable=False)
        if not needed:
            _skip(ignored_optional, field, "istege bagli tahkim sozlesmesi")
            return None

    # A CAPTCHA BOX IS NEVER ANSWERED. Manpower (HU) labelled it "CAPTCHA";
    # the policy typed "No" into it twice before the security hold noticed.
    # Left empty, the security gate owns it (captcha_policy).
    if field.kind in {"text", "number", "textarea"} and re.search(
        r"\bcaptcha\b|security code|code from the image|(?:text|characters|letters) (?:in|from|shown in) (?:the )?(?:image|picture)|kod z obrazka|g[uü]venlik kodu|sicherheitscode",
        f"{field.label} {getattr(field, 'dom_id', '') or ''}", re.I,
    ):
        print(f"      [SECURITY] CAPTCHA kutusu cevaplanmaz: {field.label[:60]}")
        _skip(ignored_optional, field, "captcha kutusu")
        return None

    # NO QUESTION IS LEFT FOR THE APPLICANT (user, 2026-11-18: "remove that
    # rule; the program can answer everything by itself"). A declaration about
    # AI or automated applying is answered like any other question.

    # AN OPTIONAL "WHO WOULD YOU NOT WORK FOR" BOX STAYS EMPTY. Randstad's
    # "Undesirable clients / Nemkívánatos ügyfelek" got a model's invented
    # complaint about clients; the applicant named none.
    if not field.required and re.search(
        r"undesirable (?:client|employer|compan)|unwanted (?:client|employer)|nemk(?:i|í)v(?:a|á)natos"
        r"|companies (?:you|to) (?:do not|don't) want|blacklist|black list", str(field.label or ""), re.I,
    ):
        _skip(ignored_optional, field, "istenmeyen isveren listesi")
        engine._mark_deliberate_blank(field)
        return None

    # A SECOND NATIONALITY IS NOT THE FIRST ONE AGAIN. SuccessFactors asks
    # "Nationality 1 *" and an optional "Nationality 2"; the applicant has one
    # citizenship, and the policy wrote Türkiye into both.
    if not field.required and re.search(
        r"\b(?:nationality|citizenship|staatsangeh[oö]rigkeit|nationalit[eé]|nazionalit[aà]|"
        r"nacionalidad|nationaliteit|uyruk)\s*(?:2|ii|#\s*2)\b"
        r"|\b(?:second|2nd|other|additional|weitere|zweite|seconde|segunda|seconda|tweede|ikinci)\s+"
        r"(?:nationality|citizenship|staatsangeh[oö]rigkeit|nationalit[eé]|nazionalit[aà]|nacionalidad|nationaliteit|uyruk)",
        str(field.label or ""), re.I,
    ):
        _skip(ignored_optional, field, "ikinci uyruk yok")
        engine._mark_deliberate_blank(field)
        return None

    # A CERTIFICATE IS A RECORD (ANSWERING_DOCTRINE). SuccessFactors'
    # "Professional Qualification and/or licence" lists were filled "Other",
    # "Other", "ITIL" for an applicant whose profile holds no certification.
    # A list or box that asks to NAME one is answered from the record only;
    # a yes/no question about holding one is left to the normal flow.
    label_text = str(field.label or "")
    if field.kind in {"select", "combobox", "text"} and re.search(
        r"\b(certifications?|certificates?|licen[cs]es?|professional qualifications?|"
        r"zertifikate?|qualifications? professionnelles?|certificaci[oó]n(?:es)?|sertifika)\b",
        label_text, re.I,
    ) and not re.search(r"driv|f[uü]hrerschein|ehliyet|permis de conduire", label_text, re.I) and not re.search(
        # "Certificate / Degree" (BNP Paribas) is answered by the degree on record.
        r"\b(?:degree|diploma|dipl[oô]me|abschluss|education)\b", label_text, re.I,
    ) and not re.match(
        # "13) Could any restrictions from a former employer ... requiring a
        # certification ...?" (Leidos, 4 jobs) is a question, not a cert list.
        # "8. I understand that <employer> requires an American Heart Association
        # certification for all positions that ..." is a statement (2026-12-27).
        r"\s*(?:\d+\s*[).:-]\s*)?(?:do|does|are|is|have|has|did|will|can|could|would|may|should|i (?:understand|acknowledge|agree|am aware))\b", label_text, re.I,
    ) and "?" not in label_text and len(label_text) <= 160 and not re.search(
        # A privacy notice that mentions certificates in passing is a consent
        # (Plexus: "Data Protection Information for Job Applicants ..." x2).
        r"(?i)data protection|privacy|datenschutz|consent|einwillig|gdpr|personal data"
        # "Candidate Certification & Employment Acknowledgment" (FORTE) is the
        # applicant's word that the form is true, not a certificate held.
        r"|acknowledge?ment|\b(?:applicant|candidate)(?:['\u2019]?s)?\s+certification\b|certification\s+(?:statement|of\s+(?:truth|accuracy|application))",
        label_text,
    ):
        certs = [c for c in list((getattr(engine, "profile_data", None) or {}).get("certifications") or []) if c]
        if not certs:
            if not field.required:
                _skip(ignored_optional, field, "profilde sertifika yok")
                engine._mark_deliberate_blank(field)
                return None
            none_row = next((o for o in list(field.options or []) if re.fullmatch(
                r"\s*(?:none|n/?a|not applicable|no(?:ne)? certification|keine|aucune?|ninguna?|yok)\s*",
                str(o), re.I)), None)
            if none_row:
                return AnswerDecision(field, none_row, {"source": "PROFILE_RECORD", "intent": "CERTIFICATION"}, False)
            # AN OPEN "ADD CERTIFICATE" EDITOR IS CANCELLED, not filled: Citco's
            # Oracle "Licenses and Certificates -- OPTIONAL" editor stood open
            # with its required "License or Certificate" box (2026-12-21);
            # "None" there would be saved as a certificate named None.
            try:
                if engine._drop_surplus_history_row(field):
                    print(f"      [CERT] {label_text[:60]}: sertifika kaydı yok; açık editör kapatıldı")
                    # Handled: no later path may fill it ("None" was saved anyway).
                    _skip(ignored_optional, field, "sertifika editörü kapatıldı")
                    try:
                        engine._mark_deliberate_blank(field)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "certification.cancel_editor.blank")
                    return None
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "certification.cancel_editor")
            # ONE BOX FOR THE WHOLE LIST ("Certifications & Awards Earned") is a
            # question of the form itself, and "None" is its true answer
            # (Paylocity, 2026-12-25). An editor asks for ONE certificate.
            if field.kind in {"text", "textarea", "combobox"} and re.search(r"(?i)\bcertifications\b.{0,20}\b(?:awards|earned|held)\b", label_text):
                return AnswerDecision(field, "None", {"source": "PROFILE_RECORD", "intent": "CERTIFICATION"}, False)
            # No "None" is typed: inside Oracle's add-certificate editor it was
            # saved as a certificate named "None" (Citco, 2026-12-21).
            raise ManualCheckpoint(
                f"Sertifika kaydı yok, zorunlu alan: {label_text}", code="record_missing", recoverable=True,
            )

    # A DISTRICT LIST IS ANSWERED BY THE DISTRICT. Taleo's "Region" under
    # Türkiye / Istanbul lists Adalar, Avcilar, ... Kadikoy; its value is in
    # the record (personal.district), and "Not Specified" is refused.
    if field.kind in {"select", "combobox"} and re.fullmatch(
        r"\s*(?:region|district|county|borough|ilce|il\u00e7e|bezirk|arrondissement|distrito)\s*\*?\s*",
        str(field.label or ""), re.I,
    ):
        personal = dict((getattr(engine, "profile_data", None) or {}).get("personal") or {})
        district = str(personal.get("district") or "").strip()
        if district:
            row = next((o for o in list(field.options or [])
                        if normalize_text(str(o)) == normalize_text(district)), None)
            if row:
                return AnswerDecision(field, row, {"source": "PROFILE_RECORD", "intent": "PROFILE_DISTRICT"}, False)

    # A LONE "I DO NOT WANT TO UPLOAD" RADIO IS THE OTHER HALF OF A PAIR.
    # Taleo names "I want to upload a resume." and "I do not want to upload a
    # resume." as two one-row groups (different names, one choice); each was
    # answered in turn and the pair flipped forever (Scripps). Documents go
    # first, so the refusing half is never chosen.
    options_now = [str(o) for o in list(field.options or []) if str(o).strip()]
    if field.kind == "radio" and len(options_now) == 1 and re.search(
        r"\b(?:do not|don't|dont|not|no|without)\b[^.]{0,30}\b(?:upload|attach|provide|submit|add)\w*\b[^.]{0,30}"
        r"\b(?:resume|cv|curriculum|cover letter|document)",
        options_now[0], re.I,
    ):
        _skip(ignored_optional, field, "belge yuklememe secenegi secilmez")
        engine._mark_deliberate_blank(field)
        return None

    # A LIST OF LICENCES AND CERTIFICATES IS A RECORD, not a skills checklist.
    # BCAA's "Do you hold any licences and certifications?" (General Insurance
    # Level 1-3, CPA, PMP ...) got "General Insurance Level 3" from a model;
    # the profile holds none. Only a "none" row, or nothing.
    if field.kind in {"checkbox_group", "multiselect", "select", "combobox"} and re.search(
        r"\b(?:licen[cs]\w*|certif\w*|zertifi\w*|sertifika\w*)\b", label_text, re.I,
    ) and len([o for o in list(field.options or []) if str(o).strip()]) >= 3:
        certs = [c for c in list((getattr(engine, "profile_data", None) or {}).get("certifications") or []) if c]
        if not certs:
            none_row = next((o for o in field.options or [] if re.match(
                r"\s*(?:none|no(?:ne)? of the above|not applicable|n/?a|keine|aucun|ninguno|nessun|geen|hicbiri|i (?:do not|don't) (?:hold|have))\b",
                str(o), re.I)), None)
            if none_row:
                return AnswerDecision(field, none_row, {"source": "PROFILE_RECORD", "intent": "CERTIFICATION"}, False)
            if not field.required:
                _skip(ignored_optional, field, "kayitli sertifika/lisans yok")
                engine._mark_deliberate_blank(field)
                return None

    sponsored = [str(o) for o in (field.options or []) if _SPONSORED_YES_RX.match(str(o))]
    if len(sponsored) == 1:
        claim, truth = legal_truth_from_profile(
            field.label, profile=engine.answer_engine.profile, job=engine.job,
            profile_data=dict(engine.profile_data or {}), context=str(getattr(field, "context_text", "") or ""),
        )
        if claim is not None and claim.topic == RIGHT_TO_WORK and truth is False:
            return AnswerDecision(field, sponsored[0], {"source": "PROFILE_RECORD", "intent": "WORK_AUTHORIZATION"}, False)

    # "IF YES, LIST EACH CRIME ... IF NO, ENTER N/A" under a truthful No
    # (Husco's ADP form, 2026-12-27): nothing to list, so nothing sensitive.
    if field.kind in {"text", "textarea"} and re.match(
        r"(?i)\s*(?:\d*\s*[a-z]?\s*[).:-]\s*)*if (?:yes|so|you (?:have )?answered yes|applicable)\b", label_text,
    ) and re.search(r"(?i)\b(?:crimes?|convict\w*|criminal|felon\w*|misdemeanou?rs?|offen[sc]es?|charges?)\b.{0,200}\b(?:court|convict\w*|charge|occurred|date|explain|details?|describe)\b", label_text):
        record = (getattr(engine, "profile_data", None) or {}).get("personal") or {}
        if str(record.get("criminal_record") or "").strip().casefold() in {"no", "false", "none"}:
            return AnswerDecision(field, "N/A", {"source": "PROFILE_RECORD", "intent": "NO_CRIMINAL_RECORD"}, False)

    # ...AND HOLDING ONE IS THE SAME RECORD. Altia's "Do you have any current
    # certificate related to the position?" went to the model, which answered
    # "Yes, I hold a B.Sc. ..." -- a degree is not a certificate, and the
    # profile holds none. With no certification on record the answer is No.
    if re.match(r"\s*(?:do|does|are|is|have|has|did)\b", label_text, re.I) and re.search(
        # The question's own sentence, not the note after it (Yale).
        r"\b(?:certificat\w*|certified|zertifi\w*|certifica\w*|sertifika\w*)\b", label_text.split("?")[0], re.I,
    ) and not re.search(
        r"good conduct|criminal|police|birth|medical|health|vaccin|residen|driv|f[uü]hrerschein|ehliyet"
        r"|tax|employment certificate|work certificate|arbeitszeugnis|degree|diploma",
        label_text, re.I,
    ) and field.kind in {"select", "combobox", "radio", "text", "textarea"}:
        certs = [c for c in list((getattr(engine, "profile_data", None) or {}).get("certifications") or []) if c]
        if not certs:
            options = [str(o) for o in list(field.options or []) if str(o).strip()]
            if options:
                no_row = next((o for o in options if re.fullmatch(r"\s*(?:no|nein|non|nee|hay[iı]r)\s*\.?\s*", o, re.I)), None)
                if no_row:
                    return AnswerDecision(field, no_row, {"source": "PROFILE_RECORD", "intent": "CERTIFICATION"}, False)
            elif field.kind in {"text", "textarea"}:
                return AnswerDecision(field, "No", {"source": "PROFILE_RECORD", "intent": "CERTIFICATION"}, False)

    # An optional second address line holds what the first could not; the
    # applicant's address fits one line ("Kadikoy, Istanbul, Türkiye" was
    # written into SuccessFactors' "2nd address Line").
    if not field.required and field.kind in {"text", "textarea"} and re.search(
        r"\b(?:address line [23]|address [23]|2nd address line|second address line|street address 2|"
        r"adresszusatz|adresse (?:ligne )?2|indirizzo 2)\b",
        str(field.label or ""), re.I,
    ):
        _skip(ignored_optional, field, "ikinci adres satiri bos")
        engine._mark_deliberate_blank(field)
        return None

    # A bare optional "Other" under LinkedIn / GitHub / Portfolio is one more
    # link; a paragraph about the role was typed into it (2026-12-26).
    if not field.required and field.kind in {"text", "url"} and re.fullmatch(
        r"\W*other(?: (?:links?|websites?|urls?|profiles?))?\W*", str(field.label or ""), re.I,
    ):
        _skip(ignored_optional, field, "'Other' kutusu bos (opsiyonel)")
        engine._mark_deliberate_blank(field)
        return None

    # THE CLOCK OF A DATE IS NOT ASKED. Smals splits the birth date into
    # day/month/year AND hour/minute lists (CBIRTHDATE_HH, _MIN); three
    # routes spent 9-12 s each to agree the optional time stays empty.
    named = f"{field.label or ''} {getattr(field, 'dom_id', '') or ''} {field.key or ''}"
    if not field.required and field.kind in {"select", "combobox"} and re.search(
        r"(birth|geboorte|geburt|naissance|nacimiento|date|datum|fecha)", named, re.I,
    ) and re.search(r"(?:_|\b)(hh|hour|hours|min|mins|minute|minutes|uur|stunde|heure)\b", named, re.I):
        numbers = [str(o).strip() for o in list(field.options or []) if str(o).strip().isdigit()]
        if numbers and all(int(n) <= 59 for n in numbers):
            _skip(ignored_optional, field, "tarihin saat/dakika parcasi")
            engine._mark_deliberate_blank(field)
            return None

    # The site already lists the CV's skills; its box only adds more (ADP).
    if not field.required and field.kind == "combobox" and re.match(r"(?i)\s*(?:search|add) (?:for )?(?:a )?skills?\b", str(field.label or "")):
        from .parsed_skills import site_already_lists_skills

        if site_already_lists_skills(engine):
            _skip(ignored_optional, field, "beceriler CV'den zaten listelenmiş")
            engine._mark_deliberate_blank(field)
            return None

    # A SKILLS BOX TAKES SKILLS. Allgeier's one-line "Skills hinzufügen" got a
    # model's paragraph ("I have worked as a System & Network Assistant...").
    # The recorded skills, short, comma-separated.
    if field.kind == "text" and "?" not in str(field.label or "") and re.fullmatch(
        r"\s*(?:add |key |your |technical )?(?:skills?|f(?:ä|ae|a)higkeiten|kenntnisse|kompetenzen|"
        r"competenze|comp(?:é|e)tences|vaardigheden|habilidades|yetenekler|beceriler)"
        r"(?:\s+(?:hinzuf(?:ü|ue|u)gen|eingeben|add|ekle|toevoegen|ajouter|aggiungi))?\s*(?:\(optional\))?\s*\*?\s*",
        str(field.label or ""), re.I,
    ):
        names = {
            "microsoft_365": "Microsoft 365", "active_directory": "Active Directory",
            "windows_server": "Windows Server", "dns": "DNS", "dhcp": "DHCP", "linux": "Linux",
            "vmware": "VMware", "proxmox": "Proxmox", "networking": "Networking", "firewalls": "Firewalls",
            "azure": "Azure", "help_desk": "IT Support", "monitoring": "Monitoring",
            "backup_recovery": "Backup & Recovery", "powershell": "PowerShell", "python": "Python",
            "terraform": "Terraform",
        }
        skills = dict((getattr(engine, "profile_data", None) or {}).get("skills_years") or {})
        listed = [names.get(key, key.replace("_", " ").title()) for key in skills][:10]
        if listed:
            return AnswerDecision(field, ", ".join(listed), {"source": "PROFILE_RECORD", "intent": "SKILLS_LIST"}, False)

    # A ROW OF THE UPLOADED-FILES TABLE NAMES ITS FILE. Schwarz Digits lists
    # each attached file with its own "Kategorie" select; the model answered
    # "Anschreiben" once and the memo gave the CV row the same.
    if field.kind in {"select", "combobox"}:
        row_kind = engine._document_row_category(field)
        if row_kind:
            return AnswerDecision(field, row_kind, {"source": "DOCUMENT_ROW", "intent": "DOCUMENT_CATEGORY"}, False)

    # THE DOCUMENT-TYPE LIST OF AN UPLOAD IS NOT A QUESTION. The upload writer
    # sets it before the file (_choose_document_category); answered again here
    # hr-manager's list was switched to "Other documents" after the CV.
    if field.kind in {"select", "combobox"} and engine._is_document_category_select(field):
        _skip(ignored_optional, field, "belge kategori secimi")
        engine._mark_deliberate_blank(field)
        return None

    # A one-time code comes from the mailbox (account_flow), never from the
    # profile, a policy or a model: an invented code is a failed login on the
    # applicant's real account. The checkpoint routes to the mail reader.
    if is_one_time_code_field(field.label, field.context_text):
        where = f"{field.label} {field.context_text[:1500]}"
        texted = re.search(r"\bsms\b|text message|phone|telefon|mobil", where, re.I)
        mailed = re.search(r"e-?mail|@|posta|courriel|postfach|inbox", where, re.I)
        print(f"      [FORM-AGENT] tek kullanımlık kod kutusu cevaplanmaz, mailden okunur: {field.label[:80]}")
        # An authenticator app's code is on the person's phone: no mail brings it
        # (SuccessFactors "Securing Your Account", Fujitsu 2026-12-03).
        if re.search(r"(?i)authenticator|\bqr[ -]?code\b|two[- ]?factor|2[- ]?step|two[- ]step|securing your account", where):
            raise ManualCheckpoint(
                "Hesap iki adımlı doğrulama (telefon uygulaması) istiyor; kod kullanıcıda.",
                code="account_two_factor", recoverable=False,
            )
        raise ManualCheckpoint(
            f"Doğrulama kodu kutusu: {field.label}",
            code="two_factor" if texted and not mailed else "email_verification",
            recoverable=False,
        )

    if field.kind in {"checkbox", "checkbox_group", "radio"}:
        rule = (
            _rating_ladder(engine, field) if field.kind == "radio"
            else _checkbox_policy(engine, field) or _profile_checklist(engine, field)
        )
        if rule is not None:
            answer, intent = rule
            print(f"      [PROFILE-FIRST] {intent}: {answer} ({field.label[:70]})")
            return AnswerDecision(field, answer, {"source": "POLICY", "intent": intent}, False)

    # A PASSWORD BOX TAKES THE STORED PASSWORD. It is a credential, not a
    # sensitive fact: Lenovo's application form asked "Password" / "Confirm
    # password" for its own portal and the policy planner stopped the run as
    # "cannot be answered safely" with the password sitting in the profile.
    # credentials_for() owns which password belongs to which host.
    if field.kind == "password":
        password = str(
            engine.answer_engine.profile.credentials_for(str(engine.page.url or "")).get("password") or ""
        )
        if password:
            print(f"      [PROFILE-FIRST] password: *** ({field.label[:60]})")
            return AnswerDecision(field, password, {"source": "PROFILE", "intent": "PROFILE_PASSWORD"}, False)

    # A COUNTRY LIST WITHOUT HIS COUNTRY, AND NOT REQUIRED: blank is the true
    # answer. Eleven AI routes were asked for 75 s to find Türkiye among
    # UltiPro's 40 hiring countries (2026-12-20).
    if (
        field.kind == "select" and not field.required and not str(field.value or "").strip()
        and len(list(field.options or [])) >= 10
    ):
        from ..country_names import is_home_country
        from ..utils import is_home_demonym  # "Turkish" in EBA's nationality list
        if classify_intent(field.label, field.context_text, kind=field.kind,
                           options=list(field.options)) in _COUNTRY_FACT_INTENTS \
                and not any(is_home_country(str(o)) or is_home_demonym(str(o)) for o in field.options) \
                and not_applicable_option(list(field.options)) is None:
            _skip(ignored_optional, field, f"ülke listesinde {applicant.home().name} yok (opsiyonel)")
            engine._deferred_operations.add(engine._operation_key(field))
            return None
    # A NOTE NOBODY ASKED FOR STAYS EMPTY. "P.S. optional" got "Turkey" on three
    # forms, "Comments about the file" an invented reference letter (Cognizant).
    if not field.required and field.kind in {"text", "textarea"} and re.match(
        r"(?i)^\W*(?:p\.?\s?s\.?(?:\s*\(?optional\)?)?\W*$|(?:comments?|notes?|description) (?:about|on|for|of) (?:the|this|your) (?:file|document|attachment|upload))",
        str(field.label or "").strip(),
    ):
        _skip(ignored_optional, field, "opsiyonel not kutusu")
        engine._deferred_operations.add(engine._operation_key(field))
        return None
    # THE DETAILS OF A U.S. STATUS HE DOES NOT HOLD. "Type of employment
    # authorization / I-94 status" lists H-1B, F-1, DACA... and its "End date"
    # got a sentence cut at 30 characters (UC San Diego, 2026-12-25). The page
    # already heard "no right to work, needs sponsorship": both stay empty.
    if not field.required and re.search(
        r"(?i)\bi-?\s?94\b|^\W*(?:type|class|end date|expir\w+(?: date)?) of (?:your )?(?:current )?"
        r"(?:u\.?s\.? )?(?:employment authori[sz]ation|work authori[sz]ation|visa status|immigration status)", str(field.label or "")
    ):
        _skip(ignored_optional, field, "sahip olunmayan ABD statüsünün ayrıntısı (opsiyonel)")
        engine._mark_deliberate_blank(field)
        engine._deferred_operations.add(engine._operation_key(field))
        return None
    # A SALUTATION LIST WITHOUT FORMS OF ADDRESS was misread (EY's showed 96
    # foreign rows); a model chose the row "a". Optional: left empty.
    if not field.required and field.options and len(field.options) > 15 \
            and re.match(r"(?i)^\W*(?:salutation|anrede|honorific|civilit)", str(field.label or "")) \
            and not _salutation_rows(list(field.options)):
        _skip(ignored_optional, field, "hitap listesi okunamadı (opsiyonel)")
        engine._deferred_operations.add(engine._operation_key(field))
        return None
    # "I DECLINE TO SAY" BESIDE AN ANSWERED QUESTION IS ITS OTHER ANSWER. UltiPro
    # hangs the box under "Are you an Indigenous Person?": ticking it cleared the
    # recorded No, the No cleared the tick, and the job stopped (2026-12-20).
    if field.kind == "checkbox" and _DECLINE_BOX_RX.match(str(field.label or "").strip()):
        at = next((i for i, f in enumerate(fields) if f.key == field.key), 0)
        owner = fields[at - 1] if at > 0 else None
        if owner is not None and owner.kind in {"select", "radio", "combobox"} and str(owner.value or "").strip():
            _skip(ignored_optional, field, f"üstündeki soru cevaplı: {str(owner.label or '')[:50]}")
            engine._deferred_operations.add(engine._operation_key(field))
            return None

    # V67 PROFILE-FIRST FIREWALL.  Authoritative identity/contact fields
    # are resolved from the local profile BEFORE any legal policy or LLM
    # sees them.  This preserves strict DOM order while making it
    # structurally impossible for Visa Sponsorship=Yes to leak into
    # First Name / Last Name / Email / Phone / Address / LinkedIn.
    protected_semantic = engine._semantic_profile_kind(field)
    if chosen is not None and dict(chosen_meta or {}).get("intent") == "NO_BLOG":
        protected_semantic = ""
    # A BOX THE ROW MAP OWNS IS THE RECORD'S. Breezy's work-history "Title"
    # lost its employer context once Company was filled (the placeholder was
    # the only "Company" text), so the firewall read it as the honorific and
    # wrote "Mr" as the job title of two jobs. The page structure decides
    # before any label word does.
    if protected_semantic and field.kind not in {"radio", "checkbox"}:
        try:
            row_owned = engine._repeat_row_answer(field, observe_only=True)
            # A REFERENCES SECTION OWNS ONLY BOXES THAT NAME A REFEREE.
            # meteocontrol (Personio) has an "Employment reference" upload; the
            # applicant's own "Phone Number" was read as a referee's phone and
            # left blank three runs in a row (2026-10-30..11-01).
            if row_owned is not None and row_owned[0] == "reference" and not re.search(
                r"(?i)refer|referenz|r[ée]f[ée]rence|referee|empfehl", str(field.label or "")
            ):
                row_owned = None
            if row_owned is not None:
                protected_semantic = ""
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "fill_visible_form.row_owned")
    if protected_semantic and field.kind in STRUCTURED_KINDS:
        # V68 PROFILE OPTION LOCK. Before writing an authoritative
        # profile fact into a structured widget, observe its REAL
        # options. If Istanbul/Turkey/etc. is not offered, do not let
        # an LLM invent an alternative such as "Global".
        try:
            prepared_profile_field = engine._agent_prepare_field(field)
            if prepared_profile_field.options:
                field = prepared_profile_field
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")
    # A LIST OF SENTENCES IS NOT A LIST OF PLACES. City of Edmonton's "Please
    # indicate your City of Edmonton ... employment history" read as the city
    # question ("City of"), and "Istanbul" was searched among "I have never
    # worked for the City of Edmonton ..." rows (2026-11-19).
    if protected_semantic in {"city", "state", "country", "street_address", "postal_code"} and field.options:
        real = [str(o) for o in field.options if str(o).strip()]
        if real and all(len(o.split()) > 5 for o in real):
            protected_semantic = ""
    # A LEGAL-STATUS LIST IS THE LEGAL RULE'S. "Please indicate what type of
    # eligibility you have to work in Canada" (Citizen / Permanent Resident /
    # Work Permit ... / Not eligible) took the citizenship fact, found no
    # "Turkey" row and was skipped as optional (City of Edmonton).
    if protected_semantic and field.options:
        try:
            if read_legal_claim(str(field.label or "")) is not None:
                protected_semantic = ""
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "profile_first.legal_list")
    # A LONE CHECKBOX IS NOT A GENDER QUESTION: IQVIA's Voluntary Disclosures
    # box under "...on the basis of race, sex..." was given "Male" (2026-10-19).
    if protected_semantic in {"gender", "sex"} and field.kind == "checkbox" and not field.options:
        protected_semantic = ""
    if (
        protected_semantic in {"gender", "sex"}
        and field.options
        and not any(canonical_gender(o) in {"male", "female"} for o in field.options)
    ):
        # The label says "gender", the rows are not genders: "Is your gender
        # identity the same as the sex you were assigned at birth?" is a
        # Yes/No, and "Male" against it stopped a required question dead.
        protected_semantic = ""
    # A YES/NO LIST NEVER HOLDS AN ADDRESS, A NAME OR A NUMBER. "I acknowledge
    # and agree to receiving text and email communications" took the e-mail
    # address against ['Yes', 'No'] and dropped the job (Workday, 2026-12-25).
    if protected_semantic and field.options and field.kind in STRUCTURED_KINDS:
        _rows = [normalize_text(str(o)).strip() for o in field.options]
        _rows = [r for r in _rows if r and not re.match(r"(?:please )?select\b|choose\b|seciniz|bitte\b|-+$", r)]
        if _rows and set(_rows) <= {"yes", "no", "evet", "hayir", "ja", "nein", "nee", "oui", "non", "si"}:
            protected_semantic = ""
    if protected_semantic:
        profile_answer = engine._deterministic_profile_answer(field)
        # A REQUIRED WEBSITE TAKES THE LINKEDIN PROFILE. Banco BAI's required
        # "URL pessoal" stopped as "profile fact missing"; the applicant's
        # public page is their LinkedIn.
        if not profile_answer and protected_semantic in {"website", "social_profile"} and field.required:
            profile_answer = str((dict(getattr(engine.answer_engine.profile, "personal", {}) or {})).get("linkedin_url") or "").strip() or None
        # A VOLUNTARY SURVEY IS NOT VOLUNTEERED INTO. Greenhouse's optional
        # "What is your gender identity?" sits under "Demographic Survey";
        # answering it from the profile turned the site's "I consent to ...
        # processing my responses to the demographic data surveys" box
        # required, which the engine may not tick for the applicant -- a
        # finished application stopped there. A required gender/Anrede
        # question is unaffected. The consent box is the reason, so the rule
        # holds only where one is on the form: Workday's Canadian "Voluntary
        # Disclosures" has none, and its sex/gender rows were left blank
        # beside a race row the policy answered.
        # ...unless the applicant has recorded their survey answers: then the
        # consent box is ticked by policy (policy_demographics) and the survey
        # is answered (user, 2026-10-12: "diversity sorularını yapamıyor").
        recorded_survey = any(
            str((dict(getattr(engine, "profile_data", {}) or {}).get("personal") or {}).get(key) or "").strip()
            for key in ("race", "sexual_orientation", "gender_identity")
        )
        if (
            profile_answer
            and not recorded_survey
            and not field.required
            and protected_semantic in {"gender", "sex"}
            and re.search(
                r"demographic|voluntary|self[\s-]*identif|survey|diversity|equal\s+opportunit|\beeo",
                normalize_text(f"{field.label} {field.context_text[:1200]}"),
            )
            and _has_survey_consent_box(fields)
        ):
            _skip(ignored_optional, field, "opsiyonel demografik anket (onay kutusu var)")
            engine._mark_deliberate_blank(field)
            print(f"      [PROFILE-FIRST] optional demographic survey left blank: {field.label[:100]}")
            return None
        if (
            profile_answer
            and field.kind in STRUCTURED_KINDS
            and not field.options
            and not field.required
            and protected_semantic in {"city", "state"}
        ):
            _skip(ignored_optional, field, "opsiyonel sehir/eyalet kutusu listesiz")
            engine._deferred_operations.add(engine._operation_key(field))
            print(f"      [PROFILE-FIRST] optional opaque location control skipped: {field.label[:100]}")
            return None
        if profile_answer and protected_semantic == "state" and engine._component_list_is_empty(field):
            _skip(ignored_optional, field, "eyalet listesi bu ülke için boş")
            engine._mark_deliberate_blank(field)
            print(f"      [PROFILE-FIRST] {field.label[:60]}: listede '-' dışında satır yok; boş bırakıldı")
            return None
        if profile_answer and engine._answer_shape_safe(field, profile_answer):
            # A LIST THAT ONLY ASKS FOR TYPING HAS NO ROWS YET. Bizneo's
            # select2 City showed "Please enter 3 or more characters"; read
            # as the only option, Istanbul "was not in the list" and the run
            # stopped. The writer types and picks the row.
            real_rows = [
                option for option in list(field.options or [])
                if not engine._DROPDOWN_PLACEHOLDER_RX.search(normalize_text(str(option)))
            ]
            # Forty states under a "Searching…" row are the list itself (Yello).
            if len(real_rows) < min(40, len(list(field.options or []))) and protected_semantic in {"city", "state"}:
                # A list that still asks for typing shows only the last search
                # (Noesis: a stale "Kadikoy, Saricam, Adana" over the prompt).
                real_rows = []
            if field.kind in STRUCTURED_KINDS and real_rows:
                visible_profile_choice = find_option(str(profile_answer), real_rows)
                if visible_profile_choice is None and protected_semantic in {"city", "state"}:
                    # A JURISDICTION LIST THE APPLICANT IS NOT IN.
                    #
                    # Jobvite's "Province / State" on a Fremont, CA role
                    # lists the 50 US states and offers "Not Applicable"
                    # as its first row. The applicant lives in one city,
                    # so no state matched and the run stopped dead on an
                    # unrecoverable checkpoint -- with the form's own
                    # answer for exactly this case sitting in the list.
                    #
                    # Only city/state, and only a row the list itself
                    # offers: this picks the truthful option, it never
                    # invents a residence. Country keeps the hard stop,
                    # because a country list that omits Türkiye is a
                    # list the applicant genuinely cannot answer.
                    escape_row = not_applicable_option(list(field.options or []))
                    # THE ONLY ROW FOR HIS COUNTRY. Getinge's State list after
                    # Türkiye holds the single row "All"; Istanbul was searched
                    # for three minutes and the job ended (2026-12-12).
                    if not escape_row and len(real_rows) == 1 and normalize_text(str(real_rows[0])) in {
                        "all", "all regions", "all states", "any", "alle", "tous", "toutes", "todos", "tutti",
                    }:
                        escape_row = str(real_rows[0])
                    if escape_row:
                        print(
                            f"      [PROFILE-FIRST] {field.label[:60]}: "
                            f"{profile_answer} listede yok; listenin kendi "
                            f"karşılığı seçildi: {escape_row}"
                        )
                        visible_profile_choice = escape_row
                if visible_profile_choice is None and protected_semantic not in {"phone", "country", "nationality"}:
                    # A COUNTRY LIST ASKS FOR THE COUNTRY, whatever its label.
                    # Google Careers' "Address" is a country picker (Afghanistan,
                    # Åland Islands, ...): "Istanbul, Turkey" matched no row and
                    # the job stopped. The applicant's country row answers it.
                    from ..country_names import is_home_country
                    rows = [str(row) for row in (field.options or [])]
                    home_rows = [row for row in rows if is_home_country(row)]
                    if len(rows) >= 30 and home_rows and applicant.home().named_in(profile_answer):
                        visible_profile_choice = home_rows[0]
                        print(f"      [PROFILE-FIRST] {field.label[:60]}: ülke listesi; {visible_profile_choice} seçildi")
                    # A CITY/STATE BOX SHOWING ANOTHER CONTROL'S ROWS. SuccessFactors'
                    # paginated State/Province picklist was read with the open gender
                    # list (Ericsson), a country list (Aarhus, Oeiras) or a consent
                    # list (Oerlikon). Those rows are not its answers -- writing "Male"
                    # into State was worse than stopping. The rows are dropped and the
                    # place is typed into the control's own search list.
                    genders = [row for row in rows if canonical_gender(row) in {"male", "female"}]
                    if visible_profile_choice is None and protected_semantic in {"city", "state"} and (
                        len(genders) >= 2 or (len(rows) >= 30 and home_rows)
                        # Oracle's City LOV after Türkiye lists localities from "1. AVSAR";
                        # Istanbul is further down and only a search reaches it.
                        or (protected_semantic == "city" and len(rows) >= 30)
                        or (len(rows) <= 4 and not any(
                            applicant.names_own_place(r) or re.search(r"(?i)other|not applicable|n/a|outside", r) for r in rows))
                    ):
                        print(f"      [PROFILE-FIRST] {field.label[:60]}: okunan satırlar başka kontrolün; '{profile_answer}' yazılarak aranacak")
                        field = replace(field, options=[])
                        visible_profile_choice = str(profile_answer)
                if visible_profile_choice is None and protected_semantic == "phone":
                    # THE PHONE LABEL ON THE DIAL BUTTON. Teamtailor's
                    # intl-tel-input took "Telefone" for its flag button
                    # (244 "País +NN" rows) and the number was looked for in
                    # the country list. On a dial list the answer is the
                    # applicant's dial row; the number box is answered apart.
                    dial_rows = [row for row in real_rows if re.search(r"\+\s?\d{1,4}\b", str(row))]
                    if len(dial_rows) >= 0.8 * len(real_rows):
                        try:
                            shows_home = bool(engine._dial_control_shows_home(field))
                        except Exception as exc:  # noqa: BLE001
                            obs.swallowed(exc, "phone_label_on_dial.shows_home")
                            shows_home = False
                        if shows_home:
                            _skip(ignored_optional, field, f"ülke kodu zaten {applicant.dial_code()}")
                            engine._deferred_operations.add(engine._operation_key(field))
                            print(f"      [PHONE-DIAL] {field.label[:50]}: ülke kodu düğmesi zaten {applicant.dial_code()}; geçildi")
                            return None
                        visible_profile_choice = engine._home_dial_option(dial_rows)
                        if visible_profile_choice is not None:
                            print(f"      [PHONE-DIAL] {field.label[:50]}: telefon etiketi ülke kodu listesinde; "
                                  f"{visible_profile_choice} seçiliyor")
                if visible_profile_choice is None and field.required and protected_semantic in {
                    "country", "country_of_residence", "state",
                }:
                    # A REQUIRED ADDRESS LIST THAT ONLY HOLDS NORTH AMERICA IS
                    # A RESIDENCE REQUIREMENT. UltiPro's Country (Canada /
                    # United States) and State (50 states) have no truthful
                    # row for Istanbul; each such job spent ~200 s looping
                    # on it (2026-10-19). Dropped at once, like a geo block.
                    na_rows = [str(r) for r in (field.options or []) if re.fullmatch(
                        r"\s*(?:united states(?: of america)?|usa?|canada|alabama|alaska|arizona|california|"
                        r"new york|texas|ontario|quebec|british columbia|alberta|"
                        # Australia: a state list with no overseas row.
                        r"australia|new south wales|queensland|victoria|tasmania|western australia|"
                        r"south australia|northern territory|australian capital territory"
                        # Oracle's province codes (SE Health: CA-AB, CA-BC ...).
                        r"|(?:ca|us|au)-[a-z]{2,3})\s*", str(r), re.I)]
                    # Bare state codes: PA, AL, AK ... (a county's own form).
                    codes = [r for r in real_rows if re.fullmatch(r"[A-Z]{2}", str(r).strip())]
                    if protected_semantic == "state" and len(codes) >= 45 and {"PA", "TX", "CA", "NY"} <= set(codes):
                        na_rows = codes
                    if len(na_rows) >= 2 or (protected_semantic != "state" and na_rows and len(real_rows) <= 4):
                        raise LocationBlocked(
                            f"Adres listesi yalnız ABD/Kanada kabul ediyor: {field.label[:60]} = {profile_answer}",
                            phrase="residence list", kind="explicit",
                        )
                if visible_profile_choice is None and protected_semantic in {
                    "street_address", "address", "location", "city", "current_location",
                } or (visible_profile_choice is None and re.search(
                        r"\b(?:address|adres|location|konum|residence)\b", normalize_text(str(field.label or "")))):
                    # AN ADDRESS SEARCH OFFERS PLACES, NOT THE STREET. team.blue's
                    # Address list for "Kadikoy, Istanbul, Türkiye" held "Istanbul,
                    # Turkey" and "Istanbul Airport, ..."; the row that IS the
                    # applicant's city (city first, then only its country) answers.
                    personal = dict((engine.profile_data or {}).get("personal") or {})
                    places = {normalize_text(str(personal.get(k) or "")).strip() for k in ("district", "city")} - {""}
                    if places:
                        # The page's own current choice first: "Kadikoy, Turkey"
                        # already selected is the applicant's district.
                        rows = [str(field.value)] + [str(r) for r in (field.options or [])] if field.value else list(field.options or [])
                        for row in rows:
                            parts = [normalize_text(p).strip() for p in str(row).split(",")]
                            if parts and parts[0] in places and len(parts) <= 3:
                                visible_profile_choice = str(row)
                                print(f"      [PROFILE-FIRST] {field.label[:60]}: adres listesinde şehir satırı seçildi: {row}")
                                break
                # A SORTED LIST THAT STOPS BEFORE THE ANSWER IS ITS FIRST PAGE.
                # EA (Avature) showed Province rows Adana .. Artvin only; Istanbul
                # sorts after the last one shown and is reached by searching it
                # (the writer types into lists that lack a row), 2026-11-11.
                if visible_profile_choice is None and field.kind in {"select", "combobox"} and 5 <= len(real_rows) <= 40:
                    keys = [normalize_text(str(r)) for r in real_rows]
                    wanted_key = normalize_text(str(profile_answer))
                    if keys == sorted(keys) and wanted_key and wanted_key > keys[-1]:
                        visible_profile_choice = str(profile_answer)
                        print(f"      [PROFILE-FIRST] {field.label[:60]}: liste ilk sayfası ({len(real_rows)} satır, "
                              f"son '{real_rows[-1]}'); '{profile_answer}' aranarak seçilecek")
                # A POSTAL-CODE SEARCH SHOWS A SUGGESTION, NOT ITS LIST. Oracle's
                # Postal Code combobox offered one row ("34977, ADALAR") before
                # anything was typed; Goldman Sachs and Emerson stopped on it
                # (2026-11-12). The code is typed and its own row is picked.
                if visible_profile_choice is None and field.kind == "combobox" and (
                    protected_semantic in {"postal_code", "zip"}
                    or re.search(r"(?i)\b(?:postal|post ?code|zip|plz|postleitzahl|code postal)\b", str(field.label or ""))
                ) and re.fullmatch(r"[\w -]{3,10}", str(profile_answer or "").strip()):
                    visible_profile_choice = str(profile_answer).strip()
                    # EPTA's Oracle list showed Türkiye's first twelve codes
                    # (01010 Seyhan, Adana ...) and stopped the job; any
                    # length of list is searched by the code (2026-11-21).
                    print(f"      [PROFILE-FIRST] {field.label[:60]}: posta kodu listesi öneri gösteriyor; '{profile_answer}' aranarak seçilecek")
                # AN OFFICE LIST ASKED AS "CITY" IS WHERE HE WOULD WORK. DataArt
                # offered Belgrade / Cluj-Napoca / Dnipro / ... with no
                # Istanbul and stopped (2026-11-20): the posting's own city is
                # the row.
                if visible_profile_choice is None and protected_semantic in {"city", "location", "current_location"}:
                    job_loc = normalize_text(str(getattr(engine.job, "location", "") or ""))
                    for row in real_rows:
                        key = normalize_text(str(row)).split(",")[0].strip()
                        if key and len(key) >= 3 and re.search(rf"\b{re.escape(key)}\b", job_loc):
                            visible_profile_choice = str(row)
                            print(f"      [PROFILE-FIRST] {field.label[:60]}: ofis listesi; ilanın şehri seçildi: {row}")
                            break
                # A REGION LIST WHOSE ONLY ROW IS "OTHER" IS THE COUNTRY'S ANSWER.
                # SuccessFactors (MIT Lincoln) offered Province/State =
                # ['Oth - Other'] once Country was Turkey (2026-12-11).
                if visible_profile_choice is None and len(real_rows) <= 2 and re.search(
                        r"(?i)\b(?:state|province|region|county|il|eyalet|bundesland)\b", str(field.label or "")):
                    for row in real_rows:
                        if re.search(r"(?i)\b(?:other|outside|international|not applicable|n/?a|none)\b", str(row)):
                            visible_profile_choice = str(row)
                            print(f"      [PROFILE-FIRST] {field.label[:60]}: bölge listesinin tek satırı '{row}' seçildi")
                            break
                    # Curium (SuccessFactors): with Country = Türkiye the State
                    # list holds one row, the country itself ("Turkey").
                    if visible_profile_choice is None and len(real_rows) == 1 and applicant.own_country_key(real_rows[0]):
                        visible_profile_choice = str(real_rows[0])
                        print(f"      [PROFILE-FIRST] {field.label[:60]}: bölge listesinin tek satırı ülkenin kendisi; '{real_rows[0]}' seçildi")
                if visible_profile_choice is None:
                    if field.required:
                        raise ManualCheckpoint(
                            f"Profil değeri bu alanın görünür seçeneklerinde yok: {field.label} = {profile_answer}; "
                            f"seçenekler={list(field.options or [])[:12]}",
                            code="profile_option_unavailable", recoverable=False,
                        )
                    _skip(ignored_optional, field, "profil degeri seceneklerde yok (opsiyonel)")
                    engine._deferred_operations.add(engine._operation_key(field))
                    # Leaving it empty IS the answer: Taleo's optional
                    # "Province / State" (US states, no Istanbul) was skipped
                    # here and then blocked Next as unanswered.
                    try:
                        engine._mark_deliberate_blank(field)
                    except Exception as exc:  # noqa: BLE001
                        obs.swallowed(exc, "profile_option_unavailable.blank")
                    print(f"      [PROFILE-FIRST] optional option unavailable -> skipped: {field.label[:100]}")
                    return None
                profile_answer = visible_profile_choice
            chosen = (field, str(profile_answer))
            chosen_meta = {"source": "PROFILE", "intent": f"PROFILE_{protected_semantic.upper()}"}
            print(
                f"      [PROFILE-FIRST] {protected_semantic}: "
                f"{('***' if field.kind == 'password' else str(profile_answer))[:100]}"
            )
        elif field.required:
            raise ManualCheckpoint(
                f"Profilde zorunlu kimlik/iletişim bilgisi yok: {field.label}",
                code="profile_fact_missing", recoverable=False,
            )
        else:
            _skip(ignored_optional, field, "profilde kimlik/iletisim bilgisi yok (opsiyonel)")
            engine._deferred_operations.add(engine._operation_key(field))
            print(f"      [PROFILE-FIRST] optional missing -> skipped: {field.label[:100]}")
            return None

    # "ANY ADDITIONAL COMMENTS REGARDING YOUR SALARY (OPTIONAL)" follows the
    # salary box; a second bare figure there says nothing (Deloitte).
    if chosen is None and not field.required and field.kind in {"text", "textarea"} and re.search(
        r"(?i)\b(?:additional|further|other) (?:comments?|remarks?|notes?)\b.{0,30}\b(?:salary|compensation|pay)\b",
        str(field.label or ""),
    ):
        _skip(ignored_optional, field, "maaş hakkında ek yorum yok (opsiyonel)")
        engine._deferred_operations.add(engine._operation_key(field))
        engine._mark_deliberate_blank(field)
        return None

    # A COUNTRY LIST WITHOUT HIS COUNTRY HAS NO TRUE ROW. UltiPro's optional
    # Country (Canada / United States) got "Canada" from the model; that made a
    # required Province list appear and the job was dropped after 90 s (BFL and
    # Toromont, 2026-12-20). Optional stays blank; required is a residence list.
    if chosen is None and field.kind in {"select", "combobox"} and re.fullmatch(
            r"(?:country|country region|country of residence|residence country|home country|land|pays|pais|paese)",
            normalize_text(str(field.label or "")).replace("/", " ").strip(" *:")):
        from ..country_names import is_home_country
        # W3Global writes "Canada (CA)"; the code beside the name hid the row.
        real_rows = [re.sub(r"\s*\([A-Z]{2,3}\)\s*$", "", str(o).strip()) for o in (field.options or [])
                     if str(o).strip() and not re.match(r"(?i)\W*(?:select|choose|please|bitte|--)", str(o).strip())]
        if 2 <= len(real_rows) < 30 and not any(
            is_home_country(r) or re.search(r"(?i)\b(?:other|autre|andere|rest of|international|outside|any)\b", r)
            for r in real_rows
        ) and any(re.fullmatch(r"(?i)(?:united states(?: of america)?|usa?|canada|united kingdom|uk|germany|australia|france|ireland)", r)
                  for r in real_rows):
            if field.required:
                raise LocationBlocked(
                    f"Adres listesi başvuranın ülkesini içermiyor: {field.label[:60]}; {real_rows[:6]}",
                    phrase="residence list", kind="explicit",
                )
            _skip(ignored_optional, field, f"ülke listesinde {applicant.home().name} yok (opsiyonel)")
            engine._deferred_operations.add(engine._operation_key(field))
            engine._mark_deliberate_blank(field)
            print(f"      [PROFILE-FIRST] {field.label[:60]}: listede {applicant.home().name} yok; boş bırakıldı ({', '.join(real_rows[:4])})")
            return None

    # V70 repeatable collection policy.  Generic labels such as
    # ``Language`` / ``Proficiency Level`` carry too little information
    # for a field-only model, but their DOM occurrence unambiguously maps
    # to the ordered local language preferences.  Resolve them before
    # policy/LLM so provider rate limits cannot block the form.
    # A control inside a repeated row box (experience / education / language)
    # is answered from the row it sits in -- see repeat_rows.py.
    # A LIST NAMED "ENGLISH" WHOSE ROWS ARE THE OTHER LANGUAGES is the site's own
    # switcher showing the current language: "German" reloaded Monks' page and
    # emptied the form (2026-12-28).
    if chosen is None and field.kind in {"select", "combobox"} and not field.required:
        tongue = r"(?:english|spanish|portuguese|german|french|italian|dutch|turkish|polish|swedish|danish|norwegian|finnish|czech|" \
                 r"hungarian|romanian|russian|ukrainian|greek|arabic|hebrew|chinese|japanese|korean|hindi|deutsch|francais|espanol|" \
                 r"italiano|portugues|nederlands|turkce|polski|svenska|dansk|norsk|suomi|cestina|magyar|romana)"
        rows = [normalize_text(str(o)) for o in (field.options or []) if normalize_text(str(o))]
        if len(rows) >= 2 and re.fullmatch(tongue, normalize_text(str(field.label or ""))) \
                and all(re.match(rf"{tongue}\b", row) for row in rows):
            _skip(ignored_optional, field, "sitenin dil secicisi")
            engine._mark_deliberate_blank(field)
            print(f"      [SITE-LANG] {field.label[:40]}: sitenin dil seçicisi, dokunulmuyor")
            return None
    # A SITE'S INTERFACE-LANGUAGE PICKER IS NOT A SPOKEN-LANGUAGE ROW. The
    # SuccessFactors header "Language" (rows "English UK (English UK)",
    # "Türkçe (Turkish)", "Deutsch (German)") took the first spoken language
    # and turned the career site Turkish (BASF/Surventis, 2026-11-12).
    if chosen is None and normalize_text(str(field.label or "")) in {"language", "sprache", "langue", "idioma", "dil"}:
        rows = [str(o) for o in (field.options or []) if str(o).strip()]
        locale_rows = [o for o in rows if re.search(r"\S\s*[‎‏]?\s*\([^)]+\)\s*[‎‏]?\s*$", o)]
        if len(rows) >= 5 and len(locale_rows) >= 0.7 * len(rows):
            english = [o for o in rows if re.match(r"(?i)\s*english", o)]
            pick = next((o for o in english if re.search(r"(?i)\b(?:us|uk|united|international)\b", o)), english[0] if english else "")
            if pick:
                if normalize_text(str(field.value or "")).startswith("english"):
                    _skip(ignored_optional, field, "site dili zaten İngilizce")
                    engine._mark_deliberate_blank(field)
                    return None
                print(f"      [SITE-LANG] {field.label[:40]}: arayüz dili listesi; {pick.strip()} seçiliyor")
                chosen = (field, pick)
    # THE LABEL NAMES ITS ANSWER. Alter Domus: "Phone Type (Please select
    # Private Mobile)" got "Business Mobile" (2026-11-13). An instruction that
    # names one offered row is followed.
    if chosen is None and field.kind in {"select", "combobox", "radio"}:
        told = re.search(r"(?i)\(\s*please (?:select|choose|pick|use)\s+[\"'“]?([^)\"'”]{2,40})[\"'”]?\s*\)",
                         f"{field.label or ''} {str(getattr(field, 'context_text', '') or '').split(' | ')[0][:200]}")
        if told:
            # Rows not read yet: the named row goes to the writer, which picks
            # it from the live list (or fails, and the normal path runs).
            named = find_option(told.group(1).strip(), list(field.options or [])) if field.options \
                else told.group(1).strip()
            if named:
                print(f"      [LABEL-SAYS] {field.label[:50]}: etiket '{named}' istiyor")
                chosen = (field, named)
    # "NOT COMPLETED" ON A DEGREE THE RECORD HOLDS STAYS EMPTY. Dayforce's box
    # went to a free model, which ticked it (Touchmark, 2026-12-25).
    if chosen is None and field.kind == "checkbox" and re.fullmatch(
            r"(?:(?:degree|education|studies) )?(?:not completed|not graduated|incomplete|in progress)", normalize_text(field.label)):
        held = engine._history_records("education")
        if held and not held[0].get("is_current"):
            if normalize_text(str(field.value or "")) in {"", "no", "false", "off"}:
                _skip(ignored_optional, field, "diploma tamamlandı")
                engine._mark_deliberate_blank(field)
                return None
            chosen = (field, "No")
    # "HIGHEST DEGREE" IS A TICK ON THE ROW, not the degree's name: Cornerstone's
    # box was given "Bachelor's degree" and never took it (UIC, 2026-12-25).
    if chosen is None and field.kind == "checkbox" and re.fullmatch(
            r"(?:this is (?:my|your) )?highest (?:degree|level|education)(?: (?:obtained|earned|achieved|attained|completed))?",
            normalize_text(field.label)) and len(engine._history_records("education")) == 1:
        if normalize_text(str(field.value or "")) not in {"", "no", "false", "off", "0"}:
            _skip(ignored_optional, field, "kutu kayitla ayni")
            return None
        chosen = (field, "Yes")
    # "CURRENT JOB" IS A TICK ABOUT ITS OWN ROW. A model typed the employer's name
    # into Taleo's box and the page was given up (Scripps, 2026-12-25).
    if chosen is None and field.kind == "checkbox" and _CURRENT_JOB_BOX.fullmatch(normalize_text(field.label).strip(" ?*.:")):
        row_answer = engine._repeat_row_answer(field, observe_only=True)
        ticked = normalize_text(str(field.value or "")) not in {"", "no", "false", "off", "0"}
        if row_answer and row_answer[0] == "answer" and row_answer[1] in {"Yes", "No"}:
            if (row_answer[1] == "Yes") == ticked:
                _skip(ignored_optional, field, "kutu kayitla ayni")
                engine._mark_deliberate_blank(field)
                return None
            chosen = (field, row_answer[1])
            chosen_meta = {"source": "REPEAT_ROW_PROFILE", "intent": "HISTORY_ROW"}
            print(f"      [ROW] {field.label[:60]}: {row_answer[1]}")
        elif not ticked and not field.required:
            # A row the record does not hold is not a job held today.
            _skip(ignored_optional, field, "satir kayitta yok")
            engine._mark_deliberate_blank(field)
            return None
    # "THIS IS MY NATIVE LANGUAGE" IS A TICK ABOUT ITS OWN ROW. A model was asked
    # once, about Turkish, and its "true" ticked English and German as well (three
    # applications, 12-22 to 12-26). An unreadable row stays unticked.
    if chosen is None and field.kind == "checkbox" and _LANGUAGE_ROW_FLAG.fullmatch(normalize_text(field.label).strip(" ?*.:")):
        row_answer = engine._repeat_row_answer(field, observe_only=True)
        wanted = bool(row_answer and row_answer == ("answer", "Yes"))
        ticked = normalize_text(str(field.value or "")) not in {"", "no", "false", "off", "0"}
        print(f"      [ROW] {field.label[:60]}: {'Yes' if wanted else 'No'}")
        if wanted == ticked:
            _skip(ignored_optional, field, "kutu kayitla ayni")
            engine._mark_deliberate_blank(field)
            return None
        chosen = (field, "Yes" if wanted else "No")
        chosen_meta = {"source": "REPEAT_ROW_PROFILE", "intent": "HISTORY_ROW"}
    # A TICK BOX IS NEVER A HISTORY ROW: Schwarz's talent-pool switch ("be kept
    # up to date") was given "May 2026" as a row date (2026-12-20).
    if chosen is None and field.kind not in {"checkbox", "checkbox_group", "radio", "file"}:
        row_answer = engine._repeat_row_answer(field)
        if row_answer is not None:
            verdict, row_value = row_answer
            # "Please list a professional reference, including their relationship"
            # over a required writing box takes the usual true sentence; left
            # empty, a finished form was given up (Euronet, 2026-12-27).
            if (verdict == "reference" and field.required and field.kind == "textarea"
                    and not str(field.label or "").startswith("Referee ")
                    and re.search(r"(?i)\breferences?\b", str(field.label or ""))):
                chosen = (field, "References available on request.")
                chosen_meta = {"source": "POLICY", "intent": "OTHER_PARTY_CONTACT"}
                verdict = "written"
                print(f"      [ROW] {field.label[:60]}: References available on request.")
            if verdict == "reference":
                # A referee is a record the profile does not hold: never invented,
                # required or not (the gate hands a required one to the person).
                # An editor standing open for one is closed with its own Cancel.
                if str(field.label or "").startswith("Referee ") and engine._drop_surplus_history_row(field):
                    return None
                _skip(ignored_optional, field, "referans kaydi yok")
                engine._mark_deliberate_blank(field)
                print(f"      [ROW] {field.label[:60]}: referans kaydı yok, boş bırakıldı (uydurulmaz)")
                return None
            if verdict == "surplus":
                if engine._drop_surplus_history_row(field):
                    return None
                # A row past the record stays empty even when required: the
                # model does not invent a fourth language (SF Alberta).
                _skip(ignored_optional, field, "kayit disi satir (silinemedi)")
                engine._mark_deliberate_blank(field)
                print(f"      [ROW] {field.label[:60]}: kayıt dışı satır silinemedi, boş bırakıldı")
                return None
            if verdict == "blank" and not field.required:
                _skip(ignored_optional, field, "kayit satiri bos (opsiyonel)")
                engine._mark_deliberate_blank(field)
                print(f"      [ROW] {field.label[:60]}: kayıtta karşılığı yok, boş bırakıldı")
                return None
            if verdict == "answer" and row_value:
                history_keys = getattr(engine, "_history_operation_keys", None)
                if not isinstance(history_keys, set):
                    history_keys = set()
                    engine._history_operation_keys = history_keys
                history_keys.add(engine._operation_key(field))
                chosen = (field, str(row_value))
                chosen_meta = {"source": "REPEAT_ROW_PROFILE", "intent": "HISTORY_ROW"}
                print(f"      [ROW] {field.label[:60]}: {str(row_value)[:100]}")

    # HISTORY "WITHIN COMPANY" IS HIS HISTORY AT THE EMPLOYER: the applicant has none.
    # MIT Lincoln's "Work Experience Within Company" row got their NORTHWIND title,
    # "IT" and today's date while "Outside Work Experience" stayed empty
    # (2026-12-11).
    if chosen is None and not field.required and re.search(
            r"(?i)\b(?:within (?:the )?company|internal (?:work )?(?:experience|history)|"
            r"experience with(?:in)? us|previous employment with us)\b", str(field.context_text or "")):
        _skip(ignored_optional, field, "işveren içi deneyim satırı (kaydı yok)")
        engine._mark_deliberate_blank(field)
        return None
    if chosen is None:
        history_answer = engine._repeatable_work_history_answer(fields, field)
        if history_answer:
            chosen = (field, str(history_answer))
            chosen_meta = {
                "source": "WORK_HISTORY_PROFILE",
                "intent": classify_intent(
                    field.label, field.context_text,
                    kind=field.kind, options=list(field.options or []),
                ),
            }
            print(f"      [WORK-HISTORY] {field.label}: {str(history_answer)[:100]}")
            # A row's receipt dies with the row. SuccessFactors collapses a
            # saved job and the next row's "From Date" took its place in the
            # label order: row 1's receipt (04/01/2025) was "repaired" into
            # row 2 on every pass and the job hit its time budget (Lincoln).
            history_keys = getattr(engine, "_history_operation_keys", None)
            if not isinstance(history_keys, set):
                history_keys = set()
                engine._history_operation_keys = history_keys
            history_keys.add(engine._operation_key(field))

    if chosen is None:
        education_answer = engine._repeatable_education_answer(fields, field)
        if education_answer:
            chosen = (field, str(education_answer))
            chosen_meta = {
                "source": "EDUCATION_PROFILE",
                "intent": classify_intent(
                    field.label, field.context_text,
                    kind=field.kind, options=list(field.options or []),
                ),
            }
            print(f"      [EDUCATION] {field.label}: {str(education_answer)[:100]}")
            history_keys = getattr(engine, "_history_operation_keys", None)
            if not isinstance(history_keys, set):
                history_keys = set()
                engine._history_operation_keys = history_keys
            history_keys.add(engine._operation_key(field))

    if chosen is None:
        collection_answer = engine._repeatable_language_answer(fields, field)
        if collection_answer:
            chosen = (field, str(collection_answer))
            chosen_meta = {"source": "COLLECTION_POLICY", "intent": "LANGUAGE_COLLECTION"}
            print(f"      [COLLECTION] {field.label}: {str(collection_answer)[:100]}")

    # A generic dependent such as "Please Specify" is interpreted only
    # through its nearest live parent. This keeps LinkedIn source detail
    # deterministic even when AI providers are rate-limited.
    if chosen is None:
        source_detail = engine._dependent_source_detail_answer(fields, field)
        if source_detail:
            chosen = (field, str(source_detail))
            chosen_meta = {"source": "DEPENDENCY_POLICY", "intent": "REFERRAL_SOURCE"}
            print(f"      [DEPENDENCY] referral source detail: {str(source_detail)[:100]}")

    # "WHERE ARE YOU ALLOWED TO WORK?" LISTS PLACES, AND HE HOLDS ONE.
    # A model ticked "European Union" and "United Kingdom" beside "My current
    # country of residence" (2026-12-21): a permit claim in two places.
    # "(Additional) countries the candidate is authorized to work in" over the
    # world list is the same question (SilkRoad, 2026-12-25).
    if chosen is None and field.options and (re.search(
        r"(?i)\bwhere (?:are|do) you\b.{0,30}\b(?:allowed|authori[sz]ed|eligible|permitted|entitled|legal|right)\b.{0,12}\bwork\b",
        str(field.label or ""),
    ) or (len(field.options) >= 100 and re.search(
        r"(?i)\bcountr(?:y|ies)\b.{0,50}\b(?:allowed|authori[sz]ed|eligible|permitted|entitled|legal|right)\b.{0,12}\bwork\b",
        str(field.label or ""),
    ))):
        rows = [str(o) for o in field.options]
        row = next((o for o in rows if re.search(r"(?i)\bcountry of residence\b|\bt[uü]rk(?:ey|iye|ei)\b", o)), None) or next(
            (o for o in rows if re.search(r"(?i)^\W*(?:none|other)\b", o)), None)
        if row:
            chosen = (field, row)
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "WORK_AUTHORIZATION"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: {row}")

    # A SHIFT'S OWN TICK BOX ("Days:", "Nights:", "Saturdays:"): the declared
    # stance answers it. Five boxes cost Belden 45 s of model calls, and "Days"
    # was answered "Monday||Tuesday..." and stayed unticked (2026-12-27).
    if chosen is None and field.kind == "checkbox" and not field.options and re.fullmatch(
        r"(?i)\W*(?:days?|mornings?|afternoons?|evenings?|nights?|overnights?|swing|weekdays?|weekends?|holidays|"
        r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?)(?: shifts?)?\W*", str(field.label or ""),
    ):
        chosen = (field, "Yes")
        chosen_meta = {"source": "POLICY", "intent": "SHIFT_AVAILABILITY"}
        print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: Yes (work stance: willing)")

    # "DEGREE OF DISABILITY" (Grad der Behinderung) IS A PERCENTAGE. rexx
    # refused "No, I do not have a disability" in its number box (2026-12-25).
    if chosen is None and field.kind in {"text", "number"} and not field.options and re.search(
        r"(?i)^\W*(?:degree|percentage|grade|level) of (?:severe )?disability\b|\bgrad der (?:schwer)?behinderung\b",
        str(field.label or ""),
    ):
        held = str(dict((engine.profile_data or {}).get("personal") or {}).get("disability_status") or "")
        if re.match(r"(?i)\s*(?:no\b|none|false)", held):
            chosen = (field, "0")
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "DISABILITY"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: 0")

    # "HAVE YOU PREVIOUSLY APPLIED TO <US>?" IS ANSWERED BY OUR OWN LEDGER.
    # Amazon asked it on every AWS form and got "No" after a dozen
    # applications had gone in.
    if chosen is None and field.kind in {"radio", "select", "combobox"} and field.options and re.search(
        r"(?i)\b(?:previously|ever|already|before)\b.{0,20}\bappl(?:ied|y)\b|\bappl(?:ied|y)\b.{0,40}\b(?:before|previously|in the past)\b",
        str(field.label or ""),
    ):
        about_role = re.search(r"(?i)\b(?:to|for)\s+(?:the|this)\s+(?:same\s+)?(?:role|position|job|vacancy|opening)\b", str(field.label or ""))
        applied = _applied_before(
            str(getattr(engine.job, "company", "") or ""), str(getattr(engine.job, "job_id", "") or ""),
            title=str(getattr(engine.job, "title", "") or "") if about_role else "",
        )
        if applied is not None:
            from ..ai.option_matching import no_option, yes_option
            options = [str(o) for o in field.options]
            row = yes_option(options) if applied else no_option(options)
            if row:
                chosen = (field, str(row))
                chosen_meta = {"source": "TRUTH_RECORD", "intent": "PREVIOUSLY_APPLIED"}
                print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: {row} (başvuru kaydı)")

    # ...AND ITS DATE TOO. The model invented "2024-05" for Amazon's "Please
    # give the date of application." The first application in the ledger is
    # the answer; without one the question is not ours to fill.
    if chosen is None and re.search(
        r"(?i)\bdate of (?:your |the )?(?:previous |prior |last )?application\b|\bwhen did you (?:previously |last )?apply\b",
        str(field.label or ""),
    ):
        first = _first_application_date(str(getattr(engine.job, "company", "") or ""), str(getattr(engine.job, "job_id", "") or ""))
        if first:
            chosen = (field, first)
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "PREVIOUS_APPLICATION_DATE"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: {first} (başvuru kaydı)")

    # MILITARY SERVICE STATUS IS A RECORD (Turkish forms: "Askerlik durumu"
    # Yapıldı / Muaf / Tecilli). Only personal.military_service answers it;
    # without it a required one is the applicant's, an optional one blank --
    # a model must never pick "Yapıldı" for them.
    if chosen is None and re.search(
        r"askerlik|military service (?:status|obligation)|military status|wehrdienst|service militaire"
        r"|\bserved in (?:the |any )?(?:\w+ ){0,3}(?:military|armed forces)\b",
        normalize_text(str(field.label or "")),
    ) and not re.search(r"\b(?:veteran|protected)\b", normalize_text(str(field.label or ""))):
        stated = str(dict((engine.profile_data or {}).get("personal") or {}).get("military_service") or "").strip()
        if stated and field.options:
            synonyms = {
                "completed": ("yapildi", "yapıldı", "tamamlandi", "tamamlandı", "completed", "done", "terhis"),
                "exempt": ("muaf", "exempt", "exemption"),
                "deferred": ("tecil", "tecilli", "deferred", "postponed"),
                "not_done": ("yapilmadi", "yapılmadı", "not completed", "not done"),
            }
            stated_n = normalize_text(stated)
            group = next((g for g, words in synonyms.items() if any(normalize_text(w) in stated_n for w in words)), "")
            words = synonyms.get(group, (stated,))
            row = next((str(o) for o in field.options
                        if any(normalize_text(w) in normalize_text(str(o)) for w in words)), None)
            # "HAVE YOU SERVED IN THE MILITARY?" over Yes/No: deferred, exempt
            # or not done is No, completed is Yes (Lockheed Martin stopped on
            # "Askerlik durumu kayıtta yok", 2026-11-20).
            if row is None and group:
                from ..ai.option_matching import no_option, yes_option

                row = (yes_option(list(field.options)) if group == "completed"
                       else no_option(list(field.options)))
            if row:
                chosen = (field, row)
                chosen_meta = {"source": "PROFILE_RECORD", "intent": "MILITARY_SERVICE"}
                print(f"      [RECORD] askerlik durumu: {row}")
        elif stated and field.kind in {"text", "textarea", ""}:
            chosen = (field, stated)
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "MILITARY_SERVICE"}
        if chosen is None:
            if not field.required:
                _skip(ignored_optional, field, "askerlik kaydı yok (opsiyonel)")
                engine._mark_deliberate_blank(field)
                return None
            raise ManualCheckpoint(
                f"Askerlik durumu kayıtta yok, zorunlu alan: {field.label}",
                code="record_missing", recoverable=True,
            )

    # AN ADDRESS FINDER WITH A MANUAL WAY IS NOT THE ADDRESS. Maandag's
    # "Address finder / Start typing your address" searches Swedish/Dutch
    # streets; it was skipped, Next refused the step and the application was
    # restarted in a loop (2026-12-21). Its own "Enter address manually"
    # opens the plain boxes the profile answers.
    if chosen is None and re.search(
        r"(?i)\b(?:address|adres\w*|adresse)\s*(?:finder|lookup|look-up|search|zoeken|suche)\b"
        r"|\b(?:find|search for|look up)\s+(?:your\s+)?address\b|\bstart typing your address\b",
        f"{field.label} {getattr(field, 'placeholder', '') or ''}",
    ):
        try:
            from ..dom_utils import find_clickable as _find_clickable
            manual = _find_clickable(engine.page, (
                r"enter (?:the |your )?address manually", r"enter manually", r"add address manually",
                r"type (?:the |your )?address manually", r"(?:i )?can'?t find (?:my|your) address",
                r"adres handmatig invoeren", r"handmatig invoeren", r"adresse manuell eingeben",
                r"manuell eingeben", r"ange adress manuellt", r"manuellt",
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "choose_answer.address_manual")
            manual = None
        if manual is not None:
            try:
                manual.click(timeout=3_000)
                engine.page.wait_for_timeout(600)
                print(f"      [ADDRESS] {str(field.label or '')[:50]}: adres elle girilecek (manuel düğmesi açıldı)")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "choose_answer.address_manual_click")
            engine._mark_deliberate_blank(field)
            return None

    # WHEN A LANGUAGE WAS "EVALUATED" IS A RECORD, AND THERE IS NONE. Oracle's
    # optional date boxes got an invented 1 July 2025 (Grant Thornton).
    if chosen is None and not field.required and re.match(
            r"(?i)\s*(?:evaluated on|evaluation date|date evaluated|last evaluated)\b", str(field.label or "")):
        _skip(ignored_optional, field, "dil değerlendirme tarihi kayıtta yok (opsiyonel)")
        engine._mark_deliberate_blank(field)
        return None

    if chosen is None and field.kind in {"text", "number", "textarea", "select", "combobox", "radio", ""}:
        from ..ai.answer_truth import language_rating, tenure_years
        facts_ = dict(getattr(engine, "profile_data", {}) or {})
        stayed = language_rating(str(field.label or ""), list(field.options or []), facts_) or tenure_years(
            str(field.label or ""), facts_)
        row = find_option(stayed, list(field.options)) if stayed and field.options else stayed
        if row:
            chosen = (field, str(row))
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "RECORD_NUMBER"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: {row} (kayıt)")

    # A YES/NO THE RECORD SETTLES NEEDS NO MODEL. The same rules the final
    # truth gate enforces (answer_truth.expected_yes_no) answer first: with
    # every route rate-limited, "Have you worked for People First Bank
    # previously?" and the background-check question stopped two runs.
    if chosen is None and field.kind in {"radio", "select", "combobox"} and field.options:
        from ..ai.answer_truth import expected_yes_no
        from ..ai.option_matching import no_option, yes_option
        asked = str(field.label or "")
        # Oracle labels the pair "Please select an option:"; the question is
        # the text above it (Pinsent Masons).
        if re.match(r"(?i)^\W*(?:please )?(?:select|choose)(?: an?| one)?(?: option| answer)?\W*$", asked):
            above = str(field.context_text or "")
            hit = re.findall(r"[^.?!\n]*\b(?:adjustments?|accommodations?)\b[^.?!\n]*\?", above) if len(above) < 1500 else []
            asked = hit[-1].strip() if hit else asked
        try:
            verdict = expected_yes_no(asked, dict(getattr(engine, "profile_data", {}) or {}))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "choose_answer.truth_first")
            verdict = None
        if verdict is not None:
            options = [str(o) for o in field.options]
            row = yes_option(options) if verdict[0] == "yes" else no_option(options)
            if row:
                chosen = (field, str(row))
                chosen_meta = {"source": "TRUTH_RECORD", "intent": "RECORD_YES_NO"}
                print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: {row} ({verdict[1][:60]})")

    # A CLOSED QUESTION IN A TEXT BOX IS STILL A YES/NO. Padran (Turkish form)
    # asked "... en az 10 yıl deneyiminiz bulunuyor mu?" in a text box: the
    # year policy wrote "3", the leadership one got "No". When the record /
    # owner's policy settles it and the box asks for no explanation, the word
    # itself goes in, in the form's language.
    if chosen is None and field.kind in {"text", ""} and str(field.label or "").strip().endswith("?") \
            and not asks_for_detail(str(field.label or "")):
        from ..ai.answer_truth import expected_yes_no
        label_s = str(field.label or "")
        closed = re.match(r"\s*(?:are|do|does|did|have|has|can|could|will|would|is)\b", label_s, re.I) or re.search(
            r"\b(?:mu|mı|mi|mü|musunuz|misiniz|mısınız|müsünüz)\s*\?\s*$", label_s, re.I)
        if closed:
            try:
                verdict = expected_yes_no(label_s, dict(getattr(engine, "profile_data", {}) or {}))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "choose_answer.truth_first_text")
                verdict = None
            if verdict is not None:
                turkish = bool(re.search(r"[ğışçöüİ]|\b(?:mu|mı|mi|mü)\s*\?\s*$", label_s))
                word = ("Evet" if verdict[0] == "yes" else "Hayır") if turkish else ("Yes" if verdict[0] == "yes" else "No")
                chosen = (field, word)
                chosen_meta = {"source": "TRUTH_RECORD", "intent": "RECORD_YES_NO"}
                print(f"      [TRUTH-FIRST] {label_s[:70]}: {word} ({verdict[1][:60]})")

    # DETAILS OF ADJUSTMENTS HE DOES NOT NEED. The model wrote a salary there,
    # and "I need to relocate to Prague" under "accommodation request".
    if chosen is None and field.kind in {"text", "textarea", ""} and re.search(
            r"(?i)\b(?:details?|describe|description|specify|state|information|explain)\b.{0,60}\b(?:adjustments?|accommodations?)\b"
            r"|\b(?:adjustments?|accommodations?)\b.{0,40}\b(?:details|request|below)\b", str(field.label or "")) \
            and not re.search(r"(?i)\b(?:housing|relocat\w*|rent)\b", str(field.label or "")):
        if not field.required:
            _skip(ignored_optional, field, "uyarlama gerekmiyor")
            engine._mark_deliberate_blank(field)
            return None
        chosen = (field, "No adjustments needed.")
        chosen_meta = {"source": "TRUTH_RECORD", "intent": "NO_ADJUSTMENTS"}

    # "IF YES ..." UNDER A "NO" IS NOT A QUESTION. Microsoft: "If yes, what
    # location did you work from?" under "Have you worked for Microsoft?" = No
    # got a relocation paragraph from the model. The nearest Yes/No question
    # above it decides; its No leaves the follow-up empty.
    if chosen is None and re.match(
        r"(?i)^\s*(if (?:yes|so)|wenn ja|falls ja|si oui|si s[ií]|se s[iì]|indien ja|als ja|eğer evet|evet ise)\b",
        str(field.label or ""),
    ):
        try:
            index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            index = -1
        parent = None
        for item in reversed(fields[:index] if index > 0 else []):
            if re.match(r"(?i)^\s*(if (?:yes|so|no|not)|wenn|falls|si |se |indien|als )", str(item.label or "")):
                continue
            if item.kind in {"radio", "select", "combobox"} and any(
                    normalize_text(str(o)) in {"yes", "no", "ja", "nein", "oui", "non", "si", "evet", "hayir"} for o in (item.options or [])):
                parent = item
            break
        if parent is not None and normalize_text(str(parent.value or "")) in {"no", "nein", "non", "hayir", "nee"}:
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "if-yes takibi, ust soru Hayir")
            print(f"      [FOLLOW-UP] {str(field.label or '')[:60]}: üst soru '{parent.value}', boş bırakıldı")
            return None

    # "IF YOU CHOSE SELF-DESCRIBE / OTHER ..." IS ONLY ASKED OF THAT ROW. Wise's
    # optional "If you have chosen to self describe, please specify below" got
    # "I am a Turkish national residing in Istanbul" though no answer above
    # was a self-description (2026-10-28).
    picked = re.match(
        r"(?i)^\s*if (?:you (?:have )?(?:chosen|chose|selected|picked|answered|ticked|checked)\b.{0,30}?"
        # Sony: "If Employee Referral, please provide the name ..." got "No"
        # under a LinkedIn source.
        r"\b(self[- ]?describ\w*|other|prefer to self\w*)|(other|self[- ]?describ\w*|(?:employee )?referr\w*)\b)",
        str(field.label or ""),
    )
    if chosen is None and picked and not field.required:
        word = (normalize_text(picked.group(1) or picked.group(2) or "").split() or [""])[-1][:6]
        if not any(word and word in normalize_text(str(item.value or "")) for item in fields
                   if item.fingerprint != field.fingerprint):
            engine._mark_deliberate_blank(field)
            _skip(ignored_optional, field, "secilmemis satirin takibi")
            print(f"      [FOLLOW-UP] {str(field.label or '')[:60]}: '{word}' seçilmedi, boş bırakıldı")
            return None

    # THE SOURCE'S SECOND LIST NAMES THE SITE. ZF (SuccessFactors) asks "How
    # did you hear about us?" and then "Details" whose rows are job boards;
    # no rule answered it and the job ran out of time. The applicant found it on LinkedIn.
    if chosen is None and field.kind in {"select", "combobox", "radio"} and field.options and re.search(
        r"(?i)^\s*(details?|specify|please specify|source details?|sub[- ]?source|which (?:one|site|website|platform|job board)|specific source)\b",
        str(field.label or ""),
    ) and re.search(r"(?i)hear about|source|found (?:this|the) (?:job|position)|referral|job board|recruitment source|how did you",
                    f"{field.context_text or ''}"):
        linkedin = find_option("LinkedIn", list(field.options or []))
        if linkedin:
            chosen = (field, linkedin)
            chosen_meta = {"source": "SOURCE_DETAIL", "intent": "SOURCE_DETAIL"}
            print(f"      [SOURCE] {str(field.label or '')[:60]}: {linkedin}")

    # THE SOURCE'S "PLEASE PROVIDE DETAILS" BOX IS THE SOURCE, NOT A STORY.
    # Compugen's text box under "How did you hear: LinkedIn" got "a LinkedIn
    # post from a recruiter" from the model (2026-12-21): nobody posted it.
    # Nordea's "Other sources" got "...a former colleague recommended I apply".
    # SF Alberta: "Please provide further information (e.g. name of
    # publication or job board)" sat two questions below "How did you hear:
    # LinkedIn" and got "the Government of Alberta careers website".
    if chosen is None and field.kind in {"text", "textarea"} and (re.fullmatch(
        r"(?i)\W*(?:please )?(?:provide (?:more |further |additional )?(?:details?|information)|details?|specify|please specify|if other,? (?:please )?specify|source details?|other sources?)\W*(?:required)?\W*",
        str(field.label or ""),
    ) or re.search(r"(?i)name of (?:the )?(?:publication|job board|website)|which job board", str(field.label or ""))):
        ids = [item.fingerprint for item in fields]
        at = ids.index(field.fingerprint) if field.fingerprint in ids else -1
        source_rx = r"(?i)hear about|how did you (?:find|learn|hear)|source|where did you (?:see|find)"
        prev = next((fields[i] for i in range(at - 1, max(-1, at - 6), -1)
                     if at > 0 and re.search(source_rx, str(fields[i].label or ""))), None)
        source = str(getattr(prev, "value", "") or "").strip() if prev is not None else ""
        if source and prev is not None and re.search(r"(?i)job board|website", str(field.label or "")) \
                and re.search(r"(?i)^\W*(?:job|online|internet)?\W*(?:job)? ?(?:boards?|sites?|websites?)\W*$", source):
            source = "LinkedIn"  # "Which job board?" under "Job Board" got "Job Board job posting"
        if source and prev is not None:
            chosen = (field, f"{source} job posting" if not re.search(r"(?i)posting|advert|ad\b", source) else source)
            chosen_meta = {"source": "SOURCE_DETAIL", "intent": "SOURCE_DETAIL"}
            print(f"      [SOURCE] {str(field.label or '')[:60]}: {chosen[1]}")

    # A LIST OF HIS OWN UPLOADED FILES IS THE UPLOAD. Lenovo (Avature) asks
    # "Upload a Resume" with <select oldFilesSelector>: "Upload a new file" /
    # "Candidate_CV.pdf - 2" beside the file input. Sent to the policy it
    # read as a sensitive question and stopped the job (x3 recoveries).
    if chosen is None and field.kind in {"select", "combobox"} and field.options:
        try:
            files = getattr(engine, "files", None)
            wanted = []
            label_n = normalize_text(str(field.label or ""))
            cover = re.search(r"\b(cover|motivation|anschreiben|lettre)\b", label_n)
            for attr in (("cover_letter_file",) if cover else ("resume",)):
                path = getattr(files, attr, None) if files is not None else None
                if path:
                    wanted.append(Path(str(path)).stem.casefold())
            row = next((str(o) for o in field.options for stem in wanted
                        if stem and stem in str(o).casefold()), None)
            if row and re.search(r"\.(pdf|docx?|odt|rtf)\b", row, re.I):
                chosen = (field, row)
                chosen_meta = {"source": "UPLOADED_FILE_ROW", "intent": "DOCUMENT_UPLOAD"}
                print(f"      [UPLOAD-LIST] {str(field.label or '')[:60]}: {row}")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "answer_selection.uploaded_file_row")

    # THE LANGUAGE HE READS IN. Motorola (Workday): "Which language would you
    # like to review the Motorola Solutions Data Privacy policy in?" reached no
    # rule, the page agent kept opening the list and the step looped.
    if chosen is None and field.options and re.search(
        r"(?i)\b(which|what|preferred|select (?:the|your)?)\b.{0,30}\blanguage\b.{0,60}\b(review|read|receive|view|see|display|communicat|correspond|privacy|policy|notice|consent|documents?|interview)",
        str(field.label or ""),
    ):
        english = find_option("English", list(field.options or []))
        if english:
            chosen = (field, english)
            chosen_meta = {"source": "READING_LANGUAGE", "intent": "READING_LANGUAGE"}
            print(f"      [LANG] {str(field.label or '')[:70]}: {english}")

    # Policy planner now owns only true application-policy fields.
    # Country/work-auth/sponsorship remain policy-driven, while profile
    # identity is already locked above.
    if chosen is None:
        none_held = _impairment_row_answer(field, (engine.profile_data or {}).get("personal") or {})
        if none_held:
            chosen = (field, none_held)
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "IMPAIRMENT_ROW"}
            print(f"      [RECORD] {str(field.label or '')[:60]}: {none_held}")
    policy_plan = engine._agent_policy_plan(field) if chosen is None else None
    if policy_plan:
        policy_action_name = str(policy_plan.get("action") or "").casefold()
        if policy_action_name == "manual_required" and not field.required:
            # An OPTIONAL sensitive control is left as the page gave it. On
            # Greenhouse the unticked "I consent to ... processing my
            # responses to the demographic data surveys" stopped a finished
            # form for a box nobody has to tick.
            _skip(ignored_optional, field, "politika manual_required (opsiyonel)")
            engine._mark_deliberate_blank(field)
            print(f"      [FORM-AGENT] optional sensitive field left blank: {field.label[:100]}")
            return None
        # A section that calls itself optional makes its sensitive boxes
        # optional, whatever their own markup says: Adbri (Humanforce) put the
        # Date of Birth "Day" box under "Diversity and Inclusion (Optional) --
        # you are not obligated to fill this out", and the job stopped on it.
        if policy_action_name == "manual_required" and re.search(
            r"\(optional\)|not obligated|not required to (?:fill|answer|complete)|you may skip|optional section",
            str(getattr(field, "context_text", "") or ""), re.I,
        ):
            _skip(ignored_optional, field, "politika manual_required (bölüm opsiyonel)")
            engine._mark_deliberate_blank(field)
            print(f"      [FORM-AGENT] optional-section sensitive field left blank: {field.label[:100]}")
            return None
        # A DECLINE BOX IS LEFT UNTICKED WHEN THE RECORD ANSWERS. The CC-305
        # disability form draws its three rows as separate check boxes; "No, I
        # do not have a disability" was ticked from the record and "I do not
        # want to answer" stopped the job as a sensitive fact (Semtech).
        if policy_action_name == "manual_required" and field.kind == "checkbox" and re.search(
            r"(?i)^\s*(?:i\s+(?:do not|don't)\s+(?:want|wish)\s+to\s+(?:answer|disclose|say)|prefer not to\s+(?:answer|say|disclose)"
            r"|i\s+(?:choose|decline)\s+(?:not\s+)?to\s+(?:self[- ]identify|disclose|answer))\b",
            str(field.label or ""),
        ):
            chosen = (field, "No")
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "DECLINE_BOX_UNTICKED"}
            print(f"      [RECORD] {str(field.label or '')[:60]}: kayıt cevaplıyor; reddetme kutusu boş")
            policy_plan = None
            policy_action_name = ""
        # AN ACKNOWLEDGEMENT THAT A DOCUMENT MAY BE ASKED FOR IS NOT THE
        # DOCUMENT. Julius Baer: "I acknowledge that I might be asked to provide
        # a criminal record / an extract from the debt collection register" --
        # ticking it claims nothing about the record; the job stopped on it.
        if policy_action_name == "manual_required" and field.kind in {"checkbox", "radio", "checkbox_group", "multiselect", "select", "combobox"} and re.search(
            r"(?i)\bi (?:acknowledge|understand|accept|agree|confirm|am aware)\b.{0,40}\b(?:might|may|could|will|can)\s+be\s+(?:asked|required|requested)\s+to\s+(?:provide|submit|present|undergo|supply)\b",
            str(field.label or ""),
        ):
            from ..ai.option_matching import yes_option
            options = [str(o) for o in (field.options or []) if str(o).strip()]
            ack = "||".join(options) if (field.kind in {"checkbox", "checkbox_group", "multiselect"} and len(options) > 1) else (
                (yes_option(options) if options else None) or "Yes")
            chosen = (field, ack)
            chosen_meta = {"source": "ACKNOWLEDGEMENT", "intent": "ACKNOWLEDGEMENT"}
            print(f"      [ACK] {str(field.label or '')[:80]}: onay (belge istenebilir) -> {ack[:60]}")
            policy_plan = None
            policy_action_name = ""
        # "I CERTIFY THAT MY ANSWERS ARE TRUE" + "I acknowledge" is signed by
        # that row. KeyBank's long text (criminal penalties, compensation) read
        # as a sensitive record and the application stopped (2026-12-27).
        signs = _certification_row(field)
        if signs:
            chosen = (field, signs)
            chosen_meta = {"source": "ACKNOWLEDGEMENT", "intent": "ACKNOWLEDGEMENT"}
            print(f"      [ACK] {str(field.label or '')[:80]}: doğruluk beyanı -> {signs[:60]}")
            policy_plan = None
            policy_action_name = ""
        if policy_action_name == "manual_required":
            raise ManualCheckpoint(
                f"Hassas/kimliksel alan güvenli biçimde otomatik cevaplanamaz: {field.label}",
                code="sensitive_fact_manual", recoverable=True,
            )
        # A ROW'S OWN FACT IS NOT SKIPPED. Siemens/Slalom (Avature): the first
        # row's "Is current position?" was "optional" to the policy, left
        # blank, and the site refused Continue; the other rows got the record.
        if policy_action_name == "skip_optional" and not field.required:
            try:
                row_fact = engine._repeatable_work_history_answer(fields, field)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "choose_answer.row_fact")
                row_fact = None
            if row_fact:
                policy_action_name = ""
                policy_plan = None
        if policy_action_name == "skip_optional" and field.kind == "checkbox" and re.search(
            r"(?i)(?:prefer not to (?:share|disclose|provide)|don[’']?t know|do not know).{0,30}\b(?:gpa|grade)\b",
            str(field.label or ""),
        ):
            # The blank GPA said out loud: see EDUCATION_GPA_WITHHELD below.
            policy_action_name = ""
            policy_plan = None
        if policy_action_name == "skip_optional" and field.kind not in {"checkbox", "radio"} and re.search(
            r"(?i)\bgpa\b|grade point average", str(field.label or "")
        ) and re.search(r"(?i)add (?:a |your )?(?:bachelor|master|degree|education)", str(getattr(field, "context_text", "") or "")):
            policy_action_name = ""  # the degree editor's GPA: see [GPA] below
            policy_plan = None
        # A LIST WHOSE ONLY ROW IS "NOT APPLICABLE" IS ANSWERED BY IT. Nokia's
        # Oracle "Disability information > Category" offers just that row;
        # left empty, the server refused the send three times ("The
        # disability category doesn't exist", PER-1530147, 2026-11-20).
        sole = [str(o) for o in (field.options or []) if str(o).strip()
                and not re.fullmatch(r"(?i)\s*(?:select(?: one| an option)?|please select|choose|--+|-)\s*", str(o))]
        if policy_action_name == "skip_optional" and len(sole) == 1 and re.fullmatch(
                r"(?i)\s*(?:not applicable|n/?a|none|keine|nicht zutreffend|non applicable|no aplica|nao se aplica)\s*\.?", sole[0]):
            print(f"      [FORM-AGENT] tek satır '{sole[0]}' seçiliyor: {field.label[:80]}")
            policy_action_name = ""
            policy_plan = {"status": "planned", "intent": "SOLE_NOT_APPLICABLE", "action": "select_option",
                           "value": sole[0], "confidence": 0.99, "grounding_keys": [],
                           "short_reason": "the list's only row says not applicable"}
        if policy_action_name == "skip_optional" and not field.required:
            _skip(ignored_optional, field, "politika skip_optional")
            engine._mark_deliberate_blank(field)
            print(f"      [FORM-AGENT] policy skip optional: {field.label[:100]}")
            return None
        planned = engine._agent_plan_answer(policy_plan, field) if policy_plan else None
        if planned:
            chosen = (field, planned)
            chosen_meta = dict(policy_plan)
            chosen_meta["source"] = "POLICY"
            print(
                f"      [FORM-AGENT] policy intent={policy_plan.get('intent')} "
                f"action={policy_plan.get('action')} value={planned[:100]} "
                f"conf={float(policy_plan.get('confidence') or 0):.2f}"
            )

    multi_fallback = None
    # THE PARTS OF A PHONE ARE NAMED BY THEIR IDS. Workday labels the dial
    # box and the extension "Phone Number" too; the remembered phone number
    # was written into phoneNumber--countryPhoneCode (already "Türkiye (+90)")
    # three times and the run stopped.
    part_id = str(getattr(field, "dom_id", "") or "")
    if chosen is None and re.search(r"countryphonecode|phonecountrycode|dialcode", part_id, re.I):
        shown = str(field.value or "")
        chosen = (field, shown if applicant.phone_country().is_row(shown) else applicant.phone_country().dial_label)
        chosen_meta = {"source": "PHONE_PART", "intent": "PHONE_COUNTRY_CODE"}
    elif chosen is None and not field.required and re.search(r"extension|durchwahl|dahili", part_id, re.I):
        _skip(ignored_optional, field, "telefon dahili numara (opsiyonel)")
        engine._mark_deliberate_blank(field)
        return None
    # A TITLE BEFORE THE NAME is a prenominal academic title (Ing., Dr.,
    # Mag.). The record holds a B.Sc., which is written after the name; there
    # is nothing to put here, and asking a model cost 10 s and produced "Mr".
    elif chosen is None and not field.required and re.search(
        r"titel vor dem namen|title before (?:the )?name|prefix title|vorangestellt|titre avant",
        normalize_text(field.label),
    ):
        _skip(ignored_optional, field, "on-unvan yok (kayitta yalniz B.Sc., isimden sonra)")
        engine._mark_deliberate_blank(field)
        return None
    # A FOREIGN COUNTRY SOMEONE ELSE CHOSE IS A FALSE CLAIM. Talentsoft's
    # optional "Bosättningsland" lists EU countries only and arrived on
    # "Frankrike" from an earlier draft. Türkiye is not offered, so the true
    # answer is no answer: the select goes back to its placeholder.
    elif chosen is None and foreign_country_prefill(field):
        if not field.required and reset_select_to_placeholder(engine, field):
            print(f"      [PREFILL] {field.label[:50]}: '{field.value}' profilde değil; boşaltıldı")
            _skip(ignored_optional, field, "yabanci ulke onceden doluydu, bosaltildi")
            engine._mark_deliberate_blank(field)
            return None
    # Deterministic/profile/learned DB answer wins when semantically
    # compatible with the CURRENT live option set.  A profile country
    # must not be forced into a dropdown that visibly offers only Other.
    if chosen is None:
        try:
            answer = engine._answer_for_field(field, allow_prompt=False)
        except Exception:
            answer = None
        if answer is not None and str(answer).strip():
            intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
            structured_options = list(field.options or []) if field.kind in STRUCTURED_KINDS and field.options else []
            semantic_ok = semantic_compatible(intent, str(answer), structured_options)
            shape_ok = engine._answer_shape_safe(field, str(answer))
            if semantic_ok and shape_ok and (
                getattr(field, "multiple", False)
                and "||" not in str(answer)
                and (engine.ai_field_action_resolver is not None or engine.ai_field_resolver is not None)
            ):
                # ONE REMEMBERED ROW IS NOT "SELECT ALL THAT APPLY". The model
                # picks the whole set from the profile; the single stored row
                # is written only if no model answers.
                multi_fallback = (field, str(answer))
                print(f"      [MULTI-SELECT] tek kayıtlı cevap AI'dan sonraya bırakıldı: {str(answer)[:60]}")
            elif semantic_ok and shape_ok:
                chosen = (field, str(answer))
                chosen_meta = {"source": "LOCAL_MEMORY_OR_PROFILE", "intent": intent}
            else:
                print(
                    f"      [SEMANTIC-GUARD] rejected cross-field answer: "
                    f"intent={intent} value={str(answer)[:80]} options={len(structured_options)} "
                    f"semantic_ok={semantic_ok} shape_ok={shape_ok}"
                )

    # AN ANSWER THE GUARD TOOK BACK IS STILL THE ANSWER.
    #
    # ANSWER-GUARD drops a receipt when a written value reads back damaged,
    # and the planner's one-attempt key then sent the field to the heavy
    # field model: every textarea on ADP was generated twice and the second
    # round ran into the TPM limit. Write the same text again instead; only
    # a field whose live options no longer carry it goes back to the model.
    if chosen is None:
        dropped_kind, reuse = engine._guard_dropped_answers.pop(engine._operation_key(field), ("", ""))
        # Only the control that lost the value gets it back.
        if dropped_kind != str(field.kind or "").casefold():
            reuse = ""
        options = [normalize_text(str(o)) for o in list(field.options or [])]
        if reuse and (not options or all(
            normalize_text(part) in options for part in reuse.split("||")
        )):
            chosen = (field, reuse)
            chosen_meta = {"source": "ANSWER_GUARD_REUSE", "intent": ""}
            print(f"      [ANSWER-GUARD] önceki cevap yeniden yazılıyor: {field.label[:70]}")

    # GPA IS GIVEN ONLY WHEN THE FORM DEMANDS IT (user, 2026-10-20: the figure is
    # preferences.gpa_if_required, on a 4.0 scale). Optional boxes stay empty; a
    # box on another scale (out of 5, 10, 100) is not converted.
    if chosen is None and field.kind not in {"checkbox", "radio"} and re.search(
        # Oracle's "Average Grade" took a model's invented "3.5. My university
        # uses a 4.0 scale..." (Fortinet, 2026-12-21).
        r"(?i)\bgpa\b|grade point average|cumulative grade|\bgrade (?:obtained|achieved|awarded)\b"
        r"|\b(?:average|overall|final|mean) (?:grade|mark|score)s?\b|\bgrade average\b|\bnotendurchschnitt\b|\bnot ortalamas"
        # A bare "Grade" is the degree's only under an education heading (a
        # language row has one too): a model wrote "3.0/4.0" (2026-12-26).
        r"|^\W*grades?\W*$",
        str(field.label or "")) and (not re.fullmatch(r"(?i)\W*grades?\W*", str(field.label or "")) or re.search(
            r"\b(?:academic|education|educational|degree|university|studies)\b", engine._section_title(field))):
        scale_other = re.search(r"(?i)out of (?:5|10|100)|/\s*(?:5|10|100)\b|\b(?:5|10|100)[- ]point", str(field.label or ""))
        # A DEGREE EDITOR'S GPA GATES THE DEGREE: Bending Spoons keeps "Add
        # degree" disabled until it is given, so it is required in effect.
        gates_degree = bool(re.search(
            r"(?i)add (?:a |your )?(?:bachelor|master|degree|education)", str(getattr(field, "context_text", "") or "")))
        if not field.required and not gates_degree:
            _skip(ignored_optional, field, "GPA opsiyonel; bos birakildi")
            engine._mark_deliberate_blank(field)
            return None
        if not scale_other:
            options = [str(o) for o in (field.options or []) if str(o).strip()]
            gpa = str(applicant.preference("gpa_if_required", "") or "").strip()
            if options and gpa:
                own_gpa = float(gpa)

                def _holds(row: str) -> bool:
                    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", row)]
                    return (len(nums) == 1 and abs(nums[0] - own_gpa) < 1e-6) or (len(nums) >= 2 and nums[0] <= own_gpa <= nums[1])
                gpa = next((row for row in options if _holds(row)), "")
            if gpa:
                chosen = (field, gpa)
                chosen_meta = {"source": "PROFILE", "intent": "EDUCATION_GPA"}
                print(f"      [GPA] zorunlu alan: {gpa}")

    # "DO YOU HAVE A LINKEDIN PROFILE?" OVER YES/NO IS ANSWERED YES. HiddenLayer
    # (Greenhouse): the URL intent could not be written into a Yes/No list and
    # the required question stopped the run twice.
    if chosen is None and field.options and re.search(
        r"(?i)\b(?:do|does) you (?:have|own|maintain) an? (?:active |public )?linked ?in(?: profile| account)?\b", str(field.label or "")
    ) and str((dict(getattr(engine.answer_engine.profile, "personal", {}) or {})).get("linkedin_url") or "").strip():
        from ..ai.option_matching import yes_option
        yes = yes_option([str(o) for o in field.options])
        if yes:
            chosen = (field, yes)
            chosen_meta = {"source": "PROFILE", "intent": "PROFILE_HAS_LINKEDIN"}
    # THE GRADE'S SCALE IS THE RECORD'S SCALE (4.0). Bending Spoons' degree
    # editor asks "Grading system" first; a model picked "Out of 100".
    if chosen is None and field.options and re.search(
        r"(?i)grading (?:system|scale)|gpa scale|grade scale|scale of (?:the )?(?:gpa|grade)", str(field.label or "")
    ):
        four = next((str(o) for o in field.options if re.search(r"(?<![\d.])4(?:[.,]0+)?(?![\d.])", str(o))), "")
        if four:
            chosen = (field, four)
            chosen_meta = {"source": "PROFILE", "intent": "EDUCATION_GPA_SCALE"}
    # ONE BARE "Language" LIST ASKS FOR A LANGUAGE HE SPEAKS. Oracle quick
    # apply lists every ISO language; "English" matched "Creoles and pidgins,
    # English based" and the models never picked a row (Alithya, 2026-12-25).
    if chosen is None and not field.multiple and len(field.options or []) >= 20 and not str(field.value or "").strip() \
            and re.fullmatch(r"(?i)\W*language(?: name)?\W*", str(field.label or "")):
        names = [normalize_text(item.name) for item in sorted(
            applicant.languages(), key=lambda item: normalize_text(item.name) != "english")
            if item.native or str(item.cefr or "").upper()[:1] in {"B", "C"}]
        for name in names:
            rows = [str(o) for o in field.options if normalize_text(str(o)) == name] or [
                str(o) for o in field.options
                if re.fullmatch(rf"{re.escape(name)}\s*\([^)]*\)", re.sub(r"\s+", " ", str(o).strip().casefold()))
                and not re.search(r"\d{3}", str(o))]
            if rows:
                chosen = (field, rows[0])
                chosen_meta = {"source": "PROFILE_RECORD", "intent": "LANGUAGE_NAME"}
                print(f"      [RECORD] dil: {rows[0]}")
                break
    # Taleo draws the scale as a bare "out of" box beside the GPA; it got
    # "Bachelor's degree" and the step was refused (Targa, 2026-12-25).
    if field.kind in {"text", "number"} and re.fullmatch(r"(?i)\W*out of\W*", str(field.label or "")):
        if any(re.search(r"(?i)\bgpa\b|grade point", str(f.label or "")) for f in fields):
            chosen = (field, "4.0")
            chosen_meta = {"source": "PROFILE", "intent": "EDUCATION_GPA_SCALE"}
    # "PREFER NOT TO SHARE MY GPA" IS THE BLANK GPA SAID OUT LOUD. An editor
    # that keeps "Add degree" disabled until GPA or this box is given would
    # otherwise never take the degree (user: optional GPA stays blank).
    if chosen is None and field.kind == "checkbox" and re.search(
        r"(?i)(?:prefer not to (?:share|disclose|provide)|don[’']?t know|do not know).{0,30}\b(?:gpa|grade)\b"
        r"|\b(?:gpa|grade)\b.{0,30}(?:prefer not to (?:share|disclose)|not available)",
        str(field.label or ""),
    ):
        chosen = (field, "Yes")
        chosen_meta = {"source": "PROFILE", "intent": "EDUCATION_GPA_WITHHELD"}

    # A TYPED "WHICH LANGUAGES DO YOU SPEAK" IS THE RECORD, IN THE FORM'S
    # LANGUAGE. BURGA's English form got "Anadilim Türkçe ve profesyonel
    # düzeyde İngilizce biliyorum." from a model (2026-10-26).
    if chosen is None and field.kind in {"text", "textarea", ""} and not field.options and re.search(
        r"(?i)\b(?:which|what) languages?\b.{0,40}\b(?:fluent|speak|know)|\blanguages? (?:do you|you) (?:speak|know)\b|\blanguages? spoken\b",
        str(field.label or ""),
    ):
        levels = {"C2": "native", "C1": "professional, C1", "B2": "upper-intermediate, B2", "B1": "intermediate, B1",
                  "A2": "basic, A2", "A1": "basic, A1"}
        fluent_only = bool(re.search(r"(?i)fluent", str(field.label or "")))
        parts = []
        for item in applicant.languages():
            cefr = item.cefr.upper()
            if not cefr or (fluent_only and cefr not in {"C1", "C2"}):
                continue
            parts.append(f"{item.name} ({'native' if item.native else levels.get(cefr, cefr)})")
        if parts:
            chosen = (field, ", ".join(parts))
            chosen_meta = {"source": "PROFILE_RECORD", "intent": "LANGUAGE_PROFICIENCY"}
            print(f"      [RECORD] diller: {', '.join(parts)}")

    # A FREE-TEXT WORK-RIGHTS QUESTION IS STILL A LEGAL ONE: its single reader
    # (legal_claim) decides, the box gets the sentence. The Lottery Corporation
    # "Please describe your working rights in Australia?" waited for a model.
    if chosen is None and field.kind in {"textarea", "text"} and not list(field.options or []):
        from ..ai.legal_claim import claim_country, legal_truth

        claim = read_legal_claim(str(field.label or ""))
        if claim is not None and claim.topic == RIGHT_TO_WORK:
            job_dict = {
                "location": str(getattr(engine.job, "location", "") or ""),
                "title": str(getattr(engine.job, "title", "") or ""),
                "company": str(getattr(engine.job, "company", "") or ""),
            }
            country = claim_country(claim, job_dict)
            if country and country != applicant.home().key and legal_truth(
                claim, facts={}, applicant=dict(getattr(engine, "profile_data", {}) or {}), job=job_dict,
            ) is False:
                place = "Australia" if country == "australia" else country.replace("_", " ").title()
                chosen = (field, (
                    f"I do not currently hold working rights in {place}. I am {applicant.citizen_phrase('based in')} "
                    f"and would need employer visa sponsorship to work there."
                ))
                chosen_meta = {"source": "LEGAL_CLAIM", "intent": "WORK_AUTHORIZATION"}
                print(f"      [LEGAL-TEXT] {str(field.label or '')[:70]}: çalışma hakkı yok ({place})")

    # A CLEARANCE NOBODY GRANTED IS NOT HELD. Datacom's free-text "Do you
    # have a Baseline or NV1 Clearance?" waited for a rate-limited model and
    # stopped the run; the record holds no security clearance of any kind.
    if (chosen is None or chosen_meta.get("source") == "LOCAL_MEMORY_OR_PROFILE") and field.kind in {"textarea", "text"} and not list(field.options or []):
        held = re.match(
            r"^\W*(?:do|does) you (?:currently )?(?:have|hold|possess) (?:an? |any |current |valid )*"
            r"(.{2,70}?\bclearance)\s*\??\s*(if (?:yes|so)\b.*)?$",
            str(field.label or "").strip(), re.I,
        )
        # Helsing: "...national security clearance? If yes, please indicate:
        # Country & Level" got "Türkiye" from memory; the detail is only
        # asked of a Yes (2026-10-28).
        if held and (held.group(2) or not asks_for_detail(str(field.label or ""))):
            chosen = (field, f"No, I do not currently hold {held.group(1).strip()}.")
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "SECURITY_CLEARANCE_HELD"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: clearance yok (kayıt)")

    # ...and in a list the row that says so is chosen here: [Yes, active / No,
    # but eligible / No, not eligible / No, don't know] took 47 s of models
    # and seven clicks (Tanaq, 2026-12-25). Nothing on record makes them eligible.
    if chosen is None and field.kind in {"radio", "select", "combobox"} and field.options and re.match(
        r"(?i)^\W*(?:do|does) you (?:currently )?(?:have|hold|possess) (?:an? |any |current |valid |active )*[^?]{0,60}\bclearance\b[^?]{0,20}\?",
        str(field.label or "").strip(),
    ):
        noes = [str(o) for o in field.options if re.match(r"(?i)\W*no\b", str(o))]
        row = next((o for o in noes if re.search(r"(?i)\b(?:not|never|in)\s*eligible|ineligible", o)
                    and not re.search(r"(?i)know|sure", o)), noes[0] if len(noes) == 1 else "")
        if row:
            chosen = (field, row)
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "SECURITY_CLEARANCE_HELD"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: clearance yok (kayıt)")

    # "Please select your clearance level" after "clearance? No": nothing on
    # record. The list's own None row, or "Other" when the site insists.
    if chosen is None and field.kind in {"checkbox_group", "radio", "select", "combobox"} and re.search(
            r"(?i)\bclearance level\b|\blevel of (?:security )?clearance\b", str(field.label or "")):
        rows = [str(o) for o in (field.options or [])]
        row = next((o for o in rows if re.match(r"(?i)\W*(?:none|no clearance|not applicable|n/?a|i do not|never)\b", o)), "")
        row = row or (next((o for o in rows if re.fullmatch(r"(?i)\W*other\W*", o)), "") if field.required or field.error else "")
        if row:
            chosen = (field, row)
            chosen_meta = {"source": "TRUTH_RECORD", "intent": "SECURITY_CLEARANCE_HELD"}
            print(f"      [TRUTH-FIRST] {str(field.label or '')[:70]}: clearance yok -> {row[:40]}")

    # Form Agent v2 gets the whole ordered form but returns ONE action
    # for the current field only. Re-observation after the action reveals
    # any conditional follow-up before the next decision.
    field_planner_exhausted = False
    if chosen is None and engine.ai_field_action_resolver is not None:
        op = engine._operation_key(field)
        # One provider cascade per *live semantic state*. The old
        # two-attempt allowance resent the same full field/form input
        # after a 429. A real option/label change gets a fresh key and
        # remains eligible; an identical rerender does not spend quota.
        attempt_key = stable_hash(
            op,
            normalize_text(field.label),
            field.kind,
            "\x1f".join(str(x) for x in list(field.options or [])),
        )
        attempts = engine._agent_plan_attempts.get(attempt_key, 0)
        if attempts < 1:
            engine._agent_plan_attempts[attempt_key] = attempts + 1
            observation = engine._agent_form_observation(fields, field)
            # THE BOX'S OWN LIMIT IS PART OF ITS QUESTION. Beyond Gravity's
            # 200-character boxes got 450-520 character answers that were cut
            # back to their first sentence or two; told the limit, the model
            # writes an answer that fits.
            asked_field = field
            if field.kind in {"text", "textarea"}:
                limit = engine._text_length_limit(field)  # the attribute or the printed one
                if 0 < limit <= 1500 and "characters" not in str(field.label or "").casefold():
                    asked_field = replace(
                        field, label=f"{field.label} (answer in at most {limit - 10} characters)",
                    )
            # A COUNTRY LIST WITHOUT HIS COUNTRY IS A CLOSED DOOR, not a
            # question. IDEMIA/Puig (SuccessFactors): 250 countries, no
            # TR row; the run asked for a human twice per job.
            opts = [str(o) for o in (field.options or []) if str(o).strip()]
            if field.kind == "select" and len(opts) >= 50 and re.search(r"(?i)country|residen|nationalit|\bland\b|pays|pa[ií]s", str(field.label or "")):
                from ..utils import canonical_country_option
                if applicant.home() and not any(canonical_country_option(o) for o in opts):
                    raise LocationBlocked(
                        f"Ülke listesinde {applicant.home().name} yok: {field.label[:80]} ({len(opts)} ülke)",
                        phrase="country list without the applicant's country", kind="explicit",
                    )
            try:
                plan = engine.ai_field_action_resolver(asked_field, observation)
            except Exception as exc:  # noqa: BLE001
                print(f"      [FORM-AGENT] planner error: {type(exc).__name__}: {exc}")
                plan = None
            answer = engine._agent_plan_answer(plan, field)
            # AN OPTIONAL "DETAILS / DATES OF IT" BOX FOR SOMETHING HE NEVER HAD
            # STAYS EMPTY. MIT Lincoln: "Details of prior LL employment" got a
            # paragraph saying there was none, "LL employment from date" got
            # 04/01/2024 (2026-12-11). A model sentence that only denies is
            # not an answer; an employment date the record does not hold is
            # an invented record.
            if answer and not field.required and str((plan or {}).get("source") or "").casefold() != "policy" and (
                (field.kind in {"text", "textarea"} and re.match(
                    r"(?i)\s*(?:n/?a\b|none\b|not applicable|nothing to (?:report|disclose)|"
                    r"i (?:have|had|did|do) (?:not|no|never)\b|i haven't|i've never|i have never|no(?:,| prior| previous))",
                    answer))
                or ((field.kind == "date" or str((plan or {}).get("intent") or "") == "FILL_DATE") and re.search(r"(?i)\bemploy", str(field.label or ""))
                    and re.search(r"(?i)\b(?:prior|previous|former|from|to)\b", str(field.label or "")))
            ):
                _skip(ignored_optional, field, f"opsiyonel ayrıntı kutusu uygulanmıyor ({answer[:40]!r})")
                engine._mark_deliberate_blank(field)
                return None
            if answer:
                chosen = (field, answer)
                chosen_from_ai = str((plan or {}).get("source") or "").casefold() != "policy"
                chosen_meta = dict(plan or {})
                chosen_meta.setdefault("source", "AI" if chosen_from_ai else "POLICY")
                print(
                    f"      [FORM-AGENT] intent={(plan or {}).get('intent','')} "
                    f"action={(plan or {}).get('action','')} value={answer[:100]} "
                    f"conf={float((plan or {}).get('confidence') or 0):.2f}"
                )
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "skip_optional" and not field.required:
                _skip(ignored_optional, field, "model skip_optional dedi")
                engine._mark_deliberate_blank(field)
                return None
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "manual_required" \
                    and field.required and _no_experience_row(field):
                # NOTHING ON RECORD, AND THE LIST HAS A ROW FOR THAT. Anthropic: "How many years
                # ... owning a corporate mobile device program" stopped the job beside
                # "I have not owned a program end-to-end" (2026-12-28).
                answer = _no_experience_row(field)
                chosen = (field, answer)
                chosen_meta = {"source": "POLICY", "intent": "NO_EXPERIENCE_ON_RECORD"}
                print(f"      [NO-RECORD] {str(field.label)[:80]}: {answer[:80]}")
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "manual_required":
                if field.required:
                    # "NO VERIFIABLE FACT" IS NOT THE SAME AS "NO ANSWER".
                    #
                    # A missing licence number must stop the run. A
                    # question about what the applicant is willing to do
                    # must not: the applicant answered it once, in their profile, and
                    # the field-scoped model sees that stance together
                    # with their whole history. Stopping there threw away
                    # a finished form over its last question.
                    if not engine._stance_or_open_question(field):
                        print("      [MANUAL-FIELD] satırlar: "
                              + " | ".join(str(o)[:70] for o in (field.options or [])[:15]))
                        raise ManualCheckpoint(
                            f"Form Agent bu zorunlu alan için doğrulanabilir gerçek bulamadı: {field.label}",
                            code="form_agent_manual_required", recoverable=True,
                        )
                    print(
                        "      [FORM-AGENT] manual_required bir duruş/açık uçlu "
                        f"soruda: alan modeline devrediliyor: {field.label[:70]}"
                    )
                else:
                    _skip(ignored_optional, field, "model manual_required (opsiyonel)")
                    engine._deferred_operations.add(engine._operation_key(field))
                    return None
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "provider_unavailable":
                field_planner_exhausted = True
                print(
                    "      [AI-FIELD] duplicate provider cascade skipped; "
                    "full-form planner already exhausted routes"
                )

    # Backward-compatible field answer path remains as a final semantic
    # fallback, primarily for rich free text. It now executes only after
    # the structured agent/policy layers had a chance to reason globally.
    if (
        chosen is None
        and engine.ai_field_resolver is not None
        and not field_planner_exhausted
        and engine._optional_field_worth_ai(field)
    ):
        try:
            # Re-open/re-read the current dropdown immediately before
            # the last-resort field model. This closes the V78 gap where
            # a full-form planner observed 100 options but a later field
            # resolver received a freshly reconstructed options=[] row.
            ai_field_in = engine._agent_prepare_field(field)
            if len(str(field.label or "").strip()) < 3:
                recovered = engine._context_question_label(field)
                if recovered:
                    ai_field_in = replace(ai_field_in, label=recovered)
                    print(f"      [AI-FIELD] label recovered: {recovered}")
            # THE MODEL WRITES TO THE BOX'S SIZE. Told nothing, it gave 764
            # characters to a 199-character box and the cut ended mid-clause.
            limit = engine._text_length_limit(field)
            if limit:
                ai_field_in = replace(ai_field_in, max_chars=limit)
            print(
                f"      [AI-FIELD] resolving in order: {ai_field_in.label} "
                f"type={ai_field_in.kind} options={len(ai_field_in.options)}"
            )
            ai_answer = engine.ai_field_resolver(ai_field_in)
        except Exception as exc:  # noqa: BLE001
            print(f"      [AI-FIELD] resolver error: {type(exc).__name__}: {exc}")
            ai_answer = None
        if ai_answer is not None and str(ai_answer).strip():
            intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
            opts = list(field.options or []) if field.kind in STRUCTURED_KINDS and field.options else []
            semantic_ok = semantic_compatible(intent, str(ai_answer), opts)
            shape_ok = engine._answer_shape_safe(field, str(ai_answer))
            if semantic_ok and shape_ok:
                chosen = (field, str(ai_answer))
                chosen_from_ai = True
                chosen_meta = {"source": "AI_FIELD", "intent": intent}
                if engine.ai_answer_meta_provider is not None:
                    try:
                        learned_meta = dict(engine.ai_answer_meta_provider() or {})
                        chosen_meta.update(learned_meta)
                        if learned_meta.get("canonical_intent"):
                            chosen_meta["intent"] = learned_meta["canonical_intent"]
                        chosen_meta["source"] = "AI_FIELD"
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
            else:
                print(
                    f"      [SEMANTIC-GUARD] rejected cross-field answer: intent={intent} "
                    f"value={str(ai_answer)[:80]} semantic_ok={semantic_ok} shape_ok={shape_ok}"
                )
                if engine.ai_reject_reporter is not None:
                    try:
                        engine.ai_reject_reporter(field, str(ai_answer), "semantic/shape mismatch")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")


    if chosen is None and multi_fallback is not None:
        chosen = multi_fallback
        chosen_meta = {"source": "LOCAL_MEMORY_OR_PROFILE", "intent": classify_intent(
            field.label, field.context_text, kind=field.kind, options=list(field.options or []),
        )}

    if chosen is None:
        from . import job_memory
        earlier = job_memory.recall(str(getattr(getattr(engine, "job", None), "job_id", "") or ""), field)
        if earlier:
            print(f"      [JOB-MEMORY] AI cevap veremedi; bu ilanın önceki cevabı: {str(field.label)[:60]}")
            obs.event("answer.job_memory", label=str(field.label or "")[:120])
            chosen = (field, earlier)
            chosen_meta = {"source": "LOCAL_MEMORY_OR_PROFILE", "intent": classify_intent(
                field.label, field.context_text, kind=field.kind, options=list(field.options or []),
            )}

    if chosen is None:
        # EVERY MODEL OUT OF QUOTA IS NOT A REASON TO STOP (user, 2026-10-15:
        # "motivation sorusuna bile cevap veremiyor"). An open prose question
        # is answered from the job-specific cover letter the run already has.
        offline = _upload_instruction_answer(field) or _offline_prose_answer(engine, field)
        if offline:
            print(f"      [OFFLINE-PROSE] AI cevap veremedi; ilana özel ön yazıdan yazıldı: {field.label[:70]}")
            obs.event("answer.offline_prose", label=str(field.label or "")[:120])
            chosen = (field, offline)
            chosen_meta = {"source": "OFFLINE_PROSE", "intent": "OPEN_QUESTION"}

    if chosen is None:
        protected_semantic = engine._semantic_profile_kind(field)
        if protected_semantic and field.required:
            raise ManualCheckpoint(
                f"Profilde zorunlu kimlik/iletişim bilgisi yok: {field.label}",
                code="profile_fact_missing",
                recoverable=False,
            )
        if not field.required:
            # Optional identity/decorative inputs remain skippable, but
            # an actual application question (radio/select/combobox or
            # long text) is not optional to the automation contract.
            # Preserve it for the coverage gate so Next/Submit cannot
            # silently skip it merely because every provider is down.
            if engine._optional_field_worth_ai(field):
                unresolved = getattr(
                    engine, "_unresolved_question_operations", None
                )
                if not isinstance(unresolved, set):
                    unresolved = set()
                    engine._unresolved_question_operations = unresolved
                unresolved.add(engine._operation_key(field))
            _skip(ignored_optional, field, "cevaplanamayan soru (opsiyonel)")
            engine._deferred_operations.add(engine._operation_key(field))
            return None
        if field.kind == "file":
            # A REQUIRED DOCUMENT THE APPLICANT DOES NOT HAVE STOPS ONE FIELD,
            # NOT THE FORM.
            #
            # Personio (Recipharm) lists "Arbeitszeugnis*" among the uploads,
            # and documents go first -- so this raise came before Name, E-Mail
            # or Telefon were touched and the run ended on an empty form. No
            # model can produce a work reference either. Leave it open for the
            # coverage gate, which names it once everything else is answered.
            key = engine._operation_key(field)
            # ONE QUESTION, TWO WAYS TO ANSWER. Ceragon's "Website / Portfolio"
            # is a URL box AND a file slot; the URL was written, the slot
            # blocked Next twice (2026-10-31). A filled same-named twin answers it.
            if answered_by_twin(field, fields):
                _skip(ignored_optional, field, "ikiz metin kutusu cevapladı")
                return None
            unresolved = getattr(engine, "_unresolved_question_operations", None)
            if isinstance(unresolved, set):
                unresolved.add(key)
            _skip(ignored_optional, field, "cevaplanamayan soru")
            print(f"      [UPLOAD] zorunlu belge profilde yok, sona bırakıldı: {field.label[:80]}")
            obs.event("file.required_document_missing", label=str(field.label or "")[:120])
            return None
        if engine.defer_unknown_required_to_ai:
            raise ManualCheckpoint(
                f"AI analizi gereken zorunlu alan: {field.label}",
                code="semantic_field_unknown",
                recoverable=True,
            )
        answer = engine._answer_for_field(field, allow_prompt=True)
        if answer is None or not str(answer).strip():
            raise ManualCheckpoint(
                f"Zorunlu alan cevaplanamadı: {field.label}",
                code="required_field_unanswered",
                recoverable=False,
            )
        chosen = (field, str(answer))

    selected_field, answer = chosen
    # A REFEREE IS A RECORD, WHOEVER ANSWERED. Flexjet's "Reference Name 2"
    # got "Mr. Ali Vural" from the model. With no referee on file the box
    # stays empty; a consent radio about references is not such a box.
    # The one sentence that names nobody may stand in a required writing box.
    if (selected_field.kind in {"text", "textarea", "email", "tel"}
            and not (selected_field.kind == "textarea" and selected_field.required
                     and str(answer).strip() == "References available on request.")
            and re.search(r"(?i)\b(references?|referees?|referenz\w*|referans\w*)\b", str(selected_field.label or ""))
            and not re.search(r"(?i)\b(job|requisition|posting|vacancy|stellen|number|no\.?|id|code)\b", str(selected_field.label or ""))
            # "Make reference to state scoring systems..." is a verb in a
            # question, not a referee box (Canonical's high-school rationale
            # stayed empty and the job looped, 2026-11-22).
            and not re.search(r"(?i)\b(?:make|making|with|in|for|by) reference to\b", str(selected_field.label or ""))
            and not list((dict(engine.profile_data or {})).get("references") or [])):
        if str(selected_field.label or "").startswith("Referee ") and engine._drop_surplus_history_row(selected_field):
            return None
        engine._mark_deliberate_blank(selected_field)
        _skip(ignored_optional, selected_field, "referans kaydi yok")
        print(f"      [TRUTH-GUARD] {str(selected_field.label or '')[:60]}: referans kaydı yok, uydurulmaz")
        return None
    # NOBODY ELSE'S ADDRESS IS EVER MADE UP. A box read as "No" asked for two
    # people to contact: the model wrote a manager and a professor at
    # "...@<employer>.example" and it was sent (Paylocity, 2026-12-26). Whatever
    # the label says, an address that is neither the applicant's nor printed on
    # the page is an invented person.
    if selected_field.kind in {"text", "textarea"} and ("@" in str(answer) or _PEOPLE_TO_CONTACT_RX.search(
            str(selected_field.label or "")) or re.search(r"\bJ(?:ohn|ane) (?:Doe|Smith)\b", str(answer))):
        held = json.dumps(dict(engine.profile_data or {}), ensure_ascii=False).casefold()
        shown = f"{selected_field.label} {getattr(selected_field, 'context_text', '') or ''}".casefold()
        strangers = [m for m in re.findall(r"[^\s@,;:<>()]+@[^\s@,;:<>()]+\.\w+", str(answer).casefold())
                     if m not in held and m not in shown]
        strangers += re.findall(r"\bJ(?:ohn|ane) (?:Doe|Smith)\b", str(answer))
        if _PEOPLE_TO_CONTACT_RX.search(str(selected_field.label or "")) \
                and str(answer).strip() != "References available on request." \
                and not list((dict(engine.profile_data or {})).get("references") or []):
            strangers.append("people to contact")
        if strangers:
            print(f"      [TRUTH-GUARD] {str(selected_field.label or '')[:60]}: uydurulmuş kişi/adres yazılmaz")
            obs.event("answer.invented_contact_blocked", level="WARNING", label=str(selected_field.label or "")[:120])
            if selected_field.kind != "textarea" or not selected_field.required:
                engine._mark_deliberate_blank(selected_field)
                _skip(ignored_optional, selected_field, "uydurulmus kisi")
                return None
            answer = "References available on request."
    # THE RECOMMENDER IS SOMEBODY ELSE. Telekom's "If you were recommended by an
    # employee, please enter the email address of the recommender person" got
    # the applicant's own address, whoever answered (2026-12-22).
    own_mail = normalize_text(str((dict(engine.profile_data or {}).get("personal") or {}).get("email") or ""))
    if (own_mail and normalize_text(str(answer)) == own_mail
            and re.search(r"(?i)\brecommend(?:ed|er|ing)|\breferr(?:ed|er|al)|\bempfohlen|\baj[aá]nl"
                          # Workday's "What's their name or email address?" under
                          # the source list, and "Enter the employee X email
                          # address or N/A", are required (sent wrong until 2026-12-26).
                          r"|\btheir (?:full )?(?:name|e-?mail)\b|\bemployee(?:'s|’s)?\b.{0,20}\be-?mail\b",
                          str(selected_field.label or ""))):
        if not selected_field.required:
            engine._mark_deliberate_blank(selected_field)
            _skip(ignored_optional, selected_field, "oneren kisi yok")
            return None
        print(f"      [TRUTH-GUARD] {str(selected_field.label or '')[:60]}: kimse önermedi, N/A")
        answer = "N/A"
    answer = _date_for_part(selected_field, str(answer))
    # A PARAGRAPH BOX GETS A SENTENCE, NOT A BARE COUNT. PartnerRe: "Do you have
    # at least five years of experience as ...?" (textarea) got "3".
    if (selected_field.kind == "textarea" and re.fullmatch(r"\s*\d{1,2}\s*", str(answer))
            and re.match(r"(?i)\W*(?:do|did|have|are)\s+you\b", str(selected_field.label or ""))
            and re.search(r"(?i)\byears?\b", str(selected_field.label or ""))):
        answer = (f"I have about {str(answer).strip()} years of relevant experience"
                  + (f" in {applicant.field_words()}." if applicant.field_words() else "."))
    honest_languages = _held_languages_only(engine, selected_field, str(answer))
    if honest_languages is not None and honest_languages != str(answer):
        print(f"      [TRUTH-GUARD] {str(selected_field.label or '')[:60]}: konuşulmayan dil işaretlenmez "
              f"({str(answer)[:40]!r} -> {honest_languages[:40]!r})")
        obs.event("answer.unheld_language_blocked", label=str(selected_field.label or "")[:120],
                  value=str(answer)[:80], replacement=honest_languages[:80])
        if not honest_languages:
            _skip(ignored_optional, selected_field, "kayıtta olmayan dil")
            return None
        answer = honest_languages
    # Offices "you can work from without relocation": from another country only the remote row is true.
    near_only = re.search(r"(?i)without (?:any )?relocat|only able to work remote", str(selected_field.label or ""))
    narrowed = str(answer) if near_only and "||" not in str(answer) else _without_remote_only(selected_field, str(answer))
    if narrowed != str(answer):
        print(f"      [TRUTH-GUARD] {str(selected_field.label or '')[:60]}: yalnız-remote satırı seçilmez "
              f"({str(answer)[:50]!r} -> {narrowed[:50]!r})")
        if not narrowed:
            return None
        answer = narrowed
    untrue = _false_legal_claim(engine, selected_field, str(answer)) or _foreign_pay_quote(
        engine, selected_field, str(answer)
    )
    if untrue:
        obs.event(
            "answer.false_legal_claim_blocked",
            level="WARNING",
            label=str(selected_field.label or "")[:160],
            value=str(answer)[:80],
            source=str(chosen_meta.get("source") or ""),
            intent=str(chosen_meta.get("intent") or ""),
            reason=untrue,
        )
        print(
            f"      [TRUTH-GUARD] refused {str(answer)[:40]!r} on "
            f"{str(selected_field.label or '')[:80]}: {untrue}"
        )
        answer = _truthful_replacement(engine, selected_field)
        if not answer:
            # EVERY ROW CLAIMS A STATUS HE LACKS (DHL Hungary: citizen, residence
            # permit, permanent residency): no second pass can answer it.
            rows = [str(o) for o in (selected_field.options or []) if len(str(o).split()) > 1]
            print(f"      [TRUTH-GUARD] satırlar: {' | '.join(r[:60] for r in rows[:12])}")
            # ...and so does a required clearance list whose rows are all "Active",
            # "Inactive" or "Eligible" (Analytica: 173 s, 2026-12-27).
            if selected_field.required and len(rows) >= 2 and re.search(r"(?i)\bclearance\b", str(selected_field.label or "")) \
                    and all(re.match(r"(?i)\s*(?:active|inactive|current|interim|expired|eligible)\b", r) for r in rows):
                raise LocationBlocked(f"Güvenlik izni listesinde doğru satır yok: {', '.join(r[:30] for r in rows[:4])}")
            hopeless = len(rows) >= 2 and all(_false_legal_claim(engine, selected_field, r) for r in rows)
            raise ManualCheckpoint(
                "Dogru cevap secilemedi, yanlis beyan engellendi: "
                f"{selected_field.label}",
                code="sensitive_fact_manual" if hopeless else "false_legal_claim",
                recoverable=True,
            )
        chosen_meta = dict(chosen_meta)
        chosen_meta["source"] = "TRUTH_GUARD"
        chosen_from_ai = False
        print(f"      [TRUTH-GUARD] corrected to {answer[:60]}")
    # THE RECORD DECIDES A CLOSED QUESTION, WHOEVER ANSWERED IT (ai/answer_truth):
    # "Do you have Linux experience?" went out No eighteen times with three
    # years of Linux on record.
    # A DATE IS NOT A SKILL. HPE's education "To" date went into "Type to add
    # skills" (01/01/2025) twice: a bare date only answers a box that asks
    # for a date.
    if re.fullmatch(r"\s*\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s*|\s*\d{4}-\d{2}-\d{2}\s*", str(answer)) and not re.search(
        r"(?i)date|datum|\bstart|\bend\b|begin|until|since|birth|born|available|when|month|year|period|"
        r"tarih|fecha|desde|hasta|graduat|issued|expir|valid|^\s*(?:from|to|von|bis|du|au|de|a)\b",
        str(selected_field.label or ""),
    ) and str(selected_field.kind or "") not in {"date"}:
        print(f"      [SHAPE-GUARD] {str(selected_field.label or '')[:60]}: tarih cevabı bu alana ait değil ({answer}); atlandı")
        return None
    # A BARE YES/NO ANSWERS ONLY A BOX THAT ASKS ONE. Sent 2026-10-30/31:
    # "Current Residence" = Yes (sponsorship borrowed from a neighbour),
    # "Sprievodný list" (cover letter) = Yes, and "Please specify what is
    # needed to obtain full authorization" = Yes after the agent's own shape
    # guard had refused it -- another source wrote it anyway.
    own_label = str(selected_field.label or "").strip()
    # A list's own status line is not an answer: Kuehne+Nagel's "Area of Interest"
    # was sent as "No matches found." (2026-11-03). Nor is "Student" for a
    # graduate on a "Relationship to SAP" list a model filled in.
    if _JUNK_ANSWER_RX.fullmatch(str(answer)) or (
        normalize_text(str(answer)) == "student"
        and not re.search(r"(?i)\bstudent\b", own_label)
    ):
        print(f"      [SHAPE-GUARD] {own_label[:60]}: '{answer}' cevap değil; yazılmıyor")
        if not selected_field.required:
            engine._mark_deliberate_blank(selected_field)
        engine._deferred_operations.add(engine._operation_key(selected_field))
        return None
    if misplaced_bare_answer(own_label, str(selected_field.kind or ""), list(selected_field.options or []), str(answer)):
        sentence = _bare_yes_as_sentence(own_label, str(answer))
        if sentence:
            print(f"      [SHAPE-GUARD] {own_label[:60]}: çıplak '{answer}' cümleyle yazılıyor")
            answer = sentence
    if misplaced_bare_answer(own_label, str(selected_field.kind or ""), list(selected_field.options or []), str(answer)):
        print(f"      [SHAPE-GUARD] {own_label[:60]}: serbest metin kutusuna çıplak '{answer}' yazılmayacak")
        # A REFUSED ANSWER IS DECIDED ONCE. Unmarked, the ordered pass asked
        # Félix Giorgetti's "Employee Referral" box 636 times. A referral box
        # the applicant has no referral for stays empty; anything else is
        # deferred to the coverage gate (model/agent), not asked again here.
        if re.fullmatch(r"\s*(?:no|nein|non|hayır|hayir|nie)\.?\s*", str(answer), re.I) and re.search(
            r"(?i)refer|empfohlen|empfehl|parrain|referenz", own_label
        ):
            engine._mark_deliberate_blank(selected_field)
        elif not selected_field.required:
            engine._mark_deliberate_blank(selected_field)
        engine._deferred_operations.add(engine._operation_key(selected_field))
        return None
    record_fix = _record_contradiction(engine, selected_field, str(answer))
    if not record_fix:
        try:
            from ..ai.answer_truth import years_cap
            record_fix = years_cap(str(selected_field.label or ""), str(selected_field.context_text or ""),
                                   str(answer), dict(getattr(engine, "profile_data", {}) or {})) or ""
            if record_fix:
                print(f"      [TRUTH-RECORD] {str(selected_field.label or '')[:60]}: {answer} yıl kayıttan fazla; -> {record_fix}")
            else:
                from ..ai.answer_truth import skill_rung
                record_fix = skill_rung(str(selected_field.label or ""), [str(o) for o in (selected_field.options or [])],
                                        str(answer), dict(getattr(engine, "profile_data", {}) or {})) or ""
                if record_fix:
                    print(f"      [TRUTH-RECORD] {str(selected_field.label or '')[:60]}: {answer} -> {record_fix}")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "years_cap")
    if record_fix:
        answer = record_fix
        chosen_meta = dict(chosen_meta)
        chosen_meta["source"] = "RECORD_TRUTH"
        chosen_from_ai = False
    try:
        from ..ai.answer_truth import fabricated_trade_claims, honest_trade_answer, recorded_incident, without_ai_denial, without_denied_product, without_denied_skill, without_implied_product, without_startup_claim, without_unrecorded_pipelines
        if selected_field.kind in {"text", "textarea"}:
            told = without_denied_skill(
                without_ai_denial(without_unrecorded_pipelines(str(answer))), str(selected_field.label or ""),
                dict(getattr(engine, "profile_data", {}) or {}))
            told = without_denied_product(told)
            if selected_field.kind == "textarea" or len(told) > 120:
                told = without_implied_product(told, str(selected_field.label or ""),
                                               str(getattr(getattr(engine, "job", None), "company", "") or ""))
            told = without_startup_claim(told, str(selected_field.label or ""), dict(getattr(engine, "profile_data", {}) or {}))
            if len(told) > 80:
                told = recorded_incident(str(selected_field.label or "")) or told
            if told != str(answer):
                print(f"      [TRUTH-RECORD] {str(selected_field.label or '')[:60]}: kayıtla çelişen cümle düzeltildi")
                answer = told
        made_up = fabricated_trade_claims(str(answer), dict(getattr(engine, "profile_data", {}) or {})) \
            if selected_field.kind in {"text", "textarea"} else []
        if made_up:
            honest = honest_trade_answer(made_up, dict(getattr(engine, "profile_data", {}) or {}))
            obs.event("answer.fabricated_trade_claim", level="WARNING", label=str(selected_field.label or "")[:160],
                      terms=made_up[:8], value=str(answer)[:300])
            print(f"      [TRUTH-RECORD] {str(selected_field.label or '')[:60]}: kayıtta olmayan iş iddiası "
                  f"({', '.join(made_up[:4])}); gerçek deneyimle değiştirildi")
            answer = honest[: selected_field.max_chars] if selected_field.max_chars else honest
            chosen_meta = dict(chosen_meta)
            chosen_meta["source"] = "RECORD_TRUTH"
            chosen_from_ai = False
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "fabricated_trade_claims")
    wanted_language = _wrong_language_prose(selected_field, str(answer))
    if wanted_language:
        obs.event("answer.wrong_language", level="WARNING", label=str(selected_field.label or "")[:160],
                  wanted=wanted_language, source=str(chosen_meta.get("source") or ""))
        print(f"      [LANG-GUARD] {str(selected_field.label or '')[:60]}: {applicant.native_language()} cevap reddedildi; "
              f"{wanted_language} olarak yeniden soruluyor")
        retry = None
        resolver = getattr(engine, "ai_field_resolver", None)
        if callable(resolver):
            try:
                retry = resolver(replace(
                    selected_field,
                    label=f"{selected_field.label} [Answer in {wanted_language}, never in {applicant.native_language()}.]",
                ))
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "answer.wrong_language_retry")
        if not retry or _wrong_language_prose(selected_field, str(retry)):
            raise ManualCheckpoint(
                f"Serbest metin cevabı soru dilinde ({wanted_language}) üretilemedi: {selected_field.label}",
                code="answer_wrong_language",
                recoverable=True,
            )
        answer = str(retry)
        chosen_meta = dict(chosen_meta)
        chosen_meta["source"] = "LANG_GUARD"
    # A REQUIRED STATEMENT HE CANNOT TRUTHFULLY TICK CLOSES THE JOB.
    # Snoeks: "Ik woon in Nederland en mag in Nederland werken." is a required
    # tick box; the truth is No, so the form can never be sent honestly and
    # filling the rest of it only ends at the submit gate.
    if (
        str(selected_field.kind or "") == "checkbox"
        and selected_field.required
        and checkbox_intent(str(answer)) is False
    ):
        label = str(selected_field.label or "")
        # Only a STATEMENT box. Ashby draws "Are you authorized to work...?"
        # as a hidden checkbox with Yes/No buttons, where No is an answer.
        is_question = "?" in label or re.match(
            r"\s*(are|do|does|have|has|can|will|would|is|bent|heeft|kunt|sind|haben|koennen|können)\b",
            label, re.I,
        )
        claim = None if is_question else read_legal_claim(label)
        if claim is not None and claim.topic != PERMIT_NEEDED:
            raise LocationBlocked(
                "Zorunlu hukuki beyan doğru olarak işaretlenemez "
                f"({claim.topic}, {claim.country or 'ülke yok'}): {selected_field.label[:120]}"
            )
    # HIGH-SCHOOL RESULTS ARE A RECORD. A model once picked "Top 20% at school",
    # the answer bank repeated it and a made-up ranking story went with it
    # (2026-12-26). Without the fact the job waits for the person.
    if _asks_school_results(str(selected_field.label or "")) and not applicant.fact("high_school_performance"):
        if not selected_field.required:
            answer = ""
        else:
            raise ManualCheckpoint(
                f"Lise başarısı kayıtta yok (facts.high_school_performance): {str(selected_field.label)[:110]}",
                code="profile_fact_missing", recoverable=False,
            )
    # THE TRUE ANSWER SAYS "DO NOT APPLY". "Are you a US citizen? No (PLEASE DO
    # NOT APPLY)" kept Apply disabled and was read three times (2026-12-26).
    if selected_field.kind in {"radio", "checkbox", "select", "combobox"} and re.search(
            r"(?i)\b(?:please )?do not (?:apply|proceed|continue)\b", str(answer)):
        raise LocationBlocked(f"İşveren bu cevabı verenin başvurmamasını istiyor: {str(answer)[:90]}")
    # ...AND SO DOES "THIS POSITION REQUIRES U.S. CITIZENSHIP, DO YOU MEET THIS?"
    # answered No: the application was sent anyway (2026-12-26).
    if re.match(r"(?i)\s*no\b", str(answer)) and position_requires_citizenship(str(selected_field.label or "")):
        raise LocationBlocked(f"Pozisyon vatandaşlık şart koşuyor: {str(selected_field.label)[:110]}")
    answer = _price_in_fixed_currency(engine, selected_field, fields, str(answer))
    return AnswerDecision(selected_field, answer, chosen_meta, chosen_from_ai)


_CITIZENSHIP_MUST = re.compile(
    r"(?i)\brequires? (?:you to (?:be|have|hold) )?(?:an? )?(?:[\w.]+ ){1,3}citizen(?:ship)?\b"
    r"|\bcitizenship (?:status )?is (?:a )?(?:required|requirement|mandatory)\b"
    r"|\brequirement (?:for|of) this (?:position|role|job) is (?:[\w.]+ ){1,3}citizenship\b"
    r"|\bmust be an? (?:[\w.]+ ){1,3}citizen\b")
#: Another standing is accepted too, or the rule is not absolute.
_CITIZENSHIP_SOFT = re.compile(
    r"(?i)\b(?:ordinarily|normally|may require|either|permanent resid\w*|green card|work permit|visa|sponsor\w*|refugee|asylee|preferred)\b")


def position_requires_citizenship(question: str) -> bool:
    """The question itself says only citizens can be hired for this job."""
    return bool(_CITIZENSHIP_MUST.search(question) and not _CITIZENSHIP_SOFT.search(question))


def _asks_school_results(label: str) -> bool:
    return bool(re.search(r"(?i)\b(?:high|secondary) school\b", label) and re.search(
        r"(?i)\b(?:perform(?:ed|ance)?|rank(?:ed|ing)?|grades?|gpa|marks?|scores?|results?)\b", label)
        and not re.search(r"(?i)\bdiploma\b|\b(?:completed|graduated?|highest|minimum)\b", label))


def _price_in_fixed_currency(engine: FormEngine, field: DetectedField,
                             fields: list[DetectedField], answer: str) -> str:
    """A pay amount whose box sits beside a currency the site fixed is priced in it.

    Keka (Ultahost, İstanbul) fixes "expectedSalary.currency" to a read-only
    USD; the policy's 95000 (TRY) beside it read as 95,000 dollars a month.
    The amount is converted with app/country_pay; unconvertible -> unchanged.
    """
    digits = re.sub(r"[^\d]", "", answer)
    if not digits or len(digits) != len(re.sub(r"[\s.,]", "", answer)):
        return answer
    if not _PAY_QUESTION_RX.search(f"{field.label} {str(field.context_text or '')[:200]}"):
        return answer
    try:
        from app.country_pay import annual_for, convert, country_of
        local = str(annual_for(country_of(str(getattr(engine.job, "location", "") or "")))[1] or "").upper()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "price_in_fixed_currency")
        return answer
    if not local:
        return answer
    beside = None
    # The amount's OWN currency box precedes it: Keka puts Current Salary
    # (TRY) and Expected Salary (USD) on one row, so the nearest box before
    # this one, walking back, is the one that prices it.
    ordered = list(fields or [])
    try:
        mine = next(i for i, other in enumerate(ordered) if other is field or other.key == field.key)
    except StopIteration:
        return answer
    for other in reversed(ordered[max(0, mine - 3):mine]):
        code = normalize_text(str(other.value or "")).strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code) or code.lower() not in _CURRENCY_CODES:
            continue
        if abs(float(getattr(other, "top", 0.0) or 0.0) - float(getattr(field, "top", 0.0) or 0.0)) > 12:
            continue
        beside = code
        break
    if not beside or beside == local:
        return answer
    converted = convert(int(digits), local, beside)
    if not converted:
        return answer
    print(f"      [PAY-CURRENCY] {str(field.label)[:40]}: {digits} {local} -> {converted} {beside} (site para birimi sabit)")
    return str(converted)
