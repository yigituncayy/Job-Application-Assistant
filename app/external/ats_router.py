from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

from .models import RouteDecision


SHORTLIST_DEFAULT = {"ashby", "lever", "smartrecruiters", "workable"}


def unwrap_redirect_url(url: str, max_depth: int = 4) -> str:
    """Unwrap common redirect query parameters without making a network request."""
    current = str(url or "").strip()
    for _ in range(max_depth):
        try:
            parts = urlsplit(current)
        except ValueError:
            return current
        query = parse_qs(parts.query)
        candidate = ""
        for key in ("url", "dest", "destination", "redirect", "redirectUrl", "redirect_uri", "target"):
            values = query.get(key) or query.get(key.casefold())
            if values:
                candidate = str(values[0])
                break
        if not candidate:
            break
        candidate = unquote(candidate).strip()
        if not candidate.startswith(("http://", "https://")) or candidate == current:
            break
        current = candidate
    return current


def normalize_url(url: str) -> str:
    value = unwrap_redirect_url(url)
    if not value:
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    scheme = parts.scheme or "https"
    host = parts.netloc.casefold()
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    # Keep query parameters: some ATS links require them.
    return urlunsplit((scheme, host, path, parts.query, ""))


def detect_ats(url: str) -> str:
    value = normalize_url(url)
    try:
        parts = urlsplit(value)
    except ValueError:
        return "unknown"
    host = parts.hostname.casefold() if parts.hostname else ""
    path = (parts.path or "").casefold()

    if host.endswith("ashbyhq.com"):
        return "ashby"
    if host.endswith("lever.co") or host.endswith("lever.com"):
        return "lever"
    if host.endswith("smartrecruiters.com"):
        return "smartrecruiters"
    if host.endswith("workable.com"):
        return "workable"
    if host.endswith("greenhouse.io") or "greenhouse" in host:
        return "greenhouse"
    if "myworkdayjobs.com" in host or "myworkdaysite.com" in host or "workday" in host:
        return "workday"
    if (
        "successfactors" in host
        # career<N>.sapsf.com is the applicant-facing domain.
        or "sapsf." in host
        or host.endswith("jobs2web.com")
    ):
        return "successfactors"
    if host.endswith("teamtailor.com"):
        return "teamtailor"
    if host.endswith("recruitee.com"):
        return "recruitee"
    if "personio" in host:
        return "personio"
    if "icims.com" in host:
        return "icims"
    if "taleo.net" in host or "oraclecloud.com" in host:
        return "oracle"
    if "eightfold.ai" in host:
        return "eightfold"
    if "bamboohr.com" in host:
        return "bamboohr"
    if "rippling.com" in host:
        return "rippling"
    if host == "join.com" or host.endswith(".join.com"):
        return "join"
    if host.endswith("linkedin.com") or host.endswith("lnkd.in"):
        return "linkedin_redirect"
    if host:
        return "custom"
    return "unknown"


class ATSRouter:
    def __init__(self, config: dict) -> None:
        # External mode now routes every ATS through the same local browser/AI
        # engine.  Hosted Shortlist routing is intentionally disabled because
        # partial ATS coverage was causing jobs to be skipped instead of applied.
        self.shortlist_enabled = False
        self.shortlist_supported: set[str] = set()

    def route(self, url: str) -> RouteDecision:
        ats = detect_ats(url)
        # Fail-safe: Shortlist stays off until it is deliberately re-enabled by
        # setting BOTH shortlist_enabled and shortlist_supported. A stale
        # supported-set alone can no longer divert a job away from Local ATS.
        if self.shortlist_enabled and ats in self.shortlist_supported:
            return RouteDecision(
                ats=ats,
                route="shortlist",
                reason=f"{ats} Shortlist otomatik rotasında",
                supported_by_shortlist=True,
            )
        return RouteDecision(
            ats=ats,
            route="local_pending",
            reason=f"{ats} -> unified local ATS/AI engine",
            supported_by_shortlist=False,
        )
