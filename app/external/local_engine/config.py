from __future__ import annotations

from app import settings

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .utils import resolve_path


@dataclass(frozen=True, slots=True)
class AppConfig:
    project_root: Path
    raw: dict[str, Any]

    @classmethod
    def load(cls, project_root: Path) -> "AppConfig":
        path = project_root / "config.json"
        raw = settings.load(path)
        config = cls(project_root=project_root, raw=raw)
        config.validate()
        return config

    def validate(self) -> None:
        required_sections = {"browser", "runtime", "files", "paths", "resume_rules"}
        missing = sorted(required_sections - self.raw.keys())
        if missing:
            raise ValueError(f"config.json eksik bölümler: {', '.join(missing)}")

        runtime = self.runtime
        for key in (
            "answer_timeout_seconds",
            "inactivity_timeout_seconds",
            "max_jobs_per_run",
            "max_result_pages",
            "max_steps_per_application",
        ):
            if int(runtime.get(key, 0)) <= 0:
                raise ValueError(f"runtime.{key} pozitif olmalı")

        for key in ("photo_resume", "international_resume", "cover_letter_text"):
            path = self.file_path(key)
            if not path.exists():
                raise FileNotFoundError(f"Dosya bulunamadı: {path}")

    @property
    def browser(self) -> dict[str, Any]:
        return dict(self.raw["browser"])

    @property
    def runtime(self) -> dict[str, Any]:
        return dict(self.raw["runtime"])

    @property
    def paths(self) -> dict[str, Any]:
        return dict(self.raw["paths"])

    @property
    def files(self) -> dict[str, Any]:
        return dict(self.raw["files"])

    @property
    def resume_rules(self) -> dict[str, Any]:
        return dict(self.raw["resume_rules"])

    def path(self, key: str) -> Path:
        return resolve_path(self.project_root, str(self.raw["paths"][key]))

    def file_path(self, key: str) -> Path:
        return resolve_path(self.project_root, str(self.raw["files"][key]))

    def get(self, section: str, key: str, default: Any = None) -> Any:
        return self.raw.get(section, {}).get(key, default)
