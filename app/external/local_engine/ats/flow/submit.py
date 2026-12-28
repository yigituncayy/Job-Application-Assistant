"""Pressing it, and finding out what happened.

The click is the point of no return for a step: every locator read before it is
stale afterwards, and a final Submit cannot be re-examined at all.  So the last
thing before the press is a full-page capture of what the employer is about to
receive -- that record is how three wrong answers were found that the log had
reported as OK.

After a final Submit there are four possible worlds, checked in the order that
costs least to be wrong about:

1. the server rendered a validation error -> focus it, repair, stay on the
   step. Never press Submit again against a form the server just rejected;
2. a challenge mounted over the form -> the applicant owns the tab;
3. success is confirmed -> done, with the evidence recorded;
4. nothing conclusive -> re-enter once so conditional fields can hydrate,
   without hammering the button.

The error poll breaks the moment the page navigates or the form empties: a
submit that worked has no error to find, and waiting out the full loop cost a
second and a half of sleeping plus eight security scans on every successful
application.
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path
from typing import Any

from ..... import obs
from ...dom_utils import _captcha_solution_present
from ...exceptions import ManualCheckpoint
from ...models import SubmissionResult
from ...utils import normalize_text
from .outcome import PhaseResult, carry_on, phone_format_retried, repeated_click, restart

NAME = "submit"


#: The captions of a certificate entry on a read-only review page.
_CERT_CAPTION = re.compile(
    r"(?i)(?:licen[cs]ure|licen[cs]e|certificat\w*)(?: ?/ ?(?:licen[cs]\w*|certificat\w*))?(?: (?:name|number|type|id))?|"
    r"number ?/ ?id|issu(?:ing|ed by)\b.{0,24}|issuer|(?:issue|expir\w*|expiry|effective)(?: date)?|date (?:issued|received)|"
    r"location|country|region|province.{0,10}|edit|remove.{0,24}|add .{0,30}|[-|*:]*"
)
_CERT_OWNER = re.compile(r"(?i)(number ?/ ?id|(?:licen[cs]e|certificat\w*) (?:number|id|name)|issuing (?:organi[sz]ation|authority|body|agency)|issuer)\W*")


def false_certificate_on_review(text: str, profile: dict[str, Any] | None) -> str:
    """A certificate the page is about to state for an applicant who holds none.

    A SAVED DRAFT REOPENS AT ITS LAST PAGE. Taleo kept the certificate block an
    earlier run had filled wrongly, a later run landed straight on "Review and
    Submit", and it was sent with it: the block's own page, where the row rules
    clear it, was never opened (2026-12-25).
    """
    if [c for c in list((profile or {}).get("certifications") or []) if c]:
        return ""
    lines = [re.sub(r"\s+", " ", line).strip() for line in str(text or "").splitlines()]
    lines = [line for line in lines if line]
    if not any(re.fullmatch(r"(?i)issuing (?:organi[sz]ation|authority|body|agency)\W*|issuer\W*", line) for line in lines):
        return ""
    for here, after in zip(lines, lines[1:]):
        if _CERT_OWNER.fullmatch(here) and not _CERT_CAPTION.fullmatch(after) and len(after) <= 120 \
                and not re.fullmatch(r"(?i)\W*|n/?a|none|not (?:specified|applicable)|optional|required", after):
            return f"{here}: {after}"
    return ""


def _reopen_certificate_section(adapter: Any) -> bool:
    """Press the review page's own "Edit" of the certificate section, twice at most.

    There the row rules find the block and remove it (Targa, 2026-12-25).
    """
    tries = int(getattr(adapter, "_certificate_edits", 0) or 0)
    if tries >= 2:
        return False
    adapter._certificate_edits = tries + 1
    try:
        marked = adapter.page.evaluate(r"""() => {
          document.querySelectorAll('[data-eaa-cert-edit]').forEach(n => n.removeAttribute('data-eaa-cert-edit'));
          const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
          const edits = [...document.querySelectorAll('a,button,[role=button]')].filter(e => {
            const name = clean([e.innerText, e.getAttribute('title'), e.getAttribute('aria-label')].join(' '));
            return /\bedit\b/i.test(name) && /certif|licen[cs]/i.test(name) && name.length < 160
              && e.getBoundingClientRect().height > 2;
          });
          if (edits.length !== 1) return '';
          edits[0].setAttribute('data-eaa-cert-edit', '1');
          return clean(edits[0].getAttribute('title') || edits[0].innerText);
        }""")
        if not marked:
            return False
        adapter.page.locator('[data-eaa-cert-edit="1"]').first.click(timeout=4_000)
        adapter.page.wait_for_timeout(2_500)
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "submit.reopen_certificate")
        return False
    print(f"      [SUBMIT-GATE] kayıtta olmayan sertifika; bölüm düzeltiliyor: {str(marked)[:90]}")
    adapter.mark_progress()
    return True


def _stated_false_certificate(adapter: Any) -> str:
    try:
        from ...dom_utils import page_text

        stated = false_certificate_on_review(
            page_text(adapter.page), getattr(adapter.form, "profile_data", None))
        # While its boxes are still editable the row rules own the block.
        if stated and any(re.search(r"(?i)\bissu(?:ing|er)\b|licen[cs]ure|number ?/ ?id", str(f.label or ""))
                          for f in adapter.form.extract_fields()):
            return ""
        return stated
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "submit.false_certificate")
        return ""


def _question_keys(adapter: Any) -> set[tuple[str, str]]:
    try:
        return {
            (str(f.kind or ""), normalize_text(f.label))
            for f in adapter.form.extract_fields()
        }
    except Exception:  # noqa: BLE001 - unreadable page: no evidence either way
        return set()


def _new_questions(adapter: Any, before: set[tuple[str, str]] | None) -> list[str]:
    """Unanswered questions the click brought onto the page.

    A SUBMIT IS A SUBMIT ONLY IF THE FORM GOES AWAY. GetHired's "Apply Now"
    took the CV and e-mail, then rendered "Complete Your Account" (First
    Name, Last Name, Phone, Password, Continue) on the same URL. Nothing was
    marked required, so no validation fired; the engine waited out the
    confirmation timeout, called the changed page a probable success and
    left the application unfinished. New questions after the press mean the
    press was a Next.
    """
    if before is None:
        return []
    try:
        fields = adapter.form.extract_fields()
    except Exception:  # noqa: BLE001
        return []
    return [
        str(f.label or f.kind)
        for f in fields
        if (str(f.kind or ""), normalize_text(f.label)) not in before
        and not f.answered
        and f.kind not in {"file", "hidden"}
    ]


def _page_changed_under_the_fill(adapter: Any, now: set[tuple[str, str]] | None) -> bool:
    """The page at Submit is not the page that was filled.

    UltiPro drew its questions a second after "Save and continue": the engine
    had read the page it was leaving, found it complete and pressed Submit over
    six untouched questions (2026-12-26). Once per page: read it again.
    """
    worked = getattr(adapter.form, "_questions_worked_on", None)
    if not worked or not now:
        return False
    if len(now & worked) * 2 >= len(now):
        return False  # mostly the same questions
    unseen = _new_questions(adapter, worked)
    token = frozenset(now)
    if len(unseen) < 2 or getattr(adapter, "_reread_before_submit", None) == token:
        return False
    adapter._reread_before_submit = token
    obs.event("submit.page_changed_under_fill", questions=unseen[:6])
    print(f"      [SUBMIT] sayfa doldurmadan sonra değişmiş; {len(unseen)} yeni soru okunuyor")
    return True


_LOCKED_REVIEW_JS = r"""(label) => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const seen = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const back = /^(edit|change|modify|back|go back|bearbeiten|ändern|zurück|modifier|retour|modifica|indietro|editar|volver|edytuj|wstecz|düzenle|geri)$/i;
  for (const form of document.querySelectorAll('form')) {
    const boxes = [...form.querySelectorAll('input,textarea,select')].filter(el => seen(el)
      && !/^(hidden|submit|button|image|reset|checkbox|radio|file)$/i.test(el.type || ''));
    const locked = boxes.filter(el => (el.matches(':disabled') || el.readOnly) && clean(el.value));
    if (locked.length < 3 || boxes.some(el => !el.matches(':disabled') && !el.readOnly)) continue;
    const presses = [...form.querySelectorAll('button,input[type="submit"],a,[role="button"]')].filter(seen);
    const send = presses.filter(el => clean(el.innerText || el.value).toLowerCase() === clean(label).toLowerCase()
      && !el.matches(':disabled') && el.getAttribute('aria-disabled') !== 'true' && el.getAttribute('aria-busy') !== 'true');
    if (send.length !== 1 || !presses.some(el => back.test(clean(el.innerText || el.value)))) continue;
    document.querySelectorAll('[data-eaa-review-send]').forEach(el => el.removeAttribute('data-eaa-review-send'));
    send[0].setAttribute('data-eaa-review-send', '1');
    return true;
  }
  return false;
}"""


def _send_from_locked_review(adapter: Any, label: str) -> bool:
    """The first press only showed the answers back, locked, over a second button.

    Reply: "Apply now" -> "Application Step #2", every box disabled, "Apply now"
    and "Edit" below; read as the send, the application never left (2026-12-26).
    A form that locks itself WHILE sending has no Edit and a dead button; the
    page must also stand still for two seconds.
    """
    page = adapter.page
    try:
        if not label or not page.evaluate(_LOCKED_REVIEW_JS, label):
            return False
        url = str(page.url or "")
        page.wait_for_timeout(2_000)
        if str(page.url or "") != url or not page.evaluate(_LOCKED_REVIEW_JS, label):
            return False
        print(f"      [SUBMIT] cevaplar kilitli bir inceleme adımında gösterildi; oradaki '{label}' basılıyor")
        obs.event("apply.locked_review_send", label=label[:80])
        page.locator('[data-eaa-review-send="1"]').first.click(timeout=5_000)
        page.wait_for_timeout(700)
        return True
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.locked_review")
        return False


REVIEW_FILE = Path("data/external_runtime/submit_review.txt")


def _form_was_reset(adapter: Any) -> bool:
    """Every typed box is blank again and the page complains about nothing.

    A refused form keeps what was typed (and says why); a form that was taken
    is cleared for the next applicant.
    """
    try:
        from .outcome import _complaint

        text = adapter.form._TEXT_LIKE_KINDS
        now = [f for f in adapter.form.extract_fields() if f.kind in text]
        named = [f for f in now if re.search(r"(?i)name|mail|phone|tel", str(f.label or ""))]
        return (len(named) >= 3 and not any(str(f.value or "").strip() for f in now)
                and not _complaint(adapter.page))
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.form_was_reset")
        return False


def _sign_in_if_account_exists(adapter: Any) -> bool:
    """The form says this e-mail already has an account: sign in instead.

    SuccessFactors (Sogeti) answers Apply with "Account Already Exists" over
    its own create-account fields, Frequentis with "Es gibt Personen mit
    diesen Informationen im System". Re-filling the form only repeats the
    rejection; the page's own sign-in link plus the stored password for this
    host is the way on (account_flow decides which password, once per host).
    """
    flow = getattr(adapter, "account_flow", None)
    if flow is None:
        return False
    try:
        text = flow._text()
    except Exception:  # noqa: BLE001
        return False
    if not flow.says_account_exists():
        return False
    url = str(getattr(adapter.page, "url", "") or "")
    try:
        email = str(flow._credentials().get("email") or "")
    except Exception:  # noqa: BLE001
        email = ""
    # Next time this portal is signed into before its form is filled.
    flow.registry.record(url, email, "exists")
    signed_in = flow.sign_in_via_page_link("hesap zaten var")
    if signed_in:
        adapter.mark_progress()
    return bool(signed_in)


def _operator_review(adapter: Any, run: Any) -> str:
    """Hold a final Submit until the operator has looked at the form.

    Off unless ``review_before_submit`` is set. The full-page shot was just
    written; the operator answers on the console (ENTER = send) or by writing
    send / :skip / :refill into REVIEW_FILE. Silence past the timeout skips:
    an unreviewed form is never sent by default in this mode.
    """
    if not run.submit_like or not adapter.config.get("runtime", "review_before_submit", False):
        return "send"
    timeout = int(adapter.config.get("runtime", "review_timeout_seconds", 1800) or 1800)
    try:
        REVIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
        REVIEW_FILE.write_text("", encoding="utf-8")
    except OSError as _obs_exc:
        obs.swallowed(_obs_exc, "_operator_review.clear")
    print(
        f"[REVIEW] Gönderim öncesi inceleme bekleniyor ({run.action_label}). "
        f"ENTER=gönder | {REVIEW_FILE}: send / :skip / :refill",
        flush=True,
    )
    obs.event("submit.review_wait", label=str(run.action_label or "")[:80])
    msvcrt = None
    if sys.platform.startswith("win"):
        try:
            import msvcrt  # type: ignore[no-redef]
        except ImportError:
            msvcrt = None
    deadline = time.monotonic() + max(30, timeout)
    while time.monotonic() < deadline:
        try:
            said = REVIEW_FILE.read_text(encoding="utf-8").strip().casefold()
        except OSError:
            said = ""
        if said:
            REVIEW_FILE.write_text("", encoding="utf-8")
            print(f"[REVIEW] karar: {said}", flush=True)
            decided = getattr(adapter, "on_review_decided", None)
            if callable(decided):
                decided()
            # The operator's review is not a stall: askblue was dropped as
            # "120 saniye ilerlemedi" the moment "send" was given.
            try:
                adapter.mark_progress()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_operator_review.progress")
            return said
        try:
            if msvcrt is not None and msvcrt.kbhit() and msvcrt.getwch() in (chr(13), chr(10)):
                print("[REVIEW] karar: send (ENTER)", flush=True)
                return "send"
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_operator_review.console")
            msvcrt = None
        # Keep Playwright's event loop pumping while we wait.
        adapter.page.wait_for_timeout(500)
    print("[REVIEW] süre doldu; gönderilmedi", flush=True)
    return ":skip"


def applies(run: Any) -> bool:
    """A control was chosen and classified; press it."""
    return run.action is not None


def execute(run: Any) -> PhaseResult | SubmissionResult:
    adapter = run.adapter
    action = run.action
    step = run.step
    # ASKED ON EVERY PRESS, NOT ONLY ON WHAT IS CALLED A SUBMIT: Targa's draft
    # went out through a press classified as Next.
    stated = _stated_false_certificate(adapter)
    if stated:
        obs.event("submit.false_certificate_held", level="WARNING", stated=stated[:160])
        if _reopen_certificate_section(adapter):
            return restart("inceleme sayfasındaki sahte sertifika bölümü düzeltmeye açıldı")
        raise ManualCheckpoint(
            "Gönderim tutuldu; kayıtta olmayan sertifika: " + stated[:200],
            code="truth_sweep_blocked", recoverable=False,
        )
    if run.submit_like:
        # Pre-step CAPTCHA checks are deliberately deferrable while the
        # application is being filled. At the final action boundary the
        # challenge becomes authoritative again and must be completed
        # by the user before any Submit click is attempted.
        adapter.check_security()
        # THE FINISHED FORM ANSWERS TO THE SAME GATES. Whatever path wrote a
        # value, a false statement is corrected here or the send is held.
        try:
            from ...form_engine.answer_selection import pre_submit_truth_sweep

            untrue = pre_submit_truth_sweep(adapter.form)
        except ManualCheckpoint:
            raise
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "submit.truth_sweep")
            untrue = []
        if untrue:
            raise ManualCheckpoint(
                "Gönderim tutuldu; yanlış ya da yersiz cevap düzeltilemedi: " + ", ".join(untrue)[:300],
                code="truth_sweep_blocked", recoverable=False,
            )
    else:
        # A WIZARD'S EARLIER PAGE IS NEVER SEEN AGAIN. AIG's saved draft kept a
        # wrong Yes on page 3; it counted as answered and only the last page was
        # re-read (2026-12-27). Corrected here, never a reason to stop.
        try:
            from ...form_engine.answer_selection import pre_submit_truth_sweep

            pre_submit_truth_sweep(adapter.form)
        except ManualCheckpoint:
            raise
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "next.truth_sweep")
    submit_before = adapter._snapshot() if run.submit_like else None
    questions_before = _question_keys(adapter) if run.submit_like else None
    if run.submit_like and _page_changed_under_the_fill(adapter, questions_before):
        return restart("gönderimden önce sayfa değişmiş; yeni soruları cevaplanacak")
    # WHAT THE EMPLOYER IS ABOUT TO RECEIVE.
    #
    # Everything after this click is either a new step or a sent
    # application, and neither can be re-examined afterwards. One
    # full-page shot of the finished form is the only record of what
    # was actually on screen at the moment it left -- and reading it
    # is how three wrong answers were found that the log reported as
    # ✓ (see "The log is not the page").
    # SOMEBODY ELSE'S LOGIN IS NEVER THE NEXT STEP. Indeed's auth page offered
    # "Continue with Apple" and it was pressed as Next (Digital Realty).
    from ...action_words import is_third_party_apply
    if is_third_party_apply(str(run.action_label or "")):
        obs.event("action.third_party_refused", label=str(run.action_label or "")[:120])
        raise ManualCheckpoint(
            f"Üçüncü taraf girişi ileri düğmesi değildir: {run.action_label}",
            code="third_party_login", recoverable=False,
        )
    # SOMEBODY ELSE'S PERMISSION SCREEN IS NOT A STEP. Genmab's upload card
    # sent the tab to Indeed ("Phenom Career Partner would like to access your
    # account"); "Allow" was read as the form's button and pressed, and the
    # filled application was lost. Step back to the application instead.
    try:
        consent_text = str(adapter.page.evaluate(
            "() => (document.body && document.body.innerText || '').slice(0, 4000)"
        ) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.oauth_probe")
        consent_text = ""
    if re.search(r"(?i)would like to access your account|is requesting (?:the following )?permissions|wants to access your|m[öo]chte auf (?:ihr|dein) konto zugreifen", consent_text) \
            and re.search(r"(?i)^(allow|authori[sz]e|grant|accept|continue|zulassen|erlauben|autoriser|permitir)\b", str(run.action_label or "").strip()):
        obs.event("action.oauth_grant_refused", label=str(run.action_label or "")[:80], url=str(adapter.page.url)[:200])
        print(f"      [GUARD] üçüncü taraf izin ekranı; '{run.action_label}' basılmıyor, geri dönülüyor")
        try:
            adapter.page.go_back(timeout=15_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "submit.oauth_back")
        return restart("oauth consent refused")
    if repeated_click(adapter, str(run.action_label or "")) and not phone_format_retried(
            adapter, str(run.action_label or "")):
        # A BOT CHECK HOLDS THE BUTTON, NOT A LOOP. Husky's Next stood still
        # three times behind Cloudflare Turnstile ("Turnstile widget not yet
        # rendered"); that is the person's step, like any CAPTCHA.
        # ...unless the page itself says what is wrong ("Start date must be earlier
        # than end date" under an invisible Turnstile, UltiPro 2026-12-20).
        from .outcome import _complaint
        said = _complaint(adapter.page)
        if said and not re.search(r"(?i)captcha|robot|human|verif", said):
            raise ManualCheckpoint(
                f"Site '{run.action_label}' basışını reddediyor: {said[:200]}",
                code="action_loop", recoverable=False,
            )
        if _captcha_widget_on_page(adapter.page):
            raise ManualCheckpoint(
                f"CAPTCHA/bot doğrulaması '{run.action_label}' düğmesini tutuyor; çözüp devam et.",
                code="captcha", recoverable=False,
            )
        # THE REGISTRATION SAID THE ACCOUNT EXISTS: sign in, do not press it again
        # (Fujitsu SuccessFactors "Email already exists", 2026-11-12).
        if _sign_in_if_account_exists(adapter):
            return restart("account exists; signed in")
        raise ManualCheckpoint(
            f"Aynı düğme aynı sayfada üçüncü kez: {run.action_label}; ilerleme yok",
            code="action_loop", recoverable=False,
        )
    if run.submit_like and _is_lever(adapter.page):
        # LEVER'S SEND IS THE PERSON'S TOO (user, 2026-10-19): its hCaptcha
        # opens after Submit, like Recruitee's.
        obs.event("apply.lever_left_for_person", url=str(adapter.page.url)[:200])
        raise ManualCheckpoint(
            "Lever: gönderim CAPTCHA'sı Submit'ten sonra açılıyor; form dolu, Submit + CAPTCHA sende.",
            code="captcha", recoverable=False,
        )
    if run.submit_like and _is_recruitee(adapter.page):
        # RECRUITEE'S SEND IS THE PERSON'S. Its invisible CAPTCHA opens only
        # after Send; pressed by the engine, the button spun forever and the
        # challenge never came back for the person (user, 2026-10-18: 21 such
        # forms, none sent). The filled form waits at Send like any CAPTCHA.
        obs.event("apply.recruitee_left_for_person", url=str(adapter.page.url)[:200])
        raise ManualCheckpoint(
            "Recruitee: gönderim CAPTCHA'sı Submit'ten sonra açılıyor; form dolu, Submit + CAPTCHA sende.",
            code="captcha", recoverable=False,
        )
    adapter._capture_before_transition(run.action_label, step, final=run.submit_like)
    waited_from = time.monotonic()
    decision = _operator_review(adapter, run)
    # The operator's reading time is not the engine's: [STEP-TIME] shows it apart.
    run.review_wait_s = float(getattr(run, "review_wait_s", 0.0) or 0.0) + (time.monotonic() - waited_from)
    if decision.startswith(":refill"):
        return restart("operatör yeniden doldurma istedi")
    if decision.startswith(":skip"):
        raise ManualCheckpoint(
            "Gönderim öncesi incelemede operatör gönderimi durdurdu.",
            code="operator_review_skip", recoverable=False,
        )
    # THE PAGE CAN MOVE ON WITHOUT US. A button no longer in the DOM was
    # re-rendered or already pressed -- by the applicant, while the engine was
    # busy -- and clicking the stale locator waited out every timeout it had.
    # Read the page again: it may be the next step, or the confirmation.
    try:
        vanished = not action.count()
    except Exception:  # noqa: BLE001 - cannot tell: press it as before
        vanished = False
    # ...BUT A RE-RENDERED BUTTON IS STILL THE SAME BUTTON. LHH redraws its
    # "CONTINUA" every few seconds; the stamped node was gone each time,
    # every step restarted and the job ended as "same button three times".
    # One visible, enabled control with the same words is that button.
    label = str(run.action_label or "").strip()
    if vanished and label and len(label) <= 60:
        try:
            twin = adapter.page.get_by_role(
                "button", name=re.compile(r"^\s*" + re.escape(label) + r"\s*$", re.I),
            )
            live = [twin.nth(i) for i in range(min(twin.count(), 4))
                    if twin.nth(i).is_visible() and twin.nth(i).is_enabled()]
            if len(live) == 1:
                action, vanished = live[0], False
                print(f"      [submit] '{label[:40]}' yeniden çizilmiş; aynı düğme yeniden bulundu")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "submit.vanished_twin")
    if vanished:
        obs.event(
            "action.vanished_before_click",
            label=str(run.action_label or "")[:80], submit_like=bool(run.submit_like),
        )
        return restart("buton tıklanmadan kayboldu; sayfa yeniden okunacak")
    _clear_cover(adapter, action)
    adapter.click_and_wait(action, f"{adapter.name} step {step}")
    if run.submit_like:
        run.submitted_once = adapter._submission_attempted = True
        labels = getattr(adapter, "_pressed_form_labels", None)
        if not isinstance(labels, set):
            labels = adapter._pressed_form_labels = set()
        labels.add(str(run.action_label or ""))
        obs.event("apply.submit_attempted", step=step, label=run.action_label)

    if run.submit_like and submit_before is not None:
        # Submit may reveal a reCAPTCHA/hCaptcha/Turnstile/slider puzzle
        # while leaving every original form field mounted. Stop before
        # validation scans or another loop can click Submit again.
        adapter.check_security()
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
            adapter.page.wait_for_timeout(180)
            adapter.check_security()
            # Before its content is read as "new questions": the same window
            # lists other openings, one was picked and nearly applied to.
            if _press_send_anyway(adapter.page):
                continue
            try:
                post_click_issues = adapter.form.validation_required_issues_all_scopes()
            except Exception:
                post_click_issues = []
            if post_click_issues:
                break
            try:
                moved = before_url and str(adapter.page.url or "") != before_url
                emptied = not adapter.form.extract_fields()
            except Exception:  # noqa: BLE001 - keep waiting if unsure
                moved = emptied = False
            if moved or emptied or _new_questions(adapter, questions_before):
                break
        # THE SITE'S HOME AFTER A SEND IS THE RECEIPT. UCalgary (Talemetry):
        # SUBMIT closed the dialog and the page went to careers.ucalgary.ca/;
        # its job filters ("All Types", "FA1") were read as the next step and
        # the engine filled the search (2026-12-21). Same host, the path now
        # the site root or a bare job list, after a sending label.
        if before_url:
            try:
                from urllib.parse import urlsplit
                from ...action_words import is_submit, sends_application
                was_u, now_u = urlsplit(before_url), urlsplit(str(adapter.page.url or ""))
                if (is_submit(str(run.action_label or "")) or sends_application(str(run.action_label or ""))) \
                        and (was_u.hostname or "").casefold() == (now_u.hostname or "").casefold() \
                        and was_u.path.rstrip("/") != now_u.path.rstrip("/") \
                        and re.fullmatch(r"(?i)/?(?:(?:[a-z]{2}(?:[-_][a-z]{2})?/)?(?:jobs?|careers?|search|job-search|stellen)?)?/?", now_u.path or "/"):
                    obs.event("apply.post_submit_home", label=str(run.action_label or "")[:80], url=str(adapter.page.url)[:160])
                    print(f"      [SUBMIT] '{run.action_label}' sonrası sitenin ana/ilan sayfasına dönüldü; gönderim sayıldı")
                    return SubmissionResult(
                        "SUBMITTED",
                        "Başvuru gönderildi; site gönderimden sonra ana sayfaya döndü.",
                        metadata={"success_reasons": ["returned_to_site_home_after_send"]},
                    )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "submit.post_submit_home")
        fresh = _new_questions(adapter, questions_before)
        # A PROCESSING OVERLAY OR A SERVER ERROR IS NOT THE NEXT STEP. Proximus
        # answered Submit with "Loading... Please wait while we process your
        # request" and "Error Could not insert the application OK"; both read
        # as new questions and Submit was pressed again (2026-11-06).
        fresh = [q for q in (fresh or []) if not re.search(
            r"(?i)\b(?:loading|please wait|processing|being processed|could not|cannot be|an error|error occurred)\b", str(q))]
        # THE PORTAL'S JOB SEARCH IS WHERE A FINISHED APPLICATION LANDS. Service
        # Global's "Submit Answer" went to the candidate home ("Search Jobs",
        # a "0 / 200" counter); read as the next step, the engine pressed
        # Refresh and Load More until the same-button guard stopped it.
        fresh = [q for q in fresh if not re.search(
            r"(?i)^\s*(?:\d+\s*/\s*\d+|search(?: jobs?| by .*)?|keywords?|stellensuche|jobsuche|buscar empleo|rechercher)\s*$",
            str(q))]
        # A SENT APPLICATION THAT ASKS FOR THE E-MAIL AGAIN IS OFFERING A PROFILE.
        # Dalux (HR-ON): "Send application" -> Email / First Name / Last Name /
        # Country / privacy + "Signup" on the receipt page. Read as the next
        # step, the run filled the talent-pool form and ended LOOP on an
        # application whose receipt mail arrived the same minute. Only an
        # unambiguous send label, and only a re-asked e-mail -- GetHired's
        # ambiguous "Apply Now" -> "Complete Your Account" stays a Next.
        if fresh:
            try:
                from ...action_words import sends_application
                if sends_application(str(run.action_label or "")) and any(
                    re.search(r"(?i)\be-?mail\b", str(q)) for q in fresh
                ) and not any(re.search(r"(?i)password|passwort|contrase|mot de passe", str(q)) for q in fresh):
                    obs.event("apply.post_submit_profile_form", label=str(run.action_label or "")[:80], new_fields=fresh[:8])
                    print(f"      [SUBMIT] '{run.action_label}' sonrası profil/bülten formu ({', '.join(fresh[:4])}); gönderim sayıldı")
                    fresh = []
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "submit.post_submit_profile_form")
        # A HANDOFF TO AN ATS IS THE NEXT STEP. Equinix's careers site takes
        # name + e-mail + a mailed code under "Apply", then opens Workday's
        # "Start Your Application" (Apply Manually / Autofill with Resume);
        # read as the send, the run ended UNCONFIRMED on an empty application.
        if not fresh:
            try:
                from urllib.parse import urlsplit
                was = (urlsplit(before_url).hostname or "").casefold()
                now_url = str(adapter.page.url or "")
                now = (urlsplit(now_url).hostname or "").casefold()
                ats_host = re.search(
                    r"(?:^|\.)(?:myworkdayjobs\.com|successfactors\.(?:com|eu)|sapsf\.(?:com|eu)|taleo\.net|icims\.com|"
                    r"oraclecloud\.com|greenhouse\.io|lever\.co|smartrecruiters\.com|ashbyhq\.com|workable\.com|"
                    r"teamtailor\.com|personio\.(?:de|com)|recruitee\.com|jobvite\.com|bamboohr\.com)$", now)
                if was and now and was != now and ats_host and not adapter.success_evidence(
                        before=submit_before, submitted=True).confirmed:
                    run.submitted_once = adapter._submission_attempted = False
                    print(f"      [NEXT-STEP] '{run.action_label}' başvuruyu {now} sistemine devretti; form orada sürüyor")
                    obs.event("apply.handoff_to_ats", label=str(run.action_label or "")[:80], host=now)
                    adapter.mark_progress()
                    return restart("başvuru başka ATS'ye devredildi; sayfa yeniden okunacak")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "submit.handoff_to_ats")
        if fresh and not adapter.success_evidence(before=submit_before, submitted=True).confirmed:
            # The application has not left: the next step is on screen.
            run.submitted_once = adapter._submission_attempted = False
            print(
                f"      [NEXT-STEP] '{run.action_label}' yeni sorular açtı "
                f"({', '.join(fresh[:6])}); gönderim değil, form devam ediyor"
            )
            obs.event(
                "apply.submit_was_next", label=str(run.action_label or "")[:80],
                new_fields=fresh[:12],
            )
            adapter.mark_progress()
            return restart("buton yeni adım açtı; sayfa yeniden okunacak")
        if not post_click_issues and _send_from_locked_review(adapter, str(run.action_label or "")):
            adapter.check_security()
            try:
                post_click_issues = adapter.form.validation_required_issues_all_scopes()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "submit.locked_review_issues")
        if not post_click_issues:
            # One full hard-gate pass catches native invalid controls
            # that do not render explicit text. Avoid doing this heavy
            # scan eight times while a success page is still loading.
            post_click_issues = adapter.form.hard_required_dom_issues()
        if post_click_issues:
            # A confirmation page can carry a form of its own -- talent pool,
            # newsletter, "create your profile" -- with required boxes. The
            # submit gate in transition.py already asks the success detector
            # before trusting such blanks; here they were read as a server
            # rejection, the repair pass WROTE into the post-submit form, and
            # a sent application was handed to a human.
            early = adapter.success_evidence(before=submit_before, submitted=True)
            if early.confirmed:
                return SubmissionResult(
                    "SUBMITTED",
                    "Başvuru gönderildi; onay sayfasındaki ek formun alanları yok sayıldı.",
                    confirmation=early.confirmation,
                    metadata={"success_score": early.score, "success_reasons": early.reasons},
                )
            if _sign_in_if_account_exists(adapter):
                return restart("hesap zaten vardı; giriş yapıldı, form yeniden okunacak")
            if _form_was_reset(adapter):
                # Swim Recruiting: Submit emptied the whole form without a word;
                # read as "required boxes blank" it was sent a second time.
                print("      [SUBMIT] gönderimden sonra form tamamen boşaldı, hata yok; yeniden gönderilmiyor")
                obs.event("apply.form_reset_after_submit", label=str(run.action_label or "")[:80])
                return SubmissionResult(
                    "UNCONFIRMED",
                    "Gönderimden sonra form hata vermeden sıfırlandı; ikinci kez gönderilmedi.",
                )
            print(
                "      [VALIDATION-INTERRUPT] server rejected submit: "
                + ", ".join(post_click_issues[:12])
            )
            try:
                focused = adapter.form.activate_validation_targets()
                if focused:
                    print(f"      [VALIDATION-INTERRUPT] focused/scrolled targets={focused}")
                    adapter.page.wait_for_timeout(120)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "run")
            try:
                repaired = adapter.form.fill_visible_form(max_fields=32)
                if repaired:
                    print(f"      [VALIDATION-INTERRUPT] deterministic repaired={repaired}")
                    adapter.mark_progress()
            except ManualCheckpoint:
                raise
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "run")
            remaining = adapter.form.hard_required_dom_issues()
            if remaining:
                raise ManualCheckpoint(
                    "Submit sonrası doğrulama hataları: "
                    + ", ".join(remaining[:12]),
                    code="hard_required_fields_remaining",
                )
            return restart('gönderim sonrası sayfa yeniden okunacak')

        # THE BUTTON THAT NOW SAYS IT IS DONE. wherewework.bg answers "Apply"
        # by turning it into "Applied" on the same advert -- no message, no
        # new URL -- and the run reported UNCONFIRMED on a sent application.
        from ...action_words import is_completed_state
        try:
            said_now = action.inner_text(timeout=800) if action.count() else ""
        except Exception:  # noqa: BLE001
            said_now = ""
        if (
            said_now and is_completed_state(said_now)
            and not is_completed_state(str(run.action_label or ""))
        ):
            obs.event("apply.button_reports_done", before=str(run.action_label or "")[:60], after=said_now[:60])
            return SubmissionResult(
                "SUBMITTED",
                f"Gönderim düğmesi '{run.action_label}' -> '{said_now.strip()[:40]}' oldu.",
                metadata={"success_reasons": ["action_reports_completed"]},
            )
        evidence = adapter.wait_for_submission_outcome(
            submit_before,
            timeout_seconds=float(
                adapter.config.get("runtime", "post_submit_confirmation_seconds", 24)
            ),
        )
        if evidence.confirmed:
            # A THANK-YOU THAT WAITS FOR ITS LINK IS NOT THE END. Reply: "Your
            # application will only be successfully submitted once you have
            # verified your email address" was stored as sent (2026-12-26).
            verified = _complete_by_email_link(adapter, submit_before, only_when_required=True)
            if verified is not None:
                return verified
            return SubmissionResult(
                "SUBMITTED",
                "Başvuru gönderildi ve çoklu başarı sinyaliyle doğrulandı.",
                confirmation=evidence.confirmation,
                metadata={
                    "success_score": evidence.score,
                    "success_reasons": evidence.reasons,
                },
            )
        verified = _complete_by_email_link(adapter, submit_before)
        if verified is not None:
            return verified
        # A final-submit click that leads to a closed confirmation popup
        # or a convincing state transition should not leave the whole
        # job hanging forever.  Preserve lower confidence in metadata.
        # A DIALOG THAT LISTS THE ERRORS IS A REFUSAL, NOT AN UNKNOWN. hr-on
        # (Nitor Energy) answered Send with "Errors in the following fields:
        # Application -- This upload is required and no files has been
        # uploaded"; the run stored UNCONFIRMED and the next run applied again.
        refusal = _visible_error_dialog(adapter.page)
        if refusal:
            obs.event("apply.submit_refused_dialog", text=refusal[:300])
            if adapter.form.shorten_refused_text(refusal):
                adapter.mark_progress()
                return restart("site karakter sınırı bildirdi; cevaplar kısaltıldı")
            raise ManualCheckpoint(
                "Gönderim reddedildi (site hata listesi): " + refusal[:240],
                code="hard_required_fields_remaining",
            )
        # THE SITE SAYS THE APPLICATION IS NOT FINISHED. Service Global answered
        # Submit with "Your candidate application is incomplete! Please fill in
        # and submit the assessment questionnaire" -- [Submit Assessment
        # Questionnaire Now] [Submit Later]; the run stopped as UNCONFIRMED on
        # eleven Iron Systems jobs (2026-11-06). The way on is the "now" button.
        if _continue_incomplete_application(adapter):
            adapter.mark_progress()
            return restart("başvuru eksik dendi; kalan adıma geçildi")
        # MAKING THE ACCOUNT SENDS NOTHING. College of New Caledonia's "Create
        # account" emptied the registration form and the job was filed as an
        # unconfirmed application that never existed (2026-12-20).
        from ...probe.form_action import _register_caption
        if _register_caption(str(run.action_label or "")) and not evidence.confirmed:
            run.submitted_once = adapter._submission_attempted = False
            # THE SAME REGISTER FORM AGAIN: the account exists now, and the page's
            # own e-mail login (PIN by mail) is the way in. Compugen (Salesforce)
            # sent a fresh Register three times and the job looped (2026-12-20).
            pressed = getattr(adapter, "_register_presses", 0) + 1
            adapter._register_presses = pressed
            flow = getattr(adapter, "account_flow", None)
            if pressed >= 2 and flow is not None:
                try:
                    email = str(flow._credentials().get("email") or "")
                    if flow._email_only_login(email):
                        adapter.mark_progress()
                        return restart("hesap açıktı; e-posta koduyla giriş yapıldı")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "submit.register_then_login")
            obs.event("apply.submit_was_account", label=str(run.action_label or "")[:80], url=str(adapter.page.url)[:200])
            print(f"      [NEXT-STEP] '{run.action_label}' hesabı açtı; başvuru henüz gönderilmedi, devam ediliyor")
            adapter.mark_progress()
            return restart("hesap oluşturuldu; başvuruya dönülüyor")
        # THE PAGE LISTS WHAT IT REFUSED. PartnerRe (SuccessFactors): "Please
        # complete all required fields and re-submit. The following fields
        # require a valid input: ..." over the mounted form was stored
        # UNCONFIRMED and never tried again (2026-12-20).
        refused = _page_refusal_line(adapter.page)
        if refused and not evidence.confirmed:
            obs.event("apply.submit_refused_page", text=refused[:300])
            raise ManualCheckpoint(
                "Gönderim reddedildi (site hata satırı): " + refused[:240],
                code="hard_required_fields_remaining",
            )
        # A BOT CHECK OPENED BY THE SUBMIT IS THE PERSON'S STEP. Schwarz (UI5)
        # shows Friendly Captcha "I am human" in a dialog after Apply; filed
        # UNCONFIRMED, its tab was closed (2026-12-21).
        # An invisible reCAPTCHA is not one (Microsoft, 2026-12-27).
        if not evidence.confirmed and _captcha_widget_on_page(adapter.page) and not _captcha_solution_present(adapter.page) \
                and not _only_invisible_recaptcha(adapter.page):
            obs.event("apply.captcha_after_submit", frame="widget")
            raise ManualCheckpoint(
                "Gönderimden sonra CAPTCHA açıldı; çözüp gönder.",
                code="captcha", recoverable=False,
            )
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
        repaired_consents = adapter.form.accept_required_consents()
        if repaired_consents:
            print(f"      ✓ validation consent repaired: {repaired_consents}")
            adapter.mark_progress()

        # V64 VALIDATION INTERRUPT: never hammer Submit after the server
        # has already rejected the form. Re-read the rendered validation
        # state immediately and hand the blocker to the active page AI.
        # This is critical for ATSs such as Ashby where required custom
        # radios/comboboxes are revealed only AFTER the first submit.
        if _sign_in_if_account_exists(adapter):
            return restart("hesap zaten vardı; giriş yapıldı, form yeniden okunacak")
        post_submit_issues = adapter.form.hard_required_dom_issues()
        if post_submit_issues:
            raise ManualCheckpoint(
                "Submit sonrası doğrulama hataları: "
                + ", ".join(post_submit_issues[:12]),
                code="hard_required_fields_remaining",
            )
        # A SUBMIT STILL IN FLIGHT IS NOT A SUBMIT THAT FAILED. Recruitee,
        # skeeled, softgarden: the button spins while an invisible CAPTCHA
        # runs or its challenge opens after the click; the page was re-read
        # meanwhile and Submit pressed twice more ("üçüncü kez ... ilerleme
        # yok" on nine jobs in one night).
        held = _hold_while_submit_in_flight(adapter, action, submit_before)
        if held is not None:
            return held
        # No concrete validation blocker was rendered. Re-enter once so
        # conditional fields/navigation can hydrate, but do not blindly
        # click Submit in a tight loop.
        return restart('gönderim sonrası sayfa yeniden okunacak')

    return carry_on()


_BUSY_JS = r"""el => {
  const t = String(el.innerText || el.value || '').trim();
  const cls = String(el.className || '') + ' ' + String(el.parentElement && el.parentElement.className || '');
  return Boolean(el.disabled || el.getAttribute('aria-busy') === 'true' || el.getAttribute('aria-disabled') === 'true'
    || /\b(loading|spinner|busy|is-submitting|submitting|pending)\b/i.test(cls)
    || el.querySelector('[class*="spinner" i],[class*="loading" i],[role="progressbar"],svg animate,svg animateTransform')
    || (t && !/[\p{L}\p{N}]/u.test(t)));
}"""


_VERIFY_TO_COMPLETE_RX = re.compile(
    r"(verify|confirm|verifica|confirma|best[a\u00e4]tige|v[e\u00e9]rifie|bevestig|potwierd)\w*"
    r"[^.]{0,60}(e-?mail|correo|mail|adresse|address)"
    r"|(click|haz clic|klicke?|cliquez|klik)[^.]{0,80}(link|enlace|lien)[^.]{0,80}"
    r"(complete|completar|abschlie|finalis|compl[e\u00e9]ter|afronden|voltooi)",
    re.I,
)


#: The page makes the link a CONDITION. "A confirmation email is on its way" is
#: every receipt and must not cost two minutes of waiting.
_ONLY_ONCE_VERIFIED_RX = re.compile(
    r"\b(?:only|not|until|before|unless)\b[^.!?]{0,120}\b(?:verif(?:y|ied)|confirm(?:ed)?|validated?)\b[^.!?]{0,30}\be-?mail"
    r"|\b(?:verify|confirm|validate) your e-?mail(?: address)?\b[^.!?]{0,60}\bto (?:complete|finali[sz]e|submit)\b"
    r"|\bto (?:complete|finali[sz]e|submit) your application\b[^.!?]{0,60}\b(?:verify|confirm|validate) your e-?mail"
    r"|\b(?:complete|submitted|processed|valid) once you (?:have )?(?:verif|confirm|validat)\w+",
    re.I)


def _complete_by_email_link(adapter: Any, submit_before: Any, *,
                            only_when_required: bool = False) -> SubmissionResult | None:
    """A sent form that waits for its e-mail link is finished from the inbox.

    Teamtailor (SCI Serviclients) answered "Enviar solicitud" with "Verifica
    tu correo electronico ... haz clic en el enlace ... para completar tu
    solicitud"; the run stored UNCONFIRMED and the application was never
    completed. The mailbox reader that opens account links opens this one.
    """
    try:
        text = str(adapter.page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 4000)") or "")
    except Exception:  # noqa: BLE001
        return None
    if not (_ONLY_ONCE_VERIFIED_RX if only_when_required else _VERIFY_TO_COMPLETE_RX).search(text):
        return None
    flow = getattr(adapter, "account_flow", None)
    if flow is None:
        return None
    print("      [MAILBOX] gönderim e-posta bağlantısıyla tamamlanıyor; gelen kutusu okunuyor")
    obs.event("apply.verify_by_email", url=str(getattr(adapter.page, "url", ""))[:200])
    try:
        opened = bool(flow.resolve_email_verification(timeout_seconds=120))
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit._complete_by_email_link")
        opened = False
    if not opened:
        return SubmissionResult(
            "UNCONFIRMED",
            "Gönderildi; e-posta doğrulama bağlantısı gelmedi (gelen kutusunda tıklanmalı).",
            metadata={"success_reasons": ["awaiting_email_verification"]},
        )
    evidence = adapter.wait_for_submission_outcome(submit_before, timeout_seconds=12.0)
    return SubmissionResult(
        "SUBMITTED",
        "Başvuru gönderildi ve e-posta bağlantısıyla tamamlandı.",
        confirmation=getattr(evidence, "confirmation", None),
        metadata={"success_reasons": ["email_link_opened", *list(getattr(evidence, "reasons", []) or [])]},
    )


_RECRUITEE_JS = r"""
() => {
  if (/(^|\.)recruitee\.com$/i.test(location.hostname)) return true;
  // Career sites on their own domain: the /o/<offer>/c/new apply path plus
  // the vendor's own assets or "Hiring with recruitee" footer.
  const assets = [...document.querySelectorAll('script[src],link[href],img[src],a[href]')]
    .some(e => /recruitee/i.test(e.getAttribute('src') || e.getAttribute('href') || ''));
  const footer = /hiring with\s*(tellent\s*)?recruitee/i.test(document.body ? document.body.innerText.slice(-3000) : '');
  return /^\/o\/[^/]+\/c\/new/.test(location.pathname) && (assets || footer) || footer;
}
"""


def _is_lever(page) -> bool:
    """A Lever apply form (jobs.lever.co / jobs.eu.lever.co)."""
    from urllib.parse import urlsplit
    host = (urlsplit(str(getattr(page, "url", "") or "")).hostname or "").casefold()
    return host == "lever.co" or host.endswith(".lever.co")


def _is_recruitee(page) -> bool:
    """The page is a Recruitee apply form, whatever its domain."""
    try:
        return bool(page.evaluate(_RECRUITEE_JS))
    except Exception as _obs_exc:  # noqa: BLE001 - unknown: press as before
        obs.swallowed(_obs_exc, "submit._is_recruitee")
        return False


def _captcha_widget_on_page(page) -> bool:
    """Is a CAPTCHA / bot-check widget mounted anywhere on the page?"""
    # Cloudflare Turnstile mounts its iframe inside a closed shadow root on
    # Personio (SQUER, ENPULSION): no selector sees it, the frame list does.
    try:
        if any(re.search(r"challenges\.cloudflare\.com|recaptcha|hcaptcha\.com|/captcha|friendlycaptcha|frcapi", str(getattr(f, "url", "") or ""), re.I)
               for f in list(getattr(page, "frames", []) or [])):
            return True
    except Exception:  # noqa: BLE001
        pass
    # The widget can sit in the application's own frame (iCIMS: the login
    # step is an in_iframe=1 document holding .h-captcha), not the top page.
    from ...probe.vendor_frames import app_frames

    try:
        frames = app_frames(page) or [page.main_frame]
    except Exception:  # noqa: BLE001
        frames = [page.main_frame]
    for frame in frames[:8]:
        try:
            if frame.evaluate(
                r"""() => !!document.querySelector(
                  '.cf-turnstile,[data-sitekey],.g-recaptcha,.h-captcha,.frc-captcha,frc-widget,[class*="frc-"],iframe[src*="challenges.cloudflare.com"],'
                  + 'iframe[src*="recaptcha"],iframe[src*="hcaptcha"],iframe[src*="/captcha"],'
                  + 'input[name="cf-turnstile-response"],[name="g-recaptcha-response"],[name="h-captcha-response"]')"""
            ):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _only_invisible_recaptcha(page) -> bool:
    """Every bot-check frame is Google's invisible one: nothing to tick."""
    found = False
    for frame in list(getattr(page, "frames", []) or []):
        url = str(getattr(frame, "url", "") or "")
        if not re.search(r"challenges\.cloudflare\.com|recaptcha|hcaptcha\.com|/captcha|friendlycaptcha|frcapi", url, re.I):
            continue
        if not re.search(r"recaptcha/(?:api2|enterprise)/", url, re.I):
            return False
        found = True
        if "size=invisible" in url:
            if "/bframe" not in url:
                continue
        try:
            box = frame.frame_element().bounding_box()
        except Exception:  # noqa: BLE001
            box = None
        if box and box.get("width", 0) > 2 and box.get("height", 0) > 2:
            return False
    return found


