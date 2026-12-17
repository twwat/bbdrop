"""A failed upgrade step keeps the old schema version and runs again at the next start.

Table rebuilds (migrations 14, 17, 18) are all-or-nothing. Faults are injected
with a connection class that raises on a chosen SQL fragment.
"""

import re
import sqlite3

import pytest

from src.storage import database, db_backup
from src.storage.database import _ensure_schema, get_upgrade_problems
from tests.unit.storage.test_db_upgrade import _forget_initialized  # noqa: F401  (also used below)


class FaultyConn(sqlite3.Connection):
    """Raises "database is locked" on any statement containing ``fault`` (whitespace-normalised)."""
    fault = None

    def execute(self, sql, *args, **kwargs):
        if self.fault and self.fault in re.sub(r"\s+", " ", sql):
            raise sqlite3.OperationalError("database is locked")
        return super().execute(sql, *args, **kwargs)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(db_backup, "get_central_store_base_path", lambda: str(tmp_path))
    database._upgrade_problems.clear()
    yield
    database._upgrade_problems.clear()
    _forget_initialized(tmp_path)


def _open(path, fault=None):
    conn = sqlite3.connect(str(path), factory=FaultyConn, isolation_level=None)
    conn.fault = fault
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _start(tmp_path, path, fault=None):
    """One app start: forget this process's init, open (maybe faulty), run the schema update."""
    _forget_initialized(tmp_path)
    conn = _open(path, fault)
    try:
        _ensure_schema(conn)
    finally:
        conn.close()


def _q(path, sql, *params):
    c = sqlite3.connect(str(path))
    try:
        return c.execute(sql, params).fetchall()
    finally:
        c.close()


def _version(path):
    rows = _q(path, "SELECT value_text FROM settings WHERE key='schema_version'")
    return rows[0][0] if rows else None


def _set(path, *sqls):
    c = sqlite3.connect(str(path), isolation_level=None)
    for s in sqls:
        c.execute(s)
    c.close()


def _fresh(tmp_path, name="t.db"):
    path = tmp_path / name
    _start(tmp_path, path)
    assert _version(path) == "20"
    return path


def _tables(path):
    return {r[0] for r in _q(path, "SELECT name FROM sqlite_master WHERE type='table'")}


OLD_FH = """CREATE TABLE file_host_uploads (
    id INTEGER PRIMARY KEY,
    gallery_fk INTEGER NOT NULL REFERENCES galleries(id) ON DELETE CASCADE,
    host_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','uploading','completed','failed','cancelled')),
    zip_path TEXT, started_ts INTEGER, finished_ts INTEGER,
    uploaded_bytes INTEGER DEFAULT 0, total_bytes INTEGER DEFAULT 0,
    download_url TEXT, file_id TEXT, file_name TEXT, error_message TEXT,
    raw_response TEXT, retry_count INTEGER DEFAULT 0,
    created_ts INTEGER DEFAULT (strftime('%s', 'now')),
    part_number INTEGER DEFAULT 0, md5_hash TEXT, file_size INTEGER,
    deduped INTEGER DEFAULT 0, blocked_by_upload_id INTEGER, dedup_only INTEGER DEFAULT 0,
    UNIQUE(gallery_fk, host_name, part_number))"""


def _old_fh_db(tmp_path, rows=3):
    """A version-19 database whose file_host_uploads CHECK lacks 'blocked'."""
    path = _fresh(tmp_path)
    _set(path, "INSERT INTO galleries (id, path, status, added_ts) VALUES (1, '/g', 'ready', 0)",
         "DROP TABLE file_host_uploads", OLD_FH)
    for i in range(rows):
        _set(path, f"INSERT INTO file_host_uploads (gallery_fk, host_name, status, part_number) "
                   f"VALUES (1, 'host{i}', 'completed', {i})")
    _set(path, "UPDATE settings SET value_text='19' WHERE key='schema_version'")
    return path


