from __future__ import annotations

from app import applicant

import difflib
import io
import math
import re
from .job_cover_letter import role_title
import struct
import sys
import threading
import time
import unicodedata
import wave
from dataclasses import dataclass
from typing import Any

from .database import Database
from . import obs


#: Console wording for a pay period. The log field stays English.
_PERIOD_TR = {"annual": "yıllık", "monthly": "aylık", "hourly": "saatlik"}

_SOFT_ALERT_WAV: bytes | None = None


def _play_soft_question_alert() -> None:
    """Windows'ta kısa ve düşük genlikli iki ton çalar."""
    global _SOFT_ALERT_WAV

    try:
        import winsound
    except ImportError:
        return

    try:
        if _SOFT_ALERT_WAV is None:
            sample_rate = 22_050
            amplitude = 0.085
            parts = (
                (620.0, 0.075),
                (0.0, 0.035),
                (760.0, 0.085),
            )

            frames: list[bytes] = []
            for frequency, duration in parts:
                frame_count = max(1, int(sample_rate * duration))

                for index in range(frame_count):
                    if frequency <= 0:
                        sample = 0
                    else:
                        # Tonun başı ve sonu yumuşak olsun; ani yüksek klik oluşmasın.
                        progress = index / max(1, frame_count - 1)
                        envelope = min(1.0, progress / 0.12, (1.0 - progress) / 0.18)
                        envelope = max(0.0, envelope)

                        sample = int(
                            32_767
                            * amplitude
                            * envelope
                            * math.sin(
                                2.0 * math.pi * frequency * index / sample_rate
                            )
                        )

                    frames.append(struct.pack("<h", sample))

            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(sample_rate)
                wav_file.writeframes(b"".join(frames))

            _SOFT_ALERT_WAV = buffer.getvalue()

        winsound.PlaySound(
            _SOFT_ALERT_WAV,
            winsound.SND_MEMORY
            | winsound.SND_NODEFAULT,
        )
    except Exception:
        # Ses çalamazsa soru-cevap akışını kesinlikle durdurma.
        return


def _timed_console_input(
    prompt: str,
    timeout_seconds: int = 120,
) -> str | None:
    """Terminal cevabını süreli bekler."""
    print(prompt, end="", flush=True)
    deadline = time.monotonic() + max(1, timeout_seconds)

    if sys.platform.startswith("win"):
        try:
            import msvcrt
        except ImportError:
            msvcrt = None

        if msvcrt is not None:
            chars: list[str] = []

            while time.monotonic() < deadline:
                check_hot_skip()
                if not msvcrt.kbhit():
                    time.sleep(0.05)
                    continue

                char = msvcrt.getwch()

                if char in ("\x00", "\xe0"):
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue

                if char == "\x03":
                    print()
                    raise KeyboardInterrupt

                if char in ("\r", "\n"):
                    print()
                    return "".join(chars)

                if char == "\b":
                    if chars:
                        chars.pop()
                        print("\b \b", end="", flush=True)
                    continue

                if char.isprintable():
                    chars.append(char)
                    print(char, end="", flush=True)

            print()
            return None

    try:
        import select

        ready, _, _ = select.select(
            [sys.stdin],
            [],
            [],
            max(1, timeout_seconds),
        )
        if not ready:
            print()
            return None
        return sys.stdin.readline().rstrip("\r\n")
    except Exception:
        return input().strip()


class ManualIntervention(RuntimeError):
    """Raised when the user chooses to finish the current application manually."""


#: What the applicant types at the console to steer the run, with or without
#: the leading colon. None of them is ever an answer: "skip" typed without
#: the colon was saved as the answer to "Where are you currently located?"
#: and then typed into every form that asked it.
_CONSOLE_SKIP = {":skip", "skip", ":atla", "atla"}
_CONSOLE_MANUAL = {":manual", "manual", ":manuel", "manuel"}


class SkipCurrentJob(RuntimeError):
    """Raised when the user chooses to skip the current job."""


class StopAutomation(RuntimeError):
    """Raised when a security, restriction, or rate-limit screen requires a full stop."""


class HotSkip(BaseException):
    """Ctrl+C during a job: drop it and move on.

    BaseException so the many ``except Exception`` guards in the fill code
    let it through.
    """


#: Set by the Ctrl+C handler (linkedin._request_hot_skip); raised as HotSkip
#: at a poll point on the Playwright thread, never from the handler itself.
HOT_SKIP = threading.Event()


def check_hot_skip() -> None:
    if HOT_SKIP.is_set():
        raise HotSkip()


@dataclass(slots=True)
class JobContext:
    job_id: str
    title: str
    company: str
    location: str
    #: What the applicant searched for ("Canada"). A card that says
    #: only "Vancouver, BC" leaves the country to this.
    search_location: str = ""


@dataclass(slots=True)
class Question:
    label: str
    field_type: str
    options: list[str]
    required: bool = True


#: Beyan edilen deneyimin tavanı. Kayıt daha büyük bir sayı tutsa da
#: forma yazılan cevap bunu aşmaz (toplam iş tecrübesi de 3 yıl).
MAX_EXPERIENCE_YEARS = 3.0


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    value = value.casefold()
    value = re.sub(r"[\u200b-\u200d\ufeff]", "", value)
    value = re.sub(r"[^\w\s+#./-]", " ", value, flags=re.UNICODE)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def normalize_skill(value: str) -> str:
    value = normalize_text(value)
    value = re.sub(
        r"""\b(
            years?|yrs?|professional|hands[- ]on|work|working|commercial|
            relevant|total|minimum|at\s+least|experience|experiences|
            knowledge|skills?|using|with|in|of|the|a|an|
            jaar|jaren|werkervaring|ervaring|hebt|heeft|u|met|hoeveel|
            ans|annees?|expérience|experience|avez|vous|avec|combien|
            jahre?|berufserfahrung|erfahrung|haben|sie|mit|wie\s+viele|
            anos?|años?|experiencia|tiene|usted|con|cuantos|cuántos|
            anni|esperienza|lavorativa|hai|ha|con|quanti|
            yil|yıl|yillar|yıllar|deneyim|tecrübe|kaç|ile
        )\b""",
        " ",
        value,
        flags=re.IGNORECASE | re.VERBOSE,
    )
    value = re.sub(r"\s+", " ", value).strip(" -/.")
    return value


TECH_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "windows_server": (
        "windows server",
        "microsoft windows server",
        "windows administration",
        "windows systems",
        "windows system",
        "windows",
    ),
    "active_directory": (
        "active directory",
        "microsoft active directory",
        "azure active directory",
        "entra id",
        "entra",
        "ad ds",
        "ad",
    ),
    "microsoft_365": (
        "microsoft 365",
        "office 365",
        "m365",
        "o365",
        "exchange online",
        "sharepoint online",
        "onedrive",
    ),
    "microsoft_azure": (
        "microsoft azure",
        "azure cloud",
        "azure",
    ),
    "linux": (
        "linux server",
        "linux administration",
        "linux systems",
        "ubuntu",
        "debian",
        "red hat",
        "rhel",
        "centos",
        "linux",
    ),
    "vmware": (
        "vmware vsphere",
        "vsphere",
        "vcenter",
        "esxi",
        "vmware",
    ),
    "proxmox": (
        "proxmox ve",
        "proxmox",
    ),
    "networking": (
        "network administration",
        "network engineering",
        "network operations",
        "computer networks",
        "network infrastructure",
        "networking",
        "networks",
        "network",
    ),
    "firewalls": (
        "next generation firewall",
        "next-generation firewall",
        "firewall administration",
        "firewalls",
        "firewall",
    ),
    "routers_switches": (
        "firewalls routers and switches",
        "routers and switches",
        "routing and switching",
        "switching and routing",
        "router and switch",
        "routers",
        "switches",
    ),
    "cisco": (
        "cisco systems products",
        "cisco networking",
        "cisco systems",
        "cisco",
    ),
    "powershell": (
        "windows powershell",
        "powershell scripting",
        "powershell",
    ),
    "python": (
        "python scripting",
        "python programming",
        "python",
    ),
    "terraform": (
        "terraform iac",
        "hashicorp terraform",
        "terraform",
    ),
    "ansible": (
        "ansible automation",
        "ansible",
    ),
    "docker": (
        "docker containers",
        "containerization",
        "containers",
        "docker",
    ),
    "kubernetes": (
        "k8s",
        "kubernetes",
    ),
    "aws": (
        "amazon web services",
        "aws cloud",
        "aws",
    ),
    "exchange": (
        "microsoft exchange",
        "exchange server",
        "exchange online",
        "exchange",
    ),
    "dns": (
        "domain name system",
        "dns",
    ),
    "dhcp": (
        "dhcp server",
        "dhcp",
    ),
    "group_policy": (
        "group policy management",
        "group policy",
        "gpo",
    ),
    "veeam": (
        "veeam backup",
        "veeam",
    ),
    "zabbix": (
        "zabbix monitoring",
        "zabbix",
    ),
    "grafana": (
        "grafana monitoring",
        "grafana",
    ),
    "elk": (
        "elastic stack",
        "elasticsearch logstash kibana",
        "elk stack",
        "elk",
    ),
    "cyber_security": (
        "information security",
        "cybersecurity",
        "cyber security",
    ),
    "it_operations": (
        "information technology operations",
        "it operations",
        "it ops",
    ),
    "technical_support": (
        "technical support",
        "it support",
        "service desk",
        "help desk",
        "helpdesk",
    ),
    "electronics": (
        "electronics background",
        "electronics",
        "electronic systems",
    ),
}


def canonical_skill_key(value: str) -> str:
    normalized = normalize_text(value)
    if not normalized:
        return ""

    padded = f" {normalized} "
    matches: list[tuple[int, str]] = []

    for canonical, aliases in TECH_SKILL_ALIASES.items():
        for alias in aliases:
            alias_normalized = normalize_text(alias)
            if not alias_normalized:
                continue

            if re.search(
                rf"(?<![a-z0-9]){re.escape(alias_normalized)}(?![a-z0-9])",
                padded,
            ):
                matches.append((len(alias_normalized), canonical))

    if matches:
        matches.sort(reverse=True)
        return matches[0][1]

    return normalize_skill(value).replace(" ", "_")


def canonical_skill_display(skill_key: str, fallback: str) -> str:
    names = {
        "windows_server": "Windows Server",
        "active_directory": "Active Directory",
        "microsoft_365": "Microsoft 365",
        "microsoft_azure": "Microsoft Azure",
        "linux": "Linux",
        "vmware": "VMware",
        "proxmox": "Proxmox",
        "networking": "Networking",
        "firewalls": "Firewalls",
        "routers_switches": "Routers & Switches",
        "cisco": "Cisco",
        "powershell": "PowerShell",
        "python": "Python",
        "terraform": "Terraform",
        "ansible": "Ansible",
        "docker": "Docker",
        "kubernetes": "Kubernetes",
        "aws": "AWS",
        "exchange": "Microsoft Exchange",
        "dns": "DNS",
        "dhcp": "DHCP",
        "group_policy": "Group Policy",
        "veeam": "Veeam",
        "zabbix": "Zabbix",
        "grafana": "Grafana",
        "elk": "ELK Stack",
        "cyber_security": "Cyber Security",
        "it_operations": "IT Operations",
        "technical_support": "Technical Support",
        "electronics": "Electronics",
    }
    return names.get(skill_key, fallback)


def is_yes_no_options(options: list[str]) -> bool:
    normalized = {normalize_text(option) for option in options}
    yes_words = {
        "yes", "evet", "ja", "jah", "oui", "si", "sí", "sì", "sim", "tak",
        "ano", "áno", "igen", "da", "kylla", "kyllä", "jā", "taip", "ναι", "да",
    }
    no_words = {
        "no", "hayir", "hayır", "nein", "non", "nee", "não", "nao", "nie",
        "ne", "nem", "nu", "nej", "nei", "ei", "nē", "όχι", "не",
    }
    return bool(normalized & yes_words) and bool(normalized & no_words)


