from __future__ import annotations

"""``data/mail_triage.db`` -- this engine's own store, shared with nothing.

It exists for three reasons, in order of importance:

* a mail already triaged must not be paid for again, so the AI cost of a run
  is proportional to *new* mail rather than to the size of the window;
* ``reported_at`` is what makes ``--new`` mean anything: the second run of the
  day should show what arrived since the first, not repeat the whole list;
* a meeting the report announced can be checked later against whether it was
  ever opened, which is how a missed invite gets noticed at all.

Nothing here touches ``linkedin_apply.db``, ``external_apply.db`` or
``external_local_memory.db``.
"""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import LEGACY_CATEGORY, MailMessage, Triage, TriagedMail
from .evidence import RULES_VERSION
from .. import obs

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    message_id     TEXT PRIMARY KEY,
    uid            INTEGER NOT NULL DEFAULT 0,
    folder         TEXT NOT NULL DEFAULT '',
    uid_validity   INTEGER NOT NULL DEFAULT 0,
    subject        TEXT NOT NULL DEFAULT '',
    from_name      TEXT NOT NULL DEFAULT '',
    from_email     TEXT NOT NULL DEFAULT '',
    sent_at        TEXT NOT NULL DEFAULT '',
    seen           INTEGER NOT NULL DEFAULT 0,
    snippet        TEXT NOT NULL DEFAULT '',
    category       TEXT NOT NULL DEFAULT '',
    score          INTEGER NOT NULL DEFAULT 0,
    signals        TEXT NOT NULL DEFAULT '',
    summary        TEXT NOT NULL DEFAULT '',
    action         TEXT NOT NULL DEFAULT '',
    company        TEXT NOT NULL DEFAULT '',
    role           TEXT NOT NULL DEFAULT '',
    deadline       TEXT NOT NULL DEFAULT '',
    meeting_at     TEXT NOT NULL DEFAULT '',
    meeting_link   TEXT NOT NULL DEFAULT '',
    missed         INTEGER NOT NULL DEFAULT 0,
    source         TEXT NOT NULL DEFAULT '',
    off_topic      INTEGER NOT NULL DEFAULT 0,
    outcome        TEXT NOT NULL DEFAULT '',
    ai_confidence  REAL NOT NULL DEFAULT 0,
    ai_pending     INTEGER NOT NULL DEFAULT 0,
    first_seen_at  TEXT NOT NULL DEFAULT '',
    updated_at     TEXT NOT NULL DEFAULT '',
    reported_at    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_messages_score ON messages(score DESC);
