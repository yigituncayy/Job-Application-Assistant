from __future__ import annotations

from app import applicant

import json
import re
import unicodedata
import signal
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from playwright.sync_api import BrowserContext, Locator, Page, TimeoutError as PlaywrightTimeoutError

from .answer_engine import (
    HOT_SKIP,
    AnswerEngine,
    HotSkip,
    JobContext,
    ManualIntervention,
    Question,
    SkipCurrentJob,
    StopAutomation,
    check_hot_skip,
    find_option,
    normalize_text,
)
from .database import Database, JobRecord
from .question_form import QuestionFormRunner
from .resume_selector import ResumeChoice, ResumeSelector
from . import obs


SEARCH_PREFIXES = (
    "https://www.linkedin.com/jobs/search/",
    "https://linkedin.com/jobs/search/",
    "http://www.linkedin.com/jobs/search/",
    "http://linkedin.com/jobs/search/",
    "https://www.linkedin.com/jobs/search-results/",
    "https://linkedin.com/jobs/search-results/",
)
EASY_APPLY_RE = re.compile(
    r"linkedin apply|easy apply|kolay başvuru|einfach bewerben|"
    r"candidature simplifiée|solicitud sencilla",
    re.I,
)

# 2026 LinkedIn UI: the onsite application button can be rendered simply as
# "Apply" with a LinkedIn icon while the filter chip is branded "LinkedIn Apply".
# Generic action words are only trusted when the onsite f_AL filter is active
# and the button is in the right-hand job detail action area.
GENERIC_LINKEDIN_APPLY_ACTION_RE = re.compile(
    r"^(?:apply|başvur|başvuru yap|bewerben|postuler|solicitar|"
    r"candidati|solliciteren)$",
    re.I,
)
OFFSITE_APPLY_RE = re.compile(
    r"company website|company site|external site|offsite|external apply|"
    r"şirket sites|unternehmenswebsite|site de l.?entreprise|sitio web de la empresa",
    re.I,
)
NEXT_RE = re.compile(r"^(next|continue|proceed|weiter|devam|sonraki|suivant|siguiente)$", re.I)
REVIEW_RE = re.compile(r"review|review application|incele|vérifier|revisar|überprüfen", re.I)
SUBMIT_RE = re.compile(
    r"submit application|send application|başvuruyu gönder|bewerbung absenden|envoyer la candidature|enviar solicitud",
    re.I,
)
#: LinkedIn stamps its own footer button with what that button DOES. Read
#: off live pages and every capture in data/debug: the attribute is there in
#: every language, whatever the button is labelled, and it is the ONLY thing
#: that separates a step from the end of an application.
#:
#: A CV-parsed "Work experience" / "Education" verification card carries the
#: next marker; the screen that walks to the summary carries review; only the
#: submit marker sends the application.
APPLY_BUTTON_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("submit", ("data-live-test-easy-apply-submit-button",)),
    ("review", ("data-live-test-easy-apply-review-button",)),
    (
        "next",
        (
            "data-easy-apply-next-button",
            "data-live-test-easy-apply-next-button",
        ),
    ),
)


_NEXT_LABEL_RE = re.compile(
    r"^(next|continue|weiter|suivant|avanti|siguiente|volgende|próximo|proximo|ileri|devam)$", re.I
)
_REVIEW_LABEL_RE = re.compile(
    r"^(review|review application|überprüfen|vérifier|rivedi|revisar|controleren|gözden geçir|incele)$", re.I
)
_SUBMIT_LABEL_RE = re.compile(
    r"^(submit|submit application|send application|bewerbung (absenden|senden)|absenden|envoyer( la candidature)?|"
    r"invia( candidatura)?|enviar( solicitud)?|verzenden|sollicitatie verzenden|başvuruyu gönder|gönder)$",
    re.I,
)


def _action_from_label(label: str) -> str:
    text = str(label or "").strip()
    if _SUBMIT_LABEL_RE.match(text):
        return "submit"
    if _REVIEW_LABEL_RE.match(text):
        return "review"
    if _NEXT_LABEL_RE.match(text):
        return "next"
    return ""


# The apply panel's bottom-right primary button, chosen in the page and marked
# with data-yaa-action-pick. Buttons INSIDE the panel are tried first with no
# lower edge: the 2026-09 <dialog> scrolls, so its Next sits below the panel's
# visible box and the geometric test ("inside the box") dropped it -- the run
# stopped with "Next butonu bulunamadı" on a filled contact step. Page-wide
# buttons inside the box stay the fallback for the old footer.
_ACTION_BUTTON_JS = r"""
root => {
    document.querySelectorAll('[data-yaa-action-pick]').forEach(n => n.removeAttribute('data-yaa-action-pick'));
    const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
    const excluded = /back|indietro|zurück|retour|atrás|geri|close|dismiss|cancel|chiudi|kapat|annulla|save|share|upload|download|carica|yükle|show\s*\d*\s*more\s*resumes?|more\s+resumes?|resume\s+options?|not interested|discard|remove|delete/i;
    const rb = root.getBoundingClientRect();
    const sel = 'button, [role="button"], input[type="submit"], input[type="button"]';
    const pick = (nodes, contained) => {
        let best = null, bestScore = -Infinity;
        for (const b of nodes) {
            if (b.disabled || b.getAttribute('aria-disabled') === 'true') continue;
            const s = getComputedStyle(b), r = b.getBoundingClientRect();
            if (s.visibility === 'hidden' || s.display === 'none' || !r.width || !r.height) continue;
            const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
            if (cx < rb.x || cx > rb.x + rb.width) continue;
            if (!contained && (cy < rb.y || cy > rb.y + rb.height + 12)) continue;
            if (cx < rb.x + rb.width * 0.52 || cy < rb.y + rb.height * 0.55) continue;
            const label = [clean(b.innerText), b.getAttribute('aria-label'), b.getAttribute('title'), b.value]
                .filter(Boolean).join(' ');
            if (excluded.test(label)) continue;
            if (r.width < 52 || r.height < 28) continue;
            let score = 0;
            const m = String(s.backgroundColor || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
            if (m) {
                const [red, green, blue] = m.slice(1).map(Number);
                if (blue > red + 35 && blue >= green + 20) score += 1200;
                else if (Math.max(red, green, blue) - Math.min(red, green, blue) > 45) score += 250;
            }
            if (/primary|artdeco-button--primary|submit/i.test(String(b.className || ''))) score += 900;
            score += (cx - rb.x) * 1.5 + (cy - rb.y) * 2.0;
            if (score > bestScore) { bestScore = score; best = b; }
        }
        return best;
    };
    const best = pick(root.querySelectorAll(sel), true) || pick(document.querySelectorAll(sel), false);
    if (!best) return false;
    best.setAttribute('data-yaa-action-pick', '1');
    return true;
}
"""

DONE_RE = re.compile(
    r"application submitted|application sent|your application was sent|başvurunuz gönderildi|bewerbung gesendet|candidature envoyée|solicitud enviada",
    re.I,
)

# True when a visible radio's own card names a document ("Zoe_CV.pdf").
# The card is the largest ancestor holding no other radio, so a Yes/No row
# never borrows a consent link's text; a file name inside a URL is not a CV.
_RESUME_CARD_JS = r"""
root => {
  const fileRx = /(^|[\s("'])[^\s\/\\()"']+\.(pdf|docx?)\b/i;
  // 2026-09: div[role=radio][aria-label="<file>.pdf"] wraps a 0px native
  // radio; counted twice, every card looked like a group and was skipped.
  const own = n => [...n.querySelectorAll('input[type="radio"], [role="radio"]')]
    .filter(r => !(r.matches('input') && r.parentElement?.closest('[role="radio"]')));
  const radios = own(root);
  const shown = n => {
    const r = n.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  for (const radio of radios) {
    let card = radio.closest('label') || radio;
    // 2026-12: the outermost card is a display:contents box (0x0) around a
    // visible one; the card is on screen when any of its boxes is.
    let drawn = shown(radio) || shown(card);
    for (let n = card.parentElement, depth = 0; n && depth < 8; n = n.parentElement, depth++) {
      if (own(n).length > 1) break;
      card = n;
      drawn = drawn || shown(n);
      if (n === root) break;
    }
    if (!drawn) continue;
    if (fileRx.test(String(card.innerText || card.textContent || ''))) return true;
    if (fileRx.test(String(radio.getAttribute('aria-label') || ''))) return true;
  }
  return false;
}
"""


def _request_hot_skip(_signum: int, _frame: Any) -> None:
    """SIGINT during a job: flag it; the Playwright thread raises HotSkip."""
    if HOT_SKIP.is_set():
        return
    HOT_SKIP.set()
    try:
        print("\n[HOT-SKIP] Ctrl+C alındı — mevcut ilan iptal ediliyor...", flush=True)
    except RuntimeError:  # the handler interrupted another stdout write
        pass


