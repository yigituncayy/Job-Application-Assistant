from __future__ import annotations

"""Read-only Gmail access over IMAP, on the stdlib alone.

Why IMAP and not the Gmail API
------------------------------
The Gmail API would add ``google-api-python-client`` plus ``google-auth`` and
their transitive tree to a project whose entire dependency list is Playwright,
and it needs a Google Cloud project with an OAuth consent screen.  While that
screen is in *Testing* status Google expires the refresh token every seven
days, so a mailbox triage tool the user runs each morning would break weekly
and each repair is a browser consent round-trip.  IMAP with an app password is
``imaplib`` -- already installed -- and the credential does not expire.

Two invariants, both load-bearing:

* **Nothing is ever modified.**  The mailbox is selected with ``readonly=True``
  and every fetch uses ``BODY.PEEK[]`` rather than ``BODY[]``, so reading a
  message here does not set ``\\Seen`` on it.  The whole point of the report is
  to tell the user what is unread; a fetch that marks mail read would destroy
  the signal it is measuring.
* **The password never leaves this module.**  It is read from the environment
  at connect time and scrubbed from any exception text, the same rule
  ``ai/provider.py`` applies to API keys.
"""

import email
import email.policy
import imaplib
import os
import re
import socket
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime

from . import ics
from .models import MailMessage
from .. import obs

GMAIL_HOST = "imap.gmail.com"
GMAIL_PORT = 993

#: Env vars, in the order they are consulted.
USER_ENV = ("GMAIL_ADDRESS", "GMAIL_USER")
PASSWORD_ENV = ("GMAIL_APP_PASSWORD", "GMAIL_PASSWORD")

_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
_BREAK_RE = re.compile(r"<\s*(br|/p|/div|/tr|/li|/h[1-6])\s*[^>]*>", re.I)
_HTML_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_BLANK_RE = re.compile(r"\n{3,}")
_LINK_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_UID_RE = re.compile(rb"UID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")
_THRID_RE = re.compile(rb"X-GM-THRID\s+(\d+)")
#: One LIST line: (flags) "delimiter" name
_FOLDER_RX = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$')


class MailboxError(RuntimeError):
    """Any failure the caller should report rather than crash on."""


def _redact(text: str) -> str:
    out = str(text)
    for name in PASSWORD_ENV:
        secret = os.environ.get(name)
        if secret:
            out = out.replace(secret, "***")
    return out


def credentials() -> tuple[str, str]:
    """(address, app password) from the environment. Never logged."""
    address = ""
    for name in USER_ENV:
        address = (os.environ.get(name) or "").strip()
        if address:
            break
    password = ""
    for name in PASSWORD_ENV:
        password = (os.environ.get(name) or "").strip()
        if password:
            break
    # Google prints app passwords in four groups of four; users paste them
    # with the spaces and Gmail rejects that, which reads as a wrong password.
    password = password.replace(" ", "")
    return address, password


def decode_field(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "imap_decode_header")
        return str(raw).strip()


def html_to_text(html: str) -> str:
    import html as html_module

    text = _TAG_RE.sub(" ", html or "")
    text = _BREAK_RE.sub("\n", text)
    text = _HTML_RE.sub(" ", text)
    text = html_module.unescape(text)
    text = _WS_RE.sub(" ", text)
    return _BLANK_RE.sub("\n\n", text).strip()


_MARKUP_START = re.compile(r"^<(!doctype|\?xml|html|head|body|div|table|center|p|span|font|tbody|tr|td|a|img|style)\b", re.I)


def _looks_like_markup(text: str) -> bool:
    """Does this text/plain part actually contain an HTML document?

    Checked on the bytes rather than the declared Content-Type, because
    senders get it wrong: jobhound.mt shipped a full document and micro1.ai
    opened with a bare ``<div style="...">``. The first version only caught a
    leading ``<!doctype``, so micro1's summary line in the report was
    ``<div> <div style="margin-bottom: 30px"> <img src=...``.

    Starting with a tag is the reliable signal -- prose that happens to
    mention ``<b>`` does not begin with it -- with a density check as a
    second route for markup that starts with a comment or a stray newline.
    """
    head = (text or "").lstrip()[:600]
    if _MARKUP_START.match(head):
        return True
    lowered = head.casefold()
    return lowered.count("<") >= 5 and any(
        tag in lowered for tag in ("<table", "<div", "<body", "<span", "<td")
    )


def _part_text(part: Message) -> str:
    try:
        payload = part.get_payload(decode=True)
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "imap_part_payload")
        return ""
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    for candidate in (charset, "utf-8", "cp1254", "latin-1"):
        try:
            return payload.decode(candidate, errors="strict")
        except Exception:
            continue
    return payload.decode("utf-8", errors="replace")


