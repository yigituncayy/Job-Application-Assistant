"""Is this an account wall, or a form with a password box on it?

The distinction decides who owns the page, and getting it wrong loses the
application either way.

Career landing pages expose harmless Sign in / Create account links in headers
and footers; treating those as a mandatory auth gate produced false
account_gate_unknown skips on pages that had no wall at all.  And
SuccessFactors-style ATSs put registration controls ABOVE the applicant form,
so a password alone must not hand the whole page to AccountFlow while resume,
address and salary questions sit beside it.

Structure outranks the classifier here: a provider outage, or a model that
calls the registration page an application form, must not bypass deterministic
account creation.  The expensive structural crawler is only run when the live
DOM actually shows password controls or the classifier explicitly says auth --
on a large careers page it can walk hundreds of controls before the first field
is filled and look like a frozen process.
"""

from __future__ import annotations

import time
import re
from typing import Any

from ..... import obs
from ...probe import mixed_application_surface, eval_deep
from ...exceptions import ManualCheckpoint
from .outcome import PhaseResult, carry_on, restart

NAME = "account_gate"


def applies(run: Any) -> bool:
    """Only where an auth wall could actually be.

    Two kinds of evidence, and nothing else counts: the classifier named this
    an auth page, or the live DOM has a password control on it. A header
    Sign-in link is neither, and treating one as a gate is what produced false
    account_gate_unknown skips on pages with no wall at all.
    """
    return (
        run.page_type in {"account_login", "google_oauth"}
        or run.next_action in {"handle_account", "google_oauth", "login"}
        or run.state.passwords > 0
        # A wall without a password box is still a wall. `state.account_gate`
        # requires the page to hold no application at all, so a careers page
        # with a Sign in link in its header still does not reach AccountFlow.
        or run.state.account_gate
        # The account's own form, whatever its button says: UltiPro's
        # "Almost there! Please provide your name to set up your account"
        # holds names, a phone and "Create account" -- no password, and the
        # button counted as a way forward, so the page read as an application
        # and "Create account" was refused as a decoy (Germain). A small,
        # application-free page AccountFlow recognises as registration is its.
        or _small_registration_step(run)
    )


