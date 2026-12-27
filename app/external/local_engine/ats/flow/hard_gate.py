"""The last gate before anything is pressed: what does the RENDERED page say?

Deliberately independent of ``extract_fields`` and of every AI judgement.  The
extractor reads a form the way this engine models one; a framework can disagree
with that model and still refuse the submit.  So this asks the page itself --
native validity, visible required-validation text, empty required controls --
and no final action may be discovered or clicked while it answers back.

One bounded recovery pass is allowed when it does: an ordered re-fill first,
and an AI audit only because a real blocker exists, never speculatively.  If
the page still refuses afterwards, the tab goes to the applicant with the
blockers named.
"""

from __future__ import annotations

from typing import Any

from ..... import obs
from ...exceptions import ManualCheckpoint
from .outcome import PhaseResult, carry_on, restart

NAME = "hard_gate"


def applies(run: Any) -> bool:
    return run.form_is_open


def _false_legal_answers(adapter: Any) -> list[str]:
    """Labels whose CURRENT value claims a standing the applicant lacks."""
    from ...form_engine.answer_selection import _false_legal_claim

    found: list[str] = []
    try:
        fields = adapter.form.extract_fields()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "hard_gate.legal_audit_extract")
        return found
    for field in fields:
        value = str(getattr(field, "value", "") or "").strip()
        if not value or field.kind in {"file", "password"}:
            continue
        try:
            if _false_legal_claim(adapter.form, field, value):
                found.append(str(field.label or field.key)[:80])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "hard_gate.legal_audit")
    return found


_DIGITS_ONLY: set[tuple[str, str]] = set()
_DIGITS_TEXT_JS = """e => { let u = e; for (let i = 0; i < 5 && u.parentElement; i++) { u = u.parentElement;
  if ([...u.querySelectorAll('input:not([type=hidden]),textarea')].some(x => x !== e && x.getAttribute('aria-hidden') !== 'true')) break;
  const t = u.innerText || ''; if (/digit|number|ziffer|zahl/i.test(t)) return t; } return ''; }"""


def digits_only_box(box: Any, job_id: str = "", label: str = "") -> bool:
    """The box's own block says "Only digits are allowed" (or said so before in this job)."""
    import re

    key = (job_id, label.strip())
    if label and key in _DIGITS_ONLY:
        return True
    said = str(box.evaluate(_DIGITS_TEXT_JS) or "")
    if not re.search(r"\b(?:only (?:digits|numbers)|(?:digits|numbers) only|nur (?:ziffern|zahlen))\b", said, re.I):
        return False
    if label:
        _DIGITS_ONLY.add(key)
    return True


#: Marks the lists that hold an answer under their own "Select a value" error.
_REFUSED_CHOICES_JS = r"""() => {
  const out = [];
  document.querySelectorAll('[data-eaa-reselect]').forEach(e => e.removeAttribute('data-eaa-reselect'));
  for (const el of document.querySelectorAll('input[role=combobox][aria-invalid=true][aria-describedby]')) {
    const said = el.getAttribute('aria-describedby').split(/\s+/)
      .map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
    if (!String(el.value || '').trim() || !/\b(?:select|choose) an? (?:value|option|answer)\b/i.test(said)) continue;
    el.setAttribute('data-eaa-reselect', String(out.length));
    out.push(el.value.trim());
  }
  return out;
}"""


