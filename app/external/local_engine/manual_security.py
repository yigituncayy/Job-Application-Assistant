from __future__ import annotations

import re
import time
from collections.abc import Callable

from .utils import timed_console_input


SECURITY_CHECKPOINT_CODES = frozenset({
    "security_checkpoint",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "mfa",
    "2fa",
    "two_factor",
    "email_verification",
    "google_auth_verification",
    "account_email_verification",
})

#: The checkpoints the applicant's own mailbox can clear: the portal mailed a
#: code or a link, and the engine reads that mailbox.
EMAIL_VERIFICATION_CODES = frozenset({"email_verification", "account_email_verification"})

#: A ONE-TIME CODE IS READ, NEVER ANSWERED.
#:
#: BVI's "Authentication code" box reached the form engine as a question and a
#: model typed 123456 into it. A made-up code is a failed login attempt on the
#: applicant's real account. The box's own name decides; a bare "Code" counts
#: only when the page around it says a code was sent. Postal, dial, promo,
#: reference codes are not secrets.
_ONE_TIME_CODE_LABEL = re.compile(
    r"\b(?:otp|passcode|one[\s-]?time[\s-]?(?:code|password|pin|passcode)"
    r"|(?:verification|verify|authentication|auth|security|confirmation|login|log[\s-]?in"
    r"|sign[\s-]?in|registration|access|sms|e-?mail)[\s-]?(?:code|pin)"
    r"|einmal(?:code|passwort|kennwort)|best[aä]tigungscode|verifizierungscode|sicherheitscode"
    r"|anmeldecode|code\s+de\s+(?:v[ée]rification|confirmation|s[ée]curit[ée])"
    r"|c[oó]digo\s+de\s+(?:verificaci[oó]n|seguridad|confirmaci[oó]n)|codice\s+di\s+verifica"
    r"|verificatiecode|beveiligingscode|do[gğ]rulama\s+kodu|onay\s+kodu)\b",
    re.I,
)
_BARE_CODE_LABEL = re.compile(r"^\s*(?:enter\s+(?:the\s+)?)?(?:code|kod|kodu|pin)\s*[:*]*\s*$", re.I)
_NOT_A_SECRET = re.compile(
    r"postal|post\s*code|zip|country|dial|phone|area|promo|discount|coupon|voucher|referral"
    r"|reference|job|vacancy|tax|sort|invit|posta\s+kodu|postleitzahl|plz",
    re.I,
)
_CODE_SENT_CONTEXT = re.compile(
    r"code.{0,80}(?:sent|gesendet|geschickt|envoy|inviato|enviado|verzonden|g[öo]nder)"
    r"|(?:sent|gesendet|geschickt|envoy|inviato|enviado|verzonden|g[öo]nder).{0,80}code"
    r"|\*{2,}[^\s@]*@"
    r"|authenticator|\bqr[ -]?code\b|two[- ]?factor|(?:2|two)[- ]?step|securing your account|remember this device",
    re.I | re.S,
)


def is_one_time_code_field(label: str, context: str = "") -> bool:
    """Is this control where a mailed/texted one-time code is typed?"""
    name = " ".join(str(label or "").split())
    if not name or _NOT_A_SECRET.search(name):
        return False
    # "... require sponsorship ... (F-1 OPT, STEM OTP, CPT ...)" is the visa question with
    # OPT misspelt; the job waited for a mailed code (ECI, 2026-12-28).
    if re.search(r"(?i)\bsponsor|\bvisa\b|\bwork authori[sz]ation\b", name):
        return False
    if _ONE_TIME_CODE_LABEL.search(name):
        return True
    return bool(_BARE_CODE_LABEL.match(name) and _CODE_SENT_CONTEXT.search(str(context or "")[:1500]))


class _AutoCleared(Exception):
    """Raised through the console wait when ``auto_clear`` cleared the page."""


class _ChallengeGone(Exception):
    """Raised through the console wait when the live probe finds no challenge."""


def wait_for_security_clearance(
    challenge_probe: Callable[[], str | None],
    *,
    timeout_seconds: int = 3600,
    cancel_check: Callable[[], None] | None = None,
    input_func: Callable[..., str | None] = timed_console_input,
    log: Callable[[str], None] = print,
    auto_clear: Callable[[], bool] | None = None,
) -> bool:
    """Hold the current page until the human clears a security checkpoint.

    This function deliberately never refreshes, re-runs the adapter or advances
    on a timer.  The only exits are a cleared live challenge or explicit
    ``:skip``.  The long timeout is only a console polling boundary; expiry
    starts another hold instead of touching the browser.

    ``auto_clear`` is the one exception, and only for what the engine can
    read itself: an e-mail verification whose code/link arrives in the
    applicant's mailbox while the prompt is open. It is polled with the
    cancel check and ends the wait the moment it reports the page cleared.
    """
    wait_seconds = max(300, min(86_400, int(timeout_seconds or 3600)))

    # A HOLD ENDS WHEN THE CHALLENGE DOES. The probe used to run only after
    # the console wait (an hour) returned: SiGMA's BambooHR form was promoted
    # to "captcha", no challenge was on the page a second later, and the run
    # sat there with nothing to solve. Look again every few seconds; two empty
    # looks in a row release the page.
    looks = {"at": time.monotonic(), "empty": 0}

    def check() -> None:
        if cancel_check is not None:
            cancel_check()
        if auto_clear is not None and auto_clear():
            raise _AutoCleared
        now = time.monotonic()
        if now - looks["at"] < 4.0:
            return
        looks["at"] = now
        try:
            still = str(challenge_probe() or "").strip()
        except Exception:  # noqa: BLE001 - fail closed, keep holding
            still = "probe_unavailable"
        looks["empty"] = 0 if still else looks["empty"] + 1
        if looks["empty"] >= 2:
            raise _ChallengeGone

    while True:
        try:
            raw = input_func(
                "CAPTCHA/doğrulamayı tarayıcıda tamamla; bitince ENTER, "
                ":skip=ilanı atla (sayfa yenilenmeyecek): ",
                wait_seconds,
                cancel_check=check,
            )
        except _AutoCleared:
            log("[SECURITY-HOLD] e-postadaki kod/link uygulandı; aynı sayfa devam edecek.")
            raw = ""
        except _ChallengeGone:
            log("[SECURITY-HOLD] sayfada doğrulama yok; aynı sayfa devam edecek.")
            raw = ""
        if raw is not None and raw.strip().casefold() == ":skip":
            log("[SECURITY-HOLD] explicit :skip received.")
            return False

        try:
            active = str(challenge_probe() or "").strip()
        except Exception:
            # Fail closed: a probe failure must not resume automation and risk
            # another Submit against a still-visible challenge.
            active = "probe_unavailable"
        if not active:
            log("[SECURITY-HOLD] challenge cleared; same live page will continue.")
            return True
        if raw is None:
            log("[SECURITY-HOLD] wait timeout; browser untouched, still waiting.")
        else:
            log(f"[SECURITY-HOLD] challenge still active ({active}); waiting continues.")
