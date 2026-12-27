"""Which employer portals already hold an account for the applicant.

The credential vault keys a password by HOST, and that is not the account's
owner on a multi-tenant ATS: career5.successfactors.eu serves Capgemini,
Deloitte and hundreds of others, each with its own candidate accounts. The
engine registered at Capgemini, met "Account Already Exists" on the next
Capgemini advert, filled the whole registration form again and only then
looked for the sign-in link. The site key here is the host plus the tenant
the URL names, and the record lives in the external DB (user, 2026-10-12:
"registerladığı siteleri dbde kaydetsin; hesap varsa sign in denesin").
No password is stored here; the vault still owns secrets.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ... import obs

#: Query parameters that name the tenant on a shared host.
_TENANT_PARAMS = ("company", "tenant", "companyid", "site", "cid")

#: Shared hosts that name the tenant in the PATH: UltiPro
#: (/MNP5000MNPL/JobBoard/...), Dayforce (/en-US/westerkirk/...), Workday's
#: myworkdaysite (/recruiting/magna/...). Each tenant has its own accounts;
#: keyed by host alone, MNP's account made Germain's portal "known".
_PATH_TENANT_HOSTS = ("ultipro.", "dayforcehcm.com", "myworkdaysite.com")
_PATH_NOISE = {"recruiting", "jobs", "careers", "career", "candidate", "en", "fr", "de"}


def site_key(url: str) -> str:
    parts = urlsplit(str(url or ""))
    host = (parts.hostname or "").casefold()
    if not host:
        return ""
    query = {k.casefold(): v for k, v in parse_qs(parts.query).items()}
    for name in _TENANT_PARAMS:
        values = query.get(name)
        if values and str(values[0]).strip():
            return f"{host}?{name}={str(values[0]).strip().casefold()}"
    # A SHARED SIGN-IN HOST NAMES NO EMPLOYER. UltiPro's signin-ca.ultipro.ca/u/
    # login served every tenant; keyed "?path=u", one employer's login made
    # every other UltiPro employer "known" -- MDA Space and Peoples Group were
    # sent to password resets for accounts that never existed (2026-11-19).
    # Its tenant is the one the run's careers page named (AccountRegistry._key).
    if host.startswith(("signin-", "signin.", "login.", "auth.")) and any(m in host for m in _PATH_TENANT_HOSTS):
        return ""
    if any(mark in host for mark in _PATH_TENANT_HOSTS):
        for segment in parts.path.split("/"):
            seg = segment.strip().casefold()
            if (not seg or seg in _PATH_NOISE or len(seg) <= 2 or (len(seg) == 5 and seg[2] == "-")
                    or seg in {"login", "signin", "reset-password", "request", "account", "u"}):
                continue
            return f"{host}?path={seg}"
    return host


class AccountRegistry:
    def __init__(self, db_path: str | Path) -> None:
        self.path = Path(db_path)
        #: host -> the tenant key last seen on it. SuccessFactors names the
        #: tenant on the careers page and drops it on the sign-in page
        #: (career?_s.crb=...): recorded there, E.S. Fox's account became
        #: "career17.sapsf.com login_ok" for every employer on that host.
        self._tenant_of: dict[str, str] = {}

    def _key(self, url: str) -> str:
        key = site_key(url)
        host = key.split("?", 1)[0]
        if "?path=" in key:
            # The tenant a careers page named, for the shared sign-in host it
            # sends the applicant to next (UltiPro: recruiting -> signin-ca).
            self._tenant_of["__path_tenant__"] = key
        if "?" in key:
            self._tenant_of[host] = key
            return key
        if not key:
            sign_in_host = (urlsplit(str(url or "")).hostname or "").casefold()
            if sign_in_host and any(m in sign_in_host for m in _PATH_TENANT_HOSTS):
                return self._tenant_of.get("__path_tenant__", "")
            return ""
        return self._tenant_of.get(host, key)

    def observe(self, url: str) -> None:
        """Remember the tenant a page names, for its tenant-less next page."""
        self._key(url)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ats_accounts ("
            " site_key TEXT PRIMARY KEY, host TEXT, email TEXT, status TEXT,"
            " created_at REAL, updated_at REAL)"
        )
        return conn

    def record(self, url: str, email: str, status: str) -> None:
        key = self._key(url)
        if not key:
            return
        now = time.time()
        try:
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO ats_accounts(site_key, host, email, status, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?) ON CONFLICT(site_key) DO UPDATE SET"
                    " email=excluded.email, status=excluded.status, updated_at=excluded.updated_at",
                    (key, key.split("?")[0], str(email or ""), str(status), now, now),
                )
            obs.event("account.registry_recorded", site=key[:120], status=status)
        except Exception as exc:  # noqa: BLE001 - bookkeeping never ends a run
            obs.swallowed(exc, "AccountRegistry.record")

    def _row(self, url: str) -> tuple[str, float]:
        key = self._key(url)
        if not key:
            return "", 0.0
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT status, updated_at FROM ats_accounts WHERE site_key=?", (key,)
                ).fetchone()
            return (str(row[0] or ""), float(row[1] or 0.0)) if row else ("", 0.0)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "AccountRegistry.known")
            return "", 0.0

    def known(self, url: str) -> str:
        """The recorded status for this portal when it HOLDS an account, or ""."""
        status, _ = self._row(url)
        return "" if status in NO_ACCOUNT_STATUSES or status == "reset_no_mail" else status

    def unseen(self, url: str) -> bool:
        """No record of any kind for this portal yet."""
        return not self._row(url)[0]

    def has_account(self, url: str) -> bool:
        """The site is KNOWN to hold an account (not merely a filled sign-up form)."""
        status, _ = self._row(url)
        return status in ACCOUNT_STATUSES

    def cannot_register(self, url: str) -> str:
        """Why this portal's account cannot be opened (recent record), or "".

        A tenant whose registration list has no Türkiye refused every advert
        the same way, each after a full form fill (SuccessFactors: Acuity,
        Ronal, 2236044P twice; 2026-11). Kept 30 days, then tried again: the
        engine may have learned the list by then.
        """
        status, updated = self._row(url)
        if status in NO_ACCOUNT_STATUSES and time.time() - updated < NO_ACCOUNT_DAYS * 86400:
            return status
        return ""

    def backfill_from_submissions(self, conn: sqlite3.Connection) -> int:
        """Sites applied to through an account before the registry knew them.

        Workday and SuccessFactors never take an application without a
        candidate account, so a submission there IS an account: 79 Workday
        tenants and 33 SuccessFactors tenants were missing (2026-11-18), each
        one a full registration form ending in "account already exists".
        """
        added = 0
        try:
            rows = conn.execute(
                "SELECT ats, coalesce(final_url, external_url) FROM external_jobs WHERE status='LOCAL_SUBMITTED'"
            ).fetchall()
            with self._conn() as reg:
                have = {str(r[0]) for r in reg.execute("SELECT site_key FROM ats_accounts")}
                now = time.time()
                for ats, url in rows:
                    url = str(url or "")
                    low = url.casefold()
                    key = site_key(url)
                    if not key or key in have:
                        continue
                    account_site = (
                        str(ats or "") == "workday" or "myworkdayjobs.com" in low or "myworkdaysite.com" in low
                        or (("successfactors." in low or "sapsf." in low) and "?company=" in key)
                        or "taleo.net" in low or ".icims.com" in low
                    )
                    if not account_site:
                        continue
                    reg.execute(
                        "INSERT OR IGNORE INTO ats_accounts(site_key, host, email, status, created_at, updated_at)"
                        " VALUES(?,?,?,?,?,?)", (key, key.split("?")[0], "", "applied", now, now))
                    have.add(key)
                    added += 1
            if added:
                obs.event("account.registry_backfilled", added=added)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "AccountRegistry.backfill")
        return added


#: Statuses that record a portal WITHOUT an account for the applicant.
NO_ACCOUNT_STATUSES = frozenset({"no_account_possible"})
NO_ACCOUNT_DAYS = 30
#: Statuses that mean an account EXISTS on the site.
ACCOUNT_STATUSES = frozenset({"created", "login_ok", "exists", "applied"})