def _reselect_refused_choices(adapter: Any) -> None:
    """A list that shows "No" under "Error: Select a value" is answered afresh.

    Microsoft (Eightfold) held the answer, yet kept the error and refused the
    submit; picking the same row again changed nothing, another row and then the
    right one cleared it (2026-12-27). The box must end on its own answer.
    """
    page = adapter.page
    try:
        held = list(page.evaluate(_REFUSED_CHOICES_JS) or [])[:4]
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "hard_gate.refused_choices")
        return
    for index, answer in enumerate(held):
        box = page.locator(f'[data-eaa-reselect="{index}"]').first

        def pick(right: bool) -> None:
            box.click(timeout=3_000)
            page.wait_for_timeout(350)
            rows = page.locator(f'[id="{box.get_attribute("aria-controls") or ""}"] [role=option]')
            if not rows.count():
                rows = page.locator("[role=option]:visible")
            texts = [" ".join(t.split()) for t in rows.all_inner_texts()]
            at = next(i for i, t in enumerate(texts) if t and (t == answer) is right)
            rows.nth(at).click(timeout=3_000)
            page.wait_for_timeout(350)

        try:
            pick(False)
            pick(True)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "hard_gate.reselect")
        try:
            now = box.input_value(timeout=1_500).strip()
            if now != answer:
                pick(True)
                now = box.input_value(timeout=1_500).strip()
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "hard_gate.reselect_check")
            now = ""
        obs.event("hard_gate.choice_reselected", answer=answer[:60], now=now[:60])
        if now != answer:
            raise ManualCheckpoint(
                f"Liste cevabı geri yazılamadı: {answer[:60]}", code="choice_left_on_wrong_row", recoverable=False)
        print(f"      [HARD-GATE] hata altında kalan liste yeniden seçildi: {answer[:60]}")


def _digits_where_refused(adapter: Any) -> None:
    """A refused "41500 EUR" goes back in as "41500".

    TÜV Rheinland's salary box says only "Please enter a valid salary."; the
    same text was submitted three times (2026-12-12). Only a number followed or
    preceded by a currency is touched, and only while the box is refused.
    """
    import re

    for box in adapter.page.locator("input[aria-invalid='true']:not([type=tel]),textarea[aria-invalid='true']").all()[:8]:
        try:
            value = str(box.input_value(timeout=500) or "").strip()
            hit = re.fullmatch(r"(?:[A-Z]{3}|[€$£])?\s*(\d[\d.,' ]*\d)\s*(?:[A-Z]{3}|[€$£])?", value)
            if not hit and value and digits_only_box(box):
                # Deel: "Only digits are allowed" under "41,500 EUR gross per year (about ...)".
                hit = re.match(r"\D{0,12}(\d[\d.,']*\d)", value)
            if not hit or hit.group(1) == value:
                continue
            digits = re.sub(r"[.,]\d{2}$", "", hit.group(1))
            digits = re.sub(r"\D", "", digits)
            box.fill(digits, timeout=1500)
            box.press("Tab")
            adapter.page.wait_for_timeout(300)
            print(f"      [HARD-GATE] '{value}' reddedildi; yalnız rakam yazıldı: {digits}")
            obs.event("hard_gate.digits_only", value=value[:40], digits=digits)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "hard_gate.digits_only")


