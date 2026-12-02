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
    ROLE_COHERE,
    ROLE_COMPOUND,
    ROLE_FAST,
    ROLE_GEMINI,
    ROLE_GEMINI_LITE,
    ROLE_GITHUB,
    ROLE_GROQ_SMALL,
    ROLE_HEAVY,
    ROLE_MISTRAL,
    ROLE_NVIDIA,
    ROLE_NVIDIA_B,
    ROLE_NVIDIA_C,
    ROLE_LOCAL,
    ROLE_OPENROUTER,
    ROLE_PROFILE,
    ROLE_QWEN,
    ROLE_SAMBANOVA,
    ROLE_SILICONFLOW,
    ROLE_VISION,
    ROLE_ZAI,
    ROLE_OVH,
    ROLE_KILO,
    ROLE_MODELSCOPE,
    ROLE_HUNYUAN,
    ROLE_SPARK,
    ROLE_QIANFAN,
    ROLE_BYTEPLUS,
    ROLE_OVH_B,
    ROLE_MODELSCOPE_B,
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
#: ``openrouter``'s 2.3s belonged to a MiniMax that stopped being free on
#: 2026-09-08 (HTTP 404 mid-run). Its replacement grades 5/5 as well but at
#: p50 9.1s, free-text 22.1s -- still inside the 75s field budget, and still
#: worth this position, but no longer the quick one it was.
#:
#: ``cloudflare`` sits fourth, which is higher than an 8B model's reputation
#: would put it and exactly where its measurements do. Across two full health
#: runs it answered 10/10 correctly at a p50 under a second, on the one account
#: here that has never been the one to run out. It stays BEHIND the three
#: strong routes, because five easy probes are not evidence that an 8B matches
#: a 120B on a hard field -- what they are evidence of is that when Groq and
#: Google are both exhausted, the case this whole layer exists for, the fastest
#: correct answer available should not be the ninth thing tried. It also keeps
#: the strict confidence gate (see WEAK_ROLES): promoted on measured
#: correctness, not yet trusted on its own self-assessment.
#:
#: ``zai`` was second here and is gone. With ``thinking`` disabled it answered
#: correctly, and it answered at a p50 of 26.9 seconds -- individual fields at
#: 37s, two probes timing out outright -- against a whole-field budget of 75.
#: A route that slow is not a fallback, it is a stall with a correct answer at
#: the end of it. Being free earns a place in this list; being reachable IN
#: TIME is the rest of the price.
#: 2026-09-13 REORDER, measured on the live keys with one real form question:
#: Groq qwen3.8-27b 0.17 s, gpt-oss-20b 0.20 s, gpt-oss-120b 0.44 s -- and
#: Google gemini-3.7-flash a 429 after 22 s, gemini-3.1-flash-lite 163 s,
#: gemma-4-31b a 503 after 185 s. Gemini sat at position two, so every field
#: whose fast route was out of tokens waited it out, and an incident allows
#: only three real calls. Google moves behind the routes that answer in about a
#: second. 2026-09-15: Groq withdrew qwen3.6-27b; FAST runs on qwen3.8-27b.
#:
#: STILL NO TWO CONSECUTIVE ENTRIES ON ONE ACCOUNT -- including after every
#: key-gated route (marked) is skipped for want of a key, which is the order
#: this machine actually runs: Groq, Cloudflare, Groq, NVIDIA, Groq, Google,
#: OpenRouter, Google.
TEXT_CASCADE_ROLES: tuple[str, ...] = (
    ROLE_FAST,          # Groq qwen3.8-27b
    ROLE_OVH,           # OVHcloud (opt-in: anonymous allowance gone)
    ROLE_CLOUDFLARE,    # Cloudflare mistral-small-24b -- ~4 s, strict gate (WEAK_ROLES)
    ROLE_HEAVY,         # Groq gpt-oss-120b
    ROLE_MODELSCOPE,    # ModelScope DeepSeek-V4.1-Flash -- 5/5 real probes, ~2.8 s
    ROLE_NVIDIA,        # NVIDIA -- nemotron, ~3 s
    ROLE_KILO,          # Kilo gateway free pool, no key
    ROLE_GROQ_SMALL,    # Groq gpt-oss-20b -- its own token bucket
    ROLE_OVH_B,         # OVHcloud Mistral-Small/Qwen -- other per-model meters
    ROLE_GEMINI_LITE,   # Google flash-lite -- 5/5 at 1.6 s (2026-12-02; flash was 503)
    ROLE_NVIDIA_B,      # NVIDIA nemotron nano-omni -- its own per-model meter
    ROLE_MODELSCOPE_B,  # ModelScope Qwen3.8-27B -- its own per-model meter
    ROLE_ZAI,           # Z.ai glm-4.5-flash -- 5/5, 4-12 s, one request at a time
    ROLE_MISTRAL,       # Mistral (key-gated)
    ROLE_BYTEPLUS,      # BytePlus (opt-in: needs a card)
    ROLE_COHERE,        # Cohere trial -- 1000 calls/month
    ROLE_OPENROUTER,    # OpenRouter -- the same nemotron as NVIDIA, ~9 s
    ROLE_NVIDIA_C,      # NVIDIA bolt-e4b -- ~2 s, small, strict gate
    ROLE_GEMINI,        # Google flash
    ROLE_GITHUB,        # GitHub Models (retired)
    ROLE_QWEN,          # Alibaba DashScope (key-gated)
    ROLE_SAMBANOVA,     # SambaNova -- opt-in: 402
    ROLE_SILICONFLOW,   # SiliconFlow -- opt-in: 402
    ROLE_HUNYUAN,       # Tencent hunyuan-lite (key-gated, weak)
    ROLE_QIANFAN,       # Baidu ERNIE Speed (key-gated, weak)
    ROLE_SPARK,         # iFLYTEK Spark Lite (key-gated, weak)
    ROLE_COMPOUND,      # Groq (opt-in)
    ROLE_LOCAL,         # local
)

