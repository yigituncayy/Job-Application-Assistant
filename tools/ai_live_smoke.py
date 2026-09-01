#!/usr/bin/env python3
"""MANUAL live smoke check against Groq. NOT part of the test suite.

Nothing under ``tests/`` imports this file, and it lives outside that tree so
pytest never collects it. It performs real, billable API calls and only runs
when invoked explicitly with a valid GROQ_API_KEY.

    python tools/ai_live_smoke.py --qwen-text
    python tools/ai_live_smoke.py --qwen-vision
    python tools/ai_live_smoke.py --gpt-schema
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qwen-text", action="store_true")
    parser.add_argument("--qwen-vision", action="store_true")
    parser.add_argument("--gpt-schema", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument(
        "--config-check", action="store_true",
        help="offline: validate the recommended config and provider factory",
    )
    args = parser.parse_args()

    if not any((args.qwen_text, args.qwen_vision, args.gpt_schema,
                args.all, args.config_check)):
        parser.print_help()
        return 2

    if args.config_check or args.all:
        if not config_check():
            return 1
        if args.config_check and not args.all:
            return 0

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
