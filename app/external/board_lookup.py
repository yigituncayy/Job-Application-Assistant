"""The employer's own link for a LinkedIn card, found without LinkedIn.

A card names company, title and location but not the application link; opening
the job for it is what the account was restricted for (2026-11-29..12-02).
Several applicant systems publish a company's open jobs as a public feed meant
for job boards; a job found there needs no LinkedIn view. Measured 2026-12-02
on 40 recent jobs: 5 found.

THE WRONG COMPANY IS WORSE THAN NO LINK. The board name is guessed from the
company's, and two firms can share one ("Artea"); "Network Engineer" exists at
both. A row counts only when title AND place agree; a feed without a place is
trusted only for a board this company has already been applied to on.
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable
from xml.etree import ElementTree

from .. import obs

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; job-board-reader/1.0)", "Accept": "application/json, text/xml, */*"}
_LEGAL = re.compile(
    r"\b(?:gmbh|ag|inc|ltd|limited|llc|plc|bv|b v|nv|n v|sa|s a|se|ab|publ|as|a s|oy|oyj|co|kg|corp|corporation|spa|s p a|srl|the)\b")
#: A board this company's earlier jobs were on: (system, slug) from the link.
_KNOWN = (
    ("greenhouse", r"greenhouse\.io/(?:embed/job_app\?(?:[^#]*&)?for=)?([\w-]+)"),
    ("lever", r"jobs\.lever\.co/([\w.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([^/?#]+)"),
    ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)"),
    ("recruitee", r"//([\w-]+)\.recruitee\.com"),
    ("workable", r"apply\.workable\.com/([\w-]+)"),
    ("teamtailor", r"//([\w-]+)\.teamtailor\.com"),
    ("personio", r"//([\w-]+\.jobs\.personio\.(?:de|com))"),
)
#: Read when a job link names them, never guessed from a company name. BambooHR
#: and JazzHR publish lists too, but 85 and 30 of their jobs wait at a CAPTCHA
#: (2026-12-22); these four are sent.
_KNOWN_ONLY = (
    ("oracle", r"//([\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)"),
    ("breezy", r"//([\w-]+)\.breezy\.hr"),
    ("pinpoint", r"//([\w-]+)\.pinpointhq\.com"),
    ("rippling", r"ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)/jobs"),
)
_ORACLE_SEARCHES = ("infrastructure engineer", "system administrator", "network engineer", "cloud engineer")
_NOT_SLUGS = {"embed", "boards", "jobs", "job", "api", "www", "j"}


def normalize(text: Any) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()
    text = re.sub(r"\((?:[^)]*[mwfdx]\s*/[^)]*|all genders?|gn|verified job)\)", " ", text)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def same_title(a: str, b: str) -> bool:
    x, y = set(normalize(a).split()), set(normalize(b).split())
    return bool(x and y) and len(x & y) / len(x | y) >= 0.8


def same_place(card: str, posted: str) -> bool:
    """The card's city (its first part) is named by the posting's place."""
    city = normalize(re.sub(r"\([^)]*\)", " ", str(card or "")).split(",")[0])
    return len(city) >= 3 and f" {city} " in f" {normalize(posted)} "


def company_slugs(company: str) -> list[str]:
    full = normalize(company)
    out: list[str] = []
    for words in (_LEGAL.sub(" ", full).split(), full.split()):
        if words:
            out += ["".join(words), "-".join(words)]
    return [s for s in dict.fromkeys(out) if len(s) >= 3][:3]


def known_boards(urls: Iterable[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for url in urls:
        for system, rx in (*_KNOWN, *_KNOWN_ONLY):
            match = re.search(rx, str(url or ""), re.I)
            if match and match.group(1).casefold() not in _NOT_SLUGS:
                found.append((system, "|".join(match.groups())))
    return list(dict.fromkeys(found))[:4]


def _get(url: str) -> str:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_HEADERS), timeout=8) as response:
            return response.read(8_000_000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - "no such board" is the usual answer
        return ""


def _json(url: str) -> Any:
    try:
        return json.loads(_get(url) or "null")
    except ValueError:
        return None


def _text(node: Any, *names: str) -> str:
    """Joined text of the named descendants, whatever their XML namespace."""
    return ", ".join(
        (el.text or "").strip() for el in node.iter()
        if str(el.tag).rsplit("}", 1)[-1] in names and (el.text or "").strip())


def board_rows(system: str, slug: str) -> list[tuple[str, str, str]]:
    """(title, place, link) of every open job on one public board."""
    rows: list[tuple[str, str, str]] = []
    if system == "greenhouse":
        data = _json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        for job in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
            rows.append((job.get("title"), (job.get("location") or {}).get("name"), job.get("absolute_url")))
    elif system == "lever":
        data = _json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        for job in data if isinstance(data, list) else []:
            place = job.get("categories") or {}
            rows.append((job.get("text"), ", ".join([str(place.get("location") or ""), *(place.get("allLocations") or [])]),
                         job.get("hostedUrl")))
    elif system == "ashby":
        data = _json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        for job in data.get("jobs", []) if isinstance(data, dict) else []:
            extra = [str(x.get("location") or "") for x in job.get("secondaryLocations") or []]
            rows.append((job.get("title"), ", ".join([str(job.get("location") or ""), *extra]), job.get("jobUrl")))
    elif system == "smartrecruiters":
        data = _json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100")
        for job in data.get("content", []) if isinstance(data, dict) else []:
            place = job.get("location") or {}
            rows.append((job.get("name"), f"{place.get('city') or ''}, {place.get('country') or ''}",
                         f"https://jobs.smartrecruiters.com/{slug}/{job.get('id')}"))
    elif system == "recruitee":
        data = _json(f"https://{slug}.recruitee.com/api/offers/")
        for job in data.get("offers", []) if isinstance(data, dict) else []:
            rows.append((job.get("title"), f"{job.get('city') or ''}, {job.get('location') or ''}", job.get("careers_url")))
    elif system == "workable":
        data = _json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
        for job in data.get("jobs", []) if isinstance(data, dict) else []:
            rows.append((job.get("title"), f"{job.get('city') or ''}, {job.get('country') or ''}", job.get("url")))
    elif system == "breezy":
        data = _json(f"https://{slug}.breezy.hr/json")
        for job in data if isinstance(data, list) else []:
            place = job.get("location") or {}
            rows.append((job.get("name"), ", ".join(str(x) for x in (
                place.get("city"), (place.get("country") or {}).get("name")) if x), job.get("url")))
    elif system == "pinpoint":
        data = _json(f"https://{slug}.pinpointhq.com/postings.json")
        for job in data.get("data", []) if isinstance(data, dict) else []:
            place = job.get("location") or {}
            rows.append((job.get("title"), ", ".join(str(place.get(k)) for k in ("city", "province", "name") if place.get(k)),
                         job.get("url")))
    elif system == "rippling":
        data = _json(f"https://ats.rippling.com/api/v2/board/{slug}/jobs?page=0&pageSize=100")
        for job in data.get("items", []) if isinstance(data, dict) else []:
            rows.append((job.get("name"), "; ".join(", ".join(str(x) for x in (p.get("city"), p.get("country")) if x)
                                                     for p in job.get("locations") or []), job.get("url")))
    elif system == "oracle":
        host, site = slug.split("|")
        seen: dict[str, tuple[str, str, str]] = {}
        for text in _ORACLE_SEARCHES:
            data = _json(f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                         f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=25,"
                         f"keyword=%22{text.replace(' ', '%20')}%22,sortBy=POSTING_DATES_DESC")
            if not isinstance(data, dict):
                break
            for job in ((data.get("items") or [{}])[0].get("requisitionList") or []):
                places = [job.get("PrimaryLocation"), *(x.get("Name") for x in job.get("secondaryLocations") or [])]
                seen[str(job.get("Id"))] = (job.get("Title"), "; ".join(str(p) for p in places if p),
                                            f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{job.get('Id')}")
        rows += seen.values()
    elif system in {"teamtailor", "personio"}:
        if system == "personio":
            host = slug if "." in slug else f"{slug}.jobs.personio.de"
            source, item = f"https://{host}/xml", "position"
        else:
            source, item = f"https://{slug}.teamtailor.com/jobs.rss", "item"
        text = _get(source)
        try:
            root = ElementTree.fromstring(text) if text and "<!ENTITY" not in text else None
        except ElementTree.ParseError:
            root = None
        for node in root.iter(item) if root is not None else []:
            if system == "personio":
                number = str(node.findtext("id") or "").strip()
                rows.append((node.findtext("name"), _text(node, "office"), f"https://{host}/job/{number}" if number else ""))
            else:
                rows.append((node.findtext("title"), _text(node, "city", "country"), node.findtext("link")))
    return [(str(t).strip(), str(p or "").strip(), str(u).strip()) for t, p, u in rows
            if t and str(u or "").strip().startswith("https://")]


#: The id as a parameter, or closing the path ("/cloud-engineer-6001473003/").
_BOARD_ID = re.compile(r"[?&](gh|ashby)_jid=([\w-]+)|[/-](\d{7,13})(?:/apply)?/?(?:[?#]|$)", re.I)


def names_board_job(url: str) -> bool:
    return bool(_BOARD_ID.search(str(url or ""))) and not re.search(
        r"//[^/]*(?:greenhouse\.io|ashbyhq\.com|smartrecruiters\.com|linkedin\.com|indeed\.com)/", str(url), re.I)


def posting_address(url: str) -> str:
    """The posting's own page when the link given drops it on the way, else "".

    Cornerstone's old ``/ats/careersite/search.aspx/requisition/<n>?site=<s>``
    redirects to the careers home without the number: an open job was looked
    for in the site's search and left (2026-12-26).
    """
    from urllib.parse import parse_qs, urlsplit

    parts = urlsplit(str(url or ""))
    found = re.search(r"(?i)/ats/careersite/search\.aspx/requisition/(\d+)", parts.path)
    query = {k.casefold(): v[0] for k, v in parse_qs(parts.query).items()}
    if not found or not (parts.hostname or "").endswith(".csod.com") or not query.get("site", "").isdigit():
        return ""
    tenant = query.get("c") or parts.hostname.split(".")[0]
    return f"https://{parts.hostname}/ux/ats/careersite/{query['site']}/home/requisition/{found.group(1)}?c={tenant}&source=LinkedIn"


def direct_form(url: str, company: str, title: str, handles: Iterable[str] = ()) -> str:
    """The board's own form for an employer page that names the job by id.

    ``?gh_jid=`` / ``?ashby_jid=`` pages embed a Greenhouse or Ashby form; when
    the wrapper does not draw it the job was lost (28 of 173, 2026-12-22). The
    id must exist on a board named after the company or its host, title included.
    """
    if not names_board_job(url):
        return ""
    match = _BOARD_ID.search(str(url))
    system, job_id = (match.group(1) or "gh").casefold(), match.group(2) or match.group(3)
    host = re.sub(r"^https?://", "", str(url)).split("/")[0].split(":")[0].split(".")
    slugs = list(dict.fromkeys([*company_slugs(company), *([host[-2].casefold()] if len(host) >= 2 else []),
                                *[name for h in list(handles)[:4] if re.fullmatch(r"[\w-]{3,40}", str(h))
                                  for name in (str(h).casefold(), str(h).casefold().replace("-", ""))]]))
    for slug in slugs:
        if system == "gh":
            job = _json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}")
            if isinstance(job, dict) and same_title(str(job.get("title") or ""), title):
                return f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={job_id}"
        else:
            for name, _place, link in board_rows("ashby", slug):
                if job_id.casefold() in link.casefold() and same_title(name, title):
                    return link.split("?")[0].rstrip("/") + "/application"
    return ""


def find_link(company: str, title: str, location: str, earlier_urls: Iterable[str] = ()) -> str:
    """The employer's link for this card, or "" when no public board proves it."""
    known = known_boards(earlier_urls)
    guesses = [(system, slug) for slug in company_slugs(company) for system, _ in _KNOWN]
    for boards, trusted in ((known, True), ([g for g in guesses if g not in known], False)):
        if not boards:
            continue
        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="board") as pool:
            for rows in pool.map(lambda b: board_rows(*b), boards):
                hits = [row for row in rows if same_title(row[0], title)]
                placed = [row for row in hits if same_place(location, row[1])]
                if placed:
                    return placed[0][2]
                if trusted and len(hits) == 1 and not hits[0][1]:
                    return hits[0][2]
    return ""


def find_links(cards: list[dict[str, Any]], earlier: dict[str, list[str]], beat: Any = None) -> dict[str, str]:
    """{job_id: link} for the cards a public board proves."""
    found: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="lookup") as pool:
        futures = {
            str(card["job_id"]): pool.submit(
                find_link, str(card.get("company") or ""), str(card.get("title") or ""),
                str(card.get("location") or ""), earlier.get(str(card["job_id"]), ()))
            for card in cards
        }
        for job_id, future in futures.items():
            try:
                link = future.result(timeout=90)
            except Exception as exc:  # noqa: BLE001 - the card is opened instead
                obs.swallowed(exc, "board_lookup.find")
                link = ""
            if link:
                found[job_id] = link
            if beat is not None:
                beat()
    return found
