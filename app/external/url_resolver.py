from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError

from .ats_router import normalize_url, unwrap_redirect_url
from .. import obs
from app.browser import background_page


@dataclass(slots=True)
class ApplyControl:
    text: str = ""
    aria_label: str = ""
    href: str = ""
    tag: str = ""


EXTERNAL_BUTTON_JS = r"""
() => {
    const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
    const visible = el => {
        if (!el) return false;
        const s = getComputedStyle(el), r = el.getBoundingClientRect();
        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 12 && r.height > 12
            && r.bottom > 95 && r.top < innerHeight - 8;
    };
    const easy = /easy apply|kolay başvuru|einfach bewerben|candidature simplifi|solicitud sencilla/i;
    const apply = /\bapply\b|başvur|bewerben|postuler|solicitar|candidatura|solliciteer/i;
    const external = /company website|external|employer site|site de l'entreprise|unternehmenswebsite|sitio web/i;
    const reject = /save|share|follow|dismiss|not interested|filter|alert|message|easy apply filter/i;
    const nodes = [...document.querySelectorAll('a,button')];
    const candidates = [];
    for (const el of nodes) {
        if (!visible(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.left < innerWidth * .32) continue;
        const text = clean(el.innerText || el.textContent);
        const aria = clean(el.getAttribute('aria-label'));
        const title = clean(el.getAttribute('title'));
        const combined = clean([text, aria, title].join(' '));
        if (!combined || reject.test(combined) || easy.test(combined)) continue;
        const href = el.getAttribute('href') || '';
        let score = 0;
        if (external.test(combined)) score += 80;
        if (apply.test(combined)) score += 45;
        if (href) score += 15;
        if (/\/jobs\/view\/.*(?:external|apply)/i.test(href)) score += 35;
        if (/https?:\/\//i.test(href) && !/linkedin\.com/i.test(href)) score += 80;
        if (/apply/i.test(el.getAttribute('data-control-name') || '')) score += 20;
        if (r.top < innerHeight * .72) score += 5;
        if (score < 40) continue;
        candidates.push({
            score,
            text,
            aria_label: aria,
            href,
            tag: el.tagName.toLowerCase(),
            top: r.top
        });
    }
    candidates.sort((a,b) => b.score - a.score || a.top - b.top);
    return candidates[0] || null;
}
"""