def _visible_captcha_challenge(page) -> str:
    """A CAPTCHA challenge frame that is open on screen right now."""
    for frame in list(getattr(page, "frames", []) or []):
        url = str(getattr(frame, "url", "") or "")
        if not re.search(r"recaptcha/(?:api2|enterprise)/bframe|hcaptcha\.com/.*frame=challenge|challenges\.cloudflare\.com|/captcha|friendlycaptcha", url, re.I):
            continue
        try:
            box = frame.frame_element().bounding_box()
        except Exception:  # noqa: BLE001
            box = None
        if box and box.get("width", 0) > 120 and box.get("height", 0) > 120:
            return url[:120]
    # Recruitee's hCaptcha enclave is an out-of-process frame Playwright lists
    # with an empty url: the host page's <iframe> says whether it is shown.
    try:
        return str(page.evaluate(_CHALLENGE_IFRAME_JS) or "")
    except Exception:  # noqa: BLE001
        return ""


_CHALLENGE_IFRAME_JS = r"""() => {
  for (const f of document.querySelectorAll('iframe')) {
    const src = String(f.src || '');
    if (!/recaptcha\/(?:api2|enterprise)\/bframe|hcaptcha|challenges\.cloudflare\.com|\/captcha/i.test(src)) continue;
    if (/[?&#]frame=checkbox|recaptcha\/(?:api2|enterprise)\/anchor/i.test(src)) continue;
    const r = f.getBoundingClientRect();
    const s = getComputedStyle(f);
    if (r.width > 120 && r.height > 120 && s.visibility === 'visible' && s.display !== 'none'
        && Number(s.opacity || 1) > 0.05 && r.bottom > 0 && r.right > 0) return src.slice(0, 120);
  }
  return '';
}"""


