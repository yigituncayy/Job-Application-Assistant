from __future__ import annotations

import hashlib
from pathlib import Path

from .ats_router import detect_ats
from .database import ExternalDatabase
from .models import ExternalJob


def handoff_url_to_local(
    project_root: Path,
    *,
    url: str,
    title: str = "",
    company: str = "",
    location: str = "",
    source: str = "shortlist",
    reason: str = "",
) -> str:
    """Place a URL into the External/Local queue without needing LinkedIn.

    Shortlist's hosted scraper can fail on otherwise perfectly usable Workday,
    BambooHR or custom application pages.  Those URLs should not be stranded in
    a Shortlist-only failed state; the local Playwright engine can process them
    the next time External mode is running.
    """
    value = str(url or "").strip()
    if not value.startswith(("http://", "https://")):
        return ""
    digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:18]
    job_id = f"{source}:{digest}"
    ats = detect_ats(value)
    db = ExternalDatabase(project_root / "data" / "external_apply.db")
    try:
        job = ExternalJob(
            linkedin_job_id=job_id,
            linkedin_url="",
            title=title or "Shortlist fallback job",
            company=company,
            location=location,
            external_url=value,
            final_url=value,
            ats=ats,
            route="local_pending",
        )
        db.upsert_job(job, status="LOCAL_PENDING")
        db.set_resolution(
            job_id,
            external_url=value,
            final_url=value,
            ats=ats,
            route="local_pending",
        )
        db.set_status(job_id, "LOCAL_PENDING", reason or "Shortlist local handoff")
        db.log_event(
            "SHORTLIST_LOCAL_HANDOFF",
            reason or "Shortlist could not process this URL; queued for Local ATS.",
            linkedin_job_id=job_id,
            level="WARNING",
        )
        return job_id
    finally:
        db.close()
