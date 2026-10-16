"""List every chat model each installed free key can reach, and ping each one.

    python tools/ai_discover.py [--provider groq] [--limit 40]

Prints, per provider, the models that answered a tiny JSON request and how fast,
so dead or paid-only ids never become fallbacks. Keys are read from the
environment and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROVIDERS = {
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "nvidia": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
    "cerebras": ("https://api.cerebras.ai/v1", "CEREBRAS_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "sambanova": ("https://api.sambanova.ai/v1", "SAMBANOVA_API_KEY"),
}

SKIP = ("embed", "whisper", "tts", "guard", "rerank", "vision-only", "image", "audio",
        "speech", "transcrib", "moderation", "clip", "parse", "retriever", "reward", "nemoretriever",
        "bge", "e5-", "nv-embed", "safety", "prompt-guard", "flux", "stable-diffusion", "sdxl", "veo", "imagen")


def _get(url: str, key: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0 eaa-discover"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ping(base: str, key: str, model: str) -> tuple[bool, float, str]:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Reply with JSON only."},
            {"role": "user", "content": 'Return {"ok": true}'},
        ],
        "max_tokens": 400,
        "temperature": 0,
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 eaa-discover"},
    )
    began = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        ok = "ok" in text.lower()
        return ok, time.monotonic() - began, text.strip()[:40]
    except Exception as exc:  # noqa: BLE001
        msg = str(getattr(exc, "code", "")) or type(exc).__name__
        return False, time.monotonic() - began, msg[:40]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="")
    parser.add_argument("--limit", type=int, default=60)
    args = parser.parse_args()
    try:
        from app.external.local_engine.ai.config import load_ai_config  # noqa: F401  (loads .env if the app does)
    except Exception:  # noqa: BLE001
        pass
    for name, (base, env) in PROVIDERS.items():
        if args.provider and name != args.provider:
            continue
        key = os.environ.get(env, "").strip()
        if not key:
            print(f"== {name}: anahtar yok")
            continue
        try:
            listing = _get(f"{base}/models", key)
        except Exception as exc:  # noqa: BLE001
            print(f"== {name}: model listesi alınamadı ({getattr(exc, 'code', type(exc).__name__)})")
            continue
        ids = [str(m.get("id") or "") for m in (listing.get("data") or [])]
        ids = [i.removeprefix("models/") for i in ids if i and not any(s in i.lower() for s in SKIP)]
        if name == "openrouter":
            ids = [i for i in ids if i.endswith(":free")]
        print(f"== {name}: {len(ids)} model listelendi; test ediliyor (en fazla {args.limit})")
        for model in ids[: args.limit]:
            ok, seconds, said = _ping(base, key, model)
            print(f"  {'OK ' if ok else '-- '} {seconds:5.1f}s  {model}  {'' if ok else said}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
