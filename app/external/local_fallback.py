from __future__ import annotations

from app import applicant

import contextlib
import json
import re
import os
import signal
import threading
import time
from pathlib import Path
from urllib.parse import urlparse, urlsplit, unquote
from typing import Any

from playwright.sync_api import BrowserContext, Page

from .unattended import LoopBreak
from .database import ExternalDatabase
from .models import ExternalJob
from .manual_tabs import (
    HOME_REGION,
    TAB_ATS_APPLICATION,
    TAB_CAREER_JOB,
    TAB_IGNORE,
    TAB_LINKEDIN_JOB,
    TAB_UNKNOWN,
    canonical_job_url,
    inspect_open_tab,
    linkedin_job_id,
)
from .manual_pause import ManualPauseController
from .ats_router import detect_ats
from .local_engine.answer_engine import play_soft_alert
from ..job_cover_letter import role_title
from .local_engine.ats.router import build_adapter
from .local_engine.config import AppConfig
from .local_engine.database import Database as LocalMemoryDatabase
from .local_engine.utils import normalize_text, stable_hash
from .local_engine.ai.config import load_ai_config
from .local_engine.ai.runtime import RecoveryCoordinator, RecoveryRequest
from .local_engine.debug_capture import DebugCapture
from .local_engine.dom_utils import capture_png, has_security_challenge
from .local_engine.exceptions import (
    ApplicationTimeout,
    HotSkip,
    RegistrationPassRequested,
    LocationBlocked,
    ManualCheckpoint,
    ManualResumeRestart,
    SkipCurrentJob,
)
from .local_engine.location_block import LOCATION_BLOCK_STATUS, detect_location_block
from .local_engine.probe.surface import application_form_open
from .local_engine.models import JobContext
from .local_engine.manual_security import (
    EMAIL_VERIFICATION_CODES,
    SECURITY_CHECKPOINT_CODES,
    wait_for_security_clearance,
)
from .local_engine.profile import ProfileStore
from .local_engine.submission_state import SubmissionSuccessDetector, SuccessEvidence
from .local_engine.utils import timed_console_input
from .. import obs
from app.browser import background_page


def _general_letter() -> str:
    """The plain letter used when the applicant has added none of their own."""
    skills = [str(k).replace("_", " ") for k in list(applicant.profile().get("skills_years") or {})[:8]]
    work = [f"{row.get('job_title') or 'my role'} at {row.get('company')}" for row in applicant.records("work_experience")[:2] if row.get("company")]
    place = applicant.home_place()
    lines = [
        "Dear Hiring Manager,",
        "I am applying for the {{position}} opportunity at {{company}}. " + applicant.summary_line(),
        (f"I have worked as {applicant.joined(work, 'and')}." if work else "")
        + (f" My day-to-day work covers {applicant.joined(skills, 'and')}." if skills else ""),
        (f"I am based in {place}. " if place else "")
        + f"I {applicant.start_phrase()}.",
        "Thank you for considering my application.",
        "Kind regards,\n{{full_name}}",
    ]
    return "\n\n".join(line.strip() for line in lines if line.strip()) + "\n"



_MAINTENANCE_URL = re.compile(r"maintenance[-_]?page|/maintenance(?:[/?#]|$)|/\w{0,12}maintenance\.html?\b", re.I)
#: The page's own line that the site is down (Cezanne/occupop: "Offline for
#: maintenance ... Please check back with us in an hour", 2026-11-14).
_MAINTENANCE_LINE = re.compile(
    r"^\s*(?:(?:we are |we're |site is |currently )?(?:offline|down) for (?:scheduled )?maintenance"
    r"|(?:scheduled|planned) maintenance in progress"
    r"|.{0,40}\bis currently undergoing (?:some )?(?:essential|scheduled|planned) (?:updates|maintenance)"
    r"|(?:wir f[uü]hren|aufgrund von) wartungsarbeiten.{0,60}"
    r"|en (?:cours de )?maintenance)\b.{0,80}$",
    re.I,
)


def _operator_job(job_id: str) -> bool:
    """Did the operator hand this job in by name? Then their choice beats the
    title filter (2026-12-17: Cisco "Solutions Engineer" the applicant listed themselves was
    skipped as off-profile). List: data/external_runtime/operator_jobs.json."""
    try:
        path = Path(__file__).resolve().parents[2] / "data" / "external_runtime" / "operator_jobs.json"
        return str(job_id) in {str(x) for x in json.loads(path.read_text(encoding="utf-8"))}
    except Exception:  # noqa: BLE001 - no list, no exception
        return False


def unattended_beat() -> None:
    """The unattended heartbeat, from a wait the person is part of."""
    from .unattended import beat

    beat()


def _workday_down_behind_not_found(page, text: str) -> bool:
    """Workday draws "Page not found" for live jobs while its servers are down.

    The page's own data address tells: it forwards to the maintenance page.
    A live SRE job was closed for good that way (2026-12-26).
    """
    from urllib.parse import urlsplit
    at = urlsplit(str(getattr(page, "url", "") or ""))
    host = (at.hostname or "").lower()
    path = re.match(r"/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/[^?#]+?)(?:/apply.*)?$", at.path or "")
    if not host.endswith(".myworkdayjobs.com") or not path or not re.search(
            r"(?i)page (?:not found|you are looking for)", text[:1500]):
        return False
    try:
        reply = page.context.request.get(
            f"https://{host}/wday/cxs/{host.split('.')[0]}/{path.group(1)}{path.group(2)}",
            headers={"Accept": "application/json"}, timeout=12_000)
        return bool(_MAINTENANCE_URL.search(str(reply.url or "")) or reply.status >= 500)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_workday_down_behind_not_found")
        return False


