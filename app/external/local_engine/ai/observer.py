"""Compact, redacted page observation. Spec sections 7-8.

Design constraints that shaped this module:

* Token budget. Never full HTML, never a full accessibility tree. Only
  unresolved/relevant state, with hard caps on fields, actions and options.
* Addressing. Every actionable element gets an ephemeral id (``field_1``,
  ``action_1``, ``option_1``). The registry maps that id back to a concrete
  target. A model never sees or supplies a CSS/XPath selector.
* Reuse. Fields come from ``FormEngine.extract_fields()``, which already tags
  DOM nodes with ``data-eaa-field`` keys and already handles frames, radio
  groups and validation association. The observer does not re-scrape fields.
* Redaction is applied at emit time, not at call sites, so a future change that
  adds a new payload path cannot accidentally bypass it.

The registry is deliberately kept as a separate object so the later Vision
stage can annotate a screenshot with the same ids (F1/A1) without re-observing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dataclass_field
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from ..action_words import is_session_exit
from ..models import DetectedField
from ..probe import deep_script, live_scopes
from ..utils import normalize_text, stable_hash
from .types import (
    AnnotationTarget,
    ObservedAction,
    ObservedField,
    ObservedOption,
    ProgressFingerprint,
    RecoveryObservation,
    ViewportGeometry,
)


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------

#: Field labels/names whose *value* must never leave the process.
_SECRET_LABEL_TOKENS: tuple[str, ...] = (
    "password", "passwort", "wachtwoord", "mot de passe", "contrasena",
    "senha", "haslo", "parola", "sifre",
    "token", "api key", "apikey", "secret", "cookie", "session",
    "csrf", "authorization", "bearer", "otp", "one-time", "einmalcode",
    "verification code", "security code", "pin",
)

#: Field kinds/labels whose value is personal but usually irrelevant to a DOM
#: recovery. Emitted as a shape summary unless the field carries an error.
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("<email>", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
    ("<phone>", re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")),
    ("<iban>", re.compile(r"(?<!\w)[A-Z]{2}\d{2}[A-Z0-9]{10,30}(?!\w)")),
)

#: Directly identifying address values. City and country are deliberately NOT
#: here: location recovery (autocomplete, "select a city from the list") needs
#: them, and they are far less identifying than a street line.
_ADDRESS_LABEL_TOKENS: tuple[str, ...] = (
    "street", "address line", "address 1", "address 2", "house number",
    "strasse", "stra\u00dfe", "hausnummer", "adresse", "adresszeile",
    "straat", "huisnummer", "adres", "rue", "adresse ligne",
    "via", "indirizzo", "calle", "direccion", "direcci\u00f3n",
    "rua", "endereco", "endere\u00e7o", "mahalle", "sokak", "cadde",
    "postal", "post code", "postcode", "postleitzahl",
    "code postal", "codigo postal", "c\u00f3digo postal",
    "posta kodu",
)

#: Short abbreviations that must match as whole tokens. "cap" is the Italian
#: postal code, but substring matching would flag "Capabilities"; "zip" would
#: flag "Zipline"; "plz" is safe either way but is kept here for consistency.
_ADDRESS_ABBREVIATIONS: frozenset[str] = frozenset({"cap", "zip", "plz", "pc"})


def is_address_label(label: str) -> bool:
    normalized = normalize_text(label)
    if any(token in normalized for token in _ADDRESS_LABEL_TOKENS):
        return True
    tokens = set(re.split(r"[^a-z0-9]+", normalized))
    return bool(tokens & _ADDRESS_ABBREVIATIONS)


#: Values that look like credentials regardless of what field they came from.
#: This is the belt-and-braces pass: even if a label is not recognised as
#: secret, a value shaped like a key never leaves.
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(?:bearer|basic)\s+[\w\-._~+/]{8,}"),
    re.compile(r"(?i)\b(?:sk|pk|api|key|tok)[-_][A-Za-z0-9\-_]{12,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWT
    re.compile(r"(?<![A-Za-z0-9])[A-Fa-f0-9]{32,}(?![A-Za-z0-9])"),  # hex secret
    re.compile(r"(?i)\b\w*(?:session|csrf|xsrf)\w*=[\w\-._~+/]{8,}"),
)

REDACTED = "<redacted>"


def is_secret_label(label: str) -> bool:
    normalized = normalize_text(label)
    return any(token in normalized for token in _SECRET_LABEL_TOKENS)


def scrub(value: str, *, limit: int = 120) -> str:
    """Final redaction pass applied to every string the observer emits."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    for pattern in _SECRET_VALUE_PATTERNS:
        text = pattern.sub(REDACTED, text)
    for placeholder, pattern in _PII_PATTERNS:
        text = pattern.sub(placeholder, text)
    if len(text) > limit:
        text = text[: limit - 1] + "\u2026"
    return text