_SAID_NO_JS = r"""() => {
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const rx = /(?:field|answer|question) is (?:mandatory|required)|must not be (?:greater|longer|more) than|\(and \d+ more errors?\)|cannot be (?:left )?(?:blank|empty)|please (?:select|choose) (?:an?|one) (?:option|answer)|pflichtfeld|darf nicht leer|champ (?:est )?obligatoire|campo (?:es )?obligatorio/i;
  // Mounted, not visible: SIXT answers with every section folded.
  if (document.querySelectorAll('input:not([type=hidden]),select,textarea,[role=combobox]').length < 3) return '';
  for (const e of document.querySelectorAll('[role=alert],[aria-live=assertive],[class*="error" i],[class*="invalid-feedback" i]')) {
    if (!seen(e)) continue;
    const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
    if (t && t.length < 400 && rx.test(t)) return t.slice(0, 200);
  }
  return '';
}"""


def _open_refused_sections(page: Any) -> None:
    """Unfold the cards that hold a refused box, so the step reader sees it.

    SIXT folds "Experience 1" and "Education 1" (red) over the two boxes it
    refused; no field was visible and the step was left again (2026-12-22).
    """
    try:
        opened = int(page.evaluate(
            r"""() => {
              const seen = e => e.getBoundingClientRect().height > 4;
              const done = new Set();
              for (const el of document.querySelectorAll('.is-invalid,[aria-invalid="true"]')) {
                if (seen(el)) continue;
                const card = el.closest('.accordion-item');
                if (!card || done.has(card) || !seen(card)) continue;
                const toggle = card.querySelector('.accordion-button');
                if (toggle && seen(toggle)) { done.add(card); toggle.click(); }
              }
              return done.size;
            }"""
        ) or 0)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.open_refused_sections")
        return
    if opened:
        print(f"      [SUBMIT] hatalı {opened} kapalı bölüm açıldı")
        page.wait_for_timeout(600)


