"""Answer origin is independent of whether a widget/server accepted it.

These metadata describe provenance, not factual verification. A model naming
a profile key does not make its inference a profile fact. No secret values or
copies of the applicant's profile belong in an answer's provenance record.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

LEARNING_POLICY_VERSION = 1
PROVENANCE_VERSION = 2
# Bump only the domain whose answer-producing rules change.
POLICY_VERSIONS = {"authorization": 1, "compensation": 1, "background": 1,
                   "availability": 1, "preferences": 1}
_PRIVATE = re.compile(r"^(?:secrets?|password|passwd|token|api[_-]?key|credentials?|access_token|refresh_token)$", re.I)


def _safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {unicodedata.normalize("NFC", str(k)): _safe(v)
                for k, v in value.items() if not _PRIVATE.fullmatch(str(k))}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    return value


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(_safe(value), ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def dependency_value(profile: dict[str, Any], key: str) -> dict[str, Any]:
    parts = key.split(".")
    if parts[0] in {"applicant", "profile", "known_facts"}:
        parts = parts[1:]
    if not parts or any(_PRIVATE.fullmatch(p) for p in parts):
        return {"present": False}
    roots = [profile]
    # Flattened known_facts come from these documented profile sections.
    if parts[0] not in profile:
        roots += [profile.get(section, {}) for section in ("personal", "preferences", "facts")]
    matches = []
    for root in roots:
        value = root
        for part in parts:
            if isinstance(value, dict) and part in value:
                value = value[part]
            elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
                value = value[int(part)]
            else:
                break
        else:
            matches.append(value)
    if len(matches) != 1:
        return {"present": False}
    return {"present": True, "value": matches[0]}


def policy_domains(intent: str) -> tuple[str, ...]:
    intent = intent.upper()
    if any(x in intent for x in ("AUTHORIZ", "SPONSOR", "PERMIT", "VISA", "CITIZEN", "NATIONALITY")):
        return ("authorization",)
    if any(x in intent for x in ("SALARY", "COMPENSATION", "RATE")):
        return ("compensation",)
    if any(x in intent for x in ("EXPERIENCE", "EDUCATION", "LANGUAGE", "SKILL")):
        return ("background",)
    if any(x in intent for x in ("NOTICE", "START", "AVAILABILITY")):
        return ("availability",)
    if any(x in intent for x in ("RELOCAT", "TRAVEL", "REMOTE", "LOCATION")):
        return ("preferences",)
    return tuple(POLICY_VERSIONS)


@dataclass(frozen=True)
class ReuseDecision:
    reusable: bool
    reason: str
    changed_dependencies: tuple[str, ...] = ()


def evaluate_reuse(provenance: dict[str, Any], *, profile: dict[str, Any],
                   country: str = "", versions: dict[str, int] | None = None) -> ReuseDecision:
    if provenance.get("provenance_version") != PROVENANCE_VERSION:
        return ReuseDecision(False, "legacy_provenance_unknown")
    if provenance.get("learning_policy_version") != LEARNING_POLICY_VERSION:
        return ReuseDecision(False, "learning_policy_version_changed")
    if provenance.get("basis") not in {"PROFILE", "POLICY", "AI_INFERENCE", "USER_STATEMENT"}:
        return ReuseDecision(False, "answer_origin_unknown")
    domains = provenance.get("policy_versions")
    if not isinstance(domains, dict) or not domains:
        return ReuseDecision(False, "policy_provenance_missing")
    # PAY IS THE COUNTRY RULE'S, NEVER A REMEMBERED GUESS. A model's "I'm
    # flexible" for Phare (Germany) was replayed at The Ninth Seat over an
    # "Enter an amount" option (2026-12-21).
    if "compensation" in domains and provenance.get("basis") != "POLICY":
        return ReuseDecision(False, "compensation_not_from_policy")
    if "authorization" in domains or "compensation" in domains:
        if not country or country == "unknown" or provenance.get("country") != country:
            return ReuseDecision(False, "scope_mismatch")
    current = POLICY_VERSIONS if versions is None else versions
    changed = tuple(k for k, v in domains.items() if current.get(k) != v)
    if changed:
        return ReuseDecision(False, "policy_version_changed", changed)
    dependencies = provenance.get("dependency_digests")
    if dependencies:
        changed = tuple(k for k, v in dependencies.items()
                        if digest(dependency_value(profile, k)) != v)
        if changed:
            return ReuseDecision(False, "profile_dependency_changed", changed)
    elif provenance.get("profile_revision") != digest(profile):
        return ReuseDecision(False, "profile_revision_changed")
    return ReuseDecision(True, "current")



def answer_provenance(
    *, source: str, grounding_keys: list[str], profile: dict[str, Any],
    job_id: str, company: str, country: str, intent: str = "",
) -> dict[str, Any]:
    origin = source.strip().upper()
    if origin == "PROFILE":
        basis = "PROFILE"
    elif origin == "POLICY" or origin.endswith("_POLICY"):
        basis = "POLICY"
    elif origin.startswith("AI"):
        basis = "AI_INFERENCE"
    elif origin.startswith(("MANUAL", "USER")):
        basis = "USER_STATEMENT"
    else:
        basis = "UNKNOWN"
    revision = digest(profile)
    requested = sorted({key for key in grounding_keys if isinstance(key, str)})
    keys = requested if all(dependency_value(profile, key).get("present") for key in requested) else []
    return {
        "provenance_version": PROVENANCE_VERSION,
        "basis": basis,
        "dependency_digests": {key: digest(dependency_value(profile, key)) for key in keys},
        "policy_versions": {key: POLICY_VERSIONS[key] for key in policy_domains(intent)},
        "grounding_keys": sorted({key for key in grounding_keys if isinstance(key, str)}),
        "profile_revision": revision,
        "learning_policy_version": LEARNING_POLICY_VERSION,
        "job_id": job_id,
        "company": company,
        "country": country,
    }