def summarize_value(field: DetectedField) -> str:
    """A value *summary*, never the raw value for sensitive kinds."""
    if field.kind == "password" or is_secret_label(field.label):
        return REDACTED if field.value else ""
    raw = str(field.value or "").strip()
    if not raw:
        return ""
    if is_address_label(field.label):
        # A short street line or postcode is directly identifying and is
        # almost never needed to diagnose a DOM failure. Report presence and
        # shape only, even when the field carries an error.
        return f"<address set, {len(raw)} chars>"
    if field.kind == "file":
        return "<file selected>"
    # Options and short control values are safe and semantically useful.
    if field.kind in {"select", "combobox", "radio", "checkbox", "checkbox_group"}:
        return scrub(raw, limit=60)
    # Free text: report shape unless the field is actually in error, in which
    # case the concrete value matters for diagnosis.
    if not field.error and len(raw) > 24:
        return f"<{len(raw)} chars>"
    return scrub(raw, limit=80)


MAX_FACT_DEPTH = 3
MAX_FACT_ITEMS = 12
MAX_FACT_STRING = 60


def sanitize_known_facts(
    facts: dict[str, Any] | None,
    *,
    allowed_keys: list[str] | None = None,
) -> dict[str, Any]:
    """Recursively sanitise caller-supplied applicant facts.

    Defense in depth, not permission to send a whole profile: callers must
    still pass narrow, incident-relevant facts. Nested containers are walked
    because a flat check let ``{"auth": {"token": ...}}`` through untouched.

    The returned map is authoritative in both directions: it is what a model
    sees, AND what a cited fact key is validated against. A model can therefore
    never cite a fact the sanitizer removed.
    """
    source = dict(facts or {})
    if allowed_keys is not None:
        allow = {str(key) for key in allowed_keys}
        source = {k: v for k, v in source.items() if str(k) in allow}
    result = _sanitize_value(source, depth=0)
    return result if isinstance(result, dict) else {}


def _sanitize_value(value: Any, *, depth: int, key_hint: str = "") -> Any:
    if depth > MAX_FACT_DEPTH:
        return "<truncated>"

    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for raw_key, raw_value in list(value.items())[:MAX_FACT_ITEMS]:
            name = str(raw_key)
            # Secret and address keys are filtered at EVERY nesting level.
            if is_secret_label(name):
                continue
            if is_address_label(name):
                continue
            out[name] = _sanitize_value(raw_value, depth=depth + 1, key_hint=name)
        return out

    if isinstance(value, (list, tuple, set)):
        return [
            _sanitize_value(item, depth=depth + 1, key_hint=key_hint)
            for item in list(value)[:MAX_FACT_ITEMS]
        ]

    if isinstance(value, str):
        if is_address_label(key_hint):
            return "<address redacted>"
        return scrub(value, limit=MAX_FACT_STRING)

    # Whitelist scalars. bool is checked before int because bool is a subclass
    # of int and must keep its own type for canonical value resolution.
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    return f"<{type(value).__name__}>"


# --------------------------------------------------------------------------
# Control classification
# --------------------------------------------------------------------------

_FINAL_SUBMIT_RX = re.compile(
    r"\bsubmit(?: application)?\b|\bsend application\b|\bfinish\b"
    r"|^send$|^send now$|^gönder$|^gonder$|başvuruyu gönder"
    r"|bewerbung (?:absenden|einreichen|senden|abschicken)|^absenden$|^einreichen$"
    r"|invia candidatura|envoyer (?:ma |votre )?candidature"
    r"|sollicitatie (?:versturen|verzenden)|enviar (?:solicitud|candidatura)"
    r"|wy(?:s|\u015b)lij aplikacj",
    re.I,
)

_SECURITY_RX = re.compile(
    r"captcha|recaptcha|hcaptcha|verify (?:you|your identity)|human verification"
    r"|two[- ]factor|2fa|mfa|authenticator|one[- ]time (?:code|password)"
    r"|verification code|security check|sicherheitsabfrage|best\u00e4tigungscode",
    re.I,
)

_ACCOUNT_RX = re.compile(
    r"\b(?:sign in|log ?in|sign up|register|create account|password|passwort"
    r"|anmelden|registrieren|inloggen|connexion|iniciar sesi\u00f3n)\b",
    re.I,
)


def classify_control(text: str) -> tuple[bool, bool, bool]:
    """Return (final_submit, security_sensitive, account_sensitive)."""
    raw = str(text or "")
    # SIGN OUT IS ACCOUNT MACHINERY TOO, AND THE EXECUTOR MUST REFUSE IT.
    #
    # _ACCOUNT_RX knew "sign in" and not "sign out", so Supermicro's
    # SuccessFactors header link reached the model as an ordinary action; the
    # click ended the session and the run restarted the form from step 1.
    # One vocabulary owns this: action_words.SESSION_EXIT_WORDS.
    return (
        bool(_FINAL_SUBMIT_RX.search(raw)),
        bool(_SECURITY_RX.search(raw)),
        bool(_ACCOUNT_RX.search(raw)) or is_session_exit(raw),
    )