def _site_said_no(page: Any) -> str:
    """The error the site wrote after the press, with the form still open."""
    try:
        return str(page.evaluate(_SAID_NO_JS) or "")
    except Exception:  # noqa: BLE001 - a page in motion says nothing yet
        return ""


_SAVE_PROMPT_JS = r"""() => {
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const ask = /\b(?:save|update|keep|store)\b[^?]{0,80}\b(?:changes?|documents?|resume|cv)\b[^?]{0,60}\b(?:profile|presence|account)\b[^?]{0,20}\?/i;
  for (const d of document.querySelectorAll('[role=dialog],[role=alertdialog],dialog[open]')) {
    if (!seen(d)) continue;
    const text = String(d.innerText || '').replace(/\s+/g, ' ').trim();
    if (text.length > 400 || !ask.test(text) || d.querySelector('input:not([type=hidden]),textarea,select')) continue;
    const no = [...d.querySelectorAll('button,[role=button]')].filter(seen)
      .filter(b => /^(?:no|no,? thanks?|not now|don['\u2019]?t save)$/i.test(String(b.innerText || '').trim()));
    if (no.length !== 1) continue;
    no[0].setAttribute('data-eaa-save-no', '1');
    return text.slice(0, 160);
  }
  return '';
}"""


def _decline_save_prompt(page: Any) -> bool:
    """"Save these changes to your profile?" between the press and the send.

    UltiPro asks it after Submit; the application waits for the answer. The
    solved Turnstile under it was reported as an open CAPTCHA (2026-12-25).
    "No" sends the application and leaves the stored profile as it was.
    """
    try:
        text = str(page.evaluate(_SAVE_PROMPT_JS) or "")
        if not text:
            return False
        page.locator('[data-eaa-save-no="1"]').first.click(timeout=3_000)
        page.wait_for_timeout(1200)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.save_prompt")
        return False
    print(f"      [SUBMIT] profil kaydetme sorusu 'No' ile geçildi: {text[:90]}")
    obs.event("apply.save_prompt_declined", text=text)
    return True


