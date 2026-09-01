"""Second-line vision helper. Spec section 11.

Vision is never first-line: a screenshot costs far more than a text call and
adds a capability (coordinate clicking) that carries real risk. It runs only
after text recovery produced no verified progress, or when the observation
itself signals visual ambiguity.

Two safety properties are enforced before any image is produced:

* **Secrets are covered before capture, not after.** Password and verification
  fields are masked in the page while the screenshot is taken, then restored.
  Redacting after capture would mean the raw pixels existed.
* **The image belongs to one observation.** ``ScreenshotBundle`` carries the
  observation id, so a stale image can never be paired with a fresh registry.

Screenshots are not persisted by default and image bytes are never logged.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from .observer import ElementRegistry, is_secret_label
from .types import AnnotationTarget, RecoveryObservation, ViewportGeometry


#: Covers secret-bearing inputs for the duration of the capture, then restores
#: whatever the site had. Runs in the page, touches only inline style, and is
#: reverted immediately afterwards.
MASK_SECRETS_JS = r"""
() => {
  const restore = [];
  const selectors = [
    'input[type=password]',
    'input[autocomplete*="one-time"]',
    'input[name*="otp" i]',
    'input[name*="code" i]',
    'input[id*="captcha" i]',
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    '[class*="captcha" i]',
  ];
  for (const selector of selectors) {
    for (const node of document.querySelectorAll(selector)) {
      restore.push([node, node.getAttribute('style') || '']);
      node.style.filter = 'blur(10px)';
      node.style.color = 'transparent';
      node.style.textShadow = 'none';
      node.setAttribute('data-eaa-masked', '1');
    }
  }
  window.__eaaMaskRestore = restore;
  return restore.length;
}
"""

RESTORE_SECRETS_JS = r"""
() => {
  const restore = window.__eaaMaskRestore || [];
  for (const [node, style] of restore) {
    if (style) { node.setAttribute('style', style); }
    else { node.removeAttribute('style'); }
    node.removeAttribute('data-eaa-masked');
  }
  window.__eaaMaskRestore = null;
  return restore.length;
}
"""


class VisionUnavailable(Exception):
    """Screenshot could not be produced. Never fatal; text paths continue."""


@dataclass(slots=True)
class VisionPolicy:
    enabled: bool = True
    only_after_text_failure: bool = True
    max_width: int = 1280
    max_height: int = 900
    #: Hard ceiling on the encoded image. Enforced, not advisory: an oversized
    #: capture is refused rather than sent.
    max_image_bytes: int = 400_000
    jpeg_quality: int = 70
    full_page: bool = False
    redact_secrets: bool = True
    max_annotations: int = 16
    persist_path: str = ""  # empty means never written to disk


@dataclass(slots=True)
class AnnotationBox:
    """An ephemeral id mapped to a box in the captured image."""

    short_label: str
    element_id: str
    x: int
    y: int
    width: int
    height: int

    def as_pair(self) -> tuple[str, list[int]]:
        return self.short_label, [self.x, self.y, self.width, self.height]


@dataclass(slots=True)
class ScreenshotBundle:
    """An image bound to exactly one observation."""

    image_b64: str = ""
    media_type: str = "image/jpeg"
    observation_id: int = -1
    geometry: ViewportGeometry = field(default_factory=ViewportGeometry)
    annotations: list[AnnotationTarget] = field(default_factory=list)
    boxes: list[AnnotationBox] = field(default_factory=list)
    clip: dict[str, int] = field(default_factory=dict)
    masked_elements: int = 0
    masked_scopes: int = 0
    byte_size: int = 0

    def annotation_map(self) -> dict[str, list[int]]:
        """Compact id -> box map for the vision prompt."""
        return dict(box.as_pair() for box in self.boxes)

    @property
    def usable(self) -> bool:
        return bool(self.image_b64) and self.observation_id >= 0

    def matches(self, observation_id: int) -> bool:
        return self.usable and self.observation_id == observation_id

    def __repr__(self) -> str:  # never dump image bytes into a log
        return (
            f"ScreenshotBundle(observation_id={self.observation_id}, "
            f"bytes={self.byte_size}, masked={self.masked_elements})"
        )


def should_use_vision(
    observation: RecoveryObservation,
    *,
    text_attempted: bool,
    progressed: bool,
    model_requested: bool = False,
) -> bool:
    """Deterministic trigger. Vision is second-line by construction."""
    if progressed:
        return False
    if not text_attempted:
        return False
    if model_requested:
        return True
    return has_visual_ambiguity(observation)


def has_visual_ambiguity(observation: RecoveryObservation) -> bool:
    """Signals that a screenshot could explain what the text cannot."""
    if observation.truncated:
        return True
    if observation.dialogs:
        return True
    if not observation.fields and not observation.actions:
        # Something is on screen the DOM probe could not represent.
        return True
    if observation.frame_errors:
        return True
    unlabelled = sum(1 for f in observation.fields if not f.label.strip())
    return unlabelled > 0


class VisionCapture:
    """Produces a redacted, bounded screenshot for one observation."""

    def __init__(self, page: Any, policy: VisionPolicy | None = None) -> None:
        self.page = page
        self.policy = policy or VisionPolicy()

    def capture(
        self,
        observation: RecoveryObservation,
        registry: ElementRegistry,
    ) -> ScreenshotBundle:
        if not self.policy.enabled:
            raise VisionUnavailable("vision is disabled by policy")
        if observation.observation_id < 0:
            raise VisionUnavailable("observation has no id; cannot bind image")

        scopes = self._scopes(registry)
        masked = 0
        masked_scopes = 0
        if self.policy.redact_secrets:
            masked, masked_scopes = self._mask_all_scopes(scopes)

        clip = self._clip(observation)

        try:
            raw = self._screenshot(clip)
        except VisionUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise VisionUnavailable(
                f"screenshot failed: {type(exc).__name__}"
            ) from exc
        finally:
            # Restore every scope, on success and on failure alike.
            if self.policy.redact_secrets:
                self._restore_all_scopes(scopes)

        if not raw:
            raise VisionUnavailable("screenshot returned no data")
        if len(raw) > self.policy.max_image_bytes:
            raise VisionUnavailable(
                f"screenshot is {len(raw)} bytes, over the "
                f"{self.policy.max_image_bytes} byte cap"
            )

        targets = registry.annotation_targets(observation.observation_id)
        boxes = self._boxes(targets, clip)

        return ScreenshotBundle(
            image_b64=base64.b64encode(raw).decode("ascii"),
            media_type="image/jpeg",
            observation_id=observation.observation_id,
            geometry=observation.viewport,
            annotations=targets,
            boxes=boxes,
            clip=dict(clip),
            masked_elements=masked,
            masked_scopes=masked_scopes,
            byte_size=len(raw),
        )

    # -- scopes -----------------------------------------------------------

    def _scopes(self, registry: ElementRegistry) -> list[Any]:
        """Every distinct observed scope, main frame first.

        Masking only the top document would leave a password or OTP field
        inside an accessible iframe visible in the capture, which is precisely
        what Stage 2.2 made observable.
        """
        scopes: list[Any] = [self.page]
        for element_id in registry.ids():
            ref = registry.get(element_id)
            if ref is None or ref.scope is None:
                continue
            if not any(scope is ref.scope for scope in scopes):
                scopes.append(ref.scope)
        return scopes

    def _mask_all_scopes(self, scopes: list[Any]) -> tuple[int, int]:
        masked = 0
        covered = 0
        for index, scope in enumerate(scopes):
            try:
                masked += int(scope.evaluate(MASK_SECRETS_JS) or 0)
                covered += 1
            except Exception:  # noqa: BLE001
                # A scope that cannot be masked may be hiding a secret field.
                # Restore what was already masked, then refuse the capture.
                self._restore_all_scopes(scopes[:index])
                raise VisionUnavailable(
                    f"could not mask scope {index}; screenshot suppressed"
                ) from None
        return masked, covered

    def _restore_all_scopes(self, scopes: list[Any]) -> None:
        for scope in scopes:
            try:
                scope.evaluate(RESTORE_SECRETS_JS)
            except Exception:  # noqa: BLE001
                continue

    # -- geometry ---------------------------------------------------------

    def _clip(self, observation: RecoveryObservation) -> dict[str, int]:
        """Bound the capture to the configured maximum.

        No image library is available, so resizing is not an option: the
        capture is CROPPED to the configured box instead of silently ignoring
        max_width. Crop origin is the viewport top-left, which is where the
        stuck form almost always is.
        """
        geometry = observation.viewport
        width = geometry.width or self.policy.max_width
        height = geometry.height or self.policy.max_height
        return {
            "x": 0,
            "y": 0,
            "width": max(1, min(int(width), int(self.policy.max_width))),
            "height": max(1, min(int(height), int(self.policy.max_height))),
        }

    def _boxes(
        self, targets: list[AnnotationTarget], clip: dict[str, int]
    ) -> list[AnnotationBox]:
        """Bounding boxes for annotation targets, in captured-image space.

        Each box is resolved in the target's OWN scope, so a frame element
        yields the frame's coordinates. A detached or unmeasurable element is
        skipped rather than guessed.
        """
        boxes: list[AnnotationBox] = []
        for target in targets[: self.policy.max_annotations]:
            if not target.resolvable:
                continue
            try:
                locator = target.scope.locator(target.selector)
                box = locator.bounding_box()
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(box, dict):
                continue
            try:
                x = int(box["x"]) - clip["x"]
                y = int(box["y"]) - clip["y"]
                width = int(box["width"])
                height = int(box["height"])
            except (KeyError, TypeError, ValueError):
                continue
            if width <= 0 or height <= 0:
                continue
            if x + width < 0 or y + height < 0:
                continue
            if x > clip["width"] or y > clip["height"]:
                continue  # outside the captured region
            boxes.append(
                AnnotationBox(
                    short_label=target.short_label,
                    element_id=target.element_id,
                    x=x, y=y, width=width, height=height,
                )
            )
        return boxes

    # -- capture ----------------------------------------------------------

    def _screenshot(self, clip: dict[str, int]) -> bytes:
        options: dict[str, Any] = {
            "type": "jpeg",
            "quality": int(self.policy.jpeg_quality),
            "full_page": bool(self.policy.full_page),
            "clip": dict(clip),
        }
        if self.policy.persist_path:
            options["path"] = self.policy.persist_path
        raw = self.page.screenshot(**options)
        return raw if isinstance(raw, (bytes, bytearray)) else b""


def secret_field_labels(observation: RecoveryObservation) -> list[str]:
    """Labels that must never be transcribed from an image."""
    return [
        item.label
        for item in observation.fields
        if item.kind == "password" or is_secret_label(item.label)
    ]
