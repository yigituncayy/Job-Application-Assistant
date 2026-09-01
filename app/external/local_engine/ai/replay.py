"""Semantic replay descriptors. Spec section 1.

A learned repair must survive re-observation. Ephemeral ids (``field_1``,
``option_2``) are valid only inside the observation that minted them, so
storing one produces a rule that can never rebind. Raw selectors are worse:
they are exactly the thing that drifts.

So a repair step stores what the target MEANS - normalized label, kind, role,
visible text - captured at execution time while the originating observation is
still in hand. On recurrence the step is matched against the CURRENT
observation and must resolve to exactly one element, or the whole plan is
abandoned.

Three things are deliberately never persisted:

* raw selectors or frame handles;
* ephemeral ids;
* personal free-text values. A repair records the interaction PROTOCOL
  ("commit this combobox with ArrowDown then Enter"), not one applicant's city.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .observer import ElementRegistry
from .types import ActionType, AIAction, RecoveryObservation
from .utils_compat import normalize_repair_text


#: Bumped when the stored plan shape changes. A plan without a recognised
#: version is treated as unusable rather than guessed at.
REPAIR_VERSION = 2

#: Actions that may be learned at all. Security, credential and final-submit
#: interactions are never turned into a reusable rule.
REPLAYABLE_ACTIONS: frozenset[ActionType] = frozenset(
    {
        ActionType.CLICK,
        ActionType.SELECT_OPTION,
        ActionType.PRESS_KEY,
        ActionType.SCROLL,
        ActionType.WAIT,
    }
)

#: Field kinds whose typed value is applicant-specific. The protocol is
#: learnable; the value is not.
PERSONAL_VALUE_KINDS: frozenset[str] = frozenset(
    {"text", "textarea", "email", "tel", "number", "date", "password", "file"}
)


@dataclass(slots=True)
class ReplayStep:
    """One semantic, re-bindable action."""

    action: str
    field_label: str = ""
    field_kind: str = ""
    field_required: bool = False
    option_text: str = ""
    action_text: str = ""
    action_role: str = ""
    key: str = ""
    direction: str = ""
    milliseconds: int = 0
    #: Only set when the value is a canonical, non-personal token (e.g. "Yes").
    value: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"action": self.action}
        if self.field_label:
            data["field"] = {
                "normalized_label": self.field_label,
                "kind": self.field_kind,
                "required": self.field_required,
            }
        if self.option_text:
            data["option"] = {"normalized_text": self.option_text}
        if self.action_text:
            data["action_target"] = {
                "role": self.action_role,
                "normalized_text": self.action_text,
            }
        for name in ("key", "direction", "value"):
            value = getattr(self, name)
            if value:
                data[name] = value
        if self.milliseconds:
            data["milliseconds"] = self.milliseconds
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "ReplayStep | None":
        if not isinstance(data, dict):
            return None
        action = str(data.get("action") or "")
        if not action:
            return None
        field_block = data.get("field") if isinstance(data.get("field"), dict) else {}
        option_block = (
            data.get("option") if isinstance(data.get("option"), dict) else {}
        )
        target_block = (
            data.get("action_target")
            if isinstance(data.get("action_target"), dict)
            else {}
        )
        return cls(
            action=action,
            field_label=str(field_block.get("normalized_label") or ""),
            field_kind=str(field_block.get("kind") or ""),
            field_required=bool(field_block.get("required")),
            option_text=str(option_block.get("normalized_text") or ""),
            action_text=str(target_block.get("normalized_text") or ""),
            action_role=str(target_block.get("role") or ""),
            key=str(data.get("key") or ""),
            direction=str(data.get("direction") or ""),
            milliseconds=int(data.get("milliseconds") or 0),
            value=str(data.get("value") or ""),
        )


@dataclass(slots=True)
class ReplayPlan:
    """A versioned, fully semantic repair plan."""

    version: int = REPAIR_VERSION
    steps: list[ReplayStep] = field(default_factory=list)

    def to_payload(self) -> list[dict[str, Any]]:
        """Stored form. The version rides on the first element."""
        return [
            {"repair_version": self.version},
            *[step.to_dict() for step in self.steps],
        ]

    @property
    def usable(self) -> bool:
        return bool(self.steps)


class UnusableRepair(Exception):
    """Stored plan cannot be replayed. Always caught; never reaches the app."""


def load_plan(raw: Any) -> ReplayPlan:
    """Parse a stored plan, failing safe on legacy or malformed shapes."""
    if not isinstance(raw, list) or not raw:
        raise UnusableRepair("plan is empty or not a list")

    header = raw[0] if isinstance(raw[0], dict) else {}
    version = int(header.get("repair_version") or 0)
    if version != REPAIR_VERSION:
        # Stage 4 wrote {"action": "click"} with no binding fields. Such a plan
        # can never rebind, so it is rejected explicitly rather than attempted.
        raise UnusableRepair(
            f"unsupported repair_version {version or 'legacy'}; "
            f"expected {REPAIR_VERSION}"
        )

    steps: list[ReplayStep] = []
    for item in raw[1:]:
        step = ReplayStep.from_dict(item)
        if step is None:
            raise UnusableRepair("malformed replay step")
        steps.append(step)
    if not steps:
        raise UnusableRepair("plan contains no steps")
    return ReplayPlan(version=version, steps=steps)


# --------------------------------------------------------------------------
# Capture
# --------------------------------------------------------------------------


def describe_action(
    action: AIAction,
    observation: RecoveryObservation,
    registry: ElementRegistry,
) -> ReplayStep | None:
    """Turn an executed action into a semantic step, or None if unlearnable.

    Called immediately after a successful execution, while ``observation`` and
    ``registry`` still describe the page the action ran against.
    """
    if action.action not in REPLAYABLE_ACTIONS:
        return None

    step = ReplayStep(action=action.action.value)

    if action.action is ActionType.WAIT:
        step.milliseconds = int(action.milliseconds or 0)
        return step if step.milliseconds else None

    ref = registry.get(action.element_id) if action.element_id else None

    if ref is not None and ref.is_restricted:
        # Final submit, security and account controls are never learned.
        return None

    if ref is not None and ref.kind == "field":
        observed = observation.field_by_id(action.element_id)
        if observed is None:
            return None
        step.field_label = observed.normalized_label
        step.field_kind = observed.kind
        step.field_required = bool(observed.required)

        if action.action is ActionType.SELECT_OPTION:
            option_ref = (
                registry.get(action.option_id) if action.option_id else None
            )
            text = option_ref.exact_value if option_ref else action.option_text
            if not text:
                return None
            step.option_text = normalize_repair_text(text)
        elif action.action is ActionType.PRESS_KEY:
            if not action.key:
                return None
            step.key = action.key
        elif action.action is ActionType.SCROLL:
            step.direction = action.direction
    elif ref is not None and ref.kind == "action":
        observed_action = observation.action_by_id(action.element_id)
        if observed_action is None:
            return None
        step.action_text = normalize_repair_text(observed_action.text)
        step.action_role = observed_action.role
        if action.action is ActionType.PRESS_KEY:
            step.key = action.key
    elif action.action is ActionType.SCROLL and action.direction:
        step.direction = action.direction
    else:
        return None

    # A typed value is applicant-specific unless it is a canonical token the
    # profile layer can regenerate. Store the protocol, not the person.
    if action.value and step.field_kind not in PERSONAL_VALUE_KINDS:
        step.value = action.value

    if not (step.field_label or step.action_text or step.direction):
        return None
    return step


# --------------------------------------------------------------------------
# Rebinding
# --------------------------------------------------------------------------


def bind_plan(
    plan: ReplayPlan, observation: RecoveryObservation
) -> list[AIAction]:
    """Rebind a semantic plan onto the CURRENT observation.

    Every step must resolve to exactly one element. An ambiguous match (two
    identically-labelled fields, two "Continue" buttons) abandons the plan
    rather than picking one - clicking blindly is how a repair rule becomes a
    liability.
    """
    from .executor import parse_action

    actions: list[AIAction] = []
    for step in plan.steps:
        payload: dict[str, Any] = {"action": step.action}

        if step.field_label:
            matches = [
                item
                for item in observation.fields
                if item.normalized_label == step.field_label
                and (not step.field_kind or item.kind == step.field_kind)
            ]
            if len(matches) != 1:
                raise UnusableRepair(
                    f"field {step.field_label!r} matched {len(matches)} elements"
                )
            target = matches[0]
            payload["element_id"] = target.element_id

            if step.option_text:
                options = [
                    opt
                    for opt in target.options
                    if normalize_repair_text(opt.text) == step.option_text
                ]
                if len(options) != 1:
                    raise UnusableRepair(
                        f"option {step.option_text!r} matched "
                        f"{len(options)} entries"
                    )
                payload["option_id"] = options[0].option_id

        elif step.action_text:
            matches = [
                item
                for item in observation.actions
                if normalize_repair_text(item.text) == step.action_text
                and (not step.action_role or item.role == step.action_role)
            ]
            if len(matches) != 1:
                raise UnusableRepair(
                    f"action {step.action_text!r} matched {len(matches)} controls"
                )
            # Never replay onto a control that is now restricted, even if the
            # rule was learned when it was not.
            if matches[0].restricted:
                raise UnusableRepair(
                    f"target {step.action_text!r} is now a "
                    f"{matches[0].restricted} control"
                )
            payload["element_id"] = matches[0].element_id

        for name in ("key", "direction", "value"):
            value = getattr(step, name)
            if value:
                payload[name] = value
        if step.milliseconds:
            payload["milliseconds"] = step.milliseconds

        try:
            actions.append(parse_action(payload))
        except Exception as exc:  # noqa: BLE001
            raise UnusableRepair(f"step rejected by schema: {exc}") from None

    if not actions:
        raise UnusableRepair("plan produced no actions")
    return actions


#: Substrings that indicate a raw selector rather than semantic text.
_SELECTOR_MARKERS: tuple[str, ...] = (
    "data-eaa", "xpath", "css=", "iframe", "querySelector", "//", "::",
)


def plan_contains_selector(payload: Any) -> bool:
    """Guard: a stored plan must never contain a selector or ephemeral id.

    Inspects VALUES only. Serialising the whole plan and grepping for "[" or
    "#" matches JSON punctuation, not content, and would report a false
    positive on every well-formed plan.
    """
    import re

    def walk(node: Any) -> bool:
        if isinstance(node, dict):
            return any(walk(key) or walk(value) for key, value in node.items())
        if isinstance(node, (list, tuple)):
            return any(walk(item) for item in node)
        if isinstance(node, str):
            lowered = node.casefold()
            if any(marker in lowered for marker in _SELECTOR_MARKERS):
                return True
            # field_3 / action_1 / option_2 are ephemeral and must not persist.
            return bool(re.fullmatch(r"(?:field|action|option)_\d+", lowered))
        return False

    return walk(payload)
