from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .external.sqlite_recovery import (
    assert_sqlite_integrity,
    is_sqlite_corruption,
    open_recovering_sqlite,
    quarantine_sqlite,
)
from . import obs


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(slots=True)
class JobRecord:
    job_id: str
    url: str
    title: str = ""
    company: str = ""
    location: str = ""
    queue_position: int = 0


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn, _ = open_recovering_sqlite(
            self.path, timeout=30, label="linkedin_apply.db"
        )
        self._configure_and_init()
        self._register_shutdown()

    def _configure_and_init(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def ensure_healthy(self) -> bool:
        """Recover positive on-disk corruption without hiding lock errors."""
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
                self.path, timeout=30, label="linkedin_apply.db"
            )
            self._configure_and_init()
            print("[DB-RECOVERY] linkedin_apply.db temiz şemayla yeniden açıldı.")
            return False

    def close(self) -> None:
        # Checkpoint before closing. In WAL mode an unclean exit leaves the
        # -wal file behind, and the two quarantined databases in
        # data/corrupt_db/ both date from the same moment - the shape an
        # interrupted writer leaves. Ctrl+C is a normal part of this workflow
        # (hot-skip), so the close path has to be reachable from an abrupt
        # exit as well; see the atexit hook registered in __init__.
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as _obs_exc:  # noqa: BLE001 - closing must not raise
            obs.swallowed(_obs_exc, "close.checkpoint")
        try:
            self.conn.close()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "close")

    def _register_shutdown(self) -> None:
        """Close cleanly however the interpreter exits, Ctrl+C included."""
        import atexit
        import weakref

        reference = weakref.ref(self)

        def _shutdown() -> None:
            instance = reference()
            if instance is not None:
                instance.close()

        atexit.register(_shutdown)

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                company TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                queue_position INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'DISCOVERED',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                discovered_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                applied_at TEXT,
                resume_name TEXT,
                resume_rule TEXT,
                detected_country TEXT
            );

            CREATE TABLE IF NOT EXISTS question_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                normalized_question TEXT NOT NULL UNIQUE,
                raw_question TEXT NOT NULL,
                field_type TEXT NOT NULL,
                answer TEXT NOT NULL,
                options_json TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'user',
                times_used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS skills (
                skill_key TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                years REAL NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS application_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                raw_question TEXT NOT NULL,
                normalized_question TEXT NOT NULL,
                field_type TEXT NOT NULL,
                answer TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(job_id) REFERENCES jobs(job_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT,
                level TEXT NOT NULL,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs(queue_position);
            CREATE INDEX IF NOT EXISTS idx_application_answers_job ON application_answers(job_id);
            """
        )
        # Existing v0.1/v0.2 databases are upgraded in place.
        self._ensure_column("jobs", "resume_name", "TEXT")
        self._ensure_column("jobs", "resume_rule", "TEXT")
        self._ensure_column("jobs", "detected_country", "TEXT")
        self.conn.commit()

    def _ensure_column(self, table: str, column: str, declaration: str) -> None:
        existing = {
            str(row["name"])
            for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            self.conn.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {declaration}"
            )

    def upsert_jobs(self, jobs: Iterable[JobRecord]) -> None:
        now = utc_now()
        for job in jobs:
            self.conn.execute(
                """
                INSERT INTO jobs (
                    job_id, url, title, company, location, queue_position,
                    status, discovered_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'DISCOVERED', ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    url=excluded.url,
                    title=CASE WHEN excluded.title <> '' THEN excluded.title ELSE jobs.title END,
                    company=CASE WHEN excluded.company <> '' THEN excluded.company ELSE jobs.company END,
                    location=CASE WHEN excluded.location <> '' THEN excluded.location ELSE jobs.location END,
                    queue_position=excluded.queue_position,
                    updated_at=excluded.updated_at
                """,
                (
                    job.job_id,
                    job.url,
                    job.title,
                    job.company,
                    job.location,
                    job.queue_position,
                    now,
                    now,
                ),
            )
        self.conn.commit()

    def get_jobs_for_run(self, job_ids: list[str]) -> list[sqlite3.Row]:
        if not job_ids:
            return []
        placeholders = ",".join("?" for _ in job_ids)
        rows = self.conn.execute(
            f"""
            SELECT * FROM jobs
            WHERE job_id IN ({placeholders})
              AND status NOT IN ('SUBMITTED', 'ALREADY_APPLIED', 'NOT_EASY_APPLY', 'SKIPPED')
            ORDER BY queue_position ASC
            """,
            job_ids,
        ).fetchall()
        return list(rows)

    def get_job(self, job_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()

    def update_job_metadata(
        self,
        job_id: str,
        *,
        title: str | None = None,
        company: str | None = None,
        location: str | None = None,
    ) -> None:
        updates: list[str] = []
        values: list[Any] = []
        if title:
            updates.append("title=?")
            values.append(title)
        if company:
            updates.append("company=?")
            values.append(company)
        if location:
            updates.append("location=?")
            values.append(location)
        if not updates:
            return
        updates.append("updated_at=?")
        values.append(utc_now())
        values.append(job_id)
        self.conn.execute(f"UPDATE jobs SET {', '.join(updates)} WHERE job_id=?", values)
        self.conn.commit()

    def set_job_resume(
        self,
        job_id: str,
        *,
        resume_name: str,
        resume_rule: str,
        detected_country: str,
    ) -> None:
        self.conn.execute(
            """
            UPDATE jobs
            SET resume_name=?, resume_rule=?, detected_country=?, updated_at=?
            WHERE job_id=?
            """,
            (resume_name, resume_rule, detected_country, utc_now(), job_id),
        )
        self.conn.commit()

    def set_job_status(self, job_id: str, status: str, error: str | None = None) -> None:
        now = utc_now()
        applied_at = now if status == "SUBMITTED" else None
        self.conn.execute(
            """
            UPDATE jobs
            SET status=?, last_error=?, updated_at=?,
                applied_at=COALESCE(?, applied_at),
                attempt_count=attempt_count + CASE WHEN ?='IN_PROGRESS' THEN 1 ELSE 0 END
            WHERE job_id=?
            """,
            (status, error, now, applied_at, status, job_id),
        )
        self.conn.commit()

    def save_question_answer(
        self,
        normalized_question: str,
        raw_question: str,
        field_type: str,
        answer: str,
        options: list[str] | None = None,
        source: str = "user",
    ) -> None:
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO question_answers (
                normalized_question, raw_question, field_type, answer,
                options_json, source, times_used, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(normalized_question) DO UPDATE SET
                raw_question=excluded.raw_question,
                field_type=excluded.field_type,
                answer=excluded.answer,
                options_json=excluded.options_json,
                source=excluded.source,
                updated_at=excluded.updated_at
            """,
            (
                normalized_question,
                raw_question,
                field_type,
                answer,
                json.dumps(options or [], ensure_ascii=False),
                source,
                now,
                now,
            ),
        )
        self.conn.commit()

    def get_question_answer(self, normalized_question: str) -> sqlite3.Row | None:
        row = self.conn.execute(
            "SELECT * FROM question_answers WHERE normalized_question=?",
            (normalized_question,),
        ).fetchone()
        if row:
            self.conn.execute(
                "UPDATE question_answers SET times_used=times_used+1, updated_at=? WHERE id=?",
                (utc_now(), row["id"]),
            )
            self.conn.commit()
        return row

    def save_application_answer(
        self,
        job_id: str,
        raw_question: str,
        normalized_question: str,
        field_type: str,
        answer: str,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO application_answers (
                job_id, raw_question, normalized_question, field_type, answer, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (job_id, raw_question, normalized_question, field_type, answer, utc_now()),
        )
        self.conn.commit()

    def set_skill(self, skill_key: str, display_name: str, years: float) -> None:
        now = utc_now()
        self.conn.execute(
            """
            INSERT INTO skills (skill_key, display_name, years, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(skill_key) DO UPDATE SET
                display_name=excluded.display_name,
                years=excluded.years,
                updated_at=excluded.updated_at
            """,
            (skill_key, display_name, years, now, now),
        )
        self.conn.commit()

    def get_skill(self, skill_key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM skills WHERE skill_key=?", (skill_key,)).fetchone()

    def list_skills(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM skills ORDER BY display_name COLLATE NOCASE"))

    def list_questions(self) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM question_answers ORDER BY updated_at DESC, id DESC"
            )
        )

    def list_jobs(self, limit: int = 200) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC, queue_position ASC LIMIT ?",
                (limit,),
            )
        )

    def reset_job(self, job_id: str) -> None:
        self.conn.execute(
            "UPDATE jobs SET status='DISCOVERED', last_error=NULL, updated_at=? WHERE job_id=?",
            (utc_now(), job_id),
        )
        self.conn.commit()

    def delete_question(self, question_id: int) -> None:
        self.conn.execute("DELETE FROM question_answers WHERE id=?", (question_id,))
        self.conn.commit()

    def log_event(
        self,
        event_type: str,
        message: str,
        *,
        job_id: str | None = None,
        level: str = "INFO",
    ) -> None:
        self.conn.execute(
            "INSERT INTO events (job_id, level, event_type, message, created_at) VALUES (?, ?, ?, ?, ?)",
            (job_id, level, event_type, message, utc_now()),
        )
        self.conn.commit()
