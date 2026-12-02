"""AI configuration. Spec section 6.

Parsed from the ``ai`` section of ``external_config.json``. That file is not
hash-protected, unlike ``config.json``, so it is the correct home for this.

The API key is read from the environment only. It is never accepted from
config, never stored, and never echoed back in ``describe()``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class TriggerConfig:
    deterministic_retries_before_ai: int = 2
    stall_seconds: int = 20
    same_state_limit: int = 2


@dataclass(slots=True)
class BudgetConfig:
    max_ai_calls_per_job: int = 0
    max_field_answer_calls_per_job: int = 0
    max_page_supervisor_calls_per_job: int = 0
    max_ai_calls_per_incident: int = 3
    max_provider_retry_per_call: int = 1
    max_short_retry_after_seconds: float = 4.0
    #: How long a provider is skipped after a 5xx or a timeout. A 429
    #: has always had a cooldown; an outage had none, so every field
    #: paid the whole timeout again -- gemini answered 503 after 18.5s
    #: and then after another 6.5s on the next field of the same run.
    #: Short on purpose: 5xx is usually transient.
    provider_outage_cooldown_seconds: float = 60.0
    #: A retry is worth making only while the call has been cheap. A retry
    #: budget counted in attempts made the worst case the most expensive:
    #: gemini stalled ~20s before answering 503, the one permitted retry
    #: stalled another 20s, and one field cost 40.5s of a 75s cascade that
    #: still had six routes to ask. Counted in seconds, a fast 5xx keeps its
    #: retry -- which is what retries are for -- and a slow one does not.
    retry_time_budget_seconds: float = 8.0
    max_fast_calls_per_incident: int = 1
    max_vision_calls_per_incident: int = 1
    max_heavy_calls_per_incident: int = 1
    max_gemini_calls_per_incident: int = 1
    max_gemini_lite_calls_per_incident: int = 1
    max_compound_calls_per_incident: int = 1
    max_cloudflare_calls_per_incident: int = 1
    max_profile_calls_per_incident: int = 1
    max_local_calls_per_incident: int = 1
    max_nvidia_calls_per_incident: int = 1
    max_openrouter_calls_per_incident: int = 1
    max_qwen_calls_per_incident: int = 1
    max_postmortem_calls_per_incident: int = 1
    max_actions_per_incident: int = 4
    max_input_chars: int = 16_000
    max_observed_fields: int = 24
    max_visible_actions: int = 20
    max_recent_events: int = 10
    max_options_per_field: int = 12
    max_screenshot_width: int = 1600
    jpeg_quality: int = 70


@dataclass(slots=True)
class ModelConfig:
    name: str = ""
    provider: str = "openai_compatible"
    base_url: str = ""
    api_key_env: str = ""
    model: str = ""
    # Provider quotas are not necessarily shared by every model on one API
    # origin.  Keeping the bucket explicit prevents a Qwen 429 from blocking
    # GPT-OSS/Compound just because all three use api.groq.com.
    rate_limit_group: str = ""
    temperature: float = 0.1
    max_completion_tokens: int = 240
    supports_vision: bool = False
    #: Opt-in only. Default False so Windows/corporate system proxies are
    #: inherited, which is required on networks where the proxy is the only
    #: route out.
    disable_system_proxy: bool = False
    supports_reasoning: bool = False
    reasoning_format: str = "hidden"
    timeout_seconds: float = 20.0
    response_mode: str = "json_object"
    reasoning_effort: str = ""
    reasoning_effort_normal: str = ""
    reasoning_effort_difficult: str = ""
    reasoning_effort_recovery: str = ""
    reasoning_effort_patch: str = ""
    connect_timeout: float = 8.0
    read_timeout: float = 40.0
    #: Other models on the SAME key, each metered on its own bucket. When the
    #: current one is out of quota the route moves to the next instead of
    #: closing (session_health.rate_limited_for_run). Measured 2026-10-16:
    #: gemini-3.7-flash at its daily cap while 3.6/3.5/3-preview answered in
    #: ~3 s on the same key, and the run lost every AI field.
    fallback_models: tuple[str, ...] = ()

    @property
    def api_key(self) -> str:
        """Resolved at call time from the environment, never cached."""
        if not self.api_key_env:
            return ""
        # A key pasted with its placeholder marks ("<key>", quotes) was sent
        # as-is and answered 401 (Cohere, 2026-10-17).
        return os.environ.get(self.api_key_env, "").strip().strip("<>\"' ")

    @property
    def key_available(self) -> bool:
        return bool(self.api_key) or not self.api_key_env

    def describe(self) -> str:
        state = "key:ok" if self.key_available else f"key:MISSING({self.api_key_env})"
        return f"{self.name} model={self.model} {state}"


@dataclass(slots=True)
class AutopilotConfig:
    """Proactive AI supervision for live application forms.

    The model may reason about the whole form and may click ONLY ephemeral
    observed DOM actions through ActionExecutor. It never receives arbitrary
    selector/XPath authority. Security/account-sensitive controls stay blocked.
    """

    enabled: bool = False
    proactive_form_audit: bool = True
    preflight_before_transition: bool = True
    validation_repair_audit: bool = True
    allow_observed_clicks: bool = True
    allow_final_submit_after_preflight: bool = True
    max_audit_calls_per_job: int = 0
    max_click_calls_per_job: int = 0
    max_repair_rounds_per_step: int = 2
    min_audit_confidence: float = 0.68
    min_click_confidence: float = 0.78


@dataclass(slots=True)
class VisionConfig:
    enabled: bool = True
    only_after_text_failure: bool = True
    prefer_problem_crop: bool = True
    annotate_ephemeral_ids: bool = True
    full_page_screenshot: bool = False
    retain_debug_screenshots: bool = False
    min_confidence_for_visual_click: float = 0.85


@dataclass(slots=True)
class LearningConfig:
    enabled: bool = True
    repair_memory: bool = True
    knowledge_rules: bool = True
    answer_overrides: bool = True
    source_patching: bool = False
    auto_promote_verified_runtime_rules: bool = True
    auto_promote_safe_knowledge_rules: bool = True
    source_self_repair_enabled: bool = True
    source_auto_promote_medium_risk: bool = True
    source_patch_max_changed_lines: int = 160
    source_patch_requires_reproduction_test: bool = True
    source_patch_requires_full_external_tests: bool = True
    source_patch_requires_easy_integrity: bool = True
    max_patch_attempts_per_fingerprint: int = 2
    dry_run: bool = False


@dataclass(slots=True)
class SourceRepairConfig:
    """Stage 5 source self-repair. Two independent kill switches."""

    enabled: bool = False
    auto_promote_medium_risk: bool = False
    maintenance_enabled: bool = False
    max_candidates_per_boundary: int = 1
    max_target_files: int = 4
    max_changed_lines: int = 160
    max_source_context_chars: int = 30_000
    max_patch_output_tokens: int = 1600
    max_patch_planner_calls_per_candidate: int = 1
    require_reproduction_test: bool = True
    require_full_external_tests: bool = True
    require_all_ai_tests: bool = True
    require_easy_integrity: bool = True
    auto_rollback_on_verified_regression: bool = False
    artifact_dir: str = "data/ai_patch_artifacts"
    backup_dir: str = "data/ai_patch_backups"
    staging_dir: str = "data/ai_patch_staging"


@dataclass(slots=True)
class AIConfig:
    enabled: bool = False
    repair_db: str = "data/ai_repair.db"
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)
    autopilot: AutopilotConfig = field(default_factory=AutopilotConfig)
    learning: LearningConfig = field(default_factory=LearningConfig)
    source_repair: SourceRepairConfig = field(
        default_factory=SourceRepairConfig
    )
    routing: dict[str, str] = field(default_factory=dict)
    models: dict[str, ModelConfig] = field(default_factory=dict)

    #: Offline-safe regression modules. Browser-dependent modules are excluded
    #: deliberately: a missing Playwright browser is an environment condition,
    #: not a patch regression, and letting it block every promotion would
    #: deadlock self-repair on any machine without browsers installed.
    regression_modules: list[str] = field(
        default_factory=lambda: [
            "tests/test_external_core.py",
            "tests/test_external_field_hardening_v40.py",
            "tests/test_location_city_v37.py",
            "tests/test_salary_policy.py",
            "tests/test_v39_resilience.py",
            "tests/test_v42_missing_form_answers.py",
            "tests/test_v42_pipeline_recovery.py",
            "tests/test_v43_success_accounts.py",
            "tests/test_v44_resilience.py",
        ]
    )

    def model_for(self, route: str) -> ModelConfig | None:
        key = self.routing.get(route, "")
        return self.models.get(key)

    def preflight(self) -> list[str]:
        """Configuration problems that should be reported loudly at startup.

        A wrong model id or an unset key otherwise shows up as a 404 or 401 on
        every recovery attempt, which reads like a broken recovery layer rather
        than a broken config.
        """
        problems: list[str] = []
        if not self.enabled:
            return problems
        cloudflare_account = str(
            os.environ.get("CLOUDFLARE_ACCOUNT_ID") or ""
        ).strip()
        cloudflare_token = str(
            os.environ.get("CLOUDFLARE_API_TOKEN")
            or os.environ.get("CLOUDFLARE_API_KEY")
            or ""
        ).strip()
        if bool(cloudflare_account) != bool(cloudflare_token):
            problems.append(
                "Cloudflare fallback needs both CLOUDFLARE_ACCOUNT_ID and "
                "CLOUDFLARE_API_TOKEN"
            )
        elif cloudflare_account and not re.fullmatch(
            r"[A-Za-z0-9_-]{8,128}", cloudflare_account
        ):
            problems.append("CLOUDFLARE_ACCOUNT_ID has an invalid format")
        for route, key in self.routing.items():
            # An empty route is an explicit provider opt-out, not a broken
            # configuration. V88 uses this for the disabled local fallback.
            if not str(key or "").strip():
                continue
            model = self.models.get(key)
            if model is None:
                problems.append(f"routing.{route} -> unknown model '{key}'")
                continue
            if not model.model:
                problems.append(f"models.{key}.model is empty")
            if not model.base_url:
                problems.append(f"models.{key}.base_url is empty")
            if "REPLACE" in model.base_url or "REPLACE" in model.model:
                problems.append(
                    f"models.{key} still contains a REPLACE placeholder"
                )
            if model.api_key_env and not model.api_key:
                problems.append(
                    f"models.{key} needs env var {model.api_key_env} "
                    "(set it as a user environment variable, then open a new terminal)"
                )
        return problems


def _as_bool(value: Any, default: bool) -> bool:
    return bool(value) if isinstance(value, bool) else default


def _env_models(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """A comma list from the environment, else ``default``."""
    raw = str(os.environ.get(name) or "").strip()
    if not raw:
        return tuple(default)
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _env_enabled(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().casefold() not in {"0", "false", "no", "off", "disabled"}


@dataclass(frozen=True, slots=True)
class IndependentRoute:
    """One OpenAI-compatible endpoint on its own account.

    Every field here is a default the environment may override, because the
    one thing this project must never encode is a vendor's current catalogue.
    A model id that has been renamed answers 404, which the provider layer
    turns into ``ProviderUnavailable`` -- ``hard``, so the cascade moves on to
    the next account instead of retrying. That is a survivable Tuesday, and it
    is why ``<PREFIX>_MODEL`` exists rather than a code change.
    """

    role: str
    model_key: str
    env_prefix: str
    base_url: str
    model: str
    max_completion_tokens: int = 900
    timeout_seconds: float = 45.0
    read_timeout: float = 60.0
    supports_reasoning: bool = False
    #: Empty means "leave the model's own default alone". "none" is a request
    #: to switch reasoning OFF, which provider.py renders in whatever parameter
    #: the vendor actually takes -- reasoning_effort on some, ``thinking`` on
    #: GLM. It exists because a route that spends its whole completion budget
    #: thinking returns an empty string, and an empty string costs a route.
    reasoning_effort: str = ""
    #: Same key, separately metered models, tried in order when ``model`` is
    #: out of quota or too slow (see ModelConfig.fallback_models).
    fallback_models: tuple[str, ...] = ()
    #: Another route's key: a second position on the same account whose
    #: models are metered on their own (NVIDIA meters every model apart).
    api_key_env: str = ""
    #: Answers without any key (anonymous, per-IP limits). Bound always; a key
    #: installed under ``key_env`` is still sent when present.
    keyless: bool = False
    #: The account answers nothing for free today (402 / used-up allowance):
    #: bound only with ``ENABLE_<PREFIX>=1``, so no start asks it again.
    opt_in: bool = False

    @property
    def key_env(self) -> str:
        return self.api_key_env or f"{self.env_prefix}_API_KEY"


#: The redundancy layer. Each entry is a different company, a different key and
#: a different rate-limit bucket -- which is the only property that makes it
#: worth the extra route.
#:
#: **Every default here is free to obtain and free to call.** This bot applies
#: for jobs on a laptop; a fallback that needs a card is a fallback that will
#: not be installed, and an uninstalled fallback is the manual stop it was
#: supposed to prevent. MiniMax and Moonshot have no free API tier at all --
#: their models are reached through OpenRouter's ``:free`` pool instead, which
#: is one key rather than two paid accounts.
#:
#: Free is necessary and not sufficient. Z.ai's free GLM Flash route was here
#: and has been removed: with ``thinking`` disabled it answered correctly, and
#: it answered at a p50 of 26.9 seconds, with individual fields taking 37s and
#: two probes timing out entirely. A route that slow is not a fallback, it is a
#: stall with a correct answer at the end of it -- the cascade's whole field
#: budget is 75 seconds. Being reachable in time is part of the price of
#: admission.
#:
#: Injected on KEY PRESENCE, unlike the old ``ENABLE_DEEPSEEK`` gate: an unused
#: route is a dead branch, and a route whose key the operator has deliberately
#: installed is not one. ``ENABLE_<PREFIX>=0`` is the opt-out, and an explicit
#: ``routing`` entry in external_config.json -- empty string included -- always
#: wins over anything here.
INDEPENDENT_ROUTES: tuple[IndependentRoute, ...] = (
    IndependentRoute(
        role="nvidia",
        model_key="nvidia_nim",
        env_prefix="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        # NVIDIA's own flagship, and the only candidate that actually answered.
        # Measured against this endpoint on 2026-09-04: gpt-oss-120b is HTTP
        # 410 (retired), gpt-oss-20b and deepseek-v4-pro both exceed a 45s
        # read, nemotron-nano-3 is 404. This one returns valid JSON in ~5.9s.
        # A catalogue is not a menu of things that work; it is a list of ids.
        # gpt-oss-20b answered in 4 s on 2026-10-16 while nemotron timed out
        # at 20 s on every field; nemotron stays as the same-key fallback.
        # 2026-10-17 field probe (visa/years/degree, tools + scratch probe):
        # nemotron-3.5-super-vl 3/3 in 1.9 s is the fastest correct model on the
        # key, gpt-oss-20b 3/3 in 5.3 s follows.
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        # EVERY FREE MODEL ON THE KEY IS A SPARE. Each NVIDIA model is metered
        # on its own; when one is out of quota, answers garbage or times out
        # three times, the next one takes over (session_health rotation).
        # Order: correct-and-fast first, weak and slow last.
        # 2026-11-10 probe of all 84 catalogue ids (legal + years JSON):
        # nemotron-3-super-120b and llama-3.2-11b-vision answer 404 now; the
        # models that answered correctly lead the two routes below.
        fallback_models=(
            # 2026-12-02 (five real field probes): super-vl 5/5 at 6 s, ultra
            # 4/5 at 11 s. gpt-oss-20b, deepseek-v4.1-flash and gemma-4-31b are
            # gone from the catalogue; kimi-k3.1, glm-5.3-flash, minimax-m3.1,
            # mistral-large-4 and step-5 never answered within 20 s.
            "nvidia/nemotron-3-ultra-550b-a55b",
        ),
        max_completion_tokens=1100,
        supports_reasoning=True,
        # Prose answers in ~10 s; one took 33 s and came back cut-off JSON
        # (2026-10-12). A field waits behind it, so it gets 20 s, not 45.
        timeout_seconds=20.0,
    ),
    # MORE NVIDIA POSITIONS. Every model on the key is metered on its own, so
    # two more routes on other models are capacity, not a duplicate: on
    # 2026-11-10, 71 jobs stopped on PROVIDER_UNAVAILABLE with Groq,
    # OpenRouter, Gemini and Cohere at their daily limits while NVIDIA still
    # answered. They sit apart from "nvidia" in every cascade.
    IndependentRoute(
        role="nvidia_b",
        model_key="nvidia_nano_omni",
        env_prefix="NVIDIA_B",
        api_key_env="NVIDIA_API_KEY",
        base_url="https://integrate.api.nvidia.com/v1",
        # Two probes 2026-11-10: ok 4.6 s / 0.6 s. step-5 answered once
        # (5.1 s) and timed out once, so it is the spare.
        model="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        fallback_models=("poolside/laguna-xs-2.1",),    # 2026-12-02: 4/5
        max_completion_tokens=1100,
        supports_reasoning=True,
        timeout_seconds=20.0,
    ),
    IndependentRoute(
        role="nvidia_c",
        model_key="nvidia_gemma_diffusion",
        env_prefix="NVIDIA_C",
        api_key_env="NVIDIA_API_KEY",
        base_url="https://integrate.api.nvidia.com/v1",
        # 2026-12-02: diffusiongemma was withdrawn; bolt-e4b 5/5 at 1.9 s, the
        # fastest on the key. Small, so it keeps the strict gate (WEAK_ROLES).
        model="nvidia/nemotron-3.5-bolt-e4b",
        max_completion_tokens=1100,
        timeout_seconds=20.0,
    ),
    IndependentRoute(
        role="openrouter",
        model_key="openrouter_free",
        env_prefix="OPENROUTER",
        base_url="https://openrouter.ai/api/v1",
        # One key, many vendors' free pool. It held ``minimax/minimax-m3:free``
        # until 2026-09-08, when the run of 00:04 got HTTP 404 on a Greenhouse
        # field: "This model is unavailable for free. The paid version is
        # available now". A free tier can be WITHDRAWN, which the 404 handling
        # survives -- the cascade stepped to the next account -- but a route
        # that 404s every time is a position spent on nothing.
        #
        # Of the 16 ``:free`` ids OpenRouter listed that day, all but two were
        # unusable HERE: the two Gemma 4s answered 429 upstream on every
        # attempt, Liquid and dots-3 returned an empty string, Ling rejected
        # ``response_format`` with a 400, the Inkling pair is 403 outside an
        # "agentic harness", and nemotron-3-ultra-550b answered correctly in
        # 64.5 seconds against a whole-field budget of 75.
        #
        # This one graded 5/5 usable on ``tools/ai_health.py --sequential``
        # (p50 9.1s, free-text 22.1s). The concurrent run grades 3-4/5 purely
        # because the free pool allows 20 requests a minute and the harness
        # asks five at once -- that is the harness, not the route.
        #
        # It is the SAME model the ``nvidia`` route runs on NVIDIA's own
        # account, which is why the two are no longer adjacent in any cascade:
        # a second copy of one model is a quota fallback, not a second opinion,
        # so something else is asked in between.
        # 2026-10-25: nemotron-3-super:free went 404 (withdrawn). Probed the
        # :free list again: gemma-4-31b 1.3s, nemotron-3.5-super-vl 2.4s,
        # north-mini 2.8s answered (flint: empty content on the real prompt,
        # gemma: upstream 429). Each model is metered on its own bucket, so
        # the rest are this key's spares.
        # 2026-12-02: nano-omni 5/5 at 5 s, ernie-5.5 4/4 at 3 s, super-vl 5/5
        # at 7-15 s. north-mini:free withdrawn, both gemmas 429 upstream.
        model="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        fallback_models=(
            "baidu/ernie-5.5-flash-preview:free",
            "nvidia/nemotron-3.5-super-vl:free",
        ),
        max_completion_tokens=2400,
        timeout_seconds=25.0,
        read_timeout=30.0,
    ),
    IndependentRoute(
        role="qwen",
        model_key="dashscope_qwen",
        env_prefix="DASHSCOPE",
        # Alibaba's own endpoint, which is a DIFFERENT quota from the Qwen
        # already routed here through Groq. Same family of model, separate
        # account -- that is the whole reason it earns a slot. Its free
        # allowance is the one here that expires (new-account quota, 90 days),
        # so it sits late in the order and nothing depends on it.
        base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        model="qwen3.6-coder",
        max_completion_tokens=1000,
    ),
    # ---- Free accounts that bind the moment their key is installed. ----
    # Not yet measured here (no key on this machine when they were added):
    # run ``python tools/ai_health.py`` after installing one, and move it up
    # in cascade.py only on measured speed. Ids are overridable with
    # <PREFIX>_MODEL; a renamed id answers 404 and the cascade steps on.
    IndependentRoute(
        role="mistral",
        model_key="mistral_free",
        env_prefix="MISTRAL",
        # La Plateforme "Experiment" plan: free, no card, ~1 req/s.
        base_url="https://api.mistral.ai/v1",
        model="mistral-small-latest",
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="sambanova",
        model_key="sambanova_free",
        env_prefix="SAMBANOVA",
        # SambaNova Cloud free tier: ~200K tokens/day per model.
        base_url="https://api.sambanova.ai/v1",
        # 2026-12-02: 402 on every model ("payment method required").
        model="gpt-oss-120b",
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
        opt_in=True,
    ),
    IndependentRoute(
        role="zai",
        model_key="zai_glm_flash",
        env_prefix="ZAI",
        # Z.ai GLM Flash: free, one concurrent request. Removed once for a
        # 26.9 s p50; kept late and bounded so it can never stall a field.
        base_url="https://api.z.ai/api/paas/v4",
        # 2026-12-02: 4.5-flash 5/5 at ~5 s; 4.6v-flash "overloaded" (1305);
        # 4.7-flash picked a permit the applicant does not hold -- not used.
        model="glm-4.5-flash",
        fallback_models=("glm-4.6v-flash",),
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
        # provider.py renders this as thinking=disabled for GLM; without
        # supports_reasoning nothing is sent and GLM spends the budget thinking.
        supports_reasoning=True,
        reasoning_effort="none",
    ),
    IndependentRoute(
        role="siliconflow",
        model_key="siliconflow_free",
        env_prefix="SILICONFLOW",
        # SiliconFlow: the small Qwen models are billed at zero.
        base_url="https://api.siliconflow.com/v1",
        # 2026-12-02: 402 on every model.
        model="Qwen/Qwen3-8B",
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
        opt_in=True,
    ),
    IndependentRoute(
        role="cohere",
        model_key="cohere_trial",
        env_prefix="COHERE",
        # Cohere's OpenAI-compatible endpoint. Trial keys: ~20 calls/min and
        # ~1000/month, so it sits near the end of every cascade. Field probe
        # 2026-10-17: command-a-plus 2/2 (3.5 s), aya-vision-32b 2/2.
        base_url="https://api.cohere.ai/compatibility/v1",
        model="command-a-plus-05-2026",
        fallback_models=("c4ai-aya-vision-32b", "command-a-03-2025", "command-r-plus-08-2024"),
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    # ---- 2026-11-11: no-key public endpoints (anonymous, per-IP limits). ----
    # OVHcloud AI Endpoints (EU-hosted): anonymous use is 2 req/min per IP PER
    # MODEL, so every model below is its own bucket; the 429 rotation walks
    # them. Probe 2026-11-11 (legal JSON): gpt-oss-120b 2.4 s, Mistral-Small
    # 0.5 s, Qwen2.5-VL-72B 0.5 s, Qwen3.6-27B 6.1 s, gpt-oss-20b 4.9 s;
    # Llama-3.3-70B and Qwen3.8-27B timed out, Qwen3.5-397B answered empty.
    IndependentRoute(
        role="ovh",
        model_key="ovh_endpoints",
        env_prefix="OVH",
        base_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        # 2026-12-02: anonymous use answers ONE call per model, then 429 until
        # the month ends. Opt in with a key (OVH_API_KEY + ENABLE_OVH=1).
        opt_in=True,
        model="gpt-oss-120b",
        fallback_models=(
            "gpt-oss-20b",
        ),
        max_completion_tokens=1100,
        supports_reasoning=True,
        timeout_seconds=20.0,
        read_timeout=25.0,
        keyless=True,
    ),
    # Kilo Code gateway: free models with no key, 200 req/hour per IP.
    # kilo-auto/free 1.7-2.6 s, nemotron nano-omni:free 1.4 s (2026-11-11);
    # nemotron-ultra:free and super-vl:free returned empty content.
    IndependentRoute(
        role="kilo",
        model_key="kilo_free",
        env_prefix="KILO",
        base_url="https://api.kilo.ai/api/gateway",
        model="kilo-auto/free",
        # 2026-12-02: auto 4/4 at 2-4 s, nano-omni 5/5 at 4-8 s, ultra 5/5 at
        # 10 s, ernie 3/3 then 429; dots-3 withdrawn.
        fallback_models=(
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "baidu/ernie-5.5-flash-preview:free",
        ),
        max_completion_tokens=1100,
        timeout_seconds=20.0,
        read_timeout=25.0,
        keyless=True,
    ),
    # ---- 2026-11-11: Chinese vendors' free tiers (bind when the key is set). ----
    # Ids are best known on the day; <PREFIX>_MODEL overrides, a 404 model is
    # dropped for the run by the startup health check.
    # SECOND POSITIONS on per-model meters (same idea as nvidia_b): OVH counts
    # 2 req/min per model per IP, ModelScope 500/day per model, so other
    # models are capacity, not duplicates. They sit apart from their sibling.
    IndependentRoute(
        role="ovh_b",
        model_key="ovh_endpoints_b",
        env_prefix="OVH_B",
        base_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
        opt_in=True,  # see "ovh"
        model="Mistral-Small-3.2-24B-Instruct-2506",
        fallback_models=("Qwen2.5-VL-72B-Instruct", "Qwen3.6-27B"),
        max_completion_tokens=1100,
        timeout_seconds=20.0,
        read_timeout=25.0,
        keyless=True,
    ),
    IndependentRoute(
        role="modelscope_b",
        model_key="modelscope_free_b",
        env_prefix="MODELSCOPE_B",
        api_key_env="MODELSCOPE_API_KEY",
        base_url="https://api-inference.modelscope.ai/v1",
        # 2026-12-02: all 5/5 -- Qwen3.8-27B 3.2 s, 3.5-27B 4.3 s, 397B 4.6 s.
        model="Qwen/Qwen3.8-27B",
        fallback_models=("Qwen/Qwen3.5-27B", "Qwen/Qwen3.5-397B-A17B"),
        max_completion_tokens=900,
        supports_reasoning=True,
        reasoning_effort="none",
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="modelscope",
        model_key="modelscope_free",
        env_prefix="MODELSCOPE",
        # ModelScope API-Inference: 2000 req/day, <=500 per model, free.
        base_url="https://api-inference.modelscope.ai/v1",
        # 2026-12-02: DeepSeek and GLM now have a provider on the intl host.
        # All 5/5 at ~2.7 s; Kimi, MiniMax and Step are still refused.
        model="deepseek-ai/DeepSeek-V4.1-Flash-1017",
        fallback_models=("zai-org/GLM-5.2", "Qwen/Qwen3.5-122B-A10B", "Qwen/Qwen3.5-35B-A3B"),
        max_completion_tokens=900,
        supports_reasoning=True,
        reasoning_effort="none",
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="hunyuan",
        model_key="hunyuan_lite",
        env_prefix="HUNYUAN",
        # Tencent Hunyuan: hunyuan-lite is billed at zero.
        base_url="https://api.hunyuan.cloud.tencent.com/v1",
        model="hunyuan-lite",
        fallback_models=("hunyuan-turbos-latest",),
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="spark",
        model_key="spark_lite",
        env_prefix="SPARK",
        # iFLYTEK Spark Lite: free; the key is the console's "APIPassword".
        base_url="https://spark-api-open.xf-yun.com/v1",
        model="lite",
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="qianfan",
        model_key="qianfan_ernie_free",
        env_prefix="QIANFAN",
        # Baidu Qianfan: ERNIE Speed / Lite are free.
        base_url="https://qianfan.baidubce.com/v2",
        model="ernie-speed-128k",
        fallback_models=("ernie-lite-8k", "ernie-speed-8k"),
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="byteplus",
        model_key="byteplus_seed",
        env_prefix="BYTEPLUS",
        # BytePlus ModelArk (ByteDance, international): free token grant per
        # model on a new account.
        base_url="https://ark.ap-southeast.bytepluses.com/api/v3",
        model="deepseek-v4-1-flash-261017",
        # 2026-12-02: every model "ModelNotOpen"; activating one wants a card.
        opt_in=True,
        max_completion_tokens=900,
        supports_reasoning=True,
        reasoning_effort="none",
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
    IndependentRoute(
        role="github_models",
        model_key="github_models_free",
        env_prefix="GITHUB_MODELS",
        # GitHub Models: free with a personal access token (models:read).
        base_url="https://models.github.ai/inference",
        model="openai/gpt-4.1-mini",
        max_completion_tokens=900,
        timeout_seconds=20.0,
        read_timeout=25.0,
    ),
)


#: More Groq models on the key already installed. Groq meters tokens-per-day
#: PER MODEL, so gpt-oss-20b (0.20 s) is capacity beside fast and heavy.
#: qwen3.8-27b was a third entry until Groq withdrew qwen3.6-27b on
#: 2026-09-15 and fast itself moved onto it.
GROQ_EXTRA_ROUTES: tuple[tuple[str, str, str, str, str], ...] = (
    # role, model key, model id, route whose settings it copies, response mode
    # gpt-oss-20b under a strict schema answered the free-text probe with HTTP
    # 400 json_validate_failed (tools/ai_health.py, 2026-09-13); plain JSON mode.
    ("groq_small", "groq_gpt_oss_20b", "openai/gpt-oss-20b", "heavy", "json_object"),
)


def _inject_groq_extra_routes(config: "AIConfig") -> None:
    from dataclasses import replace

    if not os.environ.get("GROQ_API_KEY", "").strip():
        return
    for role, key, model_id, template_role, response_mode in GROQ_EXTRA_ROUTES:
        if role in config.routing:
            continue
        template = config.model_for(template_role)
        if template is None or "api.groq.com" not in str(template.base_url or "").casefold():
            continue
        model_id = str(os.environ.get(f"{role.upper()}_MODEL") or model_id).strip()
        if key not in config.models:
            # Reasoning parameters belong to GPT-OSS only: allam-2-7b answered
            # HTTP 400 "reasoning_effort" when it inherited heavy's settings.
            reasoner = model_id.startswith("openai/gpt-oss")
            config.models[key] = replace(
                template, name=key, model=model_id, rate_limit_group=model_id,
                response_mode=response_mode or template.response_mode,
                supports_reasoning=template.supports_reasoning and reasoner,
                reasoning_effort=template.reasoning_effort if reasoner else "",
                reasoning_effort_normal=template.reasoning_effort_normal if reasoner else "",
                reasoning_effort_difficult=template.reasoning_effort_difficult if reasoner else "",
                reasoning_format=template.reasoning_format if reasoner else "",
                fallback_models=template.fallback_models if reasoner else (),
            )
        config.routing[role] = key


def _inject_independent_routes(config: "AIConfig") -> None:
    """Bind every independent route whose key is in the environment."""
    for route in INDEPENDENT_ROUTES:
        if route.role in config.routing:
            continue  # an explicit route, empty included, is the operator's
        has_key = bool(os.environ.get(route.key_env, "").strip())
        if not has_key and not route.keyless:
            continue
        if not _env_enabled(f"ENABLE_{route.env_prefix}", not route.opt_in):
            continue
        model_id = str(
            os.environ.get(f"{route.env_prefix}_MODEL") or route.model
        ).strip()
        if not model_id:
            continue
        # OPENROUTER NEVER SPENDS THE BALANCE. The credit is there only to lift
        # the free pool's daily limit (user, 2026-10-16); a paid model id here
        # -- an env override, a typo -- would bill it. Free ids end ":free".
        fallbacks = _env_models(f"{route.env_prefix}_FALLBACK_MODELS", route.fallback_models)
        if route.role == "openrouter":
            fallbacks = tuple(m for m in fallbacks if m.endswith(":free"))
            if not model_id.endswith(":free"):
                print(f"[AI] OpenRouter modeli ücretsiz değil ({model_id}); rota kapalı, bakiye harcanmaz.")
                continue
        base_url = str(
            os.environ.get(f"{route.env_prefix}_BASE_URL") or route.base_url
        ).strip().rstrip("/")
        if route.model_key not in config.models:
            config.models[route.model_key] = ModelConfig(
                name=route.model_key,
                provider="openai_compatible",
                base_url=base_url,
                api_key_env=route.key_env if has_key else "",
                model=model_id,
                # The bucket is the model, not the origin: one vendor metering
                # two models separately must not let a 429 on one suppress the
                # other, which is the same rule api.groq.com already needs.
                rate_limit_group=f"{route.env_prefix.casefold()}:{model_id}",
                temperature=0.1,
                max_completion_tokens=route.max_completion_tokens,
                supports_vision=False,
                supports_reasoning=route.supports_reasoning,
                reasoning_effort=route.reasoning_effort,
                reasoning_effort_normal=route.reasoning_effort,
                reasoning_effort_difficult=route.reasoning_effort,
                reasoning_format="",
                # Only Groq's GPT-OSS and Gemini enforce a strict schema here.
                # Asking anyone else for one produces a structured-output
                # generation error that discards a perfectly good decision.
                response_mode="json_object",
                timeout_seconds=route.timeout_seconds,
                connect_timeout=10.0,
                read_timeout=route.read_timeout,
                fallback_models=fallbacks,
            )
        config.routing[route.role] = route.model_key


def _ollama_openai_base_url(value: str) -> str:
    base = str(value or "http://127.0.0.1:11434/v1").strip().rstrip("/")
    return base if base.casefold().endswith("/v1") else f"{base}/v1"


def load_ai_config(raw: dict[str, Any] | None) -> AIConfig:
    """Build an AIConfig from the ``ai`` section, tolerating partial config."""
    section = dict(raw or {})
    config = AIConfig()
    config.enabled = _as_bool(section.get("enabled"), False)
    config.repair_db = str(section.get("repair_db") or config.repair_db)

    trigger = dict(section.get("trigger") or {})
    for name in TriggerConfig.__slots__:
        if name in trigger:
            setattr(config.trigger, name, int(trigger[name]))

    budget = dict(section.get("budget") or {})
    for name in BudgetConfig.__slots__:
        if name in budget:
            current = getattr(config.budget, name)
            setattr(
                config.budget,
                name,
                float(budget[name]) if isinstance(current, float)
                else int(budget[name]),
            )

    autopilot = dict(section.get("autopilot") or {})
    for name in AutopilotConfig.__slots__:
        if name in autopilot:
            current = getattr(config.autopilot, name)
            setattr(
                config.autopilot,
                name,
                float(autopilot[name]) if isinstance(current, float)
                else int(autopilot[name]) if isinstance(current, int) and not isinstance(current, bool)
                else _as_bool(autopilot[name], current),
            )

    vision = dict(section.get("vision") or {})
    for name in VisionConfig.__slots__:
        if name in vision:
            current = getattr(config.vision, name)
            setattr(
                config.vision,
                name,
                float(vision[name])
                if isinstance(current, float)
                else _as_bool(vision[name], current),
            )

    learning = dict(section.get("learning") or {})
    for name in LearningConfig.__slots__:
        if name in learning:
            current = getattr(config.learning, name)
            setattr(
                config.learning,
                name,
                int(learning[name])
                if isinstance(current, int) and not isinstance(current, bool)
                else _as_bool(learning[name], current),
            )

    source = dict(section.get("source_repair") or {})
    for name in SourceRepairConfig.__slots__:
        if name in source:
            current = getattr(config.source_repair, name)
            setattr(
                config.source_repair,
                name,
                _as_bool(source[name], current) if isinstance(current, bool)
                else int(source[name]) if isinstance(current, int)
                else str(source[name]),
            )

    config.routing = {
        str(k): str(v) for k, v in dict(section.get("routing") or {}).items()
    }

    for key, entry in dict(section.get("models") or {}).items():
        entry = dict(entry or {})
        model = ModelConfig(name=str(key))
        for name in ModelConfig.__slots__:
            if name in ("name", "api_key", "key_available"):
                continue
            if name in entry:
                current = getattr(model, name)
                value = entry[name]
                if isinstance(current, bool):
                    value = _as_bool(value, current)
                elif isinstance(current, int) and not isinstance(current, bool):
                    value = int(value)
                elif isinstance(current, float):
                    value = float(value)
                else:
                    value = str(value)
                setattr(model, name, value)
        config.models[str(key)] = model

    # V76 compatibility upgrade. Existing installations already contain the
    # Groq key/base URL but naturally do not yet have a Compound route. Inject
    # a text-only last resort without replacing user configuration. An
    # explicitly present empty ``routing.compound`` remains an opt-out.
    # V97: Compound artık OTOMATİK enjekte edilmiyor.
    #
    # Kullanılmayan bir rota her çalıştırmada model listesini şişiriyor,
    # router'a ölü dal ekliyor ve hata ayıklamayı zorlaştırıyordu. Gerçekten
    # istenirse external_config.json'da routing.compound açıkça yazılır.
    if os.environ.get("ENABLE_GROQ_COMPOUND") == "1" and "compound" not in config.routing:
        groq_source = next(
            (
                model
                for model in config.models.values()
                if "api.groq.com" in str(model.base_url or "").casefold()
            ),
            None,
        )
        if groq_source is not None:
            key = "groq_compound"
            if key not in config.models:
                config.models[key] = ModelConfig(
                    name=key,
                    provider="openai_compatible",
                    base_url=groq_source.base_url,
                    api_key_env=groq_source.api_key_env or "GROQ_API_KEY",
                    model="groq/compound",
                    rate_limit_group="groq/compound",
                    temperature=0.1,
                    max_completion_tokens=900,
                    supports_vision=False,
                    supports_reasoning=False,
                    timeout_seconds=max(40.0, float(groq_source.timeout_seconds or 0.0)),
                    response_mode="json_object",
                    connect_timeout=groq_source.connect_timeout,
                    read_timeout=max(60.0, float(groq_source.read_timeout or 0.0)),
                )
            config.routing["compound"] = key

    # V77/V78 compatibility upgrade. Gemini is an independent multimodal fallback,
    # so a Groq quota incident cannot suppress it. It is injected only when the
    # process actually has a Gemini key; existing config files are never
    # rewritten and an explicitly present empty route remains an opt-out.
    if "gemini" not in config.routing and os.environ.get("GEMINI_API_KEY", ""):
        gemini_source = next(
            (
                (key, model)
                for key, model in config.models.items()
                if "generativelanguage.googleapis.com" in
                str(model.base_url or "").casefold()
            ),
            None,
        )
        if gemini_source is not None:
            config.routing["gemini"] = gemini_source[0]
        else:
            key = "google_gemini_flash"
            config.models[key] = ModelConfig(
                name=key,
                provider="openai_compatible",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key_env="GEMINI_API_KEY",
                model=(
                    str(os.environ.get("GEMINI_MODEL") or "gemini-3.7-flash")
                    .strip()
                ),
                rate_limit_group=(
                    str(os.environ.get("GEMINI_MODEL") or "gemini-3.7-flash")
                    .strip()
                ),
                temperature=0.1,
                max_completion_tokens=1400,
                supports_vision=True,
                supports_reasoning=True,
                reasoning_format="",
                # Gemini 3 always reasons internally.  A low effort still uses
                # the strong model while preserving enough completion budget
                # for the small structured JSON response.
                reasoning_effort_normal="low",
                reasoning_effort_difficult="low",
                # Bounded by what its own successes need. Across every route
                # measured by tools/ai_health.py nothing has EVER answered a
                # field later than 12.1s; Gemini's failures, on the other hand,
                # were two full 45s timeouts at cascade position two -- more
                # than half the field budget spent to learn the quota is gone.
                # A 429 already returns in 0.3s and costs nothing; this bounds
                # the case where the endpoint simply stops answering.
                timeout_seconds=20.0,
                response_mode="strict_json_schema",
                connect_timeout=10.0,
                read_timeout=25.0,
                fallback_models=_env_models(
                    "GEMINI_FALLBACK_MODELS",
                    # AI Studio meters each MODEL separately. 2026-12-02: the
                    # gemini-4 and pro models answer 429 at once (no free
                    # allowance) and gemma-4 timed out; only flash is a spare.
                    ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3-flash-preview"),
                ),
            )
            config.routing["gemini"] = key

    # V78: a second, model-specific Google quota bucket.  The strong model is
    # always tried first; Flash-Lite is only an outage/quota/invalid-response
    # fallback and uses the same environment-only key.  An explicit empty
    # route remains an opt-out and no config file is rewritten.
    if "gemini_lite" not in config.routing and os.environ.get("GEMINI_API_KEY", ""):
        key = "google_gemini_flash_lite"
        lite_model = (
            str(os.environ.get("GEMINI_LITE_MODEL") or "gemini-3.5-flash-lite")
            .strip()
        )
        if key not in config.models:
            strong = config.model_for("gemini")
            config.models[key] = ModelConfig(
                name=key,
                provider="openai_compatible",
                base_url=(
                    strong.base_url if strong is not None
                    else "https://generativelanguage.googleapis.com/v1beta/openai"
                ),
                api_key_env="GEMINI_API_KEY",
                model=lite_model,
                rate_limit_group=lite_model,
                temperature=0.1,
                max_completion_tokens=1200,
                supports_vision=True,
                supports_reasoning=True,
                reasoning_format="",
                reasoning_effort_normal="low",
                reasoning_effort_difficult="low",
                # Inherited from the strong route, like the other two bounds
                # beside it. Hardcoding one of the three left gemini_lite
                # holding a field for 45s after gemini had been cut to 20s --
                # the same account, the same outage, twice the wait.
                timeout_seconds=(
                    strong.timeout_seconds if strong is not None else 20.0
                ),
                response_mode="strict_json_schema",
                connect_timeout=(strong.connect_timeout if strong is not None else 10.0),
                read_timeout=(strong.read_timeout if strong is not None else 25.0),
                fallback_models=_env_models(
                    "GEMINI_LITE_FALLBACK_MODELS",
                    ("gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite-preview",
                     "gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-flash-latest"),
                ),
            )
        config.routing["gemini_lite"] = key

    # Normalize V77 in-memory Gemini definitions without rewriting the user's
    # external_config.json.  This is limited to Google's endpoint and preserves
    # explicit route opt-outs, model ids, keys, URLs and timeouts.
    for route_name in ("gemini", "gemini_lite"):
        google_model = config.model_for(route_name)
        if google_model is None or "generativelanguage.googleapis.com" not in str(
            google_model.base_url or ""
        ).casefold():
            continue
        if google_model.response_mode in {"", "json_object"}:
            google_model.response_mode = "strict_json_schema"
        google_model.reasoning_format = ""
        google_model.reasoning_effort_normal = "low"
        google_model.reasoning_effort_difficult = "low"

    # V98: DeepSeek's route is gone. It was an OPTIONAL paid fallback behind
    # ENABLE_DEEPSEEK, the account it was pointed at answers HTTP 402, and this
    # bot's fallbacks have to be free or they do not get installed. Nothing
    # here special-cases the vendor: an operator who wants it back writes a
    # model into external_config.json and binds a route to it, exactly as they
    # would for any other endpoint, and provider.py still knows that
    # api.deepseek.com wants ``max_tokens``.

    # V80: Cloudflare Workers AI has an independent quota/cooldown boundary.
    # Credentials remain environment-only and the user's JSON is never
    # rewritten.  CLOUDFLARE_API_KEY is accepted as a compatibility alias for
    # users who named their API Token that way; the preferred name is TOKEN.
    cloudflare_account = str(
        os.environ.get("CLOUDFLARE_ACCOUNT_ID") or ""
    ).strip()
    cloudflare_token_env = (
        "CLOUDFLARE_API_TOKEN"
        if os.environ.get("CLOUDFLARE_API_TOKEN")
        else "CLOUDFLARE_API_KEY"
    )
    cloudflare_token = str(os.environ.get(cloudflare_token_env) or "").strip()
    if (
        "cloudflare" not in config.routing
        and cloudflare_account
        and cloudflare_token
        and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", cloudflare_account)
    ):
        key = "cloudflare_workers_ai"
        model_id = str(
            os.environ.get("CLOUDFLARE_MODEL")
            # 2026-09-24 (ai_health --big, same account): the 8B answered
            # "which languages and how many years" with a job it never had and
            # a years probe with 7 (record: 5). mistral-small-24b 5/5 at p50
            # 4.2 s; gpt-oss-120b 5/5 but 8-10 s here, and it is already the
            # Groq heavy route.
            or "@cf/mistralai/mistral-small-3.1-24b-instruct"
        ).strip()
        config.models[key] = ModelConfig(
            name=key,
            provider="openai_compatible",
            base_url=(
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{cloudflare_account}/ai/v1"
            ),
            api_key_env=cloudflare_token_env,
            model=model_id,
            rate_limit_group="cloudflare-workers-ai",
            temperature=0.1,
            max_completion_tokens=900,
            supports_vision=False,
            supports_reasoning=False,
            timeout_seconds=45.0,
            response_mode="json_object",
            connect_timeout=10.0,
            read_timeout=60.0,
        )
        config.routing["cloudflare"] = key

    # V98: the independent-account redundancy layer. It is injected AFTER the
    # Groq/Gemini/DeepSeek/Cloudflare routes above so an explicit route in the
    # user's JSON, and every earlier opt-out, still decides.
    _inject_independent_routes(config)
    _inject_groq_extra_routes(config)

    # V88: the local model is a deliberate opt-in, never an automatic last
    # resort.  Small CPU/GPU Ollama models can hold the ordered form loop for
    # 90 seconds and still return lower-quality answers.  Require TWO explicit
    # switches so an old persistent LOCAL_AI_ENABLED=1 left by V80 does not
    # silently reactivate it after this update.
    local_ai_requested = (
        _env_enabled("LOCAL_AI_ENABLED", False)
        and _env_enabled("LOCAL_AI_ALLOW_SLOW_FALLBACK", False)
    )
    if local_ai_requested:
        configured_local_route = "local_backup" in config.routing
        configured_local_key = str(config.routing.get("local_backup") or "").strip()
        revive_disabled_route = not configured_local_route or not configured_local_key
        local_key = configured_local_key or "local_qwen"
        local_model = config.models.get(local_key)
        unusable = (
            local_model is None
            or not str(local_model.base_url or "").strip()
            or not str(local_model.model or "").strip()
            or "replace_me" in str(local_model.base_url or "").casefold()
            or "replace_me" in str(local_model.model or "").casefold()
        )
        if revive_disabled_route and unusable:
            config.models[local_key] = ModelConfig(
                name=local_key,
                provider="ollama",
                base_url=_ollama_openai_base_url(
                    str(os.environ.get("OLLAMA_BASE_URL") or "")
                ),
                api_key_env="",
                model=str(os.environ.get("OLLAMA_MODEL") or "auto").strip(),
                rate_limit_group="local-ollama",
                temperature=0.1,
                max_completion_tokens=700,
                supports_vision=False,
                supports_reasoning=False,
                disable_system_proxy=True,
                timeout_seconds=90.0,
                response_mode="json_object",
                connect_timeout=2.0,
                read_timeout=90.0,
            )
        if revive_disabled_route:
            config.routing["local_backup"] = local_key
    else:
        config.routing["local_backup"] = ""

    modules = section.get("regression_modules")
    if isinstance(modules, list) and modules:
        config.regression_modules = [str(m) for m in modules]

    return config
