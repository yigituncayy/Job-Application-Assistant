"""Allowlisted browser action execution. Spec sections 10, 11, 22.

This is the only place AI-originated intent touches the browser, and it is
deliberately narrow:

* Every target is an ephemeral id resolved through the observer's registry. A
  selector, XPath or URL supplied by a model is not accepted anywhere in this
  module - there is no parameter that would carry one.
* Values are bounded and validated before use. Keys come from a five-item
  allowlist, waits and scrolls from numeric clamps.
* Restricted controls (final submit, security challenges, account/credential
  surfaces) are refused for visual targeting and gated for direct clicks.
* ``visual_click`` is wired for the Vision stage but disabled by default.

Critically, this module reports only whether the *browser operation* executed.
It never decides that an incident is resolved. A click that technically
succeeded and a page that actually progressed are different facts; the Stage 3
agent establishes the second one by comparing observations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..action_words import is_decoy, is_non_application
from ..models import DetectedField
from ..utils import normalize_text
from .observer import ElementRef, ElementRegistry
from .types import ALLOWED_KEYS, ActionType, AIAction, ViewportGeometry
from .... import obs


#: Bounds. A model cannot widen these; values outside are clamped or rejected.
MAX_WAIT_MS = 5_000
MIN_WAIT_MS = 50
MAX_SCROLL_PX = 2_000
MAX_FILL_CHARS = 2_000
ALLOWED_SCROLL_DIRECTIONS = frozenset({"up", "down", "top", "bottom", "element"})

#: Keys safe to send without an explicit target. Enter is deliberately absent:
#: with focus on a submit control or inside a single-input form, a global Enter
#: submits the form and would route around the final-submit guard entirely.
GLOBAL_SAFE_KEYS = frozenset({"Escape", "ArrowDown", "ArrowUp", "Tab"})

#: Field kinds where Enter has a defensible non-submit meaning: committing an
#: autocomplete/combobox selection. On a plain text input Enter often submits.
ENTER_SAFE_FIELD_KINDS = frozenset({"combobox", "select"})


class ExecutionRefused(Exception):
    """The action was rejected by policy before touching the browser."""


@dataclass(slots=True)
class ExecutionResult:
    """Outcome of one attempted browser operation.

    ``executed`` means the operation ran without raising. It explicitly does
    NOT mean the application progressed. ``refused`` distinguishes a policy
    rejection from a runtime failure, because the two feed different budgets:
    a refusal is a model error, a failure may be a page problem.
    """

    action: AIAction
    executed: bool = False
    refused: bool = False
    #: A non-browser semantic action the executor deliberately does not carry
    #: out. Distinct from executed: nothing happened and nothing was stored.
    delegated: bool = False
    error: str = ""
    detail: str = ""
    target_label: str = ""

    @property
    def ok(self) -> bool:
        return self.executed and not self.error

    def describe(self) -> str:
        state = (
            "ok" if self.ok
            else "delegated" if self.delegated
            else "refused" if self.refused
            else "failed"
        )
        suffix = f" ({self.error})" if self.error else ""
        return f"{self.action.describe()} -> {state}{suffix}"


@runtime_checkable
class FormLike(Protocol):
    """The subset of FormEngine the executor uses."""

    def fill_field(self, field: DetectedField, answer: str) -> None: ...

    def scroll_to_field(self, key: str) -> None: ...


@runtime_checkable
class PageLike(Protocol):
    def is_closed(self) -> bool: ...

    def locator(self, selector: str) -> Any: ...

    def wait_for_timeout(self, milliseconds: float) -> None: ...

    def keyboard(self) -> Any: ...


@dataclass(slots=True)
class ExecutorPolicy:
    """Runtime policy switches. Defaults are the conservative ones."""

    allow_visual_click: bool = False
    allow_final_submit_click: bool = False
    #: Account/credential surfaces stay with the deterministic AccountFlow
    #: manager. Only a dedicated future account-recovery path may opt in.
    allow_account_sensitive_actions: bool = False
    visual_click_min_confidence: float = 0.85
    settle_ms: int = 400
    #: Fields the AI may never fill, regardless of what the model proposes.
    blocked_field_kinds: frozenset[str] = field(
        default_factory=lambda: frozenset({"password", "file"})
    )


class ActionExecutor:
    """Executes validated AIActions against a live page."""

    def __init__(
        self,
        page: PageLike,
        registry: ElementRegistry,
        *,
        form: FormLike | None = None,
        policy: ExecutorPolicy | None = None,
        viewport: ViewportGeometry | None = None,
    ) -> None:
        self.page = page
        self.registry = registry
        self.form = form
        self.policy = policy or ExecutorPolicy()
        self.viewport = viewport or ViewportGeometry()
        self.visual_clicks_used = 0

    # -- entry point ------------------------------------------------------

    def execute(self, action: AIAction, *, confidence: float = 0.0) -> ExecutionResult:
        """Run one action. Never raises; failures come back as a result."""
        result = ExecutionResult(action=action)
        try:
            if not isinstance(action, AIAction):
                raise ExecutionRefused("action is not a validated AIAction")
            self._assert_current_observation(action)
            if action.is_terminal:
                result.executed = True
                result.detail = f"terminal action {action.action.value}"
                return result
            if action.action is ActionType.PROPOSE_ANSWER_OVERRIDE:
                # This executor has no memory dependency and persists nothing.
                # Saying "recorded" would let Stage 3 believe a DB write
                # happened. The learning layer must intercept this action
                # before it ever reaches the browser executor.
                result.executed = False
                result.delegated = True
                result.detail = (
                    "no browser action; PROPOSE_ANSWER_OVERRIDE must be handled "
                    "by the learning layer, nothing was persisted here"
                )
                return result
            if self._page_closed():
                raise ExecutionRefused("page is closed")

            handler = {
                ActionType.CLICK: self._do_click,
                ActionType.FILL: self._do_fill,
                ActionType.SELECT_OPTION: self._do_select,
                ActionType.PRESS_KEY: self._do_press_key,
                ActionType.SCROLL: self._do_scroll,
                ActionType.WAIT: self._do_wait,
                ActionType.VISUAL_CLICK: self._do_visual_click,
            }.get(action.action)

            if handler is None:
                raise ExecutionRefused(
                    f"action {action.action!r} has no executor binding"
                )

            if action.action is ActionType.VISUAL_CLICK:
                detail = handler(action, confidence)  # type: ignore[call-arg]
            else:
                detail = handler(action)  # type: ignore[call-arg]

            result.executed = True
            result.detail = detail or ""
            self._settle()
        except ExecutionRefused as exc:
            result.refused = True
            result.error = str(exc)
        except Exception as exc:  # noqa: BLE001 - a page error must not kill recovery
            result.error = f"{type(exc).__name__}: {exc}"

        ref = self.registry.get(action.element_id) if action.element_id else None
        result.target_label = ref.label if ref else ""
        return result

    # -- resolution -------------------------------------------------------

    def _assert_current_observation(self, action: AIAction) -> None:
        """Refuse a decision made against a superseded observation.

        Ephemeral ids restart at ``field_1``/``action_1`` on every observe, so
        without this check a delayed decision from observation N would silently
        land on a completely different element in observation N+1.
        """
        current = self.registry.generation
        if action.observation_id < 0:
            raise ExecutionRefused(
                "action carries no observation_id; cannot prove it targets "
                "the current observation"
            )
        if action.observation_id != current:
            raise ExecutionRefused(
                f"stale action: built against observation "
                f"{action.observation_id}, current observation is {current}"
            )

    def _page_closed(self) -> bool:
        try:
            return bool(self.page.is_closed())
        except Exception:  # noqa: BLE001
            return True

    def _resolve(self, element_id: str, *, expect: str = "") -> ElementRef:
        """Resolve an ephemeral id. Unknown ids are refused, not guessed."""
        raw = str(element_id or "").strip()
        if not raw:
            raise ExecutionRefused("action is missing an element id")
        # A model attempting to pass a selector instead of an id is refused
        # here rather than silently treated as a miss.
        if any(ch in raw for ch in "#.<>[]()/:=\"'") or " " in raw:
            raise ExecutionRefused(
                f"element id {raw!r} looks like a selector; only ephemeral ids are accepted"
            )
        ref = self.registry.get(raw)
        if ref is None:
            raise ExecutionRefused(
                f"unknown element id {raw!r}; not present in the current observation"
            )
        if expect and ref.kind != expect:
            raise ExecutionRefused(
                f"element {raw!r} is a {ref.kind}, expected {expect}"
            )
        return ref

    def _guard_restricted(self, ref: ElementRef, *, visual: bool) -> None:
        """Policy for security / final-submit / account-sensitive controls."""
        if ref.security_sensitive:
            raise ExecutionRefused(
                f"{ref.element_id} is a security control; CAPTCHA, MFA and "
                "verification remain manual checkpoints"
            )
        if ref.account_sensitive:
            if visual:
                raise ExecutionRefused(
                    f"{ref.element_id} is account/credential sensitive; "
                    "visual targeting is not permitted"
                )
            if not self.policy.allow_account_sensitive_actions:
                raise ExecutionRefused(
                    f"{ref.element_id} is account/credential sensitive; "
                    "the deterministic account flow remains authoritative"
                )
        if ref.final_submit:
            if visual:
                raise ExecutionRefused(
                    f"{ref.element_id} is a final submit control; "
                    "visual targeting is not permitted"
                )
            if not self.policy.allow_final_submit_click:
                raise ExecutionRefused(
                    f"{ref.element_id} is a final submit control; "
                    "AI-initiated final submission is disabled by policy"
                )

    def _locator(self, ref: ElementRef):
        """Resolve a ref against the EXACT scope it was observed in.

        Resolving against ``self.page`` was wrong: an element found inside a
        frame would either fail to resolve or, worse, match an identical
        selector in the top document and act on the wrong node. The scope comes
        from the registry, which recorded the real Page/Frame object during
        observation - never from model input.
        """
        if not ref.selector:
            raise ExecutionRefused(f"{ref.element_id} has no resolvable target")

        if ref.kind == "field" and ref.field_key:
            # Fields go through FormEngine's own addressing so there is one
            # field-scope contract rather than a duplicated one here.
            resolver = getattr(self.form, "field_locator", None)
            if resolver is not None:
                try:
                    return resolver(ref.field_key)
                except Exception as exc:  # noqa: BLE001
                    raise ExecutionRefused(
                        f"{ref.element_id} could not be resolved in the form "
                        f"scope: {type(exc).__name__}"
                    ) from exc

        scope = ref.scope if ref.scope is not None else self.page
        try:
            return scope.locator(ref.selector)
        except Exception as exc:  # noqa: BLE001
            # A frame that detached after observation lands here. Fail safely;
            # the agent re-observes rather than retargeting blindly.
            raise ExecutionRefused(
                f"{ref.element_id} scope is no longer available "
                f"({type(exc).__name__}); re-observation required"
            ) from exc

    def _settle(self) -> None:
        try:
            self.page.wait_for_timeout(self.policy.settle_ms)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_settle")

    # -- actions ----------------------------------------------------------

    def _do_click(self, action: AIAction) -> str:
        ref = self._resolve(action.element_id)
        self._guard_restricted(ref, visual=False)
        if not ref.enabled:
            raise ExecutionRefused(f"{ref.element_id} is disabled")
        self._refuse_way_out(ref)
        if ref.kind == "field" and ref.detected is not None:
            self._locator(ref).click(timeout=8_000)
            return f"clicked field {ref.element_id}"
        self._locator(ref).click(timeout=8_000)
        return f"clicked {ref.element_id} ({ref.label!r})"

    def _refuse_way_out(self, ref) -> None:
        """The model may act inside the application, never leave it.

        Every deterministic matcher refuses "Back to Job Posting" and the
        site's own navigation; this executor did not, and it is the one path
        that can click anything the model names. On Workday the run filled My
        Information correctly, reached Phone Device Type, and then left for
        the job posting -- after which relocation reported a single control on
        the whole document, "English Sign In", and the application restarted
        from the top. Every advert did this.

        Refusing here does not lose the repair: the coordinator records the
        refusal and the next route is asked for something it can actually do.
        """
        label = " ".join(str(getattr(ref, "label", "") or "").split())
        if not label:
            return
        if is_decoy(label):
            raise ExecutionRefused(
                f"{label[:60]!r} leaves the application (decoy); refused"
            )
        if is_non_application(label):
            raise ExecutionRefused(
                f"{label[:60]!r} is the site's own navigation; refused"
            )

    def _do_fill(self, action: AIAction) -> str:
        ref = self._resolve(action.element_id, expect="field")
        self._guard_restricted(ref, visual=False)
        detected = ref.detected
        if detected is None:
            raise ExecutionRefused(f"{ref.element_id} has no field binding")
        if detected.kind in self.policy.blocked_field_kinds:
            raise ExecutionRefused(
                f"{detected.kind} fields are never AI-filled"
            )
        value = str(action.value or "")
        if not value:
            raise ExecutionRefused("fill requires a non-empty value")
        if len(value) > MAX_FILL_CHARS:
            raise ExecutionRefused(
                f"value of {len(value)} chars exceeds {MAX_FILL_CHARS}"
            )
        if self.form is None:
            raise ExecutionRefused("no form engine bound; cannot fill safely")
        # Reuse FormEngine so type handling, verification and per-field
        # recovery stay in one place.
        self.form.fill_field(detected, value)
        return f"filled {ref.element_id}"

    def _do_select(self, action: AIAction) -> str:
        ref = self._resolve(action.element_id, expect="field")
        self._guard_restricted(ref, visual=False)
        detected = ref.detected
        if detected is None:
            raise ExecutionRefused(f"{ref.element_id} has no field binding")

        chosen = ""
        if action.option_id:
            # Preferred path: a real ephemeral option id. Resolving through
            # the registry yields the EXACT original value, so a scrubbed or
            # truncated label shown to the model cannot select the wrong item.
            option_ref = self._resolve(action.option_id, expect="option")
            if option_ref.parent_field_id != ref.element_id:
                raise ExecutionRefused(
                    f"{action.option_id} belongs to "
                    f"{option_ref.parent_field_id or 'another field'}, "
                    f"not {ref.element_id}"
                )
            chosen = option_ref.exact_value
        else:
            # Explicitly validated fallback for text-only decisions.
            wanted = str(action.option_text or action.value or "").strip()
            if not wanted:
                raise ExecutionRefused("select_option requires an option")
            for option in ref.options:
                if normalize_text(option) == normalize_text(wanted):
                    chosen = option
                    break
            if not chosen:
                raise ExecutionRefused(
                    f"option {wanted!r} is not among the observed options for "
                    f"{ref.element_id}"
                )
        if self.form is None:
            raise ExecutionRefused("no form engine bound; cannot select safely")
        self.form.fill_field(detected, chosen)
        return f"selected {chosen!r} on {ref.element_id}"

    def _do_press_key(self, action: AIAction) -> str:
        key = str(action.key or "").strip()
        if key not in ALLOWED_KEYS:
            raise ExecutionRefused(
                f"key {key!r} is not in the allowlist {sorted(ALLOWED_KEYS)}"
            )

        if not action.element_id:
            # A global keypress has no identifiable target, so the restricted
            # control guards cannot run. Enter is therefore never global.
            if key not in GLOBAL_SAFE_KEYS:
                raise ExecutionRefused(
                    f"{key} requires an explicit element target; a global "
                    f"{key} could submit the form and bypass the "
                    "final-submit guard"
                )
            keyboard = self.page.keyboard
            keyboard = keyboard() if callable(keyboard) else keyboard
            keyboard.press(key)
            return f"pressed {key}"

        ref = self._resolve(action.element_id)
        # Same restricted-control guards as a click: pressing Enter on a
        # submit button is a click by another name.
        self._guard_restricted(ref, visual=False)

        if key == "Enter":
            if ref.kind != "field":
                raise ExecutionRefused(
                    "Enter is only permitted on autocomplete/combobox fields, "
                    f"not on {ref.kind} {ref.element_id}"
                )
            detected = ref.detected
            kind = detected.kind if detected is not None else ""
            if kind not in ENTER_SAFE_FIELD_KINDS:
                raise ExecutionRefused(
                    f"Enter on a {kind or 'generic'} field may submit the "
                    "form; only combobox/select controls accept Enter"
                )

        self._locator(ref).press(key, timeout=8_000)
        return f"pressed {key} on {ref.element_id}"

    def _do_scroll(self, action: AIAction) -> str:
        direction = str(action.direction or "").strip().casefold()
        if action.element_id:
            ref = self._resolve(action.element_id)
            if ref.kind == "field" and ref.field_key and self.form is not None:
                self.form.scroll_to_field(ref.field_key)
                return f"scrolled to {ref.element_id}"
            self._locator(ref).scroll_into_view_if_needed(timeout=8_000)
            return f"scrolled to {ref.element_id}"
        if direction not in ALLOWED_SCROLL_DIRECTIONS:
            raise ExecutionRefused(
                f"scroll direction {direction!r} not in "
                f"{sorted(ALLOWED_SCROLL_DIRECTIONS)}"
            )
        amount = int(action.milliseconds or 0) or 600
        amount = max(-MAX_SCROLL_PX, min(MAX_SCROLL_PX, amount))
        delta = {"up": -amount, "down": amount, "top": -MAX_SCROLL_PX,
                 "bottom": MAX_SCROLL_PX}.get(direction, amount)
        mouse = getattr(self.page, "mouse", None)
        if mouse is None:
            raise ExecutionRefused("page has no scroll capability")
        mouse.wheel(0, delta)
        return f"scrolled {direction} {abs(delta)}px"

    def _do_wait(self, action: AIAction) -> str:
        requested = int(action.milliseconds or 0)
        if requested <= 0:
            raise ExecutionRefused("wait requires a positive duration")
        clamped = max(MIN_WAIT_MS, min(MAX_WAIT_MS, requested))
        self.page.wait_for_timeout(clamped)
        return f"waited {clamped}ms"

    def _do_visual_click(self, action: AIAction, confidence: float = 0.0) -> str:
        """Coordinate click. Disabled until the Vision stage enables it."""
        if not self.policy.allow_visual_click:
            raise ExecutionRefused(
                "visual_click is disabled; enable it only with the Vision stage"
            )
        if self.visual_clicks_used >= 1:
            raise ExecutionRefused(
                "only one visual click is permitted before re-observation"
            )
        if confidence < self.policy.visual_click_min_confidence:
            raise ExecutionRefused(
                f"visual click needs confidence >= "
                f"{self.policy.visual_click_min_confidence}, got {confidence:.2f}"
            )
        geometry = self.viewport
        if not geometry.known:
            raise ExecutionRefused(
                "no viewport geometry captured for this observation; "
                "coordinates cannot be validated"
            )
        if geometry.observation_id != self.registry.generation:
            raise ExecutionRefused(
                f"viewport geometry is from observation "
                f"{geometry.observation_id}, current is "
                f"{self.registry.generation}"
            )
        x, y = float(action.x), float(action.y)
        if not geometry.contains(x, y):
            raise ExecutionRefused(
                f"({x:.0f},{y:.0f}) is outside the "
                f"{geometry.width}x{geometry.height} viewport"
            )

        # Any restricted control anywhere in the observation makes coordinate
        # clicking unsafe, because coordinates carry no identity.
        for element_id in self.registry.ids():
            ref = self.registry.get(element_id)
            if ref is not None and (
                ref.final_submit or ref.security_sensitive or ref.account_sensitive
            ):
                raise ExecutionRefused(
                    "visual click refused while a final-submit, security or "
                    "account control is present on the page"
                )

        mouse = getattr(self.page, "mouse", None)
        if mouse is None:
            raise ExecutionRefused("page has no mouse capability")
        mouse.click(x, y)
        self.visual_clicks_used += 1
        return f"visual click at ({x:.0f},{y:.0f})"


# --------------------------------------------------------------------------
# Schema validation
# --------------------------------------------------------------------------

_REQUIRED_FIELDS: dict[ActionType, tuple[str, ...]] = {
    ActionType.CLICK: ("element_id",),
    ActionType.FILL: ("element_id", "value"),
    ActionType.SELECT_OPTION: ("element_id",),
    ActionType.PRESS_KEY: ("key",),
    ActionType.SCROLL: (),
    ActionType.WAIT: ("milliseconds",),
    ActionType.VISUAL_CLICK: ("x", "y"),
    ActionType.PROPOSE_ANSWER_OVERRIDE: ("canonical_question_key", "value"),
    ActionType.MANUAL_REQUIRED: ("reason",),
    ActionType.ESCALATE: ("reason",),
    ActionType.GIVE_UP: ("reason",),
}

#: Exact permitted keys PER action. A union-wide allowlist let a click carry
#: x/y or milliseconds without complaint, which hides a confused model and
#: widens what an injected object can express. "field_id" stays a documented
#: alias for "element_id" only where an element is meaningful.
_COMMON_KEYS = frozenset({"action", "observation_id"})

_ACTION_KEYS: dict[ActionType, frozenset[str]] = {
    ActionType.CLICK: frozenset({"element_id", "field_id"}),
    ActionType.FILL: frozenset({"element_id", "field_id", "value"}),
    ActionType.SELECT_OPTION: frozenset(
        {"element_id", "field_id", "option_id", "option_text", "value"}
    ),
    ActionType.PRESS_KEY: frozenset({"element_id", "field_id", "key"}),
    ActionType.SCROLL: frozenset(
        {"element_id", "field_id", "direction", "milliseconds"}
    ),
    ActionType.WAIT: frozenset({"milliseconds"}),
    ActionType.VISUAL_CLICK: frozenset({"x", "y"}),
    ActionType.PROPOSE_ANSWER_OVERRIDE: frozenset(
        {"canonical_question_key", "value", "reason"}
    ),
    ActionType.MANUAL_REQUIRED: frozenset({"reason"}),
    ActionType.ESCALATE: frozenset({"reason"}),
    ActionType.GIVE_UP: frozenset({"reason"}),
}

#: Fields whose presence is checked numerically rather than by truthiness,
#: because 0 is a legitimate value (a click at the viewport origin).
_NUMERIC_PRESENCE_FIELDS = frozenset({"x", "y"})


def _coerce_int(raw: Any, name: str, *, default: int = 0) -> int:
    """Untrusted -> int, failing closed as a refusal rather than a crash."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise ExecutionRefused(f"{name} must be a number, not a boolean")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ExecutionRefused(f"{name}={raw!r} is not a number") from None
    if not math.isfinite(value):
        raise ExecutionRefused(f"{name} must be finite, got {raw!r}")
    return int(value)


