"""Adding several folders: one database call, and one message if the database fails."""

import os
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QMutex

from src.gui.gallery_queue_controller import GalleryQueueController
from src.storage.queue_manager import AddResult


@pytest.fixture
def mock_main_window():
    mw = Mock()
    mw.queue_manager = Mock()
    mw.queue_manager.mutex = QMutex()
    mw.queue_manager.items = {}
    mw.gallery_table = Mock()
    mw.gallery_table.current_tab = "Main"
    mw.template_combo = Mock()
    mw.template_combo.currentText.return_value = "default"
    mw._get_default_host = Mock(return_value="imx")
    mw._add_gallery_to_table = Mock()
    return mw


@pytest.fixture
def controller(mock_main_window):
    c = GalleryQueueController(mock_main_window)
    c._resolve_media_type = Mock(return_value="image")
    c._apply_media_type = Mock()
    return c


PATHS = [os.path.normpath(rf"C:\g\{i}") for i in range(30)]


@pytest.mark.unit
class TestBatchAdd:

    def test_many_folders_are_added_in_one_call(self, controller, mock_main_window):
        mock_main_window.queue_manager.add_items.return_value = AddResult(PATHS, None)
        with patch("src.gui.dialogs.duplicate_detection_dialogs.show_duplicate_detection_dialogs",
                   return_value=(PATHS, [])):
            controller._add_multiple_folders_with_duplicate_detection(PATHS)
        assert mock_main_window.queue_manager.add_items.call_count == 1
        assert not mock_main_window.queue_manager.add_item.called
        assert mock_main_window._add_gallery_to_table.call_count == 30

    def test_database_failure_shows_one_message(self, controller, mock_main_window):
        mock_main_window.queue_manager.add_items.return_value = AddResult([], "no answer from the database within 10 s")
        with patch("src.gui.dialogs.duplicate_detection_dialogs.show_duplicate_detection_dialogs",
                   return_value=(PATHS, [])), \
                patch("src.gui.gallery_queue_controller.QMessageBox.warning") as warning:
            controller._add_multiple_folders_with_duplicate_detection(PATHS)
        assert mock_main_window.queue_manager.add_items.call_count == 1
        assert warning.call_count == 1
        text = " ".join(str(a) for a in warning.call_args.args)
        assert "30" in text and "no answer from the database" in text

    def test_single_folder_database_failure_shows_a_message(self, controller, mock_main_window):
        mock_main_window.queue_manager.get_item.return_value = None
        mock_main_window._check_if_gallery_exists = Mock(return_value=[])
        mock_main_window.queue_manager.add_items.return_value = AddResult([], "disk I/O error")
        with patch("src.gui.gallery_queue_controller.QMessageBox.warning") as warning:
            controller._add_single_folder(PATHS[0])
        assert warning.call_count == 1 and "disk I/O error" in " ".join(str(a) for a in warning.call_args.args)
