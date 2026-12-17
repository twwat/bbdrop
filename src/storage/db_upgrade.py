"""Verified rebuilds of the `galleries` table.

SQLite can't change a table's definition in place, so the documented way is
to build a new table, copy every row, drop the old one and rename the new one,
with foreign keys switched off so the six tables linked to `galleries` aren't
cascade-deleted. Every rebuild here is one transaction, checked value for value
before it's committed, and rolled back completely on any problem.

Two rebuilds use it:
- `upgrade_galleries_autoincrement`: adds AUTOINCREMENT so a removed gallery's
  number is never given to another gallery.
- `fix_galleries_check_constraint`: the old "Migration 12", which adds
  'scan_failed'/'upload_failed' to the status CHECK on very old databases.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Optional

from src.storage.database import (
    GALLERIES_STATUS_CHECK, _connect, _ensure_schema, get_upgrade_problems,
)
from src.storage.db_backup import BackupError, backup_database, remove_backup, table_counts
from src.utils.logger import log


class UpgradeError(Exception):
    """A table rebuild didn't happen; the database is unchanged."""

    def __init__(self, reason: str, backup_path: Optional[Path] = None):
        super().__init__(reason)
        self.backup_path = backup_path


def _stored_galleries_sql(conn: sqlite3.Connection) -> Optional[str]:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='galleries'").fetchone()
    return row[0] if row else None


def galleries_has_autoincrement(conn: sqlite3.Connection) -> bool:
    sql = _stored_galleries_sql(conn)
    return bool(sql) and "AUTOINCREMENT" in sql.upper()


def _substitute_once(pattern: str, replacement: str, sql: str, what: str) -> str:
    new_sql, count = re.subn(pattern, lambda m: replacement, sql, count=1, flags=re.I)
    if count != 1:
        raise UpgradeError(f"the galleries table's definition doesn't look as expected ({what} not found)")
    return new_sql


def _as_galleries_new(sql: str) -> str:
    return _substitute_once(r'^\s*CREATE\s+TABLE\s+"?galleries"?\s*\(', 'CREATE TABLE galleries_new (',
                            sql, "table name")


def _foreign_key_problems(conn: sqlite3.Connection) -> list:
    return conn.execute("PRAGMA foreign_key_check").fetchall()


