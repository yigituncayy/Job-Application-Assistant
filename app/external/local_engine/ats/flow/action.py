"""Which control moves this page forward, and who is allowed to choose it.

Order is the whole design, and it is an order of DECREASING certainty:

1. the button that BELONGS to the form just filled (probe/form_action):
   smallest container of the answered fields, the pressable control under the
   last one, whatever it is called -- "Register", "zum nächsten Schritt",
   "VERIFY". The vocabulary scan runs beside it; when it picks a control that
   is not part of the filled form, the form's own button wins;
2. the shared action vocabulary, for a button whose label we know;
3. the success detector, because an actionless page after a submit is a
   confirmation, not a dead end;
4. AI, over the CURRENT observed actions only, with the final Submit gated by
   the clean pre-flight and security/account targets refused inside the
   executor whatever the model says;
5. the page classifier's named target, bound back to a real clickable;
6. nothing -- and then the tab goes to the applicant.

A network request is spent only when the step above it found nothing, so a
healthy form never reaches step 4 at all.
"""

from __future__ import annotations

import re
import time
from typing import Any

from ..... import obs
from ...action_words import is_non_application
from ...exceptions import ManualCheckpoint
from ...models import SubmissionResult
from ...probe.form_action import find_form_action
from ...probe.vendor_frames import app_frames
from .outcome import PhaseResult, carry_on, restart

NAME = "action"


def applies(run: Any) -> bool:
    """Every step needs a way forward, form or not."""
    return True


#: A SUPPORT CHAT HOLDS ONE MESSAGE BOX, ONE PAPERCLIP AND "SEND": read as an
#: application, the CV went to a job board's help desk (2026-12-26). A floating
#: panel with a message box and nothing that asks who he is, is a chat.
_HIDE_CHAT_PANEL = r"""() => {
  let hid = 0;
  const says = /^\s*(?:type|write|enter|send)\s+(?:your|a|us a|us your)?\s*(?:message|question|reply)|^\s*(?:ask|chat with)\b.{0,30}$/i;
  for (const box of document.querySelectorAll('textarea,input[type=text],input:not([type]),[contenteditable=true]')) {
    const said = [box.getAttribute('placeholder'), box.getAttribute('aria-label')].filter(Boolean);
    if (!said.some(s => says.test(s))) continue;
    let n = box;
    while (n && n !== document.body && getComputedStyle(n).position !== 'fixed') n = n.parentElement;
    if (!n || n === document.body) continue;
    const asked = [...n.querySelectorAll('input,textarea,select')].filter(e => e !== box
      && !['hidden', 'file', 'submit', 'button'].includes(e.type) && e.getBoundingClientRect().width > 2);
    if (asked.length) continue;
    n.style.setProperty('display', 'none', 'important');
    hid += 1;
  }
  return hid;
}"""


def _close_chat_widget(adapter: Any) -> None:
    """A recruiter chat is not the application. bp's Paradox "eva" opens over the
    Review step and read as the page's modal: "Submit application" behind it was
    inert, and its reply box took the answers (2026-11-03). Its fixed layer is
    taken off the page rather than closed: it comes back on the next step."""
    try:
        close = adapter.page.locator(
            '[aria-label*="close widget" i], [aria-label*="close chat" i], [title*="close chat" i]'
        ).first
        if close.count():
            hidden = close.evaluate("""el => {
              let n = el;
              while (n && n !== document.body && getComputedStyle(n).position !== 'fixed') n = n.parentElement;
              if (!n || n === document.body) return false;
              n.style.setProperty('display', 'none', 'important');
              return true;
            }""")
            if hidden:
                print("      [ACTION] sohbet penceresi kaldırıldı")
        if adapter.page.evaluate(_HIDE_CHAT_PANEL):
            print("      [ACTION] destek sohbeti kaldırıldı")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "action.close_chat_widget")


def _refuse_captcha_guarded_sign_in(adapter: Any) -> None:
    """A sign-in step guarded by a CAPTCHA is the person's (user, 2026-11-28/29).

    iCIMS' German e-mail step ("Geben Sie Ihre E-Mail-Adresse ein": e-mail +
    consent box + Weiter, invisible hCaptcha) has two fields, so it was read
    as an application form, not the account wall's e-mail step; the generic
    flow pressed Weiter, the challenge started and the button spun forever
    (Nikkiso). On a sign-in address with no password and no document slot,
    a mounted CAPTCHA means: leave the typed e-mail, press nothing."""
    from .state import _AUTH_URL_RX
    from .submit import _captcha_widget_on_page

    page = adapter.page
    if not _AUTH_URL_RX.search(str(page.url or "")):
        return
    try:
        shape = page.evaluate(
            "() => ({pw: document.querySelectorAll('input[type=password]').length,"
            " files: document.querySelectorAll('input[type=file]').length,"
            # Dayforce's sign-up goes on after the e-mail: its "Security
            # Questions" step carries the same badge and has no e-mail to leave.
            " recovery: /security question|multi-?factor authentication method/i.test(document.body.innerText || '')"
            "   && !document.querySelector('input[type=email],input[name*=email i],input[autocomplete=username]')})"
        )
    except Exception:  # noqa: BLE001
        return
    if int(shape.get("pw") or 0) or int(shape.get("files") or 0) or shape.get("recovery"):
        return
    if not _captcha_widget_on_page(page):
        return
    obs.event("action.sign_in_captcha_left", url=str(page.url)[:200])
    print("      -> giriş adımı CAPTCHA korumalı; düğmeye basılmıyor, sende")
    raise ManualCheckpoint(
        "Giriş/e-posta adımı CAPTCHA korumalı; e-posta yazıldı, devam düğmesi sende.",
        code="captcha", recoverable=False,
    )


