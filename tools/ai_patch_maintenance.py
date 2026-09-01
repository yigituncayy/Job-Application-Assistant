#!/usr/bin/env python3
"""MANUAL patch maintenance tool. NOT run by pytest.

Inspects and processes queued source-repair candidates. Lives outside tests/
so pytest never collects it, and every action is explicit.

    python tools/ai_patch_maintenance.py --list
    python tools/ai_patch_maintenance.py --show <patch_id>
    python tools/ai_patch_maintenance.py --dry-run <patch_id>
    python tools/ai_patch_maintenance.py --process-one
    python tools/ai_patch_maintenance.py --rollback <patch_id>

--dry-run runs the full gate chain and reports what WOULD happen. It never
promotes. --process-one obeys the config's auto-promote setting; HIGH-risk
candidates remain proposal-only regardless.

No API key is ever printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.config import load_ai_config  # noqa: E402
from app.external.local_engine.ai.memory import AIRepairMemory  # noqa: E402
from app.external.local_engine.ai.patch_maintenance import (  # noqa: E402
    PatchMaintenance,
)


def load_config() -> tuple[object, Path]:
    config_path = ROOT / "app" / "external" / "external_config.json"
    if not config_path.is_file():
        print(f"external_config.json not found at {config_path}")
        raise SystemExit(2)
    data = json.loads(config_path.read_text(encoding="utf-8"))
    return load_ai_config(data.get("ai")), ROOT


def open_memory(config) -> AIRepairMemory:
    return AIRepairMemory(ROOT / config.repair_db)


def cmd_list(maintenance: PatchMaintenance) -> int:
    candidates = maintenance.pending_candidates()
    if not candidates:
        print("No pending structural candidates.")
        return 0
    print(f"{len(candidates)} pending candidate(s):\n")
    for entry in candidates:
        print(f"  {entry['patch_id']}")
        print(f"    root cause : {entry['root_cause']}")
        print(f"    occurrences: {entry['occurrences']}")
        print(f"    incidents  : {len(entry['incident_ids'])}")
        print(f"    ATS / host : {entry.get('ats') or '-'} / {entry.get('host') or '-'}")
        print(f"    code ver   : {(entry.get('code_version') or '-')[:16]}")
        print()
    return 0


def cmd_show(memory: AIRepairMemory, patch_id: str) -> int:
    row = memory.get_patch(patch_id)
    if row is None:
        print(f"No patch with id {patch_id}")
        return 1
    print(f"patch_id     : {row['patch_id']}")
    print(f"status       : {row['status']}")
    print(f"root cause   : {row['root_cause']}")
    print(f"risk tier    : {row['risk_tier']}")
    print(f"target paths : {row['target_paths']}")
    print(f"gates        : {row['gate_summary'][:400]}")
    print(f"blocked by   : {row['blocked_by'][:200]}")
    print(f"backup dir   : {row['backup_dir']}")
    keys = set(row.keys())
    if "health_status" in keys:
        print(f"health       : {row['health_status']} (ok={row['post_patch_success']}, fail={row['post_patch_failure']})")
    if "code_version" in keys:
        print(f"base version : {row['code_version'] or '-'}")
    if "promoted_code_version" in keys:
        print(f"live version : {row['promoted_code_version'] or '-'}")
    return 0


def cmd_dry_run(maintenance: PatchMaintenance, patch_id: str) -> int:
    candidate = next(
        (c for c in maintenance.pending_candidates() if c["patch_id"] == patch_id),
        None,
    )
    if candidate is None:
        print(f"No pending candidate with id {patch_id}")
        return 1
    result = maintenance.process_one(candidate, dry_run=True)
    print(f"\n{result.describe()}")
    print(f"risk tier: {result.risk_tier or 'unknown'}")
    for gate in result.gates:
        print(f"  {gate['gate']:<28} {gate['status']:<12} {gate['detail'][:60]}")
    print("\nDry run complete. Nothing was promoted.")
    return 0


def cmd_process_one(maintenance: PatchMaintenance) -> int:
    results = maintenance.process_pending(limit=1)
    if not results:
        print("Nothing to process.")
        return 0
    for result in results:
        print(f"\n{result.describe()}")
        for gate in result.gates:
            print(f"  {gate['gate']:<28} {gate['status']:<12} {gate['detail'][:60]}")
        if result.promoted:
            print("\nPROMOTED. The change takes effect on the next External run.")
        else:
            print("\nNot promoted. Candidate remains for review.")
    return 0


def cmd_rollback(maintenance: PatchMaintenance, patch_id: str) -> int:
    result = maintenance.rollback(patch_id)
    print(result.describe())
    return 0 if result.status == "ROLLED_BACK" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--show", metavar="PATCH_ID")
    parser.add_argument("--dry-run", metavar="PATCH_ID")
    parser.add_argument("--process-one", action="store_true")
    parser.add_argument("--rollback", metavar="PATCH_ID")
    args = parser.parse_args()

    if not any([args.list, args.show, args.dry_run, args.process_one,
                args.rollback]):
        parser.print_help()
        return 2

    config, project_root = load_config()
    memory = open_memory(config)
    try:
        maintenance = PatchMaintenance(config, memory, project_root)
        if args.list:
            return cmd_list(maintenance)
        if args.show:
            return cmd_show(memory, args.show)
        if args.dry_run:
            return cmd_dry_run(maintenance, args.dry_run)
        if args.process_one:
            if not maintenance.enabled:
                print("Source repair is disabled in external_config.json "
                      "(ai.source_repair.enabled). Nothing was processed.")
                return 2
            return cmd_process_one(maintenance)
        if args.rollback:
            return cmd_rollback(maintenance, args.rollback)
    finally:
        memory.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