class LinkedInApplyBot:
    """Small, state-based Easy Apply runner.

    The bot never clicks a job card or its dismiss control. It keeps the original
    /jobs/search/ URL and selects each job by replacing only currentJobId. This
    guarantees that the browser remains on the search results page.
    """

    def __init__(
        self,
        page: Page,
        db: Database,
        answer_engine: AnswerEngine,
        config: dict[str, Any],
        project_root: Path,
    ) -> None:
        self.page = page
        self.context: BrowserContext = page.context
        self.db = db
        self.answer_engine = answer_engine
        self.config = config
        self.linkedin_cfg = config["linkedin"]
        self.resume_selector = ResumeSelector(config)
        self.project_root = project_root
        self.debug_dir = project_root / "data" / "debug"
        self.debug_dir.mkdir(parents=True, exist_ok=True)
        self.search_page: Page | None = None
        self.search_template_url = ""
        self.list_scroll_top = 0
        #: Read once from the search page; "" until then, None = unread.
        self._searched_location: str | None = None

        # Başvuru akışı 120 saniye ilerlemezse ilan kapatılıp atlanır.
        self.inactivity_timeout_seconds = int(
            self.linkedin_cfg.get(
                "inactivity_timeout_seconds",
                120,
            )
        )
        self._last_activity_at = time.monotonic()
        self._last_activity_label = "başlangıç"

        # LinkedIn sonuç sayfaları çoğunlukla 25 ilanlık start değeri kullanır.
        self.results_page_size = int(
            self.linkedin_cfg.get(
                "results_page_size",
                25,
            )
        )
        self.max_result_pages = int(
            self.linkedin_cfg.get(
                "max_result_pages",
                40,
            )
        )

    # ------------------------------------------------------------------
    # Startup and search-page locking
    # ------------------------------------------------------------------
    def open_start_page(self) -> None:
        start_url = str(self.linkedin_cfg.get("start_url", "https://www.linkedin.com/jobs/search/"))
        if not self.page.url or self.page.url == "about:blank" or "linkedin.com" not in self.page.url.casefold():
            self.page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)

    def wait_for_user_setup(self) -> None:
        print("\nLinkedIn tarayıcı penceresi açıldı.")
        print("1. Gerekirse hesabına giriş yap.")
        print("2. Jobs aramasını ve LinkedIn Apply filtresini ayarla.")
        print("3. Adresi https://www.linkedin.com/jobs/search/ ile başlayan sekmeyi açık bırak.")
        input("Hazır olduğunda ENTER'a bas: ")

        page = self._find_search_page()
        if page is None:
            raise RuntimeError("Açık LinkedIn /jobs/search/ sekmesi bulunamadı")
        self.search_page = page
        self.page = page
        self.page.set_default_timeout(10_000)
        self.page.bring_to_front()
        self.search_template_url = self._force_easy_apply_url(
            self._without_current_job(self.page.url)
        )
        self._ensure_easy_apply_filter()
        print("\nARAMA SAYFASI KİLİTLENDİ")
        print(f"URL: {self.search_template_url}")
        print("İlanlar soldan yukarıdan aşağı tek tek işlenecek; /jobs/view/ sayfasına geçilmeyecek.")

    #: A card often names only the city ("Marousi (Hybrid)"). Kept apart from
    #: the External engine's copy on purpose (engines are isolated).
    _SKIP_LOCATION_ALIASES = {
        "greece": ("greece", "greek", "yunanistan", "ellada", "athens", "athina", "attica",
                   "attiki", "marousi", "maroussi", "piraeus", "thessaloniki", "patras", "heraklion",
                   "iraklio", "iraklion", "larissa", "chalandri", "halandri", "kifisia", "glyfada",
                   "kallithea", "peristeri", "nea smyrni", "volos", "ioannina", "crete"),
        "bulgaria": ("bulgaria", "bulgarian", "bulgaristan", "sofia", "plovdiv", "varna",
                     "burgas", "ruse", "stara zagora"),
    }

    def _skipped_location(self, location: str) -> str:
        """The configured country this location falls in, or "" (linkedin.skip_locations)."""
        value = " ".join("".join(ch for ch in unicodedata.normalize("NFKD", str(location or "").casefold().replace("ı", "i")) if not unicodedata.combining(ch)).split())
        if not value:
            return ""
        configured = (self.config.get("linkedin", {}) or {}).get("skip_locations", ["Greece", "Bulgaria"])
        for item in configured or []:
            key = str(item or "").casefold().strip()
            for token in self._SKIP_LOCATION_ALIASES.get(key, (key,)):
                if token and re.search(rf"(?<![^\W\d_]){re.escape(token)}(?![^\W\d_])", value):
                    return str(location)
        return ""

    def _find_search_page(self) -> Page | None:
        candidates: list[Page] = []
        for page in self.context.pages:
            try:
                if not page.is_closed() and self._is_search_url(page.url):
                    candidates.append(page)
            except Exception:  # noqa: BLE001
                continue
        if not candidates:
            return None
        # Prefer the currently visible/focused page; otherwise the latest tab.
        for page in reversed(candidates):
            try:
                if page.evaluate("() => document.visibilityState === 'visible' && document.hasFocus()"):
                    return page
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_find_search_page")
        return candidates[-1]

    @staticmethod
    def _is_search_url(url: str) -> bool:
        value = str(url or "").casefold()
        return any(value.startswith(prefix) for prefix in SEARCH_PREFIXES)

    @staticmethod
    def _without_current_job(url: str) -> str:
        parts = urlsplit(str(url))
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.casefold() != "currentjobid"]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), parts.fragment))

    @staticmethod
    def _force_easy_apply_url(url: str) -> str:
        """URL üzerinden LinkedIn Apply (f_AL) filtresini daima açık tutar."""
        parts = urlsplit(str(url))
        query = [
            (key, value)
            for key, value in parse_qsl(
                parts.query,
                keep_blank_values=True,
            )
            if key.casefold() != "f_al"
        ]
        query.append(("f_AL", "true"))
        return urlunsplit(
            (
                parts.scheme,
                parts.netloc,
                parts.path,
                urlencode(query, doseq=True),
                parts.fragment,
            )
        )

    def _url_for_job(self, job_id: str) -> str:
        base_url = self._force_easy_apply_url(
            self.search_template_url
        )
        parts = urlsplit(base_url)
        query = [
            (key, value)
            for key, value in parse_qsl(
                parts.query,
                keep_blank_values=True,
            )
            if key.casefold() != "currentjobid"
        ]
        query.append(("currentJobId", job_id))
        return urlunsplit(
            (
                parts.scheme,
                parts.netloc,
                parts.path,
                urlencode(query, doseq=True),
                parts.fragment,
            )
        )

    # ------------------------------------------------------------------
    # One-by-one left-list processing
    # ------------------------------------------------------------------
    def run(self) -> None:
        if self.search_page is None:
            raise RuntimeError("Arama sayfası seçilmedi")

        max_jobs = int(self.linkedin_cfg.get("max_jobs_per_run", 100))

        # Her program çalıştırmasında sıfırdan yeni bir oturum listesi kullanılır.
        # Eski DB durumları yalnızca kayıt amaçlıdır; ilan sırasını belirlemez.
        processed_ids: set[str] = set()
        completed = 0
        empty_rounds = 0

        self._prepare_fresh_run_from_current_screen()

        print("\nBASİT AKIŞ BAŞLADI")
        print("Bu çalıştırmada ekranda görünen en üst ilandan başlanacak.")
        print("Eski başvuru/job kayıtları ilan sırasını etkilemeyecek.")

        while completed < max_jobs:
            self._ensure_search_page()
            cards = self._scan_visible_cards()
            candidate: dict[str, Any] | None = None

            # Yalnızca bu çalıştırma sırasında işlenenleri atla.
            # Veritabanındaki eski SUBMITTED/SKIPPED durumlarına bakma.
            for card in cards:
                job_id = str(card.get("job_id") or "")
                if not job_id or job_id in processed_ids:
                    continue

                if bool(card.get("applied")):
                    processed_ids.add(job_id)

                    record = JobRecord(
                        job_id=job_id,
                        url=self._url_for_job(job_id),
                        title=str(card.get("title") or "Pozisyon"),
                        company=str(card.get("company") or ""),
                        location=str(card.get("location") or ""),
                        queue_position=completed + 1,
                    )
                    self.db.upsert_jobs([record])
                    self.db.set_job_status(
                        job_id,
                        "ALREADY_APPLIED",
                        "İlan kartında Applied etiketi görüldü",
                    )
                    print(
                        f"Atlandı — daha önce başvurulmuş: "
                        f"{card.get('title') or job_id}"
                    )
                    continue

                candidate = card
                break

            if candidate is None:
                state = self._scroll_list_once()
                if state.get("moved"):
                    empty_rounds = 0
                    self.page.wait_for_timeout(350)
                    continue
                empty_rounds += 1
                if state.get("at_bottom") or empty_rounds >= 3:
                    if self._go_to_next_results_page(
                        processed_ids
                    ):
                        empty_rounds = 0
                        continue

                    print(
                        "Sonuç sayfalarının sonuna gelindi."
                    )
                    break
                self.page.wait_for_timeout(500)
                continue

            empty_rounds = 0
            job_id = str(candidate["job_id"])
            processed_ids.add(job_id)
            title = str(candidate.get("title") or "Pozisyon")
            company = str(candidate.get("company") or "")
            location = str(candidate.get("location") or "")
            # Every record from here until the next iteration carries this
            # job_id, so `tools/logs.py job <id>` can replay one application
            # end to end without the caller threading the id through.
            obs.clear_current("step", "field")
            obs.set_current(job_id=job_id, ats="linkedin_easy_apply")
            job_started_at = time.time()
            obs.event(
                "job.start",
                title=title,
                company=company,
                location=location,
                queue_position=completed + 1,
                url=self._url_for_job(job_id),
            )
            print("\n" + "#" * 72)
            print(f"İlan: {title}" + (f" — {company}" if company else ""))

            record = JobRecord(
                job_id=job_id,
                url=self._url_for_job(job_id),
                title=title,
                company=company,
                location=location,
                queue_position=completed + 1,
            )
            self.db.upsert_jobs([record])
            self.db.set_job_status(job_id, "IN_PROGRESS")

            try:
                with self._hot_skip_scope():
                    self._select_job_without_click(job_id)
                    metadata = self._read_selected_job_metadata(candidate)
                    # THE COUNTRIES THE APPLICANT DOES NOT APPLY TO. Only the
                    # External engine read skip_locations; this engine kept
                    # applying to Athens (Helix2, 2026-10-07).
                    skipped_at = self._skipped_location(
                        str(metadata.get("location") or location)
                    )
                    if skipped_at:
                        raise SkipCurrentJob(f"Skipped location: {skipped_at}")
                    self.db.update_job_metadata(job_id, **metadata)
                    job = JobContext(
                        job_id=job_id,
                        title=metadata.get("title") or title,
                        company=metadata.get("company") or company,
                        location=metadata.get("location") or location,
                        search_location=self._search_location(),
                    )
                    # CV kararı başvuru açılmadan verilmez. Akış önce Contact,
                    # sonra Resume ekranına geçer; CV yalnızca Resume adımında seçilir.
                    status = self._complete_easy_apply(job)
                self.db.set_job_status(job_id, status)
                completed += 1
                obs.event(
                    "job.end",
                    outcome=status,
                    duration_s=round(time.time() - job_started_at, 1),
                    completed=completed,
                )
                print(f"Sonuç: {status}")

                if status == "SUBMITTED":
                    self._finish_post_apply(job_id)
                else:
                    self._close_apply_surface_if_open()
            except SkipCurrentJob as exc:
                self.db.set_job_status(job_id, "SKIPPED", str(exc))
                completed += 1
                obs.event(
                    "job.end",
                    outcome="SKIPPED",
                    reason=str(exc),
                    duration_s=round(time.time() - job_started_at, 1),
                    completed=completed,
                )
                print(f"İlan atlandı: {exc}")
                self._close_apply_surface_if_open()
            except HotSkip:
                self.db.set_job_status(job_id, "SKIPPED", "user hot-skip (Ctrl+C)")
                completed += 1
                obs.event(
                    "job.end",
                    outcome="SKIPPED",
                    reason="hot_skip",
                    duration_s=round(time.time() - job_started_at, 1),
                    completed=completed,
                )
                print("[HOT-SKIP] Ctrl+C — mevcut ilan atlandı, sıradaki ilana geçiliyor.")
                self._close_apply_surface_if_open()
            except ManualIntervention as exc:
                self.db.set_job_status(job_id, "NEEDS_REVIEW", str(exc))
                # The single most useful record in the file: the bot stopped
                # and is waiting for a human. The message carries the debug
                # bundle path written by _save_debug.
                obs.event(
                    "job.manual_intervention",
                    level="WARNING",
                    reason=str(exc),
                    duration_s=round(time.time() - job_started_at, 1),
                )
                print(f"Manuel müdahale gerekiyor: {exc}")
                print(
                    "s=gönderildi, k=atla, d=dur, "
                    "ENTER=sonraki ilana geç"
                )
                choice = self._timed_console_choice(
                    "Seçim: ",
                    timeout_seconds=self.inactivity_timeout_seconds,
                )

                if choice is None:
                    self.db.set_job_status(
                        job_id,
                        "SKIPPED",
                        "120 saniye işlem yapılmadı",
                    )
                    completed += 1
                    print(
                        "120 saniye işlem yapılmadı; "
                        "başvuru kapatılıp sonraki ilana geçiliyor."
                    )
                    self._close_apply_surface_if_open()
                elif choice == "s":
                    self.db.set_job_status(
                        job_id,
                        "SUBMITTED",
                    )
                    completed += 1
                    self._finish_post_apply(job_id)
                elif choice == "k":
                    self.db.set_job_status(
                        job_id,
                        "SKIPPED",
                        "Manuel atlandı",
                    )
                    completed += 1
                    self._close_apply_surface_if_open()
                elif choice == "d":
                    break
                else:
                    self._close_apply_surface_if_open()
                obs.event("job.end", outcome="MANUAL", choice=choice or "timeout")
            except StopAutomation as exc:
                self.db.set_job_status(job_id, "NEEDS_REVIEW", str(exc))
                obs.event("job.end", outcome="STOPPED", level="WARNING", reason=str(exc))
                print(f"Otomasyon durduruldu: {exc}")
                break
            except Exception as exc:  # noqa: BLE001
                bundle = self._save_debug(job_id, "unhandled")
                message = f"{type(exc).__name__}: {exc}; debug={bundle}"
                self.db.set_job_status(job_id, "FAILED", message)
                self.db.log_event("JOB_ERROR", message, job_id=job_id, level="ERROR")
                obs.error(
                    "job.failed",
                    exc=exc,
                    debug_bundle=str(bundle),
                    duration_s=round(time.time() - job_started_at, 1),
                )
                print(f"Hata: {message}")
                self._close_apply_surface_if_open()

            self._ensure_search_page()
            self.page.wait_for_timeout(250)

    def _prepare_fresh_run_from_current_screen(self) -> None:
        """Yeni çalıştırmayı mevcut ekrandaki ilk görünür ilandan başlat."""

        self._ensure_search_page()

        # Kullanıcının o anda açık tuttuğu filtreli Search URL'sini yeni temel URL
        # olarak al. Eski currentJobId seçimini temel URL'ye taşımıyoruz.
        current_url = str(self.page.url)
        if self._is_search_url(current_url) and "/post-apply/" not in current_url.casefold():
            self.search_template_url = self._force_easy_apply_url(
                self._without_current_job(current_url)
            )

        # Liste kökünü yeniden bul ve yalnızca mevcut ekranın scroll konumunu al.
        # Önceki çalıştırmadan self.list_scroll_top değeri kullanılmaz.
        self.list_scroll_top = 0
        self._scan_visible_cards()

        try:
            current_scroll = self.page.evaluate(
                """() => Number(
                    document.querySelector(
                        '[data-yaa-list-root="active"]'
                    )?.scrollTop || 0
                )"""
            )
            self.list_scroll_top = int(current_scroll or 0)
        except Exception:  # noqa: BLE001
            self.list_scroll_top = 0

        # currentJobId ile seçili eski detay sağ tarafta kalabilir; bu yalnızca
        # görüntüdür. İlk gerçek işlem soldaki ilk görünür kartın job_id'siyle yapılır.
        print(
            f"Yeni oturum başlangıcı: soldaki mevcut listenin en üstü "
            f"(scroll={self.list_scroll_top})"
        )

    def _ensure_search_page(self) -> None:
        if (
            self.search_page is None
            or self.search_page.is_closed()
        ):
            raise RuntimeError(
                "Kilitlenen Jobs Search sekmesi kapatıldı"
            )

        self.page = self.search_page
        self.page.bring_to_front()

        if (
            not self._is_search_url(self.page.url)
            or "/post-apply/" in self.page.url.casefold()
        ):
            self.page.goto(
                self.search_template_url,
                wait_until="domcontentloaded",
                timeout=45_000,
            )
            self.page.wait_for_timeout(800)

        self._ensure_easy_apply_filter()

    def _ensure_easy_apply_filter(self) -> None:
        """LinkedIn Apply filtresi kapanmışsa URL üzerinden tekrar açar."""
        current_url = str(self.page.url)
        if not self._is_search_url(current_url):
            return

        query = {
            key.casefold(): value.casefold()
            for key, value in parse_qsl(
                urlsplit(current_url).query,
                keep_blank_values=True,
            )
        }
        if query.get("f_al") == "true":
            self.search_template_url = (
                self._force_easy_apply_url(
                    self._without_current_job(
                        current_url
                    )
                )
            )
            return

        filtered_url = self._force_easy_apply_url(
            current_url
        )
        print(
            "LinkedIn Apply filtresi kapalıydı; "
            "URL üzerinden tekrar açılıyor."
        )
        self.page.goto(
            filtered_url,
            wait_until="domcontentloaded",
            timeout=45_000,
        )
        self.page.wait_for_timeout(700)
        self.search_template_url = (
            self._force_easy_apply_url(
                self._without_current_job(
                    self.page.url
                )
            )
        )

    def _scan_visible_cards(self) -> list[dict[str, Any]]:
        result = self.page.evaluate(
            r"""
            () => {
                const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                const visible = el => {
                    if (!el) return false;
                    const s = getComputedStyle(el), r = el.getBoundingClientRect();
                    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 20 && r.height > 8
                        && r.left < innerWidth * .56 && r.top > 125 && r.bottom > 145 && r.top < innerHeight - 5;
                };
                const idFrom = value => {
                    const text = String(value || '');
                    for (const rx of [/\/jobs\/view\/(\d+)/i, /[?&](?:currentJobId|jobId)=(\d+)/i, /jobPosting:(\d+)/i, /job-card-component-ref-(\d+)/i]) {
                        const m = text.match(rx); if (m) return m[1];
                    }
                    return '';
                };
                document.querySelectorAll('[data-yaa-list-root]').forEach(el => el.removeAttribute('data-yaa-list-root'));
                // 2026-09 /jobs/search-results/: kart link tasimaz; kart kendisi
                // [role=button][componentkey=job-card-component-ref-<id>].
                const cardKey = '[role="button"][componentkey^="job-card-component-ref-"]';
                const links = [...document.querySelectorAll(document.querySelector(cardKey) ? cardKey : 'a[href*="/jobs/view/"],a[href*="currentJobId="],a[href*="jobId="]')]
                    .filter(a => visible(a) && clean(a.innerText).length >= 3 && (a.matches(cardKey) || clean(a.innerText).length < 180));
                const seen = new Set(), rows = [];
                for (const a of links) {
                    const href = a.getAttribute('href') || a.getAttribute('componentkey') || '';
                    let card = a.closest('[componentkey^="job-card-component-ref-"],li,[role="listitem"],article,.job-card-container,[data-job-id],[data-occludable-job-id]');
                    if (!card) {
                        let node = a.parentElement;
                        for (let i=0; node && i<8; i++, node=node.parentElement) {
                            const r=node.getBoundingClientRect();
                            if (r.left < innerWidth*.56 && r.width>280 && r.height>65 && r.height<330) { card=node; break; }
                        }
                    }
                    if (!card || !visible(card)) continue;
                    const cardRect = card.getBoundingClientRect();
                    if (cardRect.width < 280 || cardRect.height < 60 || cardRect.left > innerWidth*.56) continue;
                    const values = [href, card.getAttribute('data-job-id'), card.getAttribute('data-occludable-job-id'), card.getAttribute('data-entity-urn')];
                    let id=''; for (const value of values) { id=idFrom(value); if(id) break; }
                    if (!id || seen.has(id)) continue;
                    seen.add(id);
                    const lines = String(card.innerText || '').split(/\n+/).map(clean).filter(Boolean);
                    const rawAnchor = clean(a.innerText);
                    const titleNode = a.matches(cardKey) ? a.querySelector('p > span[aria-hidden="true"]') : a.querySelector('[aria-hidden="true"]');
                    const visualTitle = clean(titleNode?.innerText || lines[0] || rawAnchor);
                    const title = visualTitle.replace(/\s+with verification.*$/i, '').replace(/\s*\(verified job\)\s*$/i, '').trim() || visualTitle;
                    const ignore = /linkedin apply|easy apply|viewed|applied|actively reviewing|promoted|save|dismiss|not interested|applicant|company review time|^apply$|^bewerben$|^postuler$|^solicitar$/i;
                    const salary = /(?:€|£|\$)|\b(?:per annum|per year|\/yr|salary)\b/i;
                    const titleNorm = title.toLowerCase();
                    const meta = lines.filter(x => {
                        const n=x.toLowerCase();
                        if(n.length<2||ignore.test(x)||salary.test(x)||/^(?:posted\s+)?\d+\s+(day|week|month|hour|minute)s?\s+ago/i.test(x)) return false;
                        if(n===titleNorm||n.includes('with verification')||titleNorm.includes(n)||n.startsWith(titleNorm)) return false;
                        return true;
                    });
                    const locationRx = /\((?:remote|hybrid|on[- ]?site)\)|,|\b(?:ireland|germany|italy|belgium|netherlands|united kingdom|france|spain|poland|czechia|austria|switzerland|denmark|sweden|norway|finland|portugal|romania|hungary|luxembourg|united states|usa|canada)\b/i;
                    const location = meta.find(x => locationRx.test(x)) || meta[1] || '';
                    const company = meta.find(x => x !== location) || '';

                    const appliedRx = /(?:^|\b)(?:applied|başvuruldu|başvurdun|application submitted|you applied|bewerbung gesendet|candidature envoyée|candidature envoyee|solicitud enviada|candidatura inviata|sollicitatie verzonden|gesolliciteerd|postulé|postule)(?:\b|$)/i;
                    const applied = lines.some(line => appliedRx.test(line));

                    rows.push({
                        job_id:id,
                        title,
                        company,
                        location,
                        applied,
                        top:cardRect.top
                    });
                }
                rows.sort((a,b)=>a.top-b.top);
                const firstLink = links[0];
                const firstCard = firstLink?.closest('[componentkey^="job-card-component-ref-"],li,[role="listitem"],article,.job-card-container,[data-job-id],[data-occludable-job-id]');
                for (let node=firstCard?.parentElement; node && node!==document.body; node=node.parentElement) {
                    const s=getComputedStyle(node), r=node.getBoundingClientRect();
                    if (node.scrollHeight > node.clientHeight+40 && /auto|scroll|overlay/.test(s.overflowY)
                        && r.left < innerWidth*.56 && r.width>280 && r.height>300) {
                        node.setAttribute('data-yaa-list-root','active'); break;
                    }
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
                const root=document.querySelector('[data-yaa-list-root="active"]');
                if (!root) return {moved:false,at_bottom:false};
                const before=root.scrollTop;
                root.scrollTop=Math.min(root.scrollTop+Math.max(320,root.clientHeight*.72),root.scrollHeight);
                const after=root.scrollTop;
                return {moved:after>before+2,at_bottom:after+root.clientHeight>=root.scrollHeight-8,scroll_top:after};
            }
            """
        )
        state = dict(value or {})
        self.list_scroll_top = int(state.get("scroll_top") or self.list_scroll_top)
        return state

    def _go_to_next_results_page(
        self,
        processed_ids: set[str],
    ) -> bool:
        """İlk sonuç sayfası bitince start=25, 50... ile devam eder."""
        self._ensure_easy_apply_filter()

        parts = urlsplit(
            self.search_template_url
        )
        query_items = parse_qsl(
            parts.query,
            keep_blank_values=True,
        )

        current_start = 0
        base_query: list[tuple[str, str]] = []

        for key, value in query_items:
            lowered = key.casefold()
            if lowered == "start":
                try:
                    current_start = int(value)
                except ValueError:
                    current_start = 0
                continue
            if lowered == "currentjobid":
                continue
            base_query.append((key, value))

        current_page = (
            current_start // max(1, self.results_page_size)
        ) + 1
        next_page = current_page + 1

        if next_page > self.max_result_pages:
            print(
                "Ayarlanan maksimum sonuç sayfasına ulaşıldı: "
                f"{self.max_result_pages}"
            )
            return False

        next_start = (
            current_start
            + max(1, self.results_page_size)
        )
        base_query.append(
            ("start", str(next_start))
        )

        next_url = self._force_easy_apply_url(
            urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    parts.path,
                    urlencode(
                        base_query,
                        doseq=True,
                    ),
                    parts.fragment,
                )
            )
        )

        print(
            f"Sonuç sayfası {current_page} tamamlandı; "
            f"{next_page}. sayfaya geçiliyor..."
        )

        try:
            self.page.goto(
                next_url,
                wait_until="domcontentloaded",
                timeout=45_000,
            )
            self.page.wait_for_timeout(900)
        except Exception as exc:  # noqa: BLE001
            print(
                f"Sonraki sonuç sayfası açılamadı: {exc}"
            )
            return False

        self.search_template_url = (
            self._force_easy_apply_url(
                self._without_current_job(
                    self.page.url
                )
            )
        )
        self.list_scroll_top = 0

        cards: list[dict[str, Any]] = []
        deadline = time.monotonic() + 8

        while time.monotonic() < deadline:
            cards = self._scan_visible_cards()
            if cards:
                break
            self.page.wait_for_timeout(250)

        if not cards:
            return False

        new_ids = {
            str(card.get("job_id") or "")
            for card in cards
            if str(card.get("job_id") or "")
        }
        if new_ids and new_ids.issubset(
            processed_ids
        ):
            print(
                "Sonraki sayfada yeni ilan bulunamadı."
            )
            return False

        print(
            f"{next_page}. sonuç sayfası açıldı."
        )
        return True

    def _left_search_page(self) -> bool:
        """True when the tab is no longer on the locked search results.

        Every submit used to reload the search URL twice (success screen, then
        post-apply) and the next job a third time; the 2026-09 UI keeps the
        tab on /jobs/search-results/?currentJobId=... and closes the success
        dialog in place, so a reload only costs seconds.
        """
        url = str(self.page.url or "")
        return not self._is_search_url(url) or "/post-apply/" in url.casefold()

    def _click_job_card(self, job_id: str) -> bool:
        """Select a job by its card in the 2026-09 list; False = not possible.

        The new card is a [role=button] with no link: clicking it only swaps
        the detail pane, ~1s, where reloading the search URL took 5-7s and
        lost the list scroll. The old UI's cards are links to /jobs/view/ and
        keep the URL route.
        """
        card = self.page.locator(
            f'[role="button"][componentkey="job-card-component-ref-{job_id}"]'
        ).first
        try:
            if not card.count():
                return False
            card.scroll_into_view_if_needed(timeout=2_000)
            try:
                card.click(timeout=1_500)
            except Exception as _obs_exc:  # noqa: BLE001
                # Something still covers the list (a closing success
                # dialog); the card's own click handler does not care.
                obs.swallowed(_obs_exc, "_click_job_card")
                card.evaluate("el => el.click()")
        except Exception as _obs_exc:  # noqa: BLE001 - the URL route still works
            obs.swallowed(_obs_exc, "_click_job_card")
            return False
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if self._job_detail_drawn(job_id):
                return True
            self.page.wait_for_timeout(150)
        return False

    def _select_job_without_click(self, job_id: str) -> None:
        # Preserve the left-list position, then load the same search URL with a
        # different currentJobId. No title/card/X control is clicked.
        try:
            current = self.page.evaluate(
                "() => Number(document.querySelector('[data-yaa-list-root=\"active\"]')?.scrollTop || 0)"
            )
            self.list_scroll_top = int(current or self.list_scroll_top)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_select_job_without_click")

        if self._is_search_url(self.page.url) and self._click_job_card(job_id):
            self._wait_for_job_detail(job_id)
            return

        target = self._url_for_job(job_id)
        self.page.goto(target, wait_until="domcontentloaded", timeout=45_000)
        self.page.wait_for_timeout(700)
        if not self._is_search_url(self.page.url):
            # LinkedIn should not redirect this URL, but recover immediately if it does.
            self.page.goto(target, wait_until="domcontentloaded", timeout=45_000)
        if not self._is_search_url(self.page.url):
            raise RuntimeError(f"İlan seçimi Jobs Search sayfasında kalmadı: {self.page.url}")

        # Re-mark list and restore its prior scroll position.
        self._scan_visible_cards()
        if self.list_scroll_top:
            try:
                self.page.evaluate(
                    "value => { const root=document.querySelector('[data-yaa-list-root=\"active\"]'); if(root) root.scrollTop=value; }",
                    self.list_scroll_top,
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_select_job_without_click")
        self._wait_for_job_detail(job_id)

    def _job_detail_drawn(self, job_id: str) -> bool:
        """The /jobs/search-results/ UI puts currentJobId in the URL at once
        and draws the panel ~1s later; there the panel's own JobDetails_*_<id>
        components are the readiness marker, the URL is not."""
        try:
            return bool(self.page.evaluate(
                r"""jobId => {
                    if (!location.pathname.startsWith('/jobs/search-results')
                        && !document.querySelector('[componentkey^="job-card-component-ref-"]'))
                        return new RegExp('[?&]currentJobId=' + jobId + '(?:&|$)').test(location.href);
                    return [...document.querySelectorAll('[componentkey^="JobDetails"]')]
                        .some(el => el.getAttribute('componentkey').endsWith('_' + jobId));
                }""",
                str(job_id),
            ))
        except Exception:
            return f"currentJobId={job_id}" in self.page.url

    def _wait_for_job_detail(self, job_id: str) -> None:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self._job_detail_drawn(job_id) or self._find_easy_apply_button() is not None:
                self._capture_job_text(job_id)
                return
            self.page.wait_for_timeout(250)
        # The pane is often rendered even when neither readiness marker showed
        # up in time; the advert text is what matters here, so try anyway.
        self._capture_job_text(job_id)

    def _search_location(self) -> str:
        """The location the applicant searched for, e.g. "Canada".

        A North American card carries a province and no country
        ("Montreal, QC (On-site)"), and "Canada (Remote)" only sometimes.
        The search itself always names the country - in the URL when
        LinkedIn kept the text, in the location box when the URL carries
        only a geoId. Read once per run; the search does not change
        underneath a queue.
        """
        if self._searched_location is not None:
            return self._searched_location
        found = ""
        try:
            from urllib.parse import parse_qs, unquote, urlparse

            query = parse_qs(urlparse(str(self.page.url)).query)
            for key in ("location", "geoName", "locationFallback"):
                value = (query.get(key) or [""])[0]
                if value:
                    found = unquote(value).replace("+", " ").strip()
                    break
            if not found:
                box = self.page.locator(
                    'input[aria-label*="location" i],'
                    'input[id*="location" i],'
                    'input[name*="location" i]'
                ).first
                if box.count():
                    found = str(box.input_value() or "").strip()
        except Exception as exc:  # noqa: BLE001 - the card still decides
            obs.swallowed(exc, "_search_location")
            found = ""
        self._searched_location = found
        if found:
            obs.event("search.location", location=found)
        return found

    def _job_description(self, job_id: str) -> str:
        """Advert text captured when the detail pane opened, or ""."""
        try:
            from app import job_corpus

            return job_corpus.description_for(job_id)
        except Exception:  # noqa: BLE001
            return ""

    def _capture_job_text(self, job_id: str) -> None:
        """Store the advert body for the skills-gap report. Never raises."""
        try:
            from app import job_corpus

            total = job_corpus.capture_from_page(self.page, job_id)
            if not total:
                return
            report = job_corpus.maybe_refresh(total)
            if report is not None:
                print(f"      [TEKNOLOJİ] analiz güncellendi ({total} ilan): {report}")
        except Exception as _obs_exc:  # noqa: BLE001 - analysis must never block applying
            obs.swallowed(_obs_exc, "_capture_job_text")

    @contextmanager
    def _hot_skip_scope(self):
        """Ctrl+C drops the current job instead of stopping the program.

        Playwright's sync API runs on greenlets; an exception raised from a
        signal handler can land inside its event loop. The handler only sets
        HOT_SKIP; ``check_hot_skip()`` raises at the bot's own poll points
        (activity marks, root waits, the answer prompt). Outside a job the
        previous handler is back, so Ctrl+C between jobs still stops the run.
        """
        HOT_SKIP.clear()
        installed = threading.current_thread() is threading.main_thread()
        previous = signal.signal(signal.SIGINT, _request_hot_skip) if installed else None
        try:
            yield
        except KeyboardInterrupt:
            # A console prompt in raw mode reads Ctrl+C as a character.
            raise HotSkip() from None
        finally:
            if installed:
                signal.signal(
                    signal.SIGINT,
                    previous if previous is not None else signal.default_int_handler,
                )
            HOT_SKIP.clear()

    def _mark_activity(
        self,
        label: str,
    ) -> None:
        check_hot_skip()
        self._last_activity_at = time.monotonic()
        self._last_activity_label = label

    def _check_inactivity_timeout(
        self,
    ) -> None:
        check_hot_skip()
        elapsed = (
            time.monotonic()
            - self._last_activity_at
        )
        if elapsed < self.inactivity_timeout_seconds:
            return

        raise SkipCurrentJob(
            f"{self.inactivity_timeout_seconds} saniye "
            "başvuru ilerlemesi olmadı "
            f"(son işlem: {self._last_activity_label})"
        )

    @staticmethod
    def _timed_console_choice(
        prompt: str,
        timeout_seconds: int,
    ) -> str | None:
        """Windows terminalinde cevabı süreli bekler."""
        print(prompt, end="", flush=True)
        deadline = (
            time.monotonic()
            + max(1, timeout_seconds)
        )

        if sys.platform.startswith("win"):
            try:
                import msvcrt
            except ImportError:
                msvcrt = None

            if msvcrt is not None:
                chars: list[str] = []

                while time.monotonic() < deadline:
                    if not msvcrt.kbhit():
                        time.sleep(0.05)
                        continue

                    char = msvcrt.getwch()

                    if char in ("\x00", "\xe0"):
                        if msvcrt.kbhit():
                            msvcrt.getwch()
                        continue

                    if char in ("\r", "\n"):
                        print()
                        return "".join(
                            chars
                        ).strip().casefold()

                    if char == "\b":
                        if chars:
                            chars.pop()
                            print(
                                "\b \b",
                                end="",
                                flush=True,
                            )
                        continue

                    if char.isprintable():
                        chars.append(char)
                        print(
                            char,
                            end="",
                            flush=True,
                        )

                print()
                return None

        try:
            import select

            ready, _, _ = select.select(
                [sys.stdin],
                [],
                [],
                max(1, timeout_seconds),
            )
            if not ready:
                print()
                return None

            return (
                sys.stdin.readline()
                .strip()
                .casefold()
            )
        except Exception:
            return input().strip().casefold()

    # ------------------------------------------------------------------
    # Easy Apply state machine
    # ------------------------------------------------------------------
    def _complete_easy_apply(self, job: JobContext) -> str:
        self._mark_activity(
            "başvuru akışı başladı"
        )

        if self._already_applied():
            obs.event("apply.skipped", reason="already_applied")
            return "ALREADY_APPLIED"
        button = self._find_easy_apply_button()
        if button is None:
            obs.event("apply.skipped", reason="no_easy_apply_button")
            return "NOT_EASY_APPLY"
        obs.event("apply.open", title=job.title, company=job.company)
        self._click(button, "LinkedIn Apply")
        self._mark_activity(
            "LinkedIn Apply açıldı"
        )
        root = self._wait_for_apply_root(timeout=6)
        if root is None and self._pass_safety_reminder():
            root = self._wait_for_apply_root(timeout=8)
        if root is None:
            # The click can land while the pane is still hydrating and do
            # nothing (CARMA, 2026-09-25: no dialog after 12s, button idle).
            button = self._find_easy_apply_button()
            if button is not None:
                self._click(button, "LinkedIn Apply (tekrar)")
                root = self._wait_for_apply_root(timeout=8)
        if root is None:
            bundle = self._save_debug(job.job_id, "apply_root_missing")
            obs.error("apply.root_missing", stage="open", debug_bundle=str(bundle))
            raise RuntimeError(f"Easy Apply penceresi bulunamadı. Debug: {bundle}")

        last_stage_fingerprint = ""

        for step_no in range(1, 15):
            self._check_inactivity_timeout()
            self._stop_on_security_page()
            if self._submission_success():
                return "SUBMITTED"
            root = self._wait_for_apply_root(timeout=6)
            if root is None:
                if self._submission_success() or self._already_applied():
                    return "SUBMITTED"
                raise ManualIntervention(
                    f"Easy Apply penceresi adım değişiminde bulunamadı. Debug: {self._save_debug(job.job_id, f'step_{step_no}_root_missing')}"
                )
            stage = self._detect_stage(root)
            progress = self._progress(root)
            fingerprint = self._root_fingerprint(root)

            if (
                fingerprint
                and fingerprint
                != last_stage_fingerprint
            ):
                last_stage_fingerprint = fingerprint
                self._mark_activity(
                    f"{stage} ekranı %{progress}"
                )

            obs.set_current(step=step_no)
            obs.event(
                "apply.step",
                stage=stage,
                progress=progress,
                fingerprint=fingerprint,
            )
            print(
                f"  Adım {step_no}: "
                f"{stage} (%{progress})"
            )

            # Bazı LinkedIn/Workable başvuruları ilk ekranda Contact + CV +
            # Follow + Submit alanlarını tek bir uzun panelde gösteriyor.
            # İlk adımda CV bölümü görünüyorsa bunu normal çok-adımlı RESUME
            # ekranı sanıp Next'e basma; doğrudan tek-sayfa akışına geç.
            if (
                (step_no == 1 and self._first_step_has_resume(root))
                # The final summary also shows contact + CV + Follow.
                or (stage != "REVIEW" and self._is_single_page_application(root))
            ):
                return self._complete_single_page_application(
                    root,
                    job,
                )

            if stage == "CONTACT":
                self._fill_contact_location(root)
                root = self._wait_for_apply_root(timeout=3) or root
                # LinkedIn stopped prefilling the phone (2026-09); an empty
                # required contact box keeps Next from moving. Only required
                # ones: an optional "Photo" text box is not a question.
                if self._unanswered_question_count(root):
                    self._question_form_runner().fill(root, job, required_only=True)
                    root = self._wait_for_apply_root(timeout=3) or root
                self._click_action_and_wait(root, "next", stage, job.job_id, step_no)
                continue
            if stage == "RESUME":
                # CV ancak Contact adımı geçildikten ve Resume ekranı gerçekten
                # görünür olduktan sonra belirlenir ve veritabanına yazılır.
                resume = self.resume_selector.select(
                    job.location, self._job_description(job.job_id)
                )
                self.db.set_job_resume(
                    job.job_id,
                    resume_name=resume.filename,
                    resume_rule=resume.rule,
                    detected_country=resume.detected_country,
                )
                obs.event(
                    "apply.resume_selected",
                    resume=resume.filename,
                    rule=resume.rule,
                    detected_country=resume.detected_country,
                )
                print(f"    CV seçimi: {resume.filename} (ülke={resume.detected_country})")
                self._select_resume(root, resume)
                self._attach_cover_letter(root, job)

                # CV seçimi DOM'u yeniden oluşturabildiği için paneli tekrar yakala.
                # Sayfa veya modal aşağı kaydırılmaz. Görünen sağ-alt mavi buton tıklanır.
                self.page.wait_for_timeout(500)
                fresh_root = self._wait_for_apply_root(timeout=6)
                if fresh_root is None:
                    raise ManualIntervention(
                        f"CV seçildikten sonra başvuru penceresi bulunamadı. Debug: "
                        f"{self._save_debug(job.job_id, f'step_{step_no}_resume_root_missing')}"
                    )

                fresh_stage = self._detect_stage(fresh_root)
                if fresh_stage != "RESUME":
                    continue

                # Workable-backed jobs put required Headline/Summary boxes
                # under the CV cards; Next then stayed put.
                # A cover letter box here comes filled with the previous job's.
                runner = self._question_form_runner()
                if runner.missing_required(fresh_root) or runner.has_stale_text(fresh_root, job):
                    self._fill_questions(fresh_root, job)
                    fresh_root = self._wait_for_apply_root(timeout=3) or fresh_root

                self._click_action_and_wait(
                    fresh_root,
                    "next",
                    fresh_stage,
                    job.job_id,
                    step_no,
                )
                continue
            if stage == "QUESTIONS":
                self._fill_questions(root, job)
                root = self._wait_for_apply_root(timeout=3) or root
                if self._action_exists(root, "review"):
                    self._click_action_and_wait(root, "review", stage, job.job_id, step_no)
                elif self._action_exists(root, "next"):
                    self._click_action_and_wait(root, "next", stage, job.job_id, step_no)
                elif self._action_exists(root, "submit"):
                    return self._submit(root, job.job_id)
                else:
                    raise ManualIntervention(
                        f"Sorular dolduruldu fakat Next/Review görünmedi. Debug: {self._save_debug(job.job_id, f'step_{step_no}_questions_no_action')}"
                    )
                continue
            if stage == "ADVANCE":
                # A confirm-your-details card: nothing to answer, walk past it.
                self._click_action_and_wait(
                    root,
                    self._declared_action(self._find_action_button(root, "primary")) or "next",
                    stage,
                    job.job_id,
                    step_no,
                )
                continue
            if stage == "REVIEW":
                return self._submit(root, job.job_id)

            raise ManualIntervention(
                f"Easy Apply adımı tanınmadı. Debug: {self._save_debug(job.job_id, f'step_{step_no}_unknown')}"
            )

        raise RuntimeError(f"Easy Apply 14 adımdan fazla sürdü. Debug: {self._save_debug(job.job_id, 'too_many_steps')}")

    def _fill_contact_location(
        self,
        root: Locator,
    ) -> None:
        """Contact ekranındaki Location (city) alanını doldurup öneriyi seçer."""
        own_city = normalize_text(applicant.city())
        if not own_city:
            return
        desired = f"{applicant.city()}, {applicant.home().name}".strip(", ")

        try:
            root.evaluate(
                r"""
                el => {
                    el.querySelectorAll(
                        '[data-yaa-contact-location]'
                    ).forEach(node =>
                        node.removeAttribute(
                            'data-yaa-contact-location'
                        )
                    );

                    const clean = value =>
                        String(value || '')
                            .replace(/\s+/g, ' ')
                            .trim();

                    const norm = value =>
                        clean(value)
                            .toLowerCase()
                            .normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g, '');

                    const locationRx =
                        /\b(location(?:\s*\(city\))?|city|şehir|sehir|konum|ubicaci[oó]n|localidad|lieu|ort|standort|localit[aà]|localiza[cç][aã]o)\b/i;

                    const candidates = [
                        ...el.querySelectorAll(
                            'input:not([type]),'
                            + 'input[type="text"],'
                            + 'input[role="combobox"]'
                        )
                    ];

                    let best = null;
                    let bestScore = -1;

                    for (const input of candidates) {
                        const style = getComputedStyle(input);
                        const rect = input.getBoundingClientRect();
                        if (
                            style.display === 'none'
                            || style.visibility === 'hidden'
                            || rect.width <= 0
                            || rect.height <= 0
                        ) continue;

                        const labels = [];
                        if (input.id) {
                            const label = el.querySelector(
                                `label[for="${CSS.escape(input.id)}"]`
                            );
                            if (label) labels.push(label.innerText);
                        }

                        const ids = clean(
                            input.getAttribute('aria-labelledby')
                        ).split(' ').filter(Boolean);
                        for (const id of ids) {
                            labels.push(
                                document.getElementById(id)?.innerText || ''
                            );
                        }

                        labels.push(
                            input.getAttribute('aria-label') || '',
                            input.getAttribute('placeholder') || '',
                            input.getAttribute('name') || '',
                            input.getAttribute('autocomplete') || ''
                        );

                        const container = input.closest(
                            '.fb-dash-form-element,'
                            + '.jobs-easy-apply-form-section__grouping,'
                            + '[data-test-form-element],'
                            + '[class*="form-element"]'
                        ) || input.parentElement;

                        if (container) {
                            const labelNode = container.querySelector(
                                'label, .fb-dash-form-element__label,'
                                + '.jobs-easy-apply-form-element__label,'
                                + '[data-test-form-element-label]'
                            );
                            if (labelNode) labels.push(labelNode.innerText);
                        }

                        const joined = norm(labels.join(' '));
                        let score = 0;

                        if (/location\s*\(city\)/i.test(joined)) score += 100;
                        if (locationRx.test(joined)) score += 60;
                        if (/\bcity\b/i.test(joined)) score += 35;
                        if (/location/i.test(joined)) score += 25;

                        // Country code / residence-country alanlarını seçme.
                        if (
                            /country code|phone country|country\/region|citizenship/i.test(joined)
                        ) {
                            score -= 120;
                        }

                        if (score > bestScore) {
                            best = input;
                            bestScore = score;
                        }
                    }

                    if (!best || bestScore < 35) return false;

                    best.setAttribute(
                        'data-yaa-contact-location',
                        'active'
                    );
                    return true;
                }
                """
            )
        except Exception:  # noqa: BLE001
            return

        target = root.locator(
            '[data-yaa-contact-location="active"]'
        ).first

        try:
            if not target.count() or not target.is_visible():
                return

            current = (
                target.input_value()
                if target.evaluate(
                    "el => 'value' in el"
                )
                else ""
            )
        except Exception:  # noqa: BLE001
            current = ""

        # Alan zaten yazılmış olsa bile açık autocomplete listesindeki gerçek
        # şehir seçeneğini tıklamak gerekir; yalnızca metin yazmak LinkedIn'de
        # her zaman geçerli bir Location seçimi sayılmıyor.
        if own_city not in normalize_text(current):
            try:
                target.click(force=True)
                target.fill(desired)
                self.page.wait_for_timeout(450)
            except Exception:  # noqa: BLE001
                return
        else:
            try:
                target.click(force=True)
                self.page.wait_for_timeout(220)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_contact_location")

        options = self.page.locator(
            '[role="option"],'
            '[role="listbox"] li,'
            '[data-test-listbox-option],'
            '.basic-typeahead__selectable'
        )

        # The typeahead draws its rows a few hundred ms after the click; one
        # read at 220ms found none, ArrowDown+Enter did not commit, and the
        # 2026-09 modal kept the open list over the form: Next then only
        # closed the list and the step never moved (EUROPEAN DYNAMICS).
        matches: list[tuple[int, Locator]] = []
        deadline = time.monotonic() + 2.5
        while not matches and time.monotonic() < deadline:
            for index in range(min(options.count(), 12)):
                option = options.nth(index)
                try:
                    if not option.is_visible():
                        continue
                    text = re.sub(
                        r"\s+",
                        " ",
                        option.inner_text(),
                    ).strip()
                    normalized = normalize_text(text)
                    if own_city not in normalized:
                        continue

                    score = 0
                    if normalized == normalize_text(desired):
                        score += 100
                    if applicant.home().named_in(text):
                        score += 50
                    if normalized.startswith(own_city):
                        score += 25
                    matches.append((score, option))
                except Exception:  # noqa: BLE001
                    continue
            if not matches:
                self.page.wait_for_timeout(150)

        if matches:
            matches.sort(
                key=lambda item: item[0],
                reverse=True,
            )
            try:
                # A real click: the new list commits on the full pointer
                # sequence and closes itself.
                matches[0][1].click(timeout=3_000)
            except Exception:  # noqa: BLE001
                try:
                    matches[0][1].click(force=True, timeout=3_000)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_contact_location")
        else:
            # LinkedIn typeahead bazen option rolünü geç ekliyor.
            try:
                target.press("ArrowDown")
                target.press("Enter")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_contact_location")

        self.page.wait_for_timeout(250)
        try:
            final_value = target.input_value()
        except Exception:  # noqa: BLE001
            final_value = desired

        if own_city in normalize_text(final_value):
            self._mark_activity(
                "Contact location seçildi"
            )
            print(
                f"    Location: {desired}"
            )

    def _first_step_has_resume(
        self,
        root: Locator,
    ) -> bool:
        """İlk Easy Apply ekranında CV alanı varsa tek-sayfa adayını yakalar.

        Normal çok-adımlı akışta Resume ekranı ikinci/sonraki adımdadır. Bu
        kontrol yalnızca step_no == 1 için çağrıldığı için, ilk ekranda CV kartı
        veya upload alanı görmek tek-sayfa form için güçlü bir işarettir.
        """
        try:
            result = root.evaluate(
                r"""
                el => {
                    const clean = value =>
                        String(value || '')
                            .replace(/\s+/g, ' ')
                            .trim()
                            .toLowerCase();

                    const text = clean(el.innerText);

                    const hasPdf = /\.pdf\b/i.test(text);
                    const hasFileInput = Boolean(
                        el.querySelector('input[type="file"]')
                    );
                    const hasResumeText = /(resume|curriculum|currículum|cv|upload resume|upload file|cargar curr[ií]culum|lebenslauf|télécharger.*cv|carica.*cv)/i
                        .test(text);

                    const contactVisible = Boolean(
                        el.querySelector(
                            'input[type="email"],input[type="tel"],'
                            + 'input[autocomplete*="email" i],'
                            + 'input[autocomplete*="tel" i]'
                        )
                    ) || /(contact info|contact information|información de contacto|informazioni di contatto|kontaktinformationen|coordonnées)/i
                        .test(text);

                    const followVisible = /(follow|stay up to date with their page|takip|folgen|suivre|segui|volgen)/i
                        .test(text)
                        || [...el.querySelectorAll('input[type="checkbox"],[role="checkbox"]')]
                            .some(box => {
                                let label = box.getAttribute('aria-label') || '';
                                if (box.id) {
                                    const node = el.querySelector(
                                        `label[for="${CSS.escape(box.id)}"]`
                                    );
                                    if (node) label += ' ' + node.innerText;
                                }
                                label += ' ' + (
                                    box.closest('label')?.innerText
                                    || box.parentElement?.innerText
                                    || ''
                                );
                                return /(follow|stay up to date|takip|folgen|suivre|segui|volgen)/i
                                    .test(label);
                            });

                    // İlk sayfada Contact + CV birlikteyse tek-sayfa olarak
                    // kabul et. Follow henüz viewport dışında olsa bile PDF/CV
                    // alanı ve iletişim bölümü yeterli; aşağı kaydırınca bulunur.
                    return Boolean(
                        contactVisible
                        && (hasPdf || hasFileInput || hasResumeText)
                        && (hasPdf || followVisible || hasFileInput)
                    );
                }
                """
            )
            return bool(result)
        except Exception:  # noqa: BLE001
            return False

    def _is_single_page_application(
        self,
        root: Locator,
    ) -> bool:
        """Contact + CV + Follow aynı DOM'daysa tek-sayfa başvurusunu tanır."""
        try:
            text = normalize_text(root.inner_text())

            has_contact = bool(
                root.locator(
                    'input[type="email"], input[type="tel"], '
                    'input[autocomplete*="email" i], '
                    'input[autocomplete*="tel" i]'
                ).count()
            ) or any(
                marker in text
                for marker in (
                    "contact info",
                    "contact information",
                    "informacion de contacto",
                    "información de contacto",
                    "informazioni di contatto",
                    "kontaktinformationen",
                )
            )

            # LinkedIn'in yeni tek-sayfa varyantında CV seçim çemberi gerçek
            # input[type=radio] olmayabiliyor. Bu yüzden radio zorunluluğu yok.
            has_resume = (
                ".pdf" in text
                or root.locator('input[type="file"]').count() > 0
                or any(
                    marker in text
                    for marker in (
                        "upload resume",
                        "be sure to include an updated resume",
                        "cargar curriculum",
                        "cargar currículum",
                        "lebenslauf",
                    )
                )
            )

            has_follow = any(
                marker in text
                for marker in (
                    "follow ",
                    "stay up to date with their page",
                    "takip et",
                    "suivre ",
                    "folgen ",
                    "segui ",
                    "volgen ",
                )
            )

            return bool(has_contact and has_resume and has_follow)
        except Exception:  # noqa: BLE001
            return False

    def _complete_single_page_application(
        self,
        root: Locator,
        job: JobContext,
    ) -> str:
        """Tek sayfayı yukarıdan aşağı tamamlayıp gönderir."""
        print(
            "    Tek sayfalı başvuru algılandı."
        )

        # Tek sayfalı başvurularda Contact alanları da aynı DOM'da kalır.
        # Location boşsa CV/sorulara geçmeden önce doldur.
        self._fill_contact_location(root)

        resume = self.resume_selector.select(
            job.location, self._job_description(job.job_id)
        )
        self.db.set_job_resume(
            job.job_id,
            resume_name=resume.filename,
            resume_rule=resume.rule,
            detected_country=resume.detected_country,
        )
        print(
            f"    CV seçimi: {resume.filename} "
            f"(ülke={resume.detected_country})"
        )
        self._select_resume(root, resume)
        self._attach_cover_letter(root, job)

        fresh_root = (
            self._wait_for_apply_root(timeout=5)
            or root
        )

        # İstenen tek-sayfa davranışı: CV seçilir seçilmez panelin en altındaki
        # Follow alanını hedefle. Böylece normal Resume akışındaki Next'e hiç
        # basmadan gerçek uzun modal scroll edilir.
        print(
            "    Tek sayfa: CV seçildi; Follow alanına iniliyor..."
        )
        self._scroll_single_page_to_follow(
            fresh_root
        )

        fresh_root = (
            self._wait_for_apply_root(timeout=3)
            or fresh_root
        )
        self._uncheck_follow_company(
            fresh_root
        )

        # Tek sayfada CV ile Follow arasında ek screening soruları olabilir.
        # Follow'u kapattıktan sonra soru motoru eksik alanları bulup gerektiği
        # yere geri kaydırır; ardından tekrar en alta dönülür.
        self._fill_questions(
            fresh_root,
            job,
        )

        fresh_root = (
            self._wait_for_apply_root(timeout=4)
            or fresh_root
        )
        self._scroll_single_page_to_follow(
            fresh_root
        )

        fresh_root = (
            self._wait_for_apply_root(timeout=3)
            or fresh_root
        )
        self._uncheck_follow_company(
            fresh_root
        )

        fresh_root = (
            self._wait_for_apply_root(timeout=3)
            or fresh_root
        )
        self._scroll_apply_surface_to_bottom(
            fresh_root
        )

        return self._submit(
            fresh_root,
            job.job_id,
        )

    def _linkedin_apply_filter_active(self) -> bool:
        """Return True when LinkedIn's onsite-apply filter is active.

        LinkedIn renamed the visible "Easy Apply" chip to "LinkedIn Apply",
        but the search URL still uses f_AL=true for onsite applications.
        """
        try:
            query = {
                key.casefold(): value.casefold()
                for key, value in parse_qsl(
                    urlsplit(str(self.page.url)).query,
                    keep_blank_values=True,
                )
            }
            return query.get("f_al") == "true"
        except Exception:  # noqa: BLE001
            return False

    def _find_easy_apply_button(
        self,
    ) -> Locator | None:
        """Üst filtre çipini değil sağ detay panelindeki başvuru butonunu bulur."""
        try:
            viewport = self.page.evaluate(
                "() => ({w: innerWidth, h: innerHeight, list: document.querySelector("
                "'[data-yaa-list-root]')?.getBoundingClientRect().right || 0})"
            )
            viewport_width = float(
                viewport.get("w") or 0
            )
            # The detail pane starts where the result list ends. A fixed
            # 45%-of-window line put the pane's button on the "list" side
            # in a non-maximised window (list 206-641, button x=681 < 778).
            list_right = float(viewport.get("list") or 0)
        except Exception:
            viewport_width = 0.0
            list_right = 0.0

        # One browser pass narrows ~100 controls (the search-results UI adds a
        # role=button per card) to the apply-worded ones; probing each control
        # from Python cost ~7s per call and this runs 2-3 times per job.
        # Since 2026-09-25 the pane's Easy Apply is an <a aria-label="Easy
        # Apply to this job"> whose href is the search URL itself; buttons
        # only, every job came out NOT_EASY_APPLY.
        selector = "button, [role='button'], a[aria-label]"
        try:
            self.page.evaluate(
                r"""() => {
                    document.querySelectorAll('[data-yaa-apply-candidate]')
                        .forEach(el => el.removeAttribute('data-yaa-apply-candidate'));
                    for (const el of document.querySelectorAll("button, [role='button'], a[aria-label]")) {
                        if (el.closest('[componentkey^="job-card-component-ref-"]')) continue;
                        if (el.matches('a') && /\/jobs\/view\/|externalApply|\/redir\//i.test(el.getAttribute('href') || '')) continue;
                        const label = (el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '');
                        if (/apply|başvur|bewerb|postul|solicit|sollicit|candidat/i.test(label))
                            el.setAttribute('data-yaa-apply-candidate', '1');
                    }
                }"""
            )
            selector = "[data-yaa-apply-candidate]"
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_find_easy_apply_button")
        buttons = self.page.locator(selector)
        matches: list[
            tuple[float, float, Locator]
        ] = []

        for index in range(buttons.count()):
            button = buttons.nth(index)
            try:
                if (
                    not button.is_visible()
                    or not button.is_enabled()
                ):
                    continue

                visible_text = button.inner_text().strip()
                aria_label = (
                    button.get_attribute("aria-label")
                    or ""
                ).strip()
                label = " ".join(
                    filter(
                        None,
                        [
                            visible_text,
                            aria_label,
                        ],
                    )
                )

                branded_apply = bool(
                    EASY_APPLY_RE.search(label)
                )
                generic_apply = bool(
                    GENERIC_LINKEDIN_APPLY_ACTION_RE.fullmatch(
                        visible_text
                    )
                    or re.match(
                        r"^(?:apply|başvur|bewerben|postuler|solicitar)\\s+to\\b",
                        aria_label,
                        re.I,
                    )
                )

                if not branded_apply:
                    # New LinkedIn Apply UI uses a plain "Apply" action. We
                    # intentionally do NOT accept arbitrary external Apply
                    # buttons: the native f_AL filter must be active.
                    if (
                        not generic_apply
                        or not self._linkedin_apply_filter_active()
                    ):
                        continue

                # Explicit offsite/company-site actions are never handled by
                # the Easy/LinkedIn Apply core even if their visible text says
                # merely "Apply".
                tracking_text = " ".join(
                    filter(
                        None,
                        [
                            label,
                            button.get_attribute(
                                "data-control-name"
                            )
                            or "",
                            button.get_attribute(
                                "data-tracking-control-name"
                            )
                            or "",
                        ],
                    )
                )
                if OFFSITE_APPLY_RE.search(
                    tracking_text
                ):
                    continue

                box = button.bounding_box()
                if not box:
                    continue

                x = float(box["x"])
                y = float(box["y"])
                width = float(box["width"])
                height = float(box["height"])

                # Üst araç çubuğundaki LinkedIn Apply / Easy Apply filtre çipi:
                # y yaklaşık 130-180 ve genellikle sol/orta taraftadır.
                # Gerçek başvuru butonu sağ detay panelindedir.
                if y < 185:
                    continue
                if list_right:
                    if x < list_right:
                        continue
                elif (
                    viewport_width
                    and x < viewport_width * 0.45
                ):
                    continue
                if width < 85 or height < 28:
                    continue

                # Filtre kontrollerinde aria-pressed/checked bulunabilir.
                if (
                    button.get_attribute("aria-pressed")
                    is not None
                    or button.get_attribute("role")
                    == "switch"
                ):
                    continue

                matches.append((y, x, button))
            except Exception:  # noqa: BLE001
                continue

        if not matches:
            return None

        # Sağ detay panelinde üstteki ilk gerçek LinkedIn Apply düğmesi.
        matches.sort(
            key=lambda item: (
                item[0],
                -item[1],
            )
        )
        return matches[0][2]

    def _pass_safety_reminder(self) -> bool:
        """LinkedIn's "Job search safety reminder" stands before the form
        (Kartaca, 2026-12-25); its own "Continue applying" opens it."""
        dialog = self.page.locator("[role='dialog'], dialog").filter(
            has_text=re.compile(r"safety reminder|güvenlik hatırlat", re.I)
        )
        button = dialog.locator("button, a, [role='button']").filter(
            has_text=re.compile(r"^\s*(continue applying|başvuruya devam et)\s*$", re.I)
        )
        try:
            if not button.count() or not button.first.is_visible():
                return False
            button.first.click(timeout=4000)
            print("    LinkedIn güvenlik hatırlatması geçildi.")
            return True
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_pass_safety_reminder")
            return False

    def _wait_for_apply_root(self, timeout: float = 12) -> Locator | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            check_hot_skip()
            root = self._apply_root()
            if root is not None:
                return root
            self._stop_on_daily_limit()
            self.page.wait_for_timeout(150)
        return None

    def _stop_on_daily_limit(self) -> None:
        """LinkedIn's "You reached today's Easy Apply limit" dialog.

        It opens instead of the application; unrecognised, every following
        job ended "Easy Apply penceresi bulunamadı" after 14s (2026-09-25).
        """
        try:
            hit = self.page.evaluate(
                r"""() => [...document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"]')]
                    .some(d => /easy apply limit|reached today.s .*limit|başvuru limit|easy apply is temporarily paused|applying at a fast pace|automation tools may put your account/i.test(d.innerText || ''))"""
            )
        except Exception:  # noqa: BLE001
            return
        if not hit:
            return
        # "EASY APPLY IS TEMPORARILY PAUSED" (2026-10-05): LinkedIn says the
        # account is applying too fast and automation risks a restriction.
        # The run stops for good; it does not wait and retry.
        try:
            paused = self.page.evaluate(
                r"""() => [...document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"]')]
                    .some(d => /temporarily paused|fast pace|automation tools/i.test(d.innerText || ''))"""
            )
        except Exception:  # noqa: BLE001
            paused = False
        if paused:
            try:
                self.page.get_by_role("button", name=re.compile(r"^(got it|tamam|ok)$", re.I)).first.click(timeout=2_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_stop_on_daily_limit.paused")
            obs.event("apply.paused_by_linkedin", level="WARNING")
            raise StopAutomation(
                "LinkedIn Easy Apply'ı geçici olarak durdurdu (hızlı başvuru / otomasyon uyarısı); "
                "hesap kısıtlanmasın diye çalışma durduruldu"
            )
        try:
            self.page.get_by_role("button", name=re.compile(r"^(got it|tamam|ok)$", re.I)).first.click(timeout=2_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_stop_on_daily_limit")
        obs.event("apply.daily_limit", level="WARNING")
        raise StopAutomation("LinkedIn günlük Easy Apply limiti doldu; yarın devam edilebilir")

    def _apply_root(self) -> Locator | None:
        result = self.page.evaluate(
            r"""
            () => {
                const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                const visible=el=>{
                    if(!el) return false; const s=getComputedStyle(el),r=el.getBoundingClientRect();
                    return s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;
                };
                const substantial=el=>{
                    if(!visible(el)) return false; const r=el.getBoundingClientRect();
                    return r.width>350&&r.height>180;
                };
                document.querySelectorAll('[data-yaa-apply-root]').forEach(el=>el.removeAttribute('data-yaa-apply-root'));
                const headingRx=/^(apply to|bewerben bei|postuler|solicitar|başvur)/i;
                const headings=[...document.querySelectorAll('h1,h2,h3,[role="heading"]')]
                    .filter(h=>visible(h)&&headingRx.test(clean(h.innerText)));
                const candidates=[];
                for(const h of headings){
                    let node=h;
                    for(let d=0;node&&node!==document.body&&d<12;d++,node=node.parentElement){
                        const r=node.getBoundingClientRect();
                        if(!substantial(node)||r.width<430||r.width>1100||r.height<250||r.height>innerHeight*1.5) continue;
                        const hasForm=!!node.querySelector('input,select,textarea,[role="radio"],[role="combobox"]');
                        const hasPdf=/\.pdf/i.test(clean(node.innerText));
                        const hasButton=[...node.querySelectorAll('button')].some(b=>/next|review|submit application|continue|proceed/i.test(clean(b.innerText||b.getAttribute('aria-label'))));
                        if(hasForm||hasPdf||hasButton) candidates.push({node,area:r.width*r.height,dialog:node.matches('[role="dialog"],[aria-modal="true"],.artdeco-modal,dialog')});
                    }
                }
                if(!candidates.length){
                    for(const node of document.querySelectorAll('[role="dialog"],[aria-modal="true"],.artdeco-modal,dialog[open],[class*="easy-apply"],[class*="linkedin-apply"]')){
                        if(!substantial(node)) continue;
                        const text=clean(node.innerText);
                        if(/contact info|resume|additional questions|review your application|submit application/i.test(text)){
                            const r=node.getBoundingClientRect(); candidates.push({node,area:r.width*r.height,dialog:true});
                        }
                    }
                }
                if(!candidates.length) return false;
                // En küçük iç form bloğunu değil, footer ve aksiyon düğmelerini
                // de kapsayan en büyük gerçek başvuru panelini seç.
                candidates.sort((a,b)=>(b.dialog-a.dialog)||b.area-a.area);
                candidates[0].node.setAttribute('data-yaa-apply-root','active');
                return true;
            }
            """
        )
        if not result:
            return None
        root = self.page.locator('[data-yaa-apply-root="active"]').first
        try:
            return root if root.count() and root.is_visible() else None
        except Exception:  # noqa: BLE001
            return None

    def _detect_stage(self, root: Locator) -> str:
        text = normalize_text(root.inner_text())

        contact_markers = (
            "contact info",
            "contact information",
            "email address",
            "phone country code",
            "mobile phone number",
            "informazioni di contatto",
            "indirizzo email",
            "prefisso telefonico paese",
            "numero di telefono cellulare",
            "kontaktinformationen",
            "coordonnées",
            "información de contacto",
        )

        # Review özetinde de "Contact info" yazabilir. Bu yüzden CONTACT demek
        # için gerçekten düzenlenebilir iletişim alanlarının görünmesi gerekir.
        editable_contact = root.locator(
            'input[type="email"], input[type="tel"], '
            'input[autocomplete*="email" i], input[autocomplete*="tel" i]'
        ).count()
        if editable_contact and any(marker in text for marker in contact_markers):
            return "CONTACT"

        # RESUME = a radio whose OWN card names a document file. ".pdf" anywhere
        # plus any radio was enough before, so a questions screen with a
        # consent link (".../consent-to-data-processing-PSI.pdf") and a Yes/No
        # question was read as the CV picker and stopped the run.
        if ".pdf" in text and root.evaluate(_RESUME_CARD_JS):
            return "RESUME"

        review_markers = (
            "review your application",
            "review application",
            "application review",
            "follow this company",
            "follow company",
            "rivedi la candidatura",
            "riepilogo candidatura",
            "überprüfen sie ihre bewerbung",
            "vérifiez votre candidature",
            "revisa tu solicitud",
            "başvurunu gözden geçir",
        )
        # A page is only a REVIEW summary when it has nothing left to answer.
        #
        # "follow this company" is one of the review markers, and LinkedIn puts
        # that Follow checkbox on the SAME screen as the questions in many
        # applications. Because the marker test ran first, a screen full of
        # unanswered questions was read as REVIEW and submitted immediately -
        # the questions went in blank and the job looked applied-to.
        #
        # Real answerable controls therefore win over the wording. The Follow
        # checkbox itself is deliberately not counted, so a genuine summary
        # screen still reads as REVIEW.
        # A screen is the END of an application only when LinkedIn's own
        # footer button says so. Both tests below used to conclude "summary"
        # from the ABSENCE of something - no unanswered question, no field at
        # all - and a read-only verification card satisfies both.
        declared = self._declared_action(self._find_action_button(root, "primary"))

        if any(marker in text for marker in review_markers):
            if not self._unanswered_question_count(root) and declared != "next":
                return "REVIEW"

        if root.locator(
            "input, textarea, select, [role='combobox'], [role='radio']"
        ).count():
            return "QUESTIONS"

        # Nothing left to answer. LinkedIn parses the CV into "Work experience"
        # and "Education" cards and asks the applicant to confirm them: the
        # values are rendered as TEXT beside Edit and Remove buttons, so the
        # screen holds no field, and its button is Next. Reading that as the
        # final summary made _submit press Next, announce the application as
        # sent, and then wait ten seconds for a success screen that was never
        # coming - 12 of the submit_unconfirmed captures in data/debug are
        # this one screen.
        if declared in {"next", "review"}:
            return "ADVANCE"

        if self._find_action_button(root, "primary") is not None:
            return "REVIEW"

        return "UNKNOWN"

    def _unanswered_question_count(self, root: Locator) -> int:
        """Controls on this screen that still need an answer.

        Deliberately ignores the chrome LinkedIn shows next to a summary:
        the Follow-company checkbox, marketing opt-ins and hidden inputs.
        Everything else - a blank text box, an unselected radio group, a select
        still on its placeholder - means this screen is not a summary.
        """
        try:
            return int(root.evaluate(
                r"""
                el => {
                  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                  const vis = n => {
                    const r = n.getBoundingClientRect(), s = getComputedStyle(n);
                    return s.display !== 'none' && s.visibility !== 'hidden'
                           && r.width > 2 && r.height > 2;
                  };
                  // JavaScript has no /x flag; keep this on one line.
                  const chrome = new RegExp(
                    'follow |volg |segui |folgen|suivre|seguir|'
                    + 'marketing|newsletter|notification|takip et|top choice', 'i');
                  // Only the control's OWN naming may decide "this is chrome".
                  // Including a broad ancestor's text made every control on a
                  // screen that merely CONTAINED "Follow ACME" look like chrome,
                  // so real unanswered questions were skipped.
                  const labelOf = n => {
                    const bits = [];
                    if (n.id) {
                      const l = document.querySelector(`label[for="${CSS.escape(n.id)}"]`);
                      if (l) bits.push(l.innerText || '');
                    }
                    bits.push(n.getAttribute('aria-label') || '');
                    bits.push(n.getAttribute('placeholder') || '');
                    const own = n.closest('label');
                    if (own) bits.push(clean(own.innerText).slice(0, 80));
                    return clean(bits.filter(Boolean).join(' '));
                  };
                  let pending = 0;
                  const radioGroups = new Map();
                  for (const n of el.querySelectorAll(
                    'input:not([type=hidden]):not([type=submit]):not([type=button]),'
                    + 'textarea, select, [role="combobox"], [role="radio"]'
                  )) {
                    if (!vis(n)) continue;
                    if (n.disabled || n.getAttribute('aria-disabled') === 'true') continue;
                    const type = String(n.type || '').toLowerCase();
                    const label = labelOf(n);
                    if (chrome.test(label)) continue;
                    if (type === 'checkbox') {
                      if (n.required && !n.checked) pending += 1;
                      continue;
                    }
                    if (type === 'radio' || n.getAttribute('role') === 'radio') {
                      const key = n.name || label.slice(0, 40);
                      if (!radioGroups.has(key)) radioGroups.set(key, false);
                      const on = n.matches('input') ? n.checked
                        : n.getAttribute('aria-checked') === 'true';
                      if (on) radioGroups.set(key, true);
                      continue;
                    }
                    if (n.tagName === 'SELECT') {
                      const opt = n.options[n.selectedIndex];
                      const chosen = clean(opt ? (opt.text || opt.value) : '');
                      if (!chosen || /^(select|choose|seç|seleziona|--|-)/i.test(chosen)) {
                        pending += 1;
                      }
                      continue;
                    }
                    if (!clean(n.value)) pending += 1;
                  }
                  for (const answered of radioGroups.values()) {
                    if (!answered) pending += 1;
                  }
                  return pending;
                }
                """
            ) or 0)
        except Exception:  # noqa: BLE001 - detection must never break the run
            return 0

    def _progress(self, root: Locator) -> int:
        try:
            return int(root.evaluate(
                r"""el=>{
                    const p=el.querySelector('[role="progressbar"]');
                    if(p&&p.getAttribute('aria-valuenow')) return Number(p.getAttribute('aria-valuenow'));
                    const m=String(el.innerText||'').match(/(\d{1,3})%/); return m?Number(m[1]):0;
                }"""
            ) or 0)
        except Exception:  # noqa: BLE001
            return 0

    @staticmethod
    def _declared_action(button: Locator | None) -> str:
        """What LinkedIn itself says the footer button does.

        Returns "next", "review", "submit", or "" when the button carries no
        marker at all - which is a real LinkedIn variant, so an empty answer
        must always mean "decide the old way", never "not a submit".
        """
        if button is None:
            return ""
        for action, attributes in APPLY_BUTTON_MARKERS:
            for attribute in attributes:
                try:
                    if button.get_attribute(attribute) is not None:
                        return action
                except Exception:  # noqa: BLE001 - a detached node decides nothing
                    return ""
        # The 2026-09 modal (<dialog data-testid="dialog">, hashed classes)
        # marks no button at all; its own words are the only declaration left.
        # Whole-label match only, so "Submit" inside a longer sentence is not
        # read as the send button.
        try:
            label = re.sub(r"\s+", " ", button.inner_text(timeout=1_000)).strip()
        except Exception:  # noqa: BLE001
            return ""
        return _action_from_label(label)

    def _action_exists(self, root: Locator, action: str) -> bool:
        if action != "primary" and self._marked_action_button(root, "primary") is not None:
            # This screen names its own button, so answer about THAT one.
            return self._marked_action_button(root, action) is not None
        # Nothing named: the geometric pass cannot tell the three apart, which
        # is what every caller has always assumed.
        return self._find_action_button(root, action) is not None

    def _marked_action_button(self, root: Locator, action: str) -> Locator | None:
        """The footer button LinkedIn has named, found WITHOUT geometry.

        The geometric pass below requires the button to sit inside the panel's
        own bounding box, and on a long screen it does not: a Work experience
        step with three cards measures 1486px of content inside an 888px root,
        so its Next button is 500px past the bottom edge and gets filtered out.
        The panel then had no action button at all -- which is how a step with
        nothing to answer became UNKNOWN, and how the marker that says what the
        button DOES stayed unreadable exactly on the screens that needed it.

        An attribute selector has no such blind spot.
        """
        wanted = APPLY_BUTTON_MARKERS
        if action != "primary":
            wanted = tuple(item for item in wanted if item[0] == action)

        for _name, attributes in wanted:
            selector = ", ".join(f"[{attribute}]" for attribute in attributes)
            try:
                button = root.locator(selector).first
                if not button.count():
                    continue
                if not button.is_visible() or not button.is_enabled():
                    continue
                if button.get_attribute("aria-disabled") == "true":
                    continue
                return button
            except Exception:  # noqa: BLE001 - fall back to the geometric pass
                continue
        return None

    def _find_action_button(self, root: Locator, action: str) -> Locator | None:
        """Aktif Easy Apply panelindeki sağ-alt birincil butonu döndürür.

        LinkedIn kendi butonunu işaretlediğinde onu doğrudan alır. İşaret yoksa
        eski davranış: butonun adı Next, Review, Continue, Avanti veya başka bir
        dilde olabilir; metne göre seçim yapılmaz. Geri, kapat, yükle, kaydet ve
        benzeri ikincil kontroller elenir; panelin alt-sağındaki mavi/primary
        buton seçilir.
        """
        marked = self._marked_action_button(root, action)
        if marked is not None:
            return marked

        # One page round trip. The old loop asked Playwright for visibility,
        # box, text, three attributes and the style of EVERY button on the
        # LinkedIn page (60+), ~10 round trips each, on every stage check.
        try:
            picked = root.evaluate(_ACTION_BUTTON_JS)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_find_action_button")
            return None
        if not picked:
            return None
        return self.page.locator('[data-yaa-action-pick="1"]').first

    def _scroll_single_page_to_follow(
        self,
        root: Locator,
    ) -> None:
        """Tek-sayfa formda Follow alanını hedefleyerek doğru modalı kaydırır."""
        try:
            result = root.evaluate(
                r"""
                el => {
                    el.querySelectorAll(
                        '[data-yaa-follow-anchor],'
                        + '[data-yaa-apply-scroll]'
                    ).forEach(node => {
                        node.removeAttribute(
                            'data-yaa-follow-anchor'
                        );
                        node.removeAttribute(
                            'data-yaa-apply-scroll'
                        );
                    });

                    const clean = value =>
                        String(value || '')
                            .replace(/\s+/g, ' ')
                            .trim();

                    const followRx =
                        /(follow|stay up to date with their page|takip|folgen|suivre|segui|volgen)/i;

                    const boxes = [
                        ...el.querySelectorAll(
                            'input[type="checkbox"],[role="checkbox"]'
                        )
                    ];

                    let follow = null;

                    for (const box of boxes) {
                        let text =
                            box.getAttribute('aria-label')
                            || '';

                        if (box.id) {
                            const label =
                                el.querySelector(
                                    `label[for="${CSS.escape(box.id)}"]`
                                );
                            if (label) {
                                text += ' ' + label.innerText;
                            }
                        }

                        text += ' '
                            + (
                                box.closest('label')?.innerText
                                || box.parentElement?.innerText
                                || ''
                            );

                        if (followRx.test(clean(text))) {
                            follow =
                                box.closest('label')
                                || box;
                            break;
                        }
                    }

                    if (!follow) {
                        for (const node of el.querySelectorAll('*')) {
                            const text = clean(node.innerText);
                            if (
                                text.length > 180
                                || !followRx.test(text)
                            ) continue;

                            const rect =
                                node.getBoundingClientRect();
                            if (
                                rect.width > 80
                                && rect.height > 10
                                && rect.height < 180
                            ) {
                                follow = node;
                                break;
                            }
                        }
                    }

                    if (!follow) {
                        return {
                            found: false,
                            moved: false,
                        };
                    }

                    follow.setAttribute(
                        'data-yaa-follow-anchor',
                        'active'
                    );

                    const rootRect =
                        el.getBoundingClientRect();

                    const candidates = [];
                    let node = follow;

                    while (
                        node
                        && node !== document.body
                    ) {
                        const style =
                            getComputedStyle(node);
                        const rect =
                            node.getBoundingClientRect();

                        if (
                            node !== document.documentElement
                            && node !== document.scrollingElement
                            && node.scrollHeight
                                > node.clientHeight + 8
                            && rect.right > rootRect.left
                            && rect.left < rootRect.right
                        ) {
                            let score = 0;
                            if (
                                /auto|scroll|overlay/.test(
                                    style.overflowY
                                )
                            ) score += 1000000;
                            if (node.contains(follow)) {
                                score += 500000;
                            }
                            if (
                                node.matches(
                                    '.artdeco-modal__content,'
                                    + '.jobs-easy-apply-content,'
                                    + '.jobs-easy-apply-modal__content,'
                                    + '[class*="modal__content"]'
                                )
                            ) score += 1500000;

                            candidates.push({
                                node,
                                score:
                                    score
                                    + rect.width
                                    * rect.height
                            });
                        }

                        if (node === el) break;
                        node = node.parentElement;
                    }

                    // Root'un içindeki bilinen scroll alanlarını da değerlendir.
                    for (const candidate of el.querySelectorAll(
                        '.artdeco-modal__content,'
                        + '.jobs-easy-apply-content,'
                        + '.jobs-easy-apply-modal__content,'
                        + '[class*="modal__content"]'
                    )) {
                        const rect =
                            candidate.getBoundingClientRect();
                        if (
                            candidate.scrollHeight
                            <= candidate.clientHeight + 8
                        ) continue;

                        candidates.push({
                            node: candidate,
                            score:
                                2000000
                                + (
                                    candidate.contains(follow)
                                        ? 800000
                                        : 0
                                )
                                + rect.width
                                * rect.height
                        });
                    }

                    candidates.sort(
                        (a, b) =>
                            b.score - a.score
                    );

                    const scroll =
                        candidates[0]?.node
                        || null;

                    if (scroll) {
                        scroll.setAttribute(
                            'data-yaa-apply-scroll',
                            'active'
                        );

                        const followRect =
                            follow.getBoundingClientRect();
                        const scrollRect =
                            scroll.getBoundingClientRect();

                        const wanted =
                            scroll.scrollTop
                            + followRect.top
                            - scrollRect.top
                            - scroll.clientHeight * 0.55;

                        const before =
                            scroll.scrollTop;

                        scroll.scrollTop = Math.max(
                            0,
                            Math.min(
                                wanted,
                                scroll.scrollHeight
                                - scroll.clientHeight
                            )
                        );

                        scroll.dispatchEvent(
                            new Event(
                                'scroll',
                                {bubbles: true}
                            )
                        );

                        return {
                            found: true,
                            moved:
                                Math.abs(
                                    scroll.scrollTop
                                    - before
                                ) > 1,
                        };
                    }

                    // Browser'ın native scrollIntoView davranışı doğru
                    // modal ancestor'ını bulabiliyorsa onu kullan.
                    follow.scrollIntoView({
                        block: 'center',
                        inline: 'nearest',
                        behavior: 'instant'
                    });

                    return {
                        found: true,
                        moved: true,
                    };
                }
                """
            )
        except Exception:  # noqa: BLE001
            result = {
                "found": False,
                "moved": False,
            }

        if not result.get("found"):
            self._scroll_apply_surface_to_bottom(
                root
            )
            return

        self.page.wait_for_timeout(250)

        anchor = root.locator(
            '[data-yaa-follow-anchor="active"]'
        ).first

        try:
            if anchor.count():
                anchor.scroll_into_view_if_needed(
                    timeout=2_500
                )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_scroll_single_page_to_follow")

        self.page.wait_for_timeout(150)
        self._mark_activity(
            "tek sayfalı başvuru Follow alanına kaydırıldı"
        )

    def _scroll_apply_surface_to_bottom(
        self,
        root: Locator,
    ) -> None:
        """Tek sayfalı başvuruda mouse'u CV alanına getirip modalı aşağı kaydırır."""

        # Seçili CV kartını güvenli scroll başlangıç noktası olarak işaretle.
        try:
            root.evaluate(
                r"""
                el => {
                    el.querySelectorAll(
                        '[data-yaa-scroll-anchor]'
                    ).forEach(node =>
                        node.removeAttribute(
                            'data-yaa-scroll-anchor'
                        )
                    );

                    const clean = value =>
                        String(value || '')
                            .replace(/\s+/g, ' ')
                            .trim();

                    const visible = node => {
                        if (!node) return false;
                        const style =
                            getComputedStyle(node);
                        const rect =
                            node.getBoundingClientRect();
                        return (
                            style.display !== 'none'
                            && style.visibility !== 'hidden'
                            && rect.width > 0
                            && rect.height > 0
                        );
                    };

                    let anchor = null;

                    const selected = el.querySelector(
                        'input[type="radio"]:checked,'
                        + '[role="radio"][aria-checked="true"]'
                    );

                    if (selected) {
                        let node = selected;
                        for (
                            let depth = 0;
                            node
                            && node !== el
                            && depth < 9;
                            depth++,
                            node = node.parentElement
                        ) {
                            const rect =
                                node.getBoundingClientRect();
                            const text =
                                clean(node.innerText);

                            if (
                                /\.pdf\b/i.test(text)
                                && rect.width > 250
                                && rect.height >= 40
                                && rect.height <= 180
                            ) {
                                anchor = node;
                                break;
                            }
                        }
                    }

                    if (!anchor) {
                        const candidates = [
                            ...el.querySelectorAll('*')
                        ]
                            .filter(node =>
                                visible(node)
                                && /\.pdf\b/i.test(
                                    clean(node.innerText)
                                )
                            )
                            .map(node => {
                                const rect =
                                    node.getBoundingClientRect();
                                return {
                                    node,
                                    area:
                                        rect.width
                                        * rect.height
                                };
                            })
                            .filter(item =>
                                item.area > 800
                            )
                            .sort(
                                (a, b) =>
                                    a.area - b.area
                            );

                        anchor =
                            candidates[0]?.node
                            || null;
                    }

                    if (!anchor) {
                        anchor =
                            el.querySelector(
                                'input[type="email"],'
                                + 'input[type="tel"]'
                            )
                            || el;
                    }

                    anchor.setAttribute(
                        'data-yaa-scroll-anchor',
                        'active'
                    );

                    // Scroll alanı root'un ebeveyni de olabilir.
                    const nodes = [];
                    let parent = anchor;

                    while (
                        parent
                        && parent !== document.body
                    ) {
                        nodes.push(parent);
                        parent =
                            parent.parentElement;
                    }

                    nodes.push(
                        ...el.querySelectorAll('*')
                    );

                    const rootRect =
                        el.getBoundingClientRect();

                    const candidates = [
                        ...new Set(nodes)
                    ]
                        .filter(node => {
                            if (!visible(node)) {
                                return false;
                            }

                            if (
                                node === document.body
                                || node
                                === document.documentElement
                                || node
                                === document.scrollingElement
                            ) {
                                return false;
                            }

                            const rect =
                                node.getBoundingClientRect();

                            const intersects =
                                rect.right
                                > rootRect.left
                                && rect.left
                                < rootRect.right
                                && rect.bottom
                                > rootRect.top
                                && rect.top
                                < rootRect.bottom;

                            return (
                                intersects
                                && node.scrollHeight
                                > node.clientHeight + 12
                            );
                        })
                        .map(node => {
                            const style =
                                getComputedStyle(node);
                            const rect =
                                node.getBoundingClientRect();

                            const known =
                                node.matches(
                                    '.artdeco-modal__content,'
                                    + '.jobs-easy-apply-content,'
                                    + '.jobs-easy-apply-modal__content,'
                                    + '[data-test-modal-content],'
                                    + '[class*="modal__content"],'
                                    + '[class*="easy-apply"][class*="content"]'
                                );

                            const overflow =
                                /auto|scroll|overlay/.test(
                                    style.overflowY
                                );

                            const containsAnchor =
                                node.contains(anchor);

                            return {
                                node,
                                score:
                                    (
                                        known
                                            ? 1000000
                                            : 0
                                    )
                                    + (
                                        containsAnchor
                                            ? 700000
                                            : 0
                                    )
                                    + (
                                        overflow
                                            ? 400000
                                            : 0
                                    )
                                    + rect.width
                                        * rect.height
                            };
                        })
                        .sort(
                            (a, b) =>
                                b.score - a.score
                        );

                    const scroll =
                        candidates[0]?.node
                        || null;

                    if (scroll) {
                        scroll.setAttribute(
                            'data-yaa-apply-scroll',
                            'active'
                        );
                    }

                    return Boolean(scroll);
                }
                """
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_scroll_apply_surface_to_bottom")

        anchor = root.locator(
            '[data-yaa-scroll-anchor="active"]'
        ).first

        try:
            box = (
                anchor.bounding_box()
                if anchor.count()
                else root.bounding_box()
            )
        except Exception:  # noqa: BLE001
            box = None

        if not box:
            return

        # İmleç CV kartının/başvuru panelinin orta kısmında kalır.
        mouse_x = (
            float(box["x"])
            + float(box["width"]) * 0.45
        )
        mouse_y = (
            float(box["y"])
            + float(box["height"]) * 0.55
        )

        try:
            self.page.mouse.move(
                mouse_x,
                mouse_y,
            )
        except Exception:  # noqa: BLE001
            return

        unchanged_rounds = 0

        for _ in range(12):
            try:
                before = root.evaluate(
                    r"""
                    el => {
                        const scroll =
                            document.querySelector(
                                '[data-yaa-apply-scroll="active"]'
                            );
                        if (!scroll) {
                            return {
                                exists: false,
                                top: 0,
                                bottom: false
                            };
                        }

                        return {
                            exists: true,
                            top: scroll.scrollTop,
                            bottom:
                                scroll.scrollTop
                                + scroll.clientHeight
                                >= scroll.scrollHeight
                                - 5
                        };
                    }
                    """
                )
            except Exception:  # noqa: BLE001
                before = {
                    "exists": False,
                    "top": 0,
                    "bottom": False,
                }

            if before.get("bottom"):
                self._mark_activity(
                    "tek sayfalı başvuru paneli aşağı kaydırıldı"
                )
                return

            # Gerçek kullanıcı hareketi gibi, CV alanının üzerinden wheel.
            self.page.mouse.wheel(
                0,
                850,
            )
            self.page.wait_for_timeout(
                180
            )

            try:
                after = root.evaluate(
                    r"""
                    el => {
                        const scroll =
                            document.querySelector(
                                '[data-yaa-apply-scroll="active"]'
                            );
                        if (!scroll) {
                            return {
                                exists: false,
                                top: 0,
                                bottom: false
                            };
                        }

                        return {
                            exists: true,
                            top: scroll.scrollTop,
                            bottom:
                                scroll.scrollTop
                                + scroll.clientHeight
                                >= scroll.scrollHeight
                                - 5
                        };
                    }
                    """
                )
            except Exception:  # noqa: BLE001
                after = {
                    "exists": False,
                    "top": 0,
                    "bottom": False,
                }

            if after.get("bottom"):
                self._mark_activity(
                    "tek sayfalı başvuru paneli aşağı kaydırıldı"
                )
                return

            moved = (
                float(after.get("top") or 0)
                > float(before.get("top") or 0)
                + 1
            )

            if moved:
                unchanged_rounds = 0
                continue

            unchanged_rounds += 1

            # Wheel hareketi DOM tarafından yutulursa aynı modal alanını
            # doğrudan bir kademe ilerlet.
            try:
                forced = root.evaluate(
                    r"""
                    el => {
                        const scroll =
                            document.querySelector(
                                '[data-yaa-apply-scroll="active"]'
                            );
                        if (!scroll) return false;

                        const before =
                            scroll.scrollTop;

                        scroll.scrollTop = Math.min(
                            scroll.scrollTop
                            + Math.max(
                                500,
                                scroll.clientHeight
                                * 0.85
                            ),
                            scroll.scrollHeight
                        );

                        scroll.dispatchEvent(
                            new Event(
                                'scroll',
                                {bubbles: true}
                            )
                        );

                        return (
                            scroll.scrollTop
                            > before + 1
                        );
                    }
                    """
                )
            except Exception:  # noqa: BLE001
                forced = False

            if forced:
                unchanged_rounds = 0
                self.page.wait_for_timeout(
                    150
                )
                continue

            if unchanged_rounds >= 3:
                break

        self._mark_activity(
            "tek sayfalı başvuruda scroll denendi"
        )

    def _scroll_field_into_apply_view(
        self,
        root: Locator,
        key: str,
    ) -> None:
        """Sorunun kontrolünü modalın görünür orta bölümüne getirir."""
        try:
            root.evaluate(
                r"""
                (el, fieldKey) => {
                    const target = el.querySelector(
                        `[data-yaa-field="${CSS.escape(fieldKey)}"]`
                    );
                    if (!target) return false;

                    const scroll =
                        el.querySelector(
                            '[data-yaa-apply-scroll="active"]'
                        )
                        || [
                            el,
                            ...el.querySelectorAll('*')
                        ].find(node =>
                            node.scrollHeight
                            > node.clientHeight + 6
                            && ['auto', 'scroll', 'overlay']
                                .includes(
                                    getComputedStyle(node).overflowY
                                )
                        );

                    if (!scroll) return false;

                    const targetRect =
                        target.getBoundingClientRect();
                    const scrollRect =
                        scroll.getBoundingClientRect();

                    const desired =
                        scroll.scrollTop
                        + targetRect.top
                        - scrollRect.top
                        - Math.max(
                            50,
                            scroll.clientHeight * 0.22
                        );

                    scroll.scrollTop = Math.max(
                        0,
                        desired
                    );
                    scroll.dispatchEvent(
                        new Event(
                            'scroll',
                            {bubbles: true}
                        )
                    );
                    return true;
                }
                """,
                key,
            )
            self.page.wait_for_timeout(180)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_scroll_field_into_apply_view")

    def _click_action_and_wait(self, root: Locator, action: str, before_stage: str, job_id: str, step_no: int) -> None:
        before_fingerprint = self._root_fingerprint(root)
        button = self._find_action_button(root, action)
        if button is None:
            raise ManualIntervention(
                f"{action.title()} butonu bulunamadı. Debug: {self._save_debug(job_id, f'step_{step_no}_{action}_missing')}"
            )
        print(
            f"    {action.title()} tıklanıyor..."
        )
        self._click(
            button,
            action.title(),
        )
        self._mark_activity(
            f"{action} tıklandı"
        )

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self._check_inactivity_timeout()

            if self._submission_success():
                return
            new_root = self._apply_root()
            if new_root is None:
                self.page.wait_for_timeout(180)
                continue
            new_stage = self._detect_stage(new_root)
            new_fingerprint = self._root_fingerprint(new_root)

            if new_stage == "QUESTIONS":
                invalid_fields = self._question_form_runner().missing_required(
                    new_root
                )
                if invalid_fields:
                    # Review/Next tıklaması doğrulama hatalarını görünür yaptı.
                    # Aynı sayfayı yeniden doldurmak için döngüye geri dön.
                    return

            if (
                new_stage != before_stage
                or (
                    new_fingerprint
                    and new_fingerprint
                    != before_fingerprint
                )
            ):
                obs.event(
                    "apply.action",
                    action=action,
                    stage_before=before_stage,
                    stage_after=new_stage,
                    advanced=True,
                )
                self._mark_activity(
                    f"{before_stage} adımı ilerledi"
                )
                return
            self.page.wait_for_timeout(220)
        raise ManualIntervention(
            f"{action.title()} tıklandı fakat form ilerlemedi. Debug: {self._save_debug(job_id, f'step_{step_no}_{action}_stuck')}"
        )

    def _root_fingerprint(self, root: Locator) -> str:
        try:
            return str(root.evaluate(
                r"""el=>{
                    const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                    const p=el.querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow')||'';
                    const heading=[...el.querySelectorAll('h1,h2,h3,legend')].map(x=>clean(x.innerText)).find(Boolean)||'';
                    return `${p}|${heading}|${clean(el.innerText).slice(0,700)}`;
                }"""
            ))
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _file_input_wants(node: Locator, hint: str, kind: str) -> bool:
        """Decide what a file control is for before putting anything in it.

        An Easy Apply step can carry a Photo control, a Resume control and a
        Cover Letter control at once. Picking "the first one that is not the
        cover letter" put the CV into the Photo box, which the site then
        rejected as the wrong format. Match on what the control asks for, and
        refuse anything that wants an image.
        """
        text = str(hint or "")
        try:
            accept = str(node.get_attribute("accept") or "").casefold()
        except Exception:  # noqa: BLE001
            accept = ""

        wants_image = (
            "image/" in accept
            or any(ext in accept for ext in (".jpg", ".jpeg", ".png", ".gif"))
        ) and not any(ext in accept for ext in (".pdf", ".doc", ".docx"))
        if wants_image:
            return False
        if any(word in text for word in ("photo", "picture", "avatar", "fotograf", "foto")):
            return False

        if kind == "cover":
            return "cover" in text
        # A resume control either says so, or accepts documents and says
        # nothing about being a cover letter.
        if "cover" in text:
            return False
        if any(word in text for word in ("resume", "cv", "curriculum", "lebenslauf", "özgeçmiş")):
            return True
        return any(ext in accept for ext in (".pdf", ".doc", ".docx"))

    def _resume_file_path(self, filename: str) -> Path | None:
        """Locate a CV on disk by name, wherever the account keeps them."""
        name = str(filename or "").strip()
        if not name:
            return None
        root = Path(__file__).resolve().parents[1]
        configured = str(
            (self.config.get("linkedin", {}).get("resumes", {}) or {}).get("folder", "")
        ).strip()
        folders = [Path(configured)] if configured else []
        folders += [
            root / "assets",
            root / "assets" / "resumes",
            Path.home() / "Desktop",
            Path.home() / "Documents",
        ]
        for folder in folders:
            try:
                candidate = folder / name
                if candidate.is_file():
                    return candidate
            except Exception:  # noqa: BLE001
                continue
        return None

    def _upload_resume_file(self, root: Locator, filename: str) -> bool:
        """Attach a CV through the step's own file input. Never raises."""
        path = self._resume_file_path(filename)
        if path is None:
            return False
        try:
            uploads = root.locator('input[type="file"]')
            for index in range(uploads.count()):
                node = uploads.nth(index)
                try:
                    hint = str(node.evaluate(
                        """el => {
                          const near = el.closest('div,section,fieldset');
                          return ((near ? near.innerText : '') + ' '
                            + (el.getAttribute('name') || '') + ' '
                            + (el.getAttribute('id') || '')).toLowerCase();
                        }"""
                    ) or "")
                except Exception:  # noqa: BLE001
                    continue
                if not self._file_input_wants(node, hint, "resume"):
                    continue
                node.set_input_files(str(path))
                self.page.wait_for_timeout(1500)
                return True
        except Exception as exc:  # noqa: BLE001
            print(f"    ! CV yüklenemedi: {type(exc).__name__}: {exc}")
        return False

    def _attach_cover_letter(self, root: Locator, job: JobContext) -> None:
        """Upload a cover letter when the Easy Apply step asks for one.

        Easy Apply forms hosted by Greenhouse and Lever put a required cover
        letter next to the resume. Nothing here handled it, so the step could
        never be completed and the application stopped at "A cover letter is
        required". The letter itself is chosen by the same selector the
        external engine already uses, so both paths send the same document.
        """
        try:
            uploads = root.locator('input[type="file"]')
            total = uploads.count()
            if not total:
                return

            path = self._cover_letter_path(job)
            if path is None:
                return

            # The resume control is the first file input on the step; the cover
            # letter is the one whose own surroundings mention it.
            for index in range(total):
                node = uploads.nth(index)
                try:
                    hint = str(node.evaluate(
                        """el => {
                          const near = el.closest('div,section,fieldset');
                          return ((near ? near.innerText : '') + ' '
                            + (el.getAttribute('name') || '') + ' '
                            + (el.getAttribute('id') || '')).toLowerCase();
                        }"""
                    ) or "")
                except Exception:  # noqa: BLE001
                    continue
                if not self._file_input_wants(node, hint, "cover"):
                    continue
                node.set_input_files(str(path))
                self.page.wait_for_timeout(900)
                self._mark_activity(f"Cover letter yuklendi: {path.name}")
                print(f"    Cover letter yüklendi: {path.name}")
                return
        except Exception as exc:  # noqa: BLE001 - never fail an apply for this
            print(f"    ! Cover letter eklenemedi: {type(exc).__name__}: {exc}")

    def _cover_letter_path(self, job: JobContext) -> Path | None:
        """Use the same job-specific letter as external ATS applications."""
        from .job_cover_letter import prepare_letter

        letter = prepare_letter(
            root=Path(__file__).resolve().parents[1],
            company=job.company, title=job.title,
            description=self._job_description(job.job_id),
            location=str(getattr(job, "location", "") or ""),
        )
        return letter.docx if letter else None

    def _select_resume(self, root: Locator, choice: ResumeChoice) -> None:
        """CV'yi yalnızca görünen tam dosya adına göre seç."""
        preferred = choice.filename
        fresh_root = self._wait_for_apply_root(timeout=5) or root

        # Önce tam dosya adı görünen öğeyi bul.
        filename_nodes = fresh_root.get_by_text(preferred, exact=True)
        visible_nodes: list[Locator] = []

        for i in range(filename_nodes.count()):
            node = filename_nodes.nth(i)
            try:
                if node.is_visible():
                    visible_nodes.append(node)
            except Exception:
                continue

        if not visible_nodes:
            # LinkedIn bazen dosya adını iç içe span'lara bölebiliyor.
            # Bu durumda yalnızca metni tam eşleşen en küçük görünür öğeyi bul.
            marker = fresh_root.evaluate(
                r"""
                (root, wanted) => {
                    const norm = value =>
                        String(value || '').replace(/\s+/g, ' ').trim().toLowerCase();
                    const wantedNorm = norm(wanted);
                    const matches = [];

                    for (const node of root.querySelectorAll('*')) {
                        if (norm(node.textContent) !== wantedNorm) continue;
                        const rect = node.getBoundingClientRect();
                        const style = getComputedStyle(node);
                        if (
                            rect.width <= 0 ||
                            rect.height <= 0 ||
                            style.display === 'none' ||
                            style.visibility === 'hidden'
                        ) continue;
                        matches.push({node, area: rect.width * rect.height});
                    }

                    if (!matches.length) return false;
                    matches.sort((a, b) => a.area - b.area);
                    matches[0].node.setAttribute(
                        'data-yaa-exact-resume-name',
                        'target'
                    );
                    return true;
                }
                """,
                preferred,
            )
            if marker:
                visible_nodes = [
                    fresh_root.locator(
                        '[data-yaa-exact-resume-name="target"]'
                    ).first
                ]

        if not visible_nodes:
            available = fresh_root.evaluate(
                r"""
                root => {
                    const found = [];
                    const regex = /[A-Za-z0-9À-ž_(). -]+\.pdf/gi;
                    for (const node of root.querySelectorAll('*')) {
                        const text = String(node.textContent || '');
                        const names = text.match(regex) || [];
                        for (const name of names) {
                            const clean = name.replace(/\s+/g, ' ').trim();
                            if (clean && !found.includes(clean)) found.push(clean);
                        }
                    }
                    return found.slice(0, 20);
                }
                """
            )
            # A CV that LinkedIn has never seen has no card to click. When the
            # file exists locally, upload it instead of stopping the run - this
            # is how the Turkish CV reaches an account that only has the
            # standard one stored.
            if self._upload_resume_file(fresh_root, preferred):
                self._mark_activity(f"CV yüklendi: {preferred}")
                print(f"    CV listede yoktu, yüklendi: {preferred}")
                return
            raise ManualIntervention(
                f"Beklenen CV bulunamadı: {preferred}. Görülenler: "
                f"{', '.join(available or []) or 'okunamadı'}"
            )

        # Tam dosya adı öğesinden yukarı çıkıp yalnızca bu CV'ye ait radio
        # kontrolünü içeren en yakın kartı bul.
        selected_card: Locator | None = None
        selected_radio: Locator | None = None
        selected_name: Locator | None = None

        for filename_node in visible_nodes:
            try:
                card = filename_node.locator(
                    "xpath=ancestor::*["
                    ".//input[@type='radio'] or .//*[@role='radio']"
                    "][1]"
                )
                if not card.count():
                    continue

                card = card.first
                radio = card.locator(
                    'input[type="radio"], [role="radio"]'
                ).first
                if not radio.count():
                    continue

                selected_card = card
                selected_radio = radio
                selected_name = filename_node
                break
            except Exception:
                continue

        if (
            selected_card is None
            or selected_radio is None
            or selected_name is None
        ):
            raise ManualIntervention(
                f"CV bulundu fakat seçim kontrolü bulunamadı: {preferred}"
            )

        # Zaten seçiliyse tekrar tıklama.
        is_selected = False
        try:
            if selected_radio.get_attribute("type") == "radio":
                is_selected = selected_radio.is_checked()
            else:
                is_selected = (
                    selected_radio.get_attribute("aria-checked") == "true"
                )
        except Exception:
            is_selected = False

        if not is_selected:
            # Sağdaki radio/download alanına değil, soldaki tam dosya adına tıkla.
            try:
                selected_name.click(force=True, timeout=4_000)
            except Exception:
                try:
                    name_box = selected_name.bounding_box()
                    if not name_box:
                        raise RuntimeError("Dosya adı koordinatı okunamadı")
                    self.page.mouse.click(
                        float(name_box["x"]) + float(name_box["width"]) / 2,
                        float(name_box["y"]) + float(name_box["height"]) / 2,
                    )
                except Exception:
                    # Son fallback yine kartın sol tarafıdır; sağdaki download/radio
                    # alanına kesinlikle basılmaz.
                    card_box = selected_card.bounding_box()
                    if not card_box:
                        raise ManualIntervention(
                            f"CV kartı tıklanamadı: {preferred}"
                        )
                    selected_card.click(
                        position={
                            "x": min(180, max(70, float(card_box["width"]) * 0.32)),
                            "y": max(8, float(card_box["height"]) / 2),
                        },
                        timeout=4_000,
                    )

        self.page.wait_for_timeout(400)
        self._mark_activity(
            f"CV seçildi: {preferred}"
        )
        print(
            f"    CV seçildi: {preferred}"
        )

    def _question_form_runner(self) -> QuestionFormRunner:
        return QuestionFormRunner(
            page=self.page,
            db=self.db,
            answer_engine=self.answer_engine,
            root_provider=lambda: self._wait_for_apply_root(timeout=3),
            scroll_field=self._scroll_field_into_apply_view,
            mark_activity=self._mark_activity,
            consent_detector=self._is_application_consent_question,
        )

    # ------------------------------------------------------------------
    # Questions
    # ------------------------------------------------------------------
    def _fill_questions(
        self,
        root: Locator,
        job: JobContext,
    ) -> None:
        self._question_form_runner().fill(root, job)

    @staticmethod
    def _is_application_consent_question(label: str) -> bool:
        value = normalize_text(label)

        consent_markers = (
            "personal data consent",
            "privacy notice",
            "privacy policy",
            "processing of my data",
            "processing of personal data",
            "process my personal data",
            "data processing consent",
            "consent to the processing",
            "consent to processing",
            "i have read understood and accepted",
            "i confirm i have read",
            "application privacy",
            "recruitment privacy",
            "candidate privacy",
            "gdpr consent",
            "consenso dati personali",
            "consenso al trattamento",
            "trattamento dei dati personali",
            "informativa sulla privacy",
            "consentement données personnelles",
            "consentement au traitement",
            "traitement de mes données",
            "avis de confidentialité",
            "einwilligung personenbezogene daten",
            "verarbeitung personenbezogener daten",
            "datenschutzerklärung",
            "toestemming persoonsgegevens",
            "verwerking van persoonsgegevens",
            "privacyverklaring",
            "consentimiento datos personales",
            "tratamiento de datos personales",
            "aviso de privacidad",
            "consentimento dados pessoais",
            "tratamento de dados pessoais",
            "aviso de privacidade",
            "kişisel veri onayı",
            "kişisel verilerin işlenmesi",
            "aydınlatma metni",
            "gizlilik bildirimi",
        )

        return any(marker in value for marker in consent_markers)

    # ------------------------------------------------------------------
    # Review, completion, metadata and safety
    # ------------------------------------------------------------------
    def _submit(self, root: Locator, job_id: str) -> str:
        if not bool(self.linkedin_cfg.get("auto_submit", True)):
            raise ManualIntervention("auto_submit kapalı")

        fresh_root = self._wait_for_apply_root(timeout=4) or root
        self._scroll_apply_surface_to_bottom(fresh_root)

        fresh_root = self._wait_for_apply_root(timeout=3) or fresh_root
        self._uncheck_follow_company(fresh_root)

        self.page.wait_for_timeout(250)
        fresh_root = self._wait_for_apply_root(timeout=3) or fresh_root
        self._scroll_apply_surface_to_bottom(fresh_root)

        button = self._find_action_button(fresh_root, "primary")
        if button is None:
            raise ManualIntervention(
                f"Sağ-alt gönderim butonu bulunamadı. Debug: "
                f"{self._save_debug(job_id, 'submit_missing')}"
            )

        # Independent of how this screen was classified: pressing Next and
        # reporting "başvuru gönderildi" tells the operator an application went
        # out that did not. Only the button LinkedIn marks as the submit button
        # sends one; an unmarked button is still trusted, because that variant
        # exists and has always worked.
        declared = self._declared_action(button)
        if declared in {"next", "review"}:
            raise ManualIntervention(
                f"Gönderim beklenirken {declared.title()} butonu bulundu; "
                f"başvuru gönderilmedi. Debug: "
                f"{self._save_debug(job_id, f'submit_button_is_{declared}')}"
            )

        obs.event("apply.submit_clicked")
        submit_started_at = time.monotonic()
        self._click(
            button,
            "Sağ-alt mavi gönderim butonu",
        )
        self._mark_activity(
            "başvuru gönderildi"
        )
        print(
            "    Başvuru gönderildi; "
            "başarı ekranı bekleniyor..."
        )

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                current_url = self.page.url.casefold()
            except Exception:
                current_url = ""

            post_apply_open = "/post-apply/" in current_url

            # LinkedIn bazen URL değişmeden önce popup'ı gösteriyor.
            popup_open = False
            try:
                popup_open = (
                    self.page.get_by_role(
                        "button",
                        name=re.compile(
                            r"^(not now|update profile|şimdi değil|"
                            r"simdi degil|nicht jetzt|pas maintenant|"
                            r"ahora no|non ora|niet nu)$",
                            re.I,
                        ),
                    ).count()
                    > 0
                )
            except Exception:
                popup_open = False

            if post_apply_open or popup_open or self._submission_success():
                # Önce popup'ı kapatmayı dene.
                self._dismiss_post_apply_popup()

                # Popup kapanmasa bile filtreli Jobs Search sayfasına dönmek
                # başarı ekranını kesin olarak temizler ve döngüyü sürdürür.
                try:
                    if self._left_search_page():
                        self.page.goto(
                            self.search_template_url,
                            wait_until="domcontentloaded",
                            timeout=45_000,
                        )
                        self.page.wait_for_timeout(700)
                except Exception as exc:  # noqa: BLE001
                    print(f"Başarı ekranından dönüş uyarısı: {exc}")

                self.search_page = self.page
                self._ensure_search_page()
                obs.event(
                    "apply.submit_confirmed",
                    confirmed_by="post_apply_url" if post_apply_open else ("popup" if popup_open else "success_marker"),
                    wait_ms=round((time.monotonic() - submit_started_at) * 1000),
                )
                print("    Başarı ekranı kapatıldı; sonraki ilana geçiliyor.")
                return "SUBMITTED"

            self.page.wait_for_timeout(150)

        raise ManualIntervention(
            f"Gönderim sonrası başarı doğrulanamadı. Debug: "
            f"{self._save_debug(job_id, 'submit_unconfirmed')}"
        )

    def _uncheck_follow_company(self, root: Locator) -> None:
        if bool(self.linkedin_cfg.get("follow_company", False)):
            return
        result = root.evaluate(
            r"""
            el=>{
                const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                let changed=false;
                for(const box of el.querySelectorAll('input[type="checkbox"],[role="checkbox"]')){
                    let text=box.getAttribute('aria-label')||'';
                    if(box.id){const l=el.querySelector(`label[for="${CSS.escape(box.id)}"]`);if(l)text+=' '+l.innerText;}
                    text+=' '+(box.closest('label')?.innerText||box.parentElement?.innerText||'');
                    if(!/follow|takip|folgen|suivre/.test(clean(text)))continue;
                    const checked=box.matches('input')?box.checked:box.getAttribute('aria-checked')==='true';
                    if(checked){(box.closest('label')||box).click();changed=true;}
                }
                return changed;
            }
            """
        )
        if result:
            print("    Follow company kapatıldı.")

    def _submission_success(self) -> bool:
        # Post-apply URL'si LinkedIn'in gönderimi kabul ettiğinin en güvenilir işareti.
        try:
            if "/post-apply/" in self.page.url.casefold():
                return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_submission_success")

        try:
            text = self.page.locator("body").inner_text(timeout=2_000)
        except Exception:  # noqa: BLE001
            return False

        normalized = normalize_text(text)
        success_markers = (
            "your application was sent",
            "application was sent to",
            "application submitted",
            "application sent",
            "your application has been submitted",
            "your application has been sent",
            "başvurunuz gönderildi",
            "bewerbung gesendet",
            "candidature envoyée",
            "solicitud enviada",
            "candidatura inviata",
            "sollicitatie verzonden",
        )
        return bool(DONE_RE.search(text)) or any(
            marker in normalized for marker in success_markers
        )

    def _already_applied(self) -> bool:
        """Check application state only in the selected right-hand job panel.

        The old implementation searched the entire page body. LinkedIn's left
        results list commonly contains unrelated cards labelled "Applied"; once
        the 2026 UI renamed the native action to plain "Apply", the button was
        no longer detected and those unrelated left-card labels caused false
        ALREADY_APPLIED results.
        """
        try:
            # A visible native application action is authoritative evidence that
            # the SELECTED job is still applicable, regardless of "Applied"
            # labels elsewhere in the results list.
            if self._find_easy_apply_button() is not None:
                return False

            return bool(
                self.page.evaluate(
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
                                && r.width > 0
                                && r.height > 0
                            );
                        };
                        const appliedRx =
                            /^(?:applied\b|you applied\b|application submitted\b|application sent\b|your application (?:was |has been )?(?:submitted|sent)\b|başvuruldu\b|başvurdun\b|bewerbung gesendet\b|candidature envoyée\b|candidature envoyee\b|solicitud enviada\b|candidatura inviata\b|sollicitatie verzonden\b|gesolliciteerd\b)/i;

                        // Only inspect compact visible text in the right-hand
                        // detail area. Left result cards must never influence
                        // the selected job's state.
                        const nodes = [
                            ...document.querySelectorAll(
                                'button,a,span,p,div,[role="status"]'
                            )
                        ].filter(visible);

                        for (const el of nodes) {
                            const r = el.getBoundingClientRect();
                            const centerX = r.left + r.width / 2;
                            const listRight = document.querySelector('[data-yaa-list-root]')
                                ?.getBoundingClientRect().right;
                            if (centerX < (listRight || innerWidth * 0.50)) continue;
                            if (r.top < 165 || r.top > Math.min(innerHeight - 10, 760)) {
                                continue;
                            }
                            // search-results UI: a wrapper spanning both panes
                            // centres right of the midline but holds the cards.
                            if (el.closest('[componentkey^="job-card-component-ref-"]')
                                || el.querySelector('[componentkey^="job-card-component-ref-"]')) continue;

                            const raw = String(
                                el.innerText || el.textContent || ''
                            );
                            for (const rawLine of raw.split(/\n+/)) {
                                const line = clean(rawLine);
                                if (!line || line.length > 110) continue;
                                if (/\bapplicants?\b/i.test(line)) continue;
                                if (appliedRx.test(line)) return true;
                            }
                        }
                        return false;
                    }
                    """
                )
            )
        except Exception:  # noqa: BLE001
            return False

    def _finish_post_apply(self, job_id: str) -> None:
        """Başvuru başarı ekranını kapatıp aynı Jobs Search akışına geri dön."""

        # LinkedIn başarı popup'ını ve post-apply URL'sini birkaç saniye gecikmeli
        # gösterebiliyor. Kısa süre bekleyip popup görünürse kapat.
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            try:
                body_text = self.page.locator("body").inner_text(timeout=1_000)
            except Exception:
                body_text = ""

            if DONE_RE.search(body_text) or "/post-apply/" in self.page.url.casefold():
                break
            self.page.wait_for_timeout(200)

        self._dismiss_post_apply_popup()

        # Başarı ekranı URL'yi /jobs/search/post-apply/... olarak değiştirebilir.
        # Her durumda başta kilitlenen filtreli search URL'sine dön ve kaldığımız
        # liste konumunu geri yükle.
        try:
            if self._left_search_page():
                self.page.goto(
                    self.search_template_url,
                    wait_until="domcontentloaded",
                    timeout=45_000,
                )
                self.page.wait_for_timeout(700)
        except Exception as exc:  # noqa: BLE001
            print(f"Post-apply sonrası arama sayfasına dönüş uyarısı: {exc}")

        self.search_page = self.page
        self._ensure_search_page()

        # Soldaki liste kökünü tekrar işaretle ve önceki scroll konumunu geri yükle.
        try:
            self._scan_visible_cards()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_finish_post_apply")
        self._restore_list_scroll()

        # Başvuru gönderildi: ilanı listeden düşür ki bir daha karşımıza
        # çıkmasın. Yalnızca kartın X düğmesine JS ile basılır; karta veya
        # başlık bağlantısına asla tıklanmaz.
        self._dismiss_applied_card(job_id)

        print(f"Başarı penceresi kapatıldı; sonraki ilana geçiliyor. ({job_id})")

    def _dismiss_applied_card(self, job_id: str) -> None:
        """Başarıyla başvurulan ilanın kartındaki X düğmesine bas.

        Kartın kendisine tıklamak arama sayfasından çıkarır; bu yüzden
        yalnızca kart içindeki dismiss düğmesi doğrudan JS ile tıklanır.

        LinkedIn sol listeyi sanallaştırıyor: görünür alanın dışında kalan ilan
        DOM'da `<li data-occludable-job-id="...">` boş kabuğu olarak duruyor ve
        X düğmesi o anda hiç yok. Tek seferlik arama bu yüzden başvuruların
        çoğunda boşa çıkıyordu. Kart bulunup içi boş çıktığında listeyi o kartın
        üzerine kaydırıp LinkedIn'in kartı doldurmasını bekliyoruz. Düğme yine
        bulunamazsa sessizce geçilir: bu bir kolaylık, akışın şartı değil.
        """
        wanted = str(job_id or "").strip()
        if not wanted:
            return

        status = "no_card"
        deadline = time.monotonic() + 4
        while True:
            try:
                result = dict(
                    self.page.evaluate(
                        r"""
                        wanted => {
                          const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                          const idOf = node => {
                            const probes = [
                              node.getAttribute('data-job-id'),
                              node.getAttribute('data-occludable-job-id'),
                              node.getAttribute('data-entity-urn'),
                              node.getAttribute('componentkey'),
                              node.querySelector('a[href]')?.getAttribute('href') || ''
                            ].filter(Boolean).join(' ');
                            for (const rx of [/\/jobs\/view\/(\d+)/i,
                                              /[?&](?:currentJobId|jobId)=(\d+)/i,
                                              /jobPosting:(\d+)/i,
                                              /job-card-component-ref-(\d+)/i,
                                              /(?:^|\s)(\d{6,})(?:\s|$)/]) {
                              const m = probes.match(rx);
                              if (m) return m[1];
                            }
                            return '';
                          };
                          const dismissRx = new RegExp(
                            'dismiss|hide|not interested|remove|'
                            + 'kaydetme|gizle|ilgilenmiyorum|reddet|kald' + String.fromCharCode(305) + 'r|'
                            + 'ausblenden|verbergen|nicht interessiert|'
                            + 'masquer|ignorer|pas int|'
                            + 'descartar|ocultar|no me interesa|'
                            + 'nascondi|non mi interessa', 'i'
                          );
                          const labelOf = button => clean(
                            (button.getAttribute('aria-label') || '') + ' '
                            + (button.getAttribute('title') || '') + ' '
                            + (button.innerText || '')
                          );
                          const cards = [...document.querySelectorAll(
                            'li,[role="listitem"],article,.job-card-container,'
                            + '[data-job-id],[data-occludable-job-id],'
                            + '[role="button"][componentkey^="job-card-component-ref-"]'
                          )].filter(node => idOf(node) === wanted);
                          if (!cards.length) return {status: 'no_card'};

                          for (const card of cards) {
                            const buttons = [...card.querySelectorAll('button')]
                              .filter(button => dismissRx.test(labelOf(button)));
                            if (!buttons.length) continue;
                            // Olculebilir dugme varsa onu sec; hover ile acilan
                            // gizli dugmeye de JS click islemi gecer.
                            const sized = buttons.find(button => {
                              const rect = button.getBoundingClientRect();
                              return rect.width >= 4 && rect.height >= 4;
                            });
                            const target = sized || buttons[0];
                            const label = labelOf(target).slice(0, 60) || 'dismiss';
                            target.click();
                            return {status: 'clicked', label: label, hidden: !sized};
                          }

                          // Kart var ama icinde hic dugme yok: sanal liste onu
                          // bosaltmis. Listeyi kartin uzerine kaydir ve birak
                          // LinkedIn doldursun; cagiran taraf tekrar deniyor.
                          const card = cards[0];
                          let root = document.querySelector('[data-yaa-list-root="active"]');
                          if (!root) {
                            for (let node = card.parentElement;
                                 node && node !== document.body;
                                 node = node.parentElement) {
                              const style = getComputedStyle(node);
                              if (node.scrollHeight > node.clientHeight + 40
                                  && /auto|scroll|overlay/.test(style.overflowY)) {
                                root = node;
                                break;
                              }
                            }
                          }
                          if (!root || !root.contains(card)) return {status: 'no_button'};
                          const cardRect = card.getBoundingClientRect();
                          const rootRect = root.getBoundingClientRect();
                          const delta = (cardRect.top - rootRect.top) - root.clientHeight / 3;
                          if (Math.abs(delta) < 2) return {status: 'no_button'};
                          root.scrollTop += delta;
                          root.dispatchEvent(new Event('scroll', {bubbles: true}));
                          return {status: 'occluded'};
                        }
                        """,
                        wanted,
                    )
                    or {}
                )
            except Exception as exc:  # noqa: BLE001 - convenience only
                print(f"[DISMISS] kart X denemesi atlandı: {type(exc).__name__}")
                return

            status = str(result.get("status") or "no_card")
            if status == "clicked":
                self.page.wait_for_timeout(300)
                self._restore_list_scroll()
                print(
                    "[DISMISS] başvurulan ilan listeden düşürüldü "
                    f"({job_id}, {result.get('label') or 'dismiss'})"
                )
                return

            if time.monotonic() >= deadline:
                break
            self.page.wait_for_timeout(250)

        self._restore_list_scroll()
        print(
            f"[DISMISS] kartın X düğmesi bulunamadı ({job_id}, durum={status})"
        )

    def _restore_list_scroll(self) -> None:
        """Sol listeyi kaldığımız kaydırma konumuna geri getir."""
        if not self.list_scroll_top:
            return
        try:
            self.page.evaluate(
                """value => {
                    const root = document.querySelector(
                        '[data-yaa-list-root="active"]'
                    );
                    if (root) {
                        root.scrollTop = value;
                        root.dispatchEvent(
                            new Event('scroll', {bubbles: true})
                        );
                    }
                }""",
                self.list_scroll_top,
            )
            self.page.wait_for_timeout(250)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_restore_list_scroll")

    def _dismiss_post_apply_popup(self) -> None:
        """Başarı popup'ında Update profile yerine Not now veya X'e bas."""

        # İlk tercih: güvenli olan "Not now" düğmesi.
        not_now = self.page.get_by_role(
            "button",
            name=re.compile(
                r"^(not now|şimdi değil|simdi degil|nicht jetzt|"
                r"pas maintenant|ahora no|non ora|niet nu)$",
                re.I,
            ),
        )

        for i in range(not_now.count()):
            button = not_now.nth(i)
            try:
                if button.is_visible() and button.is_enabled():
                    button.click(force=True, timeout=3_000)
                    self.page.wait_for_timeout(350)
                    return
            except Exception:  # noqa: BLE001
                continue

        # Not now yoksa başarı metnini içeren merkezi popup'ı bul.
        success_node = self.page.get_by_text(DONE_RE).first
        modal: Locator | None = None

        try:
            if success_node.count() and success_node.is_visible():
                modal_candidates = (
                    success_node.locator("xpath=ancestor::*[@role='dialog'][1]"),
                    success_node.locator(
                        "xpath=ancestor::*[contains(@class,'artdeco-modal')][1]"
                    ),
                )
                for candidate in modal_candidates:
                    if candidate.count():
                        modal = candidate.first
                        break
        except Exception:  # noqa: BLE001
            modal = None

        # Popup içindeki Close/Dismiss/X düğmesi.
        if modal is not None:
            close_selectors = (
                'button[aria-label*="Dismiss" i]',
                'button[aria-label*="Close" i]',
                'button[data-test-modal-close-btn]',
            )
            for selector in close_selectors:
                close = modal.locator(selector)
                for i in range(close.count()):
                    button = close.nth(i)
                    try:
                        if button.is_visible():
                            button.click(force=True, timeout=3_000)
                            self.page.wait_for_timeout(350)
                            return
                    except Exception:  # noqa: BLE001
                        continue

            # Aria-label olmayan üst-sağ X için geometrik fallback.
            try:
                modal_box = modal.bounding_box()
                if modal_box:
                    buttons = modal.locator("button")
                    matches: list[tuple[float, Locator]] = []

                    for i in range(buttons.count()):
                        button = buttons.nth(i)
                        try:
                            if not button.is_visible():
                                continue
                            box = button.bounding_box()
                            if not box:
                                continue

                            cx = float(box["x"]) + float(box["width"]) / 2
                            cy = float(box["y"]) + float(box["height"]) / 2
                            right = float(modal_box["x"]) + float(modal_box["width"])
                            top = float(modal_box["y"])

                            # Popup'ın üst-sağ köşesindeki küçük buton.
                            if (
                                cx > right - 90
                                and cy < top + 90
                                and float(box["width"]) <= 60
                                and float(box["height"]) <= 60
                            ):
                                score = cx - cy
                                matches.append((score, button))
                        except Exception:  # noqa: BLE001
                            continue

                    if matches:
                        matches.sort(key=lambda item: item[0], reverse=True)
                        matches[0][1].click(force=True, timeout=3_000)
                        self.page.wait_for_timeout(350)
                        return
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_dismiss_post_apply_popup")

        # Son fallback: başarı popup'ı açıkken Escape yalnızca popup'ı kapatır.
        try:
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(250)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_dismiss_post_apply_popup")

    def _close_apply_surface_if_open(self) -> None:
        self._mark_activity(
            "başvuru penceresi kapatılıyor"
        )
        root = self._apply_root()
        if root is None:
            return
        # Prefer Done/Close inside the modal. This never touches left-card X controls.
        buttons = root.locator("button")
        for i in range(buttons.count()):
            button = buttons.nth(i)
            try:
                label = " ".join(filter(None, [button.inner_text().strip(), button.get_attribute("aria-label") or ""]))
                if re.search(r"^(done|close|finish|kapat|fertig|schließen)$", label, re.I):
                    button.click(force=True)
                    return
            except Exception:  # noqa: BLE001
                continue
        close = root.locator('button[aria-label*="Dismiss" i],button[aria-label*="Close" i],button[data-test-modal-close-btn]').first
        try:
            if close.count():
                close.click(force=True)
                self.page.wait_for_timeout(150)
                discard = self.page.get_by_role("button", name=re.compile(r"discard|abandon|vazgeç|verwerfen", re.I)).first
                if discard.count() and discard.is_visible():
                    discard.click(force=True)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_apply_surface_if_open")

    def _read_selected_job_metadata(self, card: dict[str, Any]) -> dict[str, str]:
        title = str(card.get("title") or "")
        company = str(card.get("company") or "")
        location = str(card.get("location") or "")
        # The detail pane's own title: a /jobs/view/<id> link in the 2026-09
        # UI, the h1 in the old one. Any h2 on the right half was taken before,
        # and the new pane has many ("People you can reach out to", "Are these
        # results helpful?") -- that text went to the AI and the cover letter
        # as the job title.
        try:
            found = self.page.evaluate(
                r"""jobId => {
                    const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                    const ok = el => {
                        const r = el.getBoundingClientRect(), t = clean(el.innerText);
                        return r.width > 0 && r.x > innerWidth * 0.4 && t.length > 3 && t.length < 180;
                    };
                    const link = [...document.querySelectorAll(`a[href*="/jobs/view/${jobId}"]`)].find(ok);
                    if (link) return clean(link.innerText);
                    const h1 = [...document.querySelectorAll('h1')].find(ok);
                    return h1 ? clean(h1.innerText) : '';
                }""",
                str(card.get("job_id") or ""),
            )
            if found:
                title = str(found)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_read_selected_job_metadata")
        # Card data is the reliable source for location and company. The selected
        # detail pane can include recruiter/company cards with misleading text.
        return {"title": title, "company": company, "location": location}

    def _stop_on_security_page(self) -> None:
        try:
            text = normalize_text(self.page.locator("body").inner_text(timeout=2_000))
        except Exception:  # noqa: BLE001
            return
        markers = (
            "security verification", "verify your identity", "captcha", "unusual activity",
            "application limit", "daily limit", "temporarily restricted", "account restricted",
            "easy apply is temporarily paused", "applying at a fast pace",
        )
        if any(marker in text for marker in markers):
            raise StopAutomation("LinkedIn güvenlik/limit ekranı tespit edildi")

    @staticmethod
    def _click(locator: Locator, description: str) -> None:
        """Kontrole doğrudan tıklar; sayfa seviyesinde scroll yapmaz."""
        try:
            locator.click(timeout=7_000)
        except Exception:
            try:
                locator.click(timeout=4_000, force=True)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"{description} tıklanamadı: {exc}") from exc

    def _save_debug(self, job_id: str, reason: str) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        base = self.debug_dir / f"{stamp}_{job_id}_{reason}"
        try:
            self.page.screenshot(path=str(base.with_suffix(".png")), full_page=True)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_save_debug")
        try:
            base.with_suffix(".html").write_text(self.page.content(), encoding="utf-8")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_save_debug")
        payload = {
            "job_id": job_id,
            "reason": reason,
            "url": self.page.url,
            "time": datetime.now().isoformat(timespec="seconds"),
        }
        base.with_suffix(".json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        # Every one of the 12 call sites is a failure point -- an unrecognised
        # stage, a vanished apply root, a submit that never confirmed. Logging
        # here instead of at each `raise` covers all of them from one place and
        # ties the JSONL record to the .png/.html bundle by path.
        obs.event(
            "apply.debug_capture",
            level="WARNING",
            reason=reason,
            url=self.page.url,
            bundle=str(base.with_suffix(".json")),
        )
        return base.with_suffix(".json")
