"""Read what the portal mailed the applicant: a one-time code, or the link
that finishes the account.

Portals that create an account by e-mail do not ask for a password any more:
emagine answers "Sign up with email" with /auth/verification and six boxes, and
the code is sitting in Gmail two seconds later. Workday does the other half of
the same thing - it answers Create Account with a page that only says "check
your e-mail", and mails an /activate/<token> link whose ?redirect= points back
at the application that was already open. Without either of these the run stops
one click short of the account it just created.

Two rules, taken from the mail engine and kept here rather than imported: the
three engines stay separate, and the mailbox is NEVER modified - the connection
is read-only and bodies are fetched with BODY.PEEK[] so nothing is marked read
behind the applicant's back.

Credentials come from the same environment variables the mail engine uses
(GMAIL_ADDRESS / GMAIL_APP_PASSWORD); they are never logged, and neither is the
code or the token itself beyond the fact that one was found.
"""

from __future__ import annotations

import email
import email.utils
import html
import imaplib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from email.header import decode_header, make_header
from typing import Callable, Iterable
from urllib.parse import parse_qsl, urljoin, urlsplit

from ... import obs

GMAIL_HOST = "imap.gmail.com"
GMAIL_PORT = 993
USER_ENV = ("GMAIL_ADDRESS", "GMAIL_USER")
PASSWORD_ENV = ("GMAIL_APP_PASSWORD", "GMAIL_PASSWORD")
#: Fallback only: what to read when the server names no special folders.
MAILBOXES = ("INBOX", '"[Gmail]/Spam"')

#: A CODE MAIL DOES NOT HAVE TO LAND IN THE INBOX.
#:
#: This read INBOX and a folder spelled "[Gmail]/Spam". Gmail sorts mail into
#: Promotions/Social, a filter can archive it or label it past the inbox, and
#: a Gmail box may be Turkish, where All Mail is "[Gmail]/Tüm Postalar" --
#: none of which INBOX covers. All Mail holds every message except Spam and
#: Trash, so the two together are the whole mailbox. Folders are read from the
#: server's own special-use flags rather than named here, because their names
#: are localised (and \Junk happened to stay "Spam" only by luck).
_FOLDER_RX = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$')


def _mailboxes(conn) -> list[str]:
    """Every folder a mailed code can be in: All Mail plus Spam."""
    every: list[str] = []
    junk: list[str] = []
    try:
        status, rows = conn.list()
    except Exception as exc:  # noqa: BLE001 - fall back to the plain names
        obs.swallowed(exc, "email_code.list_folders")
        return list(MAILBOXES)
    if status != "OK":
        return list(MAILBOXES)
    for row in rows or []:
        match = _FOLDER_RX.match(bytes(row).strip())
        if not match:
            continue
        flags = match.group("flags").lower()
        if b"\\noselect" in flags:
            continue
        if not any(flag in flags for flag in (b"\\all", b"\\junk")):
            continue
        name = match.group("name").decode("ascii", "replace").strip()
        if not name.startswith('"'):
            name = f'"{name}"'
        (every if b"\\all" in flags else junk).append(name)
    # All Mail first: a code is far more often filed than flagged as spam.
    # Without one (a plain IMAP server), the inbox is still the best guess.
    folders = every + junk if every else ["INBOX"] + junk
    return folders or list(MAILBOXES)

#: A verification code as portals actually print it: four to eight digits,
#: standing alone. Bounded on both sides so a year, a price or an order number
#: inside the same mail cannot be mistaken for one.
_CODE_RX = re.compile(r"(?<![A-Za-z0-9])([0-9]{4,8})(?![A-Za-z0-9])")

