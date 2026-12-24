"""Indeed discovery for External Apply: the second job source (user, 2026-11-28).

The LinkedIn scanner's contract, on Indeed's pages: read the result cards,
skip what the shared filters skip, open each advert, resolve its Apply, and
hand the job to the same Local ATS engine (``local_handler``). Both sources
write one database, so a posting sent from LinkedIn is not sent again from
Indeed (``submitted_twin`` / ``submitted_elsewhere``).

Measured on the live site (de/ie/nl.indeed.com, 2026-11-28):
  - a card is ``a[data-jk]`` inside ``.job_seen_beacon``; Indeed also plants
    invisible decoy ids (``123456789abcdef0``) with no card text -- a bot
    trap, never opened;
  - ``q=title:(<role>)`` searches the title only; a bare keyword returned
    "Analytics Manager" for "IT support";
  - the advert page names its Apply by test id: ``viewjob-indeed-apply``
    (Indeed's own form, smartapply.indeed.com) or ``viewjob-apply`` (an
    ``applystart`` redirect to the employer's site);
  - the card's location names no country ("28207 Bremen"): the country is the
    domain's, appended so salary and location rules see it.

Indeed runs in its OWN Brave (port 9332, its own profile): a second CDP client
on the LinkedIn run's browser freezes its new tabs at about:blank.
"""

from __future__ import annotations

from app import applicant

import re
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from playwright.sync_api import Page

from .ats_router import ATSRouter
from .database import ExternalDatabase
from .job_filters import blocked_title_word, off_field_advert
from .language_gate import non_english, required_language, text_language
from .linkedin_scanner import ScanStats
from .local_engine.exceptions import HotSkip
from .models import ExternalJob
from .. import obs

#: EU member states with an Indeed site (Greece and Bulgaria are skip_locations).
#: Keys are country_pay's table keys, so the salary rule reads them as they are.
EU_DOMAINS: dict[str, str] = {
    "germany": "de.indeed.com",
    "united kingdom": "uk.indeed.com",
    "netherlands": "nl.indeed.com",
    "ireland": "ie.indeed.com",
    "belgium": "be.indeed.com",
    "austria": "at.indeed.com",
    "luxembourg": "lu.indeed.com",
    "poland": "pl.indeed.com",
    "czechia": "cz.indeed.com",
    "portugal": "pt.indeed.com",
    "spain": "es.indeed.com",
    "sweden": "se.indeed.com",
    "denmark": "dk.indeed.com",
    "finland": "fi.indeed.com",
    "france": "fr.indeed.com",
    "italy": "it.indeed.com",
    "romania": "ro.indeed.com",
    "hungary": "hu.indeed.com",
    # After Europe (user, 2026-11-28): Canada, US, Australia, Dubai.
    "canada": "ca.indeed.com",
    "united states": "www.indeed.com",
    "australia": "au.indeed.com",
    "united arab emirates": "ae.indeed.com",
}

#: How a country is written in a location line (country_pay.country_of reads it).
COUNTRY_LABEL: dict[str, str] = {
    "czechia": "Czech Republic",
    "united kingdom": "United Kingdom",
    "united states": "United States",
    "united arab emirates": "Dubai",
}

DEFAULT_KEYWORDS: tuple[str, ...] = (
    "system administrator", "systems engineer", "network engineer", "network administrator",
    "infrastructure engineer", "IT support", "IT specialist", "IT administrator",
    "linux administrator", "cloud engineer", "devops engineer", "azure", "microsoft 365",
    "help desk", "service desk", "IT operations", "data center",
)

#: The advert says the applicant already applied ("Applied" badge / banner).
APPLIED_RX = re.compile(
    r"\b(?:you applied|applied on|already applied|beworben am|sie haben sich beworben|"
    r"gesolliciteerd op|vous avez postulé|candidatura inviata|başvurdunuz|aplikowano)\b", re.I)
EXPIRED_RX = re.compile(
    r"\b(?:this job has expired|job has expired|stellenanzeige ist abgelaufen|"
    r"vacature is verlopen|cette offre (?:a )?expiré|offerta scaduta)\b", re.I)
#: Indeed's own bot check (Cloudflare).
CHALLENGE_RX = re.compile(r"just a moment|additional verification required|security check|verify you are human", re.I)
#: Decoy ids seen on the live pages: runs of consecutive hex digits.
_HEX_RUN = "0123456789abcdef" * 2


def _decoy_jk(jk: str) -> bool:
    return jk in _HEX_RUN or jk == "0f1e2d3c4b5a6978"


