from __future__ import annotations

from app import applicant

from .utils import german_profile_name_kind, is_name_prefix

import io
import json
import math
import re
import struct
import wave
from typing import Any, Iterable

from .database import Database
from .exceptions import ManualCheckpoint, SkipCurrentJob
from .models import AnswerRequest, JobContext
from .profile import ProfileStore
from .utils import canonical_key, find_option, normalize_text, timed_console_input

_ALERT_WAV: bytes | None = None


def play_soft_alert() -> None:
    """Play a short low-volume Windows alert without blocking the workflow."""

    global _ALERT_WAV
    try:
        import winsound
    except ImportError:
        return
    try:
        if _ALERT_WAV is None:
            sample_rate = 22_050
            frames: list[bytes] = []
            for frequency, duration in ((580.0, 0.08), (0.0, 0.04), (700.0, 0.10)):
                count = int(sample_rate * duration)
                for index in range(count):
                    if frequency <= 0:
                        sample = 0
                    else:
                        progress = index / max(1, count - 1)
                        envelope = max(
                            0.0,
                            min(1.0, progress / 0.12, (1.0 - progress) / 0.18),
                        )
                        sample = int(
                            32767
                            * 0.065
                            * envelope
                            * math.sin(2 * math.pi * frequency * index / sample_rate)
                        )
                    frames.append(struct.pack("<h", sample))
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(sample_rate)
                wav.writeframes(b"".join(frames))
            _ALERT_WAV = buffer.getvalue()
        winsound.PlaySound(_ALERT_WAV, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    except Exception:
        return


SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "microsoft_365": ("microsoft 365", "office 365", "m365", "o365"),
    "active_directory": ("active directory", "entra id", "azure active directory"),
    "azure": ("microsoft azure", "azure"),
    "windows_server": ("windows server", "windows administration", "windows systems"),
    "dns": ("dns",),
    "dhcp": ("dhcp",),
    "linux": ("linux", "ubuntu", "debian", "red hat", "rhel", "centos"),
    "vmware": ("vmware", "vsphere", "vcenter", "esxi"),
    "proxmox": ("proxmox",),
    "networking": (
        "network operations center",
        "network operations",
        "networking",
        "network administration",
        "routers and switches",
        "routing and switching",
        "lan wan",
    ),
    "firewalls": ("firewall", "firewalls", "fortinet", "sophos"),
    "powershell": ("powershell",),
    "python": ("python",),
    "terraform": ("terraform",),
    "cisco": ("cisco", "nexus", "meraki"),
    "iis": ("iis", "internet information services"),
    "sql_server": ("sql server", "microsoft sql server", "mssql"),
    "sharepoint": ("sharepoint", "onedrive"),
    "cloud_security": ("cloud security", "azure sentinel", "siem", "soc"),
    "network_security": ("network security", "incident response"),
    "docker": ("docker", "containers", "containerization"),
    "kubernetes": ("kubernetes", "k8s"),
    "voip": ("voip", "sip trunk", "3cx", "ip telephony"),
    "help_desk": ("help desk", "helpdesk", "technical support", "it support"),
    "backup_recovery": ("backup", "disaster recovery", "backup and recovery"),
    "monitoring": ("zabbix", "grafana", "monitoring", "observability"),
}


def _names_skill(question: str, alias: str) -> bool:
    """A skill alias as a WORD of the normalized question.

    "soc" inside "associated" made Ryanair's "operate on behalf of ... an
    associated contract agency?" a cloud-security question, and its stored
    "Yes" was written in; "cisco" sat inside "San Francisco". A long alias may
    take a suffix ("sip trunking"), a short one only a plural.
    """
    token = normalize_text(alias)
    if not token:
        return False
    tail = r"\w*" if len(token) >= 5 else r"(?:s|es)?"
    return re.search(rf"(?<!\w){re.escape(token)}{tail}(?!\w)", question) is not None


YEARS_MARKERS = (
    "years of experience",
    "how many years",
    "work experience with",
    "experience do you have",
    "experience you have",
    "years experience",
    "how much experience",
    "experience in",
    "hoeveel jaar werkervaring",
    "jaren ervaring",
    "jahre berufserfahrung",
    "wie viele jahre",
    "annees d experience",
    "combien d annees",
    "anni di esperienza",
    "quanti anni",
    "anos de experiencia",
    "cuantos anos",
    "anos de experiencia",
    "quantos anos",
)

WORK_AUTH_MARKERS = (
    "legally authorized to work",
    "right to work",
    "work authorization",
    "work permit",
    "wettelijk bevoegd om",
    "gerechtigd om te werken",
    "berechtigt zu arbeiten",
    "arbeitserlaubnis",
    "arbeitsberechtigung",
    "arbeitsgenehmigung",
    "durfen sie in deutschland arbeiten",
    "durfen sie in",
    "sind sie berechtigt in",
    "autorise a travailler",
    "autorise a travailler",
    "autorizzato a lavorare",
    "autorizado para trabajar",
    "autorizado a trabalhar",
    "turkiye de calismaya yasal olarak yetkili",
    "türkiye de çalışmaya yasal olarak yetkili",
    "turkiyede calisma hakki",
    "türkiyede çalışma hakkı",
    "calisma hakki",
    "çalışma hakkı",
)

# ---------------------------------------------------------------------------
# TOPIC KEYS: merge rewordings, never merge different subjects.
#
# Measured on the 305 stored questions: 82% land in the "exact::" bucket, so a
# reworded question is a memory miss and gets re-derived through the model.
# Plain similarity cannot fix that, because the SAME 0.80-0.96 band holds both
# safe and catastrophic merges:
#
#   0.87  "currently living in Germany"  vs "... Portugal?"        MUST NOT merge
#   0.82  "experience with HTML?"        vs "... Javascript (ES6)?" MUST NOT merge
#   0.80  "completed the following level of education: X"  vs "Y"   MUST NOT merge
#   0.84  "expectativas salariales"      vs "... brutas al ano"     SHOULD merge
#
# What separates them is never the wording, it is whether a DISCRIMINATING
# SUBJECT differs. So two questions share a key only when their question type
# matches AND their discriminator sets are identical. Anything we cannot read
# confidently keeps the old exact:: key, so nothing that works today changes.
# ---------------------------------------------------------------------------