def _password_pair_restored(adapter: Any) -> None:
    """Both boxes of a registration password hold the portal's stored one.

    SuccessFactors re-draws the page after a refused Apply or an accepted
    privacy notice and puts its own mask into the password boxes; only one was
    typed again and Apply was refused for "Retype Password" (PartnerRe,
    2026-12-22).
    """
    try:
        boxes = [b for b in adapter.page.locator("input[type=password]").all()[:4] if b.is_visible()]
        if len(boxes) != 2:
            return
        stored = str(adapter.form.answer_engine.profile.credentials_for(str(adapter.page.url or "")).get("password") or "")
        held = [str(b.input_value(timeout=500) or "") for b in boxes]
        if not stored or stored not in held or held[0] == held[1]:
            return
        for box, value in zip(boxes, held):
            if value != stored:
                box.fill(stored, timeout=1500)
                box.press("Tab")
        adapter.page.wait_for_timeout(300)
        print("      [HARD-GATE] iki parola kutusu farklıydı; ikisi de kayıtlı parolaya getirildi")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "hard_gate.password_pair")


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    _password_pair_restored(adapter)
    # NO FALSE LEGAL ANSWER LEAVES THE PAGE, WHOEVER WROTE IT. SuccessFactors
    # (Swiss Re) restored "Are you authorized/eligible to work in the job
    # location? Yes" from the candidate profile; the ordered fill stopped at
    # an earlier field and never re-read it (2026-11-17). Every visible value
    # is audited before any Next/Submit: one re-fill, else stop.
    lies = _false_legal_answers(adapter)
    if lies:
        print("      [LEGAL-AUDIT] yanlış hukuki cevap sayfada: " + ", ".join(lies[:4]) + "; yeniden dolduruluyor")
        obs.event("legal_audit.false_value", level="WARNING", labels="; ".join(lies)[:300])
        try:
            adapter.form.fill_visible_form()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "hard_gate.legal_refill")
        lies = _false_legal_answers(adapter)
        if lies:
            raise ManualCheckpoint(
                "Gönderim durduruldu: sayfadaki hukuki statü cevabı doğru değil: " + ", ".join(lies[:4]),
                code="false_legal_answer", recoverable=False,
            )
    # HARD FINAL DOM GATE. This is intentionally independent from
    # extract_fields()/AI semantics: no final action discovery or click
    # is allowed while the rendered page still contains required blanks
    # or visible required-validation errors.
    # A FILLED BOX STILL MARKED INVALID IS ASKED TO RE-VALIDATE. Hirebridge
    # (ASP.NET postback + FormValidation): the start date held "11/17/2026"
    # under a stale "Required" and Submit stayed disabled (2026-11-17). An
    # input event on a box that already holds its value re-runs the check.
    try:
        refreshed = int(adapter.page.evaluate(r"""() => {
          let n = 0;
          const bad = el => el.getAttribute('aria-invalid') === 'true'
            || !!document.querySelector(`[data-fv-for="${(el.name || '').replace(/"/g, '\\"')}"][data-fv-result="INVALID"]`);
          for (const el of document.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]),textarea')) {
            if (!String(el.value || '').trim() || !bad(el)) continue;
            for (const t of ['input', 'change', 'blur']) el.dispatchEvent(new Event(t, {bubbles: true}));
            n += 1;
          }
          return n;
        }""") or 0)
        if refreshed:
            _digits_where_refused(adapter)
            print(f"      [HARD-GATE] dolu ama geçersiz işaretli {refreshed} kutu yeniden doğrulatıldı")
            adapter.page.wait_for_timeout(400)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "hard_gate.revalidate_filled")
    _reselect_refused_choices(adapter)
    hard_issues = adapter.form.hard_required_dom_issues()
    hard_issues.extend(adapter.form.application_coverage_issues())
    hard_issues = list(dict.fromkeys(x for x in hard_issues if x))
    if hard_issues:
        print(
            "      [HARD-GATE] required DOM issues before submit: "
            + ", ".join(hard_issues[:8])
        )

        # One bounded recovery pass: deterministic ordered fill first,
        # then AI audit only because a real blocker exists.
        try:
            recovered = adapter.form.fill_visible_form(max_fields=48)
            if recovered:
                adapter.mark_progress()
        except ManualCheckpoint:
            raise
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "run")

        adapter.clear_marketing()
        adapter.form.accept_future_opportunity_opt_ins()
        adapter.form.accept_privacy_dialog()
        adapter.form.accept_required_consents()

        if run.preflight.get("skipped"):
            hard_audit = adapter.ai_preflight_state("hard_required_gate")
        else:
            hard_audit = dict(run.preflight)
            hard_audit["reused_coverage_map"] = True
            print("      [AI-AUTOPILOT] hard gate reused coverage analysis")
        if int(hard_audit.get("repairs") or 0):
            adapter.mark_progress()

        hard_issues = adapter.form.hard_required_dom_issues()
        hard_issues.extend(adapter.form.application_coverage_issues())
        hard_issues = list(dict.fromkeys(x for x in hard_issues if x))
        # THE PAGE MAY SAY WHY IT CANNOT BE SENT. CVWarehouse (Antwerp Space)
        # prints "You already have a ... profile with email address ... use
        # 'I have applied before' and login" over the form; filling it again
        # never helps, signing in does.
        if hard_issues:
            from .submit import _sign_in_if_account_exists

            if _sign_in_if_account_exists(adapter):
                return restart("hesap zaten vardı; giriş yapıldı, form yeniden okunacak")
        if hard_issues:
            raise ManualCheckpoint(
                "Final Submit bloke edildi; doldurulmamış/zorunlu alanlar: "
                + ", ".join(hard_issues[:10]),
                code="hard_required_fields_remaining",
            )

    return carry_on()