#: A TITLE IN THE LOCAL LANGUAGE IS A LOCAL-LANGUAGE ADVERT. Measured on
#: de.indeed.com (2026-11-28): every "IT-Systemadministrator (m/w/d)" opened was
#: a German advert, ~4 s each. Words that only exist in that language; an
#: English title written in Germany ("Junior IT System Administrator (m/w/d)")
#: carries none of them and is still opened and read.
TITLE_LANGUAGE_WORDS: dict[str, re.Pattern[str]] = {
    "de": re.compile(r"(?<![\w])(?:\w*systemadministrator\w*|\w*mitarbeiter\w*|\w*techniker\w*|fachinformatiker\w*|"
                     r"sachbearbeiter\w*|für|und|mit|im|standort|schwerpunkt|leiter\w*|betreuer\w*|\w*betreuung|"
                     r"administrator\*?in|\w+\*in|referent\w*|berater\w*|ingenieur\w*|stellv\.?)(?![\w])", re.I),
    "nl": re.compile(r"(?<![\w])(?:\w*beheerder\w*|medewerker\w*|\w*specialist\s+ict|ict-?\w*er|en|voor|uur|monteur)(?![\w])", re.I),
    "fr": re.compile(r"(?<![\w-])(?:administrateur\w*|technicien\w*|ingénieur\w*|réseaux?|systèmes?|chargé\w*|responsable|h/f|f/h)(?![\w-])", re.I),
    "es": re.compile(r"(?<![\w-])(?:administrador\w*|técnico\w*|ingeniero\w*|redes|sistemas|soporte)(?![\w-])", re.I),
    "it": re.compile(r"(?<![\w-])(?:sistemista|tecnico|amministratore|sistemi|reti)(?![\w-])", re.I),
    "pl": re.compile(r"(?<![\w-])(?:specjalista|administrator\w* (?:systemów|sieci)|informatyk\w*|wsparcia|sieci|systemów)(?![\w-])", re.I),
    "pt": re.compile(r"(?<![\w-])(?:técnico\w*|administrador\w*|sistemas|informática)(?![\w-])", re.I),
    "sv": re.compile(r"(?<![\w-])(?:systemadministratör|tekniker|drifttekniker|nätverkstekniker|systemförvaltare)(?![\w-])", re.I),
}


def _title_demands_language(title: str) -> str:
    from .linkedin_scanner import title_demands_language
    return title_demands_language(title)


def title_language(title: str) -> str:
    """The local language a job title is written in, or "" (English / unsure)."""
    text = " ".join(str(title or "").split())
    for lang, rx in TITLE_LANGUAGE_WORDS.items():
        if rx.search(text):
            return lang
    return ""


_CARDS_JS = r"""() => {
  const out = [];
  for (const a of document.querySelectorAll('a[data-jk]')) {
    const card = a.closest('.job_seen_beacon') || a.closest('li');
    if (!card) continue;
    const r = card.getBoundingClientRect();
    const text = (card.innerText || '').trim();
    if (!r.width || !r.height || !text) continue;          // decoy: invisible / empty
    const pick = s => { const n = card.querySelector(s); return n ? (n.innerText || '').trim() : ''; };
    out.push({
      job_id: a.dataset.jk,
      title: (a.innerText || a.getAttribute('aria-label') || '').trim(),
      company: pick('[data-testid=company-name]'),
      location: pick('[data-testid=text-location]'),
      easy: !!card.querySelector('[data-testid=indeedApply], .iaIcon, [class*=indeedApply]')
            || /Easily apply|Schnellbewerbung|Eenvoudig solliciteren|Candidature simplifiée|Candidatura semplice|Solicitud sencilla|Szybka aplikacja/i.test(text),
      applied: /\bApplied\b|Beworben|Gesolliciteerd|Postulé|Candidato|Başvuruldu/.test(text),
    });
  }
  return out;
}"""

_DETAIL_JS = r"""() => {
  const t = s => { const n = document.querySelector(s); return n ? (n.innerText || '').trim() : ''; };
  const ia = document.querySelector('[data-testid=viewjob-indeed-apply]');
  const ex = document.querySelector('[data-testid=viewjob-apply]');
  return {
    title: t('[data-testid=vj-job-title]') || t('h1'),
    company: t('[data-testid=inlineHeader-companyName]') || t('[data-company-name]') || t('[data-testid=company-info-metadata]'),
    location: t('[data-testid=inlineHeader-companyLocation]') || t('[data-testid=job-location]'),
    header: t('[data-testid=company-info-metadata]'),
    description: t('#jobDescriptionText') || t('[data-testid=viewjob-job-content]'),
    indeed_apply: ia ? (ia.getAttribute('href') || '') : '',
    external_apply: ex ? (ex.getAttribute('href') || '') : '',
    body: (document.body.innerText || '').slice(0, 4000),
  };
}"""


