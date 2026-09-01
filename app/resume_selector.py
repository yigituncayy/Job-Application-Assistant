from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ResumeChoice:
    filename: str
    rule: str
    detected_country: str


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.casefold()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


# Yalnızca fotoğrafsız CV kullanılacak ülkeleri tanıyoruz.
# Bunların dışındaki her ülke ve tanınmayan konum varsayılan fotoğraflı CV'yi alır.
NO_PHOTO_ALIASES: dict[str, tuple[str, ...]] = {
    "Netherlands": ("netherlands", "nederland", "holland"),
    "United Kingdom": (
        "united kingdom",
        "great britain",
        "england",
        "scotland",
        "wales",
        "northern ireland",
        "uk",
    ),
    "Ireland": ("ireland", "republic of ireland", "eire"),
    "Belgium": ("belgium", "belgie", "belgique", "belgien"),
}


class ResumeSelector:
    def __init__(self, config: dict[str, Any]) -> None:
        linkedin = config.get("linkedin", {})
        resume_cfg = linkedin.get("resumes", {})

        legacy = str(linkedin.get("preferred_cv_exact", "")).strip()
        self.default_filename = str(
            resume_cfg.get("default_filename")
            or legacy
            or "Candidate_CV.pdf"
        ).strip()
        self.international_filename = str(
            resume_cfg.get("international_filename")
            or "Candidate_CV_International.pdf"
        ).strip()
        self.turkish_filename = str(
            resume_cfg.get("turkish_filename")
            or "Candidate_CV_TR.pdf"
        ).strip()
        self._validate()

    def _validate(self) -> None:
        if not self.default_filename:
            raise ValueError("Varsayılan CV dosya adı boş olamaz")
        if not self.international_filename:
            raise ValueError("International CV dosya adı boş olamaz")
        if self.default_filename.casefold() == self.international_filename.casefold():
            raise ValueError("Varsayılan ve international CV dosya adları farklı olmalı")
        if not self.turkish_filename:
            raise ValueError("Türkçe CV dosya adı boş olamaz")
        for filename in (
            self.default_filename, self.international_filename, self.turkish_filename
        ):
            if not filename.casefold().endswith(".pdf"):
                raise ValueError(f"CV dosyası PDF olmalı: {filename}")

    def select(self, location: str, description: str = "") -> ResumeChoice:
        """Pick the CV to submit.

        The rule is the advert's own language, not its country: a Turkish
        advert gets the Turkish CV, and everything else gets the standard one.
        Location is still reported so the log keeps saying where the job was.
        """
        try:
            from app.lang_detect import is_turkish

            turkish_advert = is_turkish(description)
        except Exception:  # noqa: BLE001 - never block an application on this
            turkish_advert = False

        if turkish_advert:
            return ResumeChoice(
                filename=self.turkish_filename,
                rule="turkish_description",
                detected_country=self.detect_no_photo_country(location) or "Türkiye",
            )

        return ResumeChoice(
            filename=self.default_filename,
            rule="default_photo",
            detected_country=self.detect_no_photo_country(location) or "Default/Other",
        )

    @staticmethod
    def detect_no_photo_country(location: str) -> str:
        normalized = _normalize(location)
        if not normalized:
            return ""

        padded = f" {normalized} "
        matches: list[tuple[int, str]] = []

        for country, aliases in NO_PHOTO_ALIASES.items():
            for alias in aliases:
                alias_normalized = _normalize(alias)
                pattern = rf"(?<![a-z0-9]){re.escape(alias_normalized)}(?![a-z0-9])"
                if re.search(pattern, padded):
                    matches.append((len(alias_normalized), country))

        if not matches:
            return ""

        matches.sort(reverse=True)
        return matches[0][1]

    # Eski testler veya çağrılar için uyumluluk.
    @staticmethod
    def detect_country(location: str) -> str:
        return ResumeSelector.detect_no_photo_country(location)
