"""A page that overwrites window.CSS must not stop the engine reading its form.

Measured live on fimbank.peoplehr.net (PeopleHR, 2026-09-27): after the site's
scripts run, window.CSS is a String, CSS.escape is undefined, and labelFor in
extract_fields.js threw on the first labelled input -- twice, then the job went
to a human. The engine now escapes with its own window.__eaaEsc.

    .venv/Scripts/python.exe -m pytest tests/test_page_css_global.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ENGINE = ROOT / "app" / "external" / "local_engine"


class NoPageCssGlobalTests(unittest.TestCase):
    def test_no_engine_script_calls_the_pages_css_escape(self):
        offenders = []
        for path in list(ENGINE.rglob("*.py")) + list(ENGINE.rglob("*.js")):
            if "__pycache__" in path.parts or path.name == "css_escape.py":
                continue
            if "CSS.escape(" in path.read_text(encoding="utf-8"):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])

    def test_the_helper_escapes_like_the_spec_in_a_page_without_css(self):
        try:
            from playwright.sync_api import sync_playwright
        except Exception:  # noqa: BLE001
            self.skipTest("playwright unavailable")
        from app.external.local_engine.probe.css_escape import INSTALL_JS

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content(
                    '<label for="1a b">Name</label><input id="1a b">'
                    "<script>CSS = 'abc';</script>"
                )
                self.assertEqual(page.evaluate("() => typeof CSS"), "string")
                page.evaluate(INSTALL_JS)
                self.assertEqual(
                    page.evaluate("() => __eaaEsc('1a b')"), "\\31 a\\ b"
                )
                self.assertEqual(
                    page.evaluate(
                        "() => document.querySelector("
                        "`label[for=\"${__eaaEsc('1a b')}\"]`).textContent"
                    ),
                    "Name",
                )
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