class IndeedScanner:
    """Indeed search rotation (EU countries x roles) feeding the Local ATS engine."""

    results_page_size = 10

    def __init__(
        self,
        page: Page,
        db: ExternalDatabase,
        config: dict[str, Any],
        local_handler: Callable[[str], bool] | None = None,
    ) -> None:
        self.page = page
        self.search_page: Page | None = page
        self.db = db
        self.config = config
        self.local_handler = local_handler
        self.external_cfg = dict(config.get("external", {}) or {})
        cfg = dict(config.get("indeed", {}) or {})
        self.cfg = cfg
        wanted = [str(c).casefold() for c in (cfg.get("countries") or list(EU_DOMAINS))]
        self.countries = [c for c in wanted if c in EU_DOMAINS] or list(EU_DOMAINS)
        self.keywords = [str(k) for k in (cfg.get("keywords") or applicant.role_titles()) if str(k).strip()]
        self.fromage = int(cfg.get("days", 7) or 7)
        self.max_pages = max(1, int(cfg.get("max_pages_per_search", 5) or 5))
        self.max_jobs = int(config.get("linkedin", {}).get("max_jobs_per_run", 100) or 100)
        self.router = ATSRouter(config)
        self.processed_ids: set[str] = set()
        self.between_jobs_hook: Callable[[], None] | None = None
        self.country_index = 0
        self.keyword_index = 0
        self.start = 0
        self.search_template_url = self.search_url()

    # -- rotation ------------------------------------------------------------
    @property
    def country(self) -> str:
        return self.countries[self.country_index % len(self.countries)]

    @property
    def keyword(self) -> str:
        return self.keywords[self.keyword_index % len(self.keywords)]

    #: ENGLISH ADVERTS ONLY, WHERE INDEED CAN SAY SO (2026-11-28). The first
    #: real run read 42 German adverts in Germany and applied to none; with
    #: ``lang=en`` de.indeed.com "IT support" went from 16 mostly German cards
    #: to the one English advert. nl/pl/it/se answer ``lang=en`` with zero
    #: cards even where English adverts exist, so an empty first page is read
    #: again without it (the advert language gate still decides there).
    #: ROLE, PLACE AND ADVERT LANGUAGE ONLY (user, 2026-11-28: "date posted
    #: filtresini hiç seçmemeli"; lang filter allowed). No sort, no fromage.
    #: A site that answers lang=en with nothing is searched without it.
    lang_en = True

    def search_url(self, start: int | None = None) -> str:
        start = self.start if start is None else start
        query = [("q", f"title:({self.keyword})"), ("l", self.search_location())]
        if self.lang_en:
            query.append(("lang", "en"))
        if start:
            query.append(("start", str(start)))
        return f"https://{EU_DOMAINS[self.country]}/jobs?" + urlencode(query, quote_via=quote_plus)

    def resume_from(self, url: str) -> None:
        """Put the rotation where a restarted child's saved search URL was."""
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").casefold()
        query = dict(parse_qsl(parts.query))
        for index, country in enumerate(self.countries):
            if EU_DOMAINS[country] == host:
                self.country_index = index
        m = re.match(r"title:\((.*)\)$", str(query.get("q") or ""))
        word = (m.group(1) if m else str(query.get("q") or "")).casefold()
        for index, keyword in enumerate(self.keywords):
            if keyword.casefold() == word:
                self.keyword_index = index
        self.lang_en = "lang" in query or not query
        try:
            self.start = max(0, int(query.get("start") or 0))
        except ValueError:
            self.start = 0
        self.search_template_url = self.search_url()

    def search_location(self) -> str:
        return COUNTRY_LABEL.get(self.country, self.country.title())

    def current_page_number(self) -> int:
        return self.start // self.results_page_size + 1

    def prefer_newest(self) -> bool:
        """End of one search: the next role (then the next country) at once."""
        self.keyword_index += 1
        if self.keyword_index % len(self.keywords) == 0:
            self.country_index = (self.country_index + 1) % len(self.countries)
            self.keyword_index = 0
        self.start = 0
        self.lang_en = True
        self.search_template_url = self.search_url()
        print(f"[INDEED] sıradaki arama: {self.search_location()} — {self.keyword}")
        return True

    # -- browser -------------------------------------------------------------
    def reattach(self, page: Page, local_handler: Callable[[str], bool] | None) -> None:
        self.page = page
        self.search_page = page
        self.local_handler = local_handler

    def _ensure_page(self) -> None:
        if self.page is None or self.page.is_closed():
            self.page = self.page.context.new_page() if self.page is not None else self.page
            self.search_page = self.page

    #: PACE (2026-11-28): Indeed raised its bot check after ~12 searches and
    #: ~40 adverts in 30 minutes. Each Indeed page waits for this gap since the
    #: last one, with jitter, so the run reads like a person.
    _last_goto = 0.0

    def _goto(self, url: str) -> None:
        import random

        from .unattended import beat

        self._ensure_page()
        # A PERSON'S PACE (user, 2026-11-29): at one page per 5-10 s Indeed's
        # bot check came after ~50 min and then on every load; the night was
        # lost waiting. Slower pages and a rest every N loads keep it away.
        gap = float(self.cfg.get("seconds_between_pages", 20) or 0)
        self._loads = getattr(self, "_loads", 0) + 1
        every = int(self.cfg.get("rest_every_pages", 25) or 0)
        if every and self._loads % every == 0:
            gap = max(gap, float(self.cfg.get("rest_seconds", 300) or 0))
            print(f"[INDEED] {self._loads} sayfa yüklendi; {int(gap)} sn mola (bot kontrolü açılmasın diye).")
        wait = self._last_goto + gap * random.uniform(0.8, 1.6) - time.monotonic()
        while wait > 0:
            time.sleep(min(5.0, wait)); wait -= 5.0
            beat()
        self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        self._last_goto = time.monotonic()
        self._wait_out_challenge()

    def _collect_frames_dfs(self) -> list[Any]:
        """Collect all frames (including nested child frames) depth-first."""
        seen: set[int] = set()
        ordered: list[Any] = []

        def visit(frame: Any) -> None:
            if frame is None or id(frame) in seen:
                return
            seen.add(id(frame))
            ordered.append(frame)
            try:
                for child in frame.child_frames:
                    visit(child)
            except Exception:  # noqa: BLE001
                pass

        try:
            visit(self.page.main_frame)
            for f in self.page.frames:
                visit(f)
        except Exception:  # noqa: BLE001
            pass
        return ordered

    def _is_challenge_frame(self, frame: Any) -> bool:
        """Identify Cloudflare / Turnstile / verification iframes even when URL is blank."""
        if frame == self.page.main_frame:
            return False
        url = (getattr(frame, "url", "") or "").lower()
        if any(k in url for k in ("cloudflare", "turnstile", "challenge", "captcha", "hcaptcha", "recaptcha")):
            return True
        try:
            el = frame.frame_element()
            meta = el.evaluate(
                """(node) => {
                    const parent = node.closest('[class*="turnstile"], [id*="turnstile"], [class*="challenge"], [id*="challenge"], [data-sitekey]');
                    return [
                        node.id || '',
                        node.name || '',
                        node.title || '',
                        node.className || '',
                        node.getAttribute('src') || '',
                        parent ? (parent.id + ' ' + parent.className) : ''
                    ].join(' ').toLowerCase();
                }"""
            )
            return any(k in meta for k in ("cloudflare", "turnstile", "challenge", "verify", "human", "sitekey", "captcha"))
        except Exception:  # noqa: BLE001
            return False

    def _cdp_click(self, cx: float, cy: float) -> bool:
        """Fallback click via CDP Input.dispatchMouseEvent."""
        cdp = None
        try:
            cdp = self.page.context.new_cdp_session(self.page)
            cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
            time.sleep(0.06)
            cdp.send(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            time.sleep(0.09)
            cdp.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
            )
            return True
        except Exception:  # noqa: BLE001
            return False
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:  # noqa: BLE001
                    pass

    def _click_coords(self, cx: float, cy: float, label: str) -> bool:
        """Scroll into viewport if needed and click at (cx, cy)."""
        try:
            vp = self.page.viewport_size or {"width": 1366, "height": 768}
            if cy < 0 or cy > vp["height"] or cx < 0 or cx > vp["width"]:
                self.page.evaluate("(y) => window.scrollBy(0, y)", cy - vp["height"] / 2.0)
                time.sleep(0.15)
            cx = max(4.0, min(float(vp["width"] - 4), float(cx)))
            cy = max(4.0, min(float(vp["height"] - 4), float(cy)))

            try:
                self.page.mouse.move(cx, cy, steps=6)
                time.sleep(0.05)
                self.page.mouse.down()
                time.sleep(0.08)
                self.page.mouse.up()
                print(f"[INDEED] doğrulama kutucuğuna tıklandı ({cx:.0f}, {cy:.0f}) [{label}]")
                return True
            except Exception:  # noqa: BLE001
                if self._cdp_click(cx, cy):
                    print(f"[INDEED] doğrulama kutucuğuna CDP ile tıklandı ({cx:.0f}, {cy:.0f}) [{label}]")
                    return True
                return False
        except Exception:  # noqa: BLE001
            return False

    def _frame_offset_in_page(self, target_frame: Any) -> tuple[float, float]:
        """Compute cumulative (x, y) offset of target_frame relative to main_frame."""
        if target_frame == self.page.main_frame:
            return (0.0, 0.0)

        chain = []
        cur = target_frame
        visited = set()
        while cur is not None and cur != self.page.main_frame and id(cur) not in visited:
            visited.add(id(cur))
            chain.append(cur)
            cur = getattr(cur, "parent_frame", None)

        ox, oy = 0.0, 0.0
        for fr in reversed(chain):
            parent = getattr(fr, "parent_frame", None) or self.page.main_frame
            try:
                handle = fr.frame_element()
                box = handle.bounding_box(timeout=500)
                if box:
                    ox += float(box.get("x") or 0.0)
                    oy += float(box.get("y") or 0.0)
                    continue
            except Exception:  # noqa: BLE001
                pass
            try:
                pos = parent.evaluate(
                    """(frameUrl) => {
                        for (const f of document.querySelectorAll('iframe')) {
                            const r = f.getBoundingClientRect();
                            if (r.width > 10 && r.height > 10) {
                                if (!frameUrl || (f.src && f.src.includes(frameUrl))) {
                                    return {x: r.left, y: r.top};
                                }
                            }
                        }
                        return null;
                    }""",
                    (getattr(fr, "url", "") or "")[:60],
                )
                if pos:
                    ox += float(pos.get("x") or 0.0)
                    oy += float(pos.get("y") or 0.0)
            except Exception:  # noqa: BLE001
                pass
        return (ox, oy)

    def _try_click_human_checkbox(self, attempt: int = 0) -> bool:
        """Scan main_frame and all child frames for visible challenge boxes and click checkbox area."""
        candidates: list[dict[str, Any]] = []

        frames = []
        seen_ids = set()
        for f in [self.page.main_frame] + list(getattr(self.page, "frames", []) or []):
            if f is not None and id(f) not in seen_ids:
                seen_ids.add(id(f))
                frames.append(f)

        js_scan = """() => {
            const selectors = [
                "iframe[src*='turnstile']",
                "iframe[src*='challenge']",
                "iframe[src*='cloudflare']",
                "iframe[id*='cf-']",
                ".cf-turnstile",
                "[data-sitekey]",
                "#cf-turnstile",
                "#challenge-stage",
                "div[id^='cf-chl-widget']",
                "input[type='checkbox']",
                "[role='checkbox']",
                ".cb-lb",
                ".ctp-checkbox-label",
                "label",
                "iframe"
            ];
            const out = [];
            const seen = new Set();
            for (const sel of selectors) {
                for (const el of document.querySelectorAll(sel)) {
                    if (seen.has(el)) continue;
                    seen.add(el);
                    const r = el.getBoundingClientRect();
                    if (r.width >= 18 && r.height >= 16) {
                        const txt = (el.innerText || el.textContent || '').trim().slice(0, 50);
                        out.push({
                            sel,
                            tag: el.tagName.toLowerCase(),
                            id: el.id || "",
                            src: (el.getAttribute("src") || "").slice(0, 80),
                            txt,
                            x: r.left,
                            y: r.top,
                            w: r.width,
                            h: r.height
                        });
                    }
                }
            }
            return out;
        }"""

        for fr in frames:
            ox, oy = self._frame_offset_in_page(fr)
            try:
                items = fr.evaluate(js_scan) or []
            except Exception:  # noqa: BLE001
                items = []

            for item in items:
                w = float(item.get("w") or 0)
                h = float(item.get("h") or 0)
                # Skip full-page navigation bars / huge banners unless it's a compact challenge box
                if w > 650 and h > 220:
                    continue
                x = float(item.get("x") or 0) + ox
                y = float(item.get("y") or 0) + oy
                candidates.append({
                    "item": item,
                    "x": x,
                    "y": y,
                    "w": w,
                    "h": h,
                    "frame_url": (getattr(fr, "url", "") or "main")[:70],
                })

        def _score(c: dict[str, Any]) -> tuple[int, float]:
            it = c["item"]
            blob = f"{it.get('sel', '')} {it.get('id', '')} {it.get('src', '')} {it.get('txt', '')} {c['frame_url']}".lower()
            w, h = c["w"], c["h"]
            is_cf = any(k in blob for k in ("turnstile", "challenge", "cloudflare", "cf-", "human", "robot"))
            is_box = 180 <= w <= 450 and 40 <= h <= 130
            if is_cf and is_box:
                return (0, w * h)
            if is_box:
                return (1, w * h)
            if is_cf:
                return (2, w * h)
            return (3, w * h)

        for c in sorted(candidates, key=_score):
            w, h, x, y = c["w"], c["h"], c["x"], c["y"]
            # In Cloudflare Turnstile (~300x65), the checkbox square is near the left (~18-28px from left edge)
            if w >= 180:
                offset_x = min(20.0 + (attempt % 4) * 3.0, w * 0.15)
            elif w <= 45 and h <= 45:
                offset_x = w / 2.0
            else:
                offset_x = min(20.0 + (attempt % 4) * 3.0, w * 0.35)

            cx = x + offset_x
            cy = y + h / 2.0
            tag_info = c["item"].get("src") or c["item"].get("id") or c["item"].get("sel") or c["frame_url"]
            if self._click_coords(cx, cy, f"{tag_info} | w={w:.0f}h={h:.0f}"):
                return True

        if attempt in (0, 2, 5, 10):
            print(
                f"[INDEED][DEBUG] uygun kutu bulunamadı (attempt={attempt}, candidates={len(candidates)}, "
                f"frames={len(frames)}, url={str(self.page.url)[:90]})"
            )
        return False

    def _wait_out_challenge(self, click_timeout_s: float = 30.0) -> None:
        """Click the human checkbox within a 30s window once challenge is seen; then wait like before."""
        from .unattended import beat

        if not self._is_challenge_active():
            return

        print("[INDEED] Indeed güvenlik doğrulaması açıldı; kutucuk 30 sn boyunca beklenip tıklanacak...")
        obs.event("indeed.challenge", level="WARNING", url=str(self.page.url)[:200])

        waited = 0.0
        clicked = False
        attempt = 0
        click_deadline = time.monotonic() + max(1.0, float(click_timeout_s))

        while time.monotonic() < click_deadline:
            if not self._is_challenge_active():
                if waited >= 1.0:
                    print(f"[INDEED] güvenlik doğrulaması geçti ({int(waited)} sn); devam.")
                return
            if self._try_click_human_checkbox(attempt=attempt):
                clicked = True
                time.sleep(2.5)
                waited += 2.5
                beat()
                if not self._is_challenge_active():
                    print("[INDEED] kutucuk sonrası doğrulama geçti; devam ediliyor.")
                    return
                print("[INDEED] doğrulama devam ediyor; yeniden deneniyor...")
            else:
                time.sleep(1.5)
                waited += 1.5
                beat()
            attempt += 1

        if not clicked and self._is_challenge_active():
            print("[INDEED] 30 sn içinde kutucuk tıklanamadı; puzzle veya 10 dk'da bir yenileme ile bekleniyor.")

        while True:
            if not self._is_challenge_active():
                if waited >= 1.0:
                    print(f"[INDEED] güvenlik doğrulaması geçti ({int(waited) // 60} dk); devam.")
                return
            time.sleep(5.0)
            waited += 5.0
            beat()
            if int(waited) > 0 and int(waited) % 600 == 0:
                try:
                    self.page.reload(wait_until="domcontentloaded", timeout=60_000)
                except Exception as exc:  # noqa: BLE001
                    obs.swallowed(exc, "indeed.challenge.reload")
                self._wait_out_challenge(click_timeout_s=click_timeout_s)
                return

    def _is_challenge_active(self) -> bool:
        try:
            title = self.page.title()
            head = self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 400)")
        except Exception:  # noqa: BLE001 - navigating
            return True
        return bool(CHALLENGE_RX.search(f"{title}\n{head}"))

    def session_ok(self) -> bool:
        try:
            names = {c["name"] for c in self.page.context.cookies("https://www.indeed.com")}
        except Exception:  # noqa: BLE001
            return True
        return bool(names & {"SHOE", "PPID", "SOCK"})

    def await_session(self, where: str) -> bool:
        """Signed out of Indeed: wait for the operator to sign in (never types a password)."""
        from .unattended import beat

        if self.session_ok():
            return False
        print(f"[INDEED] Indeed oturumu yok ({where}); bu tarayıcıda Indeed'e giriş yapılması bekleniyor.")
        obs.event("indeed.session_lost", level="WARNING", where=where)
        while not self.session_ok():
            time.sleep(10)
            beat()
        print("[INDEED] oturum geri geldi; devam.")
        return True

    # -- cards ---------------------------------------------------------------
    def _scan_visible_cards(self) -> list[dict[str, Any]]:
        try:
            cards = self.page.evaluate(_CARDS_JS) or []
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed.cards")
            return []
        seen: set[str] = set()
        out = []
        for card in cards:
            jk = str(card.get("job_id") or "")
            if not re.fullmatch(r"[0-9a-f]{16}", jk) or _decoy_jk(jk) or jk in seen:
                continue
            seen.add(jk)
            out.append(card)
        return out

    def _load_results(self) -> list[dict[str, Any]]:
        self._goto(self.search_template_url)
        cards: list[dict[str, Any]] = []
        for _ in range(12):
            cards = self._scan_visible_cards()
            if cards:
                break
            self.page.wait_for_timeout(700)
        if not cards and self.lang_en and self.start == 0:
            self.lang_en = False
            self.search_template_url = self.search_url()
            print("[INDEED] lang=en bu sitede sonuç vermedi; dil filtresiz aranıyor (ilan dili tek tek okunur).")
            return self._load_results()
        for _ in range(4):  # lazy rows below the fold
            self.page.mouse.wheel(0, 2500)
            self.page.wait_for_timeout(500)
        return self._scan_visible_cards()

    @staticmethod
    def job_key(jk: str) -> str:
        return f"indeed_{jk}"

    def url_for_job(self, jk: str) -> str:
        return f"https://{EU_DOMAINS[self.country]}/viewjob?jk={jk}"

    def _with_country(self, location: str) -> str:
        label = self.search_location()
        location = " ".join(str(location or "").split())
        if label.casefold() in location.casefold():
            return location
        return f"{location}, {label}" if location else label

    def _location_is_skipped(self, location: str) -> bool:
        words = [str(w).casefold() for w in self.external_cfg.get("skip_locations", ["Greece", "Bulgaria"]) or []]
        low = str(location or "").casefold()
        return any(w and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low) for w in words)

    def _blocked_company(self, company: str) -> str:
        low = str(company or "").casefold()
        for word in self.external_cfg.get("skip_companies") or []:
            if str(word).strip() and str(word).casefold() in low:
                return str(word)
        return ""

    # -- one results page ----------------------------------------------------
    def scan_current_page(self) -> ScanStats:
        stats = ScanStats()
        print(f"\nINDEED TARAMA — {self.search_location()} / {self.keyword} / sayfa {self.current_page_number()}")
        self.await_session("arama")
        cards = self._load_results()
        self._last_card_count = len(cards)
        for card in cards:
            if stats.processed >= self.max_jobs:
                break
            jk = str(card["job_id"])
            key = self.job_key(jk)
            if key in self.processed_ids:
                continue
            self.processed_ids.add(key)
            title = str(card.get("title") or "")
            company = str(card.get("company") or "")
            location = self._with_country(str(card.get("location") or ""))
            job = ExternalJob(key, self.url_for_job(jk), title, company, location)
            if self.db.should_skip(key):
                row = self.db.get_job(key)
                print(f"[SKIP-ONCEKI] {row['status']} — {title}")
                continue

            def skip(status: str, note: str, label: str) -> None:
                self.db.upsert_job(job)
                self.db.set_status(key, status, note)
                stats.processed += 1
                print(f"[{label}] {note} — {title}")

            blocked = self._blocked_company(company)
            if blocked:
                skip("COMPANY_SKIPPED", f"Skipped company: {blocked}", "SKIP-COMPANY"); continue
            word = blocked_title_word(title, self.config)
            if word:
                skip("TITLE_SKIPPED", f"Skipped title word: {word}", "SKIP-TITLE"); continue
            if self._location_is_skipped(location):
                skip("LOCATION_SKIPPED", f"Skipped location: {location}", "SKIP-LOCATION"); continue
            local = title_language(title) or _title_demands_language(title)
            if local:
                skip("LANGUAGE_SKIPPED", f"Title language: {local}", "SKIP-LANGUAGE"); continue
            if card.get("applied"):
                skip("ALREADY_APPLIED", "Indeed card says applied", "SKIP"); stats.already_applied += 1; continue
            twin = self.db.submitted_twin(company, title, key)
            if twin:
                skip("ALREADY_APPLIED", f"Aynı şirket+başlık zaten gönderildi ({twin})", "SKIP-DUPLICATE")
                stats.already_applied += 1
                continue
            hook = self.between_jobs_hook
            if hook is not None:
                try:
                    hook()
                except Exception as exc:  # noqa: BLE001
                    if type(exc).__name__ in {"UnattendedStop", "KeyboardInterrupt"}:
                        raise
                    obs.swallowed(exc, "indeed.between_jobs_hook")
            self._process_card(job, jk, stats)
        return stats

    def _process_card(self, job: ExternalJob, jk: str, stats: ScanStats) -> None:
        key = job.linkedin_job_id
        self.db.upsert_job(job)
        self.db.set_status(key, "URL_RESOLVING")
        print("\n" + "#" * 72)
        print(f"[INDEED] {job.title}" + (f" — {job.company}" if job.company else "") + f" ({job.location})")
        try:
            self._goto(self.url_for_job(jk))
            detail: dict[str, Any] = {}
            for _ in range(16):
                detail = self.page.evaluate(_DETAIL_JS) or {}
                if (detail.get("indeed_apply") or detail.get("external_apply")) and len(detail.get("description") or "") > 200:
                    break
                self.page.wait_for_timeout(600)
            job.title = str(detail.get("title") or job.title).split("\n")[0].strip() or job.title
            job.company = str(detail.get("company") or job.company).split("\n")[0].strip() or job.company
            self.db.upsert_job(job)
            body = str(detail.get("body") or "")
            if EXPIRED_RX.search(body):
                self.db.set_status(key, "NO_APPLY", "Indeed: ilan süresi dolmuş")
                stats.processed += 1
                print("Sonuç: NO_APPLY — ilan süresi dolmuş"); return
            if APPLIED_RX.search(body):
                self.db.set_status(key, "ALREADY_APPLIED", "Indeed: daha önce başvurulmuş")
                stats.already_applied += 1; stats.processed += 1
                print("Sonuç: ALREADY_APPLIED"); return
            advert = str(detail.get("description") or "")
            language = (non_english(advert) if text_language(advert)[0] else "") or required_language(advert)
            if language:
                self.db.set_status(key, "LANGUAGE_SKIPPED", f"Advert language: {language}")
                stats.processed += 1
                print(f"Sonuç: LANGUAGE_SKIPPED — ilan dili {language}"); return
            off_field = off_field_advert(job.title, advert)
            if off_field:
                self.db.set_status(key, "TITLE_SKIPPED", off_field)
                stats.processed += 1
                print(f"Sonuç: TITLE_SKIPPED — {off_field}"); return
            self._capture_job_text(key)
            url = str(detail.get("indeed_apply") or "")
            ats = "indeed_apply"
            if not url and detail.get("external_apply"):
                url = self._resolve_applystart(str(detail["external_apply"]))
                ats = self.router.route(url).ats if url else ""
            if not url:
                self.db.set_status(key, "NO_APPLY", "Indeed: başvuru düğmesi yok / çözülemedi")
                stats.processed += 1
                print("Sonuç: NO_APPLY — başvuru adresi yok"); return
            job.external_url = job.final_url = url
            job.ats, job.route = ats, "local_pending"
            self.db.upsert_job(job)
            self.db.set_resolution(key, external_url=url, final_url=url, ats=ats, route="local_pending")
            self.db.set_status(key, "LOCAL_PENDING", "Indeed Apply resolved")
            print(f"Başvuru adresi ({ats}): {url[:160]}")
            stats.local_pending += 1; stats.processed += 1
            self._apply(key)
        except HotSkip:
            self.db.set_status(key, "LOCAL_SKIPPED", "user hot-skip (Ctrl+C)")
            stats.processed += 1
            print("[HOT-SKIP] Ctrl+C — mevcut ilan atlandı.")
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ in {"UnattendedStop", "KeyboardInterrupt"}:
                raise
            self.db.set_status(key, "FAILED", f"{type(exc).__name__}: {exc}")
            self.db.log_event("EXTERNAL_JOB_FAILED", str(exc), linkedin_job_id=key, level="ERROR")
            stats.failed += 1; stats.processed += 1
            print(f"Hata: {type(exc).__name__}: {exc}")

    def _apply(self, key: str) -> bool:
        if self.local_handler is None:
            print("Local ATS kapalı; LOCAL_PENDING bırakıldı.")
            return False
        earlier = self.db.submitted_elsewhere(key)
        if earlier:
            self.db.set_status(key, "SKIPPED", f"Already applied at this URL (job {earlier})")
            print(f"Aynı başvuru adresine daha önce gönderildi (ilan {earlier}); atlandı.")
            return False
        print("Local ATS -> başvuru hemen başlatılıyor...")
        try:
            return bool(self.local_handler(key))
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ in {"UnattendedStop", "KeyboardInterrupt", "HotSkip"}:
                raise
            self.db.set_status(key, "LOCAL_FAILED", f"Immediate local handler: {exc}")
            print(f"Immediate local hata: {type(exc).__name__}: {exc}")
            return False

    def _resolve_applystart(self, href: str) -> str:
        """Follow Indeed's applystart redirect to the employer's page (own tab, then closed)."""
        if href.startswith("/"):
            href = f"https://{EU_DOMAINS[self.country]}{href}"
        tab = self.page.context.new_page()
        try:
            try:
                tab.goto(href, wait_until="domcontentloaded", timeout=45_000)
            except Exception as exc:  # noqa: BLE001 - a redirect can abort the first load
                obs.swallowed(exc, "indeed.applystart.goto")
            for _ in range(30):
                host = (urlsplit(tab.url).hostname or "").casefold()
                if host and not host.endswith("indeed.com") and not tab.url.startswith("about:"):
                    tab.wait_for_timeout(1500)
                    return str(tab.url)
                tab.wait_for_timeout(700)
            obs.event("indeed.applystart_unresolved", level="WARNING", url=str(tab.url)[:200])
            return ""
        finally:
            try:
                tab.close()
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "indeed.applystart.close")

    def _capture_job_text(self, key: str) -> None:
        try:
            from app import job_corpus

            job_corpus.capture_from_page(self.page, key)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "indeed.capture_job_text")

    # -- paging ----------------------------------------------------------------
    def advance_to_next_results_page(self) -> bool:
        if getattr(self, "_last_card_count", 0) < 5 or self.current_page_number() >= self.max_pages:
            return False
        self.start += self.results_page_size
        self.search_template_url = self.search_url()
        return True

    def reset_to_first_results_page(self) -> None:
        self.start = 0
        self.lang_en = True
        self.search_template_url = self.search_url()
