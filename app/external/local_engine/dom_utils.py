from __future__ import annotations
from .probe.vendor_frames import app_frames

import base64
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Pattern, Protocol

from playwright.sync_api import Frame, Locator, Page

from .utils import normalize_text
from ... import obs
from .probe.deep_dom import deep_script, eval_deep, live_scopes
from .probe.text import deep_page_text


class LocatorScope(Protocol):
    url: str

    def locator(self, selector: str) -> Locator: ...


@dataclass(slots=True)
class ClickableMatch:
    locator: Locator
    name: str
    score: float
    frame_url: str


def iter_scopes(page: Page) -> list[Page | Frame]:
    scopes: list[Page | Frame] = [page]
    scopes.extend(frame for frame in app_frames(page) if frame is not page.main_frame)
    return scopes


def _compile_patterns(patterns: str | Pattern[str] | Iterable[str | Pattern[str]]) -> list[Pattern[str]]:
    if isinstance(patterns, (str, re.Pattern)):
        patterns = [patterns]
    result: list[Pattern[str]] = []
    for pattern in patterns:
        result.append(re.compile(pattern, re.I) if isinstance(pattern, str) else pattern)
    return result


def find_clickable(
    page: Page,
    patterns: str | Pattern[str] | Iterable[str | Pattern[str]],
    *,
    exclude: Iterable[str | Pattern[str]] = (),
    min_x_ratio: float | None = None,
    max_x_ratio: float | None = None,
    min_y: float | None = None,
    max_y: float | None = None,
    prefer_bottom: bool = False,
    skip_navigation: bool = False,
    # An href-less <a class="...-button primary-btn"> is a script-wired button:
    # bp's Review step ends in <a class="form-submit-button ... primary-btn">
    # Submit application</a>, invisible to this search -- three finished
    # applications stopped as "no Submit button" (2026-11-04..06).
    selector: str = ("button, a[href], input[type=submit], input[type=button], [role=button], "
                     # UKG (UltiPro) draws "Apply now" as <ukg-button>: no
                     # button, no role, no tabindex (Martin Sprocket, 2026-12-25).
                     'a[class*="btn" i], a[class*="button" i], ukg-button'),
) -> Locator | None:
    """Find a visible enabled clickable using text/aria/title/value separately.

    This intentionally does not concatenate inner text and aria-label. LinkedIn
    frequently renders text="Apply" with aria-label="Apply to <company>"; joining
    them produces the broken string "Apply Apply to ...".
    """

    include_patterns = _compile_patterns(patterns)
    exclude_patterns = _compile_patterns(exclude)
    viewport = page.viewport_size or {
        "width": int(page.evaluate("() => innerWidth")),
        "height": int(page.evaluate("() => innerHeight")),
    }
    width = max(1, int(viewport["width"]))

    matches: list[ClickableMatch] = []
    for scope in live_scopes(page):
        # ONE round trip per scope, not six per element.
        #
        # This loop used to call is_visible(), is_enabled(), bounding_box(),
        # five attribute getters and an evaluate() on every candidate, up to
        # 600 candidates per frame. Each of those is a separate call into the
        # browser, so a CMP-heavy careers page with a few iframes spent over
        # twelve seconds here - measured in a live run as
        # "landing cookie/security precheck: 12663ms".
        #
        # The DOM read is now a single script that returns exactly the same
        # facts, and every filtering and scoring decision below is unchanged.
        try:
            rows = eval_deep(
                scope,
                r"""
                (args) => {
                  const [selector, limit] = args;
                  const NS = window.__EAA;
                  const out = [];
                  // THE BUTTON THAT ENDS AN APPLICATION CAN BE IN A SHADOW ROOT.
                  //
                  // This scan used document.querySelectorAll, which stops at
                  // every shadow boundary. On SmartRecruiters the light tree
                  // holds no buttons at all, so a completed application --
                  // every field answered, the coverage gate clean -- ended with
                  // "Güvenilir Apply/Continue/Next/Submit butonu bulunamadı"
                  // while its Next button sat on screen.
                  //
                  // The match is handed back by a stamped attribute rather than
                  // by position. Playwright's own selector engine pierces open
                  // shadow roots, so its nth() enumerates a different set than
                  // a light-DOM scan does, and on any web-component page the
                  // index returned here addressed the wrong control.
                  // An open calendar's arrows turn its month, never the form.
                  const nodes = NS.deepQueryAll(selector).filter(el => {
                    const cal = NS.closestDeep(el, '[class*="calendar" i],[class*="datepicker" i],[class*="date-picker" i]');
                    return !cal || cal.querySelectorAll('input,select,textarea').length > 2;
                  });
                  // Behind an open modal nothing is clickable: the overlay
                  // intercepts it, and a forced click lands on the backdrop
                  // and closes the dialog (js/deep_dom.js, surface()).
                  const S = NS.surface();
                  // A SCAN MUST NOT KILL THE LOCATOR THE LAST SCAN RETURNED.
                  // Every call wiped every marker and numbered from c0 again,
                  // so a Next button found, then a second find_clickable
                  // before the press, left the first locator pointing at a
                  // different control or at nothing -- "waiting for
                  // [data-eaa-click=c31]" for 8 s (Capgemini). Keys are per
                  // call and a node keeps its last few, space separated.
                  const call = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
                  // The cap counts LIVE candidates, not nodes: R&S mounts
                  // hundreds of hidden option buttons (titles, citizenships)
                  // before the step's Weiter, which fell past node 600 and the
                  // run pressed a nameless button instead (2026-12-11).
                  for (let i = 0; i < nodes.length && out.length < limit; i++) {
                    const el = nodes[i];
                    const style = getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden'
                        || style.opacity === '0') continue;
                    if (el.disabled) continue;
                    if (el.getAttribute('aria-disabled') === 'true') continue;
                    const r = el.getBoundingClientRect();
                    if (!(r.width > 0 && r.height > 0)) continue;
                    if (S && NS.inert(el, S)) continue;
                    const clean = v => String(v == null ? '' : v)
                      .replace(/\s+/g, ' ').trim();
                    const variants = [];
                    for (const v of [NS.actionText(el), el.getAttribute('aria-label'),
                                     el.getAttribute('title'),
                                     el.getAttribute('value'),
                                     el.getAttribute('name')]) {
                      const c = clean(v);
                      if (c && !variants.includes(c)) variants.push(c);
                    }
                    if (!variants.length) continue;
                    // Site navigation is not part of any one application.
                    // Workday's header carries "Search for Jobs", "Sign In"
                    // and "Introduce Yourself"; the engine kept pressing them
                    // as if they were this job's Apply button. A sticky apply
                    // bar lives in <header>, so only real nav landmarks count.
                    const inNav = !!NS.closestDeep(
                      el, 'nav,[role="navigation"],[role="menubar"],footer,[role="contentinfo"]'
                    );
                    const key = 'c' + call + '_' + i;
                    const kept = String(el.getAttribute('data-eaa-click') || '')
                      .split(/\s+/).filter(Boolean).slice(-5);
                    el.setAttribute('data-eaa-click', [...kept, key].join(' '));
                    out.push({
                      index: i, key: key, x: r.x, y: r.y, variants: variants,
                      inNav: inNav,
                      isButton: /^(?:UKG-)?BUTTON$/.test(el.tagName)
                                || el.getAttribute('role') === 'button',
                    });
                  }
                  return out;
                }
                """,
                [selector, 2000],
                default=[],
            )
        except Exception:
            rows = []

        for row in rows or []:
            box_x = float(row.get("x") or 0.0)
            box_y = float(row.get("y") or 0.0)
            x_ratio = box_x / width
            if min_x_ratio is not None and x_ratio < min_x_ratio:
                continue
            if max_x_ratio is not None and x_ratio > max_x_ratio:
                continue
            if min_y is not None and box_y < min_y:
                continue
            if max_y is not None and box_y > max_y:
                continue

            if skip_navigation and row.get("inNav"):
                continue
            # An arrow is not part of the name: UCSD's "Create Account \u25ba" matched
            # no pattern anchored at the end (2026-12-24).
            variants = [re.sub(r"[\s\u2190-\u21ff\u25a0-\u25ff\u2794-\u27bf\u00bb\u203a]+$", "", str(v)) or str(v)
                        for v in (row.get("variants") or [])]
            # "Don\u2019t have an account yet?" is typed with a curly apostrophe
            # as often as a straight one (SAP/Gigya, 2026-12-27).
            variants = [re.sub(r"[\u2018\u2019\u02bc]", "'", v) for v in variants]
            if not variants:
                continue
            if any(pattern.search(value) for pattern in exclude_patterns for value in variants):
                continue

            best_score = -1.0
            best_name = ""
            for value in variants:
                for pattern in include_patterns:
                    match = pattern.search(value)
                    if not match:
                        continue
                    exact = match.start() == 0 and match.end() == len(value)
                    visible_text_bonus = 35 if value == variants[0] else 0
                    exact_bonus = 60 if exact else 25
                    role_bonus = 15 if row.get("isButton") else 0
                    position_bonus = box_y / 100 if prefer_bottom else -box_y / 1000
                    score = 100 + visible_text_bonus + exact_bonus + role_bonus + position_bonus
                    if score > best_score:
                        best_score = score
                        best_name = value

            if best_score >= 0:
                matches.append(
                    ClickableMatch(
                        locator=scope.locator(
                            f'[data-eaa-click~="{row.get("key")}"]'
                        ).first,
                        name=best_name,
                        score=best_score,
                        frame_url=getattr(scope, "url", ""),
                    )
                )

    matches.sort(key=lambda item: item.score, reverse=True)
    return matches[0].locator if matches else None


