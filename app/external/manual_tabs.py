from __future__ import annotations

from app import applicant

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from .. import obs


TAB_LINKEDIN_JOB = "linkedin_job"
TAB_ATS_APPLICATION = "ats_application"
TAB_CAREER_JOB = "career_job"
TAB_IGNORE = "ignore"
TAB_UNKNOWN = "unknown"


_NON_APPLICATION_HOST_MARKERS = (
    "google.", "bing.com", "duckduckgo.com", "chatgpt.com", "openai.com",
    "youtube.com", "mail.google.com", "outlook.", "facebook.com",
    "instagram.com", "reddit.com", "github.com", "stackoverflow.com",
    "discord.com", "web.whatsapp.com", "drive.google.com", "docs.google.com",
    "spotify.com",
)

_KNOWN_ATS_HOST_MARKERS = (
    "myworkdayjobs.com", "workday.com", "greenhouse.io", "lever.co",
    "smartrecruiters.com", "workable.com", "teamtailor.com", "recruitee.com",
    "erecruiter.pl", "successfactors.", "taleo.net", "oraclecloud.com",
    # SuccessFactors serves its applicant portal from career<N>.sapsf.com,
    # which contains the word "successfactors" nowhere. A live TELUS
    # application on career17.sapsf.com was therefore classified
    # "no-positive-application-evidence" and refused before any adapter
    # could look at it -- the same gap myworkdaysite.com left for Workday.
    "sapsf.com", "sapsf.eu", "sapsf.cn",
    "bamboohr.com", "personio.", "ashbyhq.com", "join.com", "breezy.hr",
    "jobvite.com", "icims.com", "applytojob.com", "jobs2web.com",
    "career5.net", "kariyer.net", "yenibiris.com",
)

_APPLICATION_PATH_RX = re.compile(
    r"/(?:jobs?|careers?|career|vacanc(?:y|ies)|positions?|apply|application|"
    r"ilan|is-ilani|iş-ilanı)(?:/|$)", re.I,
)

_APPLY_TEXT_RX = re.compile(
    r"\bapply\b|application|submit application|başvur|başvuru|"
    r"bewerb|candidature|solicitud|sollicit", re.I,
)

_JOB_TEXT_RX = re.compile(
    r"\bjob\b|position|vacancy|career|role|ilan|pozisyon|iş ilanı|"
    r"employment|department", re.I,
)

_RESUME_TEXT_RX = re.compile(
    r"resume|curriculum vitae|\bcv\b|özgeçmiş|ozgecmis", re.I,
)

_TRACKING_QUERY_KEYS = {
    "trk", "trackingid", "trackingcode", "ref", "refid", "source", "src",
    "li_fat_id", "lipi", "midtoken", "ebp", "recommendedflavor",
    "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
}

#: ``ManualTabTarget.region`` of a tab whose job is in the applicant's country.
HOME_REGION = "HOME"


def _names_home(text: str) -> bool:
    """The applicant's country, one of its cities or their own city is written."""
    from app.country_pay import COUNTRY_ALIASES

    home = applicant.home()
    words = {applicant.fold(w) for w in (*COUNTRY_ALIASES.get(home.key, ()), applicant.city()) if w}
    folded = applicant.fold(text)
    return home.named_in(folded) or any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", folded) for w in words)


@dataclass(slots=True)
class ManualTabTarget:
    page: Any
    kind: str
    reason: str
    url: str
    canonical_url: str
    title: str
    region: str
    body_preview: str = ""

    @property
    def processable(self) -> bool:
        return self.kind in {TAB_LINKEDIN_JOB, TAB_ATS_APPLICATION, TAB_CAREER_JOB}


def canonical_job_url(url: str) -> str:
    """Remove tracking noise without deleting identifiers such as jobId/currentJobId."""
    raw = str(url or "").strip()
    if not raw:
        return raw
    try:
        parts = urlsplit(raw)
        query = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            low = key.casefold()
            if low.startswith("utm_") or low in _TRACKING_QUERY_KEYS:
                continue
            query.append((key, value))
        # Fragments are usually tracking/UI state and should not create a new job id.
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), ""))
    except Exception:
        return raw


def linkedin_job_id(url: str) -> str:
    raw = str(url or "")
    try:
        parts = urlsplit(raw)
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key.casefold() in {"currentjobid", "jobid"} and str(value).strip():
                return str(value).strip()
        match = re.search(r"/jobs/view/(\d+)", parts.path, re.I)
        if match:
            return match.group(1)
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "linkedin_job_id")
    return ""