def _behind_bot_check(page) -> bool:
    """The whole page is a bot check: a short notice and nothing to fill in."""
    try:
        text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
        if len(text) > 1500 or page.locator("input:not([type=hidden]):visible, textarea:visible").count():
            return False
        # Imperva draws the notice in a frame over an empty page; the job was
        # filed "form tamam" on a login page never seen (2026-12-27).
        if len(text.strip()) < 200:
            from .local_engine.probe.vendor_frames import app_frames
            for frame in app_frames(page):
                if frame is not page.main_frame:
                    try:
                        text += "\n" + str(frame.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
                    except Exception:  # noqa: BLE001 - a frame that is gone says nothing
                        continue
        return bool(re.search(
            r"(?i)additional security check is required|verify that an actual human|performing security verification|verify(?:ing)? (?:that )?you are (?:not a bot|human)|"
            r"checking (?:if the site connection is secure|your browser)", text))
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_behind_bot_check")
        return False


def _page_in_maintenance(page) -> bool:
    """The page is a maintenance notice: by its address or its own sentence."""
    try:
        if _MAINTENANCE_URL.search(str(getattr(page, "url", "") or "")):
            return True
        text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
    except Exception:  # noqa: BLE001
        return False
    if _workday_down_behind_not_found(page, text):
        return True
    # The site's name is gone from DNS (iCIMS tenants, 2026-12-27).
    if str(getattr(page, "url", "") or "").startswith("chrome-error://") and re.search(r"ERR_NAME_NOT_RESOLVED|DNS_PROBE_|DNS address could not be found", text):
        return True
    # A GATEWAY ERROR IS A SERVER HICCUP, NOT A MISSING FORM. SuccessFactors
    # career sites (Hiab, Swiss Re) answered "504 Gateway Time-out / The server
    # didn't respond in time"; the job ended as application_entry_not_found
    # (2026-11-17). One reload; still down = rest the job like maintenance.
    if len(text.strip()) < 1200 and _GATEWAY_ERROR.search(text):
        try:
            page.reload(wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(4_000)
            text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
        except Exception:  # noqa: BLE001
            return True
        if len(text.strip()) < 1200 and _GATEWAY_ERROR.search(text):
            return True
    return any(_MAINTENANCE_LINE.search(line) for line in text.splitlines()[:40] if line.strip())


_GATEWAY_ERROR = re.compile(
    r"\b50[234]\b.{0,20}(?:gateway time-?out|bad gateway|service (?:temporarily )?unavailable)"
    r"|the server didn'?t respond in time"
    # A CLOUDFLARE FIREWALL BLOCK IS THE BROWSER'S, NOT THE JOB'S. MTA:
    # "Sorry, you have been blocked ... Cloudflare Ray ID" read as "no Apply
    # button" (2026-11-18). Rested and retried like a server error.
    r"|sorry, you have been blocked|you are unable to access [\w.-]+\.\w+|why have i been blocked\?", re.I)


def _rest_reason(page, url: str) -> tuple[str, int]:
    """(note, hours) for a page that is down -- or that refuses us.

    symplr (Bryan Health) and Carvana answered "you have been blocked"; it was
    called maintenance and asked again every 3 hours (2026-12-27). A refusal is
    left alone for a week."""
    try:
        text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
    except Exception:  # noqa: BLE001
        text = ""
    if re.search(r"(?i)you have been blocked|why have i been blocked", text):
        return f"site bizi engelliyor (güvenlik duvarı), 1 hafta bırakıldı: {url[:120]}", 168
    return f"site bakımda, 3 saat sonra tekrar: {url[:120]}", 3


def _is_applicant_address(address: str) -> bool:
    """The applicant's own e-mail is never the employer's application inbox.

    Hiab's SuccessFactors header shows the signed-in account's address after
    registration; the e-mail-apply detector read it as "send your CV to ..."
    and the job was closed as e-mail only (2026-11-17).
    """
    wanted = str(address or "").strip().casefold()
    if not wanted:
        return False
    personal = dict(applicant.profile().get("personal") or {})
    own = {str(personal.get(k) or "").strip().casefold() for k in ("email", "email_address", "contact_email")}
    return wanted in own


_PERMANENT_SITE_ERROR_RX = re.compile(r"net::ERR_(?:CERT_[A-Z_]+|SSL_[A-Z_]+|BAD_SSL_CLIENT_AUTH_CERT)")


def _failure_status(exc: BaseException) -> str:
    """LOCAL_UNREACHABLE for a site whose certificate is broken, else LOCAL_FAILED.

    Platin Gaming's ERR_CERT_AUTHORITY_INVALID was LOCAL_FAILED, not terminal, so
    every scan opened it again and met the same wall.
    """
    if _PERMANENT_SITE_ERROR_RX.search(str(exc)):
        print("[LOCAL] sitenin sertifikası geçersiz; ilan bir daha denenmeyecek (LOCAL_UNREACHABLE).")
        return "LOCAL_UNREACHABLE"
    return "LOCAL_FAILED"


#: Note of a CAPTCHA_PENDING job left on a registration page (not the form).
ACCOUNT_CAPTCHA_NOTE = "kayıt sayfasında CAPTCHA"
#: Note of a job whose registration CAPTCHA the person passed; it runs again.
ACCOUNT_OPENED_NOTE = "hesap açıldı; başvuru yeniden"

def _scanner_tab(url: str) -> bool:
    """A job source's own search/advert tab (LinkedIn, Indeed): never tidied away.

    Indeed's application form (smartapply) and login are job tabs, not the scanner's.
    """
    low = str(url or "").casefold()
    if "linkedin.com/" in low:
        return True
    host = low.split("://", 1)[-1].split("/", 1)[0]
    return host.endswith("indeed.com") and not host.startswith(("smartapply.", "secure.", "profile."))


def workday_in_english(url: str) -> str:
    """The same Workday posting at its English address.

    LinkedIn linked an English Toronto advert to /fr-CA/; the applications were
    dropped as "form language is not English" (2026-12-25). No language in the
    address draws the tenant's own. A tenant without en-US falls back by
    itself, and the language gate still reads the page.
    """
    # Meta's posting page carries an AI chat with its own CV box and job lists;
    # it was filled as the application. The form has its own address.
    meta = re.search(r"(?i)metacareers\.com/(?:profile/)?(?:jobs|job_details)/(\d+)", unquote(str(url or "")))
    if meta:
        return f"https://www.metacareers.com/profile/create_application/{meta.group(1)}/"
    url = re.sub(r"(?i)^(https?://[\w.-]+\.myworkdayjobs\.com/)(?!en-|tr-)[a-z]{2}-[a-z]{2}(?=/)", r"\1en-US", str(url or ""))
    return re.sub(r"(?i)^(https?://[\w.-]+\.myworkdayjobs\.com/)(?![a-z]{2}-[a-z]{2}/)(?=[^/?]+/(?:job|details)/)", r"\1en-US/", url)


class LocalFallbackProcessor:
    """Isolated local ATS fallback for jobs Shortlist cannot handle.

    The implementation is deliberately contained below app.external.local_engine.
    It has its own answer-memory DB and never imports the Easy Apply state machine.
    The main external tracking DB remains data/external_apply.db.
    """

    def __init__(
        self,
        context: BrowserContext,
        tracking_db: ExternalDatabase,
        config: dict[str, Any],
        project_root: Path,
    ) -> None:
        self.context = context
        self.tracking_db = tracking_db
        self.config = config
        self.project_root = project_root
        self.local_cfg = dict(config.get("local_fallback", {}))
        # The timing trace is for a supervised analysis run only; it slowed
        # ordinary runs (local_engine/trace.py).
        from .local_engine import trace as _trace
        _trace.set_enabled(bool(self.local_cfg.get("timing_trace", False)))
        self.manual_tab_cfg = dict(config.get("manual_tabs", {}))
        self.runtime_dir = project_root / "data" / "external_local_runtime"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.debug = DebugCapture(project_root / "data" / "external_debug" / "local")
        self._memory_db: LocalMemoryDatabase | None = None
        self._last_capture_path = ""
        self._hot_skip_event = threading.Event()
        self._manual_pause = ManualPauseController()
        self._manual_pause.bind_browser_port(int(dict(config.get("browser", {}) or {}).get("remote_debugging_port") or 0))
        if self._manual_pause.start():
            print(
                f"[MANUAL] {self._manual_pause.HOTKEY_LABEL}: "
                "otomasyonu durdur / devam ettir (tarayıcı odaktayken de "
                "çalışır; yazı yazarken basılan P sayılmaz, tek başına bas) "
                f"— yollar: {self._manual_pause.routes()}"
            )
        elif self._manual_pause.error:
            print(f"[MANUAL] global pause hotkey unavailable: {self._manual_pause.error}")
        # The pause boundary itself talks to Playwright (screenshot, field
        # extraction), and extract_fields() polls cancellation.  Without this
        # flag the boundary would re-enter itself once per control.
        self._in_pause_boundary = False
        #: The generation when the boundary was entered; what re-entrant
        #: checks see, so the old form does not "resume" inside the boundary.
        self._boundary_generation = 0
        #: True from a manual resume until the job loop has consumed it. A
        #: human editing the page is new evidence, so every give-up counter
        #: that was about to abandon the job has to start over.
        self._manual_resume_pending = False
        #: True while adapter.run() is on the stack: a resume there unwinds
        #: the run (ManualResumeRestart) instead of continuing a stale phase.
        self._adapter_running = False
        #: What the page looked like at the pause: tabs, URL, questions.
        self._pause_pages: set[Any] = set()
        self._pause_identity: tuple[str, frozenset[str]] = ("", frozenset())
        #: label values at the pause, for the next adapter's operator lock
        #: (None when the page moved on: nothing there is comparable).
        self._pause_snapshot: dict[str, str] | None = None
        #: The next adapter built for this job locks the operator's answers.
        self._operator_lock_pending = False
        #: Every operator lock of this job, carried into each rebuilt adapter.
        #: Locks lived on the form object, and every re-analysis round and
        #: every resume builds a new one: the lock from the previous round
        #: was gone and the engine wrote its answer back over the operator's.
        self._operator_locks: dict[str, str] = {}
        #: A tab that replaced the job page during a pause, not yet adopted.
        self._resumed_page: Any = None
        self._pause_shot_dir = project_root / "data" / "manual_pause"
        self._current_page: Any = None
        self._current_adapter: Any = None
        self._current_job: Any = None
        self._current_job_id: str = ""
        # Pages opened for the CURRENT job. The watchdog closes these to break
        # a blocked Playwright call; a blocked sync call cannot be interrupted
        # by a signal, but closing its target makes it raise immediately.
        self._job_pages: list[Any] = []
        #: The run guard (app/external/unattended.py), or None. Unattended
        #: (mode 3) or attended (mode 1: records and loop limits only).
        self.unattended: Any = None
        #: True while a console prompt waits on the operator (not a stall).
        self._console_hold = False
        self._watchdog: threading.Thread | None = None
        self._watchdog_stop = threading.Event()
        # AI recovery is entirely opt-in: with no "ai" config section this is
        # disabled and every code path below behaves exactly as before.
        self._ai = RecoveryCoordinator(
            load_ai_config(config.get("ai")),
            project_root=project_root,
            cancel_event=self._hot_skip_event,
        )
        print(
            f"[AI] runtime {'ENABLED' if self._ai.enabled else 'DISABLED'} "
            f"(config: {project_root / 'external_config.json'})"
        )
        # TEST THE ROUTES BEFORE THE FIRST FORM. A route already out of its
        # organisation's daily tokens is switched off for this run and the
        # cascades move the next healthy route up (session_health).
        if self._ai.enabled and bool(dict(config.get("ai") or {}).get("startup_health_check", True)):
            try:
                from .local_engine.ai.cascade import (
                    PROFESSIONAL_TEXT_CASCADE_ROLES, PROFILE_CASCADE_ROLES, TEXT_CASCADE_ROLES,
                    VISION_CASCADE_ROLES,
                )
                from .local_engine.ai.session_health import startup_health_check_in_background

                startup_health_check_in_background(
                    self._ai.config,
                    dict.fromkeys((*TEXT_CASCADE_ROLES, *PROFESSIONAL_TEXT_CASCADE_ROLES,
                                   *PROFILE_CASCADE_ROLES, *VISION_CASCADE_ROLES)),
                )
            except Exception as _obs_exc:  # noqa: BLE001 - a probe never blocks the run
                obs.swallowed(_obs_exc, "startup_health_check")

    def _return_to_linkedin_search(self) -> None:
        """Bring the locked LinkedIn jobs search tab back to the foreground.

        Local applications always run in a separate tab.  Returning focus here
        prevents a successful ATS submission from leaving the scanner stranded
        on the external confirmation page.
        """
        try:
            candidates = []
            for candidate in self.context.pages:
                try:
                    url = str(candidate.url or "").casefold()
                    if not candidate.is_closed() and "linkedin.com/jobs/search" in url:
                        candidates.append(candidate)
                except Exception:
                    continue
            if candidates:
                candidates[-1].bring_to_front()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_return_to_linkedin_search")

    def _abort_external_page(self, page: Any) -> None:
        """Close every external page spawned by the current job and refocus LinkedIn.

        ATS flows can replace the original tab, open OAuth/popups, or navigate
        through an intermediate page.  Closing only the original ``page``
        reference made Ctrl+C *look* handled in the console while the visible
        application tab stayed open.  Hot-skip now closes all non-LinkedIn
        pages in this browser context, then brings the locked Jobs search tab
        back to the foreground.
        """
        pages = []
        try:
            pages = list(self.context.pages)
        except Exception:
            pages = [page] if page is not None else []

        # Close the explicit job page first, then any popup/redirect pages that
        # belong to the external application. Preserve all LinkedIn tabs.
        ordered = []
        if page is not None:
            ordered.append(page)
        ordered.extend(candidate for candidate in pages if candidate is not page)
        # FORMS WAITING AT THEIR CAPTCHA ARE NOT THIS JOB'S. Every LOOP/TIMEOUT
        # abort closed all non-LinkedIn tabs, the filled CAPTCHA window with
        # them: by morning no form was left to tick (2026-10-17).
        try:
            waiting = self._captcha_pending_urls()
        except Exception:  # noqa: BLE001
            waiting = set()
        kept = {id(t.get("page")) for t in getattr(self.unattended, "captcha_tabs", []) or [] if t.get("open")}
        for candidate in ordered:
            try:
                if candidate is None or candidate.is_closed():
                    continue
                url = str(candidate.url or '').casefold()
                if 'linkedin.com/' in url:
                    continue
                if candidate is not page and (id(candidate) in kept or self._url_key(str(candidate.url or '')) in waiting):
                    continue
                try:
                    candidate.close(run_before_unload=False)
                except TypeError:
                    candidate.close()
                except Exception:
                    try:
                        candidate.close()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_abort_external_page")
            except Exception:
                continue
        self._return_to_linkedin_search()

    def _install_hot_skip_handler(self):
        """Install a Windows-safe current-job Ctrl+C cancellation handler.

        Playwright's sync API is backed by greenlets and is NOT thread-safe.
        Older builds tried to close Playwright Page objects from a watchdog
        thread; that produced ``greenlet.error: cannot switch to a different
        thread`` and left the scanner stranded between jobs.

        The signal handler therefore does one thing only: set an Event.  The
        main Playwright thread observes that Event at bounded poll points and
        raises ``HotSkip`` (a BaseException), then performs all tab cleanup on
        the same thread that owns Playwright.
        """
        self._hot_skip_event.clear()
        self._job_pages = []
        if threading.current_thread() is not threading.main_thread():
            return None
        try:
            previous = signal.getsignal(signal.SIGINT)

            def _hot_skip(_signum, _frame):
                if not self._hot_skip_event.is_set():
                    self._hot_skip_event.set()
                    print("\n[HOT-SKIP] Ctrl+C alındı — mevcut ilan iptal ediliyor...")

            signal.signal(signal.SIGINT, _hot_skip)
            return previous
        except Exception:
            return None

    def _track_job_page(self, page: Any) -> None:
        if page is not None and page not in self._job_pages:
            self._job_pages.append(page)
        if page is not None:
            self._current_page = page

    #: A posting that says it is closed, on a line of its own. Meat&More printed
    #: "This position is no longer open for applications" above a live form;
    #: the form was filled and the run went manual three times.
    _CLOSED_POSTING_RX = re.compile(
        r"\b(?:this\s+)?(?:position|job|vacancy|role|posting|opening|job\s+offer)\s+(?:is\s+)?no\s+longer\s+"
        r"(?:open|available|active|accepting)"
        # Phenom (BRP): "We're sorry...the job you are trying to apply for is
        # no longer available", over a list of other jobs with Apply buttons.
        r"|\b(?:position|job|vacancy|role)\s+(?:that\s+)?you\b.{0,45}\b(?:is\s+no\s+longer\s+(?:open|available|active)|has\s+(?:been\s+)?(?:filled|closed|expired))\b"
        r"|\bno\s+longer\s+accepting\s+applications\b"
        # Phenom (Roche): "the job you are trying to apply for is not available anymore."
        r"|\b(?:position|job|vacancy|role|posting)\b.{0,40}\bis\s+not\s+(?:available|open|active)\s+any\s?more\b"
        # Fitzii (Survalent) and UltiPro (Modern Niagara), 2026-12-12.
        r"|\b(?:job\s+opening|position|job|vacancy|role|posting|opportunity)\s+is\s+(?:not\s+currently|currently\s+not)\s+"
        r"(?:accepting\s+applications|available)\b"
        r"|\b(?:position|job|vacancy|posting)\s+has\s+(?:been\s+)?(?:closed|filled|expired)\b"
        r"|\bvacature\s+is\s+(?:gesloten|niet\s+meer\s+(?:beschikbaar|open)|verlopen)\b"
        r"|\b(?:stelle|stellenanzeige|stellenausschreibung)\s+ist\s+(?:nicht\s+mehr\s+(?:verfugbar|aktiv|ausgeschrieben)|bereits\s+besetzt)\b"
        r"|\b(?:offre|poste|annonce)\s+n\s+est\s+plus\s+(?:disponible|ouverte?|active|en\s+ligne)\b"
        r"|\b(?:oferta|vacante)\s+ya\s+no\s+esta\s+disponible\b"
        r"|\b(?:posizione|offerta)\s+non\s+e\s+piu\s+disponibile\b"
        # Workday's closed requisition: "The page you are looking for doesn't
        # exist." (Unisys) -- read as an account wall, it ended LOOP.
        r"|\bpage\s+you\s+are\s+looking\s+for\s+(?:doesn\s?t|does\s+not|no\s+longer)\s+exists?\b"
        r"|\b(?:job|posting|requisition|position)\s+(?:doesn\s?t|does\s+not|no\s+longer)\s+exists?\b"
        # cezanneHR (ABP) stamps "JOB CLOSED / Thanks to all applicants!" over
        # a live-looking form; Apply was pressed three times (2026-11-06).
        r"|^\s*job\s+closed\s*!?\s*$|\bthanks\s+to\s+all\s+applicants\b"
        # Amazon: "Sorry, the job you're looking for is not available".
        r"|\bjob\s+you\s*(?:re|are)\s+looking\s+for\s+is\s+(?:not|no\s+longer)\s+available\b"
        # Traits (Billennium): "could not be found or is no longer available."
        r"|\b(?:job\s+posting|job|position|vacancy)\s+could\s+not\s+be\s+found\b"
        # talentglade: "Position not found / This role may have closed or moved."
        r"|^\s*(?:position|job|role|vacancy|posting)\s+not\s+found\s*\.?\s*$"
        r"|\b(?:role|position|job|posting)\s+may\s+have\s+(?:closed|expired|been\s+filled)\b"
        # Lever's 404: "The job posting you're looking for might have closed, or
        # it has been removed." (2026-12-27: 38 seconds of looking for Apply).
        r"|\b(?:job\s+posting|job|position|posting)\s+you\s*(?:re|are)\s+looking\s+for\s+(?:might|may)\s+have\s+(?:been\s+)?(?:closed|removed|expired|filled)\b"
        # A dead Greenhouse short link (grnh.se, HTTP 404): "Sorry, but we
        # can't find that page." -- two Coherent jobs looked for Apply on it.
        r"|^\s*sorry,?\s+but\s+we\s+(?:can\s?t|cannot)\s+find\s+that\s+page\s*\.?\s*$"
        r"|^\s*(?:404\s*)?page\s+not\s+found\s*\.?\s*$"
        # bp's dead apply link: "404 | NOT FOUND" and nothing else.
        r"|^\s*404\s*[|:-]?\s*(?:page\s+)?not\s+found\s*\.?\s*$|^\s*404\s*$"
        # SuccessFactors after sign-in: "This job cannot be viewed at the
        # moment. It has either been filled or ..." (ESA, 2026-11-17).
        r"|\bjob\s+cannot\s+be\s+viewed\s+at\s+the\s+moment\b"
        # SuccessFactors' new career site (Ambu, CNH): "You can't view this
        # job because it's not available at this time."
        r"|\bcan\s?(?:t|not)\s+view\s+this\s+job\b"
        # Peoplise /Application/LinkExpired: "Linkinizin suresi doldu" (Aygaz).
        r"|^\s*linkinizin\s+suresi\s+doldu\s*\.?\s*$"
        r"|^\s*(?:bu\s+)?ilan(?:in)?\s+(?:suresi\s+doldu|yayindan\s+kaldirildi|kapandi|kapatilmistir|sona\s+erdi)\b"
    )

    @staticmethod
    def _posting_address_went_home(asked: str, landed: str) -> str:
        """A posting's own address answered with a bare home page: it is gone.

        job.hdi.group/job/Hannover-Platform-Engineer-Azure/1428660833/ lands
        on https://www.hdi.global/ -- three HDI jobs looked for Apply on the
        insurer's front page (2026-11-14..16). Only a deep address that ends
        on "/" with no query and no route counts; a tracker that forwards to
        the real posting does not.
        """
        from urllib.parse import urlsplit
        a, b = urlsplit(str(asked or "")), urlsplit(str(landed or ""))
        deep = len([s for s in a.path.split("/") if s]) >= 2
        home = b.scheme in {"http", "https"} and b.path.strip("/") == "" and not b.query and not b.fragment
        if deep and home and (a.hostname or "") and (b.hostname or ""):
            return f"ilan adresi ana sayfaya yönleniyor ({b.hostname})"
        return ""

    @classmethod
    def _landing_reports_closed_posting(cls, page) -> str:
        """The page's own line saying the posting is closed, or ""."""
        try:
            from .local_engine.utils import normalize_text as _norm
            text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 20000)") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_landing_reports_closed_posting")
            return ""
        for line in text.splitlines():
            line = line.strip()
            # A notice is a short line, or the first sentence of a short paragraph.
            if len(line) > 160 and len(line) <= 400:
                line = re.split(r"(?<=[.!?])\s+", line, maxsplit=1)[0]
            said = cls._CLOSED_POSTING_RX.search(_norm(line)) if line and len(line) <= 160 else None
            # "...keep your information for 6 months, to start after the vacancy
            # has been filled" is a consent on an open form (2026-12-26).
            if said and not re.search(r"\b(?:after|once|when|until|if)\b(?:\s+\w+){0,2}\s*$", _norm(line)[:said.start()]):
                return line
        return ""

    @staticmethod
    def _redirected_to_search_without_posting(page, row) -> str:
        """A job link that landed on the site's search, without the job in it.

        Transport for NSW: /job/... redirected to /search/?q=Cloud+DevOps+Engineer
        listing 33 other jobs; the run looked for Apply twice (2026-11-17).
        """
        try:
            from urllib.parse import urlsplit as _us, parse_qs as _pq
            u = _us(str(page.url or ""))
            # Greenhouse answers a closed job with its board and "?error=true":
            # Workleap's led on to the company's "book a demo" form (2026-12-12).
            if (u.hostname or "").endswith("greenhouse.io") and "error=true" in (u.query or "") \
                    and "/jobs/" not in (u.path or ""):
                return "Greenhouse board ?error=true; job no longer listed"
            q = " ".join(_pq(u.query).get("q", []) + _pq(u.query).get("keyword", []))
            want = re.sub(r"\s*\((?:[mfwdx]\s*/\s*)+[mfwdx]\)\s*", " ", str(row["title"] or ""), flags=re.I).strip()
            # Danfoss sends a gone job to "/search?searchResultView=LIST".
            listing = q.strip() or re.search(r"(?i)\bsearchresultview=", u.query or "")
            if not (re.search(r"(?i)/search\b", u.path or "") and listing and want):
                return ""
            links = page.evaluate("() => [...document.querySelectorAll('a')].map(a => (a.innerText||'').trim().toLowerCase())") or []
            if any(want.casefold() in str(t) for t in links):
                return ""
            return f"job link redirected to site search ({q[:60]}); posting not listed"
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "closed_posting.search_redirect")
            return ""

    @staticmethod
    def _landing_reports_existing_application(page) -> bool:
        """An "already applied" page with no form on it ends the job at once."""
        try:
            from .local_engine.submission_state import SubmissionSuccessDetector as _SE
        except ImportError:
            return False
        try:
            text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 20000)") or "")
            if not _SE.reports_existing_application(text):
                # THE ADVERT'S OWN BUTTON SAYS IT IS DONE: wherewework.bg turns
                # "Apply" into "Applied" once an application exists.
                from .local_engine.action_words import is_completed_state
                labels = page.evaluate(
                    "() => [...document.querySelectorAll('a,button,[role=button]')]"
                    ".filter(e => { const r = e.getBoundingClientRect(); return r.width > 30 && r.height > 15; })"
                    ".map(e => (e.innerText || '').trim()).filter(t => t && t.length < 30)"
                ) or []
                if not any(is_completed_state(str(label)) and re.search(r"appl|bewerb|postul|solicit|sollicit|ba[sş]vur", str(label), re.I) for label in labels):
                    return False
            fillable = int(page.evaluate(
                """() => [...document.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]), textarea, select')]
                    .filter(el => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2 && r.right > 0 && getComputedStyle(el).visibility !== 'hidden'; }).length"""
            ) or 0)
            return fillable == 0
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_landing_reports_existing_application")
            return False

    def _goto_live(self, page, url: str) -> None:
        """Navigate, and call a page that has ARRIVED a page.

        ``goto(domcontentloaded, 7 s)`` failed OKQ8's jobylon posting outright
        (LOCAL_FAILED, no retry) while the page was on its way: one slow
        script held DOMContentLoaded past the cap. The cap existed so Ctrl+C
        and hot-skip are not dead for a minute. So: wait only for the
        response to COMMIT, then wait for the DOM in one-second slices that
        honour skip/pause, up to the configured navigation budget. A page
        that committed but never finished parsing is still read as it is.
        """
        url = workday_in_english(url)
        budget_ms = max(7_000, int(self.local_cfg.get("navigation_timeout_ms", 15_000)))
        try:
            page.goto(url, wait_until="commit", timeout=budget_ms)
        except Exception as exc:  # noqa: BLE001
            # A CLICK TRACKER CARRIES THE POSTING. Rady's LinkedIn link was
            # ad.doubleclick.net/...;?https://jobs.rchsd.org/job/...; the
            # tracker aborted (ERR_ABORTED) and the job was LOCAL_FAILED.
            inner = re.search(r"[?&;](?:[A-Za-z_]+=)?(https?://[^\s]+)$", url)
            target = inner.group(1) if inner else ""
            if not target:
                # Recruitics (Airbus, Meta, Aristocrat) carries it encoded:
                # jsv3.recruitics.com/redirect?...&rx_url=https%3A%2F%2F...
                from urllib.parse import parse_qsl, urlsplit
                for _key, value in parse_qsl(urlsplit(url).query):
                    if re.match(r"https?://", value or ""):
                        target = value
                        break
            if target and "ERR_" in str(exc) and target != url:
                print(f"[NAV] izleme linki açılmadı; içindeki ilan adresine gidiliyor: {target[:80]}")
                return self._goto_live(page, target)
            # A socket that dropped for a second is not a dead site: SCYTALYS
            # failed on ERR_SOCKET_NOT_CONNECTED and the job was lost. One retry.
            if not re.search(r"ERR_(?:SOCKET_NOT_CONNECTED|CONNECTION_RESET|NETWORK_CHANGED|INTERNET_DISCONNECTED|CONNECTION_CLOSED|TIMED_OUT)", str(exc)):
                raise
            print(f"[NAV] geçici ağ hatası; 5 sn sonra bir kez daha: {str(exc)[:80]}")
            page.wait_for_timeout(5_000)
            page.goto(url, wait_until="commit", timeout=budget_ms)
        deadline = time.monotonic() + budget_ms / 1000.0
        while time.monotonic() < deadline:
            self._check_hot_skip()
            try:
                page.wait_for_load_state("domcontentloaded", timeout=1_000)
                return
            except Exception as exc:  # noqa: BLE001 - a slice ran out; look again
                if "Timeout" not in type(exc).__name__ and "Timeout" not in str(exc):
                    raise
        print(f"[NAV] DOMContentLoaded {budget_ms} ms içinde gelmedi; sayfa olduğu haliyle okunuyor")

    def _check_hot_skip(self) -> int:
        """Poll current-job cancellation and cooperatively honor manual pause.

        The returned generation is consumed by FormEngine and by the adapter
        flow.  A generation change means the user may have edited the page
        while paused, so cached field/option observations are stale.

        A resume inside ``adapter.run()`` does not return at all: it raises
        ``ManualResumeRestart`` and the job loop builds a new adapter on the
        live tab. Returning let the interrupted phase carry on with what it
        had read before the pause -- the step it was on, the locator it was
        about to press, the page object itself -- so a page the operator had
        advanced was still "the same page", and a tab they had closed ended
        the job as "başvuru sekmesi kapatıldı" (Lever, Oracle, 2026-09-23).
        """
        guard = self.unattended
        if guard is not None:
            # Before the plain HotSkip: a watchdog verdict sets the same event
            # and must reach the job record as HUNG, not as a Ctrl+C.
            guard.paused = bool(self._manual_pause.paused) or self._console_hold
            guard.check(paused=guard.paused, breakable=self._adapter_running and not self._in_pause_boundary)
        if self._hot_skip_event.is_set():
            raise HotSkip()
        # R IS NOW, NOT AFTER THIS JOB. The person ticked the CAPTCHAs and then
        # pressed R; a tick lives two minutes and a job up to six, so waiting
        # for the job meant every tick had expired ("R is not working", user,
        # 2026-12-20). A job whose Submit was pressed is finished first.
        if (guard is not None and guard.job is not None and self._manual_pause.registration_requested
                and not getattr(self, "_registration_pass_running", False) and not guard.job.submit_attempted):
            raise RegistrationPassRequested()
        # ONE JOB, ONE TIME BUDGET. Volkswagen's SuccessFactors account form
        # kept the run busy -- country typed but not chosen, Terms dialog open,
        # a 90 s mailbox wait -- for many minutes while every log line looked
        # like progress. Past the budget the job is left and the next begins;
        # a pause (the operator working) restarts the clock.
        started = float(getattr(self, "_job_budget_started", 0.0) or 0.0)
        generation = int(getattr(self._manual_pause, "generation", 0) or 0)
        if generation != getattr(self, "_job_budget_generation", generation):
            started = self._job_budget_started = time.time()
            if guard is not None:
                guard.touch()
        self._job_budget_generation = generation
        budget = float(self.local_cfg.get("job_time_budget_seconds", 480) or 0)
        if budget > 0 and guard is not None:
            budget += float(getattr(guard.job, "offline_s", 0.0) or 0.0)
        if started and budget > 0 and not self._manual_pause.paused and time.time() - started > budget:
            self._job_budget_started = 0.0
            print(f"[JOB-BUDGET] ilan {int(budget)} sn'yi aştı; bırakılıyor, sıradakine geçiliyor.")
            obs.event("job.time_budget_exceeded", level="WARNING", budget_s=int(budget))
            raise HotSkip()
        if self._in_pause_boundary:
            # Re-entered through a Playwright call the boundary made itself.
            # The entry generation: the old form must not start a resume of
            # its own halfway through the boundary.
            return self._boundary_generation
        pause = self._manual_pause
        # A console keystroke may PAUSE, not only resume. Cheap: one kbhit().
        pause.poll()
        if not pause.paused:
            return pause.generation
        self._in_pause_boundary = True
        self._boundary_generation = pause.generation
        try:
            before = self._manual_pause_enter()
            pumped = time.monotonic()
            while pause.paused:
                if self._hot_skip_event.is_set():
                    raise HotSkip()
                pause.wait(0.08)
                if time.monotonic() - pumped > 0.5:
                    self._pump_browser_events()
                    pumped = time.monotonic()
            self._pump_browser_events(settle=True)
            live_page, advanced = self._manual_pause_leave(before)
        finally:
            self._in_pause_boundary = False
        if self._adapter_running:
            raise ManualResumeRestart(live_page, advanced)
        return pause.generation

    def _consume_manual_resume(self) -> bool:
        """True once per manual takeover, for the caller resetting counters."""
        if not self._manual_resume_pending:
            return False
        self._manual_resume_pending = False
        return True

    def _pump_browser_events(self, settle: bool = False) -> None:
        """Let Playwright deliver what the browser did while we were blocked.

        The sync client handles browser events only inside its own calls, and
        a paused engine makes none. On resume a tab the operator had closed
        still said is_closed() False and the tab they opened was missing from
        context.pages, so the closed tab was "the same page" and read as an
        empty, advanced one (measured). One context round trip delivers the
        backlog; ``settle`` gives a new tab time to be announced.
        """
        rounds = 4 if settle else 1
        for index in range(rounds):
            try:
                self.context.cookies("https://pause.invalid")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_pump_browser_events")
                return
            if index + 1 < rounds:
                time.sleep(0.1)

    def _pause_page(self) -> Any:
        """The live page to look at while paused."""
        page = self._current_page
        try:
            if page is not None and not page.is_closed():
                return page
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_pause_page")
        for candidate in reversed(self._job_pages):
            try:
                if candidate is not None and not candidate.is_closed():
                    return candidate
            except Exception:
                continue
        return None

    def _resumed_live_page(self, old: Any) -> Any:
        """The tab the application lives in after a pause.

        The operator works in the browser, not in the engine's page object:
        they close the tab and reopen the form, or a click opens the next step
        in a new tab. The engine's rule for its own clicks is to follow the
        new tab (click_and_wait); a pause follows the same rule. Which tab is
        in front cannot be read -- under Playwright every tab reports
        visibilityState "visible" and hasFocus() true (measured on the CDP
        browser) -- so the successor is chosen by what it is: opened BY the
        application or on its site, and showing a form. A tab the operator
        opened to look something up is neither; tabs that existed before the
        pause (the LinkedIn list, another job) are adopted only when the job's
        own tab is gone and they are on its site.
        """
        try:
            pages = [p for p in list(self.context.pages) if not p.is_closed()]
        except Exception:  # noqa: BLE001
            pages = []

        def url_of(p: Any) -> str:
            try:
                return str(p.url or "")
            except Exception:  # noqa: BLE001
                return ""

        def site(netloc: str) -> str:
            return ".".join(netloc.casefold().split(":")[0].split(".")[-2:])

        old_url = self._pause_identity[0] if self._pause_identity else ""
        host = old_url.split("/", 1)[0]
        on_linkedin = "linkedin.com" in host

        def related(p: Any) -> bool:
            try:
                if old is not None and p.opener() is old:
                    return True
            except Exception:  # noqa: BLE001
                pass
            return bool(host) and site(urlsplit(url_of(p)).netloc) == site(host)

        def has_form(p: Any) -> bool:
            try:
                return application_form_open(p, min_controls=2)
            except Exception:  # noqa: BLE001
                return False

        opened = [
            p for p in pages
            if p not in self._pause_pages
            and url_of(p) not in ("", "about:blank")
            and (on_linkedin or "linkedin.com" not in url_of(p).casefold())
        ]
        try:
            old_open = old is not None and not old.is_closed()
        except Exception:  # noqa: BLE001
            old_open = False
        if old_open:
            moved = [p for p in opened if related(p) and has_form(p)]
            return moved[-1] if moved else old
        if opened:
            ranked = (
                [p for p in opened if related(p) and has_form(p)]
                or [p for p in opened if related(p)]
                or [p for p in opened if has_form(p)]
                or opened
            )
            return ranked[-1]
        if not host or on_linkedin:
            return None
        same_site = [p for p in pages if site(urlsplit(url_of(p)).netloc) == site(host)]
        if not same_site:
            return None
        with_form = [p for p in same_site if has_form(p)]
        return (with_form or same_site)[-1]

    def _strip_pause_key_echo(self, page: Any) -> None:
        """Take back the "p" the pause key typed into the focused field.

        The keyboard hook passes every key on (it cannot know a P is a lone
        tap until 0.45 s later), so a P pressed with a text box focused in the
        browser is also a letter in that box. Measured: School searched
        "Anadolup" at the pause, and a value like that is exactly what the
        resume locks as the operator's answer. Only a plain-P toggle, only in
        the focused window, only a trailing p with the caret right after it.
        """
        if page is None or not self._manual_pause.last_toggle_typed:
            return
        try:
            echoed = page.evaluate(
                """() => {
                  if (!document.hasFocus()) return false;
                  let el = document.activeElement;
                  while (el && el.shadowRoot && el.shadowRoot.activeElement) {
                    el = el.shadowRoot.activeElement;
                  }
                  if (!el) return false;
                  const tag = el.tagName;
                  const type = String(el.type || '').toLowerCase();
                  const textual = tag === 'TEXTAREA' || (tag === 'INPUT'
                    && ['', 'text', 'search', 'email', 'url', 'tel'].includes(type));
                  if (!textual || el.readOnly || el.disabled) return false;
                  const v = String(el.value || '');
                  if (!/[pP]$/.test(v)) return false;
                  return el.selectionStart === v.length && el.selectionEnd === v.length;
                }"""
            )
            if echoed:
                page.keyboard.press("Backspace")
                print("[MANUAL-PAUSE] P tuşunun odaktaki alana yazdığı 'p' geri alındı.")
        except Exception as _obs_exc:  # noqa: BLE001 - never block a pause
            obs.swallowed(_obs_exc, "_strip_pause_key_echo")

    def _adopt_pause_state(self, adapter: Any) -> None:
        """A new adapter starts at the current pause generation.

        Both its generation counters used to start at 0, so after the first
        pause of a run EVERY adapter built later -- the next job included --
        took its first checkpoint for a manual resume: caches and give-up
        ledgers wiped, filled fields locked as the operator's, step budget
        grown to 42 (measured: Oracle job right after a Lever pause). The one
        resume that is real is handed over here instead, once: the operator's
        answers are locked on the page the new adapter is about to read.
        """
        generation = self._manual_pause.generation
        try:
            adapter._manual_pause_generation = generation
            adapter._manual_resume_seen = generation
            adapter.form._manual_pause_generation = generation
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_adopt_pause_state.generation")
        try:
            adapter.form._manual_locked_operations.update(self._operator_locks)
            adapter.form._completed_operations.update(self._operator_locks)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_adopt_pause_state.carry")
        if not self._operator_lock_pending:
            return
        self._operator_lock_pending = False
        try:
            adapter.form._manual_pause_snapshot = self._pause_snapshot
            adapter.form._lock_operator_answers()
            self._operator_locks.update(adapter.form._manual_locked_operations)
        except Exception as _obs_exc:  # noqa: BLE001 - never block a resume
            obs.swallowed(_obs_exc, "_adopt_pause_state.lock")

    _HUMAN_PROBE_JS = r"""() => {
      window.__eaaHuman = 0;
      if (window.__eaaHumanHook) return true;
      window.__eaaHumanHook = true;
      const count = e => {
        if (!e.isTrusted) return;
        // The pause key's own "p" is not the operator working on the page.
        const bare = !e.ctrlKey && !e.altKey && !e.metaKey;
        if (e.type === 'keydown' && bare && (e.key === 'p' || e.key === 'P')) return;
        if (e.type === 'input' && (e.data === 'p' || e.data === 'P')) return;
        window.__eaaHuman = (window.__eaaHuman || 0) + 1;
      };
      for (const t of ['keydown', 'pointerdown', 'input', 'paste', 'drop']) {
        document.addEventListener(t, count, true);
      }
      return true;
    }"""

    def _arm_human_probe(self, page: Any) -> None:
        """Count trusted input on the page while the engine is stopped.

        The engine sends nothing during a pause, so a trusted keystroke or
        pointer press there is a person. Every frame: embedded ATS forms
        (Greenhouse, iCIMS) live in iframes.
        """
        if page is None:
            return
        try:
            frames = list(page.frames)
        except Exception:  # noqa: BLE001
            return
        for frame in frames:
            try:
                frame.evaluate(self._HUMAN_PROBE_JS)
            except Exception as _obs_exc:  # noqa: BLE001 - detached/blocked frame
                obs.swallowed(_obs_exc, "_arm_human_probe")

    @staticmethod
    def _human_activity(page: Any) -> int | None:
        """Trusted input events since the pause; None when unknowable.

        A frame that navigated lost its counter: that is a change a person
        made, so unknown is never read as "nobody touched it".
        """
        if page is None:
            return None
        total = 0
        try:
            frames = list(page.frames)
        except Exception:  # noqa: BLE001
            return None
        for frame in frames:
            try:
                value = frame.evaluate("() => window.__eaaHumanHook ? (window.__eaaHuman || 0) : null")
            except Exception:  # noqa: BLE001
                continue
            if value is None:
                if frame is page.main_frame:
                    return None
                continue
            total += int(value)
        return total

    def _take_resumed_page(self, page: Any) -> Any:
        """Adopt the tab a pause moved the application to, once."""
        resumed, self._resumed_page = self._resumed_page, None
        if resumed is None or resumed is page:
            return page
        try:
            if resumed.is_closed():
                return page
        except Exception:  # noqa: BLE001
            return page
        self._track_job_page(resumed)
        try:
            resumed.bring_to_front()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_take_resumed_page")
        return resumed

    def _pause_screenshot(self, page: Any, moment: str) -> str:
        """Photograph the page at a pause boundary.

        A log line saying "paused" and a log line saying "resumed" look the
        same whether the operator fixed the form or not.  The two images do
        not: they are the only record of what the page actually looked like
        when the engine stopped touching it and when it started again.
        """
        if page is None:
            return ""
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            folder = self._pause_shot_dir / f"{stamp}-{self._manual_pause.pause_count:02d}"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{moment}.png"
            # Without waiting for web fonts: a pause must stop NOW, and
            # page.screenshot's default wait is 30 s (dom_utils.capture_png).
            if not capture_png(page, str(target), full_page=True):
                return ""
            return str(target)
        except Exception as _obs_exc:  # noqa: BLE001 - never block a pause
            obs.swallowed(_obs_exc, "_pause_screenshot")
            return ""

    @staticmethod
    def _pause_field_map(fields: list[Any]) -> dict[str, str]:
        """label|kind -> current value, for the fields currently on screen."""
        snapshot: dict[str, str] = {}
        for field in fields:
            label = str(getattr(field, "label", "") or "").strip()
            if not label:
                continue
            key = f"{label}|{str(getattr(field, 'kind', '') or '')}"
            snapshot[key] = str(getattr(field, "value", "") or "").strip()
        return snapshot

    def _manual_pause_enter(self) -> list[Any]:
        """Stop here, say WHERE, and record the page as the engine left it."""
        page = self._pause_page()
        url = ""
        try:
            url = str(getattr(page, "url", "") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_manual_pause_enter")
        self._manual_pause.acknowledge(url[:120])
        self._strip_pause_key_echo(page)
        self._arm_human_probe(page)
        try:
            self._pause_pages = set(self.context.pages)
        except Exception:  # noqa: BLE001
            self._pause_pages = set()
        shot = self._pause_screenshot(page, "paused")
        adapter = self._current_adapter
        before: list[Any] = []
        self._pause_snapshot = None
        if adapter is not None:
            try:
                # The baseline must be the live page, for the same reason the
                # resume side re-reads it: a cached snapshot would report a
                # field as still missing after the engine had just filled it.
                adapter.form._invalidate_dom_generation("manual pause")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_manual_pause_enter.invalidate")
            adapter.form._manual_pause_snapshot = None
            try:
                before = list(adapter.form.extract_fields())
                # What the page held when the engine stopped: on resume, a
                # value that differs from this is the operator's (core.py
                # _lock_operator_answers, run on the next adapter).
                self._pause_snapshot = {
                    adapter.form._operation_key(f): str(getattr(f, "value", "") or "").strip()
                    for f in before
                }
                adapter.form._manual_pause_snapshot = self._pause_snapshot
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_manual_pause_enter.fields")
            missing = [
                str(getattr(f, "label", "") or "")
                for f in before
                if not bool(getattr(f, "answered", False))
                or str(getattr(f, "error", "") or "").strip()
            ]
            if missing:
                print(
                    "[MANUAL-PAUSE] hâlâ eksik/hatalı: "
                    + ", ".join(m[:48] for m in missing[:8])
                    + (f" (+{len(missing) - 8})" if len(missing) > 8 else "")
                )
        self._pause_identity = (
            self._url_identity(url),
            self._label_identity(before),
        )
        if shot:
            print(f"[MANUAL-PAUSE] ekran görüntüsü: {shot}")
        obs.event(
            "manual.pause",
            level="INFO",
            url=url[:200],
            fields=len(before),
            screenshot=shot or None,
        )
        return before

    def _manual_pause_leave(self, before: list[Any]) -> tuple[Any, bool]:
        """Resume: find the live tab, say whether it moved on, learn the edits.

        Everything here runs on the Playwright thread, after the pause event
        cleared. Returns the tab the application now lives in (None: closed,
        no successor) and whether the operator advanced it. The next adapter
        -- built by the job loop, never the interrupted one -- reads that tab
        from scratch and locks what the operator answered
        (``_operator_lock_pending``). ``_manual_resume_pending`` tells the job
        loop to start its give-up counters over.
        """
        self._manual_resume_pending = True
        self._operator_lock_pending = True
        old_page = self._pause_page()
        page = self._resumed_live_page(old_page)
        swapped = page is not None and page is not old_page
        if swapped:
            self._resumed_page = page
        # Read before the echo strip: its Backspace is the engine's, not a
        # person's. Only asked of the page the probe was armed on.
        human = None if swapped else self._human_activity(page)
        self._strip_pause_key_echo(page)
        shot = self._pause_screenshot(page, "resumed")
        adapter = self._current_adapter
        changed = 0
        after: list[Any] = []
        if adapter is not None and page is not None and not swapped:
            # READ THE PAGE, NOT THE CACHE. extract_fields() answers from a
            # snapshot keyed by a DOM signature that does not include control
            # VALUES -- exactly what a human changes while paused. Measured on
            # a live Paylocity form: the operator typed a LinkedIn URL and
            # picked a radio option, and the resume line still said "kullanıcı
            # 0 alan değiştirdi", so nothing was learned from the takeover.
            try:
                adapter.form._invalidate_dom_generation("manual resume")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_manual_pause_leave.invalidate")
            try:
                after = list(adapter.form.extract_fields())
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_manual_pause_leave.fields")
                after = []
        advanced = swapped or self._identity_advanced(
            self._pause_identity,
            (self._url_identity(self._page_url(page)), self._label_identity(after)),
        )
        if advanced:
            # Nothing on the new page is comparable with the old one: a
            # prefilled profile field there is the site's, not the operator's.
            self._pause_snapshot = None
            self._operator_locks = {}
        elif human == 0:
            # NOBODY TOUCHED THE PAGE. Whatever changed was the site: Lever's
            # CV parser filled six fields during a pause, and the resume
            # learned them as the operator's corrections and locked the
            # parser's "YİĞİT" over the profile's spelling (measured).
            self._operator_lock_pending = False
            print(
                "[MANUAL-PAUSE] sayfaya elle dokunulmadı; değişen değerler "
                "sitenin, kullanıcı cevabı sayılmadı."
            )
        elif adapter is not None and before and after:
            snapshot_before = self._pause_field_map(before)
            for key, value in self._pause_field_map(after).items():
                if snapshot_before.get(key, value) != value:
                    changed += 1
                    label = key.split("|", 1)[0]
                    print(f"      [MANUAL-EDIT] {label[:60]} -> {value[:60] or '(boş)'}")
            try:
                self._record_manual_form_corrections(
                    adapter,
                    before,
                    self._current_job,
                    str(self._current_job_id),
                    page,
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_manual_pause_leave.learn")
        if shot:
            print(f"[MANUAL-PAUSE] devam ekran görüntüsü: {shot}")
        where = self._page_url(page)[:120]
        if page is None:
            print(
                "[MANUAL-PAUSE] başvuru sekmesi kapatılmış ve yerine açılan "
                "bir sekme bulunamadı."
            )
        elif swapped:
            print(f"[MANUAL-PAUSE] başvuru yeni sekmede sürüyor: {where}")
        elif advanced:
            print(f"[MANUAL-PAUSE] sayfa elle ilerletilmiş: {where}")
        else:
            print(f"[MANUAL-PAUSE] kullanıcı {changed} alan değiştirdi.")
        print("[MANUAL-PAUSE] devam: sayfa baştan okunuyor.")
        obs.event(
            "manual.resume",
            level="INFO",
            changed_fields=changed,
            advanced=advanced,
            tab_swapped=swapped,
            tab_lost=page is None,
            url=where or None,
            screenshot=shot or None,
        )
        return page, advanced

    @staticmethod
    def _page_url(page: Any) -> str:
        try:
            return str(getattr(page, "url", "") or "") if page is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _url_identity(url: str) -> str:
        parts = urlsplit(str(url or ""))
        return f"{parts.netloc}{parts.path}".casefold()

    @staticmethod
    def _label_identity(fields: list[Any]) -> frozenset[str]:
        return frozenset(
            " ".join(str(getattr(f, "label", "") or "").split()).casefold()
            for f in fields
        )

    @staticmethod
    def _identity_advanced(
        before: tuple[str, frozenset[str]], after: tuple[str, frozenset[str]],
    ) -> bool:
        """Different URL, or the same URL showing mostly other questions."""
        if not before[0] or not after[0]:
            return False
        if before[0] != after[0]:
            return True
        old, new = before[1], after[1]
        if len(old) < 2:
            return False
        return len(old & new) * 2 < len(old)

    def _stop_watchdog(self) -> None:
        self._watchdog = None
        self._job_pages = []

    def _restore_hot_skip_handler(self, previous) -> None:
        self._stop_watchdog()
        if previous is None or threading.current_thread() is not threading.main_thread():
            return
        try:
            signal.signal(signal.SIGINT, previous)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_restore_hot_skip_handler")

    def _ai_maintenance_boundary(self) -> None:
        """Between-jobs boundary for source-repair maintenance.

        Deliberately AFTER a job reaches a terminal state, never mid-form:
        gating runs a full pytest sweep and must not block a live application.
        """
        try:
            self._ai.run_maintenance()
        except Exception as exc:  # noqa: BLE001
            print(f"[PATCH] maintenance boundary error: {type(exc).__name__}")

    def _ai_recover(
        self,
        page: Any,
        adapter: Any,
        job: Any,
        job_id: str,
        *,
        trigger: str,
        status: str,
        message: str,
        attempts: int,
        exception_name: str = "",
    ) -> bool:
        """Active AI recovery boundary with fresh-page re-observation.

        V64 changes the recovery model from a single late model call into a
        bounded *active page agent*. Each round observes the CURRENT DOM again,
        can use vision after text ambiguity, executes only verified ephemeral
        controls, and stops immediately once real progress is confirmed.
        Security/MFA/CAPTCHA remain human-only.
        """
        if not getattr(self._ai, "enabled", False):
            return False
        try:
            if self._landing_reports_closed_posting(page):
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "ai_recover.closed_posting")
        try:
            form = getattr(adapter, "form", None)
            from urllib.parse import urlparse
            current_url = str(getattr(page, "url", "") or "")
            active_rounds = max(1, min(4, int(self.local_cfg.get("active_ai_recovery_rounds", 3))))
            full_page_triggers = {
                "required_fields_remaining",
                "hard_required_fields_remaining",
                "validation_error",
                "ai_preflight_blocked",
                "action_not_found",
            }
            # THE PAGE AGENT WORKS THE PAGE IN STEPS. One model call per
            # round judged at once could not open an incomplete card, fill
            # its editor and save it; the agent re-reads the page after every
            # step and hands back once the page changed. The single-shot
            # rounds below remain for when no route could run it.
            runner = getattr(self._ai, "run_page_agent", None)
            if callable(runner) and trigger not in {"captcha", "third_party_login"}:
                self._check_hot_skip()
                agent = runner(
                    page, form,
                    job_id=str(job_id),
                    ats=str(getattr(job, "ats_name", "") or ""),
                    stage=str(getattr(adapter, "stage", "") or ""),
                    trigger=trigger,
                    failure_message=message,
                    known_facts=self._ai_known_facts(),
                    job_title=str(getattr(job, "title", "") or ""),
                    company=str(getattr(job, "company", "") or ""),
                )
                if agent.progressed:
                    return True
                if agent.outcome not in {"no_model", "disabled", "budget"}:
                    return False
            for round_no in range(1, active_rounds + 1):
                self._check_hot_skip()
                request = RecoveryRequest(
                    job_id=str(job_id),
                    host=str(urlparse(current_url).hostname or ""),
                    ats=str(getattr(job, "ats_name", "") or ""),
                    stage=str(getattr(adapter, "stage", "") or ""),
                    url=current_url,
                    trigger=trigger,
                    failure_message=message,
                    adapter_status=status,
                    exception_name=exception_name,
                    deterministic_attempts=max(int(attempts), 2),
                    # Validation/custom-widget incidents need the complete form
                    # inventory, not only fields the extractor already believes
                    # are unresolved. This is how Ashby-style custom radios and
                    # location comboboxes become visible to the recovery agent.
                    suspect_stored_answer=trigger in full_page_triggers,
                    visual_ambiguity=trigger in full_page_triggers,
                    known_facts=self._ai_known_facts(),
                    allowed_fact_keys=None,
                    recent_events=[
                        f"active_recovery_round={round_no}/{active_rounds}",
                        f"trigger={trigger}",
                    ],
                )
                print(f"[ACTIVE-AI] round {round_no}/{active_rounds} trigger={trigger}; live page re-observed")
                report = self._ai.attempt(
                    page,
                    form,
                    request,
                    adapter_can_resume=None,
                )
                print(
                    f"[ACTIVE-AI] outcome={getattr(report, 'outcome', '')} "
                    f"resumed={bool(getattr(report, 'resumed', False))}"
                )
                if bool(report.resumed):
                    return True
                outcome = str(getattr(report, "outcome", "") or "").casefold()
                if outcome in {"not_triggered", "budget_exhausted", "manual_required"}:
                    break
                try:
                    page.wait_for_timeout(250)
                except Exception:
                    break
            return False
        except Exception as exc:  # noqa: BLE001
            # Recovery must never convert a recoverable failure into a crash.
            print(f"[AI] recovery boundary error: {type(exc).__name__}: {exc}")
            return False

    def _ai_known_facts(self) -> dict[str, Any]:
        """Return a deliberately bounded, flat set of applicant facts for AI.

        ``_profile_data`` is nested under ``personal``/``preferences``.  The
        previous implementation looked for preference names at the top level,
        which meant the AI received an empty fact map in real applications.
        Keep this flat and explicit: enough to reason about application fields,
        but never credentials, phone/e-mail, street address or other secrets.
        """
        try:
            profile = self._profile_data()
        except Exception:  # noqa: BLE001
            return {}

        personal = dict(profile.get("personal") or {})
        prefs = dict(profile.get("preferences") or {})
        facts: dict[str, Any] = {}

        personal_keys = (
            "first_name", "last_name", "full_name",
            "country_citizenship", "country_residence", "city", "state",
            "current_position_title", "current_company", "current_employer",
        )
        preference_keys = (
            "english_level", "english_cefr", "german_level", "german_cefr",
            "remote_work", "hybrid_work", "onsite_work",
            "willing_to_travel", "willing_to_relocate",
            "permanent_employment", "start_availability",
            "notice_period_days", "total_years_experience",
            "driving_license", "salary_europe_annual_eur",
            "eu_work_authorized", "requires_visa_sponsorship",
            "nato_eu_security_clearance", "application_privacy_consent",
            "future_opportunities_consent", "talent_pool_consent",
            "marketing_opt_in", "marketing_consent",
            "turkiye_work_authorized", "local_work_authorized",
        )
        for key in personal_keys:
            value = personal.get(key)
            if value not in (None, ""):
                facts[key] = value
        for key in preference_keys:
            value = prefs.get(key)
            if value not in (None, ""):
                facts[key] = value

        # Canonical aliases used by PROFILE/intent routing.  Values still come
        # from the local profile; the model can only cite the key, never invent
        # or rewrite the value.
        if "willing_to_relocate" in facts:
            facts["relocation_availability"] = facts["willing_to_relocate"]
        if "start_availability" in facts:
            facts["notice_period_text"] = facts["start_availability"]

        # Current-employment truth is derived from dated work history, not from
        # stale convenience keys. A former employer/title must never leak into
        # a field labelled "Current company" or "Current title".
        work_rows = list(profile.get("work_experience") or [])
        current_rows = [row for row in work_rows if isinstance(row, dict) and bool(row.get("is_current"))]
        facts["currently_employed"] = bool(current_rows)
        if current_rows:
            current = current_rows[0]
            company = str(current.get("company") or "").strip()
            title = str(current.get("job_title") or current.get("title") or "").strip()
            if company:
                facts["current_company"] = company
                facts["current_employer"] = company
            if title:
                facts["current_position_title"] = title
        else:
            facts.pop("current_company", None)
            facts.pop("current_employer", None)
            facts.pop("current_position_title", None)

        history_locations: list[str] = []
        for row in [*work_rows, *list(profile.get("education") or [])]:
            if not isinstance(row, dict):
                continue
            loc = str(row.get("location") or "").strip()
            if loc and loc not in history_locations:
                history_locations.append(loc)
        if history_locations:
            facts["history_locations"] = " | ".join(history_locations[:16])

        # Skills/years are ordinary application facts and are useful for the
        # most common unknown required questions. Keep them flat/bounded so the
        # field resolver can map "years with VMware/Azure/etc." without seeing
        # the whole CV.
        skills = dict(profile.get("skills_years") or {})
        for raw_key, value in list(skills.items())[:40]:
            key = "years_" + str(raw_key).strip().casefold().replace(" ", "_")[:60]
            if value not in (None, ""):
                facts[key] = value

        # V66 application-policy facts. Explicit profile values always win; the
        # derived defaults reflect this project's established application policy
        # and keep legal/consent decisions available even during provider outages.
        facts.setdefault("requires_visa_sponsorship", applicant.needs_sponsorship())
        facts.setdefault("future_opportunities_consent", True)
        facts.setdefault("marketing_opt_in", False)
        return facts

    def _career_knowledge_data(self) -> dict[str, Any]:
        """Load optional local career evidence used for role-specific free text.

        This is intentionally local-first. The application runner should not
        depend on SharePoint/Drive/network availability just to answer a form.
        Without ``career_knowledge.json`` the normal profile/work history
        still works unchanged.
        """
        return applicant.knowledge()

    def _ai_applicant_context(self) -> dict[str, Any]:
        """Rich but credential-free applicant context for semantic answers."""
        try:
            profile = self._profile_data()
        except Exception:  # noqa: BLE001
            return {}
        personal = dict(profile.get("personal") or {})
        # Contact values are deterministic form facts and unnecessary for LLM
        # reasoning; omit them from the semantic context.
        for key in (
            "email", "phone", "phone_country_code", "street_address",
            "ats_password", "ats_password_previous", "password", "gender",
        ):
            personal.pop(key, None)
        context = {
            "personal": personal,
            "preferences": dict(profile.get("preferences") or {}),
            "skills_years": dict(profile.get("skills_years") or {}),
            "work_experience": list(profile.get("work_experience") or [])[:8],
            "education": list(profile.get("education") or [])[:5],
            "certifications": list(profile.get("certifications") or [])[:20],
        }
        career_knowledge = self._career_knowledge_data()
        if career_knowledge:
            context["career_knowledge"] = career_knowledge
        return context

    #: LinkedIn'in KENDİ Easy Apply modalının imzaları. External motor bunu
    #: asla doldurmamalı: Easy Apply ayrı, izole bir prosestir.
    _EASY_APPLY_MARKERS = (
        "div[data-test-modal][role='dialog']",
        ".jobs-easy-apply-modal",
        "div.jobs-easy-apply-content",
        "[data-test-modal-id='easy-apply-modal']",
        ".jobs-linkedin-apply-modal",
        "[class*='linkedin-apply'][role='dialog']",
        "[class*='linkedin-apply'][aria-modal='true']",
        "button[aria-label*='Easy Apply' i]",
        "button[aria-label*='LinkedIn Apply' i]",
    )

    def _linkedin_easy_apply_detected(self, page: Any) -> str:
        """Post-click guard for LinkedIn's native application experience.

        This is intentionally independent from the scanner classifier.  If the
        selected CTA was misclassified and LinkedIn stays on linkedin.com, the
        External engine must prove that no native application UI opened before
        it is allowed to build an ATS adapter.
        """
        try:
            url = str(getattr(page, "url", "") or "")
        except Exception:
            return ""
        host = urlparse(url).hostname or ""
        if "linkedin.com" not in host.casefold():
            return ""

        # Give a newly opened React modal a short bounded hydration window.
        for _ in range(4):
            for selector in self._EASY_APPLY_MARKERS:
                try:
                    locator = page.locator(selector).first
                    if locator.count() and locator.is_visible(timeout=180):
                        return selector
                except Exception:
                    continue

            try:
                evidence = page.evaluate(
                    r"""
                    () => {
                        const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                        const visible=el=>{
                            if(!el) return false;
                            const s=getComputedStyle(el), r=el.getBoundingClientRect();
                            return s.display!=='none' && s.visibility!=='hidden'
                                && r.width>40 && r.height>30;
                        };

                        // New LinkedIn Apply branding may keep old internal
                        // classes, use new classes, or expose only a generic
                        // Artdeco dialog. Detect the FORM CONTRACT, not a single
                        // CSS name.
                        const dialogs=[...document.querySelectorAll(
                            '[role="dialog"],[aria-modal="true"],.artdeco-modal'
                        )].filter(visible);

                        for(const dialog of dialogs){
                            const text=clean(dialog.innerText||'');
                            const html=String(dialog.outerHTML||'').slice(0,120000);
                            const branded=
                                /linkedin\s+apply|easy\s+apply/i.test(text+' '+html);
                            const applyInternals=
                                /jobs[-_].*apply|easy[-_]?apply|linkedin[-_]?apply/i.test(html);
                            const hasForm=!!dialog.querySelector(
                                'input,textarea,select,[role="combobox"],form'
                            );
                            const hasFlowButton=[...dialog.querySelectorAll(
                                'button,[role="button"]'
                            )].some(btn=>
                                /^(?:next|review|continue|submit(?: application)?|ileri|devam|gönder)$/i
                                    .test(clean(btn.innerText||btn.getAttribute('aria-label')||''))
                            );
                            const applicationText=
                                /contact info|resume|curriculum vitae|cover letter|additional questions|review your application/i
                                    .test(text);
                            if(
                                branded
                                || applyInternals
                                || (hasForm && hasFlowButton && applicationText)
                            ){
                                return 'native-apply-dialog';
                            }
                        }

                        // Last-resort post-click signal: if LinkedIn did not
                        // navigate away and the selected job still exposes a
                        // CTA explicitly branded LinkedIn Apply, External mode
                        // must not touch the page.
                        const rightApply=[...document.querySelectorAll(
                            'button,a,[role="button"]'
                        )].find(el=>{
                            if(!visible(el)) return false;
                            const r=el.getBoundingClientRect();
                            if((r.left+r.width/2)<innerWidth*.47) return false;
                            const t=clean([
                                el.innerText,
                                el.getAttribute('aria-label'),
                                el.getAttribute('title')
                            ].filter(Boolean).join(' '));
                            return /\blinkedin\s+apply\b|\beasy\s+apply\b/i.test(t);
                        });
                        return rightApply ? 'native-apply-cta' : '';
                    }
                    """
                )
                if evidence:
                    return str(evidence)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_linkedin_easy_apply_detected")

            try:
                page.wait_for_timeout(120)
            except Exception:
                break
        return ""


    def _dismiss_easy_apply_modal(self, page: Any) -> None:
        """Modalı kapat ki sıradaki ilan temiz bir sayfada başlasın."""
        for selector in (
            "button[aria-label*='Dismiss' i]",
            "button[aria-label*='Kapat' i]",
            "button[data-test-modal-close-btn]",
        ):
            try:
                button = page.locator(selector).first
                if button.count() and button.is_visible(timeout=300):
                    button.click(timeout=1500)
                    page.wait_for_timeout(200)
                    break
            except Exception:
                continue
        try:
            page.keyboard.press("Escape")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_dismiss_easy_apply_modal")

    def _database_health_boundary(self) -> None:
        """Check every External DB at a safe between-fields/jobs boundary.

        A learning/audit database is never allowed to make a browser tab fail.
        The DAO classes preserve a corrupt DB/WAL/SHM set and reopen a clean
        schema.  Existing object references remain valid after recovery.
        """
        try:
            self.tracking_db.ensure_healthy()
        except Exception as exc:  # noqa: BLE001
            print(f"[DB-RECOVERY] tracking health check failed: {type(exc).__name__}: {exc}")
        if self._memory_db is not None:
            try:
                self._memory_db.ensure_healthy()
            except Exception as exc:  # noqa: BLE001
                print(f"[DB-RECOVERY] answer-memory health check failed: {type(exc).__name__}: {exc}")
        ai_memory = getattr(self._ai, "memory", None)
        if ai_memory is not None:
            try:
                ai_memory.ensure_healthy()
            except Exception as exc:  # noqa: BLE001
                # Learning is auxiliary. The form continues even if this
                # diagnostic check itself cannot complete.
                print(f"[DB-RECOVERY] AI-learning health check failed: {type(exc).__name__}: {exc}")

    def _ai_memo(self, call: str, field: Any, job_id: str) -> tuple[dict, tuple]:
        """This job's memo of model answers, and the key of this question.

        ONE QUESTION, ONE MODEL CALL PER JOB.

        A write that fails, a recovery pass and a manual resume each start the
        field over, and each of them used to ask the model again: one HeyJobs
        Ja/Nein question cost five calls and a SuccessFactors source list three,
        every one returning the same answer. The key is what the model is shown
        of the question -- label, control kind, options and the site's own
        validation message -- so a new message from the site still gets a new
        answer.
        """
        memo = getattr(self, "_ai_answer_memo", None)
        if memo is None or getattr(self, "_ai_answer_memo_job", None) != str(job_id):
            memo = {}
            self._ai_answer_memo = memo
            self._ai_answer_memo_job = str(job_id)
        key = (
            call,
            normalize_text(str(getattr(field, "label", "") or "")),
            str(getattr(field, "kind", "") or "").casefold(),
            tuple(normalize_text(str(item)) for item in (getattr(field, "options", None) or [])),
            normalize_text(str(getattr(field, "error", "") or "")),
            # ONE LABEL, SEVERAL ROWS. Red Bull's education and experience
            # editors each have a "Beschreibung"; keyed by label alone the
            # education text was reused for the Contoso job. A text box's
            # card (its context) is part of its question.
            normalize_text(str(getattr(field, "context_text", "") or ""))[:160]
            if str(getattr(field, "kind", "") or "").casefold() in {"text", "textarea"} else "",
        )
        return memo, key

    @staticmethod
    def _ai_answer_on_list(field: Any, value: Any) -> bool:
        """An answer that is not one of the control's options is not reused."""
        options = list(getattr(field, "options", None) or [])
        if not options or value is None or not str(value).strip():
            return True
        from .local_engine.utils import find_option
        return find_option(str(value), options) is not None

    def _ai_resolve_field_action(
        self, field: Any, form_state: dict[str, Any], job: Any, job_id: str, page: Any
    ) -> dict[str, Any] | None:
        """V66 full-form semantic planner -> one current-field action."""
        if not getattr(self._ai, "enabled", False):
            return None
        memo, key = self._ai_memo("action", field, job_id)
        if key in memo:
            plan, meta = memo[key]
            self._ai.last_answer_meta = dict(meta)
            print(f"      [AI-MEMO] {str(getattr(field, 'label', ''))[:70]}: bu ilanda zaten soruldu; model yeniden çağrılmadı")
            return dict(plan) if isinstance(plan, dict) else plan
        banked = None
        bank = getattr(self._ai, "reusable_accepted_answer", None)
        # WHERE HE LIVES IS NOT A HABIT. KBR's "What is your current location?"
        # (ACT / NSW / QLD ...) got "NSW" from an earlier Australian form.
        # A ROW FIELD IS A RECORD OF ITS OWN ROW. NOV's single Oracle language
        # editor held Turkish (row 1); the bank wrote "English (United
        # Kingdom)" over it and Turkish's "Native" stayed on English.
        row_field = re.fullmatch(
            r"(?i)\W*(?:\*\s*)?(?:language\s*\d*|languages?|language name|proficiency|level(?: of language \d+)?|degree|school|university|institution|"
            r"company|employer|job title|title|field of study|major|discipline|from|to|start date|end date)\W*(?:required)?\W*",
            str(getattr(field, "label", "") or ""),
        )
        # "DO YOU MEET THE BASIC QUALIFICATIONS FOR THIS ROLE?" is about this
        # advert, not the last one (2026-12-26).
        if callable(bank) and not row_field and not re.search(
            r"(?i)\b(?:meet|have|possess)\b.{0,60}\b(?:qualifications?|requirements?)\b",
            str(getattr(field, "label", "") or ""),
        ) and not re.search(
            r"(?i)\b(current(?:ly)? (?:location|based|live|reside)|where (?:do|are) you (?:currently )?(?:live|reside|based|located)|residen\w*)\b",
            str(getattr(field, "label", "") or ""),
        ):
            banked = bank(field)
        if banked:
            print(f"      [ANSWER-BANK] {str(getattr(field, 'label', ''))[:70]}: gönderilmiş başvurulardan '{banked[:40]}' (AI çağrılmadı)")
            obs.event("ai.answer_bank_hit", label=str(getattr(field, "label", ""))[:120], answer=banked[:80])
            plan = {"status": "planned", "intent": "ANSWER_BANK", "action": "select_option",
                    "value": banked, "confidence": 0.9, "grounding_keys": ["answer_bank"],
                    "short_reason": "same question and options answered in a submitted application"}
            memo[key] = (dict(plan), {"source": "ANSWER_BANK"})
            return plan
        plan = self._ai_resolve_field_action_uncached(field, form_state, job, job_id, page)
        # A REFUSAL IS NOT AN ANSWER TO REMEMBER. NEC (SmartRecruiters): every
        # route was rate-limited, the below-gate plan was refused, memoized,
        # and "restrictions on your working hours?" was never asked again --
        # the job looped on it (2026-12-21).
        usable = isinstance(plan, dict) and (
            str(plan.get("status") or "").lower() in {"planned", "complete", "action_planned", "ok"}
            and (str(plan.get("value") or plan.get("option_text") or "").strip()
                 or str(plan.get("action") or "") not in {"fill_text", "select_option", ""})
        )
        if usable and self._ai_answer_on_list(field, plan.get("value")):
            memo[key] = (dict(plan), dict(getattr(self._ai, "last_answer_meta", {}) or {}))
        return plan

    def _ai_resolve_field_action_uncached(
        self, field: Any, form_state: dict[str, Any], job: Any, job_id: str, page: Any
    ) -> dict[str, Any] | None:
        try:
            from urllib.parse import urlparse
            url = str(getattr(page, "url", "") or "")
            return self._ai.resolve_field_action(
                field,
                form_state,
                job_id=str(job_id),
                ats=str(getattr(job, "ats_name", "") or ""),
                host=str(urlparse(url).hostname or ""),
                known_facts=self._ai_known_facts(),
                applicant_context=self._ai_applicant_context(),
                job_context={
                    "title": role_title(str(getattr(job, "title", "") or "")),
                    "company": str(getattr(job, "company", "") or ""),
                    "location": str(getattr(job, "location", "") or ""),
                    "description": str(getattr(job, "description", "") or "")[:6000],
                },
                allowed_fact_keys=None,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[FORM-AGENT] boundary error: {type(exc).__name__}: {exc}")
            return None

    @staticmethod
    def _page_identity(page: Any, adapter: Any) -> tuple[str, frozenset[str]]:
        """Where the tab is and which questions it shows, for "did it move on"."""
        try:
            where = LocalFallbackProcessor._url_identity(str(page.url or ""))
        except Exception:  # noqa: BLE001
            where = ""
        try:
            labels = LocalFallbackProcessor._label_identity(
                list(adapter.form.extract_fields())
            )
        except Exception:  # noqa: BLE001
            labels = frozenset()
        return where, labels

    def _manual_page_advanced(
        self, page: Any, adapter: Any, before: tuple[str, frozenset[str]],
    ) -> bool:
        """The human pressed the way forward while the prompt was open.

        The prompt says "fix it in the browser", and the fix is often the very
        button the engine could not find. The next pass then stood on a page it
        had not reached itself and read it with the old page's state: Mercell's
        /thanks/ page had its "connect with us" boxes filled as the application,
        and Blauwtrust's /applied page was refused as success ("hint ignored;
        success evidence yok") because the engine never pressed Submit.
        """
        # A pause during the prompt may have moved the job to another tab.
        if self._resumed_page is not None and self._resumed_page is not page:
            return True
        # Same URL, a different step (SPA): most of the questions changed.
        return self._identity_advanced(before, self._page_identity(page, adapter))

    @staticmethod
    def _announce_manual_advance(page: Any, code: str) -> None:
        print(
            "[MANUAL-ASSIST] sayfa elle ilerletildi; önceki sayfanın cevap "
            "fişleri bırakıldı, yeni sayfa baştan okunacak (başarı ekranıysa tanınacak)."
        )
        obs.event(
            "manual.page_advanced",
            code=str(code or ""),
            url=str(getattr(page, "url", "") or "")[:200],
        )

    @staticmethod
    def _manual_state_signature(code: str, message: str, adapter: Any) -> str:
        """What "nothing has changed since we last asked for help" means.

        The checkpoint alone is too coarse -- the same code is raised while the
        operator is halfway through fixing the page -- so the live form goes
        into the signature too: each control's key, its current value and any
        validation error it is showing. A person typing in the browser moves
        this; a page nobody is touching does not.

        Signing nothing (an unreadable form) returns "", which the caller
        treats as a change: the benefit of the doubt belongs to the operator.
        """
        try:
            fields = list(adapter.form.extract_fields())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_manual_state_signature")
            return ""
        if not fields:
            return ""
        parts = [str(code or ""), " ".join(str(message or "").split())[:200]]
        for field in fields:
            parts.append(
                f"{getattr(field, 'key', '')}|{getattr(field, 'value', '')}"
                f"|{getattr(field, 'error', '')}|{getattr(field, 'valid', True)}"
            )
        return stable_hash(*parts)

    def _record_manual_form_corrections(
        self,
        adapter: Any,
        before_fields: list[Any],
        job: Any,
        job_id: str,
        page: Any,
    ) -> int:
        """Learn only exact fields the user changed and the form now accepts."""
        try:
            after_fields = list(adapter.form.extract_fields())
        except Exception:
            return 0

        def identity(field: Any) -> tuple[str, str]:
            return (
                normalize_text(str(getattr(field, "label", "") or "")),
                str(getattr(field, "kind", "") or "").casefold(),
            )

        before_by_key = {identity(field): field for field in before_fields if identity(field)[0]}
        learned = 0
        host = str(urlparse(str(getattr(page, "url", "") or "")).hostname or "")
        ats = str(getattr(job, "ats_name", "") or "")
        from .local_engine.ai.form_agent_v2 import classify_intent

        for current in after_fields:
            prior = before_by_key.get(identity(current))
            if prior is None or not bool(getattr(current, "answered", False)):
                continue
            if not bool(getattr(current, "valid", True)) or str(getattr(current, "error", "") or "").strip():
                continue
            old_value = str(getattr(prior, "value", "") or "").strip()
            new_value = str(getattr(current, "value", "") or "").strip()
            if not new_value or normalize_text(old_value) == normalize_text(new_value):
                continue
            # Only a previously blank/invalid/error field is a correction; do
            # not treat unrelated browser autofill churn as human feedback.
            if bool(getattr(prior, "answered", False)) and bool(getattr(prior, "valid", True)) and not str(getattr(prior, "error", "") or "").strip():
                continue
            if str(getattr(current, "kind", "") or "") in {
                "select", "combobox", "radio", "checkbox", "checkbox_group"
            }:
                try:
                    if not adapter.form._live_field_matches(current, new_value):
                        continue
                except Exception:
                    continue
            intent = classify_intent(
                str(getattr(current, "label", "") or ""),
                str(getattr(current, "context_text", "") or ""),
                kind=str(getattr(current, "kind", "") or ""),
                options=list(getattr(current, "options", []) or []),
            )
            try:
                adapter.form.answer_engine.remember_verified_answer(
                    label=str(getattr(current, "label", "") or ""),
                    field_type=str(getattr(current, "kind", "") or ""),
                    options=list(getattr(current, "options", []) or []),
                    answer=new_value,
                    context_text=str(getattr(current, "context_text", "") or ""),
                    job=job,
                    canonical_intent=intent,
                    source="MANUAL_CORRECTION",
                    confidence=1.0,
                    evidence_level="MANUAL_CONFIRMED",
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_record_manual_form_corrections")
            try:
                self._ai.record_accepted_answer(
                    current, new_value,
                    {
                        "source": "MANUAL_CORRECTION",
                        "intent": intent,
                        "confidence": 1.0,
                        "evidence_level": "MANUAL_CONFIRMED",
                    },
                    job_id=str(job_id), host=host, ats=ats,
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_record_manual_form_corrections")
            learned += 1
        if learned:
            print(f"[MANUAL-LEARN] accepted corrections persisted: {learned}")
        return learned

    def _ai_resolve_field(self, field: Any, job: Any, job_id: str, page: Any) -> str | None:
        """Field-specific semantic AI: question -> known fact -> DOM answer.

        This runs inside FormEngine before the generic page-recovery agent.
        It means the model sees the actual question/options, not an unrelated
        missing navigation button.
        """
        if not getattr(self._ai, "enabled", False):
            return None
        memo, key = self._ai_memo("answer", field, job_id)
        if key in memo:
            answer, meta = memo[key]
            self._ai.last_answer_meta = dict(meta)
            print(f"      [AI-MEMO] {str(getattr(field, 'label', ''))[:70]}: bu ilanda zaten soruldu; model yeniden çağrılmadı")
            return answer
        answer = self._ai_resolve_field_uncached(field, job, job_id, page)
        if answer is not None and str(answer).strip() and self._ai_answer_on_list(field, answer):
            memo[key] = (answer, dict(getattr(self._ai, "last_answer_meta", {}) or {}))
        return answer

    def _ai_resolve_field_uncached(self, field: Any, job: Any, job_id: str, page: Any) -> str | None:
        try:
            from urllib.parse import urlparse
            url = str(getattr(page, "url", "") or "")
            return self._ai.resolve_field_answer(
                field,
                job_id=str(job_id),
                ats=str(getattr(job, "ats_name", "") or ""),
                host=str(urlparse(url).hostname or ""),
                known_facts=self._ai_known_facts(),
                applicant_context=self._ai_applicant_context(),
                job_context={
                    "title": role_title(str(getattr(job, "title", "") or "")),
                    "company": str(getattr(job, "company", "") or ""),
                    "location": str(getattr(job, "location", "") or ""),
                    "description": str(getattr(job, "description", "") or "")[:6000],
                },
                allowed_fact_keys=None,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[AI-FIELD] boundary error: {type(exc).__name__}: {exc}")
            return None

    def _ai_preflight_form(
        self, page: Any, adapter: Any, job: Any, job_id: str, purpose: str
    ) -> dict[str, Any]:
        if not getattr(self._ai, "enabled", False):
            return {"ready": True, "skipped": True}
        try:
            return self._ai.audit_form(
                page, getattr(adapter, "form", None),
                job_id=str(job_id),
                ats=str(getattr(job, "ats_name", "") or ""),
                stage=str(getattr(adapter, "stage", "") or ""),
                purpose=str(purpose or "preflight"),
                known_facts=self._ai_known_facts(),
                applicant_context=self._ai_applicant_context(),
                job_context={
                    "title": role_title(str(getattr(job, "title", "") or "")),
                    "company": str(getattr(job, "company", "") or ""),
                    "location": str(getattr(job, "location", "") or ""),
                    "description": str(getattr(job, "description", "") or "")[:6000],
                },
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[AI-AUDIT] boundary error: {type(exc).__name__}: {exc}")
            return {"ready": True, "error": str(exc)}
        finally:
            # A model call is the longest uninterruptible stretch in a
            # run. Honor a pause on the way OUT of it, before its verdict
            # is acted on -- otherwise the key looks dead for the whole
            # request and then the engine clicks anyway.
            self._check_hot_skip()

    def _ai_click_page(
        self, page: Any, adapter: Any, job: Any, job_id: str,
        purpose: str, allow_final_submit: bool
    ) -> dict[str, Any]:
        if not getattr(self._ai, "enabled", False):
            return {"executed": False}
        try:
            return self._ai.autopilot_click(
                page, getattr(adapter, "form", None),
                job_id=str(job_id),
                ats=str(getattr(job, "ats_name", "") or ""),
                stage=str(getattr(adapter, "stage", "") or ""),
                purpose=str(purpose or "transition"),
                allow_final_submit=bool(allow_final_submit),
                known_facts=self._ai_known_facts(),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[AI-CLICK] boundary error: {type(exc).__name__}: {exc}")
            return {"executed": False, "reason": str(exc)}
        finally:
            # A model call is the longest uninterruptible stretch in a
            # run. Honor a pause on the way OUT of it, before its verdict
            # is acted on -- otherwise the key looks dead for the whole
            # request and then the engine clicks anyway.
            self._check_hot_skip()

    def _ai_supervise_page(self, page: Any, adapter: Any, job: Any, job_id: str) -> dict[str, Any]:
        if not getattr(self._ai, "enabled", False):
            return {}
        try:
            return self._ai.supervise_page(
                page,
                getattr(adapter, "form", None),
                job_id=str(job_id),
                ats=str(getattr(job, "ats_name", "") or ""),
                stage=str(getattr(adapter, "stage", "") or ""),
                known_facts=self._ai_known_facts(),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[AI-SUPERVISOR] boundary error: {type(exc).__name__}: {exc}")
            return {}
        finally:
            # A model call is the longest uninterruptible stretch in a
            # run. Honor a pause on the way OUT of it, before its verdict
            # is acted on -- otherwise the key looks dead for the whole
            # request and then the engine clicks anyway.
            self._check_hot_skip()

    def close(self) -> None:
        try:
            self._manual_pause.stop()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "close")
        try:
            self._ai.close()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "close")
        if self._memory_db is not None:
            self._memory_db.close()
            self._memory_db = None

    def process_job(self, linkedin_job_id: str) -> bool:
        """Process exactly one LOCAL_PENDING job immediately."""
        if self.unattended is not None:
            return self._process_job_unattended(str(linkedin_job_id))
        return self._process_job_core(linkedin_job_id)

    def _process_job_unattended(self, job_id: str) -> bool:
        """One job, and the R pass the person asked for while it ran."""
        done = self._process_job_guarded(job_id)
        if getattr(self, "_registration_pass_running", False):
            return done
        interrupted = self.__dict__.pop("_r_interrupted", "")
        if self._manual_pause.consume_registration_check() or interrupted:
            self._registration_pass()
            if interrupted:
                print(f"[R] bırakılan ilan yeniden dolduruluyor: {interrupted}")
                self.unattended.attempted.discard(interrupted)
                self.tracking_db.set_status(interrupted, "LOCAL_PENDING", "")
                done = self._process_job_unattended(interrupted)
        return done

    def _process_job_guarded(self, job_id: str) -> bool:
        """One job under the unattended guard: one budget, one recorded outcome."""
        from .unattended import UnattendedStop, ats_key_of

        guard = self.unattended
        stop = guard.limits_reached()
        if stop:
            raise UnattendedStop(stop)
        for _ in range(3):
            if guard.disk_ok():
                break
            print("[GÖZETİMSİZ] disk dolmak üzere; 5 dk bekleniyor.")
            time.sleep(300)
        else:
            guard.stop_reason = "disk dolu"
            raise UnattendedStop(guard.stop_reason)
        row = self.tracking_db.get_job(job_id)
        if row is None or str(row["status"] or "") not in {"LOCAL_PENDING", "LOCAL_FAILED"}:
            return self._process_job_core(job_id)
        url = str(row["final_url"] or row["external_url"] or "")
        operator_rerun = job_id in self.__dict__.get("_operator_reruns", set())
        skip = "" if operator_rerun else guard.should_skip(job_id, ats_key_of(str(row["ats"] or ""), url))
        if skip:
            print(f"[GÖZETİMSİZ] ilan atlandı: {skip}")
            return False
        try:
            # A job handed in by name is tried whatever the site's record says.
            barren = "" if _operator_job(job_id) else self.tracking_db.host_never_succeeds(
                url, code_since=self._engine_changed_at())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "host_never_succeeds")
            barren = ""
        capped = self._site_capped(url) or self._site_quota_reason(row, url)
        if capped:
            barren = capped
        if not barren:
            try:
                from .local_engine.account_registry import AccountRegistry

                if AccountRegistry(self.tracking_db.path).cannot_register(url):
                    barren = "bu işverenin kayıt formu profil değerini sunmuyor (hesap açılamaz, DB kaydı)"
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "account_registry.cannot_register")
        if not barren:
            barren = self.tracking_db.resting_same_link(row)
        if barren and operator_rerun:
            barren = ""
        if barren:
            print(f"[GÖZETİMSİZ] ilan atlandı: {barren}")
            obs.event("unattended.host_skip", job_id=job_id, reason=barren)
            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", barren)
            self.tracking_db.rest_for(job_id, hours=72)
            return False
        twin = "" if operator_rerun else self.tracking_db.sent_same_link(row)
        if twin:
            print(f"[SKIP-DB] aynı işveren bağlantısına zaten başvuruldu: {twin}")
            obs.event("unattended.same_link", job_id=job_id, twin=twin)
            self.tracking_db.set_status(job_id, "ALREADY_APPLIED", f"Aynı işveren bağlantısı: {twin}")
            return False
        self._resume_account_captchas()
        # R closes no tab of the person's (a pass from the menu meets tabs
        # they opened themselves).
        if self._nobody_watching() and not getattr(self, "_registration_pass_running", False):
            self._unattended_tab_hygiene()
        guard.job_started(job_id, row)
        self._last_capture_path = ""
        try:
            return self._process_job_core(job_id)
        finally:
            fresh = self.tracking_db.get_job(job_id)
            status = str(fresh["status"] or "") if fresh is not None else ""
            message = str(fresh["last_error"] or "") if fresh is not None else ""
            job = guard.job
            if (
                job is not None
                and job.submit_attempted
                and status not in {"LOCAL_SUBMITTED", "CAPTCHA_PENDING", "LOCAL_UNCONFIRMED"}
                and (job.abort is not None or status in {"LOCAL_FAILED", "LOCAL_IN_PROGRESS"})
            ):
                # Submit was pressed and the job ended abruptly: whether it
                # went is unknown, and a second application is worse.
                cause = job.abort[1] if job.abort else message
                message = f"gönderim denendi, sonuç belirsiz ({cause})"
                self.tracking_db.set_status(job_id, "LOCAL_UNCONFIRMED", message)
                status = "LOCAL_UNCONFIRMED"
            elif status == "LOCAL_IN_PROGRESS":
                self.tracking_db.set_status(job_id, "LOCAL_FAILED", message or "job ended without an outcome")
            try:
                page_url = str(getattr(self._current_page, "url", "") or "")
            except Exception:  # noqa: BLE001
                page_url = ""
            # The Apply click can land on the maintenance page too (Workday
            # weekend window): the site was down, the job is not a failure.
            if status != "LOCAL_SUBMITTED" and (
                _MAINTENANCE_URL.search(page_url)
                or (status not in {"CAPTCHA_PENDING", "LOCAL_UNCONFIRMED"} and _page_in_maintenance(self._current_page))
            ):
                message, rest_hours = _rest_reason(self._current_page, page_url)
                self.tracking_db.maintenance_rest(job_id, message, hours=rest_hours)
                status = "LOCAL_SKIPPED"
                obs.event("job.site_maintenance", url=page_url[:200])
            guard.job_finished(status, message, debug_path=self._last_capture_path, page_url=page_url)
            if self._nobody_watching():
                self._unattended_session_check()

    # A SITE AT ITS APPLICATION CAP TAKES NO FORM FROM ANYONE'S JOB (Amazon:
    # 10 active applications). One sighting rests the whole site for 48 h,
    # across restarts -- each later Amazon job was filled to the end and
    # refused at Submit (2026-10-25).
    _SITE_CAP_HOURS = 48.0

    @staticmethod
    def _site_cap_key(url: str) -> str:
        from urllib.parse import urlsplit
        split = urlsplit(str(url or ""))
        host = (split.hostname or "").casefold()
        parts = host.split(".")
        base = ".".join(parts[-2:]) if len(parts) >= 2 else host
        # google.com is many services: only its careers site has the cap
        # (a Google Forms application must not inherit it).
        if base == "google.com":
            # LinkedIn links to careers.google.com, which redirects there: two
            # Google jobs in a row were opened under a noted cap (2026-12-12).
            careers = "/about/careers" in split.path or host == "careers.google.com"
            return "google.com/about/careers" if careers else host
        # A shared ATS host is many employers: the cap is the tenant's
        # (jobs.ashbyhq.com/elevenlabs), never every Ashby job.
        if base in {"ashbyhq.com", "lever.co", "greenhouse.io", "workable.com", "smartrecruiters.com", "personio.de", "recruitee.com", "teamtailor.com"}:
            first = next((seg for seg in split.path.split("/") if seg), "")
            return f"{host}/{first.casefold()}" if first and host.startswith(("jobs.", "boards.", "apply.", "job-boards.")) else host
        return base

    # SITES THAT RATION APPLICATIONS (user, 2026-10-26): Google Careers takes
    # 3 in 30 days, Amazon keeps 10 active. Our own ledger counts what was
    # sent; at the limit the site is not opened, and below it only adverts
    # whose title IS one of the searched roles spend the quota.
    _DEFAULT_SITE_QUOTAS = {
        "google.com/about/careers": {"max": 3, "days": 30},
        # Amazon counts ACTIVE ones (rejections free a slot): no ledger count,
        # the site's own cap sentence (site_caps) and the title rule decide.
        "amazon.jobs": {"max": 0, "days": 60},
    }

    def _site_quota_reason(self, row: Any, url: str) -> str:
        key = self._site_cap_key(url)
        quotas = dict(self.local_cfg.get("site_quotas") or self._DEFAULT_SITE_QUOTAS)
        quota = quotas.get(key)
        if not quota:
            return ""
        from datetime import datetime, timedelta, timezone
        since = (datetime.now(timezone.utc) - timedelta(days=float(quota.get("days") or 30))).isoformat()
        like = f"%{key}%"
        try:
            sent = int(self.tracking_db.conn.execute(
                "SELECT COUNT(*) FROM external_jobs WHERE status IN ('LOCAL_SUBMITTED','CAPTCHA_PENDING','LOCAL_UNCONFIRMED')"
                " AND COALESCE(applied_at, updated_at) >= ? AND (final_url LIKE ? OR external_url LIKE ?)",
                (since, like, like),
            ).fetchone()[0])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "site_quota_count")
            return ""
        limit = int(quota.get("max") or 0)
        if limit and sent >= limit:
            return f"site kotası dolu: {key} {sent}/{limit} ({int(quota.get('days') or 0)} gün)"
        title = normalize_text(str(row["title"] or "")) if row is not None else ""
        keywords = [normalize_text(str(k)) for k in (dict(self.config.get("external") or {}).get("search_rotation") or {}).get("keywords") or []]
        if title and keywords and not any(k and k in title for k in keywords):
            return f"kotalı site ({key} {sent}/{limit}): unvan aranan rollerden biri değil"
        return ""

    def _site_caps_path(self) -> Path:
        return Path(__file__).resolve().parents[2] / "data" / "external_runtime" / "site_caps.json"

    #: The site's own sentence that it takes no more applications from them
    #: for now (Google: "You've reached the limit of 3 applications in a 30
    #: day window" -- 16 jobs a night ended as "no Apply button" on it).
    _APPLICATION_CAP_RX = re.compile(
        r"reached the (?:maximum number|limit) of (?:\d+ )?(?:job )?applications"
        r"|hit the limit of \d+ (?:job )?applications"
        # Emirates: "limit of five active applications for UAE-based jobs".
        r"|reached the limit of \w+ (?:active |open |job )?applications"
        r"|you can'?t submit an application at this time"
        r"|maximum number of (?:active )?applications"
        r"|reached the application limit"
        r"|limiting applications"
        # OpenAI (Ashby): "Candidates may not apply more than 5 times in any
        # 180 day span" was stored as sent-unconfirmed, twice (2026-12-19).
        r"|may not apply more than \d+ times"
        r"|applied for a position in this \w+ within the last \d+ days",
        re.I,
    )

    def _landing_reports_application_cap(self, page) -> tuple[str, float]:
        """(the cap sentence, hours to rest) when the page refuses for a cap."""
        try:
            text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 8000)") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "landing_application_cap")
            return "", 0.0
        hit = self._APPLICATION_CAP_RX.search(text)
        if not hit:
            return "", 0.0
        window = re.search(r"(\d{1,3})[ -]day", text[hit.start(): hit.end() + 120], re.I)
        hours = float(window.group(1)) * 24 if window else self._SITE_CAP_HOURS
        line = next((ln.strip() for ln in text.splitlines() if hit.group(0).casefold() in ln.casefold()), hit.group(0))
        return line[:200], hours

    def _note_site_cap(self, url: str, hours: float | None = None) -> None:
        import json as _json
        key = self._site_cap_key(url)
        if not key:
            return
        path = self._site_caps_path()
        try:
            caps = _json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            caps[key] = time.time() + float(hours or self._SITE_CAP_HOURS) * 3600
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_json.dumps(caps), encoding="utf-8")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "note_site_cap")

    def _site_capped(self, url: str) -> str:
        import json as _json
        key = self._site_cap_key(url)
        path = self._site_caps_path()
        try:
            caps = _json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except Exception:  # noqa: BLE001
            return ""
        until = float(caps.get(key) or 0)
        if until > time.time():
            hours = int((until - time.time()) / 3600) + 1
            return f"site başvuru sınırında: {key} (~{hours} sa sonra yeniden)"
        return ""

    def _engine_changed_at(self) -> str:
        """UTC time of the last commit touching the external engine (cached 10 min)."""
        cached = getattr(self, "_engine_changed_cache", None)
        if cached and time.time() - cached[0] < 600:
            return cached[1]
        import subprocess
        from datetime import datetime, timezone
        value = ""
        try:
            out = subprocess.run(
                ["git", "log", "-1", "--format=%cI", "--", "app/external"],
                cwd=str(Path(__file__).resolve().parents[2]), capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            if out:
                value = datetime.fromisoformat(out).astimezone(timezone.utc).replace(microsecond=0).isoformat()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "engine_changed_at")
        self._engine_changed_cache = (time.time(), value)
        return value

    def _extend_job_budget(self, seconds: float, *, reason: str) -> None:
        """A job the page agent is moving forward keeps its clock running longer.

        Howmet (Oracle) was rescued twice -- a broken language row deleted, a
        new one filled -- and then cut at 480 s one step from Submit. Progress
        the agent proved earns time, at most twice per job.
        """
        used = int(getattr(self, "_job_budget_extensions", 0) or 0)
        if used >= 2:
            return
        self._job_budget_extensions = used + 1
        if getattr(self, "_job_budget_started", 0.0):
            self._job_budget_started = float(self._job_budget_started) + seconds
        guard = self.unattended
        job = getattr(guard, "job", None) if guard is not None else None
        if job is not None:
            try:
                job.started = float(job.started) + seconds
                job.novelty_at = time.monotonic()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_extend_job_budget")
        print(f"[JOB-BUDGET] +{int(seconds)} sn: {reason}")
        obs.event("job.time_budget_extended", seconds=int(seconds), reason=reason[:160])

    def _nobody_watching(self) -> bool:
        """Mode 3: no prompt waits for a person, a repeated wall ends the job."""
        guard = self.unattended
        return guard is not None and not getattr(guard, "attended", False)

    @contextlib.contextmanager
    def _console_prompt(self):
        """The operator's prompt: its wait is not the job standing still."""
        self._console_hold = True
        try:
            with self._manual_pause.console_prompt():
                yield
        finally:
            self._console_hold = False
            if self.unattended is not None:
                self.unattended.touch(budget=False)

    @staticmethod
    def _url_key(url: str) -> str:
        from urllib.parse import urlsplit
        parts = urlsplit(str(url or ""))
        return f"{parts.netloc.casefold()}{parts.path.rstrip('/')}"

    #: Which source's jobs this process owns (runner sets "indeed"). The LinkedIn
    #: and Indeed runs share external_apply.db; the Indeed run re-ran a LinkedIn
    #: job's pending registration (2026-11-28) and closed its own search tab.
    job_source = "linkedin"

    def _owns_job(self, job_id: str) -> bool:
        return str(job_id or "").startswith("indeed_") == (self.job_source == "indeed")

    def _captcha_pending_urls(self) -> set[str]:
        try:
            rows = self.tracking_db.conn.execute(
                "select final_url, external_url from external_jobs where status='CAPTCHA_PENDING'"
            ).fetchall()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_captcha_pending_urls")
            return set()
        keys = {self._url_key(u) for row in rows for u in row if u}
        # The exact page each form was left on (unattended.keep_captcha_tab).
        try:
            import json as _json
            store = Path(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
            if store.exists():
                pending = {str(r[0]) for r in self.tracking_db.conn.execute(
                    "select linkedin_job_id from external_jobs where status='CAPTCHA_PENDING'").fetchall()}
                for job, url in dict(_json.loads(store.read_text(encoding="utf-8"))).items():
                    if job in pending and url:
                        keys.add(self._url_key(url))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_captcha_pending_urls.store")
        return keys

    def _adopt_account_captcha_tabs(self) -> None:
        """After a restart, find the registration CAPTCHA tabs again by their page.

        captcha_tabs lives in memory; the tabs outlive the process. A job whose
        note says it waits on a registration CAPTCHA is matched to the open tab
        still on the page it was left on (data/captcha_tabs.json).
        """
        guard = self.unattended
        if getattr(self, "_account_tabs_adopted", False):
            return
        self._account_tabs_adopted = True
        try:
            import json as _json
            store = Path(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
            left_on = dict(_json.loads(store.read_text(encoding="utf-8"))) if store.exists() else {}
            rows = self.tracking_db.conn.execute(
                "select linkedin_job_id from external_jobs where status='CAPTCHA_PENDING' and last_error like ?",
                (f"%{ACCOUNT_CAPTCHA_NOTE}%",)).fetchall()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "adopt_account_captcha_tabs")
            return
        known = {str(t.get("job_id")) for t in guard.captcha_tabs}
        for (job_id,) in rows:
            job_id = str(job_id)
            url = str(left_on.get(job_id) or "")
            if not url or job_id in known or not self._owns_job(job_id):
                continue
            for candidate in list(self.context.pages):
                try:
                    # A shared host serves every employer from one path
                    # (career8.successfactors.com/career): SPX FLOW's open
                    # tab was adopted as Fiery's. The stored address is the
                    # tab's own, query included, when it has one.
                    current = str(candidate.url or "")
                    same = (current == url) if "?" in url else (self._url_key(current) == self._url_key(url))
                    if not candidate.is_closed() and same:
                        guard.captcha_tabs.append({"job_id": job_id, "url": url, "page": candidate, "open": True, "account": True})
                        print(f"[GÖZETİMSİZ] kayıt CAPTCHA sekmesi yeniden bulundu: {job_id}")
                        break
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "adopt_account_captcha_tabs.page")

    #: How long the R pass waits on one tab for the person's tick.
    _R_TICK_WAIT_S = 150
    #: After R, CAPTCHAs met by the reruns are waited for this long.
    _R_PRESENT_S = 30 * 60

    def _operator_ticks_captcha(self, page) -> bool:
        """While the person is doing the registration tabs, wait for the tick.

        A rerun is only worth it when the page CHANGED: a tick that was not
        there before, or a new address. The Lever form (its hCaptcha opens
        after Submit) and an iCIMS page already ticked read as "passed" at
        once and the same form was filled three times over (2026-11-20). A
        page that is ticked but still held is the person's: they press the
        button; the wait ends when the page moves on.
        """
        if time.monotonic() >= float(getattr(self, "_operator_present_until", 0.0) or 0.0):
            return False
        from .local_engine.dom_utils import _captcha_solution_present

        job_id = str(getattr(self, "_current_job_id", "") or "")
        tries = self.__dict__.setdefault("_operator_tick_tries", {})
        try:
            start_url = str(page.url or "")
            ticked_before = bool(_captcha_solution_present(page))
            widget_before = bool(has_security_challenge(page))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "operator_ticks_captcha.start")
            return False
        key = (job_id, start_url.split("#")[0])
        if tries.get(key, 0) >= 2:
            print("[R] bu sayfa iki kez sürdürüldü, ilerlemedi; sekme sende kalıyor.")
            return False
        tries[key] = tries.get(key, 0) + 1
        try:
            page.bring_to_front()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "operator_ticks_captcha.front")
        play_soft_alert()
        if ticked_before or not widget_before:
            print(f"[R] form dolu; CAPTCHA/gönder sende (Submit'e bas, çıkan CAPTCHA'yı çöz) -- "
                  f"sayfa ilerleyince devam ({self._R_TICK_WAIT_S} sn).")
        else:
            print(f"[R] bu sekmede CAPTCHA var; tiklemen bekleniyor ({self._R_TICK_WAIT_S} sn).")
        deadline = time.monotonic() + self._R_TICK_WAIT_S
        while time.monotonic() < deadline:
            try:
                page.wait_for_timeout(1_500)
                moved = str(page.url or "").split("#")[0] != start_url.split("#")[0]
                ticked_now = (not ticked_before and widget_before
                              and (_captcha_solution_present(page) or not has_security_challenge(page)))
                if moved or ticked_now:
                    print("[R] sayfa ilerledi; devam ediliyor." if moved else "[R] CAPTCHA geçildi; devam ediliyor.")
                    self._operator_present_until = time.monotonic() + self._R_PRESENT_S
                    return True
            except Exception as _obs_exc:  # noqa: BLE001 - a closed tab ends the wait
                obs.swallowed(_obs_exc, "operator_ticks_captcha")
                return False
            unattended_beat()
        print("[R] sayfa değişmedi; sekme açık bırakılıyor.")
        return False

    def between_jobs(self) -> None:
        """Main-thread checkpoint between LinkedIn cards: the R key, the heartbeat."""
        unattended_beat()
        pause = self._manual_pause
        try:
            pause.poll()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "between_jobs.poll")
        if not pause.consume_registration_check():
            return
        self._registration_pass()

    def _registration_pass(self) -> None:
        """R (user, 2026-11-18/19): "I ticked the CAPTCHAs; do them, then go on
        as normal."

        EVERY tab left for the person is taken in turn -- registration pages
        and application pages alike (Equans/iCIMS: the e-mail page waits for
        its CAPTCHA before Suivant). Each is brought to the front; a tick that
        is not in (reCAPTCHA expires after two minutes) is waited for; then
        the job runs IN THAT TAB and presses on. A tab is never closed here:
        the first R closed seven ticked tabs because their page had no
        password box. While the pass runs the per-job auto-resume stays out,
        and the person's reruns skip the site rest and the failure rest.
        """
        guard = self.unattended
        if guard is None:
            print("[R] yalnız gözetimsiz modda CAPTCHA sekmeleri tutulur.")
            return
        if getattr(self, "_registration_pass_running", False):
            return
        from .local_engine.dom_utils import _captcha_solution_present

        self._registration_pass_running = True
        self._operator_present_until = time.monotonic() + self._R_PRESENT_S
        try:
            self._account_tabs_adopted = False
            self._adopt_account_captcha_tabs()
            self._adopt_waiting_captcha_tabs()
            tabs = [t for t in guard.captcha_tabs if t.get("open")]

            def _not_ticked(tab: dict[str, Any]) -> bool:
                try:
                    return not _captcha_solution_present(tab["page"])
                except Exception:  # noqa: BLE001 - a closed tab goes last
                    return True

            # A tick lives two minutes: the ticked tabs go first.
            tabs.sort(key=_not_ticked)
            print(f"\n[R] {len(tabs)} CAPTCHA sekmesi sırayla işleniyor.")
            obs.event("unattended.registration_pass", tabs=len(tabs))
            done = 0
            for number, tab in enumerate(tabs, 1):
                page = tab.get("page")
                job_id = str(tab.get("job_id") or "")
                row = self.tracking_db.get_job(job_id)
                if row is None or str(row["status"] or "") != "CAPTCHA_PENDING":
                    tab["open"] = False
                    continue
                label = f"[R] {number}/{len(tabs)} {str(row['company'] or '')[:40]}"
                run_here = None
                try:
                    if page is None or page.is_closed():
                        # THE SAME PAGE MAY BE OPEN UNDER ANOTHER HANDLE (moved to
                        # the CAPTCHA window, a restarted child). Found by its
                        # address it is run in place.
                        page = self._open_tab_on(str(tab.get("url") or ""), job_id)
                        if page is not None:
                            tab["page"] = page
                    if page is None or page.is_closed():
                        # R NEVER GOES BACK TO THE START (user, 2026-11-20: "R
                        # opens the first login page again; continue from the
                        # open sites"). A closed tab was sent or given up by the
                        # person; the job waits for the search to meet it again.
                        print(f"{label}: sekme kapalı; baştan açılmıyor, atlanıyor.")
                        tab["open"] = False
                        if tab.get("account"):
                            self.tracking_db.set_status(job_id, "LOCAL_FAILED", "kayıt sekmesi R'den önce kapandı; hesap DB'de, sonraki denemede giriş")
                        continue
                    else:
                        page.bring_to_front()
                        solved = bool(_captcha_solution_present(page)) or not has_security_challenge(page)
                        if not solved:
                            play_soft_alert()
                            print(f"{label}: CAPTCHA'yı tikle ({self._R_TICK_WAIT_S} sn bekleniyor)")
                            deadline = time.monotonic() + self._R_TICK_WAIT_S
                            while time.monotonic() < deadline and not page.is_closed():
                                page.wait_for_timeout(1_500)
                                unattended_beat()
                                if _captcha_solution_present(page) or not has_security_challenge(page):
                                    solved = True
                                    break
                        if not solved:
                            print(f"{label}: tiklenmedi; sekme açık kalıyor, sıradakine geçiliyor.")
                            continue
                        print(f"{label}: CAPTCHA geçildi; bu sekmede devam ediliyor")
                        run_here = page if not page.is_closed() else None
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "registration_pass.tab")
                    continue
                tab["open"] = False
                self._solved_captcha_page = (job_id, run_here) if run_here is not None else None
                self.tracking_db.set_status(job_id, "LOCAL_PENDING", ACCOUNT_OPENED_NOTE)
                obs.event("unattended.account_captcha_resumed", job_id=job_id, same_tab=run_here is not None, via="R")
                try:
                    self._rerun_opened_account(job_id, operator=True)
                    done += 1
                    # Still behind its CAPTCHA: the next R takes it again.
                    after = self.tracking_db.get_job(job_id)
                    if (run_here is not None and not run_here.is_closed()
                            and str(after["status"] or "") in {"LOCAL_FAILED", "LOCAL_SKIPPED", "LOCAL_MANUAL_REQUIRED"}
                            and has_security_challenge(run_here) and not _captcha_solution_present(run_here)):
                        self.tracking_db.set_status(job_id, "CAPTCHA_PENDING", "CAPTCHA yeniden bekliyor; sekme açık")
                        tab["open"] = True
                except Exception as exc:  # noqa: BLE001 - one tab never ends the pass
                    if type(exc).__name__ in {"UnattendedStop", "KeyboardInterrupt"}:
                        raise
                    obs.swallowed(exc, "registration_pass.rerun")
            left = len([t for t in guard.captcha_tabs if t.get("open")])
            print(f"[R] bitti: {done} başvuru sürdürüldü, {left} sekme hâlâ bekliyor. Normal akışa dönülüyor.\n")
        finally:
            self._registration_pass_running = False

    @classmethod
    def _shows_posting(cls, current: str, known: list[str]) -> bool:
        """Is this tab on the posting one of ``known`` addresses leads to?

        The page a form was left on changes under the person's hand: the bot
        check lets them through to Apply.aspx?JobID=..., a tick adds a query,
        the step moves on. Same site + the posting's own number is the job.
        """
        from urllib.parse import urlsplit as _split

        here = _split(str(current or ""))
        if not here.hostname:
            return False
        numbers = set(re.findall(r"(?<![0-9])[0-9]{5,}(?![0-9])", f"{here.path}?{here.query}"))
        for url in known:
            if not url:
                continue
            if (current == url) if "?" in url else (cls._url_key(current) == cls._url_key(url)):
                return True
            there = _split(str(url))
            if (there.hostname or "").casefold() != here.hostname.casefold():
                continue
            if numbers & set(re.findall(r"(?<![0-9])[0-9]{5,}(?![0-9])", f"{there.path}?{there.query}")):
                return True
        return False

    _TITLE_NOISE = frozenset("and or of the for in at to a an with m f d w x h iii ii i iv senior junior sr jr".split())

    @classmethod
    def _tab_words(cls, text: str) -> set[str]:
        """The words of a posting title or company that identify it."""
        return {w for w in re.findall(r"[^\W_]+", str(text or "").casefold()) if w not in cls._TITLE_NOISE}

    @staticmethod
    def _tab_text(page) -> str:
        """Address, tab title and the top of an open page, for recognising its job."""
        parts = [str(page.url or "")]
        try:
            parts.append(str(page.title() or ""))
            parts.append(page.locator("body").inner_text(timeout=2_000)[:4_000])
        except Exception as _obs_exc:  # noqa: BLE001 - the address alone may do
            obs.swallowed(_obs_exc, "tab_text")
        return "\n".join(parts)

    @classmethod
    def _tab_names_job(cls, text: str, company: str, title: str) -> bool:
        """Does an open tab show this company's posting under any address?

        THE PERSON MOVES THE TAB. Amentum was left on amentumcareers.com and
        stood on pae.wd1.myworkdayjobs.com/Amentum_Careers/.../Systems-Engineer
        when R was pressed; Liebherr left /careers for /portalcareer. R found
        no tab though the applications were open (2026-12-25). The company's
        first word and EVERY word of the title must be on the page.
        """
        said = cls._tab_words(text)
        wanted = cls._tab_words(title)
        firm = [w for w in re.findall(r"[^\W_]+", str(company or "").casefold()) if len(w) >= 3]
        return bool(wanted and firm and wanted <= said and firm[0] in said)

    def _open_tab_on(self, url: str, job_id: str):
        """An open tab showing the page a CAPTCHA job was left on, if any."""
        if not url:
            try:
                import json as _json
                store = Path(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
                url = str(dict(_json.loads(store.read_text(encoding="utf-8"))).get(str(job_id)) or "") if store.exists() else ""
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "open_tab_on.store")
        if not url:
            return None
        taken = {id(t.get("page")) for t in self.unattended.captcha_tabs if t.get("open") and str(t.get("job_id")) != str(job_id)}
        for candidate in list(self.context.pages):
            try:
                if candidate.is_closed() or id(candidate) in taken:
                    continue
                current = str(candidate.url or "")
                if (current == url) if "?" in url else (self._url_key(current) == self._url_key(url)):
                    return candidate
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "open_tab_on.page")
        # The page moved on after the tick: the one untracked tab on that site.
        from urllib.parse import urlsplit as _split

        host = (_split(url).hostname or "").casefold()
        same_host = []
        for candidate in list(self.context.pages):
            try:
                if (not candidate.is_closed() and id(candidate) not in taken
                        and (_split(str(candidate.url or "")).hostname or "").casefold() == host):
                    same_host.append(candidate)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "open_tab_on.host")
        return same_host[0] if host and len(same_host) == 1 else None

    def _adopt_waiting_captcha_tabs(self) -> None:
        """Open tabs of CAPTCHA_PENDING jobs the run does not track (an earlier
        process left them): found by the page each was left on."""
        guard = self.unattended
        try:
            import json as _json
            store = Path(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
            left_on = dict(_json.loads(store.read_text(encoding="utf-8"))) if store.exists() else {}
            rows = self.tracking_db.conn.execute(
                "select linkedin_job_id, last_error, final_url, external_url from external_jobs where status='CAPTCHA_PENDING'"
                " and updated_at >= datetime('now','-14 day') order by updated_at desc").fetchall()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "adopt_waiting_captcha_tabs")
            return
        known = {str(t.get("job_id")) for t in guard.captcha_tabs if t.get("open")}
        pages = [p for p in list(self.context.pages) if not p.is_closed()]
        taken = {id(t.get("page")) for t in guard.captcha_tabs if t.get("open")}
        for job_id, note, final_url, external_url in rows:
            job_id = str(job_id)
            url = str(left_on.get(job_id) or final_url or external_url or "")
            if not url or job_id in known or not self._owns_job(job_id):
                continue
            for candidate in pages:
                try:
                    if id(candidate) in taken:
                        continue
                    if self._shows_posting(str(candidate.url or ""), [url, str(final_url or ""), str(external_url or "")]):
                        taken.add(id(candidate))
                        guard.captcha_tabs.append({"job_id": job_id, "url": url, "page": candidate, "open": True,
                                                   "account": ACCOUNT_CAPTCHA_NOTE in str(note or "")})
                        known.add(job_id)
                        break
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "adopt_waiting_captcha_tabs.page")
        # Tabs no address explains: read which job they show.
        texts: dict[int, str] = {}
        for candidate in pages:
            address = str(candidate.url or "")
            if id(candidate) in taken or not address.startswith("http") or re.search(
                    r"//[^/]*(?:linkedin|indeed|google)\.", address):
                continue
            texts[id(candidate)] = self._tab_text(candidate)
        for candidate in pages:
            text = texts.get(id(candidate))
            if not text:
                continue
            matches = []
            for job_id, note, *_rest in rows:
                job_id = str(job_id)
                if job_id in known or not self._owns_job(job_id):
                    continue
                job = self.tracking_db.get_job(job_id)
                if job is not None and self._tab_names_job(text, job["company"], job["title"]):
                    matches.append((len(self._tab_words(job["title"])), job_id, str(note or "")))
            matches.sort(reverse=True)
            # "Systems Engineer" is inside "Network and Systems Engineer": the
            # longest title wins, and a tie is nobody's.
            if not matches or (len(matches) > 1 and matches[0][0] == matches[1][0]):
                continue
            _size, job_id, note = matches[0]
            taken.add(id(candidate))
            known.add(job_id)
            guard.captcha_tabs.append({"job_id": job_id, "url": str(candidate.url or ""), "page": candidate,
                                       "open": True, "account": ACCOUNT_CAPTCHA_NOTE in note})
            obs.event("unattended.captcha_tab_adopted", job_id=job_id, by="title")

    def _resume_account_captchas(self) -> None:
        """Run again the jobs whose registration CAPTCHA the person has passed.

        The kept tab still showing its password boxes is still waiting; one
        that moved on (or was closed) means the account now exists, and the
        browser holds its session: the job is run from the top and signs in.
        """
        guard = self.unattended
        if getattr(self, "_registration_pass_running", False):
            return
        self._adopt_account_captcha_tabs()
        for tab in list(guard.captcha_tabs):
            if not (tab.get("open") and tab.get("account")):
                continue
            page = tab.get("page")
            solved_here = None
            try:
                if page is not None and not page.is_closed():
                    # Still on the page it was left on = still waiting, password
                    # box or not (Equans/iCIMS registration is an e-mail page).
                    if self._url_key(str(page.url or "")) == self._url_key(tab.get("url", "")):
                        # THE PERSON'S PART IS THE TICK (user, 2026-11-17:
                        # "when I solve the captcha it never goes to the page
                        # again"). The token on the host page says the tick
                        # is in: the engine accepts the terms, presses Create
                        # Account and fills the application in this tab.
                        from .local_engine.dom_utils import _captcha_solution_present
                        if not _captcha_solution_present(page):
                            continue
                        solved_here = page
                    else:
                        page.close()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "resume_account_captchas.page")
                if solved_here is None and page is not None and not page.is_closed():
                    continue
            tab["open"] = False
            job_id = str(tab.get("job_id") or "")
            row = self.tracking_db.get_job(job_id)
            if row is None or str(row["status"] or "") != "CAPTCHA_PENDING":
                continue
            print(f"[GÖZETİMSİZ] kayıt CAPTCHA'sı geçildi; başvuru yeniden dolduruluyor: {job_id}"
                  + (" (aynı sekmede, hesap açılıyor)" if solved_here is not None else ""))
            obs.event("unattended.account_captcha_resumed", job_id=job_id, same_tab=solved_here is not None)
            self._solved_captcha_page = (job_id, solved_here) if solved_here is not None else None
            self.tracking_db.set_status(job_id, "LOCAL_PENDING", ACCOUNT_OPENED_NOTE)
            self._rerun_opened_account(job_id)
        # Jobs an earlier process marked "account opened" and never ran: the
        # rerun was refused as "bu çalışmada zaten denendi" and the job rested
        # a week with its account ready (Eutelsat, SPX FLOW, 2026-11-17).
        if not getattr(self, "_opened_accounts_swept", False):
            self._opened_accounts_swept = True
            try:
                rows = self.tracking_db.conn.execute(
                    "select linkedin_job_id from external_jobs where status='LOCAL_PENDING' and last_error=?",
                    (ACCOUNT_OPENED_NOTE,)).fetchall()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "resume_account_captchas.sweep")
                rows = []
            for (job_id,) in rows:
                if not self._owns_job(str(job_id)):
                    continue
                print(f"[GÖZETİMSİZ] hesabı açılmış, bekleyen başvuru yeniden dolduruluyor: {job_id}")
                self._rerun_opened_account(str(job_id))
        self._resume_opened_tenants()

    def _resume_opened_tenants(self) -> None:
        """THE ACCOUNT BELONGS TO THE EMPLOYER'S PORTAL, NOT TO ONE TAB.

        44 jobs waited on a registration CAPTCHA (2026-11-17), several per
        employer (Deutsche Börse 6, BT 4, ESA 3, Eutelsat 3), and the only
        signal was the in-memory tab: after a restart, or once the person had
        passed ONE of an employer's CAPTCHAs, nothing ran the others. The
        registry (ats_accounts) is the memory: a portal recorded as holding
        an account reruns every job waiting on it. A portal still recorded
        as waiting, with no tab of ours left on its registration page, is
        asked once a day with its newest job -- the sign-in tells whether the
        person opened the account while the program was closed.
        """
        if getattr(self, "_tenant_resume_running", False):
            return
        now = time.time()
        if now - getattr(self, "_tenant_resume_at", 0.0) < 120:
            return
        self._tenant_resume_at = now
        guard = self.unattended
        from .local_engine.account_registry import site_key
        try:
            import json as _json
            conn = self.tracking_db.conn
            rows = conn.execute(
                "select linkedin_job_id, final_url, external_url, updated_at from external_jobs"
                " where status='CAPTCHA_PENDING' and last_error like ? and updated_at >= datetime('now','-14 day')"
                " order by updated_at desc", (f"%{ACCOUNT_CAPTCHA_NOTE}%",)).fetchall()
            if not rows:
                return
            accounts = {str(k): (str(s or ""), float(u or 0.0)) for k, s, u in conn.execute(
                "select site_key, status, updated_at from ats_accounts").fetchall()}
            store = Path(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
            left_on = dict(_json.loads(store.read_text(encoding="utf-8"))) if store.exists() else {}
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "resume_opened_tenants")
            return
        watched = {str(t.get("job_id")) for t in guard.captcha_tabs if t.get("open") and t.get("account")}
        done = self.__dict__.setdefault("_tenant_rerun_jobs", set())
        probed = self.__dict__.setdefault("_tenant_probed", set())
        self._tenant_resume_running = True
        try:
            from datetime import datetime as _dt
            for job_id, final_url, external_url, parked_at in rows:
                job_id = str(job_id)
                try:
                    parked = _dt.fromisoformat(str(parked_at).replace("Z", "+00:00")).timestamp()
                except Exception:  # noqa: BLE001
                    parked = 0.0
                if job_id in done or not self._owns_job(job_id):
                    continue
                key = ""
                for url in (left_on.get(job_id), final_url, external_url):
                    key = site_key(str(url or ""))
                    if "?" in key:
                        break
                status, seen = accounts.get(key, ("", 0.0))
                # NOTHING NEW SINCE IT WAS PARKED, NOTHING TO RERUN. BMW's account
                # is "exists" but its sign-in is CAPTCHA-gated: every program
                # start reloaded the tab, retyped the login and parked it again
                # (user, 2026-12-21: "program keeps open the bmw successfactors").
                if status in {"login_ok", "created", "exists", "applied"} and (not parked or seen > parked + 5):
                    reason = "portalda hesap artık kayıtlı"
                elif status in {"login_ok", "created", "exists", "applied"}:
                    continue
                elif (status == "captcha_pending" and key not in probed and job_id not in watched
                        and now - seen > 24 * 3600):
                    probed.add(key)
                    reason = "kayıt sekmesi yok; hesap açıldı mı diye giriş deneniyor"
                else:
                    continue
                fresh = self.tracking_db.get_job(job_id)
                if fresh is None or str(fresh["status"] or "") != "CAPTCHA_PENDING":
                    continue
                done.add(job_id)
                for tab in guard.captcha_tabs:
                    if str(tab.get("job_id")) == job_id:
                        tab["open"] = False
                print(f"[GÖZETİMSİZ] {reason}; başvuru yeniden dolduruluyor: {job_id} ({key})")
                obs.event("unattended.account_tenant_resumed", job_id=job_id, site=key[:120], status=status)
                self.tracking_db.set_status(job_id, "LOCAL_PENDING", ACCOUNT_OPENED_NOTE)
                self._rerun_opened_account(job_id)
                # The rerun rewrote the registry (login_ok, or waiting again).
                try:
                    accounts = {str(k): (str(s or ""), float(u or 0.0)) for k, s, u in self.tracking_db.conn.execute(
                        "select site_key, status, updated_at from ats_accounts").fetchall()}
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "resume_opened_tenants.reload")
        finally:
            self._tenant_resume_running = False

    def _rerun_opened_account(self, job_id: str, *, operator: bool = False) -> None:
        """The person opened the account: this run's "already tried" and the
        failure rest do not apply to the application behind it."""
        guard = self.unattended
        guard.attempted.discard(str(job_id))
        try:
            # THE PAGE THE PERSON WAS LEFT ON CARRIES THE POSTING. LinkedIn's
            # link to SuccessFactors is stored as "careers?company=esa" -- the
            # search page; the posting lives only in the registration page's
            # own address (requestParams=...). Run from the stored address
            # ESA's job was "ilan sitede bulunamadı" (2026-11-17).
            import json as _json
            from urllib.parse import urlsplit as _split
            store = Path(__file__).resolve().parents[2] / "data" / "captcha_tabs.json"
            left_on = str(dict(_json.loads(store.read_text(encoding="utf-8"))).get(str(job_id)) or "") if store.exists() else ""
            row = self.tracking_db.get_job(str(job_id))
            known = str(row["final_url"] or row["external_url"] or "") if row is not None else ""
            if (left_on and left_on != known and _split(left_on).query
                    and (_split(left_on).hostname or "") == (_split(known).hostname or "")
                    and len(_split(left_on).query) > len(_split(known).query)):
                self.tracking_db.conn.execute(
                    "UPDATE external_jobs SET final_url=? WHERE linkedin_job_id=?", (left_on, str(job_id)))
            self.tracking_db.conn.execute(
                "UPDATE external_jobs SET retry_after=NULL WHERE linkedin_job_id=?", (str(job_id),))
            self.tracking_db.conn.commit()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "rerun_opened_account.rest")
        if operator:
            # The person pressed R and ticked: no rest of any kind holds this job.
            self.__dict__.setdefault("_operator_reruns", set()).add(str(job_id))
        self._process_job_unattended(str(job_id))

    def _unattended_tab_hygiene(self) -> None:
        """Close what earlier jobs left behind, except the CAPTCHA tabs kept for the person."""
        guard = self.unattended
        kept = {id(t.get("page")) for t in guard.captcha_tabs if t.get("open")}
        solved = getattr(self, "_solved_captcha_page", None)
        if solved:
            kept.add(id(solved[1]))
        # A FILLED FORM WAITING FOR ITS CAPTCHA OUTLIVES THE PROCESS THAT FILLED
        # IT. captcha_tabs lives in memory; after the supervisor restarted the
        # child (or a new run began) every complete form waiting for the
        # person's click was closed here as "artık sekme" -- 104 jobs were left
        # CAPTCHA_PENDING with nothing open. A tab on a CAPTCHA_PENDING job's
        # page is the person's, whoever opened it.
        waiting = self._captcha_pending_urls()
        for candidate in [p for p in list(self.context.pages) if not p.is_closed()]:
            try:
                if id(candidate) in kept or _scanner_tab(str(candidate.url or "")):
                    continue
                if self._url_key(str(candidate.url or "")) in waiting:
                    kept.add(id(candidate))
                    continue
                url = str(candidate.url)[:90]
                candidate.close()
                print(f"[GÖZETİMSİZ] artık sekme kapatıldı: {url}")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "unattended.tab_hygiene")
        # The CAPTCHA tabs are not counted against the cap: they are the
        # morning's work, not clutter.
        # The cap trims the OTHER tabs, oldest first. It used to close CAPTCHA
        # tabs to make room for ordinary ones -- silently: every filled form
        # moved to the CAPTCHA window was gone by morning (2026-10-17).
        pages = [p for p in list(self.context.pages) if not p.is_closed() and id(p) not in kept
                 and not _scanner_tab(str(p.url or ""))]
        cap = int(guard.s.get("max_open_tabs") or 0)
        if cap and len(pages) > cap:
            for extra in pages[:len(pages) - cap]:
                try:
                    url = str(extra.url)[:90]
                    extra.close()
                    print(f"[GÖZETİMSİZ] sekme sınırı; kapatıldı: {url}")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "unattended.tab_cap")

    def _unattended_session_check(self) -> None:
        """A run of one infrastructure failure: recover once, then stop cleanly."""
        from .unattended import UnattendedStop

        guard = self.unattended
        action, signature = guard.session_verdict()
        if not action:
            return
        if action == "stop":
            guard.stop_reason = f"art arda aynı altyapı hatası, kurtarma işe yaramadı: {signature}"
            guard.save_state(stop_reason=guard.stop_reason)
            obs.event("unattended.session_stop", level="ERROR", signature=signature[:200])
            raise UnattendedStop(guard.stop_reason)
        print(f"[GÖZETİMSİZ] art arda aynı hata ({signature[:100]}); kurtarma deneniyor.")
        obs.event("unattended.session_recover", level="WARNING", signature=signature[:200])
        alive = False
        from ..browser import page_answers

        for candidate in list(self.context.pages):
            if page_answers(candidate):
                alive = True
                break
        if not alive:
            # The runner relaunches a dead browser on the next scanner call.
            raise RuntimeError("browser not responding (unattended session check)")
        try:
            import socket
            socket.create_connection(("www.linkedin.com", 443), timeout=5).close()
        except OSError:
            print("[GÖZETİMSİZ] internet yok; 2 dk bekleniyor.")
            time.sleep(120)

    def _process_job_core(self, linkedin_job_id: str) -> bool:
        row = self.tracking_db.get_job(str(linkedin_job_id))
        if row is None:
            return False
        status = str(row["status"] or "")
        if status not in {"LOCAL_PENDING", "LOCAL_FAILED"}:
            return status == "LOCAL_SUBMITTED"

        title = str(row["title"] or "-")
        company = str(row["company"] or "-")
        print(f"\n[LOCAL NOW] {title} — {company}")

        # A registration tab whose CAPTCHA the person just ticked is run in
        # place (_resume_account_captchas): a new tab would lose the tick.
        solved = self.__dict__.pop("_solved_captcha_page", None)
        solved_page = solved[1] if solved and solved[0] == str(linkedin_job_id) else None
        try:
            return bool(self._run_one(row, page=solved_page))
        except (HotSkip, KeyboardInterrupt) as exc:
            from .unattended import UnattendedStop

            if isinstance(exc, UnattendedStop):
                raise
            if isinstance(exc, RegistrationPassRequested):
                self._r_interrupted = str(linkedin_job_id)
                self.tracking_db.set_status(str(linkedin_job_id), "LOCAL_SKIPPED", "R basıldı; CAPTCHA turundan sonra yeniden")
                print("\n[R] ilan bırakıldı; CAPTCHA sekmeleri işleniyor, sonra bu ilana dönülecek.")
                return False
            reason = str(exc) if getattr(exc, "kind", "") else "user hot-skip (Ctrl+C)"
            self.tracking_db.set_status(str(linkedin_job_id), "LOCAL_SKIPPED", reason)
            print(f"\n[HOT-SKIP] {reason} — mevcut ilan atlandı, sıradaki ilana geçiliyor.")
            return False
        except Exception as exc:  # noqa: BLE001
            capture_path = self._last_capture_path
            self._last_capture_path = ""
            # The way in was a mailto: link (Kestrel Eight, 3 jobs): the advert
            # takes applications by e-mail only; that is its verdict, not an error.
            mailto = re.search(r"mailto:([^?\s]+)", str(exc))
            if mailto and not _is_applicant_address(mailto.group(1)):
                self.tracking_db.set_status(str(linkedin_job_id), "SKIPPED", f"Email application only: {mailto.group(1)}")
                print(f"[EMAIL-APPLY] ilan yalnız e-postayla başvuru kabul ediyor ({mailto.group(1)}); kaydedildi, geçiliyor.")
                return False
            self.tracking_db.set_status(str(linkedin_job_id), _failure_status(exc), str(exc))
            self.tracking_db.log_event(
                "local_unhandled_error",
                f"{type(exc).__name__}: {exc}"
                + (f" | debug={capture_path}" if capture_path else ""),
                linkedin_job_id=str(linkedin_job_id),
                level="ERROR",
            )
            print(f"Local hata: {type(exc).__name__}: {exc}")
            if capture_path:
                print(f"Debug: {capture_path}")
            return False

    def _confirm_tab_order(self, targets: list) -> list:
        """Let the operator fix the processing order before anything is filled.

        WHY THIS EXISTS (measured, not assumed):

          context.pages          -> tab CREATION order
          CDP /json/list         -> MOST-RECENTLY-USED order
          tab-strip (visual) idx -> not exposed by CDP at all

        Verified against Chromium: four tabs created AAA,BBB,CCC,DDD list as
        DDD,CCC,BBB,AAA and reorder to DDD,BBB,CCC,AAA after focusing BBB then
        DDD. Neither source is the left-to-right order the operator sees, and
        dragging a tab changes the visual order without touching either one.

        So the visual order cannot be derived - it has to be supplied. The
        listing above is numbered; one keypress accepts it, otherwise the
        operator types the real left-to-right order. Set
        ``manual_tabs.order_prompt`` to false to always accept the listing.
        """
        if len(targets) < 2:
            return targets
        if not bool(self.manual_tab_cfg.get("order_prompt", True)):
            return targets

        print(
            "\nSIRA: yukarıdaki liste sekme OLUŞTURMA sırasıdır; "
            "tarayıcıdaki soldan-sağa sırayla aynı olmak zorunda değil."
        )
        print(
            "  ENTER = listedeki sıra | r = ters | g = sekmeleri sırayla göster | "
            "örn. 3,1,2 = kendi sıran (yazmadıkların sona eklenir)"
        )
        raw = ""
        for _ in range(4):
            try:
                raw = input("Sıra: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("[TAB] sıra girişi yok; listedeki sıra kullanılıyor.")
                return targets
            if raw.casefold() not in {"g", "goster", "göster", "show", "p"}:
                break
            # The tab-strip index is not exposed by CDP, so the operator cannot
            # map "[3]" to a tab by reading the list alone. Flashing each tab in
            # listed order makes the mapping visible in about a second per tab.
            print("[TAB] sekmeler listedeki sırayla öne getiriliyor...")
            for index, item in enumerate(targets, 1):
                page = getattr(item, "page", None)
                if page is None or page.is_closed():
                    continue
                try:
                    page.bring_to_front()
                except Exception:
                    continue
                print(f"   -> [{index}] {(item.title or item.url)[:80]}")
                try:
                    page.wait_for_timeout(900)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_confirm_tab_order")

        if not raw:
            return targets
        if raw.casefold() in {"r", "rev", "ters", "reverse"}:
            print("[TAB] sıra TERS çevrildi.")
            return list(reversed(targets))

        picked: list = []
        seen: set[int] = set()
        for chunk in re.split(r"[\s,;]+", raw):
            if not chunk:
                continue
            try:
                index = int(chunk)
            except ValueError:
                print(f"[TAB] '{chunk}' sayı değil; yok sayıldı.")
                continue
            if not 1 <= index <= len(targets):
                print(f"[TAB] {index} aralık dışı (1-{len(targets)}); yok sayıldı.")
                continue
            if index in seen:
                continue
            seen.add(index)
            picked.append(targets[index - 1])

        if not picked:
            print("[TAB] geçerli sıra okunamadı; listedeki sıra kullanılıyor.")
            return targets

        # Never silently drop a tab the operator did not mention.
        rest = [item for i, item in enumerate(targets, 1) if i not in seen]
        ordered = picked + rest
        print("[TAB] uygulanan sıra:")
        for index, item in enumerate(ordered, 1):
            print(f"   {index}. {(item.title or item.url)[:88]}")
        return ordered

    def process_open_tabs(self, *, close_when_done: bool | None = None) -> int:
        """V57 MANUAL TAB BATCH.

        Only the pages that existed when the mode started are root jobs. Pages
        opened later by an ATS/OAuth flow belong to that root job and are never
        rediscovered as another application.
        """
        if close_when_done is None:
            close_when_done = bool(
                self.manual_tab_cfg.get("close_successful_tabs", True)
            )
        # The operator chose these tabs by hand: the search's title filter
        # ("senior", "architect", ...) is not their choice to overrule here.
        self._open_tabs_mode = True

        # SEKME SIRASI.
        #
        # Playwright görsel sekme sırasını doğrudan vermez; context.pages
        # OLUŞTURMA sırasını verir. Kullanıcı sekmeleri soldan sağa açtığı
        # sürece bu ikisi aynıdır ve pratikte istenen davranış budur.
        # Sıra yine de açıkça yazdırılır ki beklentiyle uyuşmazsa görülsün;
        # tersi istenirse manual_tabs.tab_order = "right_to_left".
        roots = [p for p in list(self.context.pages) if not p.is_closed()]
        if str(self.manual_tab_cfg.get("tab_order", "left_to_right")).casefold() in {
            "right_to_left", "rtl", "reverse"
        }:
            roots = list(reversed(roots))
        root_set = set(roots)
        inspected = []
        for page in roots:
            try:
                target = inspect_open_tab(page)
            except Exception as exc:  # noqa: BLE001
                print(f"[TAB] sınıflandırma hatası: {type(exc).__name__}: {exc}")
                continue
            inspected.append(target)

        targets = [x for x in inspected if x.processable]
        ignored = [x for x in inspected if x.kind == TAB_IGNORE]
        unknown = [x for x in inspected if x.kind == TAB_UNKNOWN]

        print("\n" + "=" * 76)
        print("AÇIK SEKME MODU — V57")
        print("Yalnız başlangıç snapshot'ındaki ilanlar işlenecek.")
        print(f"Başvuru hedefi: {len(targets)} | Atlanan: {len(ignored)} | Belirsiz: {len(unknown)}")
        print("=" * 76)

        if targets:
            for index, item in enumerate(targets, 1):
                region = applicant.home().iso2 if item.region == HOME_REGION else "?"
                print(
                    f"[{index}/{len(targets)}] {item.kind:<15} [{region}] "
                    f"{(item.title or item.url)[:92]}"
                )
            targets = self._confirm_tab_order(targets)
        if unknown:
            print("\n[TAB] Pozitif başvuru kanıtı olmayan sekmeler güvenlik için işlenmeyecek:")
            for item in unknown[:12]:
                print(f"  - {item.url[:110]} ({item.reason})")

        if not targets:
            print("\nİşlenebilir ilan/başvuru sekmesi bulunamadı.")
            return 0

        completed = 0
        for index, item in enumerate(targets, 1):
            self._database_health_boundary()
            page = item.page
            if page.is_closed():
                continue

            print("\n" + "-" * 76)
            print(f"[{index}/{len(targets)}] {item.url[:115]}")
            print(f"[TAB] kind={item.kind} reason={item.reason} region={item.region}")
            try:
                page.bring_to_front()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "process_open_tabs")

            before_job_pages = set(self.context.pages)
            success = False
            try:
                if item.kind == TAB_LINKEDIN_JOB:
                    if not bool(self.manual_tab_cfg.get("include_linkedin_job_tabs", True)):
                        print("[TAB] LinkedIn job tabs config ile kapalı — SKIP")
                        continue
                    success = self._process_linkedin_open_tab(item)
                else:
                    location = applicant.home().name if item.region == HOME_REGION else ""
                    success = self.process_open_tab(
                        page,
                        location=location,
                        source_url=item.url,
                        canonical_url=item.canonical_url,
                    )

                if success:
                    completed += 1
                    if bool(self.manual_tab_cfg.get("close_success_children", True)):
                        self._close_owned_child_pages(before_job_pages, root_set)
                    if close_when_done and not page.is_closed() and len(self.context.pages) > 1:
                        try:
                            page.close()
                        except Exception as _obs_exc:
                            obs.swallowed(_obs_exc, "process_open_tabs")
                else:
                    print("[TAB] Tamamlanmadı; sekme manuel kontrol için açık bırakıldı.")

            except (HotSkip, KeyboardInterrupt):
                print("\n[HOT-SKIP] Ctrl+C — bu root sekme atlandı, sıradakine geçiliyor.")
            except Exception as exc:  # noqa: BLE001
                print(f"Sekme hatası: {type(exc).__name__}: {exc}")

            self._ai_maintenance_boundary()

        print(f"\nAçık sekme modu tamamlandı. Başarılı: {completed}/{len(targets)}")
        if unknown:
            print(f"Belirsiz bırakılan sekme: {len(unknown)}")
        return completed

    def _process_linkedin_open_tab(self, target: Any) -> bool:
        """Resolve exactly one user-selected LinkedIn job tab through V56 rules.

        V56's positive-evidence invariant remains authoritative: a plain/unknown
        Apply control is NEVER handed to the External ATS engine.
        """
        from .linkedin_scanner import ExternalLinkedInScanner

        page = target.page
        url = str(target.url or page.url or "")
        job_id = linkedin_job_id(url) or f"manual_{stable_hash(canonical_job_url(url))[:16]}"

        scanner = ExternalLinkedInScanner(
            page,
            self.tracking_db,
            None,
            self.config,
            self.project_root,
            local_handler=None,
        )
        scanner.search_page = page
        # Empty template tells the V57 resolver to restore this exact user-owned
        # tab URL if LinkedIn performs the external handoff in the same tab.
        scanner.search_template_url = ""

        info = scanner._detail_apply_snapshot()
        kind = str(info.get("kind") or "none")
        print(
            f"[TAB-LI] CTA kind={kind} reason={info.get('reason') or '-'} "
            f"text={info.get('text') or '-'}"
        )
        if kind != "external":
            print("[TAB-LI] LinkedIn native/unknown Apply — External motor dokunmayacak.")
            return False

        resolved = scanner._resolve_external_from_selected_detail(job_id)
        if not resolved:
            print("[TAB-LI] External URL çözülemedi — sekme açık bırakıldı.")
            return False

        ats_page = background_page(self.context)
        try:
            ats_page.goto(
                resolved,
                wait_until="domcontentloaded",
                timeout=min(int(self.local_cfg.get("navigation_timeout_ms", 15_000)), 12_000),
            )
            ats_page.wait_for_timeout(250)
            region = applicant.home().name if target.region == HOME_REGION else ""
            success = self.process_open_tab(
                ats_page,
                location=region,
                source_url=url,
                canonical_url=canonical_job_url(url),
            )
            if success:
                try:
                    scanner._mark_linkedin_did_apply_yes()
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_process_linkedin_open_tab")
                # The root LinkedIn tab stays open while its external child is
                # processed. Once the ATS success is verified, hide the exact
                # result card so LinkedIn does not surface it again.
                try:
                    scanner._dismiss_linkedin_job_after_verified_success(job_id)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_process_linkedin_open_tab")
                if bool(self.manual_tab_cfg.get("close_success_children", True)):
                    try:
                        if not ats_page.is_closed():
                            ats_page.close()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_process_linkedin_open_tab")
            return bool(success)
        except Exception:
            # Failure/manual state stays visible for the user.
            try:
                ats_page.bring_to_front()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_process_linkedin_open_tab")
            raise

    def _close_owned_child_pages(self, before_job_pages: set[Any], root_set: set[Any]) -> None:
        """Close only pages created during a SUCCESSFUL root job.

        On failures/manual checkpoints children remain open so the user can
        inspect or finish the application. Pre-existing tabs are never touched.
        """
        for child in list(self.context.pages):
            if child in before_job_pages or child in root_set:
                continue
            try:
                if child.is_closed():
                    continue
                host = (urlparse(str(child.url or "")).hostname or "").casefold()
                if "linkedin.com" in host:
                    continue
                child.close()
            except Exception:
                continue

    def process_open_tab(
        self,
        page: Any,
        *,
        location: str = "",
        source_url: str = "",
        canonical_url: str = "",
    ) -> bool:
        """Process one root tab through the SAME Local ATS engine as LinkedIn mode."""
        url = str(page.url or "")
        canonical = canonical_url or canonical_job_url(source_url or url) or url
        job_id = f"tab_{stable_hash(canonical)[:16]}"
        try:
            title = str(page.title() or "")[:180]
        except Exception:
            title = ""
        host = urlparse(url).hostname or ""
        try:
            ats_name = str(detect_ats(url) or "generic")
        except Exception:
            ats_name = "generic"

        try:
            self.tracking_db.upsert_job(
                ExternalJob(
                    linkedin_job_id=job_id,
                    linkedin_url=str(source_url or url),
                    title=title or host,
                    company=host,
                    location=str(location or ""),
                    external_url=url,
                    final_url=url,
                    ats=ats_name,
                    route="manual_tab",
                ),
                status="LOCAL_PENDING",
            )
        except Exception as exc:  # noqa: BLE001
            print(f"      (tracking kaydı atlandı: {type(exc).__name__})")

        # V60: direct/manual ATS tabs used to have an empty job description.
        # That starved role-specific questions (why this role, troubleshooting
        # examples, relevant experience) of the only job/page context available
        # when the tab was opened directly rather than through LinkedIn.
        try:
            page_context = inspect_open_tab(page).body_preview
        except Exception:
            page_context = ""

        row = {
            "linkedin_job_id": job_id,
            "linkedin_url": str(source_url or url),
            "title": title or host,
            "company": host,
            "location": str(location or ""),
            "ats": ats_name,
            "final_url": url,
            "external_url": url,
            "description": str(page_context or "")[:6000],
        }
        return bool(self._run_one(row, page=page))

    def process_pending(self, *, process_all: bool = False) -> int:
        rows = self.tracking_db.list_by_status("LOCAL_PENDING", "LOCAL_MANUAL_REQUIRED", "LOCAL_FAILED")
        # Three tries or a week since it was found (user, 2026-10-27).
        rows = [row for row in rows if not self.tracking_db.should_skip(str(row["linkedin_job_id"]))]
        if not rows:
            return 0

        print("\n" + "=" * 76)
        print(f"LOCAL ATS FALLBACK — {len(rows)} ilan")
        print("Bu motor Shortlist tarafından desteklenmeyen ATS'leri ayrı kodla işler.")
        print("Easy Apply kodu bu aşamada import edilmez.")

        completed = 0
        for index, row in enumerate(rows, 1):
            job_id = str(row["linkedin_job_id"])
            title = str(row["title"] or "-")
            company = str(row["company"] or "-")
            ats = str(row["ats"] or "unknown")
            url = str(row["final_url"] or row["external_url"] or "")

            print("\n" + "-" * 76)
            print(f"[{index}/{len(rows)}] {title} — {company}")
            print(f"ATS: {ats} | URL: {url}")

            if not process_all:
                choice = input("[a] otomatik işle  [s] atla  [q] local kuyruğu bitir: ").strip().casefold()
                if choice in {"q", "quit", "exit"}:
                    break
                if choice not in {"a", "apply", "e", "evet", "y", "yes"}:
                    print("Atlandı; LOCAL_PENDING olarak kalıyor.")
                    continue

            try:
                result = self._run_one(row)
                if result:
                    completed += 1
            except (HotSkip, KeyboardInterrupt):
                self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", "user hot-skip (Ctrl+C)")
                print("\n[HOT-SKIP] Ctrl+C — mevcut ilan atlandı, sıradaki ilana geçiliyor.")
                continue
            except Exception as exc:  # noqa: BLE001 - one bad job must never
                # stop the batch. _run_one captures the browser state BEFORE
                # closing the page; here we only persist/report that artifact.
                capture_path = self._last_capture_path
                self._last_capture_path = ""
                self.tracking_db.set_status(job_id, _failure_status(exc), str(exc))
                self.tracking_db.log_event(
                    "local_unhandled_error",
                    f"{type(exc).__name__}: {exc}" + (f" | debug={capture_path}" if capture_path else ""),
                    linkedin_job_id=job_id,
                    level="ERROR",
                )
                print(f"Local hata: {type(exc).__name__}: {exc}")
                if capture_path:
                    print(f"Debug: {capture_path}")

            # Safe boundary: this job has reached a terminal state and no form
            # call stack is live, so queued source-repair candidates may be
            # gated here without stalling an application.
            self._ai_maintenance_boundary()
        return completed

    def _skip_companies(self) -> list[str]:
        """Employers to refuse, from external_config.json.

        Normalised to casefolded tokens so a config entry matches whatever the
        listing, the URL or the page branding happens to use.
        """
        raw = self.local_cfg.get("skip_companies")
        if raw is None:
            raw = ["micro1"]
        return [
            " ".join(str(item).casefold().split())
            for item in (raw if isinstance(raw, (list, tuple)) else [raw])
            if str(item).strip()
        ]

    def _blocked_employer_name(self, *, company: str = "", url: str = "") -> str:
        """Match the blocklist against what the LinkedIn listing already told us.

        Cheap and runs before navigation, so a blocked employer costs no page
        load at all. Not sufficient on its own: some employers only identify
        themselves once the application page renders.
        """
        company_norm = " ".join(str(company or "").casefold().split())
        url_norm = str(url or "").casefold()
        for name in self._skip_companies():
            if not name:
                continue
            if name in company_norm or name.replace(" ", "") in url_norm:
                return name
        return ""

    def _blocked_employer_on_page(self, page: Any) -> str:
        """Match the blocklist against the branding of the opened page.

        micro1 is the case this exists for: the LinkedIn listing carries the
        client's name, and the application page identifies itself only by the
        wordmark in its top-left corner. By then the page is already open, so
        this runs immediately after navigation and before any field is touched.

        Restricted to the page's own identity -- title, og:site_name, and the
        header/nav region -- so that a passing mention of the name in a job
        description or footer cannot block an unrelated employer.
        """
        names = self._skip_companies()
        if not names:
            return ""
        try:
            found = page.evaluate(
                r"""
                (names) => {
                  const norm = s => (s || '').toLowerCase()
                      .normalize('NFKD').replace(/[̀-ͯ]/g, '')
                      .replace(/\s+/g, ' ').trim();
                  const parts = [];
                  parts.push(norm(document.title));
                  const og = document.querySelector('meta[property="og:site_name"]');
                  if (og) parts.push(norm(og.getAttribute('content')));
                  // Only the page's own chrome: header/nav/banner and anything
                  // that calls itself a logo, plus their image alt text.
                  const sel = 'header,nav,[role="banner"],[class*="logo" i],[id*="logo" i],[class*="brand" i]';
                  for (const el of [...document.querySelectorAll(sel)].slice(0, 12)) {
                    const r = el.getBoundingClientRect();
                    if (r.top > 400) continue;          // top of the page only
                    parts.push(norm(el.innerText || el.textContent));
                    for (const img of [...el.querySelectorAll('img,svg')].slice(0, 8)) {
                      parts.push(norm(img.getAttribute('alt')));
                      parts.push(norm(img.getAttribute('aria-label')));
                      parts.push(norm(img.getAttribute('title')));
                    }
                  }
                  const hay = parts.filter(Boolean).join(' | ');
                  for (const n of names) {
                    if (n && hay.includes(n)) return n;
                  }
                  return '';
                }
                """,
                names,
            )
            return str(found or "").strip()
        except Exception as _obs_exc:  # noqa: BLE001 - a blocklist probe must not fail a job
            obs.swallowed(_obs_exc, "_blocked_employer_on_page")
            return ""

    def _run_one(self, row: Any, page: Any = None) -> bool:
        self._captcha_prefilled = False
        # Install Ctrl+C only after cheap pre-job skip checks. Older builds
        # installed it before Haystack/location/title early returns, leaking a
        # stale SIGINT handler into later jobs.
        hot_skip_previous = None
        job_id = str(row["linkedin_job_id"])
        from .board_lookup import posting_address
        final_url = posting_address(str(row["external_url"] or "")) or str(row["final_url"] or row["external_url"] or "")
        # Bind before the early skip checks below, so a job that never starts
        # is still attributable in `tools/logs.py job <id>`.
        obs.set_current(job_id=job_id, ats=str(row["ats"] or "") or "unknown")
        job_started_at = time.time()
        self._job_budget_started = job_started_at
        self._job_budget_extensions = 0
        obs.event(
            "job.start",
            title=str(row["title"] or ""),
            company=str(row["company"] or ""),
            location=str(row["location"] or ""),
            url=final_url,
        )
        if not final_url.startswith(("http://", "https://")):
            raise RuntimeError("Geçerli external URL yok")

        # Employer blocklist. Previously one hard-coded Haystack check; the
        # list now comes from external_config.json so adding or removing a
        # company is a config edit, not a code change. Haystack was removed at
        # the user's request and micro1 added.
        blocked = self._blocked_employer_name(
            company=str(row["company"] or ""), url=final_url
        )
        if not blocked and self.tracking_db.held_employer(str(row["company"] or "")):
            self.tracking_db.set_status(
                job_id, "LOCAL_MANUAL_REQUIRED", "held: this employer's form is left to the user"
            )
            print(f"Local ilan atlandı: {row['company']} formları kullanıcıya bırakıldı.")
            return False
        if blocked:
            self.tracking_db.set_status(
                job_id, "LOCAL_SKIPPED", f"skipped company: {blocked}"
            )
            obs.event("job.skipped_employer", employer=blocked, matched_on="listing")
            print(f"Local ilan atlandı: {blocked} başvuruları kullanıcı tercihiyle kapalı.")
            return False

        title_norm = " ".join(str(row["title"] or "").casefold().split())
        strong_skip = (
            "schnupperpraktikum",
            "schülerpraktikum",
            "schulerpraktikum",
            "schulpraktikum",
            "school internship",
            "pupil internship",
            "ausbildung",
            "auszubildende",
            "apprenticeship",
            "lehrstelle",
        )
        location_norm = " ".join(str(row["location"] or "").casefold().split())
        if any(marker in location_norm for marker in ("greece", "yunanistan", "ελλάδα", "athens", "athina", "attica", "attiki", "marousi", "maroussi", "piraeus", "thessaloniki", "patras", "heraklion", "chalandri", "kifisia", "glyfada", "bulgaria", "bulgaristan", "българия", "sofia", "plovdiv", "varna", "burgas")):
            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"skipped location: {row['location']}")
            print(f"Local ilan atlandı: {row['location']} başvuruları kullanıcı tercihiyle kapalı.")
            return False

        from .job_filters import blocked_title_word

        title_word = "" if (getattr(self, "_open_tabs_mode", False) or os.environ.get("EAA_OPEN_TABS_MODE") == "1"
                            or _operator_job(job_id)) else blocked_title_word(str(row["title"] or ""), self.config)
        if title_word:
            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"skipped title word: {title_word}")
            obs.event("job.skipped_title", word=title_word, title=str(row["title"] or "")[:160])
            print(f"Local ilan atlandı: başlıkta '{title_word}' var ({row['title']}).")
            return False

        if any(marker in title_norm for marker in strong_skip):
            self.tracking_db.set_status(
                job_id,
                "LOCAL_SKIPPED",
                "school/apprenticeship style role",
            )
            print(
                "Local ilan atlandı: okul/çıraklık tipi başvuru hedef profile uygun değil."
            )
            return False

        app_config, profile = self._build_runtime()
        memory_db = self._get_memory_db(app_config)
        self._database_health_boundary()
        job = JobContext(
            job_id=job_id,
            title=str(row["title"] or ""),
            company=str(row["company"] or ""),
            location=str(row["location"] or ""),
            linkedin_url=str(row["linkedin_url"] or ""),
            external_url=final_url,
            ats_name=str(row["ats"] or "generic"),
        )
        job.posting_url = final_url
        provider = getattr(self, "search_location_provider", None)
        if callable(provider):
            try:
                job.search_location = str(provider() or "")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "search_location_provider")
        memory_db.upsert_job(job)
        self.tracking_db.set_status(job_id, "LOCAL_IN_PROGRESS")

        # Manuel sekme modunda sayfa ZATEN açık ve doğru ilanı gösteriyor:
        # yeni sekme açıp yeniden gezinmek hem yavaş hem de kullanıcının
        # oturum/çerez durumunu kaybettirir.
        supplied_page = page is not None and not page.is_closed()
        page = page if supplied_page else background_page(self.context)
        self._last_capture_path = ""
        # A takeover the previous job never had to act on must not credit this
        # one with a rescue it did not get.
        self._manual_resume_pending = False
        self._operator_lock_pending = False
        self._pause_snapshot = None
        self._operator_locks = {}
        self._resumed_page = None
        # Track the page before the first navigation so the watchdog can close
        # it: page.goto is the single longest blocking call in the whole job.
        self._track_job_page(page)
        hot_skip_previous = self._install_hot_skip_handler()
        self._check_hot_skip()
        page.set_default_timeout(min(int(self.local_cfg.get("action_timeout_ms", 12_000)), 3_000))
        try:
            if not supplied_page:
                # Commit, then the DOM in skip-aware slices (_goto_live).
                self._goto_live(page, final_url)
            page.wait_for_timeout(250)
            job.external_url = page.url

            # A US FEDERAL JOB IS LEFT BEFORE APPLY IS PRESSED: its button goes
            # straight to login.gov (2026-12-27).
            from .job_filters import federal_site
            if federal_site(final_url) or federal_site(str(page.url or "")):
                note = "ABD federal ilanı; yalnız ABD vatandaşına açık"
                self.tracking_db.set_status(str(job_id), LOCATION_BLOCK_STATUS, note)
                memory_db.set_job_status(job_id, LOCATION_BLOCK_STATUS, note)
                print(f"[SKIP] {note}")
                obs.event("job.federal_site", url=str(page.url)[:200])
                return False

            # THE SITE IS DOWN FOR MAINTENANCE, NOT WITHOUT A FORM. Workday's
            # weekend window sends every tenant to
            # community.workday.com/maintenance-page; four jobs were recorded
            # NO_APPLY_BUTTON and rested for 7 days (2026-10-17). A few hours.
            if _page_in_maintenance(page):
                note, rest_hours = _rest_reason(page, str(page.url))
                self.tracking_db.maintenance_rest(str(job_id), note, hours=rest_hours)
                memory_db.set_job_status(job_id, "LOCAL_SKIPPED", note)
                print(f"[SKIP] {note}")
                obs.event("job.site_maintenance", url=str(page.url)[:200])
                return False

            # The listing check above uses the client's name; some employers
            # only identify themselves on the application page itself. micro1
            # is the reported case: its wordmark sits in the top-left corner
            # and appears nowhere in the LinkedIn listing.
            branded = self._blocked_employer_on_page(page)
            if branded:
                memory_db.set_job_status(
                    job_id, "LOCAL_SKIPPED", f"skipped company: {branded}"
                )
                self.tracking_db.set_status(
                    str(job_id), "LOCAL_SKIPPED", f"skipped company: {branded}"
                )
                obs.event(
                    "job.skipped_employer",
                    employer=branded,
                    matched_on="page_branding",
                    url=str(page.url)[:200],
                )
                print(
                    f"      ! Başvuru sayfası {branded} olarak markalanmış; "
                    "kullanıcı tercihiyle atlanıyor."
                )
                return False

            # Easy Apply koruması: liste taraması bir ilanı External sanmış
            # olabilir. Gerçek kanıt ancak Apply'a basıldıktan SONRA ortaya
            # çıkıyor. Bu noktada LinkedIn'in kendi modalı açıksa External
            # motor onu doldurmaya çalışmamalı; Easy Apply ayrı prosestir.
            easy_marker = self._linkedin_easy_apply_detected(page)
            if easy_marker:
                print(
                    f"      ! LinkedIn Easy Apply modalı tespit edildi "
                    f"({easy_marker}); External işlem yapmayacak."
                )
                self._dismiss_easy_apply_modal(page)
                memory_db.set_job_status(
                    job_id, "NOT_EASY_APPLY",
                    "LinkedIn Easy Apply modal detected after Apply click",
                )
                self.tracking_db.set_status(
                    str(job_id), "NOT_EASY_APPLY",
                    "Easy Apply — External motor atladı",
                )
                return False

            # Coğrafi duvar: işveren ilanı değil BAŞVURUYU kilitlemiş olabilir
            # ("Sorry, this job is not available in your location"). Sayfa daha
            # açılırken görülür; adapter kurup iki tur recovery yakmanın anlamı
            # yok. Kanıt sayfanın kendi cümlesidir, tahmin değil.
            cap_line, cap_hours = self._landing_reports_application_cap(page)
            if cap_line:
                self.tracking_db.set_status(str(job_id), "LOCAL_SKIPPED", f"site: başvuru sınırı: {cap_line}")
                self.tracking_db.rest_for(str(job_id), hours=cap_hours)
                self._note_site_cap(str(page.url or ""), cap_hours)
                print(f"      ! Site başvuru sınırında ({cap_line[:90]}); site {int(cap_hours)} saat atlanacak.")
                return False
            if self._landing_reports_existing_application(page):
                memory_db.set_job_status(job_id, "ALREADY_APPLIED", "site: application exists")
                self.tracking_db.set_status(str(job_id), "ALREADY_APPLIED", "site: application exists")
                obs.event("job.already_applied", url=str(page.url)[:200], stage="landing")
                print("      ! Site bu ilana zaten başvuru olduğunu söylüyor; ilan geçiliyor.")
                return False

            closed = self._landing_reports_closed_posting(page)
            if not closed:
                closed = self._posting_address_went_home(final_url, str(page.url or ""))
            if closed:
                memory_db.set_job_status(job_id, "LOCAL_SKIPPED", f"posting closed: {closed[:120]}")
                self.tracking_db.set_status(str(job_id), "LOCAL_SKIPPED", f"posting closed: {closed[:120]}")
                obs.event("job.posting_closed", url=str(page.url)[:200], phrase=closed[:160])
                print(f"      ! İlan kapanmış: {closed}")
                return False

            landing_block = detect_location_block(page)
            if landing_block is not None:
                memory_db.set_job_status(job_id, LOCATION_BLOCK_STATUS, landing_block.reason)
                self.tracking_db.set_status(str(job_id), LOCATION_BLOCK_STATUS, landing_block.reason)
                obs.event(
                    "job.location_blocked",
                    level="WARNING",
                    kind=landing_block.kind,
                    phrase=landing_block.phrase[:200],
                    url=landing_block.url,
                    stage="landing",
                )
                print(f"      ! Coğrafi ret: {landing_block.phrase}")
                print("Local ilan atlandı: başvuru bu konuma kapalı.")
                return False

            self._ai.start_job(job_id)
            job_pause_generation = self._manual_pause.generation
            max_technical = int(self.local_cfg.get("technical_retry_attempts", 2))
            manual_attempt = 0
            technical_attempt = 0
            #: Mailbox rounds for this job, cleared or not. Each round spends a
            #: fresh mail; a portal that asks again every time is a loop.
            mailbox_rounds = 0
            # An UNATTENDED re-analysis that finds the same page in the same
            # state cannot reach a different answer, and the loop had no end:
            # a SuccessFactors registration form whose country list has no
            # Türkiye asked for help, waited 20s, re-analysed, failed
            # identically and beeped again -- for as long as the operator was
            # away from the machine. These count the rounds where BOTH the
            # human and the page stayed silent; an ENTER or any change on the
            # page resets them, because then something really is happening.
            idle_manual_rounds = 0
            idle_manual_signature = ""
            # THE SAME WALL, MET AGAIN, IS NOT A NEW TRY. Kinguin's "Country"
            # checkpoint came back eight times on an unchanged page with
            # unchanged answers: two blind retries, a prompt, a re-analysis
            # with two more blind retries, round after round. A checkpoint
            # that repeats with the same page and the same answers stops the
            # blind retries at once (straight to the person) and ends the job
            # the time after; unattended, the first repeat ends it.
            stuck_key: tuple | None = None
            stuck_repeats = 0
            # Stuck keys the page agent has already been given; one try each.
            ai_rescued: set[tuple] = set()
            max_idle_manual_rounds = max(
                1, int(self.local_cfg.get("manual_idle_rounds_before_skip", 3))
            )
            # A CHECKPOINT A RETRY CANNOT CLEAR IS STILL ONE A PERSON CAN.
            # The run used to drop the whole application the moment such a
            # checkpoint was raised, so the operator never even saw the form:
            # a required "Website / Portfolio" ended a Comeet application
            # while the browser sat on the finished page. These count how
            # often that hand-over has already been offered for this job.
            unrecoverable_prompts = 0
            max_unrecoverable_prompts = max(
                1, int(self.local_cfg.get("manual_unrecoverable_prompts", 2))
            )

            # V64: a recoverable/manual checkpoint owns the current tab until
            # success or an EXPLICIT user skip. Never silently advance to the
            # next job because a timer/manual-attempt counter expired.
            # Receipts of what has already been answered live on the FormEngine,
            # and this loop builds a NEW adapter on every retry. Measured on a
            # live Greenhouse job: one field failed three times, the loop went
            # round again, and every already-correct field - names, email,
            # phone - was written a second time. Re-writing a correct answer is
            # not free: it costs a pass and it is exactly what triggers the
            # widget side effects the answer guard then has to repair.
            carried_receipts: dict[str, str] = {}
            # Answers the page agent wrote: locked against the engine's own
            # answer for the rest of this job, across adapter rebuilds.
            carried_locks: dict[str, str] = {}
            carried_form_started = False
            carried_submission_attempted = False
            while True:
                self._check_hot_skip()
                page = self._take_resumed_page(page)
                _adapter_t0 = __import__("time").perf_counter()
                adapter = build_adapter(page, job, memory_db, profile, app_config, self.debug)
                adapter._application_form_started = carried_form_started
                adapter._submission_attempted = carried_submission_attempted
                if carried_locks:
                    try:
                        adapter.form._manual_locked_operations.update(carried_locks)
                        adapter.form._completed_operations.update(carried_locks)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "carry_locks")
                if carried_receipts:
                    try:
                        adapter.form._completed_operations.update(carried_receipts)
                        print(
                            f"      [RECEIPTS] önceki geçişten {len(carried_receipts)} "
                            "cevap taşındı; yeniden yazılmayacak"
                        )
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "carry_receipts")
                _adapter_ms = int((__import__("time").perf_counter() - _adapter_t0) * 1000)
                if technical_attempt == 0 and manual_attempt == 0:
                    print(f"[PERF] adapter build: {_adapter_ms}ms")
                try:
                    adapter.cancel_check = self._check_hot_skip
                    # The operator's review time is not the job's: the clock
                    # restarts after the decision so a send is never cut short.
                    adapter.on_review_decided = lambda: setattr(self, "_job_budget_started", time.time())
                    # The pause boundary photographs and re-reads the live
                    # form; it needs the adapter that owns this page.
                    self._current_adapter = adapter
                    self._current_job = job
                    self._current_job_id = str(job_id)
                    # Manuel sekme modunda sayfa kullanıcı tarafından hazırlandı:
                    # form açıksa Apply araması atlanır.
                    adapter.assume_form_open = bool(supplied_page)
                    adapter.form.cancel_check = self._check_hot_skip
                    # Close the read side of the feedback loop. Adapters create
                    # AnswerEngine before the AI coordinator is injected; wire
                    # the verified knowledge/override stores explicitly so the
                    # next matching form can use them with zero model calls.
                    adapter.form.answer_engine.ai_knowledge = self._ai.knowledge
                    adapter.form.answer_engine.ai_memory = self._ai.memory
                    adapter.page_supervisor = (
                        lambda _adapter=adapter, _job=job, _job_id=job_id, _page=page:
                        self._ai_supervise_page(_page, _adapter, _job, _job_id)
                    ) if self._ai.enabled else None
                    adapter.ai_preflight = (
                        lambda purpose="preflight", _adapter=adapter, _job=job, _job_id=job_id, _page=page:
                        self._ai_preflight_form(_page, _adapter, _job, _job_id, purpose)
                    ) if self._ai.enabled else None
                    adapter.ai_action = (
                        lambda purpose="transition", allow_final_submit=False, _adapter=adapter, _job=job, _job_id=job_id, _page=page:
                        self._ai_click_page(_page, _adapter, _job, _job_id, purpose, allow_final_submit)
                    ) if self._ai.enabled else None
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_run_one")
                # Unknown required questions should reach the bounded AI layer
                # before we stop for terminal/manual input. Deterministic known
                # answers are still filled first by FormEngine.
                try:
                    adapter.form.defer_unknown_required_to_ai = bool(self._ai.enabled)
                    adapter.form.ai_field_resolver = (
                        lambda field, _job=job, _job_id=job_id, _page=page:
                        self._ai_resolve_field(field, _job, _job_id, _page)
                    ) if self._ai.enabled else None
                    adapter.form.ai_answer_meta_provider = (
                        lambda: dict(self._ai.last_answer_meta or {})
                    ) if self._ai.enabled else None
                    # V66: AI sees the whole form but plans exactly one current
                    # field action. Old batch-answer execution is deliberately off.
                    adapter.form.ai_form_resolver = None
                    adapter.form.ai_field_action_resolver = (
                        lambda field, form_state, _job=job, _job_id=job_id, _page=page:
                        self._ai_resolve_field_action(field, form_state, _job, _job_id, _page)
                    ) if self._ai.enabled else None
                    # Reddedilen cevapları AI katmanına bildir (negatif kanıt).
                    adapter.form.ai_reject_reporter = (
                        lambda field, answer, error, _job=job, _job_id=job_id, _page=page:
                        self._ai.record_rejected_answer(
                            field, answer, error,
                            job_id=str(_job_id),
                            host=str(urlparse(str(getattr(_page, "url", "") or "")).hostname or ""),
                            ats=str(getattr(_job, "ats_name", "") or ""),
                        )
                    ) if self._ai.enabled else None
                    adapter.form.ai_accept_reporter = (
                        lambda field, answer, meta, _job=job, _job_id=job_id, _page=page:
                        self._ai.record_accepted_answer(
                            field, answer, meta,
                            job_id=str(_job_id),
                            host=str(urlparse(str(getattr(_page, "url", "") or "")).hostname or ""),
                            ats=str(getattr(_job, "ats_name", "") or ""),
                        )
                    ) if self._ai.enabled else None
                    # V70: repeatable collections (Language/Proficiency, etc.) need
                    # the same canonical profile object as the AI/policy layer.
                    # Keep this deterministic and local; no LLM call is needed.
                    adapter.form.profile_data = self._profile_data()
                    if self.unattended is not None:
                        adapter.form.field_time_budget_seconds = float(
                            self.unattended.s.get("field_budget_seconds") or 0
                        )
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_run_one")
                self._adopt_pause_state(adapter)
                memory_db.upsert_job(job)
                try:
                    try:
                        self._adapter_running = True
                        result = adapter.run()
                    finally:
                        self._adapter_running = False
                        carried_form_started = bool(getattr(adapter, "_application_form_started", False))
                        carried_submission_attempted = bool(getattr(adapter, "_submission_attempted", False))
                        # Keep whatever this attempt managed to answer, however
                        # it ended.
                        try:
                            carried_receipts.update(
                                dict(adapter.form._completed_operations or {})
                            )
                            carried_locks.update(
                                dict(getattr(adapter.form, "_manual_locked_operations", {}) or {})
                            )
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "save_receipts")
                    memory_db.set_job_status(job_id, result.status, result.message)
                    memory_db.record_submission(
                        job_id,
                        result.status,
                        result.message,
                        result.confirmation,
                        result.metadata,
                    )

                    if result.status == "REDIRECTED":
                        new_url = str(result.metadata.get("url") or page.url or "").strip()
                        if new_url.startswith(("http://", "https://")):
                            job.external_url = new_url
                            job.ats_name = detect_ats(new_url)
                            # AN ADDRESS WITHOUT THE JOB IN IT IS NOT STORED.
                            # SuccessFactors' Apply POSTs the job to
                            # "careers?company=X"; opened by address that page
                            # is an error. 485 jobs kept it as their link and
                            # every retry began on a dead page (2026-12-12).
                            keep = final_url if (
                                re.search(r"(?i)(?:successfactors|sapsf)\.[a-z.]+/careers?\?", new_url)
                                and not re.search(r"(?i)career_job_req_id=|jobid=", new_url)
                                and not re.search(r"(?i)(?:successfactors|sapsf)\.", str(final_url or ""))
                                and "linkedin.com" not in str(final_url or "")
                            ) else new_url
                            # ...nor is the ATS vendor's own website.
                            if re.match(r"(?i)https?://(?:www\.)?(?:sap|successfactors|workday|oracle|icims|greenhouse|lever"
                                        r"|smartrecruiters|personio|teamtailor)\.(?:com|io|de)/", new_url) and final_url:
                                keep = final_url
                            # ...nor the page a site shows while it is down.
                            if re.search(r"(?i)/maintenance-page\b", new_url) and final_url:
                                keep = final_url
                            job.posting_url = keep
                            self.tracking_db.set_resolution(
                                job_id,
                                external_url=keep,
                                final_url=keep,
                                ats=job.ats_name,
                                route="local_pending",
                            )
                            print(f"Local handoff -> {job.ats_name}: {new_url}")

                            # REDIRECTED used to update only the DB/job object and
                            # immediately rebuild the adapter while the actual
                            # browser page could still be LinkedIn.  That made the
                            # rebuild fall straight back into LinkedInHandoff and
                            # appear to hang on a visibly-present Apply button.
                            try:
                                current_host = (urlsplit(str(page.url or "")).hostname or "").casefold()
                                target_host = (urlsplit(new_url).hostname or "").casefold()
                            except Exception:
                                current_host = ""
                                target_host = ""
                            if (
                                target_host
                                and "linkedin.com" not in target_host
                                and (current_host != target_host or "linkedin.com" in current_host)
                            ):
                                self._check_hot_skip()
                                self._goto_live(page, new_url)
                                page.wait_for_timeout(500)
                                self._check_hot_skip()
                            technical_attempt = 0
                            continue

                    if result.status == "SUBMITTED":
                        # Adapter/AI saying SUBMITTED is not enough.  Persist an
                        # application only when the CURRENT ATS page itself shows
                        # strong success/confirmation evidence.  This prevents
                        # Apply clicks, navigation, pending screens or optimistic
                        # AI classifications from poisoning the applied-job DB.
                        try:
                            evidence = SubmissionSuccessDetector.assess_page(
                                page,
                                submitted=True,
                            )
                        except Exception as verify_exc:
                            evidence = None
                            print(
                                "[SUBMIT-VERIFY] success-screen verification failed: "
                                f"{type(verify_exc).__name__}: {verify_exc}"
                            )
                        # THE SAME DETECTOR, WITH MORE OF THE PAGE. The adapter
                        # scored this screen against its own pre-submit snapshot
                        # (URL moved, the form emptied); this re-check has no
                        # "before" and can only read text. softgarden's receipt
                        # confirmed in the adapter and was rejected here at 30,
                        # so a sent application was stored as unconfirmed.
                        adapter_score = int((result.metadata or {}).get("success_score") or 0)
                        if adapter_score >= 85 and (evidence is None or not evidence.confirmed):
                            evidence = SuccessEvidence(
                                score=adapter_score, confirmed=True, probable=True,
                                reasons=list((result.metadata or {}).get("success_reasons") or [])
                                + ["adapter_before_after_evidence"],
                                confirmation=result.confirmation or "",
                            )

                        if evidence is None or not evidence.confirmed:
                            reasons = [] if evidence is None else list(evidence.reasons)
                            score = -1 if evidence is None else int(evidence.score)
                            message = (
                                "Adapter SUBMITTED dedi fakat ATS başarı ekranı "
                                f"doğrulanmadı (score={score}, reasons={reasons})."
                            )
                            self.tracking_db.set_status(job_id, "LOCAL_UNCONFIRMED", message)
                            self.tracking_db.log_event(
                                "submitted_rejected_without_success_screen",
                                message,
                                linkedin_job_id=job_id,
                                level="WARNING",
                            )
                            # The success path captures a bundle and this one did
                            # not, which is backwards: evidence is worth most
                            # exactly where the outcome is uncertain. A real case
                            # scored 30 on weak_thanks_after_submit alone and left
                            # nothing behind to say whether the application
                            # actually went through.
                            #
                            # LOCAL_UNCONFIRMED is not a terminal status, so this
                            # job WILL be retried on a later run. That makes the
                            # ambiguity expensive in both directions: a submit
                            # that worked gets sent to the employer twice, and one
                            # that failed looks handled. The capture is what lets
                            # the scorer be tuned against real pages instead of
                            # guesses.
                            bundle = ""
                            try:
                                bundle = str(
                                    self.debug.capture(
                                        page,
                                        job=job,
                                        stage="submit_unconfirmed",
                                        error=RuntimeError(message),
                                        extra={
                                            "score": score,
                                            "reasons": reasons,
                                            "threshold": 85,
                                        },
                                    )
                                )
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "_run_one.submit_unconfirmed")
                            obs.event(
                                "apply.submit_unconfirmed",
                                level="WARNING",
                                score=score,
                                threshold=85,
                                reasons=reasons,
                                url=str(getattr(page, "url", ""))[:200],
                                debug_bundle=bundle or None,
                                retryable=True,
                            )
                            print(f"[SUBMIT-VERIFY] REDDEDİLDİ — {message}")
                            if bundle:
                                print(f"      Kanıt: {bundle}")
                            return False

                        # Only this independently confirmed success screen may
                        # promote answers staged during local DOM fills.  The
                        # filler itself cannot distinguish a merely displayed
                        # value from an ATS-accepted application.
                        try:
                            promoted = adapter.form.confirm_application_accepted()
                            if promoted:
                                print(f"[FEEDBACK] submission proof promoted={promoted}")
                        except Exception as learn_exc:
                            print(
                                "[FEEDBACK] submission promotion skipped: "
                                f"{type(learn_exc).__name__}: {learn_exc}"
                            )

                        # V104. Keep the DOM of a CONFIRMED success too, not
                        # only of failures. Every capture is a regression
                        # fixture: the Keka/Workday/skeeled defects were all
                        # diagnosed by replaying saved HTML, and a corpus of
                        # forms that DID work is what proves a change did not
                        # break them.
                        try:
                            self.debug.capture(
                                page,
                                job=job,
                                stage="submitted_ok",
                                extra={"score": getattr(evidence, "score", None)},
                            )
                        except Exception as _obs_exc:
                            obs.swallowed(_obs_exc, "_run_one")
                        verified_message = result.message or "ATS başarı ekranı doğrulandı"
                        # V109. This called mark_verified_submitted(), which
                        # ExternalDatabase has never had. A CONFIRMED submission
                        # therefore crashed on the way to being recorded:
                        #   [SUBMIT-VERIFY] EARLY SUCCESS - score=310
                        #   AttributeError: 'ExternalDatabase' object has no
                        #   attribute 'mark_verified_submitted'
                        # The job stayed unmarked, the runner fell into its
                        # exception-recovery path and re-analysed a page whose
                        # application was already sent - which is why submitted
                        # applications were never recognised as submitted.
                        #
                        # set_status() is the real API and already stamps
                        # applied_at for LOCAL_SUBMITTED.
                        self.tracking_db.set_status(job_id, "LOCAL_SUBMITTED")
                        self.tracking_db.log_event(
                            "local_submitted",
                            verified_message
                            + f" | score={evidence.score} reasons={evidence.reasons}",
                            linkedin_job_id=job_id,
                        )
                        print(
                            "[SUBMIT-VERIFY] ONAYLANDI — "
                            f"score={evidence.score} reasons={evidence.reasons}"
                        )
                        print(f"LOCAL SONUÇ: SUBMITTED — {verified_message}")
                        return True

                    # A FINAL SUBMIT WAS PRESSED: THE PAGE IS NO LONGER OURS.
                    # Re-analysing it is how hempelmann's post-submit job list
                    # was read as a form ("Jobtitel / Jobtyp / Standort") and
                    # another posting's "Jetzt bewerben!" was being clicked
                    # when the applicant closed the tab. Record and move on.
                    sent_unconfirmed = (
                        result.status == "UNCONFIRMED"
                        and bool(getattr(adapter, "_submission_attempted", False))
                    )
                    if (
                        result.status in {"UNCONFIRMED", "FAILED"}
                        and technical_attempt < max_technical
                        and not sent_unconfirmed
                    ):
                        technical_attempt += 1
                        try:
                            capture = self.debug.capture(
                                page,
                                job=job,
                                stage="technical_result_retry",
                                error=RuntimeError(result.message or result.status),
                                extra={"technical_attempt": technical_attempt, "status": result.status},
                            )
                            print(
                                f"Local teknik recovery {technical_attempt}/{max_technical}: "
                                f"{result.status}; yeniden analiz ediliyor. Debug: {capture}"
                            )
                        except Exception:
                            print(
                                f"Local teknik recovery {technical_attempt}/{max_technical}: "
                                f"{result.status}; yeniden analiz ediliyor."
                            )
                        page.wait_for_timeout(700)
                        continue

                    if not sent_unconfirmed and self._ai_recover(
                        page,
                        adapter,
                        job,
                        job_id,
                        trigger="adapter_unconfirmed",
                        status=result.status,
                        message=result.message or "",
                        attempts=technical_attempt,
                    ):
                        # Verified progress on the SAME live page: rebuild the
                        # adapter and let deterministic automation continue.
                        technical_attempt = 0
                        continue

                    # THE SITE REFUSED THE SUBMIT FOR A CAP, IT WAS NOT SENT.
                    # Amazon: "You've reached the maximum number of job
                    # applications ... limit of 10" (summary?result=
                    # application_limit_reach). UNCONFIRMED is terminal; this
                    # job is owed another try once a slot frees up.
                    # Ashby says it in a sentence: ICEYE "You have reached the
                    # application limit for this period", ElevenLabs "you have
                    # applied ... within the last 90 days" (2026-11-14).
                    cap_line, cap_hours = self._landing_reports_application_cap(page)
                    if re.search(r"[?&]result=application_limit", str(page.url or ""), re.I) and not cap_line:
                        cap_line, cap_hours = "result=application_limit", self._SITE_CAP_HOURS
                    if cap_line:
                        self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"site: başvuru sınırı: {cap_line}")
                        self.tracking_db.rest_for(job_id, hours=cap_hours)
                        self._note_site_cap(str(page.url or ""), cap_hours)
                        print(f"      ! Site başvuru sınırında ({cap_line[:90]}); gönderilmedi, site {int(cap_hours)} saat atlanacak.")
                        return False
                    self.tracking_db.set_status(job_id, "LOCAL_UNCONFIRMED", result.message)
                    # Second route to the same unresolved outcome, and it needs
                    # the same evidence: the adapter finished without a verified
                    # success screen, and the job stays retryable.
                    bundle = ""
                    try:
                        bundle = str(
                            self.debug.capture(
                                page,
                                job=job,
                                stage="submit_unconfirmed_adapter",
                                error=RuntimeError(result.message or result.status),
                                extra={"status": result.status, "attempts": technical_attempt},
                            )
                        )
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_run_one.unconfirmed_adapter")
                    obs.event(
                        "apply.submit_unconfirmed",
                        level="WARNING",
                        source="adapter_result",
                        status=result.status,
                        reason=result.message,
                        url=str(getattr(page, "url", ""))[:200],
                        debug_bundle=bundle or None,
                        retryable=True,
                    )
                    print(f"LOCAL SONUÇ: {result.status} — {result.message}")
                    if bundle:
                        print(f"      Kanıt: {bundle}")
                    return False

                except ManualResumeRestart as restart:
                    # The operator paused inside the run and handed the page
                    # back. Nothing the run held is trusted: a new adapter
                    # reads the live tab from its first step.
                    self._manual_resume_pending = False
                    if restart.page is None:
                        reason = "application tab closed during manual pause"
                        self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", reason)
                        memory_db.set_job_status(job_id, "LOCAL_SKIPPED", reason)
                        print("Local ilan atlandı: başvuru sekmesi duraklamada kapatıldı.")
                        return False
                    page = self._take_resumed_page(page)
                    # The operator changed the page: its loop count starts again.
                    from .local_engine.ats.flow import page_loop as _page_loop
                    from .local_engine.ats.flow.outcome import _PRESSES
                    _page_loop.forget(str(job_id))
                    _PRESSES.pop(str(job_id), None)
                    if restart.advanced:
                        # Answers belonged to the page that is gone; a same-
                        # named question on the new step is a new question.
                        carried_receipts.clear()
                        carried_submission_attempted = (
                            carried_submission_attempted or carried_form_started
                        )
                        self._announce_manual_advance(page, "manual_pause")
                    technical_attempt = 0
                    manual_attempt = 0
                    idle_manual_rounds = 0
                    idle_manual_signature = ""
                    continue

                except (ManualCheckpoint, LoopBreak) as exc:
                    # THE ENGINE REPEATED ITSELF (``loop_trace``): its step is
                    # left here and the page agent gets the live page, told
                    # what did not work; then the page is read anew.
                    loop_broken = isinstance(exc, LoopBreak)
                    if loop_broken:
                        exc = ManualCheckpoint(f"Döngü kırıldı: {exc}", code="step_loop", recoverable=False)
                    checkpoint_code = str(getattr(exc, "code", "manual_required") or "manual_required")
                    email_step_held = "e-posta adımı captcha korumalı" in str(exc).casefold()
                    if self.unattended is not None:
                        self.unattended.note_checkpoint(checkpoint_code, str(exc))
                    if checkpoint_code in {"action_not_found", "application_entry_not_found", "step_loop"}:
                        # The step itself can say it (Emirates greys out Next).
                        cap_line, cap_hours = self._landing_reports_application_cap(page)
                        if cap_line:
                            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"site: başvuru sınırı: {cap_line}")
                            self.tracking_db.rest_for(job_id, hours=max(cap_hours, 168.0))
                            self._note_site_cap(str(page.url or ""), max(cap_hours, 168.0))
                            print(f"      ! Site başvuru sınırında ({cap_line[:90]}); site atlanacak.")
                            return False
                    if checkpoint_code == "application_limit":
                        # Not the form's verdict: the job is offered again
                        # once the site's cap has had time to lift.
                        self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"site: {exc}")
                        self.tracking_db.rest_for(job_id, hours=48)
                        self._note_site_cap(str(page.url or ""))
                        print("      ! Site başvuru sınırına ulaşıldığını söylüyor; ilan 48 saat sonra yeniden denenecek.")
                        return False
                    if checkpoint_code == "already_applied":
                        self.tracking_db.set_status(job_id, "ALREADY_APPLIED", f"site: {exc}")
                        obs.event("job.already_applied", url=str(page.url)[:200], stage="step")
                        print("      ! Site bu ilana zaten başvurulmuş diyor; ilan geçiliyor.")
                        return False

                    # The pause key was pressed somewhere inside that adapter run
                    # and the operator worked on the page before releasing it.
                    # Every budget below counts "tries that changed nothing",
                    # and a human editing the live DOM is the one thing that
                    # definitely did change something -- so they start over.
                    manual_rescue = self._consume_manual_resume()
                    if manual_rescue:
                        technical_attempt = 0
                        manual_attempt = 0
                        idle_manual_rounds = 0
                        idle_manual_signature = ""
                        stuck_key, stuck_repeats = None, 0
                        print(
                            "[MANUAL-ASSIST] duraklama sırasında elle müdahale "
                            "edildi; deneme sayaçları sıfırlandı."
                        )

                    # THE SITE SAID THE POSTING IS GONE; NOTHING ON THAT PAGE
                    # IS THE WAY IN. ESA's SuccessFactors showed "This job
                    # cannot be viewed at the moment" after sign-in and the
                    # page agent clicked "Back to Job Listings", then looked
                    # for Apply on the careers search (user, 2026-11-17: "it
                    # clicks the wrong things").
                    if not bool(getattr(getattr(self.unattended, 'job', None), 'submit_attempted', False)):
                        closed_now = self._landing_reports_closed_posting(page)
                        if closed_now:
                            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"posting closed: {closed_now[:120]}")
                            obs.event("job.posting_closed", url=str(page.url)[:200], phrase=closed_now[:160], stage="checkpoint")
                            print(f"      ! İlan kapanmış: {closed_now}")
                            return False

                    # A CAPTCHA may mount between the adapter's last DOM read
                    # and this exception.  Promote any live challenge before
                    # action_not_found/navigation recovery can refresh, rescan
                    # or close the user-owned ATS tab.
                    try:
                        live_security = str(has_security_challenge(page) or "").strip()
                    except Exception:
                        live_security = ""
                    # ...except where the site itself closed the door: a
                    # registration list without Türkiye cannot be completed by
                    # anyone, and Eutelsat's was left for the person as "solve
                    # the CAPTCHA + open the account" (2026-11-17).
                    if (live_security and checkpoint_code not in SECURITY_CHECKPOINT_CODES
                            and checkpoint_code != "account_value_not_offered"):
                        exc = ManualCheckpoint(
                            "CAPTCHA/güvenlik doğrulamasını aynı tarayıcı sekmesinde manuel tamamla.",
                            code=live_security,
                            recoverable=False,
                        )
                        checkpoint_code = live_security
                        print(f"[SECURITY-HOLD] live challenge promoted: {live_security}")

                    # AN ADVERT THAT ASKS FOR AN E-MAIL HAS NO FORM TO FIND.
                    # EngineSoft: "Inviare la propria candidatura ed il CV ... a
                    # recruiting@enginsoft.com"; the run looked for an Apply
                    # button three times. The job is recorded with its address
                    # and left at once.
                    if checkpoint_code in {"application_entry_not_found", "account_create_action_not_found", "action_not_found", "action_loop", "page_loop"}:
                        try:
                            mail_apply = page.evaluate(r"""() => {
                              const t = (document.body && document.body.innerText || '').slice(0, 30000);
                              // Site furniture (search, newsletter, header/footer) is not an application form.
                              const fields = [...document.querySelectorAll('input:not([type=hidden]):not([type=search]),textarea,select')]
                                .filter(e => { const r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2; })
                                .filter(e => !e.closest('header,nav,footer,[role=search],[role=banner],[role=contentinfo]')
                                  && !/search|newsletter|subscribe|suche|zoek|buscar/i.test((e.name || '') + ' ' + (e.id || '') + ' ' + (e.placeholder || '')))
                                .length;
                              if (fields > 2) return '';
                              // The page has its own way in: FIU's "Apply for Job" stood beside
                              // the complaints office's address (2026-12-25).
                              if ([...document.querySelectorAll('button,a[href],[role=button]')].some(b =>
                                /^\s*(?:apply|apply now|apply (?:for|to) (?:this |the )?(?:job|position|role)|apply online)\s*$/i.test(b.innerText || '')
                                && !/^mailto:/i.test(b.getAttribute('href') || '') && b.getBoundingClientRect().height > 8)) return '';
                              // A mailto link whose own block speaks of an application.
                              const privacyAddr = addr => /^(gdpr|privacy|datenschutz|data\.?protection|dataprotection|dpo|dsb|dsgvo|no-?reply|unsubscribe|legal|compliance)\b/i.test(String(addr).split('@')[0])
                                // Oracle's "accommodation-request_mb@oracle.com" is for disabled
                                // applicants, not the way in (2026-12-22).
                                || /accommodat|accessib|disabilit|barrierefrei|title-?ix|^(?:eeo|ada|equity|police|hotline)\b/i.test(String(addr));
                              const privacyText = /need(?:s|ing)? (?:an? )?accommodation|accessibility (?:assistance|accommodation|needs)|(?:reasonable|workplace) (?:accommodation|adjustment)|accommodation (?:for|due|request)|datenschutz|privacy|gdpr|dsgvo|data protection|protection des donn|protezione dei dati|protecci[oó]n de datos|gegevensbescherming|avg\b/i;
                              // Avature's method page holds the CV box itself (Deloitte).
                              if (document.querySelector('form input[type=file]')) return '';
                              // A page with its own Apply button takes applications there:
                              // GlobalFoundries' "global.compliance@" and Kimball's
                              // recruiting@ closed two open portals (2026-12-25).
                              if ([...document.querySelectorAll('a[href^="http"],button')].some(b => b.offsetWidth > 2
                                  && /^\s*(?:apply(?: now| online| here| for (?:this )?(?:job|position|role))?|jetzt bewerben|online bewerben)\s*$/i.test(b.innerText || '')
                                  && !b.disabled)) return '';
                              const apply = /\b(cv|resume|résumé|lebenslauf|curriculum|apply|application|applications|candidat\w*|bewerb\w*|sollicit\w*|aplikac\w*|ba[sş]vur\w*|candidatura|postuler|candidature)\b/i;
                              for (const a of document.querySelectorAll('a[href^="mailto:"]')) {
                                const r = a.getBoundingClientRect();
                                if (r.width < 2 || r.height < 2 || a.closest('header,nav,footer')) continue;
                                const addr = decodeURIComponent((a.getAttribute('href') || '').slice(7).split('?')[0]).trim();
                                if (!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/i.test(addr)) continue;
                                // THE PRIVACY OFFICE IS NOT THE RECRUITER. Michael Page's
                                // "gdpr@michaelpage.com" under its data-protection note
                                // made a form page "e-mail application only" while the
                                // form was still loading.
                                if (privacyAddr(addr)) continue;
                                let el = a;
                                for (let i = 0; i < 4 && el.parentElement; i++) {
                                  el = el.parentElement;
                                  const text = (el.innerText || '');
                                  if (text.length > 900) break;
                                  if (privacyText.test(text)) break;
                                  if (apply.test(text)) return addr;
                                }
                              }
                              const privacyHit = m0 => !m0 || privacyAddr(m0[1]) || privacyText.test(m0[0]);
                              const m1 = t.match(/(?:send|e-?mail|submit|forward|inviare|invia|envoyer|envoyez|senden|schicken|enviar|envie|stuur|g[oö]nder)[^.\n]{0,160}?([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})/i)
                                || t.match(/([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})[^.\n]{0,80}?(?:cv|resume|candidatura|candidature|bewerbung|application|sollicitatie)/i);
                              const m = !privacyHit(m1) ? m1 : null;
                              return m ? m[1] : '';
                            }""") or ""
                        except Exception:  # noqa: BLE001
                            mail_apply = ""
                        if mail_apply and _is_applicant_address(mail_apply):
                            mail_apply = ""
                        if mail_apply:
                            self.tracking_db.set_status(job_id, "SKIPPED", f"Email application only: {mail_apply}")
                            print(f"[EMAIL-APPLY] ilan yalnız e-postayla başvuru kabul ediyor ({mail_apply}); kaydedildi, geçiliyor.")
                            obs.event("job.email_apply_only", address=str(mail_apply)[:120])
                            return False
                        # A CLOSED POSTING DRAWN LATE. ADP (Stewart McKelvey)
                        # renders "We are no longer accepting applications for
                        # this position." after the landing check had read an
                        # empty shell; the run looked for Apply twice.
                        # THE ADVERT SAYS IT IS DONE. Service Global (Iron
                        # Systems) signed in with the mailed code and showed
                        # the job with "✓APPLIED" where Apply had been; the
                        # run looked for a registration form.
                        try:
                            applied_badge = bool(page.evaluate(r"""() => {
                              const said = e => String(e.innerText || e.value || '').replace(/[\s✓✔]+/g, ' ').trim();
                              const shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
                              const els = [...document.querySelectorAll('button,a,[role=button],span,div,input[type=button],input[type=submit]')].filter(shown);
                              // A list's filter or tab called "Applied" is no badge: hackajob's
                              // "Not applied / Applied" boxes closed a job never sent (2026-12-27).
                              const names = e => {
                                if (e.closest('label,nav,aside,[role=tab],[role=tablist],[role=navigation],[role=menu]')) return true;
                                for (let up = e, d = 0; up && up !== document.body && d < 3; up = up.parentElement, d += 1)
                                  if (up.querySelector('input[type=checkbox],input[type=radio],[role=checkbox],[role=radio]')) return true;
                                return false;
                              };
                              const done = els.some(e => /^(applied|already applied|application submitted|view (?:my |your |submitted )?application|you(?:'ve| have) applied)$/i.test(said(e)) && e.children.length <= 2 && !names(e));
                              const apply = els.some(e => (e.matches('button,a,[role=button],input') && /^(apply|apply now|apply for this job)$/i.test(said(e))));
                              // THE SITE SAYS SO IN A SENTENCE. Workday: "You applied for this
                              // job on October 16, 2026." -- LinkedIn lists one requisition under
                              // several ids, and the second one looked for a Submit that was gone.
                              const pageSaid = (document.body && document.body.innerText || '').slice(0, 8000);
                              const sentence = /you applied for this job on|you(?:'ve| have) already applied|already applied for this|application (?:has been )?(?:already )?submitted on|bereits (?:auf diese stelle )?beworben|sie haben sich am .{0,20} beworben|ya (?:te has postulado|has aplicado)|hai gi\u00e0 (?:inviato|presentato) (?:la tua )?candidatura|vous avez d\u00e9j\u00e0 postul\u00e9/i.test(pageSaid);
                              // Amazon sends a repeat application to .../summary?result=duplicate.
                              const duplicate = /[?&]result=duplicate(?:&|$)/i.test(location.href);
                              return (done && !apply) || sentence || duplicate;
                            }"""))
                        except Exception:  # noqa: BLE001
                            applied_badge = False
                        cap_line, cap_hours = self._landing_reports_application_cap(page)
                        if cap_line:
                            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"site: başvuru sınırı: {cap_line}")
                            self.tracking_db.rest_for(job_id, hours=cap_hours)
                            self._note_site_cap(str(page.url or ""), cap_hours)
                            print(f"      ! Site başvuru sınırında ({cap_line[:90]}); site {int(cap_hours)} saat atlanacak.")
                            return False
                        if applied_badge:
                            from .local_engine.ats.flow.outcome import sent_with_last_press
                            sent_by = sent_with_last_press(adapter)
                            if sent_by:
                                note = f"gönderildi: '{sent_by}' sonrası ilan Applied gösteriyor"
                                self.tracking_db.set_status(job_id, "LOCAL_SUBMITTED", note)
                                memory_db.set_job_status(job_id, "LOCAL_SUBMITTED", note)
                                obs.event("job.submitted_by_badge", label=sent_by[:60], url=str(page.url)[:200])
                                print(f"[SUBMIT-VERIFY] ONAYLANDI — {note}")
                                return True
                            self.tracking_db.set_status(job_id, "ALREADY_APPLIED", "site: job shows Applied")
                            obs.event("job.already_applied", url=str(page.url)[:200], stage="entry_failure")
                            print("      ! Site bu ilana zaten başvurulmuş diyor (Applied); ilan geçiliyor.")
                            return False
                        closed_late = self._landing_reports_closed_posting(page)
                        if not closed_late:
                            closed_late = self._redirected_to_search_without_posting(page, row)
                        if closed_late:
                            self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"posting closed: {closed_late[:120]}")
                            obs.event("job.posting_closed", url=str(page.url)[:200], phrase=closed_late[:160])
                            print(f"      ! İlan kapanmış: {closed_late}")
                            return False

                    # A LATE COOKIE WALL BLOCKS EVERY WRITE. Jobylon (Sectra) put
                    # "We use cookies" over the form after the CV upload; First
                    # Name never took and the run stopped. Once per job, a
                    # stuck field gets the banner dismissed and the page re-read.
                    # A VERDICT IS NOT A STUCK FIELD. NetApp's SuccessFactors
                    # search said "posting not found"; this retry re-read the
                    # careers home page under the banner and filled its talent-
                    # community sign-up as the application (2026-11-17).
                    if checkpoint_code not in SECURITY_CHECKPOINT_CODES \
                            and getattr(exc, "recoverable", True) is not False \
                            and checkpoint_code not in {"posting_not_found", "vendor_site", "already_applied", "application_limit"} \
                            and getattr(self, "_cookie_retry_done", "") != job_id:
                        try:
                            covered = bool(page.evaluate(r"""() => [...document.querySelectorAll('div,section,aside,dialog')].some(el => {
                              const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                              if (r.width < 200 || r.height < 60 || s.display === 'none' || s.visibility === 'hidden') return false;
                              if (!/fixed|sticky/.test(s.position) && !el.matches('dialog,[role=dialog],[aria-modal=true]')) return false;
                              return /cookie|consent|gdpr|privacy preferences/i.test((el.innerText || '').slice(0, 600));
                            })"""))
                        except Exception:  # noqa: BLE001
                            covered = False
                        if covered:
                            self._cookie_retry_done = job_id
                            print("[COOKIE-WALL] form çerez penceresinin altında kaldı; kapatılıp yeniden okunuyor.")
                            try:
                                adapter.handle_cookie_banner()
                                page.wait_for_timeout(800)
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "cookie_wall_retry")
                            technical_attempt = 0
                            continue

                    # A LOST REDIRECT IS NOT A DEAD JOB. Taleo (City of Edmonton,
                    # Agnico Eagle): the failed sign-in re-posted login.jsf
                    # without its redirectionURI, registration then landed on
                    # unsupported.ftl "Page cannot be displayed ... not supported
                    # directly" and three jobs ended as "no Apply button"
                    # (2026-11-19). The account exists now: the job's own link
                    # is opened once more and its Apply leads to the form.
                    if checkpoint_code not in SECURITY_CHECKPOINT_CODES and getattr(self, "_lost_redirect_done", "") != job_id:
                        try:
                            lost_body = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
                        except Exception:  # noqa: BLE001
                            lost_body = ""
                        if re.search(r"/unsupported\.ftl", str(page.url or ""), re.I) or re.search(
                            r"not supported directly|page cannot be displayed.{0,200}outdated link", lost_body, re.I | re.S
                        ):
                            job_link = str(row["external_url"] or row["final_url"] or "")
                            if job_link:
                                self._lost_redirect_done = job_id
                                print("[LOST-REDIRECT] site yönlendirmeyi kaybetti ('not supported directly'); ilan bağlantısı yeniden açılıyor.")
                                obs.event("job.lost_redirect_reopen", url=str(page.url)[:200])
                                try:
                                    page.goto(job_link, wait_until="domcontentloaded", timeout=45_000)
                                    page.wait_for_timeout(2_500)
                                except Exception as _obs_exc:  # noqa: BLE001
                                    obs.swallowed(_obs_exc, "lost_redirect_reopen")
                                technical_attempt = 0
                                continue

                    # THE PAGE ITSELF SAYS "REFRESH". Workday (Nadara): "Something
                    # went wrong. Please refresh the page and then try again." --
                    # the run looked for an Apply button on an error screen until
                    # its budget ran out. One reload per job, then the page is
                    # read again.
                    if checkpoint_code not in SECURITY_CHECKPOINT_CODES and not getattr(self, "_error_reload_done", "") == job_id:
                        try:
                            body = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 4000)") or "")
                        except Exception:  # noqa: BLE001
                            body = ""
                        if re.search(r"something went wrong|an error (?:has )?occurred|unexpected error|etwas ist schiefgelaufen|une erreur", body, re.I) and re.search(
                            r"refresh|reload|try again|erneut|aktualisier|réessayer|actualiser", body, re.I
                        ):
                            self._error_reload_done = job_id
                            print("[PAGE-ERROR] sayfa 'yenileyin' hatası gösteriyor; bir kez yenilenip yeniden okunuyor.")
                            try:
                                page.reload(wait_until="domcontentloaded", timeout=30_000)
                                page.wait_for_timeout(2_500)
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "page_error_reload")
                            technical_attempt = 0
                            continue

                    # An e-mail verification is not a CAPTCHA: the portal mailed
                    # a code or link to the applicant's own inbox. Every route
                    # here (account creation, check_security, the promotion
                    # above) reads the mailbox before a human is asked; the
                    # attempt is recorded per portal, so a route that already
                    # waited does not wait again.
                    if checkpoint_code in EMAIL_VERIFICATION_CODES and mailbox_rounds < 3:
                        mailbox_rounds += 1
                        try:
                            mailed = bool(adapter.account_flow.resolve_email_verification())
                        except Exception as _obs_exc:  # noqa: BLE001 - mailbox is best effort
                            obs.swallowed(_obs_exc, "_run_one.email_verification")
                            mailed = False
                        if mailed:
                            print("[MAILBOX] e-posta doğrulaması mailden tamamlandı; ilan yeniden analiz ediliyor.")
                            # THE LINK LANDS WHERE THE SITE WANTS, NOT ON THE JOB.
                            # wherewework.bg's verification opened its home page;
                            # the run looked for an Apply button there. Back to
                            # the advert when the landing page holds no form.
                            try:
                                landed = str(page.url or "").split("#", 1)[0]
                                from urllib.parse import urlsplit as _split
                                if _split(landed).path.rstrip("/") != _split(str(final_url or "")).path.rstrip("/"):
                                    print("[MAILBOX] doğrulama ana sayfaya düştü; ilana dönülüyor.")
                                    self._goto_live(page, final_url)
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "_run_one.return_to_advert")
                            technical_attempt = 0
                            continue

                    skip_blind_retries = False
                    # A BLOCKER NO RETRY CAN CLEAR ENDS THE JOB AT ONCE. A national
                    # ID the record does not hold (Codice Fiscale, place of birth,
                    # personnummer), a missing record or an old password on the
                    # tenant: the repeat, the second full pass and the page agent
                    # cost ~107 s each and changed nothing (2026-10-16, 15 jobs).
                    # Unattended only; a person watching still gets the prompt.
                    if self._nobody_watching() and checkpoint_code in {
                        "sensitive_fact_manual", "record_missing", "account_password_mismatch",
                        "account_two_factor", "assessment_required", "other_posting",
                    }:
                        capture = self.debug.capture(
                            page, job=job, stage=f"hopeless_{checkpoint_code}", error=exc,
                            extra={"early_exit": True},
                        )
                        reason = f"çözülemez engel ({checkpoint_code}): {exc}"
                        self.tracking_db.set_status(job_id, "LOCAL_MANUAL_REQUIRED", reason)
                        memory_db.set_job_status(job_id, "LOCAL_MANUAL_REQUIRED", reason)
                        obs.event("job.early_exit", code=checkpoint_code)
                        print(f"[STUCK] {reason} — tekrar denenmeden bırakılıyor. Debug: {capture}")
                        return False
                    if checkpoint_code not in SECURITY_CHECKPOINT_CODES:
                        try:
                            ident = self._page_identity(page, adapter)
                        except Exception:  # noqa: BLE001
                            ident = (str(getattr(page, "url", "") or ""), frozenset())
                        key = (
                            checkpoint_code,
                            re.sub(r"\d+", "#", str(exc))[:200],
                            ident,
                            hash(tuple(sorted(carried_receipts.items()))),
                        )
                        stuck_repeats = stuck_repeats + 1 if key == stuck_key else 1
                        stuck_key = key
                        # A STUCK PAGE GOES TO THE PAGE AGENT BEFORE IT IS LEFT.
                        # Unattended, the first repeat ended the job, and a
                        # button pressed three times was terminal: 64 of 255
                        # jobs (2026-10-16) were left as LOOP with the agent --
                        # which re-reads the live page, its warnings ("Message
                        # cannot be longer than 1000 characters", "Es fehlen
                        # Informationen") and its controls -- never called.
                        # One bounded try per stuck state; progress resets it.
                        rescue_now = (stuck_repeats >= 2 or checkpoint_code in {"action_loop", "page_loop", "step_loop"})
                        if (
                            rescue_now
                            and key not in ai_rescued
                            and checkpoint_code not in {"third_party_login", "captcha"}
                        ):
                            ai_rescued.add(key)
                            if self._ai_recover(
                                page, adapter, job, job_id,
                                trigger=checkpoint_code,
                                status="MANUAL_CHECKPOINT",
                                message=str(exc),
                                attempts=max_technical,
                                exception_name=type(exc).__name__,
                            ):
                                print(f"[AI] {checkpoint_code} takılması sayfa ajanıyla çözüldü; ilan devam ediyor.")
                                obs.event("job.stuck_rescued", code=checkpoint_code)
                                if loop_broken and getattr(self.unattended, "job", None) is not None:
                                    self.unattended.job.trace.rescued()
                                self._extend_job_budget(180, reason=f"ajan {checkpoint_code} takılmasını çözdü")
                                stuck_repeats = 0
                                stuck_key = None
                                technical_attempt = 0
                                try:
                                    adapter._last_click_count = 0
                                    from .local_engine.ats.flow.outcome import _PRESSES
                                    _PRESSES.pop(str(getattr(getattr(adapter, "job", None), "job_id", "") or ""), None)
                                    from .local_engine.ats.flow import page_loop as _page_loop
                                    _page_loop.forget(adapter)
                                except Exception as _obs_exc:  # noqa: BLE001
                                    obs.swallowed(_obs_exc, "_run_one.reset_click_count")
                                continue
                        # One fresh reading after the agent: the steps already
                        # tried stay known, so a page that still goes nowhere
                        # is caught again within seconds and then left.
                        if loop_broken:
                            print("[LOOP-BREAK] sayfa baştan okunuyor; aynı adımlar yine tekrarlanırsa ilan bırakılacak.")
                            technical_attempt = 0
                            continue
                        if stuck_repeats >= 2:
                            obs.event(
                                "job.stuck_checkpoint", level="WARNING", code=checkpoint_code,
                                repeats=stuck_repeats, message=str(exc)[:300],
                                url=str(getattr(page, "url", ""))[:300],
                            )
                            # THE PAGE THE JOB IS STUCK ON MAY BE ITS RECEIPT.
                            # Frequentis ended on /careers/Success ("THANK YOU
                            # ... for your interest"), Schaeffler on its "already
                            # submitted" portal: both were recorded as "no Apply
                            # button" (2026-11-16). An entry/action checkpoint
                            # on a confirmed success page is the outcome.
                            if checkpoint_code == "application_entry_not_found":
                                gone = self._redirected_to_search_without_posting(page, row)
                                if gone:
                                    self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", f"posting closed: {gone[:120]}")
                                    print(f"      ! İlan kapanmış: {gone}")
                                    return False
                            if checkpoint_code in {"application_entry_not_found", "action_not_found"}:
                                try:
                                    from .local_engine.submission_state import SubmissionSuccessDetector as _SSD
                                    evidence = _SSD.assess_page(page, submitted=True, after_field_count=0)
                                    already = _SSD.reports_existing_application(
                                        str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 20000)") or ""))
                                except Exception as _obs_exc:  # noqa: BLE001
                                    obs.swallowed(_obs_exc, "_run_one.stuck_receipt")
                                    evidence, already = None, False
                                if already:
                                    self.tracking_db.set_status(job_id, "ALREADY_APPLIED", "site: application exists (stuck page)")
                                    memory_db.set_job_status(job_id, "ALREADY_APPLIED", "site: application exists")
                                    print("      ! Takılınan sayfa başvurunun zaten var olduğunu söylüyor; ilan geçiliyor.")
                                    return False
                                if evidence is not None and evidence.confirmed:
                                    note = f"başarı sayfasında kalındı ({', '.join(evidence.reasons)[:120]})"
                                    self.tracking_db.set_status(job_id, "LOCAL_SUBMITTED", note)
                                    memory_db.set_job_status(job_id, "LOCAL_SUBMITTED", note)
                                    obs.event("apply.receipt_on_stuck_page", url=str(page.url)[:200], reasons=evidence.reasons)
                                    print(f"LOCAL SONUÇ: SUBMITTED — {note}")
                                    return True
                            if stuck_repeats >= 3 or self._nobody_watching():
                                capture = self.debug.capture(
                                    page, job=job, stage=f"stuck_{checkpoint_code}", error=exc,
                                    extra={"repeats": stuck_repeats},
                                )
                                reason = (
                                    f"aynı engel {stuck_repeats} kez, sayfa ve cevaplar değişmedi "
                                    f"({checkpoint_code}): {exc}"
                                )
                                self.tracking_db.set_status(job_id, "LOCAL_MANUAL_REQUIRED", reason)
                                memory_db.set_job_status(job_id, "LOCAL_MANUAL_REQUIRED", reason)
                                print(f"[STUCK] {reason} — ilan bırakılıyor. Debug: {capture}")
                                return False
                            print(
                                f"[STUCK] {checkpoint_code} aynı sayfada tekrarladı; kör yeniden "
                                "denemeler atlanıyor, doğrudan sana soruluyor."
                            )
                            skip_blind_retries = True
                            technical_attempt = max_technical

                    # Some FormEngine failures are surfaced as ManualCheckpoint only
                    # because deterministic field recovery is exhausted.  They are
                    # technical/DOM recovery opportunities, not human/security
                    # checkpoints.  Give the bounded AI recovery layer one chance
                    # BEFORE falling back to the existing manual workflow.
                    # Security/MFA/CAPTCHA/missing-fact checkpoints never enter here.
                    navigation_checkpoint_codes = {
                        "action_not_found",
                        "siemens_apply_not_found",
                        "siemens_action_not_found",
                        "siemens_continue_missing",
                        "join_apply_not_found",
                        "linkedin_external_control_not_found",
                        "linkedin_external_redirect_not_resolved",
                        "account_gate_unknown",
                        "account_create_action_not_found",
                    }
                    # When the LinkedIn scanner could not resolve the external URL,
                    # the handoff page itself is the unknown obstacle.  Do not burn
                    # two blind DOM retries: let page-level AI inspect/click it now.
                    immediate_ai_navigation_codes = {
                        "linkedin_external_control_not_found",
                        "linkedin_external_redirect_not_resolved",
                    }
                    if (
                        checkpoint_code in immediate_ai_navigation_codes
                        and not skip_blind_retries
                        and getattr(exc, "recoverable", True)
                        and self._ai_recover(
                            page, adapter, job, job_id,
                            trigger=checkpoint_code,
                            status="MANUAL_CHECKPOINT",
                            message=str(exc),
                            attempts=max_technical,
                            exception_name=type(exc).__name__,
                        )
                    ):
                        print(f"[AI] {checkpoint_code} immediate recovery verified; adapter yeniden analiz ediliyor.")
                        technical_attempt = 0
                        continue

                    # Other navigation controls can still get bounded local retries.
                    if checkpoint_code in navigation_checkpoint_codes and technical_attempt < max_technical:
                        technical_attempt += 1
                        print(
                            f"Local navigation recovery {technical_attempt}/{max_technical}: "
                            f"{checkpoint_code}; DOM yeniden taranıyor."
                        )
                        page.wait_for_timeout(700)
                        # THE SITE'S CV READER HANGS after its own error: the
                        # "Uploading your Resume" window never ends and has no
                        # way on (Turner, SuccessFactors, 2026-12-27).
                        try:
                            if page.get_by_text(re.compile(
                                    r"please wait while we upload|uploading your (?:resume|cv)", re.I)).first.is_visible():
                                print("[RELOAD] CV yükleme penceresi takıldı; sayfa yenileniyor")
                                page.reload(wait_until="domcontentloaded", timeout=30_000)
                                page.wait_for_timeout(4_000)
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "navigation_recovery.stuck_upload")
                        continue

                    ai_recoverable_codes = {
                        # Field/semantic blockers.
                        "field_unrecoverable",
                        "semantic_field_unknown",
                        # A blocked false legal claim is a policy veto, not a DOM
                        # timing issue: the per-field answer memo holds the same
                        # rejected answer, so a blind deterministic re-run hits the
                        # identical wall every time. Give AI recovery one immediate
                        # try instead of burning two blind retries first.
                        "false_legal_claim",
                        "required_fields_remaining",
                        "hard_required_fields_remaining",
                        "validation_error",
                        "ai_preflight_blocked",
                        # Navigation / custom-component blockers.
                        "action_not_found",
                        "siemens_apply_not_found",
                        "siemens_required_fields",
                        "siemens_action_not_found",
                        "siemens_resume_input_missing",
                        "siemens_continue_missing",
                        "join_apply_not_found",
                        "linkedin_external_control_not_found",
                        "linkedin_external_redirect_not_resolved",
                        "account_gate_unknown",
                        "account_create_action_not_found",
                    }
                    if (
                        checkpoint_code in ai_recoverable_codes
                        and not skip_blind_retries
                        and getattr(exc, "recoverable", True)
                        and self._ai_recover(
                            page,
                            adapter,
                            job,
                            job_id,
                            trigger=checkpoint_code,
                            status="MANUAL_CHECKPOINT",
                            message=str(exc),
                            # FormEngine has already exhausted its own deterministic
                            # per-field recovery.  Mark the outer deterministic budget
                            # exhausted so RecoveryCoordinator does not reject the call.
                            attempts=max(max_technical, technical_attempt),
                            exception_name=type(exc).__name__,
                        )
                    ):
                        print(f"[AI] {checkpoint_code} recovery verified; deterministic adapter yeniden analiz ediliyor.")
                        technical_attempt = 0
                        continue

                    # Unknown future recoverable checkpoints should not become
                    # automatic job skips merely because their code is absent from a
                    # static list. Security/auth verification stays human-only; other
                    # recoverable DOM/account failures get bounded retry + AI first.
                    manual_only_codes = set(SECURITY_CHECKPOINT_CODES) | {
                        "fixed_password_not_configured",
                    }
                    if (
                        getattr(exc, "recoverable", True)
                        and not skip_blind_retries
                        and checkpoint_code not in manual_only_codes
                        and checkpoint_code not in ai_recoverable_codes
                    ):
                        if technical_attempt < max_technical:
                            technical_attempt += 1
                            print(
                                f"Local generic recovery {technical_attempt}/{max_technical}: "
                                f"{checkpoint_code}; aynı ilan yeniden analiz ediliyor."
                            )
                            page.wait_for_timeout(500)
                            continue
                        if self._ai_recover(
                            page, adapter, job, job_id,
                            trigger=checkpoint_code,
                            status="MANUAL_CHECKPOINT",
                            message=str(exc),
                            attempts=max_technical,
                            exception_name=type(exc).__name__,
                        ):
                            print(f"[AI] {checkpoint_code} generic recovery verified; aynı ilan devam ediyor.")
                            technical_attempt = 0
                            continue

                    capture = self.debug.capture(
                        page,
                        job=job,
                        stage=f"manual_{checkpoint_code}",
                        error=exc,
                        extra={"attempt": manual_attempt, "technical_attempt": technical_attempt},
                    )
                    self.tracking_db.set_status(job_id, "LOCAL_MANUAL_REQUIRED", str(exc))
                    print(f"Manuel müdahale gerekiyor: {exc}")
                    print(f"Debug: {capture}")
                    # Human-assist mode is sticky. CAPTCHA/MFA/security stays
                    # on THIS tab until the live challenge clears or the user
                    # explicitly types :skip. Other manual fields retain their
                    # bounded re-analysis loop below.
                    # A CAPTCHA IS THE OPERATOR'S CALL: wait on it, or move on.
                    # captcha_policy="skip" leaves the job LOCAL_MANUAL_REQUIRED
                    # (a later run, or the operator, can finish it) and keeps
                    # the queue moving. A mailed code is not a CAPTCHA: the
                    # engine reads it itself, so it is still waited for.
                    captcha_policy = str(self.local_cfg.get("captcha_policy", "wait")).casefold()
                    # THE FORM BEFORE THE CHALLENGE. Adecco's board loaded its
                    # details form after the CV upload; the fill had already run
                    # on the half-gone page (filled=0) and the person was handed
                    # a CAPTCHA over an empty form. One more pass first.
                    if (
                        checkpoint_code in SECURITY_CHECKPOINT_CODES
                        and checkpoint_code not in EMAIL_VERIFICATION_CODES
                        and not getattr(self, "_captcha_prefilled", False)
                    ):
                        self._captcha_prefilled = True
                        try:
                            filled_now = int(adapter.form.fill_visible_form() or 0)
                            if filled_now:
                                print(f"[SECURITY-HOLD] CAPTCHA öncesi form tamamlandı: {filled_now} alan")
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "captcha_prefill")
                    # THE PERSON IS AT THE SCREEN (R pressed): a CAPTCHA met
                    # while the registration tabs are being done is waited
                    # for, not left for the next morning.
                    if (
                        checkpoint_code in SECURITY_CHECKPOINT_CODES
                        and checkpoint_code not in EMAIL_VERIFICATION_CODES
                        and captcha_policy == "leave_open"
                        and self._operator_ticks_captcha(page)
                    ):
                        technical_attempt = 0
                        continue
                    # "leave_open" (user, 2026-10-05: "captcha için bekleme,
                    # sayfa tamamsa tamam say bitir"): never wait on a CAPTCHA.
                    # The form is finished first, the tab is left open for the
                    # person to tick and send, the job is recorded, the queue
                    # moves on.
                    if (
                        checkpoint_code in SECURITY_CHECKPOINT_CODES
                        and checkpoint_code not in EMAIL_VERIFICATION_CODES
                        and captcha_policy == "leave_open"
                    ):
                        missing: list[str] = []
                        try:
                            adapter.form.fill_visible_form()
                        except Exception as _obs_exc:  # noqa: BLE001 - a half-filled form is still left open
                            obs.swallowed(_obs_exc, "captcha_leave_open.fill")

                        def leave_gaps() -> list[str]:
                            # THE SAME GATE AS SUBMIT. Only the DOM's required
                            # marks were asked here, so a form with unanswered
                            # questions the Submit gate would have refused was
                            # left at its CAPTCHA as "complete" (i4m.be, user
                            # 2026-10-17: "göndermeden önce de bi kontrol").
                            gaps: list[str] = []
                            for probe_name in ("hard_required_dom_issues", "application_coverage_issues"):
                                try:
                                    gaps += [str(x) for x in (getattr(adapter.form, probe_name)() or [])]
                                except Exception as _obs_exc:  # noqa: BLE001
                                    obs.swallowed(_obs_exc, f"captcha_leave_open.{probe_name}")
                            # The CAPTCHA itself is the person's step, not a gap --
                            # nor is a box about it: AgileGrid's robot-check stop
                            # page asks for "feedback ... relating to this captcha
                            # page" and was filed INCOMPLETE (2026-12-21).
                            return list(dict.fromkeys(
                                g for g in gaps if g.strip()
                                and not re.search(r"(?i)\b(?:re)?captcha\b|\bnot a robot\b", g)))

                        missing = leave_gaps()
                        if missing:
                            # One page-agent pass on what is left (it never
                            # presses send), then the deterministic fill again.
                            print(f"[SECURITY-HOLD] CAPTCHA öncesi kontrol: eksik {', '.join(missing[:6])}; AI sayfa ajanı deneniyor")
                            try:
                                self._ai_recover(
                                    page, adapter, job, job_id,
                                    trigger="required_fields_remaining",
                                    status="CAPTCHA_HOLD",
                                    message="CAPTCHA'dan önce cevaplanmamış alanlar: " + ", ".join(missing[:8]),
                                    attempts=2,
                                )
                                adapter.form.fill_visible_form()
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "captcha_leave_open.audit")
                            missing = leave_gaps()
                        # A closed tab reports no gap: a half-filled form was
                        # filed as "form tamam" (2026-12-25).
                        if page.is_closed():
                            missing = ["sekme kapandı, form okunamadı"]
                        status = "CAPTCHA_PENDING" if not missing else "LOCAL_MANUAL_REQUIRED"
                        note = "form tamam; CAPTCHA + gönder sende" if not missing else (
                            "eksik: " + ", ".join(missing[:6]))
                        # A bot check in front of the whole site has no form
                        # behind it yet: moovijob was filed "form tamam" with
                        # nothing filled (2026-12-26). R carries the job on.
                        if not missing and _behind_bot_check(page):
                            note = "site bot kontrolünde, form henüz doldurulmadı; kutuyu tikle, sonra R"
                        # A CAPTCHA ON THE REGISTRATION PAGE IS NOT THE
                        # APPLICATION (user, 2026-10-19: SuccessFactors). The
                        # person's tick only creates the account; the form
                        # behind it was never filled. The tab is watched and
                        # the job is run again once the account exists.
                        account_page = False
                        if not missing:
                            try:
                                # A password box or a sign-up URL is the account page too:
                                # DHL Avature /Register and key.work /profile/register
                                # were left as plain CAPTCHA_PENDING and never resumed.
                                account_page = bool(adapter.account_flow._registration_form_visible()) or bool(
                                    page.locator("input[type=password]:visible").count()
                                ) or bool(re.search(r"(?i)/(?:register|registration|sign-?up|create-?account)\b", str(page.url or "")))
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "captcha_leave_open.account_page")
                        # ONLY THE E-MAIL IS TYPED: the sign-in step in front of
                        # the form was filed "form tamam" in 19 s (2026-12-26).
                        email_step = bool(not missing and email_step_held and not account_page)
                        account_page = account_page or email_step
                        if account_page:
                            # The note key stays (R finds these jobs by it); the
                            # instruction says what the page wants: a sign-in
                            # whose e-mail+password are typed is not "open the account".
                            try:
                                signing_in = not adapter.account_flow._registration_form_visible()
                            except Exception:  # noqa: BLE001
                                signing_in = False
                            note = (f"{ACCOUNT_CAPTCHA_NOTE}; giriş formu dolu: CAPTCHA'yı tikle + Sign In, başvuruyu program doldurur"
                                    if signing_in else
                                    f"{ACCOUNT_CAPTCHA_NOTE}; CAPTCHA'yı çöz + hesabı aç, başvuruyu program doldurur")
                            if email_step:
                                note = f"{ACCOUNT_CAPTCHA_NOTE}; yalnız e-posta yazıldı, form henüz boş: Continue + CAPTCHA sende, sonra R"
                            try:
                                flow = adapter.account_flow
                                # A sign-in left for the tick keeps what the
                                # registry knows ("created" is not demoted).
                                if not flow.registry.has_account(str(page.url)):
                                    flow.registry.record(str(page.url), str(flow._credentials().get("email") or ""), "captcha_pending")
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "captcha_leave_open.registry")
                        self.tracking_db.set_status(job_id, status, note)
                        self._keep_job_tab_open = True
                        if not missing:
                            from ..browser import move_to_captcha_window
                            moved = move_to_captcha_window(page)
                            print(f"[SECURITY-HOLD] CAPTCHA sekmesi ayrı pencereye: {moved}")
                        if self.unattended is not None and not missing:
                            oldest = self.unattended.keep_captcha_tab(job_id, str(page.url), page, account=account_page)
                            if oldest is not None:
                                try:
                                    oldest.close()
                                except Exception as _obs_exc:  # noqa: BLE001
                                    obs.swallowed(_obs_exc, "unattended.captcha_cap")
                        play_soft_alert()
                        print(f"[SECURITY-HOLD] CAPTCHA beklenmiyor: {note}; sekme açık bırakıldı, sıradakine geçiliyor.")
                        obs.event("job.captcha_left_open", complete=not missing, url=str(page.url)[:200])
                        return False
                    if (
                        checkpoint_code in SECURITY_CHECKPOINT_CODES
                        and checkpoint_code not in EMAIL_VERIFICATION_CODES
                        and captcha_policy == "skip"
                    ):
                        # NOT THE SAME SECOND IT IS SEEN. The operator may be at
                        # the screen: the alert sounds and the challenge gets a
                        # short window; solved, the same job carries on, and
                        # only an untouched challenge moves the queue on.
                        wait_s = int(self.local_cfg.get("captcha_wait_seconds", 120) or 0)
                        if wait_s > 0:
                            from .local_engine.dom_utils import _captcha_solution_present

                            play_soft_alert()
                            print(
                                f"[SECURITY-HOLD] CAPTCHA: {wait_s} sn çözmen bekleniyor; "
                                "çözülürse aynı ilana devam, çözülmezse ilan atlanır."
                            )
                            deadline = time.monotonic() + wait_s
                            solved = False
                            while time.monotonic() < deadline:
                                try:
                                    page.wait_for_timeout(2_000)
                                    if _captcha_solution_present(page) or not has_security_challenge(page):
                                        solved = True
                                        break
                                except Exception as _obs_exc:  # noqa: BLE001 - a closed tab ends the wait
                                    obs.swallowed(_obs_exc, "captcha_wait")
                                    break
                            if solved:
                                print("[SECURITY-HOLD] CAPTCHA çözüldü; aynı ilan devam ediyor.")
                                obs.event("job.captcha_solved_in_window", url=str(page.url)[:200])
                                technical_attempt = 0
                                continue
                        # THE FORM IS STILL LOOKED AT. The operator reviews the
                        # filled form of a skipped CAPTCHA job like any other.
                        try:
                            shot = Path("data/captcha_review") / f"{time.strftime('%Y%m%d_%H%M%S')}_{job_id}.png"
                            shot.parent.mkdir(parents=True, exist_ok=True)
                            page.screenshot(path=str(shot), full_page=True, timeout=15_000)
                            print(f"[SECURITY-HOLD] form görüntüsü: {shot}")
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "captcha_review_shot")
                        obs.event("job.captcha_skipped", code=checkpoint_code, url=str(page.url)[:200])
                        print("[SECURITY-HOLD] CAPTCHA: captcha_policy=skip; ilan bırakıldı, sıradakine geçiliyor.")
                        return False
                    play_soft_alert()
                    if checkpoint_code in SECURITY_CHECKPOINT_CODES:
                        # The mail may land after the blocking read gave up;
                        # keep reading while the human is asked, and open it
                        # the moment it arrives.
                        page_before = self._page_identity(page, adapter)
                        watch = None
                        if checkpoint_code in EMAIL_VERIFICATION_CODES and mailbox_rounds <= 3:
                            try:
                                watch = adapter.account_flow.start_verification_watch()
                            except Exception as _obs_exc:  # noqa: BLE001
                                obs.swallowed(_obs_exc, "_run_one.verification_watch")
                        try:
                          if self._nobody_watching():
                            # MODE 3 HAS NOBODY TO PRESS ENTER. The console
                            # hold below clamps to >=300 s and re-arms forever:
                            # an unresolved e-mail link sat 196 s on the prompt
                            # until the job budget cut it. Read the mailbox and
                            # the page for a bounded time, then leave the job.
                            limit = float(self.local_cfg.get("manual_security_wait_seconds", 150) or 150)
                            deadline = time.monotonic() + min(limit, 300.0)
                            cleared = False
                            obs.event("apply.verification_hold", seconds=min(limit, 300.0))
                            print(f"[GÖZETİMSİZ] doğrulama {int(min(limit, 300))} sn boyunca e-postadan/sayfadan bekleniyor; insan beklenmiyor.")
                            while time.monotonic() < deadline:
                                self._check_hot_skip()
                                if watch is not None and watch.poll():
                                    cleared = True
                                    break
                                try:
                                    if not has_security_challenge(page):
                                        cleared = True
                                        break
                                    # THE CODE WAS TAKEN; A NOTICE STANDS OVER IT.
                                    # ADP: after the mailed code an "Employer
                                    # Privacy Policy" (Disagree / Agree) opened;
                                    # the code text behind it kept the challenge
                                    # "on" for the whole 150 s.
                                    try:
                                        from .local_engine.ats.flow.action import _close_notice_modal
                                        if _close_notice_modal(adapter):
                                            cleared = True
                                            break
                                    except Exception as _obs_exc:  # noqa: BLE001
                                        obs.swallowed(_obs_exc, "unattended.security_wait.notice")
                                    page.wait_for_timeout(3000)
                                except Exception as _obs_exc:  # noqa: BLE001
                                    obs.swallowed(_obs_exc, "unattended.security_wait")
                                    break
                          else:
                            # The console belongs to this prompt: the pause
                            # poll drained ENTER/:skip here as well.
                            with self._console_prompt():
                                cleared = wait_for_security_clearance(
                                    lambda: has_security_challenge(page),
                                    timeout_seconds=int(
                                        self.local_cfg.get("manual_security_wait_seconds", 3600)
                                    ),
                                    cancel_check=self._check_hot_skip,
                                    auto_clear=watch.poll if watch is not None else None,
                                )
                        finally:
                            if watch is not None:
                                watch.stop()
                        if not cleared:
                            return False
                        if self._manual_page_advanced(page, adapter, page_before):
                            carried_receipts.clear()
                            carried_submission_attempted = carried_submission_attempted or carried_form_started
                            self._announce_manual_advance(page, checkpoint_code)
                        technical_attempt = 0
                        manual_attempt += 1
                        continue
                    if not getattr(exc, "recoverable", True):
                        # recoverable=False is the raising code saying that
                        # trying again cannot help. A German tenant's residence
                        # list holds 246 countries and no Türkiye; waiting
                        # twenty seconds and re-reading it produces the same
                        # 246. Security challenges are the case where a human
                        # really does clear it in the browser, and they were
                        # handled above.
                        #
                        # A manual takeover is the other one, and it is not a
                        # retry: the operator stopped the run, changed the page
                        # and handed it back. That is new evidence, and it
                        # cannot loop on its own because it costs a keypress.
                        if manual_rescue:
                            print(
                                "[MANUAL-ASSIST] engel elle giderildi; ilan "
                                "bırakılmıyor, sayfa yeniden analiz ediliyor."
                            )
                            continue
                        # A RETRY CANNOT CLEAR THIS; A PERSON STILL CAN.
                        # The job used to be dropped right here, so the form
                        # the operator could have finished in ten seconds was
                        # never shown to anybody. Hand it over first, and
                        # abandon only when nobody takes it.
                        unrecoverable_prompts += 1
                        hand_over = (
                            unrecoverable_prompts <= max_unrecoverable_prompts
                            and not self._nobody_watching()
                        )
                        wait_seconds = max(
                            10,
                            min(120, int(self.local_cfg.get(
                                "manual_auto_recheck_seconds", 20,
                            ))),
                        )
                        page_before = self._page_identity(page, adapter)
                        raw = None
                        if hand_over:
                            with self._console_prompt():
                                raw = timed_console_input(
                                    "Motor bu engeli kendi asamiyor. Tarayicida "
                                    "duzelt: ENTER=yeniden analiz, :skip=ilani atla "
                                    f"({wait_seconds}s sessizlik = ilan birakilir): ",
                                    wait_seconds,
                                    cancel_check=self._check_hot_skip,
                                )
                        if raw is not None and raw.strip().casefold() == ":skip":
                            print("[MANUAL-ASSIST] explicit :skip received; current job skipped.")
                            return False
                        advanced = (
                            self._manual_page_advanced(page, adapter, page_before)
                            if hand_over else False
                        )
                        if hand_over and (raw is not None or advanced):
                            if advanced:
                                carried_receipts.clear()
                                carried_submission_attempted = (
                                    carried_submission_attempted or carried_form_started
                                )
                                self._announce_manual_advance(page, checkpoint_code)
                            print(
                                "[MANUAL-ASSIST] insan devraldi; ayni ilan "
                                "yeniden analiz ediliyor."
                            )
                            technical_attempt = 0
                            manual_attempt += 1
                            continue
                        obs.event(
                            "job.unrecoverable_checkpoint",
                            level="WARNING",
                            code=checkpoint_code,
                            message=str(exc)[:300],
                        )
                        print(
                            "[MANUAL-ASSIST] bu engel yeniden denemeyle "
                            "asilamadi ve kimse devralmadi; ilan burada "
                            "birakiliyor."
                        )
                        return False
                    try:
                        manual_before_fields = list(adapter.form.extract_fields())
                    except Exception:
                        manual_before_fields = []
                    # THE PROMPT IS A TAKEOVER TOO. What the operator fixes in
                    # these seconds was only learned, never locked: on a live
                    # extensis form the salary typed here (70000-85000) became
                    # the "before" of the next P pause and the re-analysis
                    # rewrote the engine's 28000 over it. Same lock as a pause.
                    self._arm_human_probe(page)
                    try:
                        manual_snapshot = {
                            adapter.form._operation_key(f): str(getattr(f, "value", "") or "").strip()
                            for f in manual_before_fields
                        }
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_run_one.manual_snapshot")
                        manual_snapshot = None
                    page_before = self._page_identity(page, adapter)
                    recheck_seconds = max(10, min(60, int(self.local_cfg.get("manual_auto_recheck_seconds", 20))))
                    if self._nobody_watching():
                        # Nobody is at the console: a short settle, then the
                        # bounded re-analysis rounds below decide.
                        page.wait_for_timeout(2_000)
                        raw = None
                    else:
                        with self._console_prompt():
                            raw = timed_console_input(
                                "Tarayıcıda düzelt. ENTER=hemen yeniden analiz, :skip=bu ilanı atla "
                                f"({recheck_seconds}s sonra otomatik yeniden analiz): ",
                                recheck_seconds,
                                cancel_check=self._check_hot_skip,
                            )
                    if raw is not None and raw.strip().casefold() == ":skip":
                        print("[MANUAL-ASSIST] explicit :skip received; current job skipped.")
                        return False
                    advanced = self._manual_page_advanced(page, adapter, page_before)
                    if raw is not None or advanced:
                        stuck_key, stuck_repeats = None, 0
                    if not advanced and manual_snapshot is not None and self._human_activity(page) != 0:
                        # A person worked on this page: the next adapter locks
                        # what they left (_adopt_pause_state), exactly as after P.
                        self._pause_snapshot = manual_snapshot
                        self._operator_lock_pending = True
                    if advanced:
                        # Answers belonged to the page that is gone; a same-
                        # named question on the new step is a new question.
                        carried_receipts.clear()
                        self._operator_locks = {}
                        carried_submission_attempted = carried_submission_attempted or carried_form_started
                        manual_before_fields = []
                        idle_manual_rounds = 0
                        idle_manual_signature = ""
                        self._announce_manual_advance(page, checkpoint_code)
                    if raw is None and not advanced:
                        signature = self._manual_state_signature(
                            checkpoint_code, str(exc), adapter
                        )
                        if signature and signature == idle_manual_signature:
                            idle_manual_rounds += 1
                        else:
                            idle_manual_rounds = 1
                            idle_manual_signature = signature
                        # A PAUSE IS THE OPERATOR AT WORK. After P / resume the run
                        # left the job on the very next quiet round ("1 tur boyunca
                        # ne sayfa ne de kullanıcı değişti"); the person who just
                        # paused it was looking at it. A new pause starts the count over.
                        if self._manual_pause.generation != job_pause_generation:
                            job_pause_generation = self._manual_pause.generation
                            idle_manual_rounds = 0
                        if idle_manual_rounds >= max_idle_manual_rounds:
                            reason = (
                                f"{exc} — sayfa {idle_manual_rounds} turdur "
                                "değişmedi ve kimse müdahale etmedi"
                            )
                            self.tracking_db.set_status(
                                job_id, "LOCAL_MANUAL_REQUIRED", reason
                            )
                            obs.event(
                                "job.manual_loop_abandoned",
                                level="WARNING",
                                code=checkpoint_code,
                                rounds=idle_manual_rounds,
                                message=str(exc)[:300],
                            )
                            print(
                                f"[MANUAL-ASSIST] {idle_manual_rounds} tur boyunca "
                                "ne sayfa ne de kullanıcı değişti; bu ilan burada "
                                "bırakılıyor (durum kaydedildi)."
                            )
                            return False
                        print(
                            "[MANUAL-ASSIST] timeout => SKIP DEĞİL; aynı ilan canlı "
                            f"DOM ile yeniden analiz ediliyor ({idle_manual_rounds}/"
                            f"{max_idle_manual_rounds})."
                        )
                    elif raw is not None:
                        print("[MANUAL-ASSIST] user requested re-analysis; same job continues.")
                        manual_attempt += 1
                        idle_manual_rounds = 0
                        idle_manual_signature = ""
                    if manual_before_fields:
                        self._record_manual_form_corrections(
                            adapter, manual_before_fields, job, str(job_id), page
                        )
                    technical_attempt = 0
                    continue

                except SkipCurrentJob as exc:
                    if isinstance(exc, ApplicationTimeout):
                        status = "LOCAL_TIMEOUT"
                    elif isinstance(exc, LocationBlocked):
                        status = LOCATION_BLOCK_STATUS
                    else:
                        status = "LOCAL_SKIPPED"
                    memory_db.set_job_status(job_id, status, str(exc))
                    self.tracking_db.set_status(job_id, status, str(exc))
                    print(f"Local ilan atlandı: {exc}")
                    self._abort_external_page(page)
                    return False

                except Exception as exc:  # noqa: BLE001
                    message = str(exc).casefold()
                    closed = False
                    try:
                        closed = page.is_closed()
                    except Exception:
                        closed = True
                    if closed or "target page, context or browser has been closed" in message or "targetclosederror" in message:
                        self.tracking_db.set_status(
                            job_id,
                            "LOCAL_SKIPPED",
                            "application tab/browser was closed",
                        )
                        memory_db.set_job_status(
                            job_id,
                            "LOCAL_SKIPPED",
                            "application tab/browser was closed",
                        )
                        print("Local ilan atlandı: başvuru sekmesi/tarayıcı kapatıldı.")
                        return False

                    if technical_attempt < max_technical:
                        technical_attempt += 1
                        try:
                            capture = self.debug.capture(
                                page,
                                job=job,
                                stage="technical_exception_retry",
                                error=exc,
                                extra={
                                    "technical_attempt": technical_attempt,
                                    "max_technical": max_technical,
                                },
                            )
                            print(
                                f"Local hata recovery {technical_attempt}/{max_technical}: "
                                f"{type(exc).__name__}: {exc}. Debug: {capture}"
                            )
                        except Exception:
                            print(
                                f"Local hata recovery {technical_attempt}/{max_technical}: "
                                f"{type(exc).__name__}: {exc}"
                            )
                        # Do not reload and destroy already-entered form data.
                        # Rebuild the adapter against the current live DOM first.
                        page.wait_for_timeout(800)
                        continue

                    if self._ai_recover(
                        page,
                        adapter,
                        job,
                        job_id,
                        trigger="adapter_exception",
                        status="EXCEPTION",
                        message=f"{type(exc).__name__}: {exc}",
                        attempts=technical_attempt,
                        exception_name=type(exc).__name__,
                    ):
                        technical_attempt = 0
                        continue
                    raise

            return False
        except (HotSkip, KeyboardInterrupt) as exc:
            self._hot_skip_event.set()
            skip_reason = "user hot-skip (Ctrl+C)"
            if isinstance(exc, RegistrationPassRequested):
                self._r_interrupted = job_id
                skip_reason = "R basıldı; CAPTCHA turundan sonra yeniden doldurulacak"
            elif getattr(exc, "kind", ""):
                # An unattended verdict (LOOP/TIMEOUT/HUNG): keep the evidence.
                skip_reason = str(exc)
                try:
                    if not page.is_closed():
                        self._last_capture_path = str(self.debug.capture(
                            page, job=job, stage=f"unattended_{exc.kind.lower()}", error=exc,
                            extra={"job_id": job_id, "url": page.url},
                        ))
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "unattended.capture")
            try:
                memory_db.set_job_status(job_id, "LOCAL_SKIPPED", skip_reason)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_run_one")
            try:
                self.tracking_db.set_status(job_id, "LOCAL_SKIPPED", skip_reason)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_run_one")
            if supplied_page:
                # Mode 2 owns a fixed snapshot of user-opened tabs. Ctrl+C is
                # a cursor movement, not a destructive close operation.
                print("\n[HOT-SKIP] Ctrl+C — bu ilan atlandı; sekme açık bırakıldı ve sıradaki root sekmeye geçiliyor.")
            else:
                self._abort_external_page(page)
                print(f"\n[HOT-SKIP] {skip_reason} — external sekme kapatıldı, LinkedIn'e dönüldü; sıradaki ilana geçiliyor.")
            return False
        except SkipCurrentJob as exc:
            skip_status = LOCATION_BLOCK_STATUS if isinstance(exc, LocationBlocked) else "LOCAL_SKIPPED"
            try:
                memory_db.set_job_status(job_id, skip_status, str(exc))
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_run_one")
            self.tracking_db.set_status(job_id, skip_status, str(exc))
            # The person's own tab (R pass, mode 2) is never closed under them.
            if not supplied_page:
                self._abort_external_page(page)
            print(f"\n[HOT-SKIP] {exc} — external sekme kapatıldı, LinkedIn'e dönüldü; sıradaki ilana geçiliyor.")
            return False
        except Exception as exc:  # noqa: BLE001
            # Capture while the page is still open. Capturing only in the outer
            # batch loop is too late because this method's finally closes the
            # page before the exception reaches process_pending().
            try:
                self._last_capture_path = str(
                    self.debug.capture(
                        page,
                        job=job,
                        stage="local_unhandled_error",
                        error=exc,
                        extra={
                            "job_id": job_id,
                            "ats": job.ats_name,
                            "url": page.url if not page.is_closed() else final_url,
                        },
                    )
                )
            except Exception:
                self._last_capture_path = ""
            raise
        finally:
            # Manuel sekme modunda sekmenin sahibi çağıran taraftır: burada
            # kapatmak, sonucu raporlamadan önce sayfayı yok ederdi. Aynı
            # nedenle LinkedIn'e dönüş de yapılmaz; LinkedIn taraması o modda
            # zaten çalışmıyor.
            if not supplied_page:
                # A CAPTCHA job left for the person keeps its tab.
                if not getattr(self, "_keep_job_tab_open", False):
                    try:
                        if not page.is_closed():
                            page.close()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_run_one")
                self._keep_job_tab_open = False
                self._return_to_linkedin_search()
            self._restore_hot_skip_handler(hot_skip_previous)

    def _get_memory_db(self, app_config: AppConfig) -> LocalMemoryDatabase:
        if self._memory_db is None:
            self._memory_db = LocalMemoryDatabase(app_config.path("database"))
        return self._memory_db

    def _build_runtime(self) -> tuple[AppConfig, ProfileStore]:
        # One CV policy: every country / ATS receives the same normal resume.
        # The old International/no-photo branching is intentionally disabled.
        cv_name = str(((self.config.get("linkedin") or {}).get("resumes") or {}).get("default_filename")
                      or "CV.pdf")
        resume = self._find_resume(cv_name)
        if resume is None:
            raise FileNotFoundError(
                f"Local ATS fallback için CV bulunamadı: {cv_name}. setup.bat ile ekle ya da "
                "dosyayı proje köküne, assets klasörüne veya Desktop'a koy."
            )

        cover_text = self.runtime_dir / "Cover_Letter_General.txt"
        if not cover_text.exists():
            cover_text.write_text(_general_letter(), encoding="utf-8")

        raw: dict[str, Any] = {
            "browser": {},
            "runtime": {
                "answer_timeout_seconds": int(self.local_cfg.get("answer_timeout_seconds", 120)),
                "inactivity_timeout_seconds": int(self.local_cfg.get("inactivity_timeout_seconds", 120)),
                "action_timeout_ms": min(int(self.local_cfg.get("action_timeout_ms", 12_000)), 8_000),
                "navigation_timeout_ms": int(self.local_cfg.get("navigation_timeout_ms", 15_000)),
                "max_jobs_per_run": int(self.local_cfg.get("max_jobs_per_run", 50)),
                "max_result_pages": 1,
                "max_steps_per_application": int(self.local_cfg.get("max_steps_per_application", 30)),
                "deep_action_scroll_passes": min(int(self.local_cfg.get("deep_action_scroll_passes", 14)), 6),
                "deep_action_scroll_pause_ms": min(int(self.local_cfg.get("deep_action_scroll_pause_ms", 400)), 180),
                "manual_resume_attempts": int(self.local_cfg.get("manual_resume_attempts", 3)),
                "post_submit_confirmation_seconds": int(self.local_cfg.get("post_submit_confirmation_seconds", 24)),
                "auto_create_mandatory_accounts": bool(self.local_cfg.get("auto_create_mandatory_accounts", True)),
                "require_fixed_account_password": bool(self.local_cfg.get("require_fixed_account_password", True)),
                "account_verification_mode": str(self.local_cfg.get("account_verification_mode", "manual_continue")),
                "technical_retry_attempts": int(self.local_cfg.get("technical_retry_attempts", 2)),
                "auto_submit_supported_sites": bool(self.local_cfg.get("auto_submit_known_ats", True)),
                "auto_submit_unknown_sites": bool(self.local_cfg.get("auto_submit_unknown_sites", False)),
                "review_before_submit": bool(self.local_cfg.get("review_before_submit", False)),
                "review_timeout_seconds": int(self.local_cfg.get("review_timeout_seconds", 1800)),
                "auto_accept_required_consents": True,
                "close_external_tab_after_job": True,
                "linkedin_discovery_timeout_ms": 15_000,
            },
            "files": {
                # Keep both legacy config keys pointed at the SAME file so old
                # consumers cannot accidentally select an International CV.
                "photo_resume": str(resume),
                "international_resume": str(resume),
                "cover_letter_text": str(cover_text),
                "cover_letter_file": str(self.runtime_dir / "Cover_Letter_General.pdf"),
            },
            "resume_rules": {
                "no_photo_countries": [],
            },
            "cover_letters": {
                "search_paths": [
                    str(self.project_root / "assets" / "cover_letters"),
                    str(Path.home() / "Desktop"),
                    str(Path.home() / "OneDrive" / "Desktop"),
                    *[str(x) for x in self.local_cfg.get("cover_letter_search_paths", [])],
                ],
                "files": dict(self.local_cfg.get("cover_letter_files", {})),
                "fallback_category": str(self.local_cfg.get("cover_letter_fallback_category") or "systems_infrastructure"),
            },
            "salary_policy": dict(self.config.get("salary_policy", {})),
            "paths": {
                "profile": str(self.runtime_dir / "profile.json"),
                "secrets": str(self.runtime_dir / "secrets.json"),
                "database": str(self.project_root / "data" / "external_local_memory.db"),
                "debug": str(self.project_root / "data" / "external_debug" / "local"),
                "logs": str(self.project_root / "data" / "external_logs" / "local"),
                "browser_profile": str(self.project_root / "data" / "browser_profile"),
                "credential_vault": str(self.project_root / "data" / "external_runtime" / "credential_vault.json"),
            },
        }
        app_config = AppConfig(project_root=self.project_root, raw=raw)
        app_config.validate()

        profile_data = self._profile_data()
        (self.runtime_dir / "profile.json").write_text(
            json.dumps(profile_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return app_config, ProfileStore(config=app_config, data=profile_data, secrets={})

    def _find_resume(self, filename: str) -> Path | None:
        configured = self.local_cfg.get("resume_search_paths", [])
        candidates: list[Path] = [
            self.project_root / filename,
            self.project_root / "assets" / filename,
            Path.home() / "Desktop" / filename,
            Path.home() / "OneDrive" / "Desktop" / filename,
        ]
        if isinstance(configured, list):
            candidates.extend(Path(str(folder)).expanduser() / filename for folder in configured)
        for path in candidates:
            try:
                resolved = path.resolve()
            except Exception:
                resolved = path
            if resolved.exists() and resolved.is_file():
                return resolved
        return None

    @staticmethod
    def _sanitize_employment_profile(data: dict[str, Any]) -> dict[str, Any]:
        """Align CURRENT employment shortcuts with dated work history.

        Historical companies remain available as career evidence, but when no
        work row is explicitly ``is_current`` stale current-company/title keys
        are removed. This prevents a former employer from being submitted as a
        present employer.
        """
        import copy
        clean = copy.deepcopy(data)
        personal = dict(clean.get("personal") or {})
        rows = [row for row in list(clean.get("work_experience") or []) if isinstance(row, dict)]
        current = next((row for row in rows if bool(row.get("is_current"))), None)
        if current is None:
            for key in ("current_company", "current_employer", "current_position_title", "current_job_title"):
                personal.pop(key, None)
            personal["currently_employed"] = False
        else:
            company = str(current.get("company") or "").strip()
            title = str(current.get("job_title") or current.get("title") or "").strip()
            if company:
                personal["current_company"] = company
                personal["current_employer"] = company
            if title:
                personal["current_position_title"] = title
            personal["currently_employed"] = True
        history_locations: list[str] = []
        for row in [*rows, *[x for x in list(clean.get("education") or []) if isinstance(x, dict)]]:
            loc = str(row.get("location") or "").strip()
            if loc and loc not in history_locations:
                history_locations.append(loc)
        if history_locations:
            personal["history_locations"] = " | ".join(history_locations[:16])
        clean["personal"] = personal
        return clean

    @classmethod
    def _profile_data(cls) -> dict[str, Any]:
        """Load one canonical External applicant profile.

        Older builds duplicated the same profile both in ``profile.json`` and
        in this function.  That caused every job start to silently recreate old
        values even after the user updated the profile. The profile file is
        the only source of truth.
        """
        canonical = applicant.profile_path()
        try:
            data = json.loads(canonical.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("personal"), dict):
                return cls._sanitize_employment_profile(data)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_profile_data")
        # NO PROFILE, NO APPLICATION. This used to fall back to a record written
        # in the code: a broken file would have sent another person's details.
        raise RuntimeError(
            f"{applicant.profile_path()} yok ya da okunamıyor. setup.bat ile bilgilerini gir."
        )