#: What is really under the point a forced click would use.
_ELEMENT_AT_POINT_JS = r"""
el => {
  const r = el.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0)) return {degenerate: true};
  const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  if (!hit) return {degenerate: true};
  if (hit === el || el.contains(hit) || hit.contains(el)) return {same: true};
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  let named = hit;
  for (let i = 0; i < 3 && named; i++, named = named.parentElement) {
    const t = clean(named.innerText || named.textContent
      || named.getAttribute('aria-label'));
    if (t && t.length <= 80) return {name: t, tag: named.tagName.toLowerCase()};
  }
  return {name: '', tag: hit.tagName.toLowerCase()};
}
"""


#: The control's own name, the way a person reads it off the screen.
_OWN_NAME_JS = r"""
el => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  return clean(el.getAttribute('aria-label') || el.innerText || el.textContent
    || el.getAttribute('title') || el.value || '');
}
"""


#: The applicant's account is never deleted by this program. A plain "Delete"
#: (a history row's own button) counts only inside a box about the account.
_ACCOUNT_DELETION_JS = r"""el => {
  const node = el.closest('button,a,[role=button],input') || el;
  const own = String(node.innerText || node.value || node.getAttribute('aria-label') || '').trim();
  const rx = /\b(?:delete|deactivate|close|remove)\s+(?:my |your |this )?(?:account|profile)\b|\b(?:konto|profil)\s+l[oö]schen\b|supprimer (?:mon|le) (?:compte|profil)|hesab[ıi]m?[ıi]? (?:sil|kapat)/i;
  if (own.length < 80 && rx.test(own)) return own;
  if (!/^(?:yes,? )?(?:delete|deactivate|confirm|yes)$/i.test(own)) return '';
  const box = node.closest('[role=dialog],dialog,[class*=modal i],form');
  return box && rx.test(String(box.innerText || '').slice(0, 1500)) ? own : '';
}"""


def _refuse_account_deletion(locator: Locator) -> None:
    try:
        named = str(locator.evaluate(_ACCOUNT_DELETION_JS, timeout=1_000) or "")
    except Exception:  # noqa: BLE001 - unreadable: the click reports it
        return
    if named:
        obs.event("action.account_deletion_refused", level="WARNING", label=named[:60])
        raise RuntimeError(f"Hesap silme düğmesine basılmaz: {named[:60]}")


