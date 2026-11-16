"""backup_database: a complete, checked copy made with SQLite's backup function."""

import os
import sqlite3
from pathlib import Path

import pytest

from src.storage.database import QueueStore
from src.storage import db_backup
from src.storage.db_backup import BackupError, LINKED_TABLES, backup_database


def _counts(db_path):
    with sqlite3.connect(str(db_path)) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("galleries",) + LINKED_TABLES if t in tables}


def _integrity(db_path):
    with sqlite3.connect(str(db_path)) as c:
        return c.execute("PRAGMA integrity_check").fetchone()[0]


def _names(db_path):
    with sqlite3.connect(str(db_path)) as c:
        return {r[0] for r in c.execute("SELECT name FROM galleries")}


def _insert_gallery(db_path, name):
    c = sqlite3.connect(str(db_path), isolation_level=None)
    c.execute("INSERT INTO galleries (path, name, status, added_ts) VALUES (?, ?, 'ready', 0)",
              (f"/x/{name}", name))
    c.close()


@pytest.fixture
def populated_db(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    store = QueueStore(db_path=str(live / "bbdrop.db"))
    for i in range(3):
        store.add_file_host_upload(gallery_path=str(tmp_path / f"g{i}"), host_name="katfile")
    store._executor.shutdown(wait=True)
    return store.db_path


@pytest.mark.unit
class TestBackupDatabase:

    def test_backup_is_a_complete_checked_copy(self, populated_db, tmp_path):
        out = backup_database(populated_db, "test", dest_dir=tmp_path / "b")
        assert out.parent == tmp_path / "b" and out.name.startswith("bbdrop-test-")
        assert _counts(out) == _counts(populated_db)
        assert _counts(out)["galleries"] == 3
        assert _integrity(out) == "ok"

    def test_backup_is_a_standalone_file(self, populated_db, tmp_path):
        out = backup_database(populated_db, "test", dest_dir=tmp_path / "b")
        with sqlite3.connect(str(out)) as c:
            assert c.execute("PRAGMA journal_mode").fetchone()[0] == "delete"

    def test_backup_includes_changes_still_in_the_wal(self, populated_db, tmp_path):
        # A reader holding a snapshot open stops SQLite folding the WAL into the main file
        keep = sqlite3.connect(populated_db, isolation_level=None)
        keep.execute("BEGIN")
        keep.execute("SELECT COUNT(*) FROM galleries").fetchone()
        _insert_gallery(populated_db, "late")
        out = backup_database(populated_db, "test", dest_dir=tmp_path / "b")
        keep.execute("COMMIT")
        keep.close()
        assert "late" in _names(out)

    def test_unwritable_destination_raises(self, populated_db, tmp_path):
        bad = tmp_path / "file-not-dir"
        bad.write_text("x")
        with pytest.raises(BackupError):
            backup_database(populated_db, "test", dest_dir=bad)

    def test_count_mismatch_raises_and_deletes_partial(self, populated_db, tmp_path, monkeypatch):
        real = db_backup._table_counts
        calls = []

        def lying_counts(conn):
            calls.append(1)
            counts = real(conn)
            if len(calls) > 1:          # the backup's counts
                counts["galleries"] += 1
            return counts

        monkeypatch.setattr(db_backup, "_table_counts", lying_counts)
        with pytest.raises(BackupError, match="galleries"):
            backup_database(populated_db, "test", dest_dir=tmp_path / "b")
        assert list((tmp_path / "b").glob("*.db")) == []

    def test_source_is_never_written(self, populated_db, tmp_path):
        before = Path(populated_db).stat().st_mtime_ns
        backup_database(populated_db, "test", dest_dir=tmp_path / "b")
        assert Path(populated_db).stat().st_mtime_ns == before

    def test_default_destination_is_backups_under_the_store(self, populated_db, tmp_path, monkeypatch):
        monkeypatch.setattr(db_backup, "get_central_store_base_path", lambda: str(tmp_path / "store"))
        out = backup_database(populated_db, "test")
        assert out.parent == tmp_path / "store" / "backups"

    def test_missing_source_raises(self, tmp_path):
        with pytest.raises(BackupError):
            backup_database(str(tmp_path / "nope.db"), "test", dest_dir=tmp_path / "b")
        assert not os.path.exists(tmp_path / "nope.db")
