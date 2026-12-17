"""_in_transaction: isolation level is always restored, and half-done work is never committed."""

import re
import sqlite3

import pytest

from src.storage.database import _in_transaction


class FailConn(sqlite3.Connection):
    fail = None

    def execute(self, sql, *a, **k):
        if self.fail and self.fail in re.sub(r"\s+", " ", sql).upper():
            raise sqlite3.OperationalError("boom")
        return super().execute(sql, *a, **k)


def _conn(path, fail=None):
    c = sqlite3.connect(str(path), factory=FailConn)  # default isolation_level ''
    c.execute("CREATE TABLE t (x INTEGER)")
    c.commit()
    c.fail = fail
    return c


def test_failed_foreign_keys_pragma_still_restores_isolation(tmp_path):
    c = _conn(tmp_path / "a.db", fail="PRAGMA FOREIGN_KEYS=OFF")
    saved = c.isolation_level
    with pytest.raises(sqlite3.Error):
        _in_transaction(c, ["INSERT INTO t VALUES (1)"], foreign_keys_off=True)
    assert c.isolation_level == saved


def test_failed_rollback_does_not_commit_partial_work(tmp_path):
    path = tmp_path / "b.db"
    c = _conn(path, fail="ROLLBACK")

    def boom(conn):
        raise ValueError("step failed")

    with pytest.raises(Exception):
        _in_transaction(c, ["INSERT INTO t VALUES (1)", boom])
    # The open transaction is left alone: restoring the isolation level could commit it.
    assert c.in_transaction and c.isolation_level is None
    c.close()
    check = sqlite3.connect(str(path))
    assert check.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
    check.close()
