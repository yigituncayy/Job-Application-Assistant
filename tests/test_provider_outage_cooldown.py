from __future__ import annotations

"""Regression tests for time burnt on a provider that is already down.

Measured on real runs. A 429 has always started a shared cooldown, so the
same run went 1.5s -> 0.2s -> 0.0s ("provider cooldown active"). A 5xx or a
timeout started nothing, so every field paid the full request again:

    20260902-215541  gemini unavailable after 18.5s: HTTP 503
    20260902-215541  gemini unavailable after  6.5s: HTTP 503
    20260903-021630  gemini unavailable after 40.5s: HTTP 503

These pin the asymmetry closed, and pin the two things that must NOT change:
a transient outage may not silence a provider for long, and a 429's own
retry-after still wins.
"""

import pytest

from app.external.local_engine.ai.config import ModelConfig
from app.external.local_engine.ai.provider import (
    HTTPResponse,
    OpenAICompatibleProvider,
    ProviderRateLimited,
    ProviderUnavailable,
)


class _Transport:
    """Answers every request with one canned status."""

    def __init__(self, status: int, body: bytes = b"{}", headers=None) -> None:
        self.status = status
        self.body = body
        self.headers = headers or {}
        self.calls = 0

    def post(self, url, *, headers, body, timeout):
        self.calls += 1
        return HTTPResponse(status=self.status, headers=dict(self.headers), body=self.body)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _clean_cooldowns():
    OpenAICompatibleProvider.clear_rate_limit_cooldowns()
    yield
    OpenAICompatibleProvider.clear_rate_limit_cooldowns()


def _provider(transport, clock, **kwargs):
    config = ModelConfig(
        name="gemini",
        base_url="https://generativelanguage.example/v1",
        model="gemini-flash",
        api_key_env="",
    )
    kwargs.setdefault("max_retries", 0)
    return OpenAICompatibleProvider(
        config,
        transport,
        shared_rate_limit_cooldown=True,
        sleep=lambda _seconds: None,
        monotonic=clock,
        **kwargs,
    )


def _ask(provider):
    return provider.complete([{"role": "user", "content": "hi"}])


def test_a_503_is_only_paid_for_once():
    """The reported waste: 18.5s, then 6.5s again on the very next field."""
    transport = _Transport(503)
    clock = _Clock()

    with pytest.raises(ProviderUnavailable):
        _ask(_provider(transport, clock))
    assert transport.calls == 1

    # A new provider object per field is the real routing pattern; the
    # cooldown is shared by API origin precisely so that still works.
    with pytest.raises(ProviderUnavailable) as second:
        _ask(_provider(transport, clock))
    assert transport.calls == 1, "the second field reached the network again"
    assert "outage cooldown" in str(second.value)


def test_the_outage_is_reported_as_an_outage_not_a_rate_limit():
    """The operator reads these lines; a 503 must not be logged as a 429."""
    clock = _Clock()
    with pytest.raises(ProviderUnavailable):
        _ask(_provider(_Transport(503), clock))
    with pytest.raises(ProviderUnavailable) as exc:
        _ask(_provider(_Transport(503), clock))
    assert exc.value.category == "unavailable"


def test_the_provider_is_tried_again_once_the_cooldown_expires():
    """5xx is usually transient. Silencing a provider for the whole run
    would trade one wasted wait for a permanently degraded application."""
    clock = _Clock()
    with pytest.raises(ProviderUnavailable):
        _ask(_provider(_Transport(503), clock, outage_cooldown_seconds=60.0))

    clock.advance(61.0)
    ok = _Transport(
        200,
        body=b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}]}',
    )
    result = _ask(_provider(ok, clock, outage_cooldown_seconds=60.0))
    assert ok.calls == 1
    assert result.content


def test_a_missing_model_does_not_start_a_cooldown():
    """404 model-not-found returns instantly, so there is nothing to save,
    and suppressing it would hide a real configuration mistake."""
    transport = _Transport(
        404, body=b'{"error":{"message":"model not found","code":"model_not_found"}}'
    )
    clock = _Clock()
    with pytest.raises(ProviderUnavailable):
        _ask(_provider(transport, clock))
    with pytest.raises(ProviderUnavailable):
        _ask(_provider(transport, clock))
    assert transport.calls == 2


def test_a_rate_limit_still_reports_itself_as_one():
    """A 429 carries the upstream's own retry-after and keeps its label."""
    transport = _Transport(429, headers={"retry-after": "30"})
    clock = _Clock()
    with pytest.raises(ProviderRateLimited):
        _ask(_provider(transport, clock))
    with pytest.raises(ProviderRateLimited) as exc:
        _ask(_provider(transport, clock))
    assert transport.calls == 1
    assert exc.value.from_cooldown is True


def test_a_rate_limit_after_an_outage_takes_over_the_label():
    clock = _Clock()
    with pytest.raises(ProviderUnavailable):
        _ask(_provider(_Transport(503), clock, outage_cooldown_seconds=5.0))
    clock.advance(6.0)
    with pytest.raises(ProviderRateLimited):
        _ask(_provider(_Transport(429, headers={"retry-after": "30"}), clock))
    with pytest.raises(ProviderRateLimited):
        _ask(_provider(_Transport(429), clock))


def test_an_isolated_transport_never_touches_the_shared_cooldown():
    """Unit fixtures must not leak process-wide state into each other."""
    transport = _Transport(503)
    clock = _Clock()
    for _ in range(3):
        provider = _provider(transport, clock)
        provider.shared_rate_limit_cooldown = False
        with pytest.raises(ProviderUnavailable):
            _ask(provider)
    assert transport.calls == 3
