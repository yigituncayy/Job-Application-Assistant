"""Is this still the application, and is it safe to read?

Runs before anything else looks at the page, on every step.  Three things can
be true of a surface that is not an application any more, and all three are
recoverable rather than fatal:

* a click leaked into a standalone privacy/terms document,
* a policy link opened a child tab that now owns the viewport,
* a security challenge mounted over the form.

None of these are decided by page text alone.  A vendor leaves "VERIFY" mounted
after a solved token, and a careers page footer links to a privacy notice on
every screen; the checks below are structural for that reason.
"""

from __future__ import annotations

from typing import Any

from ...exceptions import ManualCheckpoint
from .outcome import PhaseResult, carry_on, restart

NAME = "surface_guard"

import re as _re_mod

_JOB_ID_RX = _re_mod.compile(
    r"(?i)[?&](pid|jobid|job_id|gh_jid|jobseqno|requisitionid|reqid|jobreqid|postingid)=([^&#]+)"
)
#: First application job id seen per LinkedIn job (adapters are rebuilt on recovery).
_IDENTITY: dict[str, tuple[str, dict[str, str]]] = {}


def _job_key_of(adapter: Any) -> str:
    return str(getattr(getattr(adapter, "job", None), "job_id", "") or id(adapter))


def applies(run: Any) -> bool:
    """Always. A step that skips this can work a page that is not the form."""
    return True


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    adapter.check_cancelled()
    adapter._wait_application_surface()
    adapter._close_child_policy_tabs()
    from .action import _close_chat_widget

    _close_chat_widget(adapter)

    url = str(getattr(adapter.page, "url", "") or "")
    if adapter._is_policy_document_url(url):
        if adapter._recover_from_policy_navigation(run.safe_url):
            return restart("policy sayfasından geri dönüldü")
        raise ManualCheckpoint(
            "Başvuru akışı bağımsız privacy/terms sayfasına saptı; "
            "güvenli form yüzeyi geri yüklenemedi.",
            code="policy_navigation_trap",
            recoverable=True,
        )
    # A JOB SEARCH LIST IS NOT THE APPLICATION. TRACTEBEL's advert led to
    # jobs.engie.com/search/?...&pageNumber=6: its "Sort by" was answered and
    # the pager pressed as Next, page after page, three runs in a row.
    import re as _re
    if _re.search(r"(?i)/(?:search|jobs|job-search|vacancies|stellenangebote|offres)/?(?:\?|$)", url.split("#")[0]) \
            and _re.search(r"(?i)[?&](?:page|pagenumber|pagesize|q|keywords?|locationsearch|searchresultview)=", url):
        previous = str(run.safe_url or "")
        if previous and previous != url and not _re.search(r"(?i)[?&](?:pagenumber|page)=", previous):
            try:
                adapter.page.goto(previous, wait_until="domcontentloaded", timeout=30_000)
                return restart("iş arama listesinden ilana geri dönüldü")
            except Exception:  # noqa: BLE001 - fall through to the checkpoint
                pass
        # THE LIST CAN STILL FIND THE JOB. BT's smrtr.io link lands on
        # jobs.bt.com/search/?q=&... with the posting gone (SuccessFactors
        # career sites); the same list searched for the title opens it.
        title = str(getattr(getattr(adapter, "job", None), "title", "") or "").strip()
        key = f"{_job_key_of(adapter)}|search"
        if title and key not in _IDENTITY and _re.search(r"(?i)[?&]q=", url):
            _IDENTITY[key] = ("", {})
            try:
                from urllib.parse import quote_plus
                from ...ai.runtime_page_agent import PageAgentMixin

                searched = _re.sub(r"(?i)([?&]q=)[^&#]*", lambda m: m.group(1) + quote_plus(title[:80]), url, count=1)
                adapter.page.goto(searched, wait_until="domcontentloaded", timeout=30_000)
                adapter.page.wait_for_timeout(3000)
                if adapter.page.evaluate(PageAgentMixin._RESULT_JS, title):
                    adapter.page.locator('[data-eaa-search-hit="1"]').first.click(timeout=5000)
                    adapter.page.wait_for_timeout(3000)
                    return restart("iş arama listesinde ilan başlığıyla bulundu")
            except Exception:  # noqa: BLE001 - fall through to the checkpoint
                pass
        raise ManualCheckpoint(
            f"Başvuru yerine iş arama listesine düşüldü: {url[:120]}",
            code="job_listing_page", recoverable=False,
        )
    # THE APPLICATION BELONGS TO ITS OWN JOB. Microsoft's apply page listed
    # other openings; a click on one of them moved pid=...042287 (IT Technical
    # Trainer) to pid=...938766 and a sales role in Dubai/Türkiye was sent
    # (2026-10-28). The job id in the URL may not change under the same host.
    ids = {k.casefold(): v for k, v in _JOB_ID_RX.findall(url)}
    if ids:
        # Host AND path: Slalom shows the advert at JobDetail?jobId=2964 and
        # applies at another page with jobId=529 -- the same job. Only the
        # same page switching ids is another job (Microsoft careers/apply).
        host = url.split("#", 1)[0].split("?", 1)[0].split("//", 1)[-1].casefold()
        job = str(getattr(getattr(adapter, "job", None), "job_id", "") or id(adapter))
        first = _IDENTITY.get(job)
        if first is None:
            if len(_IDENTITY) > 200:
                _IDENTITY.clear()
            _IDENTITY[job] = (host, ids)
        elif first[0] == host and any(k in first[1] and first[1][k] != v for k, v in ids.items()):
            raise ManualCheckpoint(
                f"Başvuru başka bir ilana geçti ({first[1]} -> {ids}): {url[:120]}",
                code="job_identity_changed", recoverable=False,
            )
    if url and not url.startswith("chrome-error://"):
        run.safe_url = url

    # A post-Submit CAPTCHA overlays the original form, so a healthy field
    # count is no evidence at all that the page is workable. Check before every
    # step, not only on an actionless landing page.
    adapter.check_security(defer_if_form_unfinished=True)

    if adapter._open_document_method():
        return restart("belge yöntemi seçildi")
    return carry_on()
