"""Unattended mode (Gözetimsiz mod): a run nobody is watching.

The operator starts it, sets the LinkedIn filters, presses ENTER once and
leaves. From then on nothing waits for a person, and nothing is allowed to
spin: every job ends within its budget with ONE recorded outcome, and the
report says which jobs went through and what stopped the others.

Three layers, each catching what the one above cannot:

* ``Guard`` (main thread, cooperative): reads the run's own obs events and
  measures PROGRESS, not attempts -- a new answer written, a new page, an
  upload, a submit. The same answer written again, a page seen again, an
  A->B->A->B walk are not progress. No progress for ``stall_seconds``, the
  same write more than ``same_write_limit`` times, or the job past its wall
  budget -> the job is abandoned at the engine's next cancellation poll
  (``UnattendedAbort``, a ``HotSkip``: no ``except Exception`` swallows it).
* ``Watchdog`` (thread): the main thread beats on every event and every
  cancellation poll. A sync Playwright call that never returns stops the
  beats; the watchdog then closes the job's tabs over the DevTools HTTP
  endpoint (the blocked call raises at once) and, if the process is still
  frozen, writes the report and exits with ``EXIT_HUNG``.
* ``supervise`` (parent process): restarts the run after a hang or a crash,
  on the same LinkedIn results page; jobs already handled are known to the
  database and to this run's ``jobs.jsonl``.

Output: ``data/unattended/<run>/jobs.jsonl`` (one line per job),
``report.md`` (rewritten every ``report_interval_minutes`` and at the end),
``summary.json``. ``python tools/logs.py unattended`` prints the latest.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from .. import obs
from . import interrupted
from .local_engine.exceptions import HotSkip
from .loop_trace import LoopTrace

#: A job past its budget keeps going while it still progressed this recently,
#: up to this multiple of the budget (``Guard._verdict``).
_LATE_NOVELTY = 75.0
_CEILING_FACTOR = 2.2
#: The child exits with this when the watchdog had to give up on a frozen call.
EXIT_HUNG = 75
#: The menu process hands the run to the supervisor with this.
EXIT_HANDOFF = 86

DEFAULTS: dict[str, Any] = {
    "job_budget_seconds": 420,
    "stall_seconds": 180,
    "same_write_limit": 6,
    "field_budget_seconds": 60,
    "ai_calls_per_job": 60,
    "ai_seconds_per_job": 240,
    "heartbeat_timeout_seconds": 180,
    "idle_heartbeat_timeout_seconds": 300,
    "hang_exit_seconds": 120,
    "email_verification_wait_seconds": 150,
    "max_open_captcha_tabs": 40,
    "max_open_tabs": 12,
    "consecutive_failure_limit": 5,
    # Two failures on one site, then the site rests the night (user,
    # 2026-11-18: Convergint failed four times in one evening, McElhanney,
    # Bombardier, Thumbtack twice each -- "it loops between applications").
    "ats_cooldown_failures": 2,
    "ats_cooldown_minutes": 720,
    "max_hours": 0,
    "max_jobs": 0,
    "report_interval_minutes": 30,
    "keep_awake": True,
    "keep_display_on": True,
    "min_free_disk_mb": 500,
    "max_restarts": 0,  # 0 = forever
}

OUTCOMES = (
    "SUBMITTED", "CAPTCHA_PENDING", "UNCONFIRMED", "EMAIL_ONLY", "NO_APPLY_BUTTON",
    "INCOMPLETE", "ACCOUNT_WALL", "TIMEOUT", "LOOP", "HUNG", "ERROR", "SKIPPED",
)

#: Mode 1 (the operator is at the machine): records, the report and the loop
#: limits, nothing that only makes sense alone -- no exit on a hang (the
#: frozen call is still broken), no ATS cool-down, no session stop.
ATTENDED: dict[str, Any] = {
    "job_budget_seconds": 0,
    "stall_seconds": 300,
    "same_write_limit": 8,
    "field_budget_seconds": 90,
    "ai_calls_per_job": 0,
    "ai_seconds_per_job": 0,
    "hang_exit_seconds": 0,
    "ats_cooldown_failures": 0,
    "consecutive_failure_limit": 0,
    "max_hours": 0,
    "max_jobs": 0,
    "max_open_captcha_tabs": 50,
    "max_open_tabs": 0,
}

#: Lines that say nothing about where a job is (per-call DOM timings).
_TAIL_SKIP = ("dom.", "exception.swallowed", "ai.call", "field.timing")
#: Outcomes that are the infrastructure's, not the form's: a run of them with
#: one signature means the browser, the network or LinkedIn is gone.
_INFRA_OUTCOMES = {"ERROR", "HUNG"}
_ABRUPT = {"TIMEOUT", "LOOP", "HUNG", "ERROR"}

_ACCOUNT_RX = re.compile(r"account|login|log in|sign[ _-]?(in|up)|password|register|anmeld|konto|hesap", re.I)


class UnattendedAbort(HotSkip):
    """Leave the current job now; ``kind`` is its outcome (LOOP/TIMEOUT/HUNG)."""

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(f"{kind}: {reason}")
        self.kind = kind
        self.reason = reason


class LoopBreak(BaseException):
    """Leave the step that repeats itself, not the job.

    A BaseException so no field recovery swallows it: the job loop hands the
    live page to the page agent, then reads it anew (``local_fallback``).
    """


class UnattendedStop(KeyboardInterrupt):
    """End the whole run cleanly (limit reached, or the session is broken)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def settings(config: dict[str, Any], *, attended: bool = False) -> dict[str, Any]:
    out = dict(DEFAULTS)
    out.update(dict(dict(config.get("external") or {}).get("unattended") or {}))
    if attended:
        out.update(ATTENDED)
        out.update(dict(dict(config.get("external") or {}).get("attended_guard") or {}))
    return out


def apply_overrides(config: dict[str, Any]) -> dict[str, Any]:
    """The run-time config of an unattended run: nothing waits for a person."""
    cfg = json.loads(json.dumps(config))
    s = settings(cfg)
    local = cfg.setdefault("local_fallback", {})
    local["review_before_submit"] = False
    local["timing_trace"] = False
    local["captcha_policy"] = "leave_open"
    local["captcha_wait_seconds"] = 0
    # The guard owns the job budget (TIMEOUT); the legacy one is its backstop.
    local["job_time_budget_seconds"] = int(float(s["job_budget_seconds"] or 0) * _CEILING_FACTOR) + 360
    local["manual_idle_rounds_before_skip"] = 2
    local["manual_security_wait_seconds"] = int(s["email_verification_wait_seconds"])
    budget = cfg.setdefault("ai", {}).setdefault("budget", {})
    if int(s["ai_calls_per_job"] or 0) > 0:
        budget["max_ai_calls_per_job"] = int(s["ai_calls_per_job"])
    ext = cfg.setdefault("external", {})
    ext["continuous_until_stopped"] = True
    return cfg


