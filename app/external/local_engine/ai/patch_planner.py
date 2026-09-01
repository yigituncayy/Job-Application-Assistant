"""Patch planner: structured proposals only. Spec sections 5, 23.

The planner is a separate ROLE from HEAVY even though it may resolve to the
same physical model, so its budget, prompt and schema are independent and its
usage is logged separately.

The model returns a structured proposal. It cannot choose a shell command, a
test command, the project root, the promotion location or the backup location -
Python owns all of those. It can only propose diffs against files Python
already decided were eligible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .code_context import CodeRepairContext
from .executor import ExecutionRefused
from .prompts import coerce_confidence
from .provider import ProviderError, ProviderResult
from .types import RootCause


ROLE_PATCH_PLANNER = "patch_planner"

PATCH_PLANNER_SYSTEM_PROMPT = (
    "You propose a MINIMAL source fix for a job-application automation engine "
    "that failed structurally. A runtime workaround already recovered the "
    "page; your job is to stop the defect recurring.\n"
    "Rules:\n"
    "- You may only modify files listed in eligible_paths. Any other path is "
    "rejected outright.\n"
    "- Keep the change minimal and behaviour-preserving. Do not refactor, "
    "rename, reformat, or change unrelated behaviour.\n"
    "- Never weaken security behaviour: CAPTCHA, MFA, email verification, "
    "final-submit policy and credential handling stay exactly as they are.\n"
    "- Never add a dependency, an install step, a shell command, eval/exec, or "
    "a new network endpoint.\n"
    "- Provide a DECLARATIVE reproduction spec using only the supported schema. "
    "Never emit executable test Python. The spec must fail on current source and pass after the fix.\n"
    "- Do not modify or delete existing tests.\n"
    "- unified_diff must apply cleanly to the exact source given to you.\n"
    "Output ONLY the JSON object described by the schema."
)

PATCH_PROPOSAL_SCHEMA: dict[str, Any] = {
    "name": "source_patch_proposal",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "root_cause", "summary", "risk_tier", "confidence",
            "expected_invariant", "files", "reproduction",
        ],
        "properties": {
            "root_cause": {"type": "string"},
            "summary": {"type": "string"},
            # Recorded for audit only. Python's classify_risk is authoritative
            # and a model claiming MEDIUM never downgrades a HIGH target.
            "risk_tier": {"type": "string",
                          "enum": ["LOW", "MEDIUM", "HIGH"]},
            "confidence": {"type": "number"},
            "expected_invariant": {"type": "string"},
            "files": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["path", "operation", "unified_diff"],
                    "properties": {
                        "path": {"type": "string"},
                        "operation": {"type": "string", "enum": ["modify"]},
                        "unified_diff": {"type": "string"},
                    },
                },
            },
            "reproduction": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "path", "assertions", "rationale"],
                "properties": {
                    "kind": {"type": "string", "enum": ["source_assertion", "ast_assertion"]},
                    "path": {"type": "string"},
                    "assertions": {
                        "type": "array", "minItems": 1, "maxItems": 12,
                        "items": {
                            "type": "object", "additionalProperties": False,
                            "required": ["op", "value", "query"],
                            "properties": {
                                "op": {"type": "string", "enum": ["contains", "not_contains", "regex", "not_regex", "eq", "gte", "lte"]},
                                "value": {"type": "string"},
                                "query": {"type": "string"}
                            }
                        }
                    },
                    "rationale": {"type": "string"}
                }
            },
        },
    },
}

MAX_SUMMARY = 300
MAX_DIFF_CHARS = 20_000
MAX_TEST_CHARS = 20_000


@dataclass(slots=True)
class PatchProposal:
    root_cause: str = ""
    summary: str = ""
    claimed_risk: str = "HIGH"
    confidence: float = 0.0
    expected_invariant: str = ""
    files: list[dict[str, str]] = field(default_factory=list)
    reproduction: dict[str, Any] = field(default_factory=dict)
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_cause": self.root_cause,
            "summary": self.summary,
            "risk_tier": self.claimed_risk,
            "confidence": self.confidence,
            "expected_invariant": self.expected_invariant,
            "files": list(self.files),
            "reproduction": dict(self.reproduction),
        }


def parse_proposal(
    raw: Any, *, eligible_paths: list[str], model: str = ""
) -> PatchProposal:
    """Validate an untrusted patch proposal.

    Path eligibility is enforced HERE as well as in the patch manager: a
    proposal naming a file the planner was never shown is a protocol violation
    and never reaches staging.
    """
    if not isinstance(raw, dict):
        raise ExecutionRefused("patch proposal was not a JSON object")

    files_raw = raw.get("files")
    if not isinstance(files_raw, list) or not files_raw:
        raise ExecutionRefused("proposal contains no files")

    allowed = set(eligible_paths)
    files: list[dict[str, str]] = []
    for entry in files_raw:
        if not isinstance(entry, dict):
            raise ExecutionRefused("malformed file entry")
        path = str(entry.get("path") or "").strip().replace("\\", "/")
        if path not in allowed:
            raise ExecutionRefused(
                f"proposal targets {path!r}, which was not offered as eligible"
            )
        if str(entry.get("operation") or "modify") != "modify":
            raise ExecutionRefused("only 'modify' operations are permitted")
        diff = str(entry.get("unified_diff") or "")
        if not diff.strip():
            raise ExecutionRefused(f"empty diff for {path}")
        if len(diff) > MAX_DIFF_CHARS:
            raise ExecutionRefused(f"diff for {path} exceeds size limit")
        files.append({"path": path, "operation": "modify", "unified_diff": diff})

    from .repro_harness import ReproSpecError, validate_repro_spec
    if raw.get("reproduction") is None and isinstance(raw.get("reproduction_test"), dict):
        legacy = raw.get("reproduction_test") or {}
        reproduction = {
            "kind": "legacy_executable",
            "path": str(legacy.get("path") or "")[:300],
            "source": str(legacy.get("source") or "")[:MAX_TEST_CHARS],
            "assertions": [],
            "rationale": "legacy proposal retained for manual review only",
        }
    else:
        try:
            reproduction = validate_repro_spec(
                raw.get("reproduction"), eligible_paths=eligible_paths
            )
        except ReproSpecError as exc:
            raise ExecutionRefused(f"invalid declarative reproduction: {exc}") from exc

    root_cause = str(raw.get("root_cause") or "").strip().upper()
    if root_cause and root_cause not in {item.value for item in RootCause}:
        root_cause = ""

    return PatchProposal(
        root_cause=root_cause,
        summary=str(raw.get("summary") or "")[:MAX_SUMMARY],
        claimed_risk=str(raw.get("risk_tier") or "HIGH").upper(),
        confidence=coerce_confidence(raw.get("confidence")),
        expected_invariant=str(raw.get("expected_invariant") or "")[:300],
        files=files,
        reproduction=reproduction,
        model=model,
    )


def build_planner_messages(context: CodeRepairContext) -> list[dict[str, Any]]:
    import json

    return [
        {"role": "system", "content": PATCH_PLANNER_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(context.to_payload(), ensure_ascii=False),
        },
    ]


class PatchPlanner:
    """One bounded planner call, with at most one reformat retry."""

    def __init__(
        self,
        provider_factory,
        config,
        *,
        max_retries: int = 1,
        logger=print,
    ) -> None:
        self.provider_factory = provider_factory
        self.config = config
        self.max_retries = int(max_retries)
        self.log = logger
        self.calls = 0
        self.usage: list[dict[str, Any]] = []

    def plan(
        self, context: CodeRepairContext, *, max_calls: int = 1
    ) -> PatchProposal | None:
        """Return a validated proposal, or None. Never raises."""
        if not context.usable:
            self.log("[PATCH] context could not be narrowed; no planning")
            return None

        model_key = self.config.routing.get(ROLE_PATCH_PLANNER) or (
            self.config.routing.get("heavy", "")
        )
        model = self.config.models.get(model_key)
        if model is None:
            self.log("[PATCH] no patch_planner model configured")
            return None

        messages = build_planner_messages(context)
        attempts = 0
        semantic_calls = 0
        max_calls = max(1, int(max_calls))
        while attempts <= self.max_retries:
            if semantic_calls >= max_calls:
                self.log("[PATCH] planner candidate budget exhausted")
                return None
            attempts += 1
            semantic_calls += 1
            self.calls += 1
            try:
                provider = self.provider_factory(model_key, model)
                response: ProviderResult = provider.complete(
                    messages,
                    difficult=True,
                    json_schema=PATCH_PROPOSAL_SCHEMA,
                    max_tokens=1600,
                )
            except ProviderError as exc:
                self.log(f"[PATCH] planner unavailable: {exc.category}")
                return None

            self.usage.append(
                {
                    "role": ROLE_PATCH_PLANNER,
                    "model": response.model,
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "attempts": response.attempts,
                }
            )
            try:
                proposal = parse_proposal(
                    response.json(),
                    eligible_paths=context.eligible_paths,
                    model=response.model,
                )
                self.log(
                    f"[PATCH] proposal for {[f['path'] for f in proposal.files]}"
                )
                return proposal
            except (ExecutionRefused, ProviderError) as exc:
                self.log(f"[PATCH] proposal rejected: {exc}")
                if attempts > self.max_retries:
                    return None
        return None
