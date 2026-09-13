from __future__ import annotations

"""Durable JSONL sink: one file per run, line-flushed, self-limiting.

Design constraints, all learned from this project:

* **One file per process run.**  ``main.py`` spawns Easy, External and
  Shortlist as three independent processes.  A shared rotating handler would
  fight over the same file lock on Windows and silently drop records, so each
  run owns its own file and rotation becomes a retention sweep instead.
* **Flush every line.**  Runs end by crashing or by the user closing the
  console far more often than they end cleanly.  A buffered log loses exactly
  the tail that explains the failure.
* **Bounded.**  ``data/`` already accumulated 447 MB of debug artifacts that
  nobody prunes.  A byte budget per run plus an age/size sweep at startup
  keeps this layer from repeating that.
* **Never raises.**  Every public entry point swallows its own errors.  The
  process must not die because logging failed.
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .encoding import safe_text

#: Stop writing routine records past this size; errors still get through.
DEFAULT_MAX_RUN_BYTES = 64 * 1024 * 1024
#: Delete run files older than this during the startup sweep.
DEFAULT_RETENTION_DAYS = 21
#: Hard ceiling for the whole log directory, oldest files evicted first.
DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024


class JsonlSink:
    def __init__(
        self,
        path: Path,
        *,
        max_run_bytes: int = DEFAULT_MAX_RUN_BYTES,
    ) -> None:
        self.path = path
        self.max_run_bytes = max_run_bytes
        # RLock: Python runs a signal handler on the main thread between two
        # bytecodes, possibly while that thread is inside write() below. The
        # HOT-SKIP handler prints, the print is logged, and with a plain Lock
        # the process froze for good on Ctrl+C -- no HOT-SKIP line, no more
        # output, the operator closed the window. Measured: 6 of 6 hangs.
        self._lock = threading.RLock()
        self._handle = None
        self._written = 0
        self._budget_notice_sent = False
        self.dropped = 0
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = path.open("a", encoding="utf-8", errors="replace", newline="\n")
        except Exception:
            self._handle = None

    def write(self, record: dict[str, Any], *, force: bool = False) -> None:
        """Append one record. ``force`` bypasses the byte budget (errors)."""
        if self._handle is None:
            return
        try:
            line = json.dumps(record, ensure_ascii=False, default=safe_text)
        except Exception:
            try:
                line = json.dumps(
                    {"ts": record.get("ts"), "level": "ERROR", "event": "log.serialize_failed"},
                    ensure_ascii=False,
                )
            except Exception:
                return

        with self._lock:
            if self._handle is None:
                return
            over_budget = self._written >= self.max_run_bytes
            if over_budget and not force:
                self.dropped += 1
                if not self._budget_notice_sent:
                    self._budget_notice_sent = True
                    self._raw_write(
                        json.dumps(
                            {
                                "ts": time.time(),
                                "level": "WARNING",
                                "event": "log.budget_exhausted",
                                "max_run_bytes": self.max_run_bytes,
                            },
                            ensure_ascii=False,
                        )
                    )
                return
            self._raw_write(line)

    def _raw_write(self, line: str) -> None:
        try:
            self._handle.write(line + "\n")
            self._handle.flush()
            self._written += len(line) + 1
        except Exception:
            try:
                self._handle.close()
            except Exception:
                pass
            self._handle = None

    def close(self) -> None:
        with self._lock:
            handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.flush()
                handle.close()
            except Exception:
                pass


def sweep(
    root: Path,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, int]:
    """Prune old/oversized run files. Returns a summary; never raises."""
    removed = 0
    freed = 0
    try:
        if not root.exists():
            return {"removed": 0, "freed_bytes": 0, "kept": 0}
        files = []
        for path in root.rglob("*.jsonl"):
            try:
                files.append((path.stat().st_mtime, path.stat().st_size, path))
            except Exception:
                continue

        cutoff = time.time() - retention_days * 86400
        survivors = []
        for mtime, size, path in files:
            if mtime < cutoff:
                try:
                    path.unlink()
                    removed += 1
                    freed += size
                    continue
                except Exception:
                    pass
            survivors.append((mtime, size, path))

        survivors.sort()  # oldest first
        total = sum(size for _, size, _ in survivors)
        index = 0
        while total > max_total_bytes and index < len(survivors) - 1:
            _, size, path = survivors[index]
            try:
                path.unlink()
                removed += 1
                freed += size
                total -= size
            except Exception:
                pass
            index += 1
        return {"removed": removed, "freed_bytes": freed, "kept": len(survivors) - index}
    except Exception:
        return {"removed": removed, "freed_bytes": freed, "kept": 0}
