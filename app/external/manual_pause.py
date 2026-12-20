from __future__ import annotations

import os
import threading
import time
from typing import Any

from .. import obs


class ManualPauseController:
    """Process-wide manual takeover switch for the live browser.

    ``P`` (a lone tap, see ``_key_event``) is intentionally separate from the existing ``Ctrl+C``
    current-job cancellation path.  The listener never calls Playwright from
    its background thread; it only toggles a threading.Event.  The owning
    Playwright thread blocks at its normal cancellation checkpoints and, after
    resume, observes the incremented generation so stale DOM caches can be
    discarded safely on that same thread.

    THREE INDEPENDENT INPUT ROUTES, because a pause key that sometimes does
    nothing is worse than no pause key at all:

    1. ``RegisterHotKey`` -- backup only, for Ctrl+Alt+P.  EXCLUSIVE per
       combination, so it can never own plain P (that would eat the letter in
       every window) and a sibling run may already own the combination.
    2. ``WH_KEYBOARD_LL`` -- a low level keyboard hook, the real route.  NOT
       exclusive, and it passes every key on untouched.  A P counts only as a
       LONE tap: no other key in the ``_TAP_QUIET_BEFORE_S`` before it or the
       ``_TAP_QUIET_AFTER_S`` after it, no Ctrl/Alt/Shift/Win.  Otherwise the
       operator typing "Python" into a field during a pause resumed the run
       under their hands.  Ctrl+Alt+P still toggles at once.  The callback does
       the minimum legal amount of work (post one message to its own thread)
       because Windows silently uninstalls a hook that is slow.
    3. Any key in this console window -- the last line of defence, and unlike
       before it can PAUSE as well as resume.

    Route 1 is also retried on a timer: the process that owned the combination
    usually exits before this run does.
    """

    HOTKEY_LABEL = "Ctrl+Alt+P"

    #: Every combination RegisterHotKey will try, in order. Never plain P.
    _HOTKEY_CANDIDATES: tuple[tuple[str, int, int, str], ...] = (
        ("Ctrl+Alt+P", 0x6A94, 0x0003, "P"),
        ("Ctrl+Alt+O", 0x6A95, 0x0003, "O"),
        ("Ctrl+Shift+P", 0x6A96, 0x0006, "P"),
        ("Ctrl+Alt+M", 0x6A97, 0x0003, "M"),
    )

    # RegisterHotKey application IDs must stay in the 0x0000-0xBFFF range.
    _HOTKEY_ID = 0x6A94
    _WM_HOTKEY = 0x0312
    _WM_QUIT = 0x0012
    _WM_TIMER = 0x0113
    _WM_APP_TOGGLE = 0x8001  # WM_APP + 1, posted by the low level hook
    _WM_APP_P_TAP = 0x8002  # a lone P; confirmed if no key follows it
    _WM_APP_P_ECHO = 0x8003  # a P inside typing; only marks the console echo
    _WM_APP_R = 0x8004  # a lone R; counts only when this console has focus
    _MOD_ALT = 0x0001
    _MOD_CONTROL = 0x0002
    _MOD_NOREPEAT = 0x4000

    _WH_KEYBOARD_LL = 13
    _WM_KEYDOWN = 0x0100
    _WM_SYSKEYDOWN = 0x0104
    _WM_KEYUP = 0x0101
    _WM_SYSKEYUP = 0x0105
    _VK_CONTROL = 0x11
    _VK_MENU = 0x12
    _VK_P = 0x50
    _VK_R = 0x52
    _VK_SHIFT = 0x10
    _VK_LWIN = 0x5B
    _VK_RWIN = 0x5C
    #: Shift/Ctrl/Alt (both sides), Win, CapsLock: holding them is not typing.
    _MODIFIER_VKS = frozenset(
        (0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)
    )

    #: A P is a command only when the keyboard was quiet this long before it
    #: and stays quiet this long after it. Typing rhythm is ~100-300 ms.
    _TAP_QUIET_BEFORE_S = 0.6
    _TAP_QUIET_AFTER_S = 0.45

    #: One physical press can reach us twice (hotkey + hook). Anything closer
    #: together than this is the same press, not two.
    _DEBOUNCE_S = 0.45

    #: How long after a hotkey press a keystroke waiting in this console is
    #: taken to be that press's own copy rather than a second press.
    _ECHO_WINDOW_S = 3.0

    #: A pause is never undone this soon after it started.  The console is
    #: only read at checkpoints, so a key that arrived during the pause
    #: request can surface seconds later; and a held Ctrl+Alt+P repeats.  Both
    #: produced the same symptom: the engine announced DEVAM by itself while
    #: the operator was still reaching for the mouse.
    _MIN_PAUSE_S = 2.5
    _MIN_PAUSE_GLOBAL_S = 0.8

    #: The ONLY console keys that mean pause/resume.  Every other key -- ENTER
    #: above all, which the operator presses constantly while working in this
    #: window -- is consumed and ignored.  "Any key toggles" turned an idle
    #: ENTER into a pause and, a checkpoint later, into a resume.
    _CONSOLE_KEYS = ("p", chr(0x10))

    def __init__(self) -> None:
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._generation = 0
        self._lock = threading.Lock()
        self._registered = False
        self._hooked = False
        self._error = ""
        self._last_trigger = 0.0
        self._requested_at = 0.0
        self._acknowledged = True
        self._warned_slow = False
        #: Which route made the last toggle ("P" = the plain-letter tap).
        self._last_toggle_source = ""
        #: Executable of the window that had focus when the last P tap landed.
        self._tap_foreground = ""
        self._hook_proc: Any = None
        self._hook_handle: Any = None
        self._pause_count = 0
        #: Set on every resume, cleared by whoever acts on it. Lets the outer
        #: job loop tell "the human just fixed something" apart from "nothing
        #: has changed for three rounds".
        self._resume_flag = threading.Event()
        #: A global-route press that may also sit in this console's buffer.
        self._hotkey_echo = threading.Event()
        self._last_hotkey_at = 0.0
        #: Is P physically held down?  Windows repeats a held key ~30x/s and
        #: the low level hook sees every repeat; MOD_NOREPEAT only protects
        #: RegisterHotKey.  Without this, holding the combination for a second
        #: paused and resumed over and over.
        self._p_down = False
        #: Bumped on every non-modifier keydown; a pending tap is confirmed
        #: only if it is still the last key.
        self._key_seq = 0
        self._last_key_at = 0.0
        #: Printed once per pause when an echo/repeat is refused.
        self._ignored_logged = False
        #: P keydowns the low level hook has seen, and how many of them the
        #: console drain has already matched. The hook sees keys typed into
        #: this console too, so a console P it already counted is its echo.
        self._hook_p_presses = 0
        self._hook_p_at_drain = 0
        #: A prompt reading this console owns its keystrokes (console_prompt).
        self._console_prompts = 0
        #: R in this window: "I passed the registration CAPTCHAs, do them now"
        #: (user, 2026-11-18). Set by the hook or the console, consumed by the
        #: main thread between jobs.
        self._register_request = threading.Event()

    # ---- state ---------------------------------------------------------

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def registered(self) -> bool:
        """Is at least one GLOBAL route live (works while the browser has focus)?"""
        return self._registered or self._hooked

    @property
    def error(self) -> str:
        return self._error

    @property
    def pause_count(self) -> int:
        return self._pause_count

    #: Where a plain P is also a letter in the page the engine drives.
    _BROWSER_EXES = frozenset(
        ("chrome.exe", "brave.exe", "msedge.exe", "chromium.exe", "opera.exe", "vivaldi.exe")
    )

    @property
    def last_toggle_typed(self) -> bool:
        """Did the last toggle also type a "p" into the browser?

        Only a plain-P tap does (the hook passes the key on), and only when a
        browser window had focus -- the same tap in this console or any other
        window left the page alone.
        """
        return self._last_toggle_source == "P" and self._tap_foreground in self._BROWSER_EXES

    @staticmethod
    def _foreground_exe() -> str:
        """Lower-case file name of the focused window's process, or ""."""
        if os.name != "nt":
            return ""
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return ""
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            handle = kernel32.OpenProcess(0x1000, False, pid.value)
            if not handle:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buf))
                if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return ""
                return os.path.basename(buf.value).casefold()
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - unknown is "not the browser"
            return ""

    def _console_focused(self) -> bool:
        """Is the focused window this program's console? (R is a letter
        everywhere else: a game, a browser field.)"""
        if os.name != "nt":
            return False
        try:
            import ctypes

            foreground = ctypes.windll.user32.GetForegroundWindow()
            console = ctypes.windll.kernel32.GetConsoleWindow()
            if console and foreground == console:
                return True
        except Exception:  # noqa: BLE001
            return False
        return self._foreground_exe() in {"windowsterminal.exe", "openconsole.exe", "conhost.exe"}

    def request_registration_check(self, source: str) -> None:
        if self._register_request.is_set():
            return
        self._register_request.set()
        print(f"\n[R] kayıt sekmeleri kontrolü istendi ({source}); çalışan ilan bırakılıp hemen yapılacak, ilan sonra baştan denenir.")

    @property
    def registration_requested(self) -> bool:
        return self._register_request.is_set()

    def consume_registration_check(self) -> bool:
        """True once per R press, for the main thread."""
        if self._register_request.is_set():
            self._register_request.clear()
            return True
        return False

    def consume_resume(self) -> bool:
        """True once per resume, for the caller that resets its own counters."""
        if self._resume_flag.is_set():
            self._resume_flag.clear()
            return True
        return False

    def routes(self) -> str:
        parts = []
        if self._hooked:
            parts.append("low-level hook")
        if self._registered:
            parts.append("RegisterHotKey")
        parts.append("console key")
        return " + ".join(parts)

    # ---- lifecycle -----------------------------------------------------

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self.registered
        if os.name != "nt":
            self._error = "global hotkey is available on Windows only"
            self._ready.set()
            return False
        if os.environ.get("EAA_NO_PAUSE_HOTKEY"):
            # A test process beside a live run: the operator's P is for that run.
            self._error = "disabled by EAA_NO_PAUSE_HOTKEY"
            self._ready.set()
            return False
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._listen_windows,
            name="external-manual-pause-hotkey",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=1.5)
        return self.registered

    def stop(self) -> None:
        self._stop.set()
        self._paused.clear()
        if os.name == "nt" and self._thread_id:
            try:
                import ctypes

                ctypes.windll.user32.PostThreadMessageW(  # type: ignore[attr-defined]
                    self._thread_id, self._WM_QUIT, 0, 0
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "stop")
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._thread = None

    # ---- the switch itself ---------------------------------------------

    def toggle(self, source: str = "hotkey") -> bool:
        """Toggle pause state and return the new paused value.

        Public for deterministic unit tests; production calls it from the
        keyboard listener and from the console fallback.
        """
        with self._lock:
            self._last_toggle_source = source
            if self._paused.is_set():
                self._paused.clear()
                self._generation += 1
                self._resume_flag.set()
                self._ignored_logged = False
                paused = False
            else:
                self._paused.set()
                self._pause_count += 1
                self._requested_at = time.monotonic()
                self._acknowledged = False
                self._warned_slow = False
                self._ignored_logged = False
                paused = True
        if paused:
            if self._hooked:
                how = "tek basina P (yazi arasindaki P sayilmaz)"
            else:
                how = self.HOTKEY_LABEL if self.registered else "bu pencerede P"
            print(
                f"\n[MANUAL-PAUSE] DURDURMA ISTENDI ({source}). Motor uzun bir "
                "isin ortasindaysa ilk guvenli noktada duracak; devam etmek "
                f"icin {how}."
            )
        else:
            print(
                "\n[MANUAL-PAUSE] DEVAM. Sayfa sifirdan yeniden okunacak; "
                "yarim kalan denemeler ve pes edilmis alanlar sifirlandi."
            )
        return paused

    def _trigger(self, source: str) -> None:
        """One physical keypress, from whichever route saw it first."""
        now = time.monotonic()
        if source != "console":
            self._mark_global_press(now)
        if now - self._last_trigger < self._DEBOUNCE_S:
            return
        # The long guard is for the console, whose keys surface late. A
        # global press is a fresh decision (a held key is already stopped by
        # _p_down, a second route by the debounce): measured, a Ctrl+Alt+P
        # 1.2 s after the pause was swallowed and the run looked deaf.
        min_pause = self._MIN_PAUSE_S if source == "console" else self._MIN_PAUSE_GLOBAL_S
        if self._paused.is_set() and now - self._requested_at < min_pause:
            # A resume this fast is not a decision. It is the same press
            # arriving by a second route, a key repeat, or a keystroke that
            # had been sitting in the console since before the pause.
            if not self._ignored_logged:
                self._ignored_logged = True
                print(
                    f"[MANUAL-PAUSE] {source}: duraklatmadan hemen sonra gelen "
                    "tus yok sayildi (yanki/tekrar); devam icin tekrar bas."
                )
            return
        self._last_trigger = now
        self.toggle(source)

    def _mark_global_press(self, now: float | None = None) -> None:
        """A global route saw P; its copy may also wait in this console."""
        self._last_hotkey_at = time.monotonic() if now is None else now
        self._hotkey_echo.set()

    def _key_event(
        self, vk: int, down: bool, ctrl: bool, alt: bool, other_mod: bool, now: float
    ) -> int:
        """Classify one keystroke seen by the hook: the message to post, or 0.

        Runs inside the low level hook, so it only compares numbers.
        """
        if vk in self._MODIFIER_VKS:
            return 0
        if not down:
            if vk == self._VK_P:
                self._p_down = False
            return 0
        if vk == self._VK_R and down:
            self._last_key_at = now
            self._key_seq += 1
            if ctrl or alt or other_mod:
                return 0
            return self._WM_APP_R
        if vk == self._VK_P and self._p_down:
            return 0  # auto-repeat of a held P is not a second press
        if vk == self._VK_P:
            self._hook_p_presses += 1
        previous = self._last_key_at
        self._last_key_at = now
        self._key_seq += 1
        if vk != self._VK_P:
            return 0
        self._p_down = True
        if ctrl and alt:
            return self._WM_APP_TOGGLE
        if ctrl or alt or other_mod or now - previous < self._TAP_QUIET_BEFORE_S:
            return self._WM_APP_P_ECHO
        return self._WM_APP_P_TAP

    def _confirm_tap(self, seq: int) -> None:
        """A lone P becomes a toggle only if nothing was typed after it."""
        if self._key_seq == seq and not self._stop.is_set():
            self._tap_foreground = self._foreground_exe()
            if not self._tap_is_mine():
                return
            self._trigger("P")

    # TWO RUNS, ONE KEYBOARD (LinkedIn on Brave 9331 + Indeed on 9332, user
    # 2026-11-28). The hook sees every P; a P in the Indeed browser must not
    # pause the LinkedIn run. A browser window belongs to the Brave main
    # process serving this run's debug port; a console to this process.
    own_browser_pids: set[int] = set()

    def bind_browser_port(self, port: int) -> None:
        """Learn (in the background) which Brave process is this run's browser."""
        if os.name != "nt" or not port:
            return

        def learn() -> None:
            import subprocess

            try:
                out = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "Get-CimInstance Win32_Process -Filter \"name='brave.exe'\" | "
                     "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"],
                    capture_output=True, text=True, timeout=60,
                ).stdout
            except Exception:  # noqa: BLE001 - unknown keeps the old behaviour
                return
            flag = f"--remote-debugging-port={int(port)}"
            self.own_browser_pids = {
                int(line.split("	", 1)[0]) for line in out.splitlines()
                if "	" in line and flag in line and "--type=" not in line and line.split("	", 1)[0].isdigit()
            }

        threading.Thread(target=learn, daemon=True).start()

    def _tap_is_mine(self) -> bool:
        if os.name != "nt":
            return True
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            foreground = user32.GetForegroundWindow()
            console = ctypes.windll.kernel32.GetConsoleWindow()
            if console and foreground == console:
                return True
            exe = self._tap_foreground
            if exe == "brave.exe" and self.own_browser_pids:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(foreground, ctypes.byref(pid))
                return int(pid.value) in self.own_browser_pids
            if exe == "conhost.exe" and console:
                return False  # another program's console window
        except Exception:  # noqa: BLE001
            return True
        return True

    def _schedule_tap(self, seq: int) -> None:
        timer = threading.Timer(self._TAP_QUIET_AFTER_S, self._confirm_tap, args=(seq,))
        timer.daemon = True
        timer.start()

    def acknowledge(self, where: str = "") -> bool:
        """The automation thread has actually reached a stop point.

        Returns True the first time it is called for a given pause, so the
        caller can print the real stop location exactly once.  Without this
        the only feedback was a line printed the instant the key was pressed,
        which is why a run that kept typing into a field for another four
        seconds looked like a pause that had done nothing at all.
        """
        with self._lock:
            if self._acknowledged:
                return False
            self._acknowledged = True
            waited = time.monotonic() - self._requested_at
        suffix = f" - {where}" if where else ""
        print(f"[MANUAL-PAUSE] Motor durdu ({waited:.1f}s){suffix}.")
        return True

    def warn_if_slow(self) -> None:
        """Say so when a requested pause has not been honored yet."""
        with self._lock:
            if self._acknowledged or self._warned_slow or not self._requested_at:
                return
            if time.monotonic() - self._requested_at < 4.0:
                return
            self._warned_slow = True
        print(
            "[MANUAL-PAUSE] istek alindi ama motor hala bir ag/tarayici "
            "cagrisinin icinde; cikar cikmaz duracak."
        )

    # ---- console fallback ----------------------------------------------

    @staticmethod
    def _drain_console() -> str:
        """Consume EVERY keystroke waiting in this console; return how many.

        The console is read only at checkpoints, and a checkpoint can be
        seconds away while the engine sits in a browser call. Reading one key
        per checkpoint replayed whatever had piled up as a chain of toggles:
        a live Oracle run printed pause, resume, pause, resume, pause from
        "console" in five seconds, and every resume threw the page
        classification away. A burst is one intent.
        """
        if os.name != "nt":
            return ""
        try:
            import msvcrt

            keys: list[str] = []
            while len(keys) < 512 and msvcrt.kbhit():
                keys.append(msvcrt.getwch())
            return "".join(keys)
        except Exception as _obs_exc:  # noqa: BLE001 - never block a resume
            obs.swallowed(_obs_exc, "_drain_console")
            return ""

    def console_prompt(self):
        """Hand this console's keystrokes to a prompt for the ``with`` body.

        The manual checkpoint prompt ("ENTER=hemen yeniden analiz, :skip=...")
        polls its cancel check every 50 ms, and that check drained the console
        looking for P -- so ENTER and ":skip" were swallowed before the prompt
        could read them, and only the 20 s timeout ever answered. The hook
        still sees a lone P while a prompt is open.
        """
        from contextlib import contextmanager

        @contextmanager
        def owned():
            with self._lock:
                self._console_prompts += 1
            try:
                yield
            finally:
                with self._lock:
                    self._console_prompts -= 1

        return owned()

    def _console_key_pressed(self) -> bool:
        """A deliberate keystroke in THIS console window, consumed.

        Ctrl+Alt+P with this window focused reaches a global route AND the
        console. The global route toggles at once; the console copy was read
        at the next checkpoint, long after the 0.45 s debounce, and toggled
        straight back -- "DURDURMA ISTENDI (hotkey)" and "DEVAM" a second
        later, with one press. What waits in the console right after a hotkey
        belongs to that press and is thrown away.
        """
        if self._console_prompts:
            return False
        pending = self._drain_console()
        hook_presses = self._hook_p_presses - self._hook_p_at_drain
        self._hook_p_at_drain = self._hook_p_presses
        # Expiry is decided by the clock alone. Tying it to an empty buffer
        # meant one unrelated keystroke arriving late kept the echo flag set
        # for good, and the next real P in this window was thrown away as an
        # echo of a hotkey pressed minutes earlier.
        if time.monotonic() - self._last_hotkey_at > self._ECHO_WINDOW_S:
            self._hotkey_echo.clear()
        if not pending:
            return False
        if any(key.casefold() == "r" for key in pending):
            self.request_registration_check("console")
        console_presses = sum(1 for key in pending if key.casefold() in self._CONSOLE_KEYS)
        if not console_presses:
            # Typed while waiting, not a command. Swallowed, never a toggle.
            return False
        # THE HOOK ALREADY COUNTED THESE. P pressed in this window reaches the
        # hook (which toggled at once) and the console buffer, which is read
        # at the next checkpoint -- 13 s later on a live run, long past the
        # echo window -- and the resume press paused the run again. Time does
        # not decide it: a console P the hook also saw is that same press.
        # Only when the hook saw fewer presses (a hook Windows removed) does
        # the console speak for itself.
        if self._hooked and hook_presses >= console_presses:
            self._hotkey_echo.clear()
            return False
        if self._hotkey_echo.is_set():
            self._hotkey_echo.clear()
            return False
        return True

    def poll(self) -> None:
        """Cheap per-checkpoint poll: lets the console key PAUSE a live run."""
        if self._paused.is_set():
            return
        if self._console_key_pressed():
            self._trigger("console")

    def wait(self, timeout: float = 0.1) -> None:
        """Wait briefly while paused without blocking Ctrl+C observation."""
        if not self._paused.is_set():
            return
        if self._console_key_pressed():
            self._trigger("console")
            return
        self._stop.wait(max(0.01, float(timeout)))

    # ---- windows listener ----------------------------------------------

    def _register_hotkey(self, user32: Any) -> list[str]:
        taken: list[str] = []
        for label, hotkey_id, modifiers, key in self._HOTKEY_CANDIDATES:
            if user32.RegisterHotKey(
                None, hotkey_id, modifiers | self._MOD_NOREPEAT, ord(key)
            ):
                self._HOTKEY_ID = hotkey_id
                if not self._hooked:
                    self.HOTKEY_LABEL = label
                self._registered = True
                return taken
            taken.append(label)
        return taken

    def _install_hook(self) -> None:
        """WH_KEYBOARD_LL: sees the combination even when it is already owned."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p),
            ]

        hook_proc_type = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        )
        user32.CallNextHookEx.restype = ctypes.c_long
        user32.CallNextHookEx.argtypes = [
            ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.SetWindowsHookExW.argtypes = [
            ctypes.c_int, hook_proc_type, ctypes.c_void_p, wintypes.DWORD
        ]
        # HMODULE is a pointer. ctypes defaults a return value to c_int, which
        # on 64-bit Windows silently truncates the handle -- SetWindowsHookExW
        # then rejects a module that does not exist, and the whole hook route
        # goes missing with no error anywhere.
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        get_async = user32.GetAsyncKeyState
        get_async.restype = ctypes.c_short
        thread_id = self._thread_id
        post = user32.PostThreadMessageW
        monotonic = time.monotonic
        down_messages = (self._WM_KEYDOWN, self._WM_SYSKEYDOWN)
        up_messages = (self._WM_KEYUP, self._WM_SYSKEYUP)

        def held(vk: int) -> bool:
            return bool(get_async(vk) & 0x8000)

        def _proc(n_code: int, w_param: int, l_param: int) -> int:
            # Windows removes a low level hook that takes too long, so this
            # does no printing and no locking: it posts and returns.
            try:
                if n_code == 0:
                    message = int(w_param)
                    if message in down_messages or message in up_messages:
                        vk = int(
                            ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT))
                            .contents.vkCode
                        )
                        is_p_down = vk in (self._VK_P, self._VK_R) and message in down_messages
                        post_code = self._key_event(
                            vk,
                            message in down_messages,
                            is_p_down and held(self._VK_CONTROL),
                            is_p_down and held(self._VK_MENU),
                            is_p_down
                            and (
                                held(self._VK_SHIFT)
                                or held(self._VK_LWIN)
                                or held(self._VK_RWIN)
                            ),
                            monotonic(),
                        )
                        if post_code:
                            post(thread_id, post_code, self._key_seq, 0)
            except Exception:
                pass
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        self._hook_proc = hook_proc_type(_proc)
        handle = user32.SetWindowsHookExW(
            self._WH_KEYBOARD_LL,
            self._hook_proc,
            kernel32.GetModuleHandleW(None),
            0,
        )
        if handle:
            self._hook_handle = handle
            self._hooked = True
            self.HOTKEY_LABEL = "P"
        else:
            self._hook_proc = None
            obs.swallowed(
                OSError(ctypes.get_last_error() or 0, "SetWindowsHookExW"),
                "_install_hook",
            )

    def _listen_windows(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            self._thread_id = int(kernel32.GetCurrentThreadId())

            try:
                self._install_hook()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_install_hook")

            taken = self._register_hotkey(user32)
            if not self.registered:
                self._error = (
                    "no pause key could be installed ("
                    + ", ".join(taken)
                    + " owned by another process, low level hook refused); "
                    "press P in this window to pause/resume instead"
                )
                self._ready.set()
                return
            if not self._registered:
                # The hook carries the feature; say why the cheap route failed
                # so a stale sibling process is visible rather than mysterious.
                print(
                    "[MANUAL] RegisterHotKey busy ("
                    + ", ".join(taken)
                    + "); P tusu dusuk seviye klavye kancasiyla calisiyor."
                )
            self._ready.set()

            # A thread timer gives the loop a heartbeat: retry the exclusive
            # hotkey (its owner usually exits first) and warn about a pause
            # request the automation has not reached yet.
            user32.SetTimer(None, 0, 1500, None)

            message: Any = wintypes.MSG()
            while not self._stop.is_set():
                result = int(user32.GetMessageW(ctypes.byref(message), None, 0, 0))
                if result <= 0:
                    break
                code = int(message.message)
                if code == self._WM_HOTKEY and int(message.wParam) == self._HOTKEY_ID:
                    self._trigger("hotkey")
                elif code == self._WM_APP_TOGGLE:
                    self._trigger("hotkey")
                elif code == self._WM_APP_P_TAP:
                    self._mark_global_press()
                    self._schedule_tap(int(message.wParam))
                elif code == self._WM_APP_P_ECHO:
                    self._mark_global_press()
                elif code == self._WM_APP_R:
                    if not self._console_prompts and self._console_focused():
                        self.request_registration_check("R")
                elif code == self._WM_TIMER:
                    self.warn_if_slow()
                    if not self._registered:
                        self._register_hotkey(user32)
        except Exception as exc:  # noqa: BLE001 - hotkey failure must not stop applications
            self._error = f"{type(exc).__name__}: {exc}"
            self._ready.set()
        finally:
            if self._registered:
                try:
                    import ctypes

                    ctypes.windll.user32.UnregisterHotKey(  # type: ignore[attr-defined]
                        None, self._HOTKEY_ID
                    )
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_listen_windows")
            if self._hook_handle:
                try:
                    import ctypes

                    ctypes.windll.user32.UnhookWindowsHookEx(  # type: ignore[attr-defined]
                        ctypes.c_void_p(self._hook_handle)
                    )
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_listen_windows.unhook")
            self._registered = False
            self._hooked = False
            self._hook_handle = None
            self._thread_id = 0
            self._ready.set()
