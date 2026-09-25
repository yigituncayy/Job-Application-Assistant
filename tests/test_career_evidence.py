"""Pin actual CV projects and the user's Linux question, without a fake ATS."""
import copy
import json
from pathlib import Path

from app.external.local_engine.ai.career_evidence import select_career_evidence
from app.external.local_engine.ai.form_context import field_evidence, prepare_payload
from app.external.local_engine.ai.runtime_payload import compact_form_payload_for_provider

ROOT = Path(__file__).resolve().parents[1]


def applicant():
    raw = json.loads((ROOT / "app/external/profile.json").read_text(encoding="utf-8"))
    # Professional evidence only, not the profile's account/contact values.
    result = {key: raw[key] for key in ("work_experience", "education", "skills_years")}
    result["career_knowledge"] = json.loads(
        (ROOT / "app/external/career_knowledge.json").read_text(encoding="utf-8")
    )
    return result


def packet(question, manifest=None):
    return prepare_payload(
        form_state={}, current_field={"label": question, "kind": "textarea", "intent_hint": "UNKNOWN"},
        applicant=applicant(), job={}, facts={}, host="", ats="", rejected=[], manifest=manifest,
    )[0].payload


def test_user_linux_question_keeps_actual_projects():
    selected = select_career_evidence(applicant()["career_knowledge"], "Linuxla ilgili neler yaptın?")
    ids = {row["id"] for row in selected}
    assert {"northwind_linux_recovery", "contoso_virtualization_automation", "northwind_server_operations"} <= ids
    assert all(row.get("source") and row.get("claim_limits") for row in selected)


def test_education_beyond_old_list_cutoff_is_retrieved_before_compaction():
    p = packet("Tell us about your education at university.")
    first = p["applicant_evidence"]["career_evidence"][0]
    assert first["id"] == "anadolu_education"
    assert "Anadolu" in " ".join(first["facts"])
    assert "No GPA" in first["claim_limits"]


def test_question_beats_unrelated_job_keywords():
    selected = select_career_evidence(
        applicant()["career_knowledge"], "Describe your PostgreSQL work.",
        {"title": "Microsoft 365 SharePoint OneDrive Exchange Azure administrator"},
    )
    assert selected[0]["id"] == "northwind_postgresql_vdc"


def test_compact_packet_preserves_complete_top_project_and_source():
    p = packet("Describe your Linux experience.")
    before = copy.deepcopy(p)
    compact = compact_form_payload_for_provider(p, "compound")
    assert compact["career_evidence"][0] == p["applicant_evidence"]["career_evidence"][0]
    assert len(json.dumps(compact, ensure_ascii=False)) <= 4200
    assert p == before


def test_full_and_delta_keep_same_selected_facts():
    full = packet("Describe your Linux experience.")
    delta = packet("Describe your Linux experience.", {})
    assert full["applicant_evidence"]["career_evidence"] == delta["applicant_evidence"]["career_evidence"]


def test_identity_picker_does_not_receive_professional_stories():
    evidence, _ = field_evidence("PROFILE_EMAIL", "text", applicant(), {}, question="Email")
    assert "career_evidence" not in evidence


def test_unconfirmed_material_is_not_used_as_facts():
    knowledge = copy.deepcopy(applicant()["career_knowledge"])
    knowledge["evidence"][0]["status"] = "pending"
    result = select_career_evidence(knowledge, "Linux Ubuntu GRUB boot recovery")
    assert "northwind_linux_recovery" not in {r["id"] for r in result}


def test_all_dataset_records_are_attributed_and_bounded():
    knowledge = applicant()["career_knowledge"]
    ids = [r["id"] for r in knowledge["evidence"]]
    assert len(ids) == len(set(ids))
    for row in knowledge["evidence"]:
        assert row["facts"] and row["source"] and row["claim_limits"]
        for source in row["source"].split(" + "):
            assert source in knowledge["sources"]