def error_signature(outcome: str, text: str) -> str:
    """Same failure, same signature: ids, numbers, URLs and quoted values go."""
    t = str(text or "").casefold()
    t = re.sub(r"debug:.*$", "", t)
    t = re.sub(r"https?://\S+", "<url>", t)
    t = re.sub(r"[a-z]:\\\S+", "<path>", t)
    t = re.sub(r"\"[^\"]{0,120}\"|'[^']{0,120}'", "<q>", t)
    t = re.sub(r"\be\d+\b", "<f>", t)
    t = re.sub(r"\d+", "#", t)
    t = re.sub(r"\s+", " ", t).strip(" .:-")
    return f"{outcome}: {t[:150]}" if t else outcome


def _norm(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())[:160]


class _Job:
    def __init__(self, job_id: str, row: Any) -> None:
        def col(name: str) -> str:
            try:
                return str(row[name] or "")
            except Exception:  # noqa: BLE001
                return ""
        self.job_id = job_id
        self.title = col("title")
        self.company = col("company")
        self.location = col("location")
        self.url = col("final_url") or col("external_url")
        self.linkedin_url = col("linkedin_url")
        self.ats = col("ats") or "unknown"
        self.started = time.monotonic()
        self.started_wall = time.time()
        self.novelty_at = self.started
        self.trace = LoopTrace(self.started)
        self.writes: Counter = Counter()
        self.seen: set[tuple] = set()
        self.forms: Counter = Counter()
        self.last_step = ""
        self.last_url = self.url
        self.submit_attempted = False
        self.debug_path = ""
        self.screenshot = ""
        self.checkpoint = ""
        self.checkpoints: list[str] = []
        self.tail: list[str] = []
        self.events: Counter = Counter()
        self.run_id = ""
        self.filter_drift = 0
        self.abort: tuple[str, str] | None = None
        self.baseline_targets: set[str] = set()
        self.ai_blocked = False