def _confirm_file_picker(adapter: Any) -> None:
    """The Filestack picker holds a chosen CV until its own "Upload" is pressed.

    hackajob (Archer): the CV sat in the picker, "Continue" stayed disabled and
    four jobs ended without a button (2026-12-25).
    """
    for frame in app_frames(adapter.page):
        try:
            button = frame.locator('.fsp-button-upload[data-e2e="upload"]:visible')
            if not button.count() or not frame.locator('.fsp-summary__size:visible').count():
                continue
            button.first.click(timeout=2_000)
            print("      [ACTION] dosya seçicinin kendi 'Upload' düğmesine basıldı")
            for _ in range(20):
                adapter.page.wait_for_timeout(500)
                if not frame.locator('.fsp-button-upload[data-e2e="upload"]:visible').count():
                    break
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "action.confirm_file_picker")


def _close_date_popup(adapter: Any) -> None:
    """An open calendar over the button swallows its click.

    City of Richmond's (Taleo) signature date is the last box; jQuery UI left
    its calendar open across Submit, and three presses landed on the calendar
    (2026-12-22). Closed the widget's own way, the value untouched.
    """
    for frame in app_frames(adapter.page):
        try:
            closed = frame.evaluate(
                """() => {
                  const shown = e => e && e.getBoundingClientRect().height > 40 && getComputedStyle(e).visibility !== 'hidden';
                  let n = 0;
                  const ui = document.querySelector('#ui-datepicker-div');
                  if (shown(ui)) {
                    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
                    try { window.jQuery.datepicker._hideDatepicker(); } catch (e) {}
                    if (shown(ui)) ui.style.display = 'none';
                    n += 1;
                  }
                  // Taleo floats an INLINE calendar of its own under the box.
                  for (const box of document.querySelectorAll('div.hasDatepicker')) {
                    const own = box.parentElement && box.parentElement.querySelector('input');
                    if (shown(box) && own && own.value) { box.style.display = 'none'; n += 1; }
                  }
                  for (const box of document.querySelectorAll('.flatpickr-calendar.open')) {
                    const input = [...document.querySelectorAll('input')].find(i => i._flatpickr && i._flatpickr.calendarContainer === box);
                    if (input) { input._flatpickr.close(); n += 1; }
                  }
                  return n;
                }"""
            )
        except Exception:  # noqa: BLE001
            continue
        if closed:
            print("      [ACTION] açık takvim kapatıldı; düğmenin üstündeydi")
            obs.event("action.calendar_closed", url=str(adapter.page.url)[:200])


