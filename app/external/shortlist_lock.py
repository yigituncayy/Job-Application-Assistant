from __future__ import annotations

import json
import os
import time
from pathlib import Path
from .. import obs


class ShortlistBusy(RuntimeError):
    pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return True


class ShortlistProcessLock:
    """Tiny cross-process lock for queue mutation/prefill/apply phases.

    Easy Apply never uses this lock.
    LinkedIn External and Shortlist Center share the same Shortlist account, so
    only one of them should change profile/prefill/approve/start the server bot
    at a time. Search and LinkedIn scanning can still happen concurrently.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        owner: str,
        timeout: float = 45.0,
        stale_after: float = 7200.0,
    ) -> None:
        self.path = Path(path)
        self.owner = owner
        self.timeout = timeout
        self.stale_after = stale_after
        self.acquired = False

    def _remove_if_stale(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            pid = int(raw.get("pid") or 0)
            created = float(raw.get("created") or 0)
        except Exception:
            pid, created = 0, 0
        age = max(0.0, time.time() - created) if created else self.stale_after + 1
        if (pid and not _pid_alive(pid)) or age > self.stale_after:
            try:
                self.path.unlink()
            except OSError as _obs_exc:
                obs.swallowed(_obs_exc, "_remove_if_stale")

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            self._remove_if_stale()
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                payload = json.dumps(
                    {"pid": os.getpid(), "owner": self.owner, "created": time.time()},
                    ensure_ascii=False,
                ).encode("utf-8")
                os.write(fd, payload)
                os.close(fd)
                self.acquired = True
                return
            except FileExistsError:
                if time.monotonic() >= deadline:
                    detail = ""
                    try:
                        detail = self.path.read_text(encoding="utf-8")
                    except OSError as _obs_exc:
                        obs.swallowed(_obs_exc, "acquire")
                    raise ShortlistBusy(
                        "Shortlist şu an başka bir proses tarafından kullanılıyor. "
                        f"Lock: {self.path}. {detail}"
                    )
                time.sleep(0.5)

    def release(self) -> None:
        if not self.acquired:
            return
        self.acquired = False
        try:
            self.path.unlink()
        except OSError as _obs_exc:
            obs.swallowed(_obs_exc, "release")

    def __enter__(self) -> "ShortlistProcessLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
