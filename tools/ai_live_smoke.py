#!/usr/bin/env python3
"""MANUAL live smoke check against Groq. NOT part of the test suite.

Nothing under ``tests/`` imports this file, and it lives outside that tree so
pytest never collects it. It performs real, billable API calls and only runs
when invoked explicitly with a valid GROQ_API_KEY.

    python tools/ai_live_smoke.py --qwen-text
    python tools/ai_live_smoke.py --qwen-vision
    python tools/ai_live_smoke.py --gpt-schema
    python tools/ai_live_smoke.py --fallbacks
    python tools/ai_live_smoke.py --all

Each check makes exactly ONE request with a tiny prompt and a low output cap.
The API key is read from the environment and never printed.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.config import load_ai_config  # noqa: E402
from app.external.local_engine.ai.default_config import (  # noqa: E402
    RECOMMENDED_AI_CONFIG,
)
from app.external.local_engine.ai.prompts import (  # noqa: E402
    DECISION_JSON_SCHEMA,
)
from app.external.local_engine.ai.provider import (  # noqa: E402
    OpenAICompatibleProvider,
    ProviderError,
)


def tiny_png() -> bytes:
    """A 2x2 grey PNG built in-process. No fixture file, no download."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        import struct

        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    import struct

    header = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    rows = b"".join(b"\x00" + b"\x80\x80\x80" * 2 for _ in range(2))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def report(label: str, provider: OpenAICompatibleProvider, run) -> bool:
    print(f"\n--- {label} ---")
    print(f"model    : {provider.config.model}")
    try:
        result = run()
    except ProviderError as exc:
        # Messages are already redacted by the provider layer.
        print(f"status   : FAILED ({type(exc).__name__})")
        print(f"detail   : {exc}")
        return False

    parsed = True
    try:
        result.json()
    except ProviderError:
        parsed = False

    print("status   : OK")
    print(f"latency  : {result.latency_ms} ms")
    print(
        f"tokens   : in={result.usage.input_tokens} "
        f"out={result.usage.output_tokens} "
        f"cached={result.usage.cached_tokens}"
    )
    print(f"finish   : {result.finish_reason}")
    print(f"json ok  : {'yes' if parsed else 'no'}")
    print(f"preview  : {result.content.strip()[:120]}")
    return parsed


def config_check() -> bool:
    """Offline: prove the recommended config parses and every configured role
    can be constructed by the shared provider factory. Makes no HTTP call."""
    from app.external.local_engine.ai.provider import build_provider_factory

    print("\n--- config validation (offline, no HTTP) ---")
    config = load_ai_config({**RECOMMENDED_AI_CONFIG, "enabled": True})
    factory = build_provider_factory(config)
    ok = True
    for role, key in config.routing.items():
        model = config.models.get(key)
        if model is None:
            print(f"  {role:<13} MISSING model key {key!r}")
            ok = False
            continue
        try:
            provider = factory(key, model)
        except Exception as exc:  # noqa: BLE001
            print(f"  {role:<13} FACTORY FAILED: {type(exc).__name__}")
            ok = False
            continue
        print(
            f"  {role:<13} {model.model:<24} "
            f"retries={provider.max_retries} timeout={model.timeout_seconds}s "
            f"vision={model.supports_vision}"
        )
    problems = [p for p in config.preflight() if "REPLACE" in p]
    for problem in problems:
        print(f"  note: {problem}")
    return ok


def live_ai_config():
    """The ``ai`` section this machine actually runs on, and where it came from.

    Two files carry one: the external engine reads the project root's
    ``external_config.json`` and Easy Apply reads
    ``app/external/external_config.json``. They have already drifted -- the
    second binds ``openrouter`` and ``compound`` to OpenRouter models the first
    has never heard of -- so the file is named in the output rather than
    guessed at by the reader.
    """
    import json

    candidates = (
        ROOT / "external_config.json",
        ROOT / "app" / "external" / "external_config.json",
    )
    for path in candidates:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        section = raw.get("ai")
        if isinstance(section, dict) and section:
            return load_ai_config(section), str(path.relative_to(ROOT))
    return (
        load_ai_config({**RECOMMENDED_AI_CONFIG, "enabled": True}),
        "built-in recommended defaults (no ai section found)",
    )