#: Words that mark the number as the code rather than any other digits in the
#: mail. At least one must appear near it.
_CODE_WORDS = (
    "code", "verification", "verify", "confirm", "one-time", "otp", "passcode",
    "security code", "kod", "doğrulama", "dogrulama", "bestätigung",
    "bestatigung", "verificatie", "vérification", "verification code",
    # SuccessFactors (Bombardier): "One-Time Password for External Candidate
    # Account Creation ... Please use the below to set your password: 144951".
    # "one-time" sits in the subject, 200 characters away; six such mails were
    # read as "no code" and every account creation timed out (2026-11-18/19).
    "password", "passwort", "kennwort", "mot de passe", "contraseña", "contrasena",
    "parola", "şifre", "sifre", "one time", "pin",
)

#: The link is read from the HTML part's href as well as from the plain text:
#: a "click this link" mail often carries the URL only inside the anchor.
_HREF_RX = re.compile(r"""href\s*=\s*["']?(https?://[^"'\s>]+)""", re.I)
_URL_RX = re.compile(r"""https?://[^\s"'<>)\]]+""", re.I)

#: What makes a link THE activation link and not the footer's job board. A
#: measured Workday mail: /AyvensCareers/activate/<token>?redirect=<the form>.
_LINK_WORDS = (
    "activate", "activation", "verify", "verification", "confirm",
    "confirmation", "validate", "token=", "key=", "code=", "otp",
    "registration", "signup", "sign-up", "setpassword", "set-password",
    "passwordreset", "password-reset", "reset-password", "resetpassword", "reset_password",
    "aktivieren", "bestatigen", "bestätigen", "dogrula", "doğrula", "onayla",
    "oobcode", "passwordless", "auth/action", "actid=",
)

#: Passwordless sign-in ("magic link") words. Measured Mercor mail:
#: firebaseapp.com/__/auth/action?mode=signIn&oobCode=... They count only
#: next to a one-time token: "log in to your account" in a job alert is not
#: the key to the account.
_WEAK_LINK_WORDS = ("signin", "sign-in", "login", "log-in", "magic", "callback")

#: Query keys that carry the one-time secret. A link without one is a page
#: ("log in to your account"), not the key to the account.
_TOKEN_KEYS = {
    "token", "code", "key", "otp", "oobcode", "ticket", "hash", "signature",
    "sig", "nonce", "t", "k", "confirmation_token", "verification_token",
    "access_token", "magic", "link", "actid",
}

#: Never these, whatever else the URL says. Unsubscribe lives in the same mail
#: and on the same host, and opening it costs the applicant the mails.
_LINK_VETO = ("unsubscribe", "optout", "opt-out", "abmelden")

#: These name a PAGE, so they veto only as a whole path segment or host label.
#: Teamtailor's link carries the job's own title ("/jobs/8836205-technical-
#: support-engineer-shift/applications/confirm_email/<uuid>"): "support"
#: vetoed the real link, the "Powered by Teamtailor" footer was opened instead
#: and Leaseweb, Axpo, Speria were never completed (2026-12-12).
_LINK_VETO_PAGES = {
    "privacy", "privacy-policy", "cookie", "cookies", "cookie-policy", "terms", "terms-of-service",
    "terms-of-use", "support", "help", "help-center", "contact", "contact-us",
}

_ASSET_RX = re.compile(r"\.(?:png|jpe?g|gif|svg|webp|ico|css|js)(?:$|\?)", re.I)

#: One-time secrets already opened in this process (or the bare URL when a
#: link carries none). Keyed by the secret, not the URL: the same mail holds
#: the link twice (text part, tracker-wrapped href) with different utm tails,
#: and reopening the second copy navigated away from the first copy's
#: still-running sign-in. An oobCode works once; the next attempt waits for a
#: NEWER mail.
_OPENED: set[str] = set()


def _tokens_of(url: str) -> set[str]:
    parts = urlsplit(url)
    found = {
        value.strip()
        for chunk in (parts.query, parts.fragment)
        for key, value in parse_qsl(chunk, keep_blank_values=False)
        if key.casefold() in _TOKEN_KEYS and len(value.strip()) >= 4
    }
    found.update(
        seg for seg in parts.path.split("/")
        if len(seg) >= 20 and re.search(r"[A-Za-z]", seg) and re.search(r"[0-9]", seg)
    )
    return found