def safe_click(locator: Locator, *, timeout: int = 8_000) -> None:
    # click() already scrolls when needed. A separate unbounded scroll wait
    # doubled the cost of stale/hidden targets before any click was attempted.
    _refuse_click_behind_dialog(locator)
    _refuse_account_deletion(locator)
    # A LINK THAT LEAVES THE BROWSER IS NOT AN APPLY STEP. AXSWISE's page has
    # "jobs@approach-cyber.com"; the supervisor picked it and Brave asked to
    # open a mail app ("Open Pick an app?"), a system dialog the run cannot
    # answer. mailto:/tel:/custom schemes are never clicked.
    try:
        href = str(locator.evaluate("el => (el.closest('a[href]') || el).getAttribute('href') || ''") or "")
    except Exception:  # noqa: BLE001
        href = ""
    scheme = href.split(":", 1)[0].strip().casefold() if ":" in href else ""
    if scheme and scheme not in {"http", "https", "javascript", "about", "blob", "data"}:
        raise RuntimeError(f"Tarayıcı dışı bağlantıya tıklanmaz: {href[:80]}")
    # A CLICK THAT LANDED IS DONE. Playwright's click() waits for the
    # navigation it starts. Michael Page's "Jetzt bewerben" POSTs for longer than
    # 8 s: the log read "click action done / waiting for scheduled navigations
    # to finish", then TimeoutError -- and this fallback took that for a missed
    # click, so it either forced a SECOND press of a submit or raised out of a
    # run whose application had gone through ("Bewerbung erfolgreich"). The
    # engine froze on screen right after "[SS] Submit öncesi ekran". Callers
    # (click_and_wait) own the wait for what the click caused.
    try:
        locator.click(timeout=timeout, no_wait_after=True)
        return
    except Exception as _obs_exc:
        if "click action done" in str(_obs_exc):
            return
        obs.swallowed(_obs_exc, "safe_click")
        failure = _obs_exc
    # THE TARGET IS GONE. A re-render or a navigation removed it -- on Oracle
    # the applicant pressed Next by hand while the engine sat in this wait --
    # and forcing a click on nothing cost another 1.5 s + 8 s before failing
    # the same way. Report it now.
    try:
        vanished = locator.count() == 0
    except Exception:  # noqa: BLE001 - cannot tell: keep the old path
        vanished = False
    if vanished:
        raise failure
    _refuse_force_onto_a_way_out(locator)
    try:
        locator.click(timeout=timeout, force=True)
    except Exception as exc:  # noqa: BLE001
        # A PAGE THAT CANNOT SCROLL. A closed cookie window left its body
        # position:fixed: Save stood 1700px below the screen and no mouse point
        # reached it (2026-12-26). A drawn, enabled control is pressed by itself.
        if "outside of the viewport" not in str(exc) or not locator.is_visible() or not locator.is_enabled():
            raise
        obs.event("click.offscreen_pressed")
        locator.evaluate("el => { setTimeout(() => el.click(), 0); }")


def clear_of_cover(locator: Locator) -> None:
    """Before a forced click: bring the control out from under a sticky bar.

    A forced click presses a POINT. Kyndryl's phone-code box had scrolled to
    just under the site's fixed menu; the press opened "Join Talent Community"
    and the application was gone (2026-12-25). Still a foreign link there
    after centring: raise, nothing is pressed.
    """
    probe = r"""(el, centre) => {
      if (centre) el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
      const r = el.getBoundingClientRect();
      if (r.width < 1 || r.height < 1) return '';
      const hit = el.getRootNode().elementFromPoint?.(r.left + r.width / 2, r.top + r.height / 2);
      // Off screen: the browser would scroll it just into view, under the bar.
      if (!hit) return 'offscreen';
      if (hit === el || el.contains(hit) || hit.contains(el)) return '';
      const link = hit.closest?.('a[href]');
      return link && !link.contains(el) && !el.contains(link)
        && !/^(?:#|javascript:)/i.test(link.getAttribute('href') || '') ? 'link' : 'covered';
    }"""
    try:
        covered = str(locator.evaluate(probe, False) or "")
        if covered:
            covered = str(locator.evaluate(probe, True) or "")
    except Exception as exc:  # noqa: BLE001 - cannot tell: the click decides
        obs.swallowed(exc, "clear_of_cover")
        return
    if covered == "link":
        raise RuntimeError("Kontrolün üstünde sitenin başka bağlantısı duruyor; tıklanmadı.")


#: The open modal's name when this control sits behind it, else "".
_BEHIND_DIALOG_JS = r"""
els => {
  const E = window.__EAA;
  const S = E.surface();
  return els.slice(0, 1).map(el =>
    (S && E.inert(el, S)) ? (E.surfaceLabel(S) || 'dialog') : '');
}
"""


def _refuse_click_behind_dialog(locator: Locator) -> None:
    """A control behind an open modal cannot be clicked, so do not try.

    Playwright waits the whole timeout for a click the overlay intercepts,
    and the forced retry below then clicks the POINT -- the modal's backdrop,
    and a backdrop click dismisses the dialog. Measured on
    reteinformaticalavoro: 8 s per attempt, and every attempt closed the CV
    upload dialog the previous Apply click had opened. Refused in one
    evaluate, with the exception type the force veto already raises, so a
    caller that survives that one survives this.
    """
    try:
        # evaluate_all never waits: a target that is not in the DOM (yet, or
        # any more) is the click's to report, and waiting here first cost
        # 800 ms on every stale locator.
        found = locator.evaluate_all(deep_script(_BEHIND_DIALOG_JS)) or []
        dialog = str(found[0] or "") if found else ""
    except Exception as _obs_exc:  # noqa: BLE001 - cannot tell: click as before
        obs.swallowed(_obs_exc, "safe_click.behind_dialog")
        return
    if dialog:
        obs.event("click.behind_dialog", level="WARNING", dialog=dialog[:80])
        raise RuntimeError(
            f"Kontrol açık dialogun arkasında, tıklanmadı: {dialog[:60]!r}"
        )


#: WHY THERE IS NO BLANKET PRE-CLICK VETO HERE.
#:
#: There was one for a few hours: `safe_click` read the target's own name and
#: refused anything the shared decoy vocabulary matched. It was aimed at
#: Workday clicking "Back to Job Posting", and it took the rest of the engine
#: with it -- "Sign In" is in that vocabulary, so the account flow that
#: legitimately signs in raised
#:
#:     RuntimeError: Bu kontrol başvurudan çıkarıyor, tıklanmadı: 'Sign In'
#:
#: out of a function sixteen call sites use. Nothing caught it, so a
#: SuccessFactors application died as an unhandled error and the run moved to
#: the next advert without a word. Two adverts in a row were lost that way.
#:
#: This is the same mistake as the identity guard that went on to refuse
#: Workday's own radio group: a rule written for one page, applied everywhere,
#: at the lowest level, where a refusal is indistinguishable from a crash.
#: Choosing a target is where a decoy is refused -- the adapters and the
#: injected scans already do it. Below is the only exception, and it is not a
#: veto on what you MEANT to click; it is a veto on `force=True` delivering
#: the click somewhere else entirely.


