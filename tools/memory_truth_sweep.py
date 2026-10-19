"""Quarantine remembered answers that contradict the applicant's record.

    python tools/memory_truth_sweep.py          # list only
    python tools/memory_truth_sweep.py --apply  # set status=QUARANTINED, reusable=0

answer_memory rows are reused without asking a model again; an answer that
was wrong when it was learned ("Okta: SSO integrations", "fluent in French:
Yes", an office day "No") keeps coming back. The same readers as the live
gates decide: ai/answer_truth (closed questions) and ai/prose_truth (text);
a multi-select "which have you configured" row is read item by item.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.answer_truth import _skill_hits, contradiction  # noqa: E402
from app.external.local_engine.utils import normalize_text  # noqa: E402
from app.external.local_engine.ai.career_evidence import unrecorded_products  # noqa: E402
from app.external.local_engine.ai.prose_truth import untrue_prose  # noqa: E402

DB = ROOT / "data/external_local_memory.db"
_EXPERIENCE_LIST = re.compile(
    r"(?i)\b(?:configured|managed|administered|used|worked with|experience|familiar|familiarity|hands-on|proficient)\b")


def _decode(raw: str) -> tuple[str, list[str]]:
    raw = str(raw or "")
    if raw.startswith("multi:"):
        try:
            items = json.loads(raw[6:])
        except ValueError:
            items = []
        return "", [str(i).split(":", 1)[-1] for i in items]
    if raw.startswith("bool:"):
        return ("Yes" if raw == "bool:true" else "No"), []
    return (raw.split(":", 1)[1] if re.match(r"^[a-z]+:", raw) else raw), []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    profile = json.loads((ROOT / "app/external/profile.json").read_text(encoding="utf-8"))
    knowledge = json.loads((ROOT / "app/external/career_knowledge.json").read_text(encoding="utf-8"))
    github = str(profile.get("personal", {}).get("github_url") or "").strip()
    conn = sqlite3.connect(str(DB))
    bad: list[tuple[int, str, str, str]] = []
    rows = conn.execute(
        "select id, raw_question, canonical_answer, options_json from answer_memory "
        "where status='VERIFIED' and reusable=1").fetchall()
    for row_id, question, raw, options_json in rows:
        question = str(question or "")
        answer, items = _decode(raw)
        try:
            options = [str(o) for o in json.loads(options_json or "[]")]
        except (ValueError, TypeError):
            options = []
        why = ""
        if items:
            if _EXPERIENCE_LIST.search(question):
                invented = [i for i in items if unrecorded_products(knowledge, i)
                            and not _skill_hits(f" {normalize_text(i)} ", profile)]
                if invented:
                    why = "multi claims unrecorded: " + ", ".join(invented[:4])
        elif answer:
            verdict = contradiction(question, options, answer, profile)
            if verdict:
                why = f"closed: record says {verdict[0]} ({verdict[1]})"
            elif len(answer) > 25:
                why = untrue_prose(answer, question, None)
                if why.startswith("leak") and github and github in answer:
                    why = ""
        if why:
            bad.append((row_id, question[:80], (answer or "||".join(items))[:70], why[:120]))
    for row_id, question, answer, why in bad:
        print(f"{row_id:5} {question}\n      {answer!r}\n      -> {why}")
    print(f"\n{len(bad)} of {len(rows)} reusable answers contradict the record")
    if args.apply and bad:
        backup = DB.with_name(f"external_local_memory_{time.strftime('%Y%m%d_%H%M%S')}_before_truth_sweep.db")
        shutil.copy2(DB, ROOT / "data/backups" / backup.name)
        conn.executemany(
            "update answer_memory set status='QUARANTINED', reusable=0, last_error=? where id=?",
            [(f"truth_sweep: {why}", row_id) for row_id, _q, _a, why in bad])
        conn.commit()
        print(f"quarantined {len(bad)}; backup data/backups/{backup.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
