from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import AppConfig
from .models import FileBundle
from .credential_vault import CredentialVault
from .cover_letter import CoverLetterSelector
from .utils import load_json, normalize_text
from ... import obs

COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "netherlands": ("netherlands", "nederland", "holland"),
    "belgium": ("belgium", "belgie", "belgique", "belgien"),
    "ireland": ("ireland", "eire"),
    "united kingdom": ("united kingdom", "uk", "england", "scotland", "wales"),
    "germany": ("germany", "deutschland"),
    "austria": ("austria", "osterreich"),
    "switzerland": ("switzerland", "schweiz", "suisse", "svizzera"),
    "france": ("france",),
    "sweden": ("sweden", "sverige"),
    "norway": ("norway", "norge"),
    "denmark": ("denmark", "danmark"),
    "finland": ("finland", "suomi"),
    "italy": ("italy", "italia"),
    "spain": ("spain", "espana", "españa"),
    "portugal": ("portugal",),
    "poland": ("poland", "polska"),
    "czechia": ("czechia", "czech republic", "cesko"),
    "turkiye": ("turkiye", "turkey", "türkiye"),
    # This table names the SCOPE a learned answer is filed under, so a missing
    # country is not merely a lookup miss: every unrecognised location shares
    # the single bucket "unknown", and a work-authorization answer learned for
    # one country would be replayed for another. It is deliberately separate
    # from app/country_pay.py's richer table -- matching here is a bare
    # substring, so "us" would match Belarus and Aarhus.
    "united states": ("united states", "united states of america", "usa"),
    "canada": ("canada",),
}