def _refuse_force_onto_a_way_out(locator: Locator) -> None:
    """`force=True` clicks a POINT, not the element you named.

    Playwright refuses the ordinary click precisely when the element cannot
    receive the event -- covered, detached, zero-sized. Forcing then sends the
    click to whatever really occupies that point, and the engine records it as
    a click on the control it asked for.

    On Workday's My Information step that neighbour is "Back to Job Posting",
    which sits at the top-left of the form card. Three consecutive live runs
    filled the page correctly, forced one click on a control the framework had
    just replaced, and left for the job posting -- after which the phone block
    did not exist and a finished form reported "Alan DOM'dan kayboldu".

    A cover is still forced through, which is what force is for. Only a way OUT
    of the application is refused, using the same vocabulary every adapter and
    injected scan already reads.
    """
    try:
        from .action_words import is_decoy, is_non_application
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "safe_click.vocabulary")
        return
    try:
        info = locator.evaluate(_ELEMENT_AT_POINT_JS, timeout=1_500) or {}
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "safe_click.element_at_point")
        return
    if info.get("same") or info.get("degenerate"):
        return
    name = " ".join(str(info.get("name") or "").split())
    if not name:
        return
    if is_decoy(name) or is_non_application(name):
        obs.event(
            "click.force_refused_way_out",
            level="WARNING", under=name[:80], tag=str(info.get("tag") or "")[:12],
        )
        raise RuntimeError(
            f"Zorlanan tıklama uygulamadan çıkaracaktı: {name[:60]!r}"
        )


def _window_minimized(page: Page) -> bool:
    """Is the window holding this page minimised? False when it cannot tell."""
    try:
        session = page.context.new_cdp_session(page)
        try:
            target = session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
        finally:
            session.detach()
        browser = page.context.browser
        if browser is None:
            return False
        bsession = browser.new_browser_cdp_session()
        try:
            state = bsession.send("Browser.getWindowForTarget", {"targetId": target})["bounds"].get("windowState")
        finally:
            bsession.detach()
        return str(state or "") == "minimized"
    except Exception as _obs_exc:  # noqa: BLE001 - advisory only
        obs.swallowed(_obs_exc, "capture_png.window_state")
        return False


def capture_png(page: Page, path: str, *, full_page: bool = True) -> bool:
    """Photograph the page without waiting for its web fonts.

    `page.screenshot` waits for `document.fonts.ready` first. Oracle's
    candidate site was mid-navigation with its icon font still loading, and
    the capture before Next took 6 s, failed, took the viewport fallback and
    failed again: 12 s frozen on a Next, long enough that the applicant
    pressed it by hand. The DevTools capture reads what is painted and
    returns. Playwright's own capture stays as the fallback.
    """
    # A MINIMISED WINDOW PAINTS NOTHING, AND THE CAPTURE NEVER RETURNS. The
    # browser sits minimised under a full-screen game; Page.captureScreenshot
    # then has no timeout and froze the engine 3 minutes before each Next
    # (Nokia, MEGA, Nordea, Antwerp Space: HUNG). Measured on a separate
    # Chromium: minimised -> the call did not return in 40 s.
    if _window_minimized(page):
        return False
    # THE DEVTOOLS CAPTURE HAS NO DEADLINE, EVEN IN A NORMAL WINDOW. Dexcom
    # (Workday via Indeed, 2026-11-28): the capture before Submit never
    # returned, HUNG after 184 s, the filled application was lost. Only
    # Playwright's own capture is bounded: a slow page costs 4 s and a
    # missing picture, never the job.
    try:
        page.screenshot(path=str(path), full_page=full_page, timeout=4_000, animations="disabled")
        return True
    except Exception as _obs_exc:  # noqa: BLE001 - evidence, never fatal
        obs.swallowed(_obs_exc, "capture_png.bounded")
        return False
    try:
        session = page.context.new_cdp_session(page)
        try:
            params: dict = {"format": "png", "captureBeyondViewport": bool(full_page)}
            if full_page:
                size = session.send("Page.getLayoutMetrics").get("cssContentSize") or {}
                width = float(size.get("width") or 0)
                height = min(float(size.get("height") or 0), 16_000.0)
                if width > 0 and height > 0:
                    params["clip"] = {
                        "x": 0, "y": 0, "width": width, "height": height, "scale": 1,
                    }
            data = session.send("Page.captureScreenshot", params).get("data") or ""
        finally:
            session.detach()
        if data:
            Path(path).write_bytes(base64.b64decode(data))
            return True
    except Exception as _obs_exc:  # noqa: BLE001 - fall back to Playwright
        obs.swallowed(_obs_exc, "capture_png.cdp")
    try:
        page.screenshot(path=str(path), full_page=full_page, timeout=2_500)
        return True
    except Exception as _obs_exc:  # noqa: BLE001 - evidence, never fatal
        obs.swallowed(_obs_exc, "capture_png")
        return False


def page_text(page: Page, *, limit: int = 120_000) -> str:
    """Visible text of the top document, shadow roots included.

    ``inner_text`` walks the light tree only.  On an ATS that renders its form
    inside web components it returns the page furniture and none of the
    questions, which is what every text-based classifier downstream then judged
    the page by.
    """
    text = deep_page_text(page, limit)
    if text:
        return text
    try:
        return str(page.locator("body").inner_text(timeout=4_000) or "")[:limit]
    except Exception:
        return ""