CREATE INDEX IF NOT EXISTS idx_messages_meeting ON messages(meeting_at);
CREATE INDEX IF NOT EXISTS idx_messages_reported ON messages(reported_at);
CREATE TABLE IF NOT EXISTS state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MailDatabase:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns to a store written by an earlier version.

        The first real run had already created this file before ai_pending
        existed, and deleting a user's triage history to add a column is not
        an acceptable upgrade path.
        """
        have = {row[1] for row in self.conn.execute("PRAGMA table_info(messages)")}
        for name, ddl in (
            ("ai_pending", "ALTER TABLE messages ADD COLUMN ai_pending INTEGER NOT NULL DEFAULT 0"),
            ("rules_version", "ALTER TABLE messages ADD COLUMN rules_version TEXT NOT NULL DEFAULT ''"),
            ("off_topic", "ALTER TABLE messages ADD COLUMN off_topic INTEGER NOT NULL DEFAULT 0"),
            ("outcome", "ALTER TABLE messages ADD COLUMN outcome TEXT NOT NULL DEFAULT ''"),
            ("done_at", "ALTER TABLE messages ADD COLUMN done_at TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in have:
                self.conn.execute(ddl)

    def close(self) -> None:
        try:
            self.conn.commit()
            self.conn.close()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "mail_db_close")

    # -- state -------------------------------------------------------------

    # -- messages ----------------------------------------------------------

    def known_ids(self, message_ids: Iterable[str]) -> set[str]:
        """Which of these have already been triaged (and are still fresh)."""
        wanted = [mid for mid in message_ids if mid]
        found: set[str] = set()
        for start in range(0, len(wanted), 400):
            chunk = wanted[start : start + 400]
            placeholders = ",".join("?" * len(chunk))
            rows = self.conn.execute(
                f"SELECT message_id FROM messages WHERE message_id IN ({placeholders})",
                chunk,
            ).fetchall()
            found.update(row["message_id"] for row in rows)
        return found

    def known_uids(self, folder: str, uid_validity: int, *, retry_minutes: int = 0) -> set[int]:
        """UIDs already stored for this folder generation.

        Checked before the body fetch, not after: re-downloading a mail that
        was triaged yesterday is the single most expensive thing a run can do
        and it buys nothing.  A UIDVALIDITY change makes the old UIDs
        meaningless, which is why it is part of the key.
        """
        rows = self.conn.execute(
            "SELECT uid FROM messages WHERE folder=? AND uid_validity=? AND uid > 0 "
            "AND (ai_pending=0 OR updated_at > ?) AND rules_version=?",
            (folder, int(uid_validity), (datetime.now(timezone.utc) - timedelta(
                minutes=max(0, retry_minutes))).isoformat(timespec="seconds"), RULES_VERSION),
        ).fetchall()
        return {int(row["uid"]) for row in rows}

    def tracked_meetings(self, folder: str, uid_validity: int, *, back_days: int = 21) -> list[sqlite3.Row]:
        """Stored mails carrying a meeting time near enough to still matter.

        Their ``\\Seen`` flag is re-read on each run: a meeting only counts as
        missed once it is in the past *and* the mail was never opened, and
        that second half changes in Gmail, not here.
        """
        floor = (datetime.now() - timedelta(days=back_days)).isoformat()
        ceiling = (datetime.now() + timedelta(days=60)).isoformat()
        return list(
            self.conn.execute(
                "SELECT * FROM messages WHERE folder=? AND uid_validity=? AND uid > 0 "
                "AND meeting_at != '' AND meeting_at >= ? AND meeting_at <= ?",
                (folder, int(uid_validity), floor, ceiling),
            )
        )

    def update_flags(self, message_id: str, *, seen: bool, missed: bool | None = None) -> None:
        if missed is None:
            self.conn.execute(
                "UPDATE messages SET seen=?, updated_at=? WHERE message_id=?",
                (int(seen), utc_now(), message_id),
            )
        else:
            self.conn.execute(
                "UPDATE messages SET seen=?, missed=?, updated_at=? WHERE message_id=?",
                (int(seen), int(missed), utc_now(), message_id),
            )
        self.conn.commit()

    def save(self, item: TriagedMail) -> None:
        mail, triage = item.mail, item.triage
        row = triage.to_row()
        existing = self.conn.execute(
            "SELECT first_seen_at, reported_at FROM messages WHERE message_id=?",
            (mail.message_id,),
        ).fetchone()
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO messages (
                message_id, uid, folder, uid_validity, subject, from_name,
                from_email, sent_at, seen, snippet, category, score, signals,
                summary, action, company, role, deadline, meeting_at,
                meeting_link, missed, source, off_topic, outcome, ai_confidence, ai_pending,
                first_seen_at, updated_at, reported_at
            ) VALUES (
                :message_id, :uid, :folder, :uid_validity, :subject, :from_name,
                :from_email, :sent_at, :seen, :snippet, :category, :score, :signals,
                :summary, :action, :company, :role, :deadline, :meeting_at,
                :meeting_link, :missed, :source, :off_topic, :outcome, :ai_confidence, :ai_pending,
                :first_seen_at, :updated_at, :reported_at
            )
            ON CONFLICT(message_id) DO UPDATE SET
                seen=excluded.seen,
                from_name=excluded.from_name,
                from_email=excluded.from_email,
                category=excluded.category,
                score=excluded.score,
                signals=excluded.signals,
                summary=excluded.summary,
                action=excluded.action,
                company=excluded.company,
                role=excluded.role,
                deadline=excluded.deadline,
                meeting_at=excluded.meeting_at,
                meeting_link=excluded.meeting_link,
                missed=excluded.missed,
                source=excluded.source,
                off_topic=excluded.off_topic,
                outcome=excluded.outcome,
                ai_confidence=excluded.ai_confidence,
                ai_pending=excluded.ai_pending,
                updated_at=excluded.updated_at
            """,
            {
                "message_id": mail.message_id,
                "uid": mail.uid,
                "folder": mail.folder,
                "uid_validity": mail.uid_validity,
                "subject": mail.subject[:400],
                "from_name": mail.from_name[:200],
                "from_email": mail.from_email[:200],
                "sent_at": mail.date.isoformat() if mail.date else "",
                "seen": int(mail.seen),
                "snippet": mail.snippet,
                "first_seen_at": (existing["first_seen_at"] if existing else now),
                "updated_at": now,
                "reported_at": (existing["reported_at"] if existing else ""),
                **row,
            },
        )
        self.conn.execute("UPDATE messages SET rules_version=? WHERE message_id=?", (RULES_VERSION, mail.message_id))
        self.conn.commit()

    def set_done(self, message_ids: Iterable[str], done: bool = True) -> None:
        """"Hallettim": the applicant dealt with it. Kept out of ``save`` on
        purpose, so a re-triage never brings a handled mail back."""
        stamp = utc_now() if done else ""
        self.conn.executemany(
            "UPDATE messages SET done_at=? WHERE message_id=?",
            [(stamp, mid) for mid in message_ids if mid],
        )
        self.conn.commit()

    def mark_reported(self, message_ids: Iterable[str]) -> int:
        ids = [mid for mid in message_ids if mid]
        if not ids:
            return 0
        now = utc_now()
        self.conn.executemany(
            "UPDATE messages SET reported_at=? WHERE message_id=? AND reported_at=''",
            [(now, mid) for mid in ids],
        )
        changed = self.conn.total_changes
        self.conn.commit()
        return changed

    def unreported(self) -> set[str]:
        rows = self.conn.execute(
            "SELECT message_id FROM messages WHERE reported_at=''"
        ).fetchall()
        return {row["message_id"] for row in rows}

    def load(self, message_ids: Iterable[str]) -> dict[str, sqlite3.Row]:
        wanted = [mid for mid in message_ids if mid]
        out: dict[str, sqlite3.Row] = {}
        for start in range(0, len(wanted), 400):
            chunk = wanted[start : start + 400]
            placeholders = ",".join("?" * len(chunk))
            for row in self.conn.execute(
                f"SELECT * FROM messages WHERE message_id IN ({placeholders})", chunk
            ):
                out[row["message_id"]] = row
        return out

    def recent(self, *, days: int = 14, limit: int = 2000) -> list[sqlite3.Row]:
        """Everything triaged in the window, most urgent first.

        The window reads this rather than fetching, so it opens on what is
        already known and goes to the network only when asked to.
        """
        floor = (datetime.now() - timedelta(days=max(1, int(days)))).isoformat()
        return list(
            self.conn.execute(
                "SELECT * FROM messages WHERE sent_at >= ? OR sent_at = '' "
                "ORDER BY score DESC, sent_at DESC LIMIT ?",
                (floor, int(limit)),
            )
        )

    def stats(self) -> dict[str, Any]:
        rows = self.conn.execute(
            "SELECT category, COUNT(*) AS n FROM messages GROUP BY category"
        ).fetchall()
        total = self.conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
        return {"total": total, "by_category": {row["category"]: row["n"] for row in rows}}


