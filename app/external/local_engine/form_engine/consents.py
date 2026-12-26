"""Privacy dialogs, required consents and marketing opt-ins.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations
from ..probe.vendor_frames import app_frames

from .... import obs
from ..probe import eval_deep
from ..utils import normalize_text
import re
from .common import (
    Scope,
)
from .constants import FormEngineConstants


class ConsentMixin(FormEngineConstants):
    """Privacy dialogs, required consents and marketing opt-ins."""

    def _rescue_shadow_required_consent(self) -> int:
        """Check only explicit required Terms/Privacy consent in Shadow DOM."""
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in app_frames(self.page) if frame is not self.page.main_frame)
        for scope in scopes:
            try:
                boxes = scope.locator('input[type="checkbox"], [role="checkbox"]')
                count = min(boxes.count(), 80)
            except Exception:
                continue
            for index in range(count):
                box = boxes.nth(index)
                try:
                    if not box.is_visible(timeout=120) or not box.is_enabled(timeout=120):
                        continue
                except Exception:
                    continue
                info = self._shadow_control_info(box)
                hint = normalize_text(str(info.get("hint") or ""))
                if not re.search(r"\b(i agree|agree to|accept|terms(?: and conditions)?|privacy policy|consent)\b", hint):
                    continue
                if bool(info.get("checked")):
                    return 0
                try:
                    box.click(timeout=1_200)
                    self.page.wait_for_timeout(80)
                    now = self._shadow_control_info(box)
                    if bool(now.get("checked")):
                        print("      [SHADOW-RESCUE] required terms/privacy consent checked")
                        return 1
                except Exception:
                    continue
        return 0

    def _accept_upload_consent(self) -> bool:
        """Answer the privacy window a file choice opens, so the file is taken.

        Infineon (Eightfold): choosing the CV opens "Privacy Policy ... Ok /
        Cancel" and the upload starts only after Ok. Left open it made the
        whole form inert (0 fields) and the CV was never attached
        (2026-12-12). Only a window without any question of its own counts.
        """
        for _ in range(4):
            self.page.wait_for_timeout(250)
            try:
                asking = bool(eval_deep(self.page, r"""() => {
                  const ns=window.__EAA;
                  // Telekom's window says "Consent to data processing", which
                  // surface() leaves to the cookie handler: read it by its
                  // place, the dialog under the middle of the screen
                  // (T-Systems, CV missing on two sent forms, 2026-12-22).
                  const mid=ns.hitAt(innerWidth/2,innerHeight/2);
                  const root=ns.surface()||(mid&&mid.closest?mid.closest('[role=dialog],[aria-modal=true],dialog'):null);
                  if(!root) return false;
                  const text=String(root.innerText||'');
                  if(text.length>6000 || !/privacy|data protection|personal data|datenschutz|personenbezogen|privacidad|confidentialit|persoonsgegevens/i.test(text)) return false;
                  return !ns.deepQueryWithin(root,'input:not([type=hidden]),textarea,select,[role=combobox]').some(el=>ns.visible(el));
                }""", default=False))
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "_accept_upload_consent")
                return False
            if asking:
                if not self.accept_privacy_dialog():
                    return False
                print("      [UPLOAD-CONSENT] dosya seçince açılan gizlilik penceresi onaylandı")
                self._invalidate_dom_generation("upload consent")
                self.page.wait_for_timeout(1_200)
                return True
        return False

    def fix_parsed_education_card(self) -> int:
        """A saved education card the site's CV reader filled wrongly.

        Dayforce shows the parsed degree as a finished card: its Major was
        "Research Office CRM" and "Not Completed" stood ticked behind Edit,
        on every application (2026-12-25). Only the card of a school on
        record is opened, and only what the record says is written.
        """
        try:
            cards = self.page.locator('form[id^="educationHistory"]:has([test-id="educationHistory-edit-button"]:visible)')
            count = cards.count()
            if not count:
                return 0
            records = [e for e in ((self.profile_data or {}).get("education") or []) if isinstance(e, dict)]
            fixed = 0
            for index in range(min(count, 4)):
                card = cards.nth(index)
                text = normalize_text(card.inner_text(timeout=1_500))
                record = next((r for r in records if normalize_text(str(r.get("school") or "")) in text
                               and str(r.get("school") or "").strip()), None)
                major = str((record or {}).get("major") or "").strip()
                seen = card.locator('[test-id="education-history-read-major"]').first
                if not major or not seen.count() or normalize_text(seen.inner_text(timeout=1_000)) == normalize_text(major):
                    continue
                self._check_cancelled()
                form = self.page.locator(f'form[id="{card.get_attribute("id")}"]').first
                form.locator('[test-id="educationHistory-edit-button"]').first.click(timeout=2_500)
                box = form.locator('[test-id="education-history-major-text-input"]').first
                box.wait_for(state="visible", timeout=3_000)
                box.fill(major, timeout=2_000)
                open_degree = form.locator('[test-id="education-history-educationnotcompleted-checkbox"]').first
                if record.get("end_date") and not record.get("is_current") and open_degree.count() and open_degree.is_checked():
                    open_degree.uncheck(timeout=2_000)
                form.locator('[test-id="educationHistory-update-button"]').first.click(timeout=2_500)
                box.wait_for(state="hidden", timeout=5_000)
                fixed += 1
        except Exception as exc:  # noqa: BLE001 - the ordinary fill still runs
            obs.swallowed(exc, "fix_parsed_education_card")
            return 0
        if fixed:
            print("      ✓ eğitim kartı kayda göre düzeltildi (bölüm / tamamlandı)")
        return fixed

    def fill_weekly_hours(self) -> int:
        """A week of day boxes that each open a start and an end time.

        Dayforce's "Work Hours Availability": ticking Sunday opened two
        required time boxes nobody answered, and the page agent added and
        deleted rows until the job was dropped (Swish, 2026-12-25). The
        applicant can work any day; the hours are the ordinary working day.
        """
        try:
            form = self.page.locator('form[id*="workHoursAvailability" i]:visible, [test-id="work-hours"]:visible').first
            if not form.count():
                return 0
            done = 0
            for day in ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"):
                row = form.locator(f'[test-id="work-hours-row-{day}"]').first
                box = row.locator('input[type="checkbox"]').first
                if not row.count() or not box.count():
                    continue
                self._check_cancelled()
                if not box.is_checked():
                    row.locator("label").first.click(timeout=2_000)
                times = row.locator('input[type="time"]')
                times.nth(1).wait_for(state="visible", timeout=2_500)
                for index, hour in ((0, "09:00"), (1, "17:00")):
                    if not times.nth(index).input_value():
                        times.nth(index).fill(hour, timeout=2_000)
                        done += 1
            if not done:
                return 0
            save = form.locator('[test-id="work-hours-update-button"]:visible').first
            if save.count():
                save.click(timeout=3_000)
                self.page.wait_for_timeout(1_500)
        except Exception as exc:  # noqa: BLE001 - the ordinary fill still runs
            obs.swallowed(exc, "fill_weekly_hours")
            return 0
        print("      ✓ haftalık çalışma saatleri: her gün 09:00-17:00")
        return 1

    def accept_ticked_privacy_dialog(self) -> int:
        """A privacy window accepted by its own box, then Save.

        Dayforce lays "Privacy Policy / I agree to the Privacy Statement"
        over the form; its Save is disabled until the box is ticked, and the
        dead page behind it was read as a CAPTCHA (2026-12-25).
        """
        try:
            dialog = self.page.locator('[role="dialog"]:visible, [aria-modal="true"]:visible').filter(
                has_text=re.compile(r"privacy|datenschutz|data protection", re.I)).last
            if not dialog.count():
                return 0
            boxes = dialog.locator('input[type="checkbox"]')
            others = dialog.locator('input:not([type="checkbox"]):not([type="hidden"]):visible, select:visible, textarea:visible')
            if boxes.count() != 1 or others.count():
                return 0
            said = str(dialog.inner_text(timeout=1_000) or "")
            if not re.search(r"\b(?:i (?:have read|agree|accept|consent|acknowledge)|ich stimme)\b", said, re.I):
                return 0
            save = dialog.locator("button:visible").filter(
                has_text=re.compile(r"^\s*(?:save|continue|ok|submit|agree|accept|confirm|speichern|weiter)\s*$", re.I)).first
            if not save.count():
                return 0
            box = boxes.first
            if not box.is_checked():
                label = dialog.locator("label").first
                (label if label.count() else box).click(timeout=2_000)
                if not box.is_checked():
                    box.check(force=True, timeout=2_000)
            self.page.wait_for_timeout(300)
            save.click(timeout=3_000)
            self.page.wait_for_timeout(1_200)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "accept_ticked_privacy_dialog")
            return 0
        print("      ✓ gizlilik penceresi onaylandı")
        return 1

    def accept_privacy_dialog(self) -> int:
        """Open a privacy statement, press its Accept, and prove it took.

        Three things this has to get right, all measured on a live TELUS
        SuccessFactors account page:

        * **The page's own wrapper is `class="modal"`.** The whole Create
          Account form sits in one, and its text mentions privacy because the
          consent LINK is inside it. The old test -- "is there a visible
          modal-ish container whose text is legal?" -- was therefore satisfied
          by the form itself, so the opener was never clicked, no Accept button
          was ever found inside it, and the function returned 0 on every round
          for as long as the run lasted. A container is only a dialog here if
          it carries an ACCEPT ACTION of its own.
        * **The dialog does not arrive in 80ms.** It is fetched. The wait polls
          to 2.5s instead of sleeping once and giving up.
        * **An accepted consent has to be legible afterwards, or it is done
          again.** The receipt is a sentence next to the opener, so it is read
          BEFORE anything is clicked -- an already-accepted statement is left
          alone -- and again after, as proof.

        Marketing is never accepted here, and Decline/Print/Close are never
        pressed.
        """
        self._check_cancelled()
        scopes: list[Scope] = [self._scope]
        if self._scope is not self.page:
            scopes.append(self.page)
        accepted = 0
        for scope in scopes:
            try:
                result = scope.evaluate(
                    r"""
                    async (receiptSource) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                        return r.width>0&&r.height>0&&s.display!=='none'
                          &&s.visibility!=='hidden'&&Number(s.opacity||1)>0;
                      };
                      const RECEIPT=new RegExp(
                        receiptSource.replace(/^\s*\/|\/i\s*$/g,'')
                          .replace(/\s*\n\s*/g,''), 'i');
                      const legal=/(privacy|data processing|personal data|data protection|consent statement|privacy notice|datenschutz|personendaten|persoonsgegevens|privacidad|protection des donnees)/i;
                      const marketing=/(newsletter|marketing|campaigns?|promotional|advertis|job alert|product update|commercial communication)/i;
                      // "I ACKNOWLEDGE" (Netflix/Eightfold's Candidate Privacy
                      // dialog over the whole form, 2026-11-17).
                      const accept=/^(accept|i accept|accept all|accept and continue|agree|i agree|acknowledge|i acknowledge|i understand|(?:i have |i've )?read and (?:understood|understand|accept(?:ed)?|agreed?)|gelesen und verstanden|consent|i consent|continue|proceed|ok|accepteren|akkoord|accepter|aceptar|accetta|zustimmen|akzeptieren|kabul et|kabul ediyorum)(?:\s*(?:&|\/|and|or)\s*(?:continue|accept|agree|consent|acknowledge))?$/i;
                      const reject=/^(decline|reject|disagree|print|cancel|close|back|weigern|ablehnen|reddet)$/i;
                      const openerRx=/(read and accept|accept|acknowledge).{0,40}(privacy|data)|data privacy statement|provide consent to create|consent to create my (?:candidate )?profile/i;

                      const actionsIn=root=>[...root.querySelectorAll(
                        'button,[role="button"],input[type="button"],input[type="submit"]'
                      )].filter(visible);
                      // WHAT THE CONSENT IS, NOT EVERY WORD IT CONTAINS.
                      //
                      // TELUS's privacy commitment runs to 14,918 characters
                      // and says, twice, that it may "send you custom job
                      // alerts if you have configured them" -- a disclosure of
                      // what it does with the applicant's data. Testing the
                      // whole body for marketing wording vetoed the entire
                      // legal dialog on that sentence, so the Accept button
                      // three inches below it was never pressed and a required
                      // consent could not be given at all.
                      //
                      // A dialog's PURPOSE is its title, not its small print.
                      // TELUS's dialog has NO heading element -- its title is
                      // simply the first line of the text, "TELUS | Our
                      // Privacy Commitment to Job Applicants". So the title is
                      // the heading when there is one and the opening words
                      // when there is not.
                      const purposeOf=root=>{
                        const head=root.querySelector('h1,h2,h3,h4,h5,legend,[class*="title" i],[class*="header" i]');
                        const headText=head?clean(head.innerText||head.textContent||''):'';
                        if(headText) return headText.slice(0,160);
                        return clean(root.innerText||root.textContent||'').slice(0,120);
                      };

                      const acceptIn=root=>actionsIn(root).find(el=>{
                        const label=clean(el.innerText||el.value||el.getAttribute('aria-label')||'');
                        return accept.test(label)&&!reject.test(label);
                      });

                      // A DIALOG IS A CONTAINER THAT OFFERS TO ACCEPT SOMETHING.
                      // Without this the page's own class="modal" form qualifies.
                      const legalDialogs=()=>[...document.querySelectorAll(
                        '[role="dialog"],[aria-modal="true"],dialog,[class*="modal" i],[class*="dialog" i]'
                      )].filter(el=>{
                        if(!visible(el)) return false;
                        const text=clean(el.innerText||el.textContent||'');
                        if(!legal.test(text)) return false;
                        // A privacy notice that DISCLOSES marketing is still a
                        // privacy notice; a newsletter box announces itself as
                        // one in its title. So marketing only vetoes when the
                        // title is not also legal.
                        const purpose=purposeOf(el);
                        if(marketing.test(purpose)&&!legal.test(purpose)) return false;
                        return !!acceptIn(el);
                      });

                      const findOpener=()=>[...document.querySelectorAll(
                        'button,[role="button"],a'
                      )].filter(visible).find(el=>{
                        const label=clean(el.innerText||el.textContent||el.getAttribute('aria-label')||'');
                        // A REQUIRED POLICY THAT OPENS A DIALOG, whatever it
                        // says: Dynatrace's "Please read our Privacy Notice to
                        // learn more..." (required, aria-haspopup=dialog) was
                        // never opened and Apply was pressed three times.
                        const named=clean(el.getAttribute('aria-label')||'')+' '+label;
                        const tied=el.id?document.querySelector('label[for="'+CSS.escape(el.id)+'"]'):null;
                        const demanded=el.getAttribute('aria-haspopup')==='dialog'&&legal.test(named)
                          &&(/\brequired\b/i.test(named)||!!(tied&&(/\*/.test(tied.innerText||'')||tied.querySelector('.required,[class*="required" i]'))));
                        // The label of an unticked box whose words open the
                        // statement (Yamaha's "I have reviewed the Data
                        // Privacy Consent Statement.").
                        const boxLabel=el.closest('label');
                        const box=boxLabel&&(boxLabel.querySelector('input[type=checkbox]')||(boxLabel.htmlFor&&document.getElementById(boxLabel.htmlFor)));
                        const boxed=!!box&&(!box.checked||box.hasAttribute('data-eaa-unread-statement'))&&legal.test(label)&&!marketing.test(label)
                          &&el.matches('[data-toggle="modal"],[data-bs-toggle="modal"]');
                        if(!demanded&&!boxed&&!openerRx.test(label)){
                          // TÜV Rheinland: "Please read and accept our Privacy
                          // Policy to continue." with a button "Privacy notice"
                          // -- the card asks, the button only names the paper.
                          if(el.tagName!=='BUTTON'||label.length>40||!legal.test(label)) return false;
                          if(el.closest('footer,nav,header')) return false;
                          let card=el.parentElement, asks=false;
                          for(let i=0;i<3&&card;i++,card=card.parentElement){
                            const said=clean(card.innerText||'');
                            if(said.length>400) break;
                            if(card.querySelector('input[type=checkbox],[role=checkbox]')) break;
                            if(/(?:read and accept|must accept|accept our).{0,40}(?:privacy|data protection)/i.test(said)){ asks=true; break; }
                          }
                          if(!asks) return false;
                        }
                        const href=clean(el.getAttribute?.('href')||'');
                        return !el.matches('a[href]')||!href||href.startsWith('#')
                          ||/^javascript:/i.test(href);
                      });

                      // The words that appear BESIDE the opener once it is done.
                      const receiptNear=opener=>{
                        if(!opener) return '';
                        const own=clean(opener.innerText||opener.textContent||'');
                        let node=opener;
                        for(let i=0;i<4&&node;i++,node=node.parentElement){
                          let text=clean(node.innerText||node.textContent||'');
                          if(!text) continue;
                          if(own) text=clean(text.split(own).join(' '));
                          if(RECEIPT.test(text)) return text.slice(0,120);
                          if(text.length>400) break;
                        }
                        return '';
                      };

                      const opener=findOpener();
                      const already=receiptNear(opener);
                      if(already) return {status:'already', receipt:already};

                      let dialogs=legalDialogs();
                      if(!dialogs.length&&opener){
                        opener.click();
                        // FETCHED, NOT INSTANT. 80ms found nothing here.
                        for(let waited=0;waited<2500&&!dialogs.length;waited+=150){
                          await new Promise(r=>setTimeout(r,150));
                          dialogs=legalDialogs();
                        }
                      }
                      // A STATEMENT THAT OFFERS "REVOKE" IS ALREADY ACCEPTED.
                      // SuccessFactors' profile step (Belden, Terma): the link
                      // opened Print / Revoke / Close; with no Accept it was
                      // left open over the page and every Next hit the dialog
                      // (2026-11-17). It is closed and counted as done.
                      if(!dialogs.length&&opener){
                        const open=[...document.querySelectorAll('[role="dialog"],[aria-modal="true"],.modal,[class*="dialog" i],[class*="popup" i]')]
                          .filter(visible)
                          .find(d=>actionsIn(d).some(b=>/^revoke$|^widerrufen$|^r[ée]voquer$|^revocar$/i.test(clean(b.innerText||b.value||''))));
                        if(open){
                          const close=actionsIn(open).find(b=>/^(close|ok|schlie(ß|ss)en|fermer|cerrar|chiudi)$/i.test(clean(b.innerText||b.value||b.getAttribute('aria-label')||'')));
                          if(close){ close.click(); await new Promise(r=>setTimeout(r,300)); }
                          return {status:'already', receipt:'statement offers Revoke'};
                        }
                      }
                      if(!dialogs.length){
                        // A CONSENT THAT WILL NOT OPEN MAY BE WAITING FOR THE
                        // FORM. SuccessFactors says so in its own source:
                        //   function validateAndOpenDpcsDialog(dpcs2Enabled) {
                        //     // Check if country is selected before opening
                        //     if(!validateCountry()) { checkforMandatory(...) }
                        // Clicking the link on an incomplete form opens
                        // nothing -- it reveals "TELUS Data Privacy Statement
                        // is required" and focuses the country box. That is
                        // not a broken opener and not a missing dialog; it is
                        // "fill the form first", and the caller has to tell
                        // the difference or it repeats the click for the life
                        // of the run.
                        const blockers=[...document.querySelectorAll(
                          '[class*="alidation" i],[class*="error" i],[role="alert"]'
                        )].filter(visible)
                          .map(el=>clean(el.innerText||el.textContent||''))
                          .filter(Boolean);
                        // Only an opener that did not open is waiting for the
                        // form. With none on the page, join.com's own heading
                        // (inside a class*=error boundary) was reported as a
                        // missing field three times on every step.
                        if(blockers.length&&opener){
                          return {status:'blocked_by_form', opener:!!opener,
                                  blockers:blockers.slice(0,4)};
                        }
                        return {status:'no_dialog', opener:!!opener};
                      }

                      for(const dialog of dialogs){
                        const target=acceptIn(dialog);
                        if(!target) continue;
                        document.querySelectorAll('[data-eaa-unread-statement]').forEach(n=>n.removeAttribute('data-eaa-unread-statement'));
                        const label=clean(target.innerText||target.value||'');
                        // Some statements enable Accept only once read to the end.
                        for(const pane of [dialog,...dialog.querySelectorAll('*')]){
                          if(pane.scrollHeight>pane.clientHeight+20&&/auto|scroll/.test(getComputedStyle(pane).overflowY)){
                            pane.scrollTop=pane.scrollHeight; pane.dispatchEvent(new Event('scroll',{bubbles:true}));
                          }
                        }
                        await new Promise(r=>setTimeout(r,120));
                        target.click();
                        await new Promise(r=>setTimeout(r,150));
                        await new Promise(requestAnimationFrame);
                        const gone=!dialog.isConnected||!visible(dialog);
                        const receipt=receiptNear(opener||findOpener());
                        if(gone||receipt){
                          return {status:'accepted', button:label,
                                  receipt:receipt, dialogGone:gone};
                        }
                        return {status:'unverified', button:label};
                      }
                      return {status:'no_accept_action'};
                    }
                    """,
                    self._CONSENT_RECEIPT_JS,
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "accept_privacy_dialog")
                continue

            outcome = str((result or {}).get("status") or "")
            if outcome == "accepted":
                accepted += 1
                print(
                    "      ✓ gizlilik beyanı kabul edildi"
                    + (f" ({str((result or {}).get('receipt') or '')[:60]})"
                       if (result or {}).get("receipt") else "")
                )
                obs.event(
                    "consent.dialog_accepted",
                    button=str((result or {}).get("button") or "")[:40],
                    receipt=str((result or {}).get("receipt") or "")[:120],
                    dialog_gone=bool((result or {}).get("dialogGone")),
                )
            elif outcome == "already":
                # NOT a failure and NOT work to redo. Saying so is the whole
                # point: without it the next round opens the dialog again.
                obs.event(
                    "consent.dialog_already_accepted",
                    receipt=str((result or {}).get("receipt") or "")[:120],
                )
            elif outcome == "unverified":
                obs.event(
                    "consent.dialog_unverified", level="WARNING",
                    button=str((result or {}).get("button") or "")[:40],
                )
            elif outcome == "blocked_by_form":
                # Expected while the form is still being filled, so INFO, not
                # WARNING: the pre-submit sweep asks again once every field is
                # answered, which is when the site will actually open it.
                blockers = [str(x)[:80] for x in ((result or {}).get("blockers") or [])]
                print(
                    "      ~ gizlilik beyanı henüz açılmıyor; form eksik: "
                    + "; ".join(blockers)[:110]
                )
                obs.event(
                    "consent.dialog_blocked_by_form",
                    blockers="; ".join(blockers)[:200],
                )
            elif outcome == "no_accept_action":
                obs.event("consent.dialog_without_accept", level="WARNING")
        return accepted

    def accept_required_consents(self) -> int:
        """Accept mandatory legal/privacy/data-processing consent controls.

        Handles both native checkboxes and modern custom controls implemented as
        hidden inputs + label/span/button/div widgets.  The matcher is deliberately
        narrow: required/legal consent is accepted, marketing/newsletter/SMS stays
        off, while talent-pool/future-role retention remains owned by the separate
        future-opportunity policy.
        """
        self._check_cancelled()
        scopes: list[Scope] = [self._scope]
        if self._scope is not self.page:
            scopes.append(self.page)

        total = 0
        for scope in scopes:
            self._check_cancelled()
            try:
                clicked = int(scope.evaluate(
                    r"""
                    async () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden'
                          && r.width>0 && r.height>0;
                      };

                      const legalRx=/(consent|agree|accept|terms|privacy|privacy policy|data processing|personal data|processing your data|processing of.*data|candidate privacy|recruitment privacy|datenschutz|einwillig|zustimm|bedingungen|acepto|aceptar|consentimiento|privacidad|j'accepte|accepte|consenso|politica de privacidad|política de privacidad|informativa privacy|tratamiento de datos|proteccion de datos|protección de datos|akkoord|privacy\s*beleid|voorwaarden|toestemming|persoonsgegevens|gegevensverwerking)/i;
                      const strongLegalRx=/(i\s+(?:have\s+)?(?:read|understand|agree|accept|consent)|i\s+confirm|i\s+acknowledge|i\s+hereby\s+consent|agree\s+to\s+(?:the\s+)?(?:privacy|terms)|accept(?:ed)?\s+(?:the\s+|our\s+)?(?:privacy|terms)|(?:read|reviewed)\s+and\s+(?:accept|agree)|consent\s+to\s+(?:the\s+)?processing|process(?:ing)?\s+of\s+my\s+personal\s+data|ik\s+ga\s+akkoord|ik\s+heb.*(?:gelezen|begrepen)|akkoord\s+met.*privacy|toestemming.*persoonsgegevens|verwerking.*persoonsgegevens)/i;
                      const requiredRx=/(must be accepted|must accept|please accept|required field|required|is required|please agree|accept.*required|consent.*required|mandatory|muss akzeptiert|erforderlich|pflichtfeld|obligatoire|requerido|debe aceptar|debe ser aceptado|obbligatorio|verplicht|vereist|moet.*akkoord|akkoord.*verplicht)/i;
                      const marketingRx=/(newsletter|marketing|campaigns?|promotional|advertis|offers|job alerts|job notifications|email updates|receive emails|send me emails|email me|email communications|update messages|(?:updates?|messages|news) by e-?mail|sms updates|text messages|commercial communications|product updates)/i;
                      // Consent the applicant WITHHOLDS is a choice, not a
                      // consent to give: Thales pairs "I have read the Privacy
                      // Notice and I agree ..." with "... and I do not agree ...";
                      // ticking both left the refusal checked.
                      const declineRx=/\b(?:do\s+not|don['’]?t|not)\s+(?:agree|consent|accept)|\bdisagree\b|\bich\s+stimme\s+nicht\b|\bniet\s+akkoord\b|\bno\s+acepto\b|\bnon\s+accetto\b|\bje\s+n['’]accepte\s+pas\b/i;
                      const futureRx=/(talent pool|talent community|future positions|future job opportunities|new job opportunities|other suitable positions|retain my cv|retain my resume|keep my cv|keep my resume|future roles|12 months|24 months)/i;

                      // A React-controlled box is what its `checked` prop says.
                      // Recruiterflow's readonly policy box showed DOM checked
                      // while the form's state was false: "accepted", then the
                      // server rejected the submit on data-policy.
                      const reactChecked=el=>{
                        const k=Object.keys(el||{}).find(k=>k.startsWith('__reactProps'));
                        const v=k ? el[k]?.checked : undefined;
                        return typeof v==='boolean' ? v : null;
                      };
                      const boxChecked=el=>{
                        const r=reactChecked(el);
                        return r===null ? !!el.checked : r;
                      };
                      const stateOf=el=>{
                        if(!el) return false;
                        if(el.matches?.('input[type="checkbox"]')) return boxChecked(el);
                        if(el.getAttribute?.('aria-checked')==='true') return true;
                        const state=norm(el.getAttribute?.('data-state')||'');
                        if(['checked','on','true','selected'].includes(state)) return true;
                        const pressed=el.getAttribute?.('aria-pressed');
                        if(pressed==='true') return true;
                        const cls=norm(el.className||'');
                        return /(^|\s)(checked|is-checked|selected)(\s|$)/.test(cls);
                      };

                      const errorTextFor=wrapper=>{
                        if(!wrapper) return '';
                        const nodes=[...wrapper.querySelectorAll?.(
                          '[role="alert"],[aria-live],[class*="error" i],'
                          +'[class*="invalid" i],[class*="feedback" i]'
                        )||[]];
                        return clean(nodes.filter(visible).map(n=>n.innerText||n.textContent||'').join(' '));
                      };

                      const wrapperFor=el=>el?.closest?.(
                        'label,fieldset,[role="group"],[class*="field" i],'
                        +'[class*="consent" i],[class*="privacy" i],'
                        +'[class*="checkbox" i],[class*="check" i],div,li'
                      ) || el?.parentElement;

                      const textFor=(el,wrapper)=>{
                        const id=el?.id||'';
                        const explicit=id
                          ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`)
                          : null;
                        // Prefer the control's OWN label. Broad wrapper text may
                        // contain two neighbouring checkboxes (legal + future
                        // roles) and would contaminate policy classification.
                        const named=(el?.getAttribute?.('aria-labelledby')||'').split(/\s+/)
                          .map(ref=>ref && document.getElementById(ref)?.innerText).filter(Boolean).join(' ');
                        const local=clean([
                          named,
                          explicit?.innerText,
                          el?.closest?.('label')?.innerText,
                          el?.getAttribute?.('aria-label'),
                          el?.getAttribute?.('title')
                        ].filter(Boolean).join(' '));
                        // A BOX CAPTIONED ONLY "Yes" ANSWERS THE SENTENCE ABOVE IT.
                        // Kering: "By submitting my application, I declare to
                        // have read ... the Recruitment Privacy Policy." over a
                        // required "Yes" box; read as "Yes" it was never ticked.
                        if(local && /^(yes|ja|oui|si|sí|evet|tak|i agree|agree|ok)\.?$/i.test(local)){
                          let ctx='';
                          for(let n=el.closest?.('label')||el, d=0; n && d<5 && !ctx; d++, n=n.parentElement){
                            let p=n.previousElementSibling;
                            while(p && !clean(p.innerText||'')) p=p.previousElementSibling;
                            if(p) ctx=clean(p.innerText||'').slice(-600);
                          }
                          if(ctx) return (ctx+' '+local).slice(0,1800);
                        }
                        if(local) return local.slice(0,1800);
                        const nearest=wrapper?.querySelector?.(
                          'label,[class*="label" i],[class*="text" i],p,span'
                        );
                        // A blank first span (Recruiterflow's "&nbsp;") is no
                        // caption: the policy text after it named nothing.
                        const contextual=clean(nearest?.innerText || nearest?.textContent)
                          || clean(wrapper?.innerText || wrapper?.textContent || '');
                        return contextual.slice(0,2600);
                      };

                      const isRequired=(el,wrapper,text)=>{
                        const err=errorTextFor(wrapper);
                        const explicitRequired=!!el?.required
                          || el?.getAttribute?.('aria-required')==='true'
                          || wrapper?.getAttribute?.('aria-required')==='true'
                          || /(^|\s)\*(\s|$)/.test(text)
                          || requiredRx.test(err)
                          || requiredRx.test(text);
                        if(explicitRequired) return true;

                        // Many ATS legal acknowledgements omit native `required`
                        // until submit.  A strong privacy/terms acknowledgement
                        // is functionally mandatory unless it is clearly an
                        // optional communication/future-role opt-in.
                        return strongLegalRx.test(text)
                          && !marketingRx.test(text)
                          && !futureRx.test(text);
                      };

                      // A RADIO IS A QUESTION'S ANSWER, NEVER A CONSENT BOX.
                      // EY's privacy paragraph shares a container with "* Have
                      // you ever worked at EY?": its first [aria-checked] node
                      // was the YES radio, clicked as "required consent" after
                      // every correct No (2026-12-12).
                      const isRadio=el=>!!el && (
                        el.matches?.('input[type="radio"],[role="radio"],[role="radiogroup"]')
                        || !!el.closest?.('[role="radio"],[role="radiogroup"]')
                        || !!el.querySelector?.('input[type="radio"],[role="radio"]')
                        || el.control?.type==='radio');

                      const clickAndVerify=async(target,stateNode,wrapper)=>{
                        if(isRadio(target)) return false;
                        const node=stateNode||target;
                        const native=(node?.matches?.('input[type="checkbox"]') ? node : null)
                          || wrapper?.querySelector?.('input[type="checkbox"]');
                        // The box's own state decides. SQUAD's label holds
                        // span.checkboxMark / span.checkboxText: each read as
                        // an unticked "checkbox" by class, its click on the
                        // label UNticked the real input, the setter re-ticked
                        // it behind React's back -- two clicks every step.
                        if(native && boxChecked(native)) return false;
                        const stateful=!!native
                          || node?.getAttribute?.('role')==='checkbox'
                          || node?.hasAttribute?.('aria-checked')
                          || node?.hasAttribute?.('aria-pressed')
                          || node?.hasAttribute?.('data-state')
                          || wrapper?.querySelector?.('[role="checkbox"],[aria-checked],[aria-pressed],[data-state]');
                        // V68: a Privacy Policy / Terms hyperlink is INFORMATION,
                        // never a consent control. Refuse any click whose state
                        // cannot be verified as checkbox/toggle state.
                        if(!stateful) return false;
                        if(target?.matches?.('a[href],[role="link"]')) return false;
                        if(stateOf(node) || stateOf(wrapper)) return false;
                        try{ target.click(); }
                        catch(_){
                          try{ target.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true})); }
                          catch(__){ return false; }
                        }
                        // React commits the toggle a tick later; read it then.
                        for(let i=0;i<8;i++){
                          await new Promise(resolve=>setTimeout(resolve,50));
                          if(stateOf(node) || stateOf(wrapper)) return true;
                        }

                        // Framework-neutral fallback for a real native checkbox.
                        // This is legal-consent-only and still verifies state.
                        // The setter never reaches a React-controlled box.
                        if(native && !boxChecked(native) && reactChecked(native)===null){
                          try{
                            const setter=Object.getOwnPropertyDescriptor(
                              HTMLInputElement.prototype,'checked'
                            )?.set;
                            setter?.call(native,true);
                            native.dispatchEvent(new Event('input',{bubbles:true}));
                            native.dispatchEvent(new Event('change',{bubbles:true}));
                          }catch(_){}
                          await new Promise(resolve=>setTimeout(resolve,25));
                        }
                        return stateOf(native||node) || stateOf(wrapper);
                      };

                      let count=0;
                      const handled=new Set();

                      // PASS 1 — native/ARIA/stateful checkbox controls.
                      const controls=[...document.querySelectorAll(
                        'input[type="checkbox"],[role="checkbox"],'
                        +'button[aria-pressed],[data-state],'
                        +'[class*="checkbox" i],[class*="check-box" i]'
                      )];
                      for(const el of controls){
                        if(handled.has(el) || el.closest?.('[data-eaa-other-card]')) continue;
                        const wrapper=wrapperFor(el);
                        const clickable=(
                          el.closest?.('label')
                          || wrapper?.querySelector?.('label')
                          || (visible(el) ? el : null)
                          || wrapper
                        );
                        if(!clickable || !visible(clickable)) continue;
                        const text=textFor(el,wrapper);
                        // A REQUIRED BOX UNDER AN AGREEMENTS HEADING IS AN
                        // ACKNOWLEDGEMENT, whatever its note says. Recruitee's
                        // "Legal Agreements" held a second required box whose
                        // label was a notice ("Due to the high amount of
                        // applications..."); no legal word, never ticked, Send
                        // rejected three times.
                        const section=clean(el.closest?.('fieldset')?.querySelector?.('legend')?.innerText||'');
                        const agreementSection=/\b(agreements?|terms|declaration|acknowledg\w*|consents?|einwillig\w*|datenschutz|privacy|voorwaarden|toestemming)\b/i.test(section);
                        if(!legalRx.test(text) && !(el.required && agreementSection)) continue;
                        if(declineRx.test(text)) continue;
                        if(marketingRx.test(text)) continue;
                        if(futureRx.test(text)) continue; // separate policy
                        if(stateOf(el)) continue;
                        if(!isRequired(el,wrapper,text)) continue;

                        if(await clickAndVerify(clickable,el,wrapper)){
                          count++;
                          handled.add(el);
                        }
                      }

                      // PASS 2 — label/text driven custom widgets.  Covers ATS
                      // components where the visible square is only a span/div
                      // and the real input is hidden or absent.
                      const textNodes=[...document.querySelectorAll(
                        'label,p,span,div,li'
                      )].filter(visible);
                      for(const textNode of textNodes){
                        const raw=clean(textNode.innerText||textNode.textContent||'');
                        if(raw.length<12 || raw.length>1800 || textNode.closest?.('[data-eaa-other-card]')) continue;
                        if(!legalRx.test(raw)) continue;
                        if(declineRx.test(raw)) continue;
                        if(marketingRx.test(raw) || futureRx.test(raw)) continue;

                        const wrapper=textNode.closest(
                          'label,[class*="field" i],[class*="consent" i],'
                          +'[class*="privacy" i],[class*="checkbox" i],'
                          +'[class*="check" i],div,li'
                        ) || textNode.parentElement;
                        if(!wrapper || !visible(wrapper)) continue;
                        // ONE CONSENT TEXT, ONE BOX. Effectory's questions div
                        // holds the gender checkboxes AND "I agree to
                        // Effectory's Privacy Policy"; its first box, "Woman",
                        // was ticked as the consent beside the applicant's
                        // "Man", and the group failed coverage three rounds
                        // running. A box among several is not this text's box.
                        if((wrapper.querySelectorAll?.('input[type="checkbox"],[role="checkbox"]')||[]).length>1) continue;

                        const native=wrapper.querySelector?.(
                          'input[type="checkbox"],[role="checkbox"]'
                        );
                        if(native && stateOf(native)) continue;
                        if(!isRequired(native,wrapper,raw)) continue;

                        const candidate=(
                          [...(wrapper.querySelectorAll?.(
                            'input[type="checkbox"],[role="checkbox"],'
                            +'[aria-checked],[aria-pressed],[data-state],'
                            +'label[for] [class*="checkbox" i],label[for] [class*="checkmark" i],'
                            +'[class*="checkbox" i],[class*="checkmark" i],[class*="check-box" i]'
                          )||[])].find(el=>!isRadio(el))
                          || (native ? textNode.closest?.('label') : null)
                        );
                        // Never fall back to arbitrary legal text. In particular
                        // a bare <a href="...privacy-policy">Privacy Policy</a>
                        // must not become a clickable consent candidate.
                        if(!candidate || !visible(candidate)) continue;
                        if(candidate.matches?.('a[href],[role="link"]')) continue;

                        const stateNode=native || candidate;
                        if(stateOf(stateNode)) continue;
                        if(await clickAndVerify(candidate,stateNode,wrapper)) count++;
                      }

                      return count;
                    }
                    """
                ) or 0)
                total += clicked
            except Exception:
                continue

        if total:
            self.page.wait_for_timeout(90)
        return total

    def accept_future_opportunity_opt_ins(self) -> int:
        """Enable optional talent-pool/future-role/CV-retention consent.

        This is deliberately separate from marketing communications.  If the
        same control explicitly asks for newsletters, marketing, email updates,
        job alerts, SMS or promotional messages, the communication opt-out wins
        and the control is left unchecked.
        """
        self._check_cancelled()
        scopes: list[Scope] = [self._scope]
        if self._scope is not self.page:
            scopes.append(self.page)
        total = 0
        for scope in scopes:
            try:
                changed = int(scope.evaluate(
                    r"""
                    () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden' && r.width>=0 && r.height>=0;
                      };
                      const futureRx=/(talent\s*pool|talent\s*community|talent\s*network|future positions?|future job opportunities|future opportunities|future roles?|other suitable positions|other suitable roles|consider(?:ed)? me for future|consider(?:ed)? for (?:other|alternative|future) (?:job )?(?:opportunities|positions|roles)|retain my (?:cv|resume)|keep my (?:cv|resume|application|details|profile)|store my (?:cv|resume|application)|(?:12|24) months)/i;
                      const communicationRx=/(newsletter|marketing|campaigns?|promotional|stay up to date|follow company|job alerts?|job notifications?|email updates?|email notifications?|receive emails?|send me emails?|email me|email communications?|update messages?|(?:updates?|messages|news) by e-?mail|promotional emails?|sms updates?|text messages?)/i;
                      let count=0;
                      for(const el of document.querySelectorAll('input[type="checkbox"], [role="checkbox"]')){
                        const clickable=el.closest('label') || el;
                        if(!visible(clickable)) continue;
                        const id=el.id || '';
                        const explicit=id ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`) : null;
                        const wrapper=el.closest('label,fieldset,[role="group"],[class*="field" i],[class*="form" i],div') || el.parentElement;
                        const text=clean([
                          explicit?.innerText,
                          clickable?.innerText,
                          el.getAttribute('aria-label'),
                          wrapper?.innerText
                        ].filter(Boolean).join(' ')).slice(0,2200);
                        if(!futureRx.test(text)) continue;
                        if(communicationRx.test(text)) continue;
                        // A FACT ROW IN A LIST IS NOT A CONSENT. Qualtrics'
                        // "Where have you seen Qualtrics?" offers "I am a member
                        // of the Qualtrics Talent Community"; ticking it claimed
                        // a membership the applicant does not have (2026-11-22).
                        const own=clean(clickable?.innerText || el.getAttribute('aria-label') || '');
                        if(/^\s*i\s+(?:am|have|was|attended|learned|found|googled|used|read)\b/i.test(own)
                           && !/\b(?:agree|consent|allow|would like|wish|want|authori[sz]e|permit)\b/i.test(own)) continue;
                        const checked=el.matches('input') ? !!el.checked : el.getAttribute('aria-checked')==='true';
                        if(checked) continue;
                        try { clickable.click(); } catch(_) { try { el.click(); } catch(__) { continue; } }
                        const nowChecked=el.matches('input') ? !!el.checked : el.getAttribute('aria-checked')==='true';
                        if(nowChecked) count++;
                      }
                      return count;
                    }
                    """
                ) or 0)
                total += changed
            except Exception:
                continue
        if total:
            self.page.wait_for_timeout(60)
        return total

    def clear_marketing_opt_ins(self) -> int:
        try:
            return int(
                self._scope.evaluate(
                    r"""
                    () => {
                      const rx = /(newsletter|marketing|campaigns?|stay up to date|follow company|job alerts|job notifications|email updates|email notifications|receive emails|send me emails|email me|email communications|update messages|(?:updates?|messages|news) by e-?mail|promotional|promotional emails|sms updates|text messages)/i;
                      let changed = 0;
                      for (const checkbox of document.querySelectorAll('input[type="checkbox"]')) {
                        const label = (checkbox.id ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(checkbox.id)}"]`) : null) || checkbox.closest('label');
                        const text = String(label?.innerText || checkbox.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
                        // A required opt-in stays: the form cannot be sent without it.
                        const required = checkbox.required || checkbox.getAttribute('aria-required') === 'true'
                          || /\*\s*$|\(required\)/i.test(text);
                        if (checkbox.checked && rx.test(text) && !required) {
                          checkbox.click();
                          changed++;
                        }
                      }
                      return changed;
                    }
                    """
                )
            )
        except Exception:
            return 0