def remember_opened(link: str) -> None:
    if link:
        _OPENED.update(_tokens_of(link) or {link})


def _already_opened(url: str) -> bool:
    return bool((_tokens_of(url) or {url}) & _OPENED)


def credentials() -> tuple[str, str]:
    address = next((os.environ.get(n, "").strip() for n in USER_ENV if os.environ.get(n)), "")
    password = next((os.environ.get(n, "").strip() for n in PASSWORD_ENV if os.environ.get(n)), "")
    return address, password.replace(" ", "")


def _parts_of(message) -> str:
    parts: list[str] = []
    for part in message.walk() if message.is_multipart() else [message]:
        if part.get_content_maintype() != "text":
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            parts.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
        except Exception:
            continue
    return " ".join(parts)


def _text_of(message) -> str:
    body = _parts_of(message)
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", body, flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    return re.sub(r"\s+", " ", body)


def _header(message, name: str) -> str:
    try:
        return str(make_header(decode_header(message.get(name, "") or "")))
    except Exception:
        return str(message.get(name, "") or "")


#: A code made of letters AND digits ("aB3dE5gH"): Greenhouse mails an
#: 8-character one and asks for "the 8-character code"; the digit reader took
#: a 4-digit number from the same mail and the application was not sent.
#: Equinix mails five ("BNJ35"), 2026-11-09.
_ALNUM_CODE_RX = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{5,12})(?![A-Za-z0-9])")


def _code_in(text: str, length: int = 0) -> str:
    """The code a human would type, or "" when the mail carries no code.

    ``length`` is what the page asked for ("enter the 8-character code");
    when known, only a code of that length is taken.
    """
    # A LINK IS NOT A CODE. Equinix's unsubscribe URL carries "...fc258410b..."
    # in a hex token; read as the 6-digit code it beat the real "BQO59".
    text = re.sub(r"(?:https?://|www\.)\S+", " ", str(text or ""))
    # THE JOB'S NUMBER IS NOT THE CODE. Stanford's Oracle mail says "Verify your
    # identity for <job title> - 201130": six digits beside "verify", typed as
    # the code and refused (2026-12-24). Without it the real code is found; a
    # mail whose only number stands there keeps it.
    posting = re.sub(
        r"(?i)(\b(?:for|position|job|role|requisition|application)\b[^\n:]{2,120}?\s[-\u2013\u2014#(]\s*)[0-9]{4,8}(?![A-Za-z0-9])",
        r"\1", text)
    if posting != text:
        code = _code_in(posting, length)
        if code:
            return code
    lowered = text.casefold()

    def near_words(start: int, end: int) -> bool:
        window = lowered[max(0, start - 120):min(len(text), end + 120)]
        return any(word in window for word in _CODE_WORDS)

    alnum = [
        m for m in _ALNUM_CODE_RX.finditer(text)
        if re.search(r"[0-9]", m.group(1)) and re.search(r"[A-Za-z]", m.group(1))
        and near_words(*m.span(1))
    ]
    if length:
        for match in [*_CODE_RX.finditer(text), *alnum]:
            if len(match.group(1)) == length and near_words(*match.span(1)):
                return match.group(1)
    best = ""
    for match in _CODE_RX.finditer(text):
        start, end = match.span(1)
        if near_words(start, end):
            # A 6-digit code is the overwhelming norm; prefer it over a 4-digit
            # number that happened to sit beside the word "code".
            if len(match.group(1)) == 6:
                return match.group(1)
            best = best or match.group(1)
    if alnum and (not best or len(best) < 6):
        return alnum[0].group(1)
    return best


