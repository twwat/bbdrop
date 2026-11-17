"""CopyableLogListWidget shows one line per entry and opens details in place."""
import threading

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWidgets import QApplication

from src.gui.widgets.custom_widgets import CopyableLogListWidget
from src.utils.log_entry import SEP

pytestmark = pytest.mark.unit

ENTRY = f"16:06:53 Scan: ✓ #2497 n{SEP}Files: 6{SEP}Size: 10.80 MiB"


@pytest.fixture
def widget(qtbot):
    w = CopyableLogListWidget()
    qtbot.addWidget(w)
    w.resize(600, 300)
    w.show()
    return w


def _double_click(qtbot, w, row):
    rect = w.visualItemRect(w.item(row))
    qtbot.mouseDClick(w.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())


def test_collapsed_shows_first_line_and_marker(widget):
    widget.add_entry(ENTRY)
    assert widget.item(0).text() == "16:06:53 Scan: ✓ #2497 n ▸"


def test_entry_without_details_has_no_marker(widget):
    widget.add_entry("16:06:52 old line G:\\EC\\ferrett\\n")
    assert widget.item(0).text() == "16:06:52 old line G:\\EC\\ferrett\\n"


def test_double_click_toggles(qtbot, widget):
    widget.add_entry(ENTRY)
    _double_click(qtbot, widget, 0)
    assert widget.item(0).text() == (
        "16:06:53 Scan: ✓ #2497 n ▾\n         Files: 6\n         Size: 10.80 MiB")
    _double_click(qtbot, widget, 0)
    assert widget.item(0).text() == "16:06:53 Scan: ✓ #2497 n ▸"


def test_double_click_plain_row_emits_signal(qtbot, widget):
    widget.add_entry(ENTRY)
    widget.add_entry("16:07:00 plain")
    fired = []
    widget.plain_row_activated.connect(lambda: fired.append(1))
    _double_click(qtbot, widget, 0)          # plain row
    assert fired == [1]
    _double_click(qtbot, widget, 1)          # row with details
    assert fired == [1]


def test_double_click_empty_space_emits_nothing(qtbot, widget):
    widget.add_entry("16:07:00 plain")
    fired = []
    widget.plain_row_activated.connect(lambda: fired.append(1))
    qtbot.mouseDClick(widget.viewport(), Qt.MouseButton.LeftButton,
                      pos=QPoint(5, widget.viewport().height() - 5))
    assert fired == []


def test_copy_copies_full_entry_with_line_breaks(widget):
    widget.add_entry(ENTRY)
    widget.item(0).setSelected(True)
    widget.copy_selected_items()
    assert QApplication.clipboard().text() == "16:06:53 Scan: ✓ #2497 n\nFiles: 6\nSize: 10.80 MiB"


def test_max_rows_trims_oldest(widget):
    for i in range(3):
        widget.add_entry(f"16:00:0{i} line {i}", max_rows=2)
    assert widget.count() == 2
    assert widget.item(0).text() == "16:00:02 line 2"


def test_add_entry_from_worker_thread(qtbot, widget):
    t = threading.Thread(target=widget.add_entry, args=(ENTRY,))
    t.start()
    t.join()
    qtbot.waitUntil(lambda: widget.count() == 1)
    assert widget.item(0).text() == "16:06:53 Scan: ✓ #2497 n ▸"
