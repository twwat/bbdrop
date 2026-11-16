"""One-time rebuild of `galleries` with AUTOINCREMENT, and the galleries CHECK fix.

Both rebuilds must keep every row, every value and every linked record, roll
back completely on any problem, and back the database up first.
"""

import os
import re
import sqlite3
from pathlib import Path

import pytest

from src.storage import database, db_backup, db_upgrade
from src.storage.database import QueueStore, _connect, _ensure_schema, get_upgrade_problems
from src.storage.db_backup import LINKED_TABLES
from src.storage.db_upgrade import (
    UpgradeError, galleries_has_autoincrement, rebuild_galleries_table,
    upgrade_galleries_autoincrement,
)

# The galleries table as BBDrop first created it, before later migrations
# added columns with ALTER TABLE, and quoted like the real database.
OLD_GALLERIES_SQL = """CREATE TABLE "galleries" (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT,
            status TEXT NOT NULL CHECK (status IN ('validating','scanning','ready','queued','uploading','paused','incomplete','completed','failed','scan_failed','upload_failed')),
            added_ts INTEGER NOT NULL,
            finished_ts INTEGER,
            template TEXT,
            total_images INTEGER DEFAULT 0,
            uploaded_images INTEGER DEFAULT 0,
            total_size INTEGER DEFAULT 0,
            scan_complete INTEGER DEFAULT 0,
            uploaded_bytes INTEGER DEFAULT 0,
            final_kibps REAL DEFAULT 0.0,
            gallery_id TEXT,
            gallery_url TEXT,
            insertion_order INTEGER DEFAULT 0,
            failed_files TEXT,
            media_type TEXT DEFAULT 'image',
            download_links TEXT DEFAULT '',
            bbcode TEXT DEFAULT ''
        )"""

# Before the CHECK fix: no 'scan_failed' / 'upload_failed'
PRE_CHECK_FIX_SQL = """CREATE TABLE galleries (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT,
            status TEXT NOT NULL CHECK (status IN ('validating','scanning','ready','queued','uploading','paused','incomplete','completed','failed')),
            added_ts INTEGER NOT NULL,
            finished_ts INTEGER,
            template TEXT,
            total_images INTEGER DEFAULT 0,
            uploaded_images INTEGER DEFAULT 0,
            total_size INTEGER DEFAULT 0,
            scan_complete INTEGER DEFAULT 0,
            uploaded_bytes INTEGER DEFAULT 0,
            final_kibps REAL DEFAULT 0.0,
            gallery_id TEXT,
            gallery_url TEXT,
            insertion_order INTEGER DEFAULT 0
        )"""


# ---------------------------------------------------------------- helpers

def _raw(db):
    return sqlite3.connect(str(db), isolation_level=None)


def _q(db, sql, args=()):
    c = _raw(db)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def _all_rows(db):
    return _q(db, "SELECT * FROM galleries ORDER BY id")


def _columns(db):
    return [r[1] for r in _q(db, "PRAGMA table_info(galleries)")]


def _count(db, table):
    return _q(db, f'SELECT COUNT(*) FROM "{table}"')[0][0]


def _linked_counts(db):
    present = {r[0] for r in _q(db, "SELECT name FROM sqlite_master WHERE type='table'")}
    return {t: _count(db, t) for t in LINKED_TABLES if t in present}


def _fk_check(db):
    return _q(db, "PRAGMA foreign_key_check")


def _max_id(db):
    return _q(db, "SELECT MAX(id) FROM galleries")[0][0]


def _delete(db, gid):
    _q(db, "DELETE FROM galleries WHERE id = ?", (gid,))


def _insert_gallery(db, name):
    c = _raw(db)
    try:
        cur = c.execute("INSERT INTO galleries (path, name, status, added_ts) VALUES (?, ?, 'ready', 0)",
                        (f"/new/{name}", name))
        return cur.lastrowid
    finally:
        c.close()


def _index_sql(db):
    return sorted(r[0] for r in _q(
        db, "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='galleries' AND sql IS NOT NULL"))


def _create_sql(db):
    return _q(db, "SELECT sql FROM sqlite_master WHERE type='table' AND name='galleries'")[0][0]


def _has_autoincrement(db):
    c = _raw(db)
    try:
        return galleries_has_autoincrement(c)
    finally:
        c.close()


def _renamed_text(db, autoincrement=True):
    sql = re.sub(r'^\s*CREATE\s+TABLE\s+"?galleries"?\s*\(', 'CREATE TABLE galleries_new (',
                 _create_sql(db), count=1, flags=re.I)
    if autoincrement and "AUTOINCREMENT" not in sql.upper():
        sql = re.sub(r'\bid\s+INTEGER\s+PRIMARY\s+KEY\b', 'id INTEGER PRIMARY KEY AUTOINCREMENT',
                     sql, count=1, flags=re.I)
    return sql


