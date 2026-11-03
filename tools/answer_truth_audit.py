"""Which sent answers contradict the applicant's record (ai/answer_truth.py).

    python tools/answer_truth_audit.py            # every answer since 2026-10-01
    python tools/answer_truth_audit.py --since 2026-10-19 --all   # incl. unsent

Reads field_events (what was written) and the external_jobs status; prints one
line per contradiction, grouped by question, and the verdicts it could make.
"""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.answer_truth import expected_yes_no, polarity  # noqa: E402
from app.external.local_engine.ai.legal_claim import (  # noqa: E402
    PERMIT_NEEDED, answer_asserts_standing, answer_states_permit_need, legal_truth, read_legal_claim,
)
from app.external.local_engine.form_engine.answer_selection import misplaced_bare_answer  # noqa: E402


def normalize_head(value: str) -> bool:
    return str(value or "").strip().casefold().split(" ")[0].strip(",.:;-") in {"yes", "no", "ja", "nein", "oui", "non"}


def legal_lie(label: str, value: str, location: str, profile: dict) -> str:
    """The false statement this sent answer makes about his legal standing, or ""."""
    claim = read_legal_claim(label)
    if claim is None:
        return ""
    truth = legal_truth(claim, applicant=profile, job={"location": location})
    # A sentence is judged by what it asserts, not by opening with "I am".
    said = polarity(value) if len(value.split()) <= 3 or normalize_head(value) else ""
    if truth is None:
        return ""
    if claim.topic == PERMIT_NEEDED:
        if truth and (said == "no" or (not said and not answer_states_permit_need(value))):
            return "denies a permit he needs"
        if not truth and said == "yes":
            return "claims a permit need he does not have"
        return ""
    if not truth and (said == "yes" or answer_asserts_standing(value)):
        return f"claims {claim.topic} he does not hold"
    if truth and said == "no":
        return f"denies {claim.topic} he holds"
    return ""

SENT = {"LOCAL_SUBMITTED", "CAPTCHA_PENDING", "LOCAL_UNCONFIRMED"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-10-01")
    ap.add_argument("--all", action="store_true", help="include jobs that were not sent")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    profile = json.loads((ROOT / "app/external/profile.json").read_text(encoding="utf-8"))
    mem = sqlite3.connect(str(ROOT / "data/external_local_memory.db"))
    jobs = sqlite3.connect(str(ROOT / "data/external_apply.db")).execute(
        "select linkedin_job_id, status, location from external_jobs").fetchall()
    status = {j: s for j, s, _ in jobs}
    location = {j: str(l or "") for j, _, l in jobs}
    rows = mem.execute(
        "select job_id, label, value, field_type, created_at from field_events "
        "where status='FILLED' and created_at >= ? order by id", (args.since,)).fetchall()
    last: dict[tuple[str, str], tuple] = {}
    for job, label, value, kind, at in rows:
        last[(job, label)] = (value, kind, at)
    wrong = collections.defaultdict(list)
    judged = 0
    for (job, label), (value, kind, at) in last.items():
        if not args.all and status.get(job) not in SENT:
            continue
        # Legal standing and shape, whichever way the answer is worded.
        problem = legal_lie(str(label or ""), str(value or ""), location.get(job, ""), profile)
        if not problem and misplaced_bare_answer(str(label or ""), str(kind or ""), [], str(value or "")):
            problem = "bare Yes/No in a box that does not ask one"
        if problem:
            judged += 1
            wrong[str(label)[:110]].append((job, str(value)[:30], ("?", problem), status.get(job), at[:16]))
            continue
        said = polarity(str(value or ""))
        if not said or len(str(value or "")) > 40:
            continue
        verdict = expected_yes_no(str(label or ""), profile)
        if verdict is None:
            continue
        judged += 1
        if verdict[0] != said:
            wrong[str(label)[:110]].append((job, str(value)[:30], verdict, status.get(job), at[:16]))
    total = sum(len(v) for v in wrong.values())
    print(f"judged {judged} closed answers; {total} contradict the record in {len(wrong)} questions\n")
    for label, items in sorted(wrong.items(), key=lambda kv: -len(kv[1])):
        job, value, verdict, st, at = items[0]
        print(f"{len(items):3}x  {label}\n      sent {value!r}, record says {verdict[0]} ({verdict[1]}); e.g. {job} {st} {at}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
