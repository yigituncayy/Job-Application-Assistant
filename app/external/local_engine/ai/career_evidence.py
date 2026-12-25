"""Question-first retrieval of local career facts; no model or network calls.

Select before generic context truncation. Keep each project's attribution,
facts and claim limits together so a short packet cannot turn a lab into a
production deployment or borrow another employer's achievement.
"""
from __future__ import annotations

from app import applicant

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
    employers = [item.key for item in applicant.employers() if re.search(r"\b" + re.escape(item.key) + r"\b", q)]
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


# ---------------------------------------------------------------------------
# BEHAVIOURAL QUESTIONS
#
# "Tell us about something you got wrong at work", "a time you had to get
# something done through external people", "when you're juggling a lot at
# once..." matched no TOPIC above, so no record was selected and the model
# wrote a story of its own: an outage the applicant never caused, an SSL
# expiry that never happened, a PIM rollout and certifications the applicant does not
# hold (mined from 813 live questions, 2026-10-18). The question is now read
# for the COMPETENCY it tests and answered from career_knowledge["behavioral"]:
# stories assembled only from documented evidence, plus explicit rules for
# the competencies with no documented example.
# ---------------------------------------------------------------------------

#: Questions phrased as "give me a real example" in any language.
_STORY_CUE = re.compile(
    r"\b(tell (?:me|us) (?:about|of)|describe (?:a|an|one|the) (?:time|situation|case|moment|occasion|project|example|process|problem|issue|incident|instance)|"
    r"give (?:me |us )?(?:an |a |one )?(?:short |brief |concrete |specific |real )?(?:example|instance)|exempel|share (?:an |a |one )?(?:example|experience|situation|story)|"
    r"walk (?:me|us) through|a time (?:when|you|where)|an example of|example of a time|have you ever|"
    r"what did you (?:do|miss|learn|change)|how did you (?:handle|resolve|solve|fix|deal|approach|manage|get)|"
    r"something you (?:built|broke|fixed|got wrong|improved|automated)|"
    r"erzahl\w*|beschreib\w*|schilder\w*|beispiel|vertel\w*|beschrijf\w*|voorbeeld|decri\w*|exemple|"
    r"describe(?! you)|cuent\w*|describa\w*|describir|ejemplo|racconta\w*|descriv\w*|esempio|opowiedz|opisz|przyklad|anlat\w*|ornek\w*|"
    # "Describe your single most impressive accomplishment" had no cue, so the
    # model saw no story and invented one (2026-12-25).
    r"accomplishments?|achievements?|proudest|proud of|describe your (?:\w+ ){0,3}(?:project|problem|challenge|failure|mistake|incident|migration)|"
    r"what (?:is|was|s) (?:the|your) (?:\w+ ){0,3}(?:project|problem|challenge|failure|mistake|incident)|"
    r"berata|kerro|kuvaile|esimerk\w*)\b"
)

