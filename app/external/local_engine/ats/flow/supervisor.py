"""What kind of page is this, when the structure does not already say?

A page whose structure proves it is a form never reaches here: the deterministic
verdict is asserted directly and the network request is not made.  That is the
point of the phase -- on a healthy application the classifier is never called at
all, and it used to be called on every single step.

When it IS called, its answer is a hint and never proof:

* a "security" label is checked against the live widget/token state, because
  vendors leave the challenge copy mounted after a solved token;
* a "submitted" label is checked against the success detector, because a model
  reading a thank-you banner is not evidence that the application was sent;
* a named Apply target is bound back to a real, allowlisted clickable, and the
  same third-party and site-furniture vetoes apply to it as to any other entry.
"""

from __future__ import annotations

import re
import time
from typing import Any

from ..... import obs
from ...models import SubmissionResult
from .outcome import PhaseResult, carry_on

NAME = "supervisor"


def applies(run: Any) -> bool:
    """Always: either it asserts the structural verdict, or it asks."""
    return True


def _owner_changed(adapter: Any) -> SubmissionResult | None:
    """The starter carried a generic run onto an ATS that has its own adapter.

    The adapter is chosen from the URL the job STARTS on. Ryanair's posting
    lives on careers.ryanair.com, so the run was built generic; "Apply now"
    then opened jobs.smartrecruiters.com/oneclick-ui and the generic pass
    filled it: no CV on the parser first, the profile photo before the CV,
    and a footer link clicked as the upload button. REDIRECTED hands the same
    tab back to the outer loop, which rebuilds the owning adapter and carries
    the receipts over; nothing is navigated.
    """
    from ..router import GenericAdapter, LinkedInHandoffAdapter, adapter_type_for

    if type(adapter) is not GenericAdapter:
        return None
    url = str(getattr(adapter.page, "url", "") or "")
    try:
        owner = adapter_type_for(url)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "supervisor._owner_changed")
        return None
    # LinkedIn inside a generic run is an SSO step, never a new posting.
    if owner in (GenericAdapter, LinkedInHandoffAdapter):
        return None
    print(f"      [ATS-HANDOFF] sayfa {owner.name} oldu; adaptör yeniden kuruluyor")
    obs.event("ats.rerouted", to=owner.name, url=url[:200])
    return SubmissionResult(
        "REDIRECTED", f"Starter opened {owner.name}.", metadata={"url": url},
    )


_LISTING_PATH_RX = re.compile(
    r"/(?:jobs?|careers?|vacanc\w*|positions|openings|stellen\w*|ofertas)(?:/(?:all|search|list|index))?/?$", re.I)
_POSTING_ID_RX = re.compile(r"(?<![0-9a-f])(\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?![0-9a-f])", re.I)


def _posting_redirected_to_list(adapter: Any) -> None:
    from urllib.parse import urlsplit

    job = getattr(adapter, "job", None)
    start = urlsplit(str(getattr(job, "external_url", "") or ""))
    here = urlsplit(str(adapter.page.url or ""))
    if not start.netloc or (here.hostname or "") != (start.hostname or ""):
        return
    ids = _POSTING_ID_RX.findall(start.path)
    if not ids or not _LISTING_PATH_RX.search(here.path):
        return
    if any(i.casefold() in str(adapter.page.url).casefold() for i in ids):
        return
    from ...exceptions import ManualCheckpoint

    obs.event("job.posting_redirected_to_list", start=str(start.geturl())[:200], now=str(adapter.page.url)[:200])
    raise ManualCheckpoint("ilan kaldırılmış: site iş listesine yönlendirdi", code="posting_removed", recoverable=False)


def _error_page_names_the_account(adapter: Any) -> None:
    """The portal's error page says the e-mail already has an account.

    Avature (/careers/Error): "Can't create user. There is an existing account
    with the email address you entered." The run pressed "Continue to positions
    list" and filed the job as removed (2026-12-27). Sign in, reopen the
    posting, and read the application again from there.
    """
    if not re.search(r"(?i)/error/?(?:[?#]|$)", str(adapter.page.url or "")):
        return
    from .submit import _sign_in_if_account_exists

    if not _sign_in_if_account_exists(adapter):
        return
    posting = str(getattr(adapter.account_flow, "job_url", "") or "")
    if posting:
        adapter.page.goto(posting, wait_until="domcontentloaded", timeout=45_000)
        adapter.page.wait_for_timeout(1_500)
    from ...exceptions import ManualCheckpoint
    raise ManualCheckpoint("hesap vardı; giriş yapıldı, ilan yeniden açıldı", code="account_signed_in_restart")


