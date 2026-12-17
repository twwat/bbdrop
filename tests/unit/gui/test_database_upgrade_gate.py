"""Start-up database upgrade: warns on failure, never blocks BBDrop from starting."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from src.gui.dialogs import database_upgrade_gate as gate
from src.gui.dialogs.database_upgrade_gate import run_database_upgrade_gate
from src.storage.db_upgrade import UpgradeError


def _raise(exc):
    def f(*a, **k):
        raise exc
    return f


def _never_called(*a, **k):
    raise AssertionError("warn must not be called")


@pytest.mark.unit
class TestDatabaseUpgradeGate:

    def test_success_shows_nothing(self, monkeypatch):
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", lambda p: None)
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: [])
        assert run_database_upgrade_gate("x.db", warn=_never_called) is None

    def test_failure_warns_and_starts(self, monkeypatch):
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement",
                            _raise(UpgradeError("locked", Path("b.db"))))
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: [])
        seen = []
        assert run_database_upgrade_gate("x.db", warn=lambda p, b: seen.append((p, b))) is None
        assert seen == [(["locked"], Path("b.db"))]

    def test_check_fix_problem_is_warned_too(self, monkeypatch):
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", lambda p: None)
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: ["disk full"])
        seen = []
        run_database_upgrade_gate("x.db", warn=lambda p, b: seen.append(p))
        assert seen == [["disk full"]]

    def test_check_fix_problem_replaces_the_skipped_message(self, monkeypatch):
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement",
                            _raise(UpgradeError("skipped: an earlier database upgrade step didn't complete")))
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: ["disk full"])
        seen = []
        run_database_upgrade_gate("x.db", warn=lambda p, b: seen.append(p))
        assert seen == [["disk full"]]

    def test_unexpected_error_still_starts(self, monkeypatch):
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", _raise(RuntimeError("boom")))
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: [])
        seen = []
        run_database_upgrade_gate("x.db", warn=lambda p, b: seen.append(p))
        assert seen == [["boom"]]

    def test_a_failing_warning_still_starts(self, monkeypatch):
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", _raise(UpgradeError("locked")))
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: [])
        splash = Mock()
        run_database_upgrade_gate("x.db", warn=_raise(RuntimeError("no display")), splash=splash)
        assert splash.show.called

    def test_splash_hidden_while_warning_then_shown(self, monkeypatch):
        splash = Mock()
        seen = []
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", _raise(UpgradeError("locked")))
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: [])
        run_database_upgrade_gate("x.db", warn=lambda p, b: seen.append(splash.hide.called), splash=splash)
        assert seen == [True] and splash.show.called

    def test_message_text_and_single_ok(self, qtbot, monkeypatch):
        boxes = []
        monkeypatch.setattr(QMessageBox, "exec", lambda self: boxes.append(self) or 0)
        gate._warn_upgrade_failed(["locked"], Path("b.db"))
        box = boxes[0]
        text = box.text()
        assert "locked" in text and "Nothing was changed" in text
        assert "try again next time" in text and "b.db" in text
        assert len(box.buttons()) == 1
        assert box.standardButton(box.buttons()[0]) == QMessageBox.StandardButton.Ok


@pytest.mark.unit
class TestMigrationProblemWording:

    def test_migration_problem_warning_does_not_say_nothing_changed(self, qtbot, monkeypatch):
        boxes = []
        monkeypatch.setattr(QMessageBox, "exec", lambda self: boxes.append(self) or 0)
        gate._warn_upgrade_failed(["Migration 20: database is locked"], None)
        text = boxes[0].text()
        assert "Nothing was changed" not in text
        assert text == ("Database upgrade didn't complete: Migration 20: database is locked. "
                        "BBDrop works as before and will try again next time it starts.")

    def test_migration_problem_log_line_does_not_say_unchanged(self, monkeypatch):
        lines = []
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", lambda p: None)
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: ["Migration 20: database is locked"])
        monkeypatch.setattr(gate, "log", lambda msg, **k: lines.append(msg))
        run_database_upgrade_gate("x.db", warn=lambda p, b: None)
        assert lines and all("(database unchanged)" not in m for m in lines)

    def test_galleries_problem_log_line_keeps_unchanged(self, monkeypatch):
        lines = []
        monkeypatch.setattr(gate, "upgrade_galleries_autoincrement", lambda p: None)
        monkeypatch.setattr(gate, "get_upgrade_problems", lambda p: ["disk full"])
        monkeypatch.setattr(gate, "log", lambda msg, **k: lines.append(msg))
        run_database_upgrade_gate("x.db", warn=lambda p, b: None)
        assert any("(database unchanged)" in m for m in lines)
