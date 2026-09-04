"""Recommended default AI configuration for Stage 4 integration.

Kept as a Python module rather than written into ``external_config.json``:
Stage 3.1 does not modify runtime config. Stage 4 copies this into the ``ai``
section and adjusts the local endpoint.

Model role defaults, as of this stage:

* FAST + VISION -> ``qwen/qwen3.6-27b``. Preview, so model-unavailable is a
  normal fallback condition, not an error.
* PROFILE and HEAVY -> ``openai/gpt-oss-120b``. They deliberately share one
  ModelConfig. Roles stay separate everywhere that matters: separate prompt,
  separate schema, separate budget counter.
* COMPOUND -> ``groq/compound``. Text-only final reasoning fallback after
  Qwen/GPT-OSS quota or availability failure; never receives screenshots.
* GEMINI -> ``gemini-3.7-flash``. Independent, strong multimodal fallback for
  both text reasoning and screenshot recovery. The key is environment-only.
* GEMINI LITE -> ``gemini-3.1-flash-lite``. Separate model quota bucket used
  only after the strong Gemini route is unavailable or malformed.
* DEEPSEEK -> ``deepseek-v4-flash``. Independent OpenAI-compatible reasoning
  fallback injected only when DEEPSEEK_API_KEY exists; credentials never enter
  the project JSON or logs.
* CLOUDFLARE -> injected from CLOUDFLARE_ACCOUNT_ID/API_TOKEN at runtime.
  It has its own quota bucket and is attempted after Compound.
* LOCAL BACKUP -> a local endpoint. The recommended template keeps placeholders
  so a generic new installation never guesses a machine-specific service.
  V80 separately revives the explicit empty route used by V79 installations.

* ZAI / MINIMAX / KIMI / QWEN -> injected from their own API keys at runtime,
  and absent from ``routing`` below on purpose. They are the redundancy layer:
  four separate companies, four separate quota buckets, so a 429 on one says
  nothing about the next. ``config.INDEPENDENT_ROUTES`` is their single
  definition -- endpoint, default model id and env prefix -- because a model id
  duplicated between a template and an injector is a model id that will be
  renamed in one of them. Order lives in ``cascade.py``.

``llama-3.3-70b-versatile`` is deliberately absent. Groq's deprecation page
lists a 2026-08-16 shutdown for free/developer tier, so it is a poor default
for a new integration. Nothing in the code special-cases it or any other model
id, and no deprecation date is encoded in runtime logic: this is a change of
default configuration only. Any model id remains configurable.
"""

from __future__ import annotations

from typing import Any


GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"