def _small_registration_step(run: Any) -> bool:
    flow = getattr(run.adapter, "account_flow", None)
    state = run.state
    if flow is None or state.mixed_surface or state.files or state.fields > 8:
        return False
    try:
        return bool(flow._registration_form_visible())
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "account_gate.small_registration_step")
        return False


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    # A CV registration method beside an existing-account login is a way in,
    # not an auth wall. Observed on Jakala: upload -> Continue -> Sign Up.
    # AVATURE'S METHOD PAGE: "First time here? With resume" beside the login
    # box. Its own trigger comes first: a file put into the hidden box without
    # it does nothing, and the login was then tried with an account that does
    # not exist (Kyndryl, 2026-12-25).
    try:
        door = adapter.page.locator("a.uploadResumeTriggerFile, #methodButton--file").filter(visible=True).count()
    except Exception:  # noqa: BLE001
        door = 0
    if door:
        from .entry import _feed_hidden_resume_input
        if _feed_hidden_resume_input(run):
            return restart("CV başvuru yöntemi girişine verildi")
    attempts = getattr(adapter, "_resume_registration_attempts", set())
    route_url = str(adapter.page.url)
    if route_url not in attempts:
        offered = eval_deep(adapter.page, r"""() => {
          const ns=window.__EAA, root=ns.surface()||document.body;
          const methods=ns.deepQueryWithin(root,'[data-registermethod="file"]')
            .filter(el=>{
              const r=el.getBoundingClientRect(),s=getComputedStyle(el);
              return r.width>0&&r.height>0&&s.visibility!=='hidden';
            });
          if(methods.length!==1) return false;
          const forms=ns.deepQueryWithin(root,'form')
            .filter(f=>f.querySelector('input[type="file"]'));
          const form=methods[0].closest('form') || (forms.length===1?forms[0]:null);
          if(!form || !form.querySelector('input[type="file"]')) return false;
          form.setAttribute('data-eaa-resume-register-form','1');
          return true;
        }""", default=False)
        if offered:
            attempts.add(route_url)
            adapter._resume_registration_attempts = attempts
            if adapter.form.try_resume_upload_via_button():
                form = adapter.page.locator('[data-eaa-resume-register-form="1"]')
                ready = form.locator('input[type="file"]').evaluate_all(
                    "els=>els.some(e=>e.files&&e.files.length>0)"
                )
                advance = form.get_by_role('button', name=re.compile(r'^continue$', re.I))
                if ready and advance.count() == 1:
                    adapter.click_and_wait(advance, "CV registration route")
                    adapter.mark_progress()
                    return restart('CV ile kayıt formu açıldı')
    # Account/login handling belongs after the landing Apply/Start action.
    # Career landing pages often expose harmless Sign in/Create account
    # links in headers/footers; treating them as mandatory auth before the
    # real application opens caused false account_gate_unknown skips.
    account_state = run.page_type in {"account_login", "google_oauth"} or run.next_action in {
        "handle_account", "google_oauth", "login"
    }
    mixed_surface = (
        run.state.mixed_surface or mixed_application_surface(adapter.page)
    )
    should_probe_account = account_state and not mixed_surface
    if mixed_surface and account_state:
        print("[FORM-OWNERSHIP] mixed registration/application page; form engine retained")
    # Password/retype/registration structure is stronger evidence than
    # an AI page label. A provider outage or a supervisor mistakenly
    # calling the registration page "application_form" must not bypass
    # deterministic account creation. `_looks_like_account_gate` is
    # already guarded against harmless header Sign-in links.
    # V65: never run the expensive structural account crawler on an
    # already-recognized application form unless the live DOM actually
    # exposes password controls (or the supervisor explicitly says auth).
    # On large career pages this probe could crawl hundreds of controls
    # before the first field fill and look like a frozen process.
    structural_account_gate = False
    should_structural_account_probe = bool(
        account_state or run.state.passwords > 0 or run.state.account_gate
        or _small_registration_step(run)
    ) and not mixed_surface
    if should_structural_account_probe:
        _account_probe_t0 = time.perf_counter()
        try:
            structural_account_gate = adapter.account_flow._looks_like_account_gate()
        except Exception:
            structural_account_gate = False
        _account_probe_ms = int((time.perf_counter() - _account_probe_t0) * 1000)
        if _account_probe_ms >= 400:
            print(f"[PERF] structural account probe: {_account_probe_ms}ms")
    if structural_account_gate:
        should_probe_account = True
    elif not should_probe_account and not run.supervisor_says_form:
        should_probe_account = False
    handled = False
    if should_probe_account:
        try:
            handled = adapter.account_flow.handle_if_needed(adapter.click_and_wait)
        except Exception as exc:  # noqa: BLE001
            # A TARGET THAT VANISHED WAS A CLICK THAT NAVIGATED. Workday's
            # "Apply Manually" went to Sign In mid-click and the timeout
            # escaped as a crash; the new page is read again instead.
            if type(exc).__name__ != "TimeoutError":
                raise
            obs.swallowed(exc, "account_gate.vanished_target")
            handled = True
    if handled:
        # "Handled" three times on one page is a loop, not progress (Swift:
        # 28 rounds of Sign In on the same URL).
        page_key = str(getattr(adapter.page, "url", "") or "").split("#", 1)[0]
        seen = getattr(adapter, "_account_gate_rounds", None)
        if not isinstance(seen, dict):
            seen = adapter._account_gate_rounds = {}
        seen[page_key] = seen.get(page_key, 0) + 1
        if seen[page_key] > 3:
            raise ManualCheckpoint(
                "Hesap kapısı aynı sayfada ilerlemiyor; giriş/kayıt döngüsü durduruldu.",
                code="account_gate_loop", recoverable=False,
            )
        adapter.stage = "account_gate"
        print("      -> account/login gate handled")
        adapter.mark_progress()
        return restart('hesap/giriş kapısı işlendi')

    return carry_on()