class _SlowTransport(_Transport):
    """A provider that stalls before answering, like the one in the log."""

    def __init__(self, status, clock, stall_seconds, **kwargs):
        super().__init__(status, **kwargs)
        self.clock = clock
        self.stall_seconds = float(stall_seconds)

    def post(self, url, *, headers, body, timeout):
        self.clock.advance(self.stall_seconds)
        return super().post(url, headers=headers, body=body, timeout=timeout)


def test_a_slow_outage_is_not_retried():
    """20260903-021630: gemini stalled ~20s, answered 503, was retried, and
    stalled another 20s -- 40.5s of a 75s cascade with six routes left."""
    clock = _Clock()
    transport = _SlowTransport(503, clock, 20.0)
    provider = _provider(transport, clock, max_retries=1, retry_time_budget_seconds=8.0)
    with pytest.raises(ProviderUnavailable):
        _ask(provider)
    assert transport.calls == 1, "a 20s failure was paid for twice"


def test_a_fast_outage_keeps_its_retry():
    """A 5xx that comes back immediately is exactly what a retry is for."""
    clock = _Clock()
    transport = _SlowTransport(503, clock, 0.2)
    provider = _provider(transport, clock, max_retries=1, retry_time_budget_seconds=8.0)
    with pytest.raises(ProviderUnavailable):
        _ask(provider)
    assert transport.calls == 2


def test_the_attempt_ceiling_still_applies_to_a_fast_failure():
    """The time budget loosens nothing: max_retries remains the upper bound."""
    clock = _Clock()
    transport = _SlowTransport(503, clock, 0.01)
    provider = _provider(transport, clock, max_retries=1, retry_time_budget_seconds=600.0)
    with pytest.raises(ProviderUnavailable):
        _ask(provider)
    assert transport.calls == 2


def test_remaining_field_budget_caps_transport_and_its_retry():
    """The observed slow 503 must not renew the caller's remaining budget."""
    clock = _Clock()

    class RecordingTransport(_SlowTransport):
        timeouts = []

        def post(self, url, *, headers, body, timeout):
            self.timeouts.append(timeout)
            return super().post(url, headers=headers, body=body, timeout=timeout)

    transport = RecordingTransport(503, clock, 0.2)
    provider = _provider(transport, clock, max_retries=1, retry_time_budget_seconds=8.0)
    with pytest.raises(ProviderUnavailable):
        provider.complete([{"role": "user", "content": "x"}], time_budget_seconds=0.3)
    assert transport.timeouts == pytest.approx([0.3, 0.1])


def test_exhausted_field_budget_never_starts_an_http_request():
    from app.external.local_engine.ai.provider import ProviderTimeout

    transport = _Transport(503)
    with pytest.raises(ProviderTimeout):
        _provider(transport, _Clock()).complete([], time_budget_seconds=0)
    assert transport.calls == 0


# ---------------------------------------------------------------------------
# The 200 that is really a 502
# ---------------------------------------------------------------------------

#: Captured verbatim from OpenRouter's free pool on 2026-09-08, reproduced
#: twice in six calls with the production-sized payload. HTTP 200, no choices,
#: and the real failure hidden in the body. Before this was read, the run of
#: 00:04 logged "response contained no choices" -- a sentence that names the
#: parser, not the outage -- and took no cooldown, so the next field asked the
#: overloaded account again.
UPSTREAM_502_INSIDE_200 = (
    b'{"id":"gen-1788816135-MaSBeO9LfjhGbBRgxqhN","error":{"message":'
    b'"Upstream error from Nvidia: Service temporarily overloaded","code":502}}'
)


def test_an_error_inside_a_200_is_still_an_outage():
    transport = _Transport(200, UPSTREAM_502_INSIDE_200)
    clock = _Clock()

    with pytest.raises(ProviderUnavailable) as caught:
        _ask(_provider(transport, clock))
    # The reason a person can act on, not the parser's disappointment.
    assert "502" in str(caught.value)
    assert "overloaded" in str(caught.value).casefold()


def test_a_200_wrapped_outage_earns_the_same_cooldown_as_a_real_503():
    """Otherwise the next field pays the full request again."""
    transport = _Transport(200, UPSTREAM_502_INSIDE_200)
    clock = _Clock()
    provider = _provider(transport, clock)

    with pytest.raises(ProviderUnavailable):
        _ask(provider)
    assert transport.calls == 1

    with pytest.raises(ProviderUnavailable):
        _ask(_provider(transport, clock))
    assert transport.calls == 1, "the cooldown did not cover a 200-wrapped outage"


def test_a_named_rate_limit_inside_a_200_is_read_as_a_rate_limit():
    """A gateway that names its code instead of numbering it.

    Read as a generic fault it would take no rate-limit cooldown, and the
    exhausted account would be asked again on the very next field.
    """
    body = (
        b'{"error":{"message":"Rate limit exceeded: free-models-per-day",'
        b'"code":"rate_limit_exceeded"}}'
    )
    transport = _Transport(200, body)
    clock = _Clock()

    with pytest.raises(ProviderRateLimited):
        _ask(_provider(transport, clock))


def test_an_answer_that_arrives_beside_a_warning_is_still_an_answer():
    """A body carrying both a choice and an error field has an answer in it."""
    body = (
        b'{"error":{"message":"a provider was dropped","code":502},'
        b'"choices":[{"index":0,"message":{"role":"assistant",'
        b'"content":"{\\"answer\\": \\"Yes\\"}"}}]}'
    )
    transport = _Transport(200, body)
    clock = _Clock()

    result = _ask(_provider(transport, clock))
    assert result.json() == {"answer": "Yes"}
