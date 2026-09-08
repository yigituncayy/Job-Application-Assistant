"""Read a one-time verification code out of the applicant's own mailbox.

Portals that create an account by e-mail do not ask for a password any more:
emagine answers "Sign up with email" with /auth/verification and six boxes, and
the code is sitting in Gmail two seconds later. Without this the run stops one
click short of the account it just created, on every portal of that shape.

Two rules, taken from the mail engine and kept here rather than imported: the
three engines stay separate, and the mailbox is NEVER modified - the connection
is read-only and bodies are fetched with BODY.PEEK[] so nothing is marked read
behind the applicant's back.

Credentials come from the same environment variables the mail engine uses
(GMAIL_ADDRESS / GMAIL_APP_PASSWORD); they are never logged, and neither is the
code itself beyond the fact that one was found.
"""

from __future__ import annotations

import email
import imaplib
import os
import re
import time
from email.header import decode_header, make_header
from typing import Iterable

from ... import obs

GMAIL_HOST = "imap.gmail.com"
GMAIL_PORT = 993
USER_ENV = ("GMAIL_ADDRESS", "GMAIL_USER")
PASSWORD_ENV = ("GMAIL_APP_PASSWORD", "GMAIL_PASSWORD")

#: A verification code as portals actually print it: four to eight digits,
#: standing alone. Bounded on both sides so a year, a price or an order number
#: inside the same mail cannot be mistaken for one.
_CODE_RX = re.compile(r"(?<![0-9])([0-9]{4,8})(?![0-9])")

#: Words that mark the number as the code rather than any other digits in the
#: mail. At least one must appear near it.
_CODE_WORDS = (
    "code", "verification", "verify", "confirm", "one-time", "otp", "passcode",
    "security code", "kod", "doğrulama", "dogrulama", "bestätigung",
    "bestatigung", "verificatie", "vérification", "verification code",
)


def credentials() -> tuple[str, str]:
    address = next((os.environ.get(n, "").strip() for n in USER_ENV if os.environ.get(n)), "")
    password = next((os.environ.get(n, "").strip() for n in PASSWORD_ENV if os.environ.get(n)), "")
    return address, password.replace(" ", "")


def _text_of(message) -> str:
    parts: list[str] = []
    for part in message.walk() if message.is_multipart() else [message]:
        if part.get_content_maintype() != "text":
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            parts.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
        except Exception:
            continue
    body = " ".join(parts)
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", body, flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    return re.sub(r"\s+", " ", body)


def _header(message, name: str) -> str:
    try:
        return str(make_header(decode_header(message.get(name, "") or "")))
    except Exception:
        return str(message.get(name, "") or "")


def _code_in(text: str) -> str:
    """The digits a human would type, or "" when the mail carries no code."""
    lowered = text.casefold()
    best = ""
    for match in _CODE_RX.finditer(text):
        start, end = match.span(1)
        window = lowered[max(0, start - 120):min(len(text), end + 120)]
        if any(word in window for word in _CODE_WORDS):
            # A 6-digit code is the overwhelming norm; prefer it over a 4-digit
            # number that happened to sit beside the word "code".
            if len(match.group(1)) == 6:
                return match.group(1)
            best = best or match.group(1)
    return best


def fetch_verification_code(
    senders: Iterable[str],
    *,
    since: float,
    timeout_seconds: float = 120.0,
    poll_seconds: float = 6.0,
) -> str:
    """Wait for a code addressed to this applicant from one of ``senders``.

    ``senders`` are substrings matched against From/Subject - normally the
    portal's host ("emagine.org") and its name - so a code from an unrelated
    service is never typed into this form.
    """
    address, password = credentials()
    if not address or not password:
        print("      ! e-posta kodu: GMAIL_ADDRESS/GMAIL_APP_PASSWORD tanımlı değil")
        return ""
    wanted = [str(s).strip().casefold() for s in senders if str(s).strip()]
    deadline = time.monotonic() + max(10.0, float(timeout_seconds))
    # IMAP's SINCE granularity is a day; the message list is filtered by the
    # real timestamp below, so only mail newer than the click can win.
    search_date = time.strftime("%d-%b-%Y", time.gmtime(max(0.0, since - 86_400)))

    while time.monotonic() < deadline:
        try:
            conn = imaplib.IMAP4_SSL(GMAIL_HOST, GMAIL_PORT, timeout=30)
            try:
                conn.login(address, password)
                # readonly: the mailbox is the applicant's, not the engine's.
                conn.select("INBOX", readonly=True)
                status, data = conn.search(None, "SINCE", search_date)
                ids = (data[0].split() if status == "OK" and data and data[0] else [])[-40:]
                for raw_id in reversed(ids):
                    status, payload = conn.fetch(raw_id, "(BODY.PEEK[])")
                    if status != "OK" or not payload or not isinstance(payload[0], tuple):
                        continue
                    message = email.message_from_bytes(payload[0][1])
                    stamp = email.utils.parsedate_to_datetime(_header(message, "Date"))
                    if stamp is not None and stamp.timestamp() < since - 120:
                        continue
                    haystack = f"{_header(message, 'From')} {_header(message, 'Subject')}".casefold()
                    if wanted and not any(word in haystack for word in wanted):
                        continue
                    code = _code_in(f"{_header(message, 'Subject')} {_text_of(message)}")
                    if code:
                        print(f"      -> e-posta doğrulama kodu alındı ({len(code)} hane)")
                        obs.event("account.email_code_found", digits=len(code))
                        return code
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except Exception as exc:  # noqa: BLE001 - a mailbox hiccup is not fatal
            obs.swallowed(exc, "fetch_verification_code")
        time.sleep(max(2.0, float(poll_seconds)))

    print("      ! e-posta doğrulama kodu gelmedi")
    obs.event("account.email_code_missing", level="WARNING")
    return ""
