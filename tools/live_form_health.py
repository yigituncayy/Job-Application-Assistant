"""Inspect or fill one already-open ATS form with the production FormEngine.

Captures the real DOM and screenshots before/after. Inspect is read-only;
--fill writes the current form; --watch runs the generic flow through Next but
stops at its final Submit phase; --run includes Submit. Never drains the queue.
Run again after a source edit to load the new modules.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright
from app import obs, settings
from app.external.database import ExternalDatabase
from app.external.local_fallback import LocalFallbackProcessor
from app.external.local_engine.ats.router import build_adapter
from app.external.local_engine.models import JobContext
from external_main import _deep_merge


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="Unique URL substring of the already-open tab")
    parser.add_argument("--fill", action="store_true")
    parser.add_argument("--watch", action="store_true", help="Trace the full generic flow, stopping before final Submit.")
    parser.add_argument(
        "--run", action="store_true",
        help="Drive the real adapter flow on this tab, Next/Submit included.",
    )
    parser.add_argument(
        "--shots", action="store_true",
        help="Screenshot the page after every single field write. Slower, and "
             "the only way to SEE what a widget did with an answer instead of "
             "inferring it from a log line.",
    )
    parser.add_argument(
        "--step", action="store_true",
        help="Run only the adapter's own per-step work (Workday My Information / "
             "My Experience, join screens) on this page, then stop.",
    )
    parser.add_argument("--docs", action="store_true",
                        help="Only run the documents-first pass (CV, cover letter, photo).")
    parser.add_argument("--history", action="store_true",
                        help="After --fill, open history rows (Add work experience/education) and fill them, like the fill phase does.")
    parser.add_argument("--rows", action="store_true",
                        help="Print how each field maps to experience/education/language rows.")
    parser.add_argument("--gate", action="store_true",
                        help="Only run the read-only submit gate on the page as it is.")
    parser.add_argument("--profile", action="store_true",
                        help="Charge every Playwright call and sleep to its app/ call site.")
    parser.add_argument("--write", action="append", default=[],
                        help="KEY=ANSWER: write one field through the engine (fill_field + recovery) and print the live state.")
    parser.add_argument("--title", default="")
    parser.add_argument("--company", default="")
    parser.add_argument("--location", default="")
    parser.add_argument("--endpoint", default="http://127.0.0.1:9331")
    parser.add_argument("--tab", type=int, default=None,
                        help="Index among matching tabs when the URL is open twice.")
    parser.add_argument("--press", action="append", default=[],
                        help="With --headless: press the button with this name first (opens the form). Repeatable.")
    parser.add_argument("--headless", action="store_true",
                        help="host is a full URL: open it in a hidden browser of its own (no tab of yours is"
                             " touched, several can run at once). Never submits: --run is refused.")
    args = parser.parse_args()
    if args.headless and (args.run or not args.host.startswith("http")):
        parser.error("--headless needs a full URL and cannot be combined with --run")
    obs.setup("external")
    config = _deep_merge(
        settings.load(ROOT / "config.json"),
        settings.load(ROOT / "external_config.json"),
    )
    folder = ROOT / "data" / "live_health" / datetime.now().strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        if args.headless:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1400, "height": 1000}, locale="en-US")
        else:
            browser = pw.chromium.connect_over_cdp(args.endpoint, timeout=10000)
            context = browser.contexts[0]
        # The engine's own guard: a chooser no upload asked for is closed
        # before Windows draws it (an unwrapped click left "Open" up).
        from app.browser import _guard_file_chooser
        context.on("page", _guard_file_chooser)
        for open_page in context.pages:
            _guard_file_chooser(open_page)
        if args.headless:
            fresh = context.new_page()
            fresh.goto(args.host, wait_until="domcontentloaded", timeout=45000)
            fresh.wait_for_timeout(5000)
            for name in args.press:
                fresh.get_by_role("button", name=name).first.click(timeout=8000)
                fresh.wait_for_timeout(4000)
            pages = [fresh]
        else:
            pages = [page for page in context.pages if args.host in page.url]
        if args.tab is not None and 0 <= args.tab < len(pages):
            pages = [pages[args.tab]]
        if len(pages) != 1:
            raise SystemExit(f"Expected one matching tab, found {len(pages)} (use --tab N)")
        page = pages[0]
        page.set_default_timeout(8000)
        db = ExternalDatabase(ROOT / "data" / "external_apply.db")
        processor = LocalFallbackProcessor(context, db, config, ROOT)
        adapter = None
        metrics = {}

        def capture(stage):
            page.bring_to_front()
            try:
                page.screenshot(path=str(folder / f"{stage}.png"), full_page=True, timeout=5000)
            except Exception:
                session = context.new_cdp_session(page)
                try:
                    image = session.send("Page.captureScreenshot", {"captureBeyondViewport": True})
                    (folder / f"{stage}.png").write_bytes(base64.b64decode(image["data"]))
                finally:
                    session.detach()
            (folder / f"{stage}.html").write_text(__import__("app.external.local_engine.debug_capture", fromlist=["x"]).mask_password_values(page.content()), encoding="utf-8")
            if adapter is not None:
                fields = adapter.form.extract_fields()
                rows = [
                    {key: getattr(field, key, None) for key in (
                        "key", "label", "kind", "required", "value", "options",
                        "date_part", "error", "context_text", "valid", "answered",
                    )}
                    for field in fields
                ]
                # A password is never written to a capture or the console.
                for row in rows:
                    if str(row.get("kind") or "").casefold() == "password" and row.get("value"):
                        row["value"] = "***"
                (folder / f"{stage}.json").write_text(
                    json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8",
                )
                print(f"[FIELDS] {stage}: " + json.dumps(rows, ensure_ascii=False), flush=True)
            print(f"[LIVE-CAPTURE] {folder / (stage + '.png')}", flush=True)

        try:
            capture("initial")
            app_config, profile = processor._build_runtime()
            job = JobContext(
                job_id="live_health_" + (args.host.split("/")[2] if args.headless else args.host),
                title=args.title or page.title(), company=args.company,
                location=args.location, external_url=page.url,
            )
            adapter = build_adapter(
                page, job, processor._get_memory_db(app_config), profile,
                app_config, processor.debug,
            )
            form = adapter.form
            # Same canonical profile the real run hands the form engine
            # (local_fallback._run_one); without it every facts.* policy was
            # silently missing here and the model answered in its place.
            form.profile_data = processor._profile_data()
            for method_name in ("extract_fields", "_live_control_state", "_verify_field",
                                "fill_field", "_reassert_damaged_answers", "_wait_for_field_commit",
                                "_agent_prepare_field", "_rescue_core_contact_fields",
                                "_rescue_profile_identity_fields", "_select_scope"):
                original = getattr(form, method_name)
                def measured(*args, _fn=original, _name=method_name, **kwargs):
                    start = time.perf_counter()
                    try:
                        return _fn(*args, **kwargs)
                    finally:
                        stat = metrics.setdefault(_name, {"calls": 0, "seconds": 0.0})
                        stat["calls"] += 1
                        stat["seconds"] += time.perf_counter() - start
                setattr(form, method_name, measured)
            # THE SUBMIT BOUNDARY, MEASURED. After the press the run is only
            # these calls; a site the bot "cannot submit" is one of them
            # spending the applicant's patience.
            for owner, names in ((adapter, ("check_security", "_snapshot", "_capture_before_transition",
                                            "click_and_wait", "success_evidence",
                                            "wait_for_submission_outcome")),
                                 (form, ("validation_required_issues_all_scopes",
                                         "hard_required_dom_issues", "fill_visible_form"))):
                for method_name in names:
                    original = getattr(owner, method_name, None)
                    if original is None:
                        continue
                    def measured_submit(*args, _fn=original, _name=method_name, **kwargs):
                        start = time.perf_counter()
                        try:
                            return _fn(*args, **kwargs)
                        finally:
                            spent = time.perf_counter() - start
                            stat = metrics.setdefault(_name, {"calls": 0, "seconds": 0.0})
                            stat["calls"] += 1
                            stat["seconds"] += spent
                            if spent > 0.25 or _name in ("click_and_wait", "wait_for_submission_outcome"):
                                print(f"[TIMING] {_name}: {spent:.3f}s", flush=True)
                    setattr(owner, method_name, measured_submit)
            if args.watch or args.run:
                # Adapters that drive their own screens (join.com) stop on the
                # final send too.
                if args.watch:
                    adapter.stop_before_final_submit = True
                from app.external.local_engine.ats.flow import sequencer
                from app.external.local_engine.exceptions import ManualCheckpoint
                from dataclasses import replace
                def trace_phase(fn, name):
                    def execute(run):
                        print(f"[PHASE START] {name}", flush=True)
                        if args.watch and name == "submit" and run.submit_like:
                            raise ManualCheckpoint("Live watch stopped before final Submit", code="watch_before_submit")
                        # A "Next" INTO "DONE" SENDS IT: PeopleHR's step 3 of
                        # "Personal / Questions / Files / Done" sent a real
                        # application from a watch run (FIMBank, 2026-12-22).
                        if args.watch and name == "submit" and re.search(
                                r"(?i)\n\s*(?:\d+\s*\n?\s*)?(?:done|finished|complete[d]?|thank you|confirmation)\s*(?:\n|$)",
                                str(adapter.page.evaluate("() => document.body.innerText") or "")) \
                                and adapter.page.locator("input[type=file]").count():
                            raise ManualCheckpoint("Live watch stopped: the next step is Done", code="watch_before_submit")
                        start = time.perf_counter()
                        try:
                            return fn(run)
                        finally:
                            print(f"[PHASE END] {name}: {time.perf_counter()-start:.3f}s", flush=True)
                    return execute
                sequencer.PHASES = tuple(replace(phase, execute=trace_phase(phase.execute, phase.name)) for phase in sequencer.PHASES)
            # THE PAUSE KEY (P) HAS TO WORK HERE TOO. Without the processor's
            # cancellation hook the live diagnostic was the one place the
            # pause could not be tested: the key toggled a flag nothing read,
            # so a manual takeover on a real form could only be tried by
            # running the whole queue.
            processor._track_job_page(page)
            processor._current_adapter = adapter
            processor._current_job = job
            processor._current_job_id = job.job_id
            adapter.cancel_check = processor._check_hot_skip
            form.cancel_check = processor._check_hot_skip
            form.defer_unknown_required_to_ai = bool(processor._ai.enabled)
            if processor._ai.enabled:
                form.ai_field_resolver = lambda field: processor._ai_resolve_field(field, job, job.job_id, page)
                form.ai_field_action_resolver = lambda field, state: processor._ai_resolve_field_action(field, state, job, job.job_id, page)
                form.ai_answer_meta_provider = lambda: dict(processor._ai.last_answer_meta or {})
            if args.step:
                adapter.before_step()
                capture("after_step")
            elif args.fill and not args.run:
                # The adapter's own per-step work (an ATS screen of its own,
                # a CV parser to feed) happens before the shared field pass in
                # a real run, so it happens before it here too.
                adapter.before_step()
                capture("before")
            else:
                capture("before")

            if args.shots:
                # WATCH THE PAGE, NOT THE LOG. A swallowed failure and a
                # committed selection produce the same silence in a log; they
                # look nothing alike on screen.
                shots = folder / "steps"
                shots.mkdir(exist_ok=True)
                counter = {"n": 0}
                original_fill_field = form.fill_field

                def fill_field_with_shot(field, answer):
                    counter["n"] += 1
                    index = counter["n"]
                    label = "".join(
                        ch if ch.isalnum() else "_" for ch in str(field.label or field.key)
                    )[:40]
                    try:
                        original_fill_field(field, answer)
                    finally:
                        try:
                            page.screenshot(
                                path=str(shots / f"{index:02d}_{label}.png"), timeout=4000
                            )
                        except Exception:
                            pass
                        print(
                            f"[STEP {index:02d}] {str(field.label or field.key)[:50]} "
                            # A password never reaches the console or the run log.
                            f"<- {'***' if field.kind == 'password' or 'password' in str(field.label or '').casefold() else str(answer)[:40]}",
                            flush=True,
                        )

                form.fill_field = fill_field_with_shot

            if args.docs:
                if args.profile:
                    from tools import pw_profile
                    pw_profile.install(); pw_profile.reset(); pw_profile.stamp_stdout()
                form.extract_fields()
                print("[DOCS-FILES]", form.files.resume, getattr(form.files, "cover_letter_file", None), getattr(form, "_documents_first_done", None), flush=True)
                if os.environ.get("PROBE_RESUME"):
                    _t = time.perf_counter()
                    print("[RESUME-PROBE]", form.try_resume_upload_via_button(), f"{time.perf_counter() - _t:.2f}s", flush=True)
                print("[DOCS]", form.documents_first_pass(), flush=True)
            for spec in args.write:
                key, _, answer = spec.partition("=")
                fields = form.extract_fields()
                target = next((f for f in fields if f.key == key), None)
                if target is None:
                    print(f"[WRITE] {key}: alan yok", flush=True)
                    continue
                print(f"[WRITE] {key} {target.kind} {target.label[:60]!r} <- {answer!r}", flush=True)
                try:
                    form._fill_field_with_recovery(target, answer)
                    print("[WRITE] ok", flush=True)
                except Exception as exc:  # noqa: BLE001
                    print(f"[WRITE] FAILED {type(exc).__name__}: {exc}", flush=True)
                print("[WRITE] live state:", form._live_control_state(target), flush=True)
            if args.rows:
                fields = form.extract_fields()
                row_map = form._repeat_row_map()
                print("[ROWS-MAP]", json.dumps(row_map, ensure_ascii=False)[:3000], flush=True)
                for f in fields:
                    info = row_map.get(str(f.key)) or form._editor_info(f)
                    kind = form._repeat_section_kind(info) if info else ""
                    role = form._repeat_field_role(kind, f) if kind else ""
                    print(f"[ROW] {f.key} {f.kind} {str(f.label)[:50]!r} kind={kind!r} role={role!r} "
                          f"info={json.dumps(info, ensure_ascii=False)[:300] if info else None}", flush=True)
                print("[ROWS-SHOWN] work", form._repeat_rows_shown("work_experience"),
                      "edu", form._repeat_rows_shown("education"), flush=True)
                print("[ADD-BUTTON] work", form._mark_section_add_button("work_history"),
                      "edu", form._mark_section_add_button("education"), flush=True)
            if args.gate:
                form.extract_fields()
                print("[GATE]", form.hard_required_dom_issues(), flush=True)
                print("[COVERAGE]", form.application_coverage_issues(), flush=True)
                print("[REQUIRED]", [f.label for f in form.required_unanswered()], flush=True)
            if args.profile:
                from tools import pw_profile
                pw_profile.install()
                pw_profile.reset()
                pw_profile.stamp_stdout()
            if args.fill:
                if args.profile:
                    filled_count = pw_profile.cprofiled(
                        form.fill_visible_form, str(folder / "fill.prof"))
                else:
                    filled_count = form.fill_visible_form()
                print("[FILL]", filled_count, flush=True)
                capture("after")
                print("[LIVE-REQUIRED]", form.hard_required_dom_issues(), flush=True)
                print("[COVERAGE]", form.application_coverage_issues(), flush=True)
                if args.history:
                    for round_no in range(10):
                        if not form.handle_structured_history():
                            print(f"[HISTORY] done after {round_no} rows", flush=True)
                            break
                        print(f"[HISTORY] row opened ({round_no + 1}); filling", flush=True)
                        print("[FILL]", form.fill_visible_form(), flush=True)
                    capture("after_history")
                    print("[LIVE-REQUIRED]", form.hard_required_dom_issues(), flush=True)
            if args.run or args.watch:
                result = adapter.run()
                print(f"[RESULT] {result.status}: {result.message}", flush=True)
                print(f"[CONFIRMATION] {result.confirmation}", flush=True)
                capture("after_run")
        finally:
            if args.profile:
                from tools import pw_profile
                print(pw_profile.report(), flush=True)
            print("[METRICS inclusive; nested times overlap] " + json.dumps(metrics), flush=True)
            (folder / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            try:
                if adapter is not None and not page.is_closed():
                    capture("final")
            finally:
                processor.close()
                db.close()


if __name__ == "__main__":
    main()
