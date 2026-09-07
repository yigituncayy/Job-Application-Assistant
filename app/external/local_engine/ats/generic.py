from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .base import ATSAdapter
from ..action_words import (
    back_alternation,
    completed_state_alternation,
    decoy_alternation,
    final_alternation,
    is_completed_state,
    is_decoy,
    is_next,
    is_non_application,
    next_alternation,
    non_application_alternation,
    submit_alternation,
)
from ..exceptions import ManualCheckpoint
from ..models import SubmissionResult
from ..probe import (
    control_census,
    find_application_starter as probe_application_starter,
    mixed_application_surface,
)
from .flow import account_gate as flow_account_gate
from .flow import action as flow_action
from .flow import confirmation as flow_confirmation
from .flow import entry as flow_entry
from .flow import coverage as flow_coverage
from .flow import submit as flow_submit
from .flow import supervisor as flow_supervisor
from .flow import surface_guard as flow_surface_guard
from .flow import transition as flow_transition
from .flow import hard_gate as flow_hard_gate
from .flow import fill as flow_fill
from .flow import hydration as flow_hydration
from .flow.context import ApplicationRun
from .flow.outcome import is_terminal
from .... import obs


class GenericAdapter(ATSAdapter):
    name = "generic"

    def _wait_application_surface(self) -> None:
        """Bounded render settling before classifying a redirect/SPA landing."""
        try:
            self.page.wait_for_function(r"""() => {
                if (document.readyState === 'loading' || !document.body) return false;
                const text=(document.body.innerText||'').trim();
                const controls=document.querySelectorAll('button,a[href],input,select,textarea,iframe').length;
                if(text.length<80 && !controls) return false;
                const signature=location.href+'|'+text.length+'|'+controls;
                const previous=window.__eaaSurfaceSettled;
                if(!previous || previous.signature!==signature){
                    window.__eaaSurfaceSettled={signature,at:performance.now()}; return false;
                }
                return document.readyState==='complete' && performance.now()-previous.at>=500;
            }""", timeout=5000, polling=150)
        except Exception as exc:
            obs.swallowed(exc, "application_surface_settle")

    def _open_document_method(self) -> bool:
        """Reveal the upload route before touching controls in a closed panel."""
        candidate = self.page.get_by_role("button", name=re.compile(r"^(?:from device|from computer|upload (?:a |your )?(?:resume|cv))$", re.I))
        if not candidate.count():
            return False
        visible_candidate = None
        for item in candidate.all():
            if item.is_visible():
                visible_candidate = item
                break
        if visible_candidate is None:
            return False
        active = self.page.locator('input:not([type="hidden"]):not([type="submit"]):not([type="button"]),textarea,select,[role="combobox"]').evaluate_all(
            "els => els.some(e => {const r=e.getBoundingClientRect(),s=getComputedStyle(e);return r.width>2 && r.height>2 && s.visibility!=='hidden' && !e.disabled;})"
        )
        if active:
            return False
        key = (self.page.url, self._action_label(visible_candidate))
        attempted = getattr(self, "_document_method_attempted", set())
        if key in attempted:
            return False
        attempted.add(key)
        self._document_method_attempted = attempted
        def choose_file(chooser):
            chooser.set_files(str(self.files.resume))

        # Some routes reveal a panel AND call input.click() in the same tick.
        # Intercept before clicking so Windows never opens an orphaned dialog.
        self.page.on("filechooser", choose_file)
        try:
            self.click_application_starter_fast(visible_candidate, "document method")
            self.page.wait_for_timeout(150)
            self.page.evaluate("() => new Promise(requestAnimationFrame)")
        finally:
            self.page.remove_listener("filechooser", choose_file)
        obs.event("application.document_method_opened", label=key[1])
        return True

    @staticmethod
    def _is_policy_document_url(url: str) -> bool:
        """True only for obvious legal/privacy document destinations.

        Application forms may mention privacy/terms heavily, but they should not
        *navigate* the automation into a standalone policy document.  Keeping
        this URL check narrow prevents legitimate ATS URLs containing ordinary
        ``legal`` query text from being rejected.
        """
        try:
            parsed = urlsplit(str(url or ""))
            path = re.sub(r"/+", "/", str(parsed.path or "").casefold())
        except Exception:
            path = str(url or "").casefold()
        return bool(re.search(
            r"/(?:legal/)?(?:privacy(?:[-_/]?(?:policy|notice|statement))?|"
            r"terms(?:[-_/]?(?:of[-_]?use|and[-_]?conditions|conditions))?|"
            r"cookie[-_/]?policy)(?:/|$)",
            path,
        ))

    def _recover_from_policy_navigation(self, safe_url: str) -> bool:
        """Return to the last known job/application surface after a stray policy click."""
        current = str(getattr(self.page, "url", "") or "")
        if not self._is_policy_document_url(current):
            return False
        print(f"[NAV-GUARD] standalone legal/privacy page blocked: {current}")
        recovered = False
        try:
            response = self.page.go_back(wait_until="domcontentloaded", timeout=5_000)
            self.page.wait_for_timeout(180)
            recovered = not self._is_policy_document_url(str(self.page.url or ""))
        except Exception:
            recovered = False
        if not recovered and safe_url and not self._is_policy_document_url(safe_url):
            try:
                self.page.goto(safe_url, wait_until="domcontentloaded", timeout=8_000)
                self.page.wait_for_timeout(180)
                recovered = not self._is_policy_document_url(str(self.page.url or ""))
            except Exception:
                recovered = False
        if recovered:
            print(f"[NAV-GUARD] recovered application surface: {self.page.url}")
        return recovered

    def _close_child_policy_tabs(self) -> int:
        """Close only legal/privacy tabs opened by the current application page."""
        closed = 0
        try:
            pages = list(self.page.context.pages)
        except Exception:
            return 0
        for candidate in pages:
            if candidate is self.page:
                continue
            try:
                if candidate.is_closed() or not self._is_policy_document_url(str(candidate.url or "")):
                    continue
                opener = candidate.opener
                if opener is not self.page:
                    continue
                candidate.close()
                closed += 1
            except Exception:
                continue
        if closed:
            print(f"[NAV-GUARD] closed child legal/privacy tab(s): {closed}")
        return closed

    def _fast_application_starter(self):
        """Find a landing Apply CTA while refusing every look-alike.

        The scan itself lives in ``probe.starter``: it reads the composed tree,
        so a component-based ATS is scanned like any other, and it judges each
        candidate against the one shared vocabulary in ``action_words`` rather
        than an inline list of vendor names.

        Refusals are printed. When a run ends in ``application_entry_not_found``
        the only useful question is what the page DID offer, and this is the
        record of it.
        """
        locator, label, scan = probe_application_starter(self.page)
        refused = [row for row in scan if row["refused"]][:4]
        for row in refused:
            print(
                f"      [ENTRY-VETO] {row['refused']}: {row['text'][:60]}"
            )
            obs.event(
                "action.starter_refused",
                reason=row["refused"], label=row["text"][:120],
            )
        if locator is None:
            if scan and not refused:
                print(
                    "      [ENTRY] apply-shaped kontrol var ama skoru düşük: "
                    f"{scan[0]['text'][:60]} ({scan[0]['score']})"
                )
            return None
        self._last_starter_label = label
        return locator

    def find_supervisor_target_fast(self, target_text: str):
        """Bind Page-Supervisor text to a safe visible action outside site chrome."""
        wanted = re.sub(r"\s+", " ", str(target_text or "")).strip()
        if not wanted:
            return None
        # The supervisor reads the page as a person would and can name a
        # control that has already fired: on accentgroupe.com it answered
        # target='Submitted', the button that had just sent the application.
        if is_completed_state(wanted):
            obs.event("action.supervisor_target_completed", target=wanted)
            print(f"    [SUPERVISOR] tamamlanmış durum hedefi yok sayıldı: {wanted}")
            return None
        # The supervisor reads a page, not an application. On a Workday
        # sign-in wall it answered "Back to Job Posting", which returns to the
        # posting, where Apply is clicked again -- a loop that ran three times
        # in ninety seconds without filling a field. A decoy target is refused
        # here rather than clicked and regretted.
        if is_decoy(wanted):
            print(f"      [SUPERVISOR] hedef reddedildi (çıkmaz yol): {wanted[:60]}")
            return None
        # THE SITE'S OWN NAVIGATION IS NOT THIS APPLICATION'S BUTTON.
        #
        # On Workday the supervisor answered "Search for Jobs" -- the header
        # nav item -- as the apply action. Clicking it left the application
        # form entirely, and every later failure was the engine working a page
        # that had none: relocation reported one control on the whole document,
        # "English Sign In", and the operator saw the run bounce back to the
        # job posting and start over. The decoy veto above never covered it
        # because a search link is furniture, not a decoy.
        if is_non_application(wanted):
            print(f"      [SUPERVISOR] hedef reddedildi (site menüsü): {wanted[:60]}")
            obs.event(
                "supervisor.target_refused",
                reason="non_application", target=wanted[:120], level="WARNING",
            )
            return None
        if re.search(r"\b(apply|bewerb|sollicit|postul|candidat|aplikuj)\b", wanted, re.I):
            starter = self._fast_application_starter()
            if starter is not None:
                return starter
        try:
            meta = self.page.evaluate(
                r"""
                wanted => {
                  document.querySelectorAll('[data-eaa-supervisor-v68]')
                    .forEach(el=>el.removeAttribute('data-eaa-supervisor-v68'));
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const st=getComputedStyle(el), r=el.getBoundingClientRect();
                    return r.width>32 && r.height>18 && st.display!=='none'
                      && st.visibility!=='hidden' && !el.disabled;
                  };
                  const bad=/(privacy|terms|legal|cookie|policy|job alert|share|sign in|log in|login)/i;
                  const w=norm(wanted);
                  let best=null,bestScore=-1;
                  for(const el of [...document.querySelectorAll('button,a[href],[role="button"],input[type="submit"],input[type="button"]')].filter(visible)){
                    const text=clean([el.innerText,el.value,el.getAttribute('aria-label'),el.getAttribute('title')].filter(Boolean).join(' '));
                    if(!text || bad.test(text) || bad.test(el.getAttribute('href')||'')) continue;
                    const n=norm(text);
                    let score=-1;
                    if(n===w) score=200;
                    else if(w.length>=4 && (n.includes(w)||w.includes(n))) score=120;
                    if(score<0) continue;
                    if(el.closest('nav,header,footer,[role="navigation"],[class*="menu" i],[class*="nav" i]')) score-=150;
                    if(score>bestScore){best=el;bestScore=score;}
                  }
                  if(!best || bestScore<60) return false;
                  best.setAttribute('data-eaa-supervisor-v68','1');
                  return true;
                }
                """,
                wanted,
            )
            if meta:
                loc=self.page.locator('[data-eaa-supervisor-v68="1"]').first
                if loc.count() and loc.is_visible() and loc.is_enabled():
                    return loc
        except Exception:
            return None
        return None

    #: The page's own locale switcher. It is chrome, not an application
    #: answer, and it sits on a great many career pages beside nothing else.
    _PAGE_LANGUAGE_WORDS = (
        "language", "sprache", "langue", "lingua", "idioma", "taal",
        "sprak", "kieli", "jezyk", "jazyk", "nyelv", "limba", "dil",
    )

    @classmethod
    def _is_page_language_selector(cls, field) -> bool:
        """Is this control the page's language switcher rather than a question?

        Deliberately narrow: only a chooser, and only when its OWN identity is
        the bare word. "Which languages do you speak?" is a real question and
        is longer than the word, so it never matches.
        """
        if str(getattr(field, "kind", "")) not in {"select", "combobox"}:
            return False
        for source in (
            getattr(field, "label", ""),
            getattr(field, "dom_id", ""),
        ):
            token = re.sub(r"[^a-z]+", "", str(source or "").casefold())
            if token and token in cls._PAGE_LANGUAGE_WORDS:
                return True
        return False

    def _capture_before_transition(self, label: str, step: int, *, final: bool) -> None:
        """Save what the page looked like just before Next/Submit was pressed.

        Bounded and never fatal: a screenshot that fails must not cost an
        application. Written beside the other debug bundles so a run's
        evidence stays in one place.
        """
        debug = getattr(self, "debug", None)
        page = getattr(self, "page", None)
        if debug is None or page is None:
            return
        try:
            directory = Path(getattr(debug, "directory", ""))
            if not str(directory):
                return
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            job_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(
                getattr(getattr(self, "job", None), "job_id", "") or "no_job"
            ))[:40]
            kind = "submit" if final else "next"
            target = re.sub(r"[^A-Za-z0-9]+", "_", str(label or ""))[:28].strip("_") or kind
            path = directory / f"{stamp}_{job_id}_before_{kind}{step}_{target}.png"
            try:
                page.screenshot(path=str(path), full_page=True, timeout=6_000)
            except Exception:
                # Workday times out on full_page -- measured at the 30s default
                # on its My Information step, which is exactly where the
                # evidence matters most. A viewport shot is worth far more
                # than no shot.
                page.screenshot(path=str(path), timeout=6_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_capture_before_transition")
            return
        print(f"      [SS] {'Submit' if final else 'Next'} öncesi ekran: {path}")
        obs.event(
            "form.pre_transition_screenshot",
            final=bool(final), step=int(step),
            label=str(label or "")[:120], path=str(path),
        )

    def _fast_post_form_action(self):
        """Find Next/Continue/final Submit in one browser-side DOM pass.

        This runs only after visible fields and required consent have been
        processed, so an ``Apply`` control here is allowed to be the final
        application action.  The old generic crawler could spend ~4 seconds
        probing hundreds of nodes before finding the obvious bottom button.
        """
        for scope in [self.page, *[f for f in self.page.frames if f is not self.page.main_frame]]:
            try:
                meta = scope.evaluate(
                    r"""
                    (words) => {
                      const rx = k => new RegExp('^(?:' + words[k] + ')$', 'i');
                      document.querySelectorAll('[data-eaa-fast-post-action]')
                        .forEach(el=>el.removeAttribute('data-eaa-fast-post-action'));
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden'
                          && r.width>28 && r.height>18 && !el.disabled
                          && el.getAttribute('aria-disabled')!=='true';
                      };
                      const finalRx=rx('final');
                      const nextRx=rx('next');
                      const badRx=new RegExp('(?:' + words.back + ')|(?:' + words.decoy + ')|\\b(?:' + words.furniture + ')\\b|\\b(?:' + words.completed + ')\\b|(remove|add another|save progress|linkedin|privacy|terms|legal|cookie|policy)', 'i');
                      // An open modal owns the page. Scanning the whole document
                      // while a dialog covers it aimed at the CTA BEHIND the
                      // overlay - the Workday run reported
                      //   [PERF] post-form action FAST: target=Apply
                      // and nothing happened, because that Apply was unreachable.
                      // With no modal this is the document, exactly as before.
                      const modal=[...document.querySelectorAll(
                        '[role="dialog"],[aria-modal="true"],dialog[open]'
                      )].filter(el=>{
                        const r=el.getBoundingClientRect();
                        return visible(el) && r.width>120 && r.height>80
                          && el.querySelector('button,[role="button"],a[href]');
                      }).pop();
                      const root=modal||document;
                      const els=[...root.querySelectorAll('button,a[href],[role="button"],[onclick],input[type="submit"],input[type="button"]')].filter(visible);
                      const explicitFinalRx=rx('submit');
                      const hasExplicitFinal=els.some(el=>{
                        const text=clean([el.innerText,el.value,el.getAttribute('aria-label'),el.getAttribute('title')].filter(Boolean).join(' '));
                        return explicitFinalRx.test(text) && !badRx.test(text);
                      });
                      let best=null, bestScore=-1, bestText='';
                      for(const el of els){
                        const t=clean(el.innerText||el.value||el.getAttribute('aria-label')||el.getAttribute('title'));
                        const actionText=t.replace(/[\s>›»→]+$/g,'').replace(/^[<‹«←\s]+/g,'').trim();
                        const typedSubmit=String(el.type||'').toLowerCase()==='submit'
                          && Boolean(el.closest('form,[data-eaa-application-root="1"]'));
                        const implicitSubmit=!t && typedSubmit;
                        if((!t && !implicitSubmit) || badRx.test(actionText)) continue;
                        // A form's own submit control is still the submit control
                        // when its label is in no vocabulary: Recruitee ends its
                        // application with a bare "Send" and the whole filled form
                        // was handed back for manual intervention because of it.
                        const ids=clean([el.getAttribute('data-testid'),el.getAttribute('data-cy'),
                          el.getAttribute('data-qa'),el.getAttribute('data-automation-id'),
                          el.id,el.name].filter(Boolean).join(' '));
                        // A SITE'S OWN FURNITURE IS NEVER THE APPLICATION'S
                        // BUTTON. These guards used to be English-only, so
                        // skivecollege.dk's header search control -- an
                        // input[type=submit] inside its own form, labelled "Søg"
                        // -- scored as the final Submit on a page holding no
                        // application at all. One vocabulary now, every language.
                        // Whole words. "ara" is Turkish for search and sits inside
                        // "separate"; a veto firing on a fragment refuses real
                        // buttons.
                        const furnitureRx=new RegExp('\\b(?:' + words.furniture + ')\\b', 'i');
                        const namedSubmit=/submit|apply|application|bewerb|candidat|sollicit/i.test(ids)
                          && !furnitureRx.test(ids)
                          && !/log ?in|sign ?in|register|cancel|back|draft|upload|file|remove|delete/i.test(ids);
                        const structuralSubmit=(typedSubmit||namedSubmit)
                          && actionText.length<=48
                          && !furnitureRx.test(actionText)
                          && !/(choose file|add another|sign ?in|log ?in|sign ?up|register|share|print|download)/i.test(actionText);
                        // Oracle Candidate Experience keeps its original sticky
                        // "Apply Now" CTA mounted above the live application. If
                        // the actual Submit action exists anywhere on the rendered
                        // form, that starter can never be a post-form transition.
                        if(/^apply(?: now)?$/i.test(actionText) && hasExplicitFinal) continue;
                        let score=-1;
                        if(finalRx.test(actionText)) score=200;
                        else if(nextRx.test(actionText)) score=120;
                        else if(implicitSubmit) score=105;
                        else if(structuralSubmit) score=95;
                        else continue;
                        const r=el.getBoundingClientRect();
                        score += Math.min(30, Math.max(0, Math.floor(r.top / Math.max(1, innerHeight) * 30)));
                        if(r.width>120) score+=4;
                        if(score>bestScore){ best=el; bestScore=score; bestText=t; }
                      }
                      if(!best) return {found:false};
                      best.setAttribute('data-eaa-fast-post-action','1');
                      return {found:true,text:bestText,score:bestScore};
                    }
                    """,
                    {
                        "next": next_alternation(),
                        # Ambiguous finals ("Done", "Complete") may be CLICKED last,
                        # but only a strict submit proves the page has a real final
                        # button -- see explicitFinalRx.
                        "final": final_alternation(),
                        "submit": submit_alternation(),
                        "back": back_alternation(),
                        "decoy": decoy_alternation(),
                        "furniture": non_application_alternation(),
                        # A relabelled "Submitted" is still type=submit inside
                        # the form it just sent; structuralSubmit would score it.
                        "completed": completed_state_alternation(),
                    },
                ) or {}
                if not meta.get("found"):
                    continue
                action = scope.locator('[data-eaa-fast-post-action="1"]').first
                if action.count() and action.is_visible() and action.is_enabled():
                    return action
            except Exception:
                continue
        return None

    def _fast_post_starter_probe(self) -> dict:
        """Structural census of the richest application surface on screen.

        The whole body of this method used to be an inline
        ``document.querySelectorAll`` scan, which returns nothing at all on an
        ATS that renders its inputs inside web components -- measured as 0
        controls on a live SmartRecruiters form that had 14. See
        ``probe/census.py``.
        """
        return control_census(self.page)

    def _host_is_smartrecruiters(self) -> bool:
        try:
            return "smartrecruiters.com" in urlsplit(str(self.page.url or "")).netloc.casefold()
        except Exception:
            return "smartrecruiters.com" in str(self.page.url or "").casefold()

    def _mixed_application_surface_present(self) -> bool:
        """Combined registration + application page, decided without AI."""
        return mixed_application_surface(self.page)

    def _raw_form_control_count(self) -> int:
        """Cheap Playwright locator probe across top page and child frames."""
        total = 0
        scopes = [self.page, *[f for f in self.page.frames if f is not self.page.main_frame]]
        for scope in scopes:
            try:
                loc = scope.locator(
                    'input:not([type="hidden"]):not([type="submit"]):not([type="button"]), '
                    'textarea, select, [role="combobox"], [role="radio"], [role="checkbox"]'
                )
                for i in range(min(loc.count(), 60)):
                    self.check_cancelled()
                    item = loc.nth(i)
                    try:
                        if item.is_visible(timeout=100):
                            total += 1
                    except Exception:
                        continue
                if total >= 80:
                    break
            except Exception:
                continue
        return total

    def _wait_for_real_form_fields(
        self,
        *,
        initial_fields: list | None = None,
        after_starter: bool = False,
    ) -> list:
        """Wait adaptively for a newly opened ATS form.

        Normal sites get a short compatibility window. SmartRecruiters gets a
        longer bounded window because OneClick frequently paints the application
        shell first and hydrates the actual inputs a few seconds later.

        There is no fixed sleep: return immediately when extract_fields() finds
        controls.  If the DOM extractor still returns zero while Playwright sees
        real controls, keep polling instead of prematurely invoking AI recovery.
        """
        fields = list(initial_fields or [])
        if fields:
            return fields

        smart = self._host_is_smartrecruiters()
        timeout_s = 8.0 if smart else (3.0 if after_starter else 2.4)
        deadline = time.monotonic() + timeout_s
        saw_raw_controls = 0
        last_log = 0.0

        while time.monotonic() < deadline:
            self.check_cancelled()
            try:
                fields = self.form.extract_fields()
            except Exception:
                fields = []
            if fields:
                if smart:
                    print(
                        f"[SMART] application fields hydrated: {len(fields)} "
                        f"(raw_probe={saw_raw_controls})"
                    )
                return fields

            raw = self._raw_form_control_count()
            saw_raw_controls = max(saw_raw_controls, raw)

            now = time.monotonic()
            if smart and now - last_log >= 1.2:
                print(
                    f"[SMART] waiting for OneClick form hydration... "
                    f"extractor=0 raw_controls={raw}"
                )
                last_log = now

            # If Playwright already sees controls, poll faster: this is usually
            # a React/shadow hydration boundary, not a landing page.
            self.page.wait_for_timeout(90 if raw else 140)

        if smart:
            print(
                f"[SMART] hydration timeout: extractor=0 "
                f"raw_controls={saw_raw_controls}"
            )
        return fields

    def run(self) -> SubmissionResult:
        initial_url = str(getattr(self.page, "url", "") or "")
        flow = ApplicationRun(
            adapter=self,
            max_steps=int(
                self.config.get("runtime", "max_steps_per_application", 30)
            ),
            form_started=getattr(self, "_application_form_started", False),
            submitted_once=getattr(self, "_submission_attempted", False),
            safe_url="" if self._is_policy_document_url(initial_url) else initial_url,
        )
        for step in range(1, flow.max_steps + 1):
            flow.begin_step(step)
            if flow_surface_guard.execute(flow).stops_step:
                continue

            # Critical-path landing fast path: if a normal Apply/Start CTA is
            # already visible, click it BEFORE cookie-wide crawling and BEFORE
            # any network AI supervisor call.  This is the common case and
            # should happen almost immediately after "[LOCAL NOW]".
            # MANUEL SEKME MODU: kullanıcı formu zaten açıp hazırlamış.
            # Yeniden "Apply" aramak hem gereksiz hem riskli — sticky
            # header'daki bir Apply formu sıfırlayabiliyor veya başka sayfaya
            # götürüyor. Form yapısal olarak açıksa doğrudan doldurmaya geç.
            if step == 1 and getattr(self, "assume_form_open", False):
                if self.application_form_already_open():
                    print("      -> form zaten açık; Apply araması atlanıyor")
                    flow.starter_clicked = True
                else:
                    print("      -> form açık değil; normal Apply akışı")

            if step == 1 and not flow.starter_clicked:
                _find_t0 = time.perf_counter()
                starter = self._fast_application_starter()
                if starter is None:
                    # Embedded ATS content can arrive after the corporate shell
                    # is complete. Recheck the whole frame tree before asking AI.
                    for _ in range(4):
                        self.check_cancelled()
                        self.page.wait_for_timeout(400)
                        starter = self._fast_application_starter()
                        if starter is not None:
                            break
                _find_ms = int((time.perf_counter() - _find_t0) * 1000)
                print(f"[PERF] Apply fast-find: {_find_ms}ms")
                if starter is not None and not self._starter_is_inside_active_form(starter):
                    starter_label = self._action_label(starter)
                    starter_before_url = str(getattr(self.page, "url", "") or "")
                    _click_t0 = time.perf_counter()
                    try:
                        self.click_application_starter_fast(
                            starter, f"{self.name} application starter fast"
                        )
                        if self._is_policy_document_url(str(getattr(self.page, "url", "") or "")):
                            self._recover_from_policy_navigation(starter_before_url or flow.safe_url)
                            flow.starter_clicked = False
                            print("      ! starter click reached legal/privacy document; rejected")
                        else:
                            flow.starter_clicked = True
                            flow.safe_url = str(getattr(self.page, "url", "") or flow.safe_url)
                            print(
                                f"      -> application starter FAST: {starter_label or 'Apply'} "
                                f"({int((time.perf_counter() - _click_t0) * 1000)}ms)"
                            )
                    except Exception as exc:
                        print(
                            f"      ! fast Apply click retrying normally: "
                            f"{type(exc).__name__}"
                        )

            # HOT PATH AFTER APPLY:
            # If the application form is already visible, start filling it
            # immediately.  Older builds paid for cookie crawling, a full-page
            # security text scan, Page Supervisor, success extraction and an
            # account-gate scan BEFORE touching the first field.  On healthy
            # Teamtailor/HiBob/Workday-like forms that added seconds of dead time.
            _probe_t0 = time.perf_counter()
            flow.state = flow.reobserve()
            # React paints the application shell before its fields hydrate, so
            # a click that DID open the form can still be observed as an empty
            # page. Give the DOM a bounded local window before paying for a
            # network page classification.
            if flow.starter_clicked and not flow.state.form_is_ready:
                flow.state = flow_hydration.wait_for_form_shell(flow)

            obvious_form = flow.state.form_is_ready
            fast_field_count = flow.state.fields
            strong_markers = flow.state.strong_markers
            mixed_surface_probe = flow.state.mixed_surface

            if flow.starter_clicked and not obvious_form:
                print(
                    "[STARTER-VERIFY] click did not reveal a qualified application form; "
                    f"{flow.state.why}. Form engine withheld."
                )
                # An application-choice modal is exactly what an unqualified
                # post-click page looks like: Workday answers "Apply" with
                # "Autofill with Resume / Apply Manually / Use My Last
                # Application" and the form never appears. Nothing re-read the
                # dialog here, so the run fell through to the page supervisor,
                # which aimed at the page's own Apply button BEHIND the
                # overlay - answered, never clicked, spun on one URL.
                dialog_choice = self._dialog_application_choice()
                if dialog_choice is not None:
                    try:
                        dialog_choice.click(timeout=6000)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "dialog_application_choice_click")
                    else:
                        self.page.wait_for_timeout(700)
                        self.mark_progress()
                        continue
            if flow.starter_clicked:
                print(
                    f"[PERF] post-starter structural probe: "
                    f"{int((time.perf_counter()-_probe_t0)*1000)}ms "
                    f"{flow.state.why} passwords={flow.state.passwords}"
                )

            confirm_outcome = flow_confirmation.execute(flow)
            if is_terminal(confirm_outcome):
                return confirm_outcome
            supervisor_outcome = flow_supervisor.execute(flow)
            if is_terminal(supervisor_outcome):
                return supervisor_outcome
            if supervisor_outcome.stops_step:
                continue

            # Landing-page CTA must win over below-fold/pre-rendered form
            # controls.  Sites such as Teamtailor-style career pages can keep
            # application questions in the DOM even before the prominent
            # "Apply here" button is activated.  On the first deterministic
            # step, enter/reveal the application deliberately before scanning
            # those fields.
            if step == 1 and not flow.supervisor_says_form and not flow.starter_clicked:
                starter = self.find_application_starter()
                if starter is not None:
                    starter_label = self._action_label(starter)
                    print(f"      -> application starter: {starter_label or 'Apply'}")
                    before_url = str(self.page.url or "")
                    self.click_and_wait(starter, f"{self.name} application starter")
                    # Same-page ATS forms (BambooHR/Teamtailor/company-hosted)
                    # often reveal or scroll the application form without URL
                    # navigation. Process the revealed form immediately instead
                    # of discarding this iteration and re-running landing logic.
                    try:
                        self.page.wait_for_timeout(350)
                        self.handle_cookie_banner()
                        self.check_security(defer_if_form_unfinished=True)
                        revealed = self.form.extract_fields()
                        # Two-stage Apply dropdowns (notably SuccessFactors)
                        # reveal a second Apply item instead of the form itself.
                        # Click that newly revealed menu choice once, then wait
                        # for the actual form/navigation before proceeding.
                        if not revealed and str(self.page.url or '') == before_url:
                            second_stage = self.find_revealed_application_choice()
                            if second_stage is not None:
                                second_label = self._action_label(second_stage)
                                print(f"      -> application dropdown choice: {second_label or 'Apply Now'}")
                                self.click_and_wait(second_stage, f"{self.name} application dropdown choice")
                                self.page.wait_for_timeout(450)
                                self.handle_cookie_banner()
                                self.check_security(defer_if_form_unfinished=True)
                                revealed = self.form.extract_fields()
                        if revealed:
                            first_open = next((f for f in revealed if not f.answered), None)
                            if first_open is not None:
                                self.form.scroll_to_field(first_open.key)
                        print(
                            f"      -> application form revealed "
                            f"({'same-page' if str(self.page.url or '') == before_url else 'navigation'}), "
                            f"fields={len(revealed)}"
                        )
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "run")
                    self.mark_progress()

            if flow_account_gate.execute(flow).stops_step:
                continue
            if flow_entry.applies_gate(flow):
                if flow_entry.require_entry(flow).stops_step:
                    continue

            # Some ATS pages render the personal-information controls only after
            # a lazy "Upload Resume" widget is activated (or after hydration a
            # moment after navigation).  Handle that before declaring the page
            # actionless.
            self.check_cancelled()
            _extract_t0 = time.perf_counter()
            try:
                pre_fields = self.form.extract_fields()
            except Exception:
                pre_fields = []
            _extract_ms = int((time.perf_counter() - _extract_t0) * 1000)
            if _extract_ms >= 500:
                print(f"[PERF] initial field extraction: {_extract_ms}ms fields={len(pre_fields)}")

            # Custom lazy uploaders can coexist with visible text fields. If the
            # extractor already found a real resume/CV file control, DO NOT run
            # a second button crawler before ordered filling; the file field will
            # be handled in sequence. This removes a long silent pause on
            # AvePoint/WIZ-style same-page forms with Attach/Dropbox helpers.
            native_resume_ready = any(
                f.kind == "file" and re.search(r"(?:resume|curriculum vitae|\bcv\b|lebenslauf|özgeçmiş|ozgecmis)",
                                               f"{f.label} {f.context_text[:260]}", re.I)
                for f in pre_fields
            )
            if native_resume_ready and not flow.resume_probe_done:
                flow.resume_probe_done = True
                print("[PERF] proactive resume-widget probe skipped: native resume field already extracted")

            # Custom lazy uploaders can coexist with visible text fields. V69
            # keeps the fallback probe bounded and only runs it when no native
            # resume field was discovered.
            if not flow.resume_probe_done:
                flow.resume_probe_done = True
                try:
                    resume_before = dict(
                        getattr(self.form, "_file_upload_receipts", {})
                    )
                    _resume_probe_t0 = time.perf_counter()
                    resume_probe_result = self.form.try_resume_upload_via_button()
                    _resume_probe_ms = int((time.perf_counter() - _resume_probe_t0) * 1000)
                    if _resume_probe_ms >= 500:
                        print(f"[PERF] proactive resume-widget probe: {_resume_probe_ms}ms")
                    if resume_probe_result:
                        resume_after = dict(
                            getattr(self.form, "_file_upload_receipts", {})
                        )
                        if resume_after != resume_before:
                            print("      -> resume upload widget handled (proactive)")
                            self.mark_progress()
                        try:
                            _reextract_t0 = time.perf_counter()
                            pre_fields = self.form.extract_fields()
                            _reextract_ms = int((time.perf_counter() - _reextract_t0) * 1000)
                            if _reextract_ms >= 500:
                                print(f"[PERF] post-upload field extraction: {_reextract_ms}ms fields={len(pre_fields)}")
                        except Exception as _obs_exc:
                            obs.swallowed(_obs_exc, "run")
                except Exception as exc:
                    print(f"      ! resume upload widget skipped: {type(exc).__name__}: {exc}")

            if not pre_fields:
                pre_fields = self._wait_for_real_form_fields(
                    initial_fields=pre_fields,
                    after_starter=bool(flow.starter_clicked),
                )

            # One final extractor call after adaptive hydration.  Do not fall
            # directly into AI/manual just because the first React paint was
            # an empty shell.
            fields_before = pre_fields or self.form.extract_fields()
            # A SKELETON IS NOT A FINISHED FORM.
            #
            # Workday paints My Information as grey placeholders and fills them
            # in a moment later. Extracted at that instant the step has no
            # controls at all, so the fill wrote nothing, the coverage gate
            # called it clean, and Next was pressed on a page whose required
            # Country and Email had never appeared. Zero controls on a step the
            # supervisor just called an application form means "not yet", not
            # "nothing to do".
            if not fields_before:
                for _ in range(4):
                    self.page.wait_for_timeout(900)
                    fields_before = self.form.extract_fields()
                    if fields_before:
                        print(
                            f"      [HYDRATION] form geç render oldu; "
                            f"{len(fields_before)} kontrol bulundu"
                        )
                        obs.event(
                            "form.late_hydration",
                            controls=len(fields_before), step=int(step),
                        )
                        break
            flow.substantive_before = [
                f for f in fields_before
                if f.kind != "hidden" and not re.search(r"cookie|newsletter|marketing", f.label or "", re.I)
            ]
            flow.qualified_form = bool(flow.substantive_before) and (obvious_form or flow.supervisor_says_form)
            if flow.qualified_form:
                flow.form_started = self._application_form_started = True

            fill_outcome = flow_fill.execute(flow)
            if fill_outcome.stops_step:
                continue
            coverage_outcome = flow_coverage.execute(flow)
            if coverage_outcome.stops_step:
                continue
            hard_outcome = flow_hard_gate.execute(flow)
            if hard_outcome.stops_step:
                continue

            # A clean live DOM is the authoritative permission for final
            # Submit. Provider outage/budget exhaustion must not strand a fully
            # completed form. AI may still choose only from observed ephemeral
            # actions, and ActionExecutor keeps its final-submit restriction.
            action_outcome = flow_action.execute(flow)
            if is_terminal(action_outcome):
                return action_outcome
            if action_outcome.stops_step:
                continue
            action = flow.action
            transition_outcome = flow_transition.execute(flow)
            if is_terminal(transition_outcome):
                return transition_outcome
            if transition_outcome.stops_step:
                continue

            submit_outcome = flow_submit.execute(flow)
            if is_terminal(submit_outcome):
                return submit_outcome
            if submit_outcome.stops_step:
                continue
            evidence = self.success_evidence(submitted=flow.submitted_once)
            if evidence.confirmed:
                return SubmissionResult(
                    "SUBMITTED",
                    "Başvuru gönderildi ve başarı ekranı doğrulandı.",
                    confirmation=evidence.confirmation,
                    metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
                )

        evidence = self._last_success_evidence
        return SubmissionResult(
            "UNCONFIRMED",
            f"{self.name} akışı adım sınırına ulaştı.",
            metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
        )

    @staticmethod
    def _action_label(locator) -> str:
        values: list[str] = []
        for getter in (
            lambda: locator.inner_text(timeout=1_000),
            lambda: locator.get_attribute("aria-label"),
            lambda: locator.get_attribute("value"),
        ):
            try:
                value = getter()
            except Exception:
                value = None
            if value and str(value) not in values:
                values.append(str(value))
        return " ".join(values)
