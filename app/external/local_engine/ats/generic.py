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
        """Find a landing Apply CTA while refusing header/legal/navigation links.

        The inherited generic finder was intentionally permissive.  On corporate
        career pages with mega-menus that can target a header/nav control or a
        visually nearby legal link.  This one-pass scorer only returns a real
        visible application CTA outside navigation/footer chrome.
        """
        for scope in [self.page, *[f for f in self.page.frames if f is not self.page.main_frame]]:
            try:
                meta = scope.evaluate(
                    r"""
                    () => {
                      document.querySelectorAll('[data-eaa-starter-v68]')
                        .forEach(el=>el.removeAttribute('data-eaa-starter-v68'));
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const st=getComputedStyle(el), r=el.getBoundingClientRect();
                        return st.display!=='none' && st.visibility!=='hidden'
                          && Number(st.opacity||1)>0 && r.width>45 && r.height>22
                          && !el.disabled && el.getAttribute('aria-disabled')!=='true';
                      };
                      const exact=/^(?:apply(?: now)?|apply for (?:this |the )?(?:job|position|role)|apply to this job|start application|apply manually|apply as guest|jetzt bewerben|bewerben|solliciteren|solliciteer(?: direct)?|postuler|candidati|candidatar|aplikuj|ansök|ansok|søk|sok)$/i;
                      const broad=/(?:^|\b)(apply|application|bewerben|sollicit|postuler|candidat|aplikuj)(?:\b|$)/i;
                      const bad=/(privacy|terms|legal|cookie|policy|job alert|share|indeed|linkedin|facebook|twitter|instagram|sign in|log in|login|contact us|learn more)/i;
                      const nodes=[...document.querySelectorAll('button,a[href],[role="button"],[onclick],input[type="button"],input[type="submit"]')].filter(visible);
                      let best=null,bestScore=-1,bestText='';
                      for(const el of nodes){
                        const text=clean(el.innerText||el.value||el.getAttribute('aria-label')||el.getAttribute('title'));
                        if(!text || bad.test(text)) continue;
                        if(!exact.test(text) && !broad.test(text)) continue;
                        const href=clean(el.getAttribute('href')||'');
                        // Login may be the legitimate destination of an explicit
                        // Apply CTA. Judge auth links by their own action text.
                        if(/privacy|terms|legal|cookie|policy|linkedin|facebook|twitter|instagram/i.test(href)) continue;
                        let score=exact.test(text)?220:120;
                        if(el.closest('nav,header,footer,[role="navigation"],[class*="menu" i],[class*="nav" i]')) score-=180;
                        if(el.closest('main,[role="main"],[class*="job" i],[class*="career" i],[class*="vacan" i]')) score+=28;
                        if(/apply|application|career|job/i.test(href)) score+=20;
                        const r=el.getBoundingClientRect();
                        if(r.width>120) score+=8;
                        if(r.top>40 && r.top<innerHeight*1.4) score+=5;
                        if(score>bestScore){best=el;bestScore=score;bestText=text;}
                      }
                      if(!best || bestScore<80) return {found:false};
                      best.setAttribute('data-eaa-starter-v68','1');
                      return {found:true,text:bestText,score:bestScore};
                    }
                    """
                ) or {}
                if not meta.get("found"):
                    continue
                loc = scope.locator('[data-eaa-starter-v68="1"]').first
                if loc.count() and loc.is_visible() and loc.is_enabled():
                    return loc
            except Exception:
                continue
        return None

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
        """Cheap structural probe immediately after the landing Apply click.

        V65: inspect the top document AND child frames. The old probe only used
        document.querySelectorAll() in the main page, so an iframe-hosted form
        could be visibly ready while we logged fields=0 and unnecessarily called
        network Page Supervisor before touching deterministic fields.
        """
        script = r"""
            () => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect(), st = getComputedStyle(el);
                return r.width > 0 && r.height > 0
                  && st.display !== 'none' && st.visibility !== 'hidden';
              };
              const controls = [...document.querySelectorAll(
                'input:not([type=hidden]):not([type=submit]):not([type=button]), textarea, select, [role=combobox], [role=radiogroup], [role=radio], [role=checkbox]'
              )].filter(visible);
              const semantic = el => [
                el.name, el.id, el.type, el.autocomplete, el.placeholder,
                el.getAttribute('aria-label'), el.getAttribute('data-testid'),
                el.getAttribute('data-qa'), el.getAttribute('data-field'),
                el.getAttribute('data-automation-id')
              ].filter(Boolean).join(' ').toLowerCase();
              const strongRx = /first.?name|last.?name|given.?name|family.?name|e.?mail|phone|mobile|resume|curriculum|(?:^|\s)cv(?:\s|$)|cover.?letter|linkedin/;
              const appRx = /first.?name|last.?name|given.?name|family.?name|e.?mail|phone|mobile|city|postal|zip|address|resume|curriculum|(?:^|\s)cv(?:\s|$)|cover.?letter|linkedin|nationality|country|sponsor|authorization|authorisation|salary|current.?company/;
              const passwords = controls.filter(el => String(el.type || '').toLowerCase() === 'password').length;
              const files = controls.filter(el => String(el.type || '').toLowerCase() === 'file').length;
              const markers = controls.filter(el => appRx.test(semantic(el))).length;
              const strongMarkers = controls.filter(el => strongRx.test(semantic(el))).length;
              const body = String(document.body?.innerText || '').slice(0, 9000).toLowerCase();
              const accountWords = /\b(sign in|log in|login|create account|register account|account password|forgot password)\b/.test(body);
              const transitionRx = /^(?:next(?:\s+step)?|continue|save\s*(?:and|&)\s*(?:continue|next)|proceed|review(?:\s+application)?|submit(?:\s+(?:application|answers?|responses?))?|submit\s+(?:my|your|this)\s+application|send(?:\s+(?:my|your|this))?\s+application|finish|confirm\s+and\s+submit|complete(?:\s+(?:application|profile))?|complete\s+and\s+submit|finali[sz]e\s+application|done)$/i;
              const transitionActions = [...document.querySelectorAll(
                'button, input[type=submit], input[type=button], [role=button], a'
              )].filter(visible).filter(el => {
                if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                const text = [el.innerText, el.value, el.getAttribute('aria-label'), el.getAttribute('title')]
                  .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
                return transitionRx.test(text);
              }).length;
              return {
                field_count: controls.length,
                password_count: passwords,
                file_count: files,
                application_markers: markers,
                strong_application_markers: strongMarkers,
                transition_actions: transitionActions,
                account_gate: passwords > 0 && accountWords,
              };
            }
        """
        best = {
            "field_count": 0,
            "password_count": 0,
            "file_count": 0,
            "application_markers": 0,
            "strong_application_markers": 0,
            "transition_actions": 0,
            "account_gate": False,
        }
        best_score = -1
        scopes = [self.page, *[f for f in self.page.frames if f is not self.page.main_frame]]
        for scope in scopes:
            try:
                value = scope.evaluate(script) or {}
                candidate = {
                    "field_count": int(value.get("field_count") or 0),
                    "password_count": int(value.get("password_count") or 0),
                    "file_count": int(value.get("file_count") or 0),
                    "application_markers": int(value.get("application_markers") or 0),
                    "strong_application_markers": int(value.get("strong_application_markers") or 0),
                    "transition_actions": int(value.get("transition_actions") or 0),
                    "account_gate": bool(value.get("account_gate")),
                }
                score = (
                    candidate["field_count"]
                    + candidate["application_markers"] * 5
                    + candidate["strong_application_markers"] * 8
                    + candidate["file_count"] * 4
                    + candidate["password_count"] * 2
                    + candidate["transition_actions"] * 3
                )
                if score > best_score:
                    best = candidate
                    best_score = score
            except Exception:
                continue
        return best

    def _host_is_smartrecruiters(self) -> bool:
        try:
            return "smartrecruiters.com" in urlsplit(str(self.page.url or "")).netloc.casefold()
        except Exception:
            return "smartrecruiters.com" in str(self.page.url or "").casefold()

    def _mixed_application_surface_present(self) -> bool:
        """Detect combined registration + application pages without AI.

        SuccessFactors and similar ATSs put password/account controls above the
        actual applicant form.  A password alone must not hand ownership of the
        whole page to AccountFlow when resume, address, salary or application
        questions are already visible on the same surface.
        """
        script = r"""
            () => {
              const visible=el=>{
                if(!el) return false;
                const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                return r.width>0&&r.height>0&&s.display!=='none'
                  &&s.visibility!=='hidden'&&Number(s.opacity||1)>0;
              };
              const excluded=el=>Boolean(el.closest?.(
                'footer,[role="contentinfo"],[class*="newsletter" i],'
                +'[class*="subscribe" i]'
              ));
              const controls=[...document.querySelectorAll(
                'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),'
                +'textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
              )].filter(el=>visible(el)&&!excluded(el));
              const app=controls.filter(el=>String(el.type||'').toLowerCase()!=='password');
              const semantic=el=>[
                el.name,el.id,el.type,el.autocomplete,el.placeholder,
                el.getAttribute?.('aria-label'),el.getAttribute?.('data-automation-id'),
                el.closest?.('label,fieldset,[role="group"],[class*="field" i],[class*="question" i],div')?.innerText
              ].filter(Boolean).join(' ').replace(/\s+/g,' ').toLowerCase().slice(0,700);
              const strong=/(resume|curriculum|\bcv\b|cover letter|address|city|country|postal|zip|salary|compensation|source|how did you|experience|education|degree|university|school|sponsor|work authorization|work authorisation)/i;
              const primary=/(resume|curriculum|\bcv\b|cover letter|salary|compensation|source|how did you|experience|education|degree|university|school|sponsor|work authorization|work authorisation)/i;
              const markerCount=app.filter(el=>strong.test(semantic(el))).length;
              const primaryCount=app.filter(el=>primary.test(semantic(el))).length;
              const files=app.filter(el=>String(el.type||'').toLowerCase()==='file').length;
              return app.length>=4 && (files>=1 || (primaryCount>=1 && markerCount>=2));
            }
        """
        scopes = [self.page, *[f for f in self.page.frames if f is not self.page.main_frame]]
        for scope in scopes:
            try:
                if bool(scope.evaluate(script)):
                    return True
            except Exception:
                continue
        return False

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
        max_steps = int(self.config.get("runtime", "max_steps_per_application", 30))
        resume_button_probe_done = False
        submitted_once = getattr(self, "_submission_attempted", False)
        form_started = getattr(self, "_application_form_started", False)
        initial_url = str(getattr(self.page, "url", "") or "")
        safe_non_policy_url = "" if self._is_policy_document_url(initial_url) else initial_url
        for step in range(1, max_steps + 1):
            self.check_cancelled()
            self._wait_application_surface()
            self._close_child_policy_tabs()
            current_url = str(getattr(self.page, "url", "") or "")
            if self._is_policy_document_url(current_url):
                if self._recover_from_policy_navigation(safe_non_policy_url):
                    continue
                raise ManualCheckpoint(
                    "Başvuru akışı bağımsız privacy/terms sayfasına saptı; güvenli form yüzeyi geri yüklenemedi.",
                    code="policy_navigation_trap",
                    recoverable=True,
                )
            if current_url:
                safe_non_policy_url = current_url

            # V81 SECURITY INTERRUPT. A post-Submit CAPTCHA often overlays the
            # original form, so field_count can still make the page look like a
            # healthy application. Check before *every* step, not only on
            # actionless landing pages.
            self.check_security(defer_if_form_unfinished=True)
            if self._open_document_method():
                continue

            # Critical-path landing fast path: if a normal Apply/Start CTA is
            # already visible, click it BEFORE cookie-wide crawling and BEFORE
            # any network AI supervisor call.  This is the common case and
            # should happen almost immediately after "[LOCAL NOW]".
            starter_preclicked = False
            # MANUEL SEKME MODU: kullanıcı formu zaten açıp hazırlamış.
            # Yeniden "Apply" aramak hem gereksiz hem riskli — sticky
            # header'daki bir Apply formu sıfırlayabiliyor veya başka sayfaya
            # götürüyor. Form yapısal olarak açıksa doğrudan doldurmaya geç.
            if step == 1 and getattr(self, "assume_form_open", False):
                if self.application_form_already_open():
                    print("      -> form zaten açık; Apply araması atlanıyor")
                    starter_preclicked = True
                else:
                    print("      -> form açık değil; normal Apply akışı")

            if step == 1 and not starter_preclicked:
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
                            self._recover_from_policy_navigation(starter_before_url or safe_non_policy_url)
                            starter_preclicked = False
                            print("      ! starter click reached legal/privacy document; rejected")
                        else:
                            starter_preclicked = True
                            safe_non_policy_url = str(getattr(self.page, "url", "") or safe_non_policy_url)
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
            fast_probe = self._fast_post_starter_probe()

            # React forms can hide the starter before their fields hydrate.
            # Give the DOM a short local window before paying for network AI.
            if starter_preclicked and fast_probe["field_count"] == 0:
                # SmartRecruiters often hydrates the form well after the Apply
                # shell appears.  A raw locator probe prevents us from launching
                # Page Supervisor while real controls are still arriving.
                probe_deadline = time.monotonic() + (
                    6.0 if self._host_is_smartrecruiters() else 0.9
                )
                while time.monotonic() < probe_deadline:
                    self.check_cancelled()
                    self.page.wait_for_timeout(90)
                    fast_probe = self._fast_post_starter_probe()
                    if fast_probe["field_count"]:
                        break
                    raw_count = self._raw_form_control_count()
                    if raw_count and self._host_is_smartrecruiters():
                        # Keep waiting for extract_fields/form semantics to catch
                        # up, but don't pay for a network AI classification.
                        fast_probe["field_count"] = raw_count
                        fast_probe["application_markers"] = max(
                            int(fast_probe.get("application_markers") or 0), 1
                        )
                        break

            fast_field_count = int(fast_probe["field_count"])
            strong_markers = int(fast_probe.get("strong_application_markers") or 0)
            mixed_surface_probe = self._mixed_application_surface_present()
            obvious_form = (
                (not fast_probe["account_gate"] or mixed_surface_probe)
                and fast_field_count >= 2
                and (
                    strong_markers >= 1
                    or int(fast_probe.get("file_count") or 0) >= 1
                    or (
                        step > 1
                        and int(fast_probe.get("application_markers") or 0) >= 2
                    )
                    or (
                        # A later application step can contain only custom
                        # questions (Micro1 is a common example), so it has no
                        # name/e-mail/resume semantic markers. Multiple live
                        # controls plus a real Next/Submit action is sufficient
                        # local structural proof; do not spend a Page Supervisor
                        # request merely to rediscover the form.
                        step > 1
                        and fast_field_count >= 3
                        and int(fast_probe.get("transition_actions") or 0) >= 1
                    )
                )
            )
            if starter_preclicked and not obvious_form:
                print(
                    "[STARTER-VERIFY] click did not reveal a qualified application form; "
                    f"fields={fast_field_count} strong_markers={strong_markers} "
                    f"markers={fast_probe.get('application_markers', 0)}. Form engine withheld."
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
            if starter_preclicked:
                print(
                    f"[PERF] post-starter structural probe: "
                    f"{int((time.perf_counter()-_probe_t0)*1000)}ms "
                    f"fields={fast_field_count} app_markers={fast_probe['application_markers']} strong_markers={strong_markers} "
                    f"transitions={fast_probe.get('transition_actions', 0)} "
                    f"passwords={fast_probe['password_count']} "
                    f"account_gate={fast_probe['account_gate']} deterministic_form={obvious_form}"
                )

            # CONFIRMATION HOT PATH:
            # A successful submit often lands on a tiny actionless page.  Do not
            # call Page Supervisor or search for another Apply/Next button first:
            # verify the confirmation deterministically and return immediately.
            # This prevents real success pages (e.g. Applitrak submit.cgi) from
            # being misclassified as action_not_found/manual_required.
            if submitted_once and not obvious_form:
                early_success = self.success_evidence(submitted=submitted_once)
                if early_success.confirmed:
                    print(
                        "[SUBMIT-VERIFY] EARLY SUCCESS — "
                        f"score={early_success.score} reasons={early_success.reasons}"
                    )
                    return SubmissionResult(
                        "SUBMITTED",
                        "Başarı ekranı aksiyon aramadan önce doğrulandı.",
                        confirmation=early_success.confirmation,
                        metadata={
                            "success_score": early_success.score,
                            "success_reasons": early_success.reasons,
                            "verification_stage": "pre_supervisor",
                        },
                    )

            if obvious_form:
                # The successful starter click itself is evidence that a landing
                # overlay did not block us.  Defer heavyweight cookie/security
                # scans until deterministic form processing actually reports a
                # problem.  Field/submit validation still catches real blockers.
                supervisor = {
                    "page_type": "application_form",
                    "next_action": "run_form",
                    "target_text": "",
                    "confidence": 1.0,
                    "deterministic": True,
                }
                if starter_preclicked:
                    print(
                        "[PERF] form visible -> AI supervisor BYPASSED; "
                        "deterministic fill starts immediately"
                    )
            else:
                _precheck_t0 = time.perf_counter()
                self._handle_cookie_banner_once()
                self.check_security(defer_if_form_unfinished=True)
                precheck_ms = int((time.perf_counter()-_precheck_t0)*1000)
                if precheck_ms >= 250:
                    print(f"[PERF] landing cookie/security precheck: {precheck_ms}ms")
                supervisor = self.supervisor_state()
            page_type = str(supervisor.get("page_type") or "").casefold()
            self.stage = page_type or self.stage
            next_action = str(supervisor.get("next_action") or "").casefold()

            # AI sometimes correctly identifies a localized CTA that is not in
            # our built-in language table (e.g. German "Anwenden").  Previously
            # that target was logged and ignored.  Bind the visible target text
            # back to an allowlisted clickable in one DOM pass and execute it.
            if (
                step == 1
                and not starter_preclicked
                and page_type == "landing"
                and next_action == "click_apply"
                and str(supervisor.get("target_text") or "").strip()
            ):
                ai_target = self.find_supervisor_target_fast(str(supervisor.get("target_text") or ""))
                if ai_target is not None and not self._starter_is_inside_active_form(ai_target):
                    ai_label = self._action_label(ai_target)
                    ai_t0 = time.perf_counter()
                    try:
                        self.click_application_starter_fast(
                            ai_target, f"{self.name} supervisor application starter"
                        )
                        starter_preclicked = True
                        print(
                            f"      -> AI target FAST: {ai_label or supervisor.get('target_text') or 'Apply'} "
                            f"({int((time.perf_counter()-ai_t0)*1000)}ms)"
                        )
                        fast_field_count = self._fast_visible_application_field_count()
                        if fast_field_count >= 1:
                            page_type = "application_form"
                            next_action = "run_form"
                    except Exception as exc:
                        print(f"      ! AI target click fallback: {type(exc).__name__}: {exc}")
            if page_type == "security_manual" or next_action == "manual_security":
                # Page text such as VERIFY is not CAPTCHA proof.  Vendors keep
                # it mounted after a successful token, so let the deterministic
                # widget/token checker decide. It raises for a live challenge
                # and returns for a solved or safely deferred inline challenge.
                self.check_security(defer_if_form_unfinished=True)
                page_type = "application_form"
                next_action = "run_form"
                supervisor["security_hint_overridden"] = True
                print(
                    "      [SECURITY-PROOF] AI security hint rejected; "
                    "live widget/token state permits form processing"
                )
            if submitted_once and (page_type == "submitted" or next_action == "submitted"):
                # AI classification is a hint, never submission proof.  Require
                # the deterministic success detector to confirm the live page.
                evidence = self.success_evidence(submitted=submitted_once)
                if evidence.confirmed:
                    return SubmissionResult(
                        "SUBMITTED",
                        "Başarı ekranı doğrulandı.",
                        confirmation=evidence.confirmation,
                        metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
                    )
                print("[SUBMIT-VERIFY] AI submitted hint ignored; success evidence yok.")

            print(f"    {self.name} adım {step}: {self.page.url}")
            # Adapter hook: a step may open on a screen only that ATS knows how
            # to get past (Workday's three-door apply screen, for one).
            try:
                self.before_step()
            except Exception as _obs_exc:  # noqa: BLE001 - never block a step
                obs.swallowed(_obs_exc, "before_step")
            supervisor_form_ready = page_type in {
                "application_form", "multistep_form", "validation_error"
            } or next_action in {"run_form", "fix_validation"}
            if supervisor_form_ready:
                self.stage = "application_form"
                print(f"      -> AI supervisor: {page_type or next_action}; form işleniyor")

            # Landing-page CTA must win over below-fold/pre-rendered form
            # controls.  Sites such as Teamtailor-style career pages can keep
            # application questions in the DOM even before the prominent
            # "Apply here" button is activated.  On the first deterministic
            # step, enter/reveal the application deliberately before scanning
            # those fields.
            if step == 1 and not supervisor_form_ready and not starter_preclicked:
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

            # Account/login handling belongs after the landing Apply/Start action.
            # Career landing pages often expose harmless Sign in/Create account
            # links in headers/footers; treating them as mandatory auth before the
            # real application opens caused false account_gate_unknown skips.
            account_state = page_type in {"account_login", "google_oauth"} or next_action in {
                "handle_account", "google_oauth", "login"
            }
            mixed_application_surface = (
                mixed_surface_probe or self._mixed_application_surface_present()
            )
            should_probe_account = account_state and not mixed_application_surface
            if mixed_application_surface and account_state:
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
                account_state or int(fast_probe.get("password_count") or 0) > 0
            ) and not mixed_application_surface
            if should_structural_account_probe:
                _account_probe_t0 = time.perf_counter()
                try:
                    structural_account_gate = self.account_flow._looks_like_account_gate()
                except Exception:
                    structural_account_gate = False
                _account_probe_ms = int((time.perf_counter() - _account_probe_t0) * 1000)
                if _account_probe_ms >= 400:
                    print(f"[PERF] structural account probe: {_account_probe_ms}ms")
            if structural_account_gate:
                should_probe_account = True
            elif not should_probe_account and not supervisor_form_ready:
                should_probe_account = False
            if should_probe_account and self.account_flow.handle_if_needed(self.click_and_wait):
                self.stage = "account_gate"
                print("      -> account/login gate handled")
                self.mark_progress()
                continue

            # A chat/search field does not turn an advert into an application.
            # Navigate landing/route pages before invoking any field writer,
            # upload probe, coverage audit or submission gate. Apply can lead
            # through several sites, so this applies on every step, not just 1.
            if not obvious_form and not supervisor_form_ready and not form_started:
                starter = self.find_application_starter()
                if starter is not None and not self._starter_is_inside_active_form(starter):
                    label = self._action_label(starter)
                    obs.event("form.entry_transition", step=step, label=label,
                              url=str(self.page.url))
                    print(f"      [ENTRY] başvuru formuna geçiliyor: {label}")
                    self.click_application_starter_fast(starter, f"{self.name} entry {step}")
                    continue
                raise ManualCheckpoint(
                    "Başvuru formu henüz açılmadı; güvenilir giriş aksiyonu bulunamadı.",
                    code="application_entry_not_found",
                )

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
            if native_resume_ready and not resume_button_probe_done:
                resume_button_probe_done = True
                print("[PERF] proactive resume-widget probe skipped: native resume field already extracted")

            # Custom lazy uploaders can coexist with visible text fields. V69
            # keeps the fallback probe bounded and only runs it when no native
            # resume field was discovered.
            if not resume_button_probe_done:
                resume_button_probe_done = True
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
                    after_starter=bool(starter_preclicked),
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
            substantive_before = [
                f for f in fields_before
                if f.kind != "hidden" and not re.search(r"cookie|newsletter|marketing", f.label or "", re.I)
            ]
            qualified_form = bool(substantive_before) and (obvious_form or supervisor_form_ready)
            if qualified_form:
                form_started = self._application_form_started = True

            _fill_t0 = time.perf_counter()
            filled = self.form.fill_visible_form(initial_fields=fields_before)
            fill_ms = int((time.perf_counter()-_fill_t0)*1000)
            if fill_ms >= 250 or starter_preclicked:
                print(f"[PERF] ordered field fill: {fill_ms}ms filled={filled}")

            # V92: fill_visible_form() is the sole ordered writer.  The former
            # broad deterministic preflight repeated six independent rescue
            # scans after that pass.  Besides being slow, it could rediscover a
            # neighbouring/footer control and overwrite an already verified
            # operation (for example Phone -> Address Line 2 or a stepper).
            # Validation below is intentionally read-only; a bounded recovery
            # pass is started only when the live coverage gate proves a gap.

            privacy_dialog = self.form.accept_privacy_dialog()
            if privacy_dialog:
                print(f"      ✓ privacy/data-processing dialog accepted: {privacy_dialog}")
                self.mark_progress()
            cover_text = self.form.fill_cover_letter_textareas()
            self.clear_marketing()
            future_opt_ins = self.form.accept_future_opportunity_opt_ins()
            if future_opt_ins:
                print(f"      ✓ future-role/talent-pool consent accepted: {future_opt_ins}")
            consent_count = self.form.accept_required_consents()
            if consent_count:
                print(f"      ✓ required consent accepted: {consent_count}")
            if filled or privacy_dialog or cover_text or future_opt_ins or consent_count:
                self.mark_progress()

            # Legacy ATS history editors require a local Save/Add action before
            # the page-level Next arrow becomes usable. Handle that transition
            # and rescan on the next deterministic step.
            if self.form.handle_structured_history():
                print("      -> structured work/education history advanced")
                self.mark_progress()
                continue

            # V92 SINGLE LIVE FORM MAP. Deterministic/profile-backed fields are
            # already handled. Spend one page-level AI analysis only when the
            # live coverage ledger still contains a real unanswered question.
            # This keeps AI authority for unknown widgets while eliminating the
            # old pre_transition -> validation_repair -> final_preflight storm.
            coverage_issues = self.form.application_coverage_issues()
            if coverage_issues:
                print(
                    "      [FORM-COVERAGE] AI analysis required for: "
                    + ", ".join(coverage_issues[:8])
                )
                preflight = self.ai_preflight_state("coverage_repair")
            else:
                preflight = {
                    "ready": True,
                    "skipped": True,
                    "coverage_clean": True,
                    "repairs": 0,
                    "confidence": 1.0,
                }
                print("      [FORM-COVERAGE] clean; duplicate page-level AI audit skipped")
            if preflight.get("manual_security"):
                raise ManualCheckpoint(
                    str(preflight.get("reason") or "AI preflight security checkpoint"),
                    code="security_checkpoint", recoverable=False,
                )
            if int(preflight.get("repairs") or 0):
                print(
                    f"      [AI-AUTOPILOT] coverage repaired={preflight.get('repairs')} "
                    f"ready={preflight.get('ready')}"
                )
                self.mark_progress()
                self.page.wait_for_timeout(80)

            # Legal state may be committed by a modal button rather than the
            # visible checkbox itself. Close/verify it before the final map.
            privacy_repaired = self.form.accept_privacy_dialog()
            repaired_legal = self.form.accept_required_consents()
            if privacy_repaired or repaired_legal:
                print(
                    "      ✓ legal state repaired after coverage analysis: "
                    f"dialog={privacy_repaired} consent={repaired_legal}"
                )
                self.mark_progress()
                self.page.wait_for_timeout(80)

            required = self.form.required_unanswered()
            coverage_issues = self.form.application_coverage_issues()
            if required or coverage_issues:
                labels = [field.label for field in required]
                labels.extend(coverage_issues)
                labels = list(dict.fromkeys(x for x in labels if x))
                raise ManualCheckpoint(
                    "Next/Submit bloke edildi; cevaplanmamış başvuru alanları: "
                    + ", ".join(labels[:10]),
                    code="application_questions_remaining",
                )

            # The single coverage audit is also the final audit for this exact
            # DOM state. Never ask a second provider to re-analyse identical
            # inputs immediately before the transition.
            final_audit = dict(preflight)
            final_audit["reused_coverage_map"] = True
            # FINAL CONSENT GATE. Some ATS frameworks create or reveal their
            # mandatory privacy acknowledgement only at the bottom of the form,
            # after other fields/audits have completed. Sweep once more directly
            # before finding Submit so a custom hidden-input/span checkbox cannot
            # strand an otherwise complete application.
            final_privacy = self.form.accept_privacy_dialog()
            final_consents = self.form.accept_required_consents()
            if final_privacy:
                print(f"      ✓ final privacy dialog accepted: {final_privacy}")
                self.mark_progress()
            if final_consents:
                print(f"      ✓ final required consent accepted: {final_consents}")
                self.mark_progress()
                # Do NOT immediately trust a second full extractor snapshot
                # after a checkbox click. React/Vue wrappers can be stale for a
                # render tick. The extractor-independent HARD DOM gate below is
                # the authoritative final state check.
                self.page.wait_for_timeout(80)

            # HARD FINAL DOM GATE. This is intentionally independent from
            # extract_fields()/AI semantics: no final action discovery or click
            # is allowed while the rendered page still contains required blanks
            # or visible required-validation errors.
            hard_issues = self.form.hard_required_dom_issues()
            hard_issues.extend(self.form.application_coverage_issues())
            hard_issues = list(dict.fromkeys(x for x in hard_issues if x))
            if hard_issues:
                print(
                    "      [HARD-GATE] required DOM issues before submit: "
                    + ", ".join(hard_issues[:8])
                )

                # One bounded recovery pass: deterministic ordered fill first,
                # then AI audit only because a real blocker exists.
                try:
                    recovered = self.form.fill_visible_form(max_fields=48)
                    if recovered:
                        self.mark_progress()
                except ManualCheckpoint:
                    raise
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "run")

                self.clear_marketing()
                self.form.accept_future_opportunity_opt_ins()
                self.form.accept_privacy_dialog()
                self.form.accept_required_consents()

                if preflight.get("skipped"):
                    hard_audit = self.ai_preflight_state("hard_required_gate")
                else:
                    hard_audit = dict(preflight)
                    hard_audit["reused_coverage_map"] = True
                    print("      [AI-AUTOPILOT] hard gate reused coverage analysis")
                if int(hard_audit.get("repairs") or 0):
                    self.mark_progress()

                hard_issues = self.form.hard_required_dom_issues()
                hard_issues.extend(self.form.application_coverage_issues())
                hard_issues = list(dict.fromkeys(x for x in hard_issues if x))
                if hard_issues:
                    raise ManualCheckpoint(
                        "Final Submit bloke edildi; doldurulmamış/zorunlu alanlar: "
                        + ", ".join(hard_issues[:10]),
                        code="hard_required_fields_remaining",
                    )

            # A clean live DOM is the authoritative permission for final
            # Submit. Provider outage/budget exhaustion must not strand a fully
            # completed form. AI may still choose only from observed ephemeral
            # actions, and ActionExecutor keeps its final-submit restriction.
            concrete_ai_blocker = bool(
                str(final_audit.get("status") or "").casefold() == "fix"
                and (final_audit.get("blockers") or final_audit.get("failed_repairs"))
            )
            ai_final_gate = form_started and not concrete_ai_blocker

            self.check_cancelled()
            action_t0 = time.perf_counter()
            action = self._fast_post_form_action()
            fast_action_ms = int((time.perf_counter() - action_t0) * 1000)
            if action is not None:
                print(f"[PERF] post-form action FAST: {fast_action_ms}ms target={self._action_label(action)}")
            else:
                action = self.find_action()
                action_ms = int((time.perf_counter() - action_t0) * 1000)
                if action_ms >= 250:
                    print(f"[PERF] action find fallback: {action_ms}ms")
            if action is not None and is_non_application(self._action_label(action)):
                action = None
            if action is None:
                if self.success_evidence(submitted=submitted_once).confirmed:
                    return SubmissionResult("SUBMITTED", "Başarı ekranı doğrulandı.")

                # AI gets real click authority here, but only over CURRENT
                # observed ephemeral DOM actions. Final Submit is gated by the
                # clean pre-flight above; security/account targets stay blocked
                # inside ActionExecutor regardless of model output.
                ai_submit_before = self._snapshot() if ai_final_gate else None
                ai_click = self.ai_click_state(
                    "transition", allow_final_submit=ai_final_gate
                )
                if ai_click.get("executed"):
                    print(
                        f"      [AI-CLICK] target={ai_click.get('target') or ai_click.get('action_id')} "
                        f"final={bool(ai_click.get('final_submit'))} "
                        f"progress={bool(ai_click.get('progressed'))}"
                    )
                    self.mark_progress()
                    if ai_click.get("final_submit") and ai_submit_before is not None:
                        submitted_once = self._submission_attempted = True
                        evidence = self.wait_for_submission_outcome(
                            ai_submit_before,
                            timeout_seconds=float(
                                self.config.get("runtime", "post_submit_confirmation_seconds", 24)
                            ),
                        )
                        if evidence.confirmed:
                            return SubmissionResult(
                                "SUBMITTED",
                                "AI kontrollü Submit sonrası başarı doğrulandı.",
                                confirmation=evidence.confirmation,
                                metadata={
                                    "success_score": evidence.score,
                                    "success_reasons": evidence.reasons,
                                    "ai_click": True,
                                },
                            )
                    # Non-final Next/Continue click: rescan the new step rather
                    # than running stale deterministic locators from pre-click.
                    continue

                # Only pay for another Page-Supervisor call when deterministic
                # action discovery actually failed.  This preserves AI recovery
                # while removing a network/observation pass from every healthy
                # form step.
                post_supervisor = self.supervisor_state()
                post_page_type = str(post_supervisor.get("page_type") or "").casefold()
                post_next_action = str(post_supervisor.get("next_action") or "").casefold()
                # The page supervisor can discover a CAPTCHA only after Submit
                # or after a lazy challenge iframe mounts.  This result owns the
                # current tab: never downgrade it to action_not_found, because
                # that path re-observes/retries while the human is solving it.
                if post_page_type == "security_manual" or post_next_action == "manual_security":
                    # Stale challenge copy is still only a hint. A genuine
                    # post-submit challenge is raised here; a solved token must
                    # not trap the application in a manual-confirmation loop.
                    self.check_security()
                    print(
                        "[SECURITY-PROOF] post-submit AI security hint ignored; "
                        "deterministic challenge state is clear"
                    )
                if post_page_type == "submitted":
                    evidence = self.success_evidence(submitted=submitted_once)
                    if evidence.confirmed:
                        return SubmissionResult(
                            "SUBMITTED",
                            "Başarı ekranı doğrulandı.",
                            confirmation=evidence.confirmation,
                            metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
                        )
                    print("[SUBMIT-VERIFY] post-supervisor submitted hint ignored; success evidence yok.")
                target_text = str(post_supervisor.get("target_text") or "").strip()
                if post_next_action in {"click_continue", "click_apply"} and target_text:
                    action = self.find_supervisor_target_fast(target_text)
                if action is None:
                    raise ManualCheckpoint(
                        "Güvenilir Apply/Continue/Next/Submit butonu bulunamadı.",
                        code="action_not_found",
                    )

            label = self._action_label(action)
            # One vocabulary, so a Portuguese "Seguinte" counts as a
            # transition here too instead of being read as an implicit submit.
            explicit_transition = is_next(label)
            implicit_submit = False
            try:
                implicit_submit = bool(
                    str(action.get_attribute("type") or "").casefold() == "submit"
                    and action.evaluate("el => Boolean(el.closest('form'))")
                    and not explicit_transition
                )
            except Exception:
                implicit_submit = False
            hard_submit = implicit_submit or bool(re.search(
                r"\bsubmit\b|submit (?:my|your|this) application|"
                r"send (?:my|your|this)? ?application|finish|"
                r"confirm and submit|complete and submit|complete application|"
                r"finali[sz]e application|^complete$|^done$|"
                r"^send$|^send now$|^submit now$|"
                r"^gönder$|^gonder$|başvuruyu gönder|basvuruyu gonder|"
                r"başvuruyu tamamla|^tamamla$|"
                r"bewerbung (?:absenden|einreichen|senden|abschicken)|^absenden$|^einreichen$|^senden$|^abschicken$|"
                r"invia candidatura|envoyer .*candidature|sollicitatie (?:versturen|verzenden)|"
                r"enviar (?:solicitud|candidatura)|wyslij aplikacje|wyślij aplikację",
                label, re.I,
            ))
            apply_like = bool(re.search(
                r"apply now|^apply$|apply manually|apply as guest|"
                r"jetzt bewerben|online bewerben|^bewerben$|hier bewerben|direkt bewerben|"
                r"bewerbung starten|zur bewerbung|zum bewerbungsformular|"
                r"candidati|postuler|solliciteren|solliciteer|solicitar|postularme|"
                r"candidatar|aplikuj|ansok|ansök|sok|søk|sog|søg",
                label, re.I,
            ))
            # AN "APPLY" IS THE FINAL ACTION ONLY IF THIS PAGE HELD THE
            # APPLICATION.
            #
            # Infoniqa's applyBy.do is a chooser of ROUTES, not a form: "Apply
            # with online application form / Prefill online application form
            # with CV / Apply with WhatsApp", and in its own words "you can
            # upload your personal documents after you've filled..." Its only
            # controls are a CV upload and the page's language selector, so
            # `substantive_before` was non-empty, the bare "Apply" was read as
            # a submit, and the engine spent 24s verifying a submission that
            # had not happened -- while the real form, two pages of it, was
            # already on screen behind the wait.
            #
            # A document is not an answer and neither is the page's own
            # language selector. An explicit Submit (`hard_submit`) is
            # untouched: a page that says it sends the application still does.
            answer_bearing_before = [
                field for field in substantive_before
                if field.kind != "file" and not self._is_page_language_selector(field)
            ]
            submit_like = form_started and (
                hard_submit or (apply_like and qualified_form and bool(answer_bearing_before))
            )
            if hard_submit and not form_started:
                raise ManualCheckpoint(
                    "Başvuru formu işlenmeden final gönderim yapılamaz.",
                    code="submit_before_application_form",
                )
            if apply_like and not hard_submit and not answer_bearing_before:
                print(
                    f"      [PRE-FORM] '{label[:40]}' bir gönderim değil; bu sayfa "
                    "yalnızca belge/rota sunuyor, forma geçiliyor"
                )
                obs.event(
                    "form.pre_form_action",
                    label=str(label)[:120],
                    controls=len(substantive_before),
                    url=str(getattr(self.page, "url", ""))[:300],
                )
            if submit_like:
                last_dom_issues = self.form.hard_required_dom_issues()
                last_dom_issues.extend(self.form.application_coverage_issues())
                last_dom_issues = list(dict.fromkeys(x for x in last_dom_issues if x))
                if last_dom_issues:
                    # An already-finished application can still show required
                    # fields: confirmation pages carry newsletter and
                    # talent-pool forms of their own. Observed live - the page
                    # said "Thanks for applying" while this gate stopped the
                    # run over a marketing checkbox underneath it. Remaining
                    # fields are only a blocker while the application is
                    # unfinished, so ask the success detector first.
                    evidence = self.success_evidence(submitted=submitted_once)
                    if evidence.confirmed:
                        print(
                            "      [SUBMIT-GATE] başvuru zaten onaylanmış; "
                            "sayfadaki diğer formun zorunlu alanları yok sayıldı: "
                            + ", ".join(last_dom_issues[:4])
                        )
                        self._last_success_evidence = evidence
                        return SubmissionResult(
                            "SUBMITTED", "Başarı ekranı doğrulandı."
                        )
                    raise ManualCheckpoint(
                        "Submit güvenlik kapısı: sayfada hâlâ zorunlu alan var: "
                        + ", ".join(last_dom_issues[:10]),
                        code="hard_required_fields_remaining",
                    )
            auto_submit = bool(
                self.config.get(
                    "runtime",
                    "auto_submit_supported_sites" if self.name != "generic" else "auto_submit_unknown_sites",
                    self.name != "generic",
                )
            )
            if submit_like and not auto_submit:
                raise ManualCheckpoint(
                    "Final gönderim config nedeniyle manuel bırakıldı.",
                    code="final_submit_manual",
                )
            if submit_like and concrete_ai_blocker:
                raise ManualCheckpoint(
                    f"AI pre-flight somut bir blocker buldu: {final_audit.get('reason') or final_audit.get('blockers')}",
                    code="ai_preflight_blocked",
                )

            if submit_like:
                # Pre-step CAPTCHA checks are deliberately deferrable while the
                # application is being filled. At the final action boundary the
                # challenge becomes authoritative again and must be completed
                # by the user before any Submit click is attempted.
                self.check_security()
            submit_before = self._snapshot() if submit_like else None
            # WHAT THE EMPLOYER IS ABOUT TO RECEIVE.
            #
            # Everything after this click is either a new step or a sent
            # application, and neither can be re-examined afterwards. One
            # full-page shot of the finished form is the only record of what
            # was actually on screen at the moment it left -- and reading it
            # is how three wrong answers were found that the log reported as
            # ✓ (see "The log is not the page").
            self._capture_before_transition(label, step, final=submit_like)
            self.click_and_wait(action, f"{self.name} step {step}")
            if submit_like:
                submitted_once = self._submission_attempted = True
                obs.event("apply.submit_attempted", step=step, label=label)

            if submit_like and submit_before is not None:
                # Submit may reveal a reCAPTCHA/hCaptcha/Turnstile/slider puzzle
                # while leaving every original form field mounted. Stop before
                # validation scans or another loop can click Submit again.
                self.check_security()
                # V68 POST-SUBMIT VALIDATION INTERRUPT.  Server-rendered errors
                # are authoritative and frequently appear before any URL/state
                # transition. Detect them immediately (across top document and
                # frames), focus their target controls, and re-run ordered fill
                # instead of waiting for a long confirmation timeout or pressing
                # Submit again against the same invalid form.
                post_click_issues: list[str] = []
                # This loop exists to catch a server-rendered rejection, and
                # it breaks the moment one appears. When the submit actually
                # WORKED there is nothing to find, so it used to run all eight
                # turns - 1.4 s of sleeping plus eight security scans on every
                # successful application. A navigation or an emptied form is
                # proof the submit went through, so stop waiting for an error
                # that cannot arrive.
                before_url = str(getattr(submit_before, "url", "") or "")
                for _ in range(8):
                    self.page.wait_for_timeout(180)
                    self.check_security()
                    try:
                        post_click_issues = self.form.validation_required_issues_all_scopes()
                    except Exception:
                        post_click_issues = []
                    if post_click_issues:
                        break
                    try:
                        moved = before_url and str(self.page.url or "") != before_url
                        emptied = not self.form.extract_fields()
                    except Exception:  # noqa: BLE001 - keep waiting if unsure
                        moved = emptied = False
                    if moved or emptied:
                        break
                if not post_click_issues:
                    # One full hard-gate pass catches native invalid controls
                    # that do not render explicit text. Avoid doing this heavy
                    # scan eight times while a success page is still loading.
                    post_click_issues = self.form.hard_required_dom_issues()
                if post_click_issues:
                    print(
                        "      [VALIDATION-INTERRUPT] server rejected submit: "
                        + ", ".join(post_click_issues[:12])
                    )
                    try:
                        focused = self.form.activate_validation_targets()
                        if focused:
                            print(f"      [VALIDATION-INTERRUPT] focused/scrolled targets={focused}")
                            self.page.wait_for_timeout(120)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "run")
                    try:
                        repaired = self.form.fill_visible_form(max_fields=32)
                        if repaired:
                            print(f"      [VALIDATION-INTERRUPT] deterministic repaired={repaired}")
                            self.mark_progress()
                    except ManualCheckpoint:
                        raise
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "run")
                    remaining = self.form.hard_required_dom_issues()
                    if remaining:
                        raise ManualCheckpoint(
                            "Submit sonrası doğrulama hataları: "
                            + ", ".join(remaining[:12]),
                            code="hard_required_fields_remaining",
                        )
                    continue

                evidence = self.wait_for_submission_outcome(
                    submit_before,
                    timeout_seconds=float(
                        self.config.get("runtime", "post_submit_confirmation_seconds", 24)
                    ),
                )
                if evidence.confirmed:
                    return SubmissionResult(
                        "SUBMITTED",
                        "Başvuru gönderildi ve çoklu başarı sinyaliyle doğrulandı.",
                        confirmation=evidence.confirmation,
                        metadata={
                            "success_score": evidence.score,
                            "success_reasons": evidence.reasons,
                        },
                    )
                # A final-submit click that leads to a closed confirmation popup
                # or a convincing state transition should not leave the whole
                # job hanging forever.  Preserve lower confidence in metadata.
                if evidence.probable and "visible_error" not in evidence.reasons:
                    return SubmissionResult(
                        "UNCONFIRMED",
                        "Gönderim denendi; başarı kanıtı henüz yeterli değil.",
                        confirmation=evidence.confirmation,
                        metadata={
                            "success_score": evidence.score,
                            "success_reasons": evidence.reasons,
                            "confidence": "probable",
                        },
                    )
                # If the form rejected the submit, first repair mandatory
                # consent/terms checkboxes exposed by the validation state, then
                # loop so conditional fields can be processed in DOM order.
                repaired_consents = self.form.accept_required_consents()
                if repaired_consents:
                    print(f"      ✓ validation consent repaired: {repaired_consents}")
                    self.mark_progress()

                # V64 VALIDATION INTERRUPT: never hammer Submit after the server
                # has already rejected the form. Re-read the rendered validation
                # state immediately and hand the blocker to the active page AI.
                # This is critical for ATSs such as Ashby where required custom
                # radios/comboboxes are revealed only AFTER the first submit.
                post_submit_issues = self.form.hard_required_dom_issues()
                if post_submit_issues:
                    raise ManualCheckpoint(
                        "Submit sonrası doğrulama hataları: "
                        + ", ".join(post_submit_issues[:12]),
                        code="hard_required_fields_remaining",
                    )
                # No concrete validation blocker was rendered. Re-enter once so
                # conditional fields/navigation can hydrate, but do not blindly
                # click Submit in a tight loop.
                continue

            evidence = self.success_evidence(submitted=submitted_once)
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