_BEHAVIOR_RX: dict[str, str] = {
    "problem_solving": r"(?:difficult|complex|challenging|tough|hardest|tricky|messy) (?:technical )?(?:problem|issue|bug|situation|case)|problem solving|"
                       r"solved|resolv\w*|troubleshoot\w*|root cause|debug\w*|most complex issue|challenge\w*|herausforderung\w*|"
                       r"cause (?:was|wasn t|was not) (?:not )?obvious|didn t work as expected|did not work as expected|"
                       r"uitdaging\w*|schwierig\w*|probleem|probleme|problema|zorluk\w*|sorun\w*",
    "incident_response": r"incident\w*|outage\w*|disruption|downtime|went down|production (?:issue|problem|failure)|under pressure|"
                         r"critical (?:issue|situation|failure)|emergenc\w*|storung\w*|ausfall\w*|storing\w*|kesinti\w*|ariza\w*|crisis",
    "ownership_initiative": r"without (?:being|anyone|somebody) ask\w*|ohne dass dich jemand|nobody (?:clearly )?own\w*|took (?:ownership|responsibility|the initiative)|"
                            r"ownership|initiative|above and beyond|proactiv\w*|eigeninitiative|inisiyatif\w*|went beyond",
    "process_improvement": r"improv\w*|made (?:it )?better|besser gemacht|streamlin\w*|efficien\w*|inefficien\w*|optimi[sz]\w*|"
                           r"verbesser\w*|verbeter\w*|amelior\w*|mejor\w*|iyilestir\w*",
    "automation": r"automat\w*|script\w*|powershell|infrastructure as code|terraform|ansible|otomasyon\w*",
    "external_coordination": r"external (?:people|parties|party|partners?|teams?|vendors?|companies)|suppliers?|vendors?|contractors?|"
                             r"(?:service |internet |cloud )?providers?|third part\w*|government|lieferant\w*|dienstleister\w*|"
                             r"leverancier\w*|fournisseur\w*|proveedor\w*|tedarikci\w*",
    "cross_team_collaboration": r"team ?work|collaborat\w*|cross functional|other teams?|another team|colleagues?|zusammenarbeit|"
                                r"samenwerk\w*|ekip\w*|takim\w*",
    "stakeholder_communication": r"non technical|explain\w* (?:a )?(?:technical|complex)|stakeholders?|business users?|"
                                 r"translat\w* (?:their )?requirements|requirements from|communicat\w* (?:with|to)",
    "customer_service": r"customers?|end users?|user support|support (?:experience|request)|service desk|help ?desk|good service|"
                        r"tickets?|kundenservice|klant\w*|musteri\w*",
    "prioritization_workload": r"priorit\w*|juggl\w*|multiple (?:tasks|things|projects|requests|deadlines|responsibilities)|"
                               r"(?:a )?lot at once|nothing (?:slips|falls)|slip\w*|deadlines?|time management|workload|competing",
    "learning_new_tech": r"learn\w* (?:a )?new|quickly learn\w*|pick(?:ed)? up|unfamiliar|self taught|new technolog\w*|"
                         r"einarbeit\w*|ogren\w*|stay (?:up|current)|keep up",
    "security_mindset": r"secur\w*|harden\w*|least privilege|vulnerab\w*|complian\w*|phishing|guvenlik|sicherheit",
    "cost_efficiency": r"cost\w*|budget\w*|saving\w*|licen[cs]\w*|spend\w*|kosten|maliyet\w*",
    "large_project": r"most (?:complex|impressive|challenging|relevant|significant|interesting) (?:project|thing)|"
                     r"(?:technology|it|infrastructure) project|project you (?:have )?(?:implemented|contributed)|significantly contributed|"
                     r"(?:biggest|largest|key|recent|interesting) projects?|proud\w*|achievement\w*|accomplish\w*|stolz|"
                     r"project you (?:worked|led|are)",
    "mistake_learning": r"mistakes?|got (?:something )?wrong|went wrong|error you made|you missed|fehler|lessons?|learned from|"
                        r"do differently|hata\w*|vergissing|erreur\w*",
    "conflict_tension": r"conflict\w*|disagree\w*|difficult (?:colleague|person|customer|user|stakeholder|manager|client)|"
                        r"push ?back|tension|konflikt\w*|meinungsverschieden\w*|anlasmazlik|catisma\w*",
    "attention_to_detail": r"attention to detail|detail oriented|double check\w*|accuracy|precis\w*|carefully",
    "documentation_knowledge_sharing": r"documentation|document\w* (?:your|the) work|knowledge (?:base|sharing|transfer)|wiki|handover|dokumentation",
    "hardware_datacenter": r"hardware|data ?cent\w*|racks?|firmware|physical servers?|datacenter",
    "ai_usage": r"\bai\b|artificial intelligence|chatgpt|copilot|claude|gemini|llm|generative|vibe coding|yapay zeka",
    "outside_work_project": r"outside (?:of )?(?:your |my |the )?(?:job|work)|side projects?|personal projects?|home ?lab|hobby|spare time|"
                            r"built broken or fixed",
    # Self-assessment and record-type questions (no story cue needed).
    "strengths": r"strengths?|starken|guclu yon\w*|sterke punten|good fit|best fit|great fit|why should we (?:take|hire|choose) you|warum sollen wir",
    "weaknesses": r"weakness\w*|schwache\w*|zayif yon\w*|zwakke|areas? (?:for|of) improvement|development areas?",
    "three_words": r"(?:three|3) words|colleagues .{0,40}describe you|describe yourself in|drei worter|drie woorden|uc kelime",
    "good_service": r"good service|great service|service mean\w*",
    "certifications": r"certif\w*|zertifi\w*|sertifika\w*|certyfikat\w*",
    "leadership_people": r"lead (?:a|the) team|led (?:a|the) team|managed (?:a|the) team|people management|mentor\w*|supervis\w*|fuhrung\w*|"
                         r"guid\w* (?:junior|technicians|colleagues|others)|juniors?|escalation point",
    "migration": r"migrat\w*|moving (?:workloads|services|data)|on premises to (?:the )?cloud|to the cloud|cut ?over|tasi\w*|umzug",
    "failure": r"fail\w*|unsuccessful|did not work|didn t work",
    # Draftit (sv): "Har du drivit krav eller tagit produktbeslut ...?" got an
    # invented Exchange-to-M365 decision with "30 % faster e-mail".
    "requirements_decisions": r"requirements?|product decisions?|technical decisions?|(?:drove|driven|drive|made|make|took|take) (?:a |the )?(?:technical |product |key )?decisions?|"
                              r"evaluat\w* (?:vendors?|tools?|solutions?|options?)|compar\w* (?:vendors?|tools?|solutions?)|chose|choose|selected|krav|produktbeslut|anforderung\w*|entscheidung\w*",
}
_BEHAVIOR_COMPILED = {name: re.compile(r"\b(?:" + rx + r")\b") for name, rx in _BEHAVIOR_RX.items()}
#: Asked about the applicant themselves or a record: answered even without a story cue.
_SELF_KINDS = {"strengths", "weaknesses", "three_words", "good_service", "certifications"}
#: Subject areas, not behaviours: "a project involving security" is a project question.
_TOPIC_KINDS = {"security_mindset", "cost_efficiency", "hardware_datacenter", "automation", "ai_usage", "migration"}


