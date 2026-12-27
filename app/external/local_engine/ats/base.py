from __future__ import annotations
from ..probe.vendor_frames import app_frames

import hashlib
import re
import time
from abc import ABC, abstractmethod

from playwright.sync_api import Page

from ..probe import (
    application_form_open,
    deep_script,
    find_application_starter as probe_application_starter,
    live_scopes,
    starter_inside_active_form,
)
from ..action_words import (
    completed_state_alternation,
    completed_state_regexes,
    decoy_regexes,
    next_regexes,
    non_application_alternation,
    non_application_regexes,
    session_exit_alternation,
)
from ..answer_engine import AnswerEngine
from ..config import AppConfig
from ..database import Database
from ..debug_capture import DebugCapture
from ..dom_utils import (
    find_clickable,
    has_security_challenge,
    page_text,
    safe_click,
)
from ..exceptions import ApplicationTimeout, LocationBlocked, ManualCheckpoint, SkipCurrentJob
from ..form_engine import FormEngine
from ..location_block import detect_location_block
from ..account_flow import AccountFlowManager
from ..credential_vault import CredentialVault
from ..submission_state import SubmissionSuccessDetector, SuccessEvidence
from ..models import JobContext, ProgressSnapshot, SubmissionResult
from ..profile import ProfileStore
from .... import obs


#: True when the starter is covered where it can be clicked and an identical
#: twin is not; the twin is tagged data-eaa-starter-twin="1".
_STARTER_TWIN_JS = r"""
el => {
  const free = node => {
    node.scrollIntoView({block: 'center', behavior: 'instant'});
    const r = node.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return !!top && (top === node || node.contains(top));
  };
  const y = scrollY;
  if (free(el)) { scrollTo(0, y); return false; }
  const name = n => String(n.getAttribute('aria-label') || n.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const twins = [...document.querySelectorAll(el.tagName)].filter(n => n !== el && n.offsetParent
    && name(n) === name(el) && (n.getAttribute('href') || '') === (el.getAttribute('href') || ''));
  document.querySelectorAll('[data-eaa-starter-twin]').forEach(n => n.removeAttribute('data-eaa-starter-twin'));
  for (const n of twins) {
    if (free(n)) { n.setAttribute('data-eaa-starter-twin', '1'); return true; }
  }
  scrollTo(0, y);
  return false;
}
"""


