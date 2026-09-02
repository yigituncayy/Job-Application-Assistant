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
        "folders": ["INBOX"],
        "lookback_days": 14,
        "max_messages": 400,
        "gmail_query": "",
    },
    "ai": {
        "enabled": True,
        "config_path": "external_config.json",
        "route": "heavy",
        "model_key": "",
        "max_calls_per_run": 40,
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
            route=str(section.get("route") or "heavy"),
            model_key=str(section.get("model_key") or ""),
        )

    # ----------------------------------------------------------------------

    def run(self, *, days: int | None = None, use_ai: bool = True, refresh: bool = False) -> RunReport:
        mailbox = self.config.get("mailbox", {})
        lookback = int(days if days is not None else mailbox.get("lookback_days", 14))
        folders = list(mailbox.get("folders") or ["INBOX"])
        max_messages = int(mailbox.get("max_messages", 400))
        gmail_query = str(mailbox.get("gmail_query") or "")
        ai_budget = int(self.config.get("ai", {}).get("max_calls_per_run", 40)) if use_ai else 0

        report = RunReport()
        reader = self._reader or GmailReader()
        opened_here = self._reader is None
        if opened_here:
            reader.connect()
        report.account = reader.address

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

        known = set() if refresh else self.db.known_uids(folder, uid_validity)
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

        self._recheck_meetings(reader, folder, uid_validity, report)

        if not fresh:
            return

        mails = reader.fetch(fresh)
        report.fetched += len(mails)
        now = local_now().replace(tzinfo=None)

        for mail in mails:
            triage = rules.analyze(mail, now=now)
            if (
                report.ai_calls < ai_budget
                and self.reviewer.available
                and should_review(mail, triage)
            ):
                report.ai_calls += 1
                triage = self.reviewer.review(mail, triage)
                if triage.ai_error:
                    report.ai_failures += 1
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
