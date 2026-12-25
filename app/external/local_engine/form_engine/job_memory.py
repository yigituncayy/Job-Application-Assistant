"""What this very job was already answered with, for the day no model answers.

An answer used to be kept only after a proven submission. A job that failed on
its last step lost all of them, and its next run asked every model again: CNC's
"Do you have experience working in Post Secondary or the Public Sector?" had
been answered an hour earlier and stopped the application when every free quota
was spent (2026-12-25). Read ONLY when no route answered; the record gates
judge the remembered answer like any other.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .... import obs
from ..utils import normalize_text

PATH = Path("data/external_runtime/job_answers.json")
KEEP_JOBS = 400
KEEP_SECONDS = 21 * 86_400
_SECRET = re.compile(
    r"(?i)pass\s*word|passwort|parola|[şs]ifre|contrase|mot de passe|wachtwoord|has[lł]o|security question|"
    r"verification|one.?time|\bcode\b|\bpin\b|captcha")


def _key(field: Any) -> str:
    options = sorted({normalize_text(str(o)) for o in (field.options or [])})[:40]
    return f"{normalize_text(str(field.label or ''))[:400]}#{'|'.join(options)[:800]}"


def _load() -> dict[str, Any]:
    try:
        return dict(json.loads(PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except Exception as exc:  # noqa: BLE001 - a torn file is an empty memory
        obs.swallowed(exc, "job_memory.load")
        return {}


def remember(job_id: str, field: Any, answer: str) -> None:
    """Keep the answer of a real question; never a secret, a file or a date of today."""
    label = str(field.label or "")
    if (not job_id or not str(answer or "").strip() or len(label.split()) < 3 or _SECRET.search(label)
            or str(field.kind or "") in {"password", "file", "date"}):
        return
    try:
        data = _load()
        row = dict(data.pop(job_id, {}) or {})
        answers = dict(row.get("answers") or {})
        answers[_key(field)] = str(answer)[:4000]
        now = time.time()
        data[job_id] = {"at": now, "answers": answers}
        data = {k: v for k, v in list(data.items())[-KEEP_JOBS:] if now - float(v.get("at") or 0) < KEEP_SECONDS}
        PATH.parent.mkdir(parents=True, exist_ok=True)
        partial = PATH.with_suffix(".tmp")
        partial.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        partial.replace(PATH)
    except Exception as exc:  # noqa: BLE001 - memory is a convenience
        obs.swallowed(exc, "job_memory.remember")


def recall(job_id: str, field: Any) -> str:
    """The answer this job's earlier run gave to the same question and choices, or ""."""
    if not job_id:
        return ""
    row = _load().get(job_id) or {}
    if time.time() - float(row.get("at") or 0) > KEEP_SECONDS:
        return ""
    return str((row.get("answers") or {}).get(_key(field)) or "")