# --------------------------------------------------------------------------
# URL / fingerprint normalisation
# --------------------------------------------------------------------------

_UUID_RX = re.compile(
    r"(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_LONG_HEX_RX = re.compile(r"(?i)^[0-9a-f]{12,}$")
_MIXED_ID_RX = re.compile(r"(?i)^(?=.*\d)[a-z0-9_-]{10,}$")


def normalize_url_path(url: str) -> str:
    """Path with volatile identifiers collapsed and the query dropped entirely.

    Job ids, requisition ids, uuids and tracking parameters are exactly the
    values that must not make two structurally identical failures look
    different (spec check 24).
    """
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return ""
    segments: list[str] = []
    for segment in parts.path.split("/"):
        if not segment:
            continue
        if segment.isdigit() or _UUID_RX.match(segment) or _LONG_HEX_RX.match(segment):
            segments.append("{id}")
        elif _MIXED_ID_RX.match(segment) and not segment.replace("-", "").isalpha():
            segments.append("{id}")
        else:
            segments.append(segment.casefold())
    return "/" + "/".join(segments)


def normalize_message(value: str) -> str:
    """Normalise a validation message: digits collapse, case folds."""
    return re.sub(r"\d+", "N", normalize_text(value))


# --------------------------------------------------------------------------
# Element registry
# --------------------------------------------------------------------------


@dataclass(slots=True)
class ElementRef:
    """Binding between an ephemeral id and a concrete page target.

    ``field_key`` is FormEngine's ``data-eaa-field`` key, so the executor can
    resolve a field through the existing engine rather than building its own
    locator. ``selector`` is retained for the future Vision stage, which needs
    to compute bounding boxes for annotation.
    """

    element_id: str
    kind: str
    label: str = ""
    field_key: str = ""
    selector: str = ""
    detected: DetectedField | None = None
    action_index: int = -1
    #: Index into the observation's scope list. 0 is the main frame.
    frame: int = 0
    #: The ACTUAL Page/Frame object this element was observed in. Internal
    #: only: never serialised, never model-visible, never reconstructed from
    #: model input. The executor resolves selectors against this object, so an
    #: element found in a frame is acted on in that frame rather than against
    #: an identical selector in the top document.
    scope: Any = None
    #: For option refs: the owning field's ephemeral id and the EXACT original
    #: option string. The model only ever sees a scrubbed label.
    parent_field_id: str = ""
    exact_value: str = ""
    final_submit: bool = False
    security_sensitive: bool = False
    account_sensitive: bool = False
    enabled: bool = True
    options: list[str] = dataclass_field(default_factory=list)

    @property
    def is_restricted(self) -> bool:
        """True when automated/visual targeting must be refused or gated."""
        return self.final_submit or self.security_sensitive or self.account_sensitive


class ElementRegistry:
    """Ephemeral id -> ElementRef for exactly one observation cycle.

    A registry is invalidated whenever the page is re-observed, so a model
    cannot replay a stale id against a changed DOM.
    """

    def __init__(self) -> None:
        self._refs: dict[str, ElementRef] = {}
        self._counters: dict[str, int] = {}
        self.generation = 0

    def reset(self) -> None:
        self._refs.clear()
        self._counters.clear()
        self.generation += 1

    def next_id(self, prefix: str) -> str:
        index = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = index
        return f"{prefix}_{index}"

    def add(self, ref: ElementRef) -> ElementRef:
        self._refs[ref.element_id] = ref
        return ref

    def get(self, element_id: str) -> ElementRef | None:
        return self._refs.get(str(element_id or ""))

    def __contains__(self, element_id: object) -> bool:
        return str(element_id) in self._refs

    def __len__(self) -> int:
        return len(self._refs)

    def ids(self) -> list[str]:
        return list(self._refs)

    def annotation_targets(self, observation_id: int = -1) -> list[AnnotationTarget]:
        """Typed descriptors for future screenshot annotation.

        Carries the observed scope so Vision can compute a bounding box inside
        the correct frame, and the observation id so a stale registry is
        detectable before anything is drawn.
        """
        targets: list[AnnotationTarget] = []
        for element_id, ref in self._refs.items():
            if not ref.selector or ref.kind == "option":
                continue
            prefix, _, index = element_id.partition("_")
            targets.append(
                AnnotationTarget(
                    short_label=f"{prefix[0].upper()}{index}",
                    element_id=element_id,
                    observation_id=(
                        observation_id if observation_id >= 0 else self.generation
                    ),
                    selector=ref.selector,
                    frame=ref.frame,
                    scope=ref.scope,
                )
            )
        return targets

    def drop(self, element_id: str) -> None:
        """Remove a ref so a trimmed element cannot be addressed."""
        self._refs.pop(str(element_id), None)


# --------------------------------------------------------------------------
# Page access protocols
# --------------------------------------------------------------------------


@runtime_checkable
class PageLike(Protocol):
    url: str

    def title(self) -> str: ...

    def is_closed(self) -> bool: ...

    def evaluate(self, script: str) -> Any: ...


@runtime_checkable
class FieldSource(Protocol):
    def extract_fields(self) -> list[DetectedField]: ...


#: One bounded DOM read for everything FormEngine does not already provide.
#: Caps are applied inside the script so an enormous page cannot produce an
#: enormous payload before Python ever sees it.
PAGE_PROBE_JS = deep_script(r"""
() => {
  const E = window.__EAA;
  const clean = E.clean;
  const ACTION_CAP = 40, MSG_CAP = 12, DIALOG_CAP = 4;
  // AN OPEN MODAL IS THE PAGE. Its actions are the only ones a click can
  // reach and its words are what the applicant is reading. It used to
  // arrive as a 160-character footnote under the advert's own buttons, and
  // the supervisor answered click_apply for the button behind it.
  const S = E.surface();

  // Every scan below reads the COMPOSED tree. A page whose buttons live in
  // shadow roots used to reach the model as a page with no buttons -- and a
  // page whose form lives in shadow roots reached it as a landing page, which
  // is exactly how "click_apply" came back for a form that was already open.
  const actions = [];
  const seen = new Set();
  for (const node of E.deepQueryAll(
    'button, a[href], input[type=submit], input[type=button], [role=button], [onclick], [tabindex="0"], [class*="button" i], [class*="btn" i], [class*="cta" i], [data-testid*="apply" i]'
  )) {
    if (actions.length >= ACTION_CAP) break;
    if (!E.live(node, 0, 0, S)) continue;
    const text = E.actionText(node);
    if (!text || text.length > 80) continue;
    // Deduplicate by node identity, never by visible text. Two distinct
    // "Continue" buttons in different containers are two real targets, and
    // dropping one can remove the only actionable control.
    if (seen.has(node)) continue;
    // SITE FURNITURE IS NOT A STEP. Header/footer links (Jobs, FAQs, AGB,
    // Impressum) filled the agent's 20 slots before Absenden was listed.
    if (!S && node.closest?.('nav, header, footer, [role=navigation], [role=banner], [role=contentinfo]')) continue;
    // A WRAPPER HOLDING REAL BUTTONS IS NOT ONE. Red Bull's card toolbar is a
    // [tabindex] box around Bearbeiten + Löschen; listed as "Bearbeiten
    // Löschen" it was a target whose click lands between the two.
    if (!node.matches('button, a[href], input')
        && E.deepQueryAll('button, a[href], [role=button]').some(inner => inner !== node && E.containsDeep(node, inner))) continue;
    // ONE BUTTON, ONE ENTRY. A web component's host, its shadow <button> and
    // the wrapper role=button are one control; listed three times each, Red
    // Bull's Bearbeiten/Löschen pairs filled the 40-action cap before the
    // form's own buttons were reached.
    if ([...seen].some(other => E.actionText(other) === text
        && (E.containsDeep(other, node) || E.containsDeep(node, other)))) continue;
    seen.add(node);
    let selector = '';
    const existing = node.getAttribute('data-eaa-action');
    if (existing) { selector = `[data-eaa-action="${existing}"]`; }
    else {
      const id = 'a' + actions.length + '_' + Math.random().toString(36).slice(2, 8);
      node.setAttribute('data-eaa-action', id);
      selector = `[data-eaa-action="${id}"]`;
    }
    // WHICH CARD THE BUTTON BELONGS TO: the nearest wrapper that says more
    // than the button ("B.Sc. in Computer Engineering ... Anadolu").
    let context = '';
    const up = n => n.parentElement || ((n.getRootNode && n.getRootNode().host) || null);
    for (let box = up(node), d = 0; box && d < 7 && !context; d += 1, box = up(box)) {
      let said = clean(box.innerText);
      if (said.length >= 600) break;
      // Other buttons' words are furniture, not a card's name.
      for (const inner of E.deepQueryWithin(box, 'button, a[href], [role=button]')) {
        const word = E.actionText(inner);
        if (word) said = said.split(word).join(' ');
      }
      said = clean(said);
      if (said.length >= 8) context = said.slice(0, 70);
    }
    actions.push({
      text,
      context,
      role: node.tagName.toLowerCase() === 'a' ? 'link' : 'button',
      enabled: E.enabled(node),
      selector,
    });
  }

  // THE PAGE'S OWN WARNINGS, WITH WHAT THEY ARE ABOUT. Red Bull draws
  // "Es fehlen Informationen. Klicke auf Bearbeiten" under three CV-parsed
  // cards and "Message cannot be longer than 1000 characters." under the
  // letter, in ValidationMessage_* boxes: neither error nor invalid, so the
  // agent saw no warning at all and answered manual_required. A warning is
  // also read by its words, and carries the card/question it sits under so
  // the agent knows WHICH "Bearbeiten" to press.
  const messages = [];
  const WARN_RX = /\b(required|missing|invalid|cannot|must|not allowed|too long|longer than|at most|maximum|please (?:enter|select|fill|complete|correct)|fehlen|fehlt|erforderlich|ungültig|darf nicht|muss|bitte (?:geben|wählen|füllen)|obligatoire|invalide|requis|obbligatorio|non valido|obligatorio|inválido|verplicht|ongeldig|wymagane|nieprawidłow|zorunlu|geçersiz)\b/i;
  const ownerOf = node => {
    let box = node.parentElement;
    for (let d = 0; box && d < 5; d += 1, box = box.parentElement) {
      const t = clean(box.innerText);
      if (t.length > clean(node.innerText).length + 3) {
        const head = t.replace(clean(node.innerText), '').trim().slice(0, 70);
        if (head) return head;
      }
    }
    return '';
  };
  const pushMessage = node => {
    if (messages.length >= MSG_CAP) return;
    if (!E.live(node, 0, 0, S)) return;
    const text = clean(node.innerText);
    if (!text || text.length > 200) return;
    const owner = ownerOf(node);
    const entry = owner ? `${text} [under: ${owner}]` : text;
    if (!messages.includes(entry)) messages.push(entry);
  };
  for (const node of E.deepQueryAll(
    '[role="alert"], [aria-live="assertive"], [class*="error" i], [class*="invalid" i], '
    + '[class*="validation" i], [class*="warning" i], [class*="feedback" i], [class*="danger" i]'
  )) {
    if (node.childElementCount > 4) continue;
    if (!WARN_RX.test(clean(node.innerText)) && !node.matches('[role="alert"],[class*="error" i]')) continue;
    pushMessage(node);
  }

  const dialogs = [];
  if (S) {
    dialogs.push('[modal; the page behind it is inert] '
      + clean(E.deepText(1600, S)).slice(0, 700));
  }
  for (const node of E.deepQueryAll(
    '[role="dialog"], [role="alertdialog"], dialog[open], [aria-modal="true"]'
  )) {
    if (dialogs.length >= DIALOG_CAP) break;
    if (!E.live(node, 0, 0, S)) continue;
    if (S && (E.containsDeep(S, node) || E.containsDeep(node, S))) continue;
    const text = clean(node.innerText).slice(0, 160);
    if (text) dialogs.push(text);
  }

  return {
    actions, messages, dialogs,
    title: clean(document.title),
    viewport: {
      width: Math.round(window.innerWidth || 0),
      height: Math.round(window.innerHeight || 0),
    },
  };
}
""")


# --------------------------------------------------------------------------
# Observer
# --------------------------------------------------------------------------


@dataclass(slots=True)
class ObserverLimits:
    max_fields: int = 24
    max_actions: int = 20
    max_options: int = 12
    max_messages: int = 8
    max_dialogs: int = 3
    max_events: int = 10
    max_frames: int = 6
    max_input_chars: int = 16_000


class PageObserver:
    """Builds a compact RecoveryObservation from a live page."""

    def __init__(
        self,
        page: PageLike,
        *,
        form: FieldSource | None = None,
        limits: ObserverLimits | None = None,
    ) -> None:
        self.page = page
        self.form = form
        self.limits = limits or ObserverLimits()
        self.registry = ElementRegistry()

    # -- probe ------------------------------------------------------------

    def _scopes(self) -> list[Any]:
        """Main frame first, then every additional accessible frame.

        FormEngine picks a single winning scope for fields; the observer must
        not, because an action or error can live in a different frame from the
        form itself.
        """
        if not getattr(self.page, "frames", None):
            return [self.page]
        # A frame behind an open modal is as unreachable as its buttons.
        return live_scopes(self.page)[: self.limits.max_frames]

    def _probe(self) -> tuple[dict[str, Any], list[str]]:
        """Probe every accessible scope and merge, tagging each hit's frame.

        A cross-origin or detached frame raises on evaluate. That is recorded
        and skipped rather than aborting the observation, so one inaccessible
        third-party iframe cannot blind the whole recovery layer.
        """
        merged: dict[str, Any] = {
            "actions": [], "messages": [], "dialogs": [], "title": "",
            "viewport": {},
        }
        errors: list[str] = []

        for index, scope in enumerate(self._scopes()):
            try:
                raw = scope.evaluate(PAGE_PROBE_JS)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"frame{index}:{type(exc).__name__}")
                continue
            if not isinstance(raw, dict):
                errors.append(f"frame{index}:bad_payload")
                continue
            for entry in list(raw.get("actions") or []):
                if isinstance(entry, dict):
                    entry = dict(entry)
                    entry["frame"] = index
                    entry["scope"] = scope
                    merged["actions"].append(entry)
            for message in list(raw.get("messages") or []):
                if message not in merged["messages"]:
                    merged["messages"].append(message)
            for dialog in list(raw.get("dialogs") or []):
                if dialog not in merged["dialogs"]:
                    merged["dialogs"].append(dialog)
            if index == 0:
                merged["title"] = str(raw.get("title") or "")
                viewport = raw.get("viewport")
                if isinstance(viewport, dict):
                    merged["viewport"] = viewport
        return merged, errors

    def _form_scope(self) -> Any:
        """The scope FormEngine actually read fields from.

        FormEngine picks one winning Page/Frame in ``extract_fields`` and
        addresses fields there. Resolving a field selector anywhere else is
        wrong whenever the form lives in an iframe.
        """
        scope = getattr(self.form, "scope", None)
        return scope if scope is not None else self.page

    def _fields(self) -> list[DetectedField]:
        if self.form is None:
            return []
        try:
            return list(self.form.extract_fields())
        except Exception:  # noqa: BLE001
            return []

    # -- build ------------------------------------------------------------

    def observe(
        self,
        *,
        ats: str = "",
        stage: str = "",
        result_code: str = "",
        failure_message: str = "",
        recent_events: list[str] | None = None,
        profile_facts: dict[str, Any] | None = None,
        unresolved_only: bool = True,
    ) -> RecoveryObservation:
        """Build one observation and rebind the ephemeral id registry."""
        self.registry.reset()
        observation_id = self.registry.generation

        if getattr(self.page, "is_closed", None) and self.page.is_closed():
            return RecoveryObservation(
                observation_id=observation_id,
                result_code=result_code or "page_closed",
                failure_message="page is closed",
            )

        url = str(getattr(self.page, "url", "") or "")
        probe, frame_errors = self._probe()

        try:
            title = str(self.page.title() or "")
        except Exception:  # noqa: BLE001
            title = str(probe.get("title") or "")

        observation = RecoveryObservation(
            observation_id=observation_id,
            host=urlsplit(url).netloc.casefold(),
            ats=ats,
            stage=stage,
            url_path=normalize_url_path(url),
            page_title=scrub(title, limit=90),
            result_code=result_code,
            failure_message=scrub(failure_message, limit=180),
        )

        observation.fields = self._observe_fields(unresolved_only=unresolved_only)
        observation.actions = self._observe_actions(probe)
        observation.validation_messages = [
            scrub(m, limit=160)
            for m in list(probe.get("messages") or [])[: self.limits.max_messages]
        ]
        observation.dialogs = [
            # The open modal IS the page, so it keeps its words.
            scrub(d, limit=700 if str(d).startswith("[modal") else 160)
            for d in list(probe.get("dialogs") or [])[: self.limits.max_dialogs]
        ]
        observation.recent_events = [
            scrub(e, limit=100)
            for e in list(recent_events or [])[-self.limits.max_events :]
        ]
        observation.profile_facts = self._safe_facts(profile_facts)
        observation.frame_errors = frame_errors
        viewport = dict(probe.get("viewport") or {})
        observation.viewport = ViewportGeometry(
            width=int(viewport.get("width") or 0),
            height=int(viewport.get("height") or 0),
            observation_id=observation_id,
        )
        observation.fingerprint = self.fingerprint(observation)

        self._enforce_input_budget(observation)
        return observation

    def _observe_fields(self, *, unresolved_only: bool) -> list[ObservedField]:
        detected = self._fields()
        selected: list[DetectedField] = []
        for item in detected:
            if item.kind == "password":
                # A password field is reported as present but never valued,
                # and it is never an AI fill target.
                selected.append(item)
                continue
            # Genuinely satisfied means answered AND valid AND no error. The
            # previous check omitted answered-but-invalid fields with no inline
            # error text, which is exactly the DB_BAD_ANSWER shape - the field
            # the recovery layer most needs to see.
            if (
                unresolved_only
                and item.answered
                and item.valid
                and not item.error
            ):
                continue
            selected.append(item)

        observed: list[ObservedField] = []
        for item in selected[: self.limits.max_fields]:
            element_id = self.registry.next_id("field")
            truncated = len(item.options) > self.limits.max_options

            ref = ElementRef(
                element_id=element_id,
                kind="field",
                label=scrub(item.label, limit=90),
                field_key=item.key,
                selector=f'[data-eaa-field="{item.key}"]' if item.key else "",
                detected=item,
                enabled=True,
                options=list(item.options),
                scope=self._form_scope(),
            )
            _, security, account = classify_control(
                f"{item.label} {item.context_text}"
            )
            ref.security_sensitive = security or item.kind == "password"
            ref.account_sensitive = account or item.kind == "password"
            self.registry.add(ref)

            # Each option gets its own ephemeral id bound to this field and to
            # the EXACT original string. The model sees only a scrubbed,
            # possibly truncated label, so comparing model text against the
            # real option would break on long or redacted options.
            options: list[ObservedOption] = []
            for original in item.options[: self.limits.max_options]:
                option_id = self.registry.next_id("option")
                self.registry.add(
                    ElementRef(
                        element_id=option_id,
                        kind="option",
                        label=scrub(original, limit=60),
                        parent_field_id=element_id,
                        exact_value=str(original),
                        field_key=item.key,
                        detected=item,
                    )
                )
                options.append(
                    ObservedOption(option_id=option_id, text=scrub(original, limit=60))
                )

            observed.append(
                ObservedField(
                    element_id=element_id,
                    label=scrub(item.label, limit=90),
                    normalized_label=normalize_text(item.label)[:90],
                    kind=item.kind,
                    required=bool(item.required),
                    visible=True,
                    value_summary=summarize_value(item),
                    options=options,
                    options_truncated=truncated,
                    validation_error=scrub(item.error, limit=140),
                    field_key=item.key,
                    accepted=bool(item.answered),
                    valid=bool(item.valid),
                )
            )
        return observed

    def _observe_actions(self, probe: dict[str, Any]) -> list[ObservedAction]:
        observed: list[ObservedAction] = []
        raw_actions = list(probe.get("actions") or [])
        for index, entry in enumerate(raw_actions[: self.limits.max_actions]):
            if not isinstance(entry, dict):
                continue
            text = scrub(str(entry.get("text") or ""), limit=80)
            if not text:
                continue
            element_id = self.registry.next_id("action")
            final_submit, security, account = classify_control(text)
            ref = ElementRef(
                element_id=element_id,
                kind="action",
                label=text,
                selector=str(entry.get("selector") or ""),
                action_index=index,
                frame=int(entry.get("frame") or 0),
                scope=entry.get("scope") or self.page,
                enabled=bool(entry.get("enabled", True)),
                final_submit=final_submit,
                security_sensitive=security,
                account_sensitive=account,
            )
            self.registry.add(ref)
            observed.append(
                ObservedAction(
                    element_id=element_id,
                    role=str(entry.get("role") or "button"),
                    text=text,
                    context=scrub(str(entry.get("context") or ""), limit=70),
                    enabled=ref.enabled,
                    frame=ref.frame,
                    restricted=(
                        "security" if ref.security_sensitive
                        else "final_submit" if ref.final_submit
                        else "account" if ref.account_sensitive
                        else ""
                    ),
                )
            )
        return observed

    MAX_FACT_DEPTH = MAX_FACT_DEPTH
    MAX_FACT_ITEMS = MAX_FACT_ITEMS

    @staticmethod
    def _safe_facts(facts: dict[str, Any] | None) -> dict[str, Any]:
        return sanitize_known_facts(facts)

    def _enforce_input_budget(self, observation: RecoveryObservation) -> None:
        """Make ``max_input_chars`` a hard postcondition, not a hint.

        Trimming runs least-diagnostic first and every removal also drops the
        matching registry ref, so the model can never address an element that
        is no longer in the payload it was given. If even a minimal payload
        will not fit, a small explicit truncated form is emitted rather than
        silently exceeding the cap.
        """
        import json

        limit = self.limits.max_input_chars

        def size() -> int:
            return len(json.dumps(observation.to_payload(), ensure_ascii=False))

        def mark() -> None:
            observation.truncated = True

        if size() <= limit:
            return

        # 1. recent events
        while observation.recent_events and size() > limit:
            observation.recent_events.pop(0)
            mark()

        # 2. dialogs
        while observation.dialogs and size() > limit:
            observation.dialogs.pop()
            mark()

        # 3. profile facts
        while observation.profile_facts and size() > limit:
            observation.profile_facts.pop(next(iter(observation.profile_facts)))
            mark()

        # 4. validation messages, keeping the first (usually the primary error)
        while len(observation.validation_messages) > 1 and size() > limit:
            observation.validation_messages.pop()
            mark()

        # 5. actions down to one
        while len(observation.actions) > 1 and size() > limit:
            dropped = observation.actions.pop()
            self.registry.drop(dropped.element_id)
            mark()

        # 6. option lists, longest field first
        while size() > limit and any(f.options for f in observation.fields):
            target = max(observation.fields, key=lambda f: len(f.options))
            if not target.options:
                break
            dropped_option = target.options.pop()
            self.registry.drop(dropped_option.option_id)
            target.options_truncated = True
            mark()

        # 7. fields, preserving the primary offending field where possible
        primary = self._primary_field_id(observation)
        while len(observation.fields) > 1 and size() > limit:
            index = next(
                (
                    i
                    for i in range(len(observation.fields) - 1, -1, -1)
                    if observation.fields[i].element_id != primary
                ),
                None,
            )
            if index is None:
                break
            dropped_field = observation.fields.pop(index)
            self.registry.drop(dropped_field.element_id)
            for option in dropped_field.options:
                self.registry.drop(option.option_id)
            mark()

        if size() <= limit:
            return

        # 8. last resort: a minimal, explicitly-flagged representation.
        for remaining in list(observation.fields):
            for option in remaining.options:
                self.registry.drop(option.option_id)
            remaining.options = []
            remaining.value_summary = ""
            remaining.label = remaining.label[:40]
            remaining.normalized_label = remaining.normalized_label[:40]
            remaining.validation_error = remaining.validation_error[:60]
        observation.failure_message = observation.failure_message[:80]
        observation.page_title = ""
        mark()

        if size() > limit:
            for dropped_field in observation.fields:
                self.registry.drop(dropped_field.element_id)
            for dropped_action in observation.actions:
                self.registry.drop(dropped_action.element_id)
            observation.fields = []
            observation.actions = []
            observation.validation_messages = []
            observation.result_code = "observation_truncated_hard"

    @staticmethod
    def _primary_field_id(observation: RecoveryObservation) -> str:
        """The field most worth keeping: errored first, then required."""
        for item in observation.fields:
            if item.validation_error:
                return item.element_id
        for item in observation.fields:
            if item.required and not item.accepted:
                return item.element_id
        return observation.fields[0].element_id if observation.fields else ""

    # -- fingerprint ------------------------------------------------------

    def fingerprint(self, observation: RecoveryObservation) -> ProgressFingerprint:
        """Structural fingerprint: meaningful UI state, not volatile noise.

        Body text is deliberately *not* an input. Timestamps, counters and
        rotating marketing copy change body text on every poll and would make
        every observation look like progress.
        """
        field_signature = stable_hash(
            *[
                f"{f.normalized_label}|{f.kind}|{int(f.required)}|"
                f"{int(bool(f.validation_error))}"
                for f in observation.fields
            ]
        )
        # Acceptance state is tracked separately from field shape. A wrong
        # answer and its correction can share label, kind and error shape while
        # differing in whether the control actually accepted the value - the
        # DB_BAD_ANSWER and autocomplete cases. The value itself is hashed
        # locally and never sent, so this adds no payload and leaks nothing.
        state_signature = stable_hash(
            *[
                f"{f.element_id}|{int(f.accepted)}|{int(f.valid)}|"
                f"{self._value_digest(f)}|{self._acceptance_token(f.field_key, f.kind)}"
                for f in observation.fields
            ]
        )
        action_signature = stable_hash(
            *sorted(normalize_text(a.text) + f"|{int(a.enabled)}" for a in observation.actions)
        )
        error_signature = stable_hash(
            *sorted(normalize_message(m) for m in observation.validation_messages)
        )
        return ProgressFingerprint(
            url_path=observation.url_path,
            title=normalize_text(observation.page_title),
            body_hash=stable_hash(field_signature, action_signature),
            field_count=len(observation.fields),
            unanswered_required=sum(
                1
                for f in observation.fields
                # A required field holding a non-empty but rejected value is
                # still unresolved. Counting by "has a value summary" made a
                # DB_BAD_ANSWER field look satisfied.
                if f.required and (not f.accepted or not f.valid)
            ),
            error_signature=error_signature,
            state_signature=state_signature,
        )

    #: Option-like controls where typed text and a committed selection can be
    #: textually identical. Only these are probed, so the cost stays bounded.
    ACCEPTANCE_PROBE_KINDS = frozenset({"combobox", "select"})

    ACCEPTANCE_PROBE_JS = """
    el => {
      const a = n => el.getAttribute(n) || '';
      return [
        a('aria-activedescendant'),
        a('aria-expanded'),
        a('data-value'),
        a('aria-valuetext'),
        a('aria-selected'),
        el.selectedIndex === undefined ? '' : String(el.selectedIndex),
      ].join('|');
    }
    """

    def _acceptance_token(self, key: str, kind: str) -> str:
        """Privacy-safe commit evidence read directly from the DOM.

        FormEngine resolves a combobox value through aria-valuetext ->
        data-value -> node.value, so typed text and a committed suggestion can
        produce the same string with the same validity. The attributes below
        are the DOM's own record of whether a selection was actually committed.
        Read-only, hashed, never transmitted, and never fabricated: any failure
        yields an empty token meaning "unknown" rather than a false "committed".
        """
        if kind not in self.ACCEPTANCE_PROBE_KINDS or not key:
            return ""
        locator = getattr(self.form, "field_locator", None)
        if locator is None:
            return ""
        try:
            raw = locator(key).evaluate(self.ACCEPTANCE_PROBE_JS)
        except Exception:  # noqa: BLE001 - unknown, never assumed accepted
            return ""
        if not isinstance(raw, str) or not raw.strip("|"):
            return ""
        return stable_hash(raw, length=8)

    def _value_digest(self, field: ObservedField) -> str:
        """Local-only digest of the current value of an option-like control.

        Never transmitted. Lets the fingerprint distinguish "Istanbul typed"
        from "Istanbul selected from the suggestion list" when the visible
        summary is identical.
        """
        ref = self.registry.get(field.element_id)
        detected = ref.detected if ref is not None else None
        if detected is None:
            return ""
        return stable_hash(normalize_text(str(detected.value or "")), length=8)
