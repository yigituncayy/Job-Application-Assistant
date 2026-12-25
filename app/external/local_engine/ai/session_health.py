"""Known 429s: disable a model for this process, persist only its reset time.

Two ways a route leaves the run:

* ``remember_rate_limit`` -- a real 429 (or an exhausted quota) seen while
  working. The reset time is persisted so the next process starts without it
  until the provider's own clock says otherwise.
* ``startup_health_check`` -- one tiny question to every configured route when
  the program starts. A route that is already out of its organisation's daily
  tokens, has a dead key, or names a retired model is taken out BEFORE the
  first form, instead of costing a round of 429s on the first fields of the
  run while the cascade discovers it one refusal at a time.

Every cascade (external form agent, field answers, audits, Easy Apply) asks
``rate_limited_for_run`` before calling a route and ``Provider.complete``
refuses one too, so a route switched off here is skipped everywhere and the
next healthy route in the same order answers instead.
"""
from __future__ import annotations
import hashlib
import json
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Iterable

_STATE_FILE = Path(__file__).resolve().parents[4] / "data" / "provider_rate_limits.json"
_lock = threading.RLock()
_disabled: set[str] = set()
_resets: dict[str, float] = {}
#: Routes switched off for this process only (dead key, retired model): the
#: reason is not a clock, so nothing is persisted for them.
_dead: dict[str, str] = {}
_loaded = False
_startup_checked = False


#: THE CHECK IS REMEMBERED (user, 2026-12-02: "doing it over and over"). It ran
#: in the parent and in the child of every start, asking providers that had
#: been dead for weeks. A result is reused until it expires; a changed model
#: id, endpoint or API key is a new entry and is asked at once.
_CACHE_FILE = _STATE_FILE.with_name("ai_health_cache.json")
_CACHE_SECONDS = {"ok": 12 * 3600.0, "transient": 2 * 3600.0, "dead": 72 * 3600.0}
#: Rotations caused by a remembered result are not news.
_quiet = False


def _cache_id(model) -> str:
    # A short hash of the key, never the key: a replaced key is a new question.
    secret = hashlib.sha256(str(getattr(model, "api_key", "") or "").encode("utf-8")).hexdigest()[:10]
    return f"{_key(model)}|{model.model}|{secret}"