def find_option(answer: str, options: list[str]) -> str | None:
    if not options:
        return answer

    a = normalize_text(answer)
    exact = {normalize_text(option): option for option in options}
    if a in exact:
        return exact[a]

    aliases = {
        # European yes/no as the job boards print them. Coverage was
        # measured at 8 of 24 languages before this.
        "yes": ["yes", "true", "evet", "ja", "jah", "oui", "si", "sí", "sì", "sim",
            "tak", "ano", "áno", "igen", "da", "nej tack", "kylla", "kyllä",
            "jā", "taip", "ναι", "да", "so", "jah",],
                "no": ["no", "false", "hayir", "hayır", "nein", "non", "nee", "não", "nao",
            "nie", "ne", "nem", "nu", "nej", "nei", "ei", "nē", "όχι", "не",],
        "professional": [
            "professional",
            "professional working proficiency",
            "full professional proficiency",
            "proficient",
        ],
        "conversational": [
            "conversational",
            "limited working proficiency",
            "intermediate",
            "working proficiency",
        ],
        "immediately": [
            "immediately",
            "immediate",
            "available immediately",
            "0",
            "no notice period",
        ],
    }
    for canonical, variants in aliases.items():
        if a == canonical or a in variants:
            for option in options:
                n = normalize_text(option)
                if n == canonical or n in variants:
                    return option
                # Substring matching is for long descriptive variants such as
                # "full professional proficiency" inside a longer option. It
                # must never apply to a short boolean word: Czech "Ano" (YES)
                # contains "no", so a search for NO used to return YES and the
                # form was answered with the opposite of the truth.
                if any(len(v) >= 5 and v in n for v in variants):
                    return option

    contains = [option for option in options if a and a in normalize_text(option)]
    if len(contains) == 1:
        return contains[0]

    match = difflib.get_close_matches(a, list(exact.keys()), n=1, cutoff=0.72)
    return exact[match[0]] if match else None


#: Recorded facts a form may spell its own way. Each group is one fact.
DEMOGRAPHIC_SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("Heterosexual", "Straight", "Heterosexual/Straight", "Straight/Heterosexual",
     "Heterosexual (straight)", "Straight (heterosexual)",
     "Heterosexual or straight"),
    ("Male", "Man", "M"),
    ("Female", "Woman", "F"),
)


def ethnic_origin_option(stated: str, options: list[str]) -> str | None:
    """A Hispanic/Latino question answered from the recorded race or ethnicity.

    A live LinkedIn form offered exactly "Hispanic/Latino", "Not
    Hispanic/Latino" and "I decline to say". The record says White, which is
    neither spelling, so the match failed and the decline was taken -- for a
    fact the applicant had written down. The EEO race list ("White (Not
    Hispanic or Latino)", "Asian (Not Hispanic or Latino)", ...) is NOT this
    question: there the race name picks the row, so more than two Hispanic
    rows means this is not an ethnic-origin pair.
    """
    rows = [(normalize_text(option), option) for option in options or []]
    hispanic_rows = [
        (text, original) for text, original in rows
        if "hispanic" in text or "latino" in text or "latina" in text
    ]
    if not 1 <= len(hispanic_rows) <= 2:
        return None
    said = normalize_text(stated)
    if not said:
        return None
    claims_hispanic = (
        ("hispanic" in said or "latino" in said or "latina" in said)
        and "not hispanic" not in said
        and "non hispanic" not in said
    )
    for text, original in hispanic_rows:
        negated = "not " in text or text.startswith("non ")
        if claims_hispanic != negated:
            return original
    return None


