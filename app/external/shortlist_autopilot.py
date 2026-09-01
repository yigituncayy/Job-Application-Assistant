from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .mcp_client import MCPError, tool_result_text
from .salary_policy import has_salary_question, salary_answer, shortlist_profile_values
from .shortlist_center import SearchJob, ShortlistCenter, parse_search_result
from .shortlist_matcher import MatchDecision, evaluate_job
from .shortlist_risk import assess_prefill_risk
from .local_handoff import handoff_url_to_local


@dataclass(slots=True)
class AutoCycleStats:
    searches: int = 0
    raw_jobs: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicate: int = 0
    queued: int = 0
    queue_failed: int = 0
    prefilled: int = 0
    review_required: int = 0
    approved: int = 0
    batches_started: int = 0


@dataclass(slots=True)
class ResumeInfo:
    file_name: str
    resume_id: str
    is_default: bool = False


def _norm(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', str(value or '').casefold()).strip()


def _parse_resumes(text: str) -> list[ResumeInfo]:
    raw = str(text or '')
    out: list[ResumeInfo] = []

    # Official/direct output:
    # - **Candidate_CV.pdf** DEFAULT
    #   ID: abc | Uploaded: ...
    current_name = ''
    current_default = False
    for line in raw.splitlines():
        stripped = line.strip()
        m = re.match(r'-\s*\*\*(.+?)\*\*\s*(DEFAULT)?', stripped, re.I)
        if m:
            current_name = m.group(1).strip()
            current_default = bool(m.group(2))
            continue
        m = re.search(r'\bID\s*:\s*([^\s|]+)', stripped, re.I)
        if m and current_name:
            out.append(ResumeInfo(current_name, m.group(1).strip(), current_default))
            current_name = ''
            current_default = False

    # JSON-ish hosted aggregate fallback.
    if not out:
        try:
            payload = json.loads(raw)
        except Exception:
            payload = None

        def walk(value: Any):
            if isinstance(value, dict):
                yield value
                for child in value.values():
                    yield from walk(child)
            elif isinstance(value, list):
                for child in value:
                    yield from walk(child)

        if payload is not None:
            for obj in walk(payload):
                name = str(obj.get('fileName') or obj.get('filename') or obj.get('name') or '').strip()
                rid = str(obj.get('_id') or obj.get('id') or obj.get('resumeId') or '').strip()
                if name and rid:
                    out.append(
                        ResumeInfo(
                            name,
                            rid,
                            bool(obj.get('isDefault') or obj.get('default')),
                        )
                    )
    return out


def _batch_complete(text: str) -> bool:
    n = str(text or '').casefold()
    if 'batch complete' in n or 'batch completed' in n:
        return True
    if re.search(r'\bremaining\s*[:=]\s*0\b', n):
        return True
    if re.search(r'"remaining"\s*:\s*0', n):
        return True
    if re.search(r'"status"\s*:\s*"(?:complete|completed|idle)"', n):
        return True
    return False


class ShortlistAutopilot(ShortlistCenter):
    """Config-driven Shortlist search -> filter -> queue -> prefill -> approve -> apply.

    No LLM is used locally. Search is intentionally performed with multiple
    narrow title queries and then filtered again by a deterministic title
    matcher. This compensates for Shortlist search being recall-oriented.
    """

    def __init__(self, config: dict[str, Any], project_root: Path) -> None:
        super().__init__(config, project_root)
        self.auto = dict(config.get('shortlist_autopilot', {}))
        self.cursor_path = project_root / 'data' / 'shortlist_autopilot_cursor.json'
        self._resume_cache: list[ResumeInfo] | None = None

    # ------------------------------------------------------------------
    # Search / fit
    # ------------------------------------------------------------------
    def _cursor(self) -> int:
        try:
            obj = json.loads(self.cursor_path.read_text(encoding='utf-8'))
            return int(obj.get('location_index') or 0)
        except Exception:
            return 0

    def _save_cursor(self, index: int) -> None:
        self.cursor_path.parent.mkdir(parents=True, exist_ok=True)
        self.cursor_path.write_text(
            json.dumps({'location_index': int(index)}, indent=2),
            encoding='utf-8',
        )

    def _seen_urls(self) -> set[str]:
        return {str(x.get('url') or '') for x in self.state if str(x.get('url') or '')}

    def _annotate(
        self,
        job: SearchJob,
        *,
        status: str,
        query: str,
        requested_location: str,
        decision: MatchDecision,
    ) -> None:
        self._remember(job, status=status)
        row = next((x for x in self.state if x.get('url') == job.url), None)
        if row is not None:
            row['source_query'] = query
            row['requested_location'] = requested_location
            row['match_score'] = decision.score
            row['match_reason'] = decision.reason
            self._save_state()

    def discover_matches(self, stats: AutoCycleStats) -> list[SearchJob]:
        locations = [str(x) for x in self.auto.get('locations') or []]
        queries = [str(x) for x in self.auto.get('queries') or []]
        if not locations or not queries:
            raise RuntimeError('shortlist_autopilot locations/queries boş')

        max_pages = max(1, int(self.auto.get('max_pages_per_query', 2)))
        max_per_location = max(1, int(self.auto.get('max_matches_per_location', 8)))
        max_cycle = max(1, int(self.auto.get('max_queued_per_cycle', 30)))
        min_score = int(self.auto.get('min_match_score', 72))
        date_posted = str(self.auto.get('date_posted') or 'month')
        employment = str(self.auto.get('employment_type') or 'fulltime')
        pause = max(0.0, float(self.auto.get('search_pause_seconds', 0.25)))
        print_rejected = bool(self.auto.get('print_rejected', False))
        max_no_match_queries = max(1, int(self.auto.get('max_no_match_queries_per_location', 5)))
        location_budget = max(10, int(self.auto.get('location_time_budget_seconds', 45)))
        max_searches_per_location = max(1, int(self.auto.get('max_searches_per_location', 10)))
        stop_on_repeated_page = bool(self.auto.get('stop_on_repeated_page', True))

        start = self._cursor() % len(locations)
        ordered = locations[start:] + locations[:start]
        seen = self._seen_urls()
        accepted: list[SearchJob] = []
        next_cursor = start

        print('\n' + '=' * 88)
        print('SHORTLIST AUTOPILOT — ARAMA')
        print('=' * 88)
        print(f'Lokasyonlar: {len(locations)} | Dar rol sorguları: {len(queries)} | cycle cap: {max_cycle}')

        for location in ordered:
            loc_matches = 0
            original_index = locations.index(location)
            next_cursor = (original_index + 1) % len(locations)
            location_started = time.monotonic()
            no_match_queries = 0
            location_search_calls = 0
            print(f'\n[{location}]')

            for query in queries:
                if loc_matches >= max_per_location or len(accepted) >= max_cycle:
                    break
                if time.monotonic() - location_started >= location_budget:
                    print(f'  -> {location_budget}s location budget doldu; sonraki ülkeye geçiliyor.')
                    break
                if location_search_calls >= max_searches_per_location:
                    print(f'  -> {max_searches_per_location} search call sınırı; sonraki ülkeye geçiliyor.')
                    break
                if no_match_queries >= max_no_match_queries:
                    print(f'  -> {no_match_queries} ardışık sorguda uygun ilan yok; sonraki ülkeye geçiliyor.')
                    break

                query_matches_before = loc_matches
                query_new_urls = 0

                for page in range(1, max_pages + 1):
                    if loc_matches >= max_per_location or len(accepted) >= max_cycle:
                        break
                    if time.monotonic() - location_started >= location_budget:
                        break
                    if location_search_calls >= max_searches_per_location:
                        break
                    try:
                        result = self._a().search_jobs(
                            query=query,
                            location=location,
                            remote=None,
                            employment_type=employment,
                            date_posted=date_posted,
                            page=page,
                        )
                    except Exception as exc:  # noqa: BLE001
                        print(f'  search hata [{query} p{page}]: {exc}')
                        break

                    location_search_calls += 1
                    stats.searches += 1
                    jobs = parse_search_result(tool_result_text(result))
                    stats.raw_jobs += len(jobs)
                    if not jobs:
                        break

                    page_new_urls = 0
                    for job in jobs:
                        if not job.url or job.url in seen:
                            stats.duplicate += 1
                            continue
                        seen.add(job.url)
                        page_new_urls += 1
                        query_new_urls += 1

                        decision = evaluate_job(
                            title=job.title,
                            location=job.location,
                            requested_location=location,
                            source_query=query,
                            snippet=job.snippet,
                            min_score=min_score,
                        )
                        if not decision.accepted:
                            stats.rejected += 1
                            self._annotate(
                                job,
                                status='AUTO_REJECTED',
                                query=query,
                                requested_location=location,
                                decision=decision,
                            )
                            if print_rejected:
                                print(f'  - REJECT {decision.score:>3} {job.title} ({decision.reason})')
                            continue

                        stats.accepted += 1
                        loc_matches += 1
                        accepted.append(job)
                        self._annotate(
                            job,
                            status='AUTO_MATCH',
                            query=query,
                            requested_location=location,
                            decision=decision,
                        )
                        print(f'  + MATCH  {decision.score:>3} {job.title} — {job.company}')
                        if loc_matches >= max_per_location or len(accepted) >= max_cycle:
                            break

                    # Stop pagination when the endpoint repeats the same page or
                    # exposes no fresh URLs. This is common in hosted search
                    # backends and otherwise looks like an infinite search.
                    if stop_on_repeated_page and page_new_urls == 0:
                        break
                    if len(jobs) < 20:
                        break
                    if pause:
                        time.sleep(pause)

                if loc_matches == query_matches_before:
                    no_match_queries += 1
                else:
                    no_match_queries = 0

                # A query that returns nothing fresh is a stronger signal that
                # continuing dozens of role aliases in this country is wasteful.
                if query_new_urls == 0 and no_match_queries >= max_no_match_queries:
                    print('  -> Yeni/uygun sonuç üretilmiyor; ülke tamamlandı.')
                    break

            self._save_cursor(next_cursor)
            if len(accepted) >= max_cycle:
                break

        self._save_cursor(next_cursor)
        return accepted

    # ------------------------------------------------------------------
    # Resume policy
    # ------------------------------------------------------------------
    def _load_resumes(self, *, force: bool = False) -> list[ResumeInfo]:
        if self._resume_cache is not None and not force:
            return self._resume_cache
        try:
            text = tool_result_text(self._a().list_resumes())
            self._resume_cache = _parse_resumes(text)
        except Exception as exc:  # noqa: BLE001
            print(f'  resume policy warning: {exc}')
            self._resume_cache = []
        return self._resume_cache

    def _target_resume(self, location: str) -> str:
        no_photo = {_norm(x) for x in self.auto.get('no_photo_resume_countries') or []}
        nloc = _norm(location)
        if any(country and country in nloc for country in no_photo):
            return str(self.auto.get('international_resume_name') or 'Candidate_CV_International.pdf')
        return str(self.auto.get('photo_resume_name') or 'Candidate_CV.pdf')

    def _set_resume_for_job(self, location: str) -> str:
        target = self._target_resume(location)
        resumes = self._load_resumes()
        if not resumes:
            return ''
        wanted = next((r for r in resumes if _norm(r.file_name) == _norm(target)), None)
        if wanted is None:
            print(f'  resume warning: Shortlist hesabında bulunamadı: {target}')
            return ''
        if wanted.is_default:
            return wanted.file_name
        try:
            self._a().set_default_resume(wanted.resume_id)
            for r in resumes:
                r.is_default = r.resume_id == wanted.resume_id
            print(f'  CV default -> {wanted.file_name}')
            return wanted.file_name
        except Exception as exc:  # noqa: BLE001
            print(f'  resume default warning: {exc}')
            return ''

    def _restore_default_resume(self) -> None:
        if not bool(self.auto.get('restore_default_resume_after_prefill', True)):
            return
        target = str(self.auto.get('photo_resume_name') or 'Candidate_CV.pdf')
        resumes = self._load_resumes()
        wanted = next((r for r in resumes if _norm(r.file_name) == _norm(target)), None)
        if wanted is None or wanted.is_default:
            return
        try:
            self._a().set_default_resume(wanted.resume_id)
            for r in resumes:
                r.is_default = r.resume_id == wanted.resume_id
        except Exception as exc:  # noqa: BLE001
            print(f'  default CV restore warning: {exc}')

    # ------------------------------------------------------------------
    # Queue / prefill / risk / approval
    # ------------------------------------------------------------------
    def queue_matches(self, jobs: list[SearchJob], stats: AutoCycleStats) -> None:
        for job in jobs:
            try:
                self.queue_url(
                    job.url,
                    title=job.title,
                    company=job.company,
                    location=job.location,
                )
                stats.queued += 1
            except Exception as exc:  # noqa: BLE001
                stats.queue_failed += 1
                row = next((x for x in self.state if x.get('url') == job.url), None)
                if row is not None:
                    row['status'] = 'AUTO_QUEUE_FAILED'
                    row['error'] = str(exc)
                    self._save_state()
                print(f'  queue failed: {job.title}: {exc}')

    def _risk_reasons(self, prefill: str, location: str) -> list[str]:
        return assess_prefill_risk(prefill, location=location, config=self.config)

    def prefill_and_auto_approve(self, stats: AutoCycleStats) -> int:
        jobs = [j for j in self.state if j.get('status') in {'QUEUED', 'PREFILL_FAILED'}]
        if not jobs:
            return 0

        approved = 0
        batch_size = max(1, int(self.auto.get('apply_batch_size', 10)))
        auto_approve = bool(self.auto.get('auto_approve', True))
        skip_risky = bool(self.auto.get('skip_risky_prefills', True))

        with self._lock('shortlist_autopilot_prefill'):
            for job in jobs:
                if approved >= batch_size:
                    break
                url = str(job.get('url') or '')
                sid = str(job.get('shortlist_id') or '')
                title = str(job.get('title') or url)
                location = str(job.get('location') or job.get('requested_location') or '')
                print(f'\n[PREFILL] {title} — {location}')
                job['status'] = 'PREFILLING'
                self._save_state()

                try:
                    values = shortlist_profile_values(
                        location=location,
                        form_text='',
                        policy=self.config.get('salary_policy', {}),
                    )
                    if values:
                        self._a().update_application_questions(**values)
                    self._set_resume_for_job(location)

                    result = self._a().prefill_job(job_id=sid, url=url)
                    prefill = tool_result_text(result)
                    job['prefill'] = prefill
                    job['status'] = 'PREFILLED'
                    stats.prefilled += 1
                    self._save_state()

                    risks = self._risk_reasons(prefill, location)
                    if risks and skip_risky:
                        job['status'] = 'AUTO_REVIEW_REQUIRED'
                        job['risk_reasons'] = risks
                        stats.review_required += 1
                        self._save_state()
                        print('  REVIEW REQUIRED -> ' + '; '.join(risks))
                        continue

                    if not auto_approve:
                        continue

                    approve = self._a().approve_job_resilient(job_id=sid, url=url)
                    job['status'] = 'APPROVED'
                    job['approve_result'] = tool_result_text(approve)[:3000]
                    stats.approved += 1
                    approved += 1
                    self._save_state()
                    print('  APPROVED ✓')
                except Exception as exc:  # noqa: BLE001
                    if job.get('prefill'):
                        job['status'] = 'AUTO_APPROVE_SERVER_FAILED'
                        print(f'  approve failed; cycle devam ediyor: {exc}')
                    else:
                        message = str(exc)
                        low = message.casefold()
                        if (
                            ("scraping failed" in low or ("prefill" in low and "500" in low))
                            and bool(self.config.get("shortlist", {}).get("local_handoff_on_scrape_failure", True))
                            and url
                        ):
                            handoff_id = handoff_url_to_local(
                                self.project_root,
                                url=url,
                                title=title,
                                company=str(job.get('company') or ''),
                                location=location,
                                source='shortlist-auto',
                                reason='Shortlist prefill scraping failed: ' + message,
                            )
                            job['status'] = 'LOCAL_HANDOFF'
                            job['local_handoff_id'] = handoff_id
                            print('  prefill scraping failed -> Local External queue')
                        else:
                            job['status'] = 'PREFILL_FAILED'
                            print(f'  prefill failed: {exc}')
                    job['error'] = str(exc)
                    self._save_state()
                finally:
                    try:
                        self._restore_profile()
                    except Exception as exc:  # noqa: BLE001
                        print(f'  profile restore warning: {exc}')
                    self._restore_default_resume()

        return approved

    def start_batch_and_wait(self, stats: AutoCycleStats) -> bool:
        approved = [j for j in self.state if j.get('status') == 'APPROVED']
        if not approved or not bool(self.auto.get('auto_start_applying', True)):
            return False

        poll = max(3, int(self.auto.get('progress_poll_seconds', 8)))
        max_minutes = max(1, int(self.auto.get('progress_max_minutes', 20)))

        with self._lock('shortlist_autopilot_apply'):
            result = self._a().start_applying()
            stats.batches_started += 1
            for job in approved:
                job['status'] = 'APPLY_STARTED'
            self._save_state()
            print('\n[SHORTLIST BOT] ' + tool_result_text(result)[:2000])

            deadline = time.monotonic() + max_minutes * 60
            last = ''
            while time.monotonic() < deadline:
                time.sleep(poll)
                try:
                    progress = tool_result_text(self._a().progress())
                except Exception as exc:  # noqa: BLE001
                    print(f'  progress warning: {exc}')
                    continue
                if progress != last:
                    compact = re.sub(r'\s+', ' ', progress).strip()
                    print('  progress: ' + compact[:500])
                    last = progress
                if _batch_complete(progress):
                    for job in self.state:
                        if job.get('status') == 'APPLY_STARTED':
                            job['status'] = 'BATCH_FINISHED'
                    self._save_state()
                    print('  batch complete ✓')
                    return True

            print('  progress timeout; batch Shortlist tarafında çalışmaya devam ediyor olabilir.')
            return False

    # ------------------------------------------------------------------
    # Full cycle
    # ------------------------------------------------------------------
    def run_cycle(self) -> AutoCycleStats:
        stats = AutoCycleStats()
        self.sync_base_profile()
        matches = self.discover_matches(stats)
        self.queue_matches(matches, stats)

        # Work in bounded application batches. If >batch_size jobs were queued,
        # subsequent passes consume the rest without another search.
        while True:
            approved = self.prefill_and_auto_approve(stats)
            if approved <= 0:
                break
            self.start_batch_and_wait(stats)

        return stats

    def print_stats(self, stats: AutoCycleStats) -> None:
        print('\n' + '=' * 88)
        print('SHORTLIST AUTOPILOT — CYCLE ÖZETİ')
        print('=' * 88)
        print(
            f'Search:{stats.searches} | raw:{stats.raw_jobs} | match:{stats.accepted} | '
            f'reject:{stats.rejected} | duplicate:{stats.duplicate}'
        )
        print(
            f'Queued:{stats.queued} | queue_failed:{stats.queue_failed} | '
            f'prefilled:{stats.prefilled} | approved:{stats.approved} | '
            f'review_required:{stats.review_required} | batches:{stats.batches_started}'
        )
        review = [j for j in self.state if j.get('status') == 'AUTO_REVIEW_REQUIRED']
        if review:
            print(f'\nBloklamadan review kuyruğuna bırakılan: {len(review)}')
            for job in review[-10:]:
                print(f"- {job.get('title')} — {job.get('company')} | {', '.join(job.get('risk_reasons') or [])}")

    def run_autopilot(self) -> int:
        continuous = bool(self.auto.get('continuous_until_stopped', True))
        sleep_seconds = max(60, int(self.auto.get('cycle_sleep_seconds', 1800)))
        try:
            self.connect()
            self.endpoint_self_check()
            print('\nAUTOPILOT AKTİF')
            print('Dar rol sorguları + yerel fit filtresi + otomatik queue/prefill/approve/submit.')
            print('Sadece riskli/şüpheli başvurular AUTO_REVIEW_REQUIRED olarak ayrılır; pipeline durmaz.')
            print('Ctrl+C ile durdurabilirsin.\n')

            while True:
                stats = self.run_cycle()
                self.print_stats(stats)
                if not continuous:
                    return 0
                print(f'\nYeni ilanlar için {sleep_seconds // 60} dk sonra yeni cycle. Ctrl+C ile durdur.')
                left = sleep_seconds
                while left > 0:
                    chunk = min(10, left)
                    time.sleep(chunk)
                    left -= chunk
        except KeyboardInterrupt:
            print('\nShortlist Autopilot durduruldu.')
            return 130
        finally:
            self.close()
