"""New jobs straight from the companies' public job boards; LinkedIn is not involved.

LinkedIn gives ~120 job views a day before it restricts the account
(linkedin_budget); while the run waits for the next view it has nothing to do.
The database already knows ~620 public boards from earlier jobs. Their feeds
are read at most every few hours (one request each, no browser) and what fits
the applicant's roles, countries and language goes into the same link queue the
LinkedIn scanner fills (``LINK_QUEUED``). Measured 2026-12-02: 572 fitting open
jobs, 313 of them never seen.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterator

from .. import obs
from .board_lookup import board_rows, known_boards, normalize
from .job_filters import blocked_title_word, not_remote, remote_only
from .language_predict import THRESHOLD as LOCAL_LANGUAGE, load as load_language_odds

#: The applicant's line of work, named in the title. "Systems engineer" alone is
#: also a rocket's: it needs an IT word beside it (Anduril, Exploration Company).
_ROLE = re.compile(
    r"\b(?:systems? (?:administrator|admin)|sysadmin|network (?:administrator|engineer|technician|operations engineer|support)|"
    r"infrastructure (?:(?:support|operations) )?(?:engineer|administrator|specialist|technician|analyst)|"
    r"noc (?:engineer|technician|analyst|operator|specialist)|"
    r"network (?:and (?:systems?|infrastructure) )?(?:specialist|analyst)|"
    r"(?:desk ?side|desktop|end user|workplace) (?:\w+ )?(?:support|services?|computing|engineer|technician|specialist)|"
    r"(?:endpoint|modern workplace|digital workplace|virtuali[sz]ation) (?:engineer|administrator|specialist)|"
    r"it (?:support|administrator|engineer|technician|specialist|operations|systems?|service desk|helpdesk|infrastructure)|"
    r"(?:technical|desktop|application|cloud|end user|workplace) support (?:engineer|specialist|technician|analyst)|"
    r"(?:it )?service desk (?:engineer|analyst|agent|specialist|technician)|help ?desk|"
    r"cloud (?:engineer|administrator|operations engineer|infrastructure engineer|support engineer)|devops engineer|site reliability engineer|sre|"
    r"(?:linux|windows|vmware|microsoft 365|m365|azure) (?:systems? )?(?:administrator|engineer|specialist)|"
    r"data cent(?:er|re) (?:technician|engineer|operations (?:technician|engineer))|"
    r"(?:it|linux|windows|cloud|network|microsoft|virtuali[sz]ation) (?:and \w+ )?systems? engineer|"
    # Rows of these feeds the list above missed (2026-12-22).
    r"(?:cloud|devops|it|kubernetes) platforms? engineer|platform support engineer|infrastructure systems engineer|"
    r"it (?:services?|storage|platforms?) (?:engineer|technician|specialist)|it systemadministrator|"
    r"(?:first|second|1st|2nd) (?:line|level) (?:it )?(?:support|engineer|technician)\w*)\b")
_NOT_ROLE = re.compile(
    r"\b(?:svp|evp|avp|vp|vice president|chief|sales|presales|pre sales|account|marketing|recruit\w*|student|intern|internship|thesis|co op|working student|werkstudent|"
    r"professor|teacher|buyer|procurement|mechanical|electrical|avionics|clearance|cleared|"
    r"ausbildung|apprentic\w*|java|photovoltaic|pv|solar|automocion|federal|government|public sector|army|navy|defen[cs]e|"
    r"quadrilingue|trilingue|bilingue|veiersproochegen|submissions|test infrastructure|gtm|data infrastructure|"
    r"deutsch|(?:german|french|dutch|italian|spanish|swedish|danish|norwegian|finnish|polish|czech|japanese|korean|arabic|hebrew) "
    r"(?:speak\w*|language|required)|with (?:german|french|dutch|italian|spanish|swedish|danish|polish)|"
    r"ai infrastructure|ml infrastructure|machine learning|workplace experience|facilit\w+|"
    r"anwendungs\w+|missile|warfare|starshield|maritime|autonomy)\b")
_COUNTRIES = re.compile(
    r"\b(?:germany|deutschland|berlin|munich|munchen|hamburg|frankfurt|cologne|koln|stuttgart|dusseldorf|leipzig|"
    r"united kingdom|uk|gb|england|scotland|london|manchester|edinburgh|bristol|"
    r"netherlands|amsterdam|rotterdam|utrecht|eindhoven|the hague|ireland|dublin|cork|belgium|brussels|ghent|antwerp|"
    r"austria|vienna|wien|luxembourg|france|paris|lyon|spain|madrid|barcelona|valencia|malaga|portugal|lisbon|lisboa|porto|"
    r"italy|milan|milano|rome|poland|warsaw|krakow|wroclaw|gdansk|czechia|czech republic|prague|brno|"
    r"sweden|stockholm|gothenburg|malmo|denmark|copenhagen|aarhus|finland|helsinki|espoo|tampere|"
    r"romania|bucharest|cluj|hungary|budapest|estonia|tallinn|latvia|riga|lithuania|vilnius|kaunas|malta|cyprus|limassol|"
    r"norway|oslo|bergen|trondheim|stavanger|switzerland|schweiz|zurich|geneva|geneve|basel|lausanne|bern|zug|"
    r"slovakia|bratislava|kosice|slovenia|ljubljana|croatia|zagreb|iceland|reykjavik|"
    r"osterreich|zuid holland|noord holland|noord brabant|"
    r"british columbia|ontario|quebec|alberta|manitoba|saskatchewan|nova scotia|new brunswick|"
    r"canada|toronto|vancouver|montreal|ottawa|calgary|united states|usa|australia|sydney|melbourne|brisbane|perth|"
    r"dubai|abu dhabi|uae|united arab emirates|europe|emea)\b")


#: "Crewe, gb": a code counts only as the place's last part ("Bogota, ... de ...").
_CODE = re.compile(r",\s*(?:de|at|nl|be|lu|ie|gb|uk|fr|es|pt|it|pl|cz|se|dk|fi|ro|hu|ee|lv|lt|mt|cy|no|ch|sk|si|hr|ca|us|au|ae)\s*$", re.I)
_WORKDAY = re.compile(r"//([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)/(?:job|details)/")
_WORKDAY_SEARCHES = ("cloud engineer", "system administrator", "network engineer")
#: WORKDAY SAYS WHEN IT IS TOO MUCH. 8 sites at once got 32 of 60 requests
#: refused with 429 (2026-12-04): one request at a time, a slice of the sites
#: an hour, and the first 429 ends the slice.
_WORKDAY_PAUSE = 1.5


#: Where a 429 ended the slice; the next hour starts there, not 35 sites on.
_STOPPED_AT: list[tuple[str, str]] = []
#: ONE SITE'S REFUSAL IS NOT WORKDAY'S. cdw answers 429 to its very first
#: request; the slice stopped there and the next one started there again, so
#: none of the 453 sites was read for a day (2026-12-21). Measured the next
#: day: 3 of 6 sites refuse a single request, 3 answer at once. A refusing site
#: is left alone for a day; this many refusals in one slice end the slice.
_REFUSED: list[tuple[str, str]] = []
_MAX_REFUSALS = 4


class TooFast(Exception):
    """The site answered 429: stop asking for now."""


def workday_boards(urls: tuple[str, ...]) -> list[tuple[str, str]]:
    """("workday", "tenant|wd3|Site") of a job link on myworkdayjobs.com."""
    return [("workday", "|".join(m.groups())) for m in (_WORKDAY.search(str(u or "")) for u in urls) if m]


def workday_rows(slug: str) -> list[tuple[str, str, str]]:
    """A Workday career site's own job list (public, no login), by role."""
    tenant, pod, site = slug.split("|")
    base = f"https://{tenant}.{pod}.myworkdayjobs.com"
    rows: dict[str, tuple[str, str, str]] = {}
    for text in _WORKDAY_SEARCHES:
        request = urllib.request.Request(
            f"{base}/wday/cxs/{tenant}/{site}/jobs", method="POST",
            data=json.dumps({"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": text}).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Mozilla/5.0 (compatible; job-board-reader/1.0)"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                jobs = json.load(response).get("jobPostings") or []
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise TooFast(slug) from exc
            return list(rows.values())
        except Exception:  # noqa: BLE001 - closed or moved site: nothing to read
            return list(rows.values())
        for job in jobs:
            path = str(job.get("externalPath") or "")
            if not path.startswith("/job/"):
                continue
            place = str(job.get("locationsText") or "")
            if not place or re.match(r"\d+ locations?", place, re.I):
                place = path.split("/")[2].replace("-", " ") if path.count("/") >= 3 else ""
            rows[path] = (str(job.get("title") or ""), place, f"{base}/{site}{path}")
        time.sleep(_WORKDAY_PAUSE)
    return list(rows.values())


def job_id_of(link: str) -> str:
    return "board_" + hashlib.sha1(link.split("?")[0].rstrip("/").encode("utf-8")).hexdigest()[:16]


def fits(title: str, place: str, config: dict[str, Any]) -> bool:
    from .linkedin_scanner import card_language

    name = normalize(title)
    return bool(
        _ROLE.search(name) and not _NOT_ROLE.search(name) and not not_remote(title, place)
        # A remote job's place is often only "Remote".
        and (remote_only() or _COUNTRIES.search(normalize(place)) or _CODE.search(str(place or "")))
        and not blocked_title_word(title, config) and not card_language(title))


def _read(boards: list[tuple[str, str]]) -> Iterator[tuple[tuple[str, str], list[tuple[str, str, str]]]]:
    """Feeds together (each is another host); Workday sites one after the other."""
    feeds = [b for b in boards if b[0] != "workday"]
    if feeds:
        with ThreadPoolExecutor(max_workers=12, thread_name_prefix="boards") as pool:
            yield from zip(feeds, pool.map(lambda b: board_rows(*b), feeds))
    for board in boards:
        if board[0] != "workday":
            continue
        try:
            yield board, workday_rows(board[1])
        except TooFast:
            _REFUSED.append(board)
            if len(_REFUSED) < _MAX_REFUSALS:
                obs.event("board_source.workday_refused", site=board[1])
                time.sleep(3)
                continue
            print("[ŞİRKET-SAYFALARI] Workday yavaşlamamızı istedi; bu saatlik bırakıldı.")
            obs.event("board_source.workday_429", site=board[1])
            _STOPPED_AT.append(board)
            return


def new_jobs(db: Any, config: dict[str, Any], *, per_company: int = 2, pick: Callable[[list], list] | None = None,
             skipped_place: Callable[[str], bool] | None = None, beat: Callable[[], None] | None = None) -> list[dict[str, str]]:
    """Fitting open jobs the database has not met, at most ``per_company`` each (30 days).

    ``pick`` chooses which of the known boards are read this time."""
    names: dict[tuple[str, str], str] = {}
    met: set[tuple[str, str]] = set()
    links: set[str] = set()
    for company, title, url, final in db.conn.execute(
            "SELECT company, title, COALESCE(external_url,''), COALESCE(final_url,'') FROM external_jobs"):
        met.add((normalize(company), normalize(title)))
        links.update(u.split("?")[0].rstrip("/") for u in (url, final) if u)
        for board in (*known_boards((url, final)), *workday_boards((url, final))):
            # "job-boards.greenhouse.io" was stored as a company name once.
            if company and "." not in str(company).split()[0][-12:]:
                names.setdefault(board, str(company))
    # A board whose only rows carry a host as company ("jobs.ashbyhq.com") was
    # never read; its slug names it.
    for url, final in db.conn.execute(
            "SELECT COALESCE(external_url,''), COALESCE(final_url,'') FROM external_jobs WHERE company LIKE '%.%'"):
        for board in known_boards((url, final)):
            if board[0] != "oracle":
                names.setdefault(board, re.sub(r"[-_.]+", " ", board[1].split(".jobs.personio")[0]).strip().title())
    boards = [b for b in names if not _NOT_ROLE.search(normalize(names[b]))]
    boards = pick(boards) if pick is not None else [b for b in boards if b[0] != "workday"]
    odds = load_language_odds(db.conn)
    found: list[dict[str, str]] = []
    taken: dict[str, int] = {}
    for board, rows in _read(boards):
        if beat is not None:
            beat()
        company = names[board]
        for title, place, link in rows:
            key = (normalize(company), normalize(title))
            if key in met or link.split("?")[0].rstrip("/") in links or not fits(title, place, config):
                continue
            if skipped_place is not None and skipped_place(place):
                continue
            if odds.probability(company, title, place) >= LOCAL_LANGUAGE:
                continue
            if taken.setdefault(key[0], _recent(db, company)) >= per_company:
                break
            taken[key[0]] += 1
            met.add(key)
            found.append({"job_id": job_id_of(link), "company": company, "title": title, "location": place, "url": link})
    return found


def _recent(db: Any, company: str) -> int:
    """Applications to this company in the last 30 days, sent or waiting."""
    row = db.conn.execute(
        "SELECT COUNT(*) FROM external_jobs WHERE company=? COLLATE NOCASE AND "
        "status IN ('LOCAL_SUBMITTED','CAPTCHA_PENDING','LOCAL_UNCONFIRMED','LINK_QUEUED') "
        "AND updated_at >= strftime('%Y-%m-%dT%H:%M:%S', 'now', '-30 days')", (company,)).fetchone()
    return int(row[0] or 0)


class BoardFeed:
    """Refills the link queue: the feeds every ``hours``, a slice of Workday sites every hour."""

    def __init__(self, path: Path, *, hours: float = 8.0, per_company: int = 2, workday_slice: int = 35) -> None:
        # Remote runs keep their own clock: the ordinary run's last reading left the remote rows aside.
        if remote_only():
            path, per_company = path.with_name("company_boards_remote.json"), max(5, int(per_company))
        self.path, self.hours, self.per_company, self.slice = path, float(hours), int(per_company), int(workday_slice)
        try:
            self.state = dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            self.state = {}

    def _age(self, name: str) -> float:
        return (time.time() - float(self.state.get(name) or 0)) / 3600

    def due(self) -> bool:
        return self._age("feeds") >= self.hours or (self.slice > 0 and self._age("workday") >= 1)

    def _pick(self, boards: list[tuple[str, str]]) -> list[tuple[str, str]]:
        if self._age("feeds") >= self.hours:
            self.state["feeds"] = time.time()
            return [b for b in boards if b[0] != "workday"]
        day_ago = time.time() - 86400
        refused = {k for k, t in dict(self.state.get("refused") or {}).items() if float(t) > day_ago}
        sites = sorted(b for b in boards if b[0] == "workday" and b[1] not in refused)
        start = int(self.state.get("next") or 0) % max(1, len(sites))
        self.state["workday"] = time.time()
        self._sites = sites
        _STOPPED_AT.clear()
        _REFUSED.clear()
        self.state["next"] = start + self.slice if start + self.slice < len(sites) else 0
        return sites[start:start + self.slice]

    # -- in the background (the run does not wait) ---------------------------
    # A Workday slice reads 35 sites one after the other: minutes of silence.
    # Run in the foreground it held LinkedIn back and looked like a dead start;
    # the program was closed three times before it got past it (2026-12-08).
    _thread: threading.Thread | None = None
    _found: list[dict[str, str]] | None = None

    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, db_path: Path, config: dict[str, Any], *, skipped_place=None) -> None:
        """Read the boards on a thread with its own read-only connection."""
        def work() -> None:
            found: list[dict[str, str]] = []
            try:
                conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=30,
                                       check_same_thread=False)
                try:
                    reader = type("Reader", (), {"conn": conn})()
                    found = new_jobs(reader, config, per_company=self.per_company, pick=self._pick,
                                     skipped_place=skipped_place)
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001 - LinkedIn goes on without it
                obs.swallowed(exc, "board_source.background")
            self._found = found

        print("\n[ŞİRKET-SAYFALARI] şirket ilan sayfaları arka planda okunuyor; LinkedIn beklemeden devam ediyor.")
        self._found = None
        self._thread = threading.Thread(target=work, name="company-boards", daemon=True)
        self._thread.start()

    def collect(self, db: Any, router: Any) -> int | None:
        """Queue what the background read found; None while it is still reading."""
        if self._thread is None:
            # Nothing was started: not "still reading". Read as that, the feed
            # ran once per session and the waits stood empty all night
            # (2026-12-20: 2.1 h idle, queue 0-1).
            return 0
        if self._thread.is_alive():
            return None
        self._thread = None
        return self._store(db, router, self._found or [])

    def refill(self, db: Any, config: dict[str, Any], router: Any, *, skipped_place=None, beat=None) -> int:
        """The same in the foreground (tools)."""
        print("\n[ŞİRKET-SAYFALARI] şirketlerin herkese açık ilan listeleri okunuyor (LinkedIn'e dokunulmaz)...")
        jobs = new_jobs(db, config, per_company=self.per_company, pick=self._pick, skipped_place=skipped_place, beat=beat)
        return self._store(db, router, jobs)

    def _store(self, db: Any, router: Any, jobs: list[dict[str, str]]) -> int:
        from .models import ExternalJob

        sites = getattr(self, "_sites", [])
        if _STOPPED_AT and _STOPPED_AT[-1] in sites:
            self.state["next"] = sites.index(_STOPPED_AT.pop())
        if _REFUSED:
            day_ago = time.time() - 86400
            rested = {k: t for k, t in dict(self.state.get("refused") or {}).items() if float(t) > day_ago}
            rested.update({board[1]: time.time() for board in _REFUSED})
            self.state["refused"] = rested
            _REFUSED.clear()
        for item in jobs:
            decision = router.route(item["url"])
            job = ExternalJob(item["job_id"], item["url"], item["title"], item["company"], item["location"])
            job.external_url = job.final_url = item["url"]
            job.ats, job.route = decision.ats, "local_pending"
            db.upsert_job(job)
            db.set_resolution(item["job_id"], external_url=item["url"], final_url=item["url"], ats=decision.ats, route="local_pending")
            db.set_status(item["job_id"], "LINK_QUEUED", "company job board")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state), encoding="utf-8")
        except OSError as exc:
            obs.swallowed(exc, "board_source.state")
        obs.event("board_source.refilled", queued=len(jobs))
        print(f"[ŞİRKET-SAYFALARI] {len(jobs)} yeni ilan kuyruğa alındı.")
        return len(jobs)