#: Below the report line: on its shelf, off the to-do list.
_OFF_THE_LIST = 50
#: A to-do with no date stops being one after this long.
_TODO_DAYS = 21


def _standing_score(row: sqlite3.Row) -> int:
    """The stored score, against today rather than against the day it was read.

    A verdict from rules that no longer exist cannot claim attention (the mail
    was not seen again: Spam purges itself after 30 days), and an undated
    request stops being urgent without anybody re-reading it.
    """
    score = int(row["score"])
    if score <= _OFF_THE_LIST or row["missed"]:
        return score
    if row["rules_version"] != RULES_VERSION:
        return _OFF_THE_LIST
    now = datetime.now(timezone.utc)
    def _when(value: str) -> datetime | None:
        try:
            moment = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    ahead = [m for m in (_when(row["meeting_at"]), _when(row["deadline"])) if m is not None]
    if any(moment >= now - timedelta(hours=2) for moment in ahead):
        return score
    sent = _when(row["sent_at"])
    if ahead or (sent is not None and (now - sent).days > _TODO_DAYS):
        return _OFF_THE_LIST
    return score


def row_to_item(row: sqlite3.Row) -> TriagedMail:
    """Rebuild a triaged mail from storage, for reports that skip refetching."""

    def _stamp(value: str) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    mail = MailMessage(
        uid=row["uid"],
        folder=row["folder"],
        uid_validity=row["uid_validity"],
        message_id=row["message_id"],
        subject=row["subject"],
        from_name=row["from_name"],
        from_email=row["from_email"],
        date=_stamp(row["sent_at"]),
        seen=bool(row["seen"]),
        snippet=row["snippet"],
    )
    triage = Triage(
        category=LEGACY_CATEGORY.get(row["category"], row["category"]),
        score=_standing_score(row),
        signals=[part for part in (row["signals"] or "").split(",") if part],
        summary=row["summary"],
        action=row["action"],
        company=row["company"],
        role=row["role"],
        deadline=_stamp(row["deadline"]),
        meeting_at=_stamp(row["meeting_at"]),
        meeting_link=row["meeting_link"],
        missed=bool(row["missed"]),
        source=row["source"],
        off_topic=bool(row["off_topic"]) if "off_topic" in row.keys() else False,
        outcome=row["outcome"] if "outcome" in row.keys() else "",
        ai_confidence=row["ai_confidence"],
        ai_pending=bool(row["ai_pending"]),
        done=bool(row["done_at"]) if "done_at" in row.keys() else False,
    )
    return TriagedMail(mail=mail, triage=triage)
