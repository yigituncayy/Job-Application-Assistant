"""One provider cascade vocabulary, read by the router and by runtime.

Seven identical role tuples were written out by hand in ``runtime.py`` and
three more in ``router.py``. That is the shape ``action_words.py`` was created
to end: four button vocabularies drifted apart and a finished application sat
on screen because one of them had never heard of "Seguinte". A role added to
nine lists and forgotten in the tenth is the same defect with a quieter
symptom -- the provider is simply never asked, and nothing says so.

**The order is a redundancy order, not a quality order.** The cost this list
exists to avoid is a rate limit: five of the shipped routes read one
``GROQ_API_KEY``, so a single 429 used to take out ``fast`` and ``heavy`` back
to back and the cascade reached Gemini with two rounds already spent. No two
CONSECUTIVE entries below share an API key, so the very next route after any
refusal belongs to a different account and answers immediately.
``tests/test_provider_redundancy.py`` pins that property against the recommended
configuration; it cannot be preserved by reading the list.

An unconfigured route costs nothing: the router skips a role whose key is
absent from the environment, and ``runtime`` skips one with no model. So the
list is long on purpose and short in practice.
"""

from __future__ import annotations

from .budget import (
    ROLE_CLOUDFLARE,
    ROLE_COMPOUND,
    ROLE_FAST,
    ROLE_GEMINI,
    ROLE_GEMINI_LITE,
    ROLE_HEAVY,
    ROLE_NVIDIA,
    ROLE_LOCAL,
    ROLE_OPENROUTER,
    ROLE_PROFILE,
    ROLE_QWEN,
    ROLE_VISION,
    ROLE_ZAI,
)


#: Every text task's default order: one cheap fast route, then strictly
#: alternating accounts, strongest first. ``fast`` leads because it is the
#: cheapest correct answer for a select or a radio, which is most of a form.
#:
#: The positions after it are ranked by MEASURED health, not by reputation --
#: ``tools/ai_health.py`` asks every route the same five real form questions
#: and grades whether the answer could be submitted. From the run of
#: 2026-09-04 (5 probes each): heavy 5/5 @1.1s, openrouter 5/5 @2.3s,
#: gemini_lite 5/5 @1.8s, cloudflare 5/5 @0.9s, nvidia 4/5 @3.1s, fast 4/5
#: @0.6s (its one miss a Groq 429), gemini 0/5 and zai 0/5.
#:
#: ``zai`` used to sit second on the assumption that a flagship-family model
#: belongs early. It answered NOTHING in nine attempts across two days and
#: failed slowly -- 28.7s and 49.5s timeouts -- which in second place is most
#: of ``_FORM_AGENT_CASCADE_BUDGET_SECONDS`` spent before the cascade reaches
#: a route that works. It is last of the cloud routes now. Being free is what
#: earns a route a place in this list; being reachable is what earns it an
#: early one.
TEXT_CASCADE_ROLES: tuple[str, ...] = (
    ROLE_FAST,          # Groq
    ROLE_GEMINI,        # Google
    ROLE_HEAVY,         # Groq
    ROLE_OPENROUTER,    # OpenRouter
    ROLE_NVIDIA,        # NVIDIA
    ROLE_GEMINI_LITE,   # Google
    ROLE_QWEN,          # Alibaba
    ROLE_COMPOUND,      # Groq
    ROLE_CLOUDFLARE,    # Cloudflare
    ROLE_ZAI,           # Z.ai
    ROLE_LOCAL,         # local
)

#: A cover-letter-shaped question ("tell us why you want this role") is not
#: what the small fast model is for: it ships the whole CV and the whole advert
#: as evidence and wants room for a paragraph. The strong routes lead, and
#: ``fast`` sinks to where it belongs.
PROFESSIONAL_TEXT_CASCADE_ROLES: tuple[str, ...] = (
    ROLE_HEAVY,         # Groq
    ROLE_OPENROUTER,    # OpenRouter -- the long-context free pool
    ROLE_GEMINI,        # Google
    ROLE_NVIDIA,        # NVIDIA
    ROLE_GEMINI_LITE,   # Google
    ROLE_QWEN,          # Alibaba
    ROLE_FAST,          # Groq
    ROLE_CLOUDFLARE,    # Cloudflare
    ROLE_COMPOUND,      # Groq
    ROLE_ZAI,           # Z.ai
    ROLE_LOCAL,         # local
)

#: What remains after FAST has already been spent. Used by the router to decide
#: whether escalating is worth anything, and to degrade a vision task to text.
TEXT_FALLBACK_ROLES: tuple[str, ...] = tuple(
    role for role in TEXT_CASCADE_ROLES if role != ROLE_FAST
)

#: Only these may receive a screenshot. A role is absent until its endpoint has
#: actually been measured with an image, because a model that silently drops
#: the image answers confidently about a page it never saw.
VISION_CASCADE_ROLES: tuple[str, ...] = (
    ROLE_VISION, ROLE_GEMINI, ROLE_GEMINI_LITE,
)

#: PROFILE maps a question onto a fact the applicant has already stated. It has
#: no BROWSER fallback by design -- an unavailable semantic model must end in
#: manual, never a guessed fill -- but that was being enforced by giving it no
#: fallback at all, so a Groq 429 sent the whole semantic route to a human.
#: These are provider fallbacks for the same semantic prompt; ``router`` marks
#: every one of them ``semantic_only``, so none can emit a browser action.
#: Roles sharing PROFILE's own Groq key are omitted: they would be skipped by
#: the same cooldown that just refused it.
PROFILE_CASCADE_ROLES: tuple[str, ...] = (
    ROLE_PROFILE,       # Groq
    ROLE_GEMINI,        # Google
    ROLE_OPENROUTER,    # OpenRouter
    ROLE_NVIDIA,        # NVIDIA
    ROLE_GEMINI_LITE,   # Google
    ROLE_QWEN,          # Alibaba
    ROLE_ZAI,           # Z.ai
)

#: Roles asked with the difficult reasoning effort. Everything but the small
#: fast model: by the time the cascade has moved past FAST, the cheap answer
#: has already been tried and failed.
DIFFICULT_ROLES: frozenset[str] = frozenset(
    role for role in TEXT_CASCADE_ROLES if role != ROLE_FAST
)

#: The small models at the end of the chain: an 8B on Cloudflare's edge and
#: whatever Ollama the operator has. They are worth asking as a last resort and
#: are NOT worth trusting on a lower bar, so the relaxed confidence gate that
#: the strong routes earn deliberately stops before them.
WEAK_ROLES: frozenset[str] = frozenset({ROLE_CLOUDFLARE, ROLE_LOCAL})

#: A later route has already watched a cheaper one fail on this field, so its
#: answer is accepted a little below FAST's bar -- but only if it is a strong
#: model.
RELAXED_GATE_ROLES: frozenset[str] = DIFFICULT_ROLES - WEAK_ROLES


def text_cascade(professional_free_text: bool = False) -> tuple[str, ...]:
    """The role order for a text field, in one call site's worth of words."""
    return (
        PROFESSIONAL_TEXT_CASCADE_ROLES
        if professional_free_text
        else TEXT_CASCADE_ROLES
    )
