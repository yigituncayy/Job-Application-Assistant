"""Is this button a next step, or the end of the application?

Getting this wrong is the most expensive mistake the engine can make, in both
directions: press a Submit while a required field is blank and the employer
receives a broken application; refuse a real Submit and the run stops one click
from finished.

So the answer is built from the CONTROL and from the PAGE, never from the label
alone:

* an explicit Submit word, or a type=submit inside a form -> a hard submit;
* a bare "Apply" -> the end only if THIS page actually held the application.
  Infoniqa's applyBy.do offers "Apply with online application form / Prefill
  with CV / Apply with WhatsApp"; its only controls are a CV upload and the
  page's own language selector. A document is not an answer and neither is a
  locale switcher, so that "Apply" is a route, not a send -- and reading it as
  a send cost 24 seconds of verifying a submission that never happened while
  the real form sat on screen behind the wait;
* nothing may be submitted before a form has been processed at all;
* a submit is refused outright while the rendered page still shows required
  blanks, unless the success detector says the application is already in --
  confirmation pages carry newsletter forms of their own.

Config can also withhold the final click entirely, which is a policy answer and
not a failure.
"""

from __future__ import annotations

import re
from typing import Any

from ...action_words import is_next, is_submit
from ...exceptions import ManualCheckpoint
from ...models import SubmissionResult
from ...probe.lazy_regions import load_deferred_regions
from ..... import obs
from .outcome import PhaseResult, carry_on, restart

NAME = "transition"


def draft_summary(page: Any) -> bool:
    """A read-only summary of an application: three or more sections to "Edit"."""
    try:
        return bool(page.evaluate(r"""() => {
          const said = e => [e.innerText, e.getAttribute('title'), e.getAttribute('aria-label')].join(' ');
          const edits = [...document.querySelectorAll('a,button,[role=button]')].filter(e =>
            /^\s*edit\b/i.test(said(e)) && e.getBoundingClientRect().height > 2);
          const text = (document.body.innerText || '').slice(0, 60000);
          return edits.length >= 3 || (edits.length > 0
            && /\breview (?:and|&) submit\b|information will be submitted/i.test(text));
        }"""))
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "transition.draft_summary")
        return False


def applies(run: Any) -> bool:
    """Only with a control in hand."""
    return run.action is not None


