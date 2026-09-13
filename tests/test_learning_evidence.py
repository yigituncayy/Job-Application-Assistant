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
from app.external.local_engine.learning_evidence import evaluate_reuse, POLICY_VERSIONS
from app.external.local_engine.models import JobContext
from app.external.local_engine.profile import ProfileStore

QUESTION = "Are you willing to work from the required location?"


def provenance(profile, keys=None, source="POLICY", intent="RELOCATION"):
    return answer_provenance(source=source, grounding_keys=keys or [], profile=profile,
                             job_id="air-apps", company="Air Apps", country="portugal", intent=intent)


def test_only_relevant_profile_and_policy_changes_invalidate():
    original = {"preferences": {"relocate": False}, "personal": {"name": "A"}}
    record = provenance(original, ["preferences.relocate"])
    changed = {"preferences": {"relocate": False}, "personal": {"name": "B"}}
    assert evaluate_reuse(record, profile=changed, country="portugal").reusable
    changed["preferences"]["relocate"] = True
    assert evaluate_reuse(record, profile=changed, country="portugal").reason == "profile_dependency_changed"
    versions = {**POLICY_VERSIONS, "compensation": 2}
    assert evaluate_reuse(record, profile=original, country="portugal", versions=versions).reusable
    versions["preferences"] = 2
    assert evaluate_reuse(record, profile=original, country="portugal", versions=versions).reason == "policy_version_changed"


def test_missing_false_zero_and_unresolved_grounding_are_distinct():
    record = provenance({"facts": {"count": False}}, ["facts.count"])
    for current in ({"facts": {}}, {"facts": {"count": 0}}, {"facts": {"count": ""}}):
        assert not evaluate_reuse(record, profile=current).reusable
    profile = {"facts": {"count": 0}, "preferences": {"relocate": True}}
    record = provenance(profile, ["facts.count", "missing.path"])
    assert not record["dependency_digests"]  # partial evidence uses full revision
    assert not evaluate_reuse(record, profile={**profile, "new": True}).reusable


def test_legal_scope_and_legacy_records_do_not_gain_authority():
    record = provenance({}, intent="WORK_AUTHORIZATION")
    for country in ("", "unknown", "germany"):
        assert not evaluate_reuse(record, profile={}, country=country).reusable
    assert not evaluate_reuse({}, profile={}).reusable


def test_no_secret_value_affects_provenance_digest():
    a = provenance({"facts": {"n": 1}, "secrets": {"password": "a"}})
    b = provenance({"facts": {"n": 1}, "secrets": {"password": "b"}})
    assert a["profile_revision"] == b["profile_revision"]


def test_lookup_skips_stale_higher_rank_and_updates_no_stale_usage(tmp_path):
    db = Database(tmp_path / "answers.db")
    try:
        for scope, answer, profile in (("JOB", "No", {"relocate": False}), ("GLOBAL", "Yes", {"relocate": True})):
            db.save_answer(semantic_key="relocation", normalized_question=QUESTION,
                           raw_question=QUESTION, field_type="radio", options=["Yes", "No"],
                           answer=answer, scope_type=scope, scope_value="air-apps" if scope == "JOB" else "*",
                           status="VERIFIED", evidence_level="SUBMISSION", provenance=provenance(profile))
        assert db.find_answer(semantic_key="relocation", field_type="radio", options=["Yes", "No"],
                              scopes=[("JOB", "air-apps"), ("GLOBAL", "*")],
                              reuse_context={"profile": {"relocate": True}, "country": "portugal"}) == "Yes"
        assert db.conn.execute("SELECT times_used FROM answer_memory WHERE scope_type='JOB'").fetchone()[0] == 0
    finally:
        db.close()


def test_overrides_use_the_same_validity_gate(tmp_path):
    from app.external.local_engine.ai.memory import AIRepairMemory
    from app.external.local_engine.ai.types import RuleStatus
    db = AIRepairMemory(tmp_path / "ai.db")
    try:
        for answer, profile, score in (("No", {"relocate": False}, 1), ("Yes", {"relocate": True}, 0.8)):
            key = db.propose_override(canonical_question_key="relocation", proposed_answer=answer,
                                      confidence=score, provenance=provenance(profile, source="USER_STATEMENT"))
            db.set_override_status(key, RuleStatus.VERIFIED)
        row = db.find_verified_override(canonical_question_key="relocation",
                                       reuse_context={"profile": {"relocate": True}, "country": "portugal"})
        assert row["proposed_answer"] == "Yes"
        assert db.find_verified_override(canonical_question_key="relocation") is None
    finally:
        db.close()


def test_override_promotion_requires_current_provenance_and_same_incident(tmp_path):
    from app.external.local_engine.ai.memory import AIRepairMemory
    db = AIRepairMemory(tmp_path / "ai.db")
    context = {"profile": {"relocate": True}, "country": "portugal"}
    scope = dict(source_incident_id="incident-1", host="careers.example.com", ats="generic")
    try:
        key = db.propose_override(
            canonical_question_key="relocation", proposed_answer="Yes",
            source_incident_id=scope["source_incident_id"], host_scope=scope["host"],
            ats_scope=scope["ats"], provenance=provenance(context["profile"], source="USER_STATEMENT"),
        )
        assert not db.verify_override(key, **scope)
        assert not db.verify_override(key, **(scope | {"source_incident_id": "another"}), reuse_context=context)
        assert not db.verify_override(key, **(scope | {"host": "another.example.com"}), reuse_context=context)
        assert not db.verify_override(key, **scope, reuse_context=context | {"profile": {"relocate": False}})
        assert db.verify_override(key, **scope, reuse_context=context)
        assert db.find_verified_override(canonical_question_key="relocation", host=scope["host"],
                                        ats=scope["ats"], reuse_context=context) is not None
        unknown = db.propose_override(canonical_question_key="relocation", proposed_answer="Yes",
                                     source_incident_id="incident-1", host_scope=scope["host"], ats_scope=scope["ats"])
        assert not db.verify_override(unknown, **scope, reuse_context=context)
        assert db.conn.execute("SELECT status FROM answer_overrides WHERE override_id=?", (unknown,)).fetchone()[0] == "PENDING"
    finally:
        db.close()


def test_external_job_host_is_derived_from_ats_url():
    job = JobContext("job", external_url="https://CAREERS.example.com:443/apply?id=1",
                     linkedin_url="https://www.linkedin.com/jobs/view/1")
    assert job.host == "careers.example.com"
    job.external_url = ""
    assert job.host == ""
    job.external_url = "https://[invalid"
    assert job.host == ""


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
