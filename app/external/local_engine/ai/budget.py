"""Call budgets enforced in code, not asked for in a prompt. Spec section 6.

Two counting rules matter and are easy to get wrong:

* A **provider retry** (429, timeout, 5xx) is transport noise. It must not
  consume a semantic attempt, or a flaky endpoint silently eats the recovery
  budget a confused model was supposed to get.
* A **refused proposal** (the executor rejected an unsafe or invalid action) is
  a model error, not a page error. Counting them together makes a broken model
  look like a broken site.

Both are tracked separately from semantic calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import BudgetConfig
from .types import ModelUsage


ROLE_FAST = "fast"
ROLE_VISION = "vision"
ROLE_PROFILE = "profile"
ROLE_HEAVY = "heavy"
ROLE_GEMINI = "gemini"
ROLE_GEMINI_LITE = "gemini_lite"
ROLE_COMPOUND = "compound"
ROLE_CLOUDFLARE = "cloudflare"
ROLE_LOCAL = "local_backup"
# Independent quota boundaries, and every one of them obtainable for nothing:
# a 429 on one account says nothing about the next, which is the entire point.
# They are vendor-named because every role here already is (gemini, cloudflare,
# compound), and a role whose name hides which account it bills cannot be
# reasoned about when the rate limit arrives.
ROLE_NVIDIA = "nvidia"
# Two more models on the NVIDIA key, each metered on its own.
ROLE_NVIDIA_B = "nvidia_b"
ROLE_NVIDIA_C = "nvidia_c"
ROLE_OPENROUTER = "openrouter"
ROLE_QWEN = "qwen"
# One more Groq model on its OWN daily token bucket (gpt-oss-20b, 0.20 s on
# 2026-09-13), and the free independent accounts that bind only when the
# operator installs their key.
ROLE_GROQ_SMALL = "groq_small"
ROLE_MISTRAL = "mistral"
ROLE_SAMBANOVA = "sambanova"
ROLE_ZAI = "zai"
ROLE_SILICONFLOW = "siliconflow"
ROLE_GITHUB = "github_models"
ROLE_COHERE = "cohere"
# 2026-11-11: no-key public endpoints and Chinese free tiers.
ROLE_OVH = "ovh"
ROLE_KILO = "kilo"
ROLE_MODELSCOPE = "modelscope"
ROLE_HUNYUAN = "hunyuan"
ROLE_SPARK = "spark"
ROLE_QIANFAN = "qianfan"
ROLE_BYTEPLUS = "byteplus"
ROLE_OVH_B = "ovh_b"
ROLE_MODELSCOPE_B = "modelscope_b"

ALL_ROLES = (
    ROLE_FAST, ROLE_VISION, ROLE_PROFILE, ROLE_HEAVY, ROLE_GEMINI,
    ROLE_GEMINI_LITE,
    ROLE_COMPOUND, ROLE_CLOUDFLARE, ROLE_LOCAL,
    ROLE_NVIDIA, ROLE_OPENROUTER, ROLE_QWEN,
    ROLE_GROQ_SMALL, ROLE_MISTRAL, ROLE_SAMBANOVA,
    ROLE_ZAI, ROLE_SILICONFLOW, ROLE_GITHUB, ROLE_COHERE,
    ROLE_NVIDIA_B, ROLE_NVIDIA_C,
    ROLE_OVH, ROLE_KILO, ROLE_MODELSCOPE, ROLE_HUNYUAN, ROLE_SPARK, ROLE_QIANFAN, ROLE_BYTEPLUS,
    ROLE_OVH_B, ROLE_MODELSCOPE_B,
)


@dataclass(slots=True)
class BudgetDenial:
    """Why a call was not permitted. Never an exception: routing needs it."""

    #: Permission is signalled by ``can_call`` returning None, so this object
    #: must stay truthy. An earlier __bool__ returning False made ``if denial``
    #: silently skip the real reason.
    reason: str
    scope: str = ""


@dataclass(slots=True)
class IncidentBudget:
    incident_id: str = ""
    job_id: str = ""
    semantic_calls: int = 0
    http_attempts: int = 0
    #: HTTP 200 responses that produced a model reply, valid or not.
    provider_responses: int = 0
    #: Responses that also passed decision/profile schema validation.
    valid_semantic_responses: int = 0
    by_role: dict[str, int] = field(default_factory=dict)
    provider_retries: int = 0
    refusals: int = 0
    execution_failures: int = 0
    usage: list[ModelUsage] = field(default_factory=list)

    def role_count(self, role: str) -> int:
        return int(self.by_role.get(role, 0))


DEFAULT_JOB = "__default_job__"


class BudgetManager:
    """Per-job and per-incident accounting.

    Job counts are keyed by job id rather than held in one integer, so a
    manager reused across an External run cannot let job A's spend block job B.
    """

    def __init__(self, config: BudgetConfig | None = None) -> None:
        self.config = config or BudgetConfig()
        self.jobs: dict[str, int] = {}
        self.incidents: dict[str, IncidentBudget] = {}
        self._current_job = DEFAULT_JOB
        self._current = ""

    # -- lifecycle --------------------------------------------------------

    def start_job(self, job_id: str) -> None:
        """Begin a new job. Its ceiling is independent of every other job."""
        key = job_id or DEFAULT_JOB
        self._current_job = key
        self.jobs.setdefault(key, 0)

    @property
    def job_calls(self) -> int:
        """Calls charged to the current job."""
        return self.jobs.get(self._current_job, 0)

    def start_incident(
        self, incident_id: str, job_id: str = ""
    ) -> IncidentBudget:
        job_key = job_id or self._current_job
        self.jobs.setdefault(job_key, 0)
        budget = self.incidents.setdefault(
            incident_id,
            IncidentBudget(incident_id=incident_id, job_id=job_key),
        )
        if not budget.job_id:
            budget.job_id = job_key
        self._current = incident_id
        self._current_job = job_key
        return budget

    def incident(self, incident_id: str = "") -> IncidentBudget:
        key = incident_id or self._current
        return self.incidents.setdefault(
            key, IncidentBudget(incident_id=key, job_id=self._current_job)
        )

    def _job_of(self, incident_id: str = "") -> str:
        if incident_id and incident_id in self.incidents:
            return self.incidents[incident_id].job_id or self._current_job
        return self._current_job

    # -- limits -----------------------------------------------------------

    def _role_limit(self, role: str) -> int:
        return {
            ROLE_FAST: self.config.max_fast_calls_per_incident,
            ROLE_VISION: self.config.max_vision_calls_per_incident,
            ROLE_PROFILE: self.config.max_profile_calls_per_incident,
            ROLE_HEAVY: self.config.max_heavy_calls_per_incident,
            ROLE_GEMINI: self.config.max_gemini_calls_per_incident,
            ROLE_GEMINI_LITE: self.config.max_gemini_lite_calls_per_incident,
            ROLE_COMPOUND: self.config.max_compound_calls_per_incident,
            ROLE_CLOUDFLARE: self.config.max_cloudflare_calls_per_incident,
            ROLE_LOCAL: self.config.max_local_calls_per_incident,
            ROLE_NVIDIA: self.config.max_nvidia_calls_per_incident,
            ROLE_OPENROUTER: self.config.max_openrouter_calls_per_incident,
            ROLE_QWEN: self.config.max_qwen_calls_per_incident,
        }.get(role, int(getattr(self.config, f"max_{role}_calls_per_incident", 1)))

    def can_call(self, role: str, incident_id: str = "") -> BudgetDenial | None:
        """None means permitted. A BudgetDenial explains the refusal."""
        if role not in ALL_ROLES:
            return BudgetDenial(f"unknown role {role!r}", scope="role")

        job_key = self._job_of(incident_id)
        spent = self.jobs.get(job_key, 0)
        job_limit = int(self.config.max_ai_calls_per_job)
        if job_limit > 0 and spent >= job_limit:
            return BudgetDenial(
                f"job call budget exhausted ({spent}/{job_limit})",
                scope="job",
            )

        budget = self.incident(incident_id)
        if budget.semantic_calls >= self.config.max_ai_calls_per_incident:
            return BudgetDenial(
                f"incident call budget exhausted "
                f"({budget.semantic_calls}/"
                f"{self.config.max_ai_calls_per_incident})",
                scope="incident",
            )

        limit = self._role_limit(role)
        if budget.role_count(role) >= limit:
            return BudgetDenial(
                f"{role} budget exhausted ({budget.role_count(role)}/{limit})",
                scope="role",
            )
        return None

    # -- recording --------------------------------------------------------

    def record_call(
        self, role: str, incident_id: str = "", usage: ModelUsage | None = None
    ) -> None:
        """Record one SEMANTIC model attempt."""
        budget = self.incident(incident_id)
        budget.semantic_calls += 1
        budget.by_role[role] = budget.role_count(role) + 1
        job_key = budget.job_id or self._current_job
        self.jobs[job_key] = self.jobs.get(job_key, 0) + 1
        # A malformed HTTP-200 reply still burned tokens, so it consumes a
        # semantic call and counts as a provider response. It is NOT counted
        # as protocol-valid until parsing succeeds.
        budget.provider_responses += 1
        if usage is not None:
            budget.usage.append(usage)

    def record_provider_retry(self, incident_id: str = "", count: int = 1) -> None:
        """Transport-level retry. Deliberately not a semantic attempt."""
        self.incident(incident_id).provider_retries += int(count)

    def record_valid_response(self, incident_id: str = "") -> None:
        """Recorded only after the decision actually parsed."""
        self.incident(incident_id).valid_semantic_responses += 1

    def record_http_attempt(self, incident_id: str = "", count: int = 1) -> None:
        """Every outbound request, including ones that never produced tokens.

        A 429 or timeout costs no tokens but is still an attempt; without this
        counter a fallback storm is invisible in Stage 4 logs.
        """
        self.incident(incident_id).http_attempts += int(count)

    def record_refusal(self, incident_id: str = "") -> None:
        """The executor rejected the model's proposal."""
        self.incident(incident_id).refusals += 1

    def record_execution_failure(self, incident_id: str = "") -> None:
        """The page failed, not the model."""
        self.incident(incident_id).execution_failures += 1

    # -- reporting --------------------------------------------------------

    def totals(self, incident_id: str = "") -> dict[str, int]:
        budget = self.incident(incident_id)
        return {
            "job_calls": self.jobs.get(
                budget.job_id or self._current_job, 0
            ),
            "semantic_calls": budget.semantic_calls,
            "http_attempts": budget.http_attempts,
            "provider_responses": budget.provider_responses,
            "valid_semantic_responses": budget.valid_semantic_responses,
            "provider_retries": budget.provider_retries,
            "refusals": budget.refusals,
            "execution_failures": budget.execution_failures,
            "input_tokens": sum(u.input_tokens for u in budget.usage),
            "output_tokens": sum(u.output_tokens for u in budget.usage),
            "cached_tokens": sum(u.cached_tokens for u in budget.usage),
        }
