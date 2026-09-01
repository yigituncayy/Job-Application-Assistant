from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from .mcp_client import MCPStdioClient, MCPError, tool_result_text
from .shortlist_adapter import ShortlistAdapter, QueueRecord
from .shortlist_lock import ShortlistProcessLock
from .salary_policy import shortlist_profile_values, has_salary_question, salary_answer
from .local_handoff import handoff_url_to_local
from .. import obs


@dataclass(slots=True)
class SearchJob:
    index: int
    title: str
    company: str
    location: str
    url: str
    posted: str = ""
    snippet: str = ""
    tags: str = ""


def _job_from_mapping(obj: dict[str, Any], index: int) -> SearchJob | None:
    url = str(
        obj.get("url")
        or obj.get("jobUrl")
        or obj.get("job_url")
        or obj.get("applicationUrl")
        or obj.get("application_url")
        or ""
    ).strip()
    if not url.startswith(("http://", "https://")):
        return None
    title = str(obj.get("title") or obj.get("jobTitle") or obj.get("name") or "Job").strip()
    company = str(
        obj.get("company")
        or obj.get("companyName")
        or obj.get("organization")
        or ""
    ).strip()
    location = str(
        obj.get("location")
        or obj.get("jobLocation")
        or obj.get("city")
        or obj.get("country")
        or ""
    ).strip()
    posted = str(
        obj.get("posted")
        or obj.get("datePosted")
        or obj.get("postedAt")
        or obj.get("createdAt")
        or ""
    ).strip()
    snippet = str(obj.get("description") or obj.get("snippet") or obj.get("summary") or "").strip()
    raw_tags = obj.get("tags") or []
    if isinstance(raw_tags, list):
        tags = ", ".join(str(x) for x in raw_tags)
    else:
        tags = str(raw_tags or "")
    return SearchJob(
        index=index,
        title=title,
        company=company,
        location=location,
        url=url,
        posted=posted,
        snippet=snippet,
        tags=tags,
    )


