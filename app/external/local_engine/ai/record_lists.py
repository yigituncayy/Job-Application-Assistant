""" "Which <tools> have you used?" answered from the record, without a model.

The names are public product names; only those the applicant's own evidence
file mentions are written. EOS (2026-12-25) asked which networking vendors,
routing protocols and automation technologies had been used: with the free
model limits spent, each box took 75 s and stayed empty.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache

from app import applicant
from ..utils import normalize_text

#: category -> (what the question calls it, product names in answering order)
_CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("firewalls", r"firewalls?(?: (?:vendors?|platforms?|products?|technolog\w+|brands?|solutions?))?",
     ("Fortinet", "Sophos", "Palo Alto", "pfSense", "Check Point", "Cisco ASA", "SonicWall", "WatchGuard")),
    ("network vendors", r"network(?:ing)? (?:\w+ )?(?:vendors?|equipment|hardware|brands?|manufacturers?|devices)|(?:switch|router|wireless)\w* (?:vendors?|brands?)",
     ("Cisco", "Aruba", "Fortinet", "Sophos", "MikroTik", "Juniper", "Ubiquiti", "Meraki", "Palo Alto", "Extreme Networks", "Huawei")),
    ("automation tools", r"(?:automation|scripting|infrastructure.as.code|iac|configuration.management) (?:and \w+ )?(?:technolog\w+|tools?|languages?|platforms?|frameworks?|solutions?)",
     ("Terraform", "Ansible", "PowerShell", "Python", "Bash", "Puppet", "Chef", "SaltStack", "Power Automate")),
    ("monitoring tools", r"(?:monitoring|observability|alerting) (?:and \w+ )?(?:tools?|platforms?|solutions?|systems?|technolog\w+)",
     ("Zabbix", "Grafana", "Prometheus", "Nagios", "PRTG", "ELK", "Elasticsearch", "Kibana", "Splunk", "Datadog", "SolarWinds", "Dynatrace")),
    ("virtualization platforms", r"(?:virtuali[sz]ation|hypervisor)s?(?: (?:platforms?|technolog\w+|tools?|solutions?|products?))?",
     ("VMware", "vSphere", "Hyper-V", "Proxmox", "KVM", "Nutanix", "Citrix", "OpenShift Virtualization")),
    ("cloud platforms", r"(?:public )?cloud (?:platforms?|providers?|vendors?|environments?|services)",
     ("Azure", "AWS", "Google Cloud", "GCP", "Oracle Cloud", "Huawei Cloud")),
    ("backup tools", r"backup (?:and \w+ )?(?:tools?|solutions?|software|products?|technolog\w+|platforms?)",
     ("Veeam", "Commvault", "Acronis", "Veritas", "Rubrik", "Cohesity", "Azure Backup")),
    ("ticketing systems", r"(?:ticketing|itsm|service management) (?:tools?|systems?|platforms?|software)",
     ("Jira", "ServiceNow", "Zendesk", "Freshservice", "GLPI", "BMC Remedy")),
)
#: A list question, not a yes/no, a count, or a request for a story.
_ASKS = re.compile(
    r"(?i)^\W*(?:please )?(?:which|what|list|name)\b.{0,80}\b(?:have you|do you|did you|you(?:'ve| have)|are you)\b"
    r".{0,40}\b(?:worked|work|used|use|using|administered|supported|managed|configured|deployed|experience[d]?|familiar|proficient)\b"
)
_NOT_A_LIST = re.compile(r"(?i)\b(?:how many|how long|years?|describe|explain|example|why|would you|prefer|project|largest|most)\b")


@lru_cache(maxsize=1)
def _record_text() -> str:
    rows = (applicant.knowledge() or {}).get("evidence") or []
    # Facts say what was done; a topic is only a search tag, a claim limit names
    # what was NOT done, and a hobby project's text lists the sites it visits.
    said = []
    for row in rows:
        if not isinstance(row, dict) or (row.get("classification") or {}).get("context") == "personal":
            continue
        said.append(row.get("facts"))
        if row.get("type") == "skills":
            said.append(row.get("topics"))
    return json.dumps(said, ensure_ascii=False)


def recorded(names: tuple[str, ...]) -> list[str]:
    """The names the evidence file really mentions, in the given order."""
    text = _record_text()
    held = [n for n in names if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text)]
    covered = {"vSphere": "VMware", "GCP": "Google Cloud", "Elasticsearch": "ELK", "Kibana": "ELK"}
    return [n for n in held if covered.get(n) not in held]


def _joined(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def list_answer(question: str) -> str:
    """A finished sentence, or "" when this is not such a question or the record is silent."""
    raw = " ".join(str(question or "").split())
    if len(raw) > 160:
        return ""
    label = normalize_text(raw)
    if re.search(r"(?i)^\W*(?:please )?(?:which|what|list)\b.{0,40}\bcertifications?\b.{0,40}\b(?:hold|have|held|possess|obtained|earned)\b", raw):
        return str(applicant.personal("certifications_statement") or "")
    # "Recent Job Title" / "Most recent employer": the newest history row. The
    # model wrote "... Specialist at NORTHWIND" into the title (CareerPlug).
    # "Who is your current or most recent employer?" was no known question and
    # the model named the company being applied to (2026-12-27).
    newest = r"(?:(?:current|present)\s*(?:\(?\s*(?:or|and|/|,)|\()\s*)?(?:most recent|recent|latest|last)(?:\s*(?:or|and|/)\s*(?:current|present))?\)?"
    latest = re.fullmatch(r"(?i)\W*(?:(?:who|what)\s+(?:is|was)\s+)?(?:the\s+)?(?:name\s+of\s+)?(?:(?:your|the)\s+)?" + newest
                          + r"\s+(?:(job\s+title|title|position|role|job)"
                          r"|(employer|company)(?:'s)?(?:\s+name)?)\W*", raw)
    if not latest:
        latest = re.fullmatch(r"(?i)\W*(?:your\s+)?(job\s+title|title|position|role)\s+(?:at|with)\s+(?:your\s+|the\s+)?" + newest
                              + r"\s+(?:employer|company)\W*", raw)
    if latest:
        rows = applicant.profile().get("work_experience") or []
        first = rows[0] if rows and isinstance(rows[0], dict) else {}
        return str(first.get("job_title" if latest.group(1) else "company") or "")
    if not _ASKS.search(raw) or _NOT_A_LIST.search(raw):
        return ""
    if re.search(r"\brouting protocols?\b", label):
        return str(applicant.personal("routing_statement") or "")
    for _name, words, products in _CATEGORIES:
        if re.search(rf"\b(?:{words})\b", label):
            held = recorded(products)
            return f"I have worked with {_joined(held)}." if len(held) >= 2 else ""
    return ""