class ATSAdapter(ABC):
    name = "generic"
    success_patterns = re.compile(
        r"thank you for applying|application submitted|application received|"
        r"successfully applied|your application has been sent|we have received your application|"
        r"vielen dank (?:fur|für) ihre bewerbung|bewerbung (?:wurde )?(?:erfolgreich )?(?:gesendet|eingereicht)|"
        r"ihre bewerbung ist eingegangen|(?:deine|ihre) (?:kurz)?bewerbung erhalten|wir haben (?:deine|ihre) (?:kurz)?bewerbung|candidatura (?:inviata|ricevuta)|grazie per (?:la )?candidatura|"
        r"candidature (?:envoyee|envoyée|recue|reçue)|merci pour votre candidature|"
        r"sollicitatie (?:verzonden|ontvangen)|bedankt voor (?:uw|je) sollicitatie|"
        r"solicitud (?:enviada|recibida)|gracias por (?:tu|su) solicitud|"
        r"candidatura (?:enviada|recebida)|obrigado pela candidatura|"
        r"aplikacja (?:wyslana|wysłana|otrzymana)|dziekujemy za aplikacje|dziękujemy za aplikację",
        re.I,
    )

    def __init__(
        self,
        page: Page,
        job: JobContext,
        db: Database,
        profile: ProfileStore,
        config: AppConfig,
        debug: DebugCapture,
    ) -> None:
        self.page = page
        # V104. Which part of the application flow we are in. Read by the AI
        # runtime and written into every incident row. It was never assigned by
        # any adapter, so all 29 recorded incidents carried stage="" and the
        # data could not answer "where does this actually break?".
        self.stage = "start"
        self.job = job
        self.db = db
        self.profile = profile
        self.config = config
        self.debug = debug
        try:
            description_hint = page_text(page, limit=24_000)
        except Exception:
            description_hint = job.description or ""
        # The queue row carries no description; the ATS page is the advert.
        if not job.description and description_hint:
            job.description = description_hint[:6000]
        if not job.pay_country and description_hint:
            from app.country_pay import advert_pay_country

            job.pay_country = advert_pay_country(
                job.location, description_hint, role=job.title,
            )
            if job.pay_country:
                print(f"      [SALARY] ilan birden çok ülkeden alıyor; maaş ülkesi: {job.pay_country}")
        self.files = profile.files_for_job(
            job.location,
            title=job.title,
            description=job.description,
            company=job.company,
        )
        self.answer_engine = AnswerEngine(
            db,
            profile,
            int(config.get("runtime", "answer_timeout_seconds", 120)),
            auto_accept_required_consents=bool(
                config.get("runtime", "auto_accept_required_consents", True)
            ),
        )
        self.form = FormEngine(
            page,
            self.answer_engine,
            db,
            job,
            self.files,
            self.name,
        )
        # The engine has its own reasons to press "Add" -- an empty collection,
        # a collapsed panel -- and on a site that writes the history itself
        # every one of them opens a card nobody should be filling.
        self.form.history_written_by_the_site = bool(self.history_written_by_the_site)
        vault_path = config.path("credential_vault")
        self.credential_vault = CredentialVault(vault_path)
        self.account_flow = AccountFlowManager(
            page, profile, config, self.credential_vault
        )
        self.account_flow.question_filler = lambda: self.form.fill_visible_form()
        self.account_flow.job_url = str(getattr(job, "external_url", "") or "")
        # The mailbox wait honours P and Ctrl+C: it used to sit out its 90 s
        # inside IMAP while the operator had paused and typed the code.
        self.account_flow.cancel_check = self.check_cancelled
        self.success_detector = SubmissionSuccessDetector()
        self._last_success_evidence = SuccessEvidence()
        self._submission_attempted = False
        self._last_progress = self._snapshot()
        # The outer processor installs its current-job cancellation callback
        # immediately after adapter construction.  Keep the contract on the
        # common adapter base so every adapter can poll it safely, including
        # before a FormEngine operation begins.
        self.cancel_check = None
        #: Highest manual-pause generation this adapter has observed, and the
        #: one the running flow has already reacted to.
        self._manual_pause_generation = 0
        self._manual_resume_seen = 0
        #: Installed by the running flow so a manual resume can reach it.
        self.on_manual_resume = None
        # Manuel sekme modunda True: form zaten açık kabul edilir.
        self.assume_form_open = False
        # Optional AI hooks are installed by LocalFallbackProcessor after the
        # adapter is built.  They are deliberately optional: deterministic ATS
        # operation must remain valid when AI is disabled or unavailable.
        self.page_supervisor = None
        self.ai_preflight = None
        self.ai_action = None

    @abstractmethod
    def run(self) -> SubmissionResult:
        raise NotImplementedError

    def check_cancelled(self) -> None:
        """Run the optional current-job cancellation callback.

        Missing callbacks are a normal state for standalone adapter tests and
        integrations.  Exceptions from an installed callback intentionally
        propagate so HotSkip/current-job cancellation remains immediate.

        The callback also returns the manual-pause generation, which this used
        to throw away.  That is why a manual takeover repaired the form and the
        FLOW carried on exactly as before: the form engine dropped its caches,
        but the step loop kept its classification, its step budget and its idea
        of what it had already tried.
        """
        callback = getattr(self, "cancel_check", None)
        if not callable(callback):
            return
        generation = callback()
        if (
            isinstance(generation, int)
            and generation > int(getattr(self, "_manual_pause_generation", 0))
        ):
            self._manual_pause_generation = generation
            observer = getattr(self, "on_manual_resume", None)
            if callable(observer):
                observer()

    def manual_resume_pending(self) -> bool:
        """True once per manual resume, for whoever resets its own counters."""
        if getattr(self, "_manual_resume_seen", 0) < int(
            getattr(self, "_manual_pause_generation", 0)
        ):
            self._manual_resume_seen = int(self._manual_pause_generation)
            return True
        return False

    def supervisor_state(self) -> dict:
        """Return page-supervisor state without making AI a runtime dependency."""
        # A PAGE THAT IS ALREADY A FORM NEEDS NO MODEL TO SAY SO. The model
        # was asked on every page change (228 calls, ~12 min of a 3.6 h run,
        # 2026-10-17; user: "her sayfa değiştiğinde AI çağırılamaz"). It
        # stays for pages the structure cannot read: no form, unknown CTA.
        try:
            if self.application_form_already_open(3):
                return {
                    "page_type": "application_form",
                    "next_action": "run_form",
                    "target_text": "",
                    "confidence": 1.0,
                    "deterministic": True,
                }
        except Exception as _obs_exc:  # noqa: BLE001 - the model still answers
            print(f"[AI-SUPERVISOR] structural form check failed: {type(_obs_exc).__name__}")
        callback = getattr(self, "page_supervisor", None)
        if callable(callback):
            try:
                result = callback()
                if isinstance(result, dict) and result:
                    return result
            except Exception as exc:
                print(f"[AI-SUPERVISOR] optional hook failed: {type(exc).__name__}: {exc}")

        # Fail over to live structure.  This fallback intentionally does not
        # claim submission/security success; those have separate hard gates.
        try:
            fields = list(self.form.extract_fields())
        except Exception:
            fields = []
        if fields:
            return {
                "page_type": "application_form",
                "next_action": "run_form",
                "target_text": "",
                "confidence": 1.0,
                "deterministic": True,
            }
        return {
            "page_type": "landing",
            "next_action": "unknown",
            "target_text": "",
            "confidence": 0.0,
            "deterministic": True,
        }

    def ai_preflight_state(self, purpose: str = "preflight") -> dict:
        """Run the optional form audit; provider failure is a safe soft miss."""
        callback = getattr(self, "ai_preflight", None)
        if not callable(callback):
            return {"ready": True, "skipped": True, "provider_unavailable": True}
        try:
            result = callback(str(purpose or "preflight"))
        except Exception as exc:
            print(f"[AI-AUDIT] optional hook failed: {type(exc).__name__}: {exc}")
            return {
                "ready": True,
                "provider_unavailable": True,
                "reason": str(exc),
            }
        if not isinstance(result, dict):
            return {
                "ready": True,
                "provider_unavailable": True,
                "reason": "invalid_preflight_response",
            }
        return result

    def ai_click_state(
        self,
        purpose: str = "transition",
        *,
        allow_final_submit: bool = False,
    ) -> dict:
        """Delegate one observed click to AI when the optional hook is live."""
        callback = getattr(self, "ai_action", None)
        if not callable(callback):
            return {"executed": False, "reason": "ai_action_unavailable"}
        try:
            result = callback(
                str(purpose or "transition"),
                allow_final_submit=bool(allow_final_submit),
            )
        except TypeError:
            # Compatibility with positional callback implementations.
            try:
                result = callback(
                    str(purpose or "transition"), bool(allow_final_submit)
                )
            except Exception as exc:
                print(f"[AI-CLICK] optional hook failed: {type(exc).__name__}: {exc}")
                return {"executed": False, "reason": str(exc)}
        except Exception as exc:
            print(f"[AI-CLICK] optional hook failed: {type(exc).__name__}: {exc}")
            return {"executed": False, "reason": str(exc)}
        return result if isinstance(result, dict) else {
            "executed": False,
            "reason": "invalid_ai_action_response",
        }

    def application_form_already_open(self, min_controls: int = 3) -> bool:
        """Sayfada ZATEN gerçek bir başvuru formu açık mı?

        Manuel sekme modunda kullanıcı formu kendisi açıp hazırlıyor; motorun
        yeniden "Apply" araması hem zaman kaybı hem de riskli: sticky header'daki
        bir Apply'a basmak formu sıfırlayabiliyor ya da başka sekmeye
        götürebiliyor.

        Karar yapısal ve shadow DOM'u da okur; gövdesi ``probe/surface.py``.
        """
        return application_form_open(self.page, min_controls)

    def _starter_is_inside_active_form(self, locator) -> bool:
        """Reject landing-CTA candidates that actually belong to a live form."""
        return starter_inside_active_form(locator)

    def _fast_visible_application_field_count(self) -> int:
        """Return the current structural form-control count without AI."""
        probe = getattr(self, "_fast_post_starter_probe", None)
        if callable(probe):
            try:
                return max(0, int((probe() or {}).get("field_count") or 0))
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_fast_visible_application_field_count")
        try:
            return len(self.form.extract_fields())
        except Exception:
            return 0

    def click_application_starter_fast(self, locator, stage: str) -> None:
        """Click a verified starter using the normal navigation/popup guard."""
        # Gone from the page (a dialog closed, a re-render): every step below
        # would wait its own timeout for it, 25 s in all. The caller's own
        # follow-up (the link's address, a fresh look) goes on at once.
        try:
            if locator.count() == 0:
                obs.event("action.starter_gone", level="WARNING", stage=str(stage)[:80])
                return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "click_application_starter_fast.count")
        try:
            locator.evaluate(
                "el => el.setAttribute('data-eaa-application-starter-clicked','1')"
            )
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "click_application_starter_fast")
        # A STARTER THAT OPENS A MENU IS HALF A CLICK. SuccessFactors (ADB
        # SAFEGATE) "Apply now ▾" opens a menu whose "Apply Now" row is the
        # way in; pressing the toggle again only closed it. Note the menu now,
        # press its apply row right after the toggle.
        try:
            is_toggle = bool(locator.evaluate(
                "el => el.getAttribute('data-toggle') === 'dropdown' || el.getAttribute('aria-haspopup') === 'true'"
                " || el.getAttribute('aria-haspopup') === 'menu' || /dropdown-toggle/.test(String(el.className || ''))"
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "click_application_starter_fast.menu")
            is_toggle = False
        # A PRIVACY WINDOW OVER THE POSTING TAKES EVERY CLICK. Dayforce shows
        # "I agree to the Privacy Statement / Save" on the advert itself: 45 s
        # to two minutes went before the form opened (2026-12-27).
        form = getattr(self, "form", None)
        if form is not None and form.accept_ticked_privacy_dialog():
            self.page.wait_for_timeout(300)
        # A COVERED STARTER HAS A TWIN. Schwarz draws "Apply Now" twice; the
        # first sits under the site header at the page top, which takes every
        # click -- 2 x 8 s before the start went on (2026-12-21). The same
        # control lower on the page is pressed instead.
        try:
            if locator.evaluate(_STARTER_TWIN_JS):
                twin = self.page.locator('[data-eaa-starter-twin="1"]').first
                if twin.count():
                    obs.event("action.starter_twin", stage=str(stage)[:80])
                    locator = twin
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "click_application_starter_fast.twin")
        self.click_and_wait(locator, stage, scroll_answers=True)
        if is_toggle:
            self._press_starter_menu_row(locator, stage)

    def _press_starter_menu_row(self, toggle, stage: str) -> bool:
        """The apply row of the menu a starter toggle just opened.

        Read from the toggle's own container (ids repeat: two "Apply now"
        buttons, two menus). The row may carry its name only in aria-label
        (Wiser Technology: <a role=menuitem aria-label="Apply Now">), and a
        "Start applying with LinkedIn" row is a third-party channel.
        """
        from ..action_words import is_third_party_apply

        try:
            rows = toggle.locator("xpath=..").locator('[role="menuitem"], a')
            for index in range(min(rows.count(), 12)):
                row = rows.nth(index)
                if not row.is_visible():
                    continue
                said = " ".join(
                    part for part in (
                        (row.inner_text() or "").strip(), row.get_attribute("aria-label") or "",
                    ) if part
                )
                if not re.search(r"\b(apply|bewerb|postul|solicit|sollicit|candidat|ba[sş]vur)", said, re.I):
                    continue
                if is_third_party_apply(said) or re.search(r"linkedin|indeed|xing|facebook|google|help|faq|hilfe", said, re.I):
                    continue
                print(f"      [ENTRY] açılır menüden seçildi: {said[:40]}")
                self.click_and_wait(row, f"{stage} menu", scroll_answers=True)
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "click_application_starter_fast.menu_row")
        return False

    def _dialog_application_choice(self):
        """The right button inside an open "start your application" dialog.

        A modal covers the page's own Apply button, so pressing that again only
        re-opens the same dialog - which is exactly how a Workday run spun on
        one URL forever. Ranking is done here rather than through the shared
        text matcher, because the order between "Apply Manually" and a bare
        "Apply" has to be exact, and "Use My Last Application" (which submits a
        stale application) must never win.
        """
        try:
            found = self.page.evaluate(deep_script(
                r"""
                () => {
                  const E = window.__EAA;
                  const clean = v => String(v || '')
                    .replace(/\s+/g, ' ').trim().toLowerCase();
                  const visible = el => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 1 && r.height > 1
                      && s.display !== 'none' && s.visibility !== 'hidden'
                      && s.opacity !== '0';
                  };
                  // The open modal first, whatever it is built from -- a
                  // Bootstrap .modal carries no role at all -- and nothing
                  // behind it: those dialogs are as dead as the page.
                  const S = E.surface();
                  const dialogs = [...new Set([
                    ...(S ? [S] : []),
                    ...document.querySelectorAll('[role="dialog"],[aria-modal="true"],dialog[open]'),
                  ])].filter(el => {
                    const r = el.getBoundingClientRect();
                    return visible(el) && r.width > 120 && r.height > 80
                      && !E.inert(el, S);
                  });
                  if (!dialogs.length) return null;

                  const RANK = [
                    /^apply manually$/, /^apply as guest$/, /^continue as guest$/,
                    /^continue without (?:an )?account$/,
                    /^continue to application$/, /^continue application$/,
                    /^start(?: your)? application$/, /^apply(?: now)?$/,
                  ];
                  const DENY = /autofill|last application|previous application|upload|resume|cv|sign in|log in|create account|privacy|terms|cookie|policy/;

                  let best = null, bestRank = RANK.length;
                  for (const dialog of dialogs) {
                    for (const el of dialog.querySelectorAll(
                      'button, a[href], [role="button"], input[type=submit], input[type=button]'
                    )) {
                      if (!visible(el) || el.disabled) continue;
                      if (el.hasAttribute('data-eaa-application-starter-clicked')) continue;
                      const label = clean(
                        el.innerText || el.textContent || el.getAttribute('aria-label')
                        || el.getAttribute('title') || el.value || ''
                      );
                      if (!label || DENY.test(label)) continue;
                      for (let i = 0; i < RANK.length; i++) {
                        if (i < bestRank && RANK[i].test(label)) {
                          best = el; bestRank = i; break;
                        }
                      }
                    }
                  }
                  if (!best) return null;
                  document.querySelectorAll('[data-eaa-dialog-choice]')
                    .forEach(el => el.removeAttribute('data-eaa-dialog-choice'));
                  best.setAttribute('data-eaa-dialog-choice', '1');
                  best.setAttribute('data-eaa-application-starter-clicked', '1');
                  return clean(best.innerText || best.textContent || '');
                }
                """
            ))
        except Exception:  # noqa: BLE001
            return None
        if not found:
            return None
        locator = self.page.locator('[data-eaa-dialog-choice="1"]').first
        if not locator.count():
            return None
        print(f"      [DIALOG] açık pencerede seçildi: {found[:60]}")
        return locator

    def find_application_starter(self):
        """Find only an application-entry CTA, never a final in-form Submit.

        An open modal owns the page: its buttons are searched first, because
        the CTA behind it can no longer make progress.
        """
        inside = self._dialog_application_choice()
        if inside is not None and not self._starter_is_inside_active_form(inside):
            return inside

        listed = self._listing_card_starter()
        if listed is not None:
            return listed

        candidate = find_clickable(
            self.page,
            (
                # The open menu's own choice before the button that opened it.
                r"^direct application$", r"^direktbewerbung$",
                r"^apply(?: now)?$", r"^apply for this job$", r"^apply to this job$",
                r"^start(?: your)? application$", r"^begin application$",
                r"^apply manually$", r"^apply as guest$",
                # Some boards offer the application only behind a channel
                # choice: "Apply with E-mail" next to "Apply with LinkedIn"
                # and "Apply with <partner>". The e-mail/direct route is the
                # one that leads to a form we can fill; the others are
                # third-party logins and are excluded below.
                r"^apply with e-?mail", r"^apply by e-?mail",
                r"^apply directly", r"^apply without",
                r"^bewerben mit e-?mail", r"^postuler par e-?mail",
                r"^solicitar por correo", r"^candidati via e-?mail",
                r"^ansok med e-?post", r"^ansog med e-?mail",
                r"^continue application$", r"^continue as guest$",
                r"^jetzt bewerben$", r"^online bewerben$", r"^bewerben$",
                r"^postuler(?: maintenant)?$", r"^candidati(?: ora)?$",
                r"^solliciteren$", r"^solliciteer(?: nu)?$",
                r"^solicitar$", r"^candidatar(?:-se)?$", r"^aplikuj(?: teraz)?$",
                r"^ans[oö]k$", r"^s[oø]k$", r"^ans[oø]g$",
            ),
            exclude=(
                r"privacy", r"terms", r"legal", r"cookie", r"policy",
                r"linkedin", r"sign in", r"log in", r"create account",
                # Channel buttons that hand the applicant to a third party.
                r"indeed", r"xing", r"google", r"facebook",
                r"jobindex", r"monster", r"stepstone",
                r"single sign", r"sso", r"oauth",
                # Workday/Phenom site chrome, not this job's application.
                r"introduce yourself", r"search for jobs", r"job alert",
                r"create alert", r"career menu", r"talent (?:community|network)",
                r"join our talent", r"view all jobs", r"all openings",
            ),
            prefer_bottom=True,
            skip_navigation=True,
        )
        if candidate is None:
            # `find_clickable` reads the light DOM. A component-based ATS keeps
            # its buttons inside shadow roots, so on those pages this finder
            # reported "no way in" while the CTA was on screen. The deep probe
            # sees them, and refuses third-party channels and site furniture by
            # the same vocabulary this exclude list uses.
            deep_candidate, deep_label, _scan = probe_application_starter(self.page)
            if deep_candidate is not None and self._apply_names_another_job(deep_label):
                # ADP draws its "similar jobs" cards ("Apply for Administrator,
                # Public Sector Programs") before the job's own Apply; pressed,
                # the run moved to another posting (Softchoice, 2026-12-22).
                obs.event("action.other_job_apply_refused", label=str(deep_label)[:120])
                deep_candidate = None
            if deep_candidate is not None:
                print(f"      [ENTRY] shadow DOM giriş aksiyonu: {deep_label[:60]}")
                candidate = deep_candidate
        if candidate is None or self._starter_is_inside_active_form(candidate):
            return None
        try:
            candidate.evaluate(
                "el => el.setAttribute('data-eaa-application-starter-clicked','1')"
            )
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "find_application_starter")
        return candidate

    def _apply_names_another_job(self, label: str) -> bool:
        """ "Apply for <title>" whose title is not this job's."""
        named = re.match(r"(?i)\s*apply\s*(?:now\s*)?for\s*(.{6,})", str(label or ""))
        if not named or re.match(r"(?i)\s*(?:this|the|a|an|our)\b", named.group(1)):
            return False
        def words(text: str) -> set[str]:
            return set(re.findall(r"[a-zà-ÿ0-9]{3,}", str(text or "").casefold())) - {"the", "and", "for", "with", "job", "contract"}
        mine = words(getattr(getattr(self, "job", None), "title", ""))
        theirs = words(named.group(1))
        # "Network Engineer IV" is not "Network Engineer I" (2026-12-27).
        def level(text: str) -> set[str]:
            roman = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}
            return {roman.get(t, t) for t in re.findall(r"\b(?:iii|ii|iv|i|v|[1-5])\b", str(text or "").casefold())}
        my_level = level(getattr(getattr(self, "job", None), "title", ""))
        if my_level and level(named.group(1)) and not my_level & level(named.group(1)):
            return True
        # Half is not enough: "Systems Administrator" is not "Systems Engineer" (2026-12-27).
        return bool(mine and theirs) and len(mine & theirs) / min(len(mine), len(theirs)) <= 0.5

    def _listing_card_starter(self):
        """On a page listing several jobs, this job's own card's Apply."""
        from ..probe.starter import find_listing_card_starter

        title = str(getattr(getattr(self, "job", None), "title", "") or "")
        locator, label = find_listing_card_starter(self.page, title)
        if locator is None or self._starter_is_inside_active_form(locator):
            return None
        # A JOB'S OWN PAGE LISTS ITS TWINS UNDER "SIMILAR JOBS". TheFork's
        # jobId=8239312 showed another "Application Security Engineer"
        # (jobId=8239314); the card was taken for the entry and the job stopped
        # as "moved to another posting" (2026-11-12). A card whose link names a
        # different job id than this page is someone else's.
        try:
            href = str(locator.evaluate("el => (el.closest('a[href]') || el).getAttribute('href') || ''") or "")
        except Exception:  # noqa: BLE001
            href = ""
        here_ids = set(re.findall(r"\d{5,}", str(self.page.url or "")))
        card_ids = set(re.findall(r"\d{5,}", href))
        if here_ids and card_ids and not (here_ids & card_ids):
            return None
        print(f"      [ENTRY] ilan listesi: '{title[:50]}' kartı seçildi ({label[:30]})")
        obs.event("entry.listing_card", title=title[:120], label=label[:60])
        return locator

    def find_revealed_application_choice(self):
        """Find a second-stage Apply dropdown/menu item after the first CTA."""
        candidate = find_clickable(
            self.page,
            (
                r"^direct application$", r"^direktbewerbung$",
                r"^apply(?: now)?$", r"^apply manually$", r"^apply as guest$",
                r"^continue to application$", r"^continue application$",
                r"^continue as guest$", r"^start application$",
                r"^jetzt bewerben$", r"^bewerben$", r"^postuler$",
                r"^candidati$", r"^solliciteren$", r"^solicitar$",
            ),
            exclude=(r"linkedin", r"sign in", r"log in", r"create account"),
            prefer_bottom=True,
            selector=(
                '[role="menuitem"]:not([data-eaa-application-starter-clicked]), '
                '[role="option"]:not([data-eaa-application-starter-clicked]), '
                'button:not([data-eaa-application-starter-clicked]), '
                'a[href]:not([data-eaa-application-starter-clicked]), '
                '[role="button"]:not([data-eaa-application-starter-clicked])'
            ),
        )
        if candidate is None or self._starter_is_inside_active_form(candidate):
            return None
        return candidate

    def _handle_cookie_banner_once(self) -> None:
        """Dismiss the cookie banner once per page, not once per loop turn.

        The landing loop can run this several times on one URL. Each pass walks
        every frame and costs well over a second, and after the first pass
        there is nothing left to dismiss - that repetition was most of the
        "landing cookie/security precheck" figure in the log. The security
        check still runs every turn, because a challenge can appear later.
        """
        try:
            url = str(self.page.url or "")
        except Exception:  # noqa: BLE001
            url = ""
        seen = getattr(self, "_cookie_banner_done", None)
        if seen is not None and seen[0] == url and (time.monotonic() - seen[1]) < 45.0:
            return
        self.handle_cookie_banner()
        self._cookie_banner_done = (url, time.monotonic())

    def handle_cookie_banner(self) -> None:
        """Dismiss common CMP overlays across European career sites.

        Prefer reject/non-essential-off.  Fall back to accept-all only when a
        banner blocks the application.  This runs repeatedly because SPAs can
        inject the CMP after navigation.
        """
        # Fast-path common CMP vendor selectors. find_clickable below also
        # searches iframes, but vendor IDs are more reliable when available.
        reject_selectors = (
            '#onetrust-reject-all-handler',
            '#CybotCookiebotDialogBodyButtonDecline',
            '#didomi-notice-disagree-button',
            '[data-testid="uc-deny-all-button"]',
            '[data-action="reject-all"]',
            # OneTrust without a reject button (Paylocity: Cookies Settings /
            # Accept All / Close): Close dismisses the banner without consent.
            # Left open it sat over the form and every click waited on it.
            '#onetrust-banner-sdk .onetrust-close-btn-handler',
            # OneTrust's preference centre, once open, covers the page with
            # its own dark filter; its Reject All closes it.
            '#onetrust-pc-sdk .ot-pc-refuse-all-handler',
            # Oracle Guided Learning's welcome tip on Oracle Recruiting (Trillium):
            # its modal mask swallowed every click on APPLY NOW (2026-12-20).
            '.ogl-rw-tip button[id^="tooltipClose_"]',
        )
        accept_selectors = (
            '#onetrust-accept-btn-handler',
            '#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll',
            '#didomi-notice-agree-button',
            '[data-testid="uc-accept-all-button"]',
            '[data-action="accept-all"]',
            # Finsweet Cookie Consent (Factorial career pages).
            '[fs-cc="allow"]',
        )

        def click_selector(selectors: tuple[str, ...]) -> bool:
            for scope in [self.page, *[f for f in app_frames(self.page) if f is not self.page.main_frame]]:
                for selector in selectors:
                    try:
                        loc = scope.locator(selector).first
                        if loc.count() and loc.is_visible() and loc.is_enabled():
                            safe_click(loc, timeout=3_000)
                            self.page.wait_for_timeout(250)
                            return True
                    except Exception:
                        continue
            return False

        # ACCEPT FIRST (user, 2026-10-15): "ekrana cookie uyarısı çıkınca
        # kabullesin". A reject choice that some CMPs hide behind a settings
        # page left banners over the form; accepting closes every one.
        if click_selector(accept_selectors):
            return
        # A DIALOG THAT CALLS ITSELF THE COOKIE DIALOG, IN ANY LANGUAGE.
        # Recruitee's says "Agree to all"; unlisted, it lay over Xebia's and
        # DeepHealth's phone box and every click timed out (2026-12-08).
        try:
            dialog = self.page.locator(
                '[role="dialog"][aria-labelledby*="cookie" i], [role="dialog"][id*="cookie" i], '
                '[role="dialog"][aria-label*="cookie" i]'
            ).first
            if dialog.count() and dialog.is_visible():
                # Technomedia draws its three as <input type=button>: unread, the
                # window kept the keyboard and the phone box stayed empty (2026-12-26).
                buttons = dialog.locator("button, [role=button], input[type=button], input[type=submit]")
                for index in range(min(buttons.count(), 12)):
                    button = buttons.nth(index)
                    if not button.is_visible():
                        continue
                    said = str(button.evaluate("el => el.innerText || el.value || ''", timeout=800) or "")
                    if re.search(
                        r"(?i)\b(?:all|alle[mns]?|alles|tout|tous|toutes|tutt[ioe]|todo|todas|todos|tudo|wszystk\w+|"
                        r"alla|kaikki|v[sš]e\w*|t[uü]m\w*|[oö]sszes\w*|toate)\b", said,
                    ) and not re.search(
                        r"(?i)reject|declin|refus|ablehn|weiger|rifiut|rechaz|recus|odrzu|avvis|afvis|odm[ií]t|reddet|deny",
                        said,
                    ):
                        safe_click(button, timeout=3_000)
                        self.page.wait_for_timeout(300)
                        # The browser's blocker can cut the choice's own script:
                        # its three buttons then do nothing, its X still closes it.
                        if dialog.is_visible():
                            self.page.wait_for_timeout(900)
                        if dialog.is_visible():
                            close = dialog.locator(
                                '[data-bs-dismiss="modal"], [data-dismiss="modal"], button.close, '
                                'button[aria-label="close" i], button[title="close" i]'
                            ).first
                            if close.count() and close.is_visible():
                                safe_click(close, timeout=3_000)
                                self.page.wait_for_timeout(500)
                                obs.event("cookie.closed_by_x", still_open=dialog.is_visible())
                        return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "handle_cookie_banner.dialog")
        accept_first = find_clickable(
            self.page,
            (
                r"^accept all(?: cookies)?$", r"^allow all(?: cookies)?$", r"^accept(?: cookies)?$",
                # CCM19 (EOS, softgarden): SAVE / DECLINE / ACCEPT EVERYTHING.
                r"^accept everything$", r"^allow everything$", r"^alles akzeptieren$",
                # Texas Instruments: MANAGE PREFERENCES / AGREE AND PROCEED lay
                # over Apply Now, which was pressed three times (2026-12-27).
                r"^agree (?:and|&) proceed$", r"^accept (?:and|&) (?:proceed|close)$",
                r"^allow(?: cookies)?$", r"^agree to all(?: cookies)?$", r"^i accept$", r"^i agree$", r"^agree$", r"^got it$",
                r"^alle akzeptieren$", r"^akzeptieren$", r"^zustimmen$",
                r"^alle cookies (?:akzeptieren|zulassen|erlauben)$", r"^tout accepter$", r"^accepter$",
                r"^j'accepte$", r"^accetta(?: tutt[io])?$", r"^aceptar(?: todo| todas)?$",
                r"^alles accepteren$", r"^accepteren$", r"^aceitar(?: todos)?$",
                r"^zaakceptuj(?: wszystkie)?$", r"^akceptuj(?: wszystkie)?$", r"^kabul et$", r"^t[uü]m[uü]n[uü] kabul et$", r"^t[uü]m [cç]erezleri kabul et$", r"^[cç]erezleri kabul et$",
                r"^accepter alle(?: cookies)?$", r"^godkend alle$", r"^acceptera alla(?: cookies)?$",
                r"^godta alle$", r"^hyv[aä]ksy kaikki$", r"^p[rř]ijmout v[sš]e$", r"^elfogad(?:om)?$",
                r"^[oö]sszes elfogad[aá]sa$", r"^accept[aă] tot$",
            ),
        )
        if accept_first is not None:
            try:
                safe_click(accept_first, timeout=3_000)
                self.page.wait_for_timeout(300)
                return
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "handle_cookie_banner.accept")

        if click_selector(reject_selectors):
            return

        reject = find_clickable(
            self.page,
            (
                # English / German / French / Italian / Spanish / Portuguese / Dutch / Polish
                r"^reject all$", r"^only necessary$", r"^essential only$", r"^decline(?: all)?$",
                r"^reject optional$", r"^refuse all$", r"^alle ablehnen$",
                r"^tout refuser$", r"^rifiuta(?: tutto)?$", r"^rechazar todo$",
                r"^cookies ablehnen, die nicht notwendig sind$", r"^nur notwendige cookies(?: verwenden)?$",
                r"^nur erforderliche cookies$", r"^solo necessari$", r"^solo cookie necessari$",
                # FERCHAU: "Essentielle Cookies akzeptieren" beside "Cookies
                # akzeptieren". The necessary-only choice is a reject.
                r"^(?:nur )?(?:essentielle|essenzielle|notwendige|erforderliche|technisch notwendige) cookies"
                r"(?: akzeptieren| zulassen| erlauben| verwenden)?$",
                r"^(?:accept|allow|use) (?:only )?(?:essential|necessary|required) cookies(?: only)?$",
                # Teamtailor: "Rechazar cookies innecesarias" / "Reject unnecessary
                # cookies". Unmatched, the banner stayed over "Enviar solicitud".
                r"^(?:reject|decline) (?:all )?(?:unnecessary|non[- ]essential|optional) cookies$",
                r"^rechazar (?:las )?cookies (?:innecesarias|no necesarias|opcionales)$",
                r"^odrzu[cć] wszystkie$", r"^alleen noodzakelijke cookies$", r"^alles weigeren$",
                # Synergie (nl): the banner's decline is a plain "No, thanks",
                # and it sits over the page's own footer links.
                r"^nee,? bedankt$", r"^nee,? dank je$", r"^no,? thanks$",
                r"^nein,? danke$", r"^non,? merci$", r"^hayir,? te[sş]ekk[uü]rler$",
                r"^gerekli olmayan (?:t[uü]m )?[cç]erezleri reddet$", r"^t[uü]m[uü]n[uü] reddet$",
                # Danish / Swedish / Norwegian / Finnish
                r"^afvis alle ikke[- ]n[oø]dvendige cookies$", r"^afvis alle$", r"^kun n[oø]dvendige cookies$",
                r"^avvisa alla$", r"^endast n[oö]dv[aä]ndiga$", r"^avvis alle$", r"^kun n[oø]dvendige$",
                r"^hylk[aä][aä] kaikki$", r"^vain v[aä]ltt[aä]m[aä]tt[oö]m[aä]t$",
                # Czech / Baltics
                r"^odm[ií]tnout v[sš]e$", r"^pouze nezbytn[eé]$",
                r"^keeldu k[oõ]igist$", r"^ainult vajalikud$",
                r"^noraid[iī]t visus$", r"^tikai nepiecie[sš]am[aā]s$",
                r"^atmesti visus$", r"^tik b[uū]tini$",
            ),
        )
        if reject is not None and self._declines_more_than_cookies(reject):
            reject = None
        if reject is not None:
            try:
                safe_click(reject, timeout=3_000)
                self.page.wait_for_timeout(300)
                return
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "handle_cookie_banner")

        if click_selector(accept_selectors):
            return

        accept = find_clickable(
            self.page,
            (
                r"^accept all(?: cookies)?$", r"^allow all(?: cookies)?$",
                r"^accept cookies$", r"^alle akzeptieren$", r"^tout accepter$",
                r"^accetta tutt[io]$", r"^aceptar todo$", r"^alles accepteren$",
                r"^alle cookies akzeptieren$", r"^accepter tous les cookies$",
                r"^cookies akzeptieren$", r"^alle cookies zulassen$",
                r"^aceitar todos$", r"^zaakceptuj wszystkie$",
                # Screenshot-relevant Danish and other Nordics
                r"^accepter alle cookies$", r"^accepter alle$", r"^godkend alle$",
                r"^acceptera alla(?: cookies)?$", r"^godk[aä]nn alla$",
                r"^godta alle(?: informasjonskapsler)?$", r"^aksepter alle$",
                r"^hyv[aä]ksy kaikki(?: ev[aä]steet)?$",
                # Czech / Baltics
                r"^p[rř]ijmout v[sš]e$", r"^souhlasit se v[sš]emi$",
                r"^n[oõ]ustu k[oõ]igiga$", r"^pie[nņ]emt visus$", r"^priimti visus$",
            ),
        )
        if accept is not None:
            try:
                safe_click(accept, timeout=3_000)
                self.page.wait_for_timeout(300)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "handle_cookie_banner")

    def _declines_more_than_cookies(self, button) -> bool:
        """A bare "Decline" whose own box never says cookie declines something else.

        GovernmentJobs asks the signed-in applicant to accept new Terms of Use
        (Accept / Decline). "Decline" was pressed as a cookie choice, the site
        opened AccountSettings?declined=true#delete, and none of its fourteen
        jobs was ever sent (2026-12-25).
        """
        try:
            said = str(button.evaluate(
                """el => {
                  const own = String(el.innerText || el.value || '');
                  if (/cookie|[cç]erez/i.test(own)) return '';
                  let node = el;
                  for (let i = 0; i < 8 && node && node !== document.body; i += 1, node = node.parentElement) {
                    const text = String(node.innerText || '');
                    if (/cookie|[cç]erez|tracking|informasjonskapsler|ev[aä]ste/i.test(text)) return '';
                    if (node.matches('[role=dialog],dialog') && text.length > 40) break;
                  }
                  return own.trim();
                }"""
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "handle_cookie_banner.scope")
            return False
        if said:
            obs.event("cookie.decline_not_a_cookie_box", label=said[:40])
        return bool(said)

    def _pass_backup_codes_notice(self) -> bool:
        """A page that only HANDS OUT 2FA backup codes asks nothing: press Next.

        UniCredit (Avature) shows "Backup codes ... Keep these codes in a safe
        place" with a Next button after the e-mail-code sign-in; it was read as
        a 2FA challenge and the signed-in application stopped (2026-11-11).
        """
        try:
            text = str(self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)") or "")
        except Exception:  # noqa: BLE001
            return False
        if not re.search(r"(?i)\bbackup codes?\b", text) or not re.search(r"(?i)keep (?:these|the) codes|safe place|reset your two.factor", text):
            return False
        try:
            if self.page.locator('input:not([type="hidden"]):not([type="submit"]):not([type="button"])').filter(visible=True).count():
                return False  # a code is being ASKED for; not this notice
            button = self.page.get_by_role("button", name=re.compile(r"^\s*(next|continue|done|ok|weiter)\s*$", re.I)).first
            if not button.count():
                return False
            # The codes are the applicant's account recovery: kept locally
            # (data/ is never committed), never printed.
            try:
                from pathlib import Path
                from datetime import datetime
                codes = re.findall(r"(?m)^\s*(\d{6,10})\s*$", text)
                if codes:
                    store = Path("data/external_runtime/account_backup_codes.txt")
                    store.parent.mkdir(parents=True, exist_ok=True)
                    host = re.sub(r"^https?://([^/]+).*$", r"\1", str(self.page.url or ""))
                    with store.open("a", encoding="utf-8") as handle:
                        handle.write(f"{datetime.now():%Y-%m-%d %H:%M} {host}: {' '.join(codes)}\n")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "backup_codes_notice.save")
            print("      [ACCOUNT] 2FA yedek kod bildirimi (kodlar data/external_runtime'a kaydedildi); Next basılıyor")
            obs.event("account.backup_codes_notice", url=str(self.page.url or "")[:160])
            button.click(timeout=5000)
            self.page.wait_for_timeout(2500)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "backup_codes_notice")
            return False

    def _await_interstitial_clears(self, budget_s: float = 25.0) -> bool:
        """A Cloudflare "Just a moment..." page passes by itself; wait, never click.

        Sii (2026-12-21): the job was parked CAPTCHA_PENDING 12 s after
        opening, labelled "form complete"; the tab showed the job ad on its own
        seconds later. True when the interstitial was seen and has cleared.
        """
        def on_interstitial() -> bool:
            try:
                title = str(self.page.title() or "")
                if re.search(r"(?i)^\s*(just a moment|einen moment|un instant|un momento|chwileczk)", title):
                    return True
                text = str(self.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 1500)") or "")
                return bool(re.search(r"(?i)performing security verification|checking (?:if the site connection is secure|your browser)", text))
            except Exception:  # noqa: BLE001
                return False
        if not on_interstitial():
            return False
        print("      [SECURITY] Cloudflare ara sayfası; kendiliğinden geçmesi bekleniyor (tıklanmaz)")
        from ....browser import idle_sleep
        deadline = time.monotonic() + budget_s
        while time.monotonic() < deadline:
            idle_sleep(1.0)
            if not on_interstitial():
                try:
                    self.page.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "interstitial.load")
                print("      [SECURITY] Cloudflare ara sayfası geçti")
                return True
        return False

    def check_security(self, *, defer_if_form_unfinished: bool = False) -> None:
        if self._pass_backup_codes_notice():
            return
        challenge = has_security_challenge(self.page)
        if challenge == "captcha" and self._await_interstitial_clears():
            challenge = has_security_challenge(self.page)
        if challenge == "captcha" and defer_if_form_unfinished:
            # Inline CAPTCHA widgets are often rendered at the bottom before
            # the application is filled.  They are not an immediate blocker at
            # that stage: stopping here prevents Name/CV/Salary/etc. from ever
            # being reached.  Defer only while another real required field is
            # unfinished; pre-submit and post-submit calls remain fail-closed.
            try:
                unresolved = []
                for field in self.form.extract_fields():
                    hint = f"{field.label} {field.context_text}".casefold()
                    if any(token in hint for token in (
                        "captcha", "recaptcha", "hcaptcha", "not a robot",
                        "verify you are human", "security challenge",
                    )):
                        continue
                    required_pending = bool(field.required and not field.answered)
                    policy_correction = False
                    try:
                        policy_correction = bool(
                            self.form._should_correct_prefilled(field)
                        )
                    except Exception:
                        policy_correction = False
                    if required_pending or policy_correction:
                        unresolved.append(field.label or field.kind)
                visible_form_surface = False
                if not unresolved:
                    scopes = [self.page]
                    try:
                        scopes.extend(
                            frame for frame in app_frames(self.page)
                            if frame is not self.page.main_frame
                        )
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "check_security")
                    for scope in scopes:
                        try:
                            visible_form_surface = bool(scope.evaluate(r"""
                                () => {
                                  const visible=el=>{
                                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                                    return r.width>1&&r.height>1&&s.display!=='none'
                                      && s.visibility!=='hidden'&&Number(s.opacity||1)>0;
                                  };
                                  return [...document.querySelectorAll(
                                    'input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="reset"]):not([type="image"]),'
                                    +'textarea,select,[role="combobox"],[contenteditable="true"]'
                                  )].some(el=>{
                                    if(!visible(el)||el.disabled||el.getAttribute('aria-disabled')==='true') return false;
                                    const hint=String([
                                      el.name,el.id,el.getAttribute('aria-label'),el.getAttribute('title')
                                    ].filter(Boolean).join(' ')).toLowerCase();
                                    return !/captcha|recaptcha|hcaptcha|turnstile/.test(hint);
                                  });
                                }
                            """))
                        except Exception:
                            visible_form_surface = False
                        if visible_form_surface:
                            break
                if unresolved or visible_form_surface:
                    print(
                        "[SECURITY-DEFER] inline CAPTCHA retained until form-ready; "
                        f"pending_fields={len(unresolved)} raw_form={visible_form_surface}"
                    )
                    return
            except Exception as _obs_exc:
                # Probe failure does not weaken security; fall through to the
                # normal sticky manual checkpoint.
                obs.swallowed(_obs_exc, "check_security")
        if challenge == "email_verification" and getattr(self, "_submission_attempted", False):
            # A RECEIPT THAT MENTIONS E-MAIL IS NOT A VERIFICATION WALL (RELEX:
            # Greenhouse iframe on /confirmation, 150 s spent waiting for a link
            # to an application already received).
            try:
                if self.success_evidence(submitted=True).confirmed:
                    return
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "check_security.receipt_first")
        if challenge == "email_verification":
            # NOT a human-only challenge. The portal mailed a link to the
            # applicant's own inbox, which this engine can read: Workday's
            # activation mail even carries ?redirect=<the application that was
            # open>. Stopping here abandons an account that was just created,
            # one click short of the form.
            try:
                # A consent layer over the page swallows the "Get OTP" click
                # (Roche: OneTrust's preference centre).
                self.handle_cookie_banner()
                if self.account_flow.resolve_email_verification():
                    print("      -> e-posta doğrulaması tamamlandı (kod/link)")
                    return
            except Exception as _obs_exc:  # noqa: BLE001 - mailbox is best effort
                obs.swallowed(_obs_exc, "check_security.email_verification")
        if challenge:
            raise ManualCheckpoint(
                "CAPTCHA / e-posta doğrulaması / 2FA manuel tamamlanmalı.",
                code=challenge,
                recoverable=False,
            )

    def check_location_blocked(self, *, allow_dead_end: bool = False) -> None:
        """Coğrafi ret varsa ilanı burada bırak.

        ManualCheckpoint değil skip: "bu ilan bulunduğunuz konumda mevcut
        değil" diyen sayfada insanın da yapabileceği bir şey yok, tekrar
        analiz de aynı cümleyi bulur. `allow_dead_end` yalnızca çağıran taraf
        ne form ne de giriş aksiyonu bulabildiğinde açılır.
        """
        try:
            block = detect_location_block(self.page, allow_dead_end=allow_dead_end)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "check_location_blocked")
            return
        if block is None:
            return
        obs.event(
            "job.location_blocked",
            level="WARNING",
            kind=block.kind,
            phrase=block.phrase[:200],
            url=block.url,
        )
        print(f"      ! Coğrafi ret ({block.kind}): {block.phrase}")
        raise LocationBlocked(
            f"Başvuru bu konuma kapalı: {block.phrase}",
            phrase=block.phrase,
            kind=block.kind,
        )

    def success_evidence(
        self,
        *,
        before: ProgressSnapshot | None = None,
        submitted: bool = False,
    ) -> SuccessEvidence:
        # A landing page (including a bootstrap adapter) cannot confirm an
        # application this adapter has never attempted to send. This guard is
        # before every DOM read: calling it during navigation costs no scans.
        if not submitted and not getattr(self, "_submission_attempted", False):
            # THE LAST "NEXT" CAN BE THE SEND. Mettler Toledo's (Avature) final
            # wizard step says "Next" and lands on .../Success "Thank you for
            # your application"; unrecognised, the run walked on, created an
            # account, opened the job list and pressed "Apply now" on an
            # unrelated job -- a second application was sent (2026-11-07).
            # Only after THIS run filled the form, and only on a receipt URL
            # that also says so.
            receipt = False
            if getattr(self, "_application_form_started", False) and not self.page.is_closed():
                try:
                    url = str(self.page.url or "")
                    if re.search(r"(?i)/(?:success|thank[-_ ]?you|thanks|confirmation|danke|merci|gracias|bedankt)(?:[/?#.]|$)", url):
                        body = str(self.page.evaluate(
                            "() => (document.body && document.body.innerText || '').slice(0, 4000)") or "")
                        receipt = bool(re.search(
                            r"(?i)thank you for (?:your )?(?:application|applying)|application (?:has been |was )?(?:received|submitted|sent)"
                            r"|vielen dank f(?:ü|ue)r ihre bewerbung|merci pour votre candidature|gracias por (?:tu|su) (?:solicitud|candidatura)"
                            r"|bedankt voor je sollicitatie", body))
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "success_evidence.receipt_url")
            if not receipt:
                return SuccessEvidence()
            self._submission_attempted = True
            obs.event("apply.receipt_after_next", url=str(self.page.url or "")[:200])
        after_fields = None
        if not self.page.is_closed():
            try:
                remaining = self.form.extract_fields()
                after_fields = len(remaining)
                # A THANK-YOU PAGE KEEPS ITS FURNITURE. Personio's receipt
                # still carries the "Select language" picker, so the form that
                # vanished counted as one field, the page scored 30 on "Vielen
                # Dank!" and the run waited out 24 s on a sent application.
                # hempelmann lands on its job list: three search boxes.
                if (
                    before is not None and before.field_count >= 4
                    and after_fields <= 3 and after_fields * 3 <= before.field_count
                    and not any(getattr(f, "required", False) for f in remaining)
                ):
                    after_fields = 0
            except Exception:
                after_fields = None
        evidence = self.success_detector.assess_page(
            self.page,
            before_url=before.url if before else "",
            before_field_count=before.field_count if before else 0,
            after_field_count=after_fields,
            submitted=submitted,
            before_text=str(getattr(before, "text", "") or "") if before else "",
        )
        # ATS-specific success patterns remain useful, but are now only one
        # signal inside a broader multilingual detector.
        if not self.page.is_closed():
            try:
                if self.success_patterns.search(page_text(self.page)):
                    evidence.score += 100
                    evidence.reasons.append("ats_specific_confirmation")
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "success_evidence")
        # THE RECEIPT CAN LIVE IN A FRAME OR A CLASS (2026-11-09, mail-proven).
        # RELEX embeds Greenhouse: the iframe moved to /embed/job_app/
        # confirmation while the host page still showed the advert, and the
        # run waited for an e-mail link. Ashby's custom message ("You chose to
        # aim high.") is no sentence anyone can list; its panel is
        # .ashby-application-form-success-container. Both only after a send.
        if (submitted or getattr(self, "_submission_attempted", False)) and not self.page.is_closed() and evidence.score < 85:
            try:
                marker = ""
                for frame in self.page.frames[1:]:
                    furl = str(frame.url or "")
                    if re.search(r"(?i)/(?:job_app/)?confirmation(?:[/?#]|$)|/(?:thank[-_]?you|thanks|success)(?:[/?#.]|$)", furl) and not re.search(r"(?i)captcha|recaptcha|hcaptcha", furl):
                        marker = "frame:" + furl[:120]
                        break
                if not marker and self.page.locator(
                    '[class*="application-form-success" i],[class*="application-success" i],'
                    '[class*="applicationSuccess" i],[data-testid*="application-success" i]'
                ).filter(visible=True).count():
                    marker = "success_container"
                if marker:
                    evidence.score += 100
                    evidence.reasons.append("receipt_marker")
                    obs.event("apply.receipt_marker", marker=marker)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "success_evidence.marker")
        evidence.confirmed = evidence.score >= 85
        evidence.probable = evidence.confirmed or evidence.score >= 60
        # A CHECKLIST THAT STILL ASKS FOR SECTIONS IS NOT A THANK-YOU PAGE.
        # CoreHR's "All mandatory sections ... must be completed before the
        # submit button is displayed ... after you successfully submit" was
        # read as success on an application with five sections empty.
        if evidence.confirmed and not self.page.is_closed():
            try:
                pending = re.search(
                    r"must be completed before (?:the )?submit|before the submit button|"
                    r"draft versions? of your application|until (?:it is |they are )?successfully submitted|"
                    r"application is (?:not yet|incomplete)",
                    page_text(self.page), re.I,
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "success_evidence.pending")
                pending = None
            if pending:
                evidence.confirmed = False
                evidence.probable = False
                evidence.reasons.append("pending_checklist")
        self._last_success_evidence = evidence
        return evidence

    def is_success(self) -> bool:
        return self.success_evidence().confirmed

    def wait_for_submission_outcome(
        self,
        before: ProgressSnapshot,
        *,
        timeout_seconds: float = 24.0,
    ) -> SuccessEvidence:
        import time as _time

        deadline = _time.monotonic() + max(3.0, float(timeout_seconds))
        last = SuccessEvidence()
        while _time.monotonic() < deadline:
            if self.page.is_closed():
                return self.success_evidence(before=before, submitted=True)
            self.page.wait_for_timeout(350)
            # A challenge rendered after Submit is an outcome of that click,
            # not a missing confirmation. Interrupt immediately so GenericAdapter
            # cannot loop around and submit the same form again.
            self.check_security()
            last = self.success_evidence(before=before, submitted=True)
            if last.confirmed:
                return last
            # If a validation/server error is visible, do not waste the full
            # post-submit timeout. GenericAdapter can re-enter form filling.
            if "visible_error" in last.reasons:
                return last
        return last

    def _action_patterns(self, *, submit_only: bool = False) -> tuple[str, ...]:
        submit = (
            r"\bsubmit(?: application)?\b", r"\bsend application\b", r"\bfinish\b",
            r"\bsubmit (?:my|your|this) application\b",
            r"\bsend (?:my|your|this) application\b",
            r"\bconfirm and submit\b", r"\bcomplete and submit\b",
            r"\bcomplete application\b", r"\bfinali[sz]e application\b",
            r"^complete$", r"^done$",
            # Recruitee's final control is a bare "Send". The vocabulary
            # demanded "send application", so on a fully filled form the
            # real submit was skipped and the run stopped for manual
            # intervention with that button visible on screen.
            r"^send$", r"^send now$", r"\bsubmit now\b",
            # Turkish. This list carried no Turkish submit words at all,
            # although the applicant's local adverts are written in it.
            r"^gönder$", r"^gonder$",
            r"\bbaşvuruyu gönder\b", r"\bbasvuruyu gonder\b",
            r"\bbaşvuruyu tamamla\b", r"^tamamla$",
            r"\bbewerbung (?:absenden|einreichen|senden|abschicken)\b", r"^absenden$", r"^einreichen$",
            r"^senden$", r"^abschicken$",
            r"\bcandidatura (?:inviare|inviata|invia)\b", r"\binvia candidatura\b",
            r"\benvoyer (?:ma |votre )?candidature\b", r"\bvalider ma candidature\b",
            r"\bsollicitatie (?:versturen|verzenden)\b", r"\bverstuur sollicitatie\b",
            r"\benviar (?:solicitud|candidatura|aplicacion)\b",
            r"\benviar candidatura\b", r"\bwy(?:s|ś)lij (?:aplikacje|aplikację)\b",
            r"\bodeslat (?:zadost|žádost|prihlasku|přihlášku)\b",
        )
        if submit_only:
            return submit
        return (
            r"\bcontinue(?: as guest)?\b", r"\bnext\b", r"\breview\b", r"\bsave and continue\b",
            r"\bstart(?: your)? (?:application|experience)\b", r"\bbegin application\b",
            r"\bapply now\b", r"^apply$", r"\bapply manually\b", r"\bapply as guest\b",
            r"\bcontinue without (?:an )?account\b",
            # German
            r"\bjetzt bewerben\b", r"\bonline bewerben\b", r"^bewerben$", r"\bhier bewerben\b",
            r"\bdirekt bewerben\b", r"\bbewerbung starten\b", r"\bbewerbung fortsetzen\b",
            r"\bzur bewerbung\b", r"\bweiter zur bewerbung\b", r"\bzum bewerbungsformular\b",
            r"\bnachster schritt\b", r"\bnächster schritt\b", r"^weiter$", r"^fortfahren$",
            # "Apply" is a different class of word from "Next": it STARTS an
            # application rather than advancing one, so those phrases stay
            # here while every next/continue word comes from the shared
            # vocabulary that all four matchers now read.
            r"^candidati(?: ora)?$", r"\binizia (?:la )?candidatura\b",
            r"^postuler(?: maintenant)?$", r"\bcommencer (?:ma |la )?candidature\b",
            r"^solliciteren$", r"^solliciteer(?: nu)?$",
            r"^solicitar$", r"^postularme$", r"^inscribirme$",
            r"^candidatar(?:-se)?$",
            r"^aplikuj(?: teraz)?$",
            r"^ansok$", r"^ansök$", r"^ansog(?: om dette job)?$", r"^ansøg(?: om dette job)?$",
            r"^sok$", r"^søk$", r"^sog$", r"^søg$", r"^sok jobbet$", r"^søk jobben$",
            r"^başvur$", r"^basvur$",
            r"\bhemen başvur\b", r"\bbaşvuru yap\b",
            *next_regexes(),
            *submit,
        )

    #: Does this site write the work history and education itself?
    #:
    #: Some ATSes read the CV and build those cards from it. Where that is
    #: true the engine must not open a card editor, must not press Add, and
    #: must not answer a field inside one: everything it could write there is
    #: a worse copy of what the site already parsed out of the applicant's own
    #: document. SmartRecruiters is the case this exists for.
    history_written_by_the_site = False

    def before_step(self) -> None:
        """Per-step hook for an ATS with a screen of its own.

        The generic loop calls this before it decides what a step is. The base
        does nothing; Workday uses it to take the one apply door that does not
        require an account.

        AN APPLICATION FRAME THIS CLIENT CANNOT READ IS OPENED ON ITS OWN.
        Cpl draws its form in <iframe class="cpl-perform-frame" src=
        "https://cpl.my.site.com/perFORM/...">; over CDP the frame reported an
        empty URL and no controls, the page read as 0 fields and "Continue"
        was pressed three times. The frame's own address is the form.
        """
        # AN EMPLOYMENT TEST IS THE APPLICANT'S TO TAKE. Marriott's "Job
        # Qualifications Questions" lead to Aon's assessment; it was filled as
        # a form and ended as an unclear submission (2026-12-20, 2026-12-22).
        if re.match(r"(?i)https?://(?:[\w-]+\.)*(?:aon-assessment\.com|gate\.aon\.com|cut-e\.com)(?:[/:?]|$)",
                    str(getattr(self.page, "url", "") or "")):
            raise ManualCheckpoint(
                "İşveren başvurudan önce değerlendirme testi istiyor (Aon); test adaya ait",
                code="assessment_required", recoverable=False,
            )
        # Workday's own "Take Assessment" step leads to an outside test or tax
        # survey; "Save and Continue" only answers "You must complete the
        # assessment", pressed three times on five jobs (2026-12-26).
        if "myworkdayjobs.com" in str(getattr(self.page, "url", "") or ""):
            try:
                waiting = bool(self.page.evaluate(
                    r"""() => {
                      const shown = n => { const r = n.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
                      const said = n => (n.innerText || '').replace(/\s+/g, ' ').trim();
                      const rx = /^take (?:the )?assessment$/i;
                      return [...document.querySelectorAll('h1,h2,h3')].some(n => shown(n) && rx.test(said(n)))
                        && [...document.querySelectorAll('button,a,[role="button"],[role="link"]')].some(n => shown(n) && rx.test(said(n)));
                    }"""))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "before_step.assessment")
                waiting = False
            if waiting:
                raise ManualCheckpoint(
                    "İşveren gönderimden önce dış sitede bir test/anket istiyor (Take Assessment); adaya ait",
                    code="assessment_required", recoverable=False,
                )
        # ANOTHER JOB'S FORM IS NEVER FILLED. A closed Phenom posting lists
        # similar jobs with their own "Apply Now": BRP's 37232 opened 37361
        # (Team Leader) and was answered up to Submit (2026-12-22).
        opened = re.search(r"[?&]jobSeqNo=(\w+)", str(getattr(self.page, "url", "") or ""), re.I)
        wanted = re.search(r"/job/(\w*\d{4,}\w*)(?:/|$)", str(getattr(self.job, "external_url", "") or ""))
        if opened and wanted and re.sub(r"\W|_", "", wanted.group(1)).upper() not in opened.group(1).replace("_", "").upper():
            raise ManualCheckpoint(
                f"Açılan form başka bir ilanın ({opened.group(1)}); istenen {wanted.group(1)}",
                code="other_posting", recoverable=False,
            )
        self._open_unreadable_form_frame()
        return None

    def _open_unreadable_form_frame(self) -> bool:
        done = self.__dict__.setdefault("_opened_form_frames", set())
        try:
            spots = self.page.evaluate(r"""() => [...document.querySelectorAll('iframe[src^="http"]')].filter(f => {
                const r = f.getBoundingClientRect(), s = getComputedStyle(f);
                return r.width >= 300 && r.height >= 200 && s.visibility !== 'hidden' && s.display !== 'none'
                  && !/captcha|recaptcha|hcaptcha|youtube|vimeo|google\.com\/maps|doubleclick|googletagmanager|facebook|linkedin\.com|cookie|consent/i.test(f.src)
                  && /apply|application|form|job|career|candidate|recruit|vacanc|bewerb/i.test([f.src, f.title, f.className, f.id].join(' '));
              }).map(f => f.src)""") or []
            if not spots:
                return False
            own = [i for i in self.page.locator('input:not([type=hidden]),select,textarea').all() if i.is_visible()]
            if len(own) > 2:
                return False
            # THE FRAME IS FOUND BY ITS ELEMENT, NOT BY ITS FIRST ADDRESS.
            # iCIMS loads ".../jobs/9227/login?in_iframe=1" and then moves
            # inside the frame to the registration page; the src attribute
            # still says "login". Matched by src, the moved frame looked
            # unreadable and the tab was sent back to the login page -- after
            # R, the person's ticked CAPTCHA with it (Mammoet, 2026-11-20).
            handles = self.page.locator('iframe[src^="http"]').element_handles()
            live_frames = {}
            for handle in handles:
                try:
                    attr = str(handle.get_attribute("src") or "")
                    frame = handle.content_frame()
                    if attr and frame is not None:
                        live_frames.setdefault(attr, frame)
                except Exception:  # noqa: BLE001
                    continue
            for src in spots:
                if src in done:
                    continue
                readable = False
                frame = live_frames.get(src)
                if frame is None:
                    for candidate in self.page.frames[1:]:
                        if candidate.url and src.split("?")[0] in candidate.url:
                            frame = candidate
                            break
                if frame is not None:
                    try:
                        readable = bool(frame.evaluate("() => document.querySelectorAll('input,select,textarea').length"))
                    except Exception:  # noqa: BLE001
                        readable = False
                # A SHELL AROUND ANOTHER FRAME IS NOT THE FORM'S OWN PAGE. HR-ON
                # nests its form one level down and draws nothing on its own
                # address (Evosep: a blank page, 2026-12-22).
                try:
                    if not readable and frame is not None and (
                            frame.child_frames or frame.locator("iframe").count()):
                        readable = True
                except Exception:  # noqa: BLE001
                    pass
                if readable:
                    continue
                current = str(getattr(frame, "url", "") or "") if frame is not None else ""
                if current.startswith("http") and current.split("?")[0] != src.split("?")[0]:
                    src = current
                done.add(src)
                print(f"      [FRAME] okunamayan başvuru çerçevesi kendi adresinde açılıyor: {src[:90]}")
                obs.event("form.frame_opened_directly", src=src[:200])
                self.page.goto(src, wait_until="domcontentloaded", timeout=30_000)
                self.page.wait_for_timeout(2500)
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_unreadable_form_frame")
        return False

    def _find_action_once(
        self,
        *,
        submit_only: bool = False,
        exclude: tuple[str, ...] = (),
    ):
        return find_clickable(
            self.page,
            self._action_patterns(submit_only=submit_only),
            exclude=(
                r"\bback\b", r"\bcancel\b", r"\bremove\b", r"\badd another\b",
                r"\bzuruck\b", r"\bzurück\b", r"\babbrechen\b", r"\bstornieren\b",
                r"mit linkedin",
                # Controls that look like a way in and are not -- Workday's
                # "Use My Last Application" and "Back to Job Posting" among
                # them. One shared list, so every matcher vetoes the same set.
                *decoy_regexes(),
                # The site's own furniture. This fallback found skivecollege.dk's
                # header search button -- "Søg" -- and offered it as the
                # application's action on a page holding no form at all. The
                # fast scan had just been taught the same vocabulary; a veto
                # that only one matcher honours is not a veto.
                *non_application_regexes(),
                # A control that reports a finished action is not an action.
                # accentgroupe.com's submit relabels itself "Submitted" and
                # stays enabled inside the form it just sent.
                *completed_state_regexes(),
                *exclude,
            ),
            prefer_bottom=True,
        )

    def _find_form_submit_control(self, *, exclude: tuple[str, ...] = ()):
        """The application form's own submit control, whatever it is labelled.

        Every text pattern above is a vocabulary, and a vocabulary is always
        one site behind. Recruitee ends its form with

            <button type="submit" data-testid="submit-application-form-button">
              Send
            </button>

        which matched nothing, so a completely filled application stopped for
        manual intervention with its Submit button on screen. Structure says
        what the words do not: a submit-typed control inside the application
        root -- or one whose test id names the submit -- is the submit.

        Deliberately the last resort. It runs only after every pattern, every
        lazy-scroll pass and the strong-href fallback have failed.

        ``exclude`` is the caller's veto and is honoured here too. Join asks for
        the Apply CTA with ``exclude=("apply later", ...)``, and "Apply later"
        is exactly the kind of control this structural pass would otherwise
        pick: its test id contains "apply", which scores it above everything.
        A vetoed best candidate is refused outright rather than replaced by the
        runner-up -- on a page whose only submit-shaped control is one the
        caller ruled out, "nothing found" is the correct answer.
        """
        words = {
            "completed": completed_state_alternation(),
            "furniture": non_application_alternation(),
            # A structural submit with an unknown label is accepted here --
            # that is how Recruitee's bare "Send" was found. "Sign Out" is an
            # unknown label too, and clicking it ends the session.
            "exit": session_exit_alternation(),
        }
        for scope in live_scopes(self.page):
            try:
                label = scope.evaluate(deep_script(r"""
                (words) => {
                  document.querySelectorAll('[data-eaa-form-submit]')
                    .forEach(el => el.removeAttribute('data-eaa-form-submit'));
                  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                  const visible = el => {
                    if (!el) return false;
                    const s = getComputedStyle(el), r = el.getBoundingClientRect();
                    return s.display !== 'none' && s.visibility !== 'hidden'
                      && s.opacity !== '0' && r.width > 28 && r.height > 16
                      && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                  };
                  // Words that make a submit-typed control something other
                  // than this application's final action.
                  const badTextRx = /(search|filter|sort|reset|clear|cancel|back|previous|remove|delete|withdraw|upload|browse|choose file|add another|save (?:draft|progress|job)|subscribe|newsletter|job alert|sign ?in|log ?in|sign ?up|register|create account|share|print|download|refer a|contact us)/i;
                  // The shared vetoes, in every language the bot meets: the
                  // site's own furniture, and a control that reports an action
                  // already finished. This pass accepts a form's own submit
                  // whatever it is called, so it needs them most.
                  const completedRx = new RegExp('\\b(?:' + words.completed + ')\\b', 'i');
                  const furnitureRx = new RegExp('\\b(?:' + words.furniture + ')\\b', 'i');
                  const idRx = /submit|apply|application|bewerb|candidat|sollicit/i;
                  const badIdRx = /search|filter|newsletter|subscribe|log ?in|sign ?in|signin|register|cancel|back|draft|upload|file|remove|delete/i;
                  const exitRx = new RegExp('\\b(?:' + words.exit + ')\\b', 'i');
                  // An open modal is the only place a submit can be pressed;
                  // a marked root behind it belongs to the page it covers.
                  const E = typeof window !== 'undefined' ? window.__EAA : null;
                  const S = E && E.surface ? E.surface() : null;
                  const marked = document.querySelector('[data-eaa-application-root="1"]');
                  const root = marked && !(S && E.inert(marked, S)) ? marked : null;
                  const scope = root || S || document;
                  const controlSel = 'input:not([type=hidden]):not([type=submit]):not([type=button]),textarea,select,[role=combobox],[contenteditable="true"]';
                  // With no marked application root this is a bare page scan,
                  // so demand a form big enough to be an application rather
                  // than a newsletter or a site search.
                  const minFields = root ? 2 : 4;
                  let best = null, bestScore = -1, bestText = '';
                  for (const el of scope.querySelectorAll('button,input[type=submit],[role=button]')) {
                    if (!visible(el) || (E && E.fileCardButton(el))) continue;
                    const text = clean([el.innerText, el.value,
                      el.getAttribute('aria-label'), el.getAttribute('title')]
                      .filter(Boolean).join(' '));
                    if (text.length > 48 || badTextRx.test(text)) continue;
                    if (exitRx.test(text) || exitRx.test(el.getAttribute('href') || '')) continue;
                    if (completedRx.test(text) || furnitureRx.test(text)) continue;
                    const ids = clean([el.getAttribute('data-testid'),
                      el.getAttribute('data-cy'), el.getAttribute('data-qa'),
                      el.getAttribute('data-automation-id'), el.id, el.name]
                      .filter(Boolean).join(' '));
                    const named = idRx.test(ids) && !badIdRx.test(ids);
                    const typed = String(el.type || '').toLowerCase() === 'submit';
                    const form = el.closest('form,[data-eaa-application-root="1"]');
                    const fields = form
                      ? [...form.querySelectorAll(controlSel)].filter(visible).length
                      : 0;
                    let score = -1;
                    if (named) score = 200;
                    else if (typed && form && fields >= minFields) score = 150;
                    else continue;
                    if (root && root.contains(el)) score += 40;
                    const r = el.getBoundingClientRect();
                    score += Math.min(20, Math.max(0, Math.floor(r.top / Math.max(1, innerHeight) * 20)));
                    if (score > bestScore) { best = el; bestScore = score; bestText = text; }
                  }
                  if (!best) return '';
                  best.setAttribute('data-eaa-form-submit', '1');
                  return bestText || '(unnamed submit)';
                }
                """), words)
            except Exception:
                continue
            if not label:
                continue
            vetoed = next(
                # The shared decoys too: Workday's header "Candidate Home" was
                # pressed as the form's submit and the run left for userHome.
                (p for p in (*exclude, *decoy_regexes(), *non_application_regexes())
                 if re.search(p, str(label), re.I)), ""
            )
            if vetoed:
                obs.event(
                    "action.form_submit_fallback_vetoed",
                    label=str(label),
                    pattern=vetoed,
                )
                continue
            try:
                action = scope.locator('[data-eaa-form-submit="1"]').first
                if action.count() and action.is_visible() and action.is_enabled():
                    print(f"    [SUBMIT-FALLBACK] form submit kontrolu: {label}")
                    obs.event("action.form_submit_fallback", label=str(label))
                    return action
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "find_form_submit_control")
        return None

    def _find_strong_application_href(self, *, exclude: tuple[str, ...] = ()):
        """Fallback for icon/generic-text CTAs whose href reveals application intent.

        Honours the caller's ``exclude`` for the same reason the structural
        submit pass does: "Apply later" scores 60 on the token ``apply`` and
        Join asks for its CTA with that phrase vetoed.
        """
        exclude_rx = [re.compile(pattern, re.I) for pattern in exclude]
        selectors = (
            'a[href*="apply" i], a[href*="application" i], a[href*="bewerb" i], '
            'a[href*="candidat" i], a[href*="sollicit" i], a[href*="postul" i]'
        )
        candidates = self.page.locator(selectors)
        current = str(self.page.url or "")
        best = None
        best_score = -1
        count = min(candidates.count(), 250)
        for index in range(count):
            loc = candidates.nth(index)
            try:
                if not loc.is_visible() or not loc.is_enabled():
                    continue
                # A link behind an open modal is not the way forward.
                if loc.evaluate(deep_script("el => window.__EAA.inert(el)")):
                    continue
                # THE FOOTER IS NOT THE WAY ON. Siemens Energy's CV step was
                # left through the footer's "Labor Condition Application"
                # link to a US compliance page (2026-11-22).
                if loc.evaluate("el => !!el.closest('footer,[role=\"contentinfo\"]')"):
                    continue
                href = str(loc.get_attribute("href") or "")
                if not href or href == current:
                    continue
                low = href.casefold()
                if any(bad in low for bad in ("privacy", "terms", "login", "signin", "register", "newsletter")):
                    continue
                visible_text = str(loc.inner_text(timeout=500) or "").strip()
                aria = str(loc.get_attribute("aria-label") or "").strip()
                # THE HREF VOUCHES ONLY FOR A LINK THAT SAYS NOTHING ELSE.
                #
                # FERCHAU files its whole applicant section under /bewerber/:
                # "Karriere bei FERCHAU", "FAQ" and "Datenschutzhinweisen für
                # Bewerbende" all carry "bewerb" in the URL. With no Next on the
                # half-filled form, this fallback pressed them in turn for 30
                # steps. A named link must itself be apply-shaped and pass the
                # entry vetoes; only an icon-only link is judged by its href.
                from ..probe.starter import _BAD_HREF, _STEM_RE, refuse_reason
                spoken = visible_text or aria
                if _BAD_HREF.search(href) or (spoken and (
                    refuse_reason(spoken, href) or not _STEM_RE.search(spoken)
                )):
                    continue
                if any(
                    rx.search(value)
                    for rx in exclude_rx
                    for value in (visible_text, aria)
                    if value
                ):
                    continue
                text = " ".join(x for x in (visible_text, aria, href) if x)
                score = 0
                for token, points in (
                    ("bewerb", 70), ("application", 65), ("apply", 60),
                    ("candidat", 55), ("sollicit", 55), ("postul", 55),
                ):
                    if token in text.casefold():
                        score += points
                box = loc.bounding_box()
                if box:
                    score += min(30, int(float(box.get("y", 0)) / 100))
                if score > best_score:
                    best, best_score = loc, score
            except Exception:
                continue
        return best

    def _scroll_lazy_content_once(self) -> bool:
        try:
            result = self.page.evaluate(
                """() => {
                  const changed = [];
                  const scrollOne = (el, delta) => {
                    if (!el) return;
                    const before = el.scrollTop || 0;
                    const max = Math.max(0, (el.scrollHeight || 0) - (el.clientHeight || 0));
                    if (max <= before + 2) return;
                    el.scrollTop = Math.min(max, before + delta);
                    if ((el.scrollTop || 0) > before + 2) changed.push(true);
                  };
                  const root = document.scrollingElement || document.documentElement;
                  scrollOne(root, Math.max(520, Math.floor(window.innerHeight * 0.72)));

                  const candidates = [...document.querySelectorAll('main, section, div')]
                    .filter(el => {
                      const st = getComputedStyle(el);
                      return (st.overflowY === 'auto' || st.overflowY === 'scroll')
                        && el.scrollHeight > el.clientHeight + 240
                        && el.clientHeight > 180;
                    })
                    .sort((a,b) => (b.clientWidth*b.clientHeight) - (a.clientWidth*a.clientHeight))
                    .slice(0, 3);
                  for (const el of candidates) scrollOne(el, Math.max(420, Math.floor(el.clientHeight * 0.7)));
                  return changed.length > 0;
                }"""
            )
            return bool(result)
        except Exception:
            return False

    def find_action(
        self,
        *,
        submit_only: bool = False,
        exclude: tuple[str, ...] = (),
    ):
        action = self._find_action_once(submit_only=submit_only, exclude=exclude)
        if action is not None:
            return action

        # Inspect already-mounted actions before moving the viewport. A hidden
        # header search must not win while a real form submit is on this page.
        action = self._find_form_submit_control(exclude=exclude)
        if action is not None:
            return action
        if not submit_only:
            action = self._find_strong_application_href(exclude=exclude)
            if action is not None:
                return action

        # Many company career pages lazy-load the CTA only after the user scrolls.
        # Keep looking instead of immediately handing the job back for manual work.
        passes = max(1, int(self.config.get("runtime", "deep_action_scroll_passes", 12)))
        pause_ms = max(120, int(self.config.get("runtime", "deep_action_scroll_pause_ms", 350)))
        no_progress = 0
        for _ in range(passes):
            moved = self._scroll_lazy_content_once()
            self.page.wait_for_timeout(pause_ms)
            self.handle_cookie_banner()
            action = self._find_action_once(submit_only=submit_only, exclude=exclude)
            if action is not None:
                return action
            if moved:
                no_progress = 0
            else:
                no_progress += 1
                if no_progress >= 2:
                    break

        # Last chance: an application link can have generic/icon-only text but a
        # strong /apply, /application or /bewerbung URL.
        if not submit_only:
            href_action = self._find_strong_application_href(exclude=exclude)
            if href_action is not None:
                return href_action
        # ...and, finally, the form's own submit control whatever it is called.
        return self._find_form_submit_control(exclude=exclude)

    def click_and_wait(self, locator, stage: str, *, scroll_answers: bool = False) -> None:
        """Click and wait; a click that tried to open a mail/phone app ends the job."""
        self._click_and_wait(locator, stage, scroll_answers=scroll_answers)
        try:
            blocked = str(self.page.evaluate(
                "() => { const h = window.__eaaBlockedProtocol || ''; window.__eaaBlockedProtocol = ''; return h; }"
            ) or "")
        except Exception:  # noqa: BLE001
            blocked = ""
        if blocked:
            obs.event("action.external_protocol_blocked", href=blocked[:200], stage=str(stage)[:80])
            if blocked.casefold().startswith("mailto:"):
                # THE HELP ADDRESS OF A SIGN-IN PAGE IS NOT THE WAY TO APPLY. ADP's
                # /auth page names the recruiter's mailbox; the job was filed as
                # "e-mail only" with its code step still open (2026-12-27).
                if re.search(r"(?i)/(?:auth|login|log-in|sign-?in|sign-?up|register|verify)(?:[/?#]|$)", str(self.page.url or "")):
                    raise ManualCheckpoint("Hesap adımı geçilemedi (sayfadaki iletişim bağlantısı başvuru yolu değil).",
                                           code="account_step_open")
                address = blocked.split(":", 1)[1].split("?", 1)[0]
                raise SkipCurrentJob(f"Email application only: {address}")
            raise SkipCurrentJob(f"Tarayıcı dışı uygulama bağlantısı: {blocked[:80]}")

    def _click_and_wait(self, locator, stage: str, *, scroll_answers: bool = False) -> None:
        """Click, then wait until the page answers: popup, new URL, new content.

        ``scroll_answers`` is for entry CTAs only. Greenhouse's "Apply" is a
        button that scrolls to the form already mounted below it -- URL, title,
        text and fields stay identical, so this loop sat out its whole 20 s
        for a change that never came (measured: 20644 ms before the fill).
        Next/Submit do not opt in: a step that scrolls to the top and renders
        the next one a moment later would be read before it exists.
        """
        before = self._snapshot()
        before_pages = set(self.page.context.pages)
        direct_href = ""
        try:
            tag = (locator.evaluate("el => el.tagName.toLowerCase()") or "").casefold()
            href = locator.get_attribute("href") or ""
            target = (locator.get_attribute("target") or "").casefold()
            if tag == "a" and href and target in {"_blank", "blank"}:
                direct_href = href
            # A DROPDOWN TOGGLE THAT CARRIES THE APPLY URL opens a menu, not the
            # form: Capgemini's (jobs2web) "Enviar candidatura ahora" was pressed
            # three times and the job stopped (2026-11-12). Its own href is the
            # plain apply path the menu's first row leads to.
            elif tag == "button" and "apply" in href.casefold() \
                    and (locator.get_attribute("data-toggle") or "").casefold() == "dropdown":
                # The href alone redirects home; the menu's own row opens the
                # application. Open the menu and take its first row that is not
                # a third-party sign-in ("... con LinkedIn").
                safe_click(locator)
                self.page.wait_for_timeout(700)
                row = locator.evaluate_handle(
                    """el => {
                      const menu = el.parentElement && el.parentElement.querySelector('.dropdown-menu');
                      if (!menu) return null;
                      return [...menu.querySelectorAll('a,button')].find(a => {
                        const r = a.getBoundingClientRect();
                        const t = (a.innerText || '').trim();
                        return r.width > 0 && r.height > 0 && t
                          && !/linkedin|indeed|google|facebook|xing|apple|seek/i.test(t)
                          && !/^javascript:/i.test(a.getAttribute('href') || '');
                      }) || null;
                    }"""
                ).as_element()
                if row is not None:
                    locator = row
        except Exception:
            direct_href = ""

        def scroll_mark(bring_into_view: bool = False):
            # Scroll offsets of the page and of every container above the
            # control, as one comparable value. Scroll only: a layout shift is
            # not an answer. The control is put on screen first, instantly, so
            # Playwright's own pre-click scroll is not mistaken for one.
            # None when unreadable -- unknown is not a change.
            try:
                if bring_into_view:
                    js = "el => el.scrollIntoView({block: 'nearest', behavior: 'instant'})"
                    try:
                        locator.evaluate(js, timeout=1500)
                    except TypeError:
                        # An ElementHandle takes no timeout (every starter
                        # click lost its scroll mark to this, 2026-12-21).
                        locator.evaluate(js)
                runner = locator.evaluate_all if hasattr(locator, "evaluate_all") else (
                    lambda js: locator.evaluate("(el, js) => eval(js)([el])", js))
                return runner(
                    """els => {
                      let x = window.scrollX, y = window.scrollY;
                      for (let n = els[0]; n; n = n.parentElement || n.getRootNode().host) {
                        if (n === document.scrollingElement) continue;
                        x += n.scrollLeft || 0; y += n.scrollTop || 0;
                      }
                      return Math.round(x) + ',' + Math.round(y);
                    }"""
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "click_and_wait.scroll_mark")
                return None

        mark = None
        if direct_href:
            try:
                self.page.goto(direct_href, wait_until="domcontentloaded", timeout=60_000)
            except Exception:
                safe_click(locator)
        else:
            if scroll_answers:
                mark = scroll_mark(bring_into_view=True)
            safe_click(locator)

        deadline = time.monotonic() + min(20, int(self.config.get("runtime", "inactivity_timeout_seconds", 120)))
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(250)
            if mark is not None and scroll_mark() not in (None, mark):
                return
            new_pages = [p for p in self.page.context.pages if p not in before_pages and not p.is_closed()]
            if new_pages and not self.page.is_closed():
                popup = new_pages[-1]
                try:
                    popup.wait_for_load_state("domcontentloaded", timeout=8_000)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "click_and_wait")
                try:
                    popup_url = str(popup.url or "")
                except Exception:
                    popup_url = ""
                if popup_url and popup_url != "about:blank":
                    try: popup.close()
                    except Exception as _obs_exc: obs.swallowed(_obs_exc, "click_and_wait")
                    try: self.page.goto(popup_url, wait_until="domcontentloaded", timeout=60_000)
                    except Exception as _obs_exc: obs.swallowed(_obs_exc, "click_and_wait")
            if self.page.is_closed():
                return
            after = self._snapshot()
            if self._changed(before, after):
                # THE OLD PAGE CHANGES TOO. TalentHop opens the employer's page
                # in a new tab and asks "Did you apply?" behind it; the box was
                # taken for the answer and the new tab was left (2026-12-27).
                if scroll_answers and after.url == before.url and self._follow_opened_tab(before_pages):
                    after = self._snapshot()
                self._last_progress = after
                return
        self._assert_not_stalled(stage)

    def _follow_opened_tab(self, before_pages: set) -> bool:
        """Continue in the tab this page's button has just opened, if any."""
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            for tab in [p for p in self.page.context.pages if p not in before_pages and not p.is_closed()]:
                try:
                    if tab.opener() is not self.page:
                        continue
                    waited = time.monotonic() + 8.0
                    while str(tab.url or "") in {"", "about:blank"} and time.monotonic() < waited:
                        self.page.wait_for_timeout(200)
                    url = str(tab.url or "")
                    if not url.startswith("http") or re.search(
                            r"(?i)privacy|cookie|terms|accounts\.google|facebook\.com|linkedin\.com/(?:oauth|uas|login)", url):
                        continue
                    tab.close()
                    self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    print(f"      [ENTRY] düğme yeni sekme açtı; başvuru orada sürüyor: {url[:90]}")
                    obs.event("entry.new_tab_followed", url=url[:300])
                    self._name_the_real_employer()
                    return True
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "follow_opened_tab")
            self.page.wait_for_timeout(200)
        return False

    def _name_the_real_employer(self) -> None:
        """A job board handed over to the employer: letters name the employer.

        "The position at TalentHop" was written to AmeriSave (2026-12-27). The
        posting's own JobPosting data names who hires.
        """
        try:
            name = str(self.page.evaluate("""() => {
              for (const node of document.querySelectorAll('script[type="application/ld+json"]')) {
                try {
                  const all = [].concat(JSON.parse(node.textContent));
                  for (const row of all.flatMap(r => (r && r['@graph']) || [r])) {
                    const org = row && row['@type'] === 'JobPosting' && row.hiringOrganization;
                    const said = org && (typeof org === 'string' ? org : org.name);
                    if (said) return String(said);
                  }
                } catch (e) {}
              }
              return '';
            }""") or "").strip()
            old = str(getattr(self.job, "company", "") or "")
            if 2 < len(name) < 80 and name.casefold() not in old.casefold() and old.casefold() not in name.casefold():
                self.job.company = name
                print(f"      [ENTRY] gerçek işveren: {name} (ilanı veren: {old})")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "name_the_real_employer")

    def _snapshot(self) -> ProgressSnapshot:
        if self.page.is_closed():
            return ProgressSnapshot("closed", "", "", 0, 0, time.monotonic())
        try:
            title = self.page.title()
        except Exception:
            title = ""
        try:
            text = page_text(self.page, limit=35_000)
        except Exception:
            text = ""
        try:
            fields = self.form.extract_fields()
            field_count = len(fields)
            required = sum(1 for field in fields if field.required and not field.answered)
        except Exception:
            field_count = 0
            required = 0
        body_hash = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:20]
        return ProgressSnapshot(
            url=self.page.url,
            title=title,
            body_hash=body_hash,
            field_count=field_count,
            unanswered_required=required,
            timestamp=time.monotonic(),
            text=text,
        )

    @staticmethod
    def _changed(before: ProgressSnapshot, after: ProgressSnapshot) -> bool:
        return any(
            (
                before.url != after.url,
                before.title != after.title,
                before.body_hash != after.body_hash,
                before.field_count != after.field_count,
                before.unanswered_required != after.unanswered_required,
            )
        )

    def mark_progress(self) -> None:
        self._last_progress = self._snapshot()

    def _assert_not_stalled(self, stage: str) -> None:
        timeout = int(self.config.get("runtime", "inactivity_timeout_seconds", 120))
        if time.monotonic() - self._last_progress.timestamp >= timeout:
            raise ApplicationTimeout(
                f"Başvuru {timeout} saniye ilerlemedi ({stage})."
            )

    def clear_marketing(self) -> None:
        changed = self.form.clear_marketing_opt_ins()
        if changed:
            print(f"    {changed} pazarlama/takip seçeneği kapatıldı.")