def _walk_json(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def parse_search_result(text: str) -> list[SearchJob]:
    """Parse both human-readable and JSON-ish Shortlist search results."""
    raw_text = str(text or "")
    jobs: list[SearchJob] = []
    current: dict[str, Any] | None = None

    header = re.compile(
        r"^\s*(\d+)\.\s+(?:\*\*)?(.*?)(?:\*\*)?\s+at\s+(.+?)\s*$",
        re.I,
    )
    for raw in raw_text.splitlines():
        line = raw.strip()
        m = header.match(line)
        if m:
            if current and current.get("url"):
                jobs.append(SearchJob(**current))
            current = {
                "index": int(m.group(1)),
                "title": m.group(2).strip("* "),
                "company": m.group(3).strip("* "),
                "location": "",
                "url": "",
                "posted": "",
                "snippet": "",
                "tags": "",
            }
            continue
        if current is None:
            continue
        low = line.casefold()
        if low.startswith("location:"):
            current["location"] = line.split(":", 1)[1].strip()
        elif low.startswith("posted:"):
            current["posted"] = line.split(":", 1)[1].strip()
        elif low.startswith("tags:"):
            current["tags"] = line.split(":", 1)[1].strip()
        elif low.startswith("url:"):
            current["url"] = line.split(":", 1)[1].strip()
        elif current.get("url") and line:
            # Official Shortlist search output may include a short description
            # after the URL. Keep it for local fit scoring.
            current["snippet"] = (current.get("snippet", "") + " " + line).strip()

    if current and current.get("url"):
        jobs.append(SearchJob(**current))

    # JSON fallback for alternate hosted MCP response formats.
    candidates: list[Any] = []
    stripped = raw_text.strip()
    if stripped.startswith(("{", "[")):
        try:
            candidates.append(json.loads(stripped))
        except json.JSONDecodeError as _obs_exc:
            obs.swallowed(_obs_exc, "parse_search_result")
    for match in re.finditer(
        r"(?:```json\s*)?([\[{].*?[\]}])(?:\s*```)?",
        stripped,
        re.S | re.I,
    ):
        try:
            candidates.append(json.loads(match.group(1)))
        except json.JSONDecodeError:
            continue

    seen_urls = {job.url for job in jobs}
    next_index = len(jobs) + 1
    for candidate in candidates:
        for obj in _walk_json(candidate):
            parsed = _job_from_mapping(obj, next_index)
            if parsed is None or parsed.url in seen_urls:
                continue
            jobs.append(parsed)
            seen_urls.add(parsed.url)
            next_index += 1

    # Last-resort URL extraction keeps the raw response useful even if the
    # hosted output changes its prose format.
    if not jobs:
        urls = re.findall(r"https?://[^\s<>\])}\"']+", raw_text)
        for i, url in enumerate(dict.fromkeys(urls), start=1):
            jobs.append(
                SearchJob(
                    index=i,
                    title="Shortlist search result",
                    company="",
                    location="",
                    url=url.rstrip(".,;"),
                    posted="",
                    snippet="",
                    tags="",
                )
            )
    return jobs

def _parse_selection(value: str, max_index: int) -> list[int]:
    value = value.strip().casefold()
    if value in {"all", "a", "hepsi"}:
        return list(range(1, max_index + 1))
    if value in {"none", "n", "yok", ""}:
        return []
    out: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            try:
                lo, hi = int(a), int(b)
            except ValueError:
                continue
            for i in range(min(lo, hi), max(lo, hi) + 1):
                if 1 <= i <= max_index:
                    out.add(i)
        else:
            try:
                i = int(part)
            except ValueError:
                continue
            if 1 <= i <= max_index:
                out.add(i)
    return sorted(out)


class ShortlistCenter:
    def __init__(self, config: dict[str, Any], project_root: Path) -> None:
        self.config = config
        self.project_root = project_root
        self.client: MCPStdioClient | None = None
        self.adapter: ShortlistAdapter | None = None
        self.state_path = project_root / "data" / "shortlist_center_jobs.json"
        self.state: list[dict[str, Any]] = self._load_state()

    def _load_state(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return list(data) if isinstance(data, list) else []
        except Exception:
            return []

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(self.state[-10000:], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _remember(self, job: SearchJob, *, shortlist_id: str = "", status: str = "FOUND") -> None:
        existing = next((x for x in self.state if x.get("url") == job.url), None)
        payload = {**asdict(job), "shortlist_id": shortlist_id, "status": status}
        if existing is None:
            self.state.append(payload)
        else:
            existing.update(payload)
        self._save_state()

    def connect(self) -> None:
        if self.client is not None:
            return
        url = str(self.config.get("shortlist", {}).get("mcp_url") or "https://shortlist.jobs/mcp")
        print("Shortlist MCP bağlantısı kuruluyor...")
        self.client = MCPStdioClient(url, project_root=self.project_root)
        self.client.connect()
        self.adapter = ShortlistAdapter(self.client)
        print(f"Shortlist hazır. Tool sayısı: {len(self.adapter.tools)}")

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
        self.client = None
        self.adapter = None

    def _a(self) -> ShortlistAdapter:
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

    def _reset_connection(self) -> None:
        try:
            self.close()
        except Exception:
            self.client = None
            self.adapter = None

    def _safe_menu_action(self, label: str, func):  # noqa: ANN001
        """Keep Shortlist Center alive when one MCP operation fails."""
        try:
            return func()
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001
            print("\n" + "!" * 72)
            print(f"{label} başarısız:")
            print(f"{type(exc).__name__}: {exc}")
            print("Program kapanmadı; Shortlist Center menüsüne dönülüyor.")
            print(
                "Schema dump: data\\external_debug\\shortlist_tools.json "
                "(endpoint şeması değiştiyse burada görünür)"
            )
            print("!" * 72)
            if isinstance(exc, MCPError) and any(
                token in str(exc).casefold()
                for token in ("connection closed", "broken pipe", "not connected", "timeout")
            ):
                self._reset_connection()
            return None

    def endpoint_self_check(self) -> None:
        rows = self._a().operation_diagnostics()
        print("\nSHORTLIST ENDPOINT SELF-CHECK")
        print("-" * 100)
        for row in rows:
            if not row.get("ok"):
                print(f"FAIL {row.get('operation')}: {row.get('error')}")
                continue
            required = ", ".join(row.get("required") or []) or "-"
            context = row.get("context_key") or "-"
            ctype = row.get("context_type") or "-"
            print(
                f"OK   {row['operation']:<30} "
                f"tool={row['tool']:<22} action={row.get('action') or '-':<18} "
                f"required=[{required}] context={context}:{ctype}"
            )

    def show_profile(self) -> None:
        result = self._a().get_profile()
        print(tool_result_text(result)[:12000])

    def sync_base_profile(self) -> None:
        salary = str(self.config.get("shortlist", {}).get("global_default_salary", 45000))
        with self._lock("shortlist_center_profile_sync"):
            result = self._a().update_application_questions(
                expectedSalary=salary,
                yearsExperience=3,
                noticePeriod=0,
                driversLicense=True,
                willingRelocate=True,
            )
        print(tool_result_text(result)[:2000])
        print(
            f"Base Shortlist profile sync OK: salary={salary}, "
            "experience=3, notice=0, license=yes, relocate=yes"
        )

    def search_interactive(self) -> list[SearchJob]:
        search_cfg = self.config.get("shortlist_search", {})
        query = input("Rol / keyword: ").strip()
        if not query:
            print("Query boş olamaz.")
            return []
        location = input(
            "Nerede? [Germany / Netherlands / Berlin, Germany / Remote / ENTER=Anywhere]: "
        ).strip()

        default_date = str(search_cfg.get("default_date_posted", "month") or "month")
        date_raw = input(
            f"Date posted [today/3days/week/month/all] (default {default_date}): "
        ).strip().casefold()
        date_posted = "" if date_raw in {"all", "any", "hepsi"} else (date_raw or default_date)

        default_employment = str(search_cfg.get("default_employment_type", "") or "")
        employment_raw = input(
            "Employment [fulltime/parttime/contractor/intern/all] "
            f"(default {default_employment or 'all'}): "
        ).strip().casefold()
        employment = (
            ""
            if employment_raw in {"all", "any", "hepsi"}
            else (employment_raw or default_employment)
        )

        result = self._a().search_jobs(
            query=query,
            location=location,
            remote=None,
            employment_type=employment,
            date_posted=date_posted,
            page=1,
        )

        scope = getattr(self._a(), "last_search_scope", None)
        if scope is not None:
            bits = []
            if getattr(scope, "country_name", ""):
                bits.append(f"country={scope.country_name}")
            if getattr(scope, "location", ""):
                bits.append(f"location={scope.location}")
            if getattr(scope, "remote", False):
                bits.append("remote=YES")
            elif getattr(scope, "country_name", "") or getattr(scope, "location", ""):
                bits.append("work-mode=ALL")
            if date_posted:
                bits.append(f"date={date_posted}")
            if employment:
                bits.append(f"employment={employment}")
            if bits:
                print("\nGerçek Shortlist filtresi: " + " | ".join(bits))
        text = tool_result_text(result)
        jobs = parse_search_result(text)

        print("\n" + "=" * 80)
        if jobs:
            for i, job in enumerate(jobs, start=1):
                print(f"{i:>2}. {job.title} — {job.company}")
                print(f"    {job.location} | {job.posted}")
                print(f"    {job.url}")
                self._remember(job)
        else:
            print(text[:10000])

        if not jobs:
            return []

        selected = _parse_selection(
            input("\nQueue'ya eklenecekler [örn 1,3,5-8 / all / ENTER=hiçbiri]: "),
            len(jobs),
        )
        chosen = [jobs[i - 1] for i in selected]
        for job in chosen:
            self.queue_url(
                job.url,
                title=job.title,
                company=job.company,
                location=job.location,
            )
        return chosen

    def queue_url(self, url: str, *, title: str = "", company: str = "", location: str = "") -> None:
        result = self._a().add_to_queue(
            url,
            context={
                "source": "shortlist_center",
                "url": url,
                "title": title,
                "company": company,
                "location": location,
                "operation": "add_to_queue",
            },
        )
        queue = {}
        try:
            queue = self._a().get_queue()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "queue_url")
        ref = self._a().find_queue_job(url, result, queue)
        job = SearchJob(
            index=0,
            title=title or ref.title,
            company=company or ref.company,
            location=location,
            url=url,
        )
        self._remember(job, shortlist_id=ref.shortlist_id, status="QUEUED")
        print(f"Queued ✓ {title or url}")

    def paste_urls(self) -> None:
        print("URL'leri tek tek yapıştır. Boş satır bitirir.")
        while True:
            url = input("URL: ").strip()
            if not url:
                return
            try:
                self.queue_url(url)
            except Exception as exc:
                print(f"Queue hatası: {exc}")

    def _job_specific_profile(self, job: dict[str, Any], details_text: str) -> dict[str, Any]:
        values = shortlist_profile_values(
            location=str(job.get("location") or ""),
            form_text=details_text,
            policy=self.config.get("salary_policy", {}),
        )
        if values:
            self._a().update_application_questions(**values)
        return values

    def _restore_profile(self) -> None:
        salary = str(self.config.get("shortlist", {}).get("global_default_salary", 45000))
        self._a().update_application_questions(
            expectedSalary=salary,
            authorizedWork=False,
            requireSponsorship=True,
        )

    @staticmethod
    def _server_record_state(record: QueueRecord) -> str:
        status = re.sub(r"[^a-z0-9]+", " ", str(record.status or "").casefold()).strip()
        prefill = re.sub(r"[^a-z0-9]+", " ", str(record.prefill_status or "").casefold()).strip()

        if any(token in status for token in ("applied", "submitted", "complete", "completed", "success")):
            return "APPLIED"
        if "approved" in status:
            return "APPROVED"
        if any(token in status for token in ("applying", "in progress", "running", "started")):
            return "APPLY_STARTED"
        if "requires email" in prefill or "require email" in prefill:
            return "REQUIRES_EMAIL"
        if any(token in prefill for token in ("ready", "completed", "complete", "prefilled")):
            return "PREFILLED"
        if any(token in prefill for token in ("failed", "error")):
            return "PREFILL_FAILED"
        return "QUEUED"

    def _server_queue_records(self) -> list[QueueRecord]:
        return self._a().queue_records()

    def sync_server_queue(self, *, verbose: bool = False) -> list[QueueRecord]:
        """Mirror the REAL Shortlist server queue into local center state.

        Manual Center used to trust only shortlist_center_jobs.json. That made
        jobs queued by Autopilot/LinkedIn External invisible to options 4/5/6.
        The Shortlist server queue is now the source of truth.
        """
        records = self._server_queue_records()
        changed = False

        for record in records:
            state = self._server_record_state(record)
            existing = next(
                (
                    row
                    for row in self.state
                    if (
                        record.queue_id
                        and str(row.get("shortlist_id") or "") == record.queue_id
                    )
                    or (
                        record.url
                        and str(row.get("url") or "").rstrip("/") == record.url.rstrip("/")
                    )
                ),
                None,
            )
            payload = {
                "index": 0,
                "title": record.title or (existing or {}).get("title") or "Unknown Position",
                "company": record.company or (existing or {}).get("company") or "",
                "location": (existing or {}).get("location") or "",
                "url": record.url or (existing or {}).get("url") or "",
                "posted": (existing or {}).get("posted") or "",
                "snippet": (existing or {}).get("snippet") or "",
                "tags": (existing or {}).get("tags") or "",
                "shortlist_id": record.queue_id or (existing or {}).get("shortlist_id") or "",
                "status": state,
                "server_status": record.status,
                "server_prefill_status": record.prefill_status,
            }
            if existing is None:
                self.state.append(payload)
                changed = True
            else:
                before = dict(existing)
                existing.update(payload)
                changed = changed or existing != before

        if changed:
            self._save_state()

        if verbose:
            counts: dict[str, int] = {}
            for record in records:
                key = self._server_record_state(record)
                counts[key] = counts.get(key, 0) + 1
            summary = " | ".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "queue boş"
            print(f"Server queue sync: {len(records)} job | {summary}")
        return records

    def _record_for_local_job(self, job: dict[str, Any], records: list[QueueRecord]) -> QueueRecord | None:
        sid = str(job.get("shortlist_id") or "")
        url = str(job.get("url") or "")
        for record in records:
            if sid and record.queue_id == sid:
                return record
            if url and record.url and record.url.rstrip("/") == url.rstrip("/"):
                return record
        return None

    def _server_ready_records(self, records: list[QueueRecord]) -> list[QueueRecord]:
        return [r for r in records if self._server_record_state(r) == "PREFILLED"]

    def _server_approved_records(self, records: list[QueueRecord]) -> list[QueueRecord]:
        return [r for r in records if self._server_record_state(r) == "APPROVED"]

    def prefill_session_jobs(self) -> None:
        records = self.sync_server_queue(verbose=True)
        if not records:
            print("Shortlist server queue boş.")
            return

        pending = [
            r for r in records
            if self._server_record_state(r) in {"QUEUED", "PREFILL_FAILED"}
        ]
        already_ready = self._server_ready_records(records)
        requires_email = [r for r in records if self._server_record_state(r) == "REQUIRES_EMAIL"]

        if already_ready:
            print(f"Prefill zaten hazır: {len(already_ready)} job. Tekrar prefill edilmeyecek.")
        if requires_email:
            print(
                f"Email/manual adım isteyen: {len(requires_email)} job. "
                "Bunlar otomatik ready sayılmayacak."
            )
        if not pending:
            print("Server queue'da yeni prefill gerektiren job yok.")
            return

        with self._lock("shortlist_center_prefill"):
            for idx, record in enumerate(pending, start=1):
                print("\n" + "-" * 72)
                print(f"[{idx}/{len(pending)}] PREFILL: {record.title or record.url}")
                try:
                    result = self._a().prefill_job(
                        job_id=record.queue_id,
                        url=record.url,
                    )
                    text = tool_result_text(result)
                    print(text[:5000])
                except Exception as exc:  # noqa: BLE001
                    message = str(exc)
                    low = message.casefold()
                    if (
                        ("scraping failed" in low or ("prefill" in low and "500" in low))
                        and bool(self.config.get("shortlist", {}).get("local_handoff_on_scrape_failure", True))
                        and record.url
                    ):
                        handoff_id = handoff_url_to_local(
                            self.project_root,
                            url=record.url,
                            title=record.title,
                            company=record.company,
                            location="",
                            source="shortlist-center",
                            reason="Shortlist prefill scraping failed: " + message,
                        )
                        print(
                            "Prefill scraping başarısız -> Local External kuyruğuna aktarıldı"
                            + (f" ({handoff_id})" if handoff_id else "")
                        )
                    else:
                        print(f"Prefill hata; sonraki job'a geçiliyor: {type(exc).__name__}: {exc}")

        self.sync_server_queue(verbose=True)

    def review_and_approve(self) -> int:
        records = self.sync_server_queue(verbose=True)
        ready = self._server_ready_records(records)
        if not ready:
            print("Server queue'da approve edilebilir prefill-ready job yok.")
            return 0

        approved = 0
        with self._lock("shortlist_center_review"):
            for record in ready:
                print("\n" + "-" * 80)
                print(f"{record.title} — {record.company}")
                print(record.url)
                print(f"Status: {record.status} | Prefill: {record.prefill_status}")
                choice = input("[a] onayla  [s] atla  [q] bitir: ").strip().casefold()
                if choice in {"q", "quit", "bitir"}:
                    break
                if choice not in {"a", "approve", "onay", "e", "evet"}:
                    continue
                try:
                    result = self._a().approve_job_resilient(
                        job_id=record.queue_id,
                        url=record.url,
                    )
                    print(tool_result_text(result)[:3000])
                    approved += 1
                except Exception as exc:  # noqa: BLE001
                    print(f"Approve hata; sonraki job'a geçiliyor: {type(exc).__name__}: {exc}")

        self.sync_server_queue(verbose=True)
        return approved

    def approve_ready_server_jobs(self) -> tuple[int, int]:
        """Approve all server-side prefill-ready jobs without local-state dependence."""
        records = self.sync_server_queue(verbose=True)
        ready = self._server_ready_records(records)
        if not ready:
            return 0, 0

        approved = 0
        failed = 0
        with self._lock("shortlist_center_auto_approve"):
            for index, record in enumerate(ready, start=1):
                print(f"[{index}/{len(ready)}] APPROVE: {record.title or record.url}")
                try:
                    result = self._a().approve_job_resilient(
                        job_id=record.queue_id,
                        url=record.url,
                    )
                    approved += 1
                    print("  approved ✓")
                    text = tool_result_text(result).strip()
                    if text:
                        print("  " + text[:500].replace("\n", " "))
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    print(f"  approve failed; devam: {type(exc).__name__}: {exc}")

        self.sync_server_queue(verbose=True)
        return approved, failed

    def start_apply(self) -> None:
        """Make option 6 a real 'process server queue and send' action.

        If the server has pending prefill-ready jobs but no approved jobs, the
        Center now approves them first. Local shortlist_center_jobs.json is not
        required.
        """
        records = self.sync_server_queue(verbose=True)
        if not records:
            print("Shortlist server queue boş; gönderilecek iş yok.")
            return

        # First prefill anything that is still genuinely un-prefilled.
        unfilled = [r for r in records if self._server_record_state(r) in {"QUEUED", "PREFILL_FAILED"}]
        if unfilled:
            print(f"Önce prefill gerekiyor: {len(unfilled)} job")
            self.prefill_session_jobs()
            records = self.sync_server_queue(verbose=True)

        approved = self._server_approved_records(records)
        ready = self._server_ready_records(records)
        requires_email = [r for r in records if self._server_record_state(r) == "REQUIRES_EMAIL"]

        if not approved and ready:
            print(
                f"Approved job yok ama {len(ready)} prefill-ready job var. "
                "Önce server-side approve_all deneniyor..."
            )
            bulk_ok = False
            if len(ready) > 1:
                try:
                    with self._lock("shortlist_center_approve_all"):
                        bulk_result = self._a().approve_all()
                    print(tool_result_text(bulk_result)[:2000])
                    refreshed = self.sync_server_queue(verbose=True)
                    if self._server_approved_records(refreshed):
                        bulk_ok = True
                        records = refreshed
                        approved = self._server_approved_records(records)
                        print(f"approve_all sonrası approved: {len(approved)}")
                except Exception as exc:  # noqa: BLE001
                    print(
                        "approve_all başarısız; tek tek resilient approve'a düşülüyor: "
                        f"{type(exc).__name__}: {exc}"
                    )

            if not bulk_ok:
                ok, failed = self.approve_ready_server_jobs()
                print(f"Auto approve sonucu: approved={ok} failed={failed}")
                records = self.sync_server_queue(verbose=True)
                approved = self._server_approved_records(records)

        if requires_email:
            print(
                f"Not: {len(requires_email)} job requires_email/manual durumda; "
                "bunlar bu batch'te gönderilmeyecek."
            )

        if not approved:
            print(
                "Server queue'da approved job oluşmadı. start_applying çağrılmadı. "
                "Queue outputunda Prefill=ready olanlar varsa approve hatalarını yukarıda kontrol et."
            )
            return

        with self._lock("shortlist_center_apply"):
            result = self._a().start_applying()
            print(tool_result_text(result)[:4000])

        self.sync_server_queue(verbose=True)

    def progress(self) -> None:
        result = self._a().progress()
        print(tool_result_text(result)[:8000])

    def show_queue(self) -> None:
        result = self._a().get_queue()
        print(tool_result_text(result)[:20000])
        self.sync_server_queue(verbose=True)

    def run(self) -> int:
        try:
            self.connect()
            # Print a lightweight mapping once so schema-generation mismatches
            # are visible before the first mutation/search.
            self.endpoint_self_check()

            while True:
                print("\n" + "=" * 70)
                print(" SHORTLIST CENTER")
                print("=" * 70)
                print("[1] Shortlist'in kendi iş havuzunda ara")
                print("[2] Elindeki ATS URL'lerini queue'ya gönder")
                print("[3] Queue'yu göster")
                print("[4] Server queue'daki eksik prefilleri tamamla")
                print("[5] Server queue prefill-ready işleri tek tek onayla")
                print("[6] SERVER QUEUE OTOMATİK TAMAMLA → prefill/approve/send")
                print("[7] Application progress")
                print("[8] Base profile sync (salary 45000 / exp3 / notice0)")
                print("[9] Endpoint self-check / schema mapping")
                print("[10] Shortlist profile'ı göster")
                print("[0] Çıkış")
                choice = input("Seçim: ").strip()

                if choice == "1":
                    self._safe_menu_action(
                        "Job search",
                        self.search_interactive,
                    )
                elif choice == "2":
                    self._safe_menu_action(
                        "URL queue",
                        self.paste_urls,
                    )
                elif choice == "3":
                    self._safe_menu_action(
                        "Queue görüntüleme",
                        self.show_queue,
                    )
                elif choice == "4":
                    self._safe_menu_action(
                        "Prefill",
                        self.prefill_session_jobs,
                    )
                elif choice == "5":
                    self._safe_menu_action(
                        "Review / approve",
                        self.review_and_approve,
                    )
                elif choice == "6":
                    self._safe_menu_action(
                        "Shortlist server queue auto-complete",
                        self.start_apply,
                    )
                elif choice == "7":
                    self._safe_menu_action(
                        "Application progress",
                        self.progress,
                    )
                elif choice == "8":
                    self._safe_menu_action(
                        "Base profile sync",
                        self.sync_base_profile,
                    )
                elif choice == "9":
                    self._safe_menu_action(
                        "Endpoint self-check",
                        self.endpoint_self_check,
                    )
                elif choice == "10":
                    self._safe_menu_action(
                        "Profile görüntüleme",
                        self.show_profile,
                    )
                elif choice == "0":
                    return 0
                else:
                    print("0-10 arası seçim yap.")
        except KeyboardInterrupt:
            print("\nShortlist Center kullanıcı tarafından durduruldu.")
            return 130
        finally:
            self.close()
