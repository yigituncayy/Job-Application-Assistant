from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import JobContext
from .utils import canonicalize_answer, materialize_canonical_answer, normalize_text, options_signature
from ..sqlite_recovery import (
    assert_sqlite_integrity,
    is_sqlite_corruption,
    open_recovering_sqlite,
    quarantine_sqlite,
)
from ... import obs

SCHEMA_VERSION = 5
TERMINAL_JOB_STATUSES = {
    "SUBMITTED",
    "ALREADY_APPLIED",
    "EASY_APPLY_SKIPPED",
    "USER_SKIPPED",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn, _ = open_recovering_sqlite(
            path, timeout=30, label="external_local_memory.db"
        )
        self._configure_and_init()
        self._register_shutdown()

    def _configure_and_init(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def ensure_healthy(self) -> bool:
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
                self.path, timeout=30, label="external_local_memory.db"
            )
            self._configure_and_init()
            print("[DB-RECOVERY] external_local_memory.db temiz şemayla yeniden açıldı.")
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
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                company TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                linkedin_url TEXT NOT NULL DEFAULT '',
                external_url TEXT NOT NULL DEFAULT '',
                ats_name TEXT NOT NULL DEFAULT 'generic',
                status TEXT NOT NULL DEFAULT 'DISCOVERED',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                detection_failures INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS answer_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                semantic_key TEXT NOT NULL,
                field_family TEXT NOT NULL,
                canonical_answer TEXT NOT NULL,
                raw_answer TEXT NOT NULL,
                raw_question TEXT NOT NULL,
                normalized_question TEXT NOT NULL,
                options_json TEXT NOT NULL DEFAULT '[]',
                options_signature TEXT NOT NULL DEFAULT '',
                scope_type TEXT NOT NULL DEFAULT 'GLOBAL',
                scope_value TEXT NOT NULL DEFAULT '*',
                status TEXT NOT NULL DEFAULT 'PENDING',
                source TEXT NOT NULL DEFAULT 'UNKNOWN',
                canonical_intent TEXT NOT NULL DEFAULT '',
                reusable INTEGER NOT NULL DEFAULT 1,
                confidence REAL NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0,
                failure_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                evidence_level TEXT NOT NULL DEFAULT 'UNVERIFIED',
                widget_signature TEXT NOT NULL DEFAULT '',
                last_verified_at TEXT NOT NULL DEFAULT '',
                times_used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(semantic_key, field_family, scope_type, scope_value)
            );

            CREATE TABLE IF NOT EXISTS skills (
                skill_key TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                years REAL NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                confirmation TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS field_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                site TEXT NOT NULL,
                page_url TEXT NOT NULL,
                label TEXT NOT NULL,
                field_type TEXT NOT NULL,
                value TEXT,
                status TEXT NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_answer_memory_lookup
                ON answer_memory(semantic_key, field_family, scope_type, scope_value);
            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            """
        )
        self._migrate_answer_memory()
        self._quarantine_pre_v4_learning()
        self._migrate_legacy_answers()
        self.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.conn.commit()

    def _migrate_answer_memory(self) -> None:
        """Make answer reuse evidence-gated and quarantine opaque v2 rows.

        Older databases cannot tell whether a value came from browser autofill,
        an unverified manual entry, an LLM, or a field that later failed
        validation.  Treating all of those rows as trusted is what allowed
        values such as ``Phone Number -> Mr.`` and ``Email -> Yes`` to leak into
        later forms.  Add provenance columns and make every opaque legacy row
        non-reusable; a later live acceptance can explicitly verify it again.
        """
        columns = {
            str(row[1])
            for row in self.conn.execute("PRAGMA table_info(answer_memory)")
        }
        additions = {
            # Existing rows receive QUARANTINED.  New databases already have
            # the PENDING default declared in CREATE TABLE above.
            "status": "TEXT NOT NULL DEFAULT 'QUARANTINED'",
            "source": "TEXT NOT NULL DEFAULT 'LEGACY_UNVERIFIED'",
            "canonical_intent": "TEXT NOT NULL DEFAULT ''",
            "reusable": "INTEGER NOT NULL DEFAULT 0",
            "confidence": "REAL NOT NULL DEFAULT 0",
            "success_count": "INTEGER NOT NULL DEFAULT 0",
            "failure_count": "INTEGER NOT NULL DEFAULT 0",
            "last_error": "TEXT NOT NULL DEFAULT ''",
            "evidence_level": "TEXT NOT NULL DEFAULT 'LEGACY'",
            "widget_signature": "TEXT NOT NULL DEFAULT ''",
            "last_verified_at": "TEXT NOT NULL DEFAULT ''",
            "provenance_json": "TEXT NOT NULL DEFAULT '{}'",
        }
        for name, ddl in additions.items():
            if name not in columns:
                self.conn.execute(
                    f"ALTER TABLE answer_memory ADD COLUMN {name} {ddl}"
                )

    def _quarantine_pre_v4_learning(self) -> None:
        """One-time safety migration for rows learned before proof levels.

        V75-V92 called a value ``VERIFIED`` immediately after a local DOM write.
        That did not prove an exact custom-option commit, a successful Next
        transition, or a successful Submit.  Keep those rows for audit, but do
        not let them answer another application.  Fresh V93 learning promotes
        only after the ATS success screen is independently confirmed.
        """
        marker = self.conn.execute(
            "SELECT value FROM schema_meta WHERE key='v4_learning_quarantined'"
        ).fetchone()
        if marker is not None:
            return
        self.conn.execute(
            """
            UPDATE answer_memory
            SET status='QUARANTINED', reusable=0,
                last_error=CASE
                    WHEN trim(last_error)='' THEN 'V93: pre-proof VERIFIED row quarantined'
                    ELSE last_error
                END,
                updated_at=?
            WHERE status='VERIFIED'
              AND upper(coalesce(evidence_level, 'LEGACY')) NOT IN (
                  'SUBMISSION', 'MANUAL_CONFIRMED'
              )
            """,
            (utc_now(),),
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('v4_learning_quarantined', ?)",
            (utc_now(),),
        )

    def _migrate_legacy_answers(self) -> None:
        legacy = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='answers'"
        ).fetchone()
        if legacy is None:
            return
        already = self.conn.execute(
            "SELECT value FROM schema_meta WHERE key='legacy_answers_migrated'"
        ).fetchone()
        if already is not None:
            return
        try:
            rows = self.conn.execute("SELECT * FROM answers").fetchall()
        except sqlite3.DatabaseError:
            rows = []
        for row in rows:
            raw_answer = str(row["answer"])
            options: list[str] = []
            self.save_answer(
                semantic_key=str(row["semantic_key"]),
                normalized_question=str(row["normalized_question"]),
                raw_question=str(row["raw_question"]),
                field_type=str(row["field_type"]),
                options=options,
                answer=raw_answer,
                scope_type=str(row["scope_type"]),
                scope_value=str(row["scope_value"]),
                status="QUARANTINED",
                source="LEGACY_TABLE",
                reusable=False,
            )
        self.conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('legacy_answers_migrated', ?)",
            (utc_now(),),
        )

    def upsert_job(self, job: JobContext, status: str | None = None) -> None:
        now = utc_now()
        effective_status = status or "DISCOVERED"
        self.conn.execute(
            """
            INSERT INTO jobs(
                job_id, title, company, location, linkedin_url, external_url,
                ats_name, status, attempt_count, detection_failures,
                created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE jobs.title END,
                company=CASE WHEN excluded.company<>'' THEN excluded.company ELSE jobs.company END,
                location=CASE WHEN excluded.location<>'' THEN excluded.location ELSE jobs.location END,
                linkedin_url=CASE WHEN excluded.linkedin_url<>'' THEN excluded.linkedin_url ELSE jobs.linkedin_url END,
                external_url=CASE WHEN excluded.external_url<>'' THEN excluded.external_url ELSE jobs.external_url END,
                ats_name=CASE WHEN excluded.ats_name<>'' THEN excluded.ats_name ELSE jobs.ats_name END,
                status=CASE WHEN ? IS NULL THEN jobs.status ELSE excluded.status END,
                updated_at=excluded.updated_at
            """,
            (
                job.job_id,
                job.title,
                job.company,
                job.location,
                job.linkedin_url,
                job.external_url,
                job.ats_name,
                effective_status,
                now,
                now,
                status,
            ),
        )
        self.conn.commit()

    def get_job(self, job_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()

    def get_job_status(self, job_id: str) -> str | None:
        row = self.get_job(job_id)
        return str(row["status"]) if row else None

    def set_job_status(
        self,
        job_id: str,
        status: str,
        error: str = "",
        *,
        increment_attempt: bool = True,
    ) -> None:
        now = utc_now()
        existing = self.get_job(job_id)
        if existing is None:
            self.conn.execute(
                """
                INSERT INTO jobs(
                    job_id, status, attempt_count, last_error, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?)
                """,
                (job_id, status, 1 if increment_attempt else 0, error or None, now, now),
            )
        else:
            self.conn.execute(
                """
                UPDATE jobs
                SET status=?, last_error=?,
                    attempt_count=attempt_count+?, updated_at=?
                WHERE job_id=?
                """,
                (status, error or None, 1 if increment_attempt else 0, now, job_id),
            )
        self.conn.commit()

    @staticmethod
    def _field_family(field_type: str) -> str:
        if field_type in {"radio", "select", "combobox"}:
            return "choice"
        if field_type in {"checkbox", "checkbox_group"}:
            return field_type
        if field_type in {"number"}:
            return "number"
        return "text"

    def save_answer(
        self,
        *,
        semantic_key: str,
        normalized_question: str,
        raw_question: str,
        field_type: str,
        options: list[str],
        answer: str,
        scope_type: str = "GLOBAL",
        scope_value: str = "*",
        status: str = "PENDING",
        source: str = "MANUAL_UNVERIFIED",
        canonical_intent: str = "",
        reusable: bool = True,
        confidence: float = 0.0,
        evidence_level: str = "UNVERIFIED",
        widget_signature: str = "",
        provenance: dict[str, Any] | None = None,
        reuse_context: dict[str, Any] | None = None,
    ) -> None:
        # A CONTROL'S OWN BUTTON WORD IS NEVER AN ANSWER. Google Careers'
        # chip tooltip "Remove" was written into Skills once, remembered,
        # and replayed on every later page.
        if re.fullmatch(r"\s*(remove|delete|edit|clear|browse|upload|add|cancel|close|x|×)\s*", str(answer or ""), re.I):
            return
        now = utc_now()
        status_value = str(status or "PENDING").upper()
        evidence_value = str(evidence_level or "UNVERIFIED").upper()
        proven = status_value == "VERIFIED" and evidence_value in {
            "SUBMISSION", "MANUAL_CONFIRMED"
        }
        # V104 DOM-VERIFIED TIER.
        #
        # Answers used to reach this table only after a confirmed success
        # screen. Most runs stop for manual help long before that, so the
        # memory stayed empty (3 rows against 125 recorded field events) and
        # every run re-derived the same answers through the model.
        #
        # An answer the engine WATCHED land in the live control is real
        # evidence: weaker than a submitted application, far stronger than a
        # guess. It is reusable, but it can never overwrite or outrank a
        # submission-proven row (see the guard below and the lookup order).
        # Defence in depth: DOM_VERIFIED is a durable tier ONLY for choice-like
        # controls, whose committed state the verifier can actually read. Free
        # text can be displayed without being accepted, so it still waits for
        # submission proof no matter which caller asks.
        dom_verified = (
            status_value == "VERIFIED"
            and evidence_value == "DOM_VERIFIED"
            and self._field_family(field_type) in {"choice", "checkbox", "checkbox_group"}
        )
        if status_value == "VERIFIED" and not proven and not dom_verified:
            status_value = "PENDING"
            reusable = False
        existing = self.conn.execute(
            """
            SELECT status, evidence_level, provenance_json, raw_answer FROM answer_memory
            WHERE semantic_key=? AND field_family=?
              AND scope_type=? AND scope_value=?
            """,
            (
                semantic_key,
                self._field_family(field_type),
                scope_type,
                scope_value,
            ),
        ).fetchone()
        if (
            existing is not None
            and str(existing["status"] or "").upper() == "VERIFIED"
            and str(existing["evidence_level"] or "").upper()
                in {"SUBMISSION", "MANUAL_CONFIRMED"}
            and not proven
            and (reuse_context is None or self._current_answer(existing, reuse_context))
        ):
            # A later local DOM attempt must never overwrite a previously
            # submission-proven answer at the same semantic scope.
            return
        # Delivery promotion of the same answer must not erase a known
        # origin when the caller only knows LOCAL_MEMORY_OR_PROFILE.
        if existing is not None and existing["raw_answer"] == answer:
            previous = json.loads(existing["provenance_json"] or "{}")
            if (provenance or {}).get("basis", "UNKNOWN") == "UNKNOWN" and previous.get("basis") not in {None, "UNKNOWN"}:
                provenance = previous
        canonical = canonicalize_answer(answer, options)
        field_family = self._field_family(field_type)
        self.conn.execute(
            """
            INSERT INTO answer_memory(
                semantic_key, field_family, canonical_answer, raw_answer,
                raw_question, normalized_question, options_json,
                options_signature, scope_type, scope_value, times_used,
                status, source, canonical_intent, reusable, confidence,
                success_count, failure_count, last_error, evidence_level,
                widget_signature, last_verified_at,
                created_at, updated_at, provenance_json
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(semantic_key, field_family, scope_type, scope_value)
            DO UPDATE SET
                canonical_answer=excluded.canonical_answer,
                raw_answer=excluded.raw_answer,
                raw_question=excluded.raw_question,
                normalized_question=excluded.normalized_question,
                options_json=excluded.options_json,
                options_signature=excluded.options_signature,
                status=excluded.status,
                source=excluded.source,
                canonical_intent=excluded.canonical_intent,
                reusable=excluded.reusable,
                confidence=excluded.confidence,
                evidence_level=excluded.evidence_level,
                widget_signature=excluded.widget_signature,
                last_verified_at=excluded.last_verified_at,
                provenance_json=excluded.provenance_json,
                success_count=CASE
                    WHEN excluded.status='VERIFIED' THEN answer_memory.success_count+1
                    ELSE answer_memory.success_count
                END,
                last_error='',
                updated_at=excluded.updated_at
            """,
            (
                semantic_key,
                field_family,
                canonical,
                answer,
                raw_question,
                normalized_question,
                json.dumps(options, ensure_ascii=False),
                options_signature(options),
                scope_type,
                scope_value,
                status_value,
                str(source or "UNKNOWN").upper(),
                str(canonical_intent or "").upper(),
                1 if reusable else 0,
                max(0.0, min(1.0, float(confidence or 0.0))),
                1 if proven else 0,
                evidence_value,
                str(widget_signature or "")[:160],
                now if proven else "",
                now,
                now,
                json.dumps(provenance or {}, ensure_ascii=False, sort_keys=True),
            ),
        )
        self.conn.commit()

    @staticmethod
    def _current_answer(row: Any, context: dict[str, Any] | None) -> bool:
        from .learning_evidence import evaluate_reuse
        if context is None:
            return False
        try:
            provenance = json.loads(row["provenance_json"] or "{}")
            decision = evaluate_reuse(provenance, **context)
        except (ValueError, TypeError, KeyError, AttributeError):
            return False
        if not decision.reusable:
            obs.event("answer.reuse_declined", reason=decision.reason)
        return decision.reusable

    def find_answer(
        self,
        *,
        semantic_key: str,
        field_type: str,
        options: list[str],
        scopes: list[tuple[str, str]],
        reuse_context: dict[str, Any] | None = None,
    ) -> str | None:
        family = self._field_family(field_type)
        rows = self.conn.execute(
            """
            SELECT * FROM answer_memory
            WHERE semantic_key=? AND field_family=?
              AND status='VERIFIED' AND reusable=1
              AND evidence_level IN
                  ('SUBMISSION', 'MANUAL_CONFIRMED', 'DOM_VERIFIED')
              AND (success_count>=1 OR evidence_level='DOM_VERIFIED')
            """,
            (semantic_key, family),
        ).fetchall()
        ranks = {
            (scope_type, scope_value): len(scopes) - index
            for index, (scope_type, scope_value) in enumerate(scopes)
        }
        candidates = [
            row
            for row in rows
            if (str(row["scope_type"]), str(row["scope_value"])) in ranks
        ]
        if not candidates:
            return None
        # A submitted application always outranks a merely DOM-verified answer,
        # whatever the scope, so a proven fact is never displaced by a newer
        # unsubmitted one.
        evidence_rank = {"SUBMISSION": 2, "MANUAL_CONFIRMED": 2, "DOM_VERIFIED": 1}
        candidates.sort(
            key=lambda row: (
                evidence_rank.get(str(row["evidence_level"] or "").upper(), 0),
                ranks[(str(row["scope_type"]), str(row["scope_value"]))],
                str(row["updated_at"]),
            ),
            reverse=True,
        )
        for row in candidates:
            if not self._current_answer(row, reuse_context):
                continue
            answer = materialize_canonical_answer(str(row["canonical_answer"]), options)
            if answer is None:
                continue
            self.conn.execute(
                "UPDATE answer_memory SET times_used=times_used+1 WHERE id=?",
                (int(row["id"]),),
            )
            self.conn.commit()
            return answer
        return None

    def reject_answer(
        self,
        *,
        semantic_key: str,
        field_type: str,
        answer: str,
        error: str = "",
    ) -> int:
        """Quarantine the exact stored answer rejected by a live form."""
        family = self._field_family(field_type)
        cursor = self.conn.execute(
            """
            UPDATE answer_memory
            SET status='REJECTED', reusable=0,
                failure_count=failure_count+1, last_error=?, updated_at=?
            WHERE semantic_key=? AND field_family=?
              AND lower(trim(raw_answer))=lower(trim(?))
            """,
            (str(error or "")[:500], utc_now(), semantic_key, family, answer),
        )
        self.conn.commit()
        return int(cursor.rowcount or 0)

    def get_skill(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM skills WHERE skill_key=?", (key,)).fetchone()

    def set_skill(self, key: str, display_name: str, years: float) -> None:
        self.conn.execute(
            """
            INSERT INTO skills(skill_key, display_name, years, updated_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(skill_key) DO UPDATE SET
                display_name=excluded.display_name,
                years=excluded.years,
                updated_at=excluded.updated_at
            """,
            (key, display_name, years, utc_now()),
        )
        self.conn.commit()

    def record_submission(
        self,
        job_id: str,
        status: str,
        message: str = "",
        confirmation: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO submissions(
                job_id, status, message, confirmation, metadata_json, created_at
            ) VALUES(?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                status,
                message,
                confirmation,
                json.dumps(metadata or {}, ensure_ascii=False),
                utc_now(),
            ),
        )
        self.conn.commit()

    def record_field(
        self,
        job_id: str,
        site: str,
        page_url: str,
        label: str,
        field_type: str,
        value: str,
        status: str,
        error: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO field_events(
                job_id, site, page_url, label, field_type,
                value, status, error, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                site,
                page_url,
                label,
                field_type,
                value,
                status,
                error or None,
                utc_now(),
            ),
        )
        self.conn.commit()