class ExternalUrlResolver:
    def __init__(self, context: BrowserContext, *, timeout_ms: int = 25_000) -> None:
        self.context = context
        self.timeout_ms = timeout_ms

    @staticmethod
    def _is_linkedin(url: str) -> bool:
        try:
            host = (urlsplit(url).hostname or "").casefold()
        except ValueError:
            return False
        return host.endswith("linkedin.com") or host.endswith("lnkd.in")

    @staticmethod
    def _looks_final_ats(url: str) -> bool:
        try:
            host = (urlsplit(url).hostname or "").casefold()
        except ValueError:
            return False
        tokens = (
            "ashbyhq.com", "lever.co", "smartrecruiters.com", "workable.com",
            "greenhouse.io", "myworkdayjobs.com", "myworkdaysite.com",
            "successfactors", "sapsf.", "teamtailor.com", "recruitee.com", "personio",
            "icims.com", "taleo.net", "eightfold.ai", "bamboohr.com", "rippling.com",
        )
        return any(token in host for token in tokens)

    def inspect_control(self, page: Page) -> ApplyControl | None:
        raw = page.evaluate(EXTERNAL_BUTTON_JS)
        if not raw:
            return None
        return ApplyControl(
            text=str(raw.get("text") or ""),
            aria_label=str(raw.get("aria_label") or ""),
            href=str(raw.get("href") or ""),
            tag=str(raw.get("tag") or ""),
        )

    def inspect_control_deep(self, page: Page) -> ApplyControl | None:
        control = self.inspect_control(page)
        if control is not None:
            return control
        # LinkedIn sometimes keeps the external CTA outside the initial viewport
        # or lazy-loads the right detail pane. Scroll the detail/page in bounded
        # passes before declaring URL discovery failed.
        for _ in range(8):
            try:
                moved = bool(page.evaluate(
                    """() => {
                      const roots = [...document.querySelectorAll('main,section,div')].filter(el => {
                        const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                        return r.left>innerWidth*.25 && r.width>300 && r.height>250 &&
                          el.scrollHeight>el.clientHeight+120 && /auto|scroll|overlay/.test(s.overflowY);
                      }).sort((a,b)=>(b.clientWidth*b.clientHeight)-(a.clientWidth*a.clientHeight));
                      const root=roots[0] || document.scrollingElement || document.documentElement;
                      const before=root.scrollTop||0;
                      root.scrollTop=Math.min((root.scrollHeight||0)-(root.clientHeight||0), before+Math.max(420,(root.clientHeight||innerHeight)*.7));
                      return (root.scrollTop||0)>before+2;
                    }"""
                ))
            except Exception:
                moved = False
            page.wait_for_timeout(250)
            control = self.inspect_control(page)
            if control is not None:
                return control
            if not moved:
                break
        return None

    def resolve(self, detail_url: str) -> tuple[str, str, ApplyControl | None]:
        """Resolve external URL on a disposable LinkedIn tab.

        Returns (raw/extracted URL, final URL, apply control).
        The user's main search tab is never clicked or navigated away.
        """
        temp = background_page(self.context)
        popup: Page | None = None
        try:
            temp.goto(detail_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            temp.wait_for_timeout(800)
            control = self.inspect_control_deep(temp)
            if control is None:
                return "", "", None

            raw_url = normalize_url(unwrap_redirect_url(control.href)) if control.href else ""
            if raw_url and not self._is_linkedin(raw_url) and self._looks_final_ats(raw_url):
                return raw_url, raw_url, control

            # If there is an href, navigate the disposable page directly. This is
            # safer than clicking on the user's locked search page.
            if control.href:
                target = control.href
                if target.startswith("/"):
                    target = f"https://www.linkedin.com{target}"
                try:
                    temp.goto(target, wait_until="domcontentloaded", timeout=self.timeout_ms)
                except PlaywrightTimeoutError as _obs_exc:
                    obs.swallowed(_obs_exc, "resolve")
                final = self._wait_for_external_url(temp)
                if final:
                    return raw_url or normalize_url(target), final, control
                target_norm = normalize_url(unwrap_redirect_url(target))
                if target_norm and not self._is_linkedin(target_norm):
                    return raw_url or target_norm, target_norm, control

            # JS-only button: click on the disposable clone and watch popup/same-tab.
            control_key = control.aria_label or control.text
            locator = None
            if control.aria_label:
                locator = temp.locator(f'[aria-label="{self._css_quote(control.aria_label)}"]').first
            if locator is None or locator.count() == 0:
                # Re-run a small selector marking the best candidate.
                temp.evaluate(
                    r"""() => {
                        document.querySelectorAll('[data-yaa-external-apply]').forEach(e=>e.removeAttribute('data-yaa-external-apply'));
                        const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                        const easy=/easy apply|kolay başvuru|einfach bewerben|candidature simplifi|solicitud sencilla/i;
                        const apply=/\bapply\b|başvur|bewerben|postuler|solicitar|candidatura|solliciteer/i;
                        const external=/company website|external|employer site/i;
                        const vis=e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();return s.display!=='none'&&s.visibility!=='hidden'&&r.width>12&&r.height>12&&r.left>innerWidth*.32};
                        const c=[...document.querySelectorAll('a,button')].filter(vis).map(e=>{const t=clean([e.innerText,e.getAttribute('aria-label'),e.getAttribute('title')].join(' '));let s=0;if(external.test(t))s+=80;if(apply.test(t))s+=45;if(easy.test(t))s-=200;return {e,s};}).sort((a,b)=>b.s-a.s)[0];
                        if(c&&c.s>20)c.e.setAttribute('data-yaa-external-apply','1');
                    }"""
                )
                locator = temp.locator('[data-yaa-external-apply="1"]').first

            if locator.count() == 0:
                return raw_url, "", control

            before_pages = set(self.context.pages)
            try:
                locator.click(timeout=8_000)
            except Exception:
                locator.click(timeout=8_000, force=True)
            temp.wait_for_timeout(700)
            new_pages = [p for p in self.context.pages if p not in before_pages and not p.is_closed()]
            popup = new_pages[-1] if new_pages else None
            final_page = popup or temp
            final = self._wait_for_external_url(final_page)
            if not final and raw_url and not self._is_linkedin(raw_url):
                final = raw_url
            return raw_url, final, control
        finally:
            if popup is not None:
                try:
                    popup.close()
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "resolve")
            try:
                temp.close()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "resolve")

    def _wait_for_external_url(self, page: Page) -> str:
        """Wait for a stable external URL through JS/redirect chains.

        Cookie banners and Brave's translation bubble do not affect URL capture;
        this method only observes navigation.
        """
        deadline = time.monotonic() + self.timeout_ms / 1000
        last_external = ""
        stable_since = 0.0
        while time.monotonic() < deadline:
            try:
                current = str(page.url or "")
            except Exception:
                break
            unwrapped = normalize_url(unwrap_redirect_url(current))
            if unwrapped and not self._is_linkedin(unwrapped) and unwrapped != "about:blank":
                if unwrapped != last_external:
                    last_external = unwrapped
                    stable_since = time.monotonic()
                stable_for = time.monotonic() - stable_since
                if self._looks_final_ats(unwrapped) and stable_for >= 0.25:
                    return unwrapped
                if stable_for >= 0.9:
                    return unwrapped
            try:
                page.wait_for_timeout(180)
            except Exception:
                break
        return last_external

    @staticmethod
    def _css_quote(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"')
