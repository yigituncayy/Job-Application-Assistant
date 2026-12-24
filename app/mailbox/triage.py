from __future__ import annotations

"""One run: fetch what is new, decide what matters, remember the verdict.

The ordering here is the whole cost model.  Rules run on everything because
they are free; the model runs only on what the rules could not settle, and
only up to a per-run ceiling; bodies are downloaded only for UIDs the
database has never seen.  A second run five minutes later therefore costs one
IMAP search and nothing else.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from . import rules
from .ai_review import MailReviewer, should_review
from .database import MailDatabase, row_to_item
from .imap_client import GmailReader, MailboxError
from .models import MailMessage, TriagedMail
from .timezones import local_now
from .. import obs

DEFAULT_CONFIG: dict[str, Any] = {
    "mailbox": {
        "folders": [],
        "lookback_days": 14,
        "max_messages": 800,
        "gmail_query": "",
    },
    "ai": {
        "enabled": True,
        "config_path": "external_config.json",
        "route": "heavy",
        "model_key": "",
        "max_calls_per_run": 15,
        "pending_retry_minutes": 120,
    },
    "report": {
        "min_score": 55,
        "html": True,
        "html_dir": "data/mail_reports",
        "popup_alert_score": 95,
    },
    "watch": {"interval_minutes": 10},
}


def load_config(path: Path | None) -> dict[str, Any]:
    """Config file merged over the defaults, one level deep."""
    import json

    merged = {key: dict(value) for key, value in DEFAULT_CONFIG.items()}
    if path is None or not Path(path).exists():
        return merged
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "mail_config_read")
        return merged
    for section, values in (raw or {}).items():
        if isinstance(values, dict):
            merged.setdefault(section, {}).update(values)
        else:
            merged[section] = values
    return merged


@dataclass(slots=True)
class RunReport:
    items: list[TriagedMail] = field(default_factory=list)
    fetched: int = 0
    skipped_known: int = 0
    ai_calls: int = 0
    ai_failures: int = 0
    missed: list[TriagedMail] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: Why the model stopped answering part way, if it did.
    ai_note: str = ""
    account: str = ""
    started_at: datetime = field(default_factory=local_now)

    @property
    def new_ids(self) -> list[str]:
        return [item.mail.message_id for item in self.items]

    def worth_looking_at(self, min_score: int) -> list[TriagedMail]:
        return [item for item in self.items if item.triage.score >= min_score]


class MailTriage:
    def __init__(
        self,
        db: MailDatabase,
        config: dict[str, Any],
        root: Path,
        *,
        reader: GmailReader | None = None,
        reviewer: MailReviewer | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.root = Path(root)
        self._reader = reader
        self.reviewer = reviewer if reviewer is not None else self._build_reviewer()
        # A run over a real mailbox downloads hundreds of bodies and then asks
        # a model about dozens of them, and the first live run printed nothing
        # at all until the report at the end. The user reported it as hung; it
        # was working. Silence is indistinguishable from a hang, so progress
        # is a feature, not decoration.
        self._progress = progress

    def say(self, text: str) -> None:
        if self._progress is not None:
            self._progress(text)

    def _build_reviewer(self) -> MailReviewer:
        section = self.config.get("ai", {})
        if not section.get("enabled", True):
            reviewer = MailReviewer(model=None)
            reviewer.error = "yapilandirmada kapali"
            return reviewer
        config_path = self.root / str(section.get("config_path") or "external_config.json")
        return MailReviewer(
            config_path=config_path,
            cache_path=self.root / "data" / "mail_review_cache.db",
            route=str(section.get("route") or "heavy"),
            model_key=str(section.get("model_key") or ""),
        )

    # ----------------------------------------------------------------------

    def run(self, *, days: int | None = None, use_ai: bool = True, refresh: bool = False) -> RunReport:
        mailbox = self.config.get("mailbox", {})
        lookback = int(days if days is not None else mailbox.get("lookback_days", 14))
        configured_folders = list(mailbox.get("folders") or [])
        max_messages = int(mailbox.get("max_messages", 800))
        gmail_query = str(mailbox.get("gmail_query") or "")
        ai_budget = int(self.config.get("ai", {}).get("max_calls_per_run", 15)) if use_ai else 0

        report = RunReport()
        reader = self._reader or GmailReader()
        opened_here = self._reader is None
        if opened_here:
            self.say("Gmail'e baglaniliyor...")
            reader.connect()
        report.account = reader.address
        # Empty config means "everywhere": All Mail + Spam, discovered from the
        # server's special-use flags. Resolved here, after the connection, and
        # not before it -- there is nobody to ask until then.
        folders = configured_folders or reader.every_folder()
        if not configured_folders:
            self.say(f"Klasorler: {', '.join(folders)}")
        self.say(
            f"AI: {self.reviewer.describe()}"
            if self.reviewer.available
            else f"AI kapali ({self.reviewer.error}) - sadece kural motoru"
        )

        try:
            for folder in folders:
                with obs.bind(folder=folder):
                    try:
                        self._run_folder(
                            reader, folder, lookback, max_messages,
                            gmail_query, report, ai_budget, refresh,
                        )
                    except MailboxError as exc:
                        report.errors.append(f"{folder}: {exc}")
                        obs.event("mail.folder_failed", level="WARNING", folder=folder, reason=str(exc))
        finally:
            if opened_here:
                reader.close()

        report.items.sort(key=lambda item: item.sort_key)
        obs.event(
            "mail.run_finished",
            fetched=report.fetched,
            skipped=report.skipped_known,
            ai_calls=report.ai_calls,
            ai_failures=report.ai_failures,
            missed=len(report.missed),
        )
        return report

    def _run_folder(
        self,
        reader: GmailReader,
        folder: str,
        lookback: int,
        max_messages: int,
        gmail_query: str,
        report: RunReport,
        ai_budget: int,
        refresh: bool,
    ) -> None:
        uid_validity = reader.select(folder)
        uids = reader.search_since(lookback, gmail_query=gmail_query)
        if not uids:
            obs.event("mail.folder_empty", folder=folder, lookback_days=lookback)
            return

        known = set() if refresh else self.db.known_uids(folder, uid_validity, retry_minutes=int(
            self.config.get("ai", {}).get("pending_retry_minutes", 120)))
        fresh = [uid for uid in uids if uid not in known]
        report.skipped_known += len(uids) - len(fresh)
        # Newest first, so a capped run keeps the mail most likely to be urgent.
        fresh = sorted(fresh, reverse=True)[:max_messages]

        obs.event(
            "mail.folder_scanned",
            folder=folder,
            matched=len(uids),
            new=len(fresh),
            already_known=len(uids) - len(fresh),
            uid_validity=uid_validity,
        )

        already = len(uids) - len(fresh)
        line = f"{folder}: son {lookback} gunde {len(uids)} e-posta"
        if already:
            line += f", {already} tanesi daha once bakilmis"
        line += f", {len(fresh)} yeni"
        if len(uids) - already > max_messages:
            line += f" (en yeni {max_messages} tanesi alinacak)"
        self.say(line)

        self.say("Bilinen gorusmeler kontrol ediliyor...")
        self._recheck_meetings(reader, folder, uid_validity, report)
        own_threads = self._own_threads(reader, lookback)

        if not fresh:
            self.say("Yeni e-posta yok.")
            return

        now = local_now().replace(tzinfo=None)
        chunk_size = max(1, int(self.config.get("mailbox", {}).get("fetch_batch", 20)))
        done = 0
        ai_wanted = ai_budget > 0 and self.reviewer.available

        # Fetched and triaged one chunk at a time rather than all-then-all:
        # progress can be reported truthfully, memory stays bounded whatever
        # the mailbox size, and a run interrupted half way has already saved
        # everything it decided.
        for start in range(0, len(fresh), chunk_size):
            batch = fresh[start : start + chunk_size]
            mails = reader.fetch(batch, batch=chunk_size)
            report.fetched += len(mails)

            # All Mail holds what was SENT as well as what arrived, and a
            # reply of one's own is not an incoming request: "Re: Cyber
            # Security Specialist", written by the applicant, was ranked at 80
            # as something the applicant had to act on.
            own = (reader.address or "").casefold()
            mails = [m for m in mails if not (own and m.from_email == own)]
            standing = {}
            for mail in mails:
                standing[id(mail)] = rules.own_thread(mail, own_threads.get(mail.thread_key))
                if standing[id(mail)] == "answered":
                    mail.answered = True
            analyzed = []
            for mail in mails:
                verdict = rules.analyze(mail, now=now)
                if standing[id(mail)] == "live":
                    rules.promote_live_thread(verdict)
                analyzed.append((mail, verdict))
            analyzed.sort(key=lambda pair: pair[1].score, reverse=True)
            for mail, triage in analyzed:
                wants_ai = should_review(mail, triage)
                if wants_ai and report.ai_calls < ai_budget and self.reviewer.available:
                    report.ai_calls += 1
                    triage = self.reviewer.review(mail, triage)
                    if getattr(self.reviewer, "last_cache_hit", False):
                        report.ai_calls -= 1
                    if triage.ai_error:
                        report.ai_failures += 1
                # A mail that deserved a summary and did not get one is left
                # pending, so a later run re-reads it. Without this the first
                # rate-limited run files hundreds of mails as "already seen"
                # and they never get a summary at all. Only marked when the
                # model was genuinely expected to answer -- otherwise a
                # machine with no API key would re-download its inbox forever.
                if wants_ai and ai_wanted and (triage.source == "rules" or triage.ai_error):
                    triage.ai_pending = True
                # The rule verdict stands when the model did not answer; only
                # the summary is owed, and ai_pending above brings it back.
                item = TriagedMail(mail=mail, triage=triage)
                self.db.save(item)
                report.items.append(item)
                if triage.missed:
                    report.missed.append(item)
                obs.event(
                    "mail.triaged",
                    category=triage.category,
                    score=triage.score,
                    source=triage.source,
                    signals=",".join(triage.signals[:8]),
                    sender=mail.from_email,
                    subject=mail.subject[:120],
                )

            done += len(mails)
            found = len(report.worth_looking_at(55))
            self.say(
                f"  {done}/{len(fresh)} incelendi  |  {found} bakmaya deger  "
                f"|  {report.ai_calls} AI cagrisi"
            )
            if self.reviewer.stopped_reason and not report.ai_note:
                report.ai_note = self.reviewer.stopped_reason
                self.say(f"  NOT: {report.ai_note}")

    def _own_threads(self, reader: GmailReader, lookback: int) -> dict[str, datetime]:
        """Gmail thread -> when the applicant last wrote in it. Never fatal."""
        threads: dict[str, datetime] = {}
        try:
            uids = reader.search_since(lookback, gmail_query="from:me")
            own = (reader.address or "").casefold()
            for mail in reader.fetch(sorted(uids, reverse=True)[:200], batch=50) if uids else []:
                # The search falls back to plain SINCE when Gmail's extension
                # fails, so the sender is checked rather than assumed.
                if mail.from_email == own and mail.thread_key and mail.date is not None:
                    known = threads.get(mail.thread_key)
                    if known is None or mail.date.timestamp() > known.timestamp():
                        threads[mail.thread_key] = mail.date
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "mail_own_threads")
        return threads

    def _recheck_meetings(
        self, reader: GmailReader, folder: str, uid_validity: int, report: RunReport
    ) -> None:
        """Has a meeting we already know about gone past unopened?"""
        tracked = self.db.tracked_meetings(folder, uid_validity)
        if not tracked:
            return
        live = reader.flags([int(row["uid"]) for row in tracked])
        if not live:
            return
        now = datetime.now()
        for row in tracked:
            if any(s in (row["signals"] or "") for s in ("ics_cancelled", "ics_reply")):
                continue
            seen, _answered = live.get(int(row["uid"]), (bool(row["seen"]), False))
            try:
                meeting_at = datetime.fromisoformat(row["meeting_at"])
            except (TypeError, ValueError):
                continue
            if meeting_at.tzinfo is not None:
                meeting_at = meeting_at.replace(tzinfo=None)
            missed = (
                not seen
                and meeting_at < now
                and meeting_at > now - timedelta(days=14)
            )
            if bool(row["seen"]) != seen or bool(row["missed"]) != missed:
                self.db.update_flags(row["message_id"], seen=seen, missed=missed)
            if missed:
                item = row_to_item(row)
                item.mail.seen = seen
                item.triage.missed = True
                item.triage.score = 100
                if "missed_meeting" not in item.triage.signals:
                    item.triage.signals.append("missed_meeting")
                report.missed.append(item)
                obs.event(
                    "mail.meeting_missed",
                    level="WARNING",
                    subject=row["subject"][:120],
                    meeting_at=row["meeting_at"],
                )