_SEND_ANYWAY_JS = r"""() => {
  const seen = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  for (const box of document.querySelectorAll('[role=dialog],[role=alertdialog],dialog[open],[aria-modal=true]')) {
    if (!seen(box)) continue;
    const hit = [...box.querySelectorAll('button,[role=button],input[type=submit],input[type=button]')].filter(seen)
      .filter(el => /^(?:submit|send|apply)(?: (?:the |my |your )?application)? anyway$/i.test(String(el.innerText || el.value || '').replace(/\s+/g, ' ').trim()));
    if (!hit.length) continue;  // one copy per layout (phone / desktop)
    hit[0].setAttribute('data-eaa-send-anyway', '1');
    return String(box.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  }
  return '';
}"""


def _press_send_anyway(page: Any) -> bool:
    """Meta reads the CV after Submit: "we couldn't seem to find information on
    your resume ... You can still apply" [Cancel] [Submit anyway]. Nothing is
    sent until it is pressed; the job was recorded as submitted under it
    (2026-12-25)."""
    try:
        text = str(page.evaluate(_SEND_ANYWAY_JS) or "")
        if not text:
            return False
        page.locator('[data-eaa-send-anyway="1"]').first.click(timeout=3_000)
        page.wait_for_timeout(2000)
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.send_anyway")
        return False
    print(f"      [SUBMIT] 'yine de gönder' penceresi onaylandı: {text[:90]}")
    obs.event("apply.send_anyway", text=text)
    return True