class Guard:
    """Per-run state of an unattended run. One instance, module-global."""

    def __init__(self, config: dict[str, Any], run_dir: Path, *, cdp_endpoint: str = "",
                 attended: bool = False) -> None:
        self.attended = attended
        self.s = settings(config, attended=attended)
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_file = self.run_dir / "jobs.jsonl"
        self.state_file = self.run_dir / "state.json"
        self.cdp_endpoint = cdp_endpoint.rstrip("/")
        self.started = time.time()
        self.lock = threading.RLock()
        self.job: _Job | None = None
        self.last_beat = time.monotonic()
        self.paused = False
        self.pending_abort: tuple[str, str] | None = None
        self.stop_reason = ""
        self.records: list[dict[str, Any]] = self._load_records()
        self.attempted: set[str] = {str(r.get("job_id")) for r in self.records}
        self.consecutive: tuple[str, int] = ("", 0)
        self.recovered_signatures: set[str] = set()
        self.ats_fail: Counter = Counter()
        self.ats_cool_until: dict[str, float] = {}
        self.captcha_tabs: list[dict[str, Any]] = []
        self._watchdog: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_report = time.monotonic()
        self._hang_since = 0.0
        self.on_hang: Callable[[], None] | None = None
        self.cancel_event: threading.Event | None = None
        #: Where the scanner is; a restarted child returns to this page.
        self.resume_url_provider: Callable[[], str] | None = None
        self.state = self._load_state()

    # -- persistence ---------------------------------------------------------
    def _load_records(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            for line in self.jobs_file.read_text(encoding="utf-8").splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            pass
        return out

    def _load_state(self) -> dict[str, Any]:
        try:
            return dict(json.loads(self.state_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return {}

    def save_state(self, **values: Any) -> None:
        with self.lock:
            self.state.update(values)
            try:
                tmp = self.state_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(self.state_file)
            except OSError as exc:
                obs.swallowed(exc, "unattended.save_state")

    # -- heartbeat and progress ---------------------------------------------
    def beat(self) -> None:
        self.last_beat = time.monotonic()
        self._hang_since = 0.0

    _stack_logged_at = -1.0

    def _log_main_stack(self, silent: int) -> None:
        try:
            import traceback

            frame = sys._current_frames().get(threading.main_thread().ident)
            if frame is None:
                return
            stack = traceback.extract_stack(frame)
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__))).casefold()
            ours = [f for f in stack if os.path.abspath(f.filename).casefold().startswith(root)]
            if not ours:
                # Playwright's sync API parks the engine's own code in a
                # greenlet while the main thread waits in the event loop
                # ("windows_events.py _poll"): the useful stack is in there.
                try:
                    import gc

                    import greenlet

                    for obj in gc.get_objects():
                        if isinstance(obj, greenlet.greenlet) and obj.gr_frame is not None:
                            cand = traceback.extract_stack(obj.gr_frame)
                            mine = [f for f in cand if os.path.abspath(f.filename).casefold().startswith(root)]
                            if len(mine) > len(ours):
                                stack, ours = cand, mine
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "unattended.stall_stack.greenlet")
            where = ours[-1] if ours else stack[-1]
            short = f"{os.path.basename(where.filename)}:{where.lineno} {where.name}"
            chain = " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(ours[-6:]))
            obs.event("unattended.stall_stack", level="WARNING", silent_s=silent, where=short,
                      stack=chain[:1500], innermost=f"{os.path.basename(stack[-1].filename)}:{stack[-1].lineno} {stack[-1].name}")
            limit = int(self.s["heartbeat_timeout_seconds"] if self.job is not None else self.s["idle_heartbeat_timeout_seconds"])
            print(f"\n[GÖZETİMSİZ] {silent} sn yanıt yok; bekleniyor (takıldığı yer: {short}). "
                  f"{limit} sn'de kendiliğinden kurtarılır, pencereyi kapatma.")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "unattended.stall_stack")

    # -- the connection -------------------------------------------------------
    #: THE WI-FI DROPPED, THE FORM DID NOT FAIL. 2026-12-12: the adapter lost
    #: the router for 1-3 minutes five times in an hour; a code mail "never
    #: came", a finished form was refused ("not working right now") and a
    #: country list never loaded. The watchdog notices, the main thread waits
    #: at its next poll and the time offline is taken off every clock.
    offline = False
    offline_total = 0.0

    @staticmethod
    def _online() -> bool:
        for host in ("1.1.1.1", "8.8.8.8"):
            try:
                with socket.create_connection((host, 443), timeout=3):
                    return True
            except OSError:
                continue
        return False

    def _watch_connection(self, gap: float) -> bool:
        """Watchdog tick: True while there is no internet."""
        if self._online():
            if self.offline:
                self.offline = False
                print("\n[NETWORK] bağlantı geri geldi; ilan kaldığı yerden sürüyor.")
                obs.event("unattended.online_again", total_s=int(self.offline_total))
            return False
        job = self.job
        if not self.offline:
            # One failed probe is not an outage.
            self.offline = not self._stop.wait(2) and not self._online()
            if not self.offline:
                return False
            print("\n[NETWORK] internet bağlantısı koptu; geri gelene kadar bekleniyor (ilan süresi durduruldu).")
            obs.event("unattended.offline", level="WARNING", in_job=job is not None)
        self.offline_total += gap
        if job is not None:
            job.started += gap
            job.offline_s = getattr(job, "offline_s", 0.0) + gap
            job.novelty_at = time.monotonic()
        self.beat()
        return True

    def _wait_while_offline(self) -> None:
        """Main thread: touch nothing until the connection is back (15 min at most)."""
        from ..browser import idle_sleep

        end = time.monotonic() + 900
        while self.offline and time.monotonic() < end:
            idle_sleep(2)
        idle_sleep(3)

    def touch(self, *, budget: bool = True) -> None:
        """New evidence from outside the engine (a manual pause): start over."""
        self.beat()
        job = self.job
        if job is not None:
            job.novelty_at = time.monotonic()
            job.trace.restart(job.novelty_at)
            if budget:
                job.started = time.monotonic()

    def _novel(self, key: tuple) -> None:
        job = self.job
        if job is None:
            return
        if key not in job.seen:
            job.seen.add(key)
            job.novelty_at = time.monotonic()

    def listener(self, record: dict[str, Any]) -> None:
        """obs listener: every record of the main thread is a heartbeat."""
        if threading.current_thread() is not threading.main_thread():
            return
        self.beat()
        job = self.job
        if job is None:
            return
        name = str(record.get("event") or "")
        self._remember(job, name, record)
        if name == "field.filled":
            key = (_norm(record.get("label")), _norm(record.get("answer")))
            job.writes[key] += 1
        job.trace.note(record, time.monotonic(), count=(
            min(job.writes[key], max(1, int(record.get("rows") or 0))) if name == "field.filled" else 1))
        if name == "field.filled":
            # The same answer in the next ROW is progress (medmix: 30 skill
            # rows); in the same box it is not.
            self._novel(("w",) + key + (min(job.writes[key], max(1, int(record.get("rows") or 0))),))
            limit = int(self.s["same_write_limit"] or 0)
            if limit:
                # One answer per row that stood on the page before the first
                # write (medmix: 23 skill rows) is not a repeat.
                limit = max(limit, int(record.get("rows") or 0) + 2)
            if limit and job.writes[key] > limit and job.abort is None:
                job.abort = ("LOOP", f"aynı cevap {job.writes[key]} kez yazıldı: {key[0][:60]} = {key[1][:60]}")
        elif name == "form.detected":
            url = str(record.get("url") or "")
            if url:
                job.last_url = url
            labels = tuple(sorted(_norm(f.get("label") if isinstance(f, dict) else f)
                                  for f in (record.get("fields") or [])))[:80]
            fp = (url.split("?")[0], record.get("unanswered_count"), labels)
            job.forms[fp] += 1
            self._novel(("f",) + fp)
        elif name.startswith("workday.") and name.endswith("_filled"):
            # Workday's own step handlers (My Information / My Experience)
            # never emit form.detected, so a moving Workday form earned no
            # time and Leidos/Accenture died at 300 s on the last step.
            fp = (name, None, (str(job.last_url).split("?")[0],))
            job.forms[fp] += 1
            self._novel(("f",) + fp)
        elif name == "apply.submit_attempted":
            job.submit_attempted = True
            interrupted.submit_pressed(job.job_id)
            self._novel(("submit", job.last_url))
        elif name == "apply.verify_by_email":
            # The engine is reading the inbox (≤120 s) for the link that
            # completes a SENT application (Praca.pl, onlyfy). The stall clock
            # killed both mid-wait and they ended UNCONFIRMED.
            job.novelty_at = time.monotonic() + 130
        elif name == "apply.verification_hold":
            # A bounded wait of the engine's own is not a stall: Wesco's was
            # cut 34 s into its 150 (2026-12-12).
            job.novelty_at = time.monotonic() + min(300.0, float(record.get("seconds") or 150))
        elif name.startswith(("file.", "history.", "workday.", "account.", "entry.", "smartrecruiters.")) \
                or name in {"field.committed_by_advance", "form.lazy_region_loaded", "form.late_mount"}:
            # Workday's row writes carry a selector and a value, no label: keyed
            # by name alone only the first counted, and Airbus' second language
            # row (new selector, new value) died as a stall at 332 s (2026-11-11).
            self._novel((name, _norm(record.get("label") or record.get("slot") or record.get("url") or ""),
                         _norm(record.get("selector") or ""), _norm(record.get("wanted") or record.get("language") or "")))
        elif name == "console":
            msg = str(record.get("msg") or "")
            if "GÖZETİMSİZ" in msg:
                return
            m = re.search(r"(?:Debug|Kanıt|debug_bundle)[:=]\s*(\S.+)$", msg)
            if m:
                job.debug_path = m.group(1).strip()[:300]
            if re.search(r"\badım \d+\b|\bstep \d+\b", msg, re.I):
                job.last_step = msg.strip()[:200]
                # The step NUMBER is not progress: viewjobs.com.au bounced
                # between two listings ("generic adım 9/10/11/12") and every
                # new number reset the stall clock (2026-10-25).
                self._novel(("step", _norm(re.sub(r"\b(adım|step)\s+\d+\b", r"\1", msg, flags=re.I))))

    @staticmethod
    def _remember(job: _Job, name: str, record: dict[str, Any]) -> None:
        """The job's last moments, kept in its record: troubleshooting without the run log."""
        job.events[name] += 1
        if not job.run_id and record.get("run_id"):
            job.run_id = f"data/logs/{record.get('engine') or 'external'}/{record.get('run_id')}.jsonl"
        if name.startswith(_TAIL_SKIP):
            return
        if name == "console":
            text = str(record.get("msg") or "").strip()
            if not text or text.startswith("[PERF]"):
                return
        else:
            fields = {k: v for k, v in record.items()
                      if k not in {"ts", "time", "level", "event", "engine", "run_id", "job_id", "ats", "fields"}}
            text = f"{name} {json.dumps(fields, ensure_ascii=False, default=str)[:220]}"
            if name == "linkedin.filter_drift":
                job.filter_drift += 1
        job.tail.append(f"{str(record.get('time') or '')[11:19]} {text[:240]}")
        if len(job.tail) > 30:
            del job.tail[:-30]

    def check(self, *, paused: bool = False, breakable: bool = False) -> None:
        """Main-thread poll: raise UnattendedAbort when the job stopped moving.

        ``breakable``: an adapter is running, so a loop can be left for the
        page agent first (``LoopBreak``); the job is dropped only when it
        loops again after that.
        """
        self.beat()
        job = self.job
        if job is None:
            return
        if paused:
            job.novelty_at = time.monotonic()
            job.trace.restart(job.novelty_at)
            return
        if self.offline and not (self.pending_abort or job.abort):
            self._wait_while_offline()
        verdict = self.pending_abort or job.abort or self._verdict(job)
        self._ai_budget(job)
        if breakable and self.pending_abort is None and (verdict is None or verdict[0] == "LOOP"):
            why = verdict[1] if verdict else job.trace.looping(time.monotonic())
            if why:
                if job.trace.breaks < job.trace.allowed:
                    self._break_loop(job, why)
                verdict = ("LOOP", f"{job.trace.breaks} kez döngüden çıkarıldı, yine döndü; {why}")
        if verdict is not None:
            self.pending_abort = None
            job.abort = verdict
            obs.event("unattended.abort", level="WARNING", kind=verdict[0], reason=verdict[1][:300])
            print(f"\n[GÖZETİMSİZ] {verdict[0]}: {verdict[1]} — ilan bırakılıyor.")
            raise UnattendedAbort(*verdict)

    def _break_loop(self, job: _Job, why: str) -> None:
        """Out of the repeating step; the counters that spotted it start again."""
        now = time.monotonic()
        job.trace.breaks += 1
        job.trace.restart(now)
        job.novelty_at = now
        job.writes.clear()
        job.abort = None
        obs.event("unattended.loop_break", level="WARNING", number=job.trace.breaks, reason=why[:400])
        print(f"\n[LOOP-BREAK] {job.trace.breaks}. döngü kırıldı: {why}")
        raise LoopBreak(why)

    def _verdict(self, job: _Job) -> tuple[str, str] | None:
        now = time.monotonic()
        budget = float(self.s["job_budget_seconds"] or 0)
        stall = float(self.s["stall_seconds"] or 0)
        # A FORM THAT KEEPS MOVING EARNS TIME. Workday/SuccessFactors/Amazon
        # applications run 7-10 steps; 9 of them died at 300 s mid-form in one
        # night while every step was progressing. Each new step beyond the
        # third adds 40 s, at most 300 s more.
        if budget:
            budget += min(300.0, 40.0 * max(0, len({(k[0], k[2]) for k in job.forms}) - 3))
        # PAST THE BUDGET, A FORM STILL MOVING IS NOT CUT (2026-10-25). Nordea
        # (8 pages, 61 answers) died at 420 s four nights running, Supermicro
        # at 89 answers: the step count above did not grow on a single-URL
        # form. Beyond the budget the job lives while something new happened
        # in the last ``_LATE_NOVELTY`` seconds, up to ``_CEILING_FACTOR`` x.
        if budget and now - job.started > budget:
            ceiling = max(budget, float(self.s["job_budget_seconds"] or 0) * _CEILING_FACTOR)
            if now - job.started <= ceiling and now - job.novelty_at <= _LATE_NOVELTY:
                return None
            return ("TIMEOUT", f"ilan {int(now - job.started)} sn bütçesini aştı")
        if stall and now - job.novelty_at > stall:
            return ("LOOP", f"{int(now - job.novelty_at)} sn boyunca ilerleme yok "
                            f"(yeni cevap/sayfa/yükleme yok); son adım: {job.last_step[:90] or '-'}")
        return None

    def _ai_budget(self, job: _Job) -> None:
        if job.ai_blocked:
            return
        from .local_engine.ai.session_health import block_ai_for_job, job_ai_usage
        calls, seconds, _ = job_ai_usage()
        max_calls = int(self.s["ai_calls_per_job"] or 0)
        max_seconds = float(self.s["ai_seconds_per_job"] or 0)
        if (max_calls and calls >= max_calls) or (max_seconds and seconds >= max_seconds):
            job.ai_blocked = True
            block_ai_for_job(f"job budget: {calls} calls / {int(seconds)} s")
            obs.event("unattended.ai_budget", level="WARNING", calls=calls, seconds=int(seconds))
            print(f"[GÖZETİMSİZ] AI bütçesi doldu ({calls} çağrı / {int(seconds)} sn); bu ilanda AI kapalı.")

    # -- job lifecycle -------------------------------------------------------
    def should_skip(self, job_id: str, ats_key: str) -> str:
        if str(job_id) in self.attempted:
            # An operator re-queue (data/external_runtime/operator_jobs.json)
            # is a deliberate second try after a fix; the run's memory of the
            # first try outlives a restart and refused it (2026-12-17).
            from .local_fallback import _operator_job
            if not _operator_job(job_id):
                return "bu çalışmada zaten denendi"
        until = self.ats_cool_until.get(ats_key, 0.0)
        if until > time.time():
            return f"{ats_key} geçici bekletmede ({int((until - time.time()) / 60)} dk)"
        return ""

    def limits_reached(self) -> str:
        max_hours = float(self.s["max_hours"] or 0)
        if max_hours and time.time() - self.started >= max_hours * 3600:
            return f"süre sınırı ({max_hours:g} saat) doldu"
        max_jobs = int(self.s["max_jobs"] or 0)
        if max_jobs and len(self.records) >= max_jobs:
            return f"ilan sınırı ({max_jobs}) doldu"
        if self.stop_reason:
            return self.stop_reason
        return ""

    def job_started(self, job_id: str, row: Any) -> None:
        from .local_engine.ai.session_health import reset_job_ai
        reset_job_ai()
        job = _Job(str(job_id), row)
        job.baseline_targets = self._target_ids()
        with self.lock:
            self.job = job
            self.pending_abort = None
        self.beat()

    def note_checkpoint(self, code: str, message: str) -> None:
        if self.job is not None:
            self.job.checkpoint = f"{code}: {message}"[:300]
            self.job.checkpoints.append(str(code))

    def job_finished(self, status: str, message: str, *, debug_path: str = "",
                     screenshot: str = "", page_url: str = "") -> dict[str, Any] | None:
        from .local_engine.ai.session_health import reset_job_ai
        with self.lock:
            job, self.job = self.job, None
        if job is None:
            reset_job_ai()
            return None
        outcome = self._outcome(job, status, message)
        detail = (job.abort[1] if job.abort else "") or message or job.checkpoint
        from .local_engine.ai.session_health import job_ai_usage
        ai_calls, ai_seconds, _ = job_ai_usage()
        top = job.writes.most_common(1)
        record = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job.started_wall)),
            "job_id": job.job_id,
            "company": job.company,
            "title": job.title,
            "location": job.location,
            "url": page_url or job.last_url or job.url,
            "linkedin_url": job.linkedin_url,
            "ats": job.ats,
            "outcome": outcome,
            "db_status": status,
            # the budget clock is moved by granted time; the report says real time
            "seconds": int(time.time() - job.started_wall),
            "signature": "" if outcome == "SUBMITTED" else error_signature(outcome, detail),
            "detail": str(detail or "")[:400],
            "last_step": job.last_step,
            "submit_attempted": job.submit_attempted,
            "debug": debug_path or job.debug_path,
            "screenshot": screenshot,
            # -- troubleshooting evidence --
            "checkpoints": job.checkpoints[-8:],
            "answers_written": sum(job.writes.values()),
            "distinct_answers": len(job.writes),
            "most_repeated": f"{top[0][0][0][:60]} = {top[0][0][1][:60]} ×{top[0][1]}" if top else "",
            "pages_seen": len(job.forms),
            "ai_calls": ai_calls,
            "ai_seconds": int(ai_seconds),
            "filter_drift": job.filter_drift,
            "events": dict(job.events.most_common(12)),
            "run_log": job.run_id,
            "trace_cmd": f"python tools/logs.py job {job.job_id}",
            "tail": list(job.tail),
        }
        with self.lock:
            self.records.append(record)
            self.attempted.add(job.job_id)
            try:
                with self.jobs_file.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as exc:
                obs.swallowed(exc, "unattended.jobs_file")
        reset_job_ai()
        self._account(record)
        if self.resume_url_provider is not None:
            try:
                url = str(self.resume_url_provider() or "")
                if url:
                    self.save_state(resume_url=url)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "unattended.resume_url")
        obs.event("unattended.job", **{k: v for k, v in record.items() if k not in {"detail", "tail"}})
        print(f"[GÖZETİMSİZ] {outcome} ({record['seconds']} sn) — {job.company} / {job.title}"
              + (f" — {record['signature'][:120]}" if record["signature"] else ""))
        return record

    def _outcome(self, job: _Job, status: str, message: str) -> str:
        status = str(status or "")
        if status == "LOCAL_SUBMITTED":
            return "SUBMITTED"
        if status == "CAPTCHA_PENDING":
            return "CAPTCHA_PENDING"
        if status == "LOCAL_UNCONFIRMED":
            return "UNCONFIRMED"
        if job.abort is not None:
            return job.abort[0]
        if str(message).startswith("Email application only"):
            return "EMAIL_ONLY"
        if status == "LOCAL_MANUAL_REQUIRED" and job.checkpoint.startswith("application_entry_not_found"):
            return "NO_APPLY_BUTTON"
        if "aynı engel" in str(message) or job.checkpoint.startswith(("action_loop", "page_loop", "step_loop")):
            return "LOOP"
        if status == "LOCAL_TIMEOUT":
            return "TIMEOUT"
        if status == "LOCAL_MANUAL_REQUIRED":
            text = f"{job.checkpoint} {message}"
            return "ACCOUNT_WALL" if _ACCOUNT_RX.search(text) else "INCOMPLETE"
        if status in {"LOCAL_FAILED", "LOCAL_UNREACHABLE", "LOCAL_IN_PROGRESS"}:
            return "ERROR"
        return "SKIPPED"

    def _account(self, record: dict[str, Any]) -> None:
        outcome, signature = record["outcome"], record["signature"]
        ats_key = ats_key_of(record["ats"], record["url"])
        if outcome in {"SUBMITTED", "CAPTCHA_PENDING"}:
            self.ats_fail[ats_key] = 0
        elif outcome not in {"SKIPPED", "EMAIL_ONLY"}:
            self.ats_fail[ats_key] += 1
            limit = int(self.s["ats_cooldown_failures"] or 0)
            if limit and ats_key and self.ats_fail[ats_key] >= limit:
                minutes = float(self.s["ats_cooldown_minutes"] or 0)
                self.ats_cool_until[ats_key] = time.time() + minutes * 60
                self.ats_fail[ats_key] = 0
                print(f"[GÖZETİMSİZ] {ats_key}: art arda {limit} başarısız; {minutes:g} dk bekletiliyor.")
                obs.event("unattended.ats_cooldown", level="WARNING", ats=ats_key, minutes=minutes)
        if outcome in _INFRA_OUTCOMES:
            prev, n = self.consecutive
            self.consecutive = (signature, n + 1 if signature == prev else 1)
        elif outcome not in {"SKIPPED", "EMAIL_ONLY"}:
            self.consecutive = ("", 0)

    def session_verdict(self) -> tuple[str, str]:
        """('', '') | ('recover', sig) | ('stop', sig) after a run of one infra failure."""
        sig, n = self.consecutive
        limit = int(self.s["consecutive_failure_limit"] or 0)
        if not sig or not limit or n < limit:
            return "", ""
        self.consecutive = ("", 0)
        if sig in self.recovered_signatures:
            return "stop", sig
        self.recovered_signatures.add(sig)
        return "recover", sig

    # -- CAPTCHA tabs --------------------------------------------------------
    def keep_captcha_tab(self, job_id: str, url: str, page: Any, *, account: bool = False) -> Any:
        """Remember a tab left for the person; return the oldest one to close."""
        self.captcha_tabs.append({"job_id": job_id, "url": url, "page": page, "open": True, "account": account})
        # The page it was left on, on disk: a restarted run must not close it.
        try:
            from pathlib import Path as _P
            store = _P(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
            known = json.loads(store.read_text(encoding="utf-8")) if store.exists() else {}
            current = str(getattr(page, "url", "") or url or "")
            known[str(job_id)] = current
            store.write_text(json.dumps(known, ensure_ascii=False, indent=0), encoding="utf-8")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "keep_captcha_tab.persist")
        open_tabs = [t for t in self.captcha_tabs if t["open"]]
        if len(open_tabs) <= int(self.s["max_open_captcha_tabs"] or 0):
            return None
        oldest = open_tabs[0]
        oldest["open"] = False
        print(f"[GÖZETİMSİZ] açık CAPTCHA sekmesi sınırı; en eskisi kapatılıyor (URL raporda): {oldest['url'][:100]}")
        return oldest.get("page")

    # -- DevTools HTTP (no persistent client) --------------------------------
    def _targets(self) -> list[dict[str, Any]]:
        if not self.cdp_endpoint:
            return []
        try:
            with urllib.request.urlopen(f"{self.cdp_endpoint}/json/list", timeout=3) as resp:
                return [t for t in json.loads(resp.read().decode("utf-8")) if t.get("type") == "page"]
        except Exception:  # noqa: BLE001
            return []

    def _target_ids(self) -> set[str]:
        return {str(t.get("id")) for t in self._targets()}

    def close_job_targets(self) -> int:
        """Close the tabs this job opened: a frozen call on them raises."""
        job = self.job
        if job is None:
            return 0
        closed = 0
        for target in self._targets():
            tid = str(target.get("id"))
            if tid in job.baseline_targets or "linkedin.com/" in str(target.get("url") or ""):
                continue
            try:
                with urllib.request.urlopen(f"{self.cdp_endpoint}/json/close/{tid}", timeout=3):
                    closed += 1
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "unattended.close_target")
        return closed

    # -- watchdog ------------------------------------------------------------
    def start(self, *, cancel_event: threading.Event | None = None) -> None:
        obs.add_listener(self.listener)
        self.cancel_event = cancel_event
        if self.s.get("keep_awake"):
            keep_awake(bool(self.s.get("keep_display_on")))
        self._watchdog = threading.Thread(target=self._watch, name="unattended-watchdog", daemon=True)
        self._watchdog.start()

    def stop(self) -> None:
        self._stop.set()
        obs.remove_listener(self.listener)
        self.write_report(final=True)
        if self.s.get("keep_awake"):
            keep_awake(False, release=True)

    def _watch(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(5):
            # THE COMPUTER SLEPT, NOTHING HUNG. Six sleeps on 2026-11-19 (lid /
            # power button: "Sleep Reason: Button or Lid"): the 5 s tick came
            # back 85 min late, the run read it as a hang and restarted. A
            # sleep is reported for what it is and the job's clocks restart.
            now = time.monotonic()
            gap, last = now - last, now
            if gap > 60:
                minutes = int(gap // 60)
                print(f"\n[GÖZETİMSİZ] bilgisayar ~{minutes} dk uykudaydı (kapak/güç düğmesi); "
                      "program bu sürede çalışamaz. Kaldığı yerden devam ediliyor.")
                obs.event("unattended.system_slept", level="WARNING", minutes=minutes)
                self.touch(budget=True)
                continue
            try:
                if self._watch_connection(gap):
                    continue
                self._watch_once()
            except Exception as exc:  # noqa: BLE001 - the watchdog never dies
                obs.swallowed(exc, "unattended.watchdog")

    def _watch_once(self) -> None:
        now = time.monotonic()
        if now - self._last_report >= float(self.s["report_interval_minutes"] or 30) * 60:
            self._last_report = now
            self.write_report()
        if self.paused:
            self.beat()
            return
        job = self.job
        if job is not None and job.abort is None and self.pending_abort is None:
            # The main thread may be alive but inside one long wait (a model
            # cascade timing out route by route) that never polls the guard:
            # the verdict is posted here and the shared cancel event ends the
            # wait, so the next poll raises it.
            verdict = self._verdict(job)
            if verdict is not None:
                self.pending_abort = verdict
                if self.cancel_event is not None:
                    self.cancel_event.set()
            self._ai_budget(job)
        limit = float(self.s["heartbeat_timeout_seconds"] if job is not None
                      else self.s["idle_heartbeat_timeout_seconds"])
        silent = now - self.last_beat
        # WHERE IT IS STUCK, WRITTEN BEFORE ANYONE CLOSES THE WINDOW (user,
        # 2026-11-18: "the program froze" -- the log stopped at a Workday step
        # and nothing said which call held it). After a minute of silence the
        # main thread's stack goes to the log and the screen, once per stall.
        if silent >= 60 and self._stack_logged_at != self.last_beat:
            self._stack_logged_at = self.last_beat
            self._log_main_stack(int(silent))
        if silent < limit:
            return
        if not self._hang_since:
            self._hang_since = now
            reason = f"ana iş parçacığı {int(silent)} sn yanıt vermiyor (asılı çağrı)"
            obs.event("unattended.hung", level="ERROR", silent_s=int(silent), in_job=job is not None)
            print(f"\n[GÖZETİMSİZ] HUNG: {reason}; ilanın sekmeleri kapatılıyor.")
            if job is not None:
                self.pending_abort = ("HUNG", reason)
                job.abort = ("HUNG", reason)
                if self.cancel_event is not None:
                    self.cancel_event.set()
                self.close_job_targets()
            if self.on_hang is not None:
                self.on_hang()
            return
        if float(self.s["hang_exit_seconds"] or 0) <= 0:
            return
        if now - self._hang_since >= float(self.s["hang_exit_seconds"]):
            print("\n[GÖZETİMSİZ] süreç kurtarılamadı; rapor yazılıp yeniden başlatılıyor.")
            if job is not None:
                self.job_finished("LOCAL_FAILED", job.abort[1] if job.abort else "hung")
            self.write_report()
            obs.event("unattended.exit_hung", level="ERROR")
            try:
                obs.shutdown()
            finally:
                os._exit(EXIT_HUNG)

    # -- report --------------------------------------------------------------
    def write_report(self, *, final: bool = False) -> Path | None:
        with self.lock:
            records = list(self.records)
            captcha = [dict(t, page=None) for t in self.captcha_tabs]
        try:
            text = render_report(records, started=self.started, final=final,
                                 captcha_tabs=captcha, stop_reason=self.stop_reason,
                                 restarts=int(self.state.get("restarts", 0) or 0))
            path = self.run_dir / "report.md"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            # THE MORNING LIST. Every form left complete at a CAPTCHA, one
            # clickable page (data/captcha_panel.html), kept current all night.
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location(
                    "captcha_panel", Path(__file__).resolve().parents[2] / "tools" / "captcha_panel.py")
                if spec and spec.loader:
                    panel = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(panel)
                    panel.write_panel()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "unattended.captcha_panel")
            summary = Counter(r.get("outcome") for r in records)
            (self.run_dir / "summary.json").write_text(json.dumps({
                "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started)),
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "final": final, "jobs": len(records), "outcomes": dict(summary),
                "stop_reason": self.stop_reason,
            }, ensure_ascii=False, indent=1), encoding="utf-8")
            return path
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "unattended.report")
            return None

    # -- machine health ------------------------------------------------------
    def disk_ok(self) -> bool:
        try:
            free_mb = shutil.disk_usage(self.run_dir).free / 1_048_576
        except OSError:
            return True
        return free_mb >= float(self.s["min_free_disk_mb"] or 0)


