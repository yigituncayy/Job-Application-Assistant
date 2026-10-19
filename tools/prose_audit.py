"""Free-text answers already written, read by ai/prose_truth.py.

    python tools/prose_audit.py              # sent applications
    python tools/prose_audit.py --all -v     # every written box, with text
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

from app.external.local_engine.ai.prose_truth import findings  # noqa: E402

SENT = {"LOCAL_SUBMITTED", "CAPTCHA_PENDING", "LOCAL_UNCONFIRMED"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-09-01")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    profile = json.loads((ROOT / "app/external/profile.json").read_text(encoding="utf-8"))
    jobs = sqlite3.connect(str(ROOT / "data/external_apply.db")).execute(
        "select linkedin_job_id, status, coalesce(company,'') || ' ' || coalesce(title,'') from external_jobs").fetchall()
    status = {j: s for j, s, _c in jobs}
    company = {j: c or "" for j, _s, c in jobs}
    rows = sqlite3.connect(str(ROOT / "data/external_local_memory.db")).execute(
        "select job_id, label, value, created_at from field_events where status='FILLED' "
        "and field_type in ('text','textarea','') and length(value) >= 25 and created_at >= ? order by id",
        (args.since,)).fetchall()
    last = {(j, l): (v, at) for j, l, v, at in rows}
    by_kind: dict[str, list] = collections.defaultdict(list)
    judged = 0
    for (job, label), (value, at) in last.items():
        if not args.all and status.get(job) not in SENT:
            continue
        judged += 1
        for kind, evidence in findings(value, label, profile, company=company.get(job, "")):
            by_kind[kind].append((job, status.get(job), at[:10], str(label)[:90], evidence, value))
    print(f"read {judged} free-text answers")
    for kind, items in sorted(by_kind.items(), key=lambda kv: -len(kv[1])):
        print(f"\n== {kind}: {len(items)}")
        for job, st, at, label, evidence, value in items[: (40 if args.v else 8)]:
            print(f"  {at} {job} {st}\n    Q: {label}\n    -> {evidence}")
            if args.v:
                print(f"    A: {value[:400]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
