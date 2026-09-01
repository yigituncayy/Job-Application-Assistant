"""Patch maintenance: the safe-boundary orchestrator. Spec sections 3, 22, 29.

Planning never happens inline during a browser recovery. A structural incident
only QUEUES a candidate; this module processes the queue between jobs or from
the manual CLI, so a live application is never stalled running pytest.

The pipeline is: aggregate -> narrow context -> plan -> stage -> reproduce ->
gate -> promote or propose. Every step fails closed and every failure is
swallowed, because a maintenance problem must not affect the next application.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .code_context import NON_PATCHABLE, build_context, eligible_targets
from .memory import AIRepairMemory
from .patch_manager import (
    STATUS_GATES_FAILED,
    STATUS_PLANNED,
    STATUS_STALE_BASE,
    STATUS_UNREPRODUCED,
    PatchManager,
    PatchPaths,
)
from .patch_planner import PatchPlanner
from .provider import build_provider_factory
from .source_version import external_code_version
from .types import GateStatus, PatchStatus, RiskTier, RootCause
from .... import obs


#: Full offline regression sets, chosen by Python and never by a model.
EXTERNAL_REGRESSION_TESTS: tuple[str, ...] = (
    "tests/test_external_core.py",
    "tests/test_external_field_hardening_v40.py",
    "tests/test_location_city_v37.py",
    "tests/test_salary_policy.py",
    "tests/test_v39_resilience.py",
    "tests/test_v42_missing_form_answers.py",
    "tests/test_v42_pipeline_recovery.py",
    "tests/test_v43_success_accounts.py",
    "tests/test_v44_resilience.py",
)

AI_REGRESSION_TESTS: tuple[str, ...] = (
    "tests/test_ai_foundation.py",
    "tests/test_ai_browser_boundary.py",
    "tests/test_ai_boundary_hardening.py",
    "tests/test_ai_final_boundary.py",
    "tests/test_ai_provider_router.py",
    "tests/test_ai_agent_vision.py",
    "tests/test_ai_contract_fixes.py",
    "tests/test_ai_final_invariants.py",
    "tests/test_ai_stage4_runtime.py",
    "tests/test_ai_stage5_selfheal.py",
)


@dataclass(slots=True)
class MaintenanceResult:
    patch_id: str = ""
    status: str = "NO_CANDIDATE"
    risk_tier: str = ""
    detail: str = ""
    gates: list[dict[str, str]] = field(default_factory=list)
    promoted: bool = False
    artifact_dir: str = ""

    def describe(self) -> str:
        return f"{self.patch_id or '-'} {self.status}: {self.detail}"


class PatchMaintenance:
    """Processes queued structural candidates at a safe boundary."""

    def __init__(
        self,
        config: Any,
        memory: AIRepairMemory,
        project_root: Path,
        *,
        transport: Any = None,
        logger=print,
    ) -> None:
        self.config = config
        self.memory = memory
        self.project_root = Path(project_root)
        self.log = logger
        source = getattr(config, "source_repair", None)
        self.enabled = bool(getattr(source, "enabled", False))
        self.auto_promote = bool(
            getattr(source, "auto_promote_medium_risk", False)
        )
        self.max_per_boundary = int(
            getattr(source, "max_candidates_per_boundary", 1)
        )
        self.manager = PatchManager(
            PatchPaths.build(self.project_root),
            require_reproduction_test=bool(
                getattr(source, "require_reproduction_test", True)
            ),
            require_full_external_tests=bool(
                getattr(source, "require_full_external_tests", True)
            ),
            require_all_ai_tests=bool(
                getattr(source, "require_all_ai_tests", True)
            ),
            require_easy_integrity=bool(
                getattr(source, "require_easy_integrity", True)
            ),
            auto_promote_medium_risk=self.auto_promote,
            max_target_files=int(getattr(source, "max_target_files", 4)),
            max_changed_lines=int(getattr(source, "max_changed_lines", 160)),
            logger=logger,
        )
        self.planner = PatchPlanner(
            build_provider_factory(config, transport), config, logger=logger
        )

    # -- aggregation -------------------------------------------------------

    def pending_candidates(self) -> list[dict[str, Any]]:
        """Return DB-backed candidates hydrated from their linked incidents."""
        try:
            rows = self.memory.list_patches(PatchStatus.CANDIDATE)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[PATCH] candidate query failed: {type(exc).__name__}")
            return []
        candidates: list[dict[str, Any]] = []
        for row in rows:
            try:
                item = self.memory.hydrate_patch_candidate(row)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[PATCH] candidate hydration failed: {type(exc).__name__}")
                continue
            candidates.append(item)
        return sorted(candidates, key=lambda e: int(e.get("occurrences") or 1), reverse=True)

    # -- pipeline ----------------------------------------------------------

    def process_pending(
        self, *, dry_run: bool = False, limit: int | None = None
    ) -> list[MaintenanceResult]:
        results: list[MaintenanceResult] = []
        if not self.enabled:
            self.log("[PATCH] source repair disabled")
            return results

        candidates = self.pending_candidates()
        budget = limit if limit is not None else self.max_per_boundary
        for candidate in candidates[:budget]:
            try:
                results.append(self.process_one(candidate, dry_run=dry_run))
            except Exception as exc:  # noqa: BLE001
                # A maintenance failure must never affect the next application.
                self.log(f"[PATCH] maintenance error: {type(exc).__name__}: {exc}")
                results.append(
                    MaintenanceResult(
                        patch_id=str(candidate.get("patch_id") or ""),
                        status="ERROR", detail=type(exc).__name__,
                    )
                )
        return results

    def process_one(
        self, candidate: dict[str, Any], *, dry_run: bool = False
    ) -> MaintenanceResult:
        patch_id = str(candidate.get("patch_id") or f"pat_{uuid.uuid4().hex[:12]}")
        result = MaintenanceResult(patch_id=patch_id)

        try:
            root_cause = RootCause(str(candidate.get("root_cause") or ""))
        except ValueError:
            result.status = PatchStatus.REJECTED.value
            result.detail = "unknown root cause"
            self._record(patch_id, result)
            return result

        if root_cause in NON_PATCHABLE:
            # Language aliases, option synonyms, bad answers, transient network
            # and security are data/manual problems, never source patches.
            result.status = PatchStatus.REJECTED.value
            result.detail = f"{root_cause.value} is not a source-patchable cause"
            self._record(patch_id, result)
            return result

        ats = str(candidate.get("ats") or "")
        eligible = eligible_targets(root_cause, ats, self.project_root)
        if not eligible:
            result.status = PatchStatus.PROPOSAL_ONLY.value
            result.detail = "no eligible source target could be narrowed"
            self._record(patch_id, result)
            return result

        context = build_context(
            root_cause=root_cause,
            project_root=self.project_root,
            ats=ats,
            host=str(candidate.get("host") or ""),
            expected_invariant=str(candidate.get("expected_invariant") or ""),
            actual_behavior=str(candidate.get("actual_behavior") or ""),
            evidence=list(candidate.get("evidence") or []),
            focus_names=list(candidate.get("focus_names") or []),
        )

        usage_start = len(self.planner.usage)
        proposal_obj = self.planner.plan(
            context, max_calls=int(getattr(getattr(self.config, "source_repair", None), "max_patch_planner_calls_per_candidate", 1))
        )
        for usage in self.planner.usage[usage_start:]:
            try:
                from .types import ModelUsage
                self.memory.record_usage(ModelUsage(
                    model=str(usage.get("model") or ""), route="patch_planner",
                    input_tokens=int(usage.get("input_tokens") or 0),
                    output_tokens=int(usage.get("output_tokens") or 0),
                    retries=max(0, int(usage.get("attempts") or 1) - 1), outcome="completed",
                ), incident_id=f"patch:{patch_id}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[PATCH] planner usage audit failed: {type(exc).__name__}")
        if proposal_obj is None:
            result.status = STATUS_PLANNED
            result.detail = "planner produced no usable proposal"
            self._record(patch_id, result)
            return result

        proposal = proposal_obj.to_dict()
        staged = self.manager.stage(
            patch_id, proposal, eligible_paths=context.eligible_paths
        )
        result.risk_tier = staged.risk_tier.value

        try:
            # Strict gate order: never execute staged test code if static/compile
            # gates already blocked the proposal.
            if not staged.report.blockers:
                self.manager.run_changed_set_gates(staged)
            if not staged.report.blockers:
                self.manager.run_reproduction(staged, proposal)
            if not staged.report.blockers:
                self.manager.run_test_gates(
                    staged,
                    targeted_tests=list(context.related_tests),
                    external_tests=list(EXTERNAL_REGRESSION_TESTS),
                    ai_tests=list(AI_REGRESSION_TESTS),
                )
            if not staged.report.blockers:
                self.manager.run_easy_integrity(staged)
            if not staged.report.blockers:
                self.manager.run_backup_gate(staged)

            result.gates = [
                {"gate": g.name, "status": g.status.value, "detail": g.detail}
                for g in staged.report.results
            ]
            artifacts = self.manager.write_artifacts(staged, proposal)
            result.artifact_dir = str(artifacts)

            repro_before = next(
                (g for g in staged.report.results
                 if g.name == "G5_REPRO_FAILS_BEFORE"), None
            )
            if repro_before is not None and repro_before.status is GateStatus.FAIL:
                # The test passed on unpatched code, so the defect is not proven.
                result.status = STATUS_UNREPRODUCED
                result.detail = "reproduction passed before patch; not proven"
                self._record(patch_id, result, staged)
                return result

            if dry_run:
                allowed, reason = self.manager.can_promote(staged)
                result.status = "DRY_RUN"
                result.detail = (
                    f"would promote: {reason}" if allowed
                    else f"would NOT promote: {reason}"
                )
                self._record(patch_id, result, staged)
                return result

            status, detail = self.manager.promote(staged)
            result.status = status
            result.detail = detail
            result.promoted = status in {
                PatchStatus.PROMOTED.value, "PROMOTED_PENDING_RESTART"
            }
            if not result.promoted and status == PatchStatus.PROPOSAL_ONLY.value:
                result.status = (
                    STATUS_GATES_FAILED if staged.report.blockers
                    else PatchStatus.PROPOSAL_ONLY.value
                )
            self._record(patch_id, result, staged)
            if result.promoted:
                try:
                    self.memory.set_promoted_code_version(
                        patch_id, external_code_version(self.project_root)
                    )
                except Exception as exc:  # noqa: BLE001
                    self.log(f"[PATCH] promoted version audit failed: {type(exc).__name__}")
            return result
        finally:
            self.manager.cleanup_staging(staged)

    # -- persistence -------------------------------------------------------

    def _record(
        self, patch_id: str, result: MaintenanceResult, staged: Any = None
    ) -> None:
        try:
            for gate in result.gates:
                self.memory.record_gate(
                    patch_id,
                    phase="stage5",
                    gate_name=gate["gate"],
                    status=gate["status"],
                    detail=gate["detail"],
                )
            summary = "; ".join(
                f"{g['gate']}={g['status']}" for g in result.gates
            )
            self.memory.set_patch_status_text(
                patch_id,
                result.status,
                gate_summary=summary[:2000],
                blocked_by=result.detail[:300],
                backup_dir=str(self.manager.paths.backup_dir / patch_id),
                original_hashes=getattr(staged, "base_hashes", None),
                patched_hashes=getattr(staged, "patched_hashes", None),
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[PATCH] audit write failed: {type(exc).__name__}")

    @staticmethod
    def _to_status(raw: str) -> PatchStatus:
        try:
            return PatchStatus(raw)
        except ValueError:
            mapping = {
                STATUS_UNREPRODUCED: PatchStatus.PROPOSAL_ONLY,
                STATUS_GATES_FAILED: PatchStatus.REJECTED,
                STATUS_STALE_BASE: PatchStatus.PROPOSAL_ONLY,
                STATUS_PLANNED: PatchStatus.CANDIDATE,
                "PROMOTED_PENDING_RESTART": PatchStatus.PROMOTED,
                "DRY_RUN": PatchStatus.CANDIDATE,
                "ERROR": PatchStatus.FAILED,
                "NO_CANDIDATE": PatchStatus.CANDIDATE,
            }
            return mapping.get(raw, PatchStatus.PROPOSAL_ONLY)

    # -- rollback ----------------------------------------------------------

    def rollback(self, patch_id: str) -> MaintenanceResult:
        result = MaintenanceResult(patch_id=patch_id)
        row = self.memory.get_patch(patch_id)
        if row is None:
            result.status = "NOT_FOUND"
            result.detail = "no such patch"
            return result
        try:
            promoted = json.loads(row["patched_hashes"] or "{}")
        except (ValueError, TypeError):
            promoted = {}
        status, detail = self.manager.rollback(patch_id, promoted)
        result.status = status
        result.detail = detail
        try:
            self.memory.set_patch_status(patch_id, self._to_status(status),
                                         blocked_by=detail[:300])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "rollback")
        return result
