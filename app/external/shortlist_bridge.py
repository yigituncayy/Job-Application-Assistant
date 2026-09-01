from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .database import ExternalDatabase
from .mcp_client import MCPError, MCPStdioClient, tool_result_text
from .salary_policy import has_salary_question, salary_answer, shortlist_profile_values
from .shortlist_lock import ShortlistProcessLock
from .local_handoff import handoff_url_to_local
from .shortlist_risk import assess_prefill_risk
from .shortlist_adapter import ShortlistAdapter, _is_transient_approve_error


class ShortlistBridge:
    """Shortlist queue/prefill/approval integration without any LLM runtime.

    This talks to Shortlist through mcp-remote directly. Continue/Groq is not
    required during External Apply runs, so token/rate limits do not affect the
    crawler/router.
    """

    def __init__(
        self,
        config: dict[str, Any],
        db: ExternalDatabase,
        project_root: Path,
    ) -> None:
        self.config = config
        self.db = db
        self.project_root = project_root
        shortlist_cfg = config.get("shortlist", {})
        self.remote_url = str(shortlist_cfg.get("mcp_url") or "https://shortlist.jobs/mcp")
        self.client: MCPStdioClient | None = None
        self.adapter: ShortlistAdapter | None = None

    def __enter__(self) -> "ShortlistBridge":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self.close()

    def connect(self) -> None:
        if self.client is not None:
            return
        print("\nShortlist MCP bağlantısı kuruluyor...")
        self.client = MCPStdioClient(self.remote_url, project_root=self.project_root)
        try:
            self.client.connect()
            self.adapter = ShortlistAdapter(self.client)
        except Exception:
            self.client.close()
            self.client = None
            self.adapter = None
            raise
        names = ", ".join(tool.name for tool in self.adapter.tools)
        print(f"Shortlist hazır. Tool sayısı: {len(self.adapter.tools)}")
        print(f"Shortlist endpoint tools: {names}")

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
        self.client = None
        self.adapter = None

    def _a(self) -> ShortlistAdapter:
        if self.adapter is None:
            self.connect()
        assert self.adapter is not None
        return self.adapter

    def _lock(self, owner: str) -> ShortlistProcessLock:
        timeout = float(self.config.get("shortlist", {}).get("prefill_lock_timeout_seconds", 45))
        return ShortlistProcessLock(
            self.project_root / "data" / "shortlist_mcp.lock",
            owner=owner,
            timeout=timeout,
        )

    def _set_profile_for_job(self, *, location: str, form_text: str) -> dict[str, Any]:
        shortlist_cfg = self.config.get("shortlist", {})
        if not bool(shortlist_cfg.get("dynamic_profile_before_prefill", True)):
            return {}
        values = shortlist_profile_values(
            location=location,
            form_text=form_text,
            policy=self.config.get("salary_policy", {}),
        )
        if values:
            self._a().update_application_questions(**values)
        return values

    def _restore_europe_profile(self) -> None:
        shortlist_cfg = self.config.get("shortlist", {})
        if not bool(shortlist_cfg.get("restore_europe_profile_after_prefill", True)):
            return
        default_salary = str(shortlist_cfg.get("global_default_salary", 45000))
        self._a().update_application_questions(
            expectedSalary=default_salary,
            authorizedWork=False,
            requireSponsorship=True,
        )

    def queue_job(self, linkedin_job_id: str, final_url: str, *, title: str = "", company: str = "", location: str = "", linkedin_url: str = "") -> str:
        self.db.set_status(linkedin_job_id, "SHORTLIST_QUEUEING")
        try:
            queue_context = {
                "source": "linkedin", "linkedinJobId": linkedin_job_id,
                "linkedinUrl": linkedin_url, "title": title, "company": company,
                "location": location, "url": final_url,
            }
            add_result = self._a().add_to_queue(final_url, context=queue_context)
            queue_result: dict[str, Any] = {}
            try:
                queue_result = self._a().get_queue()
            except MCPError as exc:
                # Add succeeded; inability to list queue should not erase that fact.
                self.db.log_event(
                    "SHORTLIST_QUEUE_LIST_WARNING",
                    str(exc),
                    linkedin_job_id=linkedin_job_id,
                    level="WARNING",
                )
            queued = self._a().find_queue_job(final_url, add_result, queue_result)
            shortlist_id = queued.shortlist_id
            if shortlist_id:
                self.db.set_shortlist_id(linkedin_job_id, shortlist_id)
            self.db.set_status(linkedin_job_id, "SHORTLIST_QUEUED")
            self.db.log_event(
                "SHORTLIST_QUEUED",
                tool_result_text(add_result)[:4000],
                linkedin_job_id=linkedin_job_id,
            )
            return shortlist_id
        except Exception as exc:  # noqa: BLE001
            self.db.set_status(linkedin_job_id, "SHORTLIST_QUEUE_FAILED", str(exc))
            self.db.log_event(
                "SHORTLIST_QUEUE_FAILED",
                str(exc),
                linkedin_job_id=linkedin_job_id,
                level="ERROR",
            )
            raise

    def prefill_pending(self) -> int:
        rows = self.db.list_by_status("SHORTLIST_QUEUED", "SHORTLIST_PREFILL_FAILED")
        if not rows:
            return 0

        success = 0
        with self._lock("linkedin_external_prefill"):
            for row in rows:
                job_id = str(row["linkedin_job_id"])
                title = str(row["title"] or job_id)
                location = str(row["location"] or "")
                url = str(row["final_url"] or "")
                print(f"\n[PREFILL] {title}")
                self.db.set_status(job_id, "SHORTLIST_PREFILLING")

                details_text = ""
                try:
                    details = self._a().get_job_details(
                        job_id=str(row["shortlist_id"] or ""),
                        url=url,
                    )
                    details_text = tool_result_text(details)
                except Exception as exc:  # noqa: BLE001
                    self.db.log_event(
                        "SHORTLIST_DETAILS_WARNING",
                        str(exc),
                        linkedin_job_id=job_id,
                        level="WARNING",
                    )

                try:
                    if has_salary_question(details_text):
                        salary_value = salary_answer(
                            details_text,
                            location,
                            self.config.get("salary_policy", {}),
                        )
                        if salary_value is None:
                            self.db.set_status(
                                job_id,
                                "SHORTLIST_CURRENCY_REVIEW",
                                "Salary question uses an unsupported/ambiguous currency.",
                            )
                            print(
                                "⚠ Salary para birimi EUR/TRY policy ile güvenli eşleşmedi. "
                                "Bu ilan otomatik prefill edilmedi; SHORTLIST_CURRENCY_REVIEW olarak bırakıldı."
                            )
                            continue

                    applied_values = self._set_profile_for_job(
                        location=location,
                        form_text=details_text,
                    )
                    if applied_values:
                        printable = ", ".join(f"{k}={v}" for k, v in applied_values.items())
                        print(f"Job-specific Shortlist profile: {printable}")

                    result = self._a().prefill_job(
                        job_id=str(row["shortlist_id"] or ""),
                        url=url,
                    )
                    text = tool_result_text(result)
                    self.db.set_prefill(job_id, text)
                    self.db.set_status(job_id, "SHORTLIST_PREFILLED")
                    success += 1

                    if has_salary_question(details_text + "\n" + text):
                        print("Salary alanı algılandı; review ekranında özellikle kontrol et.")

                    print("Prefill hazır ✓")
                except Exception as exc:  # noqa: BLE001
                    error_text = str(exc)
                    low = error_text.casefold()
                    scrape_failure = (
                        "scraping failed" in low
                        or "prefill-job failed (500)" in low
                        or "prefill failed" in low and "500" in low
                    )
                    if (
                        scrape_failure
                        and bool(self.config.get("shortlist", {}).get("local_handoff_on_scrape_failure", True))
                        and url
                    ):
                        self.db.set_status(
                            job_id,
                            "LOCAL_PENDING",
                            "Shortlist scraping failed; local fallback'a aktarıldı: " + error_text,
                        )
                        self.db.log_event(
                            "SHORTLIST_PREFILL_LOCAL_FALLBACK",
                            error_text,
                            linkedin_job_id=job_id,
                            level="WARNING",
                        )
                        print(f"Prefill scraping başarısız -> LOCAL fallback: {title}")
                    else:
                        self.db.set_status(job_id, "SHORTLIST_PREFILL_FAILED", error_text)
                        self.db.log_event(
                            "SHORTLIST_PREFILL_FAILED",
                            error_text,
                            linkedin_job_id=job_id,
                            level="ERROR",
                        )
                        print(f"Prefill başarısız: {exc}")
                finally:
                    try:
                        self._restore_europe_profile()
                    except Exception as exc:  # noqa: BLE001
                        self.db.log_event(
                            "SHORTLIST_PROFILE_RESTORE_WARNING",
                            str(exc),
                            linkedin_job_id=job_id,
                            level="WARNING",
                        )

        return success

    def review_and_approve(self) -> int:
        rows = self.db.list_by_status("SHORTLIST_PREFILLED")
        if not rows:
            print("Onay bekleyen prefill yok.")
            return 0

        print("\n" + "=" * 72)
        print(f"SHORTLIST PREFILL REVIEW — {len(rows)} ilan")
        print("=" * 72)
        print("Her ilan için: [a] onayla  [s] atla  [q] review'u bitir")

        approved = 0
        with self._lock("linkedin_external_review"):
            for row in rows:
                job_id = str(row["linkedin_job_id"])
                print("\n" + "-" * 72)
                print(f"{row['title']} — {row['company']}")
                print(f"{row['location']}")
                print(f"{row['final_url']}")
                prefill = str(row["shortlist_prefill"] or "").strip()
                if prefill:
                    print("\nShortlist prefill:")
                    print(prefill[:7000])
                    if len(prefill) > 7000:
                        print("... [çıktı kısaltıldı]")
                    if has_salary_question(prefill):
                        print("\n⚠ SALARY/COMPENSATION alanı var — rakamı onaylamadan önce kontrol et.")

                while True:
                    choice = input("\nSeçim [a/s/q]: ").strip().casefold()
                    if choice in {"a", "approve", "onay", "e", "evet"}:
                        try:
                            result = self._a().approve_job_resilient(
                                job_id=str(row["shortlist_id"] or ""),
                                url=str(row["final_url"] or ""),
                            )
                            self.db.set_status(job_id, "SHORTLIST_APPROVED")
                            self.db.log_event(
                                "SHORTLIST_APPROVED",
                                tool_result_text(result)[:4000],
                                linkedin_job_id=job_id,
                            )
                            approved += 1
                            print("Onaylandı ✓")
                        except Exception as exc:  # noqa: BLE001
                            self.db.set_status(job_id, "SHORTLIST_APPROVE_FAILED", str(exc))
                            print(f"Onay hatası: {exc}")
                        break
                    if choice in {"s", "skip", "atla", "h", "hayır", "hayir"}:
                        self.db.set_status(job_id, "SHORTLIST_PREFILLED")
                        print("Şimdilik atlandı.")
                        break
                    if choice in {"q", "quit", "bitir", "d", "dur"}:
                        return approved
                    print("a / s / q")
        return approved

    def auto_approve_prefilled(self) -> int:
        """Approve safe prefilled jobs without prompting.

        Risky jobs are moved to SHORTLIST_REVIEW_REQUIRED and do not block the
        rest of the page pipeline.
        """
        rows = self.db.list_by_status("SHORTLIST_PREFILLED")
        if not rows:
            return 0

        approved = 0
        with self._lock("linkedin_external_auto_review"):
            for row in rows:
                job_id = str(row["linkedin_job_id"])
                prefill = str(row["shortlist_prefill"] or "")
                location = str(row["location"] or "")
                risks = assess_prefill_risk(prefill, location=location, config=self.config)
                if risks:
                    self.db.set_status(job_id, "SHORTLIST_REVIEW_REQUIRED", "; ".join(risks))
                    self.db.log_event(
                        "SHORTLIST_REVIEW_REQUIRED",
                        "; ".join(risks),
                        linkedin_job_id=job_id,
                        level="WARNING",
                    )
                    print(f"Review'e ayrıldı: {row['title']} -> {'; '.join(risks)}")
                    continue
                try:
                    result = self._a().approve_job_resilient(
                        job_id=str(row["shortlist_id"] or ""),
                        url=str(row["final_url"] or ""),
                    )
                    self.db.set_status(job_id, "SHORTLIST_APPROVED")
                    self.db.log_event(
                        "SHORTLIST_AUTO_APPROVED",
                        tool_result_text(result)[:4000],
                        linkedin_job_id=job_id,
                    )
                    approved += 1
                    print(f"Auto-approved ✓ {row['title']}")
                except Exception as exc:  # noqa: BLE001
                    error_text = str(exc).casefold()
                    fallback_worthy = (
                        _is_transient_approve_error(exc)
                        or "missing required fields" in error_text
                        or "zorunlu form alanları çözülemedi" in error_text
                        or "formanswers" in error_text
                    )
                    if fallback_worthy and str(row["final_url"] or ""):
                        self.db.set_status(
                            job_id,
                            "LOCAL_PENDING",
                            "Shortlist approve/prefill could not complete safely; "
                            "local fallback'a aktarıldı: " + str(exc),
                        )
                        self.db.log_event(
                            "SHORTLIST_APPROVE_LOCAL_FALLBACK",
                            str(exc),
                            linkedin_job_id=job_id,
                            level="WARNING",
                        )
                        print(f"Shortlist approve/prefill -> LOCAL fallback: {row['title']}")
                    else:
                        self.db.set_status(job_id, "SHORTLIST_APPROVE_FAILED", str(exc))
                        print(f"Auto-approve hata: {row['title']}: {exc}")
        return approved

    def approve_all_prefilled(self) -> int:
        rows = self.db.list_by_status("SHORTLIST_PREFILLED")
        if not rows:
            return 0

        risky = [
            row for row in rows
            if has_salary_question(str(row["shortlist_prefill"] or ""))
        ]
        if risky:
            print(
                f"\nToplu onay durduruldu: {len(risky)} ilanda salary/compensation alanı var. "
                "Bunları [1] Tek tek review ile onayla."
            )
            return 0

        with self._lock("linkedin_external_approve_all"):
            try:
                result = self._a().approve_all()
                for row in rows:
                    self.db.set_status(str(row["linkedin_job_id"]), "SHORTLIST_APPROVED")
                self.db.log_event("SHORTLIST_APPROVE_ALL", tool_result_text(result)[:6000])
                return len(rows)
            except Exception:
                approved = 0
                for row in rows:
                    try:
                        self._a().approve_job_resilient(
                            job_id=str(row["shortlist_id"] or ""),
                            url=str(row["final_url"] or ""),
                        )
                        self.db.set_status(str(row["linkedin_job_id"]), "SHORTLIST_APPROVED")
                        approved += 1
                    except Exception as exc:  # noqa: BLE001
                        self.db.set_status(
                            str(row["linkedin_job_id"]),
                            "SHORTLIST_APPROVE_FAILED",
                            str(exc),
                        )
                return approved

    def start_and_monitor(self) -> None:
        with self._lock("linkedin_external_apply"):
            approved = self.db.list_by_status("SHORTLIST_APPROVED")
            if not approved:
                print("Shortlist'te başlatılacak onaylı ilan yok.")
                return
            result = self._a().start_applying()
            print("\nShortlist bot başlatıldı:")
            print(tool_result_text(result)[:3000])
            for row in approved:
                self.db.set_status(str(row["linkedin_job_id"]), "SHORTLIST_APPLY_STARTED")

            poll_seconds = int(self.config.get("shortlist", {}).get("progress_poll_seconds", 8))
            max_minutes = int(self.config.get("shortlist", {}).get("progress_max_minutes", 20))
            deadline = time.monotonic() + max_minutes * 60
            last_text = ""
            while time.monotonic() < deadline:
                time.sleep(max(3, poll_seconds))
                try:
                    progress = self._a().progress()
                except Exception as exc:  # noqa: BLE001
                    print(f"Progress okunamadı: {exc}")
                    return
                text = tool_result_text(progress)
                if text and text != last_text:
                    print("\n[Shortlist Progress]")
                    print(text[:3500])
                    last_text = text
                normalized = text.casefold()
                if any(token in normalized for token in ("batch complete", "remaining: 0", '"remaining": 0', "completed")):
                    break

            # We cannot reliably map every server-side result to LinkedIn IDs across
            # all Shortlist tool versions. Mark as completed batch, not blindly
            # success; the Shortlist history remains the source of truth.
            for row in self.db.list_by_status("SHORTLIST_APPLY_STARTED"):
                self.db.set_status(str(row["linkedin_job_id"]), "SHORTLIST_BATCH_FINISHED")

    def print_tool_catalog(self) -> None:
        a = self._a()
        print("\nShortlist tool catalog:")
        for tool in a.tools:
            print(f"- {tool.name}")
