from __future__ import annotations

import re
import socket
import sys
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright
from app.browser import background_page, launch_browser, page_answers
from .database import ExternalDatabase
from .linkedin_scanner import ExternalLinkedInScanner, ScanStats
from .. import obs


#: The tab the search runs in, then any other page of the job site itself
#: (never its application pages).
_SEARCH_TAB = re.compile(r"^https?://(?:[\w-]+\.)*(?:linkedin\.com/jobs/search|indeed\.[a-z.]+/(?:jobs|q-))", re.I)
_SOURCE_TAB = re.compile(
    r"^https?://(?:(?:[\w-]+\.)*linkedin\.com/(?!.*apply)|(?!smartapply|apply)(?:[\w-]+\.)?indeed\.[a-z.]+/(?!.*apply))", re.I)


class ExternalRunner:
    def __init__(self, config: dict[str, Any], project_root: Path) -> None:
        self.config=config; self.project_root=project_root
        self.db_path=project_root/"data"/"external_apply.db"
        self.external_cfg=config.get("external",{})

    def run(self) -> int:
        db=ExternalDatabase(self.db_path)
        shortlist_enabled = bool(self.config.get("shortlist", {}).get("enabled", False))
        bridge = None
        if shortlist_enabled:
            from .shortlist_bridge import ShortlistBridge
            bridge = ShortlistBridge(self.config, db, self.project_root)
        else:
            print("[SHORTLIST] DISABLED — yalnızca Local ATS kullanılacak.")
        session=None; processor=None; guard=None
        try:
            with sync_playwright() as playwright:
                session=launch_browser(playwright,self.config,self.project_root)
                page=self._live_page(session.context)
                if bool(self.config.get("local_fallback", {}).get("enabled", True)):
                    from .local_fallback import LocalFallbackProcessor
                    processor=LocalFallbackProcessor(
                        session.context, db, self.config, self.project_root
                    )
                # V59 ROOT FIX: keep reading the legacy config for backward
                # compatibility/diagnostics, but DO NOT let it suppress the menu.
                # The actual runtime choice is always asked on every External run.
                source_mode = str(
                    self.external_cfg.get("source_mode", "linkedin_scan")
                ).strip().casefold()
                if source_mode not in {"linkedin_scan", "open_tabs", "ask"}:
                    source_mode = "linkedin_scan"
                self._menu_ask = lambda prompt: self._menu_input(prompt, processor, session)
                source_mode = self._cli_mode() or self._ask_source_mode(self._menu_ask)
                # The tab is chosen AFTER the menu: the operator closes the
                # blank tabs while it waits, and the one picked at launch was
                # often among them (TargetClosedError on the first goto).
                page = self._live_page(session.context)

                if source_mode == "unattended_fg":
                    from app.browser import enable_foreground_mode
                    enable_foreground_mode()
                    print("[MOD 4] tarayıcı ön planda çalışacak; ekran ve uyku kapanmaz.")
                    source_mode = "unattended"
                if self.config.get("_source") == "indeed":
                    if source_mode == "unattended":
                        return self._hand_off_indeed(session)
                    if processor is None:
                        print("Local ATS motoru kapalı; Indeed kaynağı çalışamaz.")
                        return 2
                    guard = self._attended_guard(processor, session)
                    return self._run_indeed(page, db, processor)
                if source_mode == "unattended":
                    return self._hand_off_unattended(page, db, bridge, session)

                if source_mode == "open_tabs":
                    if processor is None:
                        print("Local ATS motoru kapalı; açık sekme modu çalışamaz.")
                        return 2
                    # V57: kullanıcı sekmeleri External'ı başlatmadan önce açar.
                    # İkinci bir ENTER kapısı yok; başlangıç snapshot'ı doğrudan
                    # alınır ve yalnız o root sekmeler işlenir.
                    processor.process_open_tabs()
                    return 0

                scanner=ExternalLinkedInScanner(
                    page,
                    db,
                    bridge,
                    self.config,
                    self.project_root,
                    local_handler=(
                        processor.process_job if processor is not None else None
                    ),
                )
                scanner.menu_input = self._menu_ask
                scanner.open_start_page(); scanner.wait_for_user_setup(self._cli_search_url())
                if processor is not None:
                    # The search's own location prices a job whose card
                    # names no country ("Remote").
                    processor.search_location_provider = scanner.search_location
                    # Mode 1 gets the same per-job record, report and loop
                    # limits as mode 3; the operator's prompts stay.
                    from . import unattended
                    guard = unattended.Guard(
                        self.config, unattended.new_run_dir(self.project_root, "m1"),
                        cdp_endpoint=session.endpoint, attended=True,
                    )
                    unattended.install(guard)
                    processor.unattended = guard
                    guard.start(cancel_event=processor._hot_skip_event)
                    print(f"[RAPOR] ilan kayıtları ve rapor: {guard.run_dir}")
                total=ScanStats()
                recoveries=0
                while True:
                  try:
                    self._scan_until_done(scanner,total,shortlist_enabled,bridge,db)
                    break
                  except KeyboardInterrupt:
                    raise
                  except Exception as exc:
                    # A DROPPED CONNECTION IS NOT THE END OF THE RUN EITHER. The
                    # LinkedIn results page failed with ERR_INTERNET_DISCONNECTED
                    # and the whole program exited. Wait for the network, then
                    # return to the same results page.
                    if (
                        re.search(r"ERR_(?:INTERNET_DISCONNECTED|NETWORK_CHANGED|NAME_NOT_RESOLVED|CONNECTION_\w+|ADDRESS_UNREACHABLE)", str(exc))
                        and recoveries < 6
                        and self._wait_for_network()
                    ):
                        recoveries += 1
                        obs.event("network.recovered", level="WARNING", attempt=recoveries)
                        print(f"\n[RECOVERY] İnternet geri geldi; tarama kaldığı yerden sürüyor ({recoveries}/6).")
                        continue
                    # A BROWSER THAT DIED IS NOT THE END OF THE RUN. Brave went
                    # away mid-application (talemetry, step 3) and took the
                    # LinkedIn tab with it; the whole program exited on
                    # "LinkedIn Search sekmesi kapatildi". Relaunch it, return
                    # to the same results page and carry on -- the database
                    # already knows every advert that was handled.
                    if (
                        self._browser_alive(session)
                        or recoveries>=3
                        or not scanner.search_template_url
                    ):
                        raise
                    recoveries+=1
                    print(
                        f"\n[RECOVERY] Tarayıcı kapandı ({type(exc).__name__}); "
                        f"yeniden açılıyor ({recoveries}/3). Durdurmak için Ctrl+C."
                    )
                    obs.event("browser.relaunched", level="WARNING", attempt=recoveries,
                              error=f"{type(exc).__name__}: {exc}"[:300])
                    session,processor=self._relaunch(playwright,session,processor,db)
                    if guard is not None and processor is not None:
                        processor.unattended = guard
                        guard.cancel_event = processor._hot_skip_event
                        guard.cdp_endpoint = session.endpoint.rstrip("/")
                    page=self._live_page(session.context)
                    scanner.reattach(
                        page, processor.process_job if processor is not None else None,
                    )
                self._print_stats(total,db); return 0
        except KeyboardInterrupt:
            print("\nExternal Apply durduruldu."); return 130
        except Exception as exc:
            print(f"\nEXTERNAL PROGRAM HATASI: {type(exc).__name__}: {exc}"); return 1
        finally:
            if guard is not None:
                guard.stop()
                print(f"[RAPOR] {guard.run_dir / 'report.md'}")
            if processor is not None:
                try: processor.close()
                except Exception as _obs_exc: obs.swallowed(_obs_exc, "run")
            if bridge is not None:
                bridge.close()
            if session is not None: session.close()
            db.close()

    @staticmethod
    def _live_page(context):
        """The job site's own tab, else a blank one, else a new one.

        NEVER ANOTHER OPEN PAGE: the caller navigates this tab to the search.
        "The last real tab" was a filled application waiting for its CAPTCHA,
        and a restart opened LinkedIn over it (2026-12-26). A closed tab can
        still be listed until the event queue is pumped, so each candidate is
        asked to answer.
        """
        def alive(p) -> bool:
            # Bounded: one hung tab must not hang the recovery (page_answers).
            return page_answers(p)

        pages = [p for p in list(context.pages) if alive(p)]
        blank = lambda p: str(p.url or "").split(":", 1)[0] in {"about", "chrome", "brave", "edge"} or not p.url
        search = [p for p in pages if _SEARCH_TAB.search(str(p.url or ""))]
        source = [p for p in pages if _SOURCE_TAB.search(str(p.url or ""))]
        page = (search or source or [p for p in pages if blank(p)] or [None])[-1]
        if page is None:
            page = background_page(context)
        try:
            page.bring_to_front()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "runner.live_page.front")
        return page

    def _hand_off_unattended(self, page, db, bridge, session) -> int:
        """Mode 3: the operator sets the search once; a supervised child runs it."""
        from . import unattended

        scanner = ExternalLinkedInScanner(page, db, bridge, self.config, self.project_root)
        scanner.menu_input = getattr(self, "_menu_ask", None)
        scanner.open_start_page(); scanner.wait_for_user_setup(self._cli_search_url())
        run_dir = unattended.new_run_dir(self.project_root)
        guard_state = {
            "search_url": scanner.search_template_url,
            "resume_url": scanner.search_template_url,
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        (run_dir / "state.json").write_text(__import__("json").dumps(guard_state, ensure_ascii=False, indent=1), encoding="utf-8")
        # The child reconnects to this Brave: closing the session here must
        # only disconnect, never end the browser.
        session.launched_by_us = False
        self.unattended_run_dir = run_dir
        return unattended.EXIT_HANDOFF

    def run_unattended_child(self, run_dir: Path) -> int:
        """The unattended run itself (a child of ``unattended.supervise``)."""
        from . import unattended

        self.config = unattended.apply_overrides(self.config)
        self.external_cfg = self.config.get("external", {})
        db = ExternalDatabase(self.db_path)
        session = None; processor = None; guard = None
        try:
            with sync_playwright() as playwright:
                session = launch_browser(playwright, self.config, self.project_root)
                from .local_fallback import LocalFallbackProcessor
                processor = LocalFallbackProcessor(session.context, db, self.config, self.project_root)
                guard = unattended.Guard(self.config, run_dir, cdp_endpoint=session.endpoint)
                try:
                    from .local_engine.account_registry import AccountRegistry
                    added = AccountRegistry(self.db_path).backfill_from_submissions(db.conn)
                    if added:
                        print(f"[HESAP-DB] {added} başvurulmuş portal hesap kaydına eklendi (kayıt yerine giriş yapılacak)")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "runner.account_backfill")
                unattended.install(guard)
                processor.unattended = guard
                guard.start(cancel_event=processor._hot_skip_event)
                if str(guard.state.get("source") or "") == "indeed":
                    return self._indeed_child(playwright, session, processor, guard, db)
                url = str(guard.state.get("resume_url") or guard.state.get("search_url") or "")
                if not url:
                    print("[GÖZETİMSİZ] kayıtlı LinkedIn araması yok; çalışma başlatılamıyor.")
                    return 2
                page = self._live_page(session.context)
                scanner = ExternalLinkedInScanner(
                    page, db, None, self.config, self.project_root, local_handler=processor.process_job,
                )
                # A restarted child keeps the rotation where it was (keyword,
                # region): the resume URL is the locked search of the moment it
                # stopped. Easy Apply's filter is never part of it, and a search
                # with no role/region (LinkedIn's bare "keywords=jobs") is made
                # one (unattended_search).
                locked = scanner.unattended_search(scanner.without_easy_apply_filter(url))
                if scanner.filter_state(locked) == scanner.filter_state(url):
                    locked = url  # same search: keep the page it stopped on
                else:
                    url = locked
                scanner.search_template_url = url
                scanner.lock_filters(locked)
                scanner.reattach(page, processor.process_job)
                processor.search_location_provider = scanner.search_location
                scanner.between_jobs_hook = processor.between_jobs
                print("[GÖZETİMSİZ] R: kayıt CAPTCHA'larını tikledikten sonra bu pencerede R'ye bas; kayıt sekmeleri sırayla bitirilir.")
                guard.resume_url_provider = lambda: scanner.search_template_url
                # NO RETRY PASS BETWEEN SEARCHES (user, 2026-11-11): failed jobs
                # rest a week and are tried again only when a search meets them
                # again; the run keeps reading new postings.
                self._end_of_results_hook = None
                print(f"[GÖZETİMSİZ] başladı; sınırlar: ilan {guard.s['job_budget_seconds']} sn, "
                      f"ilerlemesiz {guard.s['stall_seconds']} sn, alan {guard.s['field_budget_seconds']} sn, "
                      f"AI {guard.s['ai_calls_per_job']} çağrı/{guard.s['ai_seconds_per_job']} sn. Rapor: {run_dir}")
                total = ScanStats()
                recoveries = 0
                while True:
                    try:
                        self._scan_until_done(scanner, total, False, None, db)
                        break
                    except KeyboardInterrupt:
                        raise
                    except Exception as exc:  # noqa: BLE001 - nobody is there to restart it
                        recoveries += 1
                        obs.error("unattended.scan_error", exc=exc, attempt=recoveries)
                        if recoveries > 30:
                            raise
                        if re.search(r"ERR_(?:INTERNET_DISCONNECTED|NETWORK_CHANGED|NAME_NOT_RESOLVED|CONNECTION_\w+|ADDRESS_UNREACHABLE)", str(exc)):
                            self._wait_for_network()
                        if not self._browser_alive(session):
                            print(f"\n[GÖZETİMSİZ] tarayıcı yanıt vermiyor; yeniden açılıyor ({recoveries}).")
                            session, processor = self._relaunch(playwright, session, processor, db)
                            processor.unattended = guard
                            guard.cancel_event = processor._hot_skip_event
                            guard.cdp_endpoint = session.endpoint.rstrip("/")
                            guard.captcha_tabs = []
                        else:
                            print(f"\n[GÖZETİMSİZ] tarama hatası ({type(exc).__name__}); arama sayfasına dönülüyor ({recoveries}).")
                        page = self._live_page(session.context)
                        scanner.reattach(page, processor.process_job if processor is not None else None)
                        time.sleep(5)
                guard.stop_reason = guard.stop_reason or "arama sonuçları bitti"
                return 0
        except unattended.UnattendedStop as stop:
            if guard is not None:
                guard.stop_reason = stop.reason
                guard.save_state(stop_reason=stop.reason)
            print(f"\n[GÖZETİMSİZ] çalışma bitti: {stop.reason}")
            return 0
        except KeyboardInterrupt:
            if guard is not None:
                guard.stop_reason = "kullanıcı durdurdu (Ctrl+C)"
                guard.save_state(stop_reason=guard.stop_reason)
            print("\nGözetimsiz çalışma durduruldu.")
            return 130
        except Exception as exc:  # noqa: BLE001
            obs.error("unattended.child_crash", exc=exc)
            print(f"\nGÖZETİMSİZ HATA: {type(exc).__name__}: {exc}")
            return 1
        finally:
            if guard is not None:
                guard.stop()
                print(f"[GÖZETİMSİZ] rapor: {guard.run_dir / 'report.md'}")
            if processor is not None:
                try: processor.close()
                except Exception as _obs_exc: obs.swallowed(_obs_exc, "unattended.close")
            if session is not None:
                session.launched_by_us = False
                session.close()
            db.close()

    # -- Indeed (second source, user 2026-11-28) ------------------------------
    def _attended_guard(self, processor, session):
        from . import unattended
        guard = unattended.Guard(
            self.config, unattended.new_run_dir(self.project_root, "indeed_m1"),
            cdp_endpoint=session.endpoint, attended=True,
        )
        unattended.install(guard)
        processor.unattended = guard
        guard.start(cancel_event=processor._hot_skip_event)
        print(f"[RAPOR] ilan kayıtları ve rapor: {guard.run_dir}")
        return guard

    def _indeed_scanner(self, page, db, processor):
        from .indeed_scanner import IndeedScanner
        processor.job_source = "indeed"
        scanner = IndeedScanner(page, db, self.config, local_handler=processor.process_job)
        processor.search_location_provider = scanner.search_location
        scanner.between_jobs_hook = processor.between_jobs
        return scanner

    def _hand_off_indeed(self, session) -> int:
        """Mode 3/4 on Indeed: no search to set up; the rotation starts at once."""
        from . import unattended
        from .indeed_scanner import IndeedScanner

        url = IndeedScanner(None, None, self.config).search_template_url  # type: ignore[arg-type]
        run_dir = unattended.new_run_dir(self.project_root, "indeed")
        state = {"source": "indeed", "search_url": url, "resume_url": url,
                 "started": time.strftime("%Y-%m-%d %H:%M:%S")}
        (run_dir / "state.json").write_text(__import__("json").dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        session.launched_by_us = False
        self.unattended_run_dir = run_dir
        return unattended.EXIT_HANDOFF

    def _indeed_rounds(self, scanner, total) -> None:
        """Every page of every (country, role) search; a full rotation then rests."""
        rest = max(60, int(dict(self.config.get("indeed", {}) or {}).get("rotation_rest_seconds", 1800) or 1800))
        while True:
            page_no = scanner.current_page_number()
            page_stats = scanner.scan_current_page(); self._merge_stats(total, page_stats)
            self._print_page_stats(page_no, page_stats)
            if scanner.advance_to_next_results_page():
                continue
            scanner.prefer_newest()
            if scanner.country_index == 0 and scanner.keyword_index == 0:
                print(f"\n[INDEED] bütün ülke x rol aramaları bitti; {rest // 60} dk sonra baştan.")
                self._indeed_wait(scanner, rest)
            else:
                self._indeed_wait(scanner, 5)

    def _indeed_wait(self, scanner, seconds) -> None:
        """_wait, but a closed search tab is a fault to recover, not Ctrl+C.

        _wait raises KeyboardInterrupt on a closed tab (the attended run's
        "the person closed it"); unattended, Indeed's Brave closing with the
        last job tab (2026-11-28 17:12, J&J) ended the whole run as "stopped".
        """
        try:
            self._wait(scanner, seconds)
        except KeyboardInterrupt:
            if getattr(self, "_indeed_unattended", False) and (scanner.search_page is None or scanner.search_page.is_closed()):
                raise RuntimeError("Indeed arama sekmesi/tarayıcı kapandı") from None
            raise

    def _run_indeed(self, page, db, processor) -> int:
        scanner = self._indeed_scanner(page, db, processor)
        total = ScanStats()
        try:
            self._indeed_rounds(scanner, total)
        finally:
            self._print_stats(total, db)
        return 0

    def _indeed_child(self, playwright, session, processor, guard, db) -> int:
        page = self._live_page(session.context)
        scanner = self._indeed_scanner(page, db, processor)
        scanner.resume_from(str(guard.state.get("resume_url") or guard.state.get("search_url") or ""))
        guard.resume_url_provider = lambda: scanner.search_template_url
        print(f"[GÖZETİMSİZ/INDEED] başladı: {scanner.search_location()} — {scanner.keyword}. Rapor: {guard.run_dir}")
        total = ScanStats()
        recoveries = 0
        self._indeed_unattended = True
        while True:
            try:
                self._indeed_rounds(scanner, total)
                return 0
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - nobody is there to restart it
                if type(exc).__name__ == "UnattendedStop":
                    raise
                recoveries += 1
                obs.error("unattended.indeed_scan_error", exc=exc, attempt=recoveries)
                if recoveries > 30:
                    raise
                if re.search(r"ERR_(?:INTERNET_DISCONNECTED|NETWORK_CHANGED|NAME_NOT_RESOLVED|CONNECTION_\w+|ADDRESS_UNREACHABLE)", str(exc)):
                    self._wait_for_network()
                if not self._browser_alive(session):
                    print(f"\n[GÖZETİMSİZ/INDEED] tarayıcı yanıt vermiyor; yeniden açılıyor ({recoveries}).")
                    session, processor = self._relaunch(playwright, session, processor, db)
                    processor.unattended = guard
                    guard.cancel_event = processor._hot_skip_event
                    guard.cdp_endpoint = session.endpoint.rstrip("/")
                    guard.captcha_tabs = []
                    processor.job_source = "indeed"
                    processor.search_location_provider = scanner.search_location
                    scanner.between_jobs_hook = processor.between_jobs
                else:
                    print(f"\n[GÖZETİMSİZ/INDEED] tarama hatası ({type(exc).__name__}: {exc}); aramaya dönülüyor ({recoveries}).")
                scanner.reattach(self._live_page(session.context), processor.process_job)
                # BACK OFF, DO NOT HAMMER (2026-11-29): a crash in the scan restarted the
                # Indeed search every ~25 s; each restart is a fresh page load and Indeed's
                # bot check then came on the first load and stayed. 5 s, 10 s, ... 10 min.
                from .unattended import beat
                pause = min(600.0, 5.0 * (2 ** min(recoveries - 1, 8)))
                if pause > 5:
                    print(f"[GÖZETİMSİZ/INDEED] {int(pause)} sn bekleniyor (art arda hata; Indeed'e yük bindirilmez).")
                end = time.monotonic() + pause
                while time.monotonic() < end:
                    from ..browser import idle_sleep
                    idle_sleep(min(5.0, max(0.0, end - time.monotonic())))
                    beat()

    def _retry_pass(self, db, scanner) -> int:
        """At the end of the results, run failed jobs the engine may now pass.

        Bounded per pass (``external.retry_pass_jobs``) so new postings keep
        coming first; each job is retried at most ``MAX_RETRIES`` times.
        """
        limit = int(self.external_cfg.get("retry_pass_jobs", 15) or 0)
        handler = getattr(scanner, "local_handler", None)
        if limit <= 0 or not callable(handler):
            return 0
        try:
            rows = db.retry_candidates(code_since=self._engine_changed_at(), limit=limit)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "retry_pass.candidates")
            return 0
        if not rows:
            return 0
        print(f"\n[YENİDEN DENEME] {len(rows)} başarısız ilan yeniden deneniyor (motor değişti ya da hata geçiciydi).")
        done = 0
        for row in rows:
            job_id = str(row["linkedin_job_id"])
            print(f"[YENİDEN DENEME] {row['title']} — {row['company']} (önceki: {str(row['last_error'] or '')[:90]})")
            obs.event("unattended.retry", job_id=job_id, previous=str(row["last_error"] or "")[:200])
            db.mark_retry(job_id)
            try:
                handler(job_id)
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - the stop exceptions pass through
                if type(exc).__name__ == "UnattendedStop":
                    raise
                obs.error("unattended.retry_error", exc=exc, job_id=job_id)
            finally:
                # Not run after all (already tried this run, ATS resting):
                # the old verdict stands, not a pending row the scanner reruns.
                fresh = db.get_job(job_id)
                if fresh is not None and str(fresh["status"] or "") == "LOCAL_PENDING":
                    db.set_status(job_id, str(row["status"]), str(row["last_error"] or ""))
            done += 1
        return done

    def _engine_changed_at(self) -> str:
        """UTC time of the last commit that touched the external engine."""
        import subprocess
        from datetime import datetime, timezone
        try:
            out = subprocess.run(
                ["git", "log", "-1", "--format=%cI", "--", "app/external"],
                cwd=str(self.project_root), capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            return datetime.fromisoformat(out).astimezone(timezone.utc).replace(microsecond=0).isoformat() if out else ""
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "retry_pass.git")
            return ""

    @staticmethod
    def _wait_for_network(limit_seconds: int = 900) -> bool:
        """Block until linkedin.com resolves and accepts a connection again."""
        deadline = time.monotonic() + limit_seconds
        told = False
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("www.linkedin.com", 443), timeout=5):
                    return True
            except OSError:
                if not told:
                    told = True
                    print("\n[NETWORK] İnternet bağlantısı yok; geri gelmesi bekleniyor (en fazla 15 dk)...")
                time.sleep(10)
        return False

    @staticmethod
    def _browser_alive(session) -> bool:
        # is_connected()/is_closed() only change once Playwright's event queue
        # is pumped; a browser killed a moment ago still reads alive. A real
        # round trip answers the question.
        try:
            if not session.browser.is_connected():
                return False
            for page in list(session.context.pages):
                if page.is_closed():
                    continue
                if page_answers(page):
                    return True
        except Exception:
            return False
        return False

    def _relaunch(self, playwright, session, processor, db):
        """A fresh Brave on the same profile, and a Local engine bound to it."""
        if processor is not None:
            try: processor.close()
            except Exception as _obs_exc: obs.swallowed(_obs_exc, "relaunch.processor")
        try: session.close()
        except Exception as _obs_exc: obs.swallowed(_obs_exc, "relaunch.session")
        session=launch_browser(playwright,self.config,self.project_root)
        processor=None
        if bool(self.config.get("local_fallback", {}).get("enabled", True)):
            from .local_fallback import LocalFallbackProcessor
            processor=LocalFallbackProcessor(session.context, db, self.config, self.project_root)
        return session,processor

    def _scan_until_done(self,scanner,total,shortlist_enabled,bridge,db):
        empty_streak=0
        while True:
            page_no=scanner.current_page_number()
            page_stats=scanner.scan_current_page(); self._merge_stats(total,page_stats)
            self._print_page_stats(page_no,page_stats)
            # AN EMPTY SEARCH IS NOT THE END OF THE NIGHT (user, 2026-11-11).
            # A first page with no cards is read once more after a reload; a
            # blank/throttled LinkedIn (several searches in a row with no
            # cards) is waited out and the jobs page reloaded, instead of the
            # rotation spinning through every role every 5 seconds.
            if page_no==1 and not self._cards_on_page(scanner):
                waiter=getattr(scanner,"await_session",None)
                if callable(waiter) and waiter("boş ilk sayfa"):
                    continue
                print("[ARAMA] ilk sayfada ilan kartı yok; sayfa yenilenip bir kez daha bakılıyor.")
                self._wait(scanner,10); scanner.reset_to_first_results_page(); scanner.page.wait_for_timeout(3000)
                if self._cards_on_page(scanner):
                    continue
                empty_streak+=1
                obs.event("linkedin.empty_search",level="WARNING",streak=empty_streak,url=str(scanner.page.url)[:300])
                print(f"[ARAMA] arama boş döndü ({empty_streak}. kez üst üste); sıradaki aramaya geçiliyor.")
                if empty_streak>=3:
                    print("[ARAMA] LinkedIn art arda boş sayfa veriyor; 10 dk bekleniyor, sonra iş sayfası yenilenecek.")
                    self._wait(scanner,600)
                    try:
                        scanner.page.goto("https://www.linkedin.com/jobs/",wait_until="domcontentloaded",timeout=45_000)
                        scanner.page.wait_for_timeout(3000)
                    except Exception as exc:  # noqa: BLE001
                        obs.swallowed(exc,"runner.empty_search_reload")
                    empty_streak=0
            elif page_no==1:
                empty_streak=0
            if shortlist_enabled and bridge is not None:
                self._process_shortlist_page(bridge,db)
            # IMPORTANT: do not drain LOCAL_PENDING from the database here.
            # External jobs are processed immediately from the LinkedIn card that
            # the scanner is currently visiting.  Draining the DB at page-end
            # caused the browser to leave the LinkedIn list and walk stale/backlog
            # jobs that the user never asked to process in this pass.
            print(f"\nLinkedIn sayfa {page_no} pipeline tamamlandı. Local backlog çalıştırılmıyor.")
            if scanner.advance_to_next_results_page():
                continue
            if not bool(self.external_cfg.get("continuous_until_stopped",True)):
                break
            wait=max(30,int(self.external_cfg.get("end_of_results_wait_seconds",180)))
            print(f"\nSon sonuç sayfası. Program açık kalacak; {wait} sn sonra aynı filtreler yeniden taranacak. Ctrl+C ile durdur.")
            # New postings must come first, or the rescan only re-reads seen cards.
            prefer=getattr(scanner,"prefer_newest",None)
            # A NEW SEARCH IS NOT A WAIT. The rotation hands over the next
            # role's results at once; only the same search waits for new posts.
            if callable(prefer) and prefer(): wait=5
            retry=getattr(self,"_end_of_results_hook",None)
            if callable(retry) and retry(): wait=5
            self._wait(scanner,wait); scanner.reset_to_first_results_page()

    @staticmethod
    def _cards_on_page(scanner) -> int:
        try:
            return len(scanner._scan_visible_cards() or [])
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc,"runner.cards_on_page")
            return 1  # unknown is not empty

    def _process_shortlist_page(self,bridge,db):
        if bridge is None:
            return
        queued=db.list_by_status("SHORTLIST_QUEUED","SHORTLIST_PREFILL_FAILED")
        if queued and bool(self.external_cfg.get("prefill_after_each_page",True)):
            print(f"\n--- SHORTLIST PAGE PIPELINE: {len(queued)} queue/retry ---")
            try: print(f"Prefill tamamlandı: {bridge.prefill_pending()}")
            except Exception as exc: print(f"Shortlist prefill hatası: {exc}")
        prefilled=db.list_by_status("SHORTLIST_PREFILLED")
        if not prefilled or not bool(self.external_cfg.get("review_after_each_page",True)): return
        if bool(self.external_cfg.get("shortlist_auto_approve", True)):
            print(f"\n--- SHORTLIST AUTO REVIEW: {len(prefilled)} prefill ---")
            approved=bridge.auto_approve_prefilled()
        else:
            approved=self._review_menu(bridge,len(prefilled))
        if approved and bool(self.external_cfg.get("start_shortlist_after_page_approval",True)):
            bridge.start_and_monitor()

    @staticmethod
    def _wait(scanner,seconds):
        left=seconds
        while left>0:
            if scanner.search_page is None or scanner.search_page.is_closed(): raise KeyboardInterrupt
            from ..browser import idle_sleep
            chunk=min(5,left); idle_sleep(chunk); left-=chunk
            from .unattended import beat
            beat()
            hook=getattr(scanner,"between_jobs_hook",None)
            if hook is not None: hook()

    def _cli_mode(self) -> str:
        """``--mode 1|2|3`` on the command line answers the menu."""
        value = str(dict(self.config.get("_cli") or {}).get("mode") or "").strip()
        return {"1": "linkedin_scan", "2": "open_tabs", "3": "unattended", "4": "unattended_fg"}.get(value, "")

    def _cli_search_url(self) -> str:
        """``--search-url`` opens that LinkedIn search and needs no ENTER."""
        return str(dict(self.config.get("_cli") or {}).get("search_url") or "").strip()

    def _menu_input(self, prompt: str, processor, session) -> str:
        """A start-up prompt that also answers R, with or without ENTER.

        R at this menu used to print "before the next job" and "Geçersiz
        seçim": there was no next job, the CAPTCHA tabs were never touched
        (2026-12-13, 2026-12-20).
        """
        if processor is None or not sys.stdin.isatty():
            return input(prompt)
        from .local_engine.utils import timed_console_input

        pause = processor._manual_pause

        class _R(Exception):
            pass

        def pressed() -> None:
            if pause.registration_requested:
                raise _R()

        while True:
            try:
                answer = str(timed_console_input(prompt, 10 ** 8, pressed) or "").strip()
                if answer.casefold() != "r":
                    return answer
            except _R:
                print("R")
            pause.consume_registration_check()
            self._menu_registration_pass(processor, session)
            pause.consume_registration_check()
            pause._drain_console()

    def _menu_registration_pass(self, processor, session) -> None:
        """The R pass before any run has started, with a guard of its own."""
        from . import unattended

        guard = unattended.Guard(self.config, unattended.new_run_dir(self.project_root, "r"),
                                 cdp_endpoint=session.endpoint)
        guard.s.update(hang_exit_seconds=0, consecutive_failure_limit=0, ats_cooldown_failures=0)
        unattended.install(guard)
        processor.unattended = guard
        guard.start(cancel_event=processor._hot_skip_event)
        try:
            processor._registration_pass()
        except unattended.UnattendedStop as exc:
            print(f"[R] durdu: {exc}")
        finally:
            guard.stop()
            processor.unattended = None
            unattended.install(None)

    @staticmethod
    def _ask_source_mode(ask=input) -> str:
        """Her çalıştırmada kullanıcıya sor."""
        print("\n" + "=" * 64)
        print(" EXTERNAL APPLY — KAYNAK SEÇ")
        print("=" * 64)
        print("[1] Mevcut LinkedIn External Apply")
        print("    LinkedIn aramasını mevcut V56 sistemiyle tarar.")
        print("[2] Açık Sekmeler")
        print("    Önceden açtığın ilan/başvuru sekmelerini soldan sağa işler.")
        print("[3] Gözetimsiz mod (sen yokken)")
        print("    LinkedIn taraması; hiçbir şey insan beklemez, takılan ilan atlanır,")
        print("    CAPTCHA'lar açık sekmede birikir, sonunda data\\unattended\\<tarih>\\report.md.")
        print("[4] Gözetimsiz mod, ön planda")
        print("    Mod 3 ile aynı, ama tarayıcı arka plana atılmaz: sekmeler önde açılır,")
        print("    çalışılan sekme öne gelir, PC uyumaz. Uzun çalışmada donmaya karşı.")
        print("[R] CAPTCHA sekmelerini şimdi sırayla bitir, sonra bu menüye dön.")
        while True:
            try:
                choice = str(ask("\nSeçim [1/2/3/4/R]: ")).strip()
            except EOFError:
                return "linkedin_scan"
            if choice in {"", "1"}:
                return "linkedin_scan"
            if choice == "2":
                return "open_tabs"
            if choice == "3":
                return "unattended"
            if choice == "4":
                return "unattended_fg"
            print("Geçersiz seçim.")

    @staticmethod
    def _merge_stats(total,page):
        # Called as self._merge_stats(...); keep this explicitly static so the
        # runner instance is never injected as a third positional argument.
        for field in total.__dataclass_fields__:
            setattr(total,field,getattr(total,field)+getattr(page,field))

    @staticmethod
    def _review_menu(bridge,count):
        print("\n"+"="*72); print(f"{count} PREFILL HAZIR — BU LINKEDIN SAYFASI")
        print("[1] Tek tek göster/onayla\n[2] Güvenli ise hepsini onayla\n[3] Şimdilik onaylama")
        while True:
            c=input("Seçim: ").strip()
            if c=="1": return bridge.review_and_approve()
            if c=="2":
                ok=input("Tüm güvenli prefill'leri onayla? [e/H]: ").strip().casefold()
                return bridge.approve_all_prefilled() if ok in {"e","evet","y","yes"} else 0
            if c=="3": return 0
            print("1 / 2 / 3")

    @staticmethod
    def _print_page_stats(n,stats):
        print("\n"+"="*72); print(f"LINKEDIN SAYFA {n} TARAMA ÖZETİ"); print("="*72)
        print(f"İşlenen:{stats.processed} | Shortlist:{stats.shortlist_queued} | Local:{stats.local_pending} | Easy skip:{stats.easy_skipped} | Failed:{stats.failed}")

    @staticmethod
    def _print_stats(stats,db):
        print("\n"+"="*72); print("EXTERNAL OTURUM ÖZETİ"); print("="*72)
        print(f"İşlenen:{stats.processed} | Shortlist:{stats.shortlist_queued} | Local:{stats.local_pending} | Failed:{stats.failed}")
        for status,n in db.summary(): print(f"  {status:<32} {n}")