#: Subjects whose difference makes two otherwise identical questions different.
DISCRIMINATOR_COUNTRIES: tuple[str, ...] = (
    "turkiye", "turkey", "germany", "deutschland", "netherlands", "nederland",
    "belgium", "belgie", "belgique", "france", "spain", "espana", "italy",
    "italia", "portugal", "poland", "polska", "ireland", "austria", "osterreich",
    "switzerland", "sweden", "norway", "denmark", "finland", "czech", "czechia",
    "romania", "bulgaria", "greece", "hungary", "croatia", "slovakia", "slovenia",
    "luxembourg", "united kingdom", "england", "scotland", "united states",
    "usa", "canada", "australia", "india", "china", "japan", "brazil", "mexico",
    "uae", "qatar", "saudi arabia", "israel", "egypt", "morocco", "south africa",
)

DISCRIMINATOR_EDUCATION: tuple[str, ...] = (
    "high school", "associate", "bachelor", "bachelors", "master", "masters",
    "mba", "phd", "doctorate", "vocational", "lise", "lisans", "yuksek lisans",
    "doktora", "abitur", "diplom", "licence", "licenciatura",
)

DISCRIMINATOR_WORK_MODE: tuple[str, ...] = (
    "remote", "hybrid", "on site", "onsite", "in office", "relocate",
    "relocation", "commute", "commuting", "travel",
)


SPONSORSHIP_MARKERS = (
    "require sponsorship",
    "visa sponsorship",
    "need sponsorship",
    "future require sponsorship",
    "visum sponsoring",
    "sponsoring nodig",
    "visaunterstutzung",
    "visumunterstutzung",
    "visa sponsorship benotigen",
    "benotigen sie ein visum",
    "benotigen sie sponsorship",
    "brauchen sie ein visum",
    "parrainage de visa",
    "sponsorizzazione del visto",
    "patrocinio de visa",
    "patrocinio de visto",
    "vize sponsorlugu",
    "vize sponsorluğu",
    "isveren sponsorlugu",
    "işveren sponsorluğu",
    "sponsorluga ihtiyac",
    "sponsorluğa ihtiyaç",
)

NEEDS_WORK_PERMIT_MARKERS = (
    "do you need a work permit",
    "do you require a work permit",
    "need a work permit to work",
    "need work permit to work",
    "require a work permit to work",
    "work permit required to work",
    "calisma iznine ihtiyaciniz var mi",
    "çalışma iznine ihtiyacınız var mı",
    "calisma izni gerekiyor mu",
    "çalışma izni gerekiyor mu",
)

CONSENT_MARKERS = (
    "privacy notice",
    "privacy policy",
    "personal data consent",
    "data processing consent",
    "consent to processing",
    "terms and conditions",
    "gdpr",
    "kvkk",
    "gegevensverwerking",
    "datenschutz",
    "datenschutzerklarung",
    "datenschutzbestimmungen",
    "einwilligung",
    "ich stimme zu",
    "ich akzeptiere",
    "datenverarbeitung",
    "traitement de mes donnees",
    "trattamento dei dati",
    "termini di utilizzo",
    "informativa sulla privacy",
    "informativa privacy",
    "dichiaro di aver letto",
    "condizioni di utilizzo",
    "tratamiento de datos",
    "terminos y condiciones",
    "politica de privacidad",
    "nutzungsbedingungen",
    "datenschutzerklarung",
    "privacyverklaring",
)

MARKETING_MARKERS = (
    "newsletter",
    "marketing",
    "promotional",
    "stay up to date",
    "follow company",
    "job alerts",
    "talent community",
    "talentpool",
    "job benachrichtigungen",
    "stellenbenachrichtigungen",
    "update messages",
    "updates by email",
    "messages by email",
)

#: A consent statement the applicant WITHHOLDS. Thales offers "I have read
#: the Privacy Notice and I agree ..." next to "... and I do not agree ...";
#: both name the privacy notice, and a required-consent "Yes" ticked the
#: refusal too.
_DECLINED_CONSENT_RX = re.compile(
    r"\b(?:do not|dont|don t|not)\s+(?:agree|consent|accept)|\bdisagree\b"
    r"|\bich stimme nicht\b|\bniet akkoord\b|\bno acepto\b|\bnon accetto\b"
)

#: Advertising, as a WORD. "werbung" as a substring sits inside every
#: "Bewerbung" (application): "Einwilligung zur Speicherung meiner Bewerbung"
#: was a marketing question and got "No".
_ADVERTISING_RX = re.compile(r"(?<![a-z])werb(?:ung|e|liche)")

LANGUAGE_NAMES: dict[str, tuple[str, ...]] = {
    "english": ("english", "engels", "englisch", "anglais", "ingles", "inglese"),
    "german": ("german", "duits", "deutsch", "allemand", "tedesco", "aleman"),
    "dutch": ("dutch", "nederlands", "niederlandisch", "neerlandais", "olandese"),
    "french": ("french", "frans", "franzosisch", "francais", "francese"),
    "italian": ("italian", "italiaans", "italienisch", "italien", "italiano"),
    "spanish": ("spanish", "spaans", "spanisch", "espagnol", "spagnolo", "espanol"),
    "portuguese": ("portuguese", "portugees", "portugiesisch", "portugais", "portoghese"),
    "polish": ("polish", "pools", "polnisch", "polonais", "polacco", "polski"),
}

# Multilingual patterns used when a years-of-experience question contains a
# technology that is not in SKILL_ALIASES yet. The extracted technology is
# stored as a dynamic skill key, so the user answers it once and all later ATS
# forms reuse the same value.
EXPERIENCE_SKILL_PATTERNS: tuple[str, ...] = (
    # English
    r"how many years(?: of)?(?: work)? experience do you have (?:with|in|using|on)\s+(.+)$",
    r"how many years have you worked (?:with|in|using|on)\s+(.+)$",
    r"years of experience (?:with|in|using|on)\s+(.+)$",
    r"experience (?:with|in|using|on)\s+(.+)$",
    # Dutch / Flemish
    r"hoeveel jaar (?:werk)?ervaring (?:hebt|heeft) u (?:met|in)\s+(.+)$",
    r"hoeveel jaar (?:werk)?ervaring heb je (?:met|in)\s+(.+)$",
    r"(?:werk)?ervaring (?:met|in)\s+(.+)$",
    # German
    r"wie viele jahre (?:berufs)?erfahrung (?:haben sie )?(?:mit|in)\s+(.+)$",
    r"(?:berufs)?erfahrung (?:mit|in)\s+(.+)$",
    # French
    r"combien d annees d experience (?:avez vous )?(?:avec|en|dans)\s+(.+)$",
    r"experience (?:avec|en|dans)\s+(.+)$",
    # Spanish
    r"cuantos anos de experiencia (?:tiene|tienes|posee) (?:con|en)\s+(.+)$",
    r"experiencia (?:con|en)\s+(.+)$",
    # Italian
    r"quanti anni di esperienza (?:hai|ha) (?:con|in|su)\s+(.+)$",
    r"esperienza (?:con|in|su)\s+(.+)$",
    # Portuguese
    r"quantos anos de experiencia (?:tem|voce tem) (?:com|em)\s+(.+)$",
    r"experiencia (?:com|em)\s+(.+)$",
)

