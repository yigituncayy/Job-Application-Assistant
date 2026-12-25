"""Run one existing external job, capturing the actual browser at form boundaries.

Uses the production LinkedIn resolver and ATS processor, with the saved job's
metadata. Never drains the backlog. Manual checkpoints stay visible for review.
"""
from __future__ import annotations

import argparse
import time
import base64
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright
from external_main import _deep_merge
from app import obs, settings
from app.external.database import ExternalDatabase
from urllib.parse import parse_qsl, urlsplit

from app.external.local_fallback import LocalFallbackProcessor, workday_in_english
from app.external.local_engine.form_engine import FormEngine


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    parser.add_argument("--endpoint", default="http://127.0.0.1:9331")
    parser.add_argument("--linkedin", action="store_true")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--unattended", action="store_true",
                        help="Run as mode 3: no prompt waits, stuck states end or go to the page agent.")
    parser.add_argument("--review", action="store_true",
                        help="Stop before the final Submit until submit_review.txt says send / :skip / :refill.")
    args = parser.parse_args()
    obs.setup("external")
    config = _deep_merge(settings.load(ROOT / "config.json"),
                         settings.load(ROOT / "external_config.json"))
    if args.review:
        config.setdefault("local_fallback", {})["review_before_submit"] = True
    folder = ROOT / "data" / "live_audit" / (datetime.now().strftime("%Y%m%d_%H%M%S_") + args.job_id)
    folder.mkdir(parents=True, exist_ok=True)
    db = ExternalDatabase(ROOT / "data" / "external_apply.db")
    row = db.get_job(args.job_id)
    if row is None:
        raise SystemExit("Job must already exist in the external tracking store")
    if str(row["status"]) in {"LOCAL_APPLIED", "ALREADY_APPLIED", "SHORTLIST_APPLIED"}:
        raise SystemExit("Already submitted; refusing a duplicate live audit")
    counter = 0

    def capture(page, stage):
        nonlocal counter
        counter += 1
        stem = folder / f"{counter:02d}_{stage}"
        page.bring_to_front()
        try:
            page.screenshot(path=str(stem.with_suffix(".png")), full_page=True, timeout=5000)
        except Exception:
            cdp = page.context.new_cdp_session(page)
            try:
                result = cdp.send("Page.captureScreenshot", {"captureBeyondViewport": True})
                stem.with_suffix(".png").write_bytes(base64.b64decode(result["data"]))
            finally:
                cdp.detach()
        try:
            stem.with_suffix(".html").write_text(page.content(), encoding="utf-8")
        except Exception:  # a navigating page has no content yet; the shot is enough
            pass
        obs.event("audit.live_capture", stage=stage, url=page.url, path=str(stem.with_suffix(".png")))
        print(f"[LIVE-CAPTURE] {stem.with_suffix('.png')}", flush=True)

    original_fill = FormEngine.fill_visible_form
    for method_name in ("_clear_obvious_semantic_corruption", "_clear_stale_current_employment_values", "_select_scope", "_write_target_identity_ok"):
        original_method = getattr(FormEngine, method_name)
        def measured(self, *a, _method=original_method, _name=method_name, **kw):
            started = time.perf_counter()
            print(f"[LIVE-CALL] {_name}", flush=True)
            result = _method(self, *a, **kw)
            print(f"[LIVE-TIME] {_name} {time.perf_counter()-started:.3f}s", flush=True)
            if _name == "_write_target_identity_ok" and not result:
                print("[LIVE-IDENTITY]", a[1], a[0].evaluate("e => ({id:e.id,label:e.getAttribute('aria-label'),html:e.outerHTML})"), flush=True)
            return result
        setattr(FormEngine, method_name, measured)

    def observed_fill(form, *a, **kw):
        capture(form.page, "before_form")
        try:
            return original_fill(form, *a, **kw)
        finally:
            if not form.page.is_closed():
                capture(form.page, "after_form")

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(args.endpoint, timeout=10000)
        context = browser.contexts[0]
        # The engine's own guard: an unasked file chooser never reaches Windows.
        from app.browser import _guard_file_chooser
        context.on("page", _guard_file_chooser)
        for open_page in context.pages:
            _guard_file_chooser(open_page)
        page = context.new_page()
        page.bring_to_front()
        print(f"[LIVE-START] {args.job_id}", flush=True)
        url = str(row["final_url"] or row["external_url"])
        processor = None
        try:
            if args.linkedin:
                from app.external.linkedin_scanner import ExternalLinkedInScanner
                page.goto(str(row["linkedin_url"] or f"https://www.linkedin.com/jobs/view/{args.job_id}/"), wait_until="domcontentloaded", timeout=20000)
                page.bring_to_front()
                page.locator(".jobs-apply-button").first.wait_for(timeout=15000)
                capture(page, "linkedin")
                scanner = ExternalLinkedInScanner(page, db, None, config, ROOT, local_handler=None)
                scanner.search_page = page
                scanner.search_template_url = ""
                url = scanner._resolve_external_from_selected_detail(args.job_id)
                if not url:
                    raise RuntimeError("LinkedIn did not resolve an external Apply destination")
            try:
                try:
                    page.goto(workday_in_english(url), wait_until="domcontentloaded", timeout=20000)
                except Exception as exc:
                    # A click tracker that aborts carries the posting's address.
                    inner = [v for _k, v in parse_qsl(urlsplit(url).query) if v.startswith("http")]
                    if "ERR_ABORTED" not in str(exc) or not inner:
                        raise
                    page.goto(inner[0], wait_until="domcontentloaded", timeout=20000)
            except Exception:
                # A tab whose site never answers blocks every later connection
                # to the browser (two jobs lost behind it, 2026-12-25).
                page.close()
                raise
            capture(page, "entry")
            if args.inspect:
                print(page.locator("body").inner_text()[:15000])
                return
            processor = LocalFallbackProcessor(context, db, config, ROOT)
            if args.unattended:
                from app.external import unattended
                guard = unattended.Guard(config, folder / "unattended", cdp_endpoint=args.endpoint)
                unattended.install(guard)
                processor.unattended = guard
                guard.start(cancel_event=processor._hot_skip_event)
            FormEngine.fill_visible_form = observed_fill
            print("[LIVE-RESULT]", processor._run_one(row, page=page), flush=True)
            if not page.is_closed():
                capture(page, "result")
        finally:
            FormEngine.fill_visible_form = original_fill
            if processor is not None:
                processor.close()
            db.close()


if __name__ == "__main__":
    main()
