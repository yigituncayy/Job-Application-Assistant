"""SmartRecruiters One-Click: let the CV fill the application, then leave it alone.

WHAT THIS PAGE IS.

The application is a single Angular screen built entirely from web components
(``oc-*`` for the application's own sections, ``spl-*`` for the design system),
so nothing on it is reachable from the light DOM. Its sections are named, and
that is what this adapter addresses instead of guessing from labels:

    oc-easy-apply          the parser at the top: "Choose an option to
                           autocomplete your application"
    oc-personal-information  name / email / confirm email / city / phone
    oc-experience          work history cards
    oc-education           education cards
    oc-resume-upload       the required Resume slot
    oc-hiring-manager-message  "Message to the Hiring Team"
    oc-nav-first-page      Next

WHY THE UPLOAD COMES FIRST.

Dropping the CV into ``oc-easy-apply`` makes SmartRecruiters parse it and fill
the application itself. Measured on a live IFS posting: it wrote the name, the
e-mail, the phone country (+90 from the CV's own number), the profile photo, an
Experience card per role with title, employer, dates and description, an
Education card, and it attached the same file to the required Resume slot. Two
seconds of one upload answers more of this form, and answers it better, than
this engine could reconstruct from the profile.

So the work history is NOT this engine's to write. Everything the parser
produced is claimed as answered before the ordered field pass runs, and the
pass never reaches into an Experience or Education card. What is left is the
applicant's own contact details, the message box, and whatever the company
added below them -- and those go through the normal engine and the normal AI,
exactly as on any other ATS.

WHAT THE PARSER GETS WRONG, AND THE TWO THINGS DONE ABOUT IT.

* It types the name as written in the CV. "YİĞİT" carries a combining dot,
  and the page then refuses its own value: "This field cannot contain
  following characters". The shared extractor now reads that verdict (an
  ng-invalid marker on the control's own component), so the field returns to
  the queue and the ordered pass rewrites it from the profile. Nothing
  SmartRecruiters-specific is needed for it.
* It can leave the newest card open as an unsaved draft, and it pastes a
  description longer than the 4000 characters the card accepts -- the live
  form answered "The value cannot be longer than 4000 characters" and refused
  to save. The description is cut to the site's own limit at a word boundary
  and the draft is saved. That is the CV's text, shortened to fit; nothing is
  rewritten and nothing is invented.
"""

from __future__ import annotations

import re
from pathlib import Path

from .generic import GenericAdapter
from ..probe import eval_deep
from ..utils import normalize_text
from .... import obs