EXPERIENCE_TRAILING_NOISE = re.compile(
    r"(?:\?|\*|required|verplicht|obligatoire|erforderlich|obbligatorio|obrigatorio)+$",
    re.I,
)


_CONTACT_FACTS = frozenset({
    "first_name", "last_name", "full_name", "email", "phone", "linkedin_url", "website",
    "state", "city", "street_address", "postal_code",
})


class AnswerEngine:
    def __init__(
        self,
        db: Database,
        profile: ProfileStore,
        timeout_seconds: int,
        *,
        auto_accept_required_consents: bool = True,
        ai_knowledge: Any = None,
        ai_memory: Any = None,
    ) -> None:
        self.db = db
        self.profile = profile
        self._acronym_source = ""
        self.timeout_seconds = timeout_seconds
        self.auto_accept_required_consents = auto_accept_required_consents
        # Optional learned-knowledge sources. Both default to None so the
        # engine behaves exactly as before when AI is disabled.
        self.ai_knowledge = ai_knowledge
        self.ai_memory = ai_memory
        for key, years in profile.seed_skills().items():
            if self.db.get_skill(key) is None:
                self.db.set_skill(key, key.replace("_", " ").title(), years)

    def _reuse_context(self, job: JobContext) -> dict[str, Any]:
        return {"profile": self.profile.data,
                "country": self.profile.country_from_text(job.location)}

    def _verified_override(
        self, semantic: str, request: AnswerRequest, job: JobContext
    ) -> str | None:
        """A verified override replaces a stored answer proven wrong at runtime."""
        if self.ai_memory is None:
            return None
        try:
            row = self.ai_memory.find_verified_override(
                canonical_question_key=semantic,
                reuse_context=self._reuse_context(job),
                host=getattr(job, "host", "") or "",
                ats=getattr(job, "ats_name", "") or "",
            )
        except Exception:  # noqa: BLE001
            return None
        if row is None:
            return None
        proposed = str(row["proposed_answer"] or "").strip()
        if not proposed:
            return None
        if request.options:
            matched = find_option(proposed, request.options)
            return matched
        return proposed

    def _learned_intent_answer(
        self, label: str, request: AnswerRequest, job: JobContext
    ) -> str | None:
        """Resolve via a verified intent alias, then the applicant's own fact.

        The rule supplies the MEANING of the phrase. The value always comes
        from the local profile, so a learned rule can never carry one
        applicant's answer into another context.
        """
        if self.ai_knowledge is None:
            return None
        try:
            match = self.ai_knowledge.lookup_intent(
                label,
                context=request.context_text,
                host=getattr(job, "host", "") or "",
                ats=getattr(job, "ats_name", "") or "",
            )
        except Exception:  # noqa: BLE001
            return None
        if match is None or not match.canonical_intent:
            return None

        value = self._canonical_intent_value(match, request)
        if value is None:
            return None
        if request.options:
            matched = find_option(value, request.options)
            if matched is not None:
                return matched
            # Localized option: try a learned option alias before giving up.
            try:
                alias = self.ai_knowledge.map_option(
                    value,
                    request.options,
                    host=getattr(job, "host", "") or "",
                    ats=getattr(job, "ats_name", "") or "",
                )
            except Exception:  # noqa: BLE001
                alias = None
            return alias
        return value

    def _canonical_intent_value(self, match: Any, request: AnswerRequest) -> str | None:
        """Map a canonical intent onto a profile fact. Never invents a value."""
        intent = str(match.canonical_intent or "").upper()
        profile = self.profile
        mapping: dict[str, Any] = {
            "WILLING_TO_RELOCATE": getattr(profile, "willing_to_relocate", None),
            "REMOTE_WORK": getattr(profile, "remote_work", None),
            "WILLING_TO_TRAVEL": getattr(profile, "willing_to_travel", None),
            "DRIVING_LICENSE": getattr(profile, "driving_license", None),
            "NOTICE_PERIOD": getattr(profile, "notice_period_text", None),
        }
        if intent == "YEARS_EXPERIENCE_SKILL" and match.entity:
            key = str(match.entity).strip().casefold().replace(" ", "_")
            years = self.profile.seed_skills().get(key)
            return None if years is None else str(years)
        value = mapping.get(intent)
        if value is None:
            return None
        if isinstance(value, bool):
            return "Yes" if value else "No"
        return str(value)

    def _skill_years(self, entity: str) -> Any:
        key = str(entity or "").strip().casefold().replace(" ", "_")
        if not key:
            return None
        try:
            row = self.db.get_skill(key)
        except Exception:  # noqa: BLE001
            return None
        if row is None:
            return None
        try:
            years = float(row["years"])
        except (KeyError, TypeError, ValueError):
            return None
        return int(years) if years.is_integer() else years

    def answer(
        self,
        request: AnswerRequest,
        job: JobContext,
        *,
        allow_prompt: bool = True,
    ) -> str | None:
        label = self._clean_label(request.label)
        if not label:
            if request.required and allow_prompt:
                return self._ask_user(request, job, "unlabeled_required")
            return None

        semantic = self._semantic_key(label, request.context_text)

        # 1. VERIFIED answer override, ahead of the stored answer it corrects.
        override = self._verified_override(semantic, request, job)
        if override is not None:
            return override

        # 2. VERIFIED learned intent alias -> canonical profile fact. This is
        #    the zero-token path for a question phrased in a language or
        #    wording the deterministic rules do not recognise.
        learned = self._learned_intent_answer(label, request, job)
        if learned is not None:
            return learned

        saved = self.db.find_answer(
            semantic_key=semantic,
            field_type=request.field_type,
            options=request.options,
            scopes=self._scopes(job, semantic),
            reuse_context=self._reuse_context(job),
        )
        if saved is not None:
            return saved

        profile_answer = self._profile_answer(label, request, job)
        if profile_answer is not None:
            if request.field_type == "checkbox_group":
                return profile_answer
            matched = find_option(profile_answer, request.options)
            if matched is None and request.options:
                language = self._language_from_question(normalize_text(label))
                if language:
                    matched = self._language_level_option(
                        profile_answer,
                        str(self.profile.preferences.get(f"{language}_cefr") or ""),
                        request.options,
                    )
            if request.options and matched is None:
                return (
                    self._ask_user(request, job, semantic, suggested=profile_answer)
                    if allow_prompt else None
                )
            return matched if matched is not None else profile_answer

        experience = self._experience_answer(
            label, request, job, allow_prompt=allow_prompt
        )
        if experience is not None:
            return experience

        if not request.required or not allow_prompt:
            return None
        return self._ask_user(request, job, semantic)

    @staticmethod
    def _language_level_option(
        raw_level: str,
        cefr: str,
        options: list[str],
    ) -> str | None:
        """Map a documented language level to bounded localized ATS bands.

        One scale, one owner: ``option_matching.language_level_option``. This
        kept its own alias ladder, which offered "A1" before "A2" and read C1
        as "Advanced", so the same record landed on different rungs depending
        on which path answered the field.
        """
        from .ai.option_matching import language_level_option

        if not options:
            return None
        return language_level_option(list(options), str(raw_level or ""), str(cefr or ""))

    def remember_verified_answer(
        self,
        *,
        label: str,
        field_type: str,
        options: list[str],
        answer: str,
        context_text: str,
        job: JobContext,
        canonical_intent: str = "",
        source: str = "FORM_ACCEPTED",
        confidence: float = 1.0,
        evidence_level: str = "DOM",
        widget_signature: str = "",
        grounding_keys: list[str] | None = None,
    ) -> bool:
        """Persist an eligible mapping with delivery evidence and origin.

        Committed choices may use DOM_VERIFIED evidence. Free text still waits
        for SUBMISSION or MANUAL_CONFIRMED: a widget may display text without
        accepting it. Submission records server acceptance, not factual truth;
        provenance records the answer's origin separately. Legacy rows retain
        unknown provenance rather than gaining an invented profile authority.

        This deliberately refuses identity/profile values, credentials,
        employment-current facts, salary, and long-form application prose.
        Those domains already have authoritative/profile or job-specific owners
        and must never be replaced by a stale global answer.  Reusable choice
        mappings are narrow-scoped and evidence-gated.
        """
        value = str(answer or "").strip()
        if not value or str(field_type or "").casefold() in {"password", "file"}:
            return False
        proof = str(evidence_level or "DOM").strip().upper()
        # V104. DOM_VERIFIED is admitted, but ONLY for controls whose commitment
        # can actually be proven.
        #
        # The caution in the docstring above is real and was the source of most
        # of this project's wrong answers: a Select2/Vuetify widget happily
        # displays typed text without committing an option. That risk lives
        # almost entirely in FREE TEXT. A choice control is different: the
        # verifier reads its committed state (selected option / checked box),
        # so "it is in the DOM" and "it was accepted by the widget" are the same
        # statement there.
        #
        # So: choices may be remembered from live verification, free text still
        # waits for submission proof.
        if proof == "DOM_VERIFIED":
            family = self.db._field_family(field_type)
            if not options or family not in {"choice", "checkbox", "checkbox_group"}:
                return False
        elif proof not in {"SUBMISSION", "MANUAL_CONFIRMED"}:
            return False
        q = normalize_text(label)
        blob = normalize_text(f"{label} {context_text[:500]}")
        blocked = (
            "first name", "last name", "full name", "email", "phone",
            "linkedin", "street address", "address line", "postal code",
            "zip code", "current company", "current employer",
            "current job title", "current position", "salary", "compensation",
            "cover letter", "motivation letter", "why are you applying",
            "why do you want", "date of birth", "passport", "national id",
            "social security", "bank", "iban", "disability", "health",
            "criminal", "conviction", "ethnicity", "race", "religion",
            "sexual orientation", "veteran", "categorie protette",
        )
        if any(marker in blob for marker in blocked):
            return False
        if str(field_type or "").casefold() == "textarea" or len(value) > 240:
            return False

        semantic = self._semantic_key(self._clean_label(label), context_text)
        intent = str(canonical_intent or "").strip().upper()
        # Free text without an explicit semantic owner is too easy to reuse in
        # the wrong job.  Choices are safe because materialization must match a
        # currently visible option; short numeric skill/experience facts are
        # scoped to this job unless a deterministic domain owns them.
        family = self.db._field_family(field_type)
        reusable = bool(options) or family in {"choice", "checkbox", "checkbox_group"}
        if reusable:
            scope_type, scope_value = self._default_scope(semantic, job)
        else:
            scope_type, scope_value = "JOB", job.job_id
        from .learning_evidence import answer_provenance

        provenance = answer_provenance(
            source=source, grounding_keys=list(grounding_keys or []),
            profile=self.profile.data, job_id=job.job_id,
            company=job.company, country=self.profile.country_from_text(job.location),
            intent=intent,
        )
        self.db.save_answer(
            semantic_key=semantic,
            normalized_question=q,
            raw_question=label,
            field_type=field_type,
            options=list(options or []),
            answer=value,
            scope_type=scope_type,
            scope_value=scope_value,
            status="VERIFIED",
            source=source,
            canonical_intent=intent,
            reusable=reusable,
            confidence=confidence,
            evidence_level=proof,
            widget_signature=widget_signature,
            provenance=provenance,
            reuse_context=self._reuse_context(job),
        )
        return True

    def reject_verified_answer(
        self,
        *,
        label: str,
        field_type: str,
        answer: str,
        context_text: str = "",
        error: str = "",
    ) -> int:
        semantic = self._semantic_key(self._clean_label(label), context_text)
        return self.db.reject_answer(
            semantic_key=semantic,
            field_type=field_type,
            answer=answer,
            error=error,
        )

    def _profile_answer(
        self,
        label: str,
        request: AnswerRequest,
        job: JobContext,
    ) -> str | None:
        q = normalize_text(label)
        context = normalize_text(request.context_text)
        personal = self.profile.personal
        prefs = self.profile.preferences

        german_name = german_profile_name_kind(label)
        if german_name:
            return str(personal.get(german_name) or (" ".join(str(personal.get(k) or "") for k in ("first_name", "last_name")).strip() if german_name == "full_name" else "")) or None

        profile_aliases: tuple[tuple[tuple[str, ...], str], ...] = (
            (("first name", "given name", "forename", "voornaam", "vorname", "prenom", "nome"), "first_name"),
            (("last name", "surname", "family name", "achternaam", "nachname", "nom de famille", "cognome"), "last_name"),
            (("full name", "name and surname", "vollstandiger name", "vollständiger name"), "full_name"),
            (("email", "e-mail", "e mail adresse", "email adresse"), "email"),
            (("phone number", "mobile phone", "telephone", "telefoonnummer", "telefonnummer", "telefon", "mobiltelefon", "handynummer"), "phone"),
            (("linkedin",), "linkedin_url"),
            (("website", "portfolio"), "website"),
            (("country region of citizenship", "citizenship", "nationality"), "country_citizenship"),
            (("country region of residence", "country of residence", "land", "country", "pays", "paese", "pais", "kraj"), "country_residence"),
            (("state province county", "state", "province", "bundesland"), "state"),
            (("city", "woonplaats", "stadt", "wohnort", "ort", "ville", "citta"), "city"),
            (("street address", "address line", "strasse", "straße", "anschrift", "adresse"), "street_address"),
            (("postal code", "zip code", "postcode", "postleitzahl", "plz"), "postal_code"),
            (("current last position title", "current position title", "current job title", "aktuelle position", "aktuelle berufsbezeichnung"), "current_position_title"),
            (("gender", "geslacht", "geschlecht", "genre", "sesso"), "gender"),
            (("salutation", "honorific", "anrede", "anredetitel", "civilite", "civilité", "tratamiento"), "title"),
        )
        # The second and third address lines hold no profile fact: the
        # "address line" alias below wrote the whole address into Oracle's
        # optional Address Line 2 and 3 as well as Line 1.
        if re.search(r"\baddress (?:line )?[23]\b", q):
            return None
        # A tick box takes a state, never a fact: "Securitas can use my phone
        # number for ... SMS." was offered 5301234566 on every pass.
        # "Please STATE the date you are available" asks for a date; the verb was
        # read as the field State and "Istanbul" went into it (H-FARM).
        q = re.sub(r"\bstate (?=(?:the|your|whether|if|which|why|how|any|what|when|in|on|a|below|here)\b)|\bplease state\b", " ", q)
        choice_control = str(request.field_type or "").casefold() in {"checkbox", "checkbox_group", "radio"}
        for markers, key in profile_aliases:
            if choice_control and key not in {"gender", "title"}:
                continue
            # A profile alias names a fact, not a substring: German "ort"
            # must not match "portfolio" when the website fact is absent.
            if any(re.search(r"(?<!\w)" + re.escape(normalize_text(marker)) + r"(?!\w)", q) for marker in markers):
                # Another owner's name or phone is not the applicant's: "list any
                # relatives working here, their full name" got the applicant's own.
                if key in _CONTACT_FACTS:
                    from .form_engine.constants import FormEngineConstants  # form_engine imports this module

                    if FormEngineConstants._OTHER_OWNER_RX.search(q):
                        return None
                value = personal.get(key)
                if value not in (None, ""):
                    return str(value)
                return None

        # "Academic title" is Dr./Prof., never the form of address.
        if q in {"title", "form of address"}:
            return str(personal.get("title") or personal.get("honorific") or "") or None

        if is_name_prefix(q, context):
            return None
        if "phone country" in q or "country code" in q or "prefix" in q or "landervorwahl" in q or "ländervorwahl" in q:
            return str(personal.get("phone_country_code") or applicant.dial_code())

        if self._contains(q, CONSENT_MARKERS):
            if self._is_marketing(q) or _DECLINED_CONSENT_RX.search(q):
                return "No"
            if request.required and self.auto_accept_required_consents:
                return "Yes"

        if self._is_marketing(q):
            return "No"

        # "Which languages are you proficient in at a business level (e.g.,
        # English, German, Spanish)?" asks for a LIST; the names after "e.g."
        # are examples. It got English's level "Professional" (osapiens).
        asks_list = re.search(r"\b(?:which|what) (?:other )?languages\b|\blanguages? (?:do|can) you speak\b", q)
        language = "" if asks_list else self._language_from_question(re.sub(r"\b(?:e g|eg|for example|such as)\b.*$", "", q))
        if language and self._contains(q, ("proficiency", "level", "vaardigheid", "niveau", "kenntnisse", "sprachkenntnisse", "sprachniveau", "maitrise", "livello")):
            value = prefs.get(f"{language}_level")
            if value:
                return str(value)

        boolean_preferences: tuple[tuple[tuple[str, ...], str], ...] = (
            (("remote work", "work remotely", "remote setting", "homeoffice", "mobiles arbeiten", "remote arbeit"), "remote_work"),
            (("hybrid", "hybrid setting", "hybrides arbeiten"), "hybrid_work"),
            (("onsite", "on site", "on-site", "office setting", "come to the office", "vor ort", "im buro", "im büro"), "onsite_work"),
            (("willing to travel", "business travel", "reisebereitschaft", "dienstreisen"), "willing_to_travel"),
            (("relocate", "relocation", "umzugsbereit", "umzugsbereitschaft", "umzug"), "willing_to_relocate"),
            (("driving license", "driver s license", "driving licence", "rijbewijs", "fuhrerschein", "führerschein"), "driving_license"),
            (("permanent employment", "permanent position", "job in loondienst", "cdi", "not freelance", "employment contract", "festanstellung", "unbefristete stelle"), "permanent_employment"),
        )
        for markers, key in boolean_preferences:
            if self._contains(q, markers) and key in prefs:
                return "Yes" if bool(prefs[key]) else "No"

        # Generic total work-experience questions are not technology-specific.
        # Keep this ahead of dynamic skill extraction so they never become a
        # fake skill and never receive Yes/No.
        generic_experience_markers = (
            "how many years of work experience",
            "total years of work experience",
            "years of professional experience",
            "total professional experience",
            "overall work experience",
            "wie viele jahre berufserfahrung",
            "gesamte berufserfahrung",
            "berufserfahrung insgesamt",
        )
        if self._contains(q, generic_experience_markers):
            return str(prefs.get("total_years_experience", 3))

        if self._contains(q, ("notice period", "opzegtermijn", "kundigungsfrist", "kündigungsfrist")):
            return str(prefs.get("notice_period_days", 0))
        if self._contains(q, ("when can you start", "available to start", "earliest start", "start date availability", "wann konnen sie anfangen", "wann können sie anfangen", "fruhestmoglicher eintrittstermin", "frühestmöglicher eintrittstermin", "verfugbar ab", "verfügbar ab")):
            return str(prefs.get("start_availability", "Immediately"))
        if self._contains(q, ("salary", "compensation expectation", "expected pay", "salary expectation", "gehaltsvorstellung", "wunschgehalt", "gehaltserwartung", "jahresgehalt")):
            # One salary owner: a fixed monthly euro figure went to a yearly
            # dollar question (2026-12-26).
            from .ai.semantic_guard import plan_from_profile_object
            data = dict(getattr(self.profile, "data", {}) or {})
            plan = plan_from_profile_object(
                "SALARY_EXPECTATION", options=list(request.options or []), profile=self.profile, job=job,
                required=True, question=label, profile_data=data, kind=str(getattr(request, "kind", "") or "text"))
            return str(plan.get("value") or "") or None if isinstance(plan, dict) else None

        # Prefer explicit target-country evidence from the question/context
        # when a manually opened tab has no LinkedIn location metadata.
        country = self.profile.country_from_text(
            f"{job.location} {label} {request.context_text[:800]}"
        )
        may_work_there = bool(country) and applicant.work_authorized_in(country)
        if self._contains(q, NEEDS_WORK_PERMIT_MARKERS):
            if not country:
                return None
            return "No" if may_work_there else "Yes"
        if self._contains(q, WORK_AUTH_MARKERS):
            if not country:
                return None
            return "Yes" if may_work_there else "No"
        if self._contains(q, SPONSORSHIP_MARKERS):
            if not country:
                return None
            return "No" if may_work_there else "Yes"

        repeated = self._repeated_section_answer(q, context)
        if repeated is not None:
            return repeated

        skill_boolean = self._skill_boolean_answer(q, request)
        if skill_boolean is not None:
            return skill_boolean

        if self._contains(q, ("currently employed", "are you employed", "derzeit beschaftigt", "derzeit beschäftigt", "aktuell beschaftigt", "aktuell beschäftigt")):
            return "Yes" if any(bool(item.get("is_current")) for item in self.profile.work_experience) else "No"
        if self._contains(q, ("currently studying", "are you a student", "studieren sie derzeit", "sind sie student")):
            return "No"

        if self._contains(q, ("certification", "certificate", "certificaat", "zertifikat")):
            certifications = normalize_text(" ".join(self.profile.certifications))
            mentioned = [token for token in re.findall(r"[a-z0-9+#.-]{2,}", q) if token in certifications]
            if mentioned:
                return "Yes"
            # Do not invent certifications; unknown certification questions are asked.
            return None

        return None

    def _skill_boolean_answer(self, q: str, request: AnswerRequest) -> str | None:
        if request.field_type not in {"radio", "select", "combobox", "checkbox"}:
            return None
        if not request.options or not any(find_option(word, request.options) for word in ("Yes", "No")):
            return None
        if not self._contains(q, ("experience", "background", "worked with", "familiar with", "knowledge of")):
            return None
        for key, aliases in SKILL_ALIASES.items():
            if any(normalize_text(alias) in q for alias in aliases):
                row = self.db.get_skill(key)
                years = float(row["years"]) if row is not None else float(self.profile.seed_skills().get(key, 0))
                return "Yes" if years > 0 else "No"
        return None

    def _repeated_section_answer(self, q: str, context: str) -> str | None:
        for item in self.profile.work_experience:
            company = normalize_text(str(item.get("company", "")))
            title = normalize_text(str(item.get("job_title", "")))
            if not ((company and company in context) or (title and title in context)):
                continue
            mapping = {
                "job title": "job_title",
                "position title": "job_title",
                "company name": "company",
                "description": "description",
                "location": "location",
                "start date": "start_date",
                "end date": "end_date",
            }
            if q == "company":
                return str(item.get("company", ""))
            for marker, key in mapping.items():
                if marker in q:
                    return str(item.get(key, ""))
            if "current position" in q:
                return "Yes" if item.get("is_current") else "No"

        for item in self.profile.education:
            school = normalize_text(str(item.get("school", "")))
            if not (school and school in context):
                continue
            mapping = {
                "school": "school",
                "degree": "degree",
                "major": "major",
                "field of study": "major",
                "description": "description",
                "location": "location",
                "start date": "start_date",
                "end date": "end_date",
            }
            for marker, key in mapping.items():
                if marker in q:
                    return str(item.get(key, ""))
            if "current study" in q:
                return "Yes" if item.get("is_current") else "No"
        return None

    def _experience_answer(
        self,
        label: str,
        request: AnswerRequest,
        job: JobContext,
        *,
        allow_prompt: bool = True,
    ) -> str | None:
        q = normalize_text(label)
        if not self._contains(q, YEARS_MARKERS):
            return None

        skill_key = ""
        display = ""
        for key, aliases in SKILL_ALIASES.items():
            if any(normalize_text(alias) in q for alias in aliases):
                skill_key = key
                display = aliases[0]
                break
        if not skill_key:
            display = self._extract_dynamic_skill(label)
            if not display:
                return None
            skill_key = "dynamic::" + canonical_key(display)

        row = self.db.get_skill(skill_key)
        if row is None:
            if not allow_prompt:
                return None
            print("\n" + "=" * 72)
            print("YENİ TECRÜBE SORUSU")
            print(f"Şirket   : {job.company or '-'}")
            print(f"Pozisyon : {job.title or '-'}")
            print(f"Soru     : {label}")
            print(f"Beceri   : {display}")
            play_soft_alert()
            raw = timed_console_input(
                f"Deneyim yılı [{self.timeout_seconds} sn]: ", self.timeout_seconds
            )
            if raw is None:
                raise SkipCurrentJob("Tecrübe sorusuna süre içinde cevap verilmedi.")
            try:
                years = float(raw.strip().replace(",", "."))
            except ValueError as exc:
                raise SkipCurrentJob("Geçersiz deneyim yılı girildi.") from exc
            self.db.set_skill(skill_key, display, years)
        else:
            years = float(row["years"])

        answer = str(int(years)) if years.is_integer() else str(years)
        matched = find_option(answer, request.options)
        return matched if matched is not None else answer

    @staticmethod
    def _extract_dynamic_skill(label: str) -> str:
        """Extract the technology/topic from multilingual experience questions.

        This is intentionally conservative: it only runs after the question has
        already matched YEARS_MARKERS. The resulting display name is kept human
        readable, while the database key is canonicalized separately.
        """

        cleaned = re.sub(r"\s+", " ", str(label or "")).strip()
        normalized = normalize_text(cleaned)
        for pattern in EXPERIENCE_SKILL_PATTERNS:
            match = re.search(pattern, normalized, flags=re.I)
            if not match:
                continue
            candidate = match.group(1).strip(" ?*.,:;-")
            candidate = EXPERIENCE_TRAILING_NOISE.sub("", candidate).strip(" ?*.,:;-")
            candidate = re.sub(
                r"\b(?:at least|minimum|more than|over|minimaal|ten minste|"
                r"mindestens|au moins|al menos|almeno)\s*"
                r"\d+(?:[.,]\d+)?\s*(?:years?|jaar|jaren|jahre?|ans?|anos?|anni)\b",
                "",
                candidate,
                flags=re.I,
            ).strip(" ?*.,:;-")
            if candidate and len(candidate) <= 120:
                return candidate
        return ""

    def _ask_user(
        self,
        request: AnswerRequest,
        job: JobContext,
        semantic: str,
        suggested: str | None = None,
    ) -> str:
        print("\n" + "=" * 72)
        print("YENİ / BELİRSİZ SORU")
        print(f"Şirket   : {job.company or '-'}")
        print(f"Pozisyon : {job.title or '-'}")
        print(f"Konum    : {job.location or '-'}")
        print(f"Soru     : {request.label}")
        print(f"Tür      : {request.field_type}")
        is_multi = request.field_type == "checkbox_group"
        if request.options:
            print("Seçenekler:")
            for index, option in enumerate(request.options, 1):
                print(f"  {index}. {option}")
            if is_multi:
                print("Birden fazla seçim için virgülle ayır: 1,3")
        if suggested:
            print(f"Önerilen : {suggested}")
        print(":skip = ilanı atla, :manual = tarayıcıda elle tamamla")
        play_soft_alert()

        empty_attempts = 0
        while True:
            raw = timed_console_input(
                f"Cevap [{self.timeout_seconds} sn]: ", self.timeout_seconds
            )
            if raw is None:
                raise SkipCurrentJob(
                    f"{self.timeout_seconds} saniye içinde cevap verilmedi."
                )
            raw = raw.strip()
            if raw.casefold() == ":skip":
                raise SkipCurrentJob("Kullanıcı ilanı atladı.")
            if raw.casefold() == ":manual":
                raise ManualCheckpoint("Kullanıcı manuel tamamlama seçti.")
            if not raw and suggested:
                raw = suggested
            if not raw:
                empty_attempts += 1
                if empty_attempts >= 2:
                    raise ManualCheckpoint(
                        f"Zorunlu soruya boş cevap verildi: {request.label}",
                        code="missing_required_answer",
                        recoverable=False,
                    )
                print(
                    "Boş cevap kaydedilmedi. Bir kez daha deneyebilirsin; "
                    "tekrar boş bırakırsan ilan manual'a ayrılır."
                )
                continue

            if is_multi and request.options:
                answer = self._resolve_multiple(raw, request.options)
                if answer is None:
                    print("Seçenekleri virgülle ayırarak numara veya metin olarak yaz.")
                    continue
            else:
                answer = self._resolve_single(raw, request.options)
                if answer is None:
                    print("Seçenek numarasını veya seçenek metnini yaz.")
                    continue

            scope_type, scope_value = self._default_scope(semantic, job)
            from .learning_evidence import answer_provenance
            self.db.save_answer(
                semantic_key=semantic,
                normalized_question=normalize_text(request.label),
                raw_question=request.label,
                field_type=request.field_type,
                options=request.options,
                answer=answer,
                scope_type=scope_type,
                scope_value=scope_value,
                source="USER_STATEMENT",
                provenance=answer_provenance(
                    source="USER_STATEMENT", grounding_keys=[], profile=self.profile.data,
                    job_id=job.job_id, company=job.company,
                    country=self.profile.country_from_text(job.location), intent=semantic,
                ),
                reuse_context=self._reuse_context(job),
            )
            return answer

    @staticmethod
    def _resolve_single(raw: str, options: list[str]) -> str | None:
        if not options:
            return raw
        if raw.isdigit():
            index = int(raw)
            if 1 <= index <= len(options):
                return options[index - 1]
        return find_option(raw, options)

    @staticmethod
    def _resolve_multiple(raw: str, options: list[str]) -> str | None:
        tokens = [token.strip() for token in raw.split(",") if token.strip()]
        resolved: list[str] = []
        for token in tokens:
            candidate = token
            if token.isdigit():
                index = int(token)
                if 1 <= index <= len(options):
                    candidate = options[index - 1]
            choice = find_option(candidate, options)
            if choice is None:
                return None
            if choice not in resolved:
                resolved.append(choice)
        return "||".join(resolved) if resolved else None

    #: Question types the topic key is allowed to build. Each entry is
    #: (type name, markers that identify it). Order matters: the first match
    #: wins, so the most specific families are listed first.
    TOPIC_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("salary_expectation", (
            "salary expectation", "expected salary", "salary requirement",
            "expectativas salariales", "pretension salarial", "gehaltsvorstellung",
            "salariskosten", "salarisindicatie", "pretention salariale",
            "maas beklenti",
        )),
        # A day/hour rate is NOT a monthly salary. They were merging, which
        # would have offered a daily figure as an annual expectation.
        ("contract_rate", (
            "day rate", "daily rate", "hourly rate", "rate expectation",
            "tarifa diaria", "tarifa por hora", "tagessatz", "stundensatz",
            "dagtarief", "uurtarief", "taux journalier",
        )),
        ("notice_period", (
            "notice period", "when can you start", "available to start",
            "start date availability", "kundigungsfrist", "opzegtermijn",
            "preaviso", "ise baslama",
        )),
        ("residence_country", (
            "currently living in", "currently reside", "do you live in",
            "are you based in", "resident of", "wohnen sie in", "woont u in",
            "vives en", "resides en",
        )),
        ("work_permission_country", (
            "authorized to work", "authorised to work", "eligible to work",
            "legally able to work", "right to work", "bevoegd om in",
            "berechtigt in", "autorizado para trabajar",
        )),
        ("education_level", (
            "level of education", "have you completed the following level",
            "highest education", "highest level of education", "educational level",
            "hoogste opleiding", "hochster abschluss", "nivel de estudios",
        )),
        ("certification", (
            "certification", "certificate", "certified", "zertifizierung",
            "certificacion", "sertifika",
        )),
        ("work_mode", (
            "comfortable commuting", "willing to relocate", "work remotely",
            "remote work", "hybrid", "on site", "onsite", "willing to travel",
        )),
        ("tool_experience", (
            "do you have experience with", "experience using",
            "have you worked with", "ervaring met", "erfahrung mit",
            "experiencia con",
        )),
    )

    @staticmethod
    def _word_present(needle: str, haystack: str) -> bool:
        """Whole-word containment, so a short token cannot match inside a word."""
        edge = "(^|" + chr(92) + "s)"
        tail = "($|" + chr(92) + "s|[?.,!'])"
        return bool(re.search(edge + re.escape(needle) + tail, haystack))

    def _discriminators(self, q: str) -> tuple[str, ...]:
        """Subjects that make two same-type questions genuinely different.

        Germany vs Portugal, HTML vs Javascript, Master's vs Bachelor's.
        If two questions disagree here they can never share an answer,
        whatever their wording similarity says.
        """
        found: set[str] = set()
        for country in DISCRIMINATOR_COUNTRIES:
            if self._word_present(country, q):
                found.add("c:" + country)
        for language, aliases in LANGUAGE_NAMES.items():
            if any(self._word_present(normalize_text(a), q) for a in aliases):
                found.add("l:" + language)
        for skill, aliases in SKILL_ALIASES.items():
            if any(normalize_text(alias) in q for alias in aliases):
                found.add("s:" + skill)
        for level in DISCRIMINATOR_EDUCATION:
            if self._word_present(level, q):
                found.add("e:" + level)
        for mode in DISCRIMINATOR_WORK_MODE:
            if self._word_present(mode, q):
                found.add("w:" + mode)
        # Bare uppercase acronyms in the ORIGINAL label are product or
        # certification names (CCNP, JNCIA, AWS, SAP). They are the whole
        # difference between two otherwise identical certification questions.
        acronym = chr(92) + "b[A-Z]{2,}[0-9]*" + chr(92) + "b"
        for token in re.findall(acronym, self._acronym_source):
            if token not in {"AND", "OR", "THE", "YES", "NO", "IT", "HR", "CV"}:
                found.add("a:" + token.lower())
        # Numbers change the question: "at least 3 years" vs "at least 5 years".
        number = chr(92) + "b" + chr(92) + "d{1,3}" + chr(92) + "b",
        for value in re.findall(number[0], q):
            found.add("n:" + value)
        return tuple(sorted(found))

    def _topic_key(self, label: str) -> str:
        """``topic::<family>::<subjects>`` when confident, else "".

        Fails closed on purpose: no recognised family, or a script we cannot
        tokenise, means the caller keeps the exact:: key it has always used.
        """
        q = normalize_text(label)
        if not q or len(q) < 8:
            return ""
        # normalize_text() strips non-latin scripts, so a CJK question collapses
        # to almost nothing and must never be topic-matched.
        if len(re.sub(r"[^a-z]", "", q)) < 8:
            return ""
        family = ""
        for name, markers in self.TOPIC_FAMILIES:
            if self._contains(q, markers):
                family = name
                break
        if not family:
            return ""
        parts = self._discriminators(q)
        return f"topic::{family}" + ("::" + "|".join(parts) if parts else "")

    def _semantic_key(self, label: str, context: str) -> str:
        q = normalize_text(label)
        if self._contains(q, NEEDS_WORK_PERMIT_MARKERS):
            return "work_permit_required"
        if self._contains(q, SPONSORSHIP_MARKERS):
            return "visa_sponsorship"
        if self._contains(q, WORK_AUTH_MARKERS):
            return "work_authorization"
        if self._contains(q, CONSENT_MARKERS):
            return "required_privacy_consent"
        if self._is_marketing(q):
            return "marketing_opt_in"
        if self._contains(q, ("salary", "compensation expectation", "expected pay")):
            return "salary_monthly"
        language = self._language_from_question(q)
        # Substring on purpose: German writes "Deutschkenntnisse" as one word.
        if language and any(word in q for word in ("proficiency", "level", "niveau", "kenntnisse")):
            return f"language_level::{language}"
        for key, aliases in SKILL_ALIASES.items():
            if any(_names_skill(q, alias) for alias in aliases):
                return f"skill::{key}"
        if self._contains(q, YEARS_MARKERS):
            return f"experience::{canonical_key(label)}"
        # Reuse the same custom question globally across different jobs. Context
        # is only appended for repeated work/education card fields where labels
        # such as "Start Date" or "Company" legitimately occur many times.
        repeated_markers = (
            "job title", "company", "description", "location", "start date",
            "end date", "current position", "school", "degree", "major",
            "field of study", "current study"
        )
        if self._contains(q, repeated_markers):
            context_key = canonical_key(context)[:80]
            return f"exact::{canonical_key(label)}" + (f"::{context_key}" if context_key else "")
        # A recognised topic merges rewordings of the SAME subject; everything
        # else keeps the historical exact key.
        self._acronym_source = str(label or "")
        topic = self._topic_key(label)
        if topic:
            return topic
        return f"exact::{canonical_key(label)}"

    def _scopes(self, job: JobContext, semantic: str) -> list[tuple[str, str]]:
        result = [("JOB", job.job_id)]
        if job.company:
            result.append(("COMPANY", normalize_text(job.company)))
        if semantic in {
            "visa_sponsorship", "work_authorization", "work_permit_required",
            "salary_monthly",
        }:
            result.append(
                ("COUNTRY", self.profile.country_from_text(job.location) or "unknown")
            )
        result.append(("GLOBAL", "*"))
        return result

    def _default_scope(self, semantic: str, job: JobContext) -> tuple[str, str]:
        if semantic in {
            "visa_sponsorship", "work_authorization", "work_permit_required",
            "salary_monthly",
        }:
            return "COUNTRY", self.profile.country_from_text(job.location) or "unknown"
        if semantic.startswith("exact::") and job.company:
            return "GLOBAL", "*"
        return "GLOBAL", "*"

    @staticmethod
    def _language_from_question(q: str) -> str:
        for language, aliases in LANGUAGE_NAMES.items():
            if any(normalize_text(alias) in q for alias in aliases):
                return language
        return ""

    @staticmethod
    def _clean_label(value: str) -> str:
        value = re.sub(r"\s+", " ", value or "").strip()
        value = re.sub(r"\s+required\s*$", "", value, flags=re.I)
        value = re.sub(r"\s*\*\s*$", "", value)
        # Some ATS pages duplicate a label in accessibility markup.
        midpoint = len(value) // 2
        for offset in range(-4, 5):
            split = midpoint + offset
            if 0 < split < len(value):
                left = value[:split].strip()
                right = value[split:].strip()
                if normalize_text(left) and normalize_text(left) == normalize_text(right):
                    return left
        return value.strip()

    @staticmethod
    def _contains(value: str, markers: Iterable[str]) -> bool:
        # Word-start, like semantic_base._contains_any; stems stay open.
        return any(
            re.search(rf"(?<!\w){re.escape(normalize_text(marker))}", value)
            for marker in markers if normalize_text(marker)
        )

    @classmethod
    def _is_marketing(cls, value: str) -> bool:
        return cls._contains(value, MARKETING_MARKERS) or bool(_ADVERTISING_RX.search(value))
