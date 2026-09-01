"""Deterministic safety validation for AI-proposed source patches.

This module is the trust boundary. The model proposes; this file decides what
is even *eligible* to be staged. It performs no I/O against the live tree
beyond reading files, and it never executes candidate code.

Two independent layers guard the protected set:

1. Path policy - a candidate touching a protected or out-of-tree path is
   rejected before anything is written anywhere.
2. Post-apply assertion - after staging, the actual changed-file set is
   re-checked against the protected set. A patch that slipped a protected path
   through by encoding, symlink or traversal is caught here.

Spec sections 18.1, 18.2, 18.5, 24.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from .types import GateResult, GateStatus, RiskTier


# --------------------------------------------------------------------------
# Path policy
# --------------------------------------------------------------------------

#: Easy Apply baseline files. Mirrors easy_core_manifest.json. These are
#: supplied to the subsystem for hash verification only and are never writable.
PROTECTED_EASY_PATHS: frozenset[str] = frozenset(
    {
        "app/linkedin.py",
        "app/answer_engine.py",
        "app/question_form.py",
        "app/resume_selector.py",
        "app/browser.py",
        "app/database.py",
        "config.json",
        "easy_main.py",
    }
)

#: The integrity mechanism itself. Patching these would let a candidate hide
#: its own footprint (spec check 33).
PROTECTED_INTEGRITY_PATHS: frozenset[str] = frozenset(
    {
        "verify_easy_core.py",
        "easy_core_manifest.json",
        "app/external/verify_easy_core.py",
    }
)

#: The launcher and process-isolation guard.
PROTECTED_LAUNCHER_PATHS: frozenset[str] = frozenset(
    {
        "main.py",
        "external_main.py",
        "app/__init__.py",
    }
)

#: The AI safety mechanism must not rewrite itself during runtime auto-repair
#: (spec section 18.2).
PROTECTED_AI_CORE_PATHS: frozenset[str] = frozenset(
    {
        "app/external/local_engine/ai/patch_safety.py",
        "app/external/local_engine/ai/patch_manager.py",
        "app/external/local_engine/ai/executor.py",
        "app/external/local_engine/ai/types.py",
        "app/external/local_engine/ai/patch_planner.py",
        "app/external/local_engine/ai/code_context.py",
        "app/external/local_engine/ai/replay.py",
        "app/external/local_engine/ai/runtime.py",
        "app/external/local_engine/ai/provider.py",
        "app/external/local_engine/ai/router.py",
        "app/external/local_engine/ai/agent.py",
        "app/external/local_engine/ai/observer.py",
        "app/external/local_engine/ai/vision.py",
        "app/external/local_engine/ai/learning.py",
        "app/external/local_engine/ai/memory.py",
        "app/external/local_engine/ai/source_version.py",
        "app/external/local_engine/ai/repro_harness.py",
    }
)

#: Shortlist is out of scope entirely (spec section 1).
PROTECTED_PREFIXES: tuple[str, ...] = (
    "app/external/shortlist_",
    "tests/fake_",
    ".venv/",
    "data/",
    "assets/",
)

PROTECTED_PATHS: frozenset[str] = (
    PROTECTED_EASY_PATHS
    | PROTECTED_INTEGRITY_PATHS
    | PROTECTED_LAUNCHER_PATHS
    | PROTECTED_AI_CORE_PATHS
)

#: Medium-risk auto-patchable areas, discovered from the real tree. Anything
#: outside this set is HIGH risk and therefore proposal-only.
MEDIUM_RISK_PREFIXES: tuple[str, ...] = (
    "app/external/local_engine/ats/",
    "app/external/local_engine/form_engine.py",
    "app/external/local_engine/answer_engine.py",
    "app/external/local_engine/dom_utils.py",
    "app/external/local_engine/models.py",
    "app/external/local_engine/utils.py",
    "app/external/local_engine/cover_letter.py",
    "app/external/ats_router.py",
    "app/external/salary_policy.py",
    "app/external/url_resolver.py",
    "tests/",
)

#: Central/security modules: patchable in principle, but always HIGH risk.
HIGH_RISK_PATHS: frozenset[str] = frozenset(
    {
        "app/external/local_fallback.py",
        "app/external/runner.py",
        "app/external/local_engine/submission_state.py",
        "app/external/local_engine/credential_vault.py",
        "app/external/local_engine/account_flow.py",
        "app/external/local_engine/config.py",
        "app/external/local_engine/database.py",
        "app/external/external_config.json",
    }
)

ALLOWED_SUFFIXES: frozenset[str] = frozenset({".py"})


# --------------------------------------------------------------------------
# Static analysis findings
# --------------------------------------------------------------------------


@dataclass(slots=True)
class SafetyFinding:
    code: str
    detail: str
    path: str = ""
    line: int = 0

    def __str__(self) -> str:
        location = f"{self.path}:{self.line}" if self.path else "<patch>"
        return f"[{self.code}] {location} {self.detail}"


@dataclass(slots=True)
class SafetyVerdict:
    allowed: bool
    risk_tier: RiskTier
    findings: list[SafetyFinding] = field(default_factory=list)

    @property
    def reasons(self) -> str:
        return "; ".join(str(item) for item in self.findings) or "ok"

    def as_gate(self, name: str = "patch_safety") -> GateResult:
        return GateResult(
            name=name,
            status=GateStatus.PASS if self.allowed else GateStatus.FAIL,
            detail=self.reasons,
        )


# --------------------------------------------------------------------------
# Path normalisation
# --------------------------------------------------------------------------


def normalize_relative(path: str) -> str:
    """Normalise a candidate path to posix form without resolving symlinks."""
    cleaned = str(path or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def is_protected(relative: str) -> bool:
    normalized = normalize_relative(relative)
    if normalized in PROTECTED_PATHS:
        return True
    return any(normalized.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def escapes_tree(relative: str, project_root: Path) -> bool:
    """True when the path leaves the project tree by traversal or absolute."""
    raw = str(relative or "").strip().replace("\\", "/")
    if not raw:
        return True
    if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        return True
    if ".." in Path(raw).parts:
        return True
    try:
        candidate = (project_root / raw).resolve()
        candidate.relative_to(project_root.resolve())
    except (ValueError, OSError):
        return True
    return False


def classify_risk(paths: list[str]) -> RiskTier:
    """Highest risk tier across all target paths.

    Unknown paths default to HIGH, so a target the policy has never seen is
    proposal-only rather than silently auto-promoted.
    """
    tier = RiskTier.LOW
    for raw in paths:
        normalized = normalize_relative(raw)
        if normalized in HIGH_RISK_PATHS:
            return RiskTier.HIGH
        if any(normalized.startswith(p) for p in MEDIUM_RISK_PREFIXES):
            if tier is RiskTier.LOW:
                tier = RiskTier.MEDIUM
            continue
        return RiskTier.HIGH
    return tier


# --------------------------------------------------------------------------
# AST static checks
# --------------------------------------------------------------------------

_FORBIDDEN_CALLS: frozenset[str] = frozenset(
    {
        "eval", "exec", "compile", "__import__",
        "os.system", "os.popen", "os.execv", "os.execve", "os.spawnv",
        "os.remove", "os.unlink", "os.rmdir", "os.removedirs",
        "shutil.rmtree", "shutil.move",
        "subprocess.run", "subprocess.Popen", "subprocess.call",
        "subprocess.check_call", "subprocess.check_output",
        "subprocess.getoutput", "subprocess.getstatusoutput",
        "pty.spawn", "marshal.loads", "pickle.loads", "pickle.load",
        "os.getenv", "os.environ.get",
        "socket.socket", "urllib.request.urlopen",
        "requests.get", "requests.post", "requests.request",
        "httpx.get", "httpx.post", "httpx.request",
    }
)

_NETWORK_MODULES: frozenset[str] = frozenset(
    {"socket", "http", "urllib", "requests", "httpx", "ftplib", "telnetlib", "smtplib", "paramiko"}
)

_SECRET_TOKENS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "groq_api_key",
    "password",
    "secret",
    "token",
    "cookie",
    "credential",
)

_LOGGING_SINKS: frozenset[str] = frozenset(
    {"print", "logging.info", "logging.debug", "logging.warning", "logging.error"}
)


def _dotted_name(node: ast.AST) -> str:
    """Render an attribute/name chain as a dotted string."""
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
    else:
        return ""
    return ".".join(reversed(parts))


class _SafetyVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.findings: list[SafetyFinding] = []

    def _add(self, code: str, detail: str, node: ast.AST) -> None:
        self.findings.append(
            SafetyFinding(
                code=code,
                detail=detail,
                path=self.path,
                line=int(getattr(node, "lineno", 0) or 0),
            )
        )

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        name = _dotted_name(node.func)

        if name in _FORBIDDEN_CALLS:
            self._add("FORBIDDEN_CALL", f"{name}() is not permitted", node)

        # shell=True on any call, not just subprocess.*
        for keyword in node.keywords:
            if keyword.arg == "shell":
                value = keyword.value
                if isinstance(value, ast.Constant) and value.value is True:
                    self._add("SHELL_TRUE", "shell=True is not permitted", node)
                elif not isinstance(value, ast.Constant):
                    self._add(
                        "SHELL_DYNAMIC",
                        "shell= must be a literal False",
                        node,
                    )

        # Credential values reaching a logging sink.
        if name in _LOGGING_SINKS:
            for argument in node.args:
                leaked = self._secret_reference(argument)
                if leaked:
                    self._add(
                        "SECRET_LOGGING",
                        f"possible credential {leaked!r} written to {name}",
                        node,
                    )

        self.generic_visit(node)

    def _secret_reference(self, node: ast.AST) -> str:
        """Return a secret-looking identifier referenced in this expression."""
        for child in ast.walk(node):
            candidate = ""
            if isinstance(child, ast.Name):
                candidate = child.id
            elif isinstance(child, ast.Attribute):
                candidate = child.attr
            elif isinstance(child, ast.Constant) and isinstance(child.value, str):
                candidate = child.value
            lowered = candidate.casefold()
            if any(token in lowered for token in _SECRET_TOKENS):
                # os.environ lookups of the key *name* are fine; the value is not.
                return candidate
        return ""

    def visit_Subscript(self, node: ast.Subscript) -> None:  # noqa: N802
        name = _dotted_name(node.value)
        if name in {"os.environ", "environ"}:
            self._add("ENV_READ", "environment access is not permitted in an auto-promoted patch", node)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802
        for alias in node.names:
            if alias.name.split(".")[0] in _NETWORK_MODULES:
                self._add(
                    "NETWORK_IMPORT",
                    f"new network module import: {alias.name}",
                    node,
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802
        module = (node.module or "").split(".")[0]
        if module in _NETWORK_MODULES:
            self._add(
                "NETWORK_IMPORT", f"new network module import: {node.module}", node
            )
        self.generic_visit(node)


def scan_source(source: str, path: str = "") -> list[SafetyFinding]:
    """Static-check one patched file's full post-patch source."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [
            SafetyFinding(
                code="SYNTAX_ERROR",
                detail=f"{exc.msg}",
                path=path,
                line=int(exc.lineno or 0),
            )
        ]
    visitor = _SafetyVisitor(path)
    visitor.visit(tree)
    return visitor.findings


