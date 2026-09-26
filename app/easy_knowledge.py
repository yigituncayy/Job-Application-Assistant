"""Prior-answer retrieval for the Easy Apply AI bridge.

The applicant has answered hundreds of questions across LinkedIn and the
external ATS engine.  Those answers live in three tables that the Easy Apply
path never consulted, so the model kept re-deriving facts the applicant had
already stated in their own words.

Matching here is deliberately strict.  A loose match is worse than no match:
feeding "How many years of Python?" as precedent for "How many years of
Kubernetes?" would make the model answer the wrong question with a confident
number.  A candidate is therefore only offered when it shares enough
*distinctive* wording with the live question.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_LINKEDIN_DB = _ROOT / "data" / "linkedin_apply.db"
_EXTERNAL_DB = _ROOT / "data" / "external_local_memory.db"

#: Words that carry no discriminating power in an application question.
_STOP = {
    "a", "an", "the", "do", "does", "did", "you", "your", "yours", "have",
    "has", "had", "are", "is", "was", "were", "be", "been", "being", "with",
    "of", "in", "on", "at", "to", "for", "and", "or", "any", "many", "much",
    "how", "what", "which", "please", "select", "this", "that", "we", "us",
    "our", "will", "would", "can", "could", "if", "as", "from", "by", "it",
    "not", "no", "yes", "there", "their", "about", "years", "year", "level",
    "experience", "work", "working", "job", "role", "position", "candidate",
    "applicant", "application", "question", "answer", "required", "require",
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _tokens(text: str) -> set[str]:
    """Distinctive words only - the ones that decide what is being asked."""
    words = re.findall(r"[a-z0-9\u00c0-\u024f+#.]+", _norm(text))
    return {w for w in words if len(w) > 2 and w not in _STOP}


def _rows(db: Path, sql: str) -> list[tuple]:
    if not db.exists():
        return []
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
    except Exception:  # noqa: BLE001 - retrieval must never break an application
        return []
    try:
        return list(connection.execute(sql))
    except Exception:  # noqa: BLE001
        return []
    finally:
        connection.close()


def _candidates() -> list[tuple[str, str, int]]:
    """(question, answer, weight) from every table that stores past answers."""
    out: list[tuple[str, str, int]] = []
    for question, answer, times in _rows(
        _LINKEDIN_DB,
        "select raw_question, answer, coalesce(times_used, 0) "
        "from question_answers where answer is not null and trim(answer) <> ''",
    ):
        out.append((str(question), str(answer), int(times or 0) + 2))
    for question, answer in _rows(
        _LINKEDIN_DB,
        "select raw_question, answer from application_answers "
        "where answer is not null and trim(answer) <> ''",
    ):
        out.append((str(question), str(answer), 1))
    for question, answer, evidence in _rows(
        _EXTERNAL_DB,
        "select raw_question, canonical_answer, coalesce(evidence_level, '') "
        "from answer_memory where canonical_answer is not null "
        "and trim(canonical_answer) <> '' and reusable = 1",
    ):
        # An answer the engine watched go through a successful submission is
        # far better evidence than one that was merely typed into a box.
        bonus = 4 if str(evidence).upper() in {"SUBMISSION", "MANUAL_CONFIRMED"} else 2
        out.append((str(question), str(answer), bonus))
    return out


def past_answers(label: str, *, limit: int = 3) -> list[tuple[str, str]]:
    """Previously given answers to questions that genuinely match ``label``."""
    wanted = _tokens(label)
    if len(wanted) < 2:
        return []

    from app.easy_ai import _unheld_certificate_claim

    scored: list[tuple[float, int, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for question, answer, weight in _candidates():
        if not str(question or "").strip():
            continue
        # An invented certificate stored once must not teach the next answer
        # ("Yes, I hold ... AZ-104" came back as PRECEDENT and was repeated).
        if _unheld_certificate_claim(str(question), str(answer)):
            continue
        other = _tokens(question)
        if not other:
            continue
        shared = wanted & other
        # Two independent bars: enough shared meaning-words, and enough of the
        # live question actually covered. Either one alone matches far too much.
        if len(shared) < 2:
            continue
        coverage = len(shared) / len(wanted)
        similarity = len(shared) / len(wanted | other)
        if coverage < 0.5 or similarity < 0.4:
            continue
        key = (_norm(question), _norm(answer))
        if key in seen:
            continue
        seen.add(key)
        scored.append((similarity + coverage, weight, str(question), str(answer)))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [(question, answer) for _, _, question, answer in scored[:limit]]


def precedent_block(label: str, *, limit: int = 3) -> str:
    """Render matching past answers, or "" when nothing matches closely."""
    matches = past_answers(label, limit=limit)
    if not matches:
        return ""
    lines = [
        f'- Asked "{question.strip()[:160]}" -> answered "{answer.strip()[:160]}"'
        for question, answer in matches
    ]
    return "\n".join(lines)
