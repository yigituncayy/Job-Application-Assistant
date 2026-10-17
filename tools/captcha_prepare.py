"""Fill the CAPTCHA-waiting applications again and leave each one open at its CAPTCHA.

    python tools/captcha_prepare.py              the newest 10
    python tools/captcha_prepare.py --limit 25
    python tools/captcha_prepare.py --ids 4479... 4480...

For every job still CAPTCHA_PENDING the full engine runs in mode-3 behaviour
(captcha_policy=leave_open): the form is filled to the end and the tab is left
open at the CAPTCHA, so only the tick and Send remain. A job whose CAPTCHA does
not appear this time is simply sent. The tabs are kept across runs (the job's
page is recorded in data/captcha_tabs.json). The program itself must not be
running at the same time (one CDP client).
"""
from __future__ import annotations

import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "external_apply.db"
PY = ROOT / ".venv" / "Scripts" / "python.exe"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--ids", nargs="*", default=[])
    args = parser.parse_args()
    if args.ids:
        ids = [str(i) for i in args.ids]
    else:
        con = sqlite3.connect(DB)
        ids = [str(r[0]) for r in con.execute(
            "select linkedin_job_id from external_jobs where status='CAPTCHA_PENDING' "
            "order by updated_at desc limit ?", (max(1, args.limit),)
        )]
        con.close()
    print(f"{len(ids)} ilan hazırlanacak (form doldurulup CAPTCHA'da açık bırakılır).")
    ready = sent = other = 0
    for job_id in ids:
        proc = subprocess.run(
            [str(PY), str(ROOT / "tools" / "live_external_audit.py"), job_id, "--unattended"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        out = proc.stdout + proc.stderr
        if "LIVE-RESULT] True" in out:
            sent += 1
            verdict = "GÖNDERİLDİ (CAPTCHA çıkmadı)"
        elif "SECURITY-HOLD" in out or "CAPTCHA + gönder sende" in out or "captcha" in out.casefold():
            ready += 1
            verdict = "HAZIR — sekmede CAPTCHA'yı işaretle, gönder"
        else:
            other += 1
            last = [line for line in out.splitlines() if "Manuel müdahale" in line or "STUCK" in line]
            verdict = "takıldı: " + (last[-1][:100] if last else "?")
        print(f"  {job_id}: {verdict}", flush=True)
    print(f"Bitti: {ready} hazır sekme, {sent} gönderildi, {other} takıldı.")
    try:
        subprocess.run([str(PY), str(ROOT / "tools" / "captcha_panel.py"), "--no-open"], cwd=ROOT)
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