RECOMMENDED_AI_CONFIG: dict[str, Any] = {
    "enabled": False,  # Stage 4 turns this on deliberately
    "repair_db": "data/ai_repair.db",
    "trigger": {
        "deterministic_retries_before_ai": 2,
        "stall_seconds": 20,
        "same_state_limit": 2,
    },
    "budget": {
        "max_ai_calls_per_job": 0,
        "max_ai_calls_per_incident": 3,
        "max_fast_calls_per_incident": 1,
        "max_vision_calls_per_incident": 1,
        "max_heavy_calls_per_incident": 1,
        "max_gemini_calls_per_incident": 1,
        "max_gemini_lite_calls_per_incident": 1,
        "max_deepseek_calls_per_incident": 1,
        "max_compound_calls_per_incident": 1,
        "max_cloudflare_calls_per_incident": 1,
        "max_profile_calls_per_incident": 1,
        "max_local_calls_per_incident": 1,
        "max_provider_retry_per_call": 1,
        "max_short_retry_after_seconds": 4,
    },
    "routing": {
        "fast": "groq_qwen",
        "vision": "groq_qwen",
        "profile": "groq_gpt_oss_120b",
        "heavy": "groq_gpt_oss_120b",
        "gemini": "google_gemini_flash",
        "gemini_lite": "google_gemini_flash_lite",
        "deepseek": "deepseek_v4_flash",
        "compound": "groq_compound",
        "local_backup": "local_qwen",
    },
    "models": {
        "groq_qwen": {
            "provider": "openai_compatible",
            "base_url": GROQ_BASE_URL,
            "api_key_env": "GROQ_API_KEY",
            "model": "qwen/qwen3.6-27b",
            "supports_vision": True,
            "supports_reasoning": True,
            "reasoning_format": "hidden",
            "response_mode": "json_object",
            "reasoning_effort_normal": "none",
            "reasoning_effort_difficult": "default",
            "timeout_seconds": 20,
            "max_completion_tokens": 240,
        },
        "groq_gpt_oss_120b": {
            "provider": "openai_compatible",
            "base_url": GROQ_BASE_URL,
            "api_key_env": "GROQ_API_KEY",
            "model": "openai/gpt-oss-120b",
            "supports_vision": False,
            "supports_reasoning": True,
            "reasoning_format": "",
            "response_mode": "strict_json_schema",
            "reasoning_effort_normal": "low",
            "reasoning_effort_difficult": "medium",
            "timeout_seconds": 30,
            "max_completion_tokens": 320,
        },
        "groq_compound": {
            "provider": "openai_compatible",
            "base_url": GROQ_BASE_URL,
            "api_key_env": "GROQ_API_KEY",
            "model": "groq/compound",
            "rate_limit_group": "groq/compound",
            "supports_vision": False,
            "supports_reasoning": False,
            "response_mode": "json_object",
            "timeout_seconds": 40,
            "read_timeout": 60,
            "max_completion_tokens": 900,
        },
        "google_gemini_flash": {
            "provider": "openai_compatible",
            "base_url": GEMINI_BASE_URL,
            "api_key_env": "GEMINI_API_KEY",
            "model": "gemini-3.7-flash",
            "rate_limit_group": "gemini-3.7-flash",
            "supports_vision": True,
            "supports_reasoning": True,
            "reasoning_format": "",
            "reasoning_effort_normal": "low",
            "reasoning_effort_difficult": "low",
            "response_mode": "strict_json_schema",
            "timeout_seconds": 45,
            "read_timeout": 60,
            "max_completion_tokens": 1400,
        },
        "google_gemini_flash_lite": {
            "provider": "openai_compatible",
            "base_url": GEMINI_BASE_URL,
            "api_key_env": "GEMINI_API_KEY",
            "model": "gemini-3.1-flash-lite",
            "rate_limit_group": "gemini-3.1-flash-lite",
            "supports_vision": True,
            "supports_reasoning": True,
            "reasoning_format": "",
            "response_mode": "strict_json_schema",
            "reasoning_effort_normal": "low",
            "reasoning_effort_difficult": "low",
            "timeout_seconds": 45,
            "read_timeout": 60,
            "max_completion_tokens": 1200,
        },
        "deepseek_v4_flash": {
            "provider": "openai_compatible",
            "base_url": DEEPSEEK_BASE_URL,
            "api_key_env": "DEEPSEEK_API_KEY",
            "model": "deepseek-v4-flash",
            "rate_limit_group": "deepseek-v4-flash",
            "supports_vision": False,
            "supports_reasoning": False,
            "response_mode": "json_object",
            "timeout_seconds": 45,
            "read_timeout": 60,
            "max_completion_tokens": 700,
        },
        "local_qwen": {
            "provider": "openai_compatible",
            "base_url": "REPLACE_ME",
            "api_key_env": "",
            "model": "REPLACE_ME",
            "supports_vision": False,
            "response_mode": "json_object",
            "timeout_seconds": 15,
            "max_completion_tokens": 240,
        },
    },
    "vision": {
        "enabled": True,
        "only_after_text_failure": True,
        "retain_debug_screenshots": False,
    },
    "learning": {
        "enabled": True,
        "source_self_repair_enabled": False,  # Stage 5
    },
}
