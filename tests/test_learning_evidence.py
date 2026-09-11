"""Keep answer origin separate from the Ashby form's acceptance evidence.

The live Air Apps form (2026-09-11) asks willingness to work at its location
with Yes/No buttons. A committed Yes and a successful submission prove only
delivery. Neither may turn a model inference into a user/profile statement.
"""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

from app.external.local_engine.answer_engine import AnswerEngine
from app.external.local_engine.database import Database
from app.external.local_engine.learning_evidence import answer_provenance
from app.external.local_engine.models import JobContext
from app.external.local_engine.profile import ProfileStore

QUESTION = "Are you willing to work from the required location?"


def test_submission_preserves_ai_origin_and_grounding(tmp_path):
    db = Database(tmp_path / "memory.db")
    try:
        # Use the public learning boundary without profile seeding side effects.
        engine = AnswerEngine.__new__(AnswerEngine)
        engine.db = db
        engine.profile = ProfileStore(
            config=SimpleNamespace(), data={"preferences": {"relocate": True}},
            secrets={"password": "must-not-be-copied"},
        )
        job = JobContext("air-apps", company="Air Apps", location="Lisbon, Portugal")
        for proof in ("DOM_VERIFIED", "SUBMISSION"):
            assert engine.remember_verified_answer(
                label=QUESTION, field_type="radio", options=["Yes", "No"],
                answer="Yes", context_text=QUESTION, job=job,
                source="ai:fast:below_gate", canonical_intent="RELOCATION",
                confidence=0.6, evidence_level=proof,
                grounding_keys=["preferences.relocate"],
            )
            row = db.conn.execute("SELECT * FROM answer_memory").fetchone()
            provenance = json.loads(row["provenance_json"])
            assert row["evidence_level"] == proof
            assert provenance["basis"] == "AI_INFERENCE"
            assert provenance["country"] == "portugal"
            assert provenance["job_id"] == job.job_id
            assert provenance["grounding_keys"] == ["preferences.relocate"]
            assert "must-not-be-copied" not in row["provenance_json"]
    finally:
        db.close()


def test_revision_changes_with_profile_but_unknown_origin_stays_unknown():
    args = dict(source="LOCAL_MEMORY_OR_PROFILE", grounding_keys=[],
                job_id="air-apps", company="Air Apps", country="portugal")
    before = answer_provenance(profile={"relocate": True}, **args)
    after = answer_provenance(profile={"relocate": False}, **args)
    assert before["profile_revision"] != after["profile_revision"]
    assert before["basis"] == after["basis"] == "UNKNOWN"


def test_v4_upgrade_preserves_rows_without_inventing_provenance(tmp_path):
    path = tmp_path / "old.db"
    db = Database(path)
    db.save_answer(
        semantic_key="relocation", normalized_question=QUESTION.lower(),
        raw_question=QUESTION, field_type="radio", options=["Yes", "No"],
        answer="Yes", status="VERIFIED", evidence_level="SUBMISSION",
    )
    db.close()
    # Recreate the previous schema's absence of provenance, on this temp DB.
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE answer_memory DROP COLUMN provenance_json")
        conn.execute("UPDATE schema_meta SET value='4' WHERE key='version'")
    for _ in range(2):
        db = Database(path)
        try:
            row = db.conn.execute("SELECT * FROM answer_memory").fetchone()
            assert row["raw_answer"] == "Yes"
            assert row["status"] == "VERIFIED"
            assert row["provenance_json"] == "{}"
            assert db.conn.execute("SELECT count(*) FROM answer_memory").fetchone()[0] == 1
        finally:
            db.close()
