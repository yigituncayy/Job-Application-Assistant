from __future__ import annotations
from ..probe.vendor_frames import app_frames

import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .base import ATSAdapter
from ..action_words import (
    application_send_alternation,
    back_alternation,
    completed_state_alternation,
    decoy_alternation,
    final_alternation,
    is_account_action,
    is_completed_state,
    is_decoy,
    is_next,
    is_non_application,
    is_session_exit,
    next_alternation,
    non_application_alternation,
    session_exit_alternation,
    submit_alternation,
    unecho,
)
from ..dom_utils import capture_png
from ..exceptions import ManualCheckpoint
from ..models import SubmissionResult
from ..probe import (
    control_census,
    deep_script,
    find_application_starter as probe_application_starter,
    mixed_application_surface,
)
from .flow import sequencer
from .flow.state import is_account_wall
from .flow.context import ApplicationRun
from .flow.outcome import is_terminal
from .... import obs



#: One slow capture switches captures off for the whole process.
_CAPTURE_STATE: dict[str, bool] = {}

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
            r"cookie[-_/]?policy|"
            # FERCHAU: /de/de/datenschutz/datenschutzhinweise-fuer-bewerber-...
            r"datenschutz[\w-]*|dsgvo|impressum|agb|nutzungsbedingungen|"
            r"gizlilik[\w-]*|kvkk[\w-]*|privacidad|politica-de-privacidad|confidentialite)(?:/|$)",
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
        listed = self._listing_card_starter()
        if listed is not None:
            return listed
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

    def _looks_like_other_posting(self, wanted: str) -> bool:
        """True when ``wanted`` names a different job on a search/listing page."""
        url = str(self.page.url or "")
        if not re.search(r"(?i)search|/jobs/?(?:\?|$)|joblist|vacancies/?(?:\?|$)|results|stellenangebote", url):
            return False
        if re.search(r"(?i)\b(?:apply|bewerb|sollicit|postul|candidat|aplikuj|continue|next|weiter|start|"
                     r"submit|sign|log ?in|register|accept|agree|confirm|bestätig|ok|save|proceed|done|yes)\b", wanted):
            return False
        # A one-word control is an action, never a posting's title (Ørsted's
        # privacy "Confirm" on a SuccessFactors URL carrying JOB_SEARCH).
        if len(re.findall(r"\w+", wanted)) < 2:
            return False
        def words(text: str) -> set[str]:
            return {w for w in re.findall(r"[a-zà-ÿ0-9]{3,}", str(text or "").casefold())
                    if w not in {"the", "and", "for", "with", "m/w/d", "f/m/d", "w/m/d", "remote", "senior", "junior"}}
        mine = words(getattr(self.job, "title", ""))
        theirs = words(wanted)
        if not mine or not theirs:
            return False
        overlap = len(mine & theirs) / max(1, min(len(mine), len(theirs)))
        return overlap < 0.5 and len(wanted) <= 120

    def _own_card_control(self, wanted: str):
        """The control labelled ``wanted`` inside the one card naming this job."""
        title = re.sub(r"\s+", " ", str(getattr(self.job, "title", "") or "")).strip()
        if len(title) < 6:
            return None
        try:
            found = bool(self.page.evaluate(deep_script(
                r"""
                ([wanted, title]) => {
                  const E = window.__EAA;
                  const S = E.surface();
                  const norm = v => String(v || '').normalize('NFKD').replace(/[̀-ͯ]/g, '')
                    .replace(/\s+/g, ' ').trim().toLowerCase();
                  const w = norm(wanted), t = norm(title);
                  document.querySelectorAll('[data-eaa-own-card]').forEach(n => n.removeAttribute('data-eaa-own-card'));
                  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 4 && r.height > 4; };
                  const controls = [...document.querySelectorAll('a[href],button,[role="button"],[role="link"]')]
                    .filter(el => visible(el) && !E.inert(el, S)
                      && norm([el.innerText, el.getAttribute('aria-label'), el.getAttribute('title')].filter(Boolean).join(' ')) === w);
                  if (controls.length < 1) return false;
                  const hits = [];
                  for (const el of controls) {
                    // The card: the widest ancestor holding no other such control.
                    let card = el;
                    for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
                      if (controls.some(c => c !== el && up.contains(c))) break;
                      card = up;
                    }
                    const text = norm(card.innerText);
                    if ((' ' + text + ' ').includes(' ' + t + ' ')) hits.push(el);
                  }
                  if (hits.length !== 1) return false;
                  hits[0].setAttribute('data-eaa-own-card', '1');
                  return true;
                }
                """
            ), [wanted, title]))
        except Exception as exc:  # noqa: BLE001 - no card, normal veto
            obs.swallowed(exc, "generic._own_card_control")
            return None
        return self.page.locator('[data-eaa-own-card="1"]').first if found else None

    def _page_is_account_wall(self) -> bool:
        """Is the live page an authentication wall with no application on it?

        The rule lives in ``flow.state`` so the phase gate and this veto
        exception can never drift apart; only the reading is done here.
        """
        try:
            return is_account_wall(
                control_census(self.page),
                str(getattr(self.page, "url", "") or ""),
                mixed_application_surface(self.page),
            )
        except Exception:
            return False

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
        # ACCOUNT WORDS ARE A DECOY EVERYWHERE EXCEPT ON THE WALL.
        #
        # emagine answers Apply with "Sign in to your profile" and the
        # supervisor read it correctly: target='Sign up'. The blanket decoy
        # veto refused it, generic recovery re-analysed the same page twice,
        # and the run ended in application_entry_not_found with the only way
        # forward on screen. The vocabulary was not wrong - the page was
        # missing from the decision.
        # ...EXCEPT THE ONE ACCOUNT WORD THAT IS NEVER RIGHT.
        #
        # The wall exemption below is for sign IN. Sign OUT has no page on
        # which it moves an application forward: on Supermicro's SuccessFactors
        # profile it dropped the run onto `showLogOutMsg=true`, the gate signed
        # back in and the same step started over.
        if is_session_exit(wanted):
            print(f"      [SUPERVISOR] hedef reddedildi (oturumu kapatır): {wanted[:60]}")
            obs.event(
                "supervisor.target_refused",
                reason="session_exit", target=wanted[:120], level="WARNING",
            )
            return None
        # A WAY BACK IS NOT THE WAY IN. Cellusys: target='Back to Careers' left
        # the posting for the careers page, whose newsletter box ("Join the
        # conversation") then looked like the form to send.
        from ..action_words import back_alternation

        if re.match(rf"^\s*(?:{back_alternation()})\b", wanted, re.I) and not re.search(
            r"\b(application|applying|form|bewerbung|formulario|candidatura)\b", wanted, re.I
        ):
            print(f"      [SUPERVISOR] hedef reddedildi (geri dönüş): {wanted[:60]}")
            obs.event("supervisor.target_refused", reason="back_navigation", target=wanted[:120])
            return None
        account_wall = is_account_action(wanted) and self._page_is_account_wall()
        if is_decoy(wanted) and not account_wall:
            print(f"      [SUPERVISOR] hedef reddedildi (çıkmaz yol): {wanted[:60]}")
            return None
        if account_wall:
            print(f"      [SUPERVISOR] hesap kapısı hedefi kabul edildi: {wanted[:60]}")
            obs.event("supervisor.account_wall_target", target=wanted[:120])
        # THE SITE'S OWN NAVIGATION IS NOT THIS APPLICATION'S BUTTON.
        #
        # On Workday the supervisor answered "Search for Jobs" -- the header
        # nav item -- as the apply action. Clicking it left the application
        # form entirely, and every later failure was the engine working a page
        # that had none: relocation reported one control on the whole document,
        # "English Sign In", and the operator saw the run bounce back to the
        # job posting and start over. The decoy veto above never covered it
        # because a search link is furniture, not a decoy.
        # A COOKIE BANNER'S BUTTON IS NOT THE WAY IN. On q.beyond the
        # supervisor answered target='Allow' (the consent banner) as the
        # apply action; the banner is the browser's business, not the form's.
        if len(wanted) <= 40 and re.fullmatch(
            r"(?:allow|accept|agree|decline|reject|deny|customi[sz]e|manage|ok|got it)"
            r"(?:\s+(?:all|selection|necessary|only necessary|essential))?(?:\s+cookies?)?"
            r"|(?:cookie|privacy)\s+(?:settings|preferences)",
            wanted.strip(), re.I,
        ):
            print(f"      [SUPERVISOR] hedef reddedildi (çerez banner'ı): {wanted[:60]}")
            obs.event("supervisor.target_refused", reason="cookie_banner", target=wanted[:120])
            return None
        # ANOTHER POSTING IS NOT THIS APPLICATION. Deutsche Bahn's removed
        # "DevOps Engineer" advert fell back to the site's job search, and the
        # supervisor answered target='KFZ-Mechatroniker:in' -- a different job
        # was opened and its form filled (2026-11-10). On a search/listing
        # page a target that is neither an action word nor this job's own
        # title is refused.
        if self._looks_like_other_posting(wanted):
            # ...UNLESS THE CONTROL SITS IN THIS JOB'S OWN CARD. Proximus links
            # to its job search; every card says "More details", and the card
            # titled "System Engineer Virtual Workplace" was the way in. The
            # label names no job, the card does.
            own = self._own_card_control(wanted)
            if own is not None:
                print(f"      [SUPERVISOR] ilanın kendi kartındaki düğme: {wanted[:60]}")
                return own
            print(f"      [SUPERVISOR] hedef reddedildi (başka ilan): {wanted[:60]}")
            obs.event("supervisor.target_refused", reason="other_posting", target=wanted[:120], level="WARNING")
            return None
        from ..action_words import is_job_listing
        if is_job_listing(wanted):
            print(f"      [SUPERVISOR] hedef reddedildi (ilan listesi/kariyer portalı): {wanted[:60]}")
            obs.event("supervisor.target_refused", reason="job_listing", target=wanted[:120], level="WARNING")
            return None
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
            meta = self.page.evaluate(deep_script(
                r"""
                ([wanted, allowAccount]) => {
                  // Only what a click can reach: the open modal, if any.
                  const E = window.__EAA;
                  const S = E.surface();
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
                  const bad=allowAccount
                    ? /(privacy|terms|legal|cookie|policy|job alert|share)/i
                    : /(privacy|terms|legal|cookie|policy|job alert|share|sign in|log in|login)/i;
                  const w=norm(wanted);
                  let best=null,bestScore=-1;
                  for(const el of [...document.querySelectorAll('button,a[href],[role="button"],input[type="submit"],input[type="button"]')].filter(el => visible(el) && !E.inert(el, S))){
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
                """),
                [wanted, account_wall],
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
        # EVIDENCE MUST NOT COST THE APPLICATION. A CDP capture has no timeout:
        # on ALPLA it took 92-128 s per Submit (an occluded window paints
        # nothing, so the capture waits). One slow capture switches them off
        # for the rest of the run.
        # Per process, not per adapter: every recovery round built a new
        # adapter and paid the 2-minute capture again (Sirio, 142 s).
        if getattr(self, "_capture_too_slow", False) or _CAPTURE_STATE.get("slow"):
            return
        started = time.monotonic()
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
            # Not page.screenshot: it waits for web fonts first, and on
            # Oracle that froze the engine for 12 s before a plain Next (see
            # dom_utils.capture_png). Workday's full_page timeout -- the 30 s
            # default on My Information -- is the same wait.
            captured = capture_png(page, str(path), full_page=True)
            if time.monotonic() - started > 5.0:
                self._capture_too_slow = True
                _CAPTURE_STATE["slow"] = True
                print("      [SS] ekran görüntüsü yavaş; bu çalışmada kapatıldı")
            if not captured:
                return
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
        for scope in [self.page, *[f for f in app_frames(self.page) if f is not self.page.main_frame]]:
            try:
                meta = scope.evaluate(deep_script(
                    r"""
                    (words) => {
                      const rx = k => new RegExp('^(?:' + words[k] + ')$', 'i');
                      document.querySelectorAll('[data-eaa-fast-post-action]')
                        .forEach(el=>el.removeAttribute('data-eaa-fast-post-action'));
                      // The caption stamp belongs to ONE step. Workday reuses
                      // the same footer element for "Save and Continue" and
                      // then for "Submit"; a stamp that outlives the caption
                      // renames the final send.
                      document.querySelectorAll('[data-eaa-action-label]')
                        .forEach(el=>el.removeAttribute('data-eaa-action-label'));
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden'
                          && r.width>28 && r.height>18 && !el.disabled
                          && el.getAttribute('aria-disabled')!=='true';
                      };
                      // "NEXT Next": a caption plus its screen-reader copy
                      // (action_words.unecho). Anchored matchers need one.
                      const unecho=v=>{const m=v.length<=200?/^(.+?)(?:\s+\1)+$/i.exec(v):null; return m?m[1]:v;};
                      // "Absenden *": FERCHAU marks its submit like a required
                      // field. Arrows and stars decorate a caption; they are not it.
                      const strip=v=>String(v||'').replace(/[\s>›»→*✱]+$/g,'').replace(/^[<‹«←\s*✱]+/g,'').trim();
                      const finalRx=rx('final');
                      const nextRx=rx('next');
                      const badRx=new RegExp('(?:' + words.back + ')|(?:' + words.decoy + ')|\\b(?:' + words.furniture + ')\\b|\\b(?:' + words.completed + ')\\b|(remove|add another|save progress|linkedin|privacy|terms|legal|cookie|policy)|^\\+?\\s*add\\s*$', 'i');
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
                      // THE ONE OWNER OF "IS A MODAL OPEN" (js/deep_dom.js).
                      // Heidelberg's application is a role-less div.overlay:
                      // the query above missed it and the page's own
                      // "Jetzt bewerben" CTA behind it was chosen.
                      const EAA=(typeof window!=='undefined' && window.__EAA) || null;
                      const surface=EAA && EAA.surface ? EAA.surface() : null;
                      const root=surface||modal||document;
                      const els=[...root.querySelectorAll('button,a[href],[role="button"],[onclick],input[type="submit"],input[type="button"]')]
                        .filter(visible)
                        .filter(el=>!(surface && EAA.inert(el, surface)));
                      const explicitFinalRx=rx('submit');
                      // A WAY OUT OF THE SESSION, WITH NO SEND EXEMPTION.
                      // "Sign Out" was in no vocabulary, so this scan offered
                      // the SuccessFactors header link as the way forward.
                      const exitRx=new RegExp('\\b(?:' + words.exit + ')\\b', 'i');
                      // "Create account and send application" sends the
                      // application; its account words are a side effect, not
                      // a way out (action_words.APPLICATION_SEND_WORDS).
                      const sendsRx=words.sends ? new RegExp('\\b(?:' + words.sends + ')\\b', 'i') : null;
                      const sends=v=>Boolean(sendsRx) && sendsRx.test(v);
                      const hasExplicitFinal=els.some(el=>{
                        const text=strip(unecho(clean(el.innerText||el.value||el.getAttribute('aria-label')||el.getAttribute('title'))));
                        return (explicitFinalRx.test(text) || sends(text)) && (!badRx.test(text) || sends(text));
                      });
                      // THE STEP BAR NAMES THE STEPS, IT DOES NOT TAKE THEM.
                      // concludis (BWI) draws "Pers. Angaben > Dokumente > Fragen >
                      // Absenden" above the form as links; "Absenden" scored as the
                      // final send over the form's own "Weiter" and the page sat
                      // still for 120 s, three jobs in a night.
                      const fieldTops=[...root.querySelectorAll('input:not([type="hidden"]),select,textarea')]
                        .filter(f=>{const r=f.getBoundingClientRect(); return r.width>4 && r.height>4;})
                        .map(f=>f.getBoundingClientRect().top);
                      const firstFieldTop=fieldTops.length ? Math.min(...fieldTops) : Infinity;
                      const stepBar=el=>{
                        const r=el.getBoundingClientRect();
                        if(r.bottom>firstFieldTop) return false;
                        return Boolean(el.closest('[class*="step" i],[class*="progress" i],[class*="wizard" i],[class*="breadcrumb" i],nav,[role="tablist"],ol'));
                      };
                      let best=null, bestScore=-1, bestText='';
                      for(const el of els){
                        if(stepBar(el)) continue;
                        if(EAA && EAA.fileCardButton(el)) continue;
                        const t=unecho(clean(el.innerText||el.value||el.getAttribute('aria-label')||el.getAttribute('title')));
                        const actionText=strip(t);
                        const typedSubmit=String(el.type||'').toLowerCase()==='submit'
                          && Boolean(el.closest('form,[data-eaa-application-root="1"]'));
                        // A captionless control submits only a real <form>. A
                        // <button> with no type attribute defaults to "submit"
                        // anywhere: Heidelberg's footer "copy e-mail" icon
                        // (no form) outscored the modal's "Bewerben" and was
                        // pressed as the application's last button.
                        const implicitSubmit=!t && typedSubmit && Boolean(el.closest('form'));
                        if((!t && !implicitSubmit) || (badRx.test(actionText) && !sends(actionText))) continue;
                        if(exitRx.test(actionText)) continue;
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
                        // A LINK TO A PLACE ON THIS PAGE SENDS NOTHING.
                        // jobposting.pro's sticky footer "Apply" is
                        // <a href="#postuler">; it sat lower on screen than the
                        // form's own input[type=submit] "Apply", won on position,
                        // and the filled form was "sent" by scrolling to itself.
                        const href=el.tagName==='A' ? String(el.getAttribute('href')||'') : '';
                        if(href.startsWith('#') && !el.closest('form')) continue;
                        let score=-1;
                        if(finalRx.test(actionText) || sends(actionText)) score=200;
                        else if(nextRx.test(actionText)) score=120;
                        else if(implicitSubmit) score=105;
                        else if(structuralSubmit) score=95;
                        else continue;
                        const r=el.getBoundingClientRect();
                        score += Math.min(30, Math.max(0, Math.floor(r.top / Math.max(1, innerHeight) * 30)));
                        if(r.width>120) score+=4;
                        // The form's own submit outranks a look-alike outside it.
                        if(typedSubmit && score>=200) score+=35;
                        if(score>bestScore){ best=el; bestScore=score; bestText=t; }
                      }
                      if(!best) return {found:false};
                      best.setAttribute('data-eaa-fast-post-action','1');
                      return {found:true,text:bestText,score:bestScore};
                    }
                    """),
                    {
                        "next": next_alternation(),
                        # Ambiguous finals ("Done", "Complete") may be CLICKED last,
                        # but only a strict submit proves the page has a real final
                        # button -- see explicitFinalRx.
                        "final": final_alternation(),
                        "submit": submit_alternation(),
                        "sends": application_send_alternation(),
                        "back": back_alternation(),
                        "decoy": decoy_alternation(),
                        # Never a way forward, on any page, wall included.
                        "exit": session_exit_alternation(),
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
        scopes = [self.page, *[f for f in app_frames(self.page) if f is not self.page.main_frame]]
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
        """Work this application one step at a time until it ends.

        The loop is deliberately thin. What happens on a given page is decided
        by ``flow/sequencer.py``, where each phase says whether it applies to
        the page that was just observed; this only bounds the number of steps
        and reports the outcome.
        """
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
        # A manual takeover extends flow.max_steps, so the bound is read every
        # iteration.  ``range(1, flow.max_steps + 1)`` froze it at construction
        # and the extra steps a rescue bought were silently discarded.
        self.on_manual_resume = flow.note_manual_resume
        step = 0
        while step < flow.max_steps:
            step += 1
            flow.begin_step(step)
            outcome = sequencer.run_step(flow)
            if is_terminal(outcome):
                return outcome
            if outcome.stops_step:
                continue

            # Every phase carried on and nothing was pressed: the only thing
            # that can still make this a finished application is the success
            # detector.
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
        def read(getter) -> str:
            try:
                return str(getter() or "").strip()
            except Exception:
                return ""

        # THE CAPTION IS THE BUTTON; aria-label DESCRIBES IT.
        #
        # Michael Page renders <input type=submit value="Weiter"
        # aria-label="Navigate to employment information">. Joined, the label
        # "Navigate to employment information Weiter" matched no anchored Next
        # word, and a type=submit inside a form with no Next word is read as
        # the FINAL submit: every intermediate "Weiter" ran the post-submit
        # validation loop and the 24 s confirmation wait. aria-label speaks
        # only for a control that has no caption (icon buttons).
        # A STAMP FROM AN EARLIER STEP IS NOT THIS BUTTON'S NAME.
        #
        # Workday is one page: the footer button ELEMENT survives every step
        # and only its caption changes. The stamp left on it by step 3
        # ("Save and Continue") was still there on the Review step, so the
        # final "Submit" was read as an ordinary Next: `submit_like` stayed
        # false, the pre-flight gate and the --watch stop never ran, and a
        # live application was sent during a test.
        #
        # The stamp exists for the opposite case (a shadow-DOM button whose
        # caption no reader downstream can see), so it answers only when the
        # control has no caption of its own.
        stamped = read(lambda: locator.get_attribute("data-eaa-action-label"))
        caption = read(lambda: locator.inner_text(timeout=1_000)) or read(
            lambda: locator.get_attribute("value")
        ) or read(
            # A button inside a web component shows its host's slotted text.
            lambda: locator.evaluate(
                "el => { const r = el.getRootNode(); return r && r.host ? r.host.innerText : ''; }"
            )
        )
        # "NEXT Next" -- a caption and its screen-reader copy -- is one word.
        return unecho(
            caption or stamped or read(lambda: locator.get_attribute("aria-label"))
        )
