"""Verified SQLite snapshots. Restore creates a new file, never replaces a store."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path


def _readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def inspect(path: Path) -> dict:
    connection = _readonly(path)
    try:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )]
        counts = {}
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            counts[table] = connection.execute("SELECT count(*) FROM " + quoted).fetchone()[0]
        schema = list(connection.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name"))
        return {"schema_sha256": hashlib.sha256(json.dumps(schema).encode()).hexdigest(),
                "user_version": connection.execute("PRAGMA user_version").fetchone()[0],
                "rows": counts}
    finally:
        connection.close()


def _copy(source: Path, destination: Path) -> dict:
    # Exclusive creation prevents a typo from replacing any existing database.
    with destination.open("xb"):
        pass
    reader = writer = None
    try:
        reader = _readonly(source)
        writer = sqlite3.connect(destination)
        deadline = time.monotonic() + 60

        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise TimeoutError("SQLite backup exceeded 60 seconds")

        reader.backup(writer, pages=256, progress=progress, sleep=0.05)
        writer.close()
        writer = None
        return inspect(destination)
    except BaseException:
        if writer is not None:
            writer.close()
            writer = None
        destination.unlink(missing_ok=True)
        raise
    finally:
        if writer is not None:
            writer.close()
        if reader is not None:
            reader.close()


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup(source: str | Path, destination: str | Path) -> Path:
    source, destination = Path(source), Path(destination)
    manifest = destination.with_name(destination.name + ".json")
    if manifest.exists():
        raise FileExistsError(manifest)
    metadata = _copy(source, destination)
    metadata.update(format_version=1, sha256=_sha256(destination),
                    source_name=source.name, created_at=datetime.now(timezone.utc).isoformat())
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump(metadata, stream, indent=2, ensure_ascii=False)
    return manifest


def restore(snapshot: str | Path, destination: str | Path) -> dict:
    snapshot, destination = Path(snapshot), Path(destination)
    manifest = json.loads(snapshot.with_name(snapshot.name + ".json").read_text(encoding="utf-8"))
    if manifest.get("format_version") != 1 or manifest.get("sha256") != _sha256(snapshot):
        raise ValueError("Backup manifest or checksum does not match")
    expected = inspect(snapshot)
    if any(expected[key] != manifest.get(key) for key in expected):
        raise ValueError("Backup schema or row counts do not match")
    result = _copy(snapshot, destination)
    if result != expected:
        destination.unlink()
        raise ValueError("Restored database differs from snapshot")
    return result
