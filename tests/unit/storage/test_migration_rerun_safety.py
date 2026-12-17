"""One-time data steps must not repeat when migrations run again at every start."""

import sqlite3

import pytest

from src.storage import database
from tests.unit.storage.test_migration_retry import (  # noqa: F401
    _fresh, _isolated, _q, _set, _start,
)


def test_migration_19_backfills_only_completed_galleries(tmp_path):
    path = _fresh(tmp_path)
    _set(path,
         "INSERT INTO galleries (path, status, added_ts, gallery_id) VALUES ('/a','ready',0,'')",
         "INSERT INTO galleries (path, status, added_ts, gallery_id) VALUES ('/b','completed',0,NULL)",
         "INSERT INTO galleries (path, status, added_ts, gallery_id) VALUES ('/c','queued',0,NULL)",
         "UPDATE settings SET value_text='18' WHERE key='schema_version'")
    _start(tmp_path, path)
    ids = dict(_q(path, "SELECT path, gallery_id FROM galleries"))
    assert not ids['/a'] and not ids['/c']
    assert ids['/b']


def _ini(tmp_path, monkeypatch, entries):
    ini = tmp_path / "bbdrop.ini"
    ini.write_text("[UNNAMED_GALLERIES]\n" + "".join(f"{k} = {v}\n" for k, v in entries.items()),
                   encoding="utf-8")
    monkeypatch.setattr("src.utils.paths.get_config_path", lambda: str(ini))


def test_unnamed_import_skipped_when_stored_version_nonzero(tmp_path, monkeypatch):
    path = _fresh(tmp_path)
    _ini(tmp_path, monkeypatch, {"abc": "Old name"})
    _set(path, "DELETE FROM unnamed_galleries",
         "UPDATE settings SET value_text='19' WHERE key='schema_version'")
    _start(tmp_path, path)
    assert _q(path, "SELECT COUNT(*) FROM unnamed_galleries")[0][0] == 0


def test_unnamed_import_runs_once_at_version_zero(tmp_path, monkeypatch):
    path = _fresh(tmp_path)
    _ini(tmp_path, monkeypatch, {"abc": "Old name"})
    _set(path, "DELETE FROM unnamed_galleries", "DELETE FROM settings WHERE key='schema_version'",
         "DELETE FROM settings WHERE key='unnamed_galleries_imported'")
    _start(tmp_path, path)
    assert _q(path, "SELECT gallery_id FROM unnamed_galleries") == [("abc",)]
    assert _q(path, "SELECT 1 FROM settings WHERE key='unnamed_galleries_imported'")
    # Version reset again (e.g. a later failed run) with the table emptied: not imported twice.
    _set(path, "DELETE FROM unnamed_galleries", "DELETE FROM settings WHERE key='schema_version'")
    _start(tmp_path, path)
    assert _q(path, "SELECT COUNT(*) FROM unnamed_galleries")[0][0] == 0