def detect_region(url: str, title: str = "", body: str = "") -> str:
    """Return HOME only on positive evidence; otherwise leave region UNKNOWN.

    The country's own domain (".tr", ".de") is not sufficient by itself: the
    page must also be written in that country's language.
    """
    text = " ".join((str(title or ""), str(body or "")))
    if _names_home(text):
        return HOME_REGION
    try:
        host = (urlsplit(str(url or "")).hostname or "").casefold()
    except Exception:
        host = ""
    home = applicant.home()
    if home and host.endswith("." + home.iso2.lower()):
        from .language_gate import text_language

        if home.iso2 == "TR" and re.search(r"başvur|özgeçmiş|kvkk|iş ilanı|maaş beklent", text, re.I):
            return HOME_REGION
        if text_language(text)[0] == applicant.language_code(home.language) != "":
            return HOME_REGION
    return "UNKNOWN"


def classify_snapshot(
    *,
    url: str,
    title: str = "",
    body: str = "",
    form_count: int = 0,
    field_count: int = 0,
    file_input_count: int = 0,
) -> tuple[str, str]:
    raw_url = str(url or "")
    if not raw_url.startswith(("http://", "https://")):
        return TAB_IGNORE, "non-http"

    parts = urlsplit(raw_url)
    host = (parts.hostname or "").casefold()
    path = parts.path or "/"
    joined = " ".join((str(title or ""), str(body or "")))

    if "linkedin.com" in host:
        if "/jobs/" in path.casefold() and (
            linkedin_job_id(raw_url)
            or "/jobs/view/" in path.casefold()
            or ("/jobs/search" in path.casefold() and _APPLY_TEXT_RX.search(joined))
        ):
            return TAB_LINKEDIN_JOB, "linkedin-job"
        return TAB_IGNORE, "linkedin-non-job"

    if any(marker in host for marker in _NON_APPLICATION_HOST_MARKERS):
        return TAB_IGNORE, "known-non-application-host"

    if any(marker in host for marker in _KNOWN_ATS_HOST_MARKERS):
        return TAB_ATS_APPLICATION, "known-ats-host"

    # A live application form is stronger evidence than URL naming.
    if int(form_count or 0) > 0 and int(field_count or 0) >= 3:
        if int(file_input_count or 0) > 0 or _RESUME_TEXT_RX.search(joined):
            return TAB_ATS_APPLICATION, "application-form-resume"
        if _APPLY_TEXT_RX.search(joined):
            return TAB_ATS_APPLICATION, "application-form-apply"

    # Company career/job pages are allowed into the generic engine only when
    # BOTH URL structure and page language look job-related. This prevents a
    # random company homepage/contact form from being treated as an application.
    if _APPLICATION_PATH_RX.search(path) and _JOB_TEXT_RX.search(joined):
        if _APPLY_TEXT_RX.search(joined) or _RESUME_TEXT_RX.search(joined):
            return TAB_CAREER_JOB, "career-page-positive-evidence"
    # A TAB THE OPERATOR OPENED ON A CAREERS/APPLY ADDRESS IS A JOB. Proxify's
    # /apply (a script-drawn page) and SearchAPI's careers?ashby_jid=... were
    # refused as "no positive evidence" (2026-11-16); the address says it.
    if re.search(r"[?&](?:ashby_jid|gh_jid|lever-source|jobid|job_id|jid|jobreqid)=", raw_url, re.I)             or re.search(r"/(?:apply|application|applyjob|jobs?/\d+|careers?/[^/]+)(?:/|$|\?)", path, re.I):
        return TAB_CAREER_JOB, "career-address-opened-by-operator"

    return TAB_UNKNOWN, "no-positive-application-evidence"


def inspect_open_tab(page: Any) -> ManualTabTarget:
    try:
        url = str(page.url or "")
    except Exception:
        url = ""
    try:
        title = str(page.title() or "")[:220]
    except Exception:
        title = ""

    body = ""
    form_count = field_count = file_input_count = 0
    if url.startswith(("http://", "https://")):
        try:
            snap = page.evaluate(
                r"""
                () => {
                    const body = String(document.body?.innerText || '').replace(/\s+/g, ' ').trim();
                    const fields = [...document.querySelectorAll('input,select,textarea,[contenteditable="true"]')]
                        .filter(el => {
                            const s = getComputedStyle(el);
                            const r = el.getBoundingClientRect();
                            return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 2 && r.height > 2;
                        });
                    return {
                        body: body.slice(0, 14000),
                        forms: document.querySelectorAll('form').length,
                        fields: fields.length,
                        files: document.querySelectorAll('input[type="file"]').length,
                    };
                }
                """
            ) or {}
            body = str(snap.get("body") or "")
            form_count = int(snap.get("forms") or 0)
            field_count = int(snap.get("fields") or 0)
            file_input_count = int(snap.get("files") or 0)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "inspect_open_tab")

    kind, reason = classify_snapshot(
        url=url,
        title=title,
        body=body,
        form_count=form_count,
        field_count=field_count,
        file_input_count=file_input_count,
    )
    return ManualTabTarget(
        page=page,
        kind=kind,
        reason=reason,
        url=url,
        canonical_url=canonical_job_url(url),
        title=title,
        region=detect_region(url, title, body),
        body_preview=body[:4000],
    )