def _read_cache() -> dict[str, dict[str, Any]]:
    try:
        rows = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        return {k: v for k, v in rows.items() if isinstance(v, dict) and float(v.get("until") or 0) > time.time()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _write_cache(rows: dict[str, dict[str, Any]]) -> None:
    try:
        merged = {**_read_cache(), **rows}
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = _CACHE_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
        temp.replace(_CACHE_FILE)
    except OSError:
        pass  # Without the file the next start simply asks again.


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


#: Unattended mode's per-job AI cutoff: while set, every route reads as
#: limited, so the cascades stop asking and the form goes on without a model.
_job_block = ""
#: Completed provider calls of the current job: (count, seconds).
_job_calls = [0, 0.0]


def block_ai_for_job(reason: str) -> None:
    global _job_block
    _job_block = str(reason or "job ai budget")[:160]


def reset_job_ai() -> None:
    global _job_block
    _job_block = ""
    _job_calls[0], _job_calls[1] = 0, 0.0


def note_call(seconds: float) -> None:
    # The job's calls run on the main thread; the background route probes
    # (startup_health_check) are the run's, not the job's.
    if threading.current_thread() is not threading.main_thread():
        return
    _job_calls[0] += 1
    _job_calls[1] += max(0.0, float(seconds or 0.0))


def job_ai_usage() -> tuple[int, float, str]:
    return int(_job_calls[0]), float(_job_calls[1]), _job_block


def _is_out(key: str) -> bool:
    """Out now. A limit ENDS at its reset: 2026-10-17 every Gemini model took
    a per-minute 429 in the startup probe (900 s default reset) and stayed
    off for the whole 2.5 h run, with the cascade answering
    PROVIDER_UNAVAILABLE 269 times. Caller holds _lock."""
    if key in _dead:
        return True
    if key in _disabled:
        if _resets.get(key, 0) > time.time():
            return True
        _disabled.discard(key)
        _resets.pop(key, None)
    return False


def _rotate_model(model) -> bool:
    """Move ``model`` to a same-key fallback that is not out. Caller holds _lock.

    The bucket is the model: when the group names the model (Gemini: the id
    itself; independent routes: "<prefix>:<id>") it follows the new id.
    """
    fallbacks = tuple(getattr(model, "fallback_models", ()) or ())
    if not fallbacks:
        return False
    current = str(model.model or "")
    group = str(model.rate_limit_group or "")
    # ModelConfig has slots: the primary is remembered here, per config object.
    original = _primaries.setdefault(id(model), current)
    candidates = [original, *fallbacks]
    for candidate in candidates:
        if candidate == current:
            continue
        new_group = group[: -len(current)] + candidate if group.endswith(current) else candidate
        probe_key = f"{str(model.base_url or '').strip().rstrip('/').casefold()}|{new_group.strip().casefold()}"
        if _is_out(probe_key):
            continue
        try:
            object.__setattr__(model, "model", candidate)
            object.__setattr__(model, "rate_limit_group", new_group)
        except Exception:  # noqa: BLE001 - an immutable config cannot rotate
            return False
        _rotations.append((current, candidate))
        if not _quiet:
            print(f"[AI-HEALTH] {current} kotada/kapalı; aynı anahtarla {candidate} modeline geçildi", flush=True)
        return True
    return False


_rotations: list[tuple[str, str]] = []
_primaries: dict[int, str] = {}


def rate_limited_for_run(model) -> bool:
    if model is None:
        return False
    if _job_block:
        return True
    with _lock:
        _load()
        key = _key(model)
        if _is_out(key):
            # Another model on the same key may still have quota.
            return not _rotate_model(model)
        # Back to the primary as soon as its own limit has passed: the
        # fallbacks are spares, ordered weakest last.
        primary = _primaries.get(id(model), "")
        if primary and primary != str(model.model or ""):
            group = str(model.rate_limit_group or "")
            current = str(model.model or "")
            new_group = group[: -len(current)] + primary if group.endswith(current) else primary
            origin = str(model.base_url or "").strip().rstrip("/").casefold()
            if not _is_out(f"{origin}|{new_group.strip().casefold()}"):
                try:
                    object.__setattr__(model, "model", primary)
                    object.__setattr__(model, "rate_limit_group", new_group)
                except Exception:  # noqa: BLE001
                    pass
        return False


#: 429s that come back soon after the last one ended. A per-day quota on a
#: rolling window (Groq "tokens per day") answers each 429 with a short
#: Retry-After (98 s): 2026-11-12 qwen3.8 was asked 48 more times after 07:51
#: and refused every time. A repeat within the window doubles the wait.
_LIMIT_REPEAT_WINDOW = 2700.0
_LIMIT_BASE_SECONDS = 300.0
_MAX_COOLDOWN_SECONDS = 14400.0
_limit_strikes: dict[str, int] = {}
_limit_last: dict[str, float] = {}


def remember_rate_limit(model, seconds: float) -> None:
    with _lock:
        _load()
        key = _key(model)
        now = time.time()
        last = _limit_last.get(key, 0.0)
        if last and now - last <= _LIMIT_REPEAT_WINDOW + max(0.0, _resets.get(key, 0) - last):
            strikes = _limit_strikes.get(key, 0) + 1
            _limit_strikes[key] = strikes
            escalated = min(_MAX_COOLDOWN_SECONDS, _LIMIT_BASE_SECONDS * (2 ** strikes))
            if escalated > seconds:
                seconds = escalated
                print(f"[AI-HEALTH] {getattr(model, 'name', key)} ({getattr(model, 'model', '')}) {strikes + 1}. kez 429; {int(seconds // 60)} dk kapalı", flush=True)
        else:
            _limit_strikes[key] = 0
        _limit_last[key] = now
        _disabled.add(key)
        _resets[key] = max(_resets.get(key, 0), time.time() + max(1, seconds))
        try:
            _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            temp = _STATE_FILE.with_suffix(".tmp")
            temp.write_text(json.dumps(_resets), encoding="utf-8")
            temp.replace(_STATE_FILE)
        except OSError:
            pass  # In-memory suppression still works when persistence fails.


#: Malformed replies in a row, per route. A route that answers every call with
#: an unparseable body (nvidia: 36 of 99 supervisor calls, 2026-10-16) is
#: asked again on every page and each time costs a timeout; three in a row
#: take it out for the rest of the run.
_INVALID_STREAK_LIMIT = 3
_invalid_streak: dict[str, int] = {}
_INVALID_COOLDOWN_SECONDS = 1200.0
#: Cooldowns a route has already served this run. Each next one doubles and
#: a reopened route goes out on its first failure: gemini_lite timed out 20
#: times in 131 minutes (6 cycles x 3), about 7 minutes of 20 s waits.
_cooldowns_served: dict[str, int] = {}
#: Failures among the last calls, per route. Timeouts that alternate with
#: answers never make a streak: 2026-11-12 OVH gpt-oss-120b timed out 28 of
#: 200 calls (20 s each) and was never paused. 4 of the last 10 is enough.
_RECENT_WINDOW = 10
_RECENT_FAILURE_LIMIT = 4
_recent: dict[str, list[bool]] = {}


#: How the route's last call went: 0 quick answer, 1 slow answer, 2 no answer.
_last_rank: dict[str, int] = {}
_rank_seen: dict[str, float] = {}
#: Slower than this is behind every quicker route for the next question.
_SLOW_ANSWER_SECONDS = 9.0


#: The last ranks, kept an hour for the next process: every start asked the
#: routes that had just timed out first again (1,800 s in one day, 2026-12-25).
_RANK_FILE = _STATE_FILE.with_name("ai_route_ranks.json")
_RANK_SECONDS = 3600.0
_ranks_loaded = False


def _load_ranks() -> None:
    global _ranks_loaded
    if _ranks_loaded:
        return
    _ranks_loaded = True
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    try:
        rows = json.loads(_RANK_FILE.read_text(encoding="utf-8"))
        for key, (rank, seen) in rows.items():
            if time.time() - float(seen) < _RANK_SECONDS:
                _last_rank.setdefault(key, int(rank))
                _rank_seen.setdefault(key, float(seen))
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _save_ranks() -> None:
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    try:
        temp = _RANK_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps({k: [r, _rank_seen.get(k, 0)] for k, r in _last_rank.items()}), encoding="utf-8")
        temp.replace(_RANK_FILE)
    except OSError:
        pass  # only the order of the next start depends on it