class SmartRecruitersAdapter(GenericAdapter):
    name = "smartrecruiters"

    #: What the confirmation screen says once the application is in.
    success_patterns = re.compile(
        r"thank you for applying|thanks for applying|application (?:has been |was )?(?:submitted|received)|"
        r"we(?:'|’)?ve received your application|your application (?:has been|was) sent|"
        r"vielen dank f(?:ü|u)r (?:deine|ihre) bewerbung|bewerbung .{0,20}eingegangen|"
        r"merci pour votre candidature|gracias por (?:tu|su) candidatura",
        re.I,
    )

    #: The card's own limit, quoted from the live refusal.
    DESCRIPTION_LIMIT = 4000

    #: The CV parser writes both card collections; see the module docstring.
    history_written_by_the_site = True

    #: The sections whose content belongs to the CV parser and to nobody else.
    HISTORY_SECTIONS = ("oc-experience", "oc-education")

    _prefill_attempts = 0
    _prefill_done = False
    _sealed_keys: set[str] | None = None

    # ------------------------------------------------------------------ #
    # step hook
    # ------------------------------------------------------------------ #

    def before_step(self) -> None:
        """Upload first, then hand a settled form to the generic pass."""
        super().before_step()
        self._mute_chat_panel()
        if not self._oneclick_form_open():
            return
        self._mute_policy_link()
        self._prefill_from_resume()
        self._settle_history_drafts()
        # No education card is deleted here any more (user, 2026-10-12): the
        # "exact duplicate" removal left Bosch's Education section empty.
        self._answer_city()
        self._seal_history_cards()

    def _oneclick_form_open(self) -> bool:
        """Is the One-Click application itself on screen?"""
        try:
            return bool(eval_deep(
                self.page,
                "() => window.__EAA.deepQueryAll('oc-oneclick-form,oc-personal-information').length > 0",
                default=False,
            ))
        except Exception as _obs_exc:  # noqa: BLE001 - a probe never ends a run
            obs.swallowed(_obs_exc, "_oneclick_form_open")
            return False

    #: The footer's "Privacy Notice" (``oc-company-policy``) is the only link
    #: on the page and opens the employer's policy in a new tab. Nothing in
    #: the application needs it, and it was clicked as the CV button.
    _MUTE_POLICY_LINK = r"""
        () => {
          let muted = 0;
          for (const a of window.__EAA.deepQueryAll('oc-company-policy a,a.policy-link')) {
            if (a.hasAttribute('data-eaa-muted')) continue;
            a.setAttribute('data-eaa-muted', '1');
            a.removeAttribute('href');
            a.removeAttribute('target');
            a.style.display = 'none';
            muted += 1;
          }
          return muted;
        }
    """

    #: "Chat to Apply": SmartRecruiters' own chatbot (Joveo/Winston) in an
    #: iframe over the form. Opened, it covers the whole page and its veil
    #: swallowed every write on CBRE's questions (2026-12-12).
    _MUTE_CHAT = r"""
        () => {
          const boxes = [...document.querySelectorAll('#joveo-web-widget-container,iframe[src*="winstonchat."]')];
          for (const box of boxes) box.remove();
          for (const node of [document.body, document.documentElement])
            for (const name of [...(node ? node.classList : [])])
              if (/joveo|winston/i.test(name)) node.classList.remove(name);
          return boxes.length;
        }
    """

    def _mute_chat_panel(self) -> None:
        try:
            if int(self.page.evaluate(self._MUTE_CHAT) or 0):
                print("      [SMARTRECRUITERS] sohbet paneli kaldırıldı (formun üstünü örtüyor)")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_mute_chat_panel")

    def _mute_policy_link(self) -> None:
        try:
            muted = int(eval_deep(self.page, self._MUTE_POLICY_LINK, default=0) or 0)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_mute_policy_link")
            return
        if muted:
            print("      [SMARTRECRUITERS] alt bilgideki Privacy Notice bağlantısı kaldırıldı")

    # ------------------------------------------------------------------ #
    # the upload that fills the form
    # ------------------------------------------------------------------ #

    #: Both dropzones render the same "Choose a file or drop it here" and the
    #: same input id, so only the owning section tells them apart.
    _PARSER_INPUT = 'oc-easy-apply input[type="file"]'
    _RESUME_INPUT = 'oc-resume-upload input[type="file"]'

    def _prefill_from_resume(self) -> None:
        """Drop the CV on the parser and wait for SmartRecruiters to fill in."""
        if self._prefill_done or self._prefill_attempts >= 2:
            return
        resume = self._resume_path()
        if resume is None:
            self._prefill_done = True
            return
        if self._application_already_prefilled():
            self._prefill_done = True
            return
        self._prefill_attempts += 1
        try:
            dropzone = self.page.locator(self._PARSER_INPUT).first
            if not dropzone.count():
                # No parser on this variant of the screen: the ordinary Resume
                # control still gets the file through the normal upload path.
                self._prefill_done = True
                return
            print(f"      [SMARTRECRUITERS] CV önce ayrıştırıcıya yükleniyor: {resume.name}")
            dropzone.set_input_files(str(resume), timeout=20_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_prefill_from_resume.upload")
            return
        parsed = self._wait_for_parse()
        self._prefill_done = True
        obs.event(
            "smartrecruiters.prefilled",
            parsed=bool(parsed), file=resume.name, attempt=self._prefill_attempts,
        )
        if parsed:
            print("      [SMARTRECRUITERS] CV ayrıştırıldı: kişisel bilgiler, iş geçmişi ve eğitim dolduruldu")
        else:
            print("      [SMARTRECRUITERS] CV yüklendi ama ayrıştırma kanıtı görülmedi; form normal yoldan doldurulacak")
        try:
            self.form._invalidate_dom_generation("smartrecruiters prefill")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_prefill_from_resume.invalidate")
        self.mark_progress()

    def _resume_path(self) -> Path | None:
        """The CV this run would upload anywhere else on this application."""
        try:
            resume = Path(str(self.form.files.resume))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_resume_path")
            return None
        return resume if resume.exists() else None

    _PREFILL_EVIDENCE = r"""
        () => {
          const NS = window.__EAA;
          const value = sel => {
            const el = NS.deepQueryAll(sel)[0];
            return el ? String(el.value || '').trim() : '';
          };
          return {
            banner: NS.deepQueryAll('oc-prefill-success-banner').length > 0,
            name: value('#first-name-input') || value('#last-name-input'),
            cards: NS.deepQueryAll('oc-experience,oc-education').flatMap(s => NS.deepQueryWithin(s, 'button'))
              .filter(b => /edit|delete|save/i.test(
                (b.getAttribute('aria-label') || NS.actionText(b) || '')
              )).length,
            attached: NS.deepQueryAll('oc-resume-upload').flatMap(s => NS.deepQueryWithin(s, 'button'))
              .some(b => /delete|remove/i.test(b.getAttribute('aria-label') || NS.actionText(b) || '')),
          };
        }
    """

    def _application_already_prefilled(self) -> bool:
        """A resumed tab may already carry the parse; do not upload twice."""
        state = self._prefill_evidence()
        return bool(state.get("name")) and bool(state.get("cards"))

    def _prefill_evidence(self) -> dict:
        try:
            return dict(eval_deep(self.page, self._PREFILL_EVIDENCE, default={}) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_prefill_evidence")
            return {}

    def _wait_for_parse(self) -> bool:
        """Wait for the page to say it has read the file.

        The upload posts the CV, the server parses it and Angular then rebuilds
        the whole form. Measured at four to six seconds on the live IFS
        posting; the ceiling is generous because the cost of continuing too
        early is filling a form that is about to be replaced.
        """
        deadline = 45_000
        waited = 0
        while waited < deadline:
            self.page.wait_for_timeout(1_000)
            waited += 1_000
            state = self._prefill_evidence()
            if state.get("banner") or state.get("name") or state.get("cards"):
                # Let the rest of the rebuild land before anything reads it.
                self.page.wait_for_timeout(2_000)
                return True
        return False

    # ------------------------------------------------------------------ #
    # the cards: settle them, then seal them
    # ------------------------------------------------------------------ #

    _OPEN_DRAFT = r"""
        () => {
          const NS = window.__EAA;
          const out = [];
          for (const section of NS.deepQueryAll('oc-experience,oc-education')) {
            const save = NS.deepQueryWithin(section, 'button').find(
              b => /^save\b/i.test((b.getAttribute('aria-label') || NS.actionText(b) || '').trim())
            );
            if (!save) continue;
            const long = NS.deepQueryWithin(section, 'textarea')
              .filter(t => String(t.value || '').length > LIMIT)
              .map(t => ({ id: t.id || '', length: String(t.value || '').length }));
            // Saved cards render as text, so every live control in the section
            // belongs to the open editor. If none of them holds anything, the
            // editor is an empty "Add" form -- saving it writes a blank row.
            const filled = NS.deepQueryWithin(section, 'input,textarea')
              .filter(el => el.type !== 'file' && String(el.value || '').trim()).length;
            const saved = NS.deepQueryWithin(section, '[data-test="education-entry-institution"]')
              .map(p => String(p.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
            out.push({ section: section.tagName.toLowerCase(), over: long, filled, saved });
          }
          return out;
        }
    """

    def _settle_history_drafts(self) -> None:
        """Save a card the parser left open, cutting it to the site's limit.

        An unsaved draft is not part of the application: the live form kept the
        newest role in an editor with Cancel/Save and refused to save it,
        because the description SmartRecruiters had itself pasted was 4729
        characters against a 4000-character limit. Left alone, the applicant's
        current job is the one role missing from the submission.
        """
        drafts = self._open_drafts()
        if not drafts:
            self._delete_surplus_education()
            return
        for draft in drafts:
            # A DEGREE HE DOES NOT HAVE IS CANCELLED, NOT SAVED. The parser
            # opened a second Education editor (Major "Research Office CRM", their
            # graduation project) under the saved Anadolu card; saved, it sent
            # the same university twice on some twenty applications, or stopped
            # on its empty Institution (InPost, Ubisoft, CBRE).
            if self._education_already_saved(draft):
                if self._click_history_button("oc-education", r"^cancel\b"):
                    self.page.wait_for_timeout(600)
                    print("      [SMARTRECRUITERS] kayıtta olmayan eğitim taslağı iptal edildi")
                    self.form._invalidate_dom_generation("smartrecruiters surplus education cancelled")
                    self.mark_progress()
                    self._delete_surplus_education()
                    continue
            if not int(draft.get("filled") or 0):
                if self._click_history_button(draft.get("section", ""), r"^cancel\b"):
                    self.page.wait_for_timeout(600)
                    print(f"      [SMARTRECRUITERS] boş {draft.get('section')} formu kapatıldı")
                continue
            for field in draft.get("over") or []:
                self._trim_description(str(field.get("id") or ""), int(field.get("length") or 0))
            if self._click_history_button(draft.get("section", ""), r"^save\b"):
                self.page.wait_for_timeout(1_200)
                print(f"      [SMARTRECRUITERS] {draft.get('section')} taslağı kaydedildi")
                obs.event("smartrecruiters.draft_saved", section=str(draft.get("section") or ""))
                try:
                    self.form._invalidate_dom_generation("smartrecruiters draft saved")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_settle_history_drafts.invalidate")
                self.mark_progress()

    def _education_already_saved(self, draft: dict) -> bool:
        """Do the saved cards already show every school on record?"""
        if str(draft.get("section") or "") != "oc-education":
            return False
        saved = " | ".join(normalize_text(str(s)) for s in draft.get("saved") or [])
        schools = [normalize_text(self.form._record_name("education", r) or "")
                   for r in self.form._history_records("education")]
        return bool(saved and schools) and all(school and school in saved for school in schools)

    _EDUCATION_CARDS = r"""
        (arg) => {
          const NS = window.__EAA;
          const cards = NS.deepQueryAll('oc-education-entry');
          const say = (card, name) => NS.deepQueryWithin(card, `[data-test="education-entry-${name}"]`)
            .map(p => String(p.textContent || '').replace(/\s+/g, ' ').trim()).join(' ');
          if (!arg || arg.index === undefined) {
            return cards.map(card => ({ school: say(card, 'institution'), major: say(card, 'major') + ' ' + say(card, 'degree') }));
          }
          const card = cards[arg.index];
          const bin = card && NS.deepQueryWithin(card, 'button')
            .find(b => /^delete\b/i.test((b.getAttribute('aria-label') || NS.actionText(b) || '').trim()));
          const host = bin || (card && NS.deepQueryWithin(card, '[data-test="education-entry-delete"]')[0]);
          if (!host) return false;
          host.scrollIntoView({ block: 'center' });
          host.click();
          return true;
        }
    """

    def _surplus_education_index(self) -> int:
        """First saved card that is no degree on record, -1 when none is.

        Only once every recorded degree has a card of its own: a card the
        parser spelled differently is kept, never deleted on a guess.
        """
        cards = list(eval_deep(self.page, self._EDUCATION_CARDS, {}, default=[]) or [])
        claimed: set[int] = set()
        for record in self.form._history_records("education"):
            school = normalize_text(str(record.get("school") or ""))
            major = normalize_text(str(record.get("major") or record.get("field") or ""))
            rows = [i for i, card in enumerate(cards)
                    if i not in claimed and school and school in normalize_text(str(card.get("school") or ""))]
            if not rows:
                return -1
            claimed.add(next((i for i in rows if major and major in normalize_text(str(cards[i].get("major") or ""))), rows[0]))
        if not claimed:
            return -1
        return next((i for i in range(len(cards)) if i not in claimed), -1)

    def _delete_surplus_education(self) -> None:
        """Cancel leaves the parser's card behind it; its own bin removes it.

        Ubisoft, 2026-12-12: "Research Office CRM" with no institution stayed
        saved after Cancel and Next refused the step three times.
        """
        try:
            for _ in range(4):
                index = self._surplus_education_index()
                if index < 0:
                    return
                if not eval_deep(self.page, self._EDUCATION_CARDS, {"index": index}, default=False):
                    return
                self.page.wait_for_timeout(500)
                self._confirm_dialog()
                self.page.wait_for_timeout(800)
                print("      [SMARTRECRUITERS] kayıtta olmayan eğitim kartı silindi")
                obs.event("smartrecruiters.surplus_education_deleted")
                self.form._invalidate_dom_generation("smartrecruiters surplus education deleted")
                self.mark_progress()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_delete_surplus_education")

    def _open_drafts(self) -> list[dict]:
        try:
            script = self._OPEN_DRAFT.replace("LIMIT", str(self.DESCRIPTION_LIMIT))
            return list(eval_deep(self.page, script, default=[]) or [])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_drafts")
            return []

    def _trim_description(self, dom_id: str, length: int) -> None:
        """Cut the parser's own text to the length the card accepts.

        The cut lands on a word boundary and the text is written through the
        real control so Angular sees it; assigning ``.value`` would leave the
        form model holding the rejected string.
        """
        if not dom_id:
            return
        try:
            # The component and the control it wraps share one id, and the
            # component is first in document order: `#exp-desc-...` resolved to
            # <spl-textarea>, fill() refused it, the trim was swallowed and the
            # card stayed unsaveable.
            locator = self.page.locator(f'textarea[id="{dom_id}"]').first
            if not locator.count():
                return
            current = str(locator.input_value(timeout=4_000) or "")
            cut = current[: self.DESCRIPTION_LIMIT]
            if " " in cut[-120:]:
                cut = cut[: cut.rstrip().rfind(" ")]
            cut = cut.rstrip()
            locator.fill(cut, timeout=8_000)
            print(
                f"      [SMARTRECRUITERS] açıklama {length} → {len(cut)} karaktere kısaldı "
                f"(sayfanın sınırı {self.DESCRIPTION_LIMIT})"
            )
            obs.event(
                "smartrecruiters.description_trimmed",
                dom_id=dom_id[:60], before=length, after=len(cut),
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_trim_description")

    _CLICK_IN_SECTION = r"""
        (arg) => {
          const NS = window.__EAA;
          const section = NS.deepQueryAll(arg.section)[0];
          if (!section) return false;
          const rx = new RegExp(arg.pattern, 'i');
          const hit = NS.deepQueryWithin(section, 'button').find(
            b => rx.test((b.getAttribute('aria-label') || NS.actionText(b) || '').trim())
          );
          if (!hit) return false;
          hit.scrollIntoView({ block: 'center' });
          hit.click();
          return true;
        }
    """

    def _click_history_button(self, section: str, pattern: str) -> bool:
        if not section:
            return False
        try:
            return bool(eval_deep(
                self.page, self._CLICK_IN_SECTION,
                {"section": section, "pattern": pattern}, default=False,
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_click_history_button")
            return False

    # ------------------------------------------------------------------ #
    # what the parser leaves behind
    # ------------------------------------------------------------------ #

    _DIALOG_BUTTON = r"""
        (arg) => {
          const NS = window.__EAA;
          const rx = new RegExp(arg.pattern, 'i');
          // The confirmation is an <spl-dialog>. The three [role=dialog]
          // nodes on this page are its zero-sized wrappers, so scoping to
          // them alone found no buttons and the modal stayed open.
          const dialogs = NS.deepQueryAll(
            '[role=dialog],[role=alertdialog],dialog,spl-dialog,spl-modal,oc-modal'
          ).filter(el => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; });
          // With no dialog to scope to, the anchored word is evidence enough:
          // no other control on an application form is labelled exactly Yes.
          const scopes = dialogs.length ? dialogs : [document.body];
          for (const scope of scopes) {
            for (const button of NS.deepQueryWithin(scope, 'button')) {
              const said = (NS.actionText(button) || button.getAttribute('aria-label') || '').trim();
              if (!rx.test(said)) continue;
              button.click();
              return said;
            }
          }
          return '';
        }
    """

    #: What the confirmation offers. Anchored, so a "Yes, and delete my
    #: account" style button elsewhere on a page cannot match.
    _CONFIRM = r"^(yes|confirm|delete|ok|evet|sil|ja|oui|si|s\u00ed|sim)$"
    _DISMISS = r"^(no|cancel|close|hay\u0131r|hayir|nein|non|cancelar|annuler)$"

    def _confirm_dialog(self) -> bool:
        """Answer the site's "Would you like to delete this entry?" modal.

        The delete button does not delete: it opens a modal, and the modal
        covers the form. A live run left it standing, and every subsequent
        click -- City first among them -- timed out against an overlay nobody
        had noticed, with the log reporting a field problem.
        """
        for _ in range(6):
            said = self._press_dialog_button(self._CONFIRM)
            if said:
                obs.event("smartrecruiters.dialog_confirmed", button=said[:40])
                return True
            self.page.wait_for_timeout(400)
        return False

    def _dismiss_dialog(self) -> bool:
        return bool(self._press_dialog_button(self._DISMISS))

    def _press_dialog_button(self, pattern: str) -> str:
        try:
            return str(eval_deep(
                self.page, self._DIALOG_BUTTON, {"pattern": pattern}, default="",
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_press_dialog_button")
            return ""

    # ------------------------------------------------------------------ #
    # City: the site's own search box, answered the way a person answers it
    # ------------------------------------------------------------------ #

    _CITY_INPUT = r"""
        () => {
          const NS = window.__EAA;
          for (const section of NS.deepQueryAll('oc-personal-information')) {
            for (const el of NS.deepQueryWithin(section, 'input')) {
              const said = (NS.labelText(el) || '') + ' ' + (el.getAttribute('aria-label') || '');
              if (!/\bcity\b|\bstadt\b|\bville\b|\bciudad\b|\b\u015fehir\b/i.test(said)) continue;
              if (/country|phone|search by/i.test(said)) continue;
              const key = el.getAttribute('data-eaa-sr-city') || 'sr-city';
              el.setAttribute('data-eaa-sr-city', key);
              return { found: true, value: String(el.value || ''), key };
            }
          }
          return { found: false };
        }
    """

    _CITY_OPTIONS = r"""
        () => window.__EAA.deepQueryAll('spl-dropdown-item,[role=option]')
          .filter(el => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; })
          .map(el => window.__EAA.actionText(el) || (el.innerText || '').trim())
          .filter(Boolean)
    """

    _PICK_CITY = r"""
        (arg) => {
          const NS = window.__EAA;
          const norm = v => String(v || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
            .replace(/\s+/g, ' ').trim().toLowerCase();
          const wanted = norm(arg.city);
          const items = NS.deepQueryAll('spl-dropdown-item,[role=option]')
            .filter(el => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; });
          const hit = items.find(el => norm(NS.actionText(el) || el.innerText).startsWith(wanted))
            || items.find(el => norm(NS.actionText(el) || el.innerText).includes(wanted));
          if (!hit) return '';
          const text = (NS.actionText(hit) || hit.innerText || '').trim();
          hit.scrollIntoView({ block: 'center' });
          hit.click();
          return text;
        }
    """

    _city_answered = False

    def _answer_city(self) -> None:
        """Type the city and take the suggestion, like the applicant would.

        City is a required search box whose suggestions are rendered as
        ``spl-dropdown-item`` inside the component's own shadow root. The
        shared dropdown writer reads option lists from the light DOM, so it saw
        an empty list, retried three times and gave the application to a human
        with every other field already correct.
        """
        if self._city_answered:
            return
        state = self._city_state()
        if not state.get("found"):
            return
        if str(state.get("value") or "").strip():
            self._city_answered = True
            self._claim_city_answered(str(state.get("value")))
            return
        city = str(self._profile_personal().get("city") or "").strip()
        if not city:
            return
        try:
            box = self.page.locator('[data-eaa-sr-city]').first
            if not box.count():
                return
            # No click. Playwright's hit test lands on the <spl-autocomplete>
            # host rather than the input inside it, so a plain click waits for
            # actionability until it times out. Focus reaches the control
            # directly, and the keys then go where the focus is -- which is
            # also how the applicant types into it.
            box.focus(timeout=6_000)
            box.fill("", timeout=4_000)
            self.page.keyboard.type(city, delay=70)
            picked = ""
            for _ in range(12):
                self.page.wait_for_timeout(500)
                picked = str(eval_deep(self.page, self._PICK_CITY, {"city": city}, default="") or "")
                if picked:
                    break
            if not picked:
                options = eval_deep(self.page, self._CITY_OPTIONS, default=[]) or []
                print(f"      [SMARTRECRUITERS] şehir önerisi çıkmadı: {city} (görülen={options[:4]})")
                obs.event("smartrecruiters.city_no_suggestion", city=city[:40])
                return
            self.page.wait_for_timeout(800)
            self._city_answered = True
            print(f"      ✓ City: {picked}")
            obs.event("smartrecruiters.city_selected", value=picked[:60])
            self._claim_city_answered(picked)
            self.mark_progress()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_answer_city")

    def _city_state(self) -> dict:
        try:
            return dict(eval_deep(self.page, self._CITY_INPUT, default={}) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_city_state")
            return {}

    def _profile_personal(self) -> dict:
        try:
            return dict(self.form.answer_engine.profile.personal or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_profile_personal")
            return {}

    def _claim_city_answered(self, value: str) -> None:
        """A receipt, so the shared pass does not open the search box again."""
        form = getattr(self, "form", None)
        if form is None:
            return
        try:
            form._invalidate_dom_generation("smartrecruiters city")
            for field in form.extract_fields():
                if not re.search(r"\bcity\b", str(field.label or ""), re.I):
                    continue
                form._completed_operations[form._operation_key(field)] = value
                return
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_claim_city_answered")

    _HISTORY_KEYS = r"""
        () => {
          const NS = window.__EAA;
          const keys = [];
          for (const section of NS.deepQueryAll('oc-experience,oc-education')) {
            for (const el of NS.deepQueryWithin(
              section, 'input,textarea,select,[role=combobox],[role=checkbox]'
            )) {
              const key = el.getAttribute('data-eaa-field');
              if (key) keys.push(key);
            }
          }
          return keys;
        }
    """

    def _seal_history_cards(self) -> None:
        """Claim every control inside a card, so the ordered pass skips it.

        This is the receipt mechanism every writer in this engine uses to say
        "leave it alone". Without it the shared pass reaches the card the CV
        just filled: the free-text Description reads as a cover-letter box, the
        employer name reads as an unanswered combobox, and a live run before
        this adapter existed sent all seven fields of a work-history card to
        the model as UNKNOWN and let it write the answers.
        """
        form = getattr(self, "form", None)
        if form is None:
            return
        try:
            fields = form.extract_fields()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_seal_history_cards.extract")
            return
        try:
            keys = {str(key) for key in (eval_deep(self.page, self._HISTORY_KEYS, default=[]) or [])}
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_seal_history_cards.keys")
            return
        if not keys:
            return
        sealed = self._sealed_keys if isinstance(self._sealed_keys, set) else set()
        fresh = 0
        for field in fields:
            if str(field.key) not in keys:
                continue
            try:
                operation = form._operation_key(field)
                if str(field.value or "").strip():
                    form._completed_operations[operation] = str(field.value)
                else:
                    form._mark_deliberate_blank(field)
                unresolved = getattr(form, "_unresolved_question_operations", None)
                if isinstance(unresolved, set):
                    unresolved.discard(operation)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_seal_history_cards.claim")
                continue
            if str(field.key) not in sealed:
                fresh += 1
            sealed.add(str(field.key))
        self._sealed_keys = sealed
        if fresh:
            print(
                f"      [SMARTRECRUITERS] iş geçmişi/eğitim kartları mühürlendi: "
                f"{fresh} alan CV'den geldi, motor dokunmayacak"
            )
            obs.event("smartrecruiters.history_sealed", fields=fresh)