def _story_context(where: Any) -> str:
    """A story told at a school on record is academic, a personal one personal."""
    said = _words(where)
    if "personal project" in said:
        return "personal"
    schools = {_words(row.get("school")) for row in applicant.records("education")} - {""}
    return "academic" if said in schools else ""


def behavioral_competencies(question: str) -> set[str]:
    """The competencies a question tests ({} for a non-behavioural question)."""
    q = _words(question)
    found = {name for name, rx in _BEHAVIOR_COMPILED.items() if rx.search(q)}
    if found & _SELF_KINDS:
        return found
    return found if _STORY_CUE.search(q) else set()


def select_behavioral_evidence(knowledge: Any, question: str, *, max_stories: int = 2) -> list[dict[str, Any]]:
    """Stories, rules and self-assessment for a behavioural question."""
    if not isinstance(knowledge, dict) or not isinstance(knowledge.get("behavioral"), dict):
        return []
    wanted = behavioral_competencies(question)
    if not wanted:
        return []
    layer = knowledge["behavioral"]
    # A question about the applicant themselves ("three words", "good service",
    # "your strengths") gets no war story unless it also asks for an example.
    story_asked = bool(_STORY_CUE.search(_words(question)))
    # Rare competencies decide: "disagree with a colleague" is a conflict
    # question first, a teamwork question second.
    counts: dict[str, int] = {}
    for story in layer.get("stories") or []:
        for name in (story.get("competencies") or []) if isinstance(story, dict) else []:
            counts[name] = counts.get(name, 0) + 1
    scope = question_scope(question)
    out: list[dict[str, Any]] = []
    ranked = []
    for index, story in enumerate(layer.get("stories") or []):
        if not isinstance(story, dict):
            continue
        context = _story_context(story.get("employer")) or "professional"
        if scope["contexts"] and context not in scope["contexts"]:
            continue
        if scope["employers"] and not any(name in _words(story.get("employer")) for name in scope["employers"]):
            continue
        overlap = sum((0.4 if name in _TOPIC_KINDS else 1.0) / counts.get(name, 1)
                      for name in wanted & set(story.get("competencies") or []))
        if overlap and (story_asked or not (wanted & _SELF_KINDS)):
            # The question's own topic words break ties (a security question
            # prefers the security story among equal competency matches).
            topical = len(_concepts(question) & _concepts(" ".join(
                str(story.get(k) or "") for k in ("situation", "action", "result"))))
            ranked.append((-overlap, -topical, index, story, context))
    ranked.sort(key=lambda row: row[:3])
    for _, _, _, story, context in ranked[:max_stories]:
        out.append({
            "type": "behavioral_story", "id": story.get("id"), "employer": story.get("employer"),
            "context": context, "situation": story.get("situation"), "task": story.get("task"),
            "action": story.get("action"), "result": story.get("result"),
            "claim_limits": story.get("claim_limits"),
        })
    gaps = layer.get("gaps") or {}
    rules = [gaps[name] for name in sorted(wanted) if name in gaps]
    assess = layer.get("self_assessment") or {}
    self_facts = {}
    if "strengths" in wanted:
        self_facts["strengths"] = assess.get("strengths")
    if "weaknesses" in wanted:
        self_facts["weaknesses"] = assess.get("weaknesses")
    if "three_words" in wanted:
        self_facts["three_words"] = assess.get("three_words")
    if "good_service" in wanted:
        self_facts["good_service"] = assess.get("good_service")
    if self_facts:
        out.append({"type": "self_assessment", **{k: v for k, v in self_facts.items() if v}})
    if rules or out:
        out.insert(0, {
            "type": "answer_rule",
            "rule": (layer.get("rule") or "")
            + " Use the first story; a second only if the question asks for more than one example. "
            "Tell it as situation, what I did, what happened. Never add events, numbers or outcomes the story does not state. "
            "If the question asks for a specific moment the stories do not contain, describe what I actually do and say plainly that "
            "I have no single recorded incident for it; never invent one.",
            **({"gap_rules": rules} if rules else {}),
        })
    return out