def _fill_value(col_type, col, i):
    t = (col_type or "").upper()
    if col == "status":
        return "ready"
    if col == "path":
        return f"/galleries/g{i}"
    if "INT" in t:
        return 1000 + i * 7 + len(col)
    if "REAL" in t:
        return 1.5 + i
    return f"{col}-{i}"


def _forget_initialized(tmp_path):
    for p in list(database._schema_initialized_dbs):
        if str(tmp_path.name) in p:
            database._schema_initialized_dbs.discard(p)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(db_backup, "get_central_store_base_path", lambda: str(tmp_path))
    database._upgrade_problems.clear()
    yield
    database._upgrade_problems.clear()
    _forget_initialized(tmp_path)


@pytest.fixture
def old_db(tmp_path):
    db = tmp_path / "old.db"
    c = _raw(db)
    c.execute(OLD_GALLERIES_SQL)
    c.close()
    store = QueueStore(db_path=str(db))          # skips galleries; migrations add the later columns
    store._executor.shutdown(wait=True)
    assert not _has_autoincrement(db)

    cols = _q(db, "PRAGMA table_info(galleries)")
    c = _raw(db)
    for i in range(1, 6):
        names = [col[1] for col in cols if col[1] != "id"]
        values = [_fill_value(col[2], col[1], i) for col in cols if col[1] != "id"]
        c.execute(f"INSERT INTO galleries ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", values)
    c.execute("INSERT INTO forums (id, name, software_id, base_url) VALUES (1, 'f', 'x', 'http://f')")
    c.execute("INSERT INTO images (gallery_fk, filename) VALUES (1, 'a.jpg')")
    c.execute("INSERT INTO file_host_uploads (gallery_fk, host_name, status) VALUES (1, 'katfile', 'pending')")
    c.execute("INSERT INTO host_scan_results (gallery_fk, host_type, host_id, status, checked_ts) "
              "VALUES (1, 'file', 'katfile', 'online', 0)")
    c.execute("INSERT INTO gallery_posting_override (gallery_fk) VALUES (1)")
    c.execute("INSERT INTO forum_posts (gallery_fk, forum_fk, kind, target_id) VALUES (1, 1, 'thread', '7')")
    c.execute("INSERT INTO gallery_posting_destinations (gallery_fk, forum_fk, target_id, kind) "
              "VALUES (1, 1, '7', 'thread')")
    c.close()
    _delete(db, 5)                               # MAX(id) is now below the highest ever issued
    assert all(v == 1 for v in _linked_counts(db).values()) and len(_linked_counts(db)) == 6
    return str(db)


# ------------------------------------------------------------ the upgrade