EMAIL_MARKERS = (
    "code sent to your email", "code to your email", "emailed you a code",
    "enter the code we sent", "enter the code sent", "email with a code",
    "verification code", "check your email", "email verification",
    # join.com magic link: "Wir haben Ihnen einen sicheren Anmeldelink gesendet".
    "anmeldelink", "prufen sie ihren posteingang", "magic link", "sign in link",
    "we sent you a link", "check your inbox",
    # Genmab (Phenom): "We've emailed a one-time link to <email>. Click on the link"
    "one time link", "one-time link", "emailed a one time link", "emailed a one-time link", "emailed you a link", "we ve emailed you",
    "sent a one time link", "sent you a one time", "click the link we sent", "click on the link in the email",
    "verify your email", "dogrulama kodu", "bestatigungscode",
    "bestatigen sie ihre e mail", "e mail bestatigen",
    "verifiez votre e mail", "verifica la tua email",
    "verifique su correo", "controleer uw e mail",
    # Stema (IT): "Tutto fatto! Controlla la tua email! Ti e stato inviato un
    # link per creare il tuo account"; the wall was left waiting with the
    # link in the inbox. Teamtailor (ES): "Verifica tu correo electronico".
    "controlla la tua email", "controlla la tua casella", "ti e stato inviato un link",
    "verifica tu correo", "revisa tu correo", "te hemos enviado un correo",
    "consultez votre boite", "verifique seu e mail", "sprawdz swoja skrzynke",
    # Peoplise (TR): "E-posta adresine bir link yolladık": the first form was sent again.
    "e posta adresine bir link", "e posta adresinize bir link", "e posta adresine bir baglanti", "e posta adresinize bir baglanti",
    "kontrollera din e post", "tjek din e mail",
    "bekraeft din e mail", "bekræft din e mail",
    "verifiera din e post", "vahvista sahkopostisi",
    # "Verification code" in the other languages (Academic Work, 2026-12-25).
    "verifieringskod", "bekraeftelseskode", "bekræftelseskode", "bekreftelseskode", "verifiseringskode",
    "vahvistuskoodi", "kod weryfikacyjny", "overovaci kod", "codice di verifica", "code de verification",
    "codigo de verificacion", "codigo de verificacao", "cod de verificare", "ellenorzo kod",
)

TWO_FACTOR_MARKERS = (
    "two factor", "2fa", "authenticator code", "one time password",
    "zwei faktor", "zweistufige verifizierung",
    "code d authentification", "codice di autenticazione",
    "codigo de autenticacion", "verificatiecode",
)

STRONG_CAPTCHA_MARKERS = (
    "verify you are human", "prove you are human", "i am not a robot",
    # Cloudflare's interstitial (moovijob): a bot check, not a page to work.
    "performing security verification", "verifies you are not a bot",
    "checking if the site connection is secure", "checking your browser before accessing",
    "i'm not a robot", "complete the captcha", "security challenge",
    "drag the slider", "slide to verify", "drag the puzzle piece",
    "complete the puzzle", "move the slider", "verification puzzle",
    "please drag the element", "drag the element to the place",
    "move the element to the place",
    "robot olmadiginizi", "ich bin kein roboter", "bestatigen sie dass sie ein mensch",
    "je ne suis pas un robot", "non sono un robot", "no soy un robot",
    "ik ben geen robot", "nie jestem robotem", "nao sou um robo",
    "jag ar inte en robot", "jeg er ikke en robot", "en ole robotti",
)


def _marker_pattern(markers: Iterable[str]) -> Pattern[str]:
    """Word-bounded alternation over markers, in normalised form.

    V112 "2FA" IS THREE CHARACTERS AND `in` HAS NO WORD BOUNDARIES.

    A plain substring test made "2fa" match inside any random token, and the
    text this classifier is handed is full of them: base64 player blobs, minified
    bundles, percent-encoded URLs where "%2Fapi" normalises to "2fapi". One real
    run stopped on a Recruitee application form and reported ``two_factor``
    because a YouTube embed on the page carried ~118 KB of base64 in which "2fa"
    happened to appear. The markers are phrases meant to be read; they are
    matched as whole words now.

    The markers are also pushed through ``normalize_text`` so entries written
    with their native diacritics ("bekræft din e mail") can still match text
    that the same function has already folded to ASCII, and each space inside a
    marker matches any run of punctuation: ``normalize_text`` keeps hyphens, so
    a page saying "two-factor", "one-time password" or "e-mail bestätigen" was
    never matched by the space-separated markers written here.
    """
    parts = sorted({normalize_text(marker) for marker in markers if normalize_text(marker)})
    alternatives = [
        r"[^a-z0-9]+".join(re.escape(word) for word in part.split(" "))
        for part in parts
    ]
    return re.compile(
        r"(?<![a-z0-9])(?:" + "|".join(alternatives) + r")(?![a-z0-9])"
    )


#: Loose phrases an advert also says ("we will contact you by email, please
#: check your email including junk folders" -- NHS Scotland, 2026-11-05: four
#: job pages were taken for verification walls and waited 4 minutes each). They
#: make a wall only on a short page; the strong markers stand anywhere.
WEAK_EMAIL_MARKERS = ("check your email", "check your inbox", "e mail bestatigen", "email verification")
_EMAIL_RE = _marker_pattern(tuple(m for m in EMAIL_MARKERS if m not in WEAK_EMAIL_MARKERS))
_WEAK_EMAIL_RE = _marker_pattern(WEAK_EMAIL_MARKERS)
#: A verification page is a few sentences; an advert is thousands of characters.
_SHORT_PAGE_CHARS = 1800
_TWO_FACTOR_RE = _marker_pattern(TWO_FACTOR_MARKERS)
_STRONG_CAPTCHA_RE = _marker_pattern(STRONG_CAPTCHA_MARKERS)

#: A CODE PAGE NAMES THE MAILBOX IT WROTE TO.
#:
#: BVI (Salesforce): "Enter authentication code", a 6-digit code sent to
#: y***@gmail.com. No marker above says that, and normalize_text drops the
#: asterisks, so the page was read as an ordinary form: its code box went to
#: the model, which typed 123456. The masked address -- or a plain one next to
#: a past-tense "sent" -- beside the word code is the mail-code shape in any
#: language. Read from raw text.
_MASKED_EMAIL_RE = re.compile(r"[\w.+-]{0,4}\*{2,}[\w.*+-]*@[\w*-]+(?:\.[\w*-]+)+")
_PLAIN_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CODE_WORD_RE = re.compile(
    r"(?<![\w])(?:code|passcode|pin|kod|kodu|codice|c[oó]digo|verificatiecode)(?![\w])", re.I
)
_SENT_WORD_RE = re.compile(
    r"(?:\b(?:have|has|'ve|was|were|just)\s+(?:been\s+)?sent\b|\bwe\s+sent\b|\bsent\s+(?:a|an|the|you)\b"
    r"|gesendet|geschickt|envoy[ée]|inviato|enviado|verzonden|verstuurd|g[öo]nderdik|g[öo]nderildi)",
    re.I,
)