def _links_in(message) -> list[str]:
    raw = _parts_of(message)
    seen: set[str] = set()
    out: list[str] = []
    for url in _HREF_RX.findall(raw) + _URL_RX.findall(raw):
        url = html.unescape(str(url)).rstrip(".,;:)]\"'>")
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _on_hosts(host: str, hosts: tuple[str, ...]) -> bool:
    host = str(host or "").casefold().rstrip(".")
    return bool(host) and any(host == h or host.endswith("." + h) for h in hosts)


def _embedded_urls(url: str, depth: int = 2) -> list[str]:
    """URLs carried inside ``url``'s query or fragment, a level or two deep.

    Auth providers host the one-time link themselves and say where to go next
    in a parameter: Firebase ``continueUrl``, Auth0 ``redirect_uri``, Supabase
    ``redirect_to``, Workday ``redirect``.
    """
    if depth <= 0:
        return []
    parts = urlsplit(url)
    out: list[str] = []
    for chunk in (parts.query, parts.fragment):
        for _, value in parse_qsl(chunk, keep_blank_values=False):
            value = value.strip()
            if re.match(r"https?://", value, re.I):
                out.append(value)
                out.extend(_embedded_urls(value, depth - 1))
    return out


def _carries_token(url: str) -> bool:
    # Workday: /activate/<token>. A path segment that long and mixed is a key.
    return bool(_tokens_of(url))


def _link_score(url: str, hosts: tuple[str, ...]) -> int:
    """How surely ``url`` is THIS portal's activation link; 0 = not it.

    Chosen by WHERE it leads, not by who sent it: the Workday mail comes from
    ayvens@otp.workday.com while the account lives on
    ayvens.wd3.myworkdayjobs.com. A link on the portal's own host qualifies
    with an activation word. A link on an auth provider's host (Mercor:
    mercor-prod-firebase.firebaseapp.com) qualifies only when it carries a
    one-time token AND its continue/redirect parameter comes back to the
    portal -- so no other mail in the inbox can steer the browser elsewhere.
    """
    if not url or _ASSET_RX.search(urlsplit(url).path or "") or _already_opened(url):
        return 0
    lowered = url.casefold()
    own = urlsplit(url)
    # Veto on the link itself, not on where it continues to: a redirect back
    # to an "IT Support Specialist" posting still is the activation link.
    own_words = [own.netloc, own.path] + [
        f"{key} {'' if re.match(r'(?:https?://|/)', value, re.I) else value}"
        for chunk in (own.query, own.fragment)
        for key, value in parse_qsl(chunk, keep_blank_values=True)
    ]
    if any(word in " ".join(own_words).casefold() for word in _LINK_VETO):
        return 0
    if _LINK_VETO_PAGES & set(re.split(r"[/.]", f"{own.netloc}{own.path}".casefold())):
        return 0
    token = _carries_token(url)
    # A campaign tag names the mail, not the link: the footer's bare home page
    # carries utm_source=verify_email_for_job_application.
    lowered = re.sub(r"(?<=[?&])utm_[a-z]+=[^&#]*", "", lowered)
    score = sum(1 for word in _LINK_WORDS if word in lowered)
    if token:
        score += sum(1 for word in _WEAK_LINK_WORDS if word in lowered)
    if not score:
        return 0
    if _on_hosts(own.hostname or "", hosts):
        return score + (2 if token else 0)
    if token and any(
        _on_hosts(urlsplit(inner).hostname or "", hosts) for inner in _embedded_urls(url)
    ):
        return score + 1
    return 0


def _sender_is_portal(message, hosts: tuple[str, ...]) -> bool:
    address = email.utils.parseaddr(_header(message, "From"))[1]
    domain = address.rpartition("@")[2].casefold()
    return _on_hosts(domain, hosts)


