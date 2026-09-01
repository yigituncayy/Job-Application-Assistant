from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app.external.shortlist_autopilot import ShortlistAutopilot
from app import obs

ROOT = Path(__file__).resolve().parent


def _deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(dict(out[key]), value)
        else:
            out[key] = value
    return out


def main() -> int:
    obs.setup("shortlist_autopilot")
    base = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
    extra_path = ROOT / 'external_config.json'
    extra = json.loads(extra_path.read_text(encoding='utf-8')) if extra_path.exists() else {}
    config = _deep_merge(base, extra)
    return ShortlistAutopilot(config, ROOT).run_autopilot()


if __name__ == '__main__':
    sys.exit(main())
