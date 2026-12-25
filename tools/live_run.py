"""Run one job through the full engine and WATCH it: stream the meaningful
lines live, stop the moment it starts looping.

    python tools/live_run.py <job_id> [<job_id> ...] [--keep-tab] [--quiet 90]

Why: a blind 15-minute run that loops for 12 of them wastes the time and tells
nothing the first loop line did not. This wrapper
  - refuses a job already sent (same posting / receipt mail / status);
  - runs tools/live_external_audit.py --unattended, full log to
    data/batch_retest/<id>.log;
  - prints only the lines that say what the engine DID (answers, skips,
    buttons, agent steps, loop/stuck, result), with the elapsed second;
  - kills the run on the first sign of a loop: "[LOOP]" / "aynı sayfa durumu",
    the same button a third time, the same field skipped twice, the page agent
    past 6 steps, or no meaningful line for --quiet seconds;
  - leaves the tab open on a kill (--keep-tab default on a kill) so the live
    page can be inspected right away; closes the job's tabs otherwise.
Ends with one line per job: id | status | verdict | last meaningful line.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")

SHOW = re.compile(
    r"✓ |^\s*! |alan atlandı|PAGE-AGENT\] adım|NEXT-STEP|SUBMIT-VERIFY|SONUÇ|Manuel müdahale|\[LOOP\]|STUCK|"
    r"HISTORY-TILE|TRUTH-RECORD|kod |doğrulama|adım \d+: http|starter FAST|SECURITY-HOLD|GÖZETİMSİZ|"
    r"Submit öncesi|Next öncesi|reddedildi|HARD-GATE|Traceback|Error:"
)
LOOP = re.compile(r"\[LOOP\]|aynı sayfa durumu|üçüncü kez|aynı engel 2 kez|ilerleme yok")


def already_sent(job_id: str) -> str:
    from app.external.database import ExternalDatabase
    db = ExternalDatabase.__new__(ExternalDatabase)
    db.conn = sqlite3.connect(str(ROOT / "data" / "external_apply.db"))
    db.conn.row_factory = sqlite3.Row
    row = db.get_job(job_id)
    if not row:
        return "not in DB"
    if str(row["status"]) in {"LOCAL_SUBMITTED", "CAPTCHA_PENDING", "ALREADY_APPLIED", "SHORTLIST_APPLIED"}:
        return str(row["status"])
    return db.submitted_elsewhere(job_id) or db.mail_receipt(row) or ""


def status_of(job_id: str) -> str:
    con = sqlite3.connect(str(ROOT / "data" / "external_apply.db"))
    row = con.execute("select status from external_jobs where linkedin_job_id=?", (job_id,)).fetchone()
    return str(row[0]) if row else "?"


def tab_urls() -> set[str] | None:
    """The ids of the open tabs; None when the browser did not answer."""
    import json
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:9331/json/list", timeout=8) as reply:
            return {t["id"] for t in json.load(reply) if t.get("type") == "page"}
    except Exception:  # noqa: BLE001
        return None


def close_new_tabs(before: set[str] | None) -> None:
    """Close the tabs this job opened, by id. By address, a tab waiting for the
    user's CAPTCHA was closed once its own address had changed (2026-12-25)."""
    import json
    import urllib.request
    if before is None:
        return
    try:
        with urllib.request.urlopen("http://127.0.0.1:9331/json/list", timeout=8) as reply:
            tabs = json.load(reply)
        for tab in tabs:
            if tab.get("type") == "page" and tab["id"] not in before \
                    and "linkedin.com" not in tab["url"] and tab["url"] != "about:blank":
                urllib.request.urlopen(f"http://127.0.0.1:9331/json/close/{tab['id']}", timeout=8).read()
    except Exception:  # noqa: BLE001
        pass


def run(job_id: str, quiet: float, keep_tab: bool) -> str:
    sent = already_sent(job_id)
    if sent:
        return f"{job_id} | SKIP | already sent: {sent}"
    out = ROOT / "data" / "batch_retest"
    out.mkdir(parents=True, exist_ok=True)
    log = (out / f"{job_id}.log").open("w", encoding="utf-8")
    before = tab_urls()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    if job_id.startswith("tab_"):
        env["EAA_OPEN_TABS_MODE"] = "1"  # a hand-opened tab: no title filter (mode 2)
    proc = subprocess.Popen(
        [PY, "-u", str(ROOT / "tools" / "live_external_audit.py"), job_id, "--unattended"],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        text=True, encoding="utf-8", errors="replace",
    )
    t0 = time.time()
    last = [time.time(), ""]
    verdict = ["finished"]
    counts: Counter[str] = Counter()
    agent_steps = [0]

    def kill(reason: str) -> None:
        if proc.poll() is None:
            verdict[0] = f"KILLED: {reason}"
            print(f"  [{int(time.time()-t0):4d}s] >>> STOP: {reason}", flush=True)
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)

    def watchdog() -> None:
        while proc.poll() is None:
            time.sleep(5)
            if time.time() - last[0] > quiet:
                kill(f"{int(quiet)}s without a meaningful line")

    threading.Thread(target=watchdog, daemon=True).start()
    for line in proc.stdout:  # type: ignore[union-attr]
        log.write(line)
        text = line.rstrip()
        if not SHOW.search(text) or "LIVE-" in text:
            continue
        last[0], last[1] = time.time(), text.strip()[:180]
        print(f"  [{int(time.time()-t0):4d}s] {text.strip()[:200]}", flush=True)
        if LOOP.search(text):
            kill("loop: " + text.strip()[:120])
        m = re.search(r"alan atlandı|! (.{0,60})", text)
        if m:
            counts[text.strip()[:70]] += 1
            if counts[text.strip()[:70]] >= (4 if "CV" in m.group(0) + text or "Resume" in text else 2):
                kill("same field skipped twice: " + text.strip()[:100])
        if "HARD-GATE" in text and "yeniden doğrulatıldı" not in text:
            counts["hard-gate"] += 1
            if counts["hard-gate"] >= 2:
                kill("submit gate blocked twice: " + text.strip()[:100])
        if "PAGE-AGENT] adım" in text:
            agent_steps[0] += 1
            if agent_steps[0] > 6:
                kill("page agent past 6 steps")
    proc.wait()
    log.close()
    # A job that stopped without sending keeps its tab for inspection.
    if (verdict[0] == "finished" and status_of(job_id) in {"LOCAL_SUBMITTED", "ALREADY_APPLIED", "LOCAL_SKIPPED"}) or not keep_tab:
        close_new_tabs(before)
    return f"{job_id} | {status_of(job_id)} | {verdict[0]} | {last[1]}"


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("job_ids", nargs="+")
    ap.add_argument("--quiet", type=float, default=120.0)
    ap.add_argument("--close-on-kill", action="store_true")
    args = ap.parse_args()
    results = []
    for job_id in args.job_ids:
        print(f"=== {job_id}", flush=True)
        results.append(run(job_id, args.quiet, keep_tab=not args.close_on_kill))
        print(results[-1], flush=True)
    print("=== DONE", flush=True)
    for r in results:
        print(r, flush=True)


if __name__ == "__main__":
    main()
