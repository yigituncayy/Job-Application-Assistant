"""Audit and learning store for the External AI subsystem.

Lives in its own SQLite file (default ``data/ai_repair.db``) so a corrupt or
locked learning DB can never damage ``external_apply.db`` or
``external_local_memory.db`` (spec section 27).

Every AI-created change lands here with enough evidence to audit and reverse
it. No secrets are stored: observations are digested before persistence and
answer values are stored only when they were already going to be typed into a
form field.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from ..utils import stable_hash
from ...sqlite_recovery import (
    assert_sqlite_integrity,
    is_sqlite_corruption,
    open_recovering_sqlite,
    quarantine_sqlite,
)
from .types import (
    IncidentRecord,
    ModelUsage,
    PatchCandidate,
    PatchStatus,
    PreventionKind,
    RootCause,
    RuleStatus,
)
from .... import obs


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _now() -> float:
    return time.time()


SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    host TEXT NOT NULL DEFAULT '',
    ats TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '',
    url_shape TEXT NOT NULL DEFAULT '',
    trigger_reason TEXT NOT NULL DEFAULT '',
    original_error TEXT NOT NULL DEFAULT '',
    structural_fingerprint TEXT NOT NULL DEFAULT '',
    before_fingerprint TEXT NOT NULL DEFAULT '',
    after_fingerprint TEXT NOT NULL DEFAULT '',
    observation_digest TEXT NOT NULL DEFAULT '',
    actions_attempted TEXT NOT NULL DEFAULT '[]',
    models_used TEXT NOT NULL DEFAULT '[]',
    confidence REAL NOT NULL DEFAULT 0,
    screenshot_path TEXT NOT NULL DEFAULT '',
    screenshot_hash TEXT NOT NULL DEFAULT '',
    deterministic_retry_outcome TEXT NOT NULL DEFAULT '',
    recovered INTEGER NOT NULL DEFAULT 0,
    progress_outcome TEXT NOT NULL DEFAULT '',
    root_cause TEXT NOT NULL DEFAULT '',
    prevention_kind TEXT NOT NULL DEFAULT '',
    linked_repair_id TEXT NOT NULL DEFAULT '',
    linked_knowledge_id TEXT NOT NULL DEFAULT '',
    linked_patch_id TEXT NOT NULL DEFAULT '',
    code_version TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS repair_rules (
    repair_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    structural_fingerprint TEXT NOT NULL,
    host_scope TEXT NOT NULL DEFAULT '',
    ats_scope TEXT NOT NULL DEFAULT '',
    stage_scope TEXT NOT NULL DEFAULT '',
    action_plan TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'PENDING',
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    source_incident_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_repair_fp
    ON repair_rules(structural_fingerprint, status);

CREATE TABLE IF NOT EXISTS repair_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    repair_id TEXT NOT NULL,
    incident_id TEXT NOT NULL DEFAULT '',
    progressed INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS knowledge_rules (
    knowledge_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    rule_type TEXT NOT NULL,
    locale TEXT NOT NULL DEFAULT '',
    host_scope TEXT NOT NULL DEFAULT '',
    ats_scope TEXT NOT NULL DEFAULT '',
    canonical_intent TEXT NOT NULL DEFAULT '',
    source_pattern TEXT NOT NULL DEFAULT '',
    normalized_tokens_json TEXT NOT NULL DEFAULT '[]',
    option_map_json TEXT NOT NULL DEFAULT '{}',
    entity_slot TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    evidence_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    source_incident_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_knowledge_lookup
    ON knowledge_rules(rule_type, status);

CREATE TABLE IF NOT EXISTS answer_overrides (
    override_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    canonical_question_key TEXT NOT NULL,
    host_scope TEXT NOT NULL DEFAULT '',
    ats_scope TEXT NOT NULL DEFAULT '',
    field_kind TEXT NOT NULL DEFAULT '',
    options_signature TEXT NOT NULL DEFAULT '',
    previous_answer TEXT NOT NULL DEFAULT '',
    proposed_answer TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    confidence REAL NOT NULL DEFAULT 0,
    source_incident_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_override_key
    ON answer_overrides(canonical_question_key, status);

CREATE TABLE IF NOT EXISTS patch_candidates (
    patch_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    root_cause TEXT NOT NULL DEFAULT '',
    risk_tier TEXT NOT NULL DEFAULT 'HIGH',
    incident_ids TEXT NOT NULL DEFAULT '[]',
    structural_fingerprints TEXT NOT NULL DEFAULT '[]',
    target_paths TEXT NOT NULL DEFAULT '[]',
    unified_diff TEXT NOT NULL DEFAULT '',
    reproduction_test_path TEXT NOT NULL DEFAULT '',
    reproduction_test_source TEXT NOT NULL DEFAULT '',
    expected_invariant TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'CANDIDATE',
    gate_summary TEXT NOT NULL DEFAULT '',
    blocked_by TEXT NOT NULL DEFAULT '',
    backup_dir TEXT NOT NULL DEFAULT '',
    original_hashes TEXT NOT NULL DEFAULT '{}',
    patched_hashes TEXT NOT NULL DEFAULT '{}',
    promoted_at REAL NOT NULL DEFAULT 0,
    rolled_back_at REAL NOT NULL DEFAULT 0,
    host_scope TEXT NOT NULL DEFAULT '',
    ats_scope TEXT NOT NULL DEFAULT '',
    stage_scope TEXT NOT NULL DEFAULT '',
    code_version TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    actual_behavior TEXT NOT NULL DEFAULT '',
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    health_status TEXT NOT NULL DEFAULT 'UNPROVEN',
    post_patch_success INTEGER NOT NULL DEFAULT 0,
    post_patch_failure INTEGER NOT NULL DEFAULT 0,
    promoted_code_version TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS patch_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    patch_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    gate_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_patch_runs ON patch_runs(patch_id);

CREATE TABLE IF NOT EXISTS model_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    incident_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    route TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    retries INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS field_feedback (
    feedback_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    job_id TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    ats TEXT NOT NULL DEFAULT '',
    canonical_question_key TEXT NOT NULL DEFAULT '',
    canonical_intent TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    field_kind TEXT NOT NULL DEFAULT '',
    options_signature TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    answer_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    previous_answer TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    reusable INTEGER NOT NULL DEFAULT 0,
    evidence_level TEXT NOT NULL DEFAULT 'UNVERIFIED'
);
CREATE INDEX IF NOT EXISTS idx_field_feedback_lookup
    ON field_feedback(canonical_question_key, status, host, ats, created_at);
"""


