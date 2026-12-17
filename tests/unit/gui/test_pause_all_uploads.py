"""Pause All goes through QueueManager.update_item_status so it is saved."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

import pytest

from src.gui.gallery_queue_controller import GalleryQueueController

pytestmark = pytest.mark.unit


def _setup(statuses):
    mw = Mock()
    mw.queue_manager = MagicMock()
    items = [SimpleNamespace(path=f"C:\\g\\{i}", status=s) for i, s in enumerate(statuses)]
    mw._get_current_tab_items.return_value = items
    return GalleryQueueController(mw), mw, items


def test_pause_all_goes_through_update_item_status():
    controller, mw, items = _setup(["queued", "ready", "queued"])
    with patch("src.gui.gallery_queue_controller.QTimer"):
        controller.pause_all_uploads()
    mw.queue_manager.batch_updates.assert_called_once()
    assert mw.queue_manager.update_item_status.call_args_list == [
        call(items[0].path, "ready", only_if="queued"),
        call(items[2].path, "ready", only_if="queued"),
    ]


def test_pause_all_counts_only_changed():
    controller, mw, items = _setup(["queued", "queued"])
    mw.queue_manager.update_item_status.side_effect = [False, True]
    with patch("src.gui.gallery_queue_controller.QTimer"), \
            patch("src.gui.gallery_queue_controller.log") as mock_log:
        controller.pause_all_uploads()
    assert any("Reset 1 queued item(s) to Ready" in str(c.args[0]) for c in mock_log.call_args_list)
    mw._update_specific_gallery_display.assert_called_once_with(items[1].path)