def _coerce_float(raw: Any, name: str, *, default: float = 0.0) -> float:
    """Untrusted -> float. NaN and +/-Inf are rejected explicitly."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise ExecutionRefused(f"{name} must be a number, not a boolean")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ExecutionRefused(f"{name}={raw!r} is not a number") from None
    if not math.isfinite(value):
        raise ExecutionRefused(f"{name} must be finite, got {raw!r}")
    return value


def parse_action(raw: dict[str, Any]) -> AIAction:
    """Validate untrusted model output into an AIAction.

    Unknown action types and unknown keys are rejected rather than ignored, so
    a model cannot smuggle an extra parameter past the executor.
    """
    if not isinstance(raw, dict):
        raise ExecutionRefused("action must be an object")

    name = str(raw.get("action") or "").strip().casefold()
    try:
        action_type = ActionType(name)
    except ValueError:
        raise ExecutionRefused(f"unknown action type {name!r}") from None

    permitted = _COMMON_KEYS | _ACTION_KEYS.get(action_type, frozenset())
    unknown = set(raw) - permitted
    if unknown:
        raise ExecutionRefused(
            f"{action_type.value} does not accept fields: {sorted(unknown)}"
        )

    # field_id and option_id are accepted as aliases for ergonomics, but they
    # are normalised to the canonical names immediately.
    element_id = str(raw.get("element_id") or raw.get("field_id") or "")
    option_text = str(raw.get("option_text") or raw.get("option_id") or "")

    action = AIAction(
        action=action_type,
        observation_id=_coerce_int(
            raw.get("observation_id"), "observation_id", default=-1
        ),
        element_id=element_id,
        value=str(raw.get("value") or ""),
        option_id=str(raw.get("option_id") or ""),
        option_text=option_text,
        key=str(raw.get("key") or ""),
        direction=str(raw.get("direction") or ""),
        milliseconds=_coerce_int(raw.get("milliseconds"), "milliseconds"),
        x=_coerce_float(raw.get("x"), "x"),
        y=_coerce_float(raw.get("y"), "y"),
        canonical_question_key=str(raw.get("canonical_question_key") or ""),
        reason=str(raw.get("reason") or "")[:300],
    )

    for required in _REQUIRED_FIELDS.get(action_type, ()):
        if required == "value" and action_type is ActionType.SELECT_OPTION:
            continue
        if required in _NUMERIC_PRESENCE_FIELDS:
            # x=0 / y=0 are valid coordinates; presence must be checked by
            # key membership, not truthiness.
            if required not in raw:
                raise ExecutionRefused(
                    f"{action_type.value} requires {required!r}"
                )
            continue
        if not getattr(action, required, None):
            raise ExecutionRefused(
                f"{action_type.value} requires {required!r}"
            )
    if action_type is ActionType.SELECT_OPTION and not (
        action.option_id or action.option_text or action.value
    ):
        raise ExecutionRefused("select_option requires an option")

    return action