class AIRepairMemory:
    """DAO over ``data/ai_repair.db``."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn, _ = open_recovering_sqlite(
            self.path, timeout=30, label="ai_repair.db"
        )
        self._configure_and_init()

    def _configure_and_init(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        self._migrate_schema()
        self.conn.commit()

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
                self.path, timeout=30, label="ai_repair.db"
            )
            self._configure_and_init()
            print("[DB-RECOVERY] ai_repair.db temiz şemayla yeniden açıldı.")
            return False


    def _migrate_schema(self) -> None:
        """Idempotent additive migrations for older ai_repair.db files."""
        migrations = {
            "incidents": {"code_version": "TEXT NOT NULL DEFAULT ''"},
            "answer_overrides": {"provenance_json": "TEXT NOT NULL DEFAULT '{}'"},
            "patch_candidates": {
                "host_scope": "TEXT NOT NULL DEFAULT ''",
                "ats_scope": "TEXT NOT NULL DEFAULT ''",
                "stage_scope": "TEXT NOT NULL DEFAULT ''",
                "code_version": "TEXT NOT NULL DEFAULT ''",
                "evidence_json": "TEXT NOT NULL DEFAULT '[]'",
                "actual_behavior": "TEXT NOT NULL DEFAULT ''",
                "occurrence_count": "INTEGER NOT NULL DEFAULT 1",
                "health_status": "TEXT NOT NULL DEFAULT 'UNPROVEN'",
                "post_patch_success": "INTEGER NOT NULL DEFAULT 0",
                "post_patch_failure": "INTEGER NOT NULL DEFAULT 0",
                "promoted_code_version": "TEXT NOT NULL DEFAULT ''",
            },
            "field_feedback": {
                "evidence_level": "TEXT NOT NULL DEFAULT 'LEGACY'",
            },
        }
        for table, columns in migrations.items():
            existing = {str(row[1]) for row in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, ddl in columns.items():
                if name not in existing:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

        marker = self.conn.execute(
            "SELECT value FROM ai_schema_meta WHERE key='v93_proof_migration'"
        ).fetchone()
        if marker is None:
            # Earlier releases promoted a phrase->intent rule after one local
            # DOM write.  Preserve the rows for audit but stop reading them as
            # truth until a V93 submission supplies authoritative evidence.
            self.conn.execute(
                """
                UPDATE knowledge_rules
                SET status='PENDING', updated_at=?
                WHERE status='VERIFIED' AND evidence_count<2
                """,
                (_now(),),
            )
            self.conn.execute(
                """
                UPDATE field_feedback
                SET reusable=0, evidence_level='LEGACY'
                WHERE status='ACCEPTED'
                  AND upper(coalesce(evidence_level, 'LEGACY'))!='SUBMISSION'
                """
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO ai_schema_meta(key, value) VALUES('v93_proof_migration', ?)",
                (str(_now()),),
            )

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "close")

    # -- fingerprints -----------------------------------------------------

    @staticmethod
    def structural_fingerprint(
        *,
        host: str,
        ats: str,
        stage: str,
        url_shape: str,
        error_signature: str,
        field_signature: str = "",
    ) -> str:
        """Structure-only fingerprint.

        The volatile job id is deliberately not an input, so the same failure
        on a different posting dedupes to one incident (spec check 24).
        """
        return stable_hash(
            host, ats, stage, url_shape, error_signature, field_signature
        )

    # -- incidents --------------------------------------------------------

    def create_incident(self, record: IncidentRecord) -> str:
        record.incident_id = record.incident_id or _new_id("inc")
        self.conn.execute(
            """
            INSERT INTO incidents (
                incident_id, created_at, host, ats, stage, url_shape,
                trigger_reason, original_error, structural_fingerprint,
                before_fingerprint, observation_digest, deterministic_retry_outcome, code_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                record.incident_id,
                record.created_at or _now(),
                record.host,
                record.ats,
                record.stage,
                record.url_shape,
                record.trigger_reason,
                record.original_error[:2000],
                record.structural_fingerprint,
                json.dumps(record.before_fingerprint.as_tuple()),
                record.observation_digest,
                record.deterministic_retry_outcome,
                record.code_version,
            ),
        )
        self.conn.commit()
        return record.incident_id

    def finalize_incident(self, record: IncidentRecord) -> None:
        self.conn.execute(
            """
            UPDATE incidents SET
                after_fingerprint=?, actions_attempted=?, models_used=?,
                confidence=?, screenshot_path=?, screenshot_hash=?,
                recovered=?, progress_outcome=?, root_cause=?,
                prevention_kind=?, linked_repair_id=?, linked_knowledge_id=?,
                linked_patch_id=?
            WHERE incident_id=?
            """,
            (
                json.dumps(record.after_fingerprint.as_tuple()),
                json.dumps(record.actions_attempted),
                json.dumps(record.models_used),
                float(record.confidence),
                record.screenshot_path,
                record.screenshot_hash,
                1 if record.recovered else 0,
                record.progress_outcome,
                record.root_cause.value if record.root_cause else "",
                record.prevention_kind.value if record.prevention_kind else "",
                record.linked_repair_id,
                record.linked_knowledge_id,
                record.linked_patch_id,
                record.incident_id,
            ),
        )
        self.conn.commit()

    def get_incident(self, incident_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM incidents WHERE incident_id=?", (incident_id,)
        ).fetchone()

    # -- repair rules -----------------------------------------------------

    def find_repair(
        self, structural_fingerprint: str, *, host: str = "", ats: str = ""
    ) -> sqlite3.Row | None:
        """Look up a VERIFIED repair for replay. This is the zero-token path."""
        return self.conn.execute(
            """
            SELECT * FROM repair_rules
            WHERE structural_fingerprint=? AND status=?
              AND (host_scope='' OR host_scope=?)
              AND (ats_scope='' OR ats_scope=?)
            ORDER BY success_count DESC, updated_at DESC
            LIMIT 1
            """,
            (structural_fingerprint, RuleStatus.VERIFIED.value, host, ats),
        ).fetchone()

    def upsert_repair(
        self,
        *,
        structural_fingerprint: str,
        action_plan: list[dict[str, Any]],
        host_scope: str = "",
        ats_scope: str = "",
        stage_scope: str = "",
        status: RuleStatus = RuleStatus.PENDING,
        source_incident_id: str = "",
    ) -> str:
        existing = self.conn.execute(
            """
            SELECT repair_id FROM repair_rules
            WHERE structural_fingerprint=? AND host_scope=? AND ats_scope=?
            """,
            (structural_fingerprint, host_scope, ats_scope),
        ).fetchone()
        now = _now()
        if existing:
            repair_id = str(existing["repair_id"])
            self.conn.execute(
                """
                UPDATE repair_rules
                SET action_plan=?, status=?, updated_at=?
                WHERE repair_id=?
                """,
                (json.dumps(action_plan), status.value, now, repair_id),
            )
        else:
            repair_id = _new_id("rep")
            self.conn.execute(
                """
                INSERT INTO repair_rules (
                    repair_id, created_at, updated_at, structural_fingerprint,
                    host_scope, ats_scope, stage_scope, action_plan, status,
                    source_incident_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    repair_id,
                    now,
                    now,
                    structural_fingerprint,
                    host_scope,
                    ats_scope,
                    stage_scope,
                    json.dumps(action_plan),
                    status.value,
                    source_incident_id,
                ),
            )
        self.conn.commit()
        return repair_id

    def record_repair_run(
        self,
        repair_id: str,
        *,
        progressed: bool,
        incident_id: str = "",
        detail: str = "",
        disable_after_failures: int = 3,
    ) -> None:
        """Record a replay outcome and auto-disable a rule that stops working."""
        self.conn.execute(
            """
            INSERT INTO repair_runs (created_at, repair_id, incident_id, progressed, detail)
            VALUES (?,?,?,?,?)
            """,
            (_now(), repair_id, incident_id, 1 if progressed else 0, detail[:500]),
        )
        column = "success_count" if progressed else "failure_count"
        self.conn.execute(
            f"UPDATE repair_rules SET {column}={column}+1, updated_at=? WHERE repair_id=?",
            (_now(), repair_id),
        )
        if not progressed:
            row = self.conn.execute(
                "SELECT failure_count FROM repair_rules WHERE repair_id=?",
                (repair_id,),
            ).fetchone()
            if row and int(row["failure_count"]) >= disable_after_failures:
                self.conn.execute(
                    "UPDATE repair_rules SET status=?, updated_at=? WHERE repair_id=?",
                    (RuleStatus.DISABLED.value, _now(), repair_id),
                )
        self.conn.commit()

    # -- knowledge rules --------------------------------------------------

    def add_knowledge_rule(
        self,
        *,
        rule_type: str,
        canonical_intent: str,
        source_pattern: str,
        normalized_tokens: list[str],
        locale: str = "",
        host_scope: str = "",
        ats_scope: str = "",
        option_map: dict[str, str] | None = None,
        entity_slot: str = "",
        confidence: float = 0.0,
        status: RuleStatus = RuleStatus.PENDING,
        source_incident_id: str = "",
    ) -> str:
        knowledge_id = _new_id("kn")
        now = _now()
        self.conn.execute(
            """
            INSERT INTO knowledge_rules (
                knowledge_id, created_at, updated_at, rule_type, locale,
                host_scope, ats_scope, canonical_intent, source_pattern,
                normalized_tokens_json, option_map_json, entity_slot,
                confidence, status, source_incident_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                knowledge_id,
                now,
                now,
                rule_type,
                locale,
                host_scope,
                ats_scope,
                canonical_intent,
                source_pattern,
                json.dumps(normalized_tokens, ensure_ascii=False),
                json.dumps(option_map or {}, ensure_ascii=False),
                entity_slot,
                float(confidence),
                status.value,
                source_incident_id,
            ),
        )
        self.conn.commit()
        return knowledge_id

    def list_knowledge_rules(
        self, rule_type: str, *, status: RuleStatus = RuleStatus.VERIFIED
    ) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM knowledge_rules
                WHERE rule_type=? AND status=?
                ORDER BY confidence DESC, evidence_count DESC
                """,
                (rule_type, status.value),
            )
        )

    def promote_knowledge_rule(self, knowledge_id: str) -> None:
        self.conn.execute(
            """
            UPDATE knowledge_rules
            SET status=?, evidence_count=evidence_count+1, updated_at=?
            WHERE knowledge_id=?
            """,
            (RuleStatus.VERIFIED.value, _now(), knowledge_id),
        )
        self.conn.commit()

    def record_knowledge_failure(
        self, knowledge_id: str, *, disable_after: int = 3
    ) -> None:
        self.conn.execute(
            """
            UPDATE knowledge_rules
            SET failure_count=failure_count+1, updated_at=?
            WHERE knowledge_id=?
            """,
            (_now(), knowledge_id),
        )
        row = self.conn.execute(
            "SELECT failure_count FROM knowledge_rules WHERE knowledge_id=?",
            (knowledge_id,),
        ).fetchone()
        if row and int(row["failure_count"]) >= disable_after:
            self.conn.execute(
                "UPDATE knowledge_rules SET status=?, updated_at=? WHERE knowledge_id=?",
                (RuleStatus.DISABLED.value, _now(), knowledge_id),
            )
        self.conn.commit()

    # -- answer overrides -------------------------------------------------

    def propose_override(
        self,
        *,
        canonical_question_key: str,
        proposed_answer: str,
        previous_answer: str = "",
        host_scope: str = "",
        ats_scope: str = "",
        field_kind: str = "",
        options_signature: str = "",
        confidence: float = 0.0,
        source_incident_id: str = "",
        provenance: dict[str, Any] | None = None,
    ) -> str:
        override_id = _new_id("ovr")
        now = _now()
        self.conn.execute(
            """
            INSERT INTO answer_overrides (
                override_id, created_at, updated_at, canonical_question_key,
                host_scope, ats_scope, field_kind, options_signature,
                previous_answer, proposed_answer, status, confidence,
                source_incident_id, provenance_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                override_id,
                now,
                now,
                canonical_question_key,
                host_scope,
                ats_scope,
                field_kind,
                options_signature,
                previous_answer,
                proposed_answer,
                RuleStatus.PENDING.value,
                float(confidence),
                source_incident_id,
                json.dumps(provenance or {}, ensure_ascii=False),
            ),
        )
        self.conn.commit()
        return override_id

    def set_override_status(self, override_id: str, status: RuleStatus) -> None:
        self.conn.execute(
            "UPDATE answer_overrides SET status=?, updated_at=? WHERE override_id=?",
            (status.value, _now(), override_id),
        )
        self.conn.commit()

    def verify_override(
        self, override_id: str, *, source_incident_id: str, host: str, ats: str,
        reuse_context: dict[str, Any] | None = None,
    ) -> bool:
        """Promote only the current incident's pending, attributable answer.

        Context comes from the application, never from the model's candidate.
        Unknown provenance remains pending for review rather than being labelled
        verified and then silently rejected when read.
        """
        row = self.conn.execute(
            "SELECT * FROM answer_overrides WHERE override_id=? AND status=? "
            "AND source_incident_id=? AND host_scope=? AND ats_scope=?",
            (override_id, RuleStatus.PENDING.value, source_incident_id, host, ats),
        ).fetchone()
        from ..database import Database
        if not source_incident_id or row is None or not Database._current_answer(row, reuse_context):
            return False
        updated = self.conn.execute(
            "UPDATE answer_overrides SET status=?, updated_at=? "
            "WHERE override_id=? AND status=? AND provenance_json=?",
            (RuleStatus.VERIFIED.value, _now(), override_id,
             RuleStatus.PENDING.value, row["provenance_json"]),
        )
        self.conn.commit()
        return updated.rowcount == 1

    def find_verified_override(
        self,
        *,
        canonical_question_key: str,
        host: str = "",
        ats: str = "",
        options_signature: str = "",
        reuse_context: dict[str, Any] | None = None,
    ) -> sqlite3.Row | None:
        rows = self.conn.execute(
            """
            SELECT * FROM answer_overrides
            WHERE canonical_question_key=? AND status=?
              AND (host_scope='' OR host_scope=?)
              AND (ats_scope='' OR ats_scope=?)
              AND (options_signature='' OR options_signature=?)
            ORDER BY confidence DESC, updated_at DESC
            """,
            (
                canonical_question_key,
                RuleStatus.VERIFIED.value,
                host,
                ats,
                options_signature,
            ),
        ).fetchall()
        from ..database import Database
        return next((row for row in rows if Database._current_answer(row, reuse_context)), None)

    # -- field feedback --------------------------------------------------

    def record_field_feedback(
        self,
        *,
        job_id: str = "",
        host: str = "",
        ats: str = "",
        canonical_question_key: str,
        canonical_intent: str = "",
        label: str = "",
        field_kind: str = "",
        options_signature: str = "",
        source: str = "",
        answer: str = "",
        status: str,
        previous_answer: str = "",
        error: str = "",
        confidence: float = 0.0,
        reusable: bool = False,
        evidence_level: str = "UNVERIFIED",
    ) -> str:
        """Append one observed form outcome to the durable feedback ledger."""
        feedback_id = _new_id("fb")
        evidence_value = str(evidence_level or "UNVERIFIED").upper()
        if (
            str(status or "").upper() == "ACCEPTED"
            and evidence_value not in {"SUBMISSION", "MANUAL_CONFIRMED"}
        ):
            reusable = False
        raw_answer = str(answer or "")[:240] if reusable else ""
        self.conn.execute(
            """
            INSERT INTO field_feedback (
                feedback_id, created_at, job_id, host, ats,
                canonical_question_key, canonical_intent, label, field_kind,
                options_signature, source, answer, answer_hash, status,
                previous_answer, error, confidence, reusable, evidence_level
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                feedback_id, _now(), str(job_id or ""), str(host or ""),
                str(ats or ""), str(canonical_question_key or ""),
                str(canonical_intent or "").upper(), str(label or "")[:300],
                str(field_kind or ""), str(options_signature or ""),
                str(source or "").upper(), raw_answer,
                stable_hash(str(answer or "").casefold().strip()),
                str(status or "").upper(), str(previous_answer or "")[:240],
                str(error or "")[:1000],
                max(0.0, min(1.0, float(confidence or 0.0))),
                1 if reusable else 0,
                evidence_value,
            ),
        )
        self.conn.commit()
        return feedback_id

    def accepted_field_answers(
        self,
        *,
        canonical_question_key: str,
        options_signature: str,
        limit: int = 20,
    ) -> list[sqlite3.Row]:
        """Answers that went out in a SUBMITTED application for this question.

        Only rows the recorder itself marked reusable (choice fields, not
        identity, salary, prose or demographics) and proven by a submission
        or a person's correction; the same option set, any site.
        """
        return list(
            self.conn.execute(
                """
                SELECT answer, host, created_at FROM field_feedback
                WHERE canonical_question_key=? AND options_signature=?
                  AND status='ACCEPTED' AND reusable=1 AND answer<>''
                  AND evidence_level IN ('SUBMISSION','MANUAL_CONFIRMED')
                ORDER BY created_at DESC LIMIT ?
                """,
                (canonical_question_key, options_signature, max(1, min(50, int(limit)))),
            )
        )

    def rejected_field_answers(
        self,
        *,
        canonical_question_key: str,
        host: str = "",
        ats: str = "",
        limit: int = 5,
    ) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM field_feedback
                WHERE canonical_question_key=? AND status='REJECTED'
                  AND (host='' OR host=?) AND (ats='' OR ats=?)
                  AND answer<>''
                ORDER BY created_at DESC LIMIT ?
                """,
                (canonical_question_key, host, ats, max(1, min(20, int(limit)))),
            )
        )

    # -- patches ----------------------------------------------------------

    def save_patch_candidate(self, candidate: PatchCandidate) -> str:
        """Upsert an open candidate by structural scope instead of creating duplicates."""
        candidate.patch_id = candidate.patch_id or _new_id("pat")
        fp = candidate.structural_fingerprints[0] if candidate.structural_fingerprints else ""
        if fp and candidate.code_version:
            promoted_rows = self.conn.execute(
                "SELECT patch_id, structural_fingerprints FROM patch_candidates WHERE status IN (?,?) AND promoted_code_version=?",
                (PatchStatus.PROMOTED.value, "PROMOTED_PENDING_RESTART", candidate.code_version),
            ).fetchall()
            for promoted in promoted_rows:
                try:
                    if fp in json.loads(promoted["structural_fingerprints"] or "[]"):
                        self.record_patch_health(str(promoted["patch_id"]), success=False)
                except Exception:
                    continue
        existing = self.conn.execute(
            """
            SELECT * FROM patch_candidates
            WHERE status=? AND root_cause=? AND ats_scope=? AND code_version=?
            ORDER BY created_at DESC
            """,
            (PatchStatus.CANDIDATE.value, candidate.root_cause.value if candidate.root_cause else "", candidate.ats_scope, candidate.code_version),
        ).fetchall()
        for row in existing:
            try:
                fps = json.loads(row["structural_fingerprints"] or "[]")
            except Exception:
                fps = []
            if fp and fp in fps:
                patch_id = str(row["patch_id"])
                try:
                    incidents = list(dict.fromkeys(json.loads(row["incident_ids"] or "[]") + candidate.incident_ids))
                except Exception:
                    incidents = list(dict.fromkeys(candidate.incident_ids))
                self.conn.execute(
                    "UPDATE patch_candidates SET incident_ids=?, occurrence_count=occurrence_count+1, evidence_json=?, actual_behavior=? WHERE patch_id=?",
                    (json.dumps(incidents), candidate.evidence_json or row["evidence_json"], candidate.actual_behavior or row["actual_behavior"], patch_id),
                )
                self.conn.commit()
                return patch_id
        self.conn.execute(
            """
            INSERT INTO patch_candidates (
                patch_id, created_at, root_cause, risk_tier, incident_ids,
                structural_fingerprints, target_paths, unified_diff,
                reproduction_test_path, reproduction_test_source,
                expected_invariant, model, confidence, status, host_scope,
                ats_scope, stage_scope, code_version, evidence_json,
                actual_behavior, occurrence_count, health_status
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                candidate.patch_id, candidate.created_at,
                candidate.root_cause.value if candidate.root_cause else "", candidate.risk_tier.value,
                json.dumps(candidate.incident_ids), json.dumps(candidate.structural_fingerprints),
                json.dumps(candidate.target_paths), candidate.unified_diff,
                candidate.reproduction_test_path, candidate.reproduction_test_source,
                candidate.expected_invariant, candidate.model, float(candidate.confidence), candidate.status.value,
                candidate.host_scope, candidate.ats_scope, candidate.stage_scope, candidate.code_version,
                candidate.evidence_json, candidate.actual_behavior, int(candidate.occurrence_count), candidate.health_status,
            ),
        )
        self.conn.commit()
        return candidate.patch_id

    def hydrate_patch_candidate(self, row: sqlite3.Row) -> dict[str, Any]:
        """Hydrate compact safe planning evidence from linked incidents."""
        try:
            incident_ids = list(json.loads(row["incident_ids"] or "[]"))
        except Exception:
            incident_ids = []
        evidence: list[str] = []
        incidents: list[dict[str, Any]] = []
        for incident_id in incident_ids[:12]:
            inc = self.get_incident(str(incident_id))
            if inc is None:
                continue
            item = {
                "incident_id": str(inc["incident_id"]), "host": str(inc["host"]),
                "ats": str(inc["ats"]), "stage": str(inc["stage"]),
                "url_shape": str(inc["url_shape"]), "trigger_reason": str(inc["trigger_reason"]),
                "original_error": str(inc["original_error"] or "")[:300],
                "progress_outcome": str(inc["progress_outcome"] or "")[:300],
                "actions_attempted": str(inc["actions_attempted"] or "[]")[:1200],
                "code_version": str(inc["code_version"] or ""),
            }
            incidents.append(item)
            evidence.append(
                f"stage={item['stage']} trigger={item['trigger_reason']} error={item['original_error']} progress={item['progress_outcome']} actions={item['actions_attempted']}"[:900]
            )
        try:
            stored_evidence = json.loads(row["evidence_json"] or "[]")
            if isinstance(stored_evidence, list):
                evidence.extend(str(x)[:900] for x in stored_evidence[:6])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "hydrate_patch_candidate")
        return {
            "patch_id": str(row["patch_id"]), "root_cause": str(row["root_cause"]),
            "incident_ids": incident_ids, "fingerprint": (json.loads(row["structural_fingerprints"] or "[]") or [""])[0],
            "host": str(row["host_scope"] or (incidents[0]["host"] if incidents else "")),
            "ats": str(row["ats_scope"] or (incidents[0]["ats"] if incidents else "")),
            "stage": str(row["stage_scope"] or (incidents[0]["stage"] if incidents else "")),
            "code_version": str(row["code_version"] or (incidents[0]["code_version"] if incidents else "")),
            "expected_invariant": str(row["expected_invariant"] or ""),
            "actual_behavior": str(row["actual_behavior"] or ""),
            "evidence": list(dict.fromkeys(evidence))[:10], "incidents": incidents,
            "occurrences": int(row["occurrence_count"] or 1),
        }

    def set_promoted_code_version(self, patch_id: str, code_version: str) -> None:
        self.conn.execute(
            "UPDATE patch_candidates SET promoted_code_version=?, health_status='UNPROVEN' WHERE patch_id=?",
            (code_version, patch_id),
        )
        self.conn.commit()

    def record_patch_health(self, patch_id: str, *, success: bool) -> None:
        column = "post_patch_success" if success else "post_patch_failure"
        self.conn.execute(f"UPDATE patch_candidates SET {column}={column}+1, health_status=? WHERE patch_id=?", ("HEALTHY" if success else "REGRESSED", patch_id))
        self.conn.commit()

    def record_gate(
        self,
        patch_id: str,
        *,
        phase: str,
        gate_name: str,
        status: str,
        detail: str = "",
        duration_ms: int = 0,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO patch_runs (
                created_at, patch_id, phase, gate_name, status, detail, duration_ms
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (_now(), patch_id, phase, gate_name, status, detail[:2000], duration_ms),
        )
        self.conn.commit()

    def set_patch_status(
        self,
        patch_id: str,
        status: PatchStatus,
        *,
        gate_summary: str = "",
        blocked_by: str = "",
        backup_dir: str = "",
        original_hashes: dict[str, str] | None = None,
        patched_hashes: dict[str, str] | None = None,
    ) -> None:
        promoted = _now() if status is PatchStatus.PROMOTED else 0.0
        rolled_back = _now() if status is PatchStatus.ROLLED_BACK else 0.0
        self.conn.execute(
            """
            UPDATE patch_candidates SET
                status=?, gate_summary=?, blocked_by=?, backup_dir=?,
                original_hashes=COALESCE(NULLIF(?,''), original_hashes),
                patched_hashes=COALESCE(NULLIF(?,''), patched_hashes),
                promoted_at=CASE WHEN ?>0 THEN ? ELSE promoted_at END,
                rolled_back_at=CASE WHEN ?>0 THEN ? ELSE rolled_back_at END
            WHERE patch_id=?
            """,
            (
                status.value,
                gate_summary,
                blocked_by,
                backup_dir,
                json.dumps(original_hashes) if original_hashes else "",
                json.dumps(patched_hashes) if patched_hashes else "",
                promoted,
                promoted,
                rolled_back,
                rolled_back,
                patch_id,
            ),
        )
        self.conn.commit()

    def set_patch_status_text(
        self, patch_id: str, status: str, *, gate_summary: str = "",
        blocked_by: str = "", backup_dir: str = "",
        original_hashes: dict[str, str] | None = None,
        patched_hashes: dict[str, str] | None = None,
    ) -> None:
        promoted = _now() if status in (PatchStatus.PROMOTED.value, "PROMOTED_PENDING_RESTART") else 0.0
        rolled_back = _now() if status == PatchStatus.ROLLED_BACK.value else 0.0
        self.conn.execute(
            """UPDATE patch_candidates SET status=?, gate_summary=?, blocked_by=?, backup_dir=?,
            original_hashes=COALESCE(NULLIF(?,''), original_hashes),
            patched_hashes=COALESCE(NULLIF(?,''), patched_hashes),
            promoted_at=CASE WHEN ?>0 THEN ? ELSE promoted_at END,
            rolled_back_at=CASE WHEN ?>0 THEN ? ELSE rolled_back_at END
            WHERE patch_id=?""",
            (status, gate_summary, blocked_by, backup_dir,
             json.dumps(original_hashes) if original_hashes else "",
             json.dumps(patched_hashes) if patched_hashes else "",
             promoted, promoted, rolled_back, rolled_back, patch_id),
        )
        self.conn.commit()

    def get_patch(self, patch_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM patch_candidates WHERE patch_id=?", (patch_id,)
        ).fetchone()

    def list_patches(self, status: PatchStatus | str | None = None) -> list[sqlite3.Row]:
        if status is None:
            return list(
                self.conn.execute(
                    "SELECT * FROM patch_candidates ORDER BY created_at DESC"
                )
            )
        return list(
            self.conn.execute(
                "SELECT * FROM patch_candidates WHERE status=? ORDER BY created_at DESC",
                ((status.value if isinstance(status, PatchStatus) else str(status)),),
            )
        )

    # -- usage ------------------------------------------------------------

    def record_usage(self, usage: ModelUsage, *, incident_id: str = "") -> None:
        self.conn.execute(
            """
            INSERT INTO model_usage (
                created_at, incident_id, model, route, input_tokens,
                output_tokens, cached_tokens, latency_ms, retries, outcome
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                _now(),
                incident_id,
                usage.model,
                usage.route,
                usage.input_tokens,
                usage.output_tokens,
                usage.cached_tokens,
                usage.latency_ms,
                usage.retries,
                usage.outcome,
            ),
        )
        self.conn.commit()