def by_health(roles, model_for) -> list:
    """Same roles, the ones whose last call was slow or failed moved back.

    The written order is for a healthy day. With Groq out of tokens every
    question walked nvidia_b (16 s, no answer), zai (17-20 s) and openrouter
    (25 s) in that order, each time, before Cohere (3 s): 71 s for one
    "Willing to relocate" box (2026-12-20, MDA Space).
    """
    with _lock:
        _load_ranks()

    def rank(role) -> int:
        try:
            model = model_for(role)
            return _last_rank.get(_key(model), 0) if model is not None else 0
        except Exception:  # noqa: BLE001 - order is a preference, never a gate
            return 0
    return sorted(roles, key=rank)


def pause_route(model, seconds: float, reason: str) -> None:
    """The provider said this model cannot run now: out at once, for a while."""
    if model is None:
        return
    with _lock:
        key = _key(model)
        already = _is_out(key)
        _disabled.add(key)
        _resets[key] = max(_resets.get(key, 0), time.time() + max(1.0, seconds))
        if not already:
            print(f"[AI-HEALTH] {getattr(model, 'name', key)} ({getattr(model, 'model', '')}) {reason}; {int(seconds // 60)} dk kapalı", flush=True)


def note_route_outcome(model, *, ok: bool, seconds: float = 0.0) -> None:
    if model is None:
        return
    with _lock:
        key = _key(model)
        _load_ranks()
        _last_rank[key] = 2 if not ok else 1 if seconds > _SLOW_ANSWER_SECONDS else 0
        _rank_seen[key] = time.time()
        _save_ranks()
        recent = _recent.setdefault(key, [])
        recent.append(ok)
        del recent[:-_RECENT_WINDOW]
        if ok:
            _invalid_streak.pop(key, None)
            _limit_strikes.pop(key, None)
            return
        _invalid_streak[key] = _invalid_streak.get(key, 0) + 1
        served = _cooldowns_served.get(key, 0)
        limit = _INVALID_STREAK_LIMIT if served == 0 else 1
        # A failure that took the whole wait costs more than a quick refusal.
        if seconds >= 15.0:
            limit = min(limit, 2)
        failing = recent.count(False) >= _RECENT_FAILURE_LIMIT
        if (_invalid_streak[key] >= limit or failing) and not _is_out(key):
            # Out for a while, not for the run: a slow hour at the provider
            # is weather (nvidia timed out all morning, answered after).
            _invalid_streak.pop(key, None)
            _recent.pop(key, None)
            _disabled.add(key)
            _cooldowns_served[key] = served + 1
            _resets[key] = max(_resets.get(key, 0), time.time() + min(_MAX_COOLDOWN_SECONDS, _INVALID_COOLDOWN_SECONDS * (2 ** served)))
            # The next separately metered model on the same key takes over
            # (rate_limited_for_run rotates into fallback_models).
            print(f"[AI-HEALTH] {getattr(model, 'name', key)} ({getattr(model, 'model', '')}) {limit} bozuk cevap/zaman aşımı; {int(min(_MAX_COOLDOWN_SECONDS, _INVALID_COOLDOWN_SECONDS * 2 ** served) // 60)} dk kapalı, yedek modele geçilecek", flush=True)