class AnswerEngine:
    EXPERIENCE_MARKERS = (
        "experience",
        "years of",
        "year of",
        "erfahrung",
        "berufserfahrung",
        "werkervaring",
        "ervaring met",
        "hoeveel jaar",
        "expérience",
        "experiencia",
        "esperienza",
        "deneyim",
        "tecrübe",
    )

    #: Pay-expectation wordings, in the languages these forms actually turn
    #: up in. Only English, German and Turkish were listed, so a Spanish
    #: "Cual es tu sueldo pretendido para esta posicion?" matched nothing and
    #: stopped the run for a figure config.json already fixes.
    SALARY_MARKERS = (
        "salary", "compensation", "pay expectation", "expected pay",
        "gehalt", "vergütung", "verguetung",
        "sueldo", "salario", "salarial", "remuneracion", "remuneración",
        "salaire", "rémunération", "remuneration", "prétentions",
        "stipendio", "retribuzione",
        "salaris", "salariu", "wynagrodzenie",
        "maaş", "maas beklenti", "ücret beklenti", "ucret beklenti",
        # North American wordings with no "salary" in them: "What is your
        # expected hourly rate?" was not a pay question at all (Canada).
        "hourly rate", "pay rate", "rate of pay", "desired pay", "desired wage",
        "expected wage", "wage expectation", "salaire souhaité", "salaire souhaite",
    )

    #: Wordings that pin a pay question to a MONTH.
    SALARY_MONTHLY_MARKERS = (
        "monthly", "per month", "a month", "/month", "/mo",
        "monatlich", "pro monat", "monats", "mensuel", "par mois", "mensile",
        "al mese", "mensual", "al mes", "por mes", "maandelijks", "per maand",
        "miesiecz", "miesięcz", "aylık", "aylik",
    )

    #: Wordings that pin a pay question to a YEAR rather than a month.
    SALARY_ANNUAL_MARKERS = (
        "annual", "yearly", "per year", "annually", "per annum",
        "jahres", "jährlich", "jaehrlich",
        "anual", "anuales", "annuel", "annuelle", "annua", "annuo",
        "al año", "al ano", "por año", "por ano", "brutos año", "brutos ano",
        "all anno", "per anno", "brut annuel",
        "jaarlijks", "per jaar", "roczne", "rocznie",
        "/year", "/jahr", "/jaar", "/an", "/año", "/ano", "/rok",
        "yillik", "yıllık",
    )

    #: Wordings that pin a pay question to an HOUR. American and Canadian
    #: adverts quote hourly routinely, so declining one there means stopping
    #: the run for a number the policy table already fixes. The rate is a
    #: full-time year divided by 2080 hours, so it cannot disagree with the
    #: annual answer given to the same employer.
    SALARY_HOURLY_MARKERS = (
        "hourly", "per hour", "an hour", "/hour", "/hr",
        "stündlich", "stundlich", "pro stunde",
        "por hora", "par heure", "all ora", "per uur", "godzin",
        "saatlik", "saat ücret", "saat ucret",
    )

    #: Work-authorisation and sponsorship wordings, used only to keep those
    #: questions OUT of the skill classifier. "ad" is an Active Directory
    #: alias and aliases are matched as bare substrings, so every question
    #: containing the word "Canada" was filed as a skill question -- which
    #: cost it the per-country scope that a legal-status answer must have.
    #: Asks how the applicant came across this posting. The bot is applying
    #: through LinkedIn Easy Apply, so LinkedIn is the truthful answer and
    #: there is nothing here for a model to guess at.
    APPLICATION_SOURCE_MARKERS = (
        "how did you find out about this", "how did you find this",
        "how did you hear about this", "how did you hear about us",
        "how did you learn about this", "where did you hear about",
        "where did you find this", "how did you come across",
        "source of application", "referral source", "how did you find us",
    )

    #: Asks about a personal connection INSIDE the hiring company.
    COMPANY_CONNECTION_MARKERS = (
        "family member", "family members", "friends who work",
        "friend who works", "relatives", "relative who works",
        "household member", "anyone with whom you have a close",
        "personal relationship with", "know anyone who works",
        "do you know any current employee",
    )

    #: Asks whether the applicant has worked for the hiring company before.
    FORMER_EMPLOYEE_MARKERS = (
        "ever been employed by", "ever worked for", "ever worked at",
        "previously been employed", "previously worked for",
        "previously worked at", "former employee", "past employee",
        "previously employed by", "are you a rehire", "boomerang",
    )

    #: Willingness to supply references LATER. Not a request for their names.
    REFERENCE_WILLINGNESS_MARKERS = (
        "willing to provide", "able to provide", "provide at least",
        "agree to provide", "can you provide",
    )

    LEGAL_STATUS_MARKERS = (
        "citizenship", "citizen", "nationality", "passport",
        "authorized to work", "authorised to work", "authorization to work",
        "entitled to work", "right to work", "legally able to work",
        "work permit", "work authorization", "work authorisation",
        "permanent resident", "citizen or permanent resident",
        "sponsorship", "sponsor", "work visa", "employment visa",
        "h 1b", "h1b",
    )

    #: A DAY rate is still asked. It is a contracting construct with its own
    #: market, not a twelfth or a 2080th of a salary, and guessing one would
    #: quote a number the applicant never agreed to.
    SALARY_DAILY_MARKERS = (
        "daily rate", "day rate", "per day", "/day",
        "tagessatz", "por dia", "por día", "par jour", "günlük ücret",
    )

    def __init__(self, db: Database, config: dict[str, Any]) -> None:
        self.db = db
        self.config = config
        self.profile = {**applicant.easy_profile(), **dict(config.get("profile") or {})}
        # What the model said per (job, question), so a retry of the same
        # field never pays for a second call. A set of "already asked" labels
        # was used before: the answer was thrown away, so a re-ask after a
        # failed fill, a second checkbox with the same label, and the same
        # question in a LATER job all went straight to the console prompt
        # without the AI (answer.blocked_on_human, 2026-09-24 x3).
        self._ai_answers: dict[tuple[str, ...], str] = {}
        self.rules = config["answer_rules"]

    def answer(
        self,
        question: Question,
        job: JobContext,
    ) -> str | None:
        label = self._clean_question(
            question.label
        )
        normalized = normalize_text(label)
        if not normalized:
            return None

        semantic_key = self._semantic_key(label)
        question_key = (
            f"semantic::{semantic_key}"
            if semantic_key
            else f"exact::{normalized}"
        )

        if question.field_type == "checklist" and self._contains_any(normalized, self.APPLICATION_SOURCE_MARKERS):
            # "Former Employee" was ticked beside LinkedIn (Intermedia, 2026-12-28).
            return self._application_source_option(question) or None

        if question.field_type == "checklist":
            from app.easy_ai import choose_many

            picked = choose_many(
                label=label, options=list(question.options or []), profile=dict(self.profile or {}),
                company=str(job.company or ""), title=role_title(str(job.title or "")),
                location=str(job.location or ""),
            )
            obs.event("answer.resolved", source="checklist", label=label, answer=" || ".join(picked))
            return "||".join(picked) or None

        # He has no middle name and nobody referred him: a model has nothing to add.
        if not question.options and re.search(
                r"^\W*(?:middle (?:name|initial)|if referred|name of (?:the )?(?:employee|person) who referred"
                r"|who referred you|referral name|referred by)\b", label, re.I):
            return "N/A" if question.required else None

        threshold = self._year_threshold_answer(label, question)
        if threshold is not None:
            obs.event("answer.resolved", source="year_threshold", label=label, answer=threshold)
            return threshold

        # Bazı cevaplar kullanıcı tarafından sabit olarak tanımlandı.
        # Bunları eski/yanlış DB kayıtlarından önce uygula.
        fixed = self._fixed_global_answer(
            label,
            question,
        )
        if fixed is not None:
            obs.event("answer.resolved", source="fixed_global", label=label, answer=fixed)
            return fixed

        # A FACT THE APPLICANT RECORDED BEATS A REMEMBERED ANSWER.
        #
        # The disability dropdown on a UKG form took "I do not want to answer"
        # again -- not from policy, from memory: that is what earlier runs had
        # stored for this question, and the learned lookup below runs before
        # any of the demographic rules. Their profile now says the applicant has no
        # disability, and the profile is the authority for a fact about them.
        # Criminal record and "are you related to anyone who works here" are
        # not demographics at all and would never have reached those rules.
        stated = self._stated_demographic_answer(label, question.options)
        if stated:
            obs.event(
                "answer.resolved",
                source="demographic_profile",
                label=label,
                answer=stated,
            )
            return stated

        saved = self._find_scoped_answer(
            question=question,
            job=job,
            question_key=question_key,
            normalized_question=normalized,
        )
        if saved is not None:
            if self._stored_answer_fits(saved, label, question):
                obs.event(
                    "answer.resolved",
                    source="saved_scoped",
                    label=label,
                    answer=saved,
                    question_key=question_key,
                )
                return saved
            # A remembered answer that cannot satisfy this question is worse
            # than none: it gets typed in, the site rejects it in red, and the
            # run carries on believing the field is answered.
            #
            # Captured case: "Hany ev tapasztalatod van Oracle es Linux
            # teruleten?" (how many years) was answered from memory with "Yes"
            # and the form replied "Enter a decimal number larger than 0.0".
            obs.event(
                "answer.rejected_stored",
                level="WARNING",
                label=label,
                rejected=saved,
                reason="stored answer does not fit this question shape",
            )
            print(
                f"    DB cevabi yok sayildi (soruya uymuyor): "
                f"{str(label)[:56]} <- {str(saved)[:32]!r}"
            )

        preset = self._preset_answer(
            label,
            question,
            job,
        )
        if preset is not None:
            compatible = self._compatible_answer(
                str(preset),
                question,
            )
            # A PRESET ANSWERS THE QUESTION, NOT THE BOX. The legal presets
            # produce one word because that is what a yes/no control takes;
            # typed into "... authorized to work there? (If you require
            # sponsorship, please provide a brief explanation.)" the same word
            # answers nothing and, on a compound question, says the opposite
            # of what the applicant means. The prose routes write it properly.
            if compatible is not None and self._bare_boolean_in_prose_box(
                compatible, question, label
            ):
                obs.event(
                    "answer.rejected_preset",
                    level="WARNING",
                    label=label,
                    rejected=compatible,
                    reason="explanation box needs prose, not a yes/no token",
                )
                compatible = None
            if compatible is not None:
                obs.event(
                    "answer.resolved", source="preset", label=label, answer=compatible
                )
                return compatible

        if self._is_experience_question(label) and not self._wants_prose(
            question, label
        ):
            experience = self._experience_answer(
                question,
                job,
            )
            obs.event(
                "answer.resolved", source="experience", label=label, answer=experience
            )
            return experience

        # Eski tek-cevaplı tabloyu otomatik cevap olarak değil,
        # yalnızca öneri olarak kullan. Böylece eski son-cevap-kazanır
        # kayıtları yanlış ilanda sessizce uygulanmaz.
        suggested: str | None = None
        legacy = self.db.get_question_answer(
            normalized
        )
        if legacy:
            suggested = self._compatible_answer(
                str(legacy["answer"]),
                question,
            )

        if self._is_optional_demographic(label):
            if not question.required:
                return None
            # A REQUIRED demographic is an American form: EEO race/gender,
            # protected-veteran status and the federal disability section are
            # on nearly every US application. Each one offers an explicit
            # non-disclosure choice, which is the whole point of the section --
            # taking it beats stopping the run to ask a human for an identity
            # fact the applicant is entitled not to give.
            declined = self._declined_demographic_option(question.options)
            if declined:
                obs.event(
                    "answer.resolved",
                    source="demographic_decline",
                    label=label,
                    answer=declined,
                )
                return declined

        # Reaching here means nothing deterministic matched and the run is
        # about to block on a console prompt. That is the single most expensive
        # outcome for the user, so it is worth a WARNING of its own.
        obs.event(
            "answer.asking_user",
            level="WARNING",
            label=label,
            kind=question.field_type,
            required=question.required,
            suggested=suggested,
            options=list(question.options or [])[:20],
        )
        asked = self._ask_user(
            question,
            job,
            suggested=suggested,
        )
        obs.event("answer.resolved", source="ask_path", label=label, answer=asked)
        return asked

    def _fixed_global_answer(
        self,
        label: str,
        question: Question,
    ) -> str | None:
        q = normalize_text(label)

        yes_no = {normalize_text(str(o)) for o in question.options}
        yes_no = bool(yes_no) and yes_no <= {"yes", "no", "evet", "hayir", "hayır"}

        # A YEARS THRESHOLD IS A RECORD. "Do you have 6+ years of professional
        # ... experience?" went to a model, which said Yes over a record of
        # three (Sezzle, 2026-12-25; caught before Submit).
        threshold = re.search(r"(\d{1,2})\s*(?:\+|plus|or more|ve üzeri)?\s*(?:years?|yrs?|yıl)\b", q)
        if yes_no and threshold and applicant.total_years() and int(threshold.group(1)) > applicant.total_years():
            return self._compatible_answer("No", question) or self._compatible_answer("Hayır", question)

        # The GPA is given only where the form demands it, from the profile.
        gpa = str(applicant.preference("gpa_if_required", "") or "").strip()
        if gpa and question.options and re.search(r"\bgpa\b|grade point average|not ortalama", q):
            for row in question.options:
                nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", row)]
                if nums and nums[0] <= float(gpa) <= nums[-1]:
                    return row

        # Genel toplam iş tecrübesi. Teknoloji/beceri özelindeki
        # "How many years ... with X?" sorularına uygulanmaz.
        total_work_markers = (
            "how many year of working experience do you have",
            "how many years of working experience do you have",
            "how many years of work experience do you have",
            "how many years of professional experience do you have",
            "total years of work experience",
            "total years of professional experience",
        )
        skill_specific = self._contains_any(
            q,
            (
                " with ",
                " in ",
                " using ",
                " managing ",
                " working with ",
            ),
        )
        if any(marker in q for marker in total_work_markers) and not skill_specific:
            return self._compatible_answer(
                "3",
                question,
            )

        # "Do you have any concerns with X?" asks about the OBJECTION, not
        # about X. The external engine answered two of them "Yes" on a live
        # form -- an applicant objecting to the job's own terms -- because the
        # words inside the question (an on-site schedule, a background
        # investigation) carried the meaning. An applicant who is applying has
        # no concerns.
        if self._contains_any(
            q,
            (
                "any concerns",
                "have concerns",
                "any objection",
                "any objections",
                "any issues with",
                "any problem with",
                "any problems with",
                "any hesitation",
                "any reservations",
            ),
        ):
            return self._compatible_answer("No", question)

        # "When can you start? (weeks)": the unit asks for a count. A person
        # who starts immediately writes 0 in any unit.
        if (
            not question.options
            and int(self.profile.get("notice_period_days", 0) or 0) == 0
            and re.search(r"\b(when|how soon)\b.*\bstart\b.*\b(weeks?|days?|months?)\b", q)
        ):
            return self._compatible_answer("0", question)

        # Notice period her zaman gün cinsinden 0 olarak cevaplanır.
        if self._contains_any(
            q,
            (
                "notice period",
                "kündigungsfrist",
                "opzegtermijn",
            ),
        ):
            return self._compatible_answer(
                "0",
                question,
            )

        return None

    def _find_scoped_answer(
        self,
        *,
        question: Question,
        job: JobContext,
        question_key: str,
        normalized_question: str,
    ) -> str | None:
        find_variants = getattr(
            self.db,
            "find_answer_variants",
            None,
        )

        if callable(find_variants):
            scopes = self._scope_candidates(job)
            variants = find_variants(
                question_key=question_key,
                normalized_question=normalized_question,
                field_type=question.field_type,
                options=question.options,
                scopes=scopes,
            )

            for row in variants:
                compatible = self._compatible_answer(
                    str(row["answer"]),
                    question,
                )
                if compatible is None:
                    continue

                mark_used = getattr(
                    self.db,
                    "mark_answer_variant_used",
                    None,
                )
                if callable(mark_used):
                    mark_used(int(row["id"]))

                print(
                    "      DB cevabı: "
                    f"{compatible} "
                    f"[{row['scope_type']}:"
                    f"{row['scope_value']}]"
                )
                return compatible

        for key in (question_key, normalized_question):
            saved = self.db.get_question_answer(key)
            if not saved:
                continue

            compatible = self._compatible_answer(
                str(saved["answer"]),
                question,
            )
            if compatible is None:
                continue

            print(
                "      DB cevabı: "
                f"{compatible} [GLOBAL]"
            )
            return compatible

        return None

    def _scope_candidates(
        self,
        job: JobContext,
    ) -> list[tuple[str, str]]:
        candidates: list[tuple[str, str]] = [
            ("JOB", job.job_id),
        ]

        company = normalize_text(job.company)
        if company:
            candidates.append(
                ("COMPANY", company)
            )

        country = self._country_key(
            job.location
        )
        if country:
            candidates.append(
                ("COUNTRY", country)
            )

        candidates.append(
            ("GLOBAL", "*")
        )
        return candidates

    @staticmethod
    def _country_key(location: str) -> str:
        value = normalize_text(location)
        aliases: tuple[
            tuple[str, tuple[str, ...]],
            ...
        ] = (
            ("belgium", ("belgium", "belgie", "belgique", "belgien")),
            ("netherlands", ("netherlands", "nederland", "holland")),
            ("ireland", ("ireland", "eire")),
            ("united kingdom", (
                "united kingdom", "england", "scotland",
                "wales", "northern ireland", "uk",
            )),
            ("germany", ("germany", "deutschland", "allemagne")),
            ("italy", ("italy", "italia", "italie")),
            ("france", ("france", "frankreich")),
            ("spain", ("spain", "españa", "espana")),
            ("portugal", ("portugal",)),
            ("austria", ("austria", "österreich", "osterreich")),
            ("switzerland", ("switzerland", "schweiz", "suisse")),
            ("luxembourg", ("luxembourg", "luxemburg")),
            ("poland", ("poland", "polska")),
            ("czechia", ("czechia", "czech republic", "cesko")),
            ("hungary", ("hungary", "magyarorszag")),
            ("romania", ("romania", "românia")),
            ("denmark", ("denmark", "danmark")),
            ("sweden", ("sweden", "sverige")),
            ("norway", ("norway", "norge")),
            ("finland", ("finland", "suomi")),
            ("estonia", ("estonia", "eesti")),
            ("latvia", ("latvia", "latvija")),
            ("lithuania", ("lithuania", "lietuva")),
            ("greece", ("greece", "hellas")),
            ("croatia", ("croatia", "hrvatska")),
            ("slovenia", ("slovenia", "slovenija")),
            ("slovakia", ("slovakia", "slovensko")),
            ("bulgaria", ("bulgaria",)),
            ("cyprus", ("cyprus", "kypros")),
            ("malta", ("malta",)),
            ("turkey", ("turkey", "türkiye", "turkiye")),
            ("united arab emirates", ("united arab emirates", "uae", "dubai", "abu dhabi", "sharjah")),
        )

        padded = f" {value} "
        for country, names in aliases:
            for name in names:
                normalized_name = normalize_text(name)
                if (
                    f" {normalized_name} "
                    in padded
                ):
                    return country
        return ""

    @staticmethod
    def _compatible_answer(
        answer: str,
        question: Question,
    ) -> str | None:
        if question.field_type in {
            "number",
            "numeric",
        }:
            candidate = answer.strip().replace(",", ".")
            try:
                float(candidate)
            except ValueError:
                return None
            return candidate

        # "When can you start? (weeks)" took the stored "Yes" of "Can you
        # start immediately?". A question that asks when or how much is never
        # answered with a bare Yes/No.
        if not question.options and answer.strip().casefold() in {
            "yes", "no", "evet", "hayır", "hayir", "true", "false",
        } and re.match(
            r"\s*(when|how (many|much|long|soon)|ne zaman|kaç|ne kadar)\b",
            str(question.label or ""),
            re.I,
        ):
            return None

        if question.options:
            return find_option(
                answer,
                question.options,
            )

        return answer

    def _country_salary(
        self,
        job: JobContext,
        *,
        annual: bool,
        hourly: bool = False,
        monthly: bool = False,
        label: str = "",
    ) -> str | None:
        """The pay figure for THIS role's country, in the currency ASKED FOR.

        config.json held one EUR pair, so a Prague role and a Madrid role were
        both offered 34800 EUR. The external engine has had a per-country table
        since V74; both engines now read it from app/country_pay.py, so
        editing a country's figure reaches both paths.

        A location that does not resolve to exactly one country keeps the
        config figures - nothing regresses where the country is unknown.

        The table is denominated in each country's own currency, which is right
        for a bare numeric field and wrong the moment the question names a
        currency of its own. Observed: a Poland role asked for a monthly figure
        "(in EUR)" and received 7500, the PLN policy number, which reads as
        roughly four times the intended ask. When the question names a currency
        the figure is converted; when it names one that cannot be converted,
        this returns None so the question falls through to the AI or to the
        user. Declining to answer costs one prompt. Answering in the wrong
        currency misstates the applicant's terms to a real employer.
        """
        from app.country_pay import (
            annual_for,
            convert,
            currency_in_question,
            hourly_from_annual,
            monthly_from_annual,
            published_band,
            resolve_country,
            round_for_period,
        )

        period = "hourly" if hourly else ("annual" if annual else "monthly")

        # A North American card names a province far more often than a
        # country ("Vancouver, BC"), and the search the applicant is
        # running ("Jobs in Canada") settles what is left. Read in that
        # order; a bare "(Remote)" names no country at all.
        country = resolve_country(
            job.location,
            getattr(job, "search_location", ""),
        )
        if not country:
            annual_amount = int(self.rules["salary_annual_eur"])
            currency = "EUR"  # the config keys are EUR by name
            amount = (
                annual_amount if annual
                else hourly_from_annual(annual_amount, currency) if hourly
                else int(self.rules["salary_monthly_eur"])
            )
        else:
            amount, currency = annual_for(
                country, role=job.title, location=job.location
            )
            # NO PERIOD NAMED: THE MARKET'S OWN HABIT, as the external engine
            # reads it (option_matching._MONTHLY_NORM_CURRENCIES). Toronto's
            # "Desired salary" got 5650 CAD -- a monthly figure where every
            # Canadian recruiter reads a yearly one.
            if not (annual or hourly or monthly):
                from app.external.local_engine.ai.option_matching import _MONTHLY_NORM_CURRENCIES

                if str(currency or "").upper() not in _MONTHLY_NORM_CURRENCIES:
                    annual = True
                    period = "annual"

        # The country's own currency settles a bare "$": on a Toronto form it
        # means CAD, and converting the CAD policy figure to USD would
        # understate the ask by a third.
        wanted = currency_in_question(label, local_currency=currency)

        # CONVERT FIRST, THEN TAKE THE PERIOD -- which is the order the
        # external engine already uses, and the reason matters.
        #
        # Deriving the period locally rounds twice: Poland's annual becomes a
        # monthly PLN figure snapped to a 100-zloty step, and that already
        # rounded number is then converted and rounded AGAIN in euros. The
        # zloty step has no meaning once the answer is denominated in euros,
        # and the two engines drifted apart because of it -- 2300 here against
        # 2250 there for the same question. They agreed at the old table value
        # only by coincidence; raising the figures exposed it.
        if country and wanted and wanted != currency:
            converted = convert(amount, currency, wanted)
            if converted is not None:
                # Rounded as the external engine rounds it (50000, not 49959).
                amount, currency = round_for_period(converted, wanted, "annual"), wanted
                wanted = ""

        if country:
            if hourly:
                amount = hourly_from_annual(amount, currency)
            elif not annual:
                amount = monthly_from_annual(amount, currency)

        # The employer's own published range outranks the policy table, and
        # the answer is its FLOOR: the lowest figure the employer has already
        # said it pays (the applicant's standing rule).
        if not wanted or wanted == currency:
            try:
                from app import job_corpus

                advert = job_corpus.description_for(job.job_id)
            except Exception:  # noqa: BLE001 - the policy figure stands
                advert = ""
            band = published_band(advert, currency, period)
            if band:
                # Floor of the band, but not below the work-permit figure
                # while the band reaches it (user, 2026-11-16).
                in_band = max(band[0], min(amount, band[1]))
                obs.event(
                    "salary.published_band",
                    label=label,
                    period=period,
                    currency=currency,
                    band_low=band[0],
                    band_high=band[1],
                    policy=amount,
                    answer=in_band,
                )
                amount = in_band

        if wanted and wanted != currency:
            converted = convert(amount, currency, wanted)
            if converted is None:
                obs.event(
                    "salary.currency_unsupported",
                    level="WARNING",
                    label=label,
                    policy_amount=amount,
                    policy_currency=currency,
                    asked_currency=wanted,
                )
                print(
                    f"      maaş: soru {wanted} istiyor, politika {currency}; "
                    "çevrilemedi, cevap üretilmiyor"
                )
                return None
            amount = round_for_period(converted, wanted, period)
            obs.event(
                "salary.converted",
                label=label,
                country=country or "unknown",
                policy_currency=currency,
                asked_currency=wanted,
                amount=amount,
                period=period,
            )
            print(
                "      maaş politikası: "
                f"{country or 'varsayılan'} -> {amount} {wanted} "
                f"({_PERIOD_TR[period]}; {currency}'den çevrildi)"
            )
            return str(amount)

        obs.event(
            "salary.answered",
            label=label,
            country=country or "unknown",
            currency=currency,
            amount=amount,
            period=period,
            asked_currency=wanted or None,
        )
        print(
            "      maaş politikası: "
            f"{country or 'varsayılan'} -> {amount} {currency} "
            f"({_PERIOD_TR[period]})"
        )
        return str(amount)

    @staticmethod
    def _application_source_option(question: Question) -> str:
        """LinkedIn, in whatever wording this particular list offers it.

        Every one of these forms is reached through LinkedIn Easy Apply, so
        the honest answer is always the same; only the label changes.
        """
        wanted = ("linkedin", "linked in")
        for option in list(question.options or []):
            if any(w in normalize_text(option) for w in wanted):
                return str(option)
        # A list with no LinkedIn row is answered by whoever knows the site,
        # not by picking the least wrong neighbour.
        return "" if question.options else "LinkedIn"

    @staticmethod
    def _worked_for_company(company: str) -> bool | None:
        """Has the applicant ever worked for this employer?

        None when the record cannot answer -- an empty company name or no work
        history at all -- so the caller falls through instead of declaring
        something it does not know.
        """
        wanted = normalize_text(company)
        if not wanted:
            return None
        try:
            from app.easy_ai import _applicant_profile

            history = list(_applicant_profile().get("work_experience") or [])
        except Exception:  # noqa: BLE001 - no record, no declaration
            return None
        if not history:
            return None

        employers = [
            normalize_text(str(entry.get("company") or ""))
            for entry in history
            if isinstance(entry, dict)
        ]
        employers = [name for name in employers if name]
        if not employers:
            return None

        # A first word is enough to recognise an employer the applicant has
        # actually worked for, and short enough not to collide: "Contoso"
        # matches "Contoso A.S.".
        for name in employers:
            head = name.split()[0]
            if len(head) >= 4 and (head in wanted or wanted.split()[0] == head):
                return True
        return False

    def _preset_answer(
        self,
        label: str,
        question: Question,
        job: JobContext,
    ) -> str | None:
        q = normalize_text(label)

        # LinkedIn used to prefill the phone from the account; since 2026-09 the
        # contact step can arrive with "Mobile phone number" empty and Next
        # then refuses to move. The country code is its own select, so the box
        # takes the national number.
        if "country code" not in q and any(x in q for x in ("phone number", "mobile phone")):
            try:
                from app.easy_ai import _applicant_profile

                phone = str((_applicant_profile().get("personal") or {}).get("phone") or "")
            except Exception:  # noqa: BLE001 - no record, no answer
                phone = ""
            return re.sub(r"\D", "", phone) or None
        # The email is a select of the account's own addresses, already set.
        if any(x in q for x in ("email address", "e posta")):
            return None

        # How the applicant came across this posting. The bot is applying
        # through LinkedIn Easy Apply, so this is a fact about the run, not a
        # question anyone needs to guess at -- it was reaching the model, which
        # correctly refused to invent one, and then stopping the run.
        if self._contains_any(q, self.APPLICATION_SOURCE_MARKERS):
            source = self._application_source_option(question)
            if source:
                return source

        # A connection inside the hiring company. The applicant has none, at
        # any employer, and said so.
        if self._contains_any(q, self.COMPANY_CONNECTION_MARKERS):
            return "No"

        # Worked here before? Only the applicant's own work history can answer
        # that, and it is a false declaration either way round.
        if self._contains_any(q, self.FORMER_EMPLOYEE_MARKERS):
            worked_here = self._worked_for_company(job.company)
            if worked_here is not None:
                return "Yes" if worked_here else "No"

        # Willing to supply references LATER. Naming them is a private detail
        # and still goes to the applicant.
        if self._contains_any(q, self.REFERENCE_WILLINGNESS_MARKERS) and (
            self._contains_any(q, ("reference", "referee", "referans"))
        ):
            return "Yes"

        if self._contains_any(q, self.SALARY_MARKERS):
            if self._contains_any(q, self.SALARY_DAILY_MARKERS):
                return None
            return self._country_salary(
                job,
                annual=self._contains_any(q, self.SALARY_ANNUAL_MARKERS),
                hourly=self._contains_any(q, self.SALARY_HOURLY_MARKERS),
                monthly=self._contains_any(q, self.SALARY_MONTHLY_MARKERS),
                label=label,
            )

        if self._contains_any(q, ("english level", "english proficiency", "level of english", "proficiency in english", "english language proficiency", "englischkenntnisse")):
            if self._uses_cefr_options(question.options):
                return str(self.profile.get("english_cefr_level", self.profile["english_level"]))
            return self.profile["english_level"]

        if self._contains_any(q, ("german level", "german proficiency", "level of german", "proficiency in german", "german language proficiency", "deutschkenntnisse")):
            if self._uses_cefr_options(question.options):
                return str(self.profile.get("german_cefr_level", self.profile["german_level"]))
            return self.profile["german_level"]

        if self._contains_any(q, ("remote work", "work remotely", "remote position", "remote role", "remote setting")):
            return "Yes" if self.profile["remote_work"] else "No"

        if self._contains_any(q, ("hybrid work", "hybrid position", "hybrid role", "hybrid setting")):
            return "Yes" if self.profile["hybrid_work"] else "No"

        if self._contains_any(q, ("on site", "onsite", "on-site", "work from office", "office based")):
            return "Yes" if self.profile["onsite_work"] else "No"

        if self._contains_any(q, ("willing to travel", "travel for work", "business travel", "reisebereitschaft")):
            return "Yes" if self.profile["willing_to_travel"] else "No"

        if self._contains_any(q, ("willing to relocate", "open to relocation", "relocate", "umzugsbereit")):
            return "Yes" if self.profile["willing_to_relocate"] else "No"

        if self._contains_any(q, ("when can you start", "available to start", "start date", "earliest start", "availability to start")):
            return self.profile["relocation_availability"]

        if self._contains_any(q, ("notice period", "kündigungsfrist", "opzegtermijn")):
            return str(self.profile.get("notice_period_days", 0))

        if self._contains_any(q, ("driving licence", "driving license", "driver s license", "driver license", "führerschein")):
            return "Yes" if self.profile["driving_license"] else "No"

        # Asked BEFORE both of them: a named citizenship is answered from the
        # passport the applicant has, never from the permit the applicant needs.
        citizenship_answer = self._claimed_citizenship_answer(label)
        if citizenship_answer:
            return citizenship_answer

        # Asked BEFORE work authorization: "do you require a work permit" and
        # "are you authorized to work" share their vocabulary and have
        # opposite answers.
        if self._asks_whether_a_permit_is_needed(label):
            return "No" if applicant.no_permit_needed_at(job.location) else "Yes"

        if self._contains_any(
            q,
            (
                "legally authorized to work",
                "authorised to work",
                "authorization to work",
                "right to work",
                "work permit for this country",
                "work authorization",
                # North American wordings. An American or Canadian form rarely
                # says "authorized to work": it asks whether you are entitled
                # to work, or whether you are a citizen or permanent resident.
                # Same question, same answer, from the same rule below.
                "legally entitled to work",
                "entitled to work",
                "legal right to work",
                "lawfully authorized to work",
                "legally able to work",
                "citizen or permanent resident",
                "permanent resident",
            ),
        ):
            return "Yes" if applicant.no_permit_needed_at(job.location) else "No"

        if self._contains_any(
            q,
            (
                "require sponsorship",
                "need sponsorship",
                "visa sponsorship",
                "sponsor your work permit",
                "immigration sponsorship",
                "visumsponsoring",
                "sponsoring nodig",
                "werkvergunning sponsoren",
                "parrainage de visa",
                "sponsorizzazione del visto",
                "patrocinio de visa",
                # US forms name the petition rather than the word sponsorship.
                # normalize_text strips the hyphen, so "H-1B" arrives "h 1b".
                "h 1b",
                "h1b",
                "employment visa status",
            ),
        ):
            return "No" if applicant.no_permit_needed_at(job.location) else "Yes"

        # Hollanda/Felemenkçe, Fransızca, Almanca, İtalyanca ve İspanyolca
        # çalışma izni ifadeleri.
        if self._contains_any(
            q,
            (
                "wettelijk bevoegd om",
                "gerechtigd om",
                "recht om te werken",
                "werkvergunning",
                "arbeidsvergunning",
                "autorisé à travailler",
                "autorisee a travailler",
                "autorisé a travailler",
                "berechtigt in",
                "arbeitserlaubnis",
                "autorizzato a lavorare",
                "autorizada a trabajar",
                "autorizado a trabajar",
            ),
        ):
            return "Yes" if applicant.no_permit_needed_at(job.location) else "No"

        # İş sözleşmesi / bordrolu çalışma / freelance olmama soruları.
        if self._contains_any(
            q,
            (
                "job in loondienst",
                "beschikbaar in loondienst",
                "op zoek naar een job in loondienst",
                "geen freelance",
                "vast dienstverband",
                "arbeidsovereenkomst",
                "contrat à durée indéterminée",
                "contrat a duree indeterminee",
                "cdi",
                "permanent employment",
                "direct employment",
                "full time employment contract",
                "not freelance",
                "kein freelance",
                "festanstellung",
                "contratto a tempo indeterminato",
                "empleo por cuenta ajena",
                "contrato indefinido",
            ),
        ):
            return "Yes"

        return None

    def _ai_experience_years(self, question: Question, job: JobContext) -> float | None:
        """One AI attempt at a "how many years of X" figure. None means ask."""
        try:
            from app.easy_ai import suggest_answer

            raw = suggest_answer(
                label=question.label,
                field_type="number",
                options=None,
                profile=dict(self.profile or {}),
                company=str(job.company or ""),
                title=role_title(str(job.title or "")),
                location=str(job.location or ""),
            )
        except Exception:  # noqa: BLE001 - AI is optional, the prompt still works
            return None
        found = re.findall(r"[0-9]+(?:[.,][0-9]+)?", str(raw or ""))
        if not found:
            return None
        try:
            years = float(found[0].replace(",", "."))
        except ValueError:
            return None
        # A figure outside this range is a misread, not an estimate.
        if not 0.0 <= years <= 15.0:
            return None
        return min(years, MAX_EXPERIENCE_YEARS)

    def _year_threshold_answer(self, label: str, question: Question) -> str | None:
        """Yes/No to "3+ years administering F5 BIG-IP": a record, not a stance.

        The model claimed three years of F5, AWS networking and FortiGate on
        one form (Infojini, 2026-12-28).
        """
        if not is_yes_no_options(list(question.options or [])):
            return None
        found = re.search(r"(\d+)\s*(?:\+|or more|plus)?\s*(?:-\s*\d+\s*)?(?:years?|yrs?)\b", label, re.I)
        if not found or re.search(r"\b(?:age|old)\b|how many", label, re.I):
            return None
        need = float(found.group(1))
        years = applicant._group("skills_years") or {}
        total = max([float(v) for v in years.values()] or [0.0])
        have = self._recorded_skill_years(label)
        if have is None and need >= 3:
            from app.easy_ai import _unrecorded_tools, unrecorded_names

            if unrecorded_names(label) or _unrecorded_tools(label, " ".join(str(n).replace("_", " ") for n in years)):
                have = 0.0
        if have is None and need <= total:
            return None
        return find_option("Yes" if (have or 0.0) >= need else "No", question.options)

    def _recorded_skill_years(self, label: str) -> float | None:
        """Years of the first recorded skill the question names.

        "How many total years of DevOps / SRE experience" and "OpenShift
        Container Platform (OCP) alanında kaç yıl" missed the stored "devops"
        and "openshift" rows, and a model guessed 3 for both (2026-12-25).
        """
        q = normalize_text(label)
        # Managing people is a record, and none is recorded: "years of
        # Management experience" was guessed as 2 (2026-12-28).
        if re.search(r"years? of (?:people |team |staff |line )?(?:management|managerial|leadership) experience"
                     r"|\b(?:people|team|staff|line) management\b", q):
            return 0.0
        # "SAP Cloud Platform" matched the recorded "cloud"; no SAP is recorded.
        if re.search(r"\bsap\b", q):
            return 0.0
        # The generic word for the recorded hypervisors ("Virtual Machines": 0).
        if re.search(r"virtual machine|virtuali[sz]ation|hypervisor", q):
            q += " vmware"
        hits = []
        for name, years in (applicant._group("skills_years") or {}).items():
            spoken = normalize_text(str(name).replace("_", " "))
            found = re.search(rf"(?<!\w){re.escape(spoken)}(?!\w)", q) if len(spoken) > 2 else None
            if found:
                hits.append((found.start(), -len(spoken), float(years)))
        return min(hits)[2] if hits else None

    def _experience_answer(self, question: Question, job: JobContext) -> str:
        extracted_skill = self._extract_skill(question.label)
        skill_key = canonical_skill_key(extracted_skill)
        skill_display = canonical_skill_display(skill_key, extracted_skill)

        if not skill_key:
            return self._ask_user(question, job)

        # The profile's own years first: the skills table also holds model
        # guesses ("python" 3 over a recorded 2; "Cloud Deneyimi" 3).
        recorded = self._recorded_skill_years(question.label)
        if recorded is None and self._asks_year_count(question.label):
            # Years with a product no record names are none: "SAP Cloud
            # Platform" went in as 2 (Systematix, 2026-12-28).
            from app.easy_ai import unrecorded_names

            if unrecorded_names(question.label):
                recorded = 0.0
        skill = {"years": recorded} if recorded is not None else self.db.get_skill(skill_key)
        if skill is None:
            # Çoktan seçmeli bir tecrübe sorusuysa kullanıcıya gerçek
            # seçenekleri göster. Sayısal yıl sorusuna çevrilmez.
            if question.options:
                return self._ask_user(
                    question,
                    job,
                )

            # A years-of-experience question never reached the AI: it went
            # straight to this prompt, so every unfamiliar technology stopped
            # the run. Ask once, exactly like any other unknown question.
            suggested = self._ai_experience_years(question, job)
            if suggested is not None:
                self.db.set_skill(skill_key, skill_display, suggested)
                print(
                    f"      [EASY-AI] {skill_display}: {suggested:g} yil "
                    "(AI tahmini, DB'ye yazildi)"
                )
                ai_answer = self._derive_experience_answer(question, suggested)
                ai_matched = find_option(ai_answer, question.options)
                if question.options and ai_matched is None:
                    return self._ask_user(question, job, suggested=ai_answer)
                return ai_matched if ai_matched is not None else ai_answer

            print("\n" + "=" * 72)
            print("YENİ TECRÜBE SORUSU")
            print(f"Şirket   : {job.company or '-'}")
            print(f"Pozisyon : {job.title or '-'}")
            print(f"Soru     : {question.label}")
            print(f"Beceri   : {skill_display}")
            print(
                "Bu beceri için toplam deneyim yılını yaz. "
                "Örnek: 0, 0.5, 2"
            )
            years = self._read_number(
                "Deneyim yılı: "
            )
            self.db.set_skill(
                skill_key,
                skill_display,
                years,
            )
        else:
            years = float(skill["years"])

        answer = self._derive_experience_answer(question, years)
        matched = find_option(answer, question.options)
        if question.options and matched is None:
            return self._ask_user(question, job, suggested=answer)
        return matched if matched is not None else answer

    def _derive_experience_answer(self, question: Question, years: float) -> str:
        # Başvuranın beyanı hiçbir beceride 3 yılı aşmaz. Kayıtta 5-6 yıl
        # duran eski satırlar formlara olduğu gibi yazılıyordu.
        years = min(float(years), MAX_EXPERIENCE_YEARS)
        q = normalize_text(question.label)
        threshold_match = re.search(
            r"(?:at least|minimum(?: of)?|more than|over)\s*(\d+(?:[.,]\d+)?)\s*years?",
            q,
        )
        if threshold_match:
            threshold = float(threshold_match.group(1).replace(",", "."))
            return "Yes" if years >= threshold else "No"

        if (
            question.field_type in {"number", "numeric"}
            or self._asks_year_count(question.label)
            or self._contains_any(
                q,
                (
                    "how many years", "number of years", "years of experience",
                    "wie viele jahre", "hoeveel jaar", "combien d années",
                    "combien d annees", "cuántos años", "cuantos anos",
                    "quanti anni",
                ),
            )
        ):
            return str(int(years)) if years.is_integer() else str(years).rstrip("0").rstrip(".")

        if is_yes_no_options(question.options) or self._contains_any(
            q,
            ("do you have", "have you", "are you experienced", "experience with"),
        ):
            return "Yes" if years > 0 else "No"

        return str(int(years)) if years.is_integer() else str(years)

    def _semantic_key(
        self,
        label: str,
        question: Question | None = None,
    ) -> str:
        q = normalize_text(label)
        prose_probe = question or Question(label=label, field_type="", options=[])

        # Aynı teknoloji farklı dilde veya farklı cümleyle sorulsa bile
        # tek global kategoriye bağlanır.
        extracted_skill = self._extract_skill(label)
        skill_key = canonical_skill_key(extracted_skill)

        technical_markers = (
            "experience",
            "work experience",
            "background",
            "knowledge",
            "proficiency",
            "familiar",
            "worked with",
            "years",
            "ervaring",
            "werkervaring",
            "erfahrung",
            "expérience",
            "experiencia",
            "esperienza",
            "deneyim",
            "tecrübe",
        )

        if (
            skill_key
            and not self._contains_any(q, self.SALARY_MARKERS)
            and not self._contains_any(q, self.LEGAL_STATUS_MARKERS)
            # "Have you ever been employed by Cornerstone Building Brands or
            # any of its affiliated Brands (Mitten, Ply Gem Canada, TruBilt
            # Doors, North Star Windows, ...)?" was filed under
            # semantic::skill::windows_server -- because the company is called
            # North Star WINDOWS -- and answered "Yes" from the applicant's
            # Windows Server experience. A question about the employer is
            # never a question about a technology.
            and not self._wants_prose(prose_probe, label)
            and not self._contains_any(q, self.FORMER_EMPLOYEE_MARKERS)
            and not self._contains_any(q, self.COMPANY_CONNECTION_MARKERS)
            and not self._contains_any(q, self.APPLICATION_SOURCE_MARKERS)
            # "Do you have the following license or certification: Cisco
            # Routing and Switching Field Specialist" was filed under
            # semantic::skill::routers_switches and answered "Yes" from
            # switching experience. A certificate is a record, not a skill.
            and not re.search(r"certif|zertifi|sertifika|certyfik|certificaat", q)
        ) and (
            self._is_experience_question(label)
            or any(marker in q for marker in technical_markers)
            or any(
                normalize_text(alias) in q
                for aliases in TECH_SKILL_ALIASES.values()
                for alias in aliases
            )
        ):
            return f"skill::{skill_key}"

        # Pay is classified with exactly the markers the preset uses, so the
        # key and the figure can never disagree. The period markers are only
        # consulted once a pay marker has matched: "al ano" on its own means
        # nothing, inside a pay question it means the year.
        if self._contains_any(q, self.SALARY_MARKERS):
            if self._contains_any(q, self.SALARY_DAILY_MARKERS):
                return "salary_daily"
            if self._contains_any(q, self.SALARY_HOURLY_MARKERS):
                return "salary_hourly"
            if self._contains_any(q, self.SALARY_ANNUAL_MARKERS):
                return "salary_annual"
            return "salary_monthly"

        groups: tuple[
            tuple[str, tuple[str, ...]],
            ...
        ] = (
            (
                "work_authorization",
                (
                    "legally authorized to work",
                    "authorised to work",
                    "authorization to work",
                    "legally entitled to work",
                    "entitled to work",
                    "legal right to work",
                    "citizen or permanent resident",
                    "permanent resident",
                    "right to work",
                    "work permit",
                    "wettelijk bevoegd om",
                    "gerechtigd om",
                    "recht om te werken",
                    "werkvergunning",
                    "arbeidsvergunning",
                    "autorisé à travailler",
                    "autorisee a travailler",
                    "berechtigt in",
                    "arbeitserlaubnis",
                    "autorizzato a lavorare",
                    "autorizado a trabajar",
                ),
            ),
            (
                "visa_sponsorship",
                (
                    "require sponsorship",
                    "need sponsorship",
                    "visa sponsorship",
                    "h 1b",
                    "h1b",
                    "employment visa status",
                    "sponsor your work permit",
                    "visumsponsoring",
                    "sponsoring nodig",
                    "parrainage de visa",
                    "sponsorizzazione del visto",
                    "patrocinio de visa",
                ),
            ),
            (
                "employee_contract",
                (
                    "job in loondienst",
                    "beschikbaar in loondienst",
                    "geen freelance",
                    "vast dienstverband",
                    "cdi",
                    "permanent employment",
                    "direct employment",
                    "not freelance",
                    "festanstellung",
                    "contratto a tempo indeterminato",
                    "contrato indefinido",
                ),
            ),
            (
                "english_level",
                (
                    "english level",
                    "english proficiency",
                    "level of english",
                    "proficiency in english",
                    "englischkenntnisse",
                ),
            ),
            (
                "german_level",
                (
                    "german level",
                    "german proficiency",
                    "level of german",
                    "proficiency in german",
                    "deutschkenntnisse",
                ),
            ),
            (
                "remote_work",
                (
                    "remote work",
                    "work remotely",
                    "remote setting",
                    "thuiswerken",
                ),
            ),
            (
                "hybrid_work",
                (
                    "hybrid work",
                    "hybrid setting",
                    "hybride werken",
                ),
            ),
            (
                "onsite_work",
                (
                    "on site",
                    "onsite",
                    "office based",
                    "op kantoor",
                ),
            ),
            (
                "relocation",
                (
                    "willing to relocate",
                    "open to relocation",
                    "relocate",
                    "verhuizen",
                ),
            ),
            (
                "travel",
                (
                    "willing to travel",
                    "business travel",
                    "reisebereitschaft",
                    "reizen",
                ),
            ),
            (
                "driving_license",
                (
                    "driving licence",
                    "driving license",
                    "führerschein",
                    "rijbewijs",
                ),
            ),
            (
                "total_work_experience",
                (
                    "how many year of working experience do you have",
                    "how many years of working experience do you have",
                    "total years of work experience",
                    "total years of professional experience",
                ),
            ),
            (
                "notice_period",
                (
                    "notice period",
                    "kündigungsfrist",
                    "opzegtermijn",
                ),
            ),
            (
                "start_availability",
                (
                    "when can you start",
                    "available to start",
                    "earliest start",
                    "start date",
                ),
            ),
        )

        # Its own bucket: a stored sponsorship Yes must never be replayed onto
        # a citizenship question.
        if self._claimed_citizenship_answer(label):
            return "citizenship_requirement"

        if self._asks_whether_a_permit_is_needed(label):
            return "visa_sponsorship"

        for key, markers in groups:
            if any(
                marker in q
                for marker in markers
            ):
                return key
        return ""

    #: Wordings that ask for a COUNT, in the languages these forms appear in.
    _NUMERIC_QUESTION_MARKERS = (
        "how many years", "how many", "years of experience", "years experience",
        "number of years", "kac yil", "kaç yıl", "hany ev", "hány év",
        "wie viele jahre", "combien d annees", "cuantos anos", "quanti anni",
        "hoeveel jaar", "ile lat", "antal ar",
    )

    #: Bir sayı isteyen soru her formda aynı yazılmıyor. Canlı bir LinkedIn
    #: formu "How may years of working with DISA STIGs do you have?" diye
    #: sordu (formun kendi yazım hatası): sabit kelime listesi kaçırdı, kayıtlı
    #: 3 yıl "do you have" görüp "Yes" oldu ve sayı kutusu kırmızıya döndü.
    _YEAR_COUNT_RX = re.compile(
        r"\bhow\s+m\w+\s+(?:years?|yrs?)\b"
        r"|\b(?:number|no)\s+of\s+(?:years?|yrs?)\b"
        r"|\b(?:years?|yrs?)\s+(?:of|with|working|in)\b"
        r"|\bhoeveel\s+jaar\b|\bwie\s+viele\s+jahre\b"
        r"|\bcombien\s+d\s*annees\b|\bcuantos\s+anos\b|\bquanti\s+anni\b"
        r"|\bka[cç]\s+y[iı]l\b|\bh[aá]ny\s+[eé]v\b"
    )

    #: "En az 3 yıl" bir sayı değil, bir eşik sorar; cevabı Evet/Hayır.
    _YEAR_THRESHOLD_RX = re.compile(
        r"(?:at least|minimum(?: of)?|more than|over|minimaal|ten minste|"
        r"mindestens|au moins|al menos|almeno|en az)\s*\d"
        r"|\d\s*\+\s*(?:years?|yrs?)"
    )

    @classmethod
    def _asks_year_count(cls, label: str) -> bool:
        """True when the form wants a FIGURE for years, not a Yes/No."""
        q = normalize_text(label)
        if cls._YEAR_THRESHOLD_RX.search(q):
            return False
        return bool(cls._YEAR_COUNT_RX.search(q))

    #: Yes/no in the languages LinkedIn shows this applicant.
    _BOOLEAN_ATOMS = frozenset({
        "yes", "no", "true", "false", "evet", "hayir", "ja", "nein", "nee",
        "oui", "non", "si", "sim", "nao", "tak", "da", "ne",
    })

    def _bare_boolean_in_prose_box(
        self, answer: str, question: Question, label: str,
    ) -> bool:
        """The box asked for an explanation and the answer is a single token."""
        if question.options:
            return False
        return (
            normalize_text(answer) in self._BOOLEAN_ATOMS
            and self._wants_prose(question, label)
        )

    @staticmethod
    def _wants_prose(question: Question, label: str) -> bool:
        """True when this control expects a written answer, not a value.

        A live Lever form asked "Do you have experience supporting users with
        MacOS operating systems? If so, please elaborate" in a TEXTAREA. The
        label names a technology, so the question went down the skill path and
        was answered "Yes" -- a one-word reply in a box the size of a
        paragraph, sent to a real employer. The control's own shape settles
        this before any wording does.
        """
        if question.options:
            return False
        if str(question.field_type or "").casefold() in {
            "textarea", "multiline", "long_text",
        }:
            return True
        try:
            from app.easy_ai import _is_open_ended

            return _is_open_ended(label, str(question.field_type or ""), None)
        except Exception:  # noqa: BLE001 - the shape test above still stands
            return False

    def _stored_answer_fits(self, answer: str, label: str, question: Question) -> bool:
        """Can this remembered answer actually satisfy this question?

        Only rejects what is provably wrong, so genuine reuse is never lost:
        a non-numeric value where a number is required, and a value that is not
        among the options a choice control offers.
        """
        value = str(answer or "").strip()
        if not value:
            return False
        if value.casefold() in _CONSOLE_SKIP | _CONSOLE_MANUAL:
            return False

        # A remembered "Yes" is a perfectly good answer to the yes/no question
        # it was given to, and no answer at all to the paragraph box that
        # happens to mention the same technology.
        if self._wants_prose(question, label) and len(value.split()) < 8:
            return False

        options = [str(x) for x in list(question.options or []) if str(x).strip()]
        if options:
            wanted = normalize_text(value)
            return any(normalize_text(option) == wanted for option in options)

        # "Rate your experience ... (1-10)" wants a figure; a skill's stored
        # "Yes" went into that box (Avenga, 2026-12-27).
        if value.casefold() in {"yes", "no", "evet", "hayır", "hayir"} and re.search(
                r"(?i)^\W*(?:please\s+)?(?:rate|score|rank)\b|\(\s*[01]\s*(?:-|–|to)\s*(?:5|10|100)\s*\)", str(label)):
            return False

        blob = normalize_text(label)
        wants_number = (
            str(question.field_type or "").casefold() == "number"
            or any(marker in blob for marker in self._NUMERIC_QUESTION_MARKERS)
            or self._asks_year_count(label)
        )
        if wants_number:
            return bool(re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", value.replace(" ", "")))
        return True

    def _ai_suggest_once(
        self,
        question: Question,
        job: JobContext,
    ) -> str:
        """Ask the model ONCE for a question the answer memory does not know.

        Returns "" for every failure, every low-confidence reply and every
        answer that does not match the control's own options -- the caller then
        prompts the user exactly as it always did. This is strictly additive:
        with AI disabled or unreachable the Easy Apply flow is unchanged.
        """
        label_key = normalize_text(question.label) or str(question.label or "")
        if not label_key:
            return ""
        # Per job: another job's company/location/currency can change the
        # answer, so the next job asks the model afresh.
        key = (
            str(job.job_id or ""),
            label_key,
            str(question.field_type or ""),
            *[str(o) for o in (question.options or [])],
        )
        if key in self._ai_answers:
            return self._ai_answers[key]
        # The model call is the one place in the Easy Apply flow that blocks on
        # a network round trip, so it dominates per-question wall clock
        # whenever it fires. `python tools/logs.py slow` ranks it against the
        # DOM work.
        _ai_timer = obs.timed("answer.ai_call", warn_ms=4000, label=question.label)
        _ai_timer.__enter__()
        try:
            answer = self._ai_suggest_once_inner(question, job)
        finally:
            _ai_timer.__exit__(None, None, None)
        self._ai_answers[key] = answer
        return answer

    def _ai_suggest_once_inner(
        self,
        question: Question,
        job: JobContext,
    ) -> str:

        print(f"    [EASY-AI] soruluyor: {str(question.label)[:70]}")
        try:
            from app.easy_ai import suggest_answer

            answer = suggest_answer(
                label=str(question.label or ""),
                field_type=str(question.field_type or ""),
                options=list(question.options or []),
                profile=dict(self.profile or {}),
                company=str(job.company or ""),
                title=role_title(str(job.title or "")),
                location=str(job.location or ""),
            )
        except Exception as exc:  # noqa: BLE001 - AI must never break the flow
            print(f"    [EASY-AI] çağrı başarısız ({type(exc).__name__}); sana soruluyor")
            return ""

        if not answer:
            # The model declines when the profile simply does not contain the
            # fact - asked for "years with Oracle" while the record has Linux
            # but no Oracle, it answers UNKNOWN rather than inventing one. That
            # is the intended behaviour, but it used to happen in silence and
            # looked like the AI had never been consulted at all.
            print(
                "    [EASY-AI] model cevaplayamadı (profilde bu bilgi yok "
                "veya seçeneklere uymuyor); sana soruluyor"
            )
            return ""

        print("\n" + "=" * 72)
        print("YENİ SORU — AI CEVAPLADI")
        print(f"Soru  : {question.label}")
        print(f"Cevap : {answer}")
        print("(AI bilemezse veya seçeneklere uymazsa sana sorulur.)")
        print("=" * 72)
        return answer

    def _ask_user(
        self,
        question: Question,
        job: JobContext,
        suggested: str | None = None,
    ) -> str:
        # A console command is never offered back as a default: ENTER on
        # "Eski öneri: skip" is how "skip" became a saved answer.
        if suggested and suggested.strip().casefold() in _CONSOLE_SKIP | _CONSOLE_MANUAL:
            suggested = None
        ai_answer = self._ai_suggest_once(question, job)
        if ai_answer:
            # The AI answered, so the run never stopped. Distinguishing this
            # from the console path below is the whole point: an "ai" source
            # costs nothing, a "human_console" source means the bot sat idle
            # waiting for a keystroke.
            obs.event("answer.ai_suggested", label=question.label, answer=ai_answer)
            return ai_answer

        obs.event(
            "answer.blocked_on_human",
            level="WARNING",
            label=question.label,
            kind=question.field_type,
            required=question.required,
            options=list(question.options or [])[:20],
        )

        print("\n" + "=" * 72)
        print("YENİ / BELİRSİZ SORU")
        print(
            f"Şirket   : {job.company or '-'}"
        )
        print(
            f"Pozisyon : {job.title or '-'}"
        )
        print(
            f"Konum    : {job.location or '-'}"
        )
        print(
            f"Soru     : {question.label}"
        )
        print(
            f"Tür      : {question.field_type}"
        )

        if question.options:
            print("Seçenekler:")
            for index, option in enumerate(
                question.options,
                start=1,
            ):
                print(
                    f"  {index}. {option}"
                )

        if suggested is not None:
            print(
                f"Eski öneri: {suggested}"
            )

        print(
            "Komutlar : :skip = ilanı atla, "
            ":manual = tarayıcıda elle tamamla"
        )

        _play_soft_question_alert()
        print(
            "120 saniye içinde cevap gelmezse "
            "bu ilan kapatılıp sonraki işe geçilecek."
        )

        while True:
            timed_raw = _timed_console_input(
                "Cevap: ",
                timeout_seconds=120,
            )

            if timed_raw is None:
                print(
                    "120 saniye doldu. "
                    "Mevcut ilan atlanıyor."
                )
                raise SkipCurrentJob(
                    "Kullanıcı 120 saniye içinde cevap vermedi"
                )

            raw = timed_raw.strip()

            if raw.casefold() in _CONSOLE_SKIP:
                raise SkipCurrentJob(
                    "Kullanıcı ilanı atladı"
                )
            if raw.casefold() in _CONSOLE_MANUAL:
                raise ManualIntervention(
                    "Kullanıcı manuel müdahale seçti"
                )
            if (
                not raw
                and suggested is not None
            ):
                raw = suggested
            if not raw:
                print(
                    "Boş cevap kaydedilmedi."
                )
                continue

            if (
                question.options
                and raw.isdigit()
            ):
                index = int(raw)
                if (
                    1
                    <= index
                    <= len(question.options)
                ):
                    raw = question.options[
                        index - 1
                    ]

            matched = find_option(
                raw,
                question.options,
            )
            if (
                question.options
                and matched is None
            ):
                print(
                    "Cevap seçeneklerden biriyle "
                    "eşleşmedi. Numara veya seçenek "
                    "metnini yaz."
                )
                continue

            answer = (
                matched
                if matched is not None
                else raw
            )
            break

        label = self._clean_question(
            question.label
        )
        normalized = normalize_text(label)
        semantic_key = self._semantic_key(label)
        question_key = (
            f"semantic::{semantic_key}"
            if semantic_key
            else f"exact::{normalized}"
        )

        default_scope = self._default_answer_scope(
            semantic_key=semantic_key,
            question=question,
            job=job,
        )
        scope_type, scope_value = (
            self._choose_answer_scope(
                default_scope=default_scope,
                job=job,
            )
        )

        save_variant = getattr(
            self.db,
            "save_answer_variant",
            None,
        )

        if callable(save_variant):
            save_variant(
                question_key=question_key,
                normalized_question=normalized,
                raw_question=question.label,
                semantic_key=semantic_key,
                field_type=question.field_type,
                answer=answer,
                options=question.options,
                scope_type=scope_type,
                scope_value=scope_value,
                source="user_scoped",
            )

        self.db.save_question_answer(
            normalized_question=question_key,
            raw_question=question.label,
            field_type=question.field_type,
            answer=answer,
            options=question.options,
            source="user_semantic_global",
        )

        if question_key != normalized:
            self.db.save_question_answer(
                normalized_question=normalized,
                raw_question=question.label,
                field_type=question.field_type,
                answer=answer,
                options=question.options,
                source="user_exact_legacy",
            )

        print(
            "Kaydedildi: "
            f"{scope_type}:{scope_value}"
        )
        return answer

    def _default_answer_scope(
        self,
        *,
        semantic_key: str,
        question: Question,
        job: JobContext,
    ) -> str:
        country_scoped = {
            "work_authorization",
            "visa_sponsorship",
            "salary_monthly",
            "salary_annual",
            "salary_hourly",
            "salary_daily",
        }
        global_scoped = {
            "employee_contract",
            "remote_work",
            "hybrid_work",
            "onsite_work",
            "relocation",
            "travel",
            "driving_license",
            "english_level",
            "german_level",
            "notice_period",
            "total_work_experience",
            "start_availability",
        }

        if semantic_key in country_scoped:
            return "COUNTRY"

        if semantic_key.startswith("skill::"):
            return "GLOBAL"

        if semantic_key in global_scoped:
            return "GLOBAL"

        # Aynı soru başka bir ilanda tekrar gelirse yeniden sormamak için
        # varsayılan kapsam globaldir. Ülkeye bağlı yasal sorular yukarıda
        # COUNTRY olarak ayrılmıştır.
        return "GLOBAL"

    def _choose_answer_scope(
        self,
        *,
        default_scope: str,
        job: JobContext,
    ) -> tuple[str, str]:
        country = self._country_key(
            job.location
        )
        company = normalize_text(
            job.company
        )

        choices: list[
            tuple[str, str, str]
        ] = [
            (
                "1",
                "JOB",
                job.job_id,
            ),
        ]

        if company:
            choices.append(
                (
                    "2",
                    "COMPANY",
                    company,
                )
            )

        if country:
            choices.append(
                (
                    "3",
                    "COUNTRY",
                    country,
                )
            )

        choices.append(
            (
                "4",
                "GLOBAL",
                "*",
            )
        )

        labels = {
            "JOB": "yalnızca bu ilan",
            "COMPANY": "bu şirket",
            "COUNTRY": "bu ülke",
            "GLOBAL": "tüm ilanlar",
        }

        default_item = next(
            (
                item
                for item in choices
                if item[1] == default_scope
            ),
            choices[0],
        )

        # Bilinen ve güvenli kategorilerde kullanıcıyı
        # tekrar yormadan önerilen kapsam uygulanır.
        if default_scope != "JOB":
            return (
                default_item[1],
                default_item[2],
            )

        print("Cevap kapsamı:")
        for number, scope_type, _ in choices:
            suffix = (
                " [önerilen]"
                if scope_type
                == default_item[1]
                else ""
            )
            print(
                f"  {number}. "
                f"{labels[scope_type]}"
                f"{suffix}"
            )

        while True:
            selected = input(
                f"Kapsam "
                f"[{default_item[0]}]: "
            ).strip()

            if not selected:
                return (
                    default_item[1],
                    default_item[2],
                )

            for number, scope_type, scope_value in choices:
                if selected == number:
                    return (
                        scope_type,
                        scope_value,
                    )

            print(
                "Geçerli kapsam numarasını yaz."
            )

    @staticmethod
    def _clean_question(value: str) -> str:
        value = re.sub(
            r"\s+",
            " ",
            value or "",
        ).strip()
        value = re.sub(
            r"\s*\*\s*$",
            "",
            value,
        ).strip()
        value = re.sub(
            r"\s+required\s*$",
            "",
            value,
            flags=re.IGNORECASE,
        ).strip()

        # LinkedIn bazı dillerde aynı etiketi iki kez birleştiriyor.
        midpoint = len(value) // 2
        for offset in range(-4, 5):
            split = midpoint + offset
            if split <= 0 or split >= len(value):
                continue
            left = value[:split].strip()
            right = value[split:].strip()
            if (
                left
                and normalize_text(left)
                == normalize_text(right)
            ):
                return left

        question_marks = [
            index
            for index, char in enumerate(value)
            if char == "?"
        ]
        if len(question_marks) >= 2:
            first = value[: question_marks[0] + 1]
            remainder = value[
                question_marks[0] + 1 :
            ].strip()
            if normalize_text(remainder).startswith(
                normalize_text(first)
            ):
                return first

        return value

    @staticmethod
    def _contains_any(value: str, needles: tuple[str, ...]) -> bool:
        return any(needle in value for needle in needles)

    @staticmethod
    def _uses_cefr_options(options: list[str]) -> bool:
        levels = {"a1", "a2", "b1", "b2", "c1", "c2"}
        normalized_options = {normalize_text(option) for option in options}
        return len(levels & normalized_options) >= 2

    def _is_experience_question(self, value: str) -> bool:
        q = normalize_text(value)
        return any(marker in q for marker in self.EXPERIENCE_MARKERS)

    @staticmethod
    def _extract_skill(value: str) -> str:
        cleaned = re.sub(r"\s+", " ", value).strip(" ?*.")
        lower = normalize_text(cleaned)

        patterns = [
            # English
            r"how many years of (?:professional )?experience do you have (?:with|in|using)\s+(.+)$",
            r"how many years of (?:professional )?experience (?:with|in|using)\s+(.+)$",
            r"years of (?:professional )?experience (?:with|in|using)\s+(.+)$",
            r"experience (?:do you have|you have)?\s*(?:with|in|using|of)\s+(.+)$",
            r"do you have (.+?) experience$",
            r"have you got (.+?) experience$",

            # Dutch / Flemish
            r"hoeveel jaar (?:werk)?ervaring (?:hebt|heeft) u (?:met|in)\s+(.+)$",
            r"hoeveel jaar (?:werk)?ervaring heb je (?:met|in)\s+(.+)$",
            r"(?:werk)?ervaring (?:met|in)\s+(.+)$",

            # German
            r"wie viele jahre (?:berufs)?erfahrung (?:haben sie )?(?:mit|in)\s+(.+)$",
            r"(?:berufs)?erfahrung (?:mit|in)\s+(.+)$",

            # French
            r"combien d annees d experience (?:avez vous )?(?:avec|en|dans)\s+(.+)$",
            r"expérience (?:avec|en|dans)\s+(.+)$",
            r"experience (?:avec|en|dans)\s+(.+)$",

            # Spanish
            r"cuantos anos de experiencia (?:tiene|tienes|posee) (?:con|en)\s+(.+)$",
            r"experiencia (?:con|en)\s+(.+)$",

            # Italian
            r"quanti anni di esperienza (?:hai|ha) (?:con|in|su)\s+(.+)$",
            r"esperienza (?:con|in|su)\s+(.+)$",
        ]

        for pattern in patterns:
            match = re.search(pattern, lower, flags=re.IGNORECASE)
            if match:
                candidate = match.group(1)
                candidate = re.sub(
                    r"\b(?:at least|minimum|more than|over|minimaal|ten minste|"
                    r"mindestens|au moins|al menos|almeno)\s*"
                    r"\d+(?:[.,]\d+)?\s*(?:years?|jaar|jaren|jahre?|ans?|años?|anos?|anni)\b",
                    "",
                    candidate,
                    flags=re.IGNORECASE,
                )
                candidate = candidate.strip(" ?*.,")
                return candidate or cleaned

        # Teknoloji adını mümkün olduğunca koruyan çok dilli son çare.
        candidate = normalize_skill(cleaned)
        return candidate or cleaned

    #: The explicit "I would rather not say" choice, in the words the ATS
    #: actually uses. Greenhouse writes "I don't wish to answer", the federal
    #: disability form writes "I do not want to answer", Workday writes
    #: "I do not wish to self-identify".
    DEMOGRAPHIC_DECLINE_OPTIONS = (
        "prefer not to say", "prefer not to answer", "i prefer not to answer",
        "decline to self-identify", "decline to self identify",
        "decline to answer", "decline to state",
        "choose not to disclose", "do not wish to disclose",
        "i don't wish to answer", "i do not wish to answer",
        "i don't want to answer", "i do not want to answer",
        "i do not wish to self-identify", "i don't wish to self-identify",
        "i choose not to self-identify", "prefer not to disclose",
        "i prefer not to disclose", "rather not say", "not disclosed",
    )

    #: Verbs that turn a permit question from "do you hold one" into "do you
    #: need one". The two have OPPOSITE truthful answers for this applicant.
    PERMIT_NEED_VERBS = (
        "require", "requires", "need", "needs",
        "benötigen", "benotigen", "brauchen", "nodig", "besoin",
        "gerekiyor", "ihtiyacınız", "ihtiyaciniz",
    )

    #: The thing being needed. "support" is deliberately absent: an IT Support
    #: role would match it in any sentence.
    PERMIT_NOUNS = (
        "work permit", "work visa", "residence permit", "visa",
        "sponsorship", "work authorization", "work authorisation",
        "arbeitserlaubnis", "werkvergunning", "çalışma izni", "calisma izni",
    )

    #: A CITIZENSHIP IS NOT A PERMIT.
    #:
    #: "This role requires EU/German citizenship (EU/German passport required
    #: -- a work or residence permit does not qualify). Do you meet this
    #: requirement?" carries a permit noun and a requirement verb, so the
    #: reader below claimed it and answered its Yes -- and a Yes there says
    #: the applicant holds an EU passport. The external engine keeps its own
    #: copy of this rule; neither engine reads the other's.
    CITIZENSHIP_NOUNS = (
        "citizen", "citizens", "citizenship", "national", "nationals",
        "nationality", "passport", "passports", "bürger", "burger",
        "staatsbürgerschaft", "staatsburgerschaft", "staatsangehörigkeit",
        "staatsangehorigkeit", "nationaliteit", "nationalité", "nationalite",
        "ciudadanía", "ciudadania", "cittadinanza", "vatandaş", "vatandas",
        "vatandaşlık", "vatandaslik", "vatandaşı", "vatandasi", "pasaport",
    )

    @staticmethod
    def _own_citizenship(word: str) -> bool:
        """Does this word name a citizenship the applicant holds?

        Anything else named beside one of the nouns above is one they do not
        hold. "EU citizen" is held by a citizen of any EU country.
        """
        held = applicant.citizenships()
        if word in {"eu", "european", "eea", "efta", "schengen", "ab", "avrupa"}:
            return any(country.bloc for country in held)
        named = applicant.country(word)
        return bool(named) and named in held

    FOREIGN_CITIZENSHIP_WORDS = (
        "eu", "e u", "european", "eea", "efta", "schengen", "ab", "avrupa",
        "german", "germany", "deutsche", "deutscher", "deutschland",
        "austrian", "austria", "belgian", "belgium", "bulgarian", "croatian",
        "cypriot", "czech", "danish", "dutch", "netherlands", "nederlandse",
        "estonian", "finnish", "french", "france", "greek", "hungarian",
        "irish", "ireland", "italian", "italy", "latvian", "lithuanian",
        "luxembourgish", "maltese", "polish", "poland", "portuguese",
        "romanian", "slovak", "slovenian", "spanish", "spain", "swedish",
        "norwegian", "icelandic", "swiss", "switzerland", "british",
        "american", "us", "u s", "usa", "united", "canadian", "australian",
    )

    #: Words that may stand between the nationality and its noun without
    #: changing the claim ("citizen or permanent resident of the United
    #: States"). Counting them would push the country out of the window.
    CITIZENSHIP_FILLERS = (
        "a", "an", "the", "of", "or", "and", "from", "in", "is", "are", "be",
        "valid", "current", "your", "my", "this", "that", "with", "hold",
        "holds", "have", "has", "permanent", "resident", "residency",
        "die", "der", "das", "eine", "einen", "de", "het", "een",
    )

    #: A negated citizenship is not a claim: "if you are NOT an EU citizen"
    #: and "non-EU citizens" both ask the opposite question.
    CITIZENSHIP_NEGATORS = (
        "not", "non", "no", "never", "without", "nicht", "kein", "keine",
        "ohne", "geen", "niet", "değil", "degil", "dışında", "disinda",
    )

    @classmethod
    def _claimed_citizenship_answer(cls, label: str) -> str:
        """"Yes"/"No" for "do you hold <named> citizenship", else "".

        Read before the permit question below, because the two share their
        vocabulary and have opposite answers.
        """
        probe = normalize_text(label).replace("/", " ").replace("-", " ")
        tokens = probe.split()
        if not tokens:
            return ""
        own_found = False
        for index, token in enumerate(tokens):
            if token not in cls.CITIZENSHIP_NOUNS:
                continue
            carriers = [
                i for i, word in enumerate(tokens)
                if word not in cls.CITIZENSHIP_FILLERS
            ]
            window = [i for i in carriers if i < index][-4:] + [
                i for i in carriers if i > index
            ][:5]
            for position in window:
                word = tokens[position]
                own = cls._own_citizenship(word)
                if not own and word not in cls.FOREIGN_CITIZENSHIP_WORDS and not (len(word) > 3 and applicant.country(word)):
                    continue
                start = max(0, min(position, index) - 3)
                if any(t in cls.CITIZENSHIP_NEGATORS for t in tokens[start:min(position, index)]):
                    continue
                if own:
                    own_found = True
                else:
                    return "No"
        return "Yes" if own_found else ""

    @classmethod
    def _asks_whether_a_permit_is_needed(cls, label: str) -> bool:
        """True for "do you NEED a permit", false for "do you HOLD one".

        Both used to answer from the work-authorization rule, which says No
        for a role abroad. On a need-question that reads as needing
        no sponsorship at all -- the opposite of the truth, told to a real
        employer. The external engine wrote exactly that answer to a Spanish
        application and stored it as VERIFIED.
        """
        q = normalize_text(label)
        if not q:
            return False
        return (
            any(normalize_text(verb) in q for verb in cls.PERMIT_NEED_VERBS)
            and any(normalize_text(noun) in q for noun in cls.PERMIT_NOUNS)
        )

    @classmethod
    def _declined_demographic_option(cls, options: list[str]) -> str | None:
        """The offered option that means "I would rather not say"."""
        normalized = [(normalize_text(option), option) for option in options or []]
        for candidate in cls.DEMOGRAPHIC_DECLINE_OPTIONS:
            wanted = normalize_text(candidate)
            for option_norm, original in normalized:
                if wanted and (wanted == option_norm or wanted in option_norm):
                    return original
        return None

    #: Demographic facts the applicant is allowed to state for themselves, and the
    #: words a form uses to ask for each one. The external engine carries the
    #: same table; the two engines are separate on purpose and neither reads
    #: the other's copy.
    DEMOGRAPHIC_FACT_KEYS = (
        (("race", "ethnicity", "ethnic", "hispanic", "latino"), ("race", "ethnicity")),
        (("veteran",), ("veteran_status",)),
        (("disability", "disabled"), ("disability_status",)),
        (("criminal", "conviction", "convicted", "felony", "misdemeanor",
          "misdemeanour", "adli sicil"), ("criminal_record",)),
        (("politically exposed", "government official"),
         ("politically_exposed", "government_official")),
        (("related to or in a relationship with anyone who works",
          "family member close friend", "relative who works"),
         ("related_to_employee",)),
        (("pronoun",), ("pronouns",)),
        # These three come BEFORE gender on purpose. "Transgender" and
        # "gender identity" both contain the word "gender", so the gender row
        # used to claim them and answer "Male" -- which no Yes/No transgender
        # question can take, and the form fell through to a decline.
        (("sexual orientation", "orientation sexuelle", "orientacion sexual",
          "sexuelle orientierung", "seksuele gerichtheid", "cinsel yonelim"),
         ("sexual_orientation",)),
        (("transgender", "trans gender"), ("transgender",)),
        (("lgbt", "lgbtq", "lgbtq+", "lgbtqia"), ("lgbtq",)),
        (("gender identity", "identify your gender", "gender you identify"),
         ("gender_identity", "gender")),
        (("gender", "sex"), ("gender", "sex")),
    )

    @staticmethod
    def _stated_spellings(value: str) -> tuple[str, ...]:
        """The recorded answer, plus the same sentence the other way round."""
        raw = str(value or "").strip()
        if not raw:
            return ()
        out = [raw]
        swaps = (
            ("do not", "don't"), ("does not", "doesn't"), ("did not", "didn't"),
            ("have not", "haven't"), ("has not", "hasn't"),
            ("is not", "isn't"), ("was not", "wasn't"), ("cannot", "can't"),
        )
        for long_form, short_form in swaps:
            for src, dst in ((long_form, short_form), (short_form, long_form)):
                for text in list(out):
                    swapped = re.sub(re.escape(src), dst, text, flags=re.I)
                    if swapped != text and swapped not in out:
                        out.append(swapped)
        # One fact, several house spellings. A form that lists only "Straight"
        # cannot be answered by the word "Heterosexual" and would take the
        # decline instead.
        for group in DEMOGRAPHIC_SYNONYMS:
            if normalize_text(raw) in {normalize_text(x) for x in group}:
                out.extend(x for x in group if x not in out)
                break
        return tuple(out)

    @classmethod
    def _stated_demographic_answer(
        cls, label: str, options: list[str] | None
    ) -> str | None:
        """The applicant's own recorded answer to a demographic question.

        Nothing is inferred here -- only a fact the applicant wrote down themselves is used.
        Declining on their behalf when the applicant HAS stated it is not privacy, it is a
        wrong answer the applicant then corrects by hand on every American form.
        """
        # THE OPTIONS SAY WHAT THE QUESTION IS.
        #
        # A UKG form puts the whole disability statement in a heading and
        # labels the control "Please choose one of the options below:". The
        # label carries no topic at all, so matching on it alone found nothing
        # and the dropdown took "I do not want to answer" for an applicant who
        # has recorded that the applicant has no disability. The rows name the subject.
        q = normalize_text(" ".join([str(label or ""), *[str(x) for x in (options or [])]]))
        if not q:
            return None
        try:
            from app.easy_ai import _applicant_profile

            personal = dict(_applicant_profile().get("personal") or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_stated_demographic_answer")
            return None
        for needles, keys in cls.DEMOGRAPHIC_FACT_KEYS:
            if not any(needle in q for needle in needles):
                continue
            for key in keys:
                value = personal.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                if options:
                    # One recorded string cannot be spelled the way every EEO
                    # form spells it; a contraction is the difference that
                    # breaks the match most often ("I do not have a disability"
                    # against "I don't have a disability").
                    for spelling in cls._stated_spellings(value.strip()):
                        matched = find_option(spelling, list(options))
                        if matched:
                            return matched
                    # Some forms reduce the whole section to Yes / No / decline.
                    # The recorded answer opens with the word that answers it.
                    lead = normalize_text(value).split(" ")[0]
                    if lead in {"yes", "no", "evet", "hayir"}:
                        boolean = find_option(lead, list(options))
                        if boolean:
                            return boolean
                    ethnic = ethnic_origin_option(value, list(options))
                    if ethnic:
                        return ethnic
                    # A key that cannot be spelled in this form's words is not
                    # the end of the topic: race and ethnicity are two records
                    # and the form asks for one of them. Aborting here is what
                    # sent "I decline to say" to a form the applicant had
                    # already answered.
                    continue
                return value.strip()
        return None

    @staticmethod
    def _is_optional_demographic(value: str) -> bool:
        q = normalize_text(value)
        markers = (
            "gender",
            "race",
            "ethnicity",
            "disability",
            "veteran",
            "sexual orientation",
            "demographic",
            "voluntary self identification",
            "pronoun",
        )
        return any(marker in q for marker in markers)

    @staticmethod
    def _read_number(prompt: str) -> float:
        _play_soft_question_alert()
        print(
            "120 saniye içinde cevap gelmezse "
            "bu ilan kapatılıp sonraki işe geçilecek."
        )

        while True:
            timed_raw = _timed_console_input(
                prompt,
                timeout_seconds=120,
            )

            if timed_raw is None:
                print(
                    "120 saniye doldu. "
                    "Mevcut ilan atlanıyor."
                )
                raise SkipCurrentJob(
                    "Kullanıcı 120 saniye içinde deneyim cevabı vermedi"
                )

            raw = timed_raw.strip().replace(",", ".")
            try:
                value = float(raw)
                if value < 0:
                    raise ValueError
                return value
            except ValueError:
                print("0 veya daha büyük bir sayı yaz.")


