from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import ExternalJob
from .sqlite_recovery import (
    assert_sqlite_integrity,
    is_sqlite_corruption,
    open_recovering_sqlite,
    quarantine_sqlite,
)
from .. import applicant, obs

#: A mail's "..., <first name>, thank you" ends the role it names.
_FIRST_NAME = re.escape(str(applicant.personal("first_name") or "").strip().casefold()) or "we"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


#: Query names that say where the click came from, never which job it is.
_TRACKING_QUERY = re.compile(
    r"(?i)^(?:utm_.*|source|src|gh_src|lever-source.*|ref|refid|referrer|referer|trk|trackid|tm_.*|bid|jobsite|"
    r"jobboardsource|jobpipeline|iisn?|iisjobboard.*|mode|lang|locale|_ga|gclid|fbclid|dclid|rx_.*|applysource|channel|"
    r"feed.*|campaign.*|recruitersource|postingsource|embed|gns|codes|sourcetype|appcast.*|partnerid|urlhash)$")


def posting_key(url: str) -> str:
    """The employer's posting without its tracking, or "" when no id is in it."""
    from urllib.parse import parse_qsl, urlsplit

    parts = urlsplit(str(url or ""))
    query = sorted((k.lower(), v) for k, v in parse_qsl(parts.query) if not _TRACKING_QUERY.match(k))
    path = re.sub(r"(?i)/(?:apply|applications?|applications/new|applymanually|login)?/?$", "", parts.path)
    if not parts.hostname or not re.search(r"\d{3,}|[0-9a-f]{8}-", f"{path}{query}"):
        return ""
    return f"{parts.hostname.lower()}{path.lower()}?{query}"