#: A cover-letter-shaped question ("tell us why you want this role") is not
#: what the small fast model is for: it ships the whole CV and the whole advert
#: as evidence and wants room for a paragraph. The strong routes lead, and
#: ``fast`` sinks to where it belongs.
PROFESSIONAL_TEXT_CASCADE_ROLES: tuple[str, ...] = (
    ROLE_HEAVY,         # Groq gpt-oss-120b
    ROLE_GEMINI_LITE,   # Google -- 2-5 s on prose (2026-10-12)
    ROLE_OVH,           # OVHcloud (opt-in)
    ROLE_MODELSCOPE,    # ModelScope DeepSeek-V4.1-Flash -- 5/5, 445-char prose
    ROLE_FAST,          # Groq qwen3.8-27b
    ROLE_NVIDIA,        # NVIDIA -- 7-33 s on prose; behind the quick routes
    ROLE_ZAI,           # Z.ai glm-4.5-flash -- 680-char probe answer
    ROLE_OVH_B,         # OVHcloud Mistral-Small/Qwen
    ROLE_GROQ_SMALL,    # Groq gpt-oss-20b
    ROLE_MODELSCOPE_B,  # ModelScope Qwen3.8-27B
    ROLE_MISTRAL,       # Mistral (key-gated)
    ROLE_BYTEPLUS,      # BytePlus (opt-in: needs a card)
    ROLE_NVIDIA_B,      # NVIDIA nemotron nano-omni
    ROLE_GEMINI,        # Google
    ROLE_COHERE,        # Cohere trial -- small monthly quota
    ROLE_OPENROUTER,    # OpenRouter -- NVIDIA's model, 13-26 s on prose
    ROLE_NVIDIA_C,      # NVIDIA bolt-e4b
    ROLE_KILO,          # Kilo gateway free pool, no key
    ROLE_GITHUB,        # GitHub Models (retired)
    ROLE_QWEN,          # Alibaba (key-gated)
    ROLE_SAMBANOVA,     # SambaNova -- opt-in: 402
    ROLE_CLOUDFLARE,    # Cloudflare -- late on purpose: a paragraph from an 8B reads like one
    ROLE_COMPOUND,      # Groq (opt-in)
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
    ROLE_PROFILE,       # Groq gpt-oss-120b
    ROLE_OVH,           # OVHcloud (opt-in)
    ROLE_NVIDIA,        # NVIDIA
    ROLE_MODELSCOPE,    # ModelScope Qwen
    ROLE_GEMINI,        # Google
    ROLE_OPENROUTER,    # OpenRouter -- NVIDIA's twin, kept apart from it
    ROLE_ZAI,           # Z.ai glm-4.5-flash
    ROLE_NVIDIA_B,      # NVIDIA nemotron nano-omni
    ROLE_OVH_B,         # OVHcloud Mistral-Small/Qwen
    ROLE_GEMINI_LITE,   # Google
    ROLE_MODELSCOPE_B,  # ModelScope Qwen3.8-27B
    ROLE_NVIDIA_C,      # NVIDIA bolt-e4b
    ROLE_KILO,          # Kilo gateway free pool, no key
    ROLE_MISTRAL,       # Mistral (key-gated)
    ROLE_SAMBANOVA,     # SambaNova (opt-in: 402)
    ROLE_QWEN,          # Alibaba (key-gated)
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
WEAK_ROLES: frozenset[str] = frozenset({ROLE_CLOUDFLARE, ROLE_NVIDIA_C, ROLE_LOCAL, ROLE_SILICONFLOW, ROLE_HUNYUAN, ROLE_QIANFAN, ROLE_SPARK})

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