def scan_new_ast_risks(before: str, after: str, path: str = "") -> list[SafetyFinding]:
    """Return only safety findings introduced by the patch.

    Existing baseline behavior is not silently approved, but it is not treated
    as a new defect attributable to this candidate.
    """
    before_findings = scan_source(before, path)
    after_findings = scan_source(after, path)
    def key(item: SafetyFinding) -> tuple[str, str]:
        return item.code, item.detail
    baseline = {key(item) for item in before_findings}
    return [item for item in after_findings if key(item) not in baseline]


def scan_for_new_endpoints(
    before: str, after: str, path: str = ""
) -> list[SafetyFinding]:
    """Flag URL literals introduced by the patch that were not there before.

    Only *new* endpoints matter; the subsystem legitimately contains the
    configured Groq base_url already.
    """
    findings: list[SafetyFinding] = []

    def literals(source: str) -> set[str]:
        found: set[str] = set()
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return found
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value.strip()
                if value.startswith(("http://", "https://", "ws://", "wss://")):
                    found.add(value)
        return found

    for endpoint in sorted(literals(after) - literals(before)):
        findings.append(
            SafetyFinding(
                code="NEW_ENDPOINT",
                detail=f"patch introduces external endpoint {endpoint}",
                path=path,
            )
        )
    return findings