@pytest.mark.unit
class TestAutoincrementUpgrade:

    def test_rebuild_keeps_every_value_of_every_column(self, old_db):
        rows_before, cols_before = _all_rows(old_db), _columns(old_db)
        upgrade_galleries_autoincrement(old_db)
        assert _all_rows(old_db) == rows_before and _columns(old_db) == cols_before
        assert _has_autoincrement(old_db)

    def test_rebuild_keeps_linked_rows(self, old_db):
        before = _linked_counts(old_db)
        upgrade_galleries_autoincrement(old_db)
        assert _linked_counts(old_db) == before
        assert _fk_check(old_db) == []

    def test_linked_tables_still_point_at_galleries(self, old_db):
        upgrade_galleries_autoincrement(old_db)
        sqls = " ".join(r[0] or "" for r in _q(old_db, "SELECT sql FROM sqlite_master"))
        assert "galleries_new" not in sqls and "galleries_old" not in sqls
        _delete(old_db, 1)                       # cascade still works on the new table
        c = _raw(old_db); c.execute("PRAGMA foreign_keys=ON"); c.execute("DELETE FROM galleries WHERE id=2"); c.close()

    def test_after_upgrade_a_removed_number_is_never_reused(self, old_db):
        upgrade_galleries_autoincrement(old_db)
        top = _max_id(old_db)
        _delete(old_db, top)
        assert _insert_gallery(old_db, "new") == top + 1

    def test_indexes_are_restored(self, old_db):
        before = _index_sql(old_db)
        upgrade_galleries_autoincrement(old_db)
        assert _index_sql(old_db) == before

    def test_upgrade_makes_a_backup_first(self, old_db, tmp_path):
        path = upgrade_galleries_autoincrement(old_db)
        assert path.exists() and path.parent == tmp_path / "backups"
        assert "before-autoincrement" in path.name

    def test_already_upgraded_does_nothing(self, old_db, tmp_path):
        upgrade_galleries_autoincrement(old_db)
        assert upgrade_galleries_autoincrement(old_db) is None
        assert len(list((tmp_path / "backups").glob("*.db"))) == 1

    def test_failed_check_rolls_back_everything(self, old_db, monkeypatch):
        before_sql, before_rows = _create_sql(old_db), _all_rows(old_db)
        linked_before = _linked_counts(old_db)
        real = db_upgrade._foreign_key_problems
        calls = []

        def worse_after(conn):
            calls.append(1)
            return real(conn) + ([("galleries", 1, "x", 0)] if len(calls) > 1 else [])

        monkeypatch.setattr(db_upgrade, "_foreign_key_problems", worse_after)
        with pytest.raises(UpgradeError, match="foreign key"):
            upgrade_galleries_autoincrement(old_db)
        assert _create_sql(old_db) == before_sql and _all_rows(old_db) == before_rows
        assert _linked_counts(old_db) == linked_before

    def test_rebuild_turns_foreign_keys_back_on_after_a_failure(self, old_db, monkeypatch):
        real = db_upgrade._foreign_key_problems
        calls = []
        monkeypatch.setattr(db_upgrade, "_foreign_key_problems",
                            lambda conn: calls.append(1) or real(conn) + ([("x", 1, "y", 0)] if len(calls) > 1 else []))
        conn = _connect(old_db)
        try:
            with pytest.raises(UpgradeError):
                rebuild_galleries_table(conn, _renamed_text(old_db), expect="AUTOINCREMENT")
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert not conn.in_transaction
        finally:
            conn.close()

    def test_existing_foreign_key_problem_elsewhere_does_not_block(self, old_db):
        _q(old_db, "INSERT INTO gallery_posting_destinations (gallery_fk, forum_fk, target_id, kind) "
                   "VALUES (2, 999, '8', 'thread')")   # forum 999 doesn't exist: an old problem
        assert _fk_check(old_db) != []
        upgrade_galleries_autoincrement(old_db)
        assert _has_autoincrement(old_db)

    def test_locked_database_gives_the_real_reason(self, old_db, monkeypatch):
        def quick_connect(path=None):
            conn = sqlite3.connect(path, timeout=0.2, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=200;")
            return conn

        monkeypatch.setattr(db_upgrade, "_connect", quick_connect)
        other = _raw(old_db)
        other.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(UpgradeError, match="locked"):
                upgrade_galleries_autoincrement(old_db)
        finally:
            other.execute("ROLLBACK")
            other.close()
        assert not _has_autoincrement(old_db)

    def test_fresh_install_needs_no_backup(self, tmp_path):
        db = str(tmp_path / "new.db")
        assert upgrade_galleries_autoincrement(db) is None
        assert _has_autoincrement(db) and not (tmp_path / "backups").exists()

    def test_backup_failure_touches_nothing(self, old_db, monkeypatch):
        def no_backup(*a, **k):
            raise db_backup.BackupError("disk full")

        monkeypatch.setattr(db_upgrade, "backup_database", no_backup)
        before_sql = _create_sql(old_db)
        with pytest.raises(UpgradeError, match="disk full"):
            upgrade_galleries_autoincrement(old_db)
        assert _create_sql(old_db) == before_sql

    def test_rebuilding_an_autoincrement_table_keeps_the_highest_number_ever(self, old_db):
        upgrade_galleries_autoincrement(old_db)
        top = _max_id(old_db)
        _delete(old_db, top)                     # sqlite_sequence stays at top; MAX(id) drops
        conn = _connect(old_db)
        try:
            rebuild_galleries_table(conn, _renamed_text(old_db), expect="AUTOINCREMENT")
        finally:
            conn.close()
        assert _insert_gallery(old_db, "new") == top + 1

    def test_new_databases_have_autoincrement(self, tmp_path):
        store = QueueStore(db_path=str(tmp_path / "fresh.db"))
        store._executor.shutdown(wait=True)
        assert _has_autoincrement(store.db_path)

    def test_autoincrement_skipped_when_check_fix_failed(self, old_db, tmp_path, monkeypatch):
        monkeypatch.setattr(db_upgrade, "get_upgrade_problems", lambda p: ["the CHECK fix failed"])
        with pytest.raises(UpgradeError, match="skipped"):
            upgrade_galleries_autoincrement(old_db)
        assert not (tmp_path / "backups").exists()


# ------------------------------------------------------ the CHECK fix

def _pre_check_fix_db(tmp_path, with_empty_gallery_id=False):
    db = tmp_path / "ancient.db"
    c = _raw(db)
    c.execute(PRE_CHECK_FIX_SQL)
    c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value_text TEXT)")
    c.execute("INSERT INTO settings VALUES ('schema_version', '11')")
    c.execute("CREATE TABLE images (id INTEGER PRIMARY KEY, "
              "gallery_fk INTEGER NOT NULL REFERENCES galleries(id) ON DELETE CASCADE, "
              "filename TEXT NOT NULL, size_bytes INTEGER DEFAULT 0, width INTEGER DEFAULT 0, "
              "height INTEGER DEFAULT 0, uploaded_ts INTEGER, url TEXT, thumb_url TEXT, "
              "UNIQUE(gallery_fk, filename))")
    c.execute("INSERT INTO galleries (id, path, name, status, added_ts, gallery_id) "
              "VALUES (1, '/g/one', 'one', 'completed', 0, 'abc')")
    if with_empty_gallery_id:
        c.execute("INSERT INTO galleries (id, path, name, status, added_ts, gallery_id) "
                  "VALUES (2, '/g/two', 'two', 'ready', 0, '')")
    c.execute("INSERT INTO images (gallery_fk, filename) VALUES (1, 'a.jpg')")
    c.close()
    return str(db)


