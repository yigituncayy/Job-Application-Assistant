from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app.external.shortlist_center import ShortlistCenter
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
    obs.setup("shortlist_center")
    base = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    ext_path = ROOT / "external_config.json"
    extra = json.loads(ext_path.read_text(encoding="utf-8")) if ext_path.exists() else {}
    config = _deep_merge(base, extra)

    print("Shortlist Center")
    print("- Brave gerekmez")
    print("- Continue/Groq gerekmez")
    print("- Shortlist MCP'ye doğrudan bağlanır")
    print("- LinkedIn External ile aynı Shortlist hesabını paylaştığı için")
    print("  prefill/approve/start aşamalarında process lock kullanır")
    return ShortlistCenter(config, ROOT).run()


if __name__ == "__main__":
    sys.exit(main())