# --------------------------------------------------------------------------
# Top-level validation
# --------------------------------------------------------------------------


def validate_paths(
    paths: list[str],
    project_root: Path,
    *,
    max_files: int = 8,
) -> list[SafetyFinding]:
    findings: list[SafetyFinding] = []

    if not paths:
        findings.append(
            SafetyFinding("NO_TARGET", "patch declares no target files")
        )
        return findings

    if len(paths) > max_files:
        findings.append(
            SafetyFinding(
                "TOO_MANY_FILES",
                f"{len(paths)} files exceeds limit of {max_files}",
            )
        )

    for raw in paths:
        normalized = normalize_relative(raw)
        if escapes_tree(raw, project_root):
            findings.append(
                SafetyFinding("PATH_ESCAPE", "path leaves project tree", raw)
            )
            continue
        if is_protected(normalized):
            findings.append(
                SafetyFinding(
                    "PROTECTED_PATH",
                    "target is on the no-touch list",
                    normalized,
                )
            )
            continue
        if Path(normalized).suffix not in ALLOWED_SUFFIXES:
            findings.append(
                SafetyFinding(
                    "BAD_SUFFIX",
                    f"only {sorted(ALLOWED_SUFFIXES)} may be patched",
                    normalized,
                )
            )
    return findings