def _redirect_target(url: str, hosts: tuple[str, ...]) -> str:
    """Follow a click tracker's redirects until a hop qualifies, WITHOUT
    requesting that hop.

    HTML-only mails wrap every link in a tracker (e.customeriomail.com/e/c/...,
    ct.sendgrid.net/ls/click). The tracker's Location header names the real
    link; the real link itself is never fetched here -- Supabase and Workday
    spend the token on a plain GET, and the browser has to be the one that
    spends it.
    """
    class _NoFollow(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):  # noqa: D401
            return None

    opener = urllib.request.build_opener(_NoFollow)
    current = url
    for _ in range(4):
        request = urllib.request.Request(
            current, method="GET", headers={"User-Agent": "Mozilla/5.0"}
        )
        try:
            opener.open(request, timeout=8).close()
            return ""
        except urllib.error.HTTPError as err:
            location = err.headers.get("Location") if err.code in (301, 302, 303, 307, 308) else ""
            if not location:
                return ""
            current = urljoin(current, location)
            if _link_score(current, hosts):
                return current
        except Exception:  # noqa: BLE001 - an unreachable tracker is just no link
            return ""
    return ""


_TRACKER_CACHE: dict[tuple[str, tuple[str, ...]], str] = {}


def _link_in(message, hosts: tuple[str, ...]) -> str:
    """The activation link in ``message`` for this portal, or ""."""
    links = _links_in(message)
    best, best_score = "", 0
    for url in links:
        score = _link_score(url, hosts)
        # Ties go to the longer URL: that is the one carrying the token.
        if score and (score, len(url)) > (best_score, len(best)):
            best, best_score = url, score
    if best or not _sender_is_portal(message, hosts):
        return best
    # The portal's own mail with no readable link: every href is a tracker.
    for url in links[:8]:
        if _ASSET_RX.search(urlsplit(url).path or "") or _on_hosts(urlsplit(url).hostname or "", hosts):
            continue
        key = (url, hosts)
        if key not in _TRACKER_CACHE:
            _TRACKER_CACHE[key] = _redirect_target(url, hosts)
        if _TRACKER_CACHE[key] and not _already_opened(_TRACKER_CACHE[key]):
            return _TRACKER_CACHE[key]
    return ""


