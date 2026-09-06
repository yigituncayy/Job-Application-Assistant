"""Offline prompt/payload size comparison. Never constructs a provider.

Run: python tools/ai_packet_audit.py --base <commit>
Uses ai_health's existing real-question probes, including its large-evidence
variants. Reports characters, not guessed provider tokens or billing savings.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_health import PROBES, _inflate  # noqa: E402
from app.external.local_engine.ai.form_contract import (  # noqa: E402
    COMPACT_FORM_SYSTEM_PROMPT, FIELD_SYSTEM_PROMPT, FORM_SYSTEM_PROMPT, compact_json,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="HEAD")
    args = parser.parse_args()
    base = subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{args.base}^{{commit}}"], cwd=ROOT, text=True,
    ).strip()
    previous: dict[str, str] = {}
    source = subprocess.check_output([
        "git", "show", f"{base}:app/external/local_engine/ai/runtime.py",
    ], cwd=ROOT).decode("utf-8")
    prompts = {
        "resolve_field_action": FORM_SYSTEM_PROMPT,
        "resolve_field_answer": FIELD_SYSTEM_PROMPT,
        "compact_form_system_prompt": COMPACT_FORM_SYSTEM_PROMPT,
    }
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef) or node.name not in prompts:
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "system" for target in child.targets
            ) and isinstance(child.value, ast.Constant):
                previous[node.name] = ast.literal_eval(child.value)
            elif node.name == "compact_form_system_prompt" and isinstance(child, ast.Return) and isinstance(child.value, ast.Constant):
                previous[node.name] = ast.literal_eval(child.value)
    if set(previous) != set(prompts):
        parser.error("base must precede extraction of the inline runtime prompts")

    def sizes(before: int, after: int) -> dict:
        return {"before_chars": before, "after_chars": after,
                "reduction_percent": round(100 * (1 - after / before), 1)}

    report = {
        "base_commit": base,
        "measurement": "System prompt + serialized input characters, NOT provider tokens. No API calls.",
        "prompts": {key: sizes(len(previous[key]), len(value)) for key, value in prompts.items()},
        "packets": [],
    }
    for name, (raw, _) in PROBES.items():
        for big in (False, True):
            packet = _inflate(raw) if big else raw
            before = len(previous["resolve_field_answer"]) + len(json.dumps(packet, ensure_ascii=False))
            after = len(FIELD_SYSTEM_PROMPT) + len(compact_json({**packet, "intent_hint": "UNKNOWN"}))
            report["packets"].append({"probe": name, "large_evidence": big, **sizes(before, after)})
    path = ROOT / "docs" / "ai_packet_audit.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(row["after_chars"] > row["before_chars"] for row in [
        *report["prompts"].values(), *report["packets"],
    ]))


if __name__ == "__main__":
    raise SystemExit(main())
