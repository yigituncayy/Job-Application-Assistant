from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "easy_core_manifest.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))
    failed = False
    print("Easy Apply core integrity check")
    print("=" * 52)
    for relative, wanted in expected.items():
        path = ROOT / relative
        if not path.exists():
            print(f"MISSING  {relative}")
            failed = True
            continue
        actual = sha256(path)
        if actual == wanted:
            print(f"OK       {relative}")
        else:
            print(f"CHANGED  {relative}")
            print(f"  expected: {wanted}")
            print(f"  actual  : {actual}")
            failed = True
    if failed:
        print("\nUYARI: Easy Apply baseline dosyalarından en az biri değişmiş.")
        return 1
    print("\nEasy Apply baseline dosyaları byte-for-byte korunuyor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
