"""The redundancy layer: what a rate limit is allowed to cost.

Five of the shipped routes read one ``GROQ_API_KEY``. A single 429 therefore
took out ``fast`` and ``heavy`` back to back, and the run reached an
independent account with two rounds of its wall clock already spent. These
tests pin the two properties that fix it, neither of which survives being
merely written down:

* every role the budget knows is actually REACHED by some cascade, and
* no two CONSECUTIVE routes bill the same account.

The second is the one that matters at 3am. It cannot be checked by reading the
list, because the accounts live in ``config.py`` and the order lives in
``cascade.py``.
"""

from __future__ import annotations

import copy

import pytest

from app.external.local_engine.ai import cascade
from app.external.local_engine.ai.budget import ALL_ROLES
from app.external.local_engine.ai.config import INDEPENDENT_ROUTES, load_ai_config
from app.external.local_engine.ai.default_config import RECOMMENDED_AI_CONFIG


ALL_KEY_ENVS = (
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "CLOUDFLARE_API_TOKEN",
    *(route.key_env for route in INDEPENDENT_ROUTES),
)


@pytest.fixture()
def every_key(monkeypatch):
    """A machine that has been given every account this project can use."""
    for name in ALL_KEY_ENVS:
        monkeypatch.setenv(name, "test-" + name.casefold())
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "abcdef0123456789")
    monkeypatch.setenv("ENABLE_GROQ_COMPOUND", "1")
    return load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))


def _account(config, role: str) -> str:
    """Which account a role bills, or "" when the role is not configured."""
    model = config.model_for(role)
    if model is None:
        return ""
    return str(getattr(model, "api_key_env", "") or "local")


# ---------------------------------------------------------------------------
# The two invariants
# ---------------------------------------------------------------------------


def test_every_role_the_budget_knows_is_reachable():
    """A role added to ALL_ROLES and to no cascade is never asked at all.

    That failure is silent: no log line, no error, just a provider that is paid
    for and never used.
    """
    reachable = (
        set(cascade.TEXT_CASCADE_ROLES)
        | set(cascade.PROFESSIONAL_TEXT_CASCADE_ROLES)
        | set(cascade.VISION_CASCADE_ROLES)
        | set(cascade.PROFILE_CASCADE_ROLES)
    )
    assert set(ALL_ROLES) - reachable == set(), (
        "a role exists that no cascade will ever reach"
    )


def test_the_two_text_cascades_hold_exactly_the_same_roles():
    """The professional order re-ranks the routes; it must not drop one."""
    assert set(cascade.TEXT_CASCADE_ROLES) == set(
        cascade.PROFESSIONAL_TEXT_CASCADE_ROLES
    )
    assert len(cascade.TEXT_CASCADE_ROLES) == len(set(cascade.TEXT_CASCADE_ROLES))
    assert len(cascade.PROFESSIONAL_TEXT_CASCADE_ROLES) == len(
        set(cascade.PROFESSIONAL_TEXT_CASCADE_ROLES)
    )


@pytest.mark.parametrize(
    "order_name",
    [
        "TEXT_CASCADE_ROLES",
        "PROFESSIONAL_TEXT_CASCADE_ROLES",
        "PROFILE_CASCADE_ROLES",
    ],
)
def test_no_two_consecutive_routes_bill_the_same_account(every_key, order_name):
    """The route after a refusal must belong to somebody else.

    This is the whole reason the order is what it is. A 429 on Groq answers the
    NEXT route from its own cooldown in 0.0s, so a chain that pairs two Groq
    routes wastes a position rather than a second -- but it wastes the position
    that was supposed to be the fallback.
    """
    order = getattr(cascade, order_name)
    live = [(role, _account(every_key, role)) for role in order]
    live = [(role, account) for role, account in live if account]
    assert len(live) >= 6, order_name + ": too few routes configured to test"

    for (first_role, first), (second_role, second) in zip(live, live[1:]):
        assert first != second, (
            f"{order_name}: {first_role} and {second_role} both bill {first}; "
            "one rate limit takes out both"
        )