@dataclass(slots=True)
class ProfileStore:
    config: AppConfig
    data: dict[str, Any]
    secrets: dict[str, Any]

    @classmethod
    def load(cls, config: AppConfig) -> "ProfileStore":
        profile_path = config.path("profile")
        data = load_json(profile_path)
        secrets_path = config.path("secrets")
        secrets: dict[str, Any] = {}
        if secrets_path.exists():
            try:
                secrets = load_json(secrets_path)
            except (OSError, ValueError, json.JSONDecodeError):
                secrets = {}
        return cls(config=config, data=data, secrets=secrets)

    @property
    def personal(self) -> dict[str, Any]:
        return dict(self.data.get("personal", {}))

    @property
    def preferences(self) -> dict[str, Any]:
        return dict(self.data.get("preferences", {}))

    @property
    def work_experience(self) -> list[dict[str, Any]]:
        return list(self.data.get("work_experience", []))

    @property
    def education(self) -> list[dict[str, Any]]:
        return list(self.data.get("education", []))

    @property
    def certifications(self) -> list[str]:
        return [str(item) for item in self.data.get("certifications", [])]

    def seed_skills(self) -> dict[str, float]:
        return {
            str(key): float(value)
            for key, value in self.data.get("skills_years", {}).items()
        }

    @staticmethod
    def country_from_text(value: str) -> str:
        normalized = normalize_text(value)
        for canonical, aliases in COUNTRY_ALIASES.items():
            if any(normalize_text(alias) in normalized for alias in aliases):
                return canonical
        return ""

    def _cover_letter_selector(self) -> CoverLetterSelector:
        raw = self.config.raw.get("cover_letters", {})
        search_paths = raw.get("search_paths") or [
            self.config.project_root / "assets" / "cover_letters",
            Path.home() / "Desktop",
            Path.home() / "OneDrive" / "Desktop",
        ]
        files = raw.get("files") or {}
        return CoverLetterSelector(
            search_paths=search_paths,
            files={str(k): str(v) for k, v in dict(files).items()},
            fallback_category=str(raw.get("fallback_category") or "systems_infrastructure"),
        )

    def cover_letter_choice(self, *, title: str = "", description: str = ""):
        return self._cover_letter_selector().choose(title=title, description=description)

    def files_for_job(self, location: str, *, title: str = "", description: str = "", company: str = "") -> FileBundle:
        # One CV for every country and ATS. Country detection is retained only
        # as metadata; it no longer changes which resume is uploaded.
        country = self.country_from_text(location)
        resume = self.config.file_path("photo_resume")
        rule = "default_resume"
        # A Turkish advert gets the Turkish CV; everything else keeps the
        # standard one. The decision is the advert's language, not its country,
        # so a Turkish posting hosted abroad is still handled correctly.
        turkish = self._turkish_resume()
        if turkish is not None:
            try:
                from app.lang_detect import is_turkish

                if is_turkish(description):
                    resume = turkish
                    rule = "turkish_description"
            except Exception as _obs_exc:  # noqa: BLE001 - never block on the detector
                obs.swallowed(_obs_exc, "files_for_job")
        letter = self.job_cover_letter(company=company, title=title, description=description, location=location)
        return FileBundle(
            resume=resume,
            cover_letter_text=letter.text_path if letter else self.config.file_path("cover_letter_text"),
            cover_letter_file=letter.docx if letter else None,
            rule=rule,
            detected_country=country or "unknown",
        )

    def _turkish_resume(self):
        """The Turkish CV, from config or sitting beside the standard one."""
        from pathlib import Path

        try:
            configured = str(self.config.files.get("turkish_resume") or "").strip()
        except Exception:  # noqa: BLE001
            configured = ""
        if configured:
            candidate = Path(configured)
            if candidate.is_file():
                return candidate
        try:
            standard = Path(self.config.file_path("photo_resume"))
            beside = standard.with_name(f"{standard.stem}_TR{standard.suffix}")
            if beside.is_file():
                return beside
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_turkish_resume")
        return None

    def previous_passwords(self, url: str) -> list[str]:
        """The applicant's older portal passwords (``ats_password_previous``).

        An account opened before the password changed still takes the old
        one (Hitachi Workday, 2026-11-10). Employer portals only: an identity
        provider never gets a guessed password.
        """
        host = urlsplit(url).netloc.casefold()
        if any(host == idp or host.endswith("." + idp)
               for idp in ("google.com", "linkedin.com", "microsoftonline.com", "live.com", "apple.com")):
            return []
        raw = self.personal.get("ats_password_previous") or []
        if isinstance(raw, str):
            raw = [raw]
        current = str(self.personal.get("ats_password") or "").strip()
        out = []
        for value in raw:
            value = str(value or "").strip()
            if value and value != current and value not in out:
                out.append(value)
        return out

    def credentials_for(self, url: str) -> dict[str, str]:
        # Current user-maintained fixed password wins over older generated
        # per-host vault entries.
        email = str(self.personal.get("email") or "").strip()
        fixed_password = str(self.personal.get("ats_password") or "").strip()
        # ats_password is the EMPLOYER portal's. An identity provider's login
        # takes only a record stored for that host (secrets below); the wrong
        # password there is a failed attempt on the applicant's real account.
        host = urlsplit(url).netloc.casefold()
        identity_provider = any(
            host == idp or host.endswith("." + idp)
            for idp in ("google.com", "linkedin.com", "microsoftonline.com", "live.com", "apple.com")
        )
        if email and fixed_password and not identity_provider:
            return {
                "email": email,
                "password": fixed_password,
                "status": "profile_fixed",
            }

        try:
            vault = CredentialVault(self.config.path("credential_vault"))
            generated = {} if identity_provider else vault.get(url)
            if generated.get("email") and generated.get("password"):
                return generated
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "credentials_for")

        credentials = self.secrets.get("credentials", {})
        if not isinstance(credentials, dict):
            return {}
        for pattern, values in credentials.items():
            if str(pattern).casefold() not in host or not isinstance(values, dict):
                continue
            cleaned = {
                str(key): str(value).strip()
                for key, value in values.items()
                if str(value).strip() and str(value).strip().casefold() not in {"replace-me", "changeme"}
            }
            return cleaned if cleaned.get("email") and cleaned.get("password") else {}

        return {}

    def job_cover_letter(self, *, company: str = "", title: str = "", description: str = "", location: str = ""):
        from ...job_cover_letter import prepare_letter

        return prepare_letter(
            root=self.config.project_root, company=company, title=title,
            description=description,
            template_path=self.cover_letter_choice(title=title, description=description).path,
            location=location,
        )

    def cover_letter_text(self, *, company: str = "", title: str = "", description: str = "", location: str = "") -> str:
        letter = self.job_cover_letter(company=company, title=title, description=description, location=location)
        return letter.text if letter else ""