def disable_for_run(model, reason: str) -> None:
    """Take a route out of this process.

    A model the provider says is GONE is also remembered for the next starts:
    ModelScope's withdrawn Qwen was asked again (4 s) in every new process.
    """
    with _lock:
        _dead[_key(model)] = str(reason or "unusable")[:160]
        if str(reason or "").startswith("model gone"):
            _write_cache({_cache_id(model): {
                "state": "dead", "detail": str(reason)[:160], "until": time.time() + 3 * 86400,
            }})


#: A rate limit with no usable Retry-After is still a rate limit: keep the
#: route out long enough that the rest of a normal run does not re-ask it.
_DEFAULT_STARTUP_LIMIT_SECONDS = 900.0


def _probe_outcome(model, time_budget: float) -> tuple[str, str, float]:
    """(state, detail, seconds) for one tiny completion against ``model``."""
    from .provider import (
        OpenAICompatibleProvider,
        ProviderAuthError,
        ProviderError,
        ProviderInvalidResponse,
        ProviderQuotaUnavailable,
        ProviderRateLimited,
        ProviderUnavailable,
        UrllibTransport,
    )

    # The same transport shape the real routes use (proxy bypass included),
    # so a probe cannot fail where a form call would succeed.
    provider = OpenAICompatibleProvider(
        model,
        UrllibTransport(disable_system_proxy=bool(getattr(model, "disable_system_proxy", False))),
        max_retries=0, shared_rate_limit_cooldown=False,
    )
    try:
        provider.complete(
            [
                {"role": "system", "content": 'Reply with JSON only: {"ok": true}'},
                {"role": "user", "content": "ping"},
            ],
            max_tokens=8,
            time_budget_seconds=time_budget,
        )
        return "ok", "", 0.0
    except ProviderInvalidResponse:
        # HTTP 200: a reasoning model spent the probe's few tokens thinking.
        # Real calls have their own budget and their own failure streak.
        return "ok", "", 0.0
    except ProviderQuotaUnavailable as exc:
        # No credit on the account is not back in an hour.
        return "limited", str(exc)[:160], max(24 * 3600.0, float(exc.retry_after_seconds or 0))
    except ProviderRateLimited as exc:
        return "limited", str(exc)[:160], float(exc.retry_after_seconds or 0)
    except ProviderAuthError as exc:
        return "dead", str(exc)[:160], 0.0
    except ProviderUnavailable as exc:
        # A retired or renamed model is dead for the run; a 5xx outage is the
        # weather the cascade already routes around and stays enabled.
        text = str(exc)
        if "HTTP 404" in text or "is unavailable" in text:
            return "dead", text[:160], 0.0
        return "transient", text[:160], 0.0
    except ProviderError as exc:
        return "transient", f"{type(exc).__name__}: {str(exc)[:140]}", 0.0
    except Exception as exc:  # noqa: BLE001 - a probe must never stop the program
        return "transient", f"{type(exc).__name__}: {str(exc)[:140]}", 0.0