class ExternalDatabase:
    """Completely separate DB from Easy Apply.

    Nothing in this class touches data/linkedin_apply.db.
    """

    TERMINAL_STATUSES = {
        "ALREADY_APPLIED",
        "EASY_APPLY_SKIPPED",
        "SHORTLIST_QUEUED",
        "SHORTLIST_PREFILLING",
        "SHORTLIST_PREFILLED",
        "SHORTLIST_APPROVED",
        "SHORTLIST_APPLY_STARTED",
        "SHORTLIST_BATCH_FINISHED",
        "SHORTLIST_APPLIED",
        # LOCAL_PENDING is NOT terminal: a job left pending (a cut-off run, a
        # cool-down skip) was passed over by every later scan as "done".
        "LOCAL_SUBMITTED",
        # Link taken from LinkedIn, waiting for the applier (linkedin_budget):
        # opening it again on LinkedIn would spend a second view.
        "LINK_QUEUED",
        # The advert's language does not change: 14,378 such jobs were reopened
        # on LinkedIn each time their card came back (2026-12-02).
        "LANGUAGE_SKIPPED",
        # Three failed tries, or a week since it was found: given up for good
        # (user, 2026-10-27). Kept as a row so a later scan does not re-find it.
        "LOCAL_ABANDONED",
        # LOCAL_SKIPPED is deliberately NOT terminal: a job passed over in an
        # earlier run (Ctrl+C, a closed tab, a checkpoint) is offered again.
        # The applicant asked for it; skipping it silently lost real jobs.
        # Coğrafi ret konum değişmeden kalkmaz; ilan bir daha kuyruğa girmez.
        "LOCAL_LOCATION_BLOCKED",
        # The site's own certificate is broken: retrying tomorrow meets the same wall.
        # CAPTCHA_PENDING IS terminal (user, 2026-10-15): the person ticks the
        # CAPTCHA and sends the left-open tab; showing it again duplicated it.
        "CAPTCHA_PENDING",
        "LOCAL_UNREACHABLE",
        # Submit was pressed and the success screen was not proven: a second
        # run applied to Nitor Energy again (2026-10-14). Unknown is checked
        # by hand (tools/logs.py unconfirmed), never re-sent.
        "LOCAL_UNCONFIRMED",
        # Sent by tools/email_apply.py.
        "EMAIL_SENT", "EMAIL_SKIPPED",
        "MANUAL_REVIEW",
        "SKIPPED",
    }

    # A JOB THAT FAILED RESTS FOR A WEEK (user, 2026-10-15): the same
    # BambooHR/Lever forms came back every scan and failed the same way.
    # The scanner overwrites the status (URL_RESOLVING) on every pass, so the
    # rest is its own column, set once by the failure and read before anything.
    FAILURE_COOLDOWN_DAYS = 7
    FAILURE_STATUSES = {
        "LOCAL_FAILED", "LOCAL_SKIPPED", "LOCAL_MANUAL_REQUIRED", "LOCAL_TIMEOUT",
        "LOCAL_ACCOUNT_REQUIRED", "LOCAL_EMAIL_ONLY",
    }

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn, _ = open_recovering_sqlite(
            self.path, timeout=30, label="external_apply.db"
        )
        self._configure_and_init()

    def _configure_and_init(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def ensure_healthy(self) -> bool:
        """Recover a DB that became corrupt after process startup.

        Returns ``True`` when the existing connection was healthy and ``False``
        when a clean replacement had to be created.
        """
        try:
            assert_sqlite_integrity(self.conn)
            return True
        except sqlite3.DatabaseError as exc:
            if not is_sqlite_corruption(exc):
                raise
            try:
                self.conn.close()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "ensure_healthy")
            quarantine_sqlite(self.path)
            self.conn, _ = open_recovering_sqlite(
                self.path, timeout=30, label="external_apply.db"
            )
            self._configure_and_init()
            print("[DB-RECOVERY] external_apply.db temiz şemayla yeniden açıldı.")
            return False

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS external_jobs (
                linkedin_job_id TEXT PRIMARY KEY,
                linkedin_url TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                company TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                external_url TEXT NOT NULL DEFAULT '',
                final_url TEXT NOT NULL DEFAULT '',
                ats TEXT NOT NULL DEFAULT 'unknown',
                route TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL DEFAULT 'DISCOVERED',
                shortlist_id TEXT NOT NULL DEFAULT '',
                shortlist_prefill TEXT NOT NULL DEFAULT '',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                discovered_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                applied_at TEXT
            );

            CREATE TABLE IF NOT EXISTS external_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                linkedin_job_id TEXT,
                level TEXT NOT NULL,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_external_status
                ON external_jobs(status);
            CREATE INDEX IF NOT EXISTS idx_external_route
                ON external_jobs(route);
            CREATE INDEX IF NOT EXISTS idx_external_ats
                ON external_jobs(ats);
            """
        )
        columns = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(external_jobs)")}
        if "retry_after" not in columns:
            self.conn.execute("ALTER TABLE external_jobs ADD COLUMN retry_after TEXT")
        if "retry_count" not in columns:
            self.conn.execute("ALTER TABLE external_jobs ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    def upsert_job(self, job: ExternalJob, *, status: str | None = None) -> None:
        now = utc_now()
        initial_status = status or "DISCOVERED"
        self.conn.execute(
            """
            INSERT INTO external_jobs (
                linkedin_job_id, linkedin_url, title, company, location,
                external_url, final_url, ats, route, status,
                discovered_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(linkedin_job_id) DO UPDATE SET
                linkedin_url=excluded.linkedin_url,
                title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE external_jobs.title END,
                company=CASE WHEN excluded.company<>'' THEN excluded.company ELSE external_jobs.company END,
                location=CASE WHEN excluded.location<>'' THEN excluded.location ELSE external_jobs.location END,
                external_url=CASE WHEN excluded.external_url<>'' THEN excluded.external_url ELSE external_jobs.external_url END,
                final_url=CASE WHEN excluded.final_url<>'' THEN excluded.final_url ELSE external_jobs.final_url END,
                ats=CASE WHEN excluded.ats<>'unknown' THEN excluded.ats ELSE external_jobs.ats END,
                route=CASE WHEN excluded.route<>'' THEN excluded.route ELSE external_jobs.route END,
                updated_at=excluded.updated_at
            """,
            (
                job.linkedin_job_id,
                job.linkedin_url,
                job.title,
                job.company,
                job.location,
                job.external_url,
                job.final_url,
                job.ats,
                job.route,
                initial_status,
                now,
                now,
            ),
        )
        self.conn.commit()

    def get_job(self, linkedin_job_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM external_jobs WHERE linkedin_job_id=?",
            (linkedin_job_id,),
        ).fetchone()

    _TRACKING_PARAM = re.compile(
        r"(?i)^(?:utm_\w+|source|src|gh_src|ref|referrer|trk|trackingid|lever-source|lever-origin|"
        r"jobpipeline|jobboard|iis|iisn|mode|lang|locale|domain|codes|ccid|sourcetype|ss|t)$"
    )

    @classmethod
    def _posting_key(cls, url: str) -> str:
        """The URL without its tracking parameters: what names the posting.

        THE QUERY CAN BE THE POSTING. Deel's adverts are all
        /careers/job/?ats_id=<id>; cut at "?", one sent application made
        every other Deel job "submitted elsewhere". Only tracking parameters
        (source, utm_*, gh_src, ...) are dropped.
        """
        from urllib.parse import parse_qsl, urlsplit
        parts = urlsplit(str(url or "").strip())
        if not parts.netloc:
            return ""
        keep = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not cls._TRACKING_PARAM.match(k))
        query = "&".join(f"{k}={v}" for k, v in keep)
        return f"{parts.netloc.casefold()}{parts.path.rstrip('/')}" + (f"?{query}" if query else "")

    def submitted_elsewhere(self, linkedin_job_id: str) -> str:
        """Another queue row already SUBMITTED to this same application URL."""
        row = self.get_job(linkedin_job_id)
        key = self._posting_key(str((row["external_url"] if row else "") or ""))
        if not key:
            return ""
        base = str(row["external_url"] or "").split("?")[0].rstrip("/")
        rows = self.conn.execute(
            # A form left complete at its CAPTCHA, or sent without proof, is
            # the same application too: Revolut lists one position under two
            # LinkedIn ids, and the second filled the CAPTCHA_PENDING form
            # again from the top.
            "SELECT linkedin_job_id, external_url, final_url, title FROM external_jobs WHERE linkedin_job_id<>? AND status IN "
            "('LOCAL_SUBMITTED','SHORTLIST_APPLIED','CAPTCHA_PENDING','LOCAL_UNCONFIRMED','ALREADY_APPLIED')"
            " AND (external_url LIKE ? OR final_url LIKE ?)",
            (linkedin_job_id, base + "%", base + "%"),
        ).fetchall()
        # THE URL MAY NAME ONLY THE EMPLOYER. SuccessFactors adverts arrive as
        # careers?company=capgemitecP3 and UST's as one ripplehire token: one
        # sent Sogeti application made every Capgemini job "submitted
        # elsewhere" and 109 open jobs were never tried (2026-11-17). Two
        # LinkedIn ids for one posting carry the same title; different titles
        # are different jobs.
        own_title = self._title_key(str((row["title"] if row else "") or ""))
        for hit in rows:
            if key in (self._posting_key(hit[1] or ""), self._posting_key(hit[2] or "")):
                other = self._title_key(str(hit[3] or ""))
                if own_title and other and own_title != other:
                    continue
                return str(hit[0])
        return ""

    @staticmethod
    def _title_key(title: str) -> str:
        """A title without its gender tag, location tail and punctuation."""
        text = re.sub(r"\((?:[mfwdxhn]\s*/\s*)+[mfwdxhn]\)|\b[mfwdxhn](?:/[mfwdxhn])+\b", " ", str(title or ""), flags=re.I)
        text = re.split(r"\s[-–|@]\s", text)[0]
        return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())

    # THE EMPLOYER'S RECEIPT OUTRANKS THE ENGINE'S VERDICT (2026-11-09). Mail
    # from 10 days held ~50 "we received your application" receipts for jobs
    # this table called LOOP/UNCONFIRMED/TIMEOUT: ESET's Workday took 16
    # applications for 7 postings because every unrecognised success was
    # retried. The mail triage DB is read-only here; a receipt that names the
    # company within hours of the attempt (and, if it names a role, this role)
    # settles the job as LOCAL_SUBMITTED before it can run again.
    MAIL_DB = Path(__file__).resolve().parents[2] / "data" / "mail_triage.db"
    _RECEIPT_STOP = frozenset(
        "the and group gmbh ltd inc llc careers career technologies technology solutions services company for your "
        "application thank you limited international global corporation holding plc s.a sas spa bank systems "
        "software consulting digital engineering job jobs position role team energy portugal netherlands germany "
        "australia spain france italy poland romania hungary belgium malta ireland nordics benelux iberica "
        # An institution's kind is not its name: "University of Vienna" was
        # settled by Wageningen University's portal mail (2026-11-17).
        "university universitat universiteit universidad universita universite research institute college "
        "school foundation centre center hospital council ministry national".split()
    )
    _OPEN_STATUSES = ("LOCAL_MANUAL_REQUIRED", "LOCAL_FAILED", "LOCAL_TIMEOUT", "LOCAL_SKIPPED",
                      "LOCAL_UNCONFIRMED", "LOCAL_ABANDONED", "LOCAL_INCOMPLETE")

    @classmethod
    def _receipt_tokens(cls, text: str) -> set[str]:
        return {t for t in re.findall(r"[a-z0-9]{3,}", str(text or "").casefold()) if t not in cls._RECEIPT_STOP}

    # Hosts that send for many employers: their labels never name one.
    _MAIL_VENDOR_LABELS = frozenset(
        "workday myworkday myworkdayjobs lever greenhouse smartrecruiters jobvite icims taleo successfactors "
        "sapsf oraclecloud teamtailor personio recruitee workable jobylon join bamboohr ashbyhq breezy "
        "applytojob employmenthero jobteaser softgarden rexx dvinci eightfold phenom avature cornerstone csod "
        "talent careers career jobs job mail email msg hire notification notifications noreply reply "
        "workflow sender recruiting recruitment apply com net org www".split())
    _ROLE_IN_MAIL_RX = re.compile(
        r"(?:\b(?:role|position|poste|ruolo|posizione|stelle|puesto|vacancy)\s+(?:of|de|di|als|as|for)\s+"
        r"|\b(?:appl(?:y|ying|ied|ication)|interest)\s+(?:for|to|in)\s+(?:(?:the|our)\s+)?)"
        # "(Configuration/Test)" is part of the role; "(ID: 123)" / "(530476)" is not.
        r"(?:the\s+|our\s+|an?\s+)?([^.!;\n\[\]]{3,90}?)"
        r"(?=\s*\((?:id\b|ref|req|job|\d)|\s+(?:with|at|in|and|bei|chez|presso|position|role|job|opening|vacancy)\b"
        r"|\s+-\s+\d|,\s+(?:" + _FIRST_NAME + r"|we|you|and|our)\b|[.!;\n]|$)",
        re.I,
    )

    @classmethod
    def _sender_tokens(cls, address: str, names: str) -> set[str]:
        domain = str(address or "").rpartition("@")[2].casefold()
        labels = {p for p in re.split(r"[.\-]", domain) if p and p not in cls._MAIL_VENDOR_LABELS}
        return (cls._receipt_tokens(" ".join(labels)) | cls._receipt_tokens(names)) - cls._MAIL_VENDOR_LABELS

    # "If you are still working on the application..." is sent when one starts.
    _NOT_A_RECEIPT_RX = re.compile(
        r"still working on (?:the|your) application|if you have completed the application"
        r"|si todav[ií]a est[aá]s trabajando|si has completado la solicitud"
        r"|si vous n.avez pas encore termin|se non hai ancora completato", re.I)

    @classmethod
    def _roles_in_mail(cls, text: str, key: str = "") -> list[set[str]]:
        """The roles a receipt names; [] when it names none ("a position at NKT").
        "interest in joining Eurovision Services" names the employer, not a role."""
        out = []
        for m in cls._ROLE_IN_MAIL_RX.finditer(str(text or "")):
            toks = cls._receipt_tokens(m.group(1)) - {"position", "role", "job", "joining", "working"}
            if toks and not (key and any(t.startswith(key) for t in toks)):
                out.append(toks)
        return out

    @classmethod
    def _role_in_mail(cls, text: str) -> str:
        roles = cls._roles_in_mail(text)
        return " ".join(sorted(roles[0])) if roles else ""

    @staticmethod
    def _same_role(title: set[str], role: set[str]) -> bool:
        if not title or not role:
            return False
        generic = {"engineer", "specialist", "technician", "analyst", "administrator", "manager",
                   "developer", "consultant", "support", "senior", "junior", "lead", "expert", "officer"}
        both = title & role
        shared = len(both)
        # One shared word ("engineer") is not the same role when both name more,
        # and the mail's role must be mostly this one: Parsons' "Structure
        # Engineer (Infrastructure / Wet Utilities)" is not "MEP Engineer (Wet
        # Utilities)"; GE's "Systems Engineer" is not "SaaS Platform Engineer".
        floor = 2 if min(len(title), len(role)) >= 2 else 1
        return (bool(both - generic)
                and shared >= max(floor, -(-min(len(title), len(role)) * 3 // 5))
                and shared * 4 >= len(role) * 3)

    def _company_key(self, company: str) -> str:
        toks = [t for t in re.findall(r"[a-z0-9]{3,}", str(company or "").casefold()) if t not in self._RECEIPT_STOP]
        return toks[0] if toks else ""

    def mail_receipt(self, row: Any) -> str:
        """Subject of a receipt mail for this job's last attempt, if any.

        The company's FIRST distinctive word must be in the mail's sender,
        subject or company ("Dorel Netherlands" is not any Dutch receipt).
        A mail that names this role settles it; one that names no role settles
        it only when no other job of that company was tried in the window.
        """
        try:
            if str(row["status"] or "") not in self._OPEN_STATUSES:
                return ""
            key = self._company_key(row["company"])
            stamp = str(row["updated_at"] or "")
            if not key or not stamp or not self.MAIL_DB.exists():
                return ""
            at = datetime.fromisoformat(stamp)
            # A retried job's updated_at moves past its own receipt (BBHT:
            # receipt 18:42, retry 19:2x, never settled): the window opens
            # 12 h back; the role/rival checks below keep it this job's.
            lo = (at - timedelta(hours=12)).isoformat(timespec="seconds")
            hi = (at + timedelta(hours=3)).isoformat(timespec="seconds")
            # A job that never reached its form has no receipt: a form skipped
            # for its language (GOT BAG, Sectra, Thales) was "settled" by
            # another employer's mail (2026-11-25).
            if re.search(r"form dili|yerel al[iı]m|language", str(row["last_error"] or ""), re.I):
                return ""
            title = self._receipt_tokens(row["title"])
            con = sqlite3.connect(f"file:{self.MAIL_DB.as_posix()}?mode=ro", uri=True, timeout=2)
            try:
                mails = con.execute(
                    "SELECT subject, from_email, COALESCE(company,''), COALESCE(role,''), COALESCE(snippet,''), "
                    "COALESCE(from_name,'') FROM messages WHERE category='RECEIVED' AND sent_at>=? AND sent_at<=?",
                    (lo, hi),
                ).fetchall()
            finally:
                con.close()
            rivals = None
            for subject, sender, mcompany, role, snippet, from_name in mails:
                # THE SENDER NAMES THE EMPLOYER, NOT THE SUBJECT: "We've GOT
                # your application" settled GOT BAG with DayOne's receipt, and
                # an employer named Workday took every Workday tenant's mail.
                if self._NOT_A_RECEIPT_RX.search(f"{subject} {snippet}"):
                    continue
                # "eurovisionservices.teamtailor-mail.com" names Eurovision Services.
                # "FIRST LAST - Other Company" is a person at another company, whose
                # surname settled an employer of the same name as sent (2026-12-23).
                from_name = re.sub(r"(?i)^\s*[^\W\d_]+(?:\s+[^\W\d_]+){1,2}\s+(?:[-\u2013|@]|at|from)\s+(?!(?:workday|icims|greenhouse|lever|recruit\w*|careers?|jobs|hr|talent)\b)(?=\S)", "", str(from_name or ""))
                in_sender = any(t == key or (len(key) >= 5 and t.startswith(key))
                                for t in self._sender_tokens(sender, f"{mcompany} {from_name}"))
                if not in_sender and key not in self._receipt_tokens(subject):
                    continue
                named = ([{t for t in self._receipt_tokens(role) if not t.startswith(key)}]
                         if str(role or "").strip()
                         else self._roles_in_mail(f"{subject}. {snippet}", key))
                if named:
                    # The mail names its role: it must be THIS role, both ways
                    # (Emirates "Aircraft Technician - Line Maintenance" is not
                    # "Maintenance Technician"; AWS's Italian "IT Support
                    # Engineer" receipt is not a Calgary network technician).
                    if any(self._same_role(title, r) for r in named):
                        self.last_receipt = (subject, sender, snippet[:200])
                        return str(subject or "receipt")
                    continue
                if not in_sender:
                    continue
                if rivals is None:
                    rivals = [
                        r for r in self.conn.execute(
                            "SELECT company FROM external_jobs WHERE linkedin_job_id<>? AND updated_at>=? AND updated_at<=?",
                            (str(row["linkedin_job_id"]), (at - timedelta(hours=3)).isoformat(timespec="seconds"), hi),
                        ).fetchall()
                        if self._company_key(r[0]) == key
                    ]
                if not rivals:
                    self.last_receipt = (subject, sender, snippet[:200])
                    return str(subject or "receipt")
        except Exception as _obs_exc:  # noqa: BLE001 - never block the run
            obs.swallowed(_obs_exc, "mail_receipt")
        return ""

    def settle_by_receipt(self, row: Any) -> bool:
        subject = self.mail_receipt(row)
        if not subject:
            return False
        job_id = str(row["linkedin_job_id"])
        self.conn.execute(
            "UPDATE external_jobs SET status='LOCAL_SUBMITTED', last_error=?, updated_at=? WHERE linkedin_job_id=?",
            (f"receipt mail: {subject[:160]}", utc_now(), job_id),
        )
        self.conn.commit()
        obs.event("external.settled_by_receipt", job_id=job_id, subject=subject[:160])
        return True

    def settle_receipts(self, days: int = 10) -> int:
        """Settle every open job of the last ``days`` that the mailbox says was received."""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
        rows = self.conn.execute(
            f"SELECT * FROM external_jobs WHERE updated_at>=? AND status IN ({','.join('?' * len(self._OPEN_STATUSES))})",
            (since, *self._OPEN_STATUSES),
        ).fetchall()
        return sum(1 for row in rows if self.settle_by_receipt(row))

    def submitted_twin(self, company: str, title: str, linkedin_job_id: str, days: int = 30) -> str:
        """Another LinkedIn id of the same company + title sent within ``days``, else ""."""
        def key(text: str) -> str:
            text = re.sub(r"\((?:[mwfdx]\s*/\s*){1,3}[mwfdx]\)|\b(?:m|w|f|d)/(?:m|w|f|d)(?:/(?:m|w|f|d))?\b", " ", str(text or "").casefold())
            return re.sub(r"[^a-z0-9]+", " ", text).strip()
        company_key, title_key = key(company), key(title)
        if not company_key or not title_key:
            return ""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
        for row in self.conn.execute(
            "SELECT linkedin_job_id, company, title FROM external_jobs WHERE status='LOCAL_SUBMITTED' "
            "AND linkedin_job_id<>? AND COALESCE(applied_at, updated_at) >= ?",
            (str(linkedin_job_id), since),
        ):
            if key(row[1]) == company_key and key(row[2]) == title_key:
                return str(row[0])
        return ""

    #: What an earlier card of the same company + title already settled.
    SETTLED_TWIN_STATUSES = (
        "LOCAL_SUBMITTED", "ALREADY_APPLIED", "SHORTLIST_APPLIED", "LOCAL_UNCONFIRMED", "EMAIL_SENT",
        "CAPTCHA_PENDING", "LINK_QUEUED", "EASY_APPLY_SKIPPED", "LANGUAGE_SKIPPED",
    )

    REGION_CLOSED_MIN = 5

    def held_employer(self, company: str) -> bool:
        """Two or more of this employer's jobs are held for the person.

        The form asks the same things under every title: Anthropic's "Mobile
        Client Platform Engineer" was started while four others were held (2026-12-28).
        """
        if not str(company or "").strip():
            return False
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM external_jobs WHERE company=? COLLATE NOCASE AND last_error LIKE 'held:%'",
            (str(company).strip(),),
        ).fetchone()[0]) >= 2

    def settled_twin(self, company: str, title: str, linkedin_job_id: str, days: int = 30) -> tuple[str, str]:
        """(id, status) of the same company + title already settled, else ("", "").

        Read from the LinkedIn card, so a repost under a new id costs no view."""
        def key(text: str) -> str:
            text = re.sub(r"\((?:[mwfdx]\s*/\s*){1,3}[mwfdx]\)", " ", str(text or "").casefold())
            return " ".join(re.sub(r"[\W_]+", " ", text).split())
        title_key = key(title)
        if not str(company or "").strip() or not title_key:
            return "", ""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
        marks = ",".join("?" for _ in self.SETTLED_TWIN_STATUSES)
        rows = self.conn.execute(
            f"SELECT linkedin_job_id, title, status FROM external_jobs WHERE company=? COLLATE NOCASE "
            f"AND linkedin_job_id<>? AND status IN ({marks}) AND COALESCE(applied_at, updated_at) >= ?",
            (str(company).strip(), str(linkedin_job_id), *self.SETTLED_TWIN_STATUSES, since),
        ).fetchall()
        found = {str(r[2]): str(r[0]) for r in rows if key(r[1]) == title_key}
        for status in self.SETTLED_TWIN_STATUSES:
            if status in found:
                return found[status], status
        # ONE ADVERT, A CARD PER CITY. Colt posts the same job in Lisbon,
        # Dublin, Amsterdam and Madrid; its sign-up form has no Türkiye, and
        # each card cost a LinkedIn view and a minute of form (2026-12-12).
        for row in self.conn.execute(
            "SELECT linkedin_job_id, title FROM external_jobs WHERE company=? COLLATE NOCASE AND linkedin_job_id<>? "
            "AND status IN ('LOCAL_MANUAL_REQUIRED','LOCAL_SKIPPED') AND updated_at>=? "
            "AND (last_error LIKE '%hesap açılamaz%')",
            (str(company).strip(), str(linkedin_job_id), since),
        ):
            if key(row[1]) == title_key:
                return str(row[0]), "ACCOUNT_IMPOSSIBLE"
        # CITIZENS ONLY under one card is citizens only under its copies: Defense
        # Unicorns' "Platform Engineer" cost three views in ten minutes (2026-12-28).
        for row in self.conn.execute(
            "SELECT linkedin_job_id, title FROM external_jobs WHERE company=? COLLATE NOCASE AND linkedin_job_id<>? "
            "AND updated_at>=? AND status='LOCAL_LOCATION_BLOCKED' AND last_error LIKE '%vatandaşlarına açık%'",
            (str(company).strip(), str(linkedin_job_id), since),
        ):
            if key(row[1]) == title_key:
                return str(row[0]), "CITIZENS_ONLY"
        if self.held_employer(company):
            return str(linkedin_job_id), "LEFT_TO_PERSON"
        # LEFT TO THE PERSON under another card's id: the same form asks the
        # same question (Prior Labs, three cards of one job, 2026-12-26).
        for row in self.conn.execute(
            "SELECT linkedin_job_id, title FROM external_jobs WHERE company=? COLLATE NOCASE AND linkedin_job_id<>? "
            "AND updated_at>=? AND (last_error LIKE '%question left to the user%' OR last_error LIKE '%bot sorusu%' "
            "OR last_error LIKE 'held:%')",
            (str(company).strip(), str(linkedin_job_id), since),
        ):
            if key(row[1]) == title_key:
                return str(row[0]), "LEFT_TO_PERSON"
        # A POSTER CLOSED TO THE APPLICANT'S REGION. Jobster's adverts said "not
        # available in your region" 67 times out of 67, Hired 36 of 36: each
        # card still cost a LinkedIn view and its 45-90 s (2026-12-22).
        blocked, sent, one = self.conn.execute(
            "SELECT SUM(status='LOCAL_LOCATION_BLOCKED'), SUM(status IN ('LOCAL_SUBMITTED','CAPTCHA_PENDING',"
            "'LOCAL_UNCONFIRMED','ALREADY_APPLIED')), MAX(CASE WHEN status='LOCAL_LOCATION_BLOCKED' THEN linkedin_job_id END) "
            "FROM external_jobs WHERE company=? COLLATE NOCASE AND linkedin_job_id<>?",
            (str(company).strip(), str(linkedin_job_id)),
        ).fetchone()
        if int(blocked or 0) >= self.REGION_CLOSED_MIN and not int(sent or 0):
            return str(one), "REGION_CLOSED"
        # ...OR CLOSED SINCE THE LAST ONE IT TOOK. TCS accepted two in autumn, then
        # its firewall refused every page: eight views in two days (2026-12-27).
        if int(blocked or 0) >= self.REGION_CLOSED_MIN and int(sent or 0):
            since_sent = self.conn.execute(
                "SELECT COUNT(*) FROM external_jobs WHERE company=? COLLATE NOCASE AND linkedin_job_id<>? "
                "AND status='LOCAL_LOCATION_BLOCKED' AND updated_at > (SELECT MAX(COALESCE(applied_at, updated_at)) FROM external_jobs "
                "WHERE company=? COLLATE NOCASE AND status IN ('LOCAL_SUBMITTED','CAPTCHA_PENDING','LOCAL_UNCONFIRMED'))",
                (str(company).strip(), str(linkedin_job_id), str(company).strip()),
            ).fetchone()[0]
            if int(since_sent or 0) >= self.REGION_CLOSED_MIN:
                return str(one), "REGION_CLOSED"
        # THE SITE'S OWN APPLICATION LIMIT still runs: Google takes three in
        # thirty days, and each of its cards cost a view to say so again.
        capped = self.conn.execute(
            "SELECT linkedin_job_id, last_error, updated_at FROM external_jobs WHERE company=? COLLATE NOCASE "
            "AND linkedin_job_id<>? AND last_error LIKE 'site başvuru sınırında:%' ORDER BY updated_at DESC LIMIT 1",
            (str(company).strip(), str(linkedin_job_id)),
        ).fetchone()
        hours = re.search(r"\(~(\d+) sa", str(capped["last_error"])) if capped else None
        if hours:
            until = datetime.fromisoformat(str(capped["updated_at"])) + timedelta(hours=int(hours.group(1)))
            if until > datetime.now(timezone.utc):
                return str(capped["linkedin_job_id"]), "SITE_CAPPED"
        # ITS COUNTRY LIST HAS NO ROW FOR HIM: the form is the company's, so one
        # such answer settles every advert (Colt twice in ten minutes, 2026-12-26).
        if not int(sent or 0):
            recent = (datetime.now(timezone.utc) - timedelta(days=60)).replace(microsecond=0).isoformat()
            row = self.conn.execute(
                "SELECT linkedin_job_id FROM external_jobs WHERE company=? COLLATE NOCASE AND linkedin_job_id<>? "
                "AND status='LOCAL_LOCATION_BLOCKED' AND last_error LIKE 'Ülke listesinde%' AND updated_at>=? LIMIT 1",
                (str(company).strip(), str(linkedin_job_id), recent),
            ).fetchone()
            if row:
                return str(row[0]), "REGION_CLOSED"
        return "", ""

    def sent_same_link(self, row: Any, days: int = 30) -> str:
        """The id of an application already sent to this very posting, or "".

        One posting, two company names: "Qcells North America" and "Qcells
        Georgia" led to the same page and both were sent (2026-12-26; 37 such
        repeats in eight weeks, every one the same job).
        """
        wanted = posting_key(row["external_url"])
        if not wanted:
            return ""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
        for other in self.conn.execute(
            "SELECT linkedin_job_id, external_url FROM external_jobs WHERE linkedin_job_id<>? "
            "AND status IN ('LOCAL_SUBMITTED','LOCAL_UNCONFIRMED') AND COALESCE(applied_at, updated_at)>=? "
            "AND external_url LIKE ?",
            (str(row["linkedin_job_id"]), since, f"%{wanted.split('/')[0].split('?')[0]}%"),
        ):
            if posting_key(other["external_url"]) == wanted:
                return str(other["linkedin_job_id"])
        return ""

    def resting_same_link(self, row: Any) -> str:
        """Why the same advert (same link, same title) under another id is resting, or ""."""
        url = str(row["external_url"] or "").split("#")[0].rstrip("/")
        title = " ".join(str(row["title"] or "").casefold().split())
        if not url or not title:
            return ""
        for other in self.conn.execute(
            "SELECT linkedin_job_id, title, external_url, status, last_error, retry_after FROM external_jobs "
            "WHERE company=? COLLATE NOCASE AND linkedin_job_id<>? AND attempt_count>0 AND retry_after>? "
            # A copy that only waits for its twin was never tried: two copies
            # held each other back (2026-12-27).
            "AND COALESCE(last_error,'') NOT LIKE 'aynı ilan (%'",
            (str(row["company"] or "").strip(), str(row["linkedin_job_id"]), utc_now()),
        ):
            if (str(other["external_url"] or "").split("#")[0].rstrip("/") == url
                    and " ".join(str(other["title"] or "").casefold().split()) == title):
                return f"aynı ilan ({other['linkedin_job_id']}) dinleniyor: {str(other['last_error'] or '')[:120]}"
        return ""

    def should_skip(self, linkedin_job_id: str) -> bool:
        row = self.get_job(linkedin_job_id)
        if not row:
            return False
        if self.settle_by_receipt(row):
            return True
        # The scanner rewrites the status on every pass, so the try budget is
        # read from the counters too: Prodrive (found 10-18, 2 tries) was tried
        # again on 10-28 from a URL_RESOLVING row.
        # Both counters are one budget: Astreya timed out in five runs (3 scans +
        # 2 retry passes, ~6 min each) on the same three jobs (2026-10-29..11-01).
        # A FAILED JOB RESTS A WEEK; MET AGAIN AFTER THAT IT IS TRIED ONCE
        # MORE, AND A SECOND FAILURE ENDS IT (user, 2026-11-11).
        tries = int(row["attempt_count"] or 0) + int(row["retry_count"] or 0)
        if tries >= self.MAX_ATTEMPTS:
            return True
        return bool(str(row["status"]) in self.TERMINAL_STATUSES or self.resting(row))

    def resting(self, row: Any) -> str:
        """The date a failed job may be tried again, if that is still ahead."""
        try:
            until = str(row["retry_after"] or "")
        except (IndexError, KeyError):
            return ""
        return until if until and until > utc_now() else ""

    def rest_for(self, linkedin_job_id: str, *, hours: float) -> None:
        """Offer the job again after ``hours`` (replaces the failure cooldown)."""
        from datetime import timedelta
        until = (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat()
        self.conn.execute("UPDATE external_jobs SET retry_after=? WHERE linkedin_job_id=?", (until, linkedin_job_id))
        self.conn.commit()

    def maintenance_rest(self, linkedin_job_id: str, note: str, *, hours: float = 3) -> None:
        """The site was down, not the form: rest a few hours, spend no try.

        Workday's weekend window sent 16 jobs to its maintenance page after
        the Apply click (2026-11-14); seven were recorded as failures and one
        Fidelity job was abandoned for good."""
        self.set_status(linkedin_job_id, "LOCAL_SKIPPED", note)
        self.conn.execute(
            "UPDATE external_jobs SET status='LOCAL_SKIPPED', last_error=?,"
            " attempt_count=MAX(0, COALESCE(attempt_count,0)-1) WHERE linkedin_job_id=?",
            (note, linkedin_job_id),
        )
        self.conn.commit()
        self.rest_for(linkedin_job_id, hours=hours)

    # A FAILURE THE ENGINE CAN OUTGROW IS TRIED AGAIN (2026-10-25). Of 2295
    # jobs since 10-16 only 143 ever ran twice: a job failed once on a bug
    # fixed the next day stayed failed for good. A retry is owed when the
    # engine changed after the failure (``code_since``) or the failure was of
    # the moment (its rest is over); the verdicts of the site itself (closed
    # to the location, other language, e-mail only, a wrong password) are not.
    RETRYABLE_FAILURE = re.compile(
        r"semantic_field_unknown|AI analizi|action_not_found|application_entry_not_found"
        r"|application_questions_remaining|field_unrecoverable|hard_required_fields_remaining"
        r"|form_agent_manual_required|account_create_action_not_found|account_registration_validation"
        r"|account_registration_required_fields|false_legal_claim|ilerleme yok|üçüncü kez"
        r"|bütçesini aştı|yanıt vermiyor|TIMEOUT|HUNG|net::ERR|tab/browser was closed"
        r"|doğrulanamadı|sayfayı değiştirmiyor|hesap kapısı aynı sayfada",
        re.I,
    )
    MAX_RETRIES = 2
    #: A job is tried at most this many times in all, within this many days.
    MAX_ATTEMPTS = 2
    RETRY_WINDOW_DAYS = 7

    def retry_candidates(self, *, code_since: str = "", limit: int = 20, max_age_days: int = 7) -> list[sqlite3.Row]:
        """Failed jobs worth one more run, newest first."""
        from datetime import timedelta
        now = utc_now()
        oldest = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).replace(microsecond=0).isoformat()
        rows = self.conn.execute(
            "SELECT * FROM external_jobs WHERE status IN ('LOCAL_MANUAL_REQUIRED','LOCAL_FAILED','LOCAL_TIMEOUT','LOCAL_SKIPPED')"
            " AND COALESCE(retry_count,0) < ? AND COALESCE(retry_count,0) + COALESCE(attempt_count,0) < ? AND discovered_at >= ?"
            " AND COALESCE(final_url, external_url, '') <> ''"
            " ORDER BY discovered_at DESC",
            (self.MAX_RETRIES, self.MAX_ATTEMPTS, oldest),
        ).fetchall()
        picked: list[sqlite3.Row] = []
        for row in rows:
            error = str(row["last_error"] or "")
            if not self.RETRYABLE_FAILURE.search(error):
                continue
            rest = str(row["retry_after"] or "")
            # An engine change lets a job skip its rest only once: every commit
            # counted as a change and the same failures ran in every run.
            fixed_since = bool(code_since) and str(row["updated_at"] or "") < code_since and not int(row["retry_count"] or 0)
            if rest > now and not fixed_since:
                continue
            if self.submitted_elsewhere(str(row["linkedin_job_id"])):
                continue
            if self.settle_by_receipt(row):
                continue
            picked.append(row)
            if len(picked) >= limit:
                break
        return picked

    # A SITE THAT NEVER TOOK AN APPLICATION IS NOT TRIED AGAIN UNCHANGED
    # (2026-10-25). 84 hosts had 0 successes over 460 runs (micro1.ai 33,
    # careers.microsoft.com 26, ADP 10): ~30 hours of a run on forms the
    # engine could not finish. Such a host is skipped until the engine changes
    # after its last try and two days have passed; then it gets one probe.
    _VENDOR_HOSTS = (
        "myworkdayjobs.com", "myworkdaysite.com", "successfactors", "sapsf", "workforcenow.adp.com",
        "dayforcehcm.com", "icims.com", "taleo.net", "oraclecloud.com", "greenhouse.io", "lever.co",
        "ashbyhq.com", "smartrecruiters.com", "workable.com", "teamtailor.com", "bamboohr.com",
        "personio", "recruitee.com", "jobvite.com", "breezy.hr", "ultipro", "avature", "rippling",
    )
    HOST_FAILURE_MIN_TRIES = 4

    @classmethod
    def host_key(cls, url: str) -> str:
        """The site a form lives on; a vendor's tenants are one site."""
        from urllib.parse import urlsplit
        host = urlsplit(str(url or "")).netloc.casefold().split(":")[0]
        for vendor in cls._VENDOR_HOSTS:
            if vendor in host:
                return vendor  # every tenant of a platform is one engine path
        return re.sub(r"^(?:www\d?|jobs|careers?|apply)\.", "", host)

    def host_never_succeeds(self, url: str, *, code_since: str = "") -> str:
        """Why this site is skipped, or '' when it may be tried."""
        key = self.host_key(url)
        if not key:
            return ""
        like = f"%://{key}%"
        like_sub = f"%.{key}%" if "." in key else f"%{key}%"
        rows = self.conn.execute(
            "SELECT status, updated_at FROM external_jobs WHERE status IN"
            " ('LOCAL_SUBMITTED','CAPTCHA_PENDING','LOCAL_UNCONFIRMED','LOCAL_MANUAL_REQUIRED','LOCAL_FAILED','LOCAL_TIMEOUT')"
            " AND (COALESCE(NULLIF(final_url,''), external_url) LIKE ? OR COALESCE(NULLIF(final_url,''), external_url) LIKE ?)",
            (like, like_sub),
        ).fetchall()
        if any(str(r[0]) in {"LOCAL_SUBMITTED", "CAPTCHA_PENDING", "LOCAL_UNCONFIRMED"} for r in rows):
            return ""
        if len(rows) < self.HOST_FAILURE_MIN_TRIES:
            return ""
        last = max(str(r[1] or "") for r in rows)
        from datetime import timedelta
        settled = (datetime.now(timezone.utc) - timedelta(hours=48)).replace(microsecond=0).isoformat()
        # Fixes land daily: a probe per change would be no memory at all.
        if code_since and last < code_since and last < settled:
            return ""
        return f"site hafızası: {key} {len(rows)} denemede hiç başarı yok (motor o zamandan beri değişmedi)"

    def mark_retry(self, linkedin_job_id: str) -> None:
        self.conn.execute(
            "UPDATE external_jobs SET status='LOCAL_PENDING', retry_after=NULL,"
            " retry_count=COALESCE(retry_count,0)+1, updated_at=? WHERE linkedin_job_id=?",
            (utc_now(), linkedin_job_id),
        )
        self.conn.commit()

    def set_status(self, linkedin_job_id: str, status: str, error: str | None = None) -> None:
        now = utc_now()
        applied_at = now if status in {"SHORTLIST_APPLIED", "LOCAL_SUBMITTED"} else None
        self.conn.execute(
            """
            UPDATE external_jobs
            SET status=?, last_error=?, updated_at=?,
                applied_at=COALESCE(?, applied_at),
                attempt_count=attempt_count + CASE WHEN ? IN ('URL_RESOLVING','SHORTLIST_QUEUEING','SHORTLIST_PREFILLING') THEN 1 ELSE 0 END
            WHERE linkedin_job_id=?
            """,
            (status, error, now, applied_at, status, linkedin_job_id),
        )
        if status in self.FAILURE_STATUSES:
            from datetime import timedelta
            # Every failure rests a full week now (user, 2026-11-11): the run
            # keeps meeting NEW postings instead of yesterday's failures.
            rest = timedelta(days=self.FAILURE_COOLDOWN_DAYS)
            until = (datetime.now(timezone.utc) + rest).replace(microsecond=0).isoformat()
            self.conn.execute(
                "UPDATE external_jobs SET retry_after=? WHERE linkedin_job_id=?",
                (until, linkedin_job_id),
            )
            # THREE STRIKES, OR A WEEK. Yesterday's failures were tried again in
            # every run (each commit counted as "engine changed"); 61 of 131
            # minutes went to jobs that failed again. Gone for good after that.
            row = self.conn.execute(
                "SELECT attempt_count, discovered_at FROM external_jobs WHERE linkedin_job_id=?",
                (linkedin_job_id,),
            ).fetchone()
            if row is not None:
                if int(row[0] or 0) >= self.MAX_ATTEMPTS:
                    self.conn.execute(
                        "UPDATE external_jobs SET status='LOCAL_ABANDONED', last_error=? WHERE linkedin_job_id=?",
                        (f"Vazgecildi (ikinci deneme de basarisiz): {str(error or '')[:300]}", linkedin_job_id),
                    )
        self.conn.commit()
        # _run_one has more than a dozen exit points, but every terminal
        # outcome passes through here. Logging once at this choke point gives
        # the external engine the same job.end coverage the Easy Apply loop has
        # without instrumenting each return.
        obs.event(
            "job.status",
            level="WARNING" if error else "INFO",
            job_id=linkedin_job_id,
            status=status,
            error=error,
        )

    def set_resolution(
        self,
        linkedin_job_id: str,
        *,
        external_url: str,
        final_url: str,
        ats: str,
        route: str,
    ) -> None:
        # A MAINTENANCE PAGE IS NOT THE JOB'S ADDRESS. Stored, every later try
        # opened that page for good, long after the site was back (2026-12-26).
        if re.search(r"(?i)/maintenance-page\b", str(external_url or "")):
            row = self.conn.execute(
                "SELECT external_url FROM external_jobs WHERE linkedin_job_id=?", (linkedin_job_id,)).fetchone()
            external_url = final_url = str((row and row["external_url"]) or "")
        self.conn.execute(
            """
            UPDATE external_jobs
            SET external_url=?, final_url=?, ats=?, route=?, updated_at=?
            WHERE linkedin_job_id=?
            """,
            (external_url, final_url, ats, route, utc_now(), linkedin_job_id),
        )
        self.conn.commit()

    def set_shortlist_id(self, linkedin_job_id: str, shortlist_id: str) -> None:
        self.conn.execute(
            "UPDATE external_jobs SET shortlist_id=?, updated_at=? WHERE linkedin_job_id=?",
            (shortlist_id, utc_now(), linkedin_job_id),
        )
        self.conn.commit()

    def set_prefill(self, linkedin_job_id: str, text: str) -> None:
        self.conn.execute(
            "UPDATE external_jobs SET shortlist_prefill=?, updated_at=? WHERE linkedin_job_id=?",
            (text, utc_now(), linkedin_job_id),
        )
        self.conn.commit()

    def list_by_status(self, *statuses: str) -> list[sqlite3.Row]:
        if not statuses:
            return list(self.conn.execute("SELECT * FROM external_jobs ORDER BY discovered_at DESC"))
        q = ",".join("?" for _ in statuses)
        return list(
            self.conn.execute(
                f"SELECT * FROM external_jobs WHERE status IN ({q}) ORDER BY discovered_at ASC",
                statuses,
            )
        )

    def list_all(self, limit: int = 500) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM external_jobs ORDER BY discovered_at DESC LIMIT ?",
                (limit,),
            )
        )

    def summary(self) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM external_jobs GROUP BY status ORDER BY n DESC"
        ).fetchall()
        return [(str(row["status"]), int(row["n"])) for row in rows]

    def log_event(
        self,
        event_type: str,
        message: str,
        *,
        linkedin_job_id: str | None = None,
        level: str = "INFO",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO external_events (linkedin_job_id, level, event_type, message, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (linkedin_job_id, level, event_type, message, utc_now()),
        )
        self.conn.commit()

    def reset_job(self, linkedin_job_id: str) -> None:
        self.conn.execute(
            """
            UPDATE external_jobs
            SET status='DISCOVERED', last_error=NULL, shortlist_prefill='', updated_at=?
            WHERE linkedin_job_id=?
            """,
            (utc_now(), linkedin_job_id),
        )
        self.conn.commit()
