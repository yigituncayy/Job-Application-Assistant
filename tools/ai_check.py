"""Report which AI providers are configured, reachable and actually working.

Run this after adding or changing an API key:

    .venv\\Scripts\\python.exe tools\\ai_check.py

It prints one line per role: the model behind it, whether its key is present,
and - unless ``--offline`` is passed - the result of one real call. Nothing is
written; this only reads the configuration and asks each provider one question.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.config import load_ai_config  # noqa: E402
from app.external.local_engine.ai.provider import (  # noqa: E402
    OpenAICompatibleProvider,
)

CONFIG = ROOT / "app" / "external" / "external_config.json"

#: The task the engine actually asks of these models, so a pass here means the
#: model can do the real job rather than merely answer a greeting.
SCHEMA = {
    "name": "page_supervisor_state",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["page_type", "next_action", "confidence"],
        "properties": {
            "page_type": {"type": "string", "enum": [
                "landing", "application_form", "submitted", "unknown"]},
            "next_action": {"type": "string", "enum": [
                "run_form", "click_apply", "submitted", "wait"]},
            "confidence": {"type": "number"},
        },
    },
}
#: The shape is spelled out in the prompt as well as in the schema. Models
#: configured for plain json_object mode never see the schema, so judging them
#: without telling them the keys would fail them for the tool's own omission -
#: the real runtime prompt describes the shape too.
MESSAGES = [
    {"role": "system", "content":
     "You classify a job-application page. Reply with a single json object with "
     'exactly these keys: "page_type" (one of landing, application_form, '
     'submitted, unknown), "next_action" (one of run_form, click_apply, '
     'submitted, wait) and "confidence" (number 0-1). No other keys, no prose.'},
    {"role": "user", "content":
     "Visible: First name*, Last name*, Email*, City*, Phone number*. No errors."},
]


def main() -> int:
    offline = "--offline" in sys.argv
    raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    section = raw.get("ai") or {}
    if not section.get("enabled"):
        print("AI kapali (ai.enabled = false)")
        return 1
    config = load_ai_config(section)
    routing = dict(section.get("routing") or {})

    print(f"{'ROL':14}{'MODEL':34}{'ANAHTAR':10}{'SONUC':>22}")
    print("-" * 80)

    missing_keys: set[str] = set()
    working = 0
    total = 0
    for role, key in routing.items():
        model = config.models.get(key) if key else None
        if model is None or not model.model:
            print(f"{role:14}{'(bos)':34}{'-':10}{'atlandi':>22}")
            continue
        total += 1
        env = str(getattr(model, "api_key_env", "") or "")
        has_key = bool(os.environ.get(env)) if env else True
        key_state = "var" if has_key else "YOK"
        if not has_key:
            missing_keys.add(env)
            print(f"{role:14}{model.model:34}{key_state:10}{'anahtar bekliyor':>22}")
            continue
        if offline:
            print(f"{role:14}{model.model:34}{key_state:10}{'(test edilmedi)':>22}")
            continue

        provider = OpenAICompatibleProvider(model, max_retries=0)
        times: list[float] = []
        good = 0
        note = ""
        # Two roles can share one model, and the probe walks the roles in a
        # row. Firing at one model back to back makes the provider reject the
        # burst, which this tool would then report as a broken model - so pace
        # every request, including the first of each role.
        for _ in range(2):
            time.sleep(1.5)
            started = time.perf_counter()
            try:
                result = provider.complete(MESSAGES, max_tokens=400, json_schema=SCHEMA)
                times.append((time.perf_counter() - started) * 1000)
                data = json.loads(str(getattr(result, "content", "") or "{}"))
                if data.get("page_type") and data.get("next_action"):
                    good += 1
            except Exception as exc:  # noqa: BLE001 - this tool reports failures
                times.append((time.perf_counter() - started) * 1000)
                # Keep the provider's own words. A bare category ("bad_request")
                # sends you guessing; the message says whether it was a rate
                # limit, a retired model or a malformed payload.
                category = str(getattr(exc, "category", "") or type(exc).__name__)
                detail = " ".join(str(exc).split())[:150]
                note = f"{category}: {detail}" if detail else category
        median = int(statistics.median(times)) if times else 0
        verdict = f"{good}/2 {median}ms" if good else "basarisiz"
        if good:
            working += 1
        print(f"{role:14}{model.model:34}{key_state:10}{verdict:>22}")
        if note and good < 2:
            print(f"{'':24}! {note}")

    print("-" * 80)
    if offline:
        print(f"{total} rol yapilandirilmis (cevrimdisi mod).")
    else:
        print(f"{working}/{total} rol calisiyor.")
    if missing_keys:
        print("\nEksik anahtarlar - eklemek icin (yeni bir CMD acmayi unutma):")
        for env in sorted(missing_keys):
            print(f'    setx {env} "buraya_anahtar"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