def startup_health_check(
    config,
    roles: Iterable[str],
    *,
    log: Callable[[str], None] = print,
    time_budget: float = 12.0,
    force: bool = False,
) -> dict[str, str]:
    """Ask every configured cloud route one tiny question; switch off the unusable.

    Returns ``{role: state}``. Runs once per process unless ``force``. Routes
    that share one upstream model (the same key) are asked once. The local
    model is never probed: it has no rate limit and loading it is slow.
    """
    global _startup_checked, _quiet
    with _lock:
        if _startup_checked and not force:
            return {}
        _startup_checked = True
        _load()

    role_list = [str(role) for role in roles if str(role or "").strip()]
    by_key: dict[str, Any] = {}
    roles_for_key: dict[str, list[str]] = {}
    states: dict[str, str] = {}
    cache = {} if force else _read_cache()
    fresh: dict[str, dict[str, Any]] = {}

    def remember(model, state: str, detail: str) -> None:
        if state in _CACHE_SECONDS:
            fresh[_cache_id(model)] = {"state": state, "detail": detail, "until": time.time() + _CACHE_SECONDS[state]}

    _quiet = True
    for role in role_list:
        try:
            model = config.model_for(role)
        except Exception:  # noqa: BLE001 - an unconfigured role is normal
            model = None
        if model is None or not str(getattr(model, "model", "") or "").strip():
            continue
        if "replace_me" in f"{model.model} {model.base_url}".casefold():
            continue
        if str(getattr(model, "provider", "") or "").casefold() == "ollama":
            states[role] = "local"
            continue
        if getattr(model, "api_key_env", "") and not getattr(model, "api_key", ""):
            states[role] = "no_key"
            continue
        # Remembered verdicts first: a dead model hands over to its spare
        # without a request, and the spare's own verdict is read next.
        for _ in range(1 + len(getattr(model, "fallback_models", ()) or ())):
            known = cache.get(_cache_id(model))
            if known is None or known["state"] != "dead":
                break
            disable_for_run(model, str(known.get("detail") or "remembered"))
            if rate_limited_for_run(model):
                break
        if rate_limited_for_run(model):
            states[role] = "dead" if _key(model) in _dead else "limited"
            continue
        known = cache.get(_cache_id(model))
        if known is not None:
            states[role] = str(known["state"])
            continue
        key = _key(model)
        by_key.setdefault(key, model)
        roles_for_key.setdefault(key, []).append(role)

    _quiet = False
    outcomes: dict[str, tuple[str, str, float]] = {}
    if by_key:
        pool = ThreadPoolExecutor(max_workers=min(8, len(by_key)), thread_name_prefix="ai-health")
        futures = {pool.submit(_probe_outcome, model, time_budget): key for key, model in by_key.items()}
        done, pending = wait(futures, timeout=time_budget + 3.0)
        for future in done:
            try:
                outcomes[futures[future]] = future.result()
            except Exception as exc:  # noqa: BLE001
                outcomes[futures[future]] = ("transient", str(exc)[:160], 0.0)
        for future in pending:
            outcomes[futures[future]] = ("transient", "probe timed out", 0.0)
        pool.shutdown(wait=False, cancel_futures=True)

    for key, (state, detail, seconds) in outcomes.items():
        model = by_key[key]
        remember(model, state, detail)
        if state == "limited":
            remember_rate_limit(model, seconds if seconds > 0 else _DEFAULT_STARTUP_LIMIT_SECONDS)
        elif state == "dead":
            disable_for_run(model, detail)
        # Out on this model is not out on the key: walk the same-key
        # fallbacks (ModelConfig.fallback_models) until one answers.
        for _ in range(len(getattr(model, "fallback_models", ()) or ())):
            if state not in {"limited", "dead"} or rate_limited_for_run(model):
                break
            state, detail, seconds = _probe_outcome(model, time_budget)
            remember(model, state, detail)
            if state == "limited":
                remember_rate_limit(model, seconds if seconds > 0 else _DEFAULT_STARTUP_LIMIT_SECONDS)
            elif state == "dead":
                disable_for_run(model, detail)
        for role in roles_for_key.get(key, []):
            states[role] = state
        if state != "ok":
            log(f"[AI-HEALTH] {'/'.join(roles_for_key.get(key, []))} ({model.model}): {state} {detail}".rstrip())

    # EVERY ROUTE TIMING OUT TOGETHER IS THIS MACHINE'S STALL (see the
    # background wrapper): never remembered as two hours of bad providers.
    if fresh and not all(row["state"] == "transient" for row in fresh.values()):
        _write_cache(fresh)
    active = [role for role in role_list if states.get(role) in {"ok", "transient", "local"}]
    off = [f"{role}={states[role]}" for role in role_list if states.get(role) in {"limited", "dead", "no_key"}]
    log(
        ("[AI-HEALTH] etkin rota: " if by_key else "[AI-HEALTH] etkin rota (kayıtlı sonuç, istek atılmadı): ")
        + (" -> ".join(dict.fromkeys(active)) or "YOK")
        + (f" | kapalı: {', '.join(off)}" if off else "")
    )
    return states


def startup_health_check_in_background(config, roles: Iterable[str], *, log: Callable[[str], None] = print) -> None:
    """Probe without holding up the program; cascades read the result live."""
    role_list = list(roles)

    def probe() -> None:
        states = startup_health_check(config, role_list, log=log)
        # EVERY ROUTE TIMING OUT TOGETHER IS A LOCAL STALL, NOT EIGHT DEAD
        # PROVIDERS. On Windows a worker process cannot start while the main
        # thread sits in input() on a piped stdin (the setup "press ENTER"
        # prompt): all eight probes ran out at 12 s in every run, then worked.
        # Probe once more after the stall instead of trusting that verdict.
        probed = [s for s in states.values() if s not in {"local", "no_key", "limited"}]
        if probed and all(s == "transient" for s in probed):
            log("[AI-HEALTH] tüm rotalar aynı anda zaman aşımı (yerel duraklama); 45 sn sonra tekrar test")
            time.sleep(45)
            startup_health_check(config, role_list, log=log, force=True)

    threading.Thread(target=probe, name="ai-startup-health", daemon=True).start()