def test_the_run_has_at_least_five_independent_accounts(every_key):
    """Redundancy is counted in accounts, not in routes."""
    accounts = {
        _account(every_key, role) for role in cascade.TEXT_CASCADE_ROLES
    } - {""}
    assert len(accounts) >= 5, sorted(accounts)


# ---------------------------------------------------------------------------
# Injection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_a_key_in_the_environment_is_enough(monkeypatch, route):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv(route.key_env, "test-key")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    model = config.model_for(route.role)
    assert model is not None, route.role + " was not injected"
    assert model.api_key_env == route.key_env
    assert model.model == route.model
    # Only Groq's GPT-OSS and Gemini enforce a strict schema. Asking anyone
    # else for one loses a valid decision to a structured-output error.
    assert model.response_mode == "json_object"


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_no_key_means_no_route(monkeypatch, route):
    monkeypatch.delenv(route.key_env, raising=False)
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    assert config.model_for(route.role) is None


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_the_operator_can_switch_one_off(monkeypatch, route):
    monkeypatch.setenv(route.key_env, "test-key")
    monkeypatch.setenv("ENABLE_" + route.env_prefix, "0")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    assert config.model_for(route.role) is None


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_an_explicit_empty_route_is_still_an_opt_out(monkeypatch, route):
    """The same contract every other injected route already honours."""
    monkeypatch.setenv(route.key_env, "test-key")
    raw = copy.deepcopy(RECOMMENDED_AI_CONFIG)
    raw["routing"][route.role] = ""
    config = load_ai_config(raw)
    assert config.model_for(route.role) is None


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_the_model_id_is_never_frozen_into_the_code(monkeypatch, route):
    """A renamed model must be a five-second env change, not a release.

    Every vendor here has renamed a model with no warning, and a 404 costs the
    whole route until somebody edits Python.
    """
    monkeypatch.setenv(route.key_env, "test-key")
    monkeypatch.setenv(route.env_prefix + "_MODEL", "some-new-id")
    monkeypatch.setenv(route.env_prefix + "_BASE_URL", "https://example.test/v1/")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    model = config.model_for(route.role)
    assert model is not None
    assert model.model == "some-new-id"
    assert model.base_url == "https://example.test/v1"


def test_each_route_meters_its_own_model(every_key):
    """One vendor's two models are two buckets.

    api.groq.com already needs this: a Qwen 429 must not suppress GPT-OSS.
    """
    groups = [
        str(every_key.model_for(route.role).rate_limit_group or "")
        for route in INDEPENDENT_ROUTES
    ]
    assert all(groups), "an unlabelled bucket joins the shared default"
    assert len(set(groups)) == len(groups)


# ---------------------------------------------------------------------------
# Transport compatibility
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_the_completion_cap_uses_the_name_these_endpoints_document(
    monkeypatch, route
):
    """``max_completion_tokens`` is a later OpenAI addition.

    These compatibility layers document ``max_tokens``; sending the newer name
    risks an unbounded completion or a 400, and a 400 costs the whole route.
    """
    from app.external.local_engine.ai.provider import OpenAICompatibleProvider

    monkeypatch.setenv(route.key_env, "test-key")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    model = config.model_for(route.role)
    payload = OpenAICompatibleProvider(model).build_payload(
        [{"role": "user", "content": "json please"}]
    )
    assert "max_tokens" in payload
    assert "max_completion_tokens" not in payload


def test_a_glm_route_is_told_not_to_think(monkeypatch):
    """GLM reasons by default and will spend the whole budget doing it.

    Measured live on glm-4.7-flash: three of five pings returned HTTP 200 with
    finish_reason="length", content="" and the entire 320-token budget consumed
    by reasoning_content. That is a route paid for and answering nothing, and
    the layer above can only read it as invalid_response. It also takes
    ``thinking`` rather than ``reasoning_effort``, so sending the parameter this
    project uses everywhere else would reach GLM as an unknown field.
    """
    from app.external.local_engine.ai.provider import OpenAICompatibleProvider

    monkeypatch.setenv("ZAI_API_KEY", "test-key")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    provider = OpenAICompatibleProvider(config.model_for("zai"))

    for difficult in (False, True):
        payload = provider.build_payload(
            [{"role": "user", "content": "json"}], difficult=difficult
        )
        assert payload.get("thinking") == {"type": "disabled"}, difficult
        assert "reasoning_effort" not in payload
        assert "reasoning_format" not in payload