def _poll_mailbox(
    pick: Callable[[object], str],
    *,
    since: float,
    timeout_seconds: float,
    poll_seconds: float,
    label: str,
    stop: Callable[[], bool] | None = None,
    fresh_after: float = 0.0,
    grace_seconds: float = 20.0,
) -> str:
    """Walk recent mail read-only until ``pick`` answers, time runs out or
    ``stop()`` says the wait is over (a human hold that ended).

    The newest answering mail wins. One older than ``fresh_after`` is held
    for ``grace_seconds`` first: the wall is often reached a few seconds
    before its mail lands, and a previous attempt's mail from the same portal
    is a spent link -- opening it navigates away from the page that is still
    waiting for the new one.
    """
    address, password = credentials()
    if not address or not password:
        print(f"      ! {label}: GMAIL_ADDRESS/GMAIL_APP_PASSWORD tanımlı değil")
        return ""
    from ..unattended import offline_seconds

    started = time.monotonic()
    deadline = started + max(10.0, float(timeout_seconds))
    offline_before = offline_seconds()
    # IMAP's SINCE granularity is a day; the message list is filtered by the
    # real timestamp below, so only mail newer than the click can win.
    search_date = time.strftime("%d-%b-%Y", time.gmtime(max(0.0, since - 86_400)))
    stopped = stop or (lambda: False)
    seen: set[bytes] = set()
    held = ""

    while time.monotonic() < deadline and not stopped():
        # No internet, no mail: that time does not count against the wait.
        offline_now = offline_seconds()
        deadline, offline_before = deadline + offline_now - offline_before, offline_now
        best, best_stamp = "", 0.0
        # A mailbox wait is work, not a hang: the unattended watchdog killed a
        # live verification-code wait at 180 s (2026-11-19 09:07).
        try:
            from ..unattended import beat

            beat()
        except Exception:  # noqa: BLE001
            pass
        try:
            conn = imaplib.IMAP4_SSL(GMAIL_HOST, GMAIL_PORT, timeout=30)
            try:
                conn.login(address, password)
                # All Mail and Spam: a code filed by a filter, sorted into
                # Promotions or archived is not in INBOX at all.
                for box in _mailboxes(conn):
                    # readonly: the mailbox is the applicant's, not the engine's.
                    if conn.select(box, readonly=True)[0] != "OK":
                        continue
                    status, data = conn.search(None, "SINCE", search_date)
                    # All Mail holds every folder at once, so the day's window
                    # is wider here than it was in the inbox alone.
                    ids = (data[0].split() if status == "OK" and data and data[0] else [])[-200:]
                    # Messages arrive in order, so once several in a row are
                    # older than the window the rest of the folder is too: the
                    # walk stops instead of fetching a day of All Mail headers.
                    too_old = 0
                    for raw_id in reversed(ids):
                        if stopped():
                            return ""
                        status, head = conn.fetch(raw_id, "(BODY.PEEK[HEADER.FIELDS (DATE MESSAGE-ID)])")
                        if status != "OK" or not head or not isinstance(head[0], tuple):
                            continue
                        header = email.message_from_bytes(head[0][1])
                        stamp = email.utils.parsedate_to_datetime(_header(header, "Date"))
                        stamp_ts = stamp.timestamp() if stamp is not None else time.time()
                        if stamp_ts < since - 120:
                            too_old += 1
                            if too_old >= 5:
                                break
                            continue
                        too_old = 0
                        if stamp_ts <= best_stamp:
                            continue
                        mid = (_header(header, "Message-ID") or f"{box}:{raw_id!r}").encode()
                        if mid in seen:
                            continue
                        status, payload = conn.fetch(raw_id, "(BODY.PEEK[])")
                        if status != "OK" or not payload or not isinstance(payload[0], tuple):
                            continue
                        found = pick(email.message_from_bytes(payload[0][1]))
                        if found:
                            best, best_stamp = found, stamp_ts
                            break  # Newest first: the rest of this box is older.
                        seen.add(mid)
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass
        except Exception as exc:  # noqa: BLE001 - a mailbox hiccup is not fatal
            obs.swallowed(exc, f"poll_mailbox:{label}")
        if best:
            if best_stamp >= fresh_after - 120 or time.monotonic() - started >= grace_seconds:
                return best
            held = best
        pause_until = time.monotonic() + max(2.0, float(poll_seconds))
        while time.monotonic() < min(pause_until, deadline) and not stopped():
            time.sleep(0.25)
    return "" if stopped() else held


#: A PORTAL CAN OUTSOURCE THE MAIL THAT LOGS YOU IN.
#:
#: talent.serviceglobal.com showed "Enter passcode - a 6-digit pass code was
#: sent to you"; the mail came from login@stytch.com and named the portal
#: "Serviceo Candidate Portal" -- neither the host nor the employer's own name
#: ("Iron Systems, Inc") appears anywhere in it, so the sender filter threw the
#: code away and the run stopped on a page whose code was already in the inbox.
#: Stytch, Auth0, Okta, Descope, Clerk and Firebase all mail like this and
#: naming them would be the same losing game as naming job boards, so the
#: SENTENCE is the signal: a mail that says it carries a one-time login code is
#: what this function was waiting for. It is used only after the portal's own
#: name has had its turn, and only inside the wait this page opened -- a
#: marketing mail with six digits in it says none of these things.
_LOGIN_CODE_MAIL = re.compile(
    r"one[\s-]?time\s+(?:code|password|passcode|login|pass\s?code)"
    r"|(?:login|log[\s-]?in|sign[\s-]?in|security|verification|confirmation|access|authentication)"
    r"\s+(?:code|passcode|pin)"
    r"|passcode|einmal(?:code|passwort|kennwort)|anmeldecode|best[aä]tigungscode|verifizierungscode"
    r"|code\s+de\s+(?:connexion|v[ée]rification)|c[oó]digo\s+de\s+(?:acceso|verificaci[oó]n)"
    r"|codice\s+(?:di\s+accesso|di\s+verifica)|verificatiecode|inlogcode"
    r"|(?:giri[sş]|do[gğ]rulama)\s+kodu"
    # Ikano: "Candidate registration code ... use this 6-digit code".
    r"|registration\s+code|\b\d-digit\s+code|your\s+code\s*:"
    # Wesco (Oracle): "we need to confirm your identity. Please enter the code
    # below when prompted" -- in the inbox a second after Submit, never read,
    # the finished application expired (2026-12-12).
    r"|confirm\s+your\s+identity|enter\s+(?:the|this)\s+(?:following\s+)?code|code\s+expires\s+in",
    re.I,
)