def parse_message(
    raw: bytes,
    *,
    uid: int,
    folder: str,
    uid_validity: int = 0,
    seen: bool = False,
    answered: bool = False,
    thread_key: str = "",
    body_limit: int = 20000,
) -> MailMessage:
    """Decode one RFC 822 blob into the shape the rules engine wants."""
    message = email.message_from_bytes(raw, policy=email.policy.compat32)

    # Address first, decoding after: an encoded display name can decode to a
    # comma ("Careers portal for Coloplast, Atos") and parseaddr then reads the
    # name as the address, or nothing at all.
    from_name, from_email = parseaddr(str(message.get("From") or ""))
    from_name = decode_field(from_name)
    from_email = from_email or parseaddr(decode_field(message.get("From")))[1]
    _, reply_to = parseaddr(decode_field(message.get("Reply-To")))

    when: datetime | None = None
    try:
        header_date = message.get("Date")
        if header_date:
            when = parsedate_to_datetime(header_date)
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "imap_parse_date")

    mail = MailMessage(
        uid=uid,
        folder=folder,
        uid_validity=uid_validity,
        message_id=decode_field(message.get("Message-ID")) or f"{folder}:{uid}",
        thread_key=thread_key or decode_field(message.get("References")).split(" ")[0],
        subject=decode_field(message.get("Subject")),
        from_name=from_name,
        from_email=from_email.casefold(),
        to=decode_field(message.get("To")),
        reply_to=reply_to.casefold(),
        date=when,
        seen=seen,
        answered=answered,
        list_unsubscribe=bool(message.get("List-Unsubscribe")),
        auto_submitted=str(message.get("Auto-Submitted") or "").casefold().startswith("auto"),
    )

    plain_parts: list[str] = []
    html_parts: list[str] = []
    calendar_parts: list[str] = []

    for part in message.walk():
        if part.is_multipart():
            continue
        content_type = (part.get_content_type() or "").casefold()
        disposition = str(part.get("Content-Disposition") or "").casefold()
        filename = decode_field(part.get_filename())

        if filename:
            mail.attachment_names.append(filename)
            mail.has_attachments = True

        if content_type == "text/calendar" or filename.casefold().endswith(".ics"):
            calendar_parts.append(_part_text(part))
            continue
        if "attachment" in disposition:
            continue
        if content_type == "text/plain":
            plain_parts.append(_part_text(part))
        elif content_type == "text/html":
            html_parts.append(_part_text(part))

    body = "\n\n".join(chunk for chunk in plain_parts if chunk.strip())
    if not body.strip() and html_parts:
        body = "\n\n".join(html_to_text(chunk) for chunk in html_parts)
    elif _looks_like_markup(body):
        # Some senders put the HTML document itself in the text/plain part.
        # Two jobhound.mt mails did, and their one-line summary in the report
        # was "<!doctype html> <html xmlns=...". Trusting the declared
        # Content-Type over the actual bytes is what produced that.
        body = html_to_text(body)
    mail.body = body[:body_limit]
    # Long enough to decide whether a verdict is right without opening
    # Gmail; the window quotes this.
    mail.snippet = " ".join(mail.body.split())[:1500]

    seen_links: set[str] = set()
    for source in (mail.body, *html_parts):
        for link in _LINK_RE.findall(source or ""):
            cleaned = link.rstrip(".,);:'\"")
            key = cleaned.casefold()
            if key not in seen_links:
                seen_links.add(key)
                mail.links.append(cleaned)
            if len(mail.links) >= 60:
                break
        if len(mail.links) >= 60:
            break

    for chunk in calendar_parts:
        try:
            mail.events.extend(ics.parse(chunk))
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "imap_parse_ics")

    return mail


