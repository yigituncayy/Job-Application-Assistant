"""OpenAI-compatible provider transport. Spec sections 3-4.

Transport is stdlib ``urllib``: the project already depends only on Playwright,
and ``app/browser.py`` already uses urllib for CDP discovery, so three endpoints
do not justify a new dependency.

Two rules shape everything here:

* **The API key never leaves this module.** It is read from the environment at
  call time, placed in a header, and scrubbed out of every exception message,
  every log line and every result. ``_redact`` is applied to all error text
  before it can escape.
* **A provider failure is never fatal.** Every network, protocol and HTTP error
  becomes a typed exception the router can act on. Nothing raised here should
  reach the External application unhandled.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from .config import ModelConfig
from .session_health import rate_limited_for_run, remember_rate_limit
from .... import obs


# --------------------------------------------------------------------------
# Typed failures
# --------------------------------------------------------------------------


class ProviderError(Exception):
    """Base class. Every message passes through _redact before construction.

    ``attempts`` is the number of actual HTTP requests made, so Stage 4 logs
    can distinguish "one 401" from "two timeouts". A failure occurring before
    any request (missing key, unsupported capability) has attempts=0.
    """

    category = "provider_error"
    #: True when this failure should not be retried against the same role for
    #: the current incident: auth, missing model, unsupported capability.
    hard = False

    def __init__(self, message: str, *, attempts: int = 0, retries: int = 0):
        super().__init__(message)
        self.attempts = int(attempts)
        self.retries = int(retries)


class ProviderUnavailable(ProviderError):
    """Model or endpoint not reachable/usable. A normal fallback condition.

    Includes model-not-found, which is expected for preview models.
    """

    category = "unavailable"
    hard = True


class ProviderRateLimited(ProviderError):
    category = "rate_limited"
    hard = False  # transient: the role stays usable in a later incident

    def __init__(
        self,
        message: str,
        retry_after_seconds: float = 0.0,
        *,
        attempts: int = 0,
        retries: int = 0,
        from_cooldown: bool = False,
    ) -> None:
        super().__init__(message, attempts=attempts, retries=retries)
        self.retry_after_seconds = float(retry_after_seconds or 0.0)
        # ``True`` means no HTTP request was made.  Callers can report one
        # upstream 429 followed by local cooldown hits instead of pretending
        # every suppressed attempt reached Groq.
        self.from_cooldown = bool(from_cooldown)


class ProviderQuotaUnavailable(ProviderRateLimited):
    """Account billing/quota is unavailable until configuration changes.

    HTTP 402 (and provider-specific ``insufficient balance`` variants) are not
    malformed JSON requests.  Treating them as ``ProviderBadRequest`` made the
    compatibility layer repeat the same paid request, then try every other
    model for the same field.  This rate-limit subclass reuses the shared
    provider cooldown while preserving an explicit diagnostic category.
    """

    category = "quota_unavailable"
    hard = True


class ProviderTimeout(ProviderError):
    category = "timeout"
    hard = False


class ProviderCancelled(ProviderError):
    category = "cancelled"


class ProviderBadRequest(ProviderError):
    category = "bad_request"
    hard = True


class ProviderInvalidResponse(ProviderError):
    category = "invalid_response"
    hard = False


class ProviderAuthError(ProviderError):
    category = "auth_error"
    hard = True


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------


def _secret_values() -> list[str]:
    """Every environment value that could be an API key, longest first."""
    values: list[str] = []
    for name, value in os.environ.items():
        upper = name.upper()
        if not value or len(value) < 8:
            continue
        if any(token in upper for token in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
            values.append(value)
    return sorted(values, key=len, reverse=True)


def parse_error_body(text: str, limit: int = 200) -> tuple[str, str]:
    """Extract (code, message) from an OpenAI-compatible JSON error body.

    Returns redacted, truncated values. The raw body is never retained: a 4xx
    body can echo request content, so only these two fields escape.
    """
    try:
        data = json.loads(text or "{}")
    except (ValueError, TypeError):
        return "", _redact(text)[:limit]
    if not isinstance(data, dict):
        return "", ""
    error = data.get("error")
    if isinstance(error, str):
        return "", _redact(error)[:limit]
    if not isinstance(error, dict):
        return "", ""
    code = _redact(str(error.get("code") or error.get("type") or ""))[:80]
    message = _redact(str(error.get("message") or ""))[:limit]
    return code, message


def parse_rate_limit_body(text: str, limit: int = 260) -> tuple[str, float]:
    """Return a safe quota summary and Google ``RetryInfo`` delay.

    Google places the useful 429 cause in typed ``error.details`` entries
    rather than rate-limit headers.  Only whitelisted quota identifiers,
    dimensions and retry duration are retained; raw response/request content
    never escapes this function.
    """
    try:
        data = json.loads(text or "{}")
    except (ValueError, TypeError):
        return "", 0.0
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return "", 0.0

    parts: list[str] = []
    status = str(error.get("status") or "").strip()
    if status:
        parts.append(_redact(status)[:60])
    retry_seconds = 0.0
    details = error.get("details")
    if not isinstance(details, list):
        details = []
    for row in details:
        if not isinstance(row, dict):
            continue
        type_name = str(row.get("@type") or "")
        if type_name.endswith("RetryInfo"):
            raw = str(row.get("retryDelay") or "").strip()
            match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s", raw)
            if match:
                retry_seconds = max(retry_seconds, float(match.group(1)))
                parts.append(f"retry={raw}")
        elif type_name.endswith("QuotaFailure"):
            violations = row.get("violations")
            if not isinstance(violations, list):
                continue
            for violation in violations[:2]:
                if not isinstance(violation, dict):
                    continue
                metric = str(violation.get("quotaMetric") or "").rsplit("/", 1)[-1]
                quota_id = str(violation.get("quotaId") or "")
                dimensions = violation.get("quotaDimensions")
                safe_dims: list[str] = []
                if isinstance(dimensions, dict):
                    for key in ("model", "location"):
                        value = str(dimensions.get(key) or "").strip()
                        if value:
                            safe_dims.append(f"{key}={value[:80]}")
                quota = metric or quota_id
                if quota:
                    suffix = f" ({','.join(safe_dims)})" if safe_dims else ""
                    parts.append(f"quota={_redact(quota)[:120]}{suffix}")
    return " ".join(dict.fromkeys(parts))[:limit], retry_seconds


def _redact(text: str) -> str:
    """Remove any known secret value from a string bound for logs or errors."""
    cleaned = str(text or "")
    for secret in _secret_values():
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "<redacted>")
    # Defensive: strip an Authorization header if one was echoed back.
    lowered = cleaned.casefold()
    if "authorization" in lowered or "bearer " in lowered:
        parts = []
        for chunk in cleaned.split():
            low = chunk.casefold()
            if low.startswith("bearer") or low.startswith("sk-") or low.startswith("gsk_"):
                parts.append("<redacted>")
            else:
                parts.append(chunk)
        cleaned = " ".join(parts)
    return cleaned[:600]


# --------------------------------------------------------------------------
# Result
# --------------------------------------------------------------------------


@dataclass(slots=True)
class ProviderUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0


@dataclass(slots=True)
class ProviderResult:
    model: str = ""
    content: str = ""
    usage: ProviderUsage = field(default_factory=ProviderUsage)
    latency_ms: int = 0
    request_id: str = ""
    finish_reason: str = ""
    #: Category only ("ok", "rate_limited", ...). Never a raw response body,
    #: which could carry echoed headers.
    raw_status: str = "ok"
    #: Actual HTTP requests made for this completion. Always >= 1 on success.
    attempts: int = 1
    #: Compound systems bill and rate-limit through their underlying models.
    #: Keep only model ids so runtime telemetry can explain dashboard usage
    #: without retaining tool outputs or response internals.
    underlying_models: tuple[str, ...] = ()
    executed_tool_count: int = 0

    @property
    def retries(self) -> int:
        return max(0, self.attempts - 1)

    def json(self) -> Any:
        """Parse JSON, tolerating fences and a bounded prose wrapper."""
        text = (self.content or "").strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text[:4].casefold() == "json":
                text = text[4:]
            text = text.strip()
        try:
            return json.loads(text)
        except (ValueError, TypeError) as exc:
            # Some OpenAI-compatible gateways wrap an otherwise valid object
            # in a short sentence despite JSON mode.  Decode the first complete
            # object/array without eval and ignore only the surrounding prose.
            decoder = json.JSONDecoder()
            for marker in ("{", "["):
                start = text.find(marker)
                if start < 0:
                    continue
                try:
                    value, _end = decoder.raw_decode(text[start:])
                except (ValueError, TypeError):
                    continue
                if isinstance(value, (dict, list)):
                    return value
            raise ProviderInvalidResponse(
                f"response was not valid JSON: {_redact(str(exc))}"
            ) from None


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------


@dataclass(slots=True)
class HTTPResponse:
    status: int
    headers: dict[str, str]
    body: bytes


@runtime_checkable
class Transport(Protocol):
    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
    ) -> HTTPResponse: ...


#: urllib's default agent is "Python-urllib/3.x", which edge/WAF layers in
#: front of API endpoints frequently reject with 403 even when the request is
#: otherwise valid. curl works because it sends its own agent. Send a real one.
DEFAULT_USER_AGENT = "LinkedInApplyAssistant/1.0 (+external-ai-recovery)"


class UrllibTransport:
    """Standard-library HTTP POST.

    System proxy settings are INHERITED by default. Forcing an empty
    ProxyHandler broke corporate/Windows setups where the proxy is the only
    route to the internet, producing a 403 while a plain curl succeeded.
    Bypass is opt-in via ``disable_system_proxy``.
    """

    def __init__(
        self,
        *,
        disable_system_proxy: bool = False,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.disable_system_proxy = bool(disable_system_proxy)
        self.user_agent = user_agent or DEFAULT_USER_AGENT

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
        cancel_event: threading.Event | None = None,
    ) -> HTTPResponse:
        import base64
        import multiprocessing
        import tempfile
        from pathlib import Path
        from .http_worker import post_worker

        deadline = time.monotonic() + max(0.0, timeout)
        def check() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderCancelled("HTTP request cancelled")
            if time.monotonic() >= deadline:
                raise ProviderTimeout("HTTP total time budget exhausted")

        check()
        request_headers = dict(headers)
        if not any(k.lower() == "user-agent" for k in request_headers):
            request_headers["User-Agent"] = self.user_agent
        # Spawn serializes arguments through an OS pipe, not command-line text.
        # A timed-out process is terminated and joined; no late request survives
        # to consume a worker slot, populate a cache or write an answer.
        with tempfile.TemporaryDirectory(prefix="eaa-http-") as folder:
            output = str(Path(folder) / "response.json")
            process = multiprocessing.get_context("spawn").Process(
                target=post_worker,
                args=(output, url, request_headers, body, timeout, self.disable_system_proxy),
                daemon=True,
            )
            try:
                process.start()
                while process.is_alive():
                    check()
                    process.join(min(0.02, max(0.0, deadline - time.monotonic())))
                check()
                if process.exitcode != 0 or not Path(output).is_file():
                    raise ProviderUnavailable("HTTP worker failed")
                result = json.loads(Path(output).read_text(encoding="utf-8"))
                check()
                if result.get("error") == "timeout":
                    raise ProviderTimeout("HTTP socket timed out")
                if result.get("error"):
                    raise ProviderUnavailable("HTTP transport failed")
                response = HTTPResponse(status=int(result["status"]), headers=result["headers"],
                                        body=base64.b64decode(result["body"]))
                check()
                return response
            finally:
                if process.pid is not None:
                    if process.is_alive():
                        process.terminate()
                    process.join(timeout=0.5)
                    if process.is_alive():
                        process.kill()
                        process.join(timeout=0.5)
                    if not process.is_alive():
                        process.close()



# --------------------------------------------------------------------------
# Provider
# --------------------------------------------------------------------------

RESPONSE_MODE_JSON_OBJECT = "json_object"
RESPONSE_MODE_STRICT_SCHEMA = "strict_json_schema"


class OpenAICompatibleProvider:
    """Chat-completions client for any OpenAI-compatible endpoint."""

    # Provider instances are short lived (the router creates one per field),
    # therefore an instance-local backoff cannot stop a 429 storm.  Share the
    # cooldown by API origin so fast/heavy models on the same Groq account do
    # not immediately amplify one upstream rate-limit response.
    _cooldowns: dict[str, float] = {}
    #: Why each cooldown was started, so the gate can raise the honest error.
    _cooldown_kinds: dict[str, str] = {}
    _cooldown_lock = threading.Lock()

    def __init__(
        self,
        config: ModelConfig,
        transport: Transport | None = None,
        *,
        max_short_retry_after_seconds: float = 4.0,
        max_retries: int = 1,
        retry_time_budget_seconds: float = 8.0,
        default_rate_limit_cooldown_seconds: float = 30.0,
        max_rate_limit_cooldown_seconds: float = 86_400.0,
        outage_cooldown_seconds: float = 60.0,
        shared_rate_limit_cooldown: bool | None = None,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ) -> None:
        self.config = config
        # Injected transports are normally isolated unit/integration fixtures.
        # Do not leak process-wide cooldown state across unrelated fixtures
        # unless the caller explicitly opts in. The real urllib transport uses
        # shared cooldown by default.
        self.shared_rate_limit_cooldown = (
            transport is None
            if shared_rate_limit_cooldown is None
            else bool(shared_rate_limit_cooldown)
        )
        self.transport = transport or UrllibTransport()
        self.max_short_retry_after_seconds = float(max_short_retry_after_seconds)
        self.max_retries = int(max_retries)
        self.retry_time_budget_seconds = max(0.0, float(retry_time_budget_seconds))
        self.default_rate_limit_cooldown_seconds = max(
            1.0, float(default_rate_limit_cooldown_seconds)
        )
        self.max_rate_limit_cooldown_seconds = max(
            self.default_rate_limit_cooldown_seconds,
            float(max_rate_limit_cooldown_seconds),
        )
        # A 429 says WHEN to come back and has always started a cooldown. A
        # 5xx or a timeout says nothing, so nothing was remembered and the
        # next field paid the whole timeout again. Measured on live runs:
        # gemini answered 503 after 18.5s and, on the very next field, after
        # another 6.5s; another run spent 40.5s on one such call. The 429 path
        # in the same logs went 1.5s -> 0.2s -> 0.0s because its cooldown was
        # already there. This is that cooldown for outages, kept deliberately
        # short: 5xx is usually transient and the provider deserves another
        # try inside the same application.
        self.outage_cooldown_seconds = max(0.0, float(outage_cooldown_seconds))
        self._sleep = sleep
        self._monotonic = monotonic

    @property
    def _cooldown_key(self) -> str:
        # Groq exposes model-specific RPM/RPD/TPM/TPD buckets. A cooldown keyed
        # only by api.groq.com incorrectly made one exhausted model suppress all
        # fallbacks without making an HTTP call. Users may deliberately group
        # aliases through rate_limit_group; otherwise the concrete model is the
        # safe quota boundary.
        origin = str(self.config.base_url or "").strip().rstrip("/").casefold()
        group = str(
            self.config.rate_limit_group or self.config.model or self.config.name
        ).strip().casefold()
        return f"{origin}|{group}" if origin else group

    #: Models (origin|id) that refuse response_format json_object.
    _json_object_refused: set[str] = set()
    #: Models that answer 400 to any reasoning parameter (Gemma on Google's
    #: endpoint rejects reasoning_effort="low": every spare call was a 400).
    _reasoning_refused: set[str] = set()

    @property
    def _json_object_key(self) -> str:
        return f"{str(self.config.base_url or '').strip().rstrip('/').casefold()}|{str(self.config.model or '').casefold()}"

    #: Outages in a row per API origin; each one doubles the next cooldown.
    _outage_strikes: dict[str, int] = {}
    MAX_OUTAGE_COOLDOWN_SECONDS = 900.0

    @property
    def _outage_key(self) -> str:
        # AN OUTAGE BELONGS TO THE SERVER, A 429 TO THE MODEL'S BUCKET.
        #
        # Measured 2026-09-13 on Google's endpoint: gemini-3.7-flash answered
        # 429 after 22 s, gemini-3.1-flash-lite 163 s, gemma-4-31b 503 after
        # 185 s. Keyed per model, each of them was waited out separately, field
        # after field, at cascade position two. A slow or failing origin is
        # skipped as a whole; quota stays per model.
        origin = str(self.config.base_url or "").strip().rstrip("/").casefold()
        return f"{origin}|#outage" if origin else self._cooldown_key

    def _cooldown_state(self) -> tuple[float, str]:
        """Seconds left on this provider's cooldown, and why it was started."""
        if not self.shared_rate_limit_cooldown:
            return 0.0, ""
        now = self._monotonic()
        best = (0.0, "")
        with self._cooldown_lock:
            for key in dict.fromkeys(k for k in (self._cooldown_key, self._outage_key) if k):
                until = float(self._cooldowns.get(key, 0.0) or 0.0)
                if until <= now:
                    self._cooldowns.pop(key, None)
                    self._cooldown_kinds.pop(key, None)
                    continue
                if until - now > best[0]:
                    best = (until - now, str(self._cooldown_kinds.get(key) or "rate_limit"))
        return best

    def _note_outage(self, exc: ProviderError) -> None:
        """Start the outage cooldown and say so, once, where it can be read."""
        wait = self._start_outage_cooldown()
        if wait <= 0:
            return
        obs.event(
            "ai.provider_outage_cooldown",
            model=str(self.config.name or ""),
            category=str(getattr(exc, "category", "") or ""),
            seconds=round(wait, 1),
            level="WARNING",
        )

    def _start_outage_cooldown(self) -> float:
        """Remember that this provider is down, so the next field skips it.

        Never lengthens or overwrites a live rate-limit cooldown: a 429 carries
        the upstream's own retry-after and knows better than this default.
        """
        wait = self.outage_cooldown_seconds
        if not self.shared_rate_limit_cooldown or wait <= 0:
            return 0.0
        key = self._outage_key
        if not key:
            return 0.0
        with self._cooldown_lock:
            # A provider that fails again right after its cooldown is not
            # "usually transient": 60 s, 120 s, 240 s ... up to 15 min.
            strikes = int(self._outage_strikes.get(key, 0))
            self._outage_strikes[key] = strikes + 1
            wait = min(self.MAX_OUTAGE_COOLDOWN_SECONDS, wait * (2 ** strikes))
            until = self._monotonic() + wait
            current = float(self._cooldowns.get(key, 0.0) or 0.0)
            if current >= until:
                return current - self._monotonic()
            self._cooldowns[key] = until
            self._cooldown_kinds[key] = "outage"
        return wait

    def _clear_outage_strikes(self) -> None:
        key = self._outage_key
        if key and key in self._outage_strikes:
            with self._cooldown_lock:
                self._outage_strikes.pop(key, None)

    def _start_rate_limit_cooldown(self, retry_after: float) -> float:
        wait = float(retry_after or 0.0)
        if not self.shared_rate_limit_cooldown:
            return wait
        if wait <= 0:
            wait = self.default_rate_limit_cooldown_seconds
        # The run remembers the provider's own reset (Gemini daily quota:
        # "retry in 19h"); only the in-process wait is capped.
        remember_rate_limit(self.config, wait)
        wait = min(wait, self.max_rate_limit_cooldown_seconds)
        key = self._cooldown_key
        if key:
            until = self._monotonic() + wait
            with self._cooldown_lock:
                self._cooldowns[key] = max(
                    float(self._cooldowns.get(key, 0.0) or 0.0), until
                )
                # A 429 always wins the label: it carries the upstream's own
                # retry-after, so the gate should report a rate limit even if
                # an outage cooldown was running underneath it.
                self._cooldown_kinds[key] = "rate_limit"
        return wait

    @classmethod
    def clear_rate_limit_cooldowns(cls) -> None:
        """Test/runtime reset hook; never needed during normal routing."""
        with cls._cooldown_lock:
            cls._cooldowns.clear()
            cls._cooldown_kinds.clear()
            cls._outage_strikes.clear()

    # -- request building -------------------------------------------------

    @property
    def endpoint(self) -> str:
        base = str(self.config.base_url or "").rstrip("/")
        if not base:
            raise ProviderUnavailable(
                f"model {self.config.name!r} has no base_url configured"
            )
        return f"{base}/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        key = self.config.api_key
        if self.config.api_key_env and not key:
            raise ProviderAuthError(
                f"environment variable {self.config.api_key_env} is not set",
                attempts=0,
            )
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def build_payload(
        self,
        messages: list[dict[str, Any]],
        *,
        difficult: bool = False,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> dict[str, Any]:
        base_url = str(self.config.base_url or "").casefold()
        provider_name = str(self.config.provider or "").casefold()
        uses_max_tokens = (
            provider_name == "ollama"
            or "127.0.0.1:11434" in base_url
            or "localhost:11434" in base_url
            or "api.cloudflare.com/client/v4/accounts/" in base_url
            # DeepSeek's OpenAI-compatible Chat Completions reference names
            # this parameter max_tokens (not max_completion_tokens).
            or "api.deepseek.com" in base_url
            # The independent redundancy routes. max_completion_tokens is a
            # later OpenAI addition and these compatibility layers document
            # max_tokens; sending the newer name risks an unbounded completion
            # or a 400, both of which cost a whole route for nothing.
            or "api.z.ai" in base_url
            or "api.nvidia.com" in base_url
            or "openrouter.ai" in base_url
            or "aliyuncs.com" in base_url
        )
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": (
                self.config.temperature if temperature is None else float(temperature)
            ),
        }
        budget = int(max_tokens or self.config.max_completion_tokens)
        # A reasoning model spends part of this budget thinking. Measured on
        # Groq's gpt-oss-120b: the same schema-constrained call fails with
        # json_validate_failed at 120 tokens and succeeds at 300, because the
        # JSON is simply cut off mid-object. Raise a too-small ceiling rather
        # than letting the request be spent on a guaranteed rejection.
        # A whole-page observation on the difficult effort thinks longer: the
        # supervisor (260) and page agent (300) got HTTP 200 with content=""
        # from nvidia's gpt-oss-20b in 36 of 99 calls (2026-10-16) -- the
        # budget was spent reasoning, the layer above saw invalid_response.
        # Only used tokens are billed, so the ceiling costs nothing unused.
        reasoner = self.config.supports_reasoning or "gpt-oss" in str(self.config.model or "").casefold()
        if reasoner:
            budget = max(budget, 1000 if difficult else 320)
        payload[
            "max_tokens" if uses_max_tokens else "max_completion_tokens"
        ] = budget

        model_id = str(self.config.model or "").casefold()
        is_gpt_oss = model_id.startswith("openai/gpt-oss-")
        # qwen3.8-27b (groq_alt) takes the same none/default switch.
        is_qwen36 = model_id.startswith("qwen/qwen3.")
        is_gemini = (
            model_id.startswith("gemini-")
            or "generativelanguage.googleapis.com" in
            str(self.config.base_url or "").casefold()
        )
        is_glm = model_id.startswith("glm-") or "api.z.ai" in base_url

        mode = self.config.response_mode
        # GPT-OSS on Groq and Gemini's OpenAI compatibility endpoint both
        # support structured output. Other models safely degrade to JSON mode.
        # Gemma on the Gemini endpoint answers a json_schema with HTTP 500
        # (measured 2026-10-17), which starts the whole origin's outage cooldown.
        if is_gemini and model_id.startswith("gemma-"):
            is_gemini = False
        if mode == RESPONSE_MODE_STRICT_SCHEMA and json_schema and (is_gpt_oss or is_gemini):
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": json_schema,
            }
        elif mode and self._json_object_key in self._json_object_refused:
            # This model answered 400 to json_object ("requires a JSON
            # schema", NVIDIA's step/diffusion spares): a schema if the call
            # has one, otherwise the prompt alone asks for JSON.
            if json_schema:
                payload["response_format"] = {"type": "json_schema", "json_schema": json_schema}
        elif mode:
            payload["response_format"] = {"type": "json_object"}

        # Groq rejects a JSON response_format outright when the prompt itself
        # never mentions JSON:
        #     'messages' must contain the word 'json' in some form,
        #     to use 'response_format' of type 'json_object'
        # The page supervisor's prompt did not, so every supervisor call to the
        # heavy model came back HTTP 400 and was logged as "unavailable:
        # bad_request" - which then burned the whole provider cascade on every
        # step. A strict schema hits the same wall from the other side: the
        # model returns json_validate_failed because nothing told it to emit
        # JSON. One sentence appended to the system turn satisfies both.
        if payload.get("response_format") is not None:
            messages = payload.get("messages") or []
            has_word = any(
                "json" in str(m.get("content") or "").casefold()
                for m in messages
                if isinstance(m, dict)
            )
            if not has_word and messages:
                payload["messages"] = [dict(m) for m in messages]
                first = payload["messages"][0]
                reminder = "Respond with a single valid JSON object and nothing else."
                if str(first.get("role") or "") == "system":
                    first["content"] = (
                        str(first.get("content") or "").rstrip() + "\n" + reminder
                    )
                else:
                    payload["messages"].insert(
                        0, {"role": "system", "content": reminder}
                    )

        # MODEL-CAPABILITY FIREWALL. Groq's reasoning parameters are not uniform:
        # Qwen 3.6 supports none/default and reasoning_format; GPT-OSS supports
        # low/medium/high but NOT reasoning_format. Protect runtime from stale
        # config rather than relying on every caller to know provider quirks.
        if self.config.supports_reasoning:
            effort = (
                self.config.reasoning_effort_difficult
                if difficult
                else self.config.reasoning_effort_normal
            ) or self.config.reasoning_effort
            if is_glm:
                # GLM does not take reasoning_effort at all; it takes
                # ``thinking``, and it thinks by DEFAULT. Measured live on
                # glm-4.7-flash: three of five pings came back
                # finish_reason="length" with content="" and the whole 320-token
                # budget spent in reasoning_content -- an HTTP 200 that costs a
                # route and answers nothing, which the layer above can only see
                # as invalid_response. With thinking disabled the same call
                # returns {"ok":true} and finish_reason="stop".
                #
                # Disabled on both efforts on purpose. This route answers ONE
                # form field with a short JSON object, and a silent empty string
                # is worth less than a plain answer. An operator who wants the
                # chain of thought raises max_completion_tokens and sets an
                # effort other than "none".
                payload["thinking"] = {
                    "type": "disabled" if effort in {"", "none"} else "enabled"
                }
            elif is_qwen36:
                if effort in {"none", "default"}:
                    payload["reasoning_effort"] = effort
                if self.config.reasoning_format in {"hidden", "parsed"}:
                    payload["reasoning_format"] = self.config.reasoning_format
            elif is_gpt_oss:
                if effort in {"low", "medium", "high"}:
                    payload["reasoning_effort"] = effort
                # reasoning_format is intentionally omitted for GPT-OSS.
            else:
                if effort:
                    payload["reasoning_effort"] = effort
                if self.config.reasoning_format:
                    payload["reasoning_format"] = self.config.reasoning_format
        if self._json_object_key in self._reasoning_refused:
            for name in ("reasoning_effort", "reasoning_format", "thinking"):
                payload.pop(name, None)
        return payload

    @staticmethod
    def image_message(
        text: str, image_b64: str, media_type: str = "image/jpeg"
    ) -> dict[str, Any]:
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{image_b64}"},
                },
            ],
        }

    # -- calling ----------------------------------------------------------

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        difficult: bool = False,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        has_image: bool = False,
        time_budget_seconds: float | None = None,
        cancel_event: threading.Event | None = None,
        temperature: float | None = None,
    ) -> ProviderResult:
        """One completion, with bounded retry. Raises only ProviderError."""
        # Every model call is timed: which route, how long, how it ended.
        began = time.monotonic()
        outcome = "ok"
        try:
            result = self._complete_timed(
                messages, difficult=difficult, json_schema=json_schema,
                max_tokens=max_tokens, has_image=has_image,
                time_budget_seconds=time_budget_seconds,
                cancel_event=cancel_event, temperature=temperature,
            )
            from .session_health import note_route_outcome
            note_route_outcome(self.config, ok=True, seconds=time.monotonic() - began)
            return result
        except BaseException as exc:
            outcome = type(exc).__name__
            # A refused request too: three routes answered HTTP 400 to every
            # question all day (234 calls, 2026-12-20) and were asked first
            # again at the next one.
            if isinstance(exc, (ProviderInvalidResponse, ProviderTimeout, ProviderBadRequest)):
                from .session_health import note_route_outcome
                note_route_outcome(self.config, ok=False, seconds=time.monotonic() - began)
            raise
        finally:
            elapsed = time.monotonic() - began
            model = str(getattr(self.config, "model", "") or "")[:60]
            if outcome == "ok" or elapsed >= 0.2:  # a cooldown refusal is not a call
                from .session_health import note_call
                note_call(elapsed)
            from .. import trace
            if trace.enabled():
                obs.event("ai.call", model=model, ms=int(elapsed * 1000), outcome=outcome)
                if elapsed >= 3.0 or outcome != "ok":
                    print(f"      [AI-CALL] {model}: {elapsed:.1f}s {outcome}")

    def _complete_timed(
        self,
        messages: list[dict[str, Any]],
        *,
        difficult: bool = False,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        has_image: bool = False,
        time_budget_seconds: float | None = None,
        cancel_event: threading.Event | None = None,
        temperature: float | None = None,
    ) -> ProviderResult:
        if cancel_event is None:
            cancel_event = getattr(self, "cancel_event", None)
        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderCancelled("completion cancelled")
        check_cancelled()
        if self.shared_rate_limit_cooldown and rate_limited_for_run(self.config):
            raise ProviderRateLimited(
                f"provider disabled for this run after rate limit: {self.config.name}",
                retry_after_seconds=0, attempts=0, retries=0, from_cooldown=True,
            )
        remaining, cooldown_kind = self._cooldown_state()
        if remaining > 0:
            if cooldown_kind == "outage":
                # Reported as what it is. The router treats every ProviderError
                # the same way -- fall through to the next role -- but the log
                # line the operator reads must not call a 503 a rate limit.
                raise ProviderUnavailable(
                    f"provider outage cooldown active for {self.config.name}; "
                    f"{remaining:.0f}s left",
                    attempts=0,
                )
            raise ProviderRateLimited(
                f"provider cooldown active for {self.config.name}",
                retry_after_seconds=remaining,
                attempts=0,
                retries=0,
                from_cooldown=True,
            )
        if has_image and not self.config.supports_vision:
            # Refused before any HTTP call, so an image can never be sent to a
            # text-only model even by a routing mistake.
            raise ProviderBadRequest(
                f"model {self.config.name!r} is not vision-capable; "
                "image content was not sent",
                attempts=0,
            )

        payload = self.build_payload(
            messages, difficult=difficult, json_schema=json_schema,
            max_tokens=max_tokens, temperature=temperature,
        )
        body = json.dumps(payload).encode("utf-8")
        headers = self._headers()
        timeout = float(self.config.timeout_seconds or 20.0)

        # Counts ACTUAL HTTP requests, because only this layer knows how many
        # post() calls happened. A failure before the loop has attempts=0.
        attempts = 0
        last_error: ProviderError | None = None
        call_started = self._monotonic()
        deadline = (
            call_started + max(0.0, float(time_budget_seconds))
            if time_budget_seconds is not None else None
        )

        def remaining_time() -> float:
            return max(0.0, deadline - self._monotonic()) if deadline is not None else float("inf")

        def retry_affordable() -> bool:
            """A retry is only worth making while the call has been cheap.

            Counting retries by attempt made the worst failure the most
            expensive one: gemini stalled ~20s before returning 503, the
            single permitted retry stalled another 20s, and one field spent
            40.5s of a 75s cascade that still had six routes left to ask. A
            5xx that comes back quickly still earns its retry.
            """
            if attempts > self.max_retries:
                return False
            if remaining_time() <= 0:
                return False
            if self.retry_time_budget_seconds <= 0:
                return True
            return (self._monotonic() - call_started) < self.retry_time_budget_seconds

        while True:
            check_cancelled()
            remaining = remaining_time()
            if remaining <= 0:
                # Spending the caller's budget is not a provider outage.
                raise ProviderTimeout(
                    "field time budget exhausted", attempts=attempts,
                    retries=max(0, attempts - 1),
                )
            started = time.monotonic()
            try:
                response = self.transport.post(
                    self.endpoint, headers=headers, body=body,
                    timeout=min(timeout, remaining),
                    **({"cancel_event": cancel_event} if isinstance(self.transport, UrllibTransport) else {}),
                )
                attempts += 1
            except ProviderTimeout as exc:
                attempts += 1  # the request was made, it just did not return
                exc.attempts = attempts
                exc.retries = attempts - 1
                last_error = exc
                if retry_affordable():
                    continue
                # A slow MODEL is not a dead server: with same-key spares the
                # timeout counts against this model only (three in a row
                # rotate it, session_health) and the origin stays open.
                if remaining_time() > 0 and not getattr(self.config, "fallback_models", ()):
                    self._note_outage(exc)
                raise
            except ProviderError as exc:
                attempts += 1
                exc.attempts = attempts
                exc.retries = attempts - 1
                raise

            check_cancelled()
            if remaining_time() <= 0:
                raise ProviderTimeout("completion deadline exceeded", attempts=attempts)
            latency_ms = int((time.monotonic() - started) * 1000)
            try:
                result = self._interpret(response, latency_ms, attempts=attempts)
                self._clear_outage_strikes()
                return result
            except ProviderRateLimited as exc:
                exc.attempts = attempts
                exc.retries = attempts - 1
                last_error = exc
                if latency_ms > 10_000:
                    # A 429 that took 22 s to arrive (Google, measured) costs
                    # what an outage costs; skip the origin like one.
                    self._note_outage(exc)
                wait = exc.retry_after_seconds
                if (
                    retry_affordable()
                    and 0 < wait <= self.max_short_retry_after_seconds
                    and wait < remaining_time()
                ):
                    if cancel_event is not None:
                        if cancel_event.wait(wait):
                            raise ProviderCancelled("completion cancelled during retry")
                    else:
                        self._sleep(wait)
                    continue
                exc.retry_after_seconds = self._start_rate_limit_cooldown(wait)
                raise
            except ProviderUnavailable as exc:
                exc.attempts = attempts
                exc.retries = attempts - 1
                last_error = exc
                # 5xx is retryable; a missing model is not.
                if getattr(exc, "retryable", False):
                    if retry_affordable():
                        continue
                    # A model that is merely missing costs nothing to ask
                    # again, so only a real outage earns the cooldown.
                    self._note_outage(exc)
                raise
            except ProviderBadRequest as exc:
                exc.attempts = attempts
                exc.retries = attempts - 1
                # 2026-10-17: 80 NVIDIA calls died on "'response_format' with
                # type 'json_object' requires a JSON schema". Learn it once
                # per model and ask again in the shape it takes.
                learned = None
                # Kilo's free pool: "does not support structured output".
                if re.search(r"response_format|structured output", str(exc), re.I) and self._json_object_key not in self._json_object_refused:
                    learned = self._json_object_refused
                elif (
                    any(name in payload for name in ("reasoning_effort", "reasoning_format", "thinking"))
                    and self._json_object_key not in self._reasoning_refused
                    # A 400 about the answer itself is not about the parameter.
                    and not re.search(r"json|schema|validat|token|context|length", str(exc), re.I)
                ):
                    learned = self._reasoning_refused
                if learned is not None and remaining_time() > 0:
                    learned.add(self._json_object_key)
                    payload = self.build_payload(
                        messages, difficult=difficult, json_schema=json_schema,
                        max_tokens=max_tokens, temperature=temperature,
                    )
                    body = json.dumps(payload).encode("utf-8")
                    continue
                raise
            except ProviderError as exc:
                exc.attempts = attempts
                exc.retries = attempts - 1
                raise

        if last_error is not None:
            raise last_error
        raise ProviderUnavailable("no response and no error recorded")

    def _interpret(
        self, response: HTTPResponse, latency_ms: int, *, attempts: int
    ) -> ProviderResult:
        status = int(response.status)
        text = response.body.decode("utf-8", errors="replace")

        if status == 200:
            return self._parse_success(response, text, latency_ms, attempts)

        code, message = parse_error_body(text)
        detail = " ".join(part for part in (code, message) if part)
        lowered_detail = detail.casefold()

        if status == 429:
            headers = {str(k).casefold(): str(v) for k, v in response.headers.items()}
            quota_detail, body_retry = parse_rate_limit_body(text)
            limit_detail = " ".join(
                f"{name}={headers[name]}"
                for name in (
                    "x-ratelimit-remaining-tokens",
                    "x-ratelimit-remaining-requests",
                    "x-ratelimit-reset-tokens",
                    "x-ratelimit-reset-requests",
                )
                if headers.get(name)
            )
            safe_parts = list(dict.fromkeys(
                part for part in (detail, quota_detail, limit_detail) if part
            ))
            raise ProviderRateLimited(
                f"rate limited by {self.config.name}"
                f" ({' | '.join(safe_parts) or 'HTTP 429'})",
                # ModelScope says "insufficient balance" as a 429 with "retry in
                # 30 s"; an empty account is not refilled in 30 seconds, and
                # every page paid 4-5 s for the same refusal.
                retry_after_seconds=(
                    14400.0 if re.search(r"insufficient[ _]balance", " ".join(safe_parts), re.I)
                    else self._retry_after(headers) or body_retry),
            )
        if status == 402 or any(marker in lowered_detail for marker in (
            "insufficient balance",
            "insufficient_balance",
            "billing quota",
            "payment required",
        )):
            # A compatibility retry cannot repair an empty provider balance.
            # Keep the model out of the short-lived provider instances for an
            # hour; restarting the program after topping up clears the state.
            raise ProviderQuotaUnavailable(
                f"provider billing/quota unavailable for {self.config.name} "
                f"(HTTP {status}) {detail}".strip(),
                retry_after_seconds=3600.0,
            )
        if status == 401:
            raise ProviderAuthError(
                f"authentication rejected by {self.config.name} "
                f"(HTTP 401) {detail}".strip()
            )
        if status == 403:
            # Distinct from 401: a WAF/proxy 403 looks nothing like a bad key,
            # and the usual cause is transport shape rather than credentials.
            raise ProviderAuthError(
                f"request forbidden (HTTP 403) {detail}. If curl works but "
                "this does not, check system proxy settings "
                "(ai.models.<name>.disable_system_proxy) or a blocking "
                "network filter".strip()
            )
        if status in (404, 410) or self._is_model_missing(text):
            # A RETIRED MODEL IS GONE FOR THE RUN, NOT A BAD REQUEST. NVIDIA
            # answered 410 for a withdrawn id all night (2026-11-10) and the
            # route never moved to its next model: out for this process, so
            # the next call rotates into the same key's fallback_models.
            try:
                from .session_health import disable_for_run
                disable_for_run(self.config, f"model gone (HTTP {status})")
            except Exception:  # noqa: BLE001
                pass
            raise ProviderUnavailable(
                f"model {self.config.model!r} is unavailable "
                f"(HTTP {status}) {detail}".strip()
            )
        # THE MODEL IS DOWN, THE REQUEST IS FINE. NVIDIA answers 400 "DEGRADED
        # function cannot be invoked" for a model it has switched off (nemotron-3
        # -ultra, 2026-12-20, also behind Kilo's "Provider returned error"); read
        # as a bad request it was asked first at every question all day.
        if status == 400 and re.search(r"DEGRADED function|cannot be invoked|provider returned error", text or "", re.I):
            from .session_health import pause_route
            pause_route(self.config, 3600.0, "sağlayıcıda kapalı (DEGRADED)")
            raise ProviderUnavailable(f"model {self.config.model!r} is degraded at the provider (HTTP 400)")
        if 400 <= status < 500:
            raise ProviderBadRequest(
                f"request rejected (HTTP {status}) {detail}".strip()
            )

        error = ProviderUnavailable(
            f"upstream error (HTTP {status}) {detail}".strip()
        )
        error.retryable = True  # type: ignore[attr-defined]
        raise error

    @staticmethod
    def _is_model_missing(text: str) -> bool:
        lowered = text.casefold()
        return (
            "model_not_found" in lowered
            or "does not exist" in lowered
            or "model not found" in lowered
            or "decommissioned" in lowered
            or "has no provider supported" in lowered  # ModelScope
        )

    @staticmethod
    def _duration_seconds(raw: Any) -> float:
        """Parse Groq reset values such as ``2m59.56s`` or ``1h2m3s``."""
        text = str(raw or "").strip().casefold()
        if not text:
            return 0.0
        try:
            return max(0.0, float(text.rstrip("s")))
        except (TypeError, ValueError) as _obs_exc:
            obs.swallowed(_obs_exc, "_duration_seconds")
        matches = re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*([dhms])", text)
        if not matches:
            return 0.0
        factors = {"d": 86_400.0, "h": 3_600.0, "m": 60.0, "s": 1.0}
        return sum(float(number) * factors[unit] for number, unit in matches)

    @classmethod
    def _retry_after(cls, headers: dict[str, str]) -> float:
        normalized = {str(k).casefold(): str(v) for k, v in headers.items()}
        names = ["retry-after"]
        token_empty = normalized.get("x-ratelimit-remaining-tokens", "").strip() == "0"
        request_empty = normalized.get("x-ratelimit-remaining-requests", "").strip() == "0"
        if token_empty:
            names.append("x-ratelimit-reset-tokens")
        if request_empty:
            names.append("x-ratelimit-reset-requests")
        # Older/provider-minimal responses may omit remaining counters.
        names.extend(("x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"))
        for name in dict.fromkeys(names):
            raw = normalized.get(name)
            if not raw:
                continue
            seconds = cls._duration_seconds(raw)
            if seconds > 0:
                return seconds
        return 0.0

    def _parse_success(
        self, response: HTTPResponse, text: str, latency_ms: int, attempts: int
    ) -> ProviderResult:
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            raise ProviderInvalidResponse(
                "response body was not valid JSON"
            ) from None
        if not isinstance(data, dict):
            raise ProviderInvalidResponse("response body was not an object")

        # Gateways can commit HTTP 200 before their upstream model fails.
        # Route that error through the same retry/cooldown policy as a real
        # HTTP failure; otherwise every field pays for the same outage again.
        #
        # Measured against OpenRouter's free pool on 2026-09-08: HTTP 200,
        # no ``choices``, body {"error": {"message": "Upstream error from
        # Nvidia: Service temporarily overloaded", "code": 502}}. Read as a
        # success that became "response contained no choices" -- which reads
        # as a broken model rather than a busy one, so no cooldown was taken
        # and the log line named nothing anybody could act on.
        #
        # Only when the response carries no usable answer: a body holding both
        # a choice and an error field still has an answer in it, and throwing
        # that away costs a route for a warning.
        if data.get("error") and not data.get("choices"):
            error = data["error"]
            raw_code = error.get("code") if isinstance(error, dict) else None
            try:
                error_status = int(raw_code)
            except (TypeError, ValueError, OverflowError):
                error_status = 0
            if not 400 <= error_status <= 599:
                # Some gateways name the code instead of numbering it. A rate
                # limit misread as a generic fault takes no cooldown, so the
                # exhausted account is asked again on the very next field --
                # the one cost this whole layer exists to avoid.
                code, detail = parse_error_body(text)
                marker = f"{code} {detail}".casefold()
                if any(word in marker for word in (
                    "rate limit", "rate_limit", "ratelimit", "too many requests",
                    "quota",
                )):
                    error_status = 429
            if 400 <= error_status <= 599:
                return self._interpret(
                    HTTPResponse(error_status, response.headers, response.body),
                    latency_ms, attempts=attempts,
                )
            code, detail = parse_error_body(text)
            raise ProviderInvalidResponse(
                f"provider returned an error inside HTTP 200: {code} {detail}".strip()
            )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderInvalidResponse("response contained no choices")
        first = choices[0]
        if not isinstance(first, dict):
            raise ProviderInvalidResponse("malformed choice entry")
        message = first.get("message")
        if not isinstance(message, dict):
            raise ProviderInvalidResponse("choice contained no message")

        content = message.get("content")
        if isinstance(content, list):  # some providers return content parts
            content = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        if isinstance(content, dict):
            content = json.dumps(content, ensure_ascii=False)
        if not isinstance(content, str):
            raise ProviderInvalidResponse("message content was not text")
        # Reasoning text some models put in the content (Gemma on Google's
        # endpoint: "<thought>...</thought>", deepseek/qwen: "<think>").
        content = re.sub(r"(?is)<(thought|think)>.*?(</\1>|\Z)", "", content).strip()

        raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}

        def token_count(value: Any) -> int:
            # Optional accounting must not discard an otherwise usable answer.
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError, OverflowError):
                return 0

        details = raw_usage.get("prompt_tokens_details")
        cached = 0
        if isinstance(details, dict):
            cached = token_count(details.get("cached_tokens"))
        usage = ProviderUsage(
            input_tokens=token_count(raw_usage.get("prompt_tokens")),
            output_tokens=token_count(raw_usage.get("completion_tokens")),
            cached_tokens=cached,
            total_tokens=token_count(raw_usage.get("total_tokens")),
        )
        underlying_models: list[str] = []
        breakdown = data.get("usage_breakdown")
        breakdown_rows = (
            breakdown.get("models") if isinstance(breakdown, dict) else None
        )
        if isinstance(breakdown_rows, list):
            for row in breakdown_rows[:12]:
                if not isinstance(row, dict):
                    continue
                model_id = str(row.get("model") or "").strip()
                if model_id and model_id not in underlying_models:
                    underlying_models.append(model_id[:160])
        executed_tools = message.get("executed_tools")
        executed_tool_count = (
            len(executed_tools) if isinstance(executed_tools, list) else 0
        )

        return ProviderResult(
            model=str(data.get("model") or self.config.model),
            content=content,
            usage=usage,
            latency_ms=latency_ms,
            request_id=str(
                response.headers.get("x-request-id")
                or response.headers.get("x-groq-request-id")
                or data.get("id")
                or ""
            ),
            finish_reason=str(first.get("finish_reason") or ""),
            raw_status="ok",
            attempts=attempts,
            underlying_models=tuple(underlying_models),
            executed_tool_count=executed_tool_count,
        )


