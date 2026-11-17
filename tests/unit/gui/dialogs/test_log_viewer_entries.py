"""Log Viewer: one row per entry, details open on select, Copy gives the full entry."""
import threading
from unittest.mock import MagicMock

import pytest
from PyQt6.QtWidgets import QApplication

from src.utils.log_entry import SEP

pytestmark = pytest.mark.unit

LIVE = f"2026-11-16 16:06:53 INFO: [scan] Scan: ✓ #2497 n{SEP}Files: 6"


@pytest.fixture
def make_dialog(qtbot, monkeypatch):
    logger = MagicMock()
    logger.get_logs_dir.return_value = "/nonexistent"
    logger.read_current_log.return_value = ""
    monkeypatch.setattr('src.utils.logging.get_logger', lambda: logger)
    monkeypatch.setattr('src.utils.logger.register_log_viewer', lambda v: None)
    monkeypatch.setattr('src.utils.logger.unregister_log_viewer', lambda v: None)
    # Other tests save a level filter; start every dialog showing all levels
    from PyQt6.QtCore import QSettings
    settings = QSettings("bbdrop", "bbdrop")
    settings.setValue("log_viewer/level_filter", "All")
    settings.sync()

    def make(initial_text=""):
        from src.gui.dialogs.log_viewer import LogViewerDialog
        dlg = LogViewerDialog(initial_text=initial_text)
        qtbot.addWidget(dlg)
        return dlg
    return make


def _message(dlg, row=0):
    return dlg.log_view.item(row, 3).text()


def test_message_cell_collapsed(make_dialog):
    dlg = make_dialog()
    dlg.append_message(LIVE, "info", "scan")
    assert _message(dlg) == "Scan: ✓ #2497 n ▸"


def test_selection_expands_and_deselection_collapses(make_dialog):
    dlg = make_dialog()
    dlg.append_message(LIVE, "info", "scan")
    dlg.log_view.selectRow(0)
    assert _message(dlg) == "Scan: ✓ #2497 n ▾\nFiles: 6"
    dlg.log_view.clearSelection()
    assert _message(dlg) == "Scan: ✓ #2497 n ▸"


def test_find_matches_details(make_dialog):
    dlg = make_dialog()
    dlg.append_message(LIVE, "info", "scan")
    dlg.find_input.setText("Files: 6")
    assert not dlg.log_view.isRowHidden(0)
    dlg.find_input.setText("nomatch")
    assert dlg.log_view.isRowHidden(0)


def test_windows_path_not_expanded(make_dialog):
    dlg = make_dialog()
    dlg.append_message("2026-11-16 16:06:53 INFO: [queue] x G:\\EC\\ferrett\\n", "info", "queue")
    dlg.log_view.selectRow(0)
    assert _message(dlg) == "x G:\\EC\\ferrett\\n"


def test_file_line_with_details_parsed(make_dialog):
    dlg = make_dialog(initial_text=LIVE)
    assert dlg.log_view.rowCount() == 1
    assert _message(dlg) == "Scan: ✓ #2497 n ▸"


def test_live_row_insert_keeps_expansion_on_the_right_row(make_dialog):
    dlg = make_dialog()
    dlg.append_message(LIVE, "info", "scan")
    dlg.log_view.selectRow(0)
    dlg.append_message("2026-11-16 16:07:00 INFO: [queue] later line", "info", "queue")
    dlg.log_view.clearSelection()
    texts = [_message(dlg, r) for r in range(dlg.log_view.rowCount())]
    assert "Scan: ✓ #2497 n ▸" in texts
    assert not any("▾" in t for t in texts)


def test_copy_gives_full_entry(make_dialog):
    dlg = make_dialog()
    dlg.append_message(LIVE, "info", "scan")
    dlg.log_view.selectRow(0)
    dlg.log_view.copy_selected_rows()
    copied = QApplication.clipboard().text()
    assert "Scan: ✓ #2497 n\nFiles: 6" in copied
    assert "▾" not in copied and "▸" not in copied


def test_append_from_worker_thread(qtbot, make_dialog):
    dlg = make_dialog()
    t = threading.Thread(target=dlg.append_message, args=(LIVE, "info", "scan"))
    t.start()
    t.join()
    qtbot.waitUntil(lambda: dlg.log_view.rowCount() == 1)
    assert _message(dlg) == "Scan: ✓ #2497 n ▸"


def test_selecting_plain_row_still_resizes_to_show_it(make_dialog):
    from unittest.mock import patch as _patch
    dlg = make_dialog()
    dlg.append_message("2026-11-16 16:06:53 INFO: [queue] " + "long text " * 40, "info", "queue")
    with _patch.object(dlg.log_view, 'resizeRowToContents') as resize:
        dlg.log_view.selectRow(0)
    resize.assert_called_with(0)
