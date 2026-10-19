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
    if any(mark in host for mark in _PATH_TENANT_HOSTS):
        for segment in parts.path.split("/"):
            seg = segment.strip().casefold()
            if not seg or seg in _PATH_NOISE or len(seg) == 2 or (len(seg) == 5 and seg[2] == "-"):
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
        if "?" in key:
            self._tenant_of[host] = key
            return key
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

    def known(self, url: str) -> str:
        """The recorded status for this portal, or ""."""
        key = self._key(url)
        if not key:
            return ""
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT status FROM ats_accounts WHERE site_key=?", (key,)
                ).fetchone()
            return str(row[0]) if row else ""
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "AccountRegistry.known")
            return ""
