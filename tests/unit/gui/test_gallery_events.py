"""Tests for the gallery event hub and its first emitters."""

from unittest.mock import Mock, patch

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QMutex, QObject

from src.gui.gallery_events import get_gallery_events
from src.gui.gallery_table_controller import GalleryTableController
from src.gui.upload_lifecycle_handler import UploadLifecycleHandler
from src.storage.queue_manager import GalleryQueueItem, QueueManager

pytestmark = pytest.mark.unit

PATH = "C:/galleries/one"


def _controller_window():
    mw = Mock()
    mw.queue_manager = Mock(spec=QueueManager)
    mw.queue_manager.mutex = QMutex()
    mw.queue_manager.items = {}
    mw.queue_manager.store = Mock()
    mw.path_to_row = {}
    mw.row_to_path = {}
    mw._path_mapping_mutex = QMutex()
    return mw


def test_display_update_emits_gallery_changed(qtbot):
    mw = _controller_window()
    mw.queue_manager.get_item.return_value = GalleryQueueItem(path=PATH)
    controller = GalleryTableController(mw)

    # Path not in path_to_row: the emit must still happen (hidden-tab case).
    # The retry timer it schedules is stopped by patching QTimer.singleShot.
    with patch("src.gui.gallery_table_controller.QTimer.singleShot"):
        with qtbot.waitSignal(get_gallery_events().gallery_changed, timeout=1000) as blocker:
            controller._update_specific_gallery_display(PATH)

    assert blocker.args == [PATH]


def test_display_update_without_item_emits_nothing(qtbot):
    mw = _controller_window()
    mw.queue_manager.get_item.return_value = None
    controller = GalleryTableController(mw)

    with qtbot.assertNotEmitted(get_gallery_events().gallery_changed):
        controller._update_specific_gallery_display(PATH)


def test_image_host_change_emits_gallery_changed(qtbot):
    mw = _controller_window()
    changed = GalleryQueueItem(path=PATH, status="ready")
    skipped = GalleryQueueItem(path="C:/galleries/two", status="uploading")
    mw.queue_manager.items = {PATH: changed, skipped.path: skipped}
    mw.queue_manager.get_item.side_effect = lambda p: mw.queue_manager.items.get(p)
    mw.queue_manager.store.update_item_image_host.return_value = True
    mw.gallery_table.table.rowCount.return_value = 0
    controller = GalleryTableController(mw)

    emitted = []
    get_gallery_events().gallery_changed.connect(emitted.append)

    with patch("src.core.image_host_config.get_image_host_config_manager"):
        controller.set_image_host_for_galleries([PATH, skipped.path], "imx")

    assert emitted == [PATH]


def test_image_host_change_emits_nothing_when_update_fails(qtbot):
    mw = _controller_window()
    mw.queue_manager.items = {PATH: GalleryQueueItem(path=PATH, status="ready")}
    mw.queue_manager.get_item.side_effect = lambda p: mw.queue_manager.items.get(p)
    mw.queue_manager.store.update_item_image_host.return_value = False
    controller = GalleryTableController(mw)

    with qtbot.assertNotEmitted(get_gallery_events().gallery_changed):
        controller.set_image_host_for_galleries([PATH], "imx")


def test_progress_emits_gallery_progress(qtbot):
    mw = Mock()
    mw.queue_manager = Mock(spec=QueueManager)
    mw.queue_manager.mutex = QMutex()
    mw.queue_manager.items = {PATH: GalleryQueueItem(path=PATH)}
    handler = UploadLifecycleHandler(mw)

    with qtbot.waitSignal(get_gallery_events().gallery_progress, timeout=1000) as blocker:
        handler.on_progress_updated(PATH, 3, 87, 3, "x.jpg")

    assert blocker.args == [PATH, 3, 87]


def test_hub_rebuilt_after_delete():
    hub = get_gallery_events()
    sip.delete(hub)

    rebuilt = get_gallery_events()

    assert rebuilt is not hub
    received = []
    rebuilt.scan_results_changed.connect(received.append)
    rebuilt.scan_results_changed.emit("")
    assert received == [""]


def test_hub_is_a_singleton():
    assert get_gallery_events() is get_gallery_events()
    assert isinstance(get_gallery_events(), QObject)
