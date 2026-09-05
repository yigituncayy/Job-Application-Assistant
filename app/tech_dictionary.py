"""The vocabulary the advert analysis reads with: technologies, job families,
seniority and spoken languages.

This is data, not logic, and it is the part that has to keep changing - every
market shifts, and no table is ever finished.  So it comes in two layers:

* the built-in table below, which ships with the project, and
* ``data/tech_dictionary.json``, which the GUI writes when you accept a term
  the miner found or dismiss one you never want to see again.

The overlay always wins, so a wrong built-in entry can be corrected without
touching this file.  Everything else in the project reads the merged result
through :func:`technologies`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

#: Where the GUI stores accepted and dismissed terms.
OVERLAY = _ROOT / "data" / "tech_dictionary.json"

#: Category key -> Turkish label, in the order a report should show them.
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("OS", "Operating Systems"),
    ("Virtualisation", "Virtualisation"),
    ("Cloud", "Cloud"),
    ("Containers", "Containers"),
    ("Automation", "Automation / IaC"),
    ("CI/CD", "CI/CD & Release"),
    ("Dev", "Software Development"),
    ("Network", "Network"),
    ("Security", "Security"),
    ("Compliance", "Compliance"),
    ("Ops", "Operations / Monitoring"),
    ("Data", "Data"),
    ("Hardware", "Hardware"),
    ("Embedded", "Embedded / Industrial"),
    ("Business", "Business Applications"),
    ("Practice", "Ways of Working"),
    ("Other", "Other"),
)

CATEGORY_LABELS: dict[str, str] = dict(CATEGORIES)

#: canonical name -> (category, alias patterns).  A bare alias is matched as a
#: whole word and also matches its plural, so "firewall" finds "firewalls" and
#: "AD" never matches inside "ADD" or "read".  An alias containing regex
#: punctuation is used verbatim - write your own ``\b`` boundaries there.
BUILTIN: dict[str, tuple[str, tuple[str, ...]]] = {
    # -- operating systems & directory ---------------------------------------
    "Linux": ("OS", ("linux", "ubuntu", "debian", "centos", "rhel", "red hat",
                     "redhat", "suse", "rocky linux", "almalinux", "fedora",
                     r"\brhcsa\b", r"\brhce\b")),
    "Unix": ("OS", (r"\bunix\b", r"\baix\b", "solaris", r"\bhp-ux\b", "freebsd")),
    "Windows Server": ("OS", ("windows server", "server 2019", "server 2022",
                              "server 2016", "server 2012")),
    "Windows Client": ("OS", ("windows 10", "windows 11", r"\bwin1[01]\b",
                              "windows desktop")),
    "Active Directory": ("OS", ("active directory", r"\bad ds\b", "ldap",
                                "group policy", r"\bgpo\b", "freeipa",
                                r"\bipa\b", "389 directory", "domain controller",
                                "kerberos")),
    "Exchange": ("OS", ("exchange server", "exchange 20", "hybrid exchange")),
    "File & Print Services": ("OS", ("file server", r"\bsmb\b", r"\bnfs\b",
                                     r"\bcifs\b", "print server", "dfs namespace")),
    "macOS": ("OS", ("macos", "mac os", "jamf", "kandji")),
    "Mainframe": ("OS", ("mainframe", r"z/os", r"as/400", r"\bibm i\b", "cobol")),
    # -- virtualisation -------------------------------------------------------
    "VMware": ("Virtualisation", ("vmware", "vsphere", "esxi", r"\besx\b", "vcenter",
                                  r"\bvmotion\b", "vrealize")),
    "Proxmox": ("Virtualisation", ("proxmox",)),
    "Hyper-V": ("Virtualisation", ("hyper-v", "hyperv", "system center vmm", r"\bscvmm\b")),
    "KVM / QEMU": ("Virtualisation", (r"\bkvm\b", r"\bqemu\b", "libvirt")),
    "Citrix": ("Virtualisation", ("citrix", "xenapp", "xendesktop", "netscaler")),
    "Nutanix": ("Virtualisation", ("nutanix", r"\bahv\b")),
    "OpenStack": ("Virtualisation", ("openstack",)),
    "VDI / Remote Desktop": ("Virtualisation", ("remote desktop", r"\bvdi\b",
                                                "terminal server", "horizon view",
                                                r"\brds farm\b", "azure virtual desktop")),
    # -- cloud ----------------------------------------------------------------
    "Azure": ("Cloud", ("azure", "entra id", "azure ad")),
    "AWS": ("Cloud", (r"\baws\b", "amazon web services", r"\bec2\b", r"\bs3\b",
                      r"\bvpc\b", "cloudformation")),
    "GCP": ("Cloud", (r"\bgcp\b", "google cloud")),
    "Microsoft 365": ("Cloud", ("microsoft 365", "office 365", r"\bm365\b", r"\bo365\b",
                                "exchange online", "sharepoint", "onedrive",
                                "microsoft teams", "power automate", "power apps")),
    "Serverless": ("Cloud", ("serverless", r"\blambda\b", "azure functions",
                             "cloud run", "cloud functions")),
    "FinOps": ("Cloud", ("finops", "cloud cost", "cost optimi")),
    "Cloud Migration": ("Cloud", ("cloud migration", "lift and shift", "migration to the cloud",
                                  "hybrid cloud", "multi-cloud", "multicloud")),
    "SaaS Administration": ("Cloud", (r"\bsaas\b", "software as a service",
                                      "saas administration", "tenant administration")),
    # -- containers & orchestration -------------------------------------------
    "Kubernetes": ("Containers", ("kubernetes", r"\bk8s\b", "openshift", r"\beks\b",
                                  r"\baks\b", r"\bgke\b", "rancher", r"\bk3s\b")),
    "Docker": ("Containers", ("docker", "dockerfile", "containerd", "podman",
                              "container image")),
    "Helm": ("Containers", (r"\bhelm\b", "kustomize")),
    "Service Mesh": ("Containers", ("service mesh", r"\bistio\b", "linkerd", r"\benvoy\b")),
    # -- automation & infrastructure as code -----------------------------------
    "Terraform": ("Automation", ("terraform", "opentofu", "terragrunt")),
    "Ansible": ("Automation", ("ansible", r"\bawx\b", "ansible tower")),
    "Puppet / Chef": ("Automation", ("puppet", r"\bchef\b", "saltstack", r"\bsalt stack\b")),
    "PowerShell": ("Automation", ("powershell", r"\bpwsh\b")),
    "Bash": ("Automation", (r"\bbash\b", "shell scripting", r"\bzsh\b", r"\bksh\b")),
    "Python": ("Automation", ("python", "django", "flask", "fastapi")),
    "Packer / Vagrant": ("Automation", ("packer", "vagrant", "cloud-init")),
    "Infrastructure as Code": ("Automation", ("infrastructure as code", r"\biac\b",
                                              "infrastructure-as-code", r"\bgitops\b",
                                              r"\bbicep\b", "arm template")),
    # -- development ------------------------------------------------------------
    "Java": ("Dev", ("java", "spring boot", r"\bspring\b", r"\bmaven\b", r"\bgradle\b")),
    "Go": ("Dev", ("golang", r"(?-i:\bGo\b)")),
    "JavaScript / TypeScript": ("Dev", ("javascript", "typescript", r"\bnode\.?js\b",
                                        r"\breact\b", r"\bangular\b", r"\bvue\.?js\b",
                                        r"\bnext\.?js\b")),
    ".NET / C#": ("Dev", (r"\.net\b", r"\bc#", r"asp\.net", "dotnet")),
    "C / C++": ("Dev", (r"\bc\+\+", r"\bansi c\b", "embedded c", r"\bcpp\b")),
    "Rust": ("Dev", (r"\brust\b", r"\bcargo crate\b")),
    "PHP": ("Dev", (r"\bphp\b", "laravel", "symfony")),
    "Ruby": ("Dev", (r"\bruby\b", r"\brails\b")),
    "Perl": ("Dev", (r"\bperl\b",)),
    "Scala / Kotlin": ("Dev", (r"\bscala\b", r"\bkotlin\b")),
    "REST / API": ("Dev", ("rest api", "restful", "graphql", "openapi", "swagger",
                           r"\bgrpc\b", "api gateway")),
    "Test / QA": ("Dev", (r"\bqa\b", "unit test", "integration test", r"\btdd\b",
                          r"\bbdd\b", "selenium", "cypress", "playwright",
                          "pytest", "junit", "test automation")),
    # -- CI/CD & source ---------------------------------------------------------
    "CI/CD": ("CI/CD", ("ci/cd", r"\bcicd\b", "continuous integration",
                        "continuous delivery", "continuous deployment", "build pipeline")),
    "Git": ("CI/CD", (r"\bgit\b", "github", "gitlab", "bitbucket", "version control")),
    "Pipeline Tools": ("CI/CD", ("github actions", "gitlab ci", "azure devops",
                                 "azure pipelines", "circleci", "teamcity",
                                 "bamboo", "atlantis", "drone ci")),
    "Jenkins": ("CI/CD", ("jenkins",)),
    "ArgoCD / Flux": ("CI/CD", ("argocd", "argo cd", "flux cd", r"\bfluxcd\b")),
    "Artifact Registry": ("CI/CD", ("artifactory", r"\bnexus\b", "container registry",
                                    "package registry", "harbor registry")),
    # -- networking -------------------------------------------------------------
    "Cisco": ("Network", ("cisco", r"\bccna\b", r"\bccnp\b", r"\bccie\b", r"\bios-xe\b")),
    "Routing & Switching": ("Network", ("routing", "switching", r"\bbgp\b", r"\bospf\b",
                                        r"\bvlan\b", "spanning tree", "networking",
                                        "network administration", r"tcp ?/ ?ip",
                                        "multicast", "subnet", r"\blan\b", r"\bwan\b",
                                        r"\bqos\b", r"\bmpls\b", r"\bhttps?\b",
                                        r"\budp\b", r"\bsnmp\b", r"\bipv[46]\b")),
    "DNS / DHCP": ("Network", (r"\bdns\b", r"\bdhcp\b", "bind9", r"\bipam\b")),
    "VPN": ("Network", (r"\bvpn\b", "ipsec", "wireguard", "openvpn", r"\bztna\b")),
    "Load Balancing": ("Network", ("load balanc", r"\bf5\b", "haproxy", "nginx",
                                   "traefik", "reverse proxy", r"\bkeepalived\b")),
    "SD-WAN": ("Network", ("sd-wan", "sdwan", "velocloud", "silver peak")),
    "Wi-Fi": ("Network", ("wi-fi", "wifi", "wireless", "ubiquiti", "aruba", "meraki",
                          r"\bwlan\b", r"\b802\.11\b")),
    "CDN / Edge": ("Network", ("cloudflare", r"\bcdn\b", "akamai", "fastly")),
    "Telephony / VoIP": ("Network", (r"\bvoip\b", r"\bsip trunk\b", "asterisk",
                                     r"\b3cx\b", "avaya", "teams voice", r"\bpbx\b")),
    "Mobile Networks": ("Network", (r"\bgsm\b", r"\blte\b", r"\b5g\b", r"\bvolte\b",
                                    r"\bran\b", "telecom network")),
    "Network Monitoring": ("Network", ("netflow", "packet capture", "wireshark",
                                       "solarwinds", "prtg")),
    # -- security ---------------------------------------------------------------
    "Firewalls": ("Security", ("firewall", "fortinet", "fortigate", "palo alto",
                               "pfsense", "sophos", "check ?point", "juniper srx")),
    "IDS / IPS": ("Security", (r"\bids\b", r"\bips\b", "intrusion detection",
                               "intrusion prevention", "suricata", r"\bsnort\b")),
    "SIEM / SOC": ("Security", (r"\bsiem\b", r"\bsoc\b", "sentinel", "splunk",
                                "qradar", "wazuh", r"\bsoar\b", "security operations")),
    "Endpoint Security": ("Security", ("endpoint protection", "antivirus", r"\bedr\b",
                                       r"\bxdr\b", "crowdstrike", "defender",
                                       "sentinelone", "sophos endpoint")),
    "Endpoint Management": ("Security", (r"\bsccm\b", r"\bmecm\b", "configuration manager",
                                         "intune", "autopilot", r"\bmdm\b",
                                         "workspace one", "mobile device management")),
    "IAM / SSO": ("Security", (r"\biam\b", "identity and access", r"\bsso\b", "okta",
                               "keycloak", r"\bmfa\b", r"\bsaml\b", "oauth",
                               "privileged access", r"\bpam\b", "cyberark",
                               r"\bfim\b", r"\bmim\b", "identity manager",
                               r"\brbac\b", "role-based access")),
    "Vault / Secrets": ("Security", ("hashicorp vault", r"\bvault\b",
                                     "secrets management", "key management",
                                     r"\bkms\b")),
    "PKI / Certificates": ("Security", (r"\bpki\b", "certificate authority",
                                        "ssl certificate", r"\bx\.509\b",
                                        "let's encrypt", "certificate management")),
    "Email Security": ("Security", ("proofpoint", "mimecast", r"\bdmarc\b", r"\bdkim\b",
                                    r"\bspf record\b", "spam filter", "email gateway")),
    "Patch & Vulnerability": ("Security", ("patch management", "patching", r"\bwsus\b",
                                           "vulnerability management", r"\bcve\b",
                                           r"\bcvss\b", "qualys", "tenable", "rapid7")),
    "Pen Testing": ("Security", ("penetration test", "pentest", "vulnerability assessment",
                                 "nessus", r"\bowasp\b", "red team", "ethical hacking")),
    "Zero Trust": ("Security", ("zero trust", "zscaler", "micro-segmentation",
                                "conditional access")),
    "Backup Security / DR Drills": ("Security", ("ransomware", "immutable backup",
                                                 "air-gapped")),
    # -- compliance --------------------------------------------------------------
    "ISO 27001": ("Compliance", ("iso ?27001", "isms", "iso ?9001")),
    "GDPR / NIS2": ("Compliance", (r"\bgdpr\b", r"\bnis2\b", r"\bkvkk\b",
                                   "data protection regulation")),
    "SOC 2 / NIST": ("Compliance", (r"\bsoc ?2\b", r"\bnist\b", r"\bcis benchmark\b",
                                    r"\bcobit\b")),
    "PCI DSS": ("Compliance", (r"\bpci ?dss\b", r"\bpci-dss\b")),
    "GxP / Validated": ("Compliance", (r"\bgxp\b", r"\bgmp\b", "computer system validation",
                                       r"\bcsv validation\b", r"\b21 cfr\b")),
    "Audit": ("Compliance", ("internal audit", "compliance audit", "risk assessment")),
    # -- monitoring & operations ---------------------------------------------------
    "Monitoring": ("Ops", ("monitoring", "zabbix", "nagios", "prometheus", "grafana",
                           "datadog", "new relic", "icinga", "observability",
                           "opentelemetry", r"\botel\b", "jaeger", r"\blgtm\b",
                           "checkmk", "dynatrace")),
    "Logging": ("Ops", (r"\belk\b", "elasticsearch", "logstash", "kibana", r"\bloki\b",
                        "graylog", "log analysis", "opensearch")),
    "Backup / DR": ("Ops", ("backup", "veeam", "commvault", "disaster recovery",
                            "netbackup", "acronis", "rubrik", "veritas", r"\bbcdr\b",
                            r"\brpo\b", r"\brto\b")),
    "ITSM / ITIL": ("Ops", (r"\bitil\b", "servicenow", "jira service", "ticketing",
                            r"\bitsm\b", "zendesk", "freshservice", "help ?desk",
                            "service desk", "technical support", "deskside",
                            r"\bglpi\b", r"\botrs\b", "incident management",
                            "change management", "problem management",
                            r"\bsla\b", "service level agreement",
                            "root cause analysis", r"\brca\b",
                            r"\bl[123]\b", "first line support", "1st line",
                            "2nd line", "second line support")),
    "Storage": ("Ops", (r"\bsan\b", r"\bnas\b", "netapp", r"\bceph\b", r"\bzfs\b",
                        r"\braid\b", "iscsi", r"\bvsan\b", "fibre channel",
                        "object storage", "pure storage")),
    "Web Servers": ("Ops", ("apache", "tomcat", r"\biis\b", "httpd", "web server")),
    "App Servers": ("Ops", ("websphere", "weblogic", r"\bjboss\b", "wildfly")),
    "Data Center": ("Ops", ("data cent", "datacent", r"\bcolocation\b", r"\bups system\b",
                            "rack and stack", "cabling")),
    "Asset Management": ("Ops", ("asset management", "cmdb", "inventory management",
                                 "license management")),
    # -- data ----------------------------------------------------------------------
    "SQL": ("Data", (r"\bsql\b", "mysql", "postgres", "postgresql", "mariadb", "t-sql",
                     "sql server", "mssql", r"\bdb2\b", "pl/sql", r"\bdba\b")),
    "NoSQL": ("Data", ("mongodb", r"\bredis\b", "cassandra", "dynamodb", "couchbase")),
    "Oracle": ("Data", (r"\boracle\b", r"\bocim?\b", "oracle rac", "exadata",
                        "enterprise manager", r"\bemcc\b")),
    "Kafka / Queues": ("Data", ("kafka", "rabbitmq", "message brok", r"\bmqtt\b",
                                "activemq", r"\bsqs\b", "event streaming")),
    "Big Data": ("Data", ("hadoop", r"\bhdfs\b", r"\bhive\b", "apache spark", r"\bspark\b",
                          r"\bflink\b", "data lake")),
    "Data Engineering": ("Data", (r"\betl\b", r"\belt\b", "data pipeline", "airflow",
                                  r"\bdbt\b", "data warehouse", "snowflake",
                                  "databricks", "bigquery", "redshift")),
    "BI / Reporting": ("Data", ("power bi", r"\btableau\b", "qlik", "looker",
                                "business intelligence", "reporting dashboard")),
    "Machine Learning": ("Data", ("machine learning", "deep learning",
                                  "artificial intelligence", r"\bllm\b", r"\bml ops\b",
                                  r"\bmlops\b", "tensorflow", "pytorch", r"\bgenai\b",
                                  r"\brag pipeline\b")),
    # -- hardware -------------------------------------------------------------------
    "Dell": ("Hardware", (r"\bdell\b", "poweredge", r"\bidrac\b", "powerstore")),
    "HPE": ("Hardware", (r"\bhpe\b", "proliant", r"\bilo\b", r"\bhp server\b",
                         r"\bhp printer\b")),
    "IBM / Lenovo": ("Hardware", (r"\bibm\b", "lenovo", "thinksystem", "thinkpad",
                                  "power systems")),
    "EMC / Storage Vendors": ("Hardware", (r"\bemc\b", "isilon", r"\bunity xt\b",
                                           "hitachi vantara", "supermicro", "fujitsu")),
    "Client Hardware": ("Hardware", ("laptop", "workstation", "printer", "peripheral",
                                     "hardware troubleshooting", "imaging")),
    # -- embedded & industrial --------------------------------------------------------
    "Embedded Systems": ("Embedded", ("embedded system", "firmware", "microcontroller",
                                      r"\brtos\b", r"\bfpga\b", "bare metal")),
    "PLC / SCADA": ("Embedded", (r"\bplc\b", "scada", "siemens tia", r"\bhmi\b",
                                 "industrial automation", "profinet", "modbus")),
    "MBSE / SysML": ("Embedded", (r"\bmbse\b", r"\bsysml\b", r"\bdoors\b",
                                  "model-based systems", "requirements engineering",
                                  "cameo systems", "polarion")),
    "Automotive / Rail": ("Embedded", ("automotive", r"\bcan bus\b", "autosar",
                                       r"\btraction\b", "railway", r"\bertms\b")),
    "Space / Aerospace": ("Embedded", ("satellite", "spacecraft", "aerospace",
                                       r"\becss\b", r"\bavionics\b",
                                       "assembly integration", "ground segment")),
    # -- business platforms --------------------------------------------------------------
    "SAP": ("Business", (r"\bsap\b", r"\bs/4hana\b", "sap basis", r"\babap\b")),
    "Salesforce / CRM": ("Business", ("salesforce", "dynamics 365", r"\bcrm\b",
                                      "hubspot")),
    "ERP": ("Business", (r"\berp\b", "netsuite", r"\bodoo\b", "microsoft dynamics")),
    # -- ways of working ------------------------------------------------------------------
    "Agile / Scrum": ("Practice", ("agile", "scrum", "kanban", r"\bsafe framework\b",
                                   "sprint planning")),
    "Jira / Confluence": ("Practice", (r"\bjira\b", "confluence", "azure boards",
                                       r"\bnotion\b")),
    "SRE": ("Practice", (r"\bsre\b", "site reliability", r"\bslo\b", r"\bsli\b",
                         "error budget", "on-call rotation")),
    "IT Certifications": ("Practice", ("comptia", r"\bnetwork\+", r"\bsecurity\+",
                                       r"\ba\+ certif", r"\bmcsa\b", r"\bmcse\b",
                                       r"\bccna\b", r"\bitil foundation\b")),
    "Documentation": ("Practice", ("technical documentation", "runbook", "knowledge base",
                                   "sop writing")),
    "Project Management": ("Practice", ("project management", r"\bpmp\b", "prince2",
                                        "stakeholder management", "roadmap")),
    "Mentoring / Leadership": ("Practice", ("mentoring", "team lead", "coaching",
                                            "people management")),
    "MSP / Managed Services": ("Practice", (r"\bmsp\b", "managed service provider",
                                            "managed services", "outsourcing",
                                            "multi-client environment")),
}

#: Job families. Each marker carries a weight, and the family with the highest
#: total wins - "Traction System Engineer" is not a sysadmin just because the
#: word "System" appears in it.
JOB_FAMILIES: tuple[tuple[str, tuple[tuple[int, str], ...]], ...] = (
    ("Security", (
        (5, r"security engineer|security specialist|cyber ?security|infosec|"
            r"soc analyst|siem|penetration tester|güvenlik uzman"),
        (2, r"\bsecurity\b|\bcyber\b|\bgüvenlik\b|\bsoc\b"),
    )),
    ("Cloud / DevOps", (
        (5, r"devops|site reliability|\bsre\b|platform engineer|cloud engineer|"
            r"cloud architect|kubernetes engineer"),
        (2, r"\bcloud\b|\bdevops\b|\bplatform\b|\bkubernetes\b"),
    )),
    ("Network", (
        (5, r"network engineer|network administrator|netzwerk|ingegnere di rete|"
            r"ağ uzman|network specialist|telecom engineer"),
        (2, r"\bnetwork\b|\bnetzwerk\b|\btelecom\b|\bşebeke\b"),
    )),
    ("Support / Helpdesk", (
        (5, r"help ?desk|service desk|desktop support|it support|support engineer|"
            r"support specialist|field (service|engineer)|teknik destek|deskside"),
        (2, r"\bsupport\b|\bdestek\b|\btechnician\b|\btekniker\b"),
    )),
    ("Data", (
        (5, r"data engineer|database administrator|\bdba\b|data analyst|"
            r"data scientist|veri taban"),
        (2, r"\bdata\b|\bdatabase\b|\bveri\b|\banaliz\b"),
    )),
    ("Software", (
        (5, r"software engineer|software developer|backend|frontend|full ?stack|"
            r"yazılım geliştir|programmer|staff engineer"),
        (2, r"\bdeveloper\b|\bsoftware\b|\bengineer.{0,12}(java|python|\.net|go)\b"),
    )),
    ("Embedded / Industrial", (
        (5, r"embedded|firmware|\bplc\b|scada|automotive|railway|traction|"
            r"satellite|spacecraft|avionics|hardware engineer|electronics engineer|"
            r"mechanical|electrical engineer"),
        (2, r"\bembedded\b|\bcontrol system\b"),
    )),
    # Deliberately the weakest of the strong markers: this is where every
    # title with the word "system" in it would otherwise end up, including
    # "Traction System Engineer" and "Space Systems Engineer".
    ("System / Infrastructure", (
        (4, r"system(s)? (engineer|administrator|specialist)|sysadmin|"
            r"infrastructure engineer|infrastructure specialist|sistem (uzman|yönetici)|"
            r"it administrator|windows administrator|linux administrator"),
        (1, r"\bsystem\b|\bsistem\b|\badministrator\b|\badmin\b|\binfrastructure\b|"
            r"\bserver\b|\baltyapı\b"),
    )),
)

#: A marker at least this strong also counts when it appears in the advert
#: body, which is how a "Lead Systems Engineer" turns out to be about
#: satellites.
BODY_MARKER_WEIGHT = 5
BODY_MARKER_SCORE = 2

#: Seniority, checked in order - the first match wins.
SENIORITY: tuple[tuple[str, str], ...] = (
    ("Manager", r"\b(head of|director|vp|chief|c[tio]o|manager|müdür|leiter)\b"),
    ("Lead / Principal", r"\b(lead|principal|staff|architect|mimar|expert|referent)\b"),
    ("Senior", r"\b(senior|sr\.?|kıdemli|kidemli|experienced|iii|erfahren)\b"),
    ("Junior", r"\b(junior|jr\.?|entry|graduate|trainee|intern|stajyer|working student|"
                  r"apprentice|praktikant)\b"),
)

#: Spoken languages an advert can ask for.  Only counted when the same line
#: also carries a proficiency marker, otherwise "send your English CV" would
#: count as a language requirement in every single advert.
LANGUAGES: dict[str, tuple[str, ...]] = {
    "English": (r"\benglish\b", r"\bingilizce\b", r"\binglese\b", r"\bingl[eé]s\b",
                  r"\benglisch\b", r"\bangol\b", r"\banglais\b"),
    "German": (r"\bgerman\b", r"\bdeutsch\b", r"\balmanca\b", r"\btedesco\b",
                r"\bn[eé]met\b", r"\balem[aã]o\b"),
    "French": (r"\bfrench\b", r"\bfran[cç]ais\b", r"\bfrancese\b", r"\bfranc[eê]s\b"),
    "Italian": (r"\bitalian\b", r"\bitaliano\b", r"\bitalienisch\b"),
    "Spanish": (r"\bspanish\b", r"\bespa[nñ]ol\b", r"\bspagnolo\b"),
    "Portuguese": (r"\bportuguese\b", r"\bportugu[eê]s\b"),
    "Dutch": (r"\bdutch\b", r"\bnederlands\b"),
    "Hungarian": (r"\bhungarian\b", r"\bmagyar\b", r"\bmagyarul\b"),
    "Polish": (r"\bpolish\b", r"\bpolski\b"),
    "Romanian": (r"\bromanian\b", r"\brom[aâ]n[aă]\b"),
    "Czech": (r"\bczech\b", r"\bčeština\b"),
    "Swedish": (r"\bswedish\b", r"\bsvenska\b"),
    "Turkish": (r"\bturkish\b", r"\bt[uü]rk[cç]e\b"),
    "Arabic": (r"\barabic\b", r"\barabo\b"),
}


# --------------------------------------------------------------------------- #
# The user's own layer
# --------------------------------------------------------------------------- #

_CACHE: dict | None = None


def _read_overlay() -> dict:
    """What the GUI has stored: accepted terms and dismissed ones."""
    global _CACHE
    if _CACHE is None:
        try:
            data = json.loads(OVERLAY.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - a missing overlay is the normal case
            data = {}
        _CACHE = {
            "entries": dict(data.get("entries") or {}),
            "ignored": [str(term) for term in (data.get("ignored") or [])],
        }
    return _CACHE


def reset_cache() -> None:
    """Forget the merged dictionary, so the next read picks up an edit."""
    global _CACHE
    _CACHE = None


def technologies() -> dict[str, tuple[str, tuple[str, ...]]]:
    """The built-in table with the user's own entries merged over it."""
    merged = dict(BUILTIN)
    for name, entry in _read_overlay()["entries"].items():
        if not isinstance(entry, dict):
            continue
        aliases = tuple(str(alias) for alias in (entry.get("aliases") or []) if str(alias))
        if not aliases:
            continue
        category = str(entry.get("category") or "Other")
        merged[str(name)] = (category, aliases)
    return merged


