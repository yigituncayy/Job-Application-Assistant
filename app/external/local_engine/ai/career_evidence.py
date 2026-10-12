"""Question-first retrieval of local career facts; no model or network calls.

Select before generic context truncation. Keep each project's attribution,
facts and claim limits together so a short packet cannot turn a lab into a
production deployment or borrow another employer's achievement.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any


def _words(value: Any) -> str:
    text = str(value or "").casefold().replace("ı", "i")
    text = unicodedata.normalize("NFKD", text)
    return " ".join(re.findall(r"[a-z0-9]+", "".join(
        c for c in text if not unicodedata.combining(c)
    )))


def question_scope(question: str) -> dict[str, Any]:
    """Context restrictions precede topical similarity and advert relevance."""
    q = _words(question)
    outside = bool(re.search(r"\b(outside (?:of )?(?:your |my |the )?(?:job|work|employment)|non work|side projects?|personal projects?|spare time|hobby|is dis\w*|kisisel|bos zaman|hobi|nebenprojekt\w*|ausserhalb.*(?:arbeit|beruf))\b", q))
    academic = bool(re.search(r"\b(university|academic|school|thesis|graduation|universite\w*|akademik|okul\w*|bitirme|hochschule|studium)\b", q))
    professional = bool(re.search(r"\b(professional (?:experience|projects?|work)|work experience|at work|in your job|internship\w*|staj\w*|is hayat\w*|profesyonel)\b", q))
    employers = [name for name in ("northwind", "contoso", "Fabrikam") if re.search(r"\b" + name + r"\b", q)]
    contexts = (["personal", "academic"] if outside else ["academic"] if academic else ["professional"] if professional or employers else [])
    if outside and re.search(r"\b(personal|kisisel|hobby|hobi|spare time|bos zaman)\b", q):
        contexts = ["personal"]
    return {"contexts": contexts, "employers": employers if not outside else [],
            "prefer_personal": outside, "instruction":
            "Use only this question's career_evidence for project claims. Records are ranked by fit to the question: "
            "build the answer on the first record and name its concrete work and scale. Preserve context, employer and claim_limits. "
            "Never present professional work (including internships) as an outside-work project. "
            "Planning/training is not a delivered project. If no matching evidence exists, say so briefly; do not substitute a different context."}


def _eligible(row: dict[str, Any], scope: dict[str, Any], question: str) -> bool:
    classification = row.get("classification") or {}
    if scope["contexts"] and classification.get("context") not in scope["contexts"]:
        return False
    if scope["employers"] and not any(name in _words(row.get("company")) for name in scope["employers"]):
        return False
    if re.search(r"\b(project\w*|proje\w*|achievement\w*|accomplishment\w*)\b", _words(question)):
        if classification.get("activity") in {"planning", "training", "qualification", "listed_skill", "documentation"}:
            return bool(re.search(r"\b(plan\w*|design\w*|tasar\w*|egitim\w*|training)\b", _words(question)))
    return True


#: A question names the WORK, a record names the TOOL. "Moving workloads from
#: on-premises to the cloud" shares no word with "file server to SharePoint
#: Online migration", so the PostgreSQL-on-VDC record (it says "cloud") won and
#: every model told a provisioning story. Concepts are matched on both sides:
#: the question's words and the record's topics + facts.
_CONCEPTS: dict[str, str] = {
    "migration": r"migrat\w*|moving|move|moved|moves|transition\w*|transfer\w*|lift and shift|"
                 r"cut ?over|re ?platform\w*|consolidat\w*|tasi\w*|gecis\w*|umzug|migracion",
    "cloud": r"cloud(?! init)|saas|iaas|paas|microsoft 365|m365|office 365|sharepoint online|"
             r"onedrive|azure|aws|gcp|google drive|vdc|bulut",
    "on_premises": r"on ?prem\w*|file servers?|datacenters?|data centers?|physical servers?|"
                   r"local servers?|server room|veri merkezi",
    "automation": r"automat\w*|script\w*|infrastructure as code|iac|terraform|ansible|"
                  r"powershell|bash|cloud init|otomasyon\w*",
    "incident": r"incident\w*|outage\w*|troubleshoot\w*|root cause|rca|failure\w*|"
                r"broke\w*|down ?time|problem\w*|issue\w*|debug\w*|recover\w*|sorun\w*|kesinti\w*|ariza\w*",
    "monitoring": r"monitor\w*|observability|alert\w*|logging|logs|dashboards?|metrics|izleme",
    "security": r"secur\w*|harden\w*|vulnerab\w*|patch\w*|complian\w*|siem|edr|audit\w*|guvenlik",
    "identity": r"identity|iam|access management|active directory|entra|sso|mfa|permissions?|"
                r"accounts?|onboarding|offboarding|kimlik|yetki",
    "backup": r"backups?|restor\w*|disaster recovery|yedek\w*",
    "network": r"network\w*|firewall\w*|vpn|vlan\w*|routing|switch\w*|dns|dhcp|nat|wan|lan|ag",
    "virtualization": r"virtuali\w*|vmware|proxmox|hyper v|hypervisor\w*|vms?|virtual machines?|sanallastirma",
    "containers": r"docker|containers?|containeri\w*|kubernetes|k8s",
    "change": r"changes?|rollouts?|roll out|deploy\w*|upgrad\w*|maintenance|production",
}
_CONCEPT_RX = {name: re.compile(r"\b(?:" + rx + r")\b") for name, rx in _CONCEPTS.items()}


def _concepts(text: str) -> set[str]:
    words = _words(text)
    return {name for name, rx in _CONCEPT_RX.items() if rx.search(words)}


def _row_text(row: dict[str, Any]) -> str:
    return " ".join([*(t for t in row.get("topics", []) if isinstance(t, str)),
                     *(f for f in row.get("facts", []) if isinstance(f, str))])


def _score(row: dict[str, Any], query: str) -> int:
    padded = f" {_words(query)} "
    # Full phrases, never substrings: AD must not match 'administration'.
    topics = {_words(t) for t in row.get("topics", []) if isinstance(t, str)}
    if row.get("company"):
        topics.add(_words(row["company"]))
    phrases = sum(2 + len(topic.split()) for topic in topics
                  if topic and f" {topic} " in padded)
    return phrases + 3 * len(_concepts(query) & _concepts(_row_text(row)))


def asks_for_career_example(question: str) -> bool:
    """Do not let an advert's technology list turn motivation into a war story."""
    q = _words(question)
    # An explicit experience sub-question still deserves evidence in a compound
    # motivation question. Merely naming a Linux role does not.
    explicit = re.search(
        r"\b(experience|experiences|background|example|examples|project|projects|"
        r"accomplishment|achievement|achievements|deneyim\w*|tecrube\w*|"
        r"ornek\w*|proje\w*|neler yaptin\w*|ne yaptin\w*|"
        r"what (?:have you|did you)|tell us about yourself|kendini tanit\w*|"
        r"erfahrung\w*|beispiel\w*|projet\w*|experiencia\w*)\b", q)
    motivation = re.search(
        r"\b(why|neden|niye|nicin|warum|weshalb|pourquoi|por que|"
        r"motivat\w*|interested|interest in|attract\w*|appeal\w*|"
        r"ilgi\w*|calismak ist\w*|katilmak ist\w*|career goals|"
        r"kariyer hedef\w*|work style|calisma tarzi\w*)\b", q)
    return bool(explicit) or not bool(motivation)


