"""Open the Indeed run's own Brave (port 9332, data/browser_profile_indeed) and
copy the Indeed sign-in from the LinkedIn run's Brave (9331) into it.

    python tools/indeed_session.py

Only *.indeed.com cookies are copied, between the applicant's own two local
profiles; no password is typed. Run it while no program uses either browser
(a second CDP client freezes a running run's new tabs). Without a session in
9331, sign in to Indeed in the new window by hand once.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    import app.browser as b
    from playwright.sync_api import sync_playwright

    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    ext = json.loads((ROOT / "external_config.json").read_text(encoding="utf-8"))
    bc = {**cfg.get("browser", {}), **ext.get("browser", {})}
    profile = (ROOT / "data" / "browser_profile_indeed").resolve()
    profile.mkdir(parents=True, exist_ok=True)
    if not b._read_cdp_version(9332):
        proc = b._launch_brave_debug(b._find_brave(bc.get("executable_path") or None), profile, 9332, "about:blank")
        b._wait_for_cdp(9332, proc)
    with sync_playwright() as p:
        dst = p.chromium.connect_over_cdp("http://127.0.0.1:9332")
        signed_in = bool({c["name"] for c in dst.contexts[0].cookies("https://www.indeed.com")} & {"SHOE", "PPID"})
        cookies = []
        if not signed_in and b._read_cdp_version(9331):
            src = p.chromium.connect_over_cdp("http://127.0.0.1:9331")
            cookies = [c for c in src.contexts[0].cookies() if "indeed.com" in c["domain"]]
        ctx = dst.contexts[0]
        if cookies:
            ctx.add_cookies(cookies)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://profile.indeed.com/", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(4000)
        signed = "secure.indeed.com/auth" not in page.url and "login" not in page.url
        print(f"{len(cookies)} Indeed çerezi kopyalandı; 9332 oturumu: {'AÇIK' if signed else 'YOK - pencerede giriş yap'} ({page.url[:80]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
