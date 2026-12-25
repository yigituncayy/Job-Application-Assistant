"""Jobs the process was stopped in the middle of.

A stopped or restarted run left its job LOCAL_IN_PROGRESS and nothing ever
looked at it again: 58 rows by 2026-12-26. The next start takes such a job
once more, unless Submit had been pressed: then whether it went is unknown.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .. import obs

_FILE = Path(__file__).resolve().parents[2] / "data" / "external_runtime" / "interrupted_jobs.json"
_RECENT = timedelta(days=3)


def _read() -> dict[str, Any]:
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _note(job_id: str, what: str) -> None:
    data = _read()
    data.setdefault(what, {})[str(job_id)] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    data[what] = dict(sorted(data[what].items(), key=lambda kv: kv[1])[-300:])
    try:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = _FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        temp.replace(_FILE)
    except OSError as exc:
        obs.swallowed(exc, "interrupted.write")


def submit_pressed(job_id: str) -> None:
    _note(job_id, "submit")


def requeue(db: Any, owns: Callable[[str], bool]) -> int:
    """At the start of a process: its own unfinished jobs go back to the queue."""
    since = (datetime.now(timezone.utc) - _RECENT).replace(microsecond=0).isoformat()
    rows = db.conn.execute(
        "SELECT linkedin_job_id, title, company, updated_at, external_url FROM external_jobs "
        "WHERE status='LOCAL_IN_PROGRESS' AND updated_at>=?", (since,)).fetchall()
    count = 0
    for job_id, title, company, started, url in rows:
        job_id = str(job_id)
        seen = _read()
        if not owns(job_id):
            continue
        if str(seen.get("submit", {}).get(job_id) or "") >= str(started):
            db.set_status(job_id, "LOCAL_UNCONFIRMED", "gönderim denendi, program o anda durdu; sonuç belirsiz")
        elif not str(url or "").startswith("http") or job_id in seen.get("requeued", {}):
            db.set_status(job_id, "LOCAL_FAILED", "program bu ilanın ortasında durdu")
        else:
            _note(job_id, "requeued")
            db.set_status(job_id, "LINK_QUEUED", "yarım kalmıştı; yeniden kuyrukta")
            print(f"[KUYRUK] yarım kalan ilan yeniden kuyruğa alındı: {title} — {company}")
            count += 1
    return count