def execute(run: Any) -> PhaseResult | SubmissionResult:
    adapter = run.adapter

    adapter.check_cancelled()
    _confirm_file_picker(adapter)
    _close_date_popup(adapter)
    _close_chat_widget(adapter)
    action_t0 = time.perf_counter()
    action = adapter._fast_post_form_action()
    owner, owner_label, owner_scan = _form_owner_action(adapter)
    action = _prefer_form_owner(adapter, action, owner, owner_label, owner_scan)
    fast_action_ms = int((time.perf_counter() - action_t0) * 1000)
    if action is not None:
        print(f"[PERF] post-form action FAST: {fast_action_ms}ms target={adapter._action_label(action)}")
    else:
        action = adapter.find_action()
        action_ms = int((time.perf_counter() - action_t0) * 1000)
        if action_ms >= 250:
            print(f"[PERF] action find fallback: {action_ms}ms")
    if action is not None and is_non_application(adapter._action_label(action)):
        action = None
    action = _incomplete_section(adapter) or action
    if action is not None and re.match(r"(?i)\s*(?:return|go back|back) to\b", str(adapter._action_label(action) or "")):
        action = None
    # THE WAY IN IS NOT THE WAY ON. R&S's step list repeats "Bewerbung
    # starten" beside the filled "Persönliche Daten"; pressed as the form's
    # action it went back to step 1 and the run looped (2026-12-11). On a
    # form already being filled, an entry caption is passed over once.
    if action is not None and run.form_started:
        from ...action_words import is_apply_entry, is_next, is_submit
        said = str(adapter._action_label(action) or "")
        if is_apply_entry(said) and not (is_next(said) or is_submit(said)):
            other = adapter.find_action(exclude=(said,))
            # A REVIEW PAGE ENDS ON "APPLY NOW". Infosys' footer link "Navigate
            # your next" took its place and the finished form was left
            # (2026-12-12): page furniture is never the form's own button.
            if other is not None:
                try:
                    if other.evaluate(
                        "el => !!el.closest('footer,nav,header,[role=contentinfo],[role=navigation],[class*=footer i],[id*=footer i]')"
                        " || (el.tagName === 'A' && /^https?:/i.test(el.getAttribute('href') || '')"
                        " && new URL(el.href).hostname !== location.hostname)"
                    ):
                        other = None
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "action.entry_other_owner")
            # A MENU LINK TO ANOTHER PAGE IS NOT THE FORM'S BUTTON EITHER.
            # W3Global's side bar <a href="submit-resume">Submit</a> replaced
            # the form's own "APPLY NOW" and a general CV page was filled
            # instead of the application (2026-12-25).
            if other is not None:
                try:
                    if other.evaluate(
                        "el => { const a = el.closest('a[href]'); if (!a || !/^https?:/.test(a.href)) return false;"
                        " const u = new URL(a.href); return u.pathname !== location.pathname; }"
                    ):
                        print(f"      [ACTION] '{adapter._action_label(other)}' başka sayfanın menü linki; formun düğmesi '{said}' kalıyor")
                        other = None
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "action.entry_menu_link")
            # AN ICON IS NOT A FORM'S BUTTON. Nordea's SuccessFactors form ends
            # on "Apply"; passed over as an entry caption, the replacement was
            # an icon-font glyph ('') and the filled form looped until
            # LOOP abort (2026-12-17). A label without a word keeps the caption.
            if other is not None and not re.search(r"[^\W\d_]{2,}", str(adapter._action_label(other) or "")):
                print(f"      [ACTION] '{said}' giriş düğmesi ama aday sözsüz ikon; formun düğmesi '{said}' kalıyor")
                other = None
            if other is not None:
                print(f"      [ACTION] '{said}' giriş düğmesi; formun düğmesi: {adapter._action_label(other)}")
                action = other
    if action is not None:
        _refuse_captcha_guarded_sign_in(adapter)
    # AFTER A SUBMIT, ONLY A SUBMIT OR NEXT MOVES ON. ICT Solutions showed no
    # confirmation text after "SUBMIT APPLICATION"; the next step took the
    # site's "TALK TO OUR TEAM" as the form's button, filled the contact page
    # and sent the company a message. A sent application never leads into
    # another form through a button that is not a known step.
    if action is not None and getattr(adapter, "_submission_attempted", False):
        from ...action_words import is_apply_entry, is_next, is_submit
        said = str(adapter._action_label(action) or "")
        # The form's own "Şimdi Başvur" / "Apply now" sends it again after a
        # validation error (Aygaz: refused, the run looped on its own form).
        in_form = False
        try:
            in_form = action.get_attribute("data-eaa-form-action") is not None
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "action.post_submit_in_form")
        # THE BUTTON ALREADY PRESSED ON THIS FORM IS THE FORM'S. A label the
        # vocabulary lacks ("Next: Questions", "Tallenna tiedot") was pressed
        # once, the page answered with a validation error, and the second press
        # was refused as foreign: 14 finished forms stopped (2026-11-03).
        from ...utils import normalize_text
        pressed = normalize_text(said) in {normalize_text(x) for x in getattr(adapter, "_pressed_form_labels", ())}
        if not (is_next(said) or is_submit(said) or (in_form and (is_apply_entry(said) or pressed))
                or re.match(r"(?i)\s*(?:next|continue|save|submit)\b", said)):
            obs.event("action.post_submit_refused", label=said[:80])
            print(f"      [ACTION] gönderim sonrası yabancı düğme reddedildi: {said[:60]!r}")
            action = None
    # A DISABLED FORM BUTTON MEANS "NOT DONE", NOT "LOOK ELSEWHERE". Manatal
    # (Right Fit) keeps "Apply now" disabled until the required fields are
    # valid; the vocabulary then took the footer link "Submit your
    # application" (/open-application) and the run filled the company's
    # general application instead of this job's.
    if action is not None and _link_away_while_form_locked(adapter, action):
        print(
            f"      [ACTION] formun gönderim düğmesi kapalı; form dışı bağlantı basılmadı: "
            f"{str(adapter._action_label(action))[:60]!r}"
        )
        obs.event("action.link_while_form_locked", label=str(adapter._action_label(action))[:120])
        action = None
    if action is None:
        if adapter.success_evidence(submitted=run.submitted_once).confirmed:
            return SubmissionResult("SUBMITTED", "Başarı ekranı doğrulandı.")

        # AI gets real click authority here, but only over CURRENT
        # observed ephemeral DOM actions. Final Submit is gated by the
        # clean pre-flight above; security/account targets stay blocked
        # inside ActionExecutor regardless of model output.
        ai_submit_before = adapter._snapshot() if run.ai_may_submit else None
        ai_click = adapter.ai_click_state(
            "transition", allow_final_submit=run.ai_may_submit
        )
        if ai_click.get("executed"):
            print(
                f"      [AI-CLICK] target={ai_click.get('target') or ai_click.get('action_id')} "
                f"final={bool(ai_click.get('final_submit'))} "
                f"progress={bool(ai_click.get('progressed'))}"
            )
            adapter.mark_progress()
            if ai_click.get("final_submit") and ai_submit_before is not None:
                run.submitted_once = adapter._submission_attempted = True
                evidence = adapter.wait_for_submission_outcome(
                    ai_submit_before,
                    timeout_seconds=float(
                        adapter.config.get("runtime", "post_submit_confirmation_seconds", 24)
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
            return restart('AI aksiyonu tıklandı')

        # Only pay for another Page-Supervisor call when deterministic
        # action discovery actually failed.  This preserves AI recovery
        # while removing a network/observation pass from every healthy
        # form step.
        post_supervisor = adapter.supervisor_state()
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
            adapter.check_security()
            print(
                "[SECURITY-PROOF] post-submit AI security hint ignored; "
                "deterministic challenge state is clear"
            )
        if post_page_type == "submitted":
            # SmartRecruiters' last button has no label, so its press was not
            # recorded as a submit; /success was then "hint ignored" twice and
            # handed to a human. A started application can be sent that way.
            evidence = adapter.success_evidence(
                submitted=run.submitted_once
                or bool(getattr(adapter, "_application_form_started", False))
            )
            if evidence.confirmed:
                return SubmissionResult(
                    "SUBMITTED",
                    "Başarı ekranı doğrulandı.",
                    confirmation=evidence.confirmation,
                    metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
                )
            print("[SUBMIT-VERIFY] post-supervisor submitted hint ignored; success evidence yok.")
        target_text = str(post_supervisor.get("target_text") or "").strip()
        # The supervisor names the button and calls the step "run_form": the
        # form IS filled at this point (fill and the hard gate ran before this
        # phase), so the name is the useful half. BVI: target='Register' with
        # run_form was dropped and the run went to a human.
        if target_text:
            action = _bind_to_form_owner(owner_scan, target_text)
        if action is None and post_next_action in {"click_continue", "click_apply", "run_form"} and target_text:
            action = adapter.find_supervisor_target_fast(target_text)
        if action is None:
            # THE PAGE NAMES ITS OWN SEND BUTTON. UniCredit's summary: "Please
            # review ... and click 'Apply now' to submit your application" --
            # the button is an <a> "Apply Now", read as an entry CTA, and four
            # finished applications stopped here (2026-11-11).
            try:
                said = str(adapter.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 6000)") or "")
            except Exception:  # noqa: BLE001
                said = ""
            named = re.search(
                r"(?i)\b(?:click|press|select|tap|hit)\s+(?:on\s+)?(?:the\s+)?[\"'‘’“”«]([^\"'‘’“”»\n]{2,40})[\"'‘’“”»]"
                r"(?:\s+button)?\s+to\s+(?:submit|send|complete|finali[sz]e)\b", said)
            if named:
                action = adapter.find_supervisor_target_fast(named.group(1).strip())
                if action is not None:
                    print(f"      [ACTION] sayfanın söylediği gönderim düğmesi: '{named.group(1).strip()}'")
                    obs.event("action.page_named_submit", label=named.group(1).strip()[:60])
            # A stored application waiting for its owner (Oracle, Wesco).
            if action is None and re.search(r"(?i)\bdo you want to confirm your (?:job )?application\b", said):
                waiting = adapter.page.get_by_role("button", name="Confirm", exact=True).filter(visible=True).first
                if waiting.count():
                    action = waiting
                    # The form was filled in an earlier visit: the thank-you
                    # page after this press is its receipt.
                    adapter._application_form_started = True
                    adapter._confirming_pending = True
                    run.form_started = True
                    print("      [ACTION] bekleyen başvuru onaylanıyor: 'Confirm'")
                    obs.event("action.pending_application_confirm")
            # THE REVIEW STEP OF A STARTED APPLICATION SENDS WITH "APPLY".
            # SuccessFactors' new wizard (Hiab): steps 1-4 filled, step "5.
            # Review" shows the answers read-only over one bare "Apply" -- read
            # as an entry CTA, the finished application stopped (2026-11-17).
            if action is None and (run.form_started or getattr(adapter, "_application_form_started", False)) \
                    and re.search(r"(?im)^\s*(?:\d+\.\s*)?(?:review|review (?:and|&) submit|überprüfen|zusammenfassung"
                                  r"|summary|revisar|riepilogo|récapitulatif|controleren)\s*$", said):
                for word in ("Apply", "Apply now", "Bewerben", "Jetzt bewerben", "Postuler", "Solicitar", "Candidati"):
                    action = adapter.find_supervisor_target_fast(word)
                    if action is not None:
                        print(f"      [ACTION] inceleme adımının gönderim düğmesi: '{word}'")
                        obs.event("action.review_step_apply", label=word)
                        break
        if action is None:
            # A PAGE WITH NOTHING TO PRESS MAY BE THE THANK-YOU PAGE. Ryanair's
            # /success came after a Submit the engine had recorded as Next,
            # and the run was handed to a human as "no button found".
            try:
                evidence = adapter.success_evidence(
                    submitted=run.submitted_once
                    or bool(getattr(adapter, "_application_form_started", False))
                )
                if evidence.confirmed:
                    return SubmissionResult(
                        "SUBMITTED",
                        "Başarı ekranı doğrulandı (sayfada ileri buton yok).",
                        confirmation=evidence.confirmation,
                        metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
                    )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "action.success_before_giving_up")
            # A NOTICE LEFT OPEN OWNS THE PAGE. BEKO's "data processing" link
            # in the consent label opened the policy dialog; the open modal
            # hid Save and the run stopped. A dialog with nothing to fill is
            # read and closed ("I have read the policy" / OK / Close), once.
            succeeded = success_modal_result(adapter)
            if succeeded is not None:
                return succeeded
            if _close_notice_modal(adapter):
                return restart("açık bilgi penceresi kapatıldı")
            # The privacy window can open after the fill looked for it; the
            # dead page behind it was then left as a CAPTCHA (Dayforce, 2026-12-25).
            if adapter.form.accept_ticked_privacy_dialog():
                return restart("gizlilik penceresi onaylandı")
            # NOTHING TO PRESS AND A BARE "ACCESS DENIED" IS A WALL, not a
            # missing button. StepStone's /application/redirection answered
            # 18 jobs with it; half ended as LOOP after an AI round each.
            adapter.check_location_blocked(allow_dead_end=True)
            _report_candidates(owner_scan, ai_click)
            # A SUBMIT HELD DISABLED BY A BOT CHECK IS THE PERSON'S STEP.
            # ENPULSION (Personio): every field filled, "Submit Application"
            # greyed out under Cloudflare Turnstile -- filed LOOP, not
            # CAPTCHA_PENDING (2026-11-12).
            # An invisible reCAPTCHA (0x0 frame) holds nothing: Lonza's CV step
            # was left as a CAPTCHA with no CAPTCHA on it (2026-12-27).
            from .submit import _captcha_widget_on_page, _only_invisible_recaptcha
            if _captcha_widget_on_page(adapter.page) and not _only_invisible_recaptcha(adapter.page):
                raise ManualCheckpoint(
                    "CAPTCHA/bot doğrulaması gönderim düğmesini tutuyor; çözüp gönder.",
                    code="captcha", recoverable=False,
                )
            raise ManualCheckpoint(
                "Güvenilir Apply/Continue/Next/Submit butonu bulunamadı.",
                code="action_not_found",
            )

    run.action = action

    return carry_on()


_LOCKED_FORM_LINK_JS = r"""
el => {
  const E = window.__EAA;
  const deepAll = sel => (E && E.deepQueryAll) ? E.deepQueryAll(sel) : [...document.querySelectorAll(sel)];
  const href = String(el.getAttribute('href') || '').trim();
  if (el.tagName !== 'A' || !href || /^(#|javascript:)/i.test(href)) return false;
  let target;
  try { target = new URL(href, location.href); } catch (_) { return false; }
  if (target.pathname === location.pathname) return false;
  // A form we filled whose own submit button is disabled.
  return deepAll('form').some(form =>
    form.querySelector('[data-eaa-field]')
    && !form.contains(el)
    && [...form.querySelectorAll('button,input[type="submit"]')].some(b =>
      (b.disabled || b.getAttribute('aria-disabled') === 'true')
      && (b.type === 'submit' || b.getAttribute('type') === null || /submit|apply|send|bewerb|postul|candidat/i.test(b.innerText || b.value || ''))
    )
  );
}
"""


def _link_away_while_form_locked(adapter: Any, action: Any) -> bool:
    try:
        from ...probe.deep_dom import deep_script
        return bool(action.evaluate(deep_script(_LOCKED_FORM_LINK_JS)))
    except Exception as exc:  # noqa: BLE001 - a probe never ends a step
        obs.swallowed(exc, "action.link_away_while_form_locked")
        return False


def _incomplete_section(adapter: Any) -> Any:
    """The first section a summary page marks incomplete, or None.

    PeopleAdmin ends on a summary: "Your application is incomplete", every
    section a link, the bad ones marked class="incomplete". The first link
    that sounded like a document step was pressed instead, a finished one, and
    the run walked the same five tabs until it was stopped (2026-12-25).
    """
    try:
        page = adapter.page
        links = page.locator('h1 a.incomplete:visible, h2 a.incomplete:visible, h3 a.incomplete:visible, h4 a.incomplete:visible')
        if not links.count():
            return None
        link = links.first
        print(f"      [ACTION] özet sayfası: eksik bölüm açılıyor: {(link.inner_text(timeout=1500) or '').strip()[:60]}")
        return link.element_handle(timeout=1500)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "action.incomplete_section")
        return None


