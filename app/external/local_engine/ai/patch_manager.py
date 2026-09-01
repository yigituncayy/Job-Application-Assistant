"""Deterministic patch staging, gating, promotion and rollback.

Spec sections 6-20. This module never gives a model file-write authority: it
parses a structured proposal, applies it inside an isolated staging tree, runs
a fixed gate chain chosen by Python, and only then considers touching live
source.

The load-bearing rules, all enforced here:

* **Live source is never written until every gate passes.** Staging is a copy.
* **UNAVAILABLE blocks exactly like FAIL.** A gate that could not run is not a
  gate that passed. ``GateReport.passed`` also refuses an empty report.
* **Reproduction must fail BEFORE and pass AFTER.** A test that already passes
  proves nothing, so the candidate is marked UNREPRODUCED rather than promoted.
* **The changed set is re-checked after staging**, so a diff that reached a
  protected path by a malformed header is caught even if the declared paths
  looked clean.
* **HIGH risk is proposal-only, always.** Python's ``classify_risk`` decides;
  the model's own risk claim is ignored.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import patch_safety as ps
from .repro_harness import ReproSpecError, run_repro_spec, validate_repro_spec
from .types import (
    GateReport,
    GateResult,
    GateStatus,
    PatchCandidate,
    PatchStatus,
    RiskTier,
)


#: Additional statuses used by the source-repair flow.
STATUS_PLANNING = "PLANNING"
STATUS_PLANNED = "PLANNED"
STATUS_UNREPRODUCED = "UNREPRODUCED"
STATUS_STAGING = "STAGING"
STATUS_GATES_FAILED = "GATES_FAILED"
STATUS_READY = "READY_TO_PROMOTE"
STATUS_PENDING_RESTART = "PROMOTED_PENDING_RESTART"
STATUS_STALE_BASE = "STALE_BASE"
STATUS_ROLLBACK_CONFLICT = "ROLLBACK_CONFLICT"

TEST_TIMEOUT_SECONDS = 300


# --------------------------------------------------------------------------
# Generated-test safety
# --------------------------------------------------------------------------

#: Imports a generated reproduction test may use. Anything else is refused:
#: the test is model-written code that this process is about to execute.
_TEST_IMPORT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "unittest", "pytest", "json", "re", "math", "types", "typing",
        "dataclasses", "pathlib", "collections", "itertools", "functools",
        "textwrap", "copy", "enum", "app", "tests", "unicodedata", "html",
    }
)

_TEST_FORBIDDEN_CALLS: frozenset[str] = frozenset(
    {
        "eval", "exec", "compile", "__import__", "open",
        "os.system", "os.remove", "os.unlink", "os.rmdir", "os.removedirs",
        "shutil.rmtree", "shutil.move", "subprocess.run", "subprocess.Popen",
        "subprocess.call", "subprocess.check_output", "socket.socket",
        "urllib.request.urlopen", "requests.get", "requests.post",
        "os.getenv", "os.environ.get",
    }
)

_MAX_TEST_SLEEP_SECONDS = 1.0


def validate_generated_test(source: str) -> list[ps.SafetyFinding]:
    """AST-scan an LLM-written test before this process executes it.

    Spec section 12. The test is untrusted code; a passing scan is a
    precondition for running it at all.
    """
    findings: list[ps.SafetyFinding] = []
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [
            ps.SafetyFinding("TEST_SYNTAX", str(exc.msg), "<generated>", exc.lineno or 0)
        ]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in _TEST_IMPORT_ALLOWLIST:
                    findings.append(
                        ps.SafetyFinding(
                            "TEST_IMPORT", f"import {alias.name} not permitted",
                            "<generated>", node.lineno,
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root and root not in _TEST_IMPORT_ALLOWLIST:
                findings.append(
                    ps.SafetyFinding(
                        "TEST_IMPORT", f"import from {node.module} not permitted",
                        "<generated>", node.lineno,
                    )
                )
        elif isinstance(node, ast.Call):
            name = ps._dotted_name(node.func)
            if name in _TEST_FORBIDDEN_CALLS:
                findings.append(
                    ps.SafetyFinding(
                        "TEST_CALL", f"{name}() not permitted in a generated test",
                        "<generated>", node.lineno,
                    )
                )
            if name in ("time.sleep", "sleep"):
                argument = node.args[0] if node.args else None
                value = (
                    argument.value
                    if isinstance(argument, ast.Constant)
                    and isinstance(argument.value, (int, float))
                    else None
                )
                if value is None or value > _MAX_TEST_SLEEP_SECONDS:
                    findings.append(
                        ps.SafetyFinding(
                            "TEST_SLEEP",
                            f"sleep must be <= {_MAX_TEST_SLEEP_SECONDS}s",
                            "<generated>", node.lineno,
                        )
                    )
        elif isinstance(node, ast.While):
            test = node.test
            if isinstance(test, ast.Constant) and test.value is True:
                findings.append(
                    ps.SafetyFinding(
                        "TEST_LOOP", "while True is not permitted",
                        "<generated>", node.lineno,
                    )
                )
    return findings


# --------------------------------------------------------------------------
# Unified diff application (deterministic, no shelling out)
# --------------------------------------------------------------------------


class DiffError(Exception):
    """Malformed or non-applying diff. Always caught."""


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_unified_diff(original: str, diff_text: str) -> str:
    """Apply a unified diff in pure Python.

    Shelling out to ``patch``/``git apply`` would hand a model-authored string
    to a process with filesystem authority. This parser only ever produces a
    new in-memory string, and refuses anything whose context does not match.
    """
    if not diff_text.strip():
        raise DiffError("empty diff")

    lines = original.splitlines(keepends=False)
    result: list[str] = []
    cursor = 0
    applied_any = False

    diff_lines = diff_text.splitlines()
    index = 0
    while index < len(diff_lines):
        line = diff_lines[index]
        if line.startswith(("--- ", "+++ ", "diff ", "index ")):
            index += 1
            continue
        match = _HUNK_RE.match(line)
        if not match:
            index += 1
            continue

        start = int(match.group(1))
        old_count = int(match.group(2) or 1)
        if start < 1:
            raise DiffError(f"invalid hunk start {start}")
        # Copy untouched lines ahead of the hunk.
        if start - 1 < cursor:
            raise DiffError("overlapping or out-of-order hunks")
        result.extend(lines[cursor : start - 1])
        cursor = start - 1

        index += 1
        consumed = 0
        while index < len(diff_lines) and consumed <= old_count:
            body = diff_lines[index]
            if _HUNK_RE.match(body):
                break
            if body.startswith("\\"):  # "\ No newline at end of file"
                index += 1
                continue
            marker, content = (body[:1], body[1:]) if body else (" ", "")
            if marker == " ":
                if cursor >= len(lines) or lines[cursor] != content:
                    raise DiffError(
                        f"context mismatch at line {cursor + 1}"
                    )
                result.append(content)
                cursor += 1
                consumed += 1
            elif marker == "-":
                if cursor >= len(lines) or lines[cursor] != content:
                    raise DiffError(
                        f"removal mismatch at line {cursor + 1}"
                    )
                cursor += 1
                consumed += 1
            elif marker == "+":
                result.append(content)
                applied_any = True
            else:
                break
            index += 1

    if not applied_any:
        raise DiffError("diff produced no changes")
    result.extend(lines[cursor:])
    return "\n".join(result) + ("\n" if original.endswith("\n") else "")


# --------------------------------------------------------------------------
# Patch manager
# --------------------------------------------------------------------------


@dataclass(slots=True)
class PatchPaths:
    project_root: Path
    staging_dir: Path
    backup_dir: Path
    artifact_dir: Path

    @classmethod
    def build(cls, project_root: Path, config: Any = None) -> "PatchPaths":
        root = Path(project_root)
        return cls(
            project_root=root,
            staging_dir=root / "data" / "ai_patch_staging",
            backup_dir=root / "data" / "ai_patch_backups",
            artifact_dir=root / "data" / "ai_patch_artifacts",
        )


@dataclass(slots=True)
class StagedPatch:
    patch_id: str
    staging_root: Path
    target_paths: list[str] = field(default_factory=list)
    base_hashes: dict[str, str] = field(default_factory=dict)
    patched_hashes: dict[str, str] = field(default_factory=dict)
    repro_path: str = ""
    risk_tier: RiskTier = RiskTier.HIGH
    report: GateReport = field(default_factory=GateReport)


class PatchManager:
    """Stages, gates, promotes and rolls back source patches."""

    def __init__(
        self,
        paths: PatchPaths,
        *,
        require_reproduction_test: bool = True,
        require_full_external_tests: bool = True,
        require_all_ai_tests: bool = True,
        require_easy_integrity: bool = True,
        auto_promote_medium_risk: bool = True,
        max_target_files: int = 4,
        max_changed_lines: int = 160,
        logger=print,
    ) -> None:
        self.paths = paths
        self.require_reproduction_test = require_reproduction_test
        self.require_full_external_tests = require_full_external_tests
        self.require_all_ai_tests = require_all_ai_tests
        self.require_easy_integrity = require_easy_integrity
        self.auto_promote_medium_risk = auto_promote_medium_risk
        self.max_target_files = max_target_files
        self.max_changed_lines = max_changed_lines
        self.log = logger

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _live(self, relative: str) -> Path:
        return self.paths.project_root / relative

    def _run_pytest(
        self, staging_root: Path, targets: list[str], *, expect_failure: bool = False
    ) -> tuple[GateStatus, str]:
        """Run a FIXED pytest command chosen by Python, never by the model."""
        if not targets:
            return GateStatus.UNAVAILABLE, "no test targets selected"
        missing = [t for t in targets if not (staging_root / t).exists()]
        if missing:
            return GateStatus.UNAVAILABLE, f"missing test targets: {missing[:4]}"
        existing = list(targets)
        command = [
            sys.executable, "-m", "pytest", *existing,
            "-q", "--no-header", "-p", "no:cacheprovider",
        ]
        env = dict(os.environ)
        for key in list(env):
            upper = key.upper()
            if key == "GROQ_API_KEY" or any(token in upper for token in ("API_KEY", "TOKEN", "COOKIE", "SESSION", "AUTH_SECRET")):
                env.pop(key, None)
        env["PYTHONNOUSERSITE"] = "1"
        env["EAA_TEST_NO_NETWORK"] = "1"
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                command,
                cwd=str(staging_root),
                capture_output=True,
                text=True,
                timeout=TEST_TIMEOUT_SECONDS,
                env=env,
            )
        except FileNotFoundError:
            return GateStatus.UNAVAILABLE, "pytest is not installed"
        except subprocess.TimeoutExpired:
            return GateStatus.UNAVAILABLE, "test run timed out"

        tail = (completed.stdout or "").strip().splitlines()[-1:] or [""]
        detail = tail[0][:300]
        passed = completed.returncode == 0
        if expect_failure:
            return (GateStatus.PASS if not passed else GateStatus.FAIL), detail
        return (GateStatus.PASS if passed else GateStatus.FAIL), detail

    # -- staging -----------------------------------------------------------

    def stage(
        self,
        patch_id: str,
        proposal: dict[str, Any],
        *,
        eligible_paths: list[str],
    ) -> StagedPatch:
        """Copy the project, apply the diff in the copy, and gate it.

        Live source is untouched throughout; the caller decides afterwards
        whether the result may be promoted.
        """
        staging_root = self.paths.staging_dir / patch_id
        staged = StagedPatch(patch_id=patch_id, staging_root=staging_root)
        report = staged.report

        files = proposal.get("files")
        if not isinstance(files, list) or not files:
            report.add(GateResult("G1_PATH_POLICY", GateStatus.FAIL,
                                  "proposal declares no files"))
            return staged

        target_paths = [ps.normalize_relative(f.get("path", "")) for f in files]
        staged.target_paths = target_paths

        # ---- G1 path policy ---------------------------------------------
        findings = ps.validate_paths(
            target_paths, self.paths.project_root, max_files=self.max_target_files
        )
        for path in target_paths:
            if path not in eligible_paths:
                findings.append(
                    ps.SafetyFinding(
                        "NOT_ELIGIBLE",
                        "path was not offered to the planner",
                        path,
                    )
                )
        report.add(
            GateResult(
                "G1_PATH_POLICY",
                GateStatus.FAIL if findings else GateStatus.PASS,
                "; ".join(str(f) for f in findings)[:400],
            )
        )
        if findings:
            return staged

        # ---- copy project shadow ----------------------------------------
        try:
            self._materialize(staging_root)
        except Exception as exc:  # noqa: BLE001
            report.add(GateResult.unavailable(
                "G1_PATH_POLICY", f"staging failed: {type(exc).__name__}"
            ))
            return staged

        # ---- apply diffs -------------------------------------------------
        after_sources: dict[str, str] = {}
        before_sources: dict[str, str] = {}
        changed_lines = 0
        for entry in files:
            relative = ps.normalize_relative(entry.get("path", ""))
            live = self._live(relative)
            try:
                original = live.read_text(encoding="utf-8")
            except OSError as exc:
                report.add(GateResult("G1_PATH_POLICY", GateStatus.FAIL,
                                      f"cannot read {relative}: {exc}"))
                return staged
            before_sources[relative] = original
            staged.base_hashes[relative] = self._hash(original)
            try:
                patched = apply_unified_diff(
                    original, str(entry.get("unified_diff") or "")
                )
            except DiffError as exc:
                report.add(GateResult("G1_PATH_POLICY", GateStatus.FAIL,
                                      f"diff rejected for {relative}: {exc}"))
                return staged
            after_sources[relative] = patched
            staged.patched_hashes[relative] = self._hash(patched)
            changed_lines += sum(
                1
                for a, b in zip(patched.splitlines(), original.splitlines())
                if a != b
            ) + abs(len(patched.splitlines()) - len(original.splitlines()))
            (staging_root / relative).write_text(patched, encoding="utf-8")

        # ---- G2 static safety -------------------------------------------
        static: list[ps.SafetyFinding] = []
        for relative, patched in after_sources.items():
            static.extend(
                ps.scan_new_ast_risks(before_sources[relative], patched, relative)
            )
            static.extend(
                ps.scan_for_new_endpoints(before_sources[relative], patched, relative)
            )
        report.add(
            GateResult(
                "G2_STATIC_SAFETY",
                GateStatus.FAIL if static else GateStatus.PASS,
                "; ".join(str(f) for f in static)[:400],
            )
        )

        # ---- G3 patch size ----------------------------------------------
        report.add(
            GateResult(
                "G3_PATCH_SIZE",
                GateStatus.PASS if changed_lines <= self.max_changed_lines
                else GateStatus.FAIL,
                f"{changed_lines} changed lines (limit {self.max_changed_lines})",
            )
        )

        # ---- G4 compile --------------------------------------------------
        compile_detail = ""
        compile_ok = True
        for relative, patched in after_sources.items():
            try:
                ast.parse(patched)
            except SyntaxError as exc:
                compile_ok = False
                compile_detail = f"{relative}: {exc.msg} line {exc.lineno}"
                break
        report.add(
            GateResult(
                "G4_PY_COMPILE",
                GateStatus.PASS if compile_ok else GateStatus.FAIL,
                compile_detail,
            )
        )

        # ---- G13 dependency change --------------------------------------
        dependency_touched = any(
            relative.endswith(("requirements.txt", "pyproject.toml", "setup.py"))
            for relative in target_paths
        )
        report.add(
            GateResult(
                "G13_NO_DEPENDENCY_CHANGE",
                GateStatus.FAIL if dependency_touched else GateStatus.PASS,
                "dependency files are manual-review only"
                if dependency_touched else "",
            )
        )

        staged.risk_tier = ps.classify_risk(target_paths)
        return staged

    def _materialize(self, staging_root: Path) -> None:
        """Create the shadow tree. Only what the gates need is copied."""
        if staging_root.exists():
            shutil.rmtree(staging_root)
        staging_root.mkdir(parents=True, exist_ok=True)
        root = self.paths.project_root
        for name in ("app", "tests"):
            source = root / name
            if source.is_dir():
                shutil.copytree(
                    source, staging_root / name,
                    ignore=shutil.ignore_patterns(
                        "__pycache__", "*.pyc", ".venv", "data", "*.db",
                        "*.db-wal", "*.db-shm", ".env", "*.pem", "*.key",
                    ),
                    symlinks=False,
                )
        for name in (
            "verify_easy_core.py", "easy_core_manifest.json", "config.json",
            "easy_main.py", "main.py", "external_main.py", "external_config.json",
        ):
            source = root / name
            if source.is_file():
                shutil.copy2(source, staging_root / name)

    # -- reproduction ------------------------------------------------------

    def run_reproduction(self, staged: StagedPatch, proposal: dict[str, Any]) -> None:
        """Declarative fail-before/pass-after; no model-authored Python executes."""
        raw = proposal.get("reproduction")
        try:
            spec = validate_repro_spec(raw, eligible_paths=staged.target_paths)
        except ReproSpecError as exc:
            status = GateStatus.UNAVAILABLE if self.require_reproduction_test else GateStatus.PASS
            staged.report.add(GateResult("G5_REPRO_FAILS_BEFORE", status, f"declarative repro unavailable: {exc}"))
            staged.report.add(GateResult("G6_REPRO_PASSES_AFTER", status, "declarative repro unavailable"))
            return
        before = run_repro_spec(self.paths.project_root, spec)
        staged.report.add(GateResult(
            "G5_REPRO_FAILS_BEFORE",
            GateStatus.PASS if not before.passed else GateStatus.FAIL,
            "baseline reproduced failure" if not before.passed else "reproduction already passes on baseline",
        ))
        if before.passed:
            staged.report.add(GateResult("G6_REPRO_PASSES_AFTER", GateStatus.UNAVAILABLE, "baseline defect not reproduced"))
            return
        after = run_repro_spec(staged.staging_root, spec)
        staged.report.add(GateResult(
            "G6_REPRO_PASSES_AFTER", GateStatus.PASS if after.passed else GateStatus.FAIL, after.detail
        ))

    # -- test gates --------------------------------------------------------

    def run_test_gates(
        self, staged: StagedPatch, *, targeted_tests: list[str],
        external_tests: list[str], ai_tests: list[str],
    ) -> None:
        status, detail = self._run_pytest(staged.staging_root, targeted_tests)
        staged.report.add(GateResult("G7_TARGETED_TESTS", status, detail))

        if self.require_full_external_tests:
            status, detail = self._run_pytest(staged.staging_root, external_tests)
            staged.report.add(
                GateResult("G8_FULL_EXTERNAL_REGRESSION", status, detail)
            )
        if self.require_all_ai_tests:
            status, detail = self._run_pytest(staged.staging_root, ai_tests)
            staged.report.add(GateResult("G9_ALL_AI_TESTS", status, detail))

    def run_easy_integrity(self, staged: StagedPatch) -> None:
        """The real verifier. Never stubbed (spec section 14)."""
        verifier = staged.staging_root / "verify_easy_core.py"
        manifest = staged.staging_root / "easy_core_manifest.json"
        if not verifier.is_file() or not manifest.is_file():
            staged.report.add(GateResult.unavailable(
                "G10_EASY_INTEGRITY",
                "verify_easy_core.py or manifest missing from staging",
            ))
            return
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [sys.executable, "verify_easy_core.py"],
                cwd=str(staged.staging_root),
                capture_output=True, text=True, timeout=120,
            )
        except Exception as exc:  # noqa: BLE001
            staged.report.add(GateResult.unavailable(
                "G10_EASY_INTEGRITY", f"{type(exc).__name__}"
            ))
            return
        staged.report.add(
            GateResult(
                "G10_EASY_INTEGRITY",
                GateStatus.PASS if completed.returncode == 0 else GateStatus.FAIL,
                (completed.stdout or "").strip().splitlines()[-1:][0][:200]
                if completed.stdout else "",
            )
        )

    @staticmethod
    def _tree_manifest(root: Path) -> dict[str, str]:
        manifest: dict[str, str] = {}
        for top in ("app", "tests"):
            base = root / top
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                    continue
                try:
                    relative = path.relative_to(root).as_posix()
                    manifest[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
                except OSError:
                    continue
        return manifest

    def run_changed_set_gates(self, staged: StagedPatch) -> None:
        """Manifest comparison catches additions, modifications and deletions."""
        baseline = self._tree_manifest(self.paths.project_root)
        shadow = self._tree_manifest(staged.staging_root)
        all_paths = set(baseline) | set(shadow)
        changed = sorted(path for path in all_paths if baseline.get(path) != shadow.get(path))
        allowed = set(staged.target_paths)
        unexpected = [path for path in changed if path not in allowed]
        actual_targets = [path for path in changed if path in allowed]
        findings = ps.assert_changed_set(actual_targets, staged.target_paths, self.paths.project_root)
        missing_targets = [path for path in staged.target_paths if path not in actual_targets]
        if missing_targets:
            findings.append(ps.SafetyFinding("UNCHANGED_TARGET", f"declared target did not change: {missing_targets[:4]}", missing_targets[0]))
        staged.report.add(GateResult(
            "G11_PROTECTED_CHANGED_SET", GateStatus.FAIL if findings else GateStatus.PASS,
            "; ".join(str(f) for f in findings)[:400],
        ))
        staged.report.add(GateResult(
            "G12_NO_UNEXPECTED_FILES", GateStatus.FAIL if unexpected else GateStatus.PASS,
            f"unexpected tree changes: {unexpected[:6]}" if unexpected else "",
        ))

    def run_backup_gate(self, staged: StagedPatch) -> None:
        try:
            self.paths.backup_dir.mkdir(parents=True, exist_ok=True)
            probe = self.paths.backup_dir / ".writable"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            staged.report.add(GateResult("G14_BACKUP_READY", GateStatus.PASS))
        except Exception as exc:  # noqa: BLE001
            staged.report.add(GateResult.unavailable(
                "G14_BACKUP_READY", f"backup dir unusable: {type(exc).__name__}"
            ))

    # -- promotion ---------------------------------------------------------

    def can_promote(self, staged: StagedPatch) -> tuple[bool, str]:
        if staged.risk_tier is not RiskTier.MEDIUM:
            return False, f"{staged.risk_tier.value} risk is proposal-only"
        if not self.auto_promote_medium_risk:
            return False, "auto-promotion disabled by configuration"
        if not staged.report.passed:
            blockers = ", ".join(g.name for g in staged.report.blockers)
            return False, f"blocked by: {blockers or 'no gates ran'}"
        return True, "all gates passed"

    def promote(self, staged: StagedPatch) -> tuple[str, str]:
        """Transactional-enough multi-file promotion with automatic restore."""
        allowed, reason = self.can_promote(staged)
        if not allowed:
            return PatchStatus.PROPOSAL_ONLY.value, reason
        for relative, expected in staged.base_hashes.items():
            try:
                current = self._hash(self._live(relative).read_text(encoding="utf-8"))
            except OSError as exc:
                return STATUS_STALE_BASE, f"cannot read {relative}: {exc}"
            if current != expected:
                return STATUS_STALE_BASE, f"{relative} changed since staging; re-plan required"

        backup_root = self.paths.backup_dir / staged.patch_id
        try:
            backup_root.mkdir(parents=True, exist_ok=True)
            manifest: dict[str, str] = {}
            for relative in staged.target_paths:
                destination = backup_root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self._live(relative), destination)
                manifest[relative] = staged.base_hashes[relative]
            (backup_root / "hashes.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            return PatchStatus.FAILED.value, f"backup failed: {type(exc).__name__}"

        replaced: list[str] = []
        try:
            for relative in staged.target_paths:
                new_text = (staged.staging_root / relative).read_text(encoding="utf-8")
                self._atomic_write(self._live(relative), new_text)
                replaced.append(relative)
            for relative, expected in staged.patched_hashes.items():
                actual = self._hash(self._live(relative).read_text(encoding="utf-8"))
                if actual != expected:
                    raise OSError(f"post-write hash mismatch {relative}")
        except Exception as exc:  # noqa: BLE001
            restore_errors: list[str] = []
            for relative in reversed(replaced):
                try:
                    original = (backup_root / relative).read_text(encoding="utf-8")
                    self._atomic_write(self._live(relative), original)
                    restored = self._hash(self._live(relative).read_text(encoding="utf-8"))
                    if restored != staged.base_hashes[relative]:
                        restore_errors.append(relative)
                except Exception:
                    restore_errors.append(relative)
            if restore_errors:
                return "CRITICAL_ROLLBACK_CONFLICT", f"promotion failed and restore failed for {restore_errors[:4]}"
            return "PROMOTION_FAILED_ROLLED_BACK", f"promotion failed; restored originals ({type(exc).__name__})"

        loaded = any(relative.replace("/", ".")[:-3] in sys.modules for relative in staged.target_paths)
        return (STATUS_PENDING_RESTART if loaded else PatchStatus.PROMOTED.value), "promoted"

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=str(path.parent), delete=False
        )
        try:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()
        os.replace(handle.name, path)

    # -- rollback ----------------------------------------------------------

    def rollback(
        self, patch_id: str, promoted_hashes: dict[str, str]
    ) -> tuple[str, str]:
        """Restore the backup, refusing if the file diverged independently."""
        backup_root = self.paths.backup_dir / patch_id
        manifest_path = backup_root / "hashes.json"
        if not manifest_path.is_file():
            return STATUS_ROLLBACK_CONFLICT, "no backup manifest"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return STATUS_ROLLBACK_CONFLICT, f"unreadable manifest: {exc}"

        for relative in manifest:
            live = self._live(relative)
            try:
                current = self._hash(live.read_text(encoding="utf-8"))
            except OSError as exc:
                return STATUS_ROLLBACK_CONFLICT, f"cannot read {relative}: {exc}"
            expected = promoted_hashes.get(relative)
            if expected and current != expected:
                # Someone edited the file after promotion. Overwriting would
                # destroy their work, so refuse and require manual review.
                return STATUS_ROLLBACK_CONFLICT, (
                    f"{relative} diverged after promotion; manual review needed"
                )

        try:
            for relative in manifest:
                original = (backup_root / relative).read_text(encoding="utf-8")
                self._atomic_write(self._live(relative), original)
        except Exception as exc:  # noqa: BLE001
            return STATUS_ROLLBACK_CONFLICT, f"restore failed: {type(exc).__name__}"

        for relative, expected in manifest.items():
            actual = self._hash(self._live(relative).read_text(encoding="utf-8"))
            if actual != expected:
                return STATUS_ROLLBACK_CONFLICT, f"restored hash mismatch {relative}"
        return PatchStatus.ROLLED_BACK.value, "restored from backup"

    # -- artifacts ---------------------------------------------------------

    @staticmethod
    def _redact_artifact_text(text: str) -> str:
        text = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+\-/=]+", "Bearer [REDACTED]", text)
        text = re.sub(r"(?i)(api[_-]?key|token|secret)\s*[:=]\s*[\"']?[^\s,\"']+", r"\1=[REDACTED]", text)
        return text[:200_000]

    def write_artifacts(
        self, staged: StagedPatch, proposal: dict[str, Any]
    ) -> Path:
        directory = self.paths.artifact_dir / staged.patch_id
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "proposal.json").write_text(
                self._redact_artifact_text(json.dumps(proposal, indent=2, ensure_ascii=False)),
                encoding="utf-8",
            )
            (directory / "gate_report.json").write_text(
                json.dumps(
                    [
                        {"gate": g.name, "status": g.status.value,
                         "detail": g.detail}
                        for g in staged.report.results
                    ],
                    indent=2,
                ),
                encoding="utf-8",
            )
            (directory / "hashes.json").write_text(
                json.dumps(
                    {"base": staged.base_hashes,
                     "patched": staged.patched_hashes},
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[PATCH] artifact write failed: {type(exc).__name__}")
        return directory

    def cleanup_staging(self, staged: StagedPatch) -> None:
        shutil.rmtree(staged.staging_root, ignore_errors=True)