def rebuild_galleries_table(conn: sqlite3.Connection, new_create_sql: str, expect: str) -> None:
    """Replace `galleries` with a table built from ``new_create_sql`` (named galleries_new).

    ``conn`` must be autocommit (as ``_connect`` gives). ``expect`` must appear
    in the rebuilt table's stored definition. Raises UpgradeError, with the
    database exactly as before, if anything doesn't check out.
    """
    autoincrement = "AUTOINCREMENT" in new_create_sql.upper()
    try:
        before_fk = _foreign_key_problems(conn)
        conn.execute("PRAGMA foreign_keys=OFF")
        if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 0:
            raise UpgradeError("couldn't switch off foreign keys for the rebuild")
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() or "busy" in str(e).lower():
                raise UpgradeError(f"another program is using the database ({e})") from e
            raise

        index_sql = [r[0] for r in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='galleries' AND sql IS NOT NULL")]
        old_seq = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
            row = conn.execute("SELECT MAX(seq) FROM sqlite_sequence WHERE name='galleries'").fetchone()
            old_seq = row[0] if row else None

        conn.execute(new_create_sql)
        conn.execute("INSERT INTO galleries_new SELECT * FROM galleries")

        missing = conn.execute(
            "SELECT COUNT(*) FROM (SELECT * FROM galleries EXCEPT SELECT * FROM galleries_new)").fetchone()[0]
        extra = conn.execute(
            "SELECT COUNT(*) FROM (SELECT * FROM galleries_new EXCEPT SELECT * FROM galleries)").fetchone()[0]
        if missing or extra:
            raise UpgradeError(f"the copied galleries don't match the originals ({missing} missing, {extra} extra)")
        old_count = conn.execute("SELECT COUNT(*) FROM galleries").fetchone()[0]
        new_count = conn.execute("SELECT COUNT(*) FROM galleries_new").fetchone()[0]
        if old_count != new_count:
            raise UpgradeError(f"the gallery count changed ({old_count} → {new_count})")
        linked_before = table_counts(conn)          # galleries + the linked tables present

        conn.execute("DROP TABLE galleries")
        conn.execute("ALTER TABLE galleries_new RENAME TO galleries")
        for sql in index_sql:
            conn.execute(sql)

        linked_after = table_counts(conn)
        if linked_after != linked_before:
            raise UpgradeError(f"linked records changed ({linked_before} → {linked_after})")
        if _foreign_key_problems(conn) != before_fk:
            raise UpgradeError("the foreign key check found new problems after the rebuild")
        if expect.upper() not in (_stored_galleries_sql(conn) or "").upper():
            raise UpgradeError(f"the rebuilt table's definition doesn't contain {expect!r}")

        if autoincrement:
            max_id = conn.execute("SELECT MAX(id) FROM galleries").fetchone()[0] or 0
            value = max(old_seq or 0, max_id)
            if value > 0:
                updated = conn.execute(
                    "UPDATE sqlite_sequence SET seq=? WHERE name='galleries'", (value,)).rowcount
                if updated == 0:
                    conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES('galleries', ?)", (value,))
                rows, seq = conn.execute(
                    "SELECT COUNT(*), MAX(seq) FROM sqlite_sequence WHERE name='galleries'").fetchone()
                if (rows, seq) != (1, value):
                    raise UpgradeError(f"the highest-number record is wrong ({rows} rows, {seq} ≠ {value})")

        conn.execute("COMMIT")
    except UpgradeError:
        _rollback(conn)
        raise
    except Exception as e:
        _rollback(conn)
        raise UpgradeError(f"the rebuild failed: {e}") from e
    finally:
        try:
            conn.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error:
            pass


def _rollback(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


def upgrade_galleries_autoincrement(db_path: str) -> Optional[Path]:
    """Rebuild `galleries` with AUTOINCREMENT if it doesn't have it yet.

    Returns the backup's path, or None when nothing needed doing. Raises
    UpgradeError (database unchanged) on any problem.
    """
    conn = None
    backup_path: Optional[Path] = None
    try:
        conn = _connect(db_path)
        _ensure_schema(conn)
        key = conn.execute("PRAGMA database_list").fetchone()[2]
        if get_upgrade_problems(key):
            raise UpgradeError("skipped: an earlier database upgrade step didn't complete")
        if galleries_has_autoincrement(conn):
            return None

        new_sql = _as_galleries_new(_stored_galleries_sql(conn) or "")
        new_sql = _substitute_once(r'\bid\s+INTEGER\s+PRIMARY\s+KEY\b', 'id INTEGER PRIMARY KEY AUTOINCREMENT',
                                   new_sql, "id column")
        backup_path = backup_database(db_path, "before-autoincrement")
        _rebuild_or_discard_backup(conn, new_sql, "AUTOINCREMENT", backup_path)
        log("Galleries table upgraded: gallery numbers are never reused from now on",
            level="info", category="database")
        return backup_path
    except UpgradeError:
        raise
    except BackupError as e:
        raise UpgradeError(str(e)) from e
    except Exception as e:
        raise UpgradeError(str(e) or type(e).__name__, backup_path) from e
    finally:
        if conn is not None:
            conn.close()


def fix_galleries_check_constraint(conn: sqlite3.Connection, db_path: str, stored_sql: str) -> Path:
    """Add the missing statuses to the galleries CHECK (the old Migration 12), safely.

    Builds the new definition first, so a definition that doesn't match makes
    no backup; then backs up; then does the checked rebuild.
    """
    new_sql = _as_galleries_new(stored_sql)
    new_sql = _substitute_once(r"CHECK\s*\(\s*status\s+IN\s*\([^)]*\)\s*\)", GALLERIES_STATUS_CHECK,
                               new_sql, "status CHECK")
    backup_path = backup_database(db_path, "before-galleries-check-fix")
    _rebuild_or_discard_backup(conn, new_sql, "scan_failed", backup_path)
    return backup_path


def _rebuild_or_discard_backup(conn: sqlite3.Connection, new_sql: str, expect: str, backup_path: Path) -> None:
    """Rebuild; if it rolled back (the database is unchanged), delete the now-useless backup.

    Otherwise a failure that repeats at every start would leave a full
    database copy behind each time.
    """
    before = _stored_galleries_sql(conn)
    try:
        rebuild_galleries_table(conn, new_sql, expect=expect)
    except UpgradeError:
        if not conn.in_transaction and _stored_galleries_sql(conn) == before:
            remove_backup(backup_path)
        else:
            log(f"Galleries rebuild failed and the database may have changed; keeping the backup {backup_path}",
                level="error", category="database")
        raise
