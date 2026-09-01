from __future__ import annotations

import os
import threading
from typing import Any
from .. import obs


class ManualPauseController:
    """Process-wide Windows hotkey for cooperative manual browser takeover.

    ``Ctrl+Alt+P`` is intentionally separate from the existing ``Ctrl+C``
    current-job cancellation path.  The listener never calls Playwright from
    its background thread; it only toggles a threading.Event.  The owning
    Playwright thread blocks at its normal cancellation checkpoints and, after
    resume, observes the incremented generation so stale DOM caches can be
    discarded safely on that same thread.
    """

    HOTKEY_LABEL = "Ctrl+Alt+P"
    # RegisterHotKey application IDs must stay in the 0x0000-0xBFFF range.
    _HOTKEY_ID = 0x6A94
    _WM_HOTKEY = 0x0312
    _WM_QUIT = 0x0012
    _MOD_ALT = 0x0001
    _MOD_CONTROL = 0x0002
    _MOD_NOREPEAT = 0x4000

    def __init__(self) -> None:
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._generation = 0
        self._lock = threading.Lock()
        self._registered = False
        self._error = ""

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def registered(self) -> bool:
        return self._registered

    @property
    def error(self) -> str:
        return self._error

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._registered
        if os.name != "nt":
            self._error = "global hotkey is available on Windows only"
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
        return self._registered

    def toggle(self) -> bool:
        """Toggle pause state and return the new paused value.

        Public for deterministic unit tests; production calls it only from the
        registered Windows hotkey listener.
        """
        with self._lock:
            if self._paused.is_set():
                self._paused.clear()
                self._generation += 1
                paused = False
            else:
                self._paused.set()
                paused = True
        if paused:
            print(
                "\n[MANUAL-PAUSE] Otomasyon durdu. Tarayıcıda gerekli "
                f"düzeltmeleri yap; devam etmek için {self.HOTKEY_LABEL}."
            )
        else:
            print(
                "\n[MANUAL-PAUSE] Devam ediliyor; canlı form yeniden "
                "gözlemlenecek."
            )
        return paused

    def wait(self, timeout: float = 0.1) -> None:
        """Wait briefly while paused without blocking Ctrl+C observation."""
        if self._paused.is_set():
            self._stop.wait(max(0.01, float(timeout)))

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

    def _listen_windows(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            self._thread_id = int(kernel32.GetCurrentThreadId())
            modifiers = self._MOD_CONTROL | self._MOD_ALT | self._MOD_NOREPEAT
            if not user32.RegisterHotKey(None, self._HOTKEY_ID, modifiers, ord("P")):
                self._error = "Ctrl+Alt+P could not be registered"
                self._ready.set()
                return
            self._registered = True
            self._ready.set()
            message: Any = wintypes.MSG()
            while not self._stop.is_set():
                result = int(user32.GetMessageW(ctypes.byref(message), None, 0, 0))
                if result <= 0:
                    break
                if int(message.message) == self._WM_HOTKEY and int(message.wParam) == self._HOTKEY_ID:
                    self.toggle()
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
            self._registered = False
            self._thread_id = 0
            self._ready.set()