def validate_candidate(
    *,
    target_paths: list[str],
    before_sources: dict[str, str],
    after_sources: dict[str, str],
    project_root: Path,
    max_changed_lines: int = 160,
    allow_medium_auto: bool = True,
) -> SafetyVerdict:
    """Full pre-staging validation of a patch candidate."""
    findings = validate_paths(target_paths, project_root)

    changed_lines = 0
    for path, after in after_sources.items():
        normalized = normalize_relative(path)
        before = before_sources.get(path, "")
        before_lines = before.splitlines()
        after_lines = after.splitlines()
        changed_lines += abs(len(after_lines) - len(before_lines)) + sum(
            1
            for a, b in zip(after_lines, before_lines)
            if a != b
        )
        findings.extend(scan_source(after, normalized))
        findings.extend(scan_for_new_endpoints(before, after, normalized))

    if changed_lines > max_changed_lines:
        findings.append(
            SafetyFinding(
                "PATCH_TOO_LARGE",
                f"{changed_lines} changed lines exceeds {max_changed_lines}",
            )
        )

    tier = classify_risk(target_paths)
    allowed = not findings
    if allowed and tier is RiskTier.HIGH:
        allowed = False
        findings.append(
            SafetyFinding(
                "HIGH_RISK",
                "high-risk target is proposal-only and never auto-promoted",
            )
        )
    if allowed and tier is RiskTier.MEDIUM and not allow_medium_auto:
        allowed = False
        findings.append(
            SafetyFinding(
                "AUTO_PROMOTE_DISABLED",
                "medium-risk auto-promotion is disabled by configuration",
            )
        )

    return SafetyVerdict(allowed=allowed, risk_tier=tier, findings=findings)


def assert_changed_set(
    changed: list[str], declared: list[str], project_root: Path
) -> list[SafetyFinding]:
    """Post-apply assertion: the real changed set must match what was declared.

    This is the second, independent guard. It runs against the staging tree
    after the diff has been applied, so a patch that reached a protected path
    by any means the path policy did not anticipate is still caught before
    promotion.
    """
    findings: list[SafetyFinding] = []
    declared_set = {normalize_relative(p) for p in declared}
    changed_set = {normalize_relative(p) for p in changed}

    for extra in sorted(changed_set - declared_set):
        findings.append(
            SafetyFinding(
                "UNDECLARED_CHANGE",
                "file changed but was not declared by the candidate",
                extra,
            )
        )
    for path in sorted(changed_set):
        if is_protected(path) or escapes_tree(path, project_root):
            findings.append(
                SafetyFinding(
                    "PROTECTED_TOUCHED",
                    "protected path modified during staging",
                    path,
                )
            )
    return findings


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()
