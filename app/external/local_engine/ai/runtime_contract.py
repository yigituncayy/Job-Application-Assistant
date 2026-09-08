"""Field action vocabulary, JSON unwrapping and manual-only recovery gates."""
from __future__ import annotations

import json
import re
from typing import Any


MANUAL_ONLY_TRIGGERS: frozenset[str] = frozenset(
    {
        "captcha",
        "mfa",
        "two_factor",
        "email_verification",
        "linkedin_challenge",
        "security_checkpoint",
        "access_restricted",
        "final_submit_policy",
        "missing_personal_fact",
    }
)


_MANUAL_MARKERS: tuple[str, ...] = (
    "captcha", "recaptcha", "hcaptcha", "verify you are human",
    "two-factor", "two factor", "2fa", "mfa", "authenticator",
    "verification code", "verify your email", "security check",
    "sicherheitsabfrage", "doğrulama kodu",
)


def looks_manual_only(text: str) -> bool:
    lowered = str(text or "").casefold()
    return any(marker in lowered for marker in _MANUAL_MARKERS)


def unwrap_json_object(value: Any) -> dict[str, Any] | None:
    """Accept the small JSON wrappers used by OpenAI-compatible gateways.

    Gemini-compatible endpoints occasionally return a single object inside a
    one-item list or a conventional ``result/output/data/response`` envelope.
    Treating those valid payloads as a total provider failure caused an
    unnecessary second model cascade for the same form field.
    """
    current = value
    for _ in range(5):
        # Some OpenAI-compatible gateways double-encode otherwise valid JSON
        # (the parsed response is a JSON string containing the real object).
        # Unwrap it with a small, bounded loop instead of spending another
        # provider call for the same field.
        if isinstance(current, str):
            raw = current.strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
                raw = re.sub(r"\s*```$", "", raw)
            if not raw or raw[0] not in "[{\"":
                return None
            try:
                decoded = json.loads(raw)
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            if decoded == current:
                return None
            current = decoded
            continue
        if isinstance(current, dict):
            action_keys = {"status", "action", "intent", "form_manifest"}
            if action_keys.intersection(current):
                return current
            nested = next(
                (
                    current.get(key) for key in ("result", "output", "data", "response")
                    if isinstance(current.get(key), (dict, list))
                ),
                None,
            )
            if nested is None:
                return current
            current = nested
            continue
        if isinstance(current, list) and len(current) == 1:
            current = current[0]
            continue
        return None
    return current if isinstance(current, dict) else None


_FORM_AGENT_ACTIONS: frozenset[str] = frozenset({
    "select_option", "fill_text", "fill_number", "fill_date",
    "check", "uncheck", "skip_optional",
})


_FORM_AGENT_ACTION_SYNONYMS: dict[str, str] = {
    "skip": "skip_optional", "skip_field": "skip_optional",
    "skip_optional_field": "skip_optional", "leave_blank": "skip_optional",
    "leave_empty": "skip_optional", "no_action": "skip_optional",
    "none": "skip_optional", "ignore": "skip_optional", "omit": "skip_optional",
    "select": "select_option", "choose": "select_option",
    "choose_option": "select_option", "pick": "select_option",
    "pick_option": "select_option", "click_option": "select_option",
    # Measured on a live Teamtailor form: two independent routes answered
    # "select_radio" for a Yes/No group and BOTH usable plans were discarded
    # as unreadable, so the field paid for four more providers to be told the
    # same thing. The control's shape is the engine's business, not the
    # model's: naming the widget is still naming the choice.
    "select_radio": "select_option", "click_radio": "select_option",
    "radio": "select_option", "select_radio_option": "select_option",
    "choose_radio": "select_option", "select_dropdown": "select_option",
    "select_from_dropdown": "select_option", "set_select": "select_option",
    "select_value": "select_option", "option": "select_option",
    "fill": "fill_text", "type": "fill_text", "input": "fill_text",
    "enter": "fill_text", "write": "fill_text", "set_text": "fill_text",
    "fill_input": "fill_text", "fill_textarea": "fill_text",
    "fill_num": "fill_number", "enter_number": "fill_number",
    "set_number": "fill_number", "fill_amount": "fill_number",
    "set_date": "fill_date", "enter_date": "fill_date",
    "tick": "check", "check_box": "check", "select_checkbox": "check",
    "untick": "uncheck", "clear_checkbox": "uncheck",
    "manual": "manual_required", "ask_user": "manual_required",
    "escalate": "manual_required", "human": "manual_required",
    "manual_input": "manual_required",
}


_OPTIONAL_SKIP_CONSENSUS = 2


_FORM_AGENT_CASCADE_BUDGET_SECONDS = 75.0
