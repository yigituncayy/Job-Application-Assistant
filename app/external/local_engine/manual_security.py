from __future__ import annotations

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


def wait_for_security_clearance(
    challenge_probe: Callable[[], str | None],
    *,
    timeout_seconds: int = 3600,
    cancel_check: Callable[[], None] | None = None,
    input_func: Callable[..., str | None] = timed_console_input,
    log: Callable[[str], None] = print,
) -> bool:
    """Hold the current page until the human clears a security checkpoint.

    This function deliberately never refreshes, re-runs the adapter or advances
    on a timer.  The only exits are a cleared live challenge or explicit
    ``:skip``.  The long timeout is only a console polling boundary; expiry
    starts another hold instead of touching the browser.
    """
    wait_seconds = max(300, min(86_400, int(timeout_seconds or 3600)))
    while True:
        raw = input_func(
            "CAPTCHA/doğrulamayı tarayıcıda tamamla; bitince ENTER, "
            ":skip=ilanı atla (sayfa yenilenmeyecek): ",
            wait_seconds,
            cancel_check=cancel_check,
        )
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
