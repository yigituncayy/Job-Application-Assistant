import sqlite3
import pytest
from app.sqlite_backup import backup, restore


def test_snapshot_includes_committed_wal_and_restores_to_new_file(tmp_path):
    source = tmp_path / "source.db"
    connection = sqlite3.connect(source)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE evidence (value TEXT)")
        connection.execute("INSERT INTO evidence VALUES ('Hayır')")
        connection.commit()
        snapshot = tmp_path / "backup.db"
        backup(source, snapshot)
        restored = tmp_path / "restored.db"
        assert restore(snapshot, restored)["rows"]["evidence"] == 1
        check = sqlite3.connect(restored)
        try:
            assert check.execute("SELECT value FROM evidence").fetchone() == ("Hayır",)
        finally:
            check.close()
        with pytest.raises(FileExistsError):
            restore(snapshot, source)
        assert connection.execute("SELECT count(*) FROM evidence").fetchone()[0] == 1
    finally:
        connection.close()


def test_bad_checksum_and_missing_source_never_create_a_store(tmp_path):
    missing, target = tmp_path / "missing.db", tmp_path / "target.db"
    with pytest.raises(sqlite3.OperationalError):
        backup(missing, target)
    assert not missing.exists() and not target.exists()
    connection = sqlite3.connect(missing)
    connection.execute("CREATE TABLE example (id INTEGER)")
    connection.close()
    backup(missing, target)
    with target.open("ab") as stream:
        stream.write(b"corruption")
    with pytest.raises(ValueError, match="checksum"):
        restore(target, tmp_path / "restored.db")
    assert not (tmp_path / "restored.db").exists()
