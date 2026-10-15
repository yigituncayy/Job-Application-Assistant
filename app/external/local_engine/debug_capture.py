from __future__ import annotations
from .probe.vendor_frames import app_frames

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


_PW_AFTER = re.compile(r'(<input\b[^>]*type="password"[^>]*\bvalue=")[^"]*(")', re.I)
_PW_BEFORE = re.compile(r'(<input\b[^>]*\bvalue=")[^"]*("[^>]*type="password")', re.I)


def mask_password_values(html: str) -> str:
    """A captured page never carries the typed password."""
    return _PW_BEFORE.sub(r"\1***\2", _PW_AFTER.sub(r"\1***\2", str(html or "")))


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
                    mask_password_values(page.content()), encoding="utf-8", errors="replace"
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

            # EVERY FRAME, WITH ITS CONTROL COUNT.
            #
            # page.content() is the MAIN frame alone, and a bundle that holds
            # only that cannot be replayed: a Workday capture opened later held
            # the job-posting chrome and not one input, so the failure it was
            # taken for could only be diagnosed on the live site. Plenty of
            # ATSes (SuccessFactors, iCIMS, embedded Greenhouse) put the whole
            # form in an iframe, where the same bundle would be empty for a
            # different reason. Each frame is written beside the main HTML and
            # the count says which one actually held the form.
            frames_meta: list[dict[str, Any]] = []
            for index, frame in enumerate(app_frames(page)):
                entry: dict[str, Any] = {"index": index, "url": str(frame.url or "")[:400]}
                try:
                    entry["controls"] = int(frame.evaluate(
                        """() => document.querySelectorAll(
                             'input:not([type=hidden]),textarea,select,'
                             + '[role=combobox],[role=radio],[role=checkbox]'
                           ).length"""
                    ) or 0)
                except Exception as exc:  # noqa: BLE001
                    entry["controls_error"] = str(exc)[:160]
                if index and int(entry.get("controls") or 0) > 0:
                    path = prefix.with_suffix(f".frame{index}.html")
                    try:
                        path.write_text(frame.content(), encoding="utf-8", errors="replace")
                        entry["html"] = path.name
                    except Exception as exc:  # noqa: BLE001
                        entry["html_error"] = str(exc)[:160]
                frames_meta.append(entry)
            if frames_meta:
                metadata["frame_captures"] = frames_meta

        prefix.with_suffix(".json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return prefix.with_suffix(".json")
