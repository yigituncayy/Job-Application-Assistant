"""Stable form-context compression for sequential AI planning.

The browser contract remains deliberately sequential: observe the whole form,
plan one current-field action, execute it, verify it in the live DOM, then
re-observe.  This module only removes repeated provider input.  It never caches
or pre-executes answers for future fields.

The first unresolved semantic field receives a complete, compact form snapshot.
The accepted model response may attach a semantics-only manifest.  Later fields
on the same structural form receive that manifest plus the current live delta,
instead of the entire form/applicant/job payload again.  A conditional field or
option-set change changes the structural signature and forces a fresh full
snapshot automatically.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from .semantic_base import _COUNTRY_INTENTS, _PROFILE_INTENTS
from .career_evidence import select_career_evidence, question_scope


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _json_chars(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))
    except Exception:
        return 0


def _scalar_fingerprint(value: Any) -> str:
    """Stable exact-value fingerprint used only for payload deduplication."""
    if not isinstance(value, str):
        return ""
    cleaned = _clean(value, 1200).casefold()
    return cleaned if len(cleaned) >= 4 else ""


def _known_scalar_values(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for item in value.values():
            found.update(_known_scalar_values(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.update(_known_scalar_values(item))
    else:
        fingerprint = _scalar_fingerprint(value)
        if fingerprint:
            found.add(fingerprint)
    return found


def _prune_duplicate_scalars(value: Any, known: set[str]) -> Any:
    """Drop exact repeated strings while preserving keys and unique evidence.

    This is deliberately exact, not fuzzy. A short role title that merely
    resembles a known fact is retained; only the same normalized string is
    omitted from the second payload section.
    """
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            pruned = _prune_duplicate_scalars(item, known)
            if pruned not in (None, "", [], {}):
                result[key] = pruned
        return result
    if isinstance(value, (list, tuple)):
        result = [
            pruned
            for item in value
            if (pruned := _prune_duplicate_scalars(item, known))
            not in (None, "", [], {})
        ]
        return result
    fingerprint = _scalar_fingerprint(value)
    return None if fingerprint and fingerprint in known else value


def _compact_tree(
    value: Any, *, depth: int = 0, string_limit: int = 800,
    list_limit: int = 10, dict_limit: int = 40,
) -> Any:
    if depth >= 5:
        return _clean(value, min(240, string_limit))
    if isinstance(value, dict):
        return {
            _clean(key, 80): _compact_tree(
                item, depth=depth + 1, string_limit=string_limit,
                list_limit=list_limit, dict_limit=dict_limit,
            )
            for key, item in list(value.items())[:dict_limit]
            if item not in (None, "", [], {})
        }
    if isinstance(value, (list, tuple)):
        return [
            _compact_tree(
                item, depth=depth + 1, string_limit=string_limit,
                list_limit=list_limit, dict_limit=dict_limit,
            )
            for item in list(value)[:list_limit]
            if item not in (None, "", [], {})
        ]
    if isinstance(value, str):
        return _clean(value, string_limit)
    return value


def _compact_named_context(
    raw: dict[str, Any], keys: tuple[str, ...], *, max_chars: int
) -> dict[str, Any]:
    selected = {
        key: raw.get(key) for key in keys
        if raw.get(key) not in (None, "", [], {})
    }
    # Preserve partial/alternate DTOs rather than returning nothing.
    if not selected:
        selected = dict(list(raw.items())[:24])
    for string_limit, list_limit, dict_limit in (
        (1000, 12, 48), (500, 8, 32), (260, 5, 20), (140, 4, 14),
    ):
        compact = _compact_tree(
            selected, string_limit=string_limit,
            list_limit=list_limit, dict_limit=dict_limit,
        )
        if _json_chars(compact) <= max_chars:
            return dict(compact or {})
    return dict(compact or {})


def compact_applicant_context(
    raw: dict[str, Any] | None, *, question: str = "", job: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw = dict(raw or {})
    scope = question_scope(question)
    evidence = select_career_evidence(raw.get("career_knowledge"), question, job) if question else []
    if question:
        # Select from the FULL store before any positional list truncation.
        raw.pop("career_knowledge", None)
    if scope["contexts"]:
        # Do not leak the unfiltered CV back alongside correctly scoped records.
        allowed = {"personal", "preferences", "languages", "certifications"}
        if scope["contexts"] == ["professional"]:
            allowed.add("work_experience")
            if scope["employers"]:
                from .career_evidence import _words
                raw["work_experience"] = [row for row in raw.get("work_experience", [])
                    if isinstance(row, dict) and any(
                        employer in _words(row.get("company")) for employer in scope["employers"])]
        elif scope["contexts"] == ["academic"]:
            allowed.add("education")
        raw = {key: value for key, value in raw.items() if key in allowed}
    compact = _compact_named_context(raw, (
        "personal", "preferences", "skills_years", "skills", "languages",
        "work_experience", "education", "certifications", "career_knowledge",
    ), max_chars=12_000)
    if evidence:
        # Atomic records bypass generic depth/string limits (which otherwise
        # stringify and cut nested facts to 240 characters).
        compact = {"career_evidence": evidence, **compact}
    if scope["contexts"]:
        compact["career_scope"] = scope
    return compact


def compact_job_context(raw: dict[str, Any] | None) -> dict[str, Any]:
    return _compact_named_context(dict(raw or {}), (
        "title", "company", "location", "workplace_type", "employment_type",
        "description", "responsibilities", "requirements", "skills",
    ), max_chars=8_000)


def compact_rows(form_state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return bounded semantic rows without framework/selector noise."""
    rows = list(dict(form_state or {}).get("fields_in_dom_order") or [])[:64]
    result: list[dict[str, Any]] = []
    for fallback_index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            continue
        try:
            index = int(raw.get("index", fallback_index))
        except (TypeError, ValueError):
            index = fallback_index
        dependency = dict(raw.get("dependency") or {})
        # V105 SIGNAL DENSITY.
        #
        # Every field used to ship all eleven keys, so a 56-field form spent a
        # third of the request on `"value":"","error":"","intent_hint":"",
        # "dependency":{},"answered":false` repeated 56 times. That is not just
        # token cost: the one field the model is being asked about arrives
        # buried in scaffolding, which is exactly how attention gets diluted.
        #
        # Defaults are therefore omitted. The reader treats a missing key as its
        # default, so nothing is lost and what remains is signal.
        item: dict[str, Any] = {
            "index": index,
            "label": _clean(raw.get("label"), 360),
            "kind": _clean(raw.get("kind"), 32),
        }
        if bool(raw.get("multiple")):
            item["multiple"] = True
        if bool(raw.get("required")):
            item["required"] = True
        if bool(raw.get("answered")):
            item["answered"] = True
        if not bool(raw.get("valid", True)):
            item["valid"] = False
        value = _clean(raw.get("value"), 160)
        if value:
            item["value"] = value
        error = _clean(raw.get("error"), 260)
        if error:
            item["error"] = error
        options = [
            _clean(option, 130)
            for option in list(raw.get("options") or [])[:30]
            if _clean(option, 130)
        ]
        if options:
            item["options"] = options
        intent_hint = _clean(raw.get("intent_hint"), 80).upper()
        if intent_hint:
            item["intent_hint"] = intent_hint
        packed_dependency = {
            str(key)[:60]: (
                _clean(value_item, 180)
                if not isinstance(value_item, (int, float, bool))
                else value_item
            )
            for key, value_item in list(dependency.items())[:8]
        }
        if packed_dependency:
            item["dependency"] = packed_dependency
        result.append(item)
    return result


