"""Data-driven language / intent knowledge layer. Spec section 15.

This is the module that turns a verified AI recovery into permanently free
behaviour. Once a rule exists, the equivalent question in that language is
resolved here with zero model calls.

Matching is token-set based on word boundaries, never naive substring
containment. Substring matching is what produced the earlier Italian/multilingual
mismatches: normalized ``"no"`` is a substring of ``"nome"``, ``"anni"`` of
``"scansionanni"``, and so on. Every comparison below operates on whole
normalized tokens.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..utils import canonical_key, normalize_text, options_signature
from .memory import AIRepairMemory
from .types import RuleStatus


RULE_QUESTION_INTENT = "QUESTION_INTENT_ALIAS"
RULE_OPTION = "OPTION_ALIAS"
RULE_VALIDATION = "VALIDATION_ALIAS"
RULE_FIELD = "FIELD_ALIAS"
RULE_ATS_STAGE = "ATS_STAGE_ALIAS"

#: Tokens carrying no discriminative meaning. Excluded from rule bodies so a
#: rule cannot match everything by consisting only of stopwords.
_STOPWORDS: frozenset[str] = frozenset(
    {
        # en
        "the", "a", "an", "of", "for", "to", "do", "you", "your", "have", "has",
        "with", "in", "on", "at", "is", "are", "and", "or", "please", "how",
        "what", "which", "many", "much", "any",
        # de
        "der", "die", "das", "sie", "ihre", "ihr", "haben", "mit", "und",
        "wie", "viele", "bitte", "fur", "im", "in", "den", "dem",
        # nl
        "de", "het", "een", "u", "uw", "je", "jouw", "hoeveel", "heeft",
        "hebt", "met", "en", "om", "te",
        # fr
        "le", "la", "les", "un", "une", "des", "vous", "votre", "avez",
        "combien", "avec", "et", "pour", "de", "du",
        # it
        "il", "lo", "gli", "una", "tuo", "sua", "hai", "quanti", "quante",
        "con", "e", "per", "di", "del", "della",
        # es / pt
        "el", "los", "las", "su", "tu", "tiene", "cuantos", "cuantas",
        "con", "y", "para", "do", "da", "dos", "das", "quantos", "quantas",
    }
)

#: A rule must carry at least this many discriminative tokens. Prevents a
#: one-word rule from hijacking unrelated questions.
MIN_RULE_TOKENS = 2

#: Longest permitted stored regex, if a rule ever uses one.
MAX_PATTERN_LENGTH = 200


def tokens_of(value: str) -> list[str]:
    """Normalized whole-word tokens."""
    normalized = normalize_text(value)
    return [token for token in re.split(r"[^a-z0-9+.#]+", normalized) if token]


def content_tokens(value: str) -> list[str]:
    return [token for token in tokens_of(value) if token not in _STOPWORDS]


def contains_token(haystack: str, token: str) -> bool:
    """Whole-token containment. Never a substring match."""
    return token in set(tokens_of(haystack))


@dataclass(slots=True)
class IntentMatch:
    knowledge_id: str
    canonical_intent: str
    locale: str = ""
    entity: str = ""
    confidence: float = 0.0
    option_map: dict[str, str] = field(default_factory=dict)


class KnowledgeStore:
    """Read/write access to verified knowledge rules.

    Lookups are cached per instance because ``AnswerEngine.answer`` is called
    once per field and the rule set changes only at learning time.
    """

    def __init__(self, memory: AIRepairMemory) -> None:
        self.memory = memory
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    def _rules(self, rule_type: str) -> list[dict[str, Any]]:
        cached = self._cache.get(rule_type)
        if cached is not None:
            return cached
        rows: list[dict[str, Any]] = []
        for row in self.memory.list_knowledge_rules(
            rule_type, status=RuleStatus.VERIFIED
        ):
            try:
                import json

                rows.append(
                    {
                        "knowledge_id": str(row["knowledge_id"]),
                        "locale": str(row["locale"] or ""),
                        "host_scope": str(row["host_scope"] or ""),
                        "ats_scope": str(row["ats_scope"] or ""),
                        "canonical_intent": str(row["canonical_intent"] or ""),
                        "tokens": list(
                            json.loads(row["normalized_tokens_json"] or "[]")
                        ),
                        "option_map": dict(
                            json.loads(row["option_map_json"] or "{}")
                        ),
                        "entity_slot": str(row["entity_slot"] or ""),
                        "confidence": float(row["confidence"] or 0.0),
                    }
                )
            except (ValueError, TypeError, KeyError):
                continue
        self._cache[rule_type] = rows
        return rows

    # -- scope ------------------------------------------------------------

    @staticmethod
    def _in_scope(rule: dict[str, Any], host: str, ats: str) -> bool:
        host_scope = rule.get("host_scope") or ""
        ats_scope = rule.get("ats_scope") or ""
        if host_scope and host_scope != host:
            return False
        if ats_scope and ats_scope != ats:
            return False
        return True

    # -- question intent --------------------------------------------------

    def lookup_intent(
        self, label: str, *, context: str = "", host: str = "", ats: str = ""
    ) -> IntentMatch | None:
        """Resolve a question label to a canonical intent, zero model calls.

        A rule matches when every one of its discriminative tokens appears as a
        whole token in the label. The most specific matching rule wins, so a
        3-token rule beats a 2-token rule on the same question.
        """
        label_tokens = set(tokens_of(label))
        if not label_tokens:
            return None
        context_tokens = set(tokens_of(context))

        best: IntentMatch | None = None
        best_specificity = -1

        for rule in self._rules(RULE_QUESTION_INTENT):
            if not self._in_scope(rule, host, ats):
                continue
            rule_tokens = [str(t) for t in rule.get("tokens") or []]
            if len(rule_tokens) < MIN_RULE_TOKENS:
                continue
            if not all(token in label_tokens for token in rule_tokens):
                # allow the context to satisfy at most one missing token
                missing = [t for t in rule_tokens if t not in label_tokens]
                if len(missing) != 1 or missing[0] not in context_tokens:
                    continue

            specificity = len(rule_tokens)
            if specificity <= best_specificity:
                continue

            entity = ""
            if rule.get("entity_slot"):
                entity = self._extract_entity(label, rule_tokens)

            best_specificity = specificity
            best = IntentMatch(
                knowledge_id=rule["knowledge_id"],
                canonical_intent=rule["canonical_intent"],
                locale=rule.get("locale", ""),
                entity=entity,
                confidence=float(rule.get("confidence") or 0.0),
                option_map=dict(rule.get("option_map") or {}),
            )
        return best

    @staticmethod
    def _extract_entity(label: str, rule_tokens: list[str]) -> str:
        """Residual content tokens are the entity, e.g. the skill name.

        "Wie viele Jahre Erfahrung haben Sie mit Microsoft 365?" against rule
        tokens [jahre, erfahrung] yields "microsoft 365".
        """
        skip = set(rule_tokens) | _STOPWORDS
        residual = [token for token in tokens_of(label) if token not in skip]
        return " ".join(residual).strip()

    # -- option synonyms --------------------------------------------------

    def map_option(
        self,
        canonical_answer: str,
        options: list[str],
        *,
        host: str = "",
        ats: str = "",
    ) -> str | None:
        """Map a canonical answer onto a localized option, e.g. Yes -> Ja.

        Only returns an option that is actually present in ``options``; a rule
        can never invent a value the form does not offer.
        """
        if not options:
            return None
        wanted = normalize_text(canonical_answer)
        if not wanted:
            return None

        signature = options_signature(options)
        for rule in self._rules(RULE_OPTION):
            if not self._in_scope(rule, host, ats):
                continue
            option_map = rule.get("option_map") or {}
            if not option_map:
                continue
            scoped_signature = rule.get("options_signature") or ""
            if scoped_signature and scoped_signature != signature:
                continue
            for localized, canonical in option_map.items():
                if normalize_text(canonical) != wanted:
                    continue
                for option in options:
                    if normalize_text(option) == normalize_text(localized):
                        return option
        return None

    # -- validation phrases ----------------------------------------------

    def classify_validation(
        self, message: str, *, host: str = "", ats: str = ""
    ) -> str | None:
        """Map an unrecognised validation message to a canonical intent."""
        message_tokens = set(tokens_of(message))
        if not message_tokens:
            return None
        best = None
        best_specificity = -1
        for rule in self._rules(RULE_VALIDATION):
            if not self._in_scope(rule, host, ats):
                continue
            rule_tokens = [str(t) for t in rule.get("tokens") or []]
            if len(rule_tokens) < MIN_RULE_TOKENS:
                continue
            if not all(token in message_tokens for token in rule_tokens):
                continue
            if len(rule_tokens) > best_specificity:
                best_specificity = len(rule_tokens)
                best = str(rule.get("canonical_intent") or "")
        return best

    # -- writing ----------------------------------------------------------

    def propose_intent_rule(
        self,
        *,
        label: str,
        canonical_intent: str,
        locale: str = "",
        host_scope: str = "",
        ats_scope: str = "",
        entity_slot: str = "",
        entity_value: str = "",
        confidence: float = 0.0,
        source_incident_id: str = "",
    ) -> str | None:
        """Create a PENDING intent rule from an observed question.

        When ``entity_slot`` is set, ``entity_value`` must carry the concrete
        entity the model extracted (e.g. "Microsoft 365"). Its tokens are
        removed from the rule body, because they are the part that varies
        across the phrase family. Leaving them in would produce a rule that
        only ever re-matches the exact question it was learned from.

        Returns None when the question yields too few discriminative tokens to
        form a safe rule; the caller then keeps the manual flow instead of
        writing something that would over-match.
        """
        rule_tokens = content_tokens(label)
        if entity_slot:
            entity_tokens = set(tokens_of(entity_value))
            rule_tokens = [
                token
                for token in rule_tokens
                if token not in entity_tokens and not token.isdigit()
            ]
        if len(rule_tokens) < MIN_RULE_TOKENS:
            return None
        # Bound the rule body so a long question does not create a rule that
        # only ever matches itself.
        rule_tokens = rule_tokens[:6]

        return self.memory.add_knowledge_rule(
            rule_type=RULE_QUESTION_INTENT,
            canonical_intent=canonical_intent,
            source_pattern=label[:300],
            normalized_tokens=rule_tokens,
            locale=locale,
            host_scope=host_scope,
            ats_scope=ats_scope,
            entity_slot=entity_slot,
            confidence=confidence,
            status=RuleStatus.PENDING,
            source_incident_id=source_incident_id,
        )

    def propose_option_rule(
        self,
        *,
        option_map: dict[str, str],
        options: list[str],
        locale: str = "",
        host_scope: str = "",
        ats_scope: str = "",
        confidence: float = 0.0,
        source_incident_id: str = "",
    ) -> str | None:
        """Create a PENDING option-synonym rule scoped to this option set."""
        cleaned = {
            str(k).strip(): str(v).strip()
            for k, v in (option_map or {}).items()
            if str(k).strip() and str(v).strip()
        }
        if not cleaned:
            return None
        present = {normalize_text(o) for o in options}
        cleaned = {
            k: v for k, v in cleaned.items() if normalize_text(k) in present
        }
        if not cleaned:
            return None
        return self.memory.add_knowledge_rule(
            rule_type=RULE_OPTION,
            canonical_intent="OPTION_SYNONYM",
            source_pattern=options_signature(options),
            normalized_tokens=[],
            locale=locale,
            host_scope=host_scope,
            ats_scope=ats_scope,
            option_map=cleaned,
            confidence=confidence,
            status=RuleStatus.PENDING,
            source_incident_id=source_incident_id,
        )

    def verify(self, knowledge_id: str) -> None:
        self.memory.promote_knowledge_rule(knowledge_id)
        self.invalidate()

    def reject(self, knowledge_id: str) -> None:
        self.memory.record_knowledge_failure(knowledge_id)
        self.invalidate()


def validate_pattern(pattern: str) -> str:
    """Validate a stored regex before it is ever compiled at match time."""
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise ValueError(f"pattern exceeds {MAX_PATTERN_LENGTH} characters")
    if re.search(r"\(\s*\?\s*R\s*\)", pattern):
        raise ValueError("recursive patterns are not permitted")
    if re.search(r"(\([^)]*[+*]\)[+*])", pattern):
        raise ValueError("nested quantifier risks catastrophic backtracking")
    re.compile(pattern)
    return pattern


def canonical_question_key(label: str, context: str = "") -> str:
    """Stable key for answer-override scoping."""
    return canonical_key(" ".join(content_tokens(label)[:8]) or normalize_text(label))
