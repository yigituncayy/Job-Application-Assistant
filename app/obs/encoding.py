from __future__ import annotations

"""Make stdout/stderr survive Turkish text on Windows.

The bot prints Turkish diagnostics from 216 call sites.  Windows gives a
cp1252 stream whenever stdout is a pipe or a file, and cp1252 has no code
point for ``ı``/``ş``/``ğ``.  Every one of those prints therefore raised
``UnicodeEncodeError`` the moment the output was redirected, which is why no
run log has ever survived.

Two fixes, applied in order and both optional:

1. Ask the Windows console itself for UTF-8 (code page 65001) so an
   interactive window renders the characters instead of mojibake.
2. Reconfigure the Python streams to UTF-8 with ``errors="replace"``.  The
   replacement is the load-bearing part: a diagnostic that loses one glyph is
   infinitely better than a diagnostic that kills the run.

Neither step is allowed to fail loudly -- an observability layer that can
crash the process it observes is worse than no observability at all.
"""

import sys

_APPLIED = False


def _windows_console_utf8() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetConsoleOutputCP(65001)
        kernel32.SetConsoleCP(65001)
    except Exception:
        pass


def disable_console_quick_edit() -> None:
    """A click in the console window must not freeze the run.

    conhost's QuickEdit starts a selection on any click, and while it is
    open every WriteConsole BLOCKS: the engine finished a LinkedIn card in
    8.5 s, then sat 26 min on the next print until a key was pressed; the
    watchdog's own HUNG line waited too (2026-11-18). Mouse selection is
    switched off for this console; nothing else changes.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return
        ENABLE_QUICK_EDIT_MODE, ENABLE_EXTENDED_FLAGS = 0x0040, 0x0080
        kernel32.SetConsoleMode(handle, (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS)
    except Exception:
        pass


def force_utf8_streams() -> None:
    """Idempotently make ``sys.stdout``/``sys.stderr`` UTF-8 and unbreakable."""
    global _APPLIED
    if _APPLIED:
        return
    _APPLIED = True

    _windows_console_utf8()
    disable_console_quick_edit()

    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            # Already-wrapped or exotic stream (pythonw, some IDEs). The tee
            # layer still encodes defensively, so this is recoverable.
            pass


def safe_text(value: object, limit: int = 8000) -> str:
    """Coerce anything to a bounded, encodable string. Never raises."""
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:
        try:
            text = repr(value)
        except Exception:
            return "<unrepresentable>"
    if len(text) > limit:
        return text[:limit] + f"... (+{len(text) - limit} chars truncated)"
    return text