def _mailed_code_page(text: str) -> bool:
    raw = str(text or "")
    for match in _MASKED_EMAIL_RE.finditer(raw):
        if _CODE_WORD_RE.search(raw[max(0, match.start() - 220):match.end() + 220]):
            return True
    # An unmasked address is on every contact footer: only "sent a code to
    # <address>" in one sentence counts.
    for match in _PLAIN_EMAIL_RE.finditer(raw):
        lead = raw[max(0, match.start() - 140):match.start()]
        if _CODE_WORD_RE.search(lead) and _SENT_WORD_RE.search(lead):
            return True
    # No address at all: SuccessFactors' "We've sent a one-time password to
    # your email address" beside a Passcode box was read as 2FA and the run
    # waited for a human while the passcode sat in the mailbox.
    for sentence in re.split(r"[.!?\n]+", raw):
        if (
            _SENT_WORD_RE.search(sentence)
            and (_CODE_WORD_RE.search(sentence) or _ONE_TIME_SECRET_RE.search(sentence))
            and _MAIL_WORD_RE.search(sentence)
        ):
            return True
    return False


_ONE_TIME_SECRET_RE = re.compile(r"one[\s-]?time\s+(?:password|passcode|pin)|\botp\b", re.I)
_MAIL_WORD_RE = re.compile(r"\be[\s-]?mail|\bmailbox\b|\binbox\b|\be[\s-]?posta", re.I)


#: "WE MAILED YOU A LINK" IS THE SAME WALL AS A CODE BOX.
#:
#: Ciena's Workday (measured 2026-09-21): a Sign In card reading "An email has
#: been sent to you. Please verify your account." No marker above matched it --
#: the page never says "check your e-mail" or "verify your e-mail" -- so the
#: run asked a human while the activation mail (ciena@otp.workday.com, an
#: /activate/<token> link on the page's own host) sat unread in the mailbox.
#: Only some tenants word it this way, so the page's sentence decides, never
#: the ATS.
#:
#: Both halves are required. A finished application's "a confirmation email has
#: been sent to you" is the same first half and must NOT stop a sent
#: application: what makes it a wall is being TOLD TO VERIFY something -- an
#: account, a registration, an address.
_MAIL_NOUN = r"(?:e[^a-z0-9]{0,2}mail|mail|posta|correo|courriel|e[^a-z0-9]{0,2}post)"
_SENT_VERB = (
    r"\b(?:sent|gesendet|geschickt|zugesandt|envoye|envoyee|enviado|enviada|inviato|inviata"
    r"|verzonden|verstuurd|gonderildi|gonderdik|yollandi|skickat|sendt|wyslano|odeslan)"
)
_MAIL_WAS_SENT_RE = re.compile(
    rf"{_MAIL_NOUN}[\s\S]{{0,70}}?{_SENT_VERB}|{_SENT_VERB}[\s\S]{{0,70}}?{_MAIL_NOUN}"
)
#: Stems, not words: a tenant writes "vérifié", "verifizieren" or "doğrulayın"
#: of the same instruction. "activ" is spelled out rather than stemmed so an
#: application's "Activities" cannot stand in for "activate your account".
_VERIFY_VERB = (
    r"(?:verif|aktiv|activate|activation|activer|activez|activar|attiva|active(?![a-z])"
    r"|valid|confirm|bestatig|dogrula|onayla|bevestig)"
)
_VERIFY_OBJECT = (
    r"(?:account|konto|kandidatenkonto|compte|cuenta|conto|profil|profile"
    r"|registration|registrierung|registro|address|adresse|adres)"
)
#: The instruction is addressed to the applicant: "verify YOUR account". Its
#: absence is what separates a wall from a finished application's "a
#: confirmation email has been sent to you" beside an "Account" menu item.
_POSSESSIVE = r"(?:your|the|this|ihr(?:e|en|em)?|euer|eure|votre|vos|su|sus|tu|uw|seu|sua|il tuo|la tua)"
_VERIFY_THE_ACCOUNT_RE = re.compile(
    rf"{_VERIFY_VERB}[a-z]{{0,8}}[\s\S]{{0,15}}?{_POSSESSIVE}\s[\s\S]{{0,15}}?{_VERIFY_OBJECT}"
    rf"|{_POSSESSIVE}\s[\s\S]{{0,12}}?{_VERIFY_OBJECT}[\s\S]{{0,25}}?{_VERIFY_VERB}"
    # Turkish carries the possessive as a suffix: "hesabınızı doğrulayın".
    rf"|(?:hesab|kayd|kayit|adres)[a-z]{{2,10}}[\s\S]{{0,20}}?(?:dogrula|onayla|aktiv|tamamla)"
)


def _account_verification_page(normalized: str) -> bool:
    """Told to verify an account, and told a mail was sent: a mailed link."""
    # THE TWO HALVES ARE ONE MESSAGE. Centric's Workday terms say "conSENT to
    # receive emails" and, 3,000 characters earlier, "confirm your registration
    # for an event": a logged-in step 4 waited 65 s for a mail and the job ran
    # out of time (2026-12-12). A wall says both in the same few lines.
    for sent in _MAIL_WAS_SENT_RE.finditer(normalized):
        if _VERIFY_THE_ACCOUNT_RE.search(normalized[max(0, sent.start() - 300): sent.end() + 300]):
            return True
    return False


def classify_security_challenge_text(text: str, *, active_captcha: bool = False) -> str | None:
    """Classify an actual blocking security challenge.

    Passive legal notices such as "This page is protected by reCAPTCHA" must
    NOT be treated as a CAPTCHA.  Many Join.com job pages render that notice on
    every page even though no challenge is active.
    """
    normalized = normalize_text(text)

    if (
        _EMAIL_RE.search(normalized)
        or (_WEAK_EMAIL_RE.search(normalized) and len(normalized) <= _SHORT_PAGE_CHARS)
        or _mailed_code_page(text)
        or _account_verification_page(normalized)
    ):
        return "email_verification"
    found = _TWO_FACTOR_RE.search(normalized)
    # A privacy notice that MENTIONS it ("we may ... conduct two-factor
    # authentication", Dayforce 2026-12-25) is no wall: the bare name of the
    # thing makes one only on a short page, an instruction makes one anywhere.
    if found and (len(normalized) <= _SHORT_PAGE_CHARS or not re.search(r"2fa|two\W?factor|zwei\W?faktor", found.group(0))):
        return "two_factor"
    if active_captcha or _STRONG_CAPTCHA_RE.search(normalized):
        return "captcha"
    return None


