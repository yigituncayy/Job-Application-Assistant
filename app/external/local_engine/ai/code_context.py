"""Deterministic source narrowing for patch planning. Spec sections 4, 24, 25.

The model never sees the repository. Python decides which files are even
eligible for a given root cause, extracts bounded snippets from them, and hands
over a fixed context. A proposal naming a file outside that eligible set is
rejected before anything is staged.

Narrowing is by root cause because that is the only signal available before the
planner runs, and it keeps the token cost bounded and predictable.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .types import RootCause


#: Root cause -> eligible source files, most specific first. A cause absent
#: from this table is not patchable at all.
_TARGET_MAP: dict[RootCause, tuple[str, ...]] = {
    RootCause.SELECTOR_DRIFT: (
        "app/external/local_engine/probe/starter.py",
        "app/external/local_engine/ats/{ats}.py",
        "app/external/local_engine/dom_utils.py",
        "app/external/local_engine/ats/generic.py",
    ),
    # The form engine is a package now, so a root cause names the ONE file
    # that owns the behaviour instead of a 13,756-line module the model had to
    # read in full before it could propose a two-line change.
    RootCause.AUTOCOMPLETE_PROTOCOL: (
        "app/external/local_engine/form_engine/autocomplete.py",
        "app/external/local_engine/form_engine/dropdowns.py",
        "app/external/local_engine/ats/{ats}.py",
    ),
    RootCause.CUSTOM_COMPONENT: (
        "app/external/local_engine/form_engine/writing.py",
        "app/external/local_engine/form_engine/choice_writing.py",
        "app/external/local_engine/form_engine/field_state.py",
        "app/external/local_engine/form_engine/write_recovery.py",
        "app/external/local_engine/form_engine/extraction.py",
        "app/external/local_engine/dom_utils.py",
        "app/external/local_engine/ats/{ats}.py",
    ),
    RootCause.ATS_STAGE_UNKNOWN: (
        "app/external/local_engine/ats/flow/sequencer.py",
        "app/external/local_engine/ats/flow/entry.py",
        "app/external/local_engine/ats/flow/state.py",
        "app/external/local_engine/ats/{ats}.py",
        "app/external/local_engine/ats/router.py",
        "app/external/ats_router.py",
    ),
    RootCause.FORM_ASSOCIATION: (
        "app/external/local_engine/form_engine/extraction.py",
        "app/external/local_engine/dom_utils.py",
    ),
    RootCause.VALIDATION_PATTERN_UNKNOWN: (
        "app/external/local_engine/form_engine/validation.py",
        "app/external/local_engine/answer_engine.py",
    ),
}

#: Causes that must NEVER reach the patch planner: they are data problems, or
#: they are manual by policy (spec sections 2, 24).
NON_PATCHABLE: frozenset[RootCause] = frozenset(
    {
        RootCause.QUESTION_INTENT_UNKNOWN,
        RootCause.OPTION_SYNONYM_UNKNOWN,
        RootCause.LANGUAGE_UNKNOWN,
        RootCause.DB_BAD_ANSWER,
        RootCause.PROFILE_MAPPING,
        RootCause.NETWORK_TRANSIENT,
        RootCause.SECURITY_MANUAL,
    }
)


ATS_MODULE_MAP: dict[str, str] = {
    "workday": "workday.py",
    "greenhouse": "greenhouse.py",
    "lever": "lever.py",
    "ashby": "ashby.py",
    "smartrecruiters": "smartrecruiters.py",
    "successfactors": "successfactors.py",
    "teamtailor": "teamtailor.py",
    "recruitee": "recruitee.py",
}

def ats_module_path(ats: str) -> str:
    name = ATS_MODULE_MAP.get(str(ats or "").strip().casefold(), "")
    return f"app/external/local_engine/ats/{name}" if name else ""

#: Existing tests to run for a given target, chosen by Python (spec 13).
#:
#: Keys are path FRAGMENTS, matched anywhere in the path. "form_engine/" covers
#: every mixin in the package; a suffix match would cover none of them.
_TARGETED_TESTS: dict[str, tuple[str, ...]] = {
    "form_engine/": (
        "tests/test_browser_scripts.py",
        "tests/test_live_answer_regressions.py",
        "tests/test_no_undefined_names.py",
    ),
    "answer_engine.py": (
        "tests/test_salary_currency.py",
        "tests/test_country_phone_city_visa.py",
    ),
    "dom_utils.py": ("tests/test_browser_scripts.py",),
    "probe/": ("tests/test_shadow_dom_application_entry.py",),
    "ats/flow/": ("tests/test_submit_actions.py", "tests/test_no_undefined_names.py"),
    "router.py": ("tests/test_no_undefined_names.py",),
    "ats_router.py": ("tests/test_no_undefined_names.py",),
}

MAX_SNIPPET_CHARS = 6_000
MAX_CONTEXT_CHARS = 30_000


@dataclass(slots=True)
class SourceSnippet:
    path: str
    start_line: int
    end_line: int
    text: str
    whole_file: bool = False


@dataclass(slots=True)
class CodeRepairContext:
    """Everything the planner is allowed to see. Nothing else."""

    root_cause: RootCause
    ats: str = ""
    host: str = ""
    expected_invariant: str = ""
    actual_behavior: str = ""
    incident_evidence: list[str] = field(default_factory=list)
    eligible_paths: list[str] = field(default_factory=list)
    snippets: list[SourceSnippet] = field(default_factory=list)
    related_tests: list[str] = field(default_factory=list)
    max_changed_lines: int = 160
    max_target_files: int = 4

    @property
    def usable(self) -> bool:
        return bool(self.eligible_paths and self.snippets)

    def to_payload(self) -> dict[str, Any]:
        return {
            "root_cause": self.root_cause.value,
            "ats": self.ats,
            "expected_invariant": self.expected_invariant,
            "actual_behavior": self.actual_behavior,
            "evidence": list(self.incident_evidence)[:6],
            "eligible_paths": list(self.eligible_paths),
            "related_tests": list(self.related_tests),
            "constraints": {
                "max_changed_lines": self.max_changed_lines,
                "max_target_files": self.max_target_files,
                "only_these_paths_may_be_modified": list(self.eligible_paths),
            },
            "source": [
                {
                    "path": snippet.path,
                    "start_line": snippet.start_line,
                    "end_line": snippet.end_line,
                    "text": snippet.text,
                }
                for snippet in self.snippets
            ],
        }


def eligible_targets(
    root_cause: RootCause, ats: str, project_root: Path
) -> list[str]:
    """Files this root cause is allowed to touch, filtered to what exists."""
    if root_cause in NON_PATCHABLE:
        return []
    templates = _TARGET_MAP.get(root_cause, ())
    adapter_path = ats_module_path(ats)
    resolved: list[str] = []
    for template in templates:
        if "{ats}" in template:
            if not adapter_path:
                continue
            path = adapter_path
        else:
            path = template
        if (project_root / path).is_file() and path not in resolved:
            resolved.append(path)
    return resolved


def related_tests_for(paths: list[str], project_root: Path) -> list[str]:
    tests: list[str] = []
    for path in paths:
        for name, candidates in _TARGETED_TESTS.items():
            if name in path:
                for candidate in candidates:
                    if (
                        candidate not in tests
                        and (project_root / candidate).is_file()
                    ):
                        tests.append(candidate)
    return tests


def extract_snippet(
    path: Path,
    *,
    focus_names: list[str] | None = None,
    max_chars: int = MAX_SNIPPET_CHARS,
) -> SourceSnippet | None:
    """Pull the relevant function/class rather than the whole file.

    Falls back to a bounded head-of-file slice when nothing can be located,
    and the caller raises risk accordingly (spec section 25).
    """
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    relative = path.name
    if not focus_names:
        text = source[:max_chars]
        return SourceSnippet(
            path=relative, start_line=1,
            end_line=text.count("\n") + 1, text=text,
            whole_file=len(source) <= max_chars,
        )

    try:
        tree = ast.parse(source)
    except SyntaxError:
        text = source[:max_chars]
        return SourceSnippet(relative, 1, text.count("\n") + 1, text)

    wanted = {name.casefold() for name in focus_names}
    lines = source.splitlines()
    chosen: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        if node.name.casefold() not in wanted:
            continue
        start = max(1, node.lineno)
        end = int(getattr(node, "end_lineno", start) or start)
        chosen.append((start, end))

    if not chosen:
        text = source[:max_chars]
        return SourceSnippet(relative, 1, text.count("\n") + 1, text)

    chosen.sort()
    start = chosen[0][0]
    end = chosen[-1][1]
    body = "\n".join(lines[start - 1 : end])[:max_chars]
    # A truncated snippet does not contain the original function's final line.
    # Report the lines actually sent, so a planner can locate its proposed edit.
    visible_end = start + len(body.splitlines()) - 1
    return SourceSnippet(relative, start, visible_end, body)


def build_context(
    *,
    root_cause: RootCause,
    project_root: Path,
    ats: str = "",
    host: str = "",
    expected_invariant: str = "",
    actual_behavior: str = "",
    evidence: list[str] | None = None,
    focus_names: list[str] | None = None,
    max_context_chars: int = MAX_CONTEXT_CHARS,
) -> CodeRepairContext:
    """Assemble a bounded, deterministic repair context."""
    paths = eligible_targets(root_cause, ats, project_root)
    context = CodeRepairContext(
        root_cause=root_cause,
        ats=ats,
        host=host,
        expected_invariant=expected_invariant,
        actual_behavior=actual_behavior,
        incident_evidence=list(evidence or []),
        eligible_paths=paths,
        related_tests=related_tests_for(paths, project_root),
    )
    if not paths:
        return context

    budget = max_context_chars
    for relative in paths:
        if budget <= 0:
            break
        snippet = extract_snippet(
            project_root / relative,
            focus_names=focus_names,
            max_chars=min(MAX_SNIPPET_CHARS, budget),
        )
        if snippet is None:
            continue
        snippet.path = relative
        context.snippets.append(snippet)
        budget -= len(snippet.text)
    return context