def _form_owner_action(adapter: Any) -> tuple[Any, str, list[dict[str, Any]]]:
    try:
        return find_form_action(adapter.page)
    except Exception as exc:  # noqa: BLE001 - a probe never ends a step
        obs.swallowed(exc, "action.form_owner")
        return None, "", []


def _prefer_form_owner(adapter: Any, vocab: Any, owner: Any, owner_label: str, owner_scan: list | None = None) -> Any:
    """Vocabulary and structure agree almost always; decide when they do not.

    Measured on 17 live forms: the same control on every healthy page. Where
    the vocabulary found nothing (BVI "Register") the form's own button is the
    answer. Where the vocabulary picked something the owner scan never saw --
    not under the filled fields, or closer to another form -- it is not this
    form's button, and the owner's wins. A vocabulary pick INSIDE the form is
    kept: its label is certain and the owner may only have tied on structure.
    """
    if owner is None:
        return vocab
    # The scan read this control's caption through its shadow root; the
    # caption readers downstream cannot (SmartRecruiters' spl-button slots its
    # text from the host), so "Submit" was recorded as an unnamed Next and the
    # /success page after it went unrecognised. Hand the caption on.
    try:
        if owner_label:
            owner.evaluate("(el, t) => el.setAttribute('data-eaa-action-label', t)", owner_label[:120])
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "action.stamp_owner_label")
    if vocab is None:
        print(f"      [ACTION] formun kendi butonu: {owner_label[:60]!r} (etiket sözlükte yok)")
        obs.event("action.form_owner", label=owner_label[:120], reason="vocabulary_empty")
        return owner
    try:
        vocab_index = vocab.get_attribute("data-eaa-form-action")
        in_form = vocab_index is not None
    except Exception:  # noqa: BLE001
        vocab_index, in_form = None, True
    # Under the fields is not enough: Scripps' "Similar Jobs" cards ("Apply")
    # sit below the form too. A vocabulary pick FARTHER from the filled fields
    # than the form's own button belongs to something else on the page.
    if in_form and vocab_index is not None:
        rows = {str(r.get("index")): r for r in (owner_scan or [])}
        mine = rows.get(str(vocab_index))
        best = next((r for r in (owner_scan or []) if r.get("text") == owner_label and not r.get("refused")), None)
        if mine is not None and best is not None and int(mine.get("distance") or 0) > int(best.get("distance") or 0):
            in_form = False
    # "Go to section: [list] Go" jumps inside the form; PeopleAdmin's step was
    # never saved while "Save & Continue" stood beside it (2026-12-24).
    if in_form or _norm(owner_label) in {"go", "jump", "go to section"}:
        return vocab
    print(
        f"      [ACTION] sözlük seçimi formun dışında ({adapter._action_label(vocab)[:40]!r}); "
        f"formun kendi butonu seçildi: {owner_label[:60]!r}"
    )
    obs.event(
        "action.form_owner",
        label=owner_label[:120],
        reason="vocabulary_outside_form",
        vocabulary=str(adapter._action_label(vocab))[:120],
    )
    return owner