def _start(db):
    """One BBDrop start: a fresh process's first connection."""
    for p in list(database._schema_initialized_dbs):
        if os.path.basename(p) == os.path.basename(db):
            database._schema_initialized_dbs.discard(p)
    conn = _connect(db)
    try:
        _ensure_schema(conn)
        key = conn.execute("PRAGMA database_list").fetchone()[2]
    finally:
        conn.close()
    return key


def _version(db):
    return _q(db, "SELECT value_text FROM settings WHERE key='schema_version'")[0][0]


@pytest.mark.unit
class TestGalleriesCheckFix:

    def test_check_fix_keeps_linked_rows(self, tmp_path):
        db = _pre_check_fix_db(tmp_path)
        key = _start(db)
        assert "scan_failed" in _create_sql(db)
        assert _count(db, "images") == 1
        sqls = " ".join(r[0] or "" for r in _q(db, "SELECT sql FROM sqlite_master"))
        assert "galleries_old" not in sqls and "galleries_new" not in sqls
        assert list((tmp_path / "backups").glob("bbdrop-before-galleries-check-fix-*.db"))
        assert get_upgrade_problems(key) == []

    def test_check_fix_failure_is_retried_next_start_without_rerunning_migrations(self, tmp_path, monkeypatch):
        db = _pre_check_fix_db(tmp_path, with_empty_gallery_id=True)

        def fail(*a, **k):
            raise UpgradeError("boom")

        monkeypatch.setattr(db_upgrade, "rebuild_galleries_table", fail)
        key = _start(db)
        assert get_upgrade_problems(key) and "boom" in get_upgrade_problems(key)[0]
        assert "scan_failed" not in _create_sql(db)
        assert _version(db) == str(database._SCHEMA_VERSION)
        gallery_id_after_first = _q(db, "SELECT gallery_id FROM galleries WHERE id=2")[0][0]

        monkeypatch.undo()
        monkeypatch.setattr(db_backup, "get_central_store_base_path", lambda: str(tmp_path))
        key = _start(db)
        assert "scan_failed" in _create_sql(db)
        assert get_upgrade_problems(key) == []
        # Migration 19 (random gallery_id for empty ones) didn't run a second time
        assert _q(db, "SELECT gallery_id FROM galleries WHERE id=2")[0][0] == gallery_id_after_first

    def test_table_without_status_check_needs_no_fix(self, tmp_path):
        db = tmp_path / "odd.db"
        c = _raw(db)
        # An old table whose status column has no CHECK at all: nothing to fix
        c.execute(re.sub(r"CHECK\s*\(status IN \([^)]*\)\)", "", PRE_CHECK_FIX_SQL))
        c.close()
        key = _start(str(db))
        assert get_upgrade_problems(key) == []
        assert not (tmp_path / "backups").exists()

    def test_problems_are_kept_per_database(self, tmp_path):
        assert get_upgrade_problems(str(tmp_path / "never-opened.db")) == []


@pytest.mark.unit
class TestFailedUpgradeLeavesNoBackups:

    def test_two_failed_starts_leave_no_backup(self, old_db, tmp_path, monkeypatch):
        def fail(conn, sql, expect):
            raise UpgradeError("another program is using the database (database is locked)")

        monkeypatch.setattr(db_upgrade, "rebuild_galleries_table", fail)
        for _ in range(2):
            with pytest.raises(UpgradeError) as info:
                upgrade_galleries_autoincrement(old_db)
            assert info.value.backup_path is None
        assert list((tmp_path / "backups").glob("*.db")) == []

    def test_failed_check_fix_leaves_no_backup(self, tmp_path, monkeypatch):
        db = _pre_check_fix_db(tmp_path)
        monkeypatch.setattr(db_upgrade, "rebuild_galleries_table",
                            lambda conn, sql, expect: (_ for _ in ()).throw(UpgradeError("boom")))
        _start(db)
        assert list((tmp_path / "backups").glob("*.db")) == []