def _active_captcha_dom(page: Page) -> bool:
    """Return True only for a visible interactive challenge, not a badge/legal notice."""
    selectors = (
        'iframe[src*="recaptcha/api2/anchor" i], '
        'iframe[src*="recaptcha/api2/bframe" i], '
        'iframe[src*="recaptcha/enterprise/anchor" i], '
        'iframe[src*="recaptcha/enterprise/bframe" i], '
        'iframe[src*="hcaptcha.com/captcha" i], '
        'iframe[src*="challenges.cloudflare.com" i], '
        'iframe[src*="arkoselabs" i], '
        'iframe[src*="funcaptcha" i], '
        'iframe[src*="captcha-delivery.com" i], '
        'iframe[src*="friendlycaptcha" i], '
        'iframe[src*="geetest" i], '
        'iframe[src*="captcha" i], iframe[src*="challenge" i], '
        'iframe[title*="captcha" i], iframe[title*="verification" i], '
        'iframe[title*="challenge" i], '
        '[role="checkbox"][aria-label*="robot" i], '
        '[data-testid*="captcha" i], [data-qa*="captcha" i], '
        '[class*="geetest" i], [id*="geetest" i], '
        '[class*="slider-captcha" i], [class*="sliderCaptcha" i], '
        '[class*="captcha-slider" i], '
        '.h-captcha iframe, .cf-turnstile iframe, '
        # A typed image CAPTCHA has no vendor: SafeAD draws "8 73 45" as a
        # data: image beside <input id="captcha" name="captcha"> labelled
        # "Enter the number", and the model typed "3" into it.
        'input[name*="captcha" i]:not([type="hidden"]), '
        'input[id*="captcha" i]:not([type="hidden"]), '
        # ep group's jCaptcha draws "6 + 6 =" on a canvas beside
        # <input class="jCaptcha">; unseen, Submit was pressed three times.
        'input[class*="captcha" i]:not([type="hidden"]), '
        # Infor's sign-up: a nameless box after <label class="lm-captcha-label">
        # (DXP); Submit was pressed with it empty (2026-12-26).
        'label[class*="captcha" i] + input:not([type="hidden"]), '
        'canvas[class*="captcha" i], [class*="captcha" i] canvas, '
        'img[src*="captcha" i], img[alt*="captcha" i], img[id*="captcha" i]'
    )
    # Challenge vendors frequently mount the interactive control inside a
    # child iframe.  Inspect every Playwright scope instead of only the top
    # document; passive reCAPTCHA legal text remains excluded by the size and
    # visibility gate below.
    for scope in iter_scopes(page):
        try:
            loc = scope.locator(selectors)
            for i in range(min(loc.count(), 20)):
                item = loc.nth(i)
                try:
                    if not item.is_visible():
                        continue
                    # V111 reCAPTCHA v3 BADGE IS NOT A CHALLENGE.
                    #
                    # The invisible-reCAPTCHA badge in the page corner is an
                    # iframe whose src contains "recaptcha/api2/anchor" - the
                    # same pattern the v2 checkbox uses - and it measures about
                    # 256x60, so it sailed through the size gate. Any Greenhouse
                    # page carrying the badge was reported as
                    #   [SECURITY-HOLD] live challenge promoted: captcha
                    # and stopped for a challenge the applicant could not see
                    # because there was none to solve.
                    #
                    # Google wraps the badge in .grecaptcha-badge; the real v2
                    # checkbox and every challenge popup are never inside it.
                    if item.evaluate(
                        "el => !!el.closest('.grecaptcha-badge')"
                    ):
                        continue
                    box = item.bounding_box()
                    # A typing box is shorter than a widget; 12 px still
                    # excludes a 1x1 autofill trap.
                    min_height = 12 if item.evaluate("el => el.tagName === 'INPUT'") else 35
                    if box and float(box.get("width", 0)) >= 40 and float(box.get("height", 0)) >= min_height:
                        return True
                except Exception:
                    continue
        except Exception:
            continue
    return False


def _captcha_solution_present(page: Page) -> bool:
    """Return True when a challenge widget has issued a live solution token.

    reCAPTCHA/hCaptcha/Turnstile keep their iframe mounted after the user sees
    the green check.  Treating iframe visibility as the challenge state traps
    the runner in SECURITY-HOLD forever.  The response token is the vendor-
    neutral state owned by the surrounding form and is cleared by the widget
    again if the solution expires.
    """
    selectors = (
        'textarea[name="g-recaptcha-response"], '
        'input[name="g-recaptcha-response"], '
        'textarea[name="h-captcha-response"], '
        'input[name="h-captcha-response"], '
        'textarea[name="cf-turnstile-response"], '
        'input[name="cf-turnstile-response"], '
        'textarea[name*="captcha-response" i], '
        'input[name*="captcha-response" i]'
    )
    for scope in iter_scopes(page):
        try:
            tokens = scope.locator(selectors)
            for index in range(min(tokens.count(), 20)):
                try:
                    value = str(tokens.nth(index).input_value(timeout=250) or "").strip()
                except Exception:
                    try:
                        value = str(tokens.nth(index).get_attribute("value") or "").strip()
                    except Exception:
                        value = ""
                if len(value) >= 10:
                    return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_captcha_solution_present")
        # reCAPTCHA's checkbox frame exposes this state even on integrations
        # that deliver the token only through a JavaScript callback.
        try:
            checked = scope.locator(
                '#recaptcha-anchor[aria-checked="true"], '
                '.recaptcha-checkbox-checked, '
                '[data-testid="recaptcha-checkbox"][aria-checked="true"]'
            )
            if checked.count() and checked.first.is_visible():
                return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_captcha_solution_present")
    return False