def _hold_while_submit_in_flight(adapter: Any, action: Any, submit_before: Any):
    """Wait out a submit that is still working; a challenge goes to the person."""
    started = time.monotonic()
    deadline = started + 45.0
    waited = False
    while time.monotonic() < deadline:
        if _decline_save_prompt(adapter.page) or _press_send_anyway(adapter.page):
            started = time.monotonic()  # the send starts now
        challenge = _visible_captcha_challenge(adapter.page)
        if challenge:
            obs.event("apply.captcha_after_submit", frame=challenge)
            print("      [SUBMIT] gönderimden sonra CAPTCHA açıldı; tekrar basılmıyor")
            raise ManualCheckpoint(
                "Gönderimden sonra CAPTCHA açıldı; çözüp gönder.",
                code="captcha", recoverable=False,
            )
        try:
            present = bool(action.count())
            busy = present and bool(action.evaluate(_BUSY_JS))
        except Exception:  # noqa: BLE001
            present = busy = False
        if not busy:
            # An invisible hCaptcha/reCAPTCHA opens its challenge 1-3 s after
            # the click, while the button already looks idle (Hallo/Recruitee).
            # A page that dropped the button has moved on: nothing to wait for.
            if not present or time.monotonic() - started >= 5.0:
                break
            adapter.page.wait_for_timeout(700)
            continue
        if not waited:
            print("      [SUBMIT] gönderim düğmesi hâlâ çalışıyor; sonuç bekleniyor (tekrar basılmıyor)")
            obs.event("apply.submit_in_flight")
            waited = True
        adapter.page.wait_for_timeout(1500)
        evidence = adapter.success_evidence(before=submit_before, submitted=True)
        if evidence.confirmed:
            return SubmissionResult(
                "SUBMITTED",
                "Başvuru gönderildi (düğme işini bitirince doğrulandı).",
                confirmation=evidence.confirmation,
                metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
            )
        # AN ERROR IS AN ANSWER. Alpitronic wrote "This field is mandatory." and
        # SIXT "must not be greater than 1000 characters" while the button was
        # still disabled; both were filed as "maybe sent" and never retried.
        refusal = _site_said_no(adapter.page)
        if refusal:
            print(f"      [SUBMIT] site hata verdi, gönderilmedi: {refusal[:120]}")
            obs.event("apply.submit_refused", text=refusal)
            _open_refused_sections(adapter.page)
            return None
    if waited:
        # Still spinning after 45 s, or it stopped with no answer: pressing
        # again risks a second application. Unknown is checked by hand.
        return SubmissionResult(
            "UNCONFIRMED",
            "Gönderim düğmesi uzun süre çalıştı; sonuç belirsiz, tekrar basılmadı.",
            metadata={"success_reasons": ["submit_in_flight"]},
        )
    return None