def test_failed_migration_keeps_old_version_and_is_reported(tmp_path):
    path = _fresh(tmp_path)
    _set(path, "ALTER TABLE tabs DROP COLUMN default_template",
         "UPDATE settings SET value_text='19' WHERE key='schema_version'")
    _start(tmp_path, path, fault="ALTER TABLE tabs ADD COLUMN default_template")
    assert _version(path) == "19"
    problems = get_upgrade_problems(str(path))
    assert len(problems) == 1 and problems[0].startswith("Migration 20:")
    assert "database is locked" in problems[0]


def test_next_start_runs_the_failed_migration_again(tmp_path):
    path = _fresh(tmp_path)
    _set(path, "ALTER TABLE tabs DROP COLUMN default_template",
         "UPDATE settings SET value_text='19' WHERE key='schema_version'")
    _start(tmp_path, path, fault="ALTER TABLE tabs ADD COLUMN default_template")
    _start(tmp_path, path)
    cols = {r[1] for r in _q(path, "PRAGMA table_info(tabs)")}
    assert "default_template" in cols
    assert _version(path) == "20"
    assert get_upgrade_problems(str(path)) == []


def test_migration_14_failure_keeps_every_upload_row(tmp_path):
    path = _old_fh_db(tmp_path, rows=3)
    _start(tmp_path, path, fault="INSERT INTO file_host_uploads (")
    problems = get_upgrade_problems(str(path))
    assert problems and problems[0].startswith("Migration 14:")
    assert _q(path, "SELECT COUNT(*) FROM file_host_uploads")[0][0] == 3
    assert "file_host_uploads_old" not in _tables(path)
    assert _version(path) == "19"
    _start(tmp_path, path)
    assert _q(path, "SELECT COUNT(*) FROM file_host_uploads")[0][0] == 3
    sql = _q(path, "SELECT sql FROM sqlite_master WHERE name='file_host_uploads'")[0][0]
    assert "'blocked'" in sql
    assert "file_host_uploads_old" not in _tables(path)
    assert get_upgrade_problems(str(path)) == [] and _version(path) == "20"


def test_migration_14_leftover_old_table_is_never_dropped(tmp_path):
    path = _old_fh_db(tmp_path, rows=1)
    _set(path, "CREATE TABLE file_host_uploads_old (id INTEGER PRIMARY KEY, note TEXT)",
         "INSERT INTO file_host_uploads_old (note) VALUES ('a')",
         "INSERT INTO file_host_uploads_old (note) VALUES ('b')")
    _start(tmp_path, path)
    problems = get_upgrade_problems(str(path))
    assert any(p == "Migration 14: file_host_uploads_old already exists; left as it is" for p in problems)
    assert _q(path, "SELECT COUNT(*) FROM file_host_uploads_old")[0][0] == 2
    assert _q(path, "SELECT COUNT(*) FROM file_host_uploads")[0][0] == 1
    assert _version(path) == "19"


OLD_TAB_DEST = """CREATE TABLE tab_posting_destinations (
    id INTEGER PRIMARY KEY,
    tab_id INTEGER NOT NULL REFERENCES tabs(id) ON DELETE CASCADE,
    forum_fk INTEGER NOT NULL REFERENCES forums(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('reply','new_thread')),
    body_template_name TEXT,
    created_ts INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    updated_ts INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    UNIQUE(tab_id, forum_fk, target_id))"""


def _old_posting_db(tmp_path):
    path = _fresh(tmp_path)
    _set(path, "DROP TABLE tab_posting_destinations", OLD_TAB_DEST,
         "INSERT INTO forums (id, name, software_id, base_url) VALUES (1, 'f', 'x', 'http://f')",
         "INSERT INTO tab_posting_destinations (tab_id, forum_fk, target_id, kind) VALUES (1, 1, '7', 'reply')",
         "INSERT INTO tab_posting_destinations (tab_id, forum_fk, target_id, kind) VALUES (1, 1, '8', 'new_thread')",
         "INSERT INTO galleries (id, path, status, added_ts) VALUES (1, '/g', 'ready', 0)",
         "INSERT INTO gallery_posting_destinations (gallery_fk, forum_fk, target_id, kind) VALUES (1, 1, '9', 'thread')",
         "UPDATE settings SET value_text='17' WHERE key='schema_version'")
    return path


