"""Checked backups of the BBDrop database.

Uses SQLite's own backup function, which copies a consistent snapshot that
includes changes still in the ``-wal`` journal (a plain file copy can miss
them). Every backup is checked before it is trusted: SQLite's integrity check
must pass and the row counts must match the database it was copied from.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Dict, Optional

from src.utils.logger import log
from src.utils.paths import get_central_store_base_path

# Tables whose rows point at galleries(id) with ON DELETE CASCADE
LINKED_TABLES = (
    "images",
    "file_host_uploads",
    "host_scan_results",
    "gallery_posting_override",
    "forum_posts",
    "gallery_posting_destinations",
)


class BackupError(Exception):
    """The backup could not be made or did not check out; the message says why."""


def table_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    """Row counts of galleries and every linked table that exists."""
    present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {
        table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        for table in ("galleries",) + LINKED_TABLES
        if table in present
    }


def remove_backup(path: Path) -> None:
    """Delete a backup file (and any journal files next to it)."""
    _remove_file(path)


def _remove_file(path: Path) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            os.remove(f"{path}{suffix}")
        except OSError:
            pass


def backup_database(db_path: str, reason: str, dest_dir: Optional[Path] = None) -> Path:
    """Back up ``db_path`` and check the copy; return the backup's path.

    Raises BackupError (with a reason a user can read) if the backup can't be
    made or doesn't match the database. A partial backup is deleted.
    """
    if not os.path.isfile(db_path):
        raise BackupError(f"the database file doesn't exist ({db_path})")

    folder = Path(dest_dir) if dest_dir is not None else Path(get_central_store_base_path()) / "backups"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise BackupError(f"can't create the backup folder {folder}: {e}") from e
    if not folder.is_dir():
        raise BackupError(f"the backup location isn't a folder: {folder}")

    target = folder / f"bbdrop-{reason}-{time.strftime('%Y%m%d-%H%M%S')}.db"
    source = None
    copy = None
    try:
        source = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True,
                                 timeout=5, isolation_level=None)
        copy = sqlite3.connect(str(target), isolation_level=None)

        # Counts and copy from the same snapshot: hold a read transaction
        source.execute("BEGIN")
        expected = table_counts(source)
        source.backup(copy)
        source.execute("COMMIT")

        copy.execute("PRAGMA journal_mode=DELETE")
        integrity = copy.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            raise BackupError(f"the backup failed SQLite's integrity check: {integrity[:3]}")
        actual = table_counts(copy)
        if actual != expected:
            differing = sorted(t for t in set(expected) | set(actual)
                               if expected.get(t) != actual.get(t))
            raise BackupError(
                "the backup's row counts don't match the database for "
                + ", ".join(f"{t} ({expected.get(t)} vs {actual.get(t)})" for t in differing))
    except BackupError:
        _close(source, copy)
        _remove_file(target)
        raise
    except (sqlite3.Error, OSError) as e:
        _close(source, copy)
        _remove_file(target)
        raise BackupError(f"the backup couldn't be made: {e}") from e

    _close(source, copy)
    log(f"Database backed up to {target}", level="info", category="database")
    return target


def _close(*connections) -> None:
    for conn in connections:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
