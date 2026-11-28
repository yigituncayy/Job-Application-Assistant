from __future__ import annotations

from urllib.parse import urlsplit

from playwright.sync_api import Page

from ..config import AppConfig
from ..database import Database
from ..debug_capture import DebugCapture
from ..models import JobContext
from ..probe.css_escape import ensure_css_escape
from ..profile import ProfileStore
from .base import ATSAdapter
from .generic import GenericAdapter
from .greenhouse import GreenhouseAdapter
from .lever import LeverAdapter
from .join import JoinAdapter
from .indeed import IndeedApplyAdapter
from .linkedin_handoff import LinkedInHandoffAdapter
from .oracle_cloud import OracleCloudAdapter
from .siemens import SiemensAdapter
from .smartrecruiters import SmartRecruitersAdapter
from .successfactors import SuccessFactorsAdapter
from .workday import WorkdayAdapter


def build_adapter(
    page: Page,
    job: JobContext,
    db: Database,
    profile: ProfileStore,
    config: AppConfig,
    debug: DebugCapture,
) -> ATSAdapter:
    # Before any probe runs on it: the engine escapes selectors with its own
    # helper, never the page's CSS global (PeopleHR overwrites it).
    ensure_css_escape(page)
    adapter_type = adapter_type_for(page.url)
    job.ats_name = adapter_type.name
    db.upsert_job(job)
    return adapter_type(page, job, db, profile, config, debug)


def adapter_type_for(url: str) -> type[ATSAdapter]:
    """The adapter that owns a page at ``url``, decided by its host."""
    host = urlsplit(url).netloc.casefold()
    path = urlsplit(url).path.casefold()

    adapter_type: type[ATSAdapter]
    if host.endswith("linkedin.com") or host.endswith("lnkd.in"):
        adapter_type = LinkedInHandoffAdapter
    elif host == "smartapply.indeed.com":
        adapter_type = IndeedApplyAdapter
    elif host == "join.com" or host.endswith(".join.com"):
        adapter_type = JoinAdapter
    elif host.endswith("jobs.siemens.com"):
        adapter_type = SiemensAdapter
    elif "oraclecloud.com" in host and "candidateexperience" in path:
        adapter_type = OracleCloudAdapter
    elif "greenhouse.io" in host or "greenhouse.com" in host:
        adapter_type = GreenhouseAdapter
    elif "lever.co" in host:
        adapter_type = LeverAdapter
    elif (
        "myworkdayjobs.com" in host
        # Workday tenants also serve from myworkdaysite.com; the outer
        # ats_router already knew that and this one did not, so those
        # applications took the generic path and none of the Workday
        # handling below ever ran for them.
        or "myworkdaysite.com" in host
        or "workday.com" in host
    ):
        adapter_type = WorkdayAdapter
    elif "smartrecruiters.com" in host:
        adapter_type = SmartRecruitersAdapter
    elif any(marker in host for marker in (
        "successfactors", "sapsf.", "jobs.sap.com",
    )):
        adapter_type = SuccessFactorsAdapter
    else:
        adapter_type = GenericAdapter
    return adapter_type