def _overview_rows(
    rows: list[dict[str, Any]], current_index: int
) -> list[dict[str, Any]]:
    """Whole-form semantics without repeatedly shipping every option/value."""
    overview: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        options = list(item.get("options") or [])
        if int(item.get("index") or 0) != current_index and len(options) > 8:
            encoded = json.dumps(options, ensure_ascii=False, separators=(",", ":"))
            item["options"] = options[:8]
            item["options_count"] = len(options)
            item["options_digest"] = hashlib.sha256(encoded.encode()).hexdigest()[:12]
        # Current live value/error appears authoritatively in current_field.
        if int(item.get("index") or 0) == current_index:
            item["value"] = ""
            item["error"] = ""
            item["options"] = []
        overview.append(item)
    return overview


def structural_signature(
    rows: list[dict[str, Any]], *, host: str = "", ats: str = ""
) -> str:
    """Hash only semantics that require a new whole-form analysis.

    Values, answered flags and validation errors are deliberately excluded.
    Filling one field therefore produces a delta hit, while a newly mounted
    conditional field, a changed option list or a changed dependency produces
    a new full snapshot.
    """
    structure = [{
        "index": row.get("index"),
        "label": row.get("label"),
        "kind": row.get("kind"),
        "required": bool(row.get("required")),
        "options": list(row.get("options") or []),
        "intent_hint": row.get("intent_hint"),
        # Changing a parent's answer is a live delta, not a new form. Keep
        # parent identity/condition in the signature but not its current value.
        "dependency": {
            key: value for key, value in dict(row.get("dependency") or {}).items()
            if key != "parent_value"
        },
    } for row in rows]
    encoded = json.dumps(
        {"host": _clean(host, 160).casefold(), "ats": _clean(ats, 80).casefold(),
         "fields": structure},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()[:20]


def _fallback_field_context(row: dict[str, Any]) -> dict[str, Any]:
    dependency = dict(row.get("dependency") or {})
    try:
        parent_index = int(dependency.get("parent_index", -1))
    except (TypeError, ValueError):
        parent_index = -1
    return {
        "index": int(row.get("index") or 0),
        "intent": _clean(row.get("intent_hint"), 80).upper() or "UNKNOWN",
        "semantic_context": _clean(row.get("label"), 240),
        "depends_on_index": parent_index,
        "relevant_fact_keys": [],
    }


def normalize_manifest(
    raw: Any,
    rows: list[dict[str, Any]],
    *,
    applicant: dict[str, Any] | None = None,
    job: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a semantics-only model manifest and fill harmless gaps.

    Answers and actions are intentionally not part of the accepted shape, so a
    manifest can never bypass the one-field/live-verification boundary.
    """
    raw = dict(raw or {}) if isinstance(raw, dict) else {}
    allowed_indices = {int(row.get("index") or 0) for row in rows}
    by_index: dict[int, dict[str, Any]] = {}
    for item in list(raw.get("fields") or [])[:64]:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if index not in allowed_indices or index in by_index:
            continue
        try:
            parent = int(item.get("depends_on_index", -1))
        except (TypeError, ValueError):
            parent = -1
        if parent not in allowed_indices:
            parent = -1
        by_index[index] = {
            "index": index,
            "intent": _clean(item.get("intent"), 80).upper() or "UNKNOWN",
            "semantic_context": _clean(item.get("semantic_context"), 300),
            "depends_on_index": parent,
            "relevant_fact_keys": [
                _clean(key, 80)
                for key in list(item.get("relevant_fact_keys") or [])[:16]
                if _clean(key, 80)
            ],
        }
    for row in rows:
        index = int(row.get("index") or 0)
        by_index.setdefault(index, _fallback_field_context(row))

    applicant = dict(applicant or {})
    job = dict(job or {})
    fallback_candidate = _clean(
        "Applicant evidence is available in exact facts and role-specific history.", 400
    ) if applicant else ""
    fallback_job = _clean(
        " | ".join(str(job.get(key) or "") for key in ("title", "company", "location")),
        400,
    )
    return {
        "form_summary": _clean(raw.get("form_summary"), 700)
        or f"{len(rows)} visible application fields in DOM order.",
        "candidate_summary": _clean(raw.get("candidate_summary"), 700)
        or fallback_candidate,
        "job_summary": _clean(raw.get("job_summary"), 700) or fallback_job,
        "fields": [by_index[index] for index in sorted(by_index)],
    }


def _field_manifest(manifest: dict[str, Any], index: int) -> dict[str, Any]:
    for item in list(manifest.get("fields") or []):
        if isinstance(item, dict) and int(item.get("index", -1)) == index:
            return dict(item)
    return {"index": index, "intent": "UNKNOWN", "semantic_context": "",
            "depends_on_index": -1, "relevant_fact_keys": []}


#: Questions whose answer cannot be improved by the CV: contact/identity
#: details, fixed legal or consent choosers, and the country/demographic
#: pickers. Everything NOT listed here is treated as professional, because an
#: unclassified question is exactly where missing evidence costs an answer.
_NON_PROFESSIONAL_INTENTS: frozenset[str] = frozenset(
    set(_PROFILE_INTENTS) | set(_COUNTRY_INTENTS) | {
        "WORK_AUTHORIZATION", "VISA_SPONSORSHIP", "CITIZENSHIP_REQUIREMENT",
        "APPLICATION_PRIVACY_CONSENT",
        "FUTURE_OPPORTUNITIES_CONSENT", "MARKETING_CONSENT", "CANDIDATE_VISIBILITY",
        "VOLUNTARY_DEMOGRAPHICS", "SENSITIVE_MANUAL", "SIGNATURE_DATE",
        "DATE_OF_BIRTH", "LEGAL_AGE", "AGE_RANGE", "SALUTATION", "NOTIFICATION_METHOD", "NOTIFICATION_LANGUAGE",
        "PASSPORT", "DRIVER_LICENSE", "NO_CONCERNS", "FOREIGN_ID_HELD",
    }
)


def _evidence_context(
    intent: str,
    kind: str,
    applicant: dict[str, Any],
    job: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send the CV unless the question provably cannot use it.

    THE SHAPE OF THE BOX IS NOT THE SHAPE OF THE QUESTION.

    This used to whitelist "professional" questions by keyword and control
    kind, so "Have you worked with Intercom or similar platforms? For how
    long?" - a one-line text input with no matching keyword - was answered
    without the applicant's work history in front of the model. It saw a list
    of technology names, did not find Intercom among them, and wrote "I have
    not worked with Intercom or similar platforms" for someone with three
    years of help desk and technical support.

    That is not the model being cautious; it is the model answering a question
    it was never given the evidence for. So the default is inverted: history
    goes out unless the intent PROVES it is irrelevant. Contact/identity and
    fixed legal or consent choosers are the only questions a CV cannot change,
    and they are also the ones with an authoritative local answer already.
    """
    narrow = (
        intent in _NON_PROFESSIONAL_INTENTS
        or intent.startswith("PROFILE_")
        or intent.startswith("PHONE_")
    ) and kind not in {"textarea", "contenteditable"}
    professional = not narrow
    # A contact/identity field is answered from `personal` alone. Years per
    # technology and work preferences cannot change what goes in a Phone or
    # Email box, and they are the two largest blocks in this payload, so they
    # are dropped for those intents only.
    identity_only = intent.startswith("PROFILE_") and kind != "textarea"
    if professional:
        applicant_evidence = dict(applicant)
        job_evidence = dict(job)
    else:
        keys = ("personal",) if identity_only else (
            "personal", "preferences", "skills_years"
        )
        applicant_evidence = {
            key: applicant.get(key)
            for key in keys
            if applicant.get(key) not in (None, "", [], {})
        }
        job_evidence = {
            key: job.get(key)
            for key in ("title", "company", "location")
            if job.get(key) not in (None, "")
        }
    return applicant_evidence, job_evidence


def field_evidence(
    intent: str,
    kind: str,
    applicant: dict[str, Any] | None,
    job: dict[str, Any] | None,
    *, question: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Public adaptive evidence selector for one-field answer generation."""
    return _evidence_context(
        _clean(intent, 80).upper(), _clean(kind, 32).casefold(),
        compact_applicant_context(applicant, question=question, job=job), compact_job_context(job),
    )


@dataclass(slots=True)
class PreparedFormContext:
    mode: str
    structure_id: str
    payload: dict[str, Any]
    full_payload_chars: int

    @property
    def payload_chars(self) -> int:
        return _json_chars(self.payload)


def prepare_payload(
    *,
    form_state: dict[str, Any] | None,
    current_field: dict[str, Any],
    facts: dict[str, Any],
    applicant: dict[str, Any],
    job: dict[str, Any],
    host: str,
    ats: str,
    rejected: list[dict[str, Any]],
    manifest: dict[str, Any] | None,
) -> tuple[PreparedFormContext, list[dict[str, Any]]]:
    rows = compact_rows(form_state)
    # Hash raw observed options locally: compact_rows intentionally bounds
    # their display, but a change beyond that preview still invalidates a map.
    structure_id = structural_signature([
        row for row in list(dict(form_state or {}).get("fields_in_dom_order") or [])
        if isinstance(row, dict)
    ], host=host, ats=ats)
    try:
        current_index = int(dict(form_state or {}).get("current_index") or 0)
    except (TypeError, ValueError):
        current_index = 0

    applicant = compact_applicant_context(
        applicant, question=str(current_field.get("label") or ""), job=job,
    )
    job = compact_job_context(job)
    current_intent = _clean(current_field.get("intent_hint"), 80).upper()
    if not current_intent:
        current_row = next(
            (
                row for row in rows
                if int(row.get("index") or 0) == current_index
            ),
            {},
        )
        current_intent = _clean(current_row.get("intent_hint"), 80).upper()
    current_kind = _clean(current_field.get("kind"), 32).casefold()
    current_applicant, current_job = _evidence_context(
        current_intent, current_kind, applicant, job
    )
    fact_values = _known_scalar_values(facts)
    current_applicant = dict(
        _prune_duplicate_scalars(current_applicant, fact_values) or {}
    )
    contract = "ONLY_CURRENT_FIELD_ONE_ACTION_THEN_LIVE_DOM_VERIFY_AND_REOBSERVE"
    common = {
        "execution_contract": contract,
        "structure_id": structure_id,
        "host": _clean(host, 160),
        "ats": _clean(ats, 80),
    }
    full_payload = {
        **common,
        "context_mode": "FULL_SNAPSHOT",
        "fields_in_dom_order": _overview_rows(rows, current_index),
        "known_facts": facts,
        # Only evidence capable of changing CURRENT_FIELD is sent. The full
        # CV/job description is never needed merely to classify future labels.
        "applicant_evidence": current_applicant,
        "job_evidence": current_job,
        # Dynamic/current data is deliberately last. GPT-OSS automatic prompt
        # caching can then reuse the longest possible exact prefix.
        "current_index": current_index,
        "current_field": current_field,
    }
    full_chars = _json_chars(full_payload)
    if manifest is None:
        return PreparedFormContext("full", structure_id, full_payload, full_chars), rows

    normalized = normalize_manifest(manifest, rows, applicant=applicant, job=job)
    current_semantics = _field_manifest(normalized, current_index)
    indices = {current_index - 1, current_index, current_index + 1}
    parent = int(current_semantics.get("depends_on_index", -1))
    if parent >= 0:
        indices.add(parent)
    neighbor_semantics = [
        dict(item) for item in list(normalized.get("fields") or [])
        if isinstance(item, dict) and int(item.get("index", -1)) in indices
    ]
    structured_values = [{
        "index": int(row.get("index") or 0),
        "value": _clean(row.get("value"), 120),
        "valid": bool(row.get("valid", True)),
    } for row in rows if row.get("value") and row.get("kind") in {
        "select", "combobox", "radio", "checkbox", "checkbox_group"
    }]
    exact_keys = set(str(key) for key in current_semantics.get("relevant_fact_keys") or [])
    # Unknown/empty relevance must fail open to exact facts, never silently
    # deprive legal/profile reasoning of its authoritative source.
    matched_facts = {key: value for key, value in facts.items() if key in exact_keys}
    exact_facts = matched_facts if matched_facts else dict(facts)
    intent = _clean(current_semantics.get("intent"), 80).upper()
    applicant_evidence, job_evidence = _evidence_context(
        intent, _clean(current_field.get("kind"), 32).casefold(), applicant, job
    )
    applicant_evidence = dict(
        _prune_duplicate_scalars(
            applicant_evidence, _known_scalar_values(exact_facts)
        ) or {}
    )
    live_delta = {
        "progress": {
            "answered": sum(1 for row in rows if row.get("answered")),
            "unanswered": sum(1 for row in rows if not row.get("answered")),
            "invalid": sum(1 for row in rows if not row.get("valid", True)),
        },
        # Never lose the actual parent behind the first 20 unrelated answers.
        "structured_parent_values": sorted(
            structured_values, key=lambda row: (row["index"] not in indices, row["index"])
        )[:20],
    }
    if rejected and not current_field.get("previously_rejected"):
        live_delta["previously_rejected"] = rejected
    delta_payload = {
        **common,
        "context_mode": "DELTA_FROM_FORM_MANIFEST",
        "form_manifest": {
            "form_summary": normalized.get("form_summary", ""),
            "relevant_fields": neighbor_semantics,
        },
        "known_facts": exact_facts,
        "applicant_evidence": applicant_evidence,
        "job_evidence": job_evidence,
        "live_delta": live_delta,
        "current_index": current_index,
        "current_field": current_field,
    }
    return PreparedFormContext("delta", structure_id, delta_payload, full_chars), rows