def ats_key_of(ats: str, url: str) -> str:
    """The SITE a cool-down holds back, never an ATS family.

    "custom" / "generic" name every unrecognised site at once: three failures
    on three different employers put the whole run on hold and every later
    advert was skipped (2026-10-14). One tenant failing says nothing about
    another tenant of the same ATS either."""
    m = re.match(r"https?://([^/]+)(/[^?#]*)?", str(url or ""))
    if not m:
        return str(ats or "").casefold() or "unknown"
    host = m.group(1).casefold()
    # A SHARED BOARD names the employer in the path: two failures at one
    # SmartRecruiters company must not hold back every other company there.
    # SuccessFactors data centres (career5.successfactors.eu) serve hundreds of
    # employers; without "company=" the address names none of them.
    if re.search(r"(?:^|\.)(?:successfactors\.(?:com|eu)|sapsf\.(?:com|eu|cn))$", host):
        tenant = re.search(r"(?i)[?&](?:career_)?company=([^&#]+)", str(url or ""))
        return f"{host}/{tenant.group(1).casefold()}" if tenant else ""
    if host in _SHARED_BOARDS:
        first = next((seg for seg in (m.group(2) or "").split("/") if seg), "")
        return f"{host}/{first.casefold()}" if first else host
    return host


_SHARED_BOARDS = frozenset({
    "jobs.smartrecruiters.com", "careers.smartrecruiters.com", "jobs.ashbyhq.com",
    "boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io",
    "jobs.lever.co", "jobs.eu.lever.co", "apply.workable.com", "ats.rippling.com",
    "join.com", "jobs.jobvite.com", "emp.jobylon.com",
})