def execute(run: Any) -> PhaseResult | SubmissionResult:
    adapter = run.adapter
    handoff = _owner_changed(adapter)
    if handoff is not None:
        return handoff
    obvious_form = run.state.form_is_ready
    step = run.step
    if obvious_form:
        # The successful starter click itself is evidence that a landing
        # overlay did not block us.  Defer heavyweight cookie/security
        # scans until deterministic form processing actually reports a
        # problem.  Field/submit validation still catches real blockers.
        run.supervisor = {
            "page_type": "application_form",
            "next_action": "run_form",
            "target_text": "",
            "confidence": 1.0,
            "deterministic": True,
        }
        if run.starter_clicked:
            print(
                "[PERF] form visible -> AI supervisor BYPASSED; "
                "deterministic fill starts immediately"
            )
    else:
        _precheck_t0 = time.perf_counter()
        adapter._handle_cookie_banner_once()
        adapter.check_security(defer_if_form_unfinished=True)
        precheck_ms = int((time.perf_counter()-_precheck_t0)*1000)
        if precheck_ms >= 250:
            print(f"[PERF] landing cookie/security precheck: {precheck_ms}ms")
        run.supervisor = adapter.supervisor_state()
    adapter.stage = run.page_type or adapter.stage

    # AI sometimes correctly identifies a localized CTA that is not in
    # our built-in language table (e.g. German "Anwenden").  Previously
    # that target was logged and ignored.  Bind the visible target text
    # back to an allowlisted clickable in one DOM pass and execute it.
    if (
        step == 1
        and not run.starter_clicked
        and run.page_type == "landing"
        and run.next_action == "click_apply"
        and str(run.supervisor.get("target_text") or "").strip()
    ):
        ai_target = adapter.find_supervisor_target_fast(str(run.supervisor.get("target_text") or ""))
        if ai_target is not None:
            import re as _re
            from ...action_words import WITHOUT_CV_RX
            _said = f"{run.supervisor.get('target_text') or ''} {adapter._action_label(ai_target) or ''}"
            if _re.search(WITHOUT_CV_RX, _said, _re.I):
                print(f"      ! AI hedefi reddedildi (CV'siz başvuru): {_said.strip()[:60]}")
                ai_target = None
            elif _re.search(r"(?i)\b(?:support|live|open|start) chat\b|\bchat (?:with|support)\b|\bmessenger\b", _said):
                print(f"      ! AI hedefi reddedildi (destek sohbeti): {_said.strip()[:60]}")
                ai_target = None
        if ai_target is not None and not adapter._starter_is_inside_active_form(ai_target):
            ai_label = adapter._action_label(ai_target)
            ai_t0 = time.perf_counter()
            try:
                adapter.click_application_starter_fast(
                    ai_target, f"{adapter.name} supervisor application starter"
                )
                run.starter_clicked = True
                print(
                    f"      -> AI target FAST: {ai_label or run.supervisor.get('target_text') or 'Apply'} "
                    f"({int((time.perf_counter()-ai_t0)*1000)}ms)"
                )
                if adapter._fast_visible_application_field_count() >= 1:
                    run.classify_as_form("ai_target_revealed_controls")
            except Exception as exc:
                print(f"      ! AI target click fallback: {type(exc).__name__}: {exc}")
    if run.page_type == "security_manual" or run.next_action == "manual_security":
        # Page text such as VERIFY is not CAPTCHA proof.  Vendors keep
        # it mounted after a successful token, so let the deterministic
        # widget/token checker decide. It raises for a live challenge
        # and returns for a solved or safely deferred inline challenge.
        adapter.check_security(defer_if_form_unfinished=True)
        run.classify_as_form("security_hint_overridden")
        run.supervisor["security_hint_overridden"] = True
        print(
            "      [SECURITY-PROOF] AI security hint rejected; "
            "live widget/token state permits form processing"
        )
    # THE APPLICANT CAN PRESS SUBMIT TOO. HeyJobs' last button was unknown,
    # the applicant sent the filled form by hand, and the recovery pass landed
    # on /apply/success with no submit of its own on record: the hint was
    # ignored and "Deine Bewerbungen" in the site header was pressed as Next.
    form_started = bool(getattr(adapter, "_application_form_started", False))
    if (run.submitted_once or form_started) and (
        run.page_type == "submitted" or run.next_action == "submitted"
    ):
        # AI classification is a hint, never submission proof.  Require
        # the deterministic success detector to confirm the live page.
        evidence = adapter.success_evidence(submitted=True)
        if evidence.confirmed:
            return SubmissionResult(
                "SUBMITTED",
                "Başarı ekranı doğrulandı.",
                confirmation=evidence.confirmation,
                metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
            )
        if not run.submitted_once and evidence.probable and "visible_error" not in evidence.reasons:
            return SubmissionResult(
                "UNCONFIRMED",
                "Başvuru sayfası başarı ekranına geçti; gönderim motor dışında yapıldı.",
                metadata={"success_score": evidence.score, "success_reasons": evidence.reasons,
                          "confidence": "probable"},
            )
        print("[SUBMIT-VERIFY] AI submitted hint ignored; success evidence yok.")

    # A SALES FORM IS NOT AN APPLICATION. Workleap's page led to /demo and the
    # engine filled the "book a demo" form with the applicant's details.
    if re.search(r"^https?://[^/]+/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:book-?a-?|request-?a?-?|get-?a-?|schedule-?a-?)?"
                 r"(?:demo|contact-?sales|free-?trial|pricing)/?(?:[?#]|$)", str(adapter.page.url or ""), re.I):
        from ...exceptions import ManualCheckpoint
        raise ManualCheckpoint(f"Satış/demo sayfası; başvuru değil ({adapter.page.url[:80]})", code="vendor_site", recoverable=False)
    print(f"    {adapter.name} adım {step}: {adapter.page.url}")
    from app.browser import ensure_drawn
    ensure_drawn(adapter.page)
    # A POSTING THAT SENDS YOU TO THE JOB LIST IS GONE. emagine redirected
    # /jobs/182434/... to /jobs/all; the supervisor called the list an
    # application form and typed the answers into its search filter
    # (2026-11-26). The advert's own id missing from a listing URL ends it.
    _error_page_names_the_account(adapter)
    _posting_redirected_to_list(adapter)
    # THE SITE SAYS THIS IS A REPEAT. Amazon answers Apply on a job already
    # applied to with .../summary?result=duplicate; the run then pressed
    # "Applications" until the loop guard stopped it (2026-10-25).
    if re.search(r"[?&]result=duplicate(?:&|$)", str(adapter.page.url or ""), re.I):
        from ...exceptions import ManualCheckpoint
        raise ManualCheckpoint("başvuru zaten var (result=duplicate)", code="already_applied", recoverable=False)
    # ...or that the applicant reached its cap of open applications
    # (result=application_limit_reach): no form exists until it lifts.
    if re.search(r"[?&]result=application_limit", str(adapter.page.url or ""), re.I):
        from ...exceptions import ManualCheckpoint
        raise ManualCheckpoint("site başvuru sınırına ulaşıldı (application_limit_reach)", code="application_limit", recoverable=False)
    # A VENDOR'S OWN WEBSITE IS NOT THE EMPLOYER'S APPLICATION. Vantage Towers'
    # SuccessFactors error page linked "SuccessFactors"; the run followed it to
    # sap.com, then registered the applicant for an SAP webcast on ON24 with
    # marketing opt-in "Both" (2026-11-11). Career subdomains stay allowed.
    host = re.sub(r"^https?://([^/?#]+).*$", r"\1", str(adapter.page.url or "").casefold())
    if re.fullmatch(
        r"(?:www\.)?(?:sap|successfactors|workday|oracle|greenhouse|lever|smartrecruiters|personio|teamtailor|icims|"
        r"jobvite|bamboohr|recruitee|workable|ashbyhq|softgarden|onlyfy|taleo|avature|eightfold|phenom|"
        r"cornerstoneondemand|ukg|adp|dayforce|ceridian|breezy|jazzhr|pinpointhq)\.(?:com|io|co|de|net|ai|hr)"
        r"|(?:[\w-]+\.)*on24\.com|(?:[\w-]+\.)*(?:sap|oracle|workday)\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:products|events|webinars?)",
        host,
    ):
        from ...exceptions import ManualCheckpoint
        raise ManualCheckpoint(f"ATS sağlayıcısının kendi sitesine çıkıldı ({host}); başvuru değil", code="vendor_site", recoverable=False)
    # AN EMPLOYER'S TEST SYSTEM TAKES NO APPLICATIONS. CPS Energy's advert led to
    # an Oracle "-dev1" host whose server refused every Submit (2026-12-26).
    if re.fullmatch(r"[\w]+-(?:dev|test)\d*\.fa\.(?:[\w-]+\.)*oraclecloud\.com", host):
        from ...exceptions import ManualCheckpoint
        raise ManualCheckpoint(f"İşverenin deneme sistemi ({host}); başvuru alınmıyor", code="vendor_site", recoverable=False)
    # A US FEDERAL JOB IS FOR US CITIZENS, and its questionnaire is signed
    # under penalty of law. The run filled one for the Army Corps in
    # Wiesbaden (2026-12-12), "I did not use a large language model" included.
    from ....job_filters import federal_site
    if federal_site(host):
        from ...exceptions import ManualCheckpoint
        raise ManualCheckpoint(f"ABD federal ilanı ({host}); yalnız ABD vatandaşına açık", code="vendor_site", recoverable=False)
    # SUCCESSFACTORS' DEEP APPLY LINK CAN LAND ON ITS ERROR PAGE ("An error
    # occurred while processing your request"): G+D, ALDI, Danish Crown,
    # Vantage Towers (2026-11-11). The posting's own job_listing page carries
    # a working Apply button; it is opened once per job.
    url_now = str(adapter.page.url or "")
    if re.search(r"(?i)successfactors\.|sapsf\.", url_now) and re.search(r"[?&]career_job_req_id=\d+", url_now) \
            and not getattr(adapter, "_sf_listing_retry", False):
        try:
            body = str(adapter.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 4000)") or "")
        except Exception:  # noqa: BLE001
            body = ""
        if re.search(r"(?i)an error occurred while processing your request|error page|page you requested|not authorized to access the functionality", body):
            adapter._sf_listing_retry = True
            listing = re.sub(r"([?&]career_ns=)[a-z_]+", r"\1job_listing", url_now)
            if "career_ns=" not in listing:
                listing += "&career_ns=job_listing"
            print(f"      [SF-ERROR] SuccessFactors hata sayfası; ilan sayfası açılıyor: {listing[:120]}")
            obs.event("successfactors.error_page_listing", url=listing[:200])
            try:
                adapter.page.goto(listing, wait_until="domcontentloaded", timeout=30000)
                adapter.page.wait_for_timeout(2500)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "sf_error_listing")
            adapter.stage = "landing"
    # THE SAME ERROR ON AN ADDRESS WITHOUT THE JOB (ENGIE, IDEMIA): the Apply
    # POST was lost. The posting itself is opened once more; its own Apply
    # posts the job again. Following the page's links led to sap.com.
    posting = str(getattr(getattr(adapter, "job", None), "posting_url", "") or "")
    if re.search(r"(?i)(?:successfactors|sapsf)\.", url_now) and not re.search(r"(?i)career_job_req_id=|jobid=", url_now) \
            and posting.startswith("http") and not re.search(r"(?i)(?:successfactors|sapsf)\.", posting) \
            and not adapter.job.posting_reopened:
        try:
            body = str(adapter.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 4000)") or "")
        except Exception:  # noqa: BLE001
            body = ""
        if re.search(r"(?i)an error occurred while processing your request|page you requested|not authorized to access the functionality", body):
            adapter.job.posting_reopened = True
            print(f"      [SF-ERROR] SuccessFactors hata sayfası; ilan yeniden açılıyor: {posting[:120]}")
            obs.event("successfactors.error_page_posting", url=posting[:200])
            try:
                adapter.page.goto(posting, wait_until="domcontentloaded", timeout=30000)
                adapter.page.wait_for_timeout(2500)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "sf_error_posting")
            adapter.stage = "landing"
            url_now = str(adapter.page.url or "")
    # A SUCCESSFACTORS SEARCH PAGE IS NOT THE FORM. Belden's and BASF's links
    # land on "careers?company=..." with Keywords / Distance / Postal Code:
    # the engine filled the search as an application and the page agent looped
    # (2026-11-13). The posting's own title is searched once and its result
    # row opened.
    if re.search(r"(?i)successfactors\.|sapsf\.", url_now) and "career_job_req_id" not in url_now \
            and not getattr(adapter, "_sf_search_tried", False):
        search_box = ('input[name="keyword"], input[aria-label="Keywords"], input[aria-label="Title" i], '
                      'input[placeholder="Title" i], input[name*="keyword" i]')
        try:
            keyword = adapter.page.locator(search_box).first
            has_search = keyword.count() > 0 and keyword.is_visible()
            # Belden's career home shows a "Job Search" tab, not the box: the
            # page agent then searched by hand for seven steps (2026-11-17).
            if not has_search:
                tab = adapter.page.get_by_role("link", name=re.compile(r"^\s*job search\s*$", re.I)).first
                if tab.count() and tab.is_visible():
                    tab.click(timeout=5_000)
                    adapter.page.wait_for_timeout(3_000)
                    keyword = adapter.page.locator(search_box).first
                    has_search = keyword.count() > 0 and keyword.is_visible()
        except Exception:  # noqa: BLE001
            has_search = False
        title = str(getattr(getattr(adapter, "job", None), "title", "") or "").strip()
        # THE JOB'S OWN REGISTER-AND-APPLY PAGE CARRIES A SEARCH BOX TOO. Its
        # title names the opening ("Career Opportunities: System Engineer
        # (87900)") and it holds a password box; Alstom's was searched and the
        # job reported missing (2026-12-12).
        if has_search:
            try:
                has_search = not adapter.page.evaluate(
                    "() => /^[^:]{4,40}:\\s*\\S.*\\(\\d+\\)\\s*$/.test(document.title || '')"
                    " && !!document.querySelector('input[type=password]')"
                    # Signed in, the application itself: its "Title" (Mr/Ms)
                    # box matched the search's and the filled form was left
                    # as "posting not found" (H-FARM, 2026-12-12).
                    " || document.querySelectorAll('.rcmFormElement').length >= 4"
                    # The newer wizard (Ryanair): address "#/ja", ui5-wizard.
                    " || /#\\/ja\\b/.test(location.hash)"
                    " || [...document.querySelectorAll('*')].some(e => /^UI5-WIZARD/.test(e.tagName))"
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "sf_search_is_application")
        if has_search and title:
            adapter._sf_search_tried = True
            missing = False
            try:
                keyword.fill(title)
                keyword.press("Enter")
                adapter.page.wait_for_timeout(4500)
                wanted = re.compile(rf"^\s*{re.escape(title)}\s*$", re.I)
                loose = re.compile(re.escape(re.sub(r"\s*\((?:m|f|w|d|x)(?:/[mfwdx])+\)\s*$", "", title, flags=re.I)), re.I)

                def _hit():
                    found = adapter.page.locator("a").filter(has_text=wanted).first
                    return found if found.count() else adapter.page.locator("a").filter(has_text=loose).first

                hit = _hit()
                # Enter does not search on every tenant (EY: the count stayed
                # at 417); the page's own "Search Jobs" button does.
                if hit.count() == 0:
                    button = adapter.page.get_by_role("button", name=re.compile(r"^\s*search jobs\s*$", re.I)).first
                    if button.count() and button.is_visible():
                        # A missing result is the verdict even if the read
                        # below fails: the click may navigate away.
                        missing = True
                        button.click()
                        adapter.page.wait_for_timeout(5000)
                        try:
                            adapter.page.wait_for_load_state("domcontentloaded", timeout=10000)
                        except Exception:  # noqa: BLE001
                            pass
                        # EY's button leaves for its public site (careers.ey.com),
                        # whose search does not know the LinkedIn title either.
                        if not re.search(r"(?i)successfactors\.|sapsf\.", str(adapter.page.url or "")):
                            # ...but a SuccessFactors career site (RMK
                            # "/search") is the same tenant, and the click
                            # dropped the keyword: Hiab's careers.hiab.com
                            # listed all 83 jobs for "" (2026-11-17). Its own
                            # search takes ?q=.
                            from urllib.parse import quote, urlsplit
                            public = urlsplit(str(adapter.page.url or ""))
                            # IDEMIA's button lands on the site's home page
                            # (careers.idemia.com/); its search is /search too.
                            if not public.netloc:
                                raise LookupError("search left the SuccessFactors site")
                            plain = re.sub(r"\s*\((?:m|f|w|d|x)(?:/[mfwdx])+\)\s*$", "", title, flags=re.I)
                            adapter.page.goto(f"{public.scheme}://{public.netloc}/search/?q={quote(plain)}",
                                              wait_until="domcontentloaded", timeout=30000)
                            adapter.page.wait_for_timeout(3000)
                        hit = _hit()
                missing = hit.count() == 0
                if hit.count():
                    print(f"      [SF-SEARCH] arama sayfası; ilan arandı ve açılıyor: {title[:60]}")
                    obs.event("successfactors.search_open", title=title[:120])
                    hit.click()
                    adapter.page.wait_for_timeout(3000)
                    adapter.stage = "landing"
                else:
                    print(f"      [SF-SEARCH] arama sayfasında '{title[:60]}' bulunamadı")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "sf_search_open")
                # A slow site is not a missing posting: Hiab's search timed
                # out (504 minutes earlier) and the job was closed for good.
                if not isinstance(_obs_exc, LookupError):
                    missing = False
            # THE POSTING IS NOT ON THE SITE: nothing to apply to. EY's Polish
            # LinkedIn ads link to the bare search; the titles exist nowhere
            # on EY's site and the engine filled the search form as an
            # application, six jobs in one run (2026-11-14).
            if missing:
                from ...exceptions import ManualCheckpoint
                raise ManualCheckpoint(
                    f"ilan sitede bulunamadı (SuccessFactors araması: {title[:80]})",
                    code="posting_not_found", recoverable=False,
                )
    # AN EMBEDDED ASHBY BOARD NAMES THE POSTING IN ITS URL. YGO's
    # "careers?ashby_jid=<uuid>" showed only the open-positions list and the
    # job stopped as action_not_found (2026-11-12). Ashby's own page for that
    # id is the application; opened once per job.
    jid = re.search(r"[?&]ashby_jid=([0-9a-f-]{36})", url_now) or re.search(
        r"[?&]ashby_jid=([0-9a-f-]{36})", str(getattr(getattr(adapter, "job", None), "external_url", "") or ""))
    # The company page's "Send your application" can lead to Ashby's LIST
    # (jobs.ashbyhq.com/ygo): the id is still the job's own.
    on_ashby_list = re.fullmatch(r"https://jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)/?(?:\?.*)?", url_now)
    if jid and ("ashbyhq.com" not in url_now or on_ashby_list) and not getattr(adapter, "_ashby_direct_tried", False):
        adapter._ashby_direct_tried = True
        try:
            slug = on_ashby_list.group(1) if on_ashby_list else str(adapter.page.evaluate(r"""() => {
              const urls = [...document.querySelectorAll('a[href*="ashbyhq.com/"],iframe[src*="ashbyhq.com/"],script[src*="ashbyhq.com/"]')]
                .map(e => e.href || e.src || '');
              for (const u of urls) {
                const m = u.match(/(?:jobs\.)?ashbyhq\.com\/([A-Za-z0-9_.-]+)/);
                if (m && !/^(api|disclosure|privacy|security|embed|static|images)$/i.test(m[1])) return m[1];
              }
              return '';
            }""") or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "ashby_slug")
            slug = ""
        if slug:
            direct = f"https://jobs.ashbyhq.com/{slug}/{jid.group(1)}/application"
            print(f"      [ASHBY] gömülü liste; ilanın kendi başvuru sayfası açılıyor: {direct}")
            try:
                adapter.page.goto(direct, wait_until="domcontentloaded", timeout=30000)
                adapter.page.wait_for_timeout(2500)
                adapter.stage = "landing"
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "ashby_direct")
    # Adapter hook: a step may open on a screen only that ATS knows how
    # to get past (Workday's three-door apply screen, for one).
    from ...exceptions import ManualCheckpoint
    try:
        adapter.before_step()
    except ManualCheckpoint:
        # The hook's own stop (employer's test, another posting's form) was
        # swallowed here and the step went on pressing Save (2026-12-28).
        raise
    except Exception as _obs_exc:  # noqa: BLE001 - never block a step
        obs.swallowed(_obs_exc, "before_step")
    supervisor_form_ready = run.supervisor_says_form
    if supervisor_form_ready:
        adapter.stage = "application_form"
        print(f"      -> AI supervisor: {run.page_type or run.next_action}; form işleniyor")

    return carry_on()
