"""Frames the engine never scripts into: a challenge vendor's own widget.

A reCAPTCHA / hCaptcha / Turnstile widget is a cross-origin iframe the
applicant solves by hand. Every frame walk in the engine used to evaluate
JavaScript inside it as well -- the security hold polled it every four seconds
for the green tick, the extractor and the CSS-escape helper injected into it on
every pass. Fasttrack's reCAPTCHA then refused the applicant's own correct
solution while the program was attached, even paused. The widget's state is
read from the host page (the ``g-recaptcha-response`` token), never from
inside the vendor's frame.
"""
from __future__ import annotations

import re
from typing import Any

_VENDOR_RX = re.compile(
    r"(?:google\.com|recaptcha\.net|gstatic\.com)/recaptcha"
    r"|hcaptcha\.com|challenges\.cloudflare\.com|arkoselabs\.com|funcaptcha\.com"
    r"|geetest\.com|captcha-delivery\.com|friendlycaptcha"
    # Recruitee (Fasttrack) serves its own: captcha-assets.recruiteecdn.com/captcha/...
    r"|captcha"
    # A sign-in provider's button/one-tap widget and ad/tag frames hold no
    # application field. Accenture (Workday) drew Google's GSI button frame on
    # its account page; a code-box probe inside it never returned and the job
    # was killed HUNG after 181 s (2026-12-21).
    r"|accounts\.google\.com/gsi|appleid\.apple\.com|platform\.linkedin\.com"
    r"|facebook\.com/(?:plugins|v\d)|doubleclick\.net|googletagmanager\.com",
    re.I,
)


def is_vendor_challenge_frame(frame: Any) -> bool:
    try:
        return bool(_VENDOR_RX.search(str(getattr(frame, "url", "") or "")))
    except Exception:  # noqa: BLE001
        return False


def app_frames(page: Any) -> list[Any]:
    """``page.frames`` without challenge-vendor frames (main frame included)."""
    try:
        main = page.main_frame
        # A child frame with no URL has not committed a document: evaluate()
        # on it waits for an execution context that never comes (Peoplise
        # ETI hung 300 s in the landing location check, 2026-11-22).
        return [frame for frame in page.frames
                if not is_vendor_challenge_frame(frame)
                and (frame is main or str(getattr(frame, "url", "") or ""))]
    except Exception:  # noqa: BLE001
        return []