def test_an_operator_can_turn_glm_thinking_back_on(monkeypatch):
    """The switch is a config value, not a hardcoded vendor opinion."""
    from app.external.local_engine.ai.provider import OpenAICompatibleProvider

    monkeypatch.setenv("ZAI_API_KEY", "test-key")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    model = config.model_for("zai")
    model.reasoning_effort_normal = "high"
    payload = OpenAICompatibleProvider(model).build_payload(
        [{"role": "user", "content": "json"}]
    )
    assert payload.get("thinking") == {"type": "enabled"}


def test_a_route_never_waits_longer_than_its_own_successes_need(monkeypatch):
    """Z.ai's free tier answers fast or not at all.

    Four probes: 3.3s, 5.4s, 6.8s, and three non-answers -- twice HTTP 429
    "temporarily overloaded", once a full 45s read timeout. It sits SECOND in
    the text cascade, where 45s is more than half the whole field budget spent
    learning nothing. The bound is generous against every success measured and
    still leaves the routes after it their share of the clock.
    """
    monkeypatch.setenv("ZAI_API_KEY", "test-key")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    model = config.model_for("zai")
    assert model.read_timeout <= 30.0, (
        "a frequently-overloaded route this early in the cascade cannot hold "
        "the field for a full default timeout"
    )
    assert model.read_timeout >= 3 * 6.8, "below the slowest success measured"


# ---------------------------------------------------------------------------
# Completion budgets
# ---------------------------------------------------------------------------


def test_a_groq_route_keeps_its_small_ceiling():
    """Groq counts max_tokens as REQUESTED against a tokens-per-minute limit.

    Measured on a live run: "Limit 8000, Used 6983, Requested 3075", which left
    room for about three fields a minute and stalled the ordered cursor before
    it reached the CV upload. A generous ceiling costs throughput there even
    when it goes unused, which is why the call-site numbers are floors and the
    Groq routes are configured below them.
    """
    from app.external.local_engine.ai.config import ModelConfig
    from app.external.local_engine.ai.runtime import completion_budget

    groq = ModelConfig(name="groq_qwen", max_completion_tokens=240)
    assert completion_budget(groq, 700) == 700
    assert completion_budget(groq, 400) == 400


def test_a_reasoning_route_gets_the_budget_its_config_asks_for():
    """Thinking is charged to the answer, and the shortfall is silent.

    nvidia/nemotron-3-super writes ~600 tokens of reasoning_content. At the
    hardcoded 700 a production-sized free-text probe came back out=700 with a
    truncated object -- an HTTP 200 the parser can only report as invalid, on
    the one field type that costs the most to reach.
    """
    from app.external.local_engine.ai.config import ModelConfig
    from app.external.local_engine.ai.runtime import completion_budget

    nvidia = ModelConfig(name="nvidia_nim", max_completion_tokens=1100)
    assert completion_budget(nvidia, 700) == 1100
    assert completion_budget(nvidia, 400) == 1100


@pytest.mark.parametrize("route", INDEPENDENT_ROUTES, ids=lambda r: r.role)
def test_no_independent_route_is_quietly_capped_below_its_config(
    monkeypatch, route
):
    """A budget set beside the endpoint must reach the request.

    Every one of these was configured deliberately -- openrouter at 1400
    because it is the long-context free-text route, nvidia at 1100 because it
    reasons -- and every one of them was being sent 700 by a constant written
    when Groq and Gemini were the only routes there were.
    """
    from app.external.local_engine.ai.runtime import completion_budget

    monkeypatch.setenv(route.key_env, "test-key")
    config = load_ai_config(copy.deepcopy(RECOMMENDED_AI_CONFIG))
    model = config.model_for(route.role)
    assert completion_budget(model, 700) >= model.max_completion_tokens
    assert completion_budget(model, 400) >= model.max_completion_tokens