_USED_CODES_FILE = Path(__file__).resolve().parents[3] / "data" / "external_runtime" / "used_email_codes.json"


def _used_codes() -> dict[str, float]:
    """Codes typed in the last day and when (hashes; the codes are never stored)."""
    try:
        rows = json.loads(_USED_CODES_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    cutoff = time.time() - 86400
    return {h: float(at) for h, at in dict(rows).items() if float(at) >= cutoff}


def _code_hash(code: str) -> str:
    import hashlib
    return hashlib.sha256(str(code).encode("utf-8")).hexdigest()[:24]


def _remember_code(code: str) -> None:
    try:
        rows = json.loads(_USED_CODES_FILE.read_text(encoding="utf-8")) if _USED_CODES_FILE.exists() else {}
    except Exception:  # noqa: BLE001
        rows = {}
    cutoff = time.time() - 86400
    rows = {h: at for h, at in dict(rows).items() if float(at) >= cutoff}
    rows[_code_hash(code)] = time.time()
    try:
        _USED_CODES_FILE.parent.mkdir(parents=True, exist_ok=True)
        _USED_CODES_FILE.write_text(json.dumps(rows), encoding="utf-8")
    except OSError:
        pass


def fetch_verification_code(
    senders: Iterable[str],
    *,
    since: float,
    timeout_seconds: float = 120.0,
    poll_seconds: float = 6.0,
    stop: Callable[[], bool] | None = None,
    fresh_after: float = 0.0,
    length: int = 0,
) -> str:
    """Wait for a code addressed to this applicant from one of ``senders``.

    ``senders`` are substrings matched against From/Subject - normally the
    portal's host ("emagine.org") and its name - so a code from an unrelated
    service is never typed into this form. When none of them answers, a mail
    that names itself a one-time login code is taken instead: see
    ``_LOGIN_CODE_MAIL``.
    """
    wanted = [str(s).strip().casefold() for s in senders if str(s).strip()]
    used = _used_codes()

    def pick_with(strict: bool) -> Callable[[object], str]:
        def pick(message) -> str:
            subject = _header(message, "Subject")
            haystack = f"{_header(message, 'From')} {subject}".casefold()
            body = _text_of(message)
            code = _code_in(f"{subject} {body}", length)
            # A CODE ALREADY TYPED IS SPENT. Two TheFork applications a minute
            # apart: the second took the first one's code (same subject, still
            # inside the time window) and was refused (2026-11-13).
            if not code:
                return ""
            spent_at = used.get(_code_hash(code))
            if spent_at is not None:
                # ...unless the site mailed it AGAIN after that: Volkswagen's
                # SuccessFactors sends the same six digits twice (2026-12-25).
                try:
                    sent = email.utils.parsedate_to_datetime(_header(message, "Date")).timestamp()
                except Exception:  # noqa: BLE001
                    sent = 0.0
                if sent < spent_at:
                    return ""
            # "ikanopeople" (portal) is "ikano.people@ikano.se" (sender).
            squashed = re.sub(r"[^a-z0-9]", "", haystack)
            if not wanted or any(word in haystack or re.sub(r"[^a-z0-9]", "", word) in squashed
                                 for word in wanted):
                return code
            if strict:
                return ""
            return code if _LOGIN_CODE_MAIL.search(f"{subject} {body[:600]}") else ""
        return pick

    # The portal's own name goes first and gets most of the wait; only what is
    # left over is offered to a mail that merely says it is a login code.
    strict_budget = min(30.0, max(10.0, float(timeout_seconds) / 3.0))
    code = _poll_mailbox(
        pick_with(True),
        since=since,
        timeout_seconds=strict_budget,
        poll_seconds=poll_seconds,
        label="e-posta kodu",
        stop=stop,
        fresh_after=fresh_after,
    )
    if not code and float(timeout_seconds) > strict_budget and (stop is None or not stop()):
        code = _poll_mailbox(
            pick_with(False),
            since=since,
            timeout_seconds=float(timeout_seconds) - strict_budget,
            poll_seconds=poll_seconds,
            label="e-posta kodu (giriş sağlayıcısı)",
            stop=stop,
            fresh_after=fresh_after,
        )
    if code:
        _remember_code(code)
        print(f"      -> e-posta doğrulama kodu alındı ({len(code)} karakter)")
        obs.event("account.email_code_found", digits=len(code))
        return code
    if stop is None or not stop():
        print("      ! e-posta doğrulama kodu gelmedi")
        obs.event("account.email_code_missing", level="WARNING")
    return ""


def fetch_verification_link(
    hosts: Iterable[str],
    *,
    since: float,
    timeout_seconds: float = 180.0,
    poll_seconds: float = 6.0,
    stop: Callable[[], bool] | None = None,
    fresh_after: float = 0.0,
) -> str:
    """Wait for the account-activation link that points back at ``hosts``.

    ``hosts`` are the portal's own hostname and its registrable domain. A link
    is opened only when it leads back there (`_link_score`), so no other mail
    sitting in the inbox can steer the browser.
    """
    wanted = tuple(str(h).strip().casefold().lstrip(".") for h in hosts if str(h).strip())
    if not wanted:
        return ""

    link = _poll_mailbox(
        lambda message: _link_in(message, wanted),
        since=since,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        label="e-posta doğrulama linki",
        stop=stop,
        fresh_after=fresh_after,
    )
    if link:
        print(f"      -> hesap doğrulama linki bulundu ({urlsplit(link).hostname})")
        obs.event("account.verification_link_found", host=str(urlsplit(link).hostname or "")[:120])
        return link
    if stop is None or not stop():
        print("      ! hesap doğrulama linki gelmedi")
        obs.event("account.verification_link_missing", level="WARNING")
    return ""


def fetch_access_code(
    *,
    since: float,
    timeout_seconds: float = 120.0,
    poll_seconds: float = 6.0,
    stop: Callable[[], bool] | None = None,
) -> tuple[str, str]:
    """(user name, access code) from a Taleo "Registration Confirmation" mail.

    NATO's Taleo registration mails "User Name: zoe.sample / Access Code:
    qSm/FUO8=QE" and no link: the code is the first password of the account
    and the login page then asks for a new one (2026-11-10).
    """
    found: dict[str, str] = {}

    def pick(message) -> str:
        body = re.sub(r"(?:&nbsp;|\s)+", " ", _text_of(message))
        code = re.search(r"Access Code\s*:\s*(\S+)", body, re.I)
        if not code:
            return ""
        user = re.search(r"User ?Name\s*:\s*(\S+)", body, re.I)
        found["user"] = user.group(1) if user else ""
        return code.group(1)

    code = _poll_mailbox(
        pick, since=since, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds,
        label="erişim kodu", stop=stop, fresh_after=since,
    )
    return found.get("user", ""), code
