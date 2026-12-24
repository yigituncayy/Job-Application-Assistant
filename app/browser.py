from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, BrowserContext, Playwright
from . import obs


FOCUS_TRACKER = r"""
(() => {
    const mark = () => { window.__yaaLastFocus = Date.now(); };
    if (!window.__yaaFocusTrackerInstalled) {
        window.__yaaFocusTrackerInstalled = true;
        window.__yaaLastFocus = Date.now();
        window.addEventListener('focus', mark, true);
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') mark();
        }, true);
        document.addEventListener('pointerdown', mark, true);
        document.addEventListener('keydown', mark, true);
    }
})();
"""


@dataclass(slots=True)
class BrowserSession:
    """The Brave process and Playwright CDP connection owned by this run."""

    browser: Browser
    context: BrowserContext
    process: subprocess.Popen[Any] | None
    endpoint: str
    launched_by_us: bool

    def close(self) -> None:
        # We launched this dedicated Brave profile, so closing the CDP browser is
        # expected when the user finishes the run. If Brave was already listening
        # on the configured port, only disconnect from it.
        try:
            if self.launched_by_us:
                self.browser.close()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "close")

        if self.launched_by_us and self.process is not None:
            try:
                self.process.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    self.process.terminate()
                    self.process.wait(timeout=3)
                except Exception:  # noqa: BLE001
                    try:
                        self.process.kill()
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "close")


def _brave_candidates() -> list[Path]:
    roots = [
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("LOCALAPPDATA"),
    ]
    candidates: list[Path] = []
    for root in roots:
        if root:
            candidates.append(
                Path(root) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"
            )
    return candidates


def _find_brave(configured_path: str | None) -> Path:
    candidates = [Path(configured_path)] if configured_path else _brave_candidates()
    for path in candidates:
        if path and path.exists():
            return path
    raise FileNotFoundError(
        "Brave bulunamadı. config.json içindeki browser.executable_path alanına "
        "brave.exe yolunu yaz."
    )


#: A mailto:/tel:/app link opens Brave's "Open Pick an app?" system dialog,
#: which no script can answer (akra.de, approach-cyber). Every click on such a
#: link -- trusted, el.click() or AI executor -- is stopped here and recorded;
#: the engine reads window.__eaaBlockedProtocol and skips the job as e-mail-only.
EXTERNAL_PROTOCOL_GUARD = r"""
(() => {
  if (window.__eaaProtocolGuard) return;
  window.__eaaProtocolGuard = true;
  const allowed = /^(https?|javascript|about|blob|data):/i;
  const foreign = href => {
    const h = String(href || '').trim();
    const m = h.match(/^([a-z][a-z0-9+.-]*):/i);
    return Boolean(m) && !allowed.test(h);
  };
  document.addEventListener('click', ev => {
    const a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
    if (!a) return;
    const href = a.getAttribute('href');
    if (!foreign(href)) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    window.__eaaBlockedProtocol = String(href).slice(0, 300);
  }, true);
  const open = window.open;
  window.open = function (url, ...rest) {
    if (foreign(url)) { window.__eaaBlockedProtocol = String(url).slice(0, 300); return null; }
    return open.call(this, url, ...rest);
  };
})();
"""

def _swallow_file_chooser(chooser: Any) -> None:
    """A chooser nobody asked for is closed before Windows draws it.

    Ashby's file card opened the OS "Open" dialog on a click that was not
    wrapped in expect_file_chooser; the window stayed over the browser and
    the run stood still. While any listener is attached, Playwright intercepts
    the dialog, so an unclaimed one never appears; the engine's own uploads
    still receive theirs through expect_file_chooser.
    """
    obs.event("file.chooser_suppressed", url=str(getattr(chooser.page, "url", ""))[:200])


def _guard_file_chooser(page: Any) -> None:
    try:
        page.on("filechooser", _swallow_file_chooser)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_guard_file_chooser")


