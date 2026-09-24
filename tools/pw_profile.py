"""Where the wall clock goes during a live fill.

Wraps every Playwright sync call (Page / Frame / Locator / ElementHandle /
Mouse / Keyboard) and charges its time to the innermost caller inside
``app/``. Sleeps (``wait_for_timeout``) are reported separately from browser
round trips, because a fixed sleep is pure waiting and a round trip is work.

    from tools.pw_profile import install, report
    install(); ...fill...; print(report())
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = str(ROOT / "app")

_stats: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0, 0.0])
_depth = threading.local()
_t0 = [time.perf_counter()]
_installed = [False]
#: Print every call at least this slow, inline with the console timeline.
#: Print every call of these method names (e.g. "click,scroll_into_view_if_needed").
_TRACE_KINDS = {x.strip() for x in os.environ.get("PW_PROFILE_TRACE_KINDS", "").split(",") if x.strip()}
_TRACE_MS = float(os.environ.get("PW_PROFILE_TRACE_MS", "0") or 0)


def _site() -> str:
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_code.co_filename
        if name.startswith(APP) and not name.endswith(("deep_dom.py", "dom_utils.py")):
            rel = name[len(str(ROOT)) + 1:].replace("\\", "/")
            return f"{rel}:{frame.f_lineno} {frame.f_code.co_name}"
        frame = frame.f_back
    return "?"


def _wrap(cls, name):
    fn = getattr(cls, name)

    def timed(self, *args, **kwargs):
        if getattr(_depth, "n", 0):
            return fn(self, *args, **kwargs)
        _depth.n = 1
        start = time.perf_counter()
        try:
            return fn(self, *args, **kwargs)
        finally:
            spent = time.perf_counter() - start
            _depth.n = 0
            kind = "SLEEP" if name == "wait_for_timeout" else f"{cls.__name__}.{name}"
            site = _site()
            stat = _stats[(kind, site)]
            if _SCROLL_TRACE and name != "wait_for_timeout":
                _scroll_probe(self, kind, site)
            if _TRACE_KINDS and name in _TRACE_KINDS:
                print(f"        [PW-ACT] {kind} {site}")
            elif _TRACE_MS and spent * 1000 >= _TRACE_MS:
                print(f"        [PW {spent * 1000:5.0f}ms] {kind} {site}")
            stat[0] += 1
            stat[1] += spent

    timed.__wrapped__ = fn
    setattr(cls, name, timed)


_SCROLL_TRACE = bool(os.environ.get("PW_PROFILE_SCROLL"))
_last_y: list[float | None] = [None]


def _scroll_probe(owner, kind, site) -> None:
    """Report which call moved the page (the top window's scroll position)."""
    page = getattr(owner, "page", None) or owner
    main = getattr(page, "main_frame", None)
    if main is None:
        return
    _depth.n = 1
    try:
        # Smooth scrolling would charge the jump to whatever call happens to
        # read it next; make every scroll instant while tracing.
        y = float(page.evaluate("() => { for (const n of [document.documentElement, document.body]) if (n) n.style.scrollBehavior = 'auto'; return window.scrollY; }"))
    except Exception:
        return
    finally:
        _depth.n = 0
    prev = _last_y[0]
    _last_y[0] = y
    if prev is not None and abs(y - prev) >= 120:
        print(f"        [SCROLL {prev:6.0f} -> {y:6.0f}] {kind} {site}")


def install() -> None:
    if _installed[0]:
        return
    _installed[0] = True
    from playwright.sync_api import _generated as g
    for cls in (g.Page, g.Frame, g.Locator, g.ElementHandle, g.Mouse, g.Keyboard, g.JSHandle):
        for name, value in list(vars(cls).items()):
            if name.startswith("_") or not callable(value):
                continue
            _wrap(cls, name)
    _t0[0] = time.perf_counter()


class _Stamped:
    """Prefix every console line with seconds since reset: a live timeline."""

    def __init__(self, inner):
        self._inner = inner
        self._bol = True

    def write(self, text):
        out = []
        for part in str(text).splitlines(keepends=True):
            if self._bol:
                out.append(f"{time.perf_counter() - _t0[0]:7.2f} ")
            out.append(part)
            self._bol = part.endswith(chr(10))
        return self._inner.write("".join(out))

    def __getattr__(self, name):
        return getattr(self._inner, name)


def stamp_stdout() -> None:
    if not isinstance(sys.stdout, _Stamped):
        sys.stdout = _Stamped(sys.stdout)


def reset() -> None:
    _stats.clear()
    _t0[0] = time.perf_counter()


def report(top: int = 45) -> str:
    wall = time.perf_counter() - _t0[0]
    total = sum(s[1] for s in _stats.values())
    sleep = sum(s[1] for (k, _), s in _stats.items() if k == "SLEEP")
    by_kind: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    for (kind, _), (n, t) in _stats.items():
        by_kind[kind][0] += n
        by_kind[kind][1] += t
    lines = [
        f"[PROFILE] wall={wall:.1f}s playwright={total:.1f}s sleep={sleep:.1f}s "
        f"python-only={wall - total:.1f}s",
        "  by call:",
    ]
    for kind, (n, t) in sorted(by_kind.items(), key=lambda kv: -kv[1][1])[:15]:
        lines.append(f"    {t:7.2f}s {int(n):5d}x  {kind}")
    lines.append("  by site:")
    for (kind, site), (n, t) in sorted(_stats.items(), key=lambda kv: -kv[1][1])[:top]:
        lines.append(f"    {t:7.2f}s {int(n):5d}x  {kind:28} {site}")
    return "\n".join(lines)


def cprofiled(fn, out: str | None = None, top: int = 40):
    """Run ``fn`` under cProfile; print the Python hot spots by own time."""
    import cProfile
    import io
    import pstats

    prof = cProfile.Profile()
    try:
        return prof.runcall(fn)
    finally:
        if out:
            prof.dump_stats(out)
        buf = io.StringIO()
        stats = pstats.Stats(prof, stream=buf)
        stats.sort_stats("tottime").print_stats(top)
        stats.sort_stats("cumulative").print_stats(top + 20)
        print(buf.getvalue())