#: Verdict cache for has_security_challenge, keyed by page identity.
#: (taken_at, signature, verdict)
_SECURITY_CACHE: dict[int, tuple[float, tuple, str | None]] = {}

#: How long a verdict may stand when the signature has not moved. Deliberately
#: short: the point is to collapse the repeats inside one post-submit scan, not
#: to remember a page state.
_SECURITY_TTL_SECONDS = 0.4


def _security_signature(page: Page) -> tuple | None:
    """Cheap fingerprint of everything that could hide a challenge.

    The frame list matters as much as the document. A reCAPTCHA challenge
    arrives as a NEW IFRAME, and an iframe's own mutations never reach the top
    document's observer - so a signature built only from the main document
    would happily serve a stale "no challenge" while a puzzle was on screen.
    """
    try:
        frames = tuple(sorted(str(getattr(f, "url", "") or "") for f in page.frames))
    except Exception:
        return None
    try:
        counter = page.evaluate(
            r"""
            () => {
              if (window.__eaaSecMut === undefined) {
                window.__eaaSecMut = 0;
                try {
                  new MutationObserver(r => { window.__eaaSecMut += r.length; })
                    .observe(document.documentElement,
                             {childList: true, subtree: true, attributes: true,
                              attributeFilter: ['style', 'class', 'hidden',
                                                'aria-hidden', 'src']});
                } catch (e) { window.__eaaSecMut = -1; }
              }
              return [String(location.href), window.__eaaSecMut];
            }
            """
        )
    except Exception:
        return None
    if not isinstance(counter, list) or len(counter) != 2 or counter[1] == -1:
        return None
    return (str(counter[0]), int(counter[1]), frames)


def has_security_challenge(page: Page) -> str | None:
    # Measured at ~97 ms a call, and the post-submit validation scan in
    # ats/generic.py runs it eight times in a row inside a 1.4 s loop - about
    # 780 ms spent asking the same question of a page that has not changed.
    # A hit reuses the verdict; anything that could hide a challenge (a new
    # iframe, a DOM mutation, a navigation) moves the signature and forces a
    # fresh look, and the TTL caps staleness either way.
    key = id(page)
    signature = _security_signature(page)
    now = time.monotonic()
    if signature is not None:
        entry = _SECURITY_CACHE.get(key)
        if (
            entry is not None
            and entry[1] == signature
            and (now - entry[0]) < _SECURITY_TTL_SECONDS
        ):
            return entry[2]

    verdict = _compute_security_challenge(page)
    if signature is not None:
        if len(_SECURITY_CACHE) > 32:
            _SECURITY_CACHE.clear()
        _SECURITY_CACHE[key] = (now, signature, verdict)
    return verdict


def rendered_body_text(scope: Page | Frame) -> str:
    """Visible text of a scope, or "" when the scope renders nothing.

    V112 innerText DEGRADES TO textContent ON AN UNRENDERED BODY.

    A challenge is something the applicant can see and solve, so only rendered
    text can be evidence of one.  Chrome returns `innerText` verbatim for a
    laid-out element but falls back to `textContent` when the element has no
    box - and `textContent` includes the source of every `<script>` in the
    document.  A 0x0 iframe (the invisible hCaptcha widget, a YouTube embed)
    therefore handed this classifier ~100 KB of minified JavaScript and base64
    as if the page had displayed it, which is how a plain Recruitee form was
    reported as a 2FA challenge and left waiting for a human.

    Frames with no layout are skipped outright.  A body that does have a box is
    walked node by node through the COMPOSED tree, which keeps every one of
    those guarantees -- `<script>`, `<style>` and `<template>` are skipped by
    tag, and a `display:none` or `visibility:hidden` subtree is never entered --
    and adds the one `innerText` could not give: the text inside open shadow
    roots.  A security challenge rendered by a web component is still something
    the applicant can see, and so is an application form.
    """
    return deep_page_text(scope, 120_000)


def _compute_security_challenge(page: Page) -> str | None:
    # THE ADDRESS SAYS IT IN EVERY LANGUAGE. Teamtailor ends on
    # ".../applications/email_verification_needed"; Artea's page is Lithuanian,
    # no marker matched and five applications were left unconfirmed (2026-12-12).
    if re.search(r"/(?:email[_-]verification[_-]needed|verify[_-]your[_-]email|check[_-]your[_-]email)(?:[/?#]|$)",
                 str(page.url or ""), re.I):
        return "email_verification"
    # A RECEIPT IS NOT A CHALLENGE. TÜV Rheinland's /apply/success page adds
    # "Please check your email inbox regularly"; the sent application waited
    # for a verification link nobody sent (2026-12-12).
    if re.search(r"/(?:apply|application|applications|jobs?)/(?:[^?#]*/)?(?:success|thank-?you|confirmation)/?(?:[?#]|$)",
                 str(page.url or ""), re.I):
        from .submission_state import SubmissionSuccessDetector
        if SubmissionSuccessDetector.assess_text(text=rendered_body_text(page), url=str(page.url or "")).confirmed:
            return None
    solved = _captcha_solution_present(page)
    active = _active_captcha_dom(page) and not solved
    # Read the visible text of both the top page and child frames.  Some drag
    # challenges expose their only strong marker ("Please drag the element")
    # inside the challenge frame, so page_text(page) alone misses them.
    for scope in iter_scopes(page):
        text = rendered_body_text(scope)
        # A FIELD'S LABEL IS NOT A MESSAGE. Eaton's (Eightfold) form has a
        # "Verify your Email" box under Email; read as a challenge, the run
        # waited for a link nobody sent (2026-11-13).
        try:
            labels = scope.evaluate(
                "() => [...document.querySelectorAll('label')]"
                ".filter(l => l.control || l.htmlFor).map(l => (l.innerText || '').trim()).filter(Boolean)"
            ) or []
        except Exception:  # noqa: BLE001
            labels = []
        for label in sorted({str(x) for x in labels}, key=len, reverse=True):
            if 3 <= len(label) <= 80:
                text = text.replace(label, " ")
        kind = classify_security_challenge_text(text, active_captcha=active)
        if kind == "captcha" and solved:
            # The iframe can still say "I'm not a robot" after the checkbox is
            # green.  A non-empty live response token is stronger evidence.
            continue
        if kind:
            return kind
    return "captcha" if active else None