def render_report(records: list[dict[str, Any]], *, started: float, final: bool,
                  captcha_tabs: list[dict[str, Any]], stop_reason: str = "", restarts: int = 0) -> str:
    counts = Counter(r.get("outcome") for r in records)
    hours = (time.time() - started) / 3600
    lines = [
        f"# Gözetimsiz çalışma raporu {'(SON)' if final else '(ara)'}",
        "",
        f"- Başlangıç: {time.strftime('%Y-%m-%d %H:%M', time.localtime(started))}"
        f" — güncelleme: {time.strftime('%Y-%m-%d %H:%M')} ({hours:.1f} saat)",
        f"- İlan: {len(records)} — " + ", ".join(f"{k} {counts[k]}" for k in OUTCOMES if counts.get(k)),
    ]
    if restarts:
        lines.append(f"- Süreç yeniden başlatıldı: {restarts} kez")
    if stop_reason:
        lines.append(f"- Durma nedeni: {stop_reason}")
    sent = [r for r in records if r.get("outcome") == "SUBMITTED"]
    if sent:
        lines += ["", "## Gönderilenler", ""]
        lines += [f"- {r.get('company')} — {r.get('title')} ({r.get('seconds')} sn) {r.get('url')}" for r in sent]
    pending = [r for r in records if r.get("outcome") == "CAPTCHA_PENDING"]
    if pending:
        open_ids = {t["job_id"] for t in captcha_tabs if t.get("open")}
        lines += ["", "## CAPTCHA bekleyenler (tikle + gönder)", ""]
        lines += [f"- {r.get('company')} — {r.get('title')} — "
                  f"{'sekme açık' if r.get('job_id') in open_ids else 'sekme kapalı'} — {r.get('url')}"
                  for r in pending]
    unconfirmed = [r for r in records if r.get("outcome") == "UNCONFIRMED"]
    if unconfirmed:
        lines += ["", "## Gönderim belirsiz (tekrar başvurulmadı; elle kontrol et)", ""]
        lines += [f"- {r.get('company')} — {r.get('title')} — {r.get('url')}" for r in unconfirmed]
    mail = [r for r in records if r.get("outcome") == "EMAIL_ONLY"]
    if mail:
        lines += ["", "## Yalnız e-postayla başvuru kabul edenler", "",
                  "Taslaklar (CV + ilana özel ön yazı): `.venv/Scripts/python.exe tools/email_apply.py`; "
                  "tek tek onaylayıp göndermek için `--send`.", ""]
        lines += [f"- {r.get('company')} — {r.get('title')} — "
                  f"{str(r.get('detail') or '').replace('Email application only: ', '')} — {r.get('url')}" for r in mail]
    failures = [r for r in records if r.get("outcome") not in {"SUBMITTED", "CAPTCHA_PENDING", "SKIPPED", "EMAIL_ONLY"}]
    if failures:
        by_sig: dict[str, list[dict[str, Any]]] = {}
        for r in failures:
            by_sig.setdefault(str(r.get("signature") or r.get("outcome")), []).append(r)
        lines += ["", "## En sık hatalar (imza → ilanlar)", ""]
        for sig, rows in sorted(by_sig.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"### {len(rows)}× {sig}")
            for r in rows[:5]:
                extra = f" — debug: {r['debug']}" if r.get("debug") else ""
                lines.append(f"- {r.get('company')} — {r.get('title')} [{r.get('ats')}] "
                             f"son adım: {str(r.get('last_step') or '-')[:80]} — {r.get('url')}{extra}")
                lines.append(f"  - iz: `{r.get('trace_cmd', '')}` · cevap {r.get('distinct_answers', '?')}"
                             f"/{r.get('answers_written', '?')} · sayfa {r.get('pages_seen', '?')}"
                             f" · AI {r.get('ai_calls', '?')} çağrı {r.get('ai_seconds', '?')} sn"
                             + (f" · en çok tekrar: {r['most_repeated']}" if r.get("most_repeated") else ""))
                tail = [t for t in (r.get("tail") or [])][-4:]
                for t in tail:
                    lines.append(f"    - {t[:200]}")
            if len(rows) > 5:
                lines.append(f"- … +{len(rows) - 5} ilan")
            lines.append("")
    skipped = [r for r in records if r.get("outcome") == "SKIPPED"]
    if skipped:
        reasons = Counter(error_signature("SKIPPED", r.get("detail") or "") for r in skipped)
        lines += ["", "## Atlananlar", ""]
        lines += [f"- {n}× {sig}" for sig, n in reasons.most_common(15)]
    lines += ["", "Ham kayıt: jobs.jsonl (ilan başı tek satır). Sorgu: `python tools/logs.py unattended`", ""]
    return "\n".join(lines)