def ignored_terms() -> set[str]:
    """Terms the user has told the miner to stop suggesting."""
    return {term.casefold() for term in _read_overlay()["ignored"]}


def user_entries() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Only the entries the user added, for showing them apart in the GUI."""
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    for name, entry in _read_overlay()["entries"].items():
        if isinstance(entry, dict) and entry.get("aliases"):
            out[str(name)] = (
                str(entry.get("category") or "Other"),
                tuple(str(alias) for alias in entry["aliases"]),
            )
    return out


def _write_overlay(data: dict) -> None:
    OVERLAY.parent.mkdir(parents=True, exist_ok=True)
    OVERLAY.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    reset_cache()


def add_term(name: str, category: str = "Other", aliases: tuple[str, ...] | None = None) -> bool:
    """Teach the dictionary one term. Returns False when it changes nothing."""
    name = str(name or "").strip()
    if not name:
        return False
    if aliases is None:
        aliases = (name.casefold(),)
    aliases = tuple(str(alias).strip() for alias in aliases if str(alias).strip())
    if not aliases:
        return False
    if category not in CATEGORY_LABELS:
        category = "Other"
    data = _read_overlay()
    entries = dict(data["entries"])
    entries[name] = {"category": category, "aliases": list(aliases)}
    ignored = [term for term in data["ignored"] if term.casefold() != name.casefold()]
    _write_overlay({"entries": entries, "ignored": ignored})
    return True


def remove_term(name: str) -> bool:
    """Undo :func:`add_term`. Built-in entries cannot be removed this way."""
    data = _read_overlay()
    entries = dict(data["entries"])
    if name not in entries:
        return False
    entries.pop(name)
    _write_overlay({"entries": entries, "ignored": list(data["ignored"])})
    return True


def ignore_term(term: str) -> bool:
    """Never suggest this term again."""
    term = str(term or "").strip()
    if not term:
        return False
    data = _read_overlay()
    if any(term.casefold() == other.casefold() for other in data["ignored"]):
        return False
    _write_overlay({
        "entries": dict(data["entries"]),
        "ignored": sorted(data["ignored"] + [term]),
    })
    return True


def unignore_term(term: str) -> bool:
    data = _read_overlay()
    ignored = [item for item in data["ignored"] if item.casefold() != term.casefold()]
    if len(ignored) == len(data["ignored"]):
        return False
    _write_overlay({"entries": dict(data["entries"]), "ignored": ignored})
    return True


def suggest_category(term: str, context: str = "") -> str:
    """A first guess at where a mined term belongs.

    Nothing here is clever: it looks for the vocabulary that usually travels
    with each category.  The GUI shows the guess pre-selected and the user
    changes it in one click when it is wrong.
    """
    haystack = f"{term} {context}".casefold()
    hints: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("Hardware", ("server", "hardware", "rack", "storage array", "appliance",
                      "laptop", "printer", "disk")),
        ("Data", ("data", "database", "sql", "warehouse", "analytics", "etl",
                  "hadoop", "query")),
        ("Security", ("security", "threat", "attack", "vulnerab", "encrypt",
                      "identity", "access", "firewall", "secret", "vault",
                      "credential", "certificate", "hardening", "patch")),
        ("Network", ("network", "router", "switch", "protocol", "bandwidth",
                     "packet", "wan", "lan")),
        ("Cloud", ("cloud", "azure", "aws", "gcp", "saas", "tenant")),
        ("Containers", ("container", "kubernetes", "pod", "image")),
        ("Automation", ("automation", "script", "provision", "configuration management")),
        ("CI/CD", ("pipeline", "build", "deploy", "release", "repository")),
        ("Dev", ("developer", "programming", "framework", "library", "api", "code")),
        ("Ops", ("monitor", "backup", "ticket", "incident", "operations", "log")),
        ("Embedded", ("embedded", "firmware", "plc", "satellite", "automotive",
                      "hardware design", "signal")),
        ("Compliance", ("iso", "audit", "regulation", "gdpr", "standard", "policy")),
        ("Business", ("erp", "crm", "finance", "hr system", "invoice")),
        ("Virtualisation", ("hypervisor", "virtual machine", "vsphere", "virtualis")),
        ("OS", ("operating system", "windows", "linux", "kernel", "directory")),
    )
    for category, markers in hints:
        if any(marker in haystack for marker in markers):
            return category
    return "Other"