def _norm(value: str) -> str:
    return " ".join(str(value or "").split()).casefold()


def _bind_to_form_owner(scan: list[dict[str, Any]], target_text: str) -> Any:
    """The control the supervisor named, if it is one of the form's own."""
    wanted = _norm(target_text)
    for row in scan:
        if row.get("refused") or _norm(row.get("text")) != wanted:
            continue
        locator = row["scope"].locator(f'[data-eaa-form-action="{row["index"]}"]').first
        try:
            if locator.count() and locator.is_visible() and locator.is_enabled():
                print(f"      [ACTION] supervisor hedefi formun kendi butonu: {target_text[:60]!r}")
                obs.event("action.supervisor_bound_to_form", label=target_text[:120])
                return locator
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "action.bind_to_form_owner")
    return None


def _report_candidates(scan: list[dict[str, Any]], ai_click: dict[str, Any]) -> None:
    """Say what WAS under the form and why nothing was pressed.

    "Güvenilir buton bulunamadı" alone sent the operator to the page to find
    out; the verdicts are already computed.
    """
    if scan:
        shown = ", ".join(
            f"{str(row.get('text') or '?')[:28]!r}:{row.get('refused') or row.get('score')}"
            for row in scan[:5]
        )
        print(f"      [ACTION] form altı adaylar: {shown}")
    if ai_click and not ai_click.get("executed"):
        print(f"      [AI-CLICK] tıklanmadı: {str(ai_click.get('reason') or 'model tıklama seçmedi')[:120]}")
    obs.event(
        "action.none_found",
        candidates=[
            {"text": str(row.get("text") or "")[:60], "verdict": row.get("refused") or row.get("score")}
            for row in scan[:8]
        ],
        ai_reason=str((ai_click or {}).get("reason") or "")[:160],
        level="WARNING",
    )