def keep_awake(display: bool, *, release: bool = False) -> None:
    """Hold Windows awake (and the screen on) for the run's lifetime."""
    if os.name != "nt":
        return
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
    flags = ES_CONTINUOUS if release else ES_CONTINUOUS | ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if display else 0)
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "unattended.keep_awake")


_CURRENT: Guard | None = None


def current() -> Guard | None:
    return _CURRENT


def install(guard: Guard | None) -> None:
    global _CURRENT
    _CURRENT = guard


def offline_seconds() -> float:
    """Seconds this run has spent without internet (no clock may count them)."""
    return _CURRENT.offline_total if _CURRENT is not None else 0.0


def beat() -> None:
    if _CURRENT is not None:
        _CURRENT.beat()


def new_run_dir(project_root: Path, suffix: str = "") -> Path:
    name = time.strftime("%Y%m%d_%H%M%S") + (f"_{suffix}" if suffix else "")
    path = Path(project_root) / "data" / "unattended" / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _kill_automation_browser(config: dict[str, Any]) -> bool:
    """Close the Brave that serves this run's debug port (never another)."""
    port = int(dict(config.get("browser", {}) or {}).get("remote_debugging_port") or 0)
    if not port or os.name != "nt":
        return False
    flag = f"--remote-debugging-port={port}"
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"name='brave.exe'\" | "
             "ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)`t$($_.CommandLine)\" }"],
            capture_output=True, text=True, timeout=60,
        ).stdout
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "unattended.kill_browser.list")
        return False
    roots = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and flag in parts[2] and "--type=" not in parts[2]:
            roots.append(parts[0])
    for pid in roots:
        try:
            subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "unattended.kill_browser.kill")
    if roots:
        time.sleep(5)
    return bool(roots)


