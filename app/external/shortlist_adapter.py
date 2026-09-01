from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .mcp_client import MCPError, MCPStdioClient, MCPTool, tool_result_text
from .models import ShortlistQueuedJob
from .. import obs


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")


def _actions_from_schema(schema: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if not isinstance(schema, dict):
        return out
    action = (schema.get("properties") or {}).get("action") or {}
    if isinstance(action, dict):
        if isinstance(action.get("enum"), list):
            out.extend(str(x) for x in action["enum"])
        if action.get("const") is not None:
            out.append(str(action["const"]))
    for key in ("oneOf", "anyOf", "allOf"):
        for branch in schema.get(key) or []:
            if isinstance(branch, dict):
                out.extend(_actions_from_schema(branch))
    seen: set[str] = set()
    result = []
    for item in out:
        n = norm(item)
        if n and n not in seen:
            seen.add(n)
            result.append(item)
    return result


def _branch_for_action(schema: dict[str, Any], action: str) -> dict[str, Any] | None:
    if not isinstance(schema, dict):
        return None

    # Prefer a specific nested action branch over a broad root enum containing
    # every action. Hosted aggregate MCP schemas commonly expose both.
    for key in ("oneOf", "anyOf", "allOf"):
        for branch in schema.get(key) or []:
            if isinstance(branch, dict):
                found = _branch_for_action(branch, action)
                if found:
                    return found

    action_prop = (schema.get("properties") or {}).get("action") or {}
    values = []
    if isinstance(action_prop, dict):
        values.extend(action_prop.get("enum") or [])
        if action_prop.get("const") is not None:
            values.append(action_prop.get("const"))
    if any(norm(str(v)) == norm(action) for v in values):
        return schema
    return None


def _effective_schema(tool: MCPTool, action: str | None) -> dict[str, Any]:
    root = tool.input_schema or {"type": "object", "properties": {}}
    if not action:
        return root
    branch = _branch_for_action(root, action)
    if not branch:
        return root
    merged = dict(root)
    merged["properties"] = {
        **(root.get("properties") or {}),
        **(branch.get("properties") or {}),
    }
    merged["required"] = list(dict.fromkeys([*(root.get("required") or []), *(branch.get("required") or [])]))
    return merged


OP_ALIASES: dict[str, set[str]] = {
    "search_jobs": {"search_jobs", "search", "find_jobs", "jobs_search"},
    "update_application_questions": {
        "update_application_questions", "update_questions", "application_questions",
        "update_profile_questions"
    },
    "get_profile": {"get_profile", "profile", "view_profile", "view"},
    "add_to_queue": {"add_to_queue", "add", "enqueue", "queue", "add_job", "add_jobs"},
    "get_queue": {"get_queue", "list_queue", "queue_list", "list", "view", "get", "show"},
    "prefill_job": {"prefill_job", "prefill", "prepare", "scrape", "fill"},
    "get_job_details": {"get_job_details", "job_details", "details", "get_details", "view_details"},
    "approve_job": {"approve_job", "approve", "approve_one"},
    "approve_all": {"approve_all", "approve_everything", "approve_pending"},
    "start_applying": {"start_applying", "start", "run", "apply", "submit"},
    "stop_applying": {"stop_applying", "stop", "halt"},
    "get_application_progress": {"get_application_progress", "progress", "status", "application_progress"},
    "get_applied_jobs": {"get_applied_jobs", "applied_jobs", "history", "applications"},
    "list_resumes": {"list_resumes", "get_resumes", "resumes", "list", "view"},
    "set_default_resume": {"set_default_resume", "set_default", "default", "make_default"},
}


def _score_tool(tool: MCPTool, operation: str) -> tuple[int, str | None]:
    wanted = OP_ALIASES.get(operation, {operation})
    tool_n = norm(tool.name)
    desc_n = norm(tool.description)
    score = 0
    action_match: str | None = None

    if tool_n == norm(operation):
        score += 1000
    if tool_n in {norm(x) for x in wanted}:
        score += 900
    if norm(operation) in tool_n:
        score += 550
    for token in norm(operation).split("_"):
        if token and token in tool_n:
            score += 40
        if token and token in desc_n:
            score += 8

    for action in _actions_from_schema(tool.input_schema):
        if norm(action) in {norm(x) for x in wanted}:
            action_match = action
            score += 850
            break
        if norm(operation) in norm(action):
            action_match = action
            score += 500
            break

    # Guard against semantically wrong generic tools.
    family_tokens = {
        "search_jobs": ("search", "job"),
        "update_application_questions": ("profile", "question", "application"),
        "get_profile": ("profile",),
        "add_to_queue": ("queue",),
        "get_queue": ("queue",),
        "approve_job": ("queue", "approve"),
        "approve_all": ("queue", "approve"),
        "prefill_job": ("prefill", "application", "job"),
        "get_job_details": ("detail", "job", "application"),
        "start_applying": ("bot", "apply", "application"),
        "get_application_progress": ("progress", "application", "bot"),
        "list_resumes": ("resume",),
        "set_default_resume": ("resume", "default"),
    }.get(operation, ())
    if family_tokens and not any(tok in tool_n or tok in desc_n for tok in family_tokens) and not action_match:
        score -= 500
    return score, action_match


def _required(schema: dict[str, Any]) -> set[str]:
    return {str(x) for x in schema.get("required") or []}


def _props(schema: dict[str, Any]) -> dict[str, Any]:
    return dict(schema.get("properties") or {})


def _choose_key(props: dict[str, Any], *names: str) -> str | None:
    normalized = {norm(k): k for k in props}
    for name in names:
        key = normalized.get(norm(name))
        if key:
            return key
    return None



def _schema_type(schema: dict[str, Any]) -> str:
    value = schema.get("type")
    if isinstance(value, list):
        return next((str(x) for x in value if x != "null"), str(value[0]) if value else "")
    return str(value or "")


def _metadata_lookup(metadata: dict[str, Any], field_name: str) -> Any:
    wanted = norm(field_name)
    for key, value in metadata.items():
        if norm(str(key)) == wanted and value not in (None, ""):
            return value
    return None


def _context_value_for_schema(
    schema: dict[str, Any],
    *,
    url: str,
    operation: str,
    context: dict[str, Any] | str | None,
    field_name: str = "context",
) -> Any:
    """Build a schema-compatible context value.

    Shortlist's hosted MCP currently has multiple schema generations. Some
    aggregate tools require a `context` field even for operations like search
    and profile updates. This function uses the *actual runtime schema* rather
    than assuming context is always a string.
    """
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    if schema.get("const") is not None:
        return schema["const"]

    metadata = dict(context) if isinstance(context, dict) else {}
    raw = str(context) if context is not None and not isinstance(context, dict) else ""
    metadata.setdefault("source", "shortlist_client")
    if url:
        metadata.setdefault("url", url)
    metadata.setdefault("operation", operation)

    kind = _schema_type(schema)
    name = norm(field_name)
    direct_value = _metadata_lookup(metadata, field_name)

    if kind == "string" or not kind:
        # Hosted aggregate Shortlist schemas expose only a required `context`
        # string for some actions, while the backend may still ask for
        # `formAnswers` (e.g. approve -> Missing required fields). When such
        # structured answers are present, preserve them as compact JSON inside
        # context instead of losing them in the legacy pipe-delimited text.
        if isinstance(metadata.get("formAnswers"), (dict, list)):
            return json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
        if direct_value is not None:
            return str(direct_value)
        direct = {
            "url": url,
            "job_url": url,
            "source": str(metadata.get("source") or "shortlist_client"),
            "operation": operation,
            "title": str(metadata.get("title") or ""),
            "company": str(metadata.get("company") or ""),
            "location": str(metadata.get("location") or ""),
            "query": str(metadata.get("query") or ""),
        }
        if name in direct and direct[name]:
            return direct[name]
        if raw:
            return raw
        bits = [
            str(metadata.get("source") or "shortlist_client"),
            operation,
            (f"jobId={metadata.get('jobId')}" if metadata.get("jobId") else ""),
            (f"queueId={metadata.get('queueId')}" if metadata.get("queueId") else ""),
            str(metadata.get("title") or "").strip(),
            str(metadata.get("company") or "").strip(),
            str(metadata.get("query") or "").strip(),
            str(metadata.get("location") or "").strip(),
            url,
        ]
        return " | ".join(x for x in bits if x)

    if kind == "boolean":
        return bool(direct_value) if direct_value is not None else False
    if kind == "integer":
        try:
            return int(direct_value) if direct_value is not None else 0
        except (TypeError, ValueError):
            return 0
    if kind == "number":
        try:
            return float(direct_value) if direct_value is not None else 0
        except (TypeError, ValueError):
            return 0
    if kind == "array":
        if isinstance(direct_value, list):
            return direct_value
        child = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        return [
            _context_value_for_schema(
                child,
                url=url,
                operation=operation,
                context=context,
                field_name=field_name,
            )
        ]
    if kind == "object" or isinstance(schema.get("properties"), dict):
        props = _props(schema)
        required = _required(schema)
        obj: dict[str, Any] = {}
        for key, child in props.items():
            if (
                key in required
                or _metadata_lookup(metadata, key) is not None
                or norm(key)
                in {
                    "url",
                    "job_url",
                    "source",
                    "operation",
                    "title",
                    "company",
                    "location",
                    "query",
                    "page",
                    "remote",
                    "employment_type",
                    "date_posted",
                    "context",
                }
            ):
                obj[key] = _context_value_for_schema(
                    child if isinstance(child, dict) else {},
                    url=url,
                    operation=operation,
                    context=metadata,
                    field_name=key,
                )
        if not props and schema.get("additionalProperties") is not False:
            return metadata
        return obj

    return direct_value if direct_value is not None else (raw or f"{operation} | {url}")


_CONTEXT_KEYS = (
    "context",
    "jobContext",
    "job_context",
    "requestContext",
    "request_context",
    "searchContext",
    "search_context",
    "profileContext",
    "profile_context",
    "metadata",
)


def _context_key_for_schema(props: dict[str, Any], required: set[str]) -> str | None:
    key = _choose_key(props, *_CONTEXT_KEYS)
    if key:
        return key

    # Future Shortlist schemas may rename context while keeping "context" or
    # "metadata" in the required field name.
    for candidate in required:
        n = norm(candidate)
        if ("context" in n or "metadata" in n) and candidate in props:
            return candidate
    return None


def _inject_required_context(
    args: dict[str, Any],
    schema: dict[str, Any],
    *,
    operation: str,
    context: dict[str, Any] | str | None = None,
    url: str = "",
    force: bool = False,
) -> dict[str, Any]:
    props = _props(schema)
    required = _required(schema)
    key = _context_key_for_schema(props, required)
    if key and key not in args and (force or key in required):
        child = props.get(key) if isinstance(props.get(key), dict) else {}
        args[key] = _context_value_for_schema(
            child,
            url=url,
            operation=operation,
            context=context,
            field_name=key,
        )
    return args


def _raise_missing_required(
    args: dict[str, Any],
    schema: dict[str, Any],
    *,
    tool: MCPTool,
    operation: str,
) -> None:
    required = _required(schema)
    missing = [k for k in required if k not in args and k != "action"]
    if missing:
        raise MCPError(
            f"Shortlist tool şeması için zorunlu alan eşlenemedi: "
            f"{tool.name} / {operation} / {missing}. "
            "Runtime schema data/external_debug/shortlist_tools.json dosyasına kaydedildi."
        )

def _build_args(
    tool: MCPTool,
    operation: str,
    action: str | None,
    *,
    url: str = "",
    urls: list[str] | None = None,
    job_id: str = "",
    answers: dict[str, Any] | None = None,
    context: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    schema = _effective_schema(tool, action)
    props = _props(schema)
    required = _required(schema)
    args: dict[str, Any] = {}
    if action and "action" in props:
        args["action"] = action

    values_urls = urls or ([url] if url else [])
    key = _choose_key(props, "urls", "jobUrls", "job_urls")
    if key and values_urls:
        args[key] = values_urls
    else:
        key = _choose_key(props, "url", "jobUrl", "job_url", "applicationUrl", "application_url")
        if key and (url or values_urls):
            args[key] = url or values_urls[0]

    if job_id:
        key = _choose_key(props, "jobId", "job_id", "id", "queueId", "queue_id", "uuid")
        if key:
            args[key] = job_id

    answers_key = None
    if answers:
        answers_key = _choose_key(props, "answers", "formAnswers", "form_answers", "applicationAnswers")
        if answers_key:
            args[answers_key] = answers
        else:
            # Some hosted aggregate schemas omit formAnswers from the advertised
            # MCP properties even though the backend explicitly asks for it.
            # JSON Schema allows additional properties unless explicitly
            # forbidden, so send the conventional field directly when safe,
            # and also embed it into context for older aggregate wrappers.
            if schema.get("additionalProperties") is not False:
                args["formAnswers"] = answers
            if isinstance(context, dict):
                context = dict(context)
                context["formAnswers"] = answers

    _inject_required_context(
        args,
        schema,
        operation=operation,
        context=context,
        url=url or (values_urls[0] if values_urls else ""),
        force=(operation == "add_to_queue"),
    )

    # Some schemas accept a generic input/data object instead of top-level fields.
    if len(props) <= 2:
        generic_key = _choose_key(props, "data", "input", "payload", "params")
        if generic_key:
            payload: dict[str, Any] = {}
            if url:
                payload["url"] = url
            if urls:
                payload["urls"] = urls
            if job_id:
                payload["jobId"] = job_id
            if answers:
                payload["answers"] = answers
            if context is not None:
                payload["context"] = context
            if payload:
                args[generic_key] = payload

    _raise_missing_required(args, schema, tool=tool, operation=operation)
    return args


def _extract_json_candidates(value: Any) -> list[Any]:
    out: list[Any] = []
    if isinstance(value, (dict, list)):
        out.append(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                out.append(json.loads(stripped))
            except json.JSONDecodeError as _obs_exc:
                obs.swallowed(_obs_exc, "_extract_json_candidates")
        # Extract JSON-ish fenced payloads if present.
        for match in re.finditer(r"(?:```json\s*)?([\[{].*?[\]}])(?:\s*```)?", stripped, re.S | re.I):
            try:
                out.append(json.loads(match.group(1)))
            except json.JSONDecodeError:
                continue
    return out


def _walk(value: Any):  # noqa: ANN001
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _urls_equivalent(a: str, b: str) -> bool:
    try:
        pa, pb = urlsplit(a), urlsplit(b)
    except ValueError:
        return a == b
    return (pa.hostname or "").casefold() == (pb.hostname or "").casefold() and pa.path.rstrip("/") == pb.path.rstrip("/")




@dataclass(slots=True)
class QueueRecord:
    queue_id: str = ""
    url: str = ""
    title: str = ""
    company: str = ""
    status: str = ""
    prefill_status: str = ""


def _queue_status_norm(value: str) -> str:
    return norm(value).replace("_", " ")


def parse_queue_records(*results: dict[str, Any]) -> list[QueueRecord]:
    """Parse both public 33-tool and hosted aggregate queue outputs.

    Public Shortlist prints blocks containing `Status`, `URL`, and `ID`. Older
    hosted endpoints may return JSON. Approval MUST use the queue ID, so this
    parser deliberately treats the server queue as the source of truth instead
    of trusting a stale/empty ID cached after add_to_queue.
    """
    records: list[QueueRecord] = []
    seen: set[tuple[str, str]] = set()

    def add(rec: QueueRecord) -> None:
        key = (rec.queue_id, rec.url)
        if not rec.queue_id and not rec.url:
            return
        if key in seen:
            return
        seen.add(key)
        records.append(rec)

    # Structured/JSON forms first.
    containers: list[Any] = []
    texts: list[str] = []
    for result in results:
        if not result:
            continue
        if result.get("structuredContent") is not None:
            containers.extend(_extract_json_candidates(result.get("structuredContent")))
        text = tool_result_text(result)
        texts.append(text)
        containers.extend(_extract_json_candidates(text))
        containers.append(result)

    id_keys = ("_id", "jobId", "job_id", "id", "uuid", "queueId", "queue_id")
    url_keys = ("jobUrl", "job_url", "url", "applicationUrl", "application_url")
    for container in containers:
        for obj in _walk(container):
            candidate_url = next((str(obj[k]) for k in url_keys if obj.get(k)), "")
            candidate_id = next((str(obj[k]) for k in id_keys if obj.get(k)), "")
            if not candidate_url and not candidate_id:
                continue
            add(
                QueueRecord(
                    queue_id=candidate_id,
                    url=candidate_url,
                    title=str(obj.get("jobTitle") or obj.get("title") or ""),
                    company=str(obj.get("company") or obj.get("companyName") or ""),
                    status=str(obj.get("status") or ""),
                    prefill_status=str(obj.get("prefillStatus") or obj.get("prefill_status") or ""),
                )
            )

    # Public human-readable form:
    # 1. **Title** at Company
    #    Status: pending | Prefill: completed
    #    URL: https://...
    #    ID: abc123
    header_rx = re.compile(r"^\s*\d+\.\s+(?:\*\*)?(.*?)(?:\*\*)?\s+at\s+(.+?)\s*$", re.I)
    for text in texts:
        current: QueueRecord | None = None
        for raw in text.splitlines():
            line = raw.strip()
            m = header_rx.match(line)
            if m:
                if current is not None:
                    add(current)
                current = QueueRecord(title=m.group(1).strip("* "), company=m.group(2).strip("* "))
                continue
            if current is None:
                # Also accept compact standalone `ID:`/`URL:` output by lazily
                # creating a record if one of those fields appears.
                if re.match(r"^(?:ID|URL|Status|Prefill)\s*:", line, re.I):
                    current = QueueRecord()
                else:
                    continue
            m = re.match(r"^Status\s*:\s*([^|]+)(?:\|\s*Prefill\s*:\s*(.+))?$", line, re.I)
            if m:
                current.status = m.group(1).strip()
                if m.group(2):
                    current.prefill_status = m.group(2).strip()
                continue
            m = re.match(r"^URL\s*:\s*(\S+)", line, re.I)
            if m:
                current.url = m.group(1).strip()
                continue
            m = re.match(r"^ID\s*:\s*([\w.-]+)", line, re.I)
            if m:
                current.queue_id = m.group(1).strip()
                continue
        if current is not None:
            add(current)

    return records


def _extract_missing_required_fields(exc: Exception | str) -> list[dict[str, str]]:
    """Extract Shortlist approve `missingFields` from hosted 400 errors."""
    text = str(exc or "")
    if "missing required fields" not in text.casefold() and "missingfields" not in text.casefold():
        return []
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            obj, _ = decoder.raw_decode(text[match.start():])
        except Exception:
            continue
        fields = obj.get("missingFields") if isinstance(obj, dict) else None
        if not isinstance(fields, list):
            continue
        out: list[dict[str, str]] = []
        for item in fields:
            if not isinstance(item, dict):
                continue
            out.append({
                "fieldId": str(item.get("fieldId") or item.get("id") or ""),
                "label": str(item.get("label") or item.get("name") or ""),
                "type": str(item.get("type") or ""),
            })
        return out
    return []


def _profile_values_from_result(result: dict[str, Any]) -> dict[str, str]:
    """Read common personal values from structured or human-readable profile output."""
    key_aliases = {
        "firstname": "firstName",
        "givenname": "firstName",
        "lastname": "lastName",
        "surname": "lastName",
        "familyname": "lastName",
        "fullname": "fullName",
        "displayname": "fullName",
        "name": "fullName",
        "email": "email",
        "emailaddress": "email",
        "phone": "phoneNumber",
        "phonenumber": "phoneNumber",
        "mobile": "phoneNumber",
        "mobilephone": "phoneNumber",
        "location": "location",
        "city": "location",
        "country": "country",
    }
    found: dict[str, str] = {}

    def consider(key: str, value: Any) -> None:
        if value in (None, "") or isinstance(value, (dict, list)):
            return
        canonical = key_aliases.get(norm(key).replace("_", ""))
        if canonical and canonical not in found:
            found[canonical] = str(value).strip()

    containers: list[Any] = [result]
    if result.get("structuredContent") is not None:
        containers.extend(_extract_json_candidates(result.get("structuredContent")))
    text = tool_result_text(result)
    containers.extend(_extract_json_candidates(text))
    for container in containers:
        for obj in _walk(container):
            for key, value in obj.items():
                consider(str(key), value)

    line_aliases = {
        "first name": "firstName",
        "firstname": "firstName",
        "last name": "lastName",
        "lastname": "lastName",
        "name": "fullName",
        "email": "email",
        "phone": "phoneNumber",
        "location": "location",
        "city": "location",
        "country": "country",
    }
    for raw in text.splitlines():
        if ":" not in raw:
            continue
        key, value = raw.split(":", 1)
        canonical = line_aliases.get(re.sub(r"\s+", " ", key.strip().casefold()))
        value = value.strip().strip("* ")
        if canonical and value and canonical not in found:
            found[canonical] = value

    full = found.get("fullName", "").strip()
    if full and (not found.get("firstName") or not found.get("lastName")):
        parts = full.split()
        if len(parts) >= 2:
            found.setdefault("firstName", parts[0])
            found.setdefault("lastName", " ".join(parts[1:]))
    return found


def _answers_for_missing_fields(
    missing: list[dict[str, str]],
    profile_values: dict[str, str],
) -> tuple[dict[str, Any], list[str]]:
    answers: dict[str, Any] = {}
    unresolved: list[str] = []

    for field in missing:
        fid = str(field.get("fieldId") or "").strip()
        label = str(field.get("label") or "").strip()
        ftype = str(field.get("type") or "").casefold()
        combined = norm(f"{fid} {label}").replace("_", " ")
        value: Any = None

        if any(token in combined for token in ("first name", "firstname", "given name", "givenname")):
            value = profile_values.get("firstName")
        elif any(token in combined for token in ("last name", "lastname", "surname", "family name", "familyname")):
            value = profile_values.get("lastName")
        elif "email" in combined:
            value = profile_values.get("email")
        elif any(token in combined for token in ("phone", "mobile", "telephone", "tel")):
            value = profile_values.get("phoneNumber")
        elif any(token in combined for token in ("location", "city", "wohnort", "ort")):
            value = profile_values.get("location")
        elif "country" in combined:
            value = profile_values.get("country") or profile_values.get("location")
        elif any(token in combined for token in ("privacy", "consent", "processing of my data", "data processing", "datenschutz")):
            value = True
        elif ftype == "checkbox" and any(token in combined for token in ("agree", "accept", "privacy", "consent")):
            value = True

        if value in (None, ""):
            unresolved.append(fid or label or "unknown")
        elif fid:
            answers[fid] = value
    return answers, unresolved


def _is_transient_approve_error(exc: Exception | str) -> bool:
    text = str(exc).casefold()
    return any(
        marker in text
        for marker in (
            "convex /mcp/queue/approve failed (500)",
            "internal server error",
            "status 500",
            "(500)",
            "status 502",
            "status 503",
            "status 504",
            "bad gateway",
            "service unavailable",
            "gateway timeout",
        )
    )


@dataclass(slots=True)
class SearchScope:
    raw: str = ""
    location: str = ""
    country_name: str = ""
    country_code: str = ""
    remote: bool = False


_COUNTRY_ROWS = (
    ("Germany", "DE", ("germany", "deutschland", "de")),
    ("Netherlands", "NL", ("netherlands", "the netherlands", "holland", "nederland", "nl")),
    ("Belgium", "BE", ("belgium", "belgie", "belgië", "belgique", "be")),
    ("Austria", "AT", ("austria", "österreich", "osterreich", "at")),
    ("Ireland", "IE", ("ireland", "ie")),
    ("United Kingdom", "GB", ("united kingdom", "uk", "great britain", "britain", "gb")),
    ("Portugal", "PT", ("portugal", "pt")),
    ("Spain", "ES", ("spain", "españa", "espana", "es")),
    ("Czech Republic", "CZ", ("czech republic", "czechia", "cesko", "česko", "cz")),
    ("Poland", "PL", ("poland", "polska", "pl")),
    ("Denmark", "DK", ("denmark", "danmark", "dk")),
    ("Sweden", "SE", ("sweden", "sverige", "se")),
    ("Finland", "FI", ("finland", "suomi", "fi")),
    ("Norway", "NO", ("norway", "norge", "no")),
    ("Estonia", "EE", ("estonia", "eesti", "ee")),
    ("Latvia", "LV", ("latvia", "latvija", "lv")),
    ("Lithuania", "LT", ("lithuania", "lietuva", "lt")),
    ("France", "FR", ("france", "fr")),
    ("Italy", "IT", ("italy", "italia", "it")),
    ("Switzerland", "CH", ("switzerland", "schweiz", "suisse", "svizzera", "ch")),
    ("Luxembourg", "LU", ("luxembourg", "lu")),
    ("Türkiye", "TR", ("turkiye", "türkiye", "turkey", "tr")),
    ("United States", "US", ("united states", "united states of america", "usa", "us")),
    ("Canada", "CA", ("canada", "ca")),
)

_COUNTRY_ALIAS_MAP: dict[str, tuple[str, str]] = {}
for _name, _code, _aliases in _COUNTRY_ROWS:
    for _alias in (*_aliases, _name, _code):
        _COUNTRY_ALIAS_MAP[norm(_alias)] = (_name, _code)

_REMOTE_ALIASES = {
    "remote",
    "remote only",
    "only remote",
    "uzaktan",
    "uzaktan calisma",
    "anywhere",
    "worldwide remote",
}


def _country_lookup(value: str) -> tuple[str, str] | None:
    return _COUNTRY_ALIAS_MAP.get(norm(value))


def parse_search_scope(value: str) -> SearchScope:
    """Interpret one human-friendly location box.

    Examples:
      Germany            -> country=Germany, all work modes
      Remote             -> remote=True, no geographic filter
      Berlin, Germany    -> country=Germany + location=Berlin
      Berlin             -> location=Berlin
      Remote Germany     -> country=Germany + remote=True
    """
    raw = str(value or "").strip()
    if not raw:
        return SearchScope(raw="")

    nraw = norm(raw).replace("_", " ")
    if nraw in _REMOTE_ALIASES:
        return SearchScope(raw=raw, remote=True)

    # Optional advanced form: "Remote Germany" / "Germany Remote".
    tokens = raw.split()
    remote = False
    remaining = raw
    if tokens and norm(tokens[0]) == "remote":
        remote = True
        remaining = " ".join(tokens[1:]).strip()
    elif tokens and norm(tokens[-1]) == "remote":
        remote = True
        remaining = " ".join(tokens[:-1]).strip()

    exact = _country_lookup(remaining)
    if exact:
        name, code = exact
        return SearchScope(
            raw=raw,
            country_name=name,
            country_code=code,
            remote=remote,
        )

    # "Berlin, Germany" -> city/location + country.
    parts = [x.strip() for x in remaining.split(",") if x.strip()]
    if len(parts) >= 2:
        country = _country_lookup(parts[-1])
        if country:
            name, code = country
            return SearchScope(
                raw=raw,
                location=", ".join(parts[:-1]),
                country_name=name,
                country_code=code,
                remote=remote,
            )

    return SearchScope(raw=raw, location=remaining, remote=remote)


def _country_value_for_schema(
    schema: dict[str, Any],
    *,
    country_name: str,
    country_code: str,
) -> str:
    """Choose country name vs ISO code from the actual hosted schema."""
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        normalized = {norm(str(v)): str(v) for v in enum}
        for candidate in (country_name, country_code):
            hit = normalized.get(norm(candidate))
            if hit:
                return hit

    description = " ".join(
        str(schema.get(key) or "")
        for key in ("description", "title", "pattern")
    ).casefold()
    pattern = str(schema.get("pattern") or "")
    if (
        "iso" in description
        or "alpha-2" in description
        or "alpha 2" in description
        or "2-letter" in description
        or "two-letter" in description
        or re.search(r"\{2\}", pattern)
    ):
        return country_code
    return country_name


def _search_scope_args(
    props: dict[str, Any],
    scope: SearchScope,
) -> dict[str, Any]:
    """Map SearchScope to whatever search schema this Shortlist endpoint exposes."""
    out: dict[str, Any] = {}
    location_key = _choose_key(
        props,
        "location",
        "city",
        "locationName",
        "location_name",
        "cityState",
        "city_state",
    )
    country_key = _choose_key(
        props,
        "country",
        "countryCode",
        "country_code",
        "countryName",
        "country_name",
    )
    remote_key = _choose_key(props, "remote", "remoteOnly", "remote_only")

    if scope.country_name:
        if country_key:
            child = props.get(country_key) if isinstance(props.get(country_key), dict) else {}
            out[country_key] = _country_value_for_schema(
                child,
                country_name=scope.country_name,
                country_code=scope.country_code,
            )
            if scope.location and location_key:
                out[location_key] = scope.location
        elif location_key:
            # Public 33-tool schema currently has no country field; keep
            # compatibility by passing the country through location.
            out[location_key] = (
                f"{scope.location}, {scope.country_name}"
                if scope.location
                else scope.country_name
            )
    elif scope.location and location_key:
        out[location_key] = scope.location

    if scope.remote:
        if remote_key:
            out[remote_key] = True
        elif location_key and location_key not in out:
            out[location_key] = "Remote"

    return out


class ShortlistAdapter:
    """Runtime adapter for both 33-tool and older aggregate Shortlist endpoints."""

    def __init__(self, client: MCPStdioClient) -> None:
        self.client = client
        self.tools = client.list_tools()
        if not self.tools:
            raise MCPError("Shortlist MCP hiçbir tool döndürmedi")

    def _resolve(self, operation: str) -> tuple[MCPTool, str | None]:
        ranked = sorted(
            ((*_score_tool(tool, operation), tool) for tool in self.tools),
            key=lambda x: x[0],
            reverse=True,
        )
        if not ranked or ranked[0][0] < 120:
            available = ", ".join(t.name for t in self.tools)
            raise MCPError(f"Shortlist operation bulunamadı: {operation}. Tools: {available}")
        score, action, tool = ranked[0]
        return tool, action

    def call(
        self,
        operation: str,
        *,
        url: str = "",
        urls: list[str] | None = None,
        job_id: str = "",
        answers: dict[str, Any] | None = None,
        context: dict[str, Any] | str | None = None,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        tool, action = self._resolve(operation)
        if isinstance(context, dict):
            effective_context: dict[str, Any] | str | None = dict(context)
        elif context is None:
            effective_context = {}
        else:
            effective_context = context
        if isinstance(effective_context, dict):
            effective_context.setdefault("source", "linkedin_apply_assistant")
            effective_context.setdefault("operation", operation)
            if url:
                effective_context.setdefault("url", url)
            if job_id:
                effective_context.setdefault("jobId", job_id)
                effective_context.setdefault("queueId", job_id)
                effective_context.setdefault("id", job_id)
        args = _build_args(
            tool,
            operation,
            action,
            url=url,
            urls=urls,
            job_id=job_id,
            answers=answers,
            context=effective_context,
        )
        result = self.client.call_tool(tool.name, args, timeout=timeout)
        if bool(result.get("isError")):
            raise MCPError(f"Shortlist {operation} hatası: {tool_result_text(result)}")
        return result

    def add_to_queue(self, url: str, *, context: dict[str, Any] | str | None = None) -> dict[str, Any]:
        return self.call("add_to_queue", url=url, urls=[url], context=context, timeout=90.0)

    def get_queue(self) -> dict[str, Any]:
        return self.call("get_queue", timeout=60.0)

    def queue_records(self) -> list[QueueRecord]:
        return parse_queue_records(self.get_queue())

    def resolve_queue_record(self, *, job_id: str = "", url: str = "") -> QueueRecord | None:
        records = self.queue_records()
        if url:
            hit = next((r for r in records if r.url and _urls_equivalent(r.url, url)), None)
            if hit is not None:
                return hit
        if job_id:
            hit = next((r for r in records if r.queue_id == job_id), None)
            if hit is not None:
                return hit
        return None

    def prefill_job(
        self,
        *,
        job_id: str = "",
        url: str = "",
        answers: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record = None
        try:
            record = self.resolve_queue_record(job_id=job_id, url=url)
        except Exception:
            record = None
        resolved_id = record.queue_id if record and record.queue_id else job_id
        resolved_url = record.url if record and record.url else url
        context = {
            "source": "linkedin_apply_assistant",
            "jobId": resolved_id,
            "queueId": resolved_id,
            "url": resolved_url,
            "title": record.title if record else "",
            "company": record.company if record else "",
            "status": record.status if record else "",
        }
        if answers:
            context["formAnswers"] = dict(answers)
        return self.call(
            "prefill_job",
            job_id=resolved_id,
            url=resolved_url,
            answers=answers,
            context=context,
            timeout=150.0,
        )

    def get_job_details(self, *, job_id: str = "", url: str = "") -> dict[str, Any]:
        return self.call("get_job_details", job_id=job_id, url=url, timeout=90.0)

    def approve_job(self, *, job_id: str = "", url: str = "", answers: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("approve_job", job_id=job_id, url=url, answers=answers, timeout=90.0)

    def approve_job_resilient(
        self,
        *,
        job_id: str = "",
        url: str = "",
        answers: dict[str, Any] | None = None,
        retries: int = 2,
        allow_singleton_approve_all: bool = True,
    ) -> dict[str, Any]:
        """Approve using the *current server queue ID* with 5xx recovery.

        The hosted aggregate endpoint has returned Convex 500s when approval is
        attempted with an empty/stale queue ID. We therefore refresh the queue
        before every attempt. If the server reports 500 after actually changing
        the state, the next refresh recognizes `approved` and treats it as
        success. As a last safe fallback, `approve_all` is used only when the
        target is the sole pending queue item.
        """
        last_exc: Exception | None = None
        target: QueueRecord | None = None

        for attempt in range(max(1, retries + 1)):
            try:
                target = self.resolve_queue_record(job_id=job_id, url=url)
            except Exception:
                target = None

            resolved_id = target.queue_id if target and target.queue_id else job_id
            resolved_url = target.url if target and target.url else url
            if target and "approved" in _queue_status_norm(target.status):
                return {
                    "content": [{"type": "text", "text": "Job already approved (verified from queue)."}]
                }

            if not resolved_id:
                raise MCPError(
                    "Shortlist approve için queue job ID bulunamadı. "
                    "Queue yenilendi fakat URL/ID eşleşmesi çıkmadı."
                )

            try:
                return self.call(
                    "approve_job",
                    job_id=resolved_id,
                    url=resolved_url,
                    answers=answers,
                    context={
                        "source": "linkedin_apply_assistant",
                        "operation": "approve_job",
                        "jobId": resolved_id,
                        "queueId": resolved_id,
                        "url": resolved_url,
                        "title": target.title if target else "",
                        "company": target.company if target else "",
                        "status": target.status if target else "",
                        "prefillStatus": target.prefill_status if target else "",
                    },
                    timeout=90.0,
                )
            except Exception as exc:  # noqa: BLE001
                last_exc = exc

                missing_fields = _extract_missing_required_fields(exc)
                if missing_fields:
                    # Hosted Shortlist may mark prefill=ready but still demand
                    # basic formAnswers at approve time. Resolve only safe,
                    # canonical values from the user's actual Shortlist profile.
                    try:
                        profile_values = _profile_values_from_result(self.get_profile())
                    except Exception as profile_exc:  # noqa: BLE001
                        raise MCPError(
                            "Shortlist approve eksik zorunlu alanlar istedi fakat profil okunamadı: "
                            f"{profile_exc}"
                        ) from exc

                    auto_answers, unresolved = _answers_for_missing_fields(
                        missing_fields, profile_values
                    )
                    merged_answers = dict(answers or {})
                    merged_answers.update(auto_answers)
                    if unresolved:
                        raise MCPError(
                            "Shortlist approve için zorunlu form alanları çözülemedi: "
                            + ", ".join(unresolved)
                        ) from exc
                    if not merged_answers:
                        raise MCPError(
                            "Shortlist approve eksik alan bildirdi ancak güvenli formAnswers üretilemedi."
                        ) from exc
                    answers = merged_answers
                    # Persist the recovered answers through prefill as well.
                    # The hosted aggregate endpoint has returned "prefill ready"
                    # while approve still asks for formAnswers; re-prefilling
                    # with the resolved basic fields gives the server a chance
                    # to persist them before the approve retry.
                    try:
                        self.prefill_job(
                            job_id=resolved_id,
                            url=resolved_url,
                            answers=answers,
                        )
                    except Exception as _obs_exc:
                        # Approval retry below remains the source of truth.
                        obs.swallowed(_obs_exc, "approve_job_resilient")
                    if attempt < retries:
                        continue
                    return self.call(
                        "approve_job",
                        job_id=resolved_id,
                        url=resolved_url,
                        answers=answers,
                        context={
                            "source": "linkedin_apply_assistant",
                            "operation": "approve_job",
                            "jobId": resolved_id,
                            "queueId": resolved_id,
                            "url": resolved_url,
                            "formAnswers": answers,
                        },
                        timeout=90.0,
                    )

                if not _is_transient_approve_error(exc):
                    raise
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue

        # One final queue refresh: a 500 response can happen after the mutation
        # already succeeded on the server.
        records: list[QueueRecord] = []
        try:
            records = self.queue_records()
        except Exception:
            records = []
        target = next(
            (r for r in records if url and r.url and _urls_equivalent(r.url, url)),
            next((r for r in records if job_id and r.queue_id == job_id), None),
        )
        if target and "approved" in _queue_status_norm(target.status):
            return {
                "content": [{"type": "text", "text": "Job approved (queue state confirmed after server 500)."}]
            }

        pending = [
            r for r in records
            if any(token in _queue_status_norm(r.status) for token in ("pending", "prefill", "ready"))
        ]
        if (
            allow_singleton_approve_all
            and target is not None
            and len(pending) == 1
            and pending[0].queue_id == target.queue_id
        ):
            try:
                return self.approve_all()
            except Exception as exc:  # noqa: BLE001
                last_exc = exc

        raise MCPError(
            "Shortlist approve_job sunucu tarafında başarısız oldu; queue ID yenilenip retry edildi. "
            f"Son hata: {last_exc}"
        )

    def approve_all(self) -> dict[str, Any]:
        return self.call("approve_all", timeout=90.0)

    def start_applying(self) -> dict[str, Any]:
        return self.call("start_applying", timeout=90.0)

    def progress(self) -> dict[str, Any]:
        return self.call("get_application_progress", timeout=60.0)

    def list_resumes(self) -> dict[str, Any]:
        return self.call("list_resumes", timeout=60.0)

    def set_default_resume(self, resume_id: str) -> dict[str, Any]:
        tool, action = self._resolve("set_default_resume")
        schema = _effective_schema(tool, action)
        props = _props(schema)
        args: dict[str, Any] = {}
        if action and "action" in props:
            args["action"] = action

        key = _choose_key(props, "resumeId", "resume_id", "id", "fileId", "file_id")
        if not key:
            raise MCPError(
                f"Shortlist resume default şemasında resume ID alanı bulunamadı. Tool: {tool.name}"
            )
        args[key] = resume_id
        _inject_required_context(
            args,
            schema,
            operation="set_default_resume",
            context={
                "source": "shortlist_autopilot",
                "operation": "set_default_resume",
                "resumeId": resume_id,
            },
        )
        _raise_missing_required(args, schema, tool=tool, operation="set_default_resume")
        result = self.client.call_tool(tool.name, args, timeout=60.0)
        if bool(result.get("isError")):
            raise MCPError(f"Shortlist set_default_resume hatası: {tool_result_text(result)}")
        return result

    def search_jobs(
        self,
        *,
        query: str,
        location: str = "",
        remote: bool | None = None,
        employment_type: str = "",
        date_posted: str = "",
        page: int = 1,
    ) -> dict[str, Any]:
        tool, action = self._resolve("search_jobs")
        schema = _effective_schema(tool, action)
        props = _props(schema)
        args: dict[str, Any] = {}
        if action and "action" in props:
            args["action"] = action

        def put(value: Any, *names: str) -> None:
            if value in (None, ""):
                return
            key = _choose_key(props, *names)
            if key:
                args[key] = value

        put(query, "query", "keywords", "keyword", "search", "title", "jobTitle")

        scope = parse_search_scope(location)
        # Explicit remote argument still works for API callers. Interactive
        # Shortlist Center now derives it from the Location box.
        if remote is True:
            scope.remote = True
        args.update(_search_scope_args(props, scope))

        # Omit remote=False entirely: "Germany" should mean all jobs in Germany
        # (onsite + hybrid + remote), not "non-remote only".
        if scope.remote:
            remote_key = _choose_key(props, "remote", "remoteOnly", "remote_only")
            if remote_key:
                args[remote_key] = True

        put(employment_type, "employmentType", "employment_type", "type")
        put(date_posted, "datePosted", "date_posted", "posted", "freshness")
        put(int(page), "page", "pageNumber", "page_number")

        search_context = {
            "source": "shortlist_center",
            "query": query,
            "location": scope.location,
            "country": scope.country_name,
            "countryCode": scope.country_code,
            "remote": scope.remote,
            "employmentType": employment_type,
            "employment_type": employment_type,
            "datePosted": date_posted,
            "date_posted": date_posted,
            "page": int(page),
            "operation": "search_jobs",
        }
        _inject_required_context(
            args,
            schema,
            operation="search_jobs",
            context=search_context,
        )
        _raise_missing_required(args, schema, tool=tool, operation="search_jobs")

        # Useful for terminal diagnostics/tests without leaking MCP internals.
        self.last_search_args = dict(args)
        self.last_search_scope = scope

        result = self.client.call_tool(tool.name, args, timeout=90.0)
        if bool(result.get("isError")):
            raise MCPError(f"Shortlist search_jobs hatası: {tool_result_text(result)}")

        text = tool_result_text(result)
        # Hosted aggregate endpoint helpfully reports this as a normal response,
        # not an MCP error. If it still happens, explain the exact mapping rather
        # than silently showing zero jobs.
        if "no city match for" in text.casefold() and scope.country_name:
            raise MCPError(
                "Shortlist ülke adını city/location alanında değerlendirdi. "
                f"İstenen ülke: {scope.country_name}. Runtime search fields: "
                f"{', '.join(props)}. v3.6 country-aware mapping uygulanmasına "
                "rağmen endpoint country alanı sunmuyorsa bu hosted Shortlist "
                "sürümünün kısıtıdır."
            )
        return result

    def update_application_questions(self, **values: Any) -> dict[str, Any]:
        tool, action = self._resolve("update_application_questions")
        schema = _effective_schema(tool, action)
        props = _props(schema)
        args: dict[str, Any] = {}
        if action and "action" in props:
            args["action"] = action

        aliases = {
            "expectedSalary": ("expectedSalary", "expected_salary", "salary"),
            "yearsExperience": ("yearsExperience", "years_experience", "experience"),
            "noticePeriod": ("noticePeriod", "notice_period"),
            "noticeDetails": ("noticeDetails", "notice_details"),
            "driversLicense": ("driversLicense", "drivers_license", "drivingLicense"),
            "willingRelocate": ("willingRelocate", "willing_relocate", "relocation"),
            "requireSponsorship": (
                "requireSponsorship",
                "require_sponsorship",
                "sponsorship",
            ),
            "authorizedWork": (
                "authorizedWork",
                "authorized_work",
                "workAuthorization",
            ),
        }
        sent_fields: dict[str, Any] = {}
        for logical, value in values.items():
            if value is None:
                continue
            key = _choose_key(props, *(aliases.get(logical) or (logical,)))
            if key:
                args[key] = value
                sent_fields[logical] = value

        profile_context = {
            "source": "shortlist_center",
            "operation": "update_application_questions",
            "fields": list(sent_fields),
            **sent_fields,
        }
        _inject_required_context(
            args,
            schema,
            operation="update_application_questions",
            context=profile_context,
        )
        _raise_missing_required(
            args,
            schema,
            tool=tool,
            operation="update_application_questions",
        )

        non_meta = {
            key
            for key in args
            if norm(key)
            not in {
                "action",
                "context",
                "job_context",
                "request_context",
                "search_context",
                "profile_context",
                "metadata",
            }
        }
        if not non_meta:
            raise MCPError(
                "Shortlist application questions için gönderilebilir profil alanı "
                f"bulunamadı. Tool: {tool.name}"
            )

        result = self.client.call_tool(tool.name, args, timeout=90.0)
        if bool(result.get("isError")):
            raise MCPError(
                f"Shortlist update_application_questions hatası: {tool_result_text(result)}"
            )
        return result

    def get_profile(self) -> dict[str, Any]:
        try:
            return self.call("get_profile", timeout=60.0)
        except MCPError:
            # Older aggregate endpoint: profile view action can be discovered by alias.
            tool, action = self._resolve("get_profile")
            schema = _effective_schema(tool, action)
            props = _props(schema)
            args = {"action": action} if action and "action" in props else {}
            _inject_required_context(
                args,
                schema,
                operation="get_profile",
                context={"source": "shortlist_center", "operation": "get_profile"},
            )
            _raise_missing_required(args, schema, tool=tool, operation="get_profile")
            result = self.client.call_tool(tool.name, args, timeout=60.0)
            if bool(result.get("isError")):
                raise MCPError(f"Shortlist get_profile hatası: {tool_result_text(result)}")
            return result

    def operation_diagnostics(self) -> list[dict[str, Any]]:
        operations = (
            "search_jobs",
            "update_application_questions",
            "get_profile",
            "add_to_queue",
            "get_queue",
            "prefill_job",
            "get_job_details",
            "approve_job",
            "approve_all",
            "start_applying",
            "get_application_progress",
        )
        out: list[dict[str, Any]] = []
        for operation in operations:
            try:
                tool, action = self._resolve(operation)
                schema = _effective_schema(tool, action)
                props = _props(schema)
                required = sorted(_required(schema))
                context_key = _context_key_for_schema(props, set(required))
                out.append(
                    {
                        "operation": operation,
                        "ok": True,
                        "tool": tool.name,
                        "action": action or "",
                        "required": required,
                        "context_key": context_key or "",
                        "context_type": (
                            _schema_type(props.get(context_key) or {})
                            if context_key
                            else ""
                        ),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                out.append(
                    {
                        "operation": operation,
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        return out

    def find_queue_job(self, target_url: str, *results: dict[str, Any]) -> ShortlistQueuedJob:
        # First use the dedicated queue parser, which understands public
        # `ID:` lines as well as JSON. This fixes the old bug where `ID: abc`
        # was ignored because the fallback only looked for `job id:`.
        for record in parse_queue_records(*results):
            if record.url and not _urls_equivalent(record.url, target_url):
                continue
            if record.queue_id or record.url:
                return ShortlistQueuedJob(
                    shortlist_id=record.queue_id,
                    url=record.url or target_url,
                    title=record.title,
                    company=record.company,
                    raw={
                        "status": record.status,
                        "prefillStatus": record.prefill_status,
                    },
                )

        containers: list[Any] = []
        for result in results:
            if not result:
                continue
            structured = result.get("structuredContent")
            if structured is not None:
                containers.extend(_extract_json_candidates(structured))
            text = tool_result_text(result)
            containers.extend(_extract_json_candidates(text))
            containers.append(result)

        id_keys = ("jobId", "job_id", "id", "uuid", "queueId", "queue_id")
        url_keys = ("url", "jobUrl", "job_url", "applicationUrl", "application_url")
        for container in containers:
            for obj in _walk(container):
                candidate_url = ""
                for k in url_keys:
                    if obj.get(k):
                        candidate_url = str(obj[k])
                        break
                if candidate_url and not _urls_equivalent(candidate_url, target_url):
                    continue
                candidate_id = ""
                for k in id_keys:
                    if obj.get(k):
                        candidate_id = str(obj[k])
                        break
                if candidate_id or candidate_url:
                    return ShortlistQueuedJob(
                        shortlist_id=candidate_id,
                        url=candidate_url or target_url,
                        title=str(obj.get("title") or obj.get("jobTitle") or ""),
                        company=str(obj.get("company") or obj.get("companyName") or ""),
                        raw=obj,
                    )

        # Plain text fallback: UUID-ish ID near URL or added/queued message.
        text = "\n".join(tool_result_text(r) for r in results if r)
        uuid_match = re.search(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", text, re.I)
        id_match = uuid_match or re.search(r"(?:job|queue)[ _-]?id\s*[:=]\s*([\w-]{6,})", text, re.I)
        return ShortlistQueuedJob(
            shortlist_id=(id_match.group(0) if uuid_match else (id_match.group(1) if id_match else "")),
            url=target_url,
            raw=text,
        )