_ERROR_DIALOG_RX = (
    r"errors? in the following fields|the following fields? (?:is|are) required|"
    r"(?:upload|field) is required|no files? ha(?:s|ve) been uploaded|please (?:correct|fix|complete) the (?:following|errors|fields)|"
    r"fehler in den folgenden|folgende felder|pflichtfeld|erreurs? dans les champs|champs? obligatoires?|"
    r"errores en los siguientes|campos? obligatorios?|fouten in de volgende|verplichte velden"
)


_INCOMPLETE_RX = re.compile(
    r"(?i)\b(?:application|candidature|bewerbung|solicitud|candidatura)\b[^.!]{0,30}\b(?:is |still )?"
    r"(?:incomplete|not (?:yet )?complete(?:d)?|unvollst[aä]ndig|incompl[eè]te|incompleta)\b"
    r"|\bcomplete your application\b|\bto complete your application\b"
)
_LATER_RX = re.compile(r"(?i)\b(?:later|not now|skip|close|cancel|dismiss|sp[aä]ter|plus tard|m[aá]s tarde)\b")
_GO_ON_RX = re.compile(r"(?i)\b(?:now|continue|complete|start|fill|proceed|go to|take|open|begin|jetzt|weiter|continuer|continuar)\b")


def _continue_incomplete_application(adapter: Any) -> bool:
    """Press the "do it now" button of an "application incomplete" notice, once per job."""
    if getattr(adapter, "_incomplete_continued", False):
        return False
    try:
        page = adapter.page
        text = str(page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 6000)") or "")
        if not _INCOMPLETE_RX.search(text):
            return False
        # The notice's own buttons first: Service Global's page behind the
        # dialog has "Apply Now" too, and it was pressed instead (2026-11-06).
        buttons = page.locator(
            '[role="dialog"] button,[role="dialog"] [role="button"],.ant-modal button,.ant-drawer button,'
            '[class*="modal" i] button,[class*="drawer" i] button,'
            'button,[role="button"],a[class*="btn" i],input[type="button"],input[type="submit"]')
        candidates: list[tuple[int, Any, str]] = []
        for i in range(min(buttons.count(), 80)):
            button = buttons.nth(i)
            try:
                if not button.is_visible(timeout=200):
                    continue
                label = re.sub(r"\s+", " ", button.inner_text(timeout=300) or button.get_attribute("value") or "").strip()
            except Exception:  # noqa: BLE001
                continue
            if not label or len(label) > 60 or _LATER_RX.search(label) or not _GO_ON_RX.search(label):
                continue
            if re.match(r"(?i)\s*apply\b", label):
                continue
            rank = 0 if re.search(r"(?i)assessment|questionnaire|complete|finish|continue", label) else 1
            candidates.append((rank, button, label))
        for _rank, button, label in sorted(candidates, key=lambda c: c[0])[:1]:
            adapter._incomplete_continued = True
            print(f"      [SUBMIT] site başvurunun eksik olduğunu söylüyor; '{label}' basılıyor")
            obs.event("apply.incomplete_continued", label=label[:60])
            button.click(timeout=4_000)
            page.wait_for_timeout(2_500)
            return True
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "submit.continue_incomplete")
    return False


