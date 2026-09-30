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


def test_motivation_does_not_retrieve_linux_repair_from_the_advert():
    knowledge = applicant()["career_knowledge"]
    job = {"title": "Linux systems engineer", "description": "Ubuntu Terraform Proxmox"}
    for question in (
        "Why do you want to work with us?", "Neden bizimle çalışmak istiyorsunuz?",
        "Why are you interested in this Linux role?", "Bu pozisyon neden ilginizi çekiyor?",
        "What attracts you to our company?", "Warum möchten Sie bei uns arbeiten?",
    ):
        assert select_career_evidence(knowledge, question, job) == []
    assert "career_evidence" not in packet("Neden bizimle çalışmak istiyorsunuz?")["applicant_evidence"]


def test_compound_motivation_can_still_request_a_technical_example():
    selected = select_career_evidence(
        applicant()["career_knowledge"],
        "Why join us, and describe your Linux experience with a concrete example?",
    )
    assert selected and selected[0]["id"] == "northwind_linux_recovery"


def test_unrelated_questions_do_not_fall_back_to_first_project():
    for question in ("When can you start?", "What is your preferred work style?"):
        assert select_career_evidence(applicant()["career_knowledge"], question) == []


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


def test_every_record_has_context_activity_and_domains_without_changing_facts():
    knowledge = applicant()["career_knowledge"]
    for row in knowledge["evidence"]:
        c = row["classification"]
        assert c["context"] in knowledge["classification_schema"]["contexts"]
        assert c["activity"] and c["domains"] == row["topics"]
        if row["id"].startswith(("Fabrikam_", "contoso_")):
            assert c["context"] == "professional"


def test_outside_work_question_cannot_select_office_rollout_even_for_network_job():
    job = {"title": "Office rollout Linux network engineer", "description": "NORTHWIND offices switches firewall"}
    for q in ("What is the most impressive project you've worked on outside of your job, past or present?",
              "İş dışında yaptığın en etkileyici proje hangisi?", "Describe a personal project."):
        records = select_career_evidence(applicant()["career_knowledge"], q, job)
        assert records[0]["id"] == "personal_application_automation"
        assert all(r["context"] in {"personal", "academic"} for r in records)


def test_scoped_payloads_do_not_leak_full_work_history():
    q = "Describe a project outside of your job."
    for manifest in (None, {}):
        p = packet(q, manifest)
        a = p["applicant_evidence"]
        assert "work_experience" not in a and "skills_years" not in a
        assert a["career_scope"]["contexts"] == ["personal", "academic"]
        compact = compact_form_payload_for_provider(p, "compound", budget=2400)
        assert compact["career_scope"] == a["career_scope"]
        assert "northwind_office_rollout" not in json.dumps(compact)
    a, _ = field_evidence("UNKNOWN", "textarea", applicant(), {}, question=q)
    assert "work_experience" not in a


def test_missing_scoped_records_do_not_fall_back_to_employment():
    k = copy.deepcopy(applicant()["career_knowledge"])
    k["evidence"] = [r for r in k["evidence"] if r["classification"]["context"] == "professional"]
    assert select_career_evidence(k, "Describe your personal project") == []


def test_academic_and_employer_restrictions_and_planning():
    k = applicant()["career_knowledge"]
    assert all(r["context"] == "academic" for r in select_career_evidence(k, "Describe your university project"))
    records = select_career_evidence(k, "Contoso staj deneyimlerini anlat")
    assert records and all(r["context"] == "professional" and "Contoso" in r["company"] for r in records)
    records = select_career_evidence(k, "Describe your most impressive Azure project")
    assert "northwind_azure_devops_planning" not in {r["id"] for r in records}
    records = select_career_evidence(k, "Describe your Azure DevOps planning project")
    assert "northwind_azure_devops_planning" in {r["id"] for r in records}


def test_batch_leaves_context_restricted_questions_for_isolated_field_fallback():
    from types import SimpleNamespace
    from app.external.local_engine.ai.runtime_answers import FieldAnswerMixin
    # With only scoped fields, batch must return before any model is constructed.
    engine = SimpleNamespace(enabled=True)
    fields = [SimpleNamespace(kind="textarea", label=q) for q in (
        "Describe a project outside your job", "Describe your university project",
        "Describe your Contoso experience")]
    assert FieldAnswerMixin.resolve_form_answers(engine, fields, applicant_context=applicant()) == {}


def test_history_context_keeps_relevant_original_descriptions_and_education():
    from app.external.local_engine.ai.form_context import compact_applicant_context
    raw = applicant()
    work = compact_applicant_context(raw, question="Work experience")
    assert len(work["work_experience"]) == len(raw["work_experience"])
    assert work["work_experience"][0].get("description")
    academic = compact_applicant_context(raw, question="University education")
    assert academic.get("education")
    employer = compact_applicant_context(raw, question="Contoso experience")
    assert len(employer["work_experience"]) == 1
    assert employer["work_experience"][0]["company"] == "Contoso"
