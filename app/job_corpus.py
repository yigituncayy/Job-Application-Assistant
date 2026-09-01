"""Keep the text of every advert applied to, so it can be analysed later.

The application databases record that a job existed and that it was applied
to, but never what it asked for.  That text is the raw material for the skills
gap report, so it is captured once, while the detail pane is already open, and
stored verbatim.  Capture must never be able to break an application: every
entry point here swallows its own errors.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_DB = _ROOT / "data" / "linkedin_apply.db"

#: Refresh the report after this many newly captured adverts.
REFRESH_EVERY = 5

#: LinkedIn has moved the description container several times; try each.
DESCRIPTION_SELECTORS = (
    "#job-details",
    ".jobs-description__content",
    ".jobs-box__html-content",
    "article.jobs-description__container",
    ".jobs-description-content__text",
)


def _connect() -> sqlite3.Connection | None:
    try:
        connection = sqlite3.connect(_DB, timeout=10.0)
    except Exception:  # noqa: BLE001
        return None
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS job_descriptions (
                job_id TEXT PRIMARY KEY,
                title TEXT,
                company TEXT,
                location TEXT,
                country TEXT,
                description TEXT,
                captured_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.commit()
        return connection
    except Exception:  # noqa: BLE001
        connection.close()
        return None


def already_captured(job_id: str) -> bool:
    connection = _connect()
    if connection is None:
        return False
    try:
        row = connection.execute(
            "SELECT 1 FROM job_descriptions WHERE job_id=?", (str(job_id),)
        ).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001
        return False
    finally:
        connection.close()


def _meta_from_jobs(connection: sqlite3.Connection, job_id: str) -> tuple[str, ...]:
    """Title, company, location and country as the queue already recorded them.

    The detail pane the capture reads does not carry any of it, and callers
    have no reason to pass it, so an advert stored without metadata would be
    invisible to the country and job-family breakdowns.  ``jobs`` has it.
    """
    try:
        row = connection.execute(
            "SELECT COALESCE(title,''), COALESCE(company,''), COALESCE(location,''),"
            " COALESCE(detected_country,'') FROM jobs WHERE job_id=?",
            (str(job_id),),
        ).fetchone()
    except Exception:  # noqa: BLE001 - an older database may lack a column
        return ("", "", "", "")
    return tuple(str(value or "") for value in row) if row else ("", "", "", "")


def save(
    job_id: str,
    *,
    description: str,
    title: str = "",
    company: str = "",
    location: str = "",
    country: str = "",
) -> int:
    """Store one advert. Returns the new total, or 0 when nothing was stored."""
    body = re.sub(r"[ \t]+", " ", str(description or "")).strip()
    # A pane that has not finished rendering yields a line or two of chrome;
    # storing that would only pollute the corpus.
    if not str(job_id).strip() or len(body) < 200:
        return 0
    connection = _connect()
    if connection is None:
        return 0
    try:
        known = _meta_from_jobs(connection, job_id)
        title = title or known[0]
        company = company or known[1]
        location = location or known[2]
        country = country or known[3]
        connection.execute(
            """
            INSERT INTO job_descriptions
                (job_id, title, company, location, country, description)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                description=excluded.description,
                title=COALESCE(NULLIF(excluded.title,''), job_descriptions.title),
                company=COALESCE(NULLIF(excluded.company,''), job_descriptions.company),
                location=COALESCE(NULLIF(excluded.location,''), job_descriptions.location),
                country=COALESCE(NULLIF(excluded.country,''), job_descriptions.country)
            """,
            (str(job_id), str(title), str(company), str(location), str(country), body[:20000]),
        )
        connection.commit()
        return int(
            connection.execute("SELECT COUNT(*) FROM job_descriptions").fetchone()[0]
        )
    except Exception:  # noqa: BLE001
        return 0
    finally:
        connection.close()


def total_captured() -> int:
    connection = _connect()
    if connection is None:
        return 0
    try:
        return int(
            connection.execute("SELECT COUNT(*) FROM job_descriptions").fetchone()[0]
        )
    except Exception:  # noqa: BLE001
        return 0
    finally:
        connection.close()


def capture_from_page(page, job_id: str, **meta: str) -> int:
    """Read the open detail pane and store it. Never raises."""
    try:
        if already_captured(job_id):
            return 0
        for selector in DESCRIPTION_SELECTORS:
            try:
                node = page.locator(selector).first
                if not node.count():
                    continue
                text = node.inner_text(timeout=2500)
            except Exception:  # noqa: BLE001 - try the next container
                continue
            if text and len(text.strip()) >= 200:
                return save(job_id, description=text, **meta)
    except Exception:  # noqa: BLE001 - capture is never worth failing an apply
        return 0
    return 0


def refresh_interval(total: int) -> int:
    """How many adverts to wait between rebuilds.

    The report re-reads and re-parses the whole corpus every time it is built,
    so the interval widens as the corpus does: frequent enough to feel live
    while there is little to see, rare enough not to interrupt a long run.
    """
    if total < 50:
        return REFRESH_EVERY
    return 25 if total < 300 else 100


def maybe_refresh(total: int) -> Path | None:
    """Rebuild the report every ``refresh_interval`` adverts."""
    if total <= 0 or total % refresh_interval(total):
        return None
    try:
        from app.tech_report import build_report

        # Mid-run: the apply engine holds this database, so do not write to it.
        return build_report(repair=False)
    except Exception:  # noqa: BLE001
        return None


def backfill_metadata() -> int:
    """Fill in the metadata of adverts stored before it was being recorded.

    Returns the number of rows repaired.  Cheap enough to run before every
    report; a single UPDATE ... FROM does the whole table.
    """
    connection = _connect()
    if connection is None:
        return 0
    try:
        cursor = connection.execute(
            """
            UPDATE job_descriptions AS d
               SET title    = COALESCE(NULLIF(d.title,''),    j.title,    ''),
                   company  = COALESCE(NULLIF(d.company,''),  j.company,  ''),
                   location = COALESCE(NULLIF(d.location,''), j.location, ''),
                   -- detected_country is a routing decision, not geography:
                   -- most rows say "Default/Other", which is worse than blank.
                   country  = COALESCE(NULLIF(d.country,''),
                                       NULLIF(j.detected_country,'Default/Other'), '')
              FROM jobs AS j
             WHERE j.job_id = d.job_id
               AND (d.title = '' OR d.title IS NULL
                    OR d.company = '' OR d.company IS NULL
                    OR d.location = '' OR d.location IS NULL)
            """
        )
        connection.commit()
        return int(cursor.rowcount or 0)
    except Exception:  # noqa: BLE001 - a repair is never worth an exception
        return 0
    finally:
        connection.close()


def description_for(job_id: str) -> str:
    """The advert body captured for ``job_id``, or "" when none was stored."""
    connection = _connect()
    if connection is None:
        return ""
    try:
        row = connection.execute(
            "SELECT description FROM job_descriptions WHERE job_id=?", (str(job_id),)
        ).fetchone()
        return str(row[0]) if row and row[0] else ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        connection.close()