def _never_raise_window() -> None:
    """The browser never comes over what the user is doing.

    CDP's Page.bringToFront raises the whole window to the OS foreground;
    seventeen call sites used it to keep the working tab active and the
    browser jumped over a running game (2026-10-27). Playwright emulates focus
    on every page and the launch flags keep background tabs at full speed, so
    the call is a no-op for the engines.
    """
    try:
        from playwright.sync_api import Page

        if getattr(Page.bring_to_front, "__eaa_quiet__", False):
            return
        real = Page.bring_to_front

        def _quiet(self: Any) -> None:
            # Mode 4 owns the screen: the working tab really comes forward.
            if foreground_mode():
                _restore_window(self)
                return real(self)
            ensure_drawn(self)
            return None

        _quiet.__eaa_quiet__ = True  # type: ignore[attr-defined]
        Page.bring_to_front = _quiet  # type: ignore[method-assign]
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_never_raise_window")



# MODE 4 = MODE 3 IN THE FOREGROUND (user, 2026-11-25). Long mode-3 runs
# froze the browser: a covered/minimised window is still throttled by
# Windows and Chromium despite the launch flags. In mode 4 the PC is given
# to the run: tabs open in front, the working tab is raised, a minimised
# window is restored, and Windows is kept from sleeping or blanking the
# display. The env var carries the choice into the supervised child.
FOREGROUND_ENV = "EAA_FOREGROUND"


def foreground_mode() -> bool:
    return os.environ.get(FOREGROUND_ENV) == "1"


def enable_foreground_mode() -> None:
    os.environ[FOREGROUND_ENV] = "1"
    if os.name == "nt":
        try:
            import ctypes

            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x1 | 0x2)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "enable_foreground_mode")


def _restore_window(page: Any) -> None:
    """Un-minimise the browser window that holds ``page`` (mode 4)."""
    session = None
    try:
        session = page.context.new_cdp_session(page)
        info = session.send("Browser.getWindowForTarget")
        if str(dict(info.get("bounds") or {}).get("windowState")) == "minimized":
            session.send("Browser.setWindowBounds",
                         {"windowId": info["windowId"], "bounds": {"windowState": "normal"}})
            session.send("Browser.setWindowBounds",
                         {"windowId": info["windowId"], "bounds": {"windowState": "maximized"}})
    except Exception as _obs_exc:  # noqa: BLE001 - raising still works
        obs.swallowed(_obs_exc, "_restore_window")
    finally:
        if session is not None:
            try:
                session.detach()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_restore_window.detach")


def page_answers(page: Any, timeout_ms: int = 1500) -> bool:
    """Does this tab answer at all? Bounded, so a hung tab cannot hang the run.

    ``page.evaluate`` has NO timeout: a tab whose renderer is stuck (or held by
    a dialog) never answers, and the run that asked waits forever. Twice the
    recovery after a closed LinkedIn tab asked every open tab ``evaluate("1")``
    and the run stood still on "arama sayfasına dönülüyor" (2026-11-18 18:15).
    ``wait_for_function`` honours its timeout.
    """
    try:
        if page.is_closed():
            return False
        page.wait_for_function("() => true", timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001 - closed, detached, hung: not alive
        return False


def background_page(context: BrowserContext) -> Any:
    """A new tab that does not activate the browser window.

    Playwright's new_page() is CDP Target.createTarget without "background":
    Chrome activates the new tab and Windows raises the whole window over the
    user's game. The same call with background=true opens it behind.
    Mode 4 wants the tab in front: a plain new_page().
    """
    if foreground_mode():
        return context.new_page()
    try:
        anchor = context.pages[0] if context.pages else None
        if anchor is not None:
            session = context.new_cdp_session(anchor)
            try:
                with context.expect_page(timeout=15_000) as info:
                    session.send("Target.createTarget", {"url": "about:blank", "background": True})
                page = info.value
            finally:
                try:
                    session.detach()
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "background_page.detach")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5_000)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "background_page.load")
            return page
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "background_page")
    return context.new_page()


#: The context whose CDP events ``idle_sleep`` keeps pumping.
_LIVE_CONTEXT: BrowserContext | None = None


def idle_sleep(seconds: float) -> None:
    """Wait ``seconds`` while still answering the browser (main thread only).

    Playwright attaches to every new out-of-process frame paused at start and
    resumes it only while the sync API runs. A bare ``time.sleep`` between jobs
    (45-90 s LinkedIn gap) froze every CAPTCHA frame that loaded meanwhile in
    the waiting tabs: reCAPTCHA stayed a blank box, then said "Could not
    connect" (measured 2026-12-11). Waiting through a page keeps them running.
    """
    end = time.monotonic() + max(0.0, float(seconds))
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        page = None
        try:
            if _LIVE_CONTEXT is not None:
                page = next((x for x in _LIVE_CONTEXT.pages if not x.is_closed()), None)
        except Exception:  # noqa: BLE001 - a dead context just sleeps
            page = None
        try:
            if page is not None:
                page.wait_for_timeout(min(1000.0, left * 1000.0))
                continue
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "idle_sleep")
        time.sleep(min(1.0, left))


