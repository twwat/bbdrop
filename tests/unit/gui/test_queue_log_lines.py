"""Queue lines: an added gallery names its number; one line per removal."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QMutex

from src.gui.gallery_queue_controller import GalleryQueueController
from src.utils.log_entry import one_line, split_entry

pytestmark = pytest.mark.unit

P = "G:\\EC\\ferrett\\n"


def _item(path=P, number=2499, name="n", status="completed"):
    return SimpleNamespace(path=path, db_id=number, name=name, status=status, tab_name="Main",
                           template_name="default", image_host_id="imx")


@pytest.fixture
def mw():
    mw = Mock()
    mw.queue_manager = Mock()
    mw.queue_manager.mutex = QMutex()
    mw.queue_manager.items = {}
    mw._confirm_removal = Mock(return_value=True)
    mw._remove_galleries_batch = Mock(side_effect=lambda paths, callback=None: callback and callback())
    return mw


def _queue_lines(mock_log):
    return [split_entry(one_line(c.args[0])) for c in mock_log.call_args_list
            if c.kwargs.get("category") == "queue" and c.kwargs.get("level") != "debug"]


def test_add_logs_number_and_name(mw):
    controller = GalleryQueueController(mw)
    added = {}

    def add_items(paths, **kwargs):
        added[P] = _item()
        return SimpleNamespace(added=[P], error=None)
    mw.queue_manager.add_items.side_effect = add_items
    mw.queue_manager.get_item.side_effect = lambda p: added.get(p)
    mw._check_if_gallery_exists.return_value = []
    with patch('src.gui.gallery_queue_controller.log') as mock_log, \
            patch.object(controller, '_resolve_media_type', return_value="image"), \
            patch.object(controller, '_apply_media_type'):
        controller._add_single_folder(P)
    lines = _queue_lines(mock_log)
    assert [first for first, _ in lines] == ["Queue: ✓ #2499 n — added"]
    assert f"Folder: {P}" in lines[0][1]


def test_delete_one_logs_once(mw):
    controller = GalleryQueueController(mw)
    table = mw.gallery_table.table
    cell = Mock()
    cell.row.return_value = 0
    table.selectedItems.return_value = [cell]
    name_item = Mock()
    name_item.data.return_value = P
    name_item.text.return_value = "n"
    table.item.return_value = name_item
    mw.queue_manager.get_item.return_value = _item()
    mw.queue_manager.remove_items = Mock(return_value=[P])
    with patch('src.gui.gallery_queue_controller.log') as mock_log:
        controller.delete_selected_items()
    lines = _queue_lines(mock_log)
    assert [first for first, _ in lines] == ["Queue: ✓ #2499 n — removed"]
    assert not any("items from queue" in c.args[0] for c in mock_log.call_args_list)


def test_clear_several_logs_once(mw):
    controller = GalleryQueueController(mw)
    items = [_item(path=f"C:\\g\\{n}", number=i, name=n) for i, n in ((1, "a"), (2, "b"), (3, "c"))]
    mw._get_current_tab_items.return_value = items
    mw.queue_manager.remove_items = Mock(return_value=[it.path for it in items])
    with patch('src.gui.gallery_queue_controller.log') as mock_log:
        controller.clear_completed()
    lines = _queue_lines(mock_log)
    assert lines == [("Queue: ✓ 3 galleries removed", ["#1 a", "#2 b", "#3 c"])]