# Capitalised words a question uses that are not products.
_NOT_PRODUCTS = frozenset("""
please describe tell us about your you we our the a an and or of for with in on at to from
what which how why when where who whose have has had do does did are is was were can could
would will should may might must give provide share list explain walk briefly following
example examples experience experiences knowledge level skills tools tool saas paas iaas
it ict yes no i me my mr ms dr if as by be any all some other others etc e g ie
company role position team job work working project projects system systems
""".split())


def unrecorded_products(knowledge: Any, question: str) -> list[str]:
    """Named products/tools in the question that no record mentions.

    One topical match used to silence the "never claim it" rule: "Slack, Jira,
    Confluence, Okta" matched a SharePoint record on a generic concept, and the
    model wrote that the applicant configured Okta SSO at NORTHWIND.
    """
    if not isinstance(knowledge, dict):
        return []
    text = str(question or "")
    names: list[str] = []
    for match in re.finditer(r"(?<![\w.])([A-Z][A-Za-z0-9+#]*(?:[ .-][A-Z0-9][A-Za-z0-9+#]*)*)", text):
        name = match.group(1).strip(" .-")
        start = match.start(1)
        before = text[:start].rstrip()
        # The first word of a sentence is capitalised by grammar alone.
        if (not before or before[-1] in ".?!:\n") and " " not in name and not re.search(r"[A-Z].*[A-Z]|\d", name):
            if not before or before[-1] != ":":
                continue
        if _words(name) in _NOT_PRODUCTS or len(name) < 3:
            continue
        names.append(name)
    if not names:
        return []
    corpus = " " + _words(json.dumps(
        {key: knowledge.get(key) for key in ("evidence", "behavioral")}, ensure_ascii=False,
    )) + " "
    missing: list[str] = []
    for name in names:
        key = _words(name)
        # "VMware ESXi" is recorded as VMware and ESXi apart.
        parts = [part for part in key.split() if len(part) >= 3 and part not in _NOT_PRODUCTS] or [key]
        # A plural is the same product: "AI/LLMs" against the recorded "LLM"
        # wrote "I have not used LLMs in production" (user, 2026-10-19).
        if key and not any(f" {part} " in corpus or (part.endswith("s") and f" {part[:-1]} " in corpus)
                           for part in parts) and name not in missing:
            missing.append(name)
    return missing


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
    # A behavioural question is answered from the story layer first; the
    # topical records below fill whatever budget is left.
    behavioral = select_behavioral_evidence(knowledge, question)
    if behavioral and not asks_for_career_example(question):
        return behavioral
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
    if not has_question_match and behavioral:
        return behavioral
    if not has_question_match and not re.search(
        r"\b(experience|background|example|project|achievement|challenge|"
        r"tell us about yourself|deneyim\w*|tecrube\w*|ornek\w*|"
        r"proje\w*|zorluk\w*|kendini tanit\w*|erfahrung\w*)\b", _words(question)
    ):
        return []
    result: list[dict[str, Any]] = list(behavioral)
    unrecorded = unrecorded_products(knowledge, question)
    if unrecorded and has_question_match:
        result.append({
            "type": "answer_rule",
            "rule": f"No record mentions {', '.join(unrecorded)}. Say plainly that I have not used "
                    f"{'it' if len(unrecorded) == 1 else 'them'} in production; never claim configuring, "
                    "administering or using them. Answer from what the records DO show (the named tools they "
                    "mention, and the closest real experience as transferable).",
        })
        max_items += 1
    if not has_question_match and not behavioral:
        # NO RECORD NAMES WHAT WAS ASKED. "Describe your experience with Slack,
        # Jira, Okta" matched nothing, the closest records were sent anyway and
        # the model wrote "I managed Slack, Jira and configured Okta".
        result.append({
            "type": "answer_rule",
            "rule": "None of these records mentions the product, tool or topic the question names. Say plainly that I "
                    "have not used it in production (or have no recorded example), then give the closest real "
                    "experience from the records below as transferable experience. Never claim the named product.",
        })
        max_items += 1
    if behavioral:
        max_items += len(behavioral)
        max_chars += 2600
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