def _prepare_context(context: BrowserContext) -> BrowserContext:
    global _LIVE_CONTEXT
    _LIVE_CONTEXT = context
    _never_raise_window()
    context.add_init_script(FOCUS_TRACKER)
    context.add_init_script(EXTERNAL_PROTOCOL_GUARD)
    context.on("page", _guard_file_chooser)
    for page in list(context.pages):
        _guard_file_chooser(page)
        try:
            page.evaluate(FOCUS_TRACKER)
            page.evaluate(EXTERNAL_PROTOCOL_GUARD)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_prepare_context")
    return context


def _endpoint_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _read_cdp_version(port: int, timeout: float = 0.6) -> dict[str, Any] | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{_endpoint_url(port)}/json/version", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
            return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _choose_debug_port(preferred: int) -> tuple[int, bool]:
    """Return (port, reusable_cdp_endpoint).

    Reuse an existing CDP endpoint on the requested port. If another non-CDP
    program owns the port, choose the next free port instead of attaching to the
    wrong application.
    """
    for port in range(preferred, preferred + 20):
        if _read_cdp_version(port) is not None:
            return port, True
        if not _port_in_use(port):
            return port, False
    raise RuntimeError(f"{preferred}-{preferred + 19} aralığında boş debug portu bulunamadı")


TAB_MOVER_DIR = Path(__file__).resolve().parent / "browser_ext" / "tab_mover"
#: Fixed by the "key" in its manifest.json.
TAB_MOVER_ID = "nnhoknheekaenaojceeafgiplkacnond"


# A tab that is not selected still gets about one frame a second: three in a row
# tell the two apart.
_DRAWN_JS = """() => new Promise(done => {
  let n = 0; const tick = () => (++n >= 3 ? done(true) : requestAnimationFrame(tick));
  requestAnimationFrame(tick); setTimeout(() => done(false), 600);
})"""
_DRAW_RETRY_AT = 0.0
#: The tab selected last. A NEW background tab draws for its first seconds, so
#: frames alone do not prove it is selected.
_DRAWN_PAGE: Any = None


def _restore_behind(title: str) -> bool:
    """Un-minimise the browser window whose selected tab is ``title``, at the back.

    A MINIMISED WINDOW DRAWS NOTHING. The user minimised the work window
    (2026-12-22): every click waited for "stable", every list was opened twice
    and one job ended as LOOP. The window is shown without focus and put behind
    every other window, so nothing comes over what the user is doing.
    """
    if os.name != "nt" or len(title.strip()) < 3:
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    wanted = " ".join(title.split())
    found: list[int] = []

    def visit(hwnd: int, _param: int) -> bool:
        if user32.IsIconic(hwnd):
            text = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, text, 512)
            said = " ".join(text.value.split())
            if said.endswith("Brave") and said.startswith(wanted[:120]):
                found.append(hwnd)
        return True

    user32.EnumWindows(callback(visit), 0)
    if len(found) != 1:
        return False
    user32.ShowWindow(found[0], 4)  # SW_SHOWNOACTIVATE
    user32.SetWindowPos(found[0], 1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # HWND_BOTTOM; no size/move/activate
    obs.event("browser.window_restored_behind", title=wanted[:80])
    return True


def ensure_drawn(page: Any) -> bool:
    """Make the working tab the SELECTED tab of its window (mode 3).

    The launch flags keep a covered WINDOW drawing; a tab that is not selected
    gets no frames at all. Every click then waits for "stable", every
    screenshot times out: the same 15 Workday lists took 4 s each in the run
    and 0.4 s with the tab selected (Centric, 2026-12-12). The extension
    selects the tab without focusing or raising the window, so nothing comes
    over what the user is doing.
    """
    global _DRAW_RETRY_AT, _DRAWN_PAGE
    if foreground_mode() or time.monotonic() < _DRAW_RETRY_AT:
        return False
    helper = None
    try:
        url = str(page.url or "")
        if page.is_closed() or not page_answers(page):
            return False
        if page is _DRAWN_PAGE and page.evaluate(_DRAWN_JS):
            return True
        if not url.startswith("http"):
            return False
        helper = background_page(page.context)
        helper.goto(f"chrome-extension://{TAB_MOVER_ID}/mover.html", timeout=5_000)
        answer = str(helper.evaluate("u => globalThis.eaaShowTab ? globalThis.eaaShowTab(u) : 'no-extension'", url))
        helper.close()
        helper = None
        drawn = answer == "shown" and bool(page.evaluate(_DRAWN_JS))
        if answer == "shown" and not drawn and _restore_behind(str(page.title() or "")):
            page.wait_for_timeout(250)
            drawn = bool(page.evaluate(_DRAWN_JS))
        _DRAWN_PAGE = page if drawn else None
        obs.event("browser.tab_selected", result=answer, drawn=drawn, url=url[:160])
        if not drawn:  # a minimised window or no extension: asking again costs time
            _DRAW_RETRY_AT = time.monotonic() + 60.0
        return drawn
    except Exception as exc:  # noqa: BLE001 - an undrawn tab is slow, not broken
        obs.swallowed(exc, "ensure_drawn")
        _DRAW_RETRY_AT = time.monotonic() + 60.0
        return False
    finally:
        if helper is not None:
            try:
                helper.close()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "ensure_drawn.close")


