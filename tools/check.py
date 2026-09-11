"""Run the current offline checks; never launch an application or send mail.

    .venv/Scripts/python.exe tools/check.py
    .venv/Scripts/python.exe tools/check.py --check-baseline

The Easy Apply hash manifest is a historical snapshot, not the current
behavioral test suite. Its explicit check never rewrites the recorded hashes.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-baseline", action="store_true",
                        help="also require the historical Easy Apply hashes to match")
    parser.add_argument("--no-pause", action="store_true",
                        help="used by self_test.bat for unattended execution")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    checks = [
        ("Python syntax", ["-m", "compileall", "-q", "app", "tools",
                           *[p.name for p in sorted(ROOT.glob("*.py"))]]),
        ("Project imports", ["tools/import_check.py"]),
        ("Regression suite", ["-m", "pytest", "-ra"]),
    ]
    if args.check_baseline:
        checks.append(("Historical Easy Apply baseline", ["verify_easy_core.py"]))
    else:
        print("Historical hashes not checked; use --check-baseline for that comparison.", flush=True)
    failed = []
    for label, command in checks:
        print(f"\n[{label}]", flush=True)
        result = subprocess.run([sys.executable, *command], cwd=ROOT)
        if result.returncode:
            failed.append(label)
    if failed:
        print("\nCHECKS FAILED: " + ", ".join(failed), flush=True)
        return 1
    print("\nOFFLINE CHECKS PASSED. Review reported skips; live ATS verification is separate.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
