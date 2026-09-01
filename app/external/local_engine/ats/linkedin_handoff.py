from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

from .base import ATSAdapter
from ..dom_utils import find_clickable, safe_click
from ..exceptions import ManualCheckpoint, SkipCurrentJob
from ..models import SubmissionResult
from .... import obs


class LinkedInHandoffAdapter(ATSAdapter):
    """Resolve LinkedIn's external Apply CTA into a real external URL.

    LinkedIn job-detail DOMs are huge.  The generic clickable scanner can take a
    very long time because it probes hundreds of elements one-by-one.  Handoff
    therefore uses a small, targeted detail-panel search first and only falls
    back to the generic scanner as a last resort.
    """

    name = "linkedin_handoff"

    _APPLY_RX = re.compile(
        r"^\s*apply(?:\s+(?:to|for)\b.*)?\s*(?:↗|→|›|»)?\s*$",
        re.I,
    )

    def _fast_external_apply(self):
        selectors = (
            ".jobs-search__job-details--container button, "
            ".jobs-search__job-details--container a[href], "
            ".jobs-details button, .jobs-details a[href], "
            ".job-view-layout button, .job-view-layout a[href], "
            "main button, main a[href]"
        )
        try:
            candidates = self.page.locator(selectors)
            count = min(candidates.count(), 120)
        except Exception:
            return None

        for index in range(count):
            self.check_cancelled()
            loc = candidates.nth(index)
            try:
                if not loc.is_visible() or not loc.is_enabled():
                    continue
            except Exception:
                continue

            variants = []
            for getter in (
                lambda: loc.inner_text(timeout=250),
                lambda: loc.get_attribute("aria-label"),
                lambda: loc.get_attribute("title"),
            ):
                try:
                    value = getter()
                except Exception:
                    value = None
                if value:
                    value = re.sub(r"\s+", " ", str(value)).strip()
                    if value and value not in variants:
                        variants.append(value)

            joined = " | ".join(variants)
            if not joined:
                continue
            if re.search(r"easy\s+apply|save|share|follow|apply\s+later", joined, re.I):
                continue
            if any(self._APPLY_RX.search(value) for value in variants):
                return loc
        return None

    def _resolve_after_click(self, action) -> str:
        """Click the LinkedIn CTA and return the external destination URL.

        Handles both popup and same-tab navigation.  Popups are closed after the
        destination URL is captured because LocalFallback owns a dedicated page
        for the job and will navigate that page to the resolved URL.
        """
        before_pages = set(self.page.context.pages)
        before_url = str(self.page.url or "")
        before_host = (urlsplit(before_url).hostname or "").casefold()

        safe_click(action, timeout=8_000)

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            self.check_cancelled()
            try:
                self.page.wait_for_timeout(200)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_resolve_after_click")

            # Popup/new-tab handoff.
            try:
                new_pages = [
                    p for p in self.page.context.pages
                    if p not in before_pages and not p.is_closed()
                ]
            except Exception:
                new_pages = []
            for popup in reversed(new_pages):
                try:
                    popup.wait_for_load_state("domcontentloaded", timeout=2_500)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_resolve_after_click")
                try:
                    url = str(popup.url or "").strip()
                except Exception:
                    url = ""
                host = (urlsplit(url).hostname or "").casefold()
                if url.startswith(("http://", "https://")) and host and "linkedin.com" not in host:
                    try:
                        popup.close()
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_resolve_after_click")
                    return url

            # Same-tab navigation.
            try:
                current = str(self.page.url or "").strip()
            except Exception:
                current = ""
            current_host = (urlsplit(current).hostname or "").casefold()
            if (
                current.startswith(("http://", "https://"))
                and current != before_url
                and current_host
                and "linkedin.com" not in current_host
                and current_host != before_host
            ):
                return current

        return ""

    def run(self) -> SubmissionResult:
        self.handle_cookie_banner()

        # Fast Easy Apply guard — avoid the expensive generic crawler here too.
        try:
            easy = self.page.get_by_role(
                "button",
                name=re.compile(r"^\s*easy apply\b", re.I),
            )
            if easy.count() and easy.first.is_visible():
                raise SkipCurrentJob("Easy Apply external modda işlenmez.")
        except SkipCurrentJob:
            raise
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "run")

        action = self._fast_external_apply()
        if action is None:
            # Last-resort compatibility fallback for unusual/localized LinkedIn
            # variants.  This path should be rare.
            action = find_clickable(
                self.page,
                (
                    r"apply on company website", r"apply on employer site",
                    r"company website", r"visit website", r"^apply$",
                    r"^apply now$", r"auf unternehmenswebsite bewerben",
                    r"extern bewerben", r"^bewerben$", r"postuler",
                    r"solicitar", r"candidati", r"solliciteren",
                    r"кандидатствай", r"подай кандидатура", r"κάνε αίτηση",
                ),
                exclude=(r"easy apply", r"apply later", r"save", r"share", r"follow"),
                min_x_ratio=0.25,
            )

        if action is None:
            raise ManualCheckpoint(
                "LinkedIn detail sayfasında external Apply kontrolü bulunamadı.",
                code="linkedin_external_control_not_found",
            )

        resolved = self._resolve_after_click(action)
        if resolved:
            self.job.external_url = resolved
            return SubmissionResult(
                "REDIRECTED",
                "LinkedIn external Apply resolved.",
                metadata={"url": resolved},
            )

        raise ManualCheckpoint(
            "External Apply tıklandı ancak LinkedIn dışına çıkılamadı.",
            code="linkedin_external_redirect_not_resolved",
        )
