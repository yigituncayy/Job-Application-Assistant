from __future__ import annotations
from .. import obs

"""Fail-open SQLite integrity recovery for application databases.

The application databases are queues, caches, or audit stores rather than the
candidate profile source. A damaged WAL page must therefore never abort a
browser application or the rest of an open-tab batch. Corrupt files are
preserved for forensics and a clean database is opened in their place.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


_CORRUPTION_MARKERS = (
    "database disk image is malformed",
    "file is not a database",
    "database malformed",
    "malformed database schema",
    "database corruption",
)


def is_sqlite_corruption(error: BaseException | str) -> bool:
    message = str(error or "").casefold()
    return any(marker in message for marker in _CORRUPTION_MARKERS)


def assert_sqlite_integrity(conn: sqlite3.Connection) -> None:
    """Raise DatabaseError unless every quick_check row is exactly ``ok``."""
    rows = conn.execute("PRAGMA quick_check").fetchall()
    problems = [str(row[0]) for row in rows if row and str(row[0]).casefold() != "ok"]
    if problems:
        raise sqlite3.DatabaseError(
            "database disk image is malformed: " + "; ".join(problems[:5])
        )


def quarantine_sqlite(path: str | Path, *, reason: str = "corrupt") -> list[Path]:
    """Move DB/WAL/SHM together into a non-destructive quarantine folder."""
    db_path = Path(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    quarantine_dir = db_path.parent / "corrupt_db"
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for source in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
        if not source.exists():
            continue
        target = quarantine_dir / f"{source.name}.{stamp}.{reason}"
        source.replace(target)
        moved.append(target)
    return moved


def open_recovering_sqlite(
    path: str | Path,
    *,
    timeout: float = 30,
    label: str = "sqlite",
) -> tuple[sqlite3.Connection, bool]:
    """Open a checked DB, quarantining corruption and returning a fresh DB.

    Ordinary locking/permission/configuration errors are intentionally not
    hidden.  Only positive corruption evidence triggers replacement.
    """
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Detect a definitely invalid main-file header before sqlite opens it.
    # Some sqlite builds remove incompatible WAL/SHM sidecars during connect;
    # quarantining first preserves the complete evidence set.
    if db_path.exists() and db_path.stat().st_size > 0:
        try:
            header = db_path.read_bytes()[:16]
        except OSError:
            header = b""
        if header != b"SQLite format 3\x00":
            moved = quarantine_sqlite(db_path)
            detail = ", ".join(str(item) for item in moved) or str(db_path)
            print(f"[DB-RECOVERY] {label}: geçersiz SQLite başlığı karantinaya alındı: {detail}")
            fresh = sqlite3.connect(db_path, timeout=timeout)
            fresh.row_factory = sqlite3.Row
            return fresh, True
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(db_path, timeout=timeout)
        conn.row_factory = sqlite3.Row
        assert_sqlite_integrity(conn)
        return conn, False
    except sqlite3.DatabaseError as exc:
        if conn is not None:
            try:
                conn.close()
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "open_recovering_sqlite")
        if not is_sqlite_corruption(exc):
            raise
        moved = quarantine_sqlite(db_path)
        detail = ", ".join(str(item) for item in moved) or str(db_path)
        print(f"[DB-RECOVERY] {label}: bozuk SQLite karantinaya alındı: {detail}")
        fresh = sqlite3.connect(db_path, timeout=timeout)
        fresh.row_factory = sqlite3.Row
        return fresh, True
