from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app.external import unattended
from app.external.runner import ExternalRunner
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
    obs.setup("external")
    base = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    external_path = ROOT / "external_config.json"
    external = json.loads(external_path.read_text(encoding="utf-8")) if external_path.exists() else {}
    config = _deep_merge(base, external)
    # Non-interactive start: --mode 1|2|3 answers the menu, --search-url
    # replaces the "set the filters and press ENTER" step.
    cli: dict[str, str] = {}
    for flag, key in (("--mode", "mode"), ("--search-url", "search_url")):
        if flag in sys.argv[:-1]:
            cli[key] = sys.argv[sys.argv.index(flag) + 1]
    config["_cli"] = cli

    version_path = ROOT / "VERSION.txt"
    version = version_path.read_text(encoding="utf-8").strip() if version_path.exists() else "3.2.0"
    if "--unattended-child" in sys.argv:
        # Mode 3's worker: started and restarted by unattended.supervise().
        run_dir = Path(sys.argv[sys.argv.index("--unattended-child") + 1])
        from app.browser import enable_foreground_mode, foreground_mode
        if foreground_mode():
            enable_foreground_mode()  # mode 4: keep Windows awake in the child too
        return ExternalRunner(config, ROOT).run_unattended_child(run_dir)
    print(f"LinkedIn Apply Assistant v{version} — EXTERNAL APPLY")
    print("Easy Apply modülü bu proseste import edilmez.")
    print("External DB: data\\external_apply.db")
    runner = ExternalRunner(config, ROOT)
    code = runner.run()
    if code == unattended.EXIT_HANDOFF:
        return unattended.supervise(ROOT, runner.unattended_run_dir, config)
    return code


if __name__ == "__main__":
    sys.exit(main())