_NOTICE_MODAL_JS = r"""() => {
  const NS = window.__EAA;
  let box = NS && NS.surface ? NS.surface() : null;
  // A PRIVACY LAYER OVER THE WHOLE PAGE is not a modal to surface() (consent
  // layers never are), yet it swallows every click: eightfold's
  // #privacy-consent-backdrop. Only a full-viewport fixed layer that says
  // clicking its button is the agreement.
  if (!box) {
    box = [...document.querySelectorAll('[id*="privacy" i],[id*="consent" i],[class*="privacy-consent" i]')].find(el => {
      const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
      return cs.position === 'fixed' && r.width >= innerWidth * 0.9 && r.height >= innerHeight * 0.9
        && /by (?:engaging|clicking|continuing|proceeding|using)|call-to-action/i.test(el.innerText || '');
    }) || null;
  }
  if (!box) return '';
  // Only a notice: nothing to fill inside it.
  if (box.querySelector('input:not([type=hidden]),select,textarea,[contenteditable=true]')) return '';
  const said = el => String(el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const yes = /^(i have read|i've read|read|ok|okay|close|dismiss|continue|understood|schlie(ß|ss)en|verstanden|gelesen|accept|akzeptieren|agree|zustimmen|got it|done|fertig|kapat|tamam|sluiten|fermer|cerrar|chiudi|×|x)\b/i;
  const buttons = [...box.querySelectorAll('button,[role=button],a,input[type=button],input[type=submit]')]
    .filter(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
  // A Yes/No dialog that asks to SAVE or CONFIRM the step is answered Yes
  // (UltiPro after Submit: "You've made changes to your documents. Would you
  // like to save these changes to your presence?"). One that asks to discard,
  // delete, withdraw or leave is never answered here.
  const ask = String(box.innerText || '');
  // The same question in any language: HEM (HRworks) asks "Bewerbung
  // absenden? ... Möchten Sie Ihre Bewerbung nun absenden?" with Ja / Nein,
  // and the run stopped on "no reliable Submit button" with it open.
  const sendAsk = /(absenden|abschicken|senden|submit|send|envoyer|soumettre|enviar|inviare|versturen|verzenden|gönder)[^.!?]{0,60}\?/i.test(ask)
    || /(möchten sie|wollen sie|willst du|möchtest du|do you want|would you like|voulez-vous|desea|vuoi|wilt u)[^?]{0,80}(absenden|abschicken|senden|submit|send|envoyer|enviar|inviare|versturen|verzenden)/i.test(ask);
  const confirmSave = (/would you like to save|save (?:these|your|the) changes|are you sure you want to (?:submit|continue|proceed|send)/i.test(ask) || sendAsk)
    && !/discard|delete|remove|withdraw|leave|lose|cancel (?:your|the|this) application/i.test(ask);
  const yesBtn = confirmSave ? buttons.find(el => /^(yes|ja|oui|s[ií]|evet|ok|save|absenden|senden|submit|send|confirm|bestätigen)$/i.test(said(el))) : null;
  // A POLICY THAT ASKS TO BE CONFIRMED AS READ is answered with its Confirm,
  // not its X: SuccessFactors (Ørsted, 2026-11-28) "Please confirm that you
  // have read the policy to continue" was closed, its required "Terms of use"
  // stayed open, and the dialog came back stacked until the job was dropped.
  const readAsk = /privacy|data protection|datenschutz|gizlilik|privatliv|confidentialit|policy|richtlinie/i.test(ask)
    && /(confirm|bestätig|bekræft|bevestig|confirmez|onayla|accept|agree)[^.!?]{0,60}\b(read|gelesen|læst|gelezen|lu|okudu)/i.test(ask);
  const readBtn = readAsk ? buttons.find(el => /^(confirm|bestätigen|bekræft|bevestigen|confirmer|onayla|accept|i agree|agree|ok)$/i.test(said(el))) : null;
  // EY's statement offers "Acknowledge/Consent" / Decline / Print: its X was
  // pressed on every step and the registration never went on (2026-12-12).
  const ackBtn = /privacy|data protection|datenschutz/i.test(ask.slice(0, 300))
    ? buttons.find(el => /^(i )?(acknowledge|consent)(\s*(\/|&|and|or)\s*(acknowledge|consent|accept|agree|continue))?$/i.test(said(el))) : null;
  let pick = ackBtn || readBtn || yesBtn || buttons.find(el => yes.test(said(el)) && !/cancel|abbrechen|vazge/i.test(said(el)))
    || buttons.find(el => /close/i.test(el.className || '') || /close/i.test(el.getAttribute('aria-label') || ''));
  // A PRIVACY NOTICE WHOSE ONE BUTTON IS THE ACCEPTANCE. eightfold (ST):
  // "By engaging with us (clicking one of the Call-To-Action buttons) you are
  // subject to the Privacy Terms" over the posting, with a single "Find Your
  // Next Adventure" button; the backdrop swallowed every Apply click.
  let accept = null;
  if (!pick && /privacy|data protection|datenschutz|gizlilik|confidentialit/i.test(ask)
      && /by (?:engaging|clicking|continuing|proceeding|using)|call-to-action/i.test(ask)) {
    const real = buttons.filter(el => el.tagName === 'BUTTON' || el.getAttribute('role') === 'button');
    if (real.length === 1) accept = real[0];
  }
  pick = pick || accept;
  if (!pick) return '';
  pick.setAttribute('data-eaa-notice-close', '1');
  return said(pick) || 'close';
}"""