def fallback_check() -> bool:
    """One tiny request to EVERY configured route, Groq included.

    The redundancy layer is worth exactly what it answers under load, and the
    two ways it silently fails cannot be seen offline: a key that was pasted
    with a trailing space, and a model id the vendor has since renamed. Both
    look identical to "configured" until a live form is waiting on them.

    One request per route, 32 tokens, and the account each one bills is printed
    beside it -- because the property that matters is not how many routes exist
    but how many DIFFERENT accounts answered.
    """
    from app.external.local_engine.ai.cascade import TEXT_CASCADE_ROLES

    # The operator's OWN file, not the template. A redundancy check that reads
    # the recommended defaults answers a question nobody asked: what matters is
    # whether THIS machine still has somewhere to go when Groq says 429.
    config, source = live_ai_config()
    print(f"config   : {source}")
    print("\n--- every configured route (REAL calls, 1 each) ---")

    answered: dict[str, list[str]] = {}
    skipped: list[str] = []
    dead: list[str] = []
    transient: list[str] = []

    for role in TEXT_CASCADE_ROLES:
        model = config.model_for(role)
        if model is None or not model.model:
            skipped.append(f"{role} (not configured)")
            continue
        account = model.api_key_env or "local"
        if model.api_key_env and not os.environ.get(model.api_key_env):
            skipped.append(f"{role} ({model.api_key_env} not set)")
            continue

        provider = OpenAICompatibleProvider(model, max_retries=0)
        try:
            result = provider.complete(
                [
                    {
                        "role": "system",
                        "content": 'Reply with JSON only: {"ok": true}',
                    },
                    {"role": "user", "content": "ping"},
                ],
                max_tokens=32,
            )
        except ProviderError as exc:
            # ``hard`` is the provider layer saying trying again cannot help:
            # a bad key, a retired model id. Everything else -- an overloaded
            # free tier, a 429, a slow read -- is the normal weather this whole
            # layer exists to route around, and reporting it as a broken setup
            # would train the operator to ignore the line that matters.
            is_hard = bool(getattr(exc, "hard", False))
            kind = "DEAD" if is_hard else "transient"
            print(
                f"  {role:<13} {model.model:<24} FAILED ({kind}) "
                f"{type(exc).__name__}: {str(exc)[:80]}"
            )
            (dead if is_hard else transient).append(role)
            continue

        print(
            f"  {role:<13} {model.model:<24} OK  "
            f"{result.latency_ms:>5} ms  account={account}"
        )
        answered.setdefault(account, []).append(role)

    for note in skipped:
        print(f"  skipped: {note}")

    print(
        f"\n  {sum(len(v) for v in answered.values())} route(s) answered "
        f"across {len(answered)} independent account(s)"
    )
    if transient:
        print(
            f"  {len(transient)} route(s) busy right now, which is what the "
            f"other accounts are for: {', '.join(transient)}"
        )
    if dead:
        print(
            f"  {len(dead)} route(s) DEAD -- a bad key or a retired model id, "
            f"and retrying will not fix it: {', '.join(dead)}"
        )
    # The question this tool answers is "has this machine somewhere to go when
    # one account refuses", and that is counted in ACCOUNTS that answered. A
    # busy free tier is the condition being measured, not a failure of it. A
    # DEAD route is different: it is configured, permanently broken, and silent
    # about it, which is exactly the state that needs a person.
    if len(answered) < 2:
        print(
            "  WARNING: one account is answering everything. A single rate "
            "limit still stops the run."
        )
    return not dead and len(answered) >= 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qwen-text", action="store_true")
    parser.add_argument("--qwen-vision", action="store_true")
    parser.add_argument("--gpt-schema", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument(
        "--fallbacks", action="store_true",
        help="one real call to every configured route, Groq included",
    )
    parser.add_argument(
        "--config-check", action="store_true",
        help="offline: validate the recommended config and provider factory",
    )
    args = parser.parse_args()

    if not any((args.qwen_text, args.qwen_vision, args.gpt_schema,
                args.all, args.config_check, args.fallbacks)):
        parser.print_help()
        return 2

    if args.config_check or args.all:
        if not config_check():
            return 1
        if args.config_check and not args.all:
            return 0

    if args.fallbacks:
        # Deliberately BEFORE the Groq guard. The whole point of the fallback
        # layer is to keep working on a machine whose Groq key is exhausted,
        # missing or revoked, so the check that measures it must run there too.
        ok = fallback_check()
        if not args.all:
            print("\nresult   :", "usable" if ok else "NOT redundant")
            return 0 if ok else 1

    if not os.environ.get("GROQ_API_KEY"):
        print("GROQ_API_KEY is not set. Refusing to run.")
        return 2

    config = load_ai_config({**RECOMMENDED_AI_CONFIG, "enabled": True})
    qwen = config.models["groq_qwen"]
    gpt = config.models["groq_gpt_oss_120b"]

    print("Live smoke check. This makes REAL billable API calls.")
    ok = True

    if args.all or args.qwen_text:
        provider = OpenAICompatibleProvider(qwen, max_retries=0)
        ok &= report(
            "Qwen text + JSON Object Mode",
            provider,
            lambda: provider.complete(
                [
                    {
                        "role": "system",
                        "content": 'Reply with JSON only: {"ok": true}',
                    },
                    {"role": "user", "content": "ping"},
                ],
                max_tokens=32,
            ),
        )

    if args.all or args.qwen_vision:
        provider = OpenAICompatibleProvider(qwen, max_retries=0)
        image = base64.b64encode(tiny_png()).decode("ascii")
        ok &= report(
            "Qwen vision (image input)",
            provider,
            lambda: provider.complete(
                [
                    {
                        "role": "system",
                        "content": 'Reply with JSON only: {"seen": true}',
                    },
                    provider.image_message(
                        "Do you receive an image?", image, "image/png"
                    ),
                ],
                max_tokens=32,
                has_image=True,
            ),
        )

    if args.all or args.gpt_schema:
        provider = OpenAICompatibleProvider(gpt, max_retries=0)
        ok &= report(
            "GPT-OSS 120B strict JSON Schema",
            provider,
            lambda: provider.complete(
                [
                    {"role": "system", "content": "Return the decision schema."},
                    {
                        "role": "user",
                        "content": "The form is stuck. Give up with a reason.",
                    },
                ],
                json_schema=DECISION_JSON_SCHEMA,
                max_tokens=160,
            ),
        )

    print("\nresult   :", "all checks passed" if ok else "one or more failed")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
