from __future__ import annotations

from app import applicant

import json
import re
import unicodedata
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from playwright.sync_api import BrowserContext, Page

from . import interrupted, search_history
from .ats_router import ATSRouter
from .database import ExternalDatabase
from .job_filters import blocked_title_word, not_remote, off_field_advert, remote_only
from .language_gate import non_english, required_language, text_language
from .local_engine.exceptions import HotSkip
from .local_engine.location_block import LOCATION_BLOCK_STATUS
from .models import ExternalJob
from .shortlist_bridge import ShortlistBridge
from .. import obs


SEARCH_PREFIXES = (
    "https://www.linkedin.com/jobs/search/",
    "https://linkedin.com/jobs/search/",
    "http://www.linkedin.com/jobs/search/",
    "http://linkedin.com/jobs/search/",
    "https://www.linkedin.com/jobs/search-results/",
    "https://linkedin.com/jobs/search-results/",
)

EASY_APPLY_RX = re.compile(
    r"linkedin\s+apply|easy\s+apply|kolay başvuru|einfach bewerben|"
    r"candidature simplifi|solicitud sencilla",
    re.I,
)
APPLIED_RX = re.compile(
    r"(?:^|\b)(?:applied|başvuruldu|başvurdun|application submitted|you applied|bewerbung gesendet|"
    r"candidature envoyée|candidature envoyee|solicitud enviada|candidatura inviata|"
    r"sollicitatie verzonden|gesolliciteerd|postulé|postule)(?:\b|$)",
    re.I,
)


@dataclass(slots=True)
class ScanStats:
    processed: int = 0
    shortlist_queued: int = 0
    easy_skipped: int = 0
    already_applied: int = 0
    local_pending: int = 0
    manual_review: int = 0
    failed: int = 0


_DEMANDED_LANGUAGES = {
    "german": "de", "deutsch": "de", "french": "fr", "français": "fr", "francais": "fr", "dutch": "nl",
    "flemish": "nl", "polish": "pl", "italian": "it", "spanish": "es", "portuguese": "pt", "czech": "cs",
    "slovak": "sk", "hungarian": "hu", "romanian": "ro", "swedish": "sv", "danish": "da", "norwegian": "no",
    "finnish": "fi", "greek": "el", "bulgarian": "bg", "croatian": "hr", "serbian": "sr", "slovenian": "sl",
    "lithuanian": "lt", "latvian": "lv", "estonian": "et", "russian": "ru", "ukrainian": "uk",
    "japanese": "ja", "korean": "ko", "mandarin": "zh", "chinese": "zh", "cantonese": "zh", "arabic": "ar",
    "hebrew": "he", "luxembourgish": "lb", "turkish": "tr",
}


def title_demands_language(title: str) -> str:
    """A language the title requires that the applicant does not speak, "" otherwise.

    D-ploy's "IT Service Desk Analyst (Remote, German, French)" and "IT
    Onsite Technician (Warszawa, ... English, Polish)" were opened, filled
    and failed (2026-12-11): the title already said no. A title naming a
    language names its requirement."""
    text = str(title or "")
    for word in re.findall(r"[A-Za-zÀ-ÿ]+", text):
        code = _DEMANDED_LANGUAGES.get(word.casefold())
        if code and code not in applicant.working_language_codes():
            return code
    return ""


def card_language(title: str) -> str:
    """The local language a card's title is written in, "" when English/unsure.

    Only a title with no English half counts: "(EN)", a bare "H/F" and
    "Administrateur ... / Systems administrator" are opened and read."""
    from .indeed_scanner import title_language

    text = str(title or "")
    demanded = title_demands_language(text)
    if demanded:
        return demanded
    if re.search(r"\(\s*(?:EN|English)\s*\)|english[- ]speaking", text, re.I):
        return ""
    text = re.sub(r"\([^)]*\)|(?<!\w)(?:[HFMWDX]\s*/\s*){1,3}[HFMWDX](?!\w)", " ", text, flags=re.I)
    parts = [p for p in re.split(r"\s+[-\u2013|]\s+|\s*[/|]\s*", text) if len(p.split()) >= 2] or [text]
    found = [title_language(p) for p in parts]
    return found[0] if all(found) else ""