def test_migration_18_failure_rolls_back(tmp_path):
    path = _old_posting_db(tmp_path)
    _start(tmp_path, path, fault="INSERT INTO gallery_posting_destinations_new")
    problems = get_upgrade_problems(str(path))
    assert problems and problems[0].startswith("Migration 18:")
    sql = _q(path, "SELECT sql FROM sqlite_master WHERE name='tab_posting_destinations'")[0][0]
    assert "'reply'" in sql
    assert _q(path, "SELECT COUNT(*) FROM tab_posting_destinations")[0][0] == 2
    assert not {t for t in _tables(path) if t.endswith("_new")}
    assert _version(path) == "17"
    _start(tmp_path, path)
    sql = _q(path, "SELECT sql FROM sqlite_master WHERE name='tab_posting_destinations'")[0][0]
    assert "'reply'" not in sql
    assert _q(path, "SELECT COUNT(*) FROM tab_posting_destinations")[0][0] == 0   # old vocabulary dropped, as designed
    assert _q(path, "SELECT COUNT(*) FROM gallery_posting_destinations")[0][0] == 1
    assert get_upgrade_problems(str(path)) == [] and _version(path) == "20"


def test_migration_18_leftover_new_table_does_not_block(tmp_path):
    path = _old_posting_db(tmp_path)
    _set(path, "CREATE TABLE tab_posting_destinations_new (x INTEGER)")
    _start(tmp_path, path)
    assert get_upgrade_problems(str(path)) == [] and _version(path) == "20"
    assert "tab_posting_destinations_new" not in _tables(path)


def test_multi_column_step_finishes_on_retry(tmp_path):
    path = _fresh(tmp_path)
    _set(path, "ALTER TABLE file_host_uploads DROP COLUMN md5_hash",
         "ALTER TABLE file_host_uploads DROP COLUMN file_size",
         "ALTER TABLE file_host_uploads DROP COLUMN deduped",
         "UPDATE settings SET value_text='0' WHERE key='schema_version'")
    _start(tmp_path, path, fault="ADD COLUMN file_size")
    cols = {r[1] for r in _q(path, "PRAGMA table_info(file_host_uploads)")}
    assert "md5_hash" in cols and "file_size" not in cols
    assert get_upgrade_problems(str(path)) and _version(path) == "0"
    _start(tmp_path, path)
    cols = {r[1] for r in _q(path, "PRAGMA table_info(file_host_uploads)")}
    assert {"md5_hash", "file_size", "deduped"} <= cols
    assert get_upgrade_problems(str(path)) == [] and _version(path) == "20"


def test_clean_run_still_sets_version(tmp_path):
    path = tmp_path / "fresh.db"
    _start(tmp_path, path)
    assert _version(path) == "20"
    assert get_upgrade_problems(str(path)) == []


def _snapshot(path):
    snap = {}
    for (name,) in _q(path, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        snap[name] = (_q(path, f"SELECT COUNT(*) FROM {name}")[0][0],
                      [tuple(r) for r in _q(path, f"PRAGMA table_info({name})")])
    return snap


def test_migrations_twice_change_nothing(tmp_path):
    path = _fresh(tmp_path)
    before = _snapshot(path)
    _set(path, "UPDATE settings SET value_text='0' WHERE key='schema_version'")
    _start(tmp_path, path)
    assert get_upgrade_problems(str(path)) == []
    assert _snapshot(path) == before
    assert _version(path) == "20"