def select_career_evidence(
    knowledge: Any, question: str, job: dict[str, Any] | None = None,
    *, max_chars: int = 2900, max_items: int = 4,
) -> list[dict[str, Any]]:
    """Return complete, sourced records, ranked by question then role.

    The advert breaks ties; it cannot outweigh the actual question. Pending
    facts are never sent as experience. Existing v1 records remain usable
    but are explicitly attributed to legacy notes rather than a new CV audit.
    """
    if not isinstance(knowledge, dict):
        return []
    if not asks_for_career_example(question):
        return []
    scope = question_scope(question)
    rows = [row for row in knowledge.get("evidence", [])
            if isinstance(row, dict)
            and _eligible(row, scope, question)
            and row.get("status", "documented") in {"documented", "user_confirmed"}]
    job = dict(job or {})
    role = " ".join(str(job.get(key) or "") for key in ("title", "description"))
    ranked = sorted(enumerate(rows), key=lambda pair: (
        -_score(pair[1], question),
        -(scope["prefer_personal"] and pair[1].get("classification", {}).get("context") == "personal"),
        -_score(pair[1], role), pair[0],
    ))
    has_question_match = any(_score(row, question) for row in rows)
    # No unrelated first record fallback for availability, salary or a generic
    # question. Broad experience/behavioral prompts may use role-relevant facts.
    if not has_question_match and not re.search(
        r"\b(experience|background|example|project|achievement|challenge|"
        r"tell us about yourself|deneyim\w*|tecrube\w*|ornek\w*|"
        r"proje\w*|zorluk\w*|kendini tanit\w*|erfahrung\w*)\b", _words(question)
    ):
        return []
    result: list[dict[str, Any]] = []
    for _, row in ranked:
        if has_question_match and not _score(row, question):
            continue
        facts = [fact for fact in row.get("facts", []) if isinstance(fact, str) and fact.strip()]
        if not facts:
            continue
        record = {key: row[key] for key in (
            "id", "company", "role", "type", "source", "claim_limits",
        ) if row.get(key)}
        record.setdefault("source", "legacy career_knowledge; not independently reverified")
        classification = row.get("classification") or {}
        if classification:
            record["context"] = classification["context"]
            record["activity"] = classification["activity"]
        record["facts"] = facts
        # Do not slice facts mid-sentence or discard a claim limit to fit.
        if len(json.dumps(result + [record], ensure_ascii=False)) > max_chars:
            continue
        result.append(record)
        if len(result) >= max_items:
            break
    return result
