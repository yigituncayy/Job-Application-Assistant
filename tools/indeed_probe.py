"""Dry-run the Indeed scanner on the live site: search, filters, Apply resolution.

    python tools/indeed_probe.py [--country germany] [--keyword "system administrator"]
                                 [--endpoint http://127.0.0.1:9332] [--pages 1]

Nothing is applied to: the jobs end LOCAL_PENDING with their resolved Apply URL
(Indeed's own form or the employer's site), ready for tools/live_run.py.
Opens one tab in the given browser and closes it at the end.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    from playwright.sync_api import sync_playwright

    from app.external.database import ExternalDatabase
    from app.external.indeed_scanner import IndeedScanner

    ap = argparse.ArgumentParser()
    ap.add_argument("--country", default="germany")
    ap.add_argument("--keyword", default="system administrator")
    ap.add_argument("--endpoint", default="http://127.0.0.1:9332")
    ap.add_argument("--pages", type=int, default=1)
    args = ap.parse_args()
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    ext = json.loads((ROOT / "external_config.json").read_text(encoding="utf-8"))
    config.update({k: v for k, v in ext.items() if k not in config or not isinstance(v, dict)})
    for k, v in ext.items():
        if isinstance(v, dict) and isinstance(config.get(k), dict):
            config[k] = {**config[k], **v}
    config.setdefault("indeed", {})
    config["indeed"] = {**config["indeed"], "countries": [args.country], "keywords": [args.keyword]}
    db = ExternalDatabase(ROOT / "data" / "external_apply.db")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(args.endpoint)
        page = browser.contexts[0].new_page()
        try:
            scanner = IndeedScanner(page, db, config, local_handler=None)
            for n in range(args.pages):
                stats = scanner.scan_current_page()
                print("STATS", stats)
                if not scanner.advance_to_next_results_page():
                    break
        finally:
            page.close()
            db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
