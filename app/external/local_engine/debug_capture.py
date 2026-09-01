from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

from .models import JobContext


def _safe_name(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(value or ""))
    return value.strip("._-")[:80] or "unknown"


class DebugCapture:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)

    def capture(
        self,
        page: Page | None,
        *,
        job: JobContext | None,
        stage: str,
        error: BaseException | str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        job_id = _safe_name(job.job_id if job else "no_job")
        prefix = self.directory / f"{stamp}_{job_id}_{_safe_name(stage)}"

        metadata: dict[str, Any] = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "stage": stage,
            "error_type": type(error).__name__ if isinstance(error, BaseException) else "",
            "error": str(error or ""),
            "job": {
                "job_id": job.job_id,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "linkedin_url": job.linkedin_url,
                "external_url": job.external_url,
                "ats_name": job.ats_name,
            }
            if job
            else None,
            "extra": extra or {},
        }

        if page is not None and not page.is_closed():
            try:
                metadata["page"] = {
                    "url": page.url,
                    "title": page.title(),
                    "frames": [frame.url for frame in page.frames],
                }
            except Exception as exc:
                metadata["page_error"] = str(exc)

            try:
                page.screenshot(path=str(prefix.with_suffix(".png")), full_page=True)
            except Exception as exc:
                metadata["screenshot_error"] = str(exc)

            try:
                prefix.with_suffix(".html").write_text(
                    page.content(), encoding="utf-8", errors="replace"
                )
            except Exception as exc:
                metadata["html_error"] = str(exc)

            try:
                visible_text = page.locator("body").inner_text(timeout=3_000)
                prefix.with_suffix(".txt").write_text(
                    visible_text, encoding="utf-8", errors="replace"
                )
            except Exception as exc:
                metadata["text_error"] = str(exc)

        prefix.with_suffix(".json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return prefix.with_suffix(".json")