def move_to_captcha_window(page: Any) -> str:
    """Put ``page``'s tab in the browser's CAPTCHA window, keeping its state.

    The user (2026-10-17): forms waiting at a CAPTCHA go to a separate
    window, the way a tab dragged out by its title becomes one. CDP has no
    tab move; the bundled extension's chrome.windows/tabs API does it. Its
    page is opened for the call (the MV3 worker sleeps after 30 s idle and
    then is not listed). A browser started without the extension answers
    "no-extension" and the tab simply stays where it is.
    """
    helper = None
    try:
        helper = background_page(page.context)
        helper.goto(f"chrome-extension://{TAB_MOVER_ID}/mover.html", timeout=5_000)
        if not helper.evaluate("() => typeof globalThis.eaaMoveToCaptchaWindow === 'function'"):
            return "no-extension"
        return str(helper.evaluate("u => globalThis.eaaMoveToCaptchaWindow(u)", str(page.url)))
    except Exception as exc:  # noqa: BLE001 - a tab that stays put is still open
        obs.swallowed(exc, "move_to_captcha_window")
        return "no-extension"
    finally:
        if helper is not None:
            try:
                helper.close()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "move_to_captcha_window.close")


def _launch_brave_debug(
    executable: Path,
    profile_dir: Path,
    port: int,
    start_url: str,
) -> subprocess.Popen[Any]:
    args = [
        str(executable),
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        # A background tab / covered window runs at full speed, so the engine
        # never has to raise the browser over what the user is doing.
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
        "--start-maximized",
        # Moves a tab left at a CAPTCHA into its own window (CDP cannot).
        f"--load-extension={TAB_MOVER_DIR}",
        start_url,
    ]
    creationflags = 0
    if os.name == "nt":
        creationflags = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return subprocess.Popen(  # noqa: S603
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
    )


