"""Answer origin is independent of whether a widget/server accepted it.

These metadata describe provenance, not factual verification. A model naming
a profile key does not make its inference a profile fact. No secret values or
copies of the applicant's profile belong in an answer's provenance record.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

LEARNING_POLICY_VERSION = 1


def answer_provenance(
    *, source: str, grounding_keys: list[str], profile: dict[str, Any],
    job_id: str, company: str, country: str,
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
    revision = hashlib.sha256(
        json.dumps(profile, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest() if profile else ""
    return {
        "basis": basis,
        "grounding_keys": sorted({key for key in grounding_keys if isinstance(key, str)}),
        "profile_revision": revision,
        "learning_policy_version": LEARNING_POLICY_VERSION,
        "job_id": job_id,
        "company": company,
        "country": country,
    }
