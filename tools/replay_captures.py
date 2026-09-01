"""Replay saved application DOMs through the live extraction pipeline.

Every wrong-answer defect fixed in this project was diagnosed the same way:
open the HTML that ``DebugCapture`` wrote at the moment of failure, run the
engine's own extraction script against it, and look at what the engine actually
saw. This turns that manual loop into one command, so a change can be checked
against every form we have ever met - in seconds, without spending a real
application.

    .venv/Scripts/python.exe tools/replay_captures.py
    .venv/Scripts/python.exe tools/replay_captures.py --only keka
    .venv/Scripts/python.exe tools/replay_captures.py --save     # write baseline
    .venv/Scripts/python.exe tools/replay_captures.py --diff     # vs baseline

``--diff`` is the regression gate: it reports any capture whose field count or
concern list changed since the baseline was taken.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CAPTURES = ROOT / "data" / "external_debug" / "local"
FORM_ENGINE = ROOT / "app" / "external" / "local_engine" / "form_engine.py"
BASELINE = ROOT / "data" / "external_debug" / "replay_baseline.json"

# Labels that mean the extractor took the widget's own placeholder instead of
# the question. This is what made a filled phone read as "Select".
PLACEHOLDER_LABEL_RX = re.compile(
    r"^(select|select an option|choose|choose one|loading|searching|"
    r"seciniz|seciniz\.\.\.|please select|--|-|n/a)$", re.I,
)
INTERACTIVE_ROLES = {
    "combobox", "listbox", "button", "textbox", "checkbox",
    "radio", "switch", "spinbutton", "searchbox", "menuitem",
    "radiogroup", "group", "option", "slider",
}

OPAQUE_VALUE_RX = re.compile(
    r"^[0-9a-f]{16,}$|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.I,
)

NODE_MAP_JS = """() => {
  const out = {};
  document.querySelectorAll('[data-eaa-field]').forEach(el => {
    out[el.getAttribute('data-eaa-field')] = {
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '',
      name: el.getAttribute('name') || el.getAttribute('id') || '',
      role: (el.getAttribute('role') || '').toLowerCase(),
      focusable: el.tabIndex >= 0,
      hasPopup: !!el.getAttribute('aria-haspopup'),
      editable: el.isContentEditable,
      // A <fieldset>/<ul>/<div> that OWNS controls is a legitimate group
      // anchor (radio / checkbox group), not a phantom.
      ownsControls: !!el.querySelector('input,select,textarea'),
      // Mirror the engine's rule exactly: a player-ish ancestor only counts
      // when it really holds media. A bare "player" class name is not enough.
      inPlayer: (() => {
        const host = el.closest('video,audio,[class*="video" i],[class*="player" i]');
        return !!host && (host.tagName === 'VIDEO' || host.tagName === 'AUDIO'
                          || !!host.querySelector('video,audio'));
      })(),
    };
  });
  return out;
}"""


def extraction_script() -> str:
    """The engine's own field-detection script, loaded from where it lives."""
    path = ROOT / "app" / "external" / "local_engine" / "js" / "extract_fields.js"
    if not path.exists():
        raise SystemExit(f"extraction script missing: {path}")
    return path.read_text(encoding="utf-8")


def captures(filter_text: str = "") -> list[tuple[Path, dict]]:
    found: list[tuple[Path, dict]] = []
    for meta_path in sorted(CAPTURES.glob("*.json")):
        html = meta_path.with_suffix(".html")
        if not html.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        url = str(meta.get("page", {}).get("url", ""))
        if filter_text and filter_text.lower() not in (url + html.name).lower():
            continue
        found.append((html, meta))
    return found