#: A dialog that SAYS the application went is the result, never a notice.
_SUCCESS_MODAL_RX = re.compile(
    r"successfully submitted|submitted successfully|thank(?:s| you) for (?:applying|your application|your interest and application)"
    r"|application (?:has been |was )?(?:successfully )?(?:received|submitted|sent)|we(?: have|'ve) received your application"
    r"|başvurunuz (?:başarıyla )?(?:alındı|iletildi|gönderildi)|bewerbung (?:ist eingegangen|wurde (?:erfolgreich )?(?:gesendet|übermittelt|versendet))"
    r"|vielen dank für ihre bewerbung|candidature (?:a (?:bien )?été )?(?:envoyée|reçue|transmise)|merci pour votre candidature"
    r"|solicitud (?:ha sido )?(?:enviada|recibida)|candidatura (?:inviata|ricevuta|enviada)",
    re.I,
)


def success_modal_result(adapter: Any) -> Any:
    """SUBMITTED when the open dialog announces the application went, else None.

    Deel (Syone): "Thanks for applying! Your application was successfully
    submitted" was closed with OK as a mere notice; the site then moved to a
    DIFFERENT posting and the run applied to that one too (2026-10-26).
    """
    try:
        text = str(adapter.page.evaluate(
            "() => { const s = window.__EAA && window.__EAA.surface ? window.__EAA.surface() : null;"
            " return s ? String(s.innerText || '').slice(0, 2000) : ''; }"
        ) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "action.success_modal_result")
        return None
    if not text or not _SUCCESS_MODAL_RX.search(text):
        return None
    from ...models import SubmissionResult
    obs.event("apply.success_modal", text=text[:200])
    print(f"[SUBMIT-VERIFY] başarı penceresi: {' '.join(text.split())[:120]}")
    return SubmissionResult(
        "SUBMITTED",
        "Başarı penceresi doğrulandı.",
        confirmation=" ".join(text.split())[:300],
        metadata={"success_reasons": ["success_modal"]},
    )