def _wait_for_cdp(port: int, process: subprocess.Popen[Any] | None, timeout: float = 25.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        version = _read_cdp_version(port)
        if version is not None:
            return version
        if process is not None and process.poll() is not None:
            raise RuntimeError(
                "Brave debug penceresi açılmadan kapandı. Aynı profile ait eski Brave "
                "pencerelerini kapatıp tekrar çalıştır."
            )
        time.sleep(0.25)
    raise RuntimeError(
        f"Brave açıldı fakat CDP endpoint hazır olmadı: {_endpoint_url(port)}. "
        "Aynı otomasyon profilini kullanan eski Brave pencerelerini kapatıp tekrar dene."
    )


_CHECK_TITLE_WORDS = ("just a moment", "bir dakika", "einen moment", "un instant", "un momento",
                      "security check", "verify you are human", "additional verification",
                      "attention required")


def _await_person_past_check(port: int, start_url: str) -> None:
    """Indeed's human check is the person's, and it is done BEFORE we connect.

    The user's tick passes in the plain browser and fails while the program is
    attached (2026-11-29). So the program attaches only after the applicant is through:
    the tab list is read from the DevTools HTTP endpoint (/json/list), which
    opens no session in any page; the program connects when an Indeed tab
    shows a real page title. It never touches the check.
    """
    def tabs() -> list[dict[str, Any]]:
        try:
            with urllib.request.urlopen(f"{_endpoint_url(port)}/json/list", timeout=5) as resp:
                return [t for t in json.loads(resp.read().decode("utf-8")) if t.get("type") == "page"]
        except (OSError, ValueError):
            return []

    if not any("indeed." in str(t.get("url") or "") for t in tabs()):
        try:
            req = urllib.request.Request(f"{_endpoint_url(port)}/json/new?{start_url}", method="PUT")
            urllib.request.urlopen(req, timeout=5).close()
        except OSError as exc:
            obs.swallowed(exc, "indeed_gate.open")
    told = False
    clear_since = 0.0
    while True:
        indeed = [t for t in tabs() if "indeed." in str(t.get("url") or "")]
        titles = [str(t.get("title") or "").strip().casefold() for t in indeed]
        blocked = any(any(w in title for w in _CHECK_TITLE_WORDS) for title in titles)
        ready = bool(indeed) and not blocked and all(t and "indeed." not in t for t in titles)
        if ready:
            clear_since = clear_since or time.monotonic()
            if time.monotonic() - clear_since >= 3:  # not a page between two checks
                if told:
                    print("[INDEED] doğrulama geçti; program şimdi bağlanıyor.")
                return
        else:
            clear_since = 0.0
        if blocked and not told:
            told = True
            print("[INDEED] Indeed doğrulaması açık: Indeed penceresinde kutuyu sen tikle. "
                  "Program sen geçene kadar tarayıcıya bağlanmaz (bağlıyken tik tutmuyor).")
            obs.event("indeed.gate_waiting")
        time.sleep(3)
        try:
            from .external.unattended import beat
            beat()
        except Exception:  # noqa: BLE001
            pass


def launch_browser(
    playwright: Playwright,
    config: dict[str, Any],
    project_root: Path,
) -> BrowserSession:
    """Launch Brave with a real remote-debugging port and attach via CDP.

    This intentionally does not use launch_persistent_context. The Brave window
    the user sees and the browser Playwright controls are now provably the same
    process and the same tabs.
    """
    browser_cfg = config["browser"]
    preferred = str(browser_cfg.get("preferred", "brave")).casefold()
    if preferred != "brave":
        raise RuntimeError("Bu sürüm Brave remote-debugging bağlantısı için yapılandırıldı")

    executable = _find_brave(str(browser_cfg.get("executable_path") or "") or None)
    profile_dir = project_root / browser_cfg.get("profile_dir", "data/browser_profile")
    profile_dir = profile_dir.resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)

    requested_port = int(browser_cfg.get("remote_debugging_port", 9222))
    port, reusable = _choose_debug_port(requested_port)
    endpoint = _endpoint_url(port)
    start_url = str(config.get("linkedin", {}).get("start_url", "https://www.linkedin.com/jobs/"))

    process: subprocess.Popen[Any] | None = None
    if reusable:
        print(f"Mevcut Brave debug oturumu kullanılacak: {endpoint}")
    else:
        print(f"Brave debug modunda başlatılıyor: {executable}")
        print(f"CDP endpoint: {endpoint}")
        print(f"Profil: {profile_dir}")
        process = _launch_brave_debug(executable, profile_dir, port, start_url)

    version = _wait_for_cdp(port, process)
    browser_name = str(version.get("Browser") or "Chromium")
    print(f"Debug bağlantısı hazır: {browser_name} @ {endpoint}")
    if config.get("_source") == "indeed":
        _await_person_past_check(port, start_url)

    slow_mo = float(browser_cfg.get("slow_mo_ms", 80))
    browser = playwright.chromium.connect_over_cdp(
        endpoint,
        timeout=30_000,
        slow_mo=slow_mo,
    )
    if not browser.contexts:
        try:
            browser.close()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "launch_browser")
        raise RuntimeError("Brave debug bağlantısında varsayılan browser context bulunamadı")

    context = _prepare_context(browser.contexts[0])
    if not context.pages:
        page = background_page(context)
        page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)

    return BrowserSession(
        browser=browser,
        context=context,
        process=process,
        endpoint=endpoint,
        launched_by_us=not reusable,
    )
