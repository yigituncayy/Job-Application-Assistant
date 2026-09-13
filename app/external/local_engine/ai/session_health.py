"""Known 429s: disable a model for this process, persist only its reset time."""
from __future__ import annotations
import json
import time
import threading
from pathlib import Path

_STATE_FILE = Path(__file__).resolve().parents[4] / "data" / "provider_rate_limits.json"
_lock = threading.RLock()
_disabled: set[str] = set()
_resets: dict[str, float] = {}
_loaded = False


def _key(model) -> str:
    origin = str(model.base_url or "").strip().rstrip("/").casefold()
    group = str(model.rate_limit_group or model.model or model.name).strip().casefold()
    return f"{origin}|{group}" if origin else group


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        rows = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        for key, until in rows.items():
            if isinstance(until, (int, float)) and until > time.time():
                _resets[key] = until
                _disabled.add(key)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def rate_limited_for_run(model) -> bool:
    if model is None:
        return False
    with _lock:
        _load()
        return _key(model) in _disabled


def remember_rate_limit(model, seconds: float) -> None:
    with _lock:
        _load()
        key = _key(model)
        _disabled.add(key)
        _resets[key] = max(_resets.get(key, 0), time.time() + max(1, seconds))
        try:
            _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            temp = _STATE_FILE.with_suffix(".tmp")
            temp.write_text(json.dumps(_resets), encoding="utf-8")
            temp.replace(_STATE_FILE)
        except OSError:
            pass  # In-memory suppression still works when persistence fails.