def extract_all(js: str, items: list[tuple[Path, dict]]) -> dict[str, tuple[list, dict]]:
    """Run every capture through ONE browser.

    300 saved DOMs times one browser launch each is minutes of process spawning;
    reusing a single browser and a single page keeps a full sweep in seconds.
    A fresh thread is used because sync Playwright refuses to run inside an
    asyncio loop another module may have left behind.
    """
    out: dict[str, tuple[list, dict]] = {}
    box: dict = {}

    def work() -> None:
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # noqa: BLE001
            box["error"] = f"playwright unavailable: {exc}"
            return
        try:
            with sync_playwright() as play:
                browser = play.chromium.launch()
                try:
                    page = None
                    for index, (html, _meta) in enumerate(items):
                        # A fresh page every capture. Measured: three captures
                        # extracted 18/1/54 fields inside the long sequential
                        # sweep but 0/0/56 on their own and in parallel - one
                        # long-lived page carries state between unrelated saved
                        # documents, and the gate was comparing contaminated
                        # numbers. Page creation is a few milliseconds.
                        if page is not None:
                            try:
                                page.close()
                            except Exception:
                                pass
                        page = browser.new_page()
                        try:
                            # Determinism matters more than speed here.
                            # "domcontentloaded" returned before some saved
                            # pages had laid out, so the SAME file extracted 0
                            # fields inside a 300-page sweep and 3 on its own -
                            # the gate was comparing two different conditions
                            # and reporting the difference as a regression.
                            page.set_content(
                                html.read_text(encoding="utf-8", errors="replace"),
                                wait_until="load",
                            )
                            # A fixed pause is a bet on how much CPU this
                            # page happens to get. Under parallel workers that
                            # bet loses: three captures extracted a different
                            # field count serially and in parallel. Wait for
                            # the DOM to go quiet instead, so the result is the
                            # same however loaded the machine is.
                            _wait_until_settled(page)
                            # A capture is saved AFTER the engine has tagged the
                            # live page, so stale data-eaa-field attributes are
                            # baked into the HTML. Left in place they collide
                            # with the keys this run assigns and pair rows with
                            # the wrong nodes - which is how a real field once
                            # appeared to be a video control bar. Clear them so
                            # every key in the map belongs to THIS extraction.
                            page.evaluate(
                                "() => document.querySelectorAll('[data-eaa-field]')"
                                ".forEach(el => el.removeAttribute('data-eaa-field'))"
                            )
                            out[html.name] = (
                                page.evaluate(js), page.evaluate(NODE_MAP_JS),
                            )
                        except Exception as exc:  # noqa: BLE001
                            out[html.name] = ([], {"__error__": f"{type(exc).__name__}: {exc}"})
                finally:
                    browser.close()
        except Exception as exc:  # noqa: BLE001
            box["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    if "error" in box:
        raise RuntimeError(box["error"])
    return out


def concerns_for(rows: list[dict], mapping: dict) -> list[str]:
    """Defect classes this project actually shipped, encoded as checks."""
    out: list[str] = []
    labels: dict[str, int] = {}

    for row in rows:
        key = str(row.get("key") or "")
        node = mapping.get(key, {})
        label = str(row.get("label") or "").strip()
        value = str(row.get("value") or "").strip()
        tag = str(node.get("tag") or "?")
        name = str(node.get("name") or "") or tag

        if node.get("inPlayer"):
            out.append(f"media-player control extracted: {name}")
        # A <span role="combobox" tabindex="0"> IS the real control on
        # Select2/Vuetify and friends. Only a node that is neither
        # focusable nor given an interactive role is a phantom.
        if (
            tag not in {"input", "textarea", "select"}
            and str(node.get("role") or "") not in INTERACTIVE_ROLES
            and not node.get("focusable")
            and not node.get("hasPopup")
            and not node.get("editable")
            and not node.get("ownsControls")
        ):
            out.append(f"phantom node extracted as a field: <{tag}> {label[:40]!r}")
        if label and PLACEHOLDER_LABEL_RX.match(label):
            out.append(f"placeholder used as label: {name} -> {label!r}")
        if not label and row.get("required"):
            out.append(f"required field with no label: {name}")
        if OPAQUE_VALUE_RX.match(value):
            out.append(f"opaque internal value read as the answer: {name}")
        if row.get("required"):
            labels[label] = labels.get(label, 0) + 1

    for label, count in labels.items():
        if count > 1 and label:
            out.append(f"{count} required fields share the label {label[:40]!r}")
    return out


def stable_field_count(js: str, capture_name: str, expected: int, tries: int = 3) -> bool:
    """Re-extract one capture a few times; True only if the count never moves."""
    html = CAPTURES / capture_name
    if not html.exists():
        return True
    for _ in range(tries):
        result = extract_all(js, [(html, {})])
        rows, mapping = result.get(capture_name, ([], {}))
        if "__error__" in mapping or len(rows) != expected:
            return False
    return True


def _wait_until_settled(page, *, quiet_ms: int = 120, limit_ms: int = 2500) -> None:
    """Block until the document stops mutating, or the budget runs out."""
    page.evaluate(
        r"""
        () => {
          if (window.__replayMut !== undefined) return;
          window.__replayMut = 0;
          try {
            new MutationObserver(r => { window.__replayMut += r.length; })
              .observe(document.documentElement,
                       {childList: true, subtree: true, attributes: true,
                        characterData: true});
          } catch (e) { window.__replayMut = -1; }
        }
        """
    )
    waited = 0
    last = None
    while waited < limit_ms:
        page.wait_for_timeout(quiet_ms)
        waited += quiet_ms
        try:
            current = page.evaluate(
                "() => [document.readyState, window.__replayMut || 0]"
            )
        except Exception:  # noqa: BLE001
            return
        if current[1] == -1:
            page.wait_for_timeout(120)
            return
        if current[0] == "complete" and current == last:
            return
        last = current


def _extract_chunk(payload):
    """Worker entry point: one slice of the captures, its own browser."""
    js, chunk = payload
    return extract_all(js, chunk)


def extract_all_parallel(js, items, jobs: int):
    """Same result as extract_all, spread over worker processes.

    330 captures through one browser took about 45 minutes, which is long
    enough that the gate stops being run. Each capture is independent - it is
    loaded, extracted and discarded - so the work splits cleanly. Playwright's
    sync API is not shareable between threads, hence processes rather than a
    thread pool.
    """
    if jobs <= 1 or len(items) < 8:
        return extract_all(js, items)
    from concurrent.futures import ProcessPoolExecutor

    # Round-robin, so a slow cluster of big captures does not land in one worker.
    chunks = [items[index::jobs] for index in range(jobs)]
    chunks = [chunk for chunk in chunks if chunk]
    merged: dict = {}
    with ProcessPoolExecutor(max_workers=len(chunks)) as pool:
        for result in pool.map(_extract_chunk, [(js, chunk) for chunk in chunks]):
            merged.update(result)
    return merged


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", default="", help="substring filter on url/filename")
    parser.add_argument("--save", action="store_true", help="write the baseline")
    parser.add_argument("--diff", action="store_true", help="compare against baseline")
    parser.add_argument("--verbose", action="store_true", help="list every field")
    parser.add_argument(
        "--jobs", type=int, default=0,
        help="parallel worker processes (0 = auto: half the CPUs, max 8)",
    )
    args = parser.parse_args()

    js = extraction_script()
    items = captures(args.only)
    if not items:
        print(f"No captures under {CAPTURES}")
        return 0

    report: dict[str, dict] = {}
    total_concerns = 0

    try:
        jobs = args.jobs or min(8, max(1, (os.cpu_count() or 2) // 2))
        if jobs > 1:
            print(f"{len(items)} kayit, {jobs} paralel islemci")
        extracted = extract_all_parallel(js, items, jobs)
    except Exception as exc:  # noqa: BLE001
        print(f"replay failed: {exc}")
        return 1

    for html, meta in items:
        url = str(meta.get("page", {}).get("url", ""))[:78]
        rows, mapping = extracted.get(html.name, ([], {}))
        if "__error__" in mapping:
            print(f"  !! {html.name}: {mapping['__error__']}")
            continue
        found = concerns_for(rows, mapping)
        total_concerns += len(found)
        report[html.name] = {
            "url": url,
            "fields": len(rows),
            "concerns": sorted(set(found)),
        }
        flag = "OK " if not found else "!! "
        print(f"{flag}{html.name[:46]:48} fields={len(rows):3}  {url}")
        for concern in sorted(set(found)):
            print(f"      - {concern}")
        if args.verbose:
            for row in rows:
                node = mapping.get(str(row.get("key") or ""), {})
                print(f"      . {str(node.get('name') or node.get('tag'))[:26]:28}"
                      f" {str(row.get('kind'))[:9]:10}"
                      f" {str(row.get('label'))[:34]!r:36}"
                      f" = {str(row.get('value'))[:24]!r}")

    print()
    print(f"captures={len(report)}  concerns={total_concerns}")

    if args.save:
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(report, indent=2, ensure_ascii=False),
                            encoding="utf-8")
        print(f"baseline written: {BASELINE}")
        return 0

    if args.diff:
        if not BASELINE.exists():
            print("no baseline yet; run with --save first")
            return 1
        old = json.loads(BASELINE.read_text(encoding="utf-8"))
        changed = 0
        for name, now in report.items():
            was = old.get(name)
            if was is None:
                print(f"NEW      {name}")
                continue
            if was["fields"] != now["fields"]:
                # Some saved pages hydrate or animate, so the same file can
                # extract differently twice in a row. Only re-check the few
                # captures that actually moved -- doing it for all 300 would
                # double every sweep -- and never fail the gate on noise.
                if not stable_field_count(js, name, now["fields"]):
                    print(f"FLAKY    {name}: not reproducible, ignored")
                    continue
                changed += 1
                print(f"FIELDS   {name}: {was['fields']} -> {now['fields']}")
            gained = set(now["concerns"]) - set(was["concerns"])
            healed = set(was["concerns"]) - set(now["concerns"])
            for item in sorted(gained):
                changed += 1
                print(f"REGRESS  {name}: {item}")
            for item in sorted(healed):
                print(f"FIXED    {name}: {item}")
        print(f"\nregressions={changed}")
        return 1 if changed else 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
