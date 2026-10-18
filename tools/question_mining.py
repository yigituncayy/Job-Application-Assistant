"""Collect every free-text application question the engine has met.

Source: data/external_local_memory.db field_events (label, type, value) and
answer_memory (raw_question). Output: questions.json with each distinct
question, how often it was seen, and the last answer written.
"""
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "question_mining" / "questions.json"

QUESTION_SHAPE = re.compile(
    r"\?|^(how|what|why|describe|tell|explain|give|share|please describe|please explain|walk|"
    r"provide|outline|summari[sz]e|in (?:a few|one|two|three)|briefly|wie|was|warum|beschreib|"
    r"erz(?:ä|a)hl|nenne|comment|pourquoi|d(?:é|e)cri|cu(?:é|e)nt|por qu|describ|hoe|waarom|beschrijf|"
    r"jak|dlaczego|opisz|nasıl|neden|anlat)\b",
    re.I,
)


def main() -> None:
    db = sqlite3.connect(ROOT / "data" / "external_local_memory.db")
    seen: dict[str, dict] = defaultdict(lambda: {"count": 0, "types": set(), "answers": [], "sites": set()})
    for label, kind, value, site in db.execute(
        "select label, field_type, value, site from field_events where field_type in ('textarea','text') order by id"
    ):
        label = re.sub(r"\s+", " ", str(label or "")).strip()
        if len(label) < 25:
            continue
        if kind == "text" and not QUESTION_SHAPE.search(label):
            continue
        row = seen[label]
        row["count"] += 1
        row["types"].add(kind)
        row["sites"].add(str(site or ""))
        if value and len(str(value)) > 20:
            row["answers"].append(str(value)[:900])
    for (question,) in db.execute("select raw_question from answer_memory where field_family in ('text','textarea')"):
        question = re.sub(r"\s+", " ", str(question or "")).strip()
        if len(question) >= 25 and QUESTION_SHAPE.search(question):
            seen[question]["count"] += 0
    rows = [
        {"question": q, "count": r["count"], "types": sorted(r["types"]), "sites": len(r["sites"]),
         "last_answer": (r["answers"][-1] if r["answers"] else "")}
        for q, r in seen.items()
    ]
    rows.sort(key=lambda r: -r["count"])
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(rows), "questions ->", OUT)


if __name__ == "__main__":
    main()
