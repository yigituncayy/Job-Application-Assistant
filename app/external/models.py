from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ExternalJob:
    linkedin_job_id: str
    linkedin_url: str
    title: str = ""
    company: str = ""
    location: str = ""
    external_url: str = ""
    final_url: str = ""
    ats: str = "unknown"
    route: str = "manual"


@dataclass(slots=True)
class RouteDecision:
    ats: str
    route: str
    reason: str
    supported_by_shortlist: bool = False


@dataclass(slots=True)
class ShortlistQueuedJob:
    shortlist_id: str = ""
    url: str = ""
    title: str = ""
    company: str = ""
    raw: object | None = None