def execute(run: Any) -> PhaseResult | SubmissionResult:
    adapter = run.adapter
    action = run.action
    label = run.action_label = adapter._action_label(action)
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
    # A BARE "SAVE" IN A POP-UP KEEPS THE POP-UP. isolved's "update your contact
    # information" card was taken for the send and the job ended UNCONFIRMED
    # before its first step (2026-12-27).
    if implicit_submit and re.fullmatch(r"(?i)\W*(?:save|ok|update|speichern|enregistrer|guardar|salva|opslaan|kaydet)\W*", str(label or "")):
        try:
            if action.evaluate(
                "el => { const s = window.__EAA && window.__EAA.surface ? window.__EAA.surface() : null;"
                " return Boolean(s && s.contains(el)) || Boolean(el.closest('[role=dialog],[aria-modal=true],.modal,.modal-dialog')); }"
            ):
                implicit_submit = False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "transition.save_in_dialog")
    # THE SITE'S OWN NAME FOR ITS BUTTON, AND THE SHARED VOCABULARY. The
    # regex below is English/Turkish/German-absenden only; Workday de-DE's
    # "Übermitteln" (data-automation-id="pageFooterSubmitButton") passed as a
    # step advance, so a --watch run that must stop before the send pressed it.
    site_submit = False
    try:
        site_submit = bool(action.evaluate(
            "el => /submit/i.test(el.getAttribute('data-automation-id') || '')"
            " && !/next|continue/i.test(el.getAttribute('data-automation-id') || '')"
        ))
    except Exception:
        site_submit = False
    # "Confirm" on a stored application is its send (action.py, Wesco).
    confirming = bool(getattr(adapter, "_confirming_pending", False)) and label.strip().casefold() == "confirm"
    hard_submit = site_submit or confirming or (is_submit(label) and not explicit_transition) or implicit_submit or bool(re.search(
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
        field for field in run.substantive_before
        if field.kind != "file" and not adapter._is_page_language_selector(field)
        # A job-alert widget is the site's, not the application's: Capgemini's
        # "frecuencia ... para recibir una alerta" (prefilled 7) made its job
        # page's "Enviar candidatura ahora" a final submit (2026-11-12).
        and not re.search(r"(?i)\b(?:alert\w*|alerta\w*|benachrichtigung\w*|newsletter|job agent|jobagent)\b",
                          str(getattr(field, "label", "") or ""))
    ]
    # WHAT THE ENGINE WROTE ON THIS PAGE COUNTS TOO. SuccessFactors (Beyond
    # Gravity, 2026-10-07) opened with its sections shut: the step started on
    # a CV card and a language picker, 15 questions were answered after the
    # sections opened, and the final "Apply" was read as a route chooser --
    # the application went out without the review stop.
    if not answer_bearing_before:
        written = [
            key for key, value in dict(getattr(adapter.form, "_completed_operations", {}) or {}).items()
            if str(value or "").strip() and not str(value).lower().endswith((".pdf", ".docx", ".doc"))
        ]
        if written:
            answer_bearing_before = list(run.substantive_before) or [None]
    submit_like = run.form_started and (
        hard_submit or (apply_like and run.qualified_form and bool(answer_bearing_before))
    )
    # A REVIEW PAGE AFTER A RE-ANALYSIS IS STILL THIS APPLICATION. Hamburg
    # Wasser's "Überprüfen & Abschicken" led to a summary with only
    # "Bewerbung einreichen"; the recovery restarted the run there, so
    # form_started was False although every answer had been written.
    wrote_this_job = any(
        str(value or "").strip()
        for value in dict(getattr(adapter.form, "_completed_operations", {}) or {}).values()
    )
    # A "SEND APPLICATION" ON A PAGE WITH NOTHING TO SEND IS THE ENTRY. Capgemini's
    # job page says "Enviar candidatura ahora"; pressed as the final submit it
    # opened the form and the job ended UNCONFIRMED with nothing sent
    # (2026-11-12).
    # ...unless it is the summary of a saved draft: Taleo reopens a draft at
    # "Review and Submit", this run writes nothing, and the press went out as a
    # plain Next, past every final check (2026-12-25).
    if submit_like and not answer_bearing_before and not wrote_this_job and not draft_summary(adapter.page):
        submit_like = False
    # "Upload Files" stores a document; the send comes steps later (isolved:
    # the job ended UNCONFIRMED on its second of eight steps, 2026-12-27).
    if submit_like and re.fullmatch(r"(?i)\W*upload(?: (?:your |the )?(?:files?|documents?|resume|cv))?\W*", str(label or "")):
        submit_like = False
        hard_submit = False
    # A START BOX OF NAME + EMAIL UNDER AN "APPLY NOW" IS THE ENTRY. Workwolf
    # (Lynn Rodens): "Start Application" = First name / Last name / Email +
    # "Apply now!"; the rescued contact values were not receipts, so the
    # press was refused as a submit before the form and the job dropped
    # (2026-12-20).
    contact_start = bool(apply_like) and all(
        re.search(r"(?i)\b(?:first|last|given|family|full|sur)?\s*name\b|e-?mail|phone|mobile",
                  str(getattr(field, "label", "") or ""))
        for field in run.substantive_before
    )
    if hard_submit and not run.form_started and contact_start and not wrote_this_job:
        submit_like = False
    elif hard_submit and not run.form_started and wrote_this_job:
        submit_like = True
    elif hard_submit and not run.form_started:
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
            controls=len(run.substantive_before),
            url=str(getattr(adapter.page, "url", ""))[:300],
        )
    if submit_like and load_deferred_regions(adapter.page):
        # A GATE CANNOT JUDGE A FORM THAT HAS NOT ARRIVED. Teamtailor's job
        # page carries two formless "Enviar solicitud" buttons of its own
        # while the application waits in a lazy frame; with that frame
        # unloaded the page had no required blank to find, this gate passed,
        # and Submit was next. Load it and read the step again.
        obs.event("submit_gate.lazy_region", label=str(label)[:80])
        return restart("gönderimden önce geç yüklenen form bölgesi yüklendi; adım yeniden okunuyor")
    if submit_like:
        # The final gate reads a page that has stopped changing. UltiPro
        # (Germain) drew Submit before its question block: read at once the
        # gate found no blank and five required questions went out empty.
        from .hydration import _settle_after_upload

        _settle_after_upload(adapter, budget_s=3.0, interval_ms=300)
        last_dom_issues = adapter.form.hard_required_dom_issues()
        last_dom_issues.extend(adapter.form.application_coverage_issues())
        last_dom_issues = list(dict.fromkeys(x for x in last_dom_issues if x))
        if last_dom_issues:
            # An already-finished application can still show required
            # fields: confirmation pages carry newsletter and
            # talent-pool forms of their own. Observed live - the page
            # said "Thanks for applying" while this gate stopped the
            # run over a marketing checkbox underneath it. Remaining
            # fields are only a blocker while the application is
            # unfinished, so ask the success detector first.
            evidence = adapter.success_evidence(submitted=run.submitted_once)
            if evidence.confirmed:
                print(
                    "      [SUBMIT-GATE] başvuru zaten onaylanmış; "
                    "sayfadaki diğer formun zorunlu alanları yok sayıldı: "
                    + ", ".join(last_dom_issues[:4])
                )
                adapter._last_success_evidence = evidence
                return SubmissionResult(
                    "SUBMITTED", "Başarı ekranı doğrulandı."
                )
            # A QUESTION THE FILL NEVER SAW IS NOT A QUESTION IT FAILED.
            #
            # softgarden reveals "Zusaetzliche Fragen" under the contact block
            # once that block is valid. The fill had already worked the six
            # fields it was given, coverage and hard_gate passed, and this
            # gate -- run after the action search -- found the new required
            # "Sind Sie bereit ... vor Ort ... zu arbeiten?" radio and handed a
            # nearly finished application to a human. Refill the step instead;
            # only the SAME blockers surviving a refill go to the applicant.
            signature = tuple(sorted(str(x).casefold() for x in last_dom_issues))
            if run.submit_gate_refills < 2 and signature != run.submit_gate_issues:
                run.submit_gate_refills += 1
                run.submit_gate_issues = signature
                obs.event(
                    "submit_gate.refill",
                    issues=[str(x)[:120] for x in last_dom_issues[:6]],
                    attempt=run.submit_gate_refills,
                )
                return restart(
                    "Submit öncesi yeni cevapsız alan: "
                    + ", ".join(last_dom_issues[:4]) + "; adım yeniden dolduruluyor"
                )
            raise ManualCheckpoint(
                "Submit güvenlik kapısı: sayfada hâlâ zorunlu alan var: "
                + ", ".join(last_dom_issues[:10]),
                code="hard_required_fields_remaining",
            )
    auto_submit = bool(
        adapter.config.get(
            "runtime",
            "auto_submit_supported_sites" if adapter.name != "generic" else "auto_submit_unknown_sites",
            adapter.name != "generic",
        )
    )
    if submit_like and not auto_submit:
        raise ManualCheckpoint(
            "Final gönderim config nedeniyle manuel bırakıldı.",
            code="final_submit_manual",
        )
    if submit_like and run.ai_blocked:
        raise ManualCheckpoint(
            f"AI pre-flight somut bir blocker buldu: {run.final_audit.get('reason') or run.final_audit.get('blockers')}",
            code="ai_preflight_blocked",
        )

    run.submit_like = submit_like

    return carry_on()