class OllamaCompatibleProvider(OpenAICompatibleProvider):
    """OpenAI-compatible local Ollama with bounded, lazy model discovery.

    V79 installations often have Ollama installed but keep the local route
    disabled and the model id at REPLACE_ME.  Discovery is performed only when
    every earlier provider failed and the local route is actually called, so
    normal cloud-backed applications pay no local startup probe cost.
    """

    _preferred_models = (
        "qwen3:4b",
        "qwen3.5:4b",
        "gemma3:4b",
        "llama3.2:3b",
        "qwen2.5:3b",
        "qwen2.5:7b",
        "qwen3:8b",
    )
    _reject_tokens = (
        "embed", "rerank", "clip", "whisper", "vision", "cloud", "coder",
    )

    @classmethod
    def _select_model(cls, rows: list[dict[str, Any]]) -> str:
        candidates: list[tuple[str, int]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("model") or "").strip()
            folded = name.casefold()
            if not name or any(token in folded for token in cls._reject_tokens):
                continue
            try:
                size = int(row.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            # The target PC has enough system RAM for a compact model, but a
            # surprise 20-70B auto-selection would make browser automation
            # effectively stall.  Prefer models up to roughly 8 GB on disk.
            if size > 8_000_000_000:
                continue
            candidates.append((name, size))

        for preferred in cls._preferred_models:
            for name, _size in candidates:
                folded = name.casefold()
                if folded == preferred or folded.startswith(f"{preferred}-"):
                    return name
        if candidates:
            # Unknown chat models: the smallest bounded model is the safest
            # last resort on an older laptop.
            return min(candidates, key=lambda item: item[1] or 8_000_000_000)[0]
        return ""

    def _discover_model(self) -> None:
        configured = str(self.config.model or "").strip()
        if configured and configured.casefold() not in {"auto", "replace_me"}:
            return
        base = str(self.config.base_url or "").strip().rstrip("/")
        root = base[:-3] if base.casefold().endswith("/v1") else base
        url = f"{root.rstrip('/')}/api/tags"
        request = urllib.request.Request(url=url, method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=1.5) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            raise ProviderUnavailable(
                f"local Ollama endpoint is unavailable: {_redact(str(exc))}",
                attempts=0,
            ) from None
        rows = payload.get("models") if isinstance(payload, dict) else None
        selected = self._select_model(rows if isinstance(rows, list) else [])
        if not selected:
            raise ProviderUnavailable(
                "Ollama is running but no suitable local chat model is installed; "
                "install qwen3:4b",
                attempts=0,
            )
        self.config = replace(self.config, model=selected)

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        difficult: bool = False,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        has_image: bool = False,
        time_budget_seconds: float | None = None,
        temperature: float | None = None,
    ) -> ProviderResult:
        started = time.monotonic()
        self._discover_model()
        return super().complete(
            messages,
            difficult=difficult,
            json_schema=json_schema,
            max_tokens=max_tokens,
            has_image=has_image,
            temperature=temperature,
            time_budget_seconds=(
                max(0.0, time_budget_seconds - (time.monotonic() - started))
                if time_budget_seconds is not None else None
            ),
        )


# --------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------


def build_provider_factory(config, transport: Transport | None = None):
    """One source of truth for provider retry behaviour.

    Retry limits come from BudgetConfig and the timeout from ModelConfig, so
    there is no dead ``max_retries`` on one object contradicting the value the
    provider actually uses.
    """

    def factory(model_key: str, model: ModelConfig | None):
        resolved = model or config.models.get(model_key)
        if resolved is None:
            raise ProviderUnavailable(f"no model configured for {model_key!r}")
        provider_class = (
            OllamaCompatibleProvider
            if str(resolved.provider or "").casefold() == "ollama"
            else OpenAICompatibleProvider
        )
        return provider_class(
            resolved,
            transport
            or UrllibTransport(
                disable_system_proxy=resolved.disable_system_proxy
            ),
            max_short_retry_after_seconds=(
                config.budget.max_short_retry_after_seconds
            ),
            max_retries=config.budget.max_provider_retry_per_call,
            retry_time_budget_seconds=getattr(
                config.budget, "retry_time_budget_seconds", 8.0
            ),
            outage_cooldown_seconds=getattr(
                config.budget, "provider_outage_cooldown_seconds", 60.0
            ),
            shared_rate_limit_cooldown=(transport is None),
        )

    return factory
