from __future__ import annotations

"""Process-isolated launcher.

Easy Apply, LinkedIn External and Shortlist Center are three independent Python
processes. A failure/import error in one does not contaminate the others.

Browser ownership:
- Easy Apply uses the legacy Easy profile/port from config.json.
- LinkedIn External uses a different Brave user-data-dir and CDP port from
  external_config.json.
- Shortlist Center does not need Brave at all.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _entry(entrypoint: str) -> Path:
    path = ROOT / entrypoint
    if not path.exists():
        raise FileNotFoundError(f"Entry point bulunamadı: {path}")
    return path


def _run(entrypoint: str) -> int:
    path = _entry(entrypoint)
    completed = subprocess.run(
        [sys.executable, str(path)],
        cwd=str(ROOT),
        check=False,
    )
    return int(completed.returncode)


def _spawn(entrypoint: str) -> subprocess.Popen:
    """Start a fully independent child process.

    On Windows each mode gets its own console window. This is intentional:
    Easy and External can run at the same time without sharing stdin/stdout.
    """
    path = _entry(entrypoint)
    creationflags = 0
    if os.name == "nt":
        creationflags = int(getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    return subprocess.Popen(
        [sys.executable, str(path)],
        cwd=str(ROOT),
        creationflags=creationflags,
    )


def _spawn_many(entries: list[str]) -> None:
    started = []
    for entry in entries:
        try:
            proc = _spawn(entry)
            started.append((entry, proc.pid))
        except Exception as exc:
            print(f"{entry} başlatılamadı: {type(exc).__name__}: {exc}")
    if started:
        print("\nAyrı prosesler başlatıldı:")
        for entry, pid in started:
            print(f"- {entry}  PID={pid}")
        print("Bu launcher açık kalabilir veya kapatılabilir.")


def main() -> int:
    while True:
        print("\n" + "=" * 64)
        print(" LinkedIn Apply Assistant — 3 Kol")
        print("=" * 64)
        print("[1] Easy Apply")
        print("[2] LinkedIn External  → Shortlist / Local ATS")
        print("[3] Shortlist AUTOPILOT → bul / filtrele / queue / prefill / approve / submit")
        print("[4] Easy + External'ı AYRI pencerelerde paralel başlat")
        print("[5] TÜM 3 KOLU paralel başlat (Shortlist Autopilot)")
        print("[6] Shortlist Manual Center / debug")
        print("[0] Çıkış")
        choice = input("\nSeçim: ").strip().casefold()

        if choice in {"1", "easy", "e"}:
            code = _run("easy_main.py")
            print(f"\nEasy Apply prosesi kapandı. Kod: {code}")
        elif choice in {"2", "external", "x"}:
            code = _run("external_main.py")
            print(f"\nExternal Apply prosesi kapandı. Kod: {code}")
        elif choice in {"3", "shortlist", "s", "auto"}:
            code = _run("shortlist_auto_main.py")
            print(f"\nShortlist Autopilot kapandı. Kod: {code}")
        elif choice == "4":
            _spawn_many(["easy_main.py", "external_main.py"])
        elif choice == "5":
            _spawn_many(["easy_main.py", "external_main.py", "shortlist_auto_main.py"])
        elif choice == "6":
            code = _run("shortlist_main.py")
            print(f"\nShortlist Manual Center kapandı. Kod: {code}")
        elif choice in {"0", "q", "quit", "exit", "ç", "cik", "çık"}:
            return 0
        else:
            print("Geçersiz seçim.")


if __name__ == "__main__":
    raise SystemExit(main())