class GmailReader:
    """A connected, read-only IMAP session.

    Used as a context manager so the socket is closed even when triage raises.
    """

    def __init__(
        self,
        address: str = "",
        password: str = "",
        *,
        host: str = GMAIL_HOST,
        port: int = GMAIL_PORT,
        timeout: float = 30.0,
    ) -> None:
        env_address, env_password = credentials()
        self.address = address or env_address
        self._password = password or env_password
        self.host = host
        self.port = port
        self.timeout = timeout
        self.conn: imaplib.IMAP4_SSL | None = None
        self.uid_validity = 0
        self.folder = ""
        self._supports_gmail_ext = True

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "GmailReader":
        self.connect()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def connect(self) -> None:
        if not self.address or not self._password:
            raise MailboxError(
                "Gmail adresi veya uygulama sifresi tanimli degil. "
                "Kurulum icin: powershell -ExecutionPolicy Bypass "
                "-File tools/setup_gmail.ps1"
            )
        try:
            self.conn = imaplib.IMAP4_SSL(self.host, self.port, timeout=self.timeout)
        except (OSError, socket.timeout) as exc:
            raise MailboxError(f"IMAP baglantisi kurulamadi: {_redact(str(exc))}") from None
        try:
            self.conn.login(self.address, self._password)
        except imaplib.IMAP4.error as exc:
            detail = _redact(str(exc))
            if "AUTHENTICATIONFAILED" in detail.upper() or "Invalid credentials" in detail:
                raise MailboxError(
                    "Gmail girisi reddedildi. Normal hesap sifresi calismaz; "
                    "2 adimli dogrulama acik olmali ve 16 haneli uygulama "
                    "sifresi kullanilmali (tools/setup_gmail.ps1)."
                ) from None
            raise MailboxError(f"Gmail girisi basarisiz: {detail}") from None
        obs.event("mail.connected", account=self.address, host=self.host)

    def close(self) -> None:
        if self.conn is None:
            return
        try:
            self.conn.logout()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "imap_logout")
        finally:
            self.conn = None

    # -- reading -----------------------------------------------------------

    def folders(self) -> list[str]:
        if self.conn is None:
            return []
        try:
            status, data = self.conn.list()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "imap_list_folders")
            return []
        if status != "OK":
            return []
        names: list[str] = []
        for row in data or []:
            text = row.decode("utf-8", errors="replace") if isinstance(row, bytes) else str(row)
            quoted = text.rsplit(' "', 1)
            names.append(quoted[-1].strip('"') if len(quoted) == 2 else text.split()[-1])
        return names

    def every_folder(self) -> list[str]:
        """All Mail plus Spam: everything the account holds, read once.

        INBOX is not the mailbox. Gmail files mail under Promotions, Updates
        and Social, filters archive it, and a recruiter who fails SPF lands in
        Spam -- and the applicant found exactly this, job mail the report had
        never seen because it was never in INBOX.

        The folders are found by the server's own special-use flags rather
        than named here, because their names are localised: this account's
        Gmail is Turkish, where All Mail is "[Gmail]/Tüm Postalar". ``\\Junk``
        happened to stay "Spam" only by luck. All Mail is a superset of INBOX,
        so reading it instead of INBOX is one folder fewer, not one more.
        """
        if self.conn is None:
            return ["INBOX"]
        try:
            status, data = self.conn.list()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "imap_list_special")
            return ["INBOX"]
        if status != "OK":
            return ["INBOX"]

        every: list[str] = []
        junk: list[str] = []
        for row in data or []:
            blob = row if isinstance(row, (bytes, bytearray)) else str(row).encode()
            match = _FOLDER_RX.match(bytes(blob).strip())
            if not match:
                continue
            flags = match.group("flags").lower()
            if b"\\noselect" in flags:
                continue
            if not any(flag in flags for flag in (b"\\all", b"\\junk")):
                continue
            name = match.group("name").decode("utf-8", "replace").strip().strip('"')
            if not name:
                continue
            (every if b"\\all" in flags else junk).append(name)
        found = every + junk
        # No special-use flags at all (a non-Gmail server, a proxy): INBOX is
        # still better than nothing.
        return found or ["INBOX"]

    def select(self, folder: str = "INBOX") -> int:
        """Open a folder read-only. Returns its UIDVALIDITY."""
        if self.conn is None:
            raise MailboxError("IMAP oturumu acik degil")
        name = folder if folder.startswith('"') or " " not in folder else f'"{folder}"'
        status, _ = self.conn.select(name, readonly=True)
        if status != "OK":
            raise MailboxError(f"Klasor acilamadi: {folder}")
        self.folder = folder
        self.uid_validity = 0
        try:
            # IMAP4.response() returns (code, [data]) -- the code that was
            # asked for, never "OK".  Testing for "OK" here silently left
            # every run with uid_validity=0, which is stable enough that the
            # skip-known-UIDs path still worked, and would have quietly
            # stopped working the day Gmail reset the folder's UIDVALIDITY:
            # stale UIDs would have matched and new mail been skipped.
            _code, data = self.conn.response("UIDVALIDITY")
            if data and data[0]:
                self.uid_validity = int(data[0])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "imap_uidvalidity")
        return self.uid_validity

    def search_since(self, days: int, *, gmail_query: str = "") -> list[int]:
        """UIDs of messages newer than ``days``.

        ``gmail_query`` uses Gmail's X-GM-RAW extension when supplied, which
        accepts the same syntax as the Gmail search box.  It is optional
        because it is not standard IMAP: any failure falls back to SINCE.
        """
        if self.conn is None:
            return []
        if gmail_query:
            uids = self._search_raw(gmail_query)
            if uids is not None:
                return uids
        since = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).strftime("%d-%b-%Y")
        try:
            status, data = self.conn.uid("SEARCH", None, "SINCE", since)
        except Exception as exc:
            raise MailboxError(f"IMAP arama basarisiz: {_redact(str(exc))}") from None
        if status != "OK":
            return []
        return [int(token) for token in (data[0] or b"").split() if token.isdigit()]

    def _search_raw(self, query: str) -> list[int] | None:
        try:
            status, data = self.conn.uid("SEARCH", "X-GM-RAW", f'"{query}"')
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "imap_gmail_raw_search")
            return None
        if status != "OK":
            return None
        return [int(token) for token in (data[0] or b"").split() if token.isdigit()]

    def flags(self, uids: list[int]) -> dict[int, tuple[bool, bool]]:
        """{uid: (seen, answered)} without downloading any bodies.

        Used to re-check whether a meeting mail triaged on an earlier run has
        since been opened, which is the difference between "upcoming" and
        "missed".
        """
        if self.conn is None or not uids:
            return {}
        out: dict[int, tuple[bool, bool]] = {}
        ordered = sorted(set(int(uid) for uid in uids))
        for start in range(0, len(ordered), 200):
            chunk = ordered[start : start + 200]
            try:
                status, data = self.conn.uid(
                    "FETCH", ",".join(str(uid) for uid in chunk), "(UID FLAGS)"
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "imap_fetch_flags")
                continue
            if status != "OK":
                continue
            for item in data or []:
                blob = item[0] if isinstance(item, tuple) else item
                if not isinstance(blob, (bytes, bytearray)):
                    continue
                uid_match = _UID_RE.search(blob)
                flags_match = _FLAGS_RE.search(blob)
                if not uid_match:
                    continue
                text = flags_match.group(1).decode("ascii", "replace") if flags_match else ""
                out[int(uid_match.group(1))] = ("\\Seen" in text, "\\Answered" in text)
        return out

    def fetch(self, uids: list[int], *, batch: int = 20) -> list[MailMessage]:
        """Fetch and parse messages, without marking any of them read."""
        if self.conn is None or not uids:
            return []
        out: list[MailMessage] = []
        ordered = sorted(set(int(uid) for uid in uids))
        for start in range(0, len(ordered), max(1, batch)):
            chunk = ordered[start : start + max(1, batch)]
            out.extend(self._fetch_chunk(chunk))
        return out

    def _fetch_items(self) -> str:
        if self._supports_gmail_ext:
            return "(UID FLAGS X-GM-THRID BODY.PEEK[])"
        return "(UID FLAGS BODY.PEEK[])"

    def _fetch_chunk(self, uids: list[int]) -> list[MailMessage]:
        joined = ",".join(str(uid) for uid in uids)
        try:
            status, data = self.conn.uid("FETCH", joined, self._fetch_items())
        except Exception as exc:
            if self._supports_gmail_ext:
                # Gmail extensions are not available on every proxy/mirror.
                self._supports_gmail_ext = False
                obs.event("mail.gmail_ext_disabled", detail=_redact(str(exc))[:120])
                return self._fetch_chunk(uids)
            obs.error("mail.fetch_failed", exc=exc, uids=joined[:200])
            return []
        if status != "OK":
            return []

        out: list[MailMessage] = []
        for item in data or []:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta, raw = item[0], item[1]
            if not isinstance(raw, (bytes, bytearray)):
                continue
            meta_bytes = meta if isinstance(meta, (bytes, bytearray)) else str(meta).encode()
            uid_match = _UID_RE.search(meta_bytes)
            flags_match = _FLAGS_RE.search(meta_bytes)
            thrid_match = _THRID_RE.search(meta_bytes)
            flags = (flags_match.group(1).decode("ascii", "replace") if flags_match else "")
            try:
                mail = parse_message(
                    bytes(raw),
                    uid=int(uid_match.group(1)) if uid_match else 0,
                    folder=self.folder,
                    uid_validity=self.uid_validity,
                    seen="\\Seen" in flags,
                    answered="\\Answered" in flags,
                    thread_key=(thrid_match.group(1).decode() if thrid_match else ""),
                )
            except Exception as exc:
                obs.error("mail.parse_failed", exc=exc, folder=self.folder)
                continue
            out.append(mail)
        return out