#: "Short Message Service (SMS) Consent" over the form (Dayforce): the refusal
#: is ticked and the dialog's own Save is marked.
_SMS_CONSENT_JS = r"""() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const said = el => String(el.innerText || el.value || '').replace(/\s+/g, ' ').trim();
  for (const box of [...document.querySelectorAll('[role="dialog"],dialog[open]')].filter(vis)) {
    const no = [...box.querySelectorAll('label')].find(l => vis(l)
      && /\b(?:do not|don't) (?:consent|agree|wish|want)\b.{0,40}\b(?:sms|text)\b/i.test(said(l)));
    const go = [...box.querySelectorAll('button')].find(b => vis(b) && /^(save|ok|continue|confirm|submit)$/i.test(said(b)));
    if (!no || !go) continue;
    no.setAttribute('data-eaa-sms-no', '1'); go.setAttribute('data-eaa-sms-go', '1');
    return said(no);
  }
  return '';
}"""


def _decline_sms_consent(page: Any) -> bool:
    try:
        said = str(page.evaluate(_SMS_CONSENT_JS) or "")
        if not said:
            return False
        page.locator('[data-eaa-sms-no="1"]').first.click(timeout=3_000)
        page.wait_for_timeout(200)
        page.locator('[data-eaa-sms-go="1"]').first.click(timeout=3_000)
        page.wait_for_timeout(700)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "action.decline_sms_consent")
        return False
    print(f"      [ACTION] SMS onay penceresi: {said[:60]}")
    return True


#: "You have an existing account in the system. Do you want to login?" over a
#: guest form (Cornerstone): the dialog's own refusal is marked.
_LOGIN_OFFER_JS = r"""() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const said = el => String(el.innerText || '').replace(/\s+/g, ' ').trim();
  for (const box of [...document.querySelectorAll('[role="dialog"],[role="alertdialog"],dialog[open]')].filter(vis)) {
    const text = said(box);
    if (text.length > 300 || !/\b(?:existing|already have an?) account\b/i.test(text)
      || !/\b(?:do you want|would you like) to (?:log ?in|sign ?in)\b[^?]{0,40}\?/i.test(text)
      || box.querySelector('input:not([type=hidden])')) continue;
    const no = [...box.querySelectorAll('button')].filter(b => vis(b)
      && /^(?:cancel|no|no,? thanks?|not now|continue as (?:a )?guest)$/i.test(said(b)));
    if (no.length !== 1) continue;
    no[0].setAttribute('data-eaa-login-no', '1');
    return text;
  }
  return '';
}"""


def _decline_login_offer(page: Any) -> bool:
    """Stay on the guest form when the site offers a sign-in over it.

    It opens once the e-mail is typed; everything behind it is inert, so the
    form read as complete with its questions unanswered (2026-12-25).
    """
    try:
        said = str(page.evaluate(_LOGIN_OFFER_JS) or "")
        if not said:
            return False
        page.locator('[data-eaa-login-no="1"]').first.click(timeout=3_000)
        page.wait_for_timeout(600)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "action.decline_login_offer")
        return False
    print(f"      [ACTION] giriş önerisi kapatıldı, form misafir olarak sürüyor: {said[:70]}")
    return True


def _close_notice_modal(adapter: Any) -> bool:
    """Close a dialog that only shows text; once per page."""
    page = adapter.page
    if _decline_sms_consent(page) or _decline_login_offer(page):
        return True
    # Never close the dialog that says the application went (see above).
    if success_modal_result(adapter) is not None:
        return False
    url = str(getattr(page, "url", "") or "")
    seen = getattr(adapter, "_notice_modal_closed", None)
    if not isinstance(seen, set):
        seen = adapter._notice_modal_closed = set()
    if url in seen:
        return False
    try:
        label = str(page.evaluate(_NOTICE_MODAL_JS) or "")
        if not label:
            return False
        # A confirmation may be stacked (the same policy dialog opened twice):
        # up to three per page; a plain notice is closed once.
        confirms = adapter.__dict__.setdefault("_notice_confirms", {})
        if re.fullmatch(r"(?i)confirm|bestätigen|bekræft|bevestigen|confirmer|onayla|accept|i agree|agree|ok", label.strip()):
            confirms[url] = int(confirms.get(url, 0)) + 1
            if confirms[url] >= 3:
                seen.add(url)
        else:
            seen.add(url)
        page.locator('[data-eaa-notice-close="1"]').first.click(timeout=3_000)
        page.wait_for_timeout(600)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "action.close_notice_modal")
        return False
    print(f"      [ACTION] açık bilgi penceresi kapatıldı: {label[:60]}")
    obs.event("action.notice_modal_closed", label=label[:80])
    return True