class ExternalLinkedInScanner:
    """LinkedIn discovery for External Apply mode only.

    This class intentionally does not import or call app.linkedin.LinkedInApplyBot.
    It uses its own search-page scanner and never opens Easy Apply forms.
    """

    def __init__(
        self,
        page: Page,
        db: ExternalDatabase,
        bridge: ShortlistBridge,
        config: dict[str, Any],
        project_root: Path,
        local_handler: Callable[[str], bool] | None = None,
    ) -> None:
        self.page = page
        self.context: BrowserContext = page.context
        self.db = db
        self.bridge = bridge
        self.config = config
        self.project_root = project_root
        self.external_cfg = config.get("external", {})
        self.router = ATSRouter(config)
        # External URL pre-resolution is disabled by design. Opening a probe
        # tab per job to unwrap the LinkedIn redirect cost one extra
        # navigation, was the most fragile step in the scan, and produced
        # nothing the LinkedIn handoff adapter cannot do itself. Every job now
        # goes straight to the Local ATS engine starting from the LinkedIn
        # detail page, which finds and clicks the real external CTA in the same
        # tab it already controls.
        self.search_page: Page | None = None
        self.search_template_url = ""
        self.list_scroll_top = 0
        # LinkedIn rate-limit guard.  A 429 from any jobs/search XHR or
        # navigation sets a bounded cooldown instead of hammering the same
        # endpoint until LinkedIn escalates the throttle.
        self._li_429_count = 0
        self._li_rate_limit_until = 0.0
        self._li_last_429_url = ""
        self._li_response_guard_installed = False
        self.results_page_size = int(self.external_cfg.get("results_page_size", 25))
        self.max_result_pages = int(self.external_cfg.get("max_result_pages", 40))
        self.max_jobs = int(self.external_cfg.get("max_jobs_per_run", 100))
        self.debug_dir = project_root / "data" / "external_debug"
        self.debug_dir.mkdir(parents=True, exist_ok=True)
        self.processed_ids: set[str] = set()
        self.local_handler = local_handler
        self._hot_skip_event = threading.Event()
        self._hot_skip_previous: Any = None
        # LINKEDIN VIEW BUDGET (user, 2026-11-30): two account restrictions for
        # reading too much. Goal 120 application tries per rolling 24 h, ceiling
        # 200 job views (user, 2026-12-04), 45-90 s apart; the
        # link goes to a queue and is applied in the waits, off LinkedIn.
        from .linkedin_budget import LinkedInBudget
        budget_cfg = dict(self.external_cfg.get("linkedin_budget") or {})
        self.budget_enabled = bool(budget_cfg.get("enabled", True))
        self.budget = LinkedInBudget(
            project_root / "data" / "external_runtime" / "linkedin_views.json",
            daily_cap=int(budget_cfg.get("daily_cap", 200)),
            daily_tries=int(budget_cfg.get("daily_tries", 120)),
            min_gap=float(budget_cfg.get("min_gap_seconds", 45)),
            max_gap=float(budget_cfg.get("max_gap_seconds", 90)),
        )
        self._in_slot = False
        self._cap_told = False
        self._language_odds: Any = None

    def _install_rate_limit_guard(self) -> None:
        """No-op.

        The old V40 client-side 6/12/24/45 second LinkedIn cooldown is disabled.
        We keep navigation deduplication, which is the important protection:
        the scanner no longer refreshes the same /jobs/search page per card.
        """
        self._li_response_guard_installed = True

    def _respect_linkedin_rate_limit(self) -> None:
        """No artificial client-side cooldown."""
        return

    def _safe_linkedin_goto(
        self,
        url: str,
        *,
        timeout: int = 45_000,
        wait_until: str = "domcontentloaded",
    ) -> None:
        current = self.without_current_job(str(self.page.url or ""))
        target = self.without_current_job(str(url or ""))

        # Preserve the optimization that fixed the original LinkedIn request
        # burst: never reload the exact same jobs/search state.
        if current == target and self.is_search_url(current):
            return

        self._linkedin_slot(view=False)
        self.page.goto(url, wait_until=wait_until, timeout=timeout)

    def _likely_local_language(self, card: dict[str, Any]) -> bool:
        """Saves the view an advert in a local language would cost (language_predict)."""
        if not self.budget_enabled:
            return False
        from .language_predict import THRESHOLD, load
        if self._language_odds is None:
            self._language_odds = load(self.db.conn)
        return self._language_odds.probability(
            str(card.get("company") or ""), str(card.get("title") or ""), str(card.get("location") or "")) >= THRESHOLD

    # -- view budget + link queue -------------------------------------------
    _requeued = False

    def _queued_links(self) -> list[str]:
        if not self._requeued:
            # A link taken by a run that was cut off goes back to the queue:
            # opening the card again would spend a second LinkedIn view.
            self._requeued = True
            for r in self.db.list_by_status("LOCAL_PENDING"):
                if str(r["last_error"] or "") == "applier took the queued link":
                    self.db.set_status(str(r["linkedin_job_id"]), "LINK_QUEUED", "re-queued after an interrupted run")
            try:
                interrupted.requeue(self.db, lambda job_id: not job_id.startswith("indeed_"))
            except Exception as exc:  # noqa: BLE001 - the search goes on without it
                obs.swallowed(exc, "interrupted.requeue")
        return [
            str(r["linkedin_job_id"]) for r in self.db.list_by_status("LINK_QUEUED")
            if not str(r["linkedin_job_id"]).startswith("indeed_") and not self._site_is_down(r)
        ]

    def _site_is_down(self, row: Any) -> bool:
        """The employer's host has no address now: the link waits in the queue.

        Every *.icims.com name stopped resolving on 2026-12-26; a job taken
        then lost one of its two tries and a week. Asked again after 20
        minutes; a host still dead three days on is taken, and fails.
        """
        host = urlsplit(str(row["external_url"] or "")).hostname or ""
        if not host:
            return False
        asked = self.__dict__.setdefault("_dead_hosts", {})
        until = asked.get(host)
        if until is None or time.monotonic() >= until:
            if self._resolves(host) or not self._resolves("www.linkedin.com"):
                asked.pop(host, None)
                return False
            asked[host] = time.monotonic() + 1200
            print(f"[KUYRUK] {host} şu an açılmıyor; bağlantı kuyrukta bekliyor.")
            obs.event("queue.host_down", host=host)
        try:
            queued = datetime.fromisoformat(str(row["updated_at"]))
            return (datetime.now(queued.tzinfo) - queued).days < 3
        except ValueError:
            return False

    @staticmethod
    def _resolves(host: str) -> bool:
        import socket

        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            return False

    def _links_off_linkedin(self, cards: list[dict[str, Any]], stats: ScanStats) -> list[dict[str, Any]]:
        """Queue the cards whose link a public job board gives; return the rest.

        The queue is applied before anything is opened on LinkedIn."""
        from .board_lookup import find_links
        from .unattended import beat

        print(f"\n[LİSTE] sayfa okundu, hiçbir ilan açılmadı: {stats.processed} elendi, {len(cards)} uygun aday.")
        # Consecutive pages with nothing new: the search is spent (see
        # _go_to_next_results_page).
        self._dry_pages = 0 if cards else int(getattr(self, "_dry_pages", 0)) + 1
        if not cards:
            return []
        earlier: dict[str, list[str]] = {}
        for card in cards:
            earlier[str(card["job_id"])] = [str(r[0]) for r in self.db.conn.execute(
                "SELECT DISTINCT external_url FROM external_jobs WHERE company=? COLLATE NOCASE "
                "AND external_url LIKE 'http%' AND external_url NOT LIKE '%linkedin.com%' LIMIT 12",
                (str(card.get("company") or "").strip(),))]
        found = find_links(cards, earlier, beat)
        rest: list[dict[str, Any]] = []
        for card in cards:
            job_id, link = str(card["job_id"]), found.get(str(card["job_id"]), "")
            if not link or self._url_country_is_skipped(link):
                rest.append(card)
                continue
            decision = self.router.route(link)
            job = ExternalJob(job_id, self.url_for_job(job_id), str(card.get("title") or ""),
                              str(card.get("company") or ""), str(card.get("location") or ""))
            job.external_url = job.final_url = link
            job.ats, job.route = decision.ats, "local_pending"
            self.db.upsert_job(job)
            self.db.set_resolution(job_id, external_url=link, final_url=link, ats=decision.ats, route="local_pending")
            self.db.set_status(job_id, "LINK_QUEUED", "link from the company's public job board")
            stats.local_pending += 1
            stats.processed += 1
            print(f"[LİSTE] bağlantı LinkedIn açılmadan bulundu: {job.title} — {job.company}: {link}")
        print(f"[LİSTE] {len(found)} bağlantı şirketlerin kendi sayfasından; {len(rest)} ilan LinkedIn'de tek tek, aralıklı açılacak "
              f"({self.budget.used()}/{self.budget.daily_cap}).")
        while self._apply_one_queued():
            beat()
        self._ensure_search_page()
        return rest

    def _refill_from_boards(self) -> None:
        """An empty queue is filled from the companies' own job boards (board_source)."""
        feed_cfg = dict(self.external_cfg.get("company_boards") or {})
        if not bool(feed_cfg.get("enabled", True)):
            return
        from .board_source import BoardFeed

        feed = getattr(self, "_board_feed", None)
        try:
            if feed is not None:
                # Read on a thread (minutes for Workday); queued when it is done.
                if feed.collect(self.db, self.router) is None:
                    return
            if self._queued_links():
                return
            feed = self._board_feed = BoardFeed(
                self.project_root / "data" / "external_runtime" / "company_boards.json",
                hours=float(feed_cfg.get("hours", 8)), per_company=int(feed_cfg.get("per_company", 2)))
            if feed.due():
                feed.start(self.db.path, self.config, skipped_place=self._location_is_skipped)
        except Exception as exc:  # noqa: BLE001 - LinkedIn goes on without it
            obs.swallowed(exc, "board_source.refill")

    def _apply_one_queued(self) -> bool:
        """The applier: one queued job, on the employer's site (no LinkedIn)."""
        # No applier yet (the first LinkedIn wait comes before the handler is
        # attached): taking the link would strand it as LOCAL_PENDING until the
        # next program start (3 requeued jobs, 2026-12-21).
        if self.local_handler is None:
            return False
        queued = self._queued_links()
        if not queued:
            return False
        job_id = queued[0]
        row = self.db.get_job(job_id)
        # A title refused since the link was queued is not applied to.
        refused = blocked_title_word(str(row["title"] or ""), self.config)
        if refused:
            print(f"[KUYRUK] elendi ({refused}) — {row['title']}")
            self.db.set_status(job_id, "TITLE_SKIPPED", f"Skipped title word: {refused}")
            return True
        print("\n" + "#" * 72)
        print(f"[KUYRUK] {row['title']} — {row['company']} ({len(queued)} bağlantı kuyrukta)")
        self.db.set_status(job_id, "LOCAL_PENDING", "applier took the queued link")
        try:
            self._apply_local_immediately(job_id)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "UnattendedStop":
                raise
            obs.swallowed(exc, "linkedin_queue.apply")
        # The engine closes its own tab; the tabs still open are the CAPTCHA
        # ones left for the person and are never closed here.
        return True

    def _idle(self, seconds: float) -> None:
        from .unattended import beat

        from ..browser import idle_sleep

        idle_sleep(max(0.0, min(5.0, seconds)))
        beat()
        hook = getattr(self, "between_jobs_hook", None)
        if callable(hook):
            hook()

    def _linkedin_slot(self, *, view: bool) -> None:
        """Wait until LinkedIn may be read again; apply queued links meanwhile.

        ``view`` = a job detail (counted toward the daily cap); otherwise a
        results page (paced, not counted)."""
        if not self.budget_enabled or self._in_slot:
            return
        self._in_slot = True
        applied = False
        try:
            self._refill_from_boards()
            while view and self.budget.full(len(self._queued_links())):
                if not self._cap_told and self.budget.full():
                    self._cap_told = True
                    resume = time.strftime("%H:%M", time.localtime(self.budget.free_at()))
                    print(f"\n[LINKEDIN-LİMİT] 24 saatte {self.budget.tries()}/{self.budget.daily_tries} başvuru denendi, "
                          f"{self.budget.used()}/{self.budget.daily_cap} ilan görüntülendi; "
                          f"LinkedIn {resume}'e kadar açılmaz. Kuyruktaki {len(self._queued_links())} bağlantı uygulanıyor.")
                    obs.event("linkedin_budget.cap", used=self.budget.used(), tries=self.budget.tries())
                if self._apply_one_queued():
                    applied = True
                else:
                    self._refill_from_boards()
                    if not self._queued_links():
                        self._idle(min(60.0, self.budget.free_at() - time.time()))
            self._cap_told = False
            # Said out loud: a silent 45-90 s wait looked like a dead program
            # and was closed after a minute (2026-12-02).
            left = self.budget.wait_seconds()
            if left > 3:
                print(f"[LINKEDIN] sıradaki {'ilan' if view else 'sonuç sayfası'} {int(left)} sn sonra açılacak "
                      f"({self.budget.used()}/{self.budget.daily_cap} görüntüleme, {self.budget.tries()}/{self.budget.daily_tries} başvuru denemesi / 24 sa, kuyruk {len(self._queued_links())}).")
            while self.budget.wait_seconds() > 0:
                if self._apply_one_queued():
                    applied = True
                else:
                    self._idle(self.budget.wait_seconds())
            self.budget.record(view=view)
        finally:
            self._in_slot = False
        if applied and view:
            self._ensure_search_page()

    @staticmethod
    def is_search_url(url: str) -> bool:
        value = str(url or "").casefold()
        return any(value.startswith(prefix) for prefix in SEARCH_PREFIXES)

    def search_location(self) -> str:
        """The location the applicant's search filters on, e.g. "Canada".

        A card names a province more often than a country ("London, ON"),
        and sometimes nothing but "Remote"; the search itself names the
        country -- in the URL when LinkedIn kept the text, else in the
        location box. The pay country's last resort.
        """
        page = self.search_page or self.page
        found = ""
        try:
            query = dict(parse_qsl(urlsplit(str(page.url)).query))
            for key in ("location", "geoName", "locationFallback"):
                if query.get(key):
                    found = str(query[key]).replace("+", " ").strip()
                    break
            if not found and "linkedin.com" in str(page.url):
                box = page.locator(
                    'input[aria-label*="location" i],input[id*="location" i],'
                    'input[name*="location" i]'
                ).first
                if box.count():
                    found = str(box.input_value(timeout=800) or "").strip()
        except Exception as _obs_exc:  # noqa: BLE001 - the card still decides
            obs.swallowed(_obs_exc, "search_location")
            found = ""
        if found:
            self._last_search_location = found
        return found or str(getattr(self, "_last_search_location", "") or "")

    #: Words that name a rotation region on the page ("Dubai" in the
    #: location box, "jobs in UAE" in the search box).
    _REGION_ALIASES = {
        "europe": ("europe", "european union", "avrupa"),
        "dubai": ("dubai", "uae", "united arab emirates", "emirates", "birleşik arap emirlikleri"),
        "canada": ("canada", "kanada"),
        "united states": ("united states", "usa", "amerika"),
        "australia": ("australia", "avustralya"),
    }

    def _page_location_texts(self) -> dict[str, list[str]]:
        """What the page says about the location: the button beside "N results"
        ("Dubai, United Arab Emirates") first, then the search inputs."""
        try:
            got = self.page.evaluate(r"""() => {
                const seen = el => { const r = el.getBoundingClientRect(); return r.width > 4 && r.height > 4; };
                const near = [], inputs = [];
                for (const el of document.querySelectorAll('input[type=text],input[type=search],input:not([type])')) {
                    if (seen(el) && String(el.value || '').trim()) inputs.push(String(el.value).trim());
                }
                for (const el of document.querySelectorAll('button,a,[role=button],[role=combobox]')) {
                    if (!seen(el) || el.closest('[componentkey^="job-card-component-ref-"],li[data-occludable-job-id],[data-job-id]')) continue;
                    const t = String(el.innerText || el.getAttribute('aria-label') || '').trim();
                    if (!t || t.length > 80 || /\bresults?\b|sonuç/i.test(t)) continue;
                    const box = el.parentElement && el.parentElement.parentElement;
                    const around = String((box && box.innerText) || '');
                    if (/\bresults?\b|sonuç/i.test(around) && around.length < 200) near.push(t);
                }
                return {near, inputs};
            }""") or {}
            return {"near": [str(x) for x in got.get("near") or []], "inputs": [str(x) for x in got.get("inputs") or []]}
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "page_location_texts")
            return {"near": [], "inputs": []}

    def _geo_id_for(self, text: str) -> str:
        """LinkedIn's own location lookup (the box's typeahead): name -> geoId.
        Measured 2026-11-18: "Dubai, United Arab Emirates" 106204383, "Germany"
        101282230, "European Union" 91000000."""
        try:
            hits = self.page.evaluate(r"""async (q) => {
                const m = document.cookie.match(/JSESSIONID="?([^";]+)"?/);
                const url = '/voyager/api/graphql?variables=(keywords:' + encodeURIComponent(q)
                  + ',query:(typeaheadFilterQuery:(geoSearchTypes:List(POSTCODE_1,POSTCODE_2,POPULATED_PLACE,ADMIN_DIVISION_1,ADMIN_DIVISION_2,COUNTRY_REGION,MARKET_AREA,COUNTRY_CLUSTER)),typeaheadUseCase:JOBS),type:GEO)'
                  + '&queryId=voyagerSearchDashReusableTypeahead.4c7caa85341b17b470153ad3d1a29caf';
                const r = await fetch(url, {headers: {'csrf-token': m ? m[1] : '', 'accept': 'application/vnd.linkedin.normalized+json+2.1'}, credentials: 'include'});
                if (!r.ok) return [];
                const j = await r.json();
                const els = (((j.data || {}).data || {}).searchDashReusableTypeaheadByType || {}).elements || [];
                return els.slice(0, 6).map(e => [((e.title || {}).text) || '', String(e.trackingUrn || '')]);
            }""", text) or []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "geo_id_for")
            return ""
        want = re.sub(r"\s+", " ", text).strip().casefold()
        ranked = sorted(hits, key=lambda h: str(h[0]).strip().casefold() != want)
        for title, urn in ranked:
            m = re.search(r"urn:li:geo:(\d+)", str(urn))
            if m:
                return m.group(1)
        return ""

    def _with_page_location(self, url: str) -> str:
        """The location the operator set ON THE PAGE, put into the search.

        LinkedIn's new results page keeps the location out of the address
        (it remembers it): the operator searched "jobs" in Dubai, the URL said
        only keywords=jobs, and the run went to Europe (user, 2026-11-18).
        ANY location works: the name on the location button is looked up with
        LinkedIn's own location typeahead and its geoId goes into the search.
        """
        parts = urlsplit(str(url or ""))
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        if {"geoId", "location"} & {k for k, _ in pairs}:
            return url
        found = self._page_location_texts()

        def with_geo(geo: str, text: str, how: str) -> str:
            print(f"[FİLTRE] adreste konum yok; sayfadaki konum '{text[:60]}' -> geoId {geo} ({how})")
            obs.event("linkedin.page_location", text=text[:80], geo=geo, how=how)
            return urlunsplit((parts.scheme, parts.netloc, parts.path,
                               urlencode(pairs + [("geoId", geo)], doseq=True), parts.fragment))

        for text in found["near"]:
            geo = self._geo_id_for(text)
            if geo:
                return with_geo(geo, text, "LinkedIn konum araması")
        # The lookup failed (LinkedIn changed it): rotation regions by name.
        cfg = dict(dict(self.config.get("external", {}) or {}).get("search_rotation", {}) or {})
        for text in found["near"] + found["inputs"]:
            low = f" {re.sub(r'[^a-z0-9ığüşöç]+', ' ', text.casefold())} "
            for name, geo in self._rotation_regions(cfg):
                aliases = self._REGION_ALIASES.get(name.casefold(), (name.casefold(),))
                if any(f" {a} " in low for a in aliases):
                    return with_geo(geo, text, f"bölge {name}")
        obs.event("linkedin.page_location_unmatched", texts=" | ".join(found["near"] + found["inputs"])[:400])
        if found["near"]:
            print(f"[FİLTRE] UYARI: sayfadaki konum '{found['near'][0][:60]}' çözülemedi; LinkedIn'in hatırladığı konumla aranacak")
        return url

    @staticmethod
    def without_current_job(url: str) -> str:
        parts = urlsplit(str(url))
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.casefold() != "currentjobid"]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), parts.fragment))

    @staticmethod
    def without_easy_apply_filter(url: str) -> str:
        parts = urlsplit(str(url))
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.casefold() != "f_al"]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), parts.fragment))

    def url_for_job(self, job_id: str) -> str:
        parts = urlsplit(self.search_template_url)
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.casefold() != "currentjobid"]
        query.append(("currentJobId", job_id))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), parts.fragment))

    def open_start_page(self) -> None:
        start_url = str(self.config.get("linkedin", {}).get("start_url") or "https://www.linkedin.com/jobs/search/")
        if not self.page.url or self.page.url == "about:blank" or "linkedin.com" not in self.page.url.casefold():
            self._safe_linkedin_goto(start_url, wait_until="domcontentloaded", timeout=60_000)

    def wait_for_user_setup(self, search_url: str = "") -> None:
        if search_url:
            # A search given on the command line (--search-url) is the
            # operator's setup: opened here, no ENTER waited for.
            print(f"\nEXTERNAL APPLY MODU — komut satırındaki arama açılıyor: {search_url}")
            self.page.goto(search_url, wait_until="domcontentloaded", timeout=60_000)
            self.page.wait_for_timeout(2_500)
        else:
            print("\nEXTERNAL APPLY MODU")
            print("1. Gerekirse LinkedIn hesabına giriş yap.")
            print("2. Jobs sayfasında istediğin keyword/location/date/experience filtrelerini ayarla.")
            print("3. External ilanları görebilmek için Easy Apply filtresi KAPALI olmalı.")
            print("4. /jobs/search/ sekmesini açık bırak.")
            self._setup_urls = self._search_tab_urls()
            menu_input = getattr(self, "menu_input", None) or input
            menu_input("Hazır olduğunda ENTER'a bas: ")

        page = self._find_search_page()
        if page is None:
            # No search tab is open (the operator closed it, or only its
            # "jobs" front page is there): opened here. It ended the program
            # (2026-12-13, 2026-12-20).
            page = next((p for p in self.context.pages if not p.is_closed() and "linkedin.com" in str(p.url or "").casefold()), None)
            if page is None:
                from app.browser import background_page
                page = background_page(self.context)
            start_url = str(self.config.get("linkedin", {}).get("start_url") or "https://www.linkedin.com/jobs/search/")
            if not self.is_search_url(start_url):
                start_url = "https://www.linkedin.com/jobs/search/"
            print(f"[LINKEDIN] açık arama sekmesi yok; açılıyor: {start_url}")
            page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)
            if not self.is_search_url(page.url):
                raise RuntimeError(f"LinkedIn arama sayfası açılamadı (oturum?): {page.url[:120]}")
        self.search_page = page
        self.page = page
        self.page.set_default_timeout(10_000)
        self.page.bring_to_front()
        self._install_rate_limit_guard()

        current = self.without_current_job(self.page.url)
        query = {k.casefold(): v.casefold() for k, v in parse_qsl(urlsplit(current).query, keep_blank_values=True)}
        if query.get("f_al") == "true":
            # External mode only: preserve every other user filter and remove only
            # LinkedIn's Easy Apply filter, otherwise external jobs are hidden.
            current = self.without_easy_apply_filter(current)
            print("Easy Apply filtresi External modda kaldırılıyor; diğer LinkedIn filtrelerin korunuyor.")
            self._safe_linkedin_goto(current, wait_until="domcontentloaded", timeout=45_000)
            self.page.wait_for_timeout(800)

        self.search_template_url = self._with_page_location(self.without_current_job(self.page.url))
        self.lock_filters(self.search_template_url)
        self._scan_visible_cards()
        try:
            self.list_scroll_top = int(
                self.page.evaluate("() => Number(document.querySelector('[data-yaa-ext-list-root=\"active\"]')?.scrollTop || 0)") or 0
            )
        except Exception:
            self.list_scroll_top = 0

        print("\nEXTERNAL SEARCH KİLİTLENDİ")
        print(f"URL: {self.search_template_url}")
        print("Easy Apply ilanları External modda atlanır; çalışan Easy Apply koduna dokunulmaz.")

    #: Query keys that move inside one search without changing what it asks
    #: for: the page offset, the selected card, LinkedIn's own tracking.
    _VOLATILE_SEARCH_KEYS = {
        "start", "currentjobid", "origin", "refresh", "trk", "trackingid", "refid",
        "lipi", "position", "pagenum", "ebp", "sessionid", "originalsubdomain",
        "spellcorrectionenabled", "discover", "discoveryorigin", "savedsearchid",
        # LinkedIn's own bookkeeping, never a filter: a lost session lands on
        # /jobs/search/?sessionRedirect=<the search>&original_referer= and the
        # drift guard ADOPTED it as the locked search, nesting it deeper on
        # every page until every role read empty (2026-11-23).
        "searchresultsorigin", "original_referer", "sessionredirect",
    }

    @classmethod
    def filter_state(cls, url: str) -> dict[str, str]:
        """What a results URL asks for: keywords, location, every f_* filter, sort."""
        out: dict[str, list[str]] = {}
        for key, value in parse_qsl(urlsplit(str(url or "")).query, keep_blank_values=True):
            if key.casefold() in cls._VOLATILE_SEARCH_KEYS:
                continue
            # "f_E=2%2C3" and "f_E=2&f_E=3" ask for the same thing.
            out.setdefault(key, []).extend(x.strip() for x in value.split(",") if x.strip() or not value)
        return {k: ",".join(sorted(v)) for k, v in sorted(out.items())}

    def lock_filters(self, url: str) -> None:
        """THE SEARCH THE OPERATOR SET IS THE SEARCH. LinkedIn changes filters
        on its own (a re-added Easy Apply filter, a dropped date or location
        filter after a redirect) and every later page URL was derived from
        whatever the tab showed, so a drift became the new search for the rest
        of the run. The filters are locked here and every results URL is built
        from the lock."""
        parts = urlsplit(str(url or ""))
        self.locked_search = {
            "base": urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")),
            "filters": self.filter_state(url),
            # Rebuilt exactly as the operator's URL wrote them.
            "pairs": [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                      if k.casefold() not in self._VOLATILE_SEARCH_KEYS],
        }
        self._filter_drift_repairs = 0
        obs.event("linkedin.filters_locked", filters=self.locked_search["filters"], url=str(url)[:400])
        print(f"[FİLTRE] kilitlendi: {self.locked_search['filters']}")
        search_history.started(self.locked_search["pairs"])

    def prefer_newest(self) -> bool:
        """Re-sort the locked search by date once every result has been seen.

        Ordered by relevance, a new posting lands anywhere in the list, so
        the end-of-results rescan of page 1 found only processed cards: on
        2026-10-15 the run sat from 16:03 to 20:31 without one new job.
        Sorted newest first, whatever was posted since sits at the top.
        True when the sort changed.
        """
        lock = getattr(self, "locked_search", None)
        if not lock:
            return False
        if self._rotate_search(lock):
            return True
        if getattr(self, "_sort_unsupported", False):
            # THE NEW RESULTS PAGE DROPS sortBy. /jobs/search-results/ served
            # the locked search without it, the drift guard adopted that, and
            # every 180 s the same relevance page 1 was re-read: "İşlenen:0"
            # forever (2026-10-16). The date filter it does keep narrows the
            # list to what was posted since, which is what the sort was for.
            if ("f_TPR", "r86400") in lock["pairs"]:
                return False
            pairs = [(k, v) for k, v in lock["pairs"] if k != "f_TPR"]
            pairs.append(("f_TPR", "r86400"))
            lock["pairs"] = pairs
            lock["filters"] = self.filter_state(self.locked_url(0))
            obs.event("linkedin.recent_window", filters=lock["filters"])
            print("[FİLTRE] LinkedIn sıralamayı kabul etmiyor; tüm sonuçlar görüldü, arama son 24 saatin ilanlarına daraltıldı (f_TPR=r86400).")
            return True
        pairs = [(k, v) for k, v in lock["pairs"] if k != "sortBy"]
        if ("sortBy", "DD") in lock["pairs"]:
            return False
        pairs.append(("sortBy", "DD"))
        lock["pairs"] = pairs
        lock["filters"] = self.filter_state(self.locked_url(0))
        obs.event("linkedin.sort_newest", filters=lock["filters"])
        print("[FİLTRE] tüm sonuçlar görüldü; arama artık en yeni ilanlar önce sıralanıyor (sortBy=DD).")
        return True

    #: Used only when external.search_rotation.keywords is empty: the roles
    #: the applicant has held.
    @property
    def DEFAULT_ROTATION_KEYWORDS(self) -> tuple[str, ...]:
        return applicant.role_titles()

    #: LinkedIn geoIds, in order; overridden by
    #: external.search_rotation.regions ([[name, geoId], ...]).
    DEFAULT_ROTATION_REGIONS = (
        ("Europe", "91000000"), ("Dubai", "106204383"), ("Canada", "101174742"),
        ("United States", "103644278"), ("Australia", "101452733"),
    )

    def unattended_search(self, url: str) -> str:
        """The search an unattended run locks: a real role, a region, a week.

        2026-11-11: started from the menu on LinkedIn's bare /jobs page, the
        run locked "keywords=jobs" -- no location, no date -- and spent the
        morning on safety engineers in Berlin and onsite engineers in
        Vilnius. A keyword outside the rotation list becomes its first role,
        a search with no location gets the first rotation region, and the
        rotation's time window is applied.
        """
        cfg = dict(dict(self.config.get("external", {}) or {}).get("search_rotation", {}) or {})
        parts = urlsplit(str(url or ""))
        if not parts.netloc:
            return url
        pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if k.casefold() not in self._VOLATILE_SEARCH_KEYS]
        keys = {k for k, _ in pairs}
        words = [str(w).strip() for w in (cfg.get("keywords") or self.DEFAULT_ROTATION_KEYWORDS) if str(w).strip()]
        keyword = next((v for k, v in pairs if k == "keywords"), "").strip()
        # THE OPERATOR'S SEARCH RUNS AS SET (user, 2026-11-18: "if I set it
        # with jobs it should stay jobs; if I set Dubai it starts with
        # Dubai"). The role list and the region rotation take over only when
        # this search has been read to the end (_rotate_search). Only a
        # search with no keyword at all gets the first role.
        if words and not keyword:
            pairs = [(k, v) for k, v in pairs if k != "keywords"] + [("keywords", words[0])]
            print(f"[FİLTRE] aramada anahtar kelime yok; '{words[0]}' ile başlanıyor")
        # No location in the address is NOT "no location": LinkedIn searches
        # the one it remembers (the operator's last choice). It is kept.
        base = urlunsplit((parts.scheme or "https", parts.netloc, parts.path, "", ""))
        if "/jobs/search" not in base:
            base = "https://www.linkedin.com/jobs/search-results/"
        return f"{base}?{urlencode(pairs, doseq=True)}"

    def _rotation_regions(self, cfg: dict) -> list[tuple[str, str]]:
        raw = cfg.get("regions")
        if raw is None:
            raw = self.DEFAULT_ROTATION_REGIONS
        out = []
        for item in raw or ():
            try:
                name, geo = str(item[0]), str(item[1]).strip()
            except (TypeError, IndexError, KeyError):
                continue
            if geo:
                out.append((name, geo))
        return out

    def _rotate_search(self, lock: dict) -> bool:
        """ONE SEARCH RUNS OUT; THE NIGHT DOES NOT.

        LinkedIn shows about a thousand results per search and its new results
        page drops sortBy, so a finished search re-read the same seen cards
        every 180 s (2026-10-16, "İşlenen:0" all night). When every result has
        been seen, the next role keyword runs over the operator's own location
        and filters, limited to the past week so each pass brings fresh posts.
        The list cycles: a keyword seen again a few hours later shows that
        week's new adverts, and the database skips everything handled before.
        """
        cfg = dict(dict(self.config.get("external", {}) or {}).get("search_rotation", {}) or {})
        if cfg.get("enabled") is False:
            return False
        words = [str(w).strip() for w in (cfg.get("keywords") or self.DEFAULT_ROTATION_KEYWORDS) if str(w).strip()]
        if not words:
            return False
        window = str(cfg.get("time_window") or "r604800")
        search_history.finished(lock["pairs"])
        regions = self._rotation_regions(cfg)
        current = dict(lock["pairs"])
        geo = str(current.get("geoId") or "")
        region_ids = [r[1] for r in regions]
        # THE ROTATION OUTLIVES THE PROCESS: a restarted child starts from
        # the keyword/region its resume URL shows, not from the first one.
        if not hasattr(self, "_rotation_index"):
            k = next((i for i, w in enumerate(words)
                      if w.casefold() == str(current.get("keywords") or "").casefold()), -1)
            r = region_ids.index(geo) if geo in region_ids else 0
            self._rotation_index = r * len(words) + k
            # A location of the operator's own (a city, a country): its roles
            # run first, then the region rotation takes over (user,
            # 2026-11-18: "start with my filters, then the next location").
            self._own_location = geo not in region_ids
        index = int(self._rotation_index) + 1
        self._rotation_index = index
        keyword = words[index % len(words)]
        drop = {"keywords", "sortBy", "f_TPR"}
        region = None
        # Europe -> Canada -> United States -> Australia -> Europe: regions
        # rotate only when the operator searched one of them; a search set on
        # a city or country of its own stays there.
        if regions and getattr(self, "_own_location", False) and index >= len(words):
            # The operator's own location has had every role: rotation from here.
            self._own_location = False
            self._rotation_index = index = 0
            keyword = words[0]
            geo = region_ids[0]
        if regions and geo in region_ids:
            region = regions[(index // len(words)) % len(regions)]
            drop |= {"geoId", "location"}
            if index % len(words) == 0 and region[1] != geo:
                obs.event("linkedin.region_rotated", region=region[0])
                print(f"[FİLTRE] bölgenin tüm rolleri bitti; sıradaki bölge: {region[0]}")
        pairs = [(k, v) for k, v in lock["pairs"] if k not in drop]
        if region is not None:
            pairs.append(("geoId", region[1]))
        pairs.append(("keywords", keyword))
        if window:
            # Remote adverts are few: a search never read to its end starts a month back.
            window = "r2592000" if remote_only() and not search_history.was_read(pairs) else search_history.window(pairs, window)
            pairs.append(("f_TPR", window))
        search_history.started(pairs)
        lock["pairs"] = pairs
        lock["filters"] = self.filter_state(self.locked_url(0))
        obs.event("linkedin.search_rotated", keyword=keyword, round=index // len(words) + 1,
                  filters=lock["filters"])
        print(f"[FİLTRE] arama bitti; sıradaki rol aranıyor: '{keyword}' "
              f"({index % len(words) + 1}/{len(words)}, tur {index // len(words) + 1}, "
              f"son {round(int(window[1:]) / 86_400, 1) if re.fullmatch(r'r[0-9]+', window) else '?'} gün)")
        return True

    def locked_url(self, start: int = 0) -> str:
        lock = getattr(self, "locked_search", None)
        if not lock:
            return self.search_template_url
        query = list(lock["pairs"])
        if start:
            query.append(("start", str(int(start))))
        parts = urlsplit(lock["base"])
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), ""))

    @staticmethod
    def _start_of(url: str) -> int:
        for key, value in parse_qsl(urlsplit(str(url or "")).query, keep_blank_values=True):
            if key.casefold() == "start":
                try:
                    return int(value)
                except ValueError:
                    return 0
        return 0

    def _guard_filters(self, where: str) -> None:
        """Put the tab back on the locked search when LinkedIn changed it."""
        lock = getattr(self, "locked_search", None)
        if not lock:
            return
        self.await_session(where)
        if not self.is_search_url(self.page.url):
            return
        current = self.filter_state(self.page.url)
        if current == lock["filters"]:
            return
        locked = lock["filters"]
        diff = {
            k: {"kilitli": locked.get(k), "şimdi": current.get(k)}
            for k in sorted(set(locked) | set(current)) if locked.get(k) != current.get(k)
        }
        self._filter_drift_repairs = int(getattr(self, "_filter_drift_repairs", 0)) + 1
        obs.event("linkedin.filter_drift", level="WARNING", where=where, diff=diff,
                  url=str(self.page.url)[:400], repairs=self._filter_drift_repairs)
        print(f"[FİLTRE] LinkedIn filtreleri değişmiş ({where}): {diff}; kilitli aramaya dönülüyor.")
        # The page the run is on is the template's: a redirect rewrites
        # start=0, and the run went back to page 1 mid-search.
        target = self.locked_url(self._start_of(self.search_template_url) or self._start_of(self.page.url))
        self.page.goto(target, wait_until="domcontentloaded", timeout=45_000)
        self.page.wait_for_timeout(900)
        self.search_template_url = self.without_current_job(target)
        self.list_scroll_top = 0
        if self.await_session(where):
            return
        after = self.filter_state(self.page.url)
        if after != locked:
            # LinkedIn rewrote the locked URL itself (a renamed filter value):
            # the page it serves for the locked search is the search.
            # Adopted, or every card would reload the page again: a loop.
            obs.event("linkedin.filter_drift_unrepaired", level="WARNING", now=after, locked=locked)
            print(f"[FİLTRE] LinkedIn kilitli adresi kendisi değiştirdi; sunduğu hali kabul edildi: {after}")
            if locked.get("sortBy") and not after.get("sortBy"):
                self._sort_unsupported = True
            lock["filters"] = after
            lock["pairs"] = [(k, v) for k, v in parse_qsl(urlsplit(self.page.url).query, keep_blank_values=True)
                             if k.casefold() not in self._VOLATILE_SEARCH_KEYS]

    def _search_tab_urls(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for page in self.context.pages:
            try:
                if not page.is_closed():
                    out[id(page)] = str(page.url or "")
            except Exception:
                continue
        return out

    def _find_search_page(self) -> Page | None:
        candidates: list[Page] = []
        for page in self.context.pages:
            try:
                if not page.is_closed() and self.is_search_url(page.url):
                    candidates.append(page)
            except Exception:
                continue
        if not candidates:
            return None
        # THE TAB THE OPERATOR JUST SET UP. ENTER is pressed in the console,
        # so no tab has focus any more and the last search tab won -- an old
        # "keywords=jobs" tab with no location, which the run then sent to
        # Europe although Dubai had been chosen (user, 2026-11-18). The tab
        # whose search changed while the menu waited is the operator's; a
        # search that names a location beats one that does not.
        before = dict(getattr(self, "_setup_urls", None) or {})
        if before:
            def _rank(page: Page) -> tuple[int, int]:
                url = str(page.url or "")
                keys = {k for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)}
                changed = id(page) not in before or self.filter_state(before[id(page)]) != self.filter_state(url)
                return int(changed), int(bool({"geoId", "location"} & keys))
            best = max(_rank(p) for p in candidates)
            if best != (0, 0):
                chosen = [p for p in candidates if _rank(p) == best][-1]
                print(f"[FİLTRE] ayarlanan arama sekmesi: {str(chosen.url)[:160]}")
                return chosen
        for page in reversed(candidates):
            # "Is this tab focused?" is a question a live page answers in
            # single-digit milliseconds. Asked without a bound it inherits
            # Playwright's 30s default -- the run's own set_default_timeout
            # happens later, on the page this function returns -- so ONE tab
            # the operator had left dying cost 21s of startup before the
            # scanner had looked at a single advert.
            try:
                page.set_default_timeout(1_500)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_find_search_page_timeout")
                continue
            from ..browser import page_answers

            if not page_answers(page):
                continue  # a hung tab is never asked anything unbounded
            try:
                if page.evaluate("() => document.visibilityState === 'visible' && document.hasFocus()"):
                    return page
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_find_search_page")
        return candidates[-1]

    def reattach(self, page: Page, local_handler: Callable[[str], bool] | None) -> None:
        """Continue the same search in a relaunched browser.

        The results page is the one the run was on (``search_template_url``
        carries its ``start``); adverts already handled are known to the
        database, so nothing is applied to twice.
        """
        self.page = page
        self.context = page.context
        self.search_page = page
        self.local_handler = local_handler
        self.page.set_default_timeout(10_000)
        self._safe_linkedin_goto(self.search_template_url, wait_until="domcontentloaded", timeout=60_000)
        self.page.wait_for_timeout(1_500)
        self.page.bring_to_front()
        self._guard_filters("yeniden bağlanma")
        self._install_rate_limit_guard()
        self.list_scroll_top = 0
        print(f"[RECOVERY] LinkedIn araması geri açıldı: {self.search_template_url}")

    def _ensure_search_page(self) -> None:
        if self.search_page is None or self.search_page.is_closed():
            # A CLOSED SEARCH TAB IS REOPENED, NOT EVERY JOB'S FAILURE. The
            # watchdog (or the operator) closed it on 2026-11-26 and the next
            # 11 adverts were each marked FAILED within seconds. The search
            # lives in search_template_url; the database knows what was done.
            if not self.search_template_url:
                raise RuntimeError("External modun kilitlediği LinkedIn Search sekmesi kapatıldı")
            obs.event("linkedin.search_tab_reopened", level="WARNING", url=self.search_template_url[:300])
            print("[RECOVERY] LinkedIn arama sekmesi kapanmış; aynı arama yeni sekmede açılıyor.")
            self.reattach(self.context.new_page(), getattr(self, "local_handler", None))
            return
        self.page = self.search_page
        self.page.bring_to_front()
        if not self.is_search_url(self.page.url) or "/post-apply/" in self.page.url.casefold():
            self._safe_linkedin_goto(self.search_template_url, wait_until="domcontentloaded", timeout=45_000)
            self.page.wait_for_timeout(700)
        self._stop_on_security_page()
        self._guard_filters("kart döngüsü")

    def _focus_result_list(self) -> bool:
        """Bring the page that owns the result cards to the front.

        Manual-tab mode leaves ``search_template_url`` empty because the
        user's own /jobs/view tab already holds the cards. Routing that
        through _ensure_search_page() navigated to an EMPTY url, raised,
        and the caller swallowed it - so the card's X was never clicked
        after a verified submit. Returns False when no usable page exists.
        """
        if self.search_template_url:
            self._ensure_search_page()
            return True
        page = getattr(self, "search_page", None)
        if page is None or page.is_closed():
            return False
        self.page = page
        self.page.bring_to_front()
        return True

    def _capture_job_text(self, job_id: str) -> None:
        """Store the advert body for the skills-gap report. Never raises."""
        try:
            from app import job_corpus

            total = job_corpus.capture_from_page(self.page, str(job_id))
            if not total:
                return
            report = job_corpus.maybe_refresh(total)
            if report is not None:
                print(f"[TEKNOLOJI] analiz guncellendi ({total} ilan): {report}")
        except Exception as _obs_exc:  # noqa: BLE001 - analysis must never block scanning
            obs.swallowed(_obs_exc, "_capture_job_text")

    # A DROPPED SESSION IS NOT THE END OF THE SEARCH (2026-11-23). LinkedIn
    # signs the tab out mid-run: the next goto lands on linkedin.com/ or on
    # /jobs/search/?sessionRedirect=..., the page has no cards, and every role
    # was called "searched to the end" in ~40 s. The run waits for the
    # session instead; it never signs in itself (the operator does).
    _SESSION_LOST_RX = re.compile(
        r"[?&]session_?redirect=|/(?:authwall|uas/login|login|signup)(?:[/?#]|$)", re.I)

    def _session_cookie(self) -> bool:
        try:
            return any(c.get("name") == "li_at" and c.get("value")
                       for c in self.context.cookies("https://www.linkedin.com"))
        except Exception as _obs_exc:  # noqa: BLE001 - unknown is not "lost"
            obs.swallowed(_obs_exc, "session_cookie")
            return True

    # LINKEDIN'S "IMPORTANT NOTICE" IS NOT A SIGN-OUT (2026-11-28). On
    # /login it says the account "accessed a high volume of LinkedIn profile
    # data" and asks to tick "I've reviewed the policy" + Continue; the run
    # read the /login URL as a lost session and waited forever. The operator
    # asked for the run to continue past it.
    _NOTICE_RX = re.compile(r"(?i)reviewed the policy|important notice from linkedin")

    def _dismiss_policy_notice(self) -> bool:
        try:
            text = str(self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 5000)") or "")
            if not self._NOTICE_RX.search(text):
                return False
            box = self.page.locator('input[type="checkbox"]').first
            if box.count() and not box.is_checked():
                try:
                    box.check(timeout=5_000)
                except Exception:  # noqa: BLE001 - a styled box takes a label click
                    self.page.get_by_text(re.compile(r"(?i)reviewed the policy")).first.click(timeout=5_000)
            self.page.get_by_role("button", name=re.compile(r"(?i)^\s*continue\s*$")).first.click(timeout=10_000)
            self.page.wait_for_load_state("domcontentloaded", timeout=30_000)
            self.page.wait_for_timeout(2_500)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "dismiss_policy_notice")
            return False
        obs.event("linkedin.policy_notice_dismissed", url=str(self.page.url)[:200])
        print("[OTURUM] LinkedIn 'Important notice' onaylandı (I've reviewed the policy + Continue); devam.")
        return True

    def session_lost(self) -> bool:
        url = str(self.page.url or "")
        if "linkedin.com" in url.casefold():
            self._dismiss_policy_notice()
            url = str(self.page.url or "")
        if "linkedin.com" not in url.casefold():
            return False
        return bool(self._SESSION_LOST_RX.search(url)) or not self._session_cookie()

    # SIGN BACK IN WITH GOOGLE (user, 2026-11-25: "if it requires login login
    # with google"). LinkedIn drops li_at mid-run; its login page offers
    # Google's button (a GSI iframe) that opens Google's account chooser in a
    # popup. The browser is signed in to Google, so choosing the applicant's
    # row is the whole step. No password is ever typed: a chooser with several
    # accounts, or a Google password/challenge page, is left to the operator.
    _GOOGLE_RELOGIN_EVERY_S = 600

    def _relogin_with_google(self) -> bool:
        last = float(getattr(self, "_google_relogin_at", -1e9))
        if time.monotonic() - last < self._GOOGLE_RELOGIN_EVERY_S:
            return False
        self._google_relogin_at = time.monotonic()
        popup = None
        try:
            if "/login" not in str(self.page.url or "").casefold():
                self.page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=45_000)
                self.page.wait_for_timeout(2_500)
            if self._session_cookie() and "/login" not in str(self.page.url or "").casefold():
                return True
            button = self.page.frame_locator('iframe[src*="accounts.google.com/gsi/button"], '
                                             'iframe[title*="Google" i]').locator('[role=button]').first
            with self.context.expect_page(timeout=20_000) as info:
                button.click(timeout=10_000)
            popup = info.value
            popup.wait_for_load_state("domcontentloaded", timeout=20_000)
            popup.wait_for_timeout(2_000)
            if not popup.is_closed():
                if "/challenge/" in popup.url or popup.locator('input[type=password]').count():
                    print("[OTURUM] Google parola istiyor; Google hesabına tarayıcıda bir kez giriş yap.")
                    return False
                rows = popup.locator('[role=link]').filter(has_text="@")
                if rows.count() != 1:
                    print(f"[OTURUM] Google hesap seçicide {rows.count()} hesap var; seçim operatöre bırakıldı.")
                    return False
                rows.first.click(timeout=10_000)
            for _ in range(45):
                self.page.wait_for_timeout(1_000)
                # The notice comes up right after the Google sign-in too.
                self._dismiss_policy_notice()
                if self._session_cookie():
                    obs.event("linkedin.google_relogin", ok=True)
                    print("[OTURUM] LinkedIn'e Google ile yeniden girildi.")
                    return True
        except Exception as _obs_exc:  # noqa: BLE001 - the wait loop goes on
            obs.swallowed(_obs_exc, "relogin_with_google")
        finally:
            try:
                if popup is not None and not popup.is_closed():
                    popup.close()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "relogin_with_google.close")
        obs.event("linkedin.google_relogin", level="WARNING", ok=False)
        return False

    def await_session(self, where: str) -> bool:
        """Wait until LinkedIn is signed in again; True when it had dropped.

        The tab goes back to the locked search at the page the run was on.
        With the cookie present the search is reloaded at most every 2 min
        (a stale redirect clears); without it nothing is navigated -- the
        operator signs in on the open tab.
        """
        if not self.session_lost():
            return False
        start = self._start_of(self.search_template_url)
        obs.event("linkedin.session_lost", level="WARNING", where=where,
                  url=str(self.page.url)[:300], cookie=self._session_cookie())
        print(f"[OTURUM] LinkedIn oturumu düştü ({where}): {str(self.page.url)[:120]}. "
              "Arama bitmiş sayılmıyor; oturum dönene kadar bekleniyor "
              "(gerekirse açık sekmede LinkedIn'e giriş yap).")
        began = time.monotonic()
        last_try = -1e9
        last_note = began
        while True:
            # Waiting for the session is the scanner working, not a hung call:
            # the watchdog closed the job's tabs every 5 min (HUNG).
            try:
                from . import unattended as _unattended

                _unattended.beat()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "await_session.beat")
            if not self._session_cookie() and self._relogin_with_google():
                last_try = -1e9
            now = time.monotonic()
            if self._session_cookie() and now - last_try >= 120:
                last_try = now
                try:
                    self.page.goto(self.locked_url(start) if getattr(self, "locked_search", None)
                                   else self.search_template_url,
                                   wait_until="domcontentloaded", timeout=45_000)
                    self.page.wait_for_timeout(2_500)
                except Exception as _obs_exc:  # noqa: BLE001 - checked below
                    obs.swallowed(_obs_exc, "await_session.goto")
                if not self.session_lost() and self.is_search_url(self.page.url):
                    waited = int(time.monotonic() - began)
                    obs.event("linkedin.session_back", where=where, waited_s=waited)
                    print(f"[OTURUM] LinkedIn oturumu geri geldi ({waited} sn); arama sayfa "
                          f"{start // max(1, self.results_page_size) + 1}'den sürüyor.")
                    if getattr(self, "locked_search", None):
                        self.search_template_url = self.without_current_job(self.locked_url(start))
                    self.list_scroll_top = 0
                    return True
            if now - last_note >= 300:
                last_note = now
                print(f"[OTURUM] hâlâ LinkedIn oturumu bekleniyor ({int(now - began) // 60} dk).")
            self.page.wait_for_timeout(15_000)

    def _stop_on_security_page(self) -> None:
        value = str(self.page.url or "").casefold()
        if any(token in value for token in ("/checkpoint/", "/challenge/", "/uas/login")):
            raise RuntimeError("LinkedIn güvenlik/doğrulama ekranı açıldı. Otomasyon durduruldu; doğrulamayı manuel tamamla.")

    def _scan_visible_cards(self) -> list[dict[str, Any]]:
        self._respect_linkedin_rate_limit()
        result = self.page.evaluate(
            r"""
            () => {
                const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                const visible = el => {
                    if (!el) return false;
                    const s=getComputedStyle(el), r=el.getBoundingClientRect();
                    return s.display!=='none' && s.visibility!=='hidden' && r.width>20 && r.height>8
                        && r.left<innerWidth*.56 && r.top>125 && r.bottom>145 && r.top<innerHeight-5;
                };
                const idFrom = value => {
                    const text=String(value||'');
                    for(const rx of [/\/jobs\/view\/(\d+)/i,/[?&](?:currentJobId|jobId)=(\d+)/i,/jobPosting:(\d+)/i,/job-card-component-ref-(\d+)/i]){
                        const m=text.match(rx); if(m) return m[1];
                    }
                    return '';
                };
                document.querySelectorAll('[data-yaa-ext-list-root]').forEach(el=>el.removeAttribute('data-yaa-ext-list-root'));
                // 2026-09 /jobs/search-results/: kart link tasimaz; kart kendisi
                // [role=button][componentkey=job-card-component-ref-<id>].
                const cardKey='[role="button"][componentkey^="job-card-component-ref-"]';
                const links=[...document.querySelectorAll(document.querySelector(cardKey)?cardKey:'a[href*="/jobs/view/"],a[href*="currentJobId="],a[href*="jobId="]')]
                    .filter(a=>visible(a)&&clean(a.innerText).length>=3&&(a.matches(cardKey)||clean(a.innerText).length<180));
                const seen=new Set(), rows=[];
                for(const a of links){
                    const href=a.getAttribute('href')||a.getAttribute('componentkey')||'';
                    let card=a.closest('[componentkey^="job-card-component-ref-"],li,[role="listitem"],article,.job-card-container,[data-job-id],[data-occludable-job-id]');
                    if(!card){
                        let node=a.parentElement;
                        for(let i=0;node&&i<8;i++,node=node.parentElement){
                            const r=node.getBoundingClientRect();
                            if(r.left<innerWidth*.56&&r.width>280&&r.height>65&&r.height<330){card=node;break;}
                        }
                    }
                    if(!card||!visible(card)) continue;
                    const cr=card.getBoundingClientRect();
                    const values=[href,card.getAttribute('data-job-id'),card.getAttribute('data-occludable-job-id'),card.getAttribute('data-entity-urn')];
                    let id=''; for(const v of values){id=idFrom(v);if(id)break;}
                    if(!id||seen.has(id))continue;seen.add(id);
                    const lines=String(card.innerText||'').split(/\n+/).map(clean).filter(Boolean);
                    const titleNode=a.matches(cardKey)?a.querySelector('p > span[aria-hidden="true"]'):a.querySelector('[aria-hidden="true"]');
                    const rawTitle=clean(titleNode?.innerText||lines[0]||a.innerText);
                    const title=rawTitle.replace(/\s+with verification.*$/i,'').replace(/\s*\(verified job\)\s*$/i,'').trim()||rawTitle;
                    const ignore=/easy apply|linkedin apply|viewed|applied|actively reviewing|promoted|save|dismiss|not interested|applicant|company review time|^selected\b/i;
                    const salary=/(?:€|£|\$)|\b(?:per annum|per year|\/yr|salary)\b/i;
                    const titleNorm=title.toLowerCase();
                    const meta=lines.filter(x=>{const n=x.toLowerCase();if(n.length<2||ignore.test(x)||salary.test(x)||/^(?:posted\s+)?\d+\s+(day|week|month|hour|minute)s?\s+ago/i.test(x))return false;if(n===titleNorm||n.includes('with verification')||titleNorm.includes(n)||n.startsWith(titleNorm))return false;return true;});
                    const locationRx=/\((?:remote|hybrid|on[- ]?site)\)|,|\b(?:ireland|germany|italy|belgium|netherlands|united kingdom|france|spain|poland|czechia|austria|switzerland|denmark|sweden|norway|finland|portugal|romania|hungary|luxembourg|greece|bulgaria|türkiye|turkey)\b/i;
                    const location=meta.find(x=>locationRx.test(x))||meta[1]||'';
                    const company=meta.find(x=>x!==location)||'';
                    const appliedRx=/(?:^|\b)(?:applied|başvuruldu|başvurdun|application submitted|you applied|bewerbung gesendet|candidature envoyée|candidature envoyee|solicitud enviada|candidatura inviata|sollicitatie verzonden|gesolliciteerd|postulé|postule)(?:\b|$)/i;
                    // LinkedIn "Easy Apply" -> "LinkedIn Apply" olarak yeniden adlandırdı.
                    const easyRx=/easy apply|linkedin apply|kolay başvuru|einfach bewerben|candidature simplifi|solicitud sencilla/i;
                    rows.push({job_id:id,title,company,location,applied:lines.some(x=>appliedRx.test(x)),easy_apply:lines.some(x=>easyRx.test(x)),top:cr.top});
                }
                rows.sort((a,b)=>a.top-b.top);
                const firstLink=links[0];
                const firstCard=firstLink?.closest('[componentkey^="job-card-component-ref-"],li,[role="listitem"],article,.job-card-container,[data-job-id],[data-occludable-job-id]');
                for(let node=firstCard?.parentElement;node&&node!==document.body;node=node.parentElement){
                    const s=getComputedStyle(node),r=node.getBoundingClientRect();
                    if(node.scrollHeight>node.clientHeight+40&&/auto|scroll|overlay/.test(s.overflowY)&&r.left<innerWidth*.56&&r.width>280&&r.height>300){node.setAttribute('data-yaa-ext-list-root','active');break;}
                }
                return rows;
            }
            """
        )
        return list(result or [])

    def _scroll_list_once(self) -> dict[str, Any]:
        value = self.page.evaluate(
            r"""
            () => {
                const root=document.querySelector('[data-yaa-ext-list-root="active"]');
                if(!root)return {moved:false,at_bottom:false};
                const before=root.scrollTop;
                root.scrollTop=Math.min(root.scrollTop+Math.max(320,root.clientHeight*.72),root.scrollHeight);
                const after=root.scrollTop;
                return {moved:after>before+2,at_bottom:after+root.clientHeight>=root.scrollHeight-8,scroll_top:after};
            }
            """
        )
        state=dict(value or {})
        self.list_scroll_top=int(state.get("scroll_top") or self.list_scroll_top)
        return state

    def _go_to_next_results_page(self, processed_ids: set[str]) -> bool:
        parts=urlsplit(self.search_template_url)
        query_items=parse_qsl(parts.query,keep_blank_values=True)
        current_start=0
        base=[]
        for key,value in query_items:
            low=key.casefold()
            if low=="start":
                try: current_start=int(value)
                except ValueError: current_start=0
                continue
            if low=="currentjobid": continue
            base.append((key,value))
        current_page=current_start//max(1,self.results_page_size)+1
        next_page=current_page+1
        if next_page>self.max_result_pages:
            return False
        # A SPENT SEARCH IS LEFT, NOT PAGED TO ITS END. Pages 8-26 of "systems
        # engineer / Europe" held only jobs already handled: 30 minutes of
        # 45-90 s LinkedIn waits for zero applications (2026-12-21). After
        # `dry_pages_before_rotate` such pages in a row the rotation moves on.
        dry_limit=int(self.external_cfg.get("dry_pages_before_rotate", 5) or 0)
        if dry_limit and int(getattr(self,"_dry_pages",0))>=dry_limit:
            print(f"[ARAMA] art arda {self._dry_pages} sayfada yeni ilan yok; arama tükendi sayılıyor, sıradaki rol/bölgeye geçiliyor.")
            self._dry_pages=0
            return False
        base.append(("start",str(current_start+max(1,self.results_page_size))))
        next_url=urlunsplit((parts.scheme,parts.netloc,parts.path,urlencode(base,doseq=True),parts.fragment))
        if getattr(self,"locked_search",None):
            next_url=self.locked_url(current_start+max(1,self.results_page_size))
        print(f"Sonuç sayfası {current_page} tamamlandı; {next_page}. sayfaya geçiliyor...")
        self.search_template_url=self.without_current_job(next_url)
        self._safe_linkedin_goto(next_url,wait_until="domcontentloaded",timeout=45_000)
        self.page.wait_for_timeout(900)
        self._guard_filters("sonraki sayfa")
        self.search_template_url=self.without_current_job(next_url)
        self.list_scroll_top=0
        cards=[]
        # AN EMPTY PAGE IS THE END ONLY WHEN IT IS READ TWICE SIGNED IN: a
        # dropped session or a half-drawn page ended every search at page 2-3.
        for attempt in range(2):
            deadline=time.monotonic()+8
            while time.monotonic()<deadline:
                cards=self._scan_visible_cards()
                if cards: break
                self.page.wait_for_timeout(250)
            if cards or attempt: break
            if not self.await_session("boş sonraki sayfa"):
                try:
                    self._linkedin_slot(view=False)
                    self.page.goto(next_url,wait_until="domcontentloaded",timeout=45_000)
                    self.page.wait_for_timeout(2_000)
                except Exception as _obs_exc:  # noqa: BLE001 - read below
                    obs.swallowed(_obs_exc,"next_page.reload")
                self.await_session("boş sonraki sayfa")
        if not cards:
            obs.event("linkedin.results_end",url=str(self.page.url)[:300],page=next_page)
            return False
        new_ids={str(c.get("job_id") or "") for c in cards if str(c.get("job_id") or "")}
        return not (new_ids and new_ids.issubset(processed_ids))

    def _wait_detail_ready(self, job_id: str, timeout: float) -> bool:
        """True once the right panel shows ``job_id``.

        search-results UI: the panel's own JobDetails_*_<id> components; the
        old UI: currentJobId in the URL or a sized details container.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._stop_on_security_page()
            try:
                if self.page.evaluate(
                    r"""
                    jobId => {
                        if(location.pathname.startsWith('/jobs/search-results')
                           ||document.querySelector('[componentkey^="job-card-component-ref-"]')){
                            return [...document.querySelectorAll('[componentkey^="JobDetails"]')]
                                .some(el=>el.getAttribute('componentkey').endsWith('_'+jobId));
                        }
                        const url=String(location.href||'');
                        if(new RegExp('[?&]currentJobId='+jobId+'(?:&|$)','i').test(url)) return true;
                        const roots=[...document.querySelectorAll(
                            '.jobs-search__job-details--container,.jobs-details,.job-view-layout'
                        )];
                        return roots.some(root=>{
                            const r=root.getBoundingClientRect();
                            return r.width>300 && r.height>200;
                        });
                    }
                    """,
                    str(job_id),
                ):
                    return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_wait_detail_ready")
            self.page.wait_for_timeout(80)
        return False

    def _select_job(self, job_id: str) -> None:
        """Select a LinkedIn job with a fast in-place card click when possible.

        Full navigation to ?currentJobId=... is only a fallback. This preserves
        the left-list state and avoids the old fixed 650ms wait on every job.
        """
        self._respect_linkedin_rate_limit()
        started = time.monotonic()
        try:
            self.list_scroll_top = int(
                self.page.evaluate(
                    "() => Number(document.querySelector('[data-yaa-ext-list-root=\"active\"]')?.scrollTop || 0)"
                )
                or self.list_scroll_top
            )
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_select_job")

        clicked = False
        try:
            clicked = bool(
                self.page.evaluate(
                    r"""
                    jobId => {
                        const idFrom = value => {
                            const text=String(value||'');
                            for(const rx of [
                                /\/jobs\/view\/(\d+)/i,
                                /[?&](?:currentJobId|jobId)=(\d+)/i,
                                /jobPosting:(\d+)/i,
                                /job-card-component-ref-(\d+)/i
                            ]){
                                const m=text.match(rx); if(m) return m[1];
                            }
                            return '';
                        };
                        const visible = el => {
                            if(!el) return false;
                            const s=getComputedStyle(el), r=el.getBoundingClientRect();
                            return s.display!=='none'
                                && s.visibility!=='hidden'
                                && r.width>20 && r.height>8;
                        };
                        const links=[...document.querySelectorAll(
                            document.querySelector('[role="button"][componentkey^="job-card-component-ref-"]')
                            ?'[role="button"][componentkey^="job-card-component-ref-"]'
                            :'a[href*="/jobs/view/"],a[href*="currentJobId="],a[href*="jobId="]'
                        )];
                        const a=links.find(el=>{
                            if(!visible(el)) return false;
                            const href=el.getAttribute('href')||el.getAttribute('componentkey')||'';
                            const card=el.closest(
                                'li,[role="listitem"],article,.job-card-container,'
                                +'[data-job-id],[data-occludable-job-id],[data-entity-urn]'
                            );
                            const vals=[
                                href,
                                card?.getAttribute('data-job-id'),
                                card?.getAttribute('data-occludable-job-id'),
                                card?.getAttribute('data-entity-urn')
                            ];
                            return vals.some(v=>idFrom(v)===String(jobId));
                        });
                        if(!a) return false;
                        a.scrollIntoView({block:'nearest',inline:'nearest'});
                        a.click();
                        return true;
                    }
                    """,
                    str(job_id),
                )
            )
        except Exception:
            clicked = False

        if clicked:
            # The search-results UI rewrites the URL at once but draws the
            # panel ~0.9-1.4s later; reading it before that saw the previous
            # job.  A click landing while the page still hydrates is lost, so
            # an undrawn panel falls through to navigation.
            # 8 s, not 3.5: 420 of 2,503 openings gave up early and loaded the
            # whole LinkedIn page again (2026-12-02).
            clicked = self._wait_detail_ready(job_id, 8.0)
            if clicked:
                print(f"[PERF-LI] card select fast: {int((time.monotonic()-started)*1000)}ms")
        if not clicked:
            # Not _safe_linkedin_goto: it drops a goto that differs only in
            # currentJobId, which is exactly this one.
            target = self.url_for_job(job_id)
            try:
                self.page.goto(target, wait_until="domcontentloaded", timeout=20_000)
            except Exception:
                # "interrupted by another navigation to linkedin.com/": a
                # signed-out tab, not a broken advert.
                self.page.wait_for_timeout(1_500)
                if not self.await_session("ilan açılışı"):
                    raise
                self.page.goto(self.url_for_job(job_id), wait_until="domcontentloaded", timeout=20_000)
            self.page.wait_for_timeout(180)
            self._wait_detail_ready(job_id, 6.0)
            print(
                f"[PERF-LI] card select fallback navigation: "
                f"{int((time.monotonic()-started)*1000)}ms"
            )

        self._stop_on_security_page()
        self._capture_job_text(job_id)
        self._scan_visible_cards()
        if self.list_scroll_top:
            try:
                self.page.evaluate(
                    "v=>{const r=document.querySelector('[data-yaa-ext-list-root=\"active\"]');if(r)r.scrollTop=v;}",
                    self.list_scroll_top,
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_select_job")

    def _advert_text(self) -> str:
        """The advert itself (About the job), for its language."""
        try:
            return str(self.page.evaluate(
                r"""
                () => {
                    const pick = s => { const n = document.querySelector(s); return n && n.innerText ? n.innerText : ''; };
                    const own = pick('#job-details') || pick('.jobs-description__content')
                        || pick('[componentkey*="AboutTheJob" i]') || pick('[data-testid="expandable-text-box"]');
                    if (own.trim()) return own.slice(0, 12000);
                    const d = document.querySelector('[componentkey^="JobDetails"]');
                    let n = d;
                    while (n && n.parentElement && n.parentElement !== document.body
                           && !n.parentElement.querySelector('[componentkey^="job-card-component-ref-"]')) n = n.parentElement;
                    return n ? String(n.innerText || '').slice(0, 12000) : '';
                }
                """
            ) or "")
        except Exception:
            return ""

    def _detail_text(self) -> str:
        try:
            value=self.page.evaluate(
                r"""
                () => {
                    // search-results UI: <main> holds the card list too, so an
                    // "Applied" card made every job ALREADY_APPLIED.  The panel is
                    // the widest box around JobDetails_* that holds no card; its
                    // keyed sections (description, Premium "49% ... applied for
                    // this job", company, people) are not the job's status.
                    const d=document.querySelector('[componentkey^="JobDetails"]');
                    if(d){
                        let n=d;
                        while(n.parentElement&&n.parentElement!==document.body
                              &&!n.parentElement.querySelector('[componentkey^="job-card-component-ref-"]')) n=n.parentElement;
                        let text=String(n.innerText||'');
                        for(const sec of n.querySelectorAll('[componentkey^="JobDetails"]')){
                            const t=sec.innerText||''; if(t.trim()) text=text.split(t).join(' ');
                        }
                        if(text.trim()) return text;
                    }
                    const selectors=['.jobs-search__job-details--container','.jobs-details','.job-view-layout','main'];
                    for(const s of selectors){const n=document.querySelector(s);if(n&&n.innerText&&n.getBoundingClientRect().width>300)return n.innerText;}
                    return document.body?.innerText||'';
                }
                """
            )
            return str(value or "")
        except Exception:
            return ""

    def _read_metadata(self, card: dict[str, Any]) -> tuple[str,str,str]:
        raw=self.page.evaluate(
            r"""
            () => {
                const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                const right=[...document.querySelectorAll('h1,h2,a,span,div')].filter(e=>{const r=e.getBoundingClientRect();return r.left>innerWidth*.35&&r.top>90&&r.top<innerHeight*.65&&r.width>80&&r.height>10;});
                const h1=[...document.querySelectorAll('h1')].find(e=>e.getBoundingClientRect().left>innerWidth*.32);
                const title=clean(h1?.innerText||'');
                const lines=String((h1?.closest('main,section,div')||document.body).innerText||'').split(/\n+/).map(clean).filter(Boolean).slice(0,30);
                // The panel's top card names the whole place: "Neo Psychiko,
                // Attiki, Greece · 2 weeks ago". The card often names only the
                // town, or a "Selected, <title>" state line.
                let place='';
                const d=document.querySelector('[componentkey^="JobDetails"]');
                let n=d;
                while(n&&n.parentElement&&n.parentElement!==document.body&&!n.parentElement.querySelector('[componentkey^="job-card-component-ref-"]')) n=n.parentElement;
                const top=String((n||{}).innerText||'').split(/\n+/).map(clean).filter(Boolean).slice(0,8);
                for(const line of top){const m=line.match(/^(.+?)\s+[·•]\s+/);if(m&&m[1].includes(',')){place=m[1];break;}}
                // The panel's company link names the employer. The card's
                // meta lines do not say which is which: "Alcanena (On-site)"
                // became the company and went into the cover letter.
                let company='';
                const scopes=[n,document].filter(Boolean);
                for(const scope of scopes){
                    for(const a of scope.querySelectorAll('a[href*="/company/"]')){
                        const r=a.getBoundingClientRect();
                        if(r.width<2||r.height<2||r.left<innerWidth*.32) continue;
                        const t=clean(String(a.innerText||'').split(/\n+/)[0]);
                        if(t.length>=2&&!/logo|follow|see all|view/i.test(t)){company=t;break;}
                    }
                    if(company) break;
                }
                return {title,lines,place,company};
            }
            """
        ) or {}
        title=str(raw.get("title") or card.get("title") or "")
        company=str(raw.get("company") or card.get("company") or "")
        location=str(card.get("location") or "")
        place=str(raw.get("place") or "")
        if place and place.casefold() not in location.casefold():
            location=place
        return title,company,location

    def _detail_apply_snapshot(self) -> dict[str, Any]:
        """Return one authoritative classification of the selected detail CTA.

        External mode has an asymmetric safety contract: it may click an Apply
        control only after POSITIVE external evidence.  A missing/unknown
        classification is never treated as external.

        The old V55 implementation had two independent classifiers:
        ``_detail_apply_kind`` correctly knew about LinkedIn Apply, while
        ``_resolve_external_from_selected_detail`` rediscovered any text
        containing "Apply" and could still click the native LinkedIn Apply CTA.
        This single snapshot is now the source of truth for BOTH classification
        and clicking.
        """
        try:
            raw = self.page.evaluate(
                r"""
                () => {
                    const clean = v => String(v || '')
                        .replace(/\s+/g, ' ')
                        .trim();
                    const visible = el => {
                        if (!el) return false;
                        const s = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return (
                            s.display !== 'none'
                            && s.visibility !== 'hidden'
                            && r.width > 28
                            && r.height > 18
                            && r.bottom > 125
                            && r.top < innerHeight - 8
                        );
                    };
                    const textOf = el => clean([
                        el.innerText,
                        el.getAttribute?.('aria-label'),
                        el.getAttribute?.('title'),
                        el.getAttribute?.('data-control-name'),
                        el.getAttribute?.('data-tracking-control-name'),
                        el.getAttribute?.('data-test-id'),
                    ].filter(Boolean).join(' '));

                    // Remove stale tags from a previous selected job.
                    document.querySelectorAll('[data-yaa-external-cta]')
                        .forEach(el => el.removeAttribute('data-yaa-external-cta'));

                    // Do not depend on one LinkedIn wrapper class.  The wrapper
                    // has changed repeatedly while the visual contract remains
                    // stable: the selected job action is in the RIGHT half of
                    // the two-pane jobs layout.
                    const candidates = [
                        ...document.querySelectorAll(
                            'button,a[href],[role="button"],[data-control-name]'
                        )
                    ].filter(el => {
                        if (!visible(el)) return false;
                        const r = el.getBoundingClientRect();
                        const centerX = r.left + r.width / 2;
                        if (centerX < innerWidth * 0.47) return false;
                        if (r.top < 150 || r.top > Math.min(innerHeight * 0.72, 720)) {
                            return false;
                        }
                        const t = textOf(el);
                        return /\bapply\b|\bbaşvur|\bbewerb|\bcandidature\b|\bsolicit|\bsollicit|\bcandidat/i.test(t);
                    });

                    const rightText = clean(
                        [...document.querySelectorAll(
                            '.jobs-search__job-details--container,.jobs-details,'
                            +'.job-view-layout,[data-job-details],'
                            +'[class*="job-details"],main'
                        )]
                        .filter(el => {
                            if (!visible(el)) return false;
                            const r = el.getBoundingClientRect();
                            return (r.left + r.width / 2) > innerWidth * 0.48;
                        })
                        .map(el => el.innerText || '')
                        .join(' ')
                    );
                    const offLinkedIn =
                        /responses?\s+(?:are\s+)?managed\s+off\s+linkedin/i.test(rightText)
                        || /applications?\s+(?:are\s+)?managed\s+off\s+linkedin/i.test(rightText);

                    const iconEvidence = el => {
                        const descendants = [el, ...el.querySelectorAll('*')];
                        let linkedin = false;
                        let external = false;
                        for (const node of descendants.slice(0, 80)) {
                            const attrs = clean([
                                node.getAttribute?.('class'),
                                node.getAttribute?.('id'),
                                node.getAttribute?.('type'),
                                node.getAttribute?.('data-test-icon'),
                                node.getAttribute?.('aria-label'),
                                node.getAttribute?.('href'),
                                node.getAttribute?.('xlink:href'),
                            ].filter(Boolean).join(' ')).toLowerCase();
                            if (
                                /linkedin[-_\s]?bug|linkedin[-_\s]?logo/.test(attrs)
                                || /#linkedin/.test(attrs)
                            ) linkedin = true;
                            if (
                                /link[-_\s]?external|external[-_\s]?link|open[-_\s]?in[-_\s]?new/.test(attrs)
                                || /#.*external/.test(attrs)
                            ) external = true;
                        }
                        return {linkedin, external};
                    };

                    const classify = el => {
                        const t = textOf(el);
                        const href = String(el.getAttribute?.('href') || '').trim();
                        const icons = iconEvidence(el);

                        const brandedNative =
                            /\blinkedin\s+apply\b|\beasy\s+apply\b/i.test(t)
                            || /kolay başvuru|einfach bewerben|candidature simplifi|solicitud sencilla/i.test(t);
                        if (brandedNative) {
                            return {kind:'easy', reason:'native-brand', text:t, href};
                        }
                        if (icons.linkedin) {
                            return {kind:'easy', reason:'linkedin-icon', text:t, href};
                        }

                        // A direct non-LinkedIn href is the strongest external
                        // signal and does not require a click to resolve.
                        if (/^https?:\/\//i.test(href)) {
                            try {
                                const host = new URL(href, location.href).hostname.toLowerCase();
                                if (host && !/(^|\.)linkedin\.com$/.test(host)) {
                                    return {kind:'external', reason:'offsite-href', text:t, href};
                                }
                            } catch (_) {}
                        }

                        if (icons.external) {
                            return {kind:'external', reason:'external-icon', text:t, href};
                        }
                        if (
                            /\bapply\s+on\s+(?:company|employer)\s+(?:website|site)\b/i.test(t)
                            || /\bapply\s+externally\b/i.test(t)
                            || /↗|→|›|»/.test(t)
                        ) {
                            return {kind:'external', reason:'external-text', text:t, href};
                        }
                        if (offLinkedIn) {
                            return {kind:'external', reason:'off-linkedin-notice', text:t, href};
                        }

                        // Plain "Apply" with no external proof is native/unknown,
                        // never external.  This is intentional: External mode
                        // must not click LinkedIn's own application modal.
                        if (/^\s*apply(?:\s+to\b.*)?\s*$/i.test(t)) {
                            return {kind:'easy', reason:'plain-apply-safe-default', text:t, href};
                        }
                        return {kind:'none', reason:'no-positive-proof', text:t, href};
                    };

                    let bestEasy = null;
                    let bestExternal = null;
                    for (const el of candidates) {
                        const verdict = classify(el);
                        const r = el.getBoundingClientRect();
                        const score =
                            (r.top < innerHeight * .60 ? 10 : 0)
                            + (r.width > 90 ? 4 : 0)
                            + (/^apply\b/i.test(clean(el.innerText || '')) ? 3 : 0);
                        const item = {...verdict, score, el};
                        if (verdict.kind === 'easy') {
                            if (!bestEasy || score > bestEasy.score) bestEasy = item;
                        } else if (verdict.kind === 'external') {
                            if (!bestExternal || score > bestExternal.score) bestExternal = item;
                        }
                    }

                    // Native evidence wins on ambiguity.  It is safer to skip
                    // one external job than to feed LinkedIn's own modal into
                    // the External ATS engine.
                    const chosen = bestEasy || bestExternal;
                    if (!chosen) {
                        return {
                            kind:'none',
                            reason:'no-apply-cta',
                            text:'',
                            href:'',
                            off_linkedin:offLinkedIn,
                            candidates:candidates.length,
                        };
                    }

                    if (chosen.kind === 'external') {
                        chosen.el.setAttribute('data-yaa-external-cta', '1');
                    }
                    return {
                        kind:chosen.kind,
                        reason:chosen.reason,
                        text:chosen.text,
                        href:chosen.href,
                        off_linkedin:offLinkedIn,
                        candidates:candidates.length,
                    };
                }
                """
            )
            data = dict(raw or {})
        except Exception:
            data = {}

        kind = str(data.get("kind") or "none").strip().casefold()
        if kind not in {"easy", "external", "none"}:
            kind = "none"
        data["kind"] = kind
        return data

    def _detail_apply_kind(self) -> str:
        """Compatibility wrapper around the shared CTA source of truth."""
        return str(self._detail_apply_snapshot().get("kind") or "none")

    def _save_debug(self, job_id: str, reason: str) -> Path:
        stamp=datetime.now().strftime("%Y%m%d_%H%M%S")
        base=self.debug_dir/f"external_{job_id}_{stamp}_{reason}"
        try:self.page.screenshot(path=str(base.with_suffix('.png')),full_page=False)
        except Exception as _obs_exc:obs.swallowed(_obs_exc, "_save_debug")
        try:base.with_suffix('.html').write_text(self.page.content(),encoding='utf-8',errors='replace')
        except Exception as _obs_exc:obs.swallowed(_obs_exc, "_save_debug")
        try:base.with_suffix('.txt').write_text(f"url={self.page.url}\nreason={reason}\n",encoding='utf-8')
        except Exception as _obs_exc:obs.swallowed(_obs_exc, "_save_debug")
        return base


    def _blocked_company(self, company: str) -> str:
        """The blocklist entry this employer matches, or "".

        Shares ``local_fallback.skip_companies`` with the apply path so one
        config list governs both gates. Haystack used to be hard-coded here and
        was removed at the user's request; micro1 replaced it and is caught
        again later by its page branding, since the LinkedIn listing for those
        roles carries the client's name rather than micro1's.
        """
        value = " ".join(str(company or "").casefold().split())
        if not value:
            return ""
        configured = self.config.get("local_fallback", {}).get("skip_companies")
        if configured is None:
            configured = ["micro1"]
        for item in configured or []:
            name = " ".join(str(item or "").casefold().split())
            if name and name in value:
                return name
        return ""

    def _location_is_skipped(self, location: str) -> bool:
        value = " ".join("".join(ch for ch in unicodedata.normalize("NFKD", str(location or "").casefold().replace("ı", "i")) if not unicodedata.combining(ch)).split())
        if not value:
            return False
        configured = self.external_cfg.get("skip_locations", ["Greece", "Bulgaria"])
        aliases = {
            # The card often names only the city ("Marousi (Hybrid)", IKnowHealth).
            "greece": ("greece", "greek", "yunanistan", "ellada", "ελλάδα", "athens", "athina", "attica",
                       "attiki", "marousi", "maroussi", "piraeus", "thessaloniki", "patras", "heraklion",
                       "iraklio", "iraklion", "crete", "larissa", "chalandri", "halandri", "kifisia", "glyfada", "kallithea",
                       "peristeri", "nea smyrni", "volos", "ioannina", "αθήνα", "θεσσαλονίκη"),
            "bulgaria": ("bulgaria", "bulgarian", "bulgaristan", "българия", "sofia", "plovdiv", "varna",
                         "burgas", "ruse", "stara zagora", "софия"),
        }
        for item in configured or []:
            key = str(item or "").casefold().strip()
            tokens = ["".join(ch for ch in unicodedata.normalize("NFKD", t) if not unicodedata.combining(ch)) for t in aliases.get(key, (key,))]
            if any(token and re.search(rf"(?<![^\W\d_]){re.escape(token)}(?![^\W\d_])", value) for token in tokens):
                return True
        return False

    def _url_country_is_skipped(self, url: str) -> bool:
        """A skipped country's own top-level domain (.gr, .bg) on the ATS host."""
        host = (urlsplit(str(url or "")).hostname or "").casefold()
        tlds = {"greece": ".gr", "bulgaria": ".bg"}
        configured = self.external_cfg.get("skip_locations", ["Greece", "Bulgaria"])
        return any(
            host.endswith(tlds[key]) for key in (str(c or "").casefold().strip() for c in configured or [])
            if key in tlds
        )

    def _install_hot_skip_handler(self) -> None:
        """Ctrl+C while a card is being resolved skips that card.

        The Local ATS engine installs its own handler once the job reaches it
        (local_fallback._run_one). This covers the gap before that: card
        select, detail read, Apply click and the wait for the external URL,
        where Ctrl+C used to stop the whole run. As there, the handler only
        sets an Event (raising from it lands inside Playwright's event loop);
        HotSkip is raised at the scanner's own poll points.
        """
        self._hot_skip_event.clear()
        if threading.current_thread() is not threading.main_thread():
            return
        previous = signal.signal(signal.SIGINT, self._on_hot_skip_signal)
        self._hot_skip_previous = signal.default_int_handler if previous is None else previous

    def _on_hot_skip_signal(self, _signum: int, _frame: Any) -> None:
        if self._hot_skip_event.is_set():
            return
        self._hot_skip_event.set()
        try:
            print("\n[HOT-SKIP] Ctrl+C alındı — mevcut ilan iptal ediliyor...", flush=True)
        except RuntimeError:  # the handler interrupted another stdout write
            pass

    def _restore_hot_skip_handler(self) -> bool:
        """Give Ctrl+C back; True if it was pressed while this card had it."""
        previous, self._hot_skip_previous = self._hot_skip_previous, None
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
        pressed = self._hot_skip_event.is_set()
        self._hot_skip_event.clear()
        return pressed

    def _check_hot_skip(self) -> None:
        if self._hot_skip_event.is_set():
            raise HotSkip()

    def _close_external_pages(self) -> None:
        """Close what the Apply click opened. LinkedIn tabs stay, as in
        local_fallback._abort_external_page."""
        for candidate in list(self.context.pages):
            try:
                if candidate.is_closed() or "linkedin.com/" in str(candidate.url or "").casefold():
                    continue
                candidate.close()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_close_external_pages")

    def _apply_local_immediately(self, job_id: str) -> bool:
        if not bool(self.external_cfg.get("local_apply_immediately", True)):
            print("Local fallback LOCAL_PENDING olarak bırakıldı.")
            return False
        if self.local_handler is None:
            print("Local fallback kuyruğa alındı (immediate handler yok).")
            return False

        # THE SAME APPLICATION REPOSTED. MDS reposted "Systems Engineer" under a
        # new LinkedIn id with the same careers URL; it was filled again and
        # stopped only at the review gate.
        earlier = self.db.submitted_elsewhere(job_id)
        if earlier:
            self.db.set_status(job_id, "SKIPPED", f"Already applied at this URL (job {earlier})")
            print(f"Aynı başvuru adresine daha önce gönderildi (ilan {earlier}); atlandı.")
            return False
        print("Local ATS -> başvuru hemen başlatılıyor...")
        try:
            submitted = bool(self.local_handler(job_id))
            self._count_try(job_id)
            return submitted
        except Exception as exc:  # noqa: BLE001
            self.db.set_status(
                job_id,
                "LOCAL_FAILED",
                f"Immediate local handler: {exc}",
            )
            print(f"Immediate local hata: {type(exc).__name__}: {exc}")
            return False


    def _count_try(self, job_id: str) -> None:
        """A form that was worked on is a try; a job passed over (language,
        location, already applied, dead site) is not."""
        row = self.db.get_job(job_id)
        if row and str(row["status"] or "") in {
            "LOCAL_SUBMITTED", "LOCAL_UNCONFIRMED", "LOCAL_MANUAL_REQUIRED", "LOCAL_FAILED",
            "LOCAL_TIMEOUT", "LOCAL_ABANDONED", "CAPTCHA_PENDING",
        }:
            self.budget.record_try()

    def _job_is_location_blocked(self, job_id: str) -> bool:
        """Local motor bu ilanı coğrafi ret olarak mı kapattı?

        Durum tek kanaldan okunur (DB), çünkü immediate handler yalnızca
        bool döndürür ve "atlandı" ile "konum kapalı" aynı bool'dur.
        """
        try:
            row = self.db.get_job(str(job_id))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_job_is_location_blocked")
            return False
        return bool(row) and str(row["status"] or "") == LOCATION_BLOCK_STATUS


    def _resolve_external_from_selected_detail(self, job_id: str) -> str:
        """Resolve the selected LinkedIn external Apply CTA quickly.

        Candidate discovery is a single browser-side JS pass. We do not probe
        100+ nodes via individual Playwright inner_text/attribute calls.
        """
        started = time.monotonic()

        info = self._detail_apply_snapshot()
        if str(info.get("kind") or "") != "external":
            print(
                f"[PERF-LI] External click REFUSED: "
                f"kind={info.get('kind') or 'none'} "
                f"reason={info.get('reason') or '-'} "
                f"target={info.get('text') or '-'}"
            )
            return ""

        direct_href = str(info.get("href") or "").strip()
        direct_host = (urlsplit(direct_href).hostname or "").casefold()
        # search-results UI wraps the employer link in linkedin.com/safety/go/?url=<target>.
        if "linkedin.com" in direct_host and urlsplit(direct_href).path.startswith("/safety/go"):
            target = dict(parse_qsl(urlsplit(direct_href).query)).get("url", "").strip()
            if target.startswith(("http://", "https://")):
                direct_href = target
                direct_host = (urlsplit(target).hostname or "").casefold()
        if (
            direct_href.startswith(("http://", "https://"))
            and direct_host
            and "linkedin.com" not in direct_host
        ):
            print(
                f"[PERF-LI] Apply direct href: "
                f"{int((time.monotonic()-started)*1000)}ms "
                f"({info.get('text') or 'Apply'})"
            )
            return direct_href

        action = self.page.locator('[data-yaa-external-cta="1"]').first
        try:
            if not action.is_visible():
                return ""
        except Exception:
            return ""

        self._check_hot_skip()
        before_pages = set(self.context.pages)
        before_url = str(self.page.url or "")
        click_started = time.monotonic()
        try:
            action.click(timeout=2_500)
        except Exception:
            try:
                action.scroll_into_view_if_needed(timeout=700)
                action.click(timeout=2_500, force=True)
            except Exception:
                print(
                    f"[PERF-LI] Apply click FAILED: "
                    f"{int((time.monotonic()-started)*1000)}ms"
                )
                return ""

        print(
            f"[PERF-LI] Apply click: "
            f"{int((time.monotonic()-click_started)*1000)}ms "
            f"target={info.get('text') or 'Apply'}"
        )

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            self._check_hot_skip()
            try:
                self.page.wait_for_timeout(90)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_resolve_external_from_selected_detail")

            try:
                new_pages = [
                    p for p in self.context.pages
                    if p not in before_pages and not p.is_closed()
                ]
            except Exception:
                new_pages = []

            for popup in reversed(new_pages):
                try:
                    url = str(popup.url or "").strip()
                except Exception:
                    url = ""
                if not url or url == "about:blank":
                    try:
                        popup.wait_for_load_state("domcontentloaded", timeout=900)
                        url = str(popup.url or "").strip()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_resolve_external_from_selected_detail")
                host = (urlsplit(url).hostname or "").casefold()
                if (
                    url.startswith(("http://", "https://"))
                    and host
                    and "linkedin.com" not in host
                ):
                    try:
                        popup.close()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_resolve_external_from_selected_detail")
                    print(
                        f"[PERF-LI] external popup captured: "
                        f"{int((time.monotonic()-started)*1000)}ms"
                    )
                    return url

            # THE CLICK MAY OPEN LINKEDIN'S "Job search safety reminder"
            # dialog instead of a tab (button-shaped Apply, 2026-12: Cisco,
            # TrueCommerce). Its "Continue applying" is a safety/go link that
            # already names the employer's URL; the wait never looked at it
            # and the job went to the page agent, which lost it.
            gate = self._safety_dialog_target()
            if gate:
                try:
                    self.page.keyboard.press("Escape")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_resolve_external_from_selected_detail")
                print(
                    f"[PERF-LI] safety dialog link captured: "
                    f"{int((time.monotonic()-started)*1000)}ms"
                )
                return gate

            try:
                current = str(self.page.url or "").strip()
            except Exception:
                current = ""
            host = (urlsplit(current).hostname or "").casefold()
            if (
                current != before_url
                and current.startswith(("http://", "https://"))
                and host
                and "linkedin.com" not in host
            ):
                resolved = current
                # V57 manual-tab mode may call this resolver from a user-owned
                # LinkedIn job tab instead of the scanner's /jobs/search/ loop.
                # In that case search_template_url is intentionally empty and
                # the exact pre-click URL is the only safe restore target.
                restore_url = (
                    self.url_for_job(job_id)
                    if self.search_template_url
                    else before_url
                )
                try:
                    self.page.goto(
                        restore_url,
                        wait_until="domcontentloaded",
                        timeout=8_000,
                    )
                    self.page.wait_for_timeout(120)
                except Exception:
                    if self.search_template_url:
                        try:
                            self.page.goto(
                                self.search_template_url,
                                wait_until="domcontentloaded",
                                timeout=8_000,
                            )
                        except Exception as _obs_exc:
                            obs.swallowed(_obs_exc, "_resolve_external_from_selected_detail")
                print(
                    f"[PERF-LI] external same-tab captured: "
                    f"{int((time.monotonic()-started)*1000)}ms"
                )
                return resolved

        print(
            f"[PERF-LI] Apply clicked but external URL timeout: "
            f"{int((time.monotonic()-started)*1000)}ms"
        )
        return ""

    def _safety_dialog_target(self) -> str:
        """Employer URL behind an open safety-reminder dialog's link, or ''."""
        try:
            hrefs = self.page.evaluate(
                r"""() => [...document.querySelectorAll('[role=dialog] a[href*="/safety/go"], dialog a[href*="/safety/go"]')]
                    .filter(a => { const r = a.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
                    .map(a => a.href)"""
            ) or []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_safety_dialog_target")
            return ""
        for href in hrefs:
            parts = urlsplit(str(href or ""))
            if not parts.path.startswith("/safety/go"):
                continue
            target = dict(parse_qsl(parts.query)).get("url", "").strip()
            host = (urlsplit(target).hostname or "").casefold()
            if target.startswith(("http://", "https://")) and host and "linkedin.com" not in host:
                return target
        return ""

    def _mark_linkedin_did_apply_yes(self) -> None:
        """Click LinkedIn's post-apply Yes only after verified ATS submission."""
        try:
            if not self._focus_result_list():
                return
            body=(self._detail_text() or "").casefold()
            if "did you apply" not in body:
                return
            prompt=self.page.get_by_text(re.compile(r"did you apply\?",re.I))
            count=min(prompt.count(),6)
            for i in range(count):
                node=prompt.nth(i)
                try:
                    if not node.is_visible(): continue
                    container=node.locator("xpath=ancestor::*[.//button][1]")
                    yes=container.get_by_role("button",name=re.compile(r"^\s*yes\s*$",re.I))
                    if yes.count() and yes.first.is_visible():
                        yes.first.click(timeout=3000)
                        print("LinkedIn: Did you apply? -> Yes")
                        return
                except Exception:
                    continue
        except Exception:
            return

    def _dismiss_linkedin_card(self, job_id: str, *, reason: str = "verified_success") -> bool:
        """Dismiss exactly this LinkedIn card and verify the result.

        Only two callers are legitimate, and both are settled outcomes:

        ``verified_success`` - downstream of ``LOCAL_SUBMITTED``.  A button
        click, a filled form or an AI ``submitted`` hint is not sufficient:
        the external ATS success detector must already have confirmed the
        application.

        ``location_blocked`` - the application page itself refused the
        applicant's location.  That does not change between scans, so leaving
        the card in the list only buys the same dead end tomorrow.
        """
        try:
            if not self._focus_result_list():
                return False
            result = dict(self.page.evaluate(
                r"""
                jobId => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const s=getComputedStyle(el),r=el.getBoundingClientRect();
                    return s.display!=='none' && s.visibility!=='hidden'
                      && r.width>4 && r.height>4;
                  };
                  const idFrom=value=>{
                    const text=String(value||'');
                    for(const rx of [
                      /\/jobs\/view\/(\d+)/i,
                      /[?&](?:currentJobId|jobId)=(\d+)/i,
                      /jobPosting:(\d+)/i,
                      /job-card-component-ref-(\d+)/i
                    ]){ const m=text.match(rx); if(m) return m[1]; }
                    return '';
                  };
                  const cardFor=()=>{
                    const links=[...document.querySelectorAll(
                      document.querySelector('[role="button"][componentkey^="job-card-component-ref-"]')
                      ?'[role="button"][componentkey^="job-card-component-ref-"]'
                      :'a[href*="/jobs/view/"],a[href*="currentJobId="],a[href*="jobId="]'
                    )];
                    for(const a of links){
                      const card=a.closest(
                        '[componentkey^="job-card-component-ref-"],li,[role="listitem"],article,.job-card-container,'
                        +'[data-job-id],[data-occludable-job-id],[data-entity-urn]'
                      );
                      if(!card) continue;
                      const vals=[a.getAttribute('href')||a.getAttribute('componentkey'),card.getAttribute('data-job-id'),
                        card.getAttribute('data-occludable-job-id'),card.getAttribute('data-entity-urn')];
                      if(vals.some(v=>idFrom(v)===String(jobId))) return card;
                    }
                    return null;
                  };
                  const card=cardFor();
                  if(!card) return {found:false,clicked:false,already:false};
                  card.scrollIntoView({block:'nearest',inline:'nearest'});
                  const state=norm(card.innerText||'');
                  if(/won.?t show you this job again|job hidden|ilan.*gosterilmeyecek/.test(state)){
                    return {found:true,clicked:false,already:true};
                  }
                  const cr=card.getBoundingClientRect();
                  let best=null,bestScore=-1;
                  const blocked=/\b(undo|restore|save|apply|more|options|menu|share|yes|no)\b/i;
                  const explicit=/(dismiss|not interested|remove (?:this )?job|hide (?:this )?job|close (?:this )?job|discard)/i;
                  // The X can sit beside the card rather than inside it; climb
                  // while the wrapper still holds only this one job card.
                  const pool=new Set(card.querySelectorAll('button,[role="button"]'));
                  for(let n=card.parentElement,d=0;n&&d<3;n=n.parentElement,d++){
                    if(n.querySelectorAll('[componentkey^="job-card-component-ref-"],[data-occludable-job-id],[data-job-id]').length>1) break;
                    n.querySelectorAll('button[aria-label^="Dismiss" i],button[aria-label*="not interested" i]').forEach(b=>pool.add(b));
                  }
                  const candidates=[...pool].filter(visible);
                  for(const el of candidates){
                    const r=el.getBoundingClientRect();
                    const variants=[el.getAttribute('aria-label'),el.getAttribute('title'),
                      el.getAttribute('data-control-name'),el.innerText,el.textContent]
                      .map(clean).filter(Boolean);
                    const text=variants.join(' ');
                    // Yeni kartin X'i "Dismiss <baslik> job": baslik 'Apply/Save' tasiyabilir.
                    const label=clean(el.getAttribute('aria-label')||'');
                    if(blocked.test(text) && !/^dismiss\b.*\bjob$/i.test(label)) continue;
                    let score=-1;
                    if(explicit.test(text)) score=200;
                    else {
                      const topRight=r.left>=cr.right-95 && r.top<=cr.top+70;
                      const compact=r.width<=64 && r.height<=64;
                      const iconOnly=clean(el.innerText||'').length<=3;
                      if(topRight && compact && iconOnly) score=50;
                    }
                    if(score>bestScore){best=el;bestScore=score;}
                  }
                  if(!best || bestScore<0) return {found:true,clicked:false,already:false};
                  best.click();
                  return {found:true,clicked:true,already:false,score:bestScore};
                }
                """,
                str(job_id),
            ) or {})
        except Exception:
            return False

        if result.get("already"):
            obs.event("linkedin.card_dismissed", job_id=str(job_id), result="already_hidden", reason=reason)
            return True
        if not result.get("clicked"):
            obs.event("linkedin.card_dismiss_failed", level="WARNING", job_id=str(job_id),
                      trigger=reason, reason="dismiss_control_not_found")
            print("LinkedIn: kart bulundu fakat güvenilir çarpı bulunamadı.")
            return False

        # Verify the mutation instead of treating click dispatch as success.
        deadline = time.monotonic() + 2.8
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(120)
            try:
                verified = bool(self.page.evaluate(
                    r"""
                    jobId => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const idFrom=value=>{
                        const text=String(value||'');
                        for(const rx of [/\/jobs\/view\/(\d+)/i,/[?&](?:currentJobId|jobId)=(\d+)/i,/jobPosting:(\d+)/i,/job-card-component-ref-(\d+)/i]){
                          const m=text.match(rx); if(m) return m[1];
                        }
                        return '';
                      };
                      const links=[...document.querySelectorAll(
                        document.querySelector('[role="button"][componentkey^="job-card-component-ref-"]')
                        ?'[role="button"][componentkey^="job-card-component-ref-"]'
                        :'a[href*="/jobs/view/"],a[href*="currentJobId="],a[href*="jobId="]'
                      )];
                      let card=null;
                      for(const a of links){
                        const c=a.closest('[componentkey^="job-card-component-ref-"],li,[role="listitem"],article,.job-card-container,[data-job-id],[data-occludable-job-id],[data-entity-urn]');
                        if(!c) continue;
                        const vals=[a.getAttribute('href')||a.getAttribute('componentkey'),c.getAttribute('data-job-id'),c.getAttribute('data-occludable-job-id'),c.getAttribute('data-entity-urn')];
                        if(vals.some(v=>idFrom(v)===String(jobId))){card=c;break;}
                      }
                      if(!card) return true;
                      const state=clean(card.innerText||'');
                      if(/won.?t show you this job again|job hidden|ilan.*gosterilmeyecek/.test(state)) return true;
                      return [...card.querySelectorAll('button,[role="button"]')].some(el=>
                        /\b(undo|restore)\b/i.test([
                          el.getAttribute('aria-label'),el.getAttribute('title'),el.innerText
                        ].filter(Boolean).join(' '))
                      );
                    }
                    """,
                    str(job_id),
                ))
            except Exception:
                verified = False
            if verified:
                obs.event("linkedin.card_dismissed", job_id=str(job_id), result="verified", reason=reason)
                print(
                    "LinkedIn: ilan sonuç listesinden gizlendi "
                    + ("(coğrafi ret)." if reason == "location_blocked" else "(başvuru doğrulandı).")
                )
                return True
        obs.event("linkedin.card_dismiss_failed", level="WARNING", job_id=str(job_id),
                  trigger=reason, reason="post_click_not_verified")
        print("LinkedIn: çarpı tıklandı fakat gizleme sonucu doğrulanamadı.")
        return False

    def scan_current_page(self) -> ScanStats:
        if self.search_page is None:
            raise RuntimeError("wait_for_user_setup önce çağrılmalı")
        stats=ScanStats()
        empty_rounds=0
        # THE LIST FIRST, THEN THE LINKS (user, 2026-12-02): one page load shows
        # all its cards. They are read and filtered with nothing opened; what a
        # company's public job board answers needs no LinkedIn view at all.
        listing=self.budget_enabled
        pending: list[dict[str, Any]]=[]
        if self.budget_enabled:
            self._queued_links()  # links of a cut-off run are back before any card is read
        print(f"\nEXTERNAL TARAMA — LINKEDIN SAYFA {self.current_page_number()}")

        while stats.processed<self.max_jobs:
            self._ensure_search_page()
            cards=self._scan_visible_cards()
            candidate=None
            for card in cards:
                job_id=str(card.get("job_id") or "")
                if not job_id or job_id in self.processed_ids: continue
                self.processed_ids.add(job_id)
                if self.db.should_skip(job_id):
                    # Said out loud: silently passing cards an earlier run had
                    # finished (Ctrl+C / closed tab -> LOCAL_SKIPPED) looked
                    # like the list jumping 2-3 jobs after every skip.
                    row = self.db.get_job(job_id)
                    rest = self.db.resting(row)
                    print(
                        f"[SKIP-ONCEKI] {row['status']} "
                        f"({str(row['updated_at'] or '')[:10]})"
                        + (f" hata beklemesi {rest[:10]} tarihine kadar" if rest else "")
                        + f" — {card.get('title') or job_id}"
                    )
                    # AN APPLIED JOB STILL ON THE LIST GETS ITS X NOW. A dismiss
                    # that failed after the submit (Client Server, Limrun) or an
                    # application from an earlier session left the card coming
                    # back on every scan.
                    if str(row["status"] or "") in {"LOCAL_SUBMITTED", "ALREADY_APPLIED", "SHORTLIST_APPLIED"}:
                        self._dismiss_linkedin_card(job_id, reason="verified_success")
                    continue
                # The left LinkedIn card already exposes Easy Apply.  External
                # mode should discard it HERE without selecting/opening the job.
                # Employer blocklist, read from external_config.json rather than
                # hard-coded. This is the earlier of the two gates: skipping
                # here costs no page load at all, while local_fallback also
                # checks the opened page for employers that only identify
                # themselves by their own branding.
                blocked = self._blocked_company(str(card.get("company") or ""))
                if blocked:
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"COMPANY_SKIPPED",f"Skipped company: {blocked}")
                    stats.processed+=1
                    print(f"[SKIP-COMPANY] {blocked} — {job.title}")
                    continue
                title_word = blocked_title_word(str(card.get("title") or ""), self.config)
                if title_word:
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"TITLE_SKIPPED",f"Skipped title word: {title_word}")
                    stats.processed+=1
                    print(f"[SKIP-TITLE] {title_word} — {job.title}")
                    continue
                if self._location_is_skipped(str(card.get("location") or "")):
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"LOCATION_SKIPPED",f"Skipped location: {job.location}")
                    stats.processed+=1
                    print(f"[SKIP-LOCATION] {job.location} — {job.title}")
                    continue
                # Not stored: an ordinary run may still want the on-site job.
                if not_remote(str(card.get("title") or ""), str(card.get("location") or "")):
                    stats.processed+=1
                    print(f"[SKIP-ONSITE] {card.get('location')} — {card.get('title')}")
                    continue
                if bool(card.get("applied")):
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"ALREADY_APPLIED")
                    stats.already_applied+=1; stats.processed+=1
                    print(f"[SKIP] Already Applied — {job.title}")
                    continue
                # ONE POSTING, MANY LINKEDIN CARDS. Strategy's "Cloud Support
                # Engineer" (one SmartRecruiters publication) and Sezzle's
                # "Principal Infrastructure Engineer" (DE/PL/ES cards) were
                # each applied to 2-3 times on 2026-11-11.
                twin, twin_status = self.db.settled_twin(str(card.get("company") or ""), str(card.get("title") or ""), job_id)
                if twin:
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    if twin_status in {"EASY_APPLY_SKIPPED","LANGUAGE_SKIPPED"}:
                        self.db.set_status(job_id,twin_status,f"Aynı şirket+başlık: {twin}")
                    elif twin_status == "ACCOUNT_IMPOSSIBLE":
                        self.db.set_status(job_id,"LOCAL_SKIPPED",f"Aynı ilan {twin}: işveren bu ülkeden kayıt almıyor")
                    elif twin_status == "CITIZENS_ONLY":
                        self.db.set_status(job_id,"LOCAL_LOCATION_BLOCKED",f"Aynı ilan {twin}: yalnız o ülkenin vatandaşlarına açık")
                    elif twin_status == "LEFT_TO_PERSON":
                        self.db.set_status(job_id,"LOCAL_SKIPPED",f"Aynı ilan {twin}: sorusu kişiye bırakıldı")
                    elif twin_status == "SITE_CAPPED":
                        self.db.set_status(job_id,"LOCAL_SKIPPED","işverenin başvuru sınırı sürüyor; ilan açılmadı")
                    elif twin_status == "REGION_CLOSED":
                        self.db.set_status(job_id,"LOCAL_SKIPPED","location blocked (history): yayıncı bu bölgeyi hep reddetti")
                    else:
                        self.db.set_status(job_id,"ALREADY_APPLIED",f"Aynı şirket+başlık: {twin} {twin_status}")
                        stats.already_applied+=1
                    stats.processed+=1
                    print(f"[SKIP-DB] aynı ilan {twin} ({twin_status}) — {card.get('title')}")
                    continue
                # THE CARD SAYS EASY APPLY (user, 2026-12-02): skipped on the
                # list, no view spent. The label was never wrong on 1,320 jobs
                # that resolved to an external link.
                if bool(card.get("easy_apply")):
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"EASY_APPLY_SKIPPED","LinkedIn card label")
                    stats.easy_skipped+=1; stats.processed+=1
                    print(f"[SKIP-EASY] {job.title}")
                    continue
                language = card_language(str(card.get("title") or ""))
                if not language and self._likely_local_language(card):
                    # Not the advert's own verdict: the status stays a guess and
                    # is asked again if the card's company or title changes.
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"LANGUAGE_PREDICTED","Predicted local-language advert (title, place, company history)")
                    stats.processed+=1
                    print(f"[SKIP-LANGUAGE] büyük olasılıkla yerel dilde (geçmişe göre) — {job.title} — {job.company} ({job.location})")
                    continue
                if language:
                    job=ExternalJob(job_id,self.url_for_job(job_id),str(card.get('title') or ''),str(card.get('company') or ''),str(card.get('location') or ''))
                    self.db.upsert_job(job)
                    self.db.set_status(job_id,"LANGUAGE_SKIPPED",f"Title language: {language}")
                    stats.processed+=1
                    print(f"[SKIP-LANGUAGE] başlık dili {language} — {job.title}")
                    continue
                if listing:
                    pending.append(card)
                    continue
                candidate=card;break

            if candidate is None and self.budget_enabled and not listing:
                if not pending:
                    break
                candidate=pending.pop(0)
            elif candidate is None:
                state=self._scroll_list_once()
                if state.get("moved"):
                    empty_rounds=0; self.page.wait_for_timeout(350); continue
                empty_rounds+=1
                if state.get("at_bottom") or empty_rounds>=3:
                    if listing:
                        listing=False
                        pending=self._links_off_linkedin(pending, stats)
                        continue
                    break
                self.page.wait_for_timeout(400);continue

            empty_rounds=0
            # R pressed (registration tabs): done here, between two cards.
            hook=getattr(self,"between_jobs_hook",None)
            if hook is not None:
                try:
                    hook()
                except Exception as _obs_exc:  # noqa: BLE001
                    if type(_obs_exc).__name__ in {"UnattendedStop","KeyboardInterrupt"}:
                        raise
                    obs.swallowed(_obs_exc, "between_jobs_hook")
            job_id=str(candidate["job_id"])
            job=ExternalJob(
                linkedin_job_id=job_id,
                linkedin_url=self.url_for_job(job_id),
                title=str(candidate.get("title") or ""),
                company=str(candidate.get("company") or ""),
                location=str(candidate.get("location") or ""),
            )
            # One LinkedIn view: wait for the budget's slot (queued links are
            # applied meanwhile), then open this job's detail.
            self._linkedin_slot(view=True)
            self.db.upsert_job(job)
            self.db.set_status(job_id,"URL_RESOLVING")
            print("\n"+"#"*72)
            print(f"{job.title}"+(f" — {job.company}" if job.company else ""))

            self._install_hot_skip_handler()
            try:
                self._select_job(job_id)
                self._check_hot_skip()
                title,company,location=self._read_metadata(candidate)
                job.title=title or job.title;job.company=company or job.company;job.location=location or job.location
                self.db.upsert_job(job)
                if self._location_is_skipped(job.location):
                    self.db.set_status(job_id,"LOCATION_SKIPPED",f"Skipped location: {job.location}")
                    stats.processed+=1
                    print(f"Sonuç: LOCATION_SKIPPED — {job.location}")
                    continue
                detail_text=self._detail_text()
                if APPLIED_RX.search(detail_text):
                    self.db.set_status(job_id,"ALREADY_APPLIED")
                    stats.already_applied+=1;stats.processed+=1
                    print("Sonuç: ALREADY_APPLIED")
                    continue
                # AN ADVERT NOT WRITTEN IN ENGLISH HIRES LOCALLY (user,
                # 2026-10-18): skipped before the employer's site is opened.
                # The description mounts after the panel header (measured:
                # "card select fast" 1 s, advert still empty): read until the
                # text is long enough to tell, at most ~3 s.
                advert_language = advert = ""
                for _ in range(8):
                    advert = self._advert_text()
                    if text_language(advert)[0]:
                        advert_language = non_english(advert) or required_language(advert)
                        break
                    self.page.wait_for_timeout(400)
                try:
                    # The corpus' own selectors stopped matching LinkedIn's new
                    # panel; a skipped advert could not be checked afterwards.
                    from app import job_corpus
                    if len(advert) >= 200 and not job_corpus.already_captured(str(job_id)):
                        job_corpus.save(str(job_id), description=advert, title=job.title, company=job.company, location=job.location)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "scan.save_advert")
                if advert_language:
                    self.db.set_status(job_id,"LANGUAGE_SKIPPED",f"Advert language: {advert_language}")
                    stats.processed+=1
                    print(f"Sonuç: LANGUAGE_SKIPPED — ilan dili {advert_language}")
                    continue

                # A "Systems Engineer" title says nothing about the field; the
                # advert does (aircraft, rail, wafer machines: 44 sent in a month).
                off_field = off_field_advert(job.title, advert)
                if off_field:
                    self.db.set_status(job_id,"TITLE_SKIPPED",off_field)
                    stats.processed+=1
                    print(f"[SKIP-TITLE] {off_field} — {job.title}")
                    continue

                # External/Easy classification is based ONLY on the selected
                # right-side detail panel. Left-card Easy Apply text is not
                # authoritative.
                apply_kind = self._detail_apply_kind()
                if apply_kind == "none":
                    self.page.wait_for_timeout(120)
                    apply_kind = self._detail_apply_kind()

                if apply_kind == "easy":
                    self.db.set_status(job_id,"EASY_APPLY_SKIPPED")
                    stats.easy_skipped+=1;stats.processed+=1
                    print("Sonuç: EASY_APPLY_SKIPPED (selected detail CTA)")
                    continue

                # CRITICAL EXTERNAL INVARIANT:
                # only POSITIVELY CONFIRMED external CTAs may be clicked.
                # V55 allowed "none" to fall through into the resolver, whose
                # separate naive Apply finder could click LinkedIn Apply.
                # A SIGNED-OUT PANEL SAYS NOTHING ABOUT THE ADVERT: LinkedIn
                # dropped the session as the card opened and a good job was
                # closed as "unknown" (2026-12-26). It is opened once more.
                reopened = self.__dict__.setdefault("_reopened_after_login", set())
                if apply_kind != "external" and job_id not in reopened and self.session_lost():
                    reopened.add(job_id)
                    self.db.set_status(job_id, "DISCOVERED", "LinkedIn session dropped while opening")
                    pending.insert(0, candidate)
                    self.await_session("ilan açılırken")
                    print("Sonuç: oturum düşmüştü; ilan bir kez daha açılacak")
                    continue
                if apply_kind != "external":
                    debug = self._save_debug(job_id, "apply_kind_unknown")
                    self.db.set_status(
                        job_id,
                        "APPLY_KIND_UNKNOWN_SKIPPED",
                        f"External CTA not positively confirmed; debug={debug}",
                    )
                    stats.manual_review += 1
                    stats.processed += 1
                    print(
                        "Sonuç: APPLY_KIND_UNKNOWN_SKIPPED "
                        "(external kanıt yok; Apply tıklanmadı)"
                    )
                    continue

                if bool(candidate.get("easy_apply")) and apply_kind != "easy":
                    print(
                        "[LI] card Easy Apply hint ignored; "
                        f"selected detail says {apply_kind}."
                    )

                # Resolve the external CTA while this exact LinkedIn card/detail
                # is selected.  This avoids reopening LinkedIn in a second page
                # and rediscovering an Apply button that is already visible here.
                resolved_url = self._resolve_external_from_selected_detail(job_id)
                if resolved_url:
                    decision = self.router.route(resolved_url)
                    job.external_url = resolved_url
                    job.final_url = resolved_url
                    job.ats = decision.ats
                    job.route = "local_pending"
                    self.db.upsert_job(job)
                    self.db.set_resolution(
                        job_id,
                        external_url=resolved_url,
                        final_url=resolved_url,
                        ats=decision.ats,
                        route="local_pending",
                    )
                    self.db.set_status(job_id,"LOCAL_PENDING","LinkedIn detail Apply resolved")
                    print(f"External URL: {resolved_url}")
                else:
                    # Rare fallback: Local engine can still use its LinkedIn
                    # handoff adapter if this detail layout defeated the scanner.
                    detail_url=self.url_for_job(job_id)
                    job.external_url=detail_url; job.final_url=detail_url
                    job.ats="linkedin_handoff"; job.route="local_pending"
                    self.db.upsert_job(job)
                    self.db.set_resolution(job_id,external_url=detail_url,final_url=detail_url,ats="linkedin_handoff",route="local_pending")
                    self.db.set_status(job_id,"LOCAL_PENDING","scanner Apply resolve failed -> local handoff")
                    print("LOCAL ATS -> LinkedIn handoff (scanner Apply resolve fallback)")

                # From here Ctrl+C belongs to the Local ATS engine, which takes
                # the job with its own handler (local_fallback._run_one).
                if self._restore_hot_skip_handler():
                    raise HotSkip()
                # THE EMPLOYER'S DOMAIN NAMES THE COUNTRY WHEN THE CARD DOES
                # NOT: "Gerakas (Hybrid)" -> careers.ab.gr was applied to.
                if self._url_country_is_skipped(str(job.external_url or "")):
                    self.db.set_status(job_id,"LOCATION_SKIPPED",f"Skipped location (domain): {job.external_url}")
                    stats.processed += 1
                    print(f"[SKIP-LOCATION] alan adı ülkesi: {job.external_url} — {job.title}")
                    self._ensure_search_page()
                    continue
                stats.local_pending += 1
                stats.processed += 1
                handoff = "linkedin.com/" in str(job.external_url or "").casefold()
                if self.budget_enabled and handoff:
                    # No external link: the engine opens the LinkedIn job again.
                    # That is a second view, paced and counted like any other.
                    self._linkedin_slot(view=True)
                if self.budget_enabled and not handoff:
                    # COLLECT NOW, APPLY IN THE WAITS (user, 2026-11-30): the
                    # link is queued; the applier fills it while LinkedIn rests.
                    self.db.set_status(job_id,"LINK_QUEUED","LinkedIn link queued for the applier")
                    print(f"[KUYRUK] bağlantı kuyruğa alındı ({self.budget.used()}/{self.budget.daily_cap} LinkedIn görüntüleme / 24 sa)")
                    continue
                submitted=self._apply_local_immediately(job_id)
                if submitted:
                    self._mark_linkedin_did_apply_yes()
                    self._dismiss_linkedin_card(job_id, reason="verified_success")
                else:
                    # A hot-skip/manual failure must resume from the SAME
                    # LinkedIn results list, not leave the detail panel or a
                    # stale external tab as the active scanner page.  The job
                    # id was already added to processed_ids, so after restoring
                    # the list the next loop iteration selects the next card.
                    self._ensure_search_page()
                    self._scan_visible_cards()
                    if self._job_is_location_blocked(job_id):
                        # Başvuru sayfası konumu reddetti; bu yarın da
                        # değişmeyeceği için kart listeden düşürülür, yoksa
                        # sonraki taramada aynı duvara tekrar çarpılır.
                        print("[LINKEDIN] ilan bu konuma kapalı — kartın çarpısına basılıyor.")
                        self._dismiss_linkedin_card(job_id, reason="location_blocked")
                    if self.list_scroll_top:
                        try:
                            self.page.evaluate(
                                "v=>{const r=document.querySelector('[data-yaa-ext-list-root=\"active\"]');if(r)r.scrollTop=v;}",
                                self.list_scroll_top,
                            )
                        except Exception as _obs_exc:
                            obs.swallowed(_obs_exc, "scan_current_page")
                    try:
                        self.page.wait_for_timeout(250)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "scan_current_page")
                    print("[LINKEDIN] mevcut ilan tamamlanmadı/atlandı — sıradaki karta geçiliyor.")
                continue

            except HotSkip:
                self._restore_hot_skip_handler()
                self.db.set_status(job_id,"LOCAL_SKIPPED","user hot-skip (Ctrl+C)")
                stats.processed+=1
                self._close_external_pages()
                print("[HOT-SKIP] Ctrl+C — mevcut ilan atlandı, sıradaki karta geçiliyor.")
            except Exception as exc:
                debug=self._save_debug(job_id,"unhandled")
                self.db.set_status(job_id,"FAILED",f"{type(exc).__name__}: {exc}; debug={debug}")
                self.db.log_event("EXTERNAL_JOB_FAILED",str(exc),linkedin_job_id=job_id,level="ERROR")
                stats.failed+=1;stats.processed+=1
                print(f"Hata: {type(exc).__name__}: {exc}")
            finally:
                self._restore_hot_skip_handler()

            self._ensure_search_page()
            self.page.wait_for_timeout(250)

        return stats

    def current_page_number(self) -> int:
        parts=urlsplit(self.search_template_url or self.page.url)
        start=0
        for key,value in parse_qsl(parts.query,keep_blank_values=True):
            if key.casefold()=="start":
                try:start=int(value)
                except ValueError:start=0
        return start//max(1,self.results_page_size)+1

    def advance_to_next_results_page(self) -> bool:
        return self._go_to_next_results_page(self.processed_ids)

    def reset_to_first_results_page(self) -> None:
        parts=urlsplit(self.search_template_url or self.page.url)
        base=[(k,v) for k,v in parse_qsl(parts.query,keep_blank_values=True) if k.casefold() not in {"start","currentjobid"}]
        first=urlunsplit((parts.scheme,parts.netloc,parts.path,urlencode(base,doseq=True),parts.fragment))
        if getattr(self,"locked_search",None):
            first=self.locked_url(0)
        self.search_template_url=self.without_current_job(first)
        self._safe_linkedin_goto(first,wait_until="domcontentloaded",timeout=45_000)
        self.page.wait_for_timeout(900)
        self._guard_filters("ilk sayfaya dönüş")
        self.search_template_url=self.without_current_job(first)
        self.list_scroll_top=0

    def run(self) -> ScanStats:
        total=ScanStats()
        while True:
            page_stats=self.scan_current_page()
            for field in total.__dataclass_fields__:
                setattr(total,field,getattr(total,field)+getattr(page_stats,field))
            if not self.advance_to_next_results_page():
                break
        return total