_REFUSAL_LINE = re.compile(
    r"(?im)^.{0,12}?((?:please (?:complete|fill (?:in|out)) (?:all )?(?:the )?(?:required|marked) fields|please correct the errors below|the following fields? (?:require|are required|need|contain)"
    r"|there (?:was|were|are) (?:an? )?(?:\d+ )?(?:errors?|problems?) (?:with|in|on) (?:your|the) (?:application|form|submission)"
    r"|bitte f[uü]llen sie alle (?:pflichtfelder|erforderlichen)).{0,260})$"
)


def _page_refusal_line(page: Any) -> str:
    """The site's own sentence that the form was not accepted, or "".

    Read from visible error/alert nodes only, and only while the form is still
    mounted: a form that went away was not refused.
    """
    try:
        text = str(page.evaluate(
            r"""() => {
              const seen = e => { const r = e.getBoundingClientRect(); return r.width > 4 && r.height > 4; };
              // SuccessFactors folds every section after a refusal: no input is
              // visible, only its own message area (ESA, Epiroc, 2026-12-22).
              const folded = [...document.querySelectorAll('.rcmValidationMsgArea,[id*="errorArea" i],[class*="errorMessage" i]')].some(seen);
              if (!folded && [...document.querySelectorAll('input:not([type=hidden]),select,textarea')].filter(seen).length < 3) return '';
              return [...document.querySelectorAll('.rcmValidationMsgArea,[role=alert],[class*=error i],[class*=alert i],[id*=error i]')]
                .filter(seen).map(e => (e.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 400)).join('\n');
            }"""
        ) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.page_refusal_line")
        return ""
    hit = _REFUSAL_LINE.search(text)
    return hit.group(1).strip() if hit else ""


def _visible_error_dialog(page) -> str:
    """The text of an open dialog or alert that lists form errors, or ""."""
    try:
        return str(page.evaluate(
            r"""(rx) => {
              const re = new RegExp(rx, 'i');
              const boxes = [...document.querySelectorAll('[role=dialog],[role=alertdialog],[role=alert],dialog[open],.modal,.popup,.toast,[class*="error" i]')];
              for (const el of boxes) {
                const r = el.getBoundingClientRect(), st = getComputedStyle(el);
                if (r.width < 40 || r.height < 20 || st.display === 'none' || st.visibility === 'hidden') continue;
                const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
                if (t && t.length < 1500 && re.test(t)) return t;
              }
              return '';
            }""",
            _ERROR_DIALOG_RX,
        ) or "")
    except Exception:  # noqa: BLE001 - a closed page answers nothing
        return ""


_COVER_JS = r"""(el) => {
  el.scrollIntoView({block: 'center'});
  const r = el.getBoundingClientRect();
  const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  if (!hit || hit === el || el.contains(hit) || hit.contains(el)) return '';
  let node = hit, depth = 0;
  while (node && node !== document.body && depth < 8) {
    const s = getComputedStyle(node);
    if (s.position === 'fixed' || s.position === 'sticky') {
      return (node.outerHTML || '').slice(0, 300);
    }
    node = node.parentElement; depth++;
  }
  return '';
}"""


def _clear_cover(adapter: Any, action: Any) -> None:
    """A FIXED BANNER OVER THE BUTTON TAKES THE CLICK. Factorial's Finsweet
    cookie bar (fs-cc="banner") sat on "Send my application": three presses
    hit the banner and the job ended "same button three times" (icligo,
    Lumibird, 2026-11-20). The banner is cleared first, by its own button."""
    try:
        cover = str(action.evaluate(_COVER_JS) or "")
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.cover_probe")
        return
    if not cover:
        return
    print(f"      [submit] düğmenin üstünde sabit katman var; kaldırılıyor: {cover[:90]!r}")
    obs.event("action.covered", cover=cover[:200])
    try:
        adapter._cookie_banner_done = None
        adapter.handle_cookie_banner()
        adapter.page.wait_for_timeout(400)
        if not str(action.evaluate(_COVER_JS) or ""):
            return
    except Exception as exc:  # noqa: BLE001
        obs.swallowed(exc, "submit.cover_cookie")
    # Still covered by a consent bar with no button the engine knows: it is
    # furniture, hidden so the click reaches the form.
    if re.search(r"(?i)cookie|consent|fs-cc|cmp|gdpr|privacy", cover):
        try:
            action.evaluate(r"""(el) => {
              const r = el.getBoundingClientRect();
              let n = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
              while (n && n !== document.body) {
                const s = getComputedStyle(n);
                if (s.position === 'fixed' || s.position === 'sticky') { n.style.display = 'none'; return; }
                n = n.parentElement;
              }
            }""")
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "submit.cover_hide")