# -- supervisor (parent process) ---------------------------------------------
def supervise(project_root: Path, run_dir: Path, config: dict[str, Any]) -> int:
    """Run the unattended child until it finishes; restart it after a hang or crash."""
    s = settings(config)
    state_file = Path(run_dir) / "state.json"
    restarts = 0
    quick_failures = 0
    script = Path(project_root) / "external_main.py"
    print(f"\n[GÖZETİMSİZ] çalışma klasörü: {run_dir}")
    print("[GÖZETİMSİZ] Ctrl+C: ilan içindeyse o ilanı atlar; ilan dışındaysa çalışmayı bitirir. P: duraklat.")

    def _ignore(_signum: int, _frame: Any) -> None:
        pass

    import signal
    previous = signal.signal(signal.SIGINT, _ignore)
    try:
        while True:
            started = time.monotonic()
            proc = subprocess.Popen([sys.executable, str(script), "--unattended-child", str(run_dir)],
                                    cwd=str(project_root))
            code = proc.wait()
            if code in (0, 130):
                break
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = {}
            reason = str(state.get("stop_reason") or "")
            # Only the operator (Ctrl+C) or a full disk ends the run; any
            # other stop is a broken session the next child starts over.
            if reason and ("kullanıcı" in reason or "disk" in reason):
                break
            state.pop("stop_reason", None)
            # A restart asked for (new code) is no crash: two of them closed the
            # automation browser with a filled form in it (2026-12-26).
            asked = Path(project_root) / "data" / "external_runtime" / "planned_restart"
            planned = asked.exists() and time.time() - asked.stat().st_mtime < 120
            asked.unlink(missing_ok=True)
            # Nor does it use up the crash limit: twenty updates ended a healthy
            # run (2026-12-26).
            restarts += 0 if planned else 1
            quick = time.monotonic() - started < 300 and not planned
            quick_failures = quick_failures + 1 if quick else 0
            state["restarts"] = restarts
            try:
                state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass
            limit = int(s["max_restarts"] or 0)
            if limit and restarts > limit:
                print(f"[GÖZETİMSİZ] {restarts - 1} yeniden başlatmadan sonra duruyor (çıkış kodu {code}).")
                break
            # THE NIGHT DOES NOT END ON A FROZEN BROWSER. 2026-11-10: Brave
            # stopped answering CDP (connect_over_cdp timed out), every child
            # died in 30 s and the run ended after 20 restarts at 11:12. Two
            # quick deaths in a row: the automation browser (its own debug
            # port, never the operator's Brave) is closed and opened fresh.
            if quick_failures >= 2:
                if _kill_automation_browser(config):
                    print("[GÖZETİMSİZ] tarayıcı art arda yanıt vermedi; otomasyon tarayıcısı kapatılıp yeniden açılacak.")
                    obs.event("unattended.browser_killed", level="WARNING", restarts=restarts)
            wait = 10 if not quick else min(600, 60 * max(1, quick_failures))
            print(f"\n[GÖZETİMSİZ] alt süreç {code} koduyla bitti{(' (' + reason[:80] + ')') if reason else ''}; "
                  f"{wait} sn sonra yeniden başlatılıyor ({restarts}).")
            time.sleep(wait)
    finally:
        signal.signal(signal.SIGINT, previous)
    report = Path(run_dir) / "report.md"
    if report.exists():
        print(f"\n[GÖZETİMSİZ] rapor: {report}")
    return 0
