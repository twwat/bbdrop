#!/usr/bin/env python3
"""
Unit tests for FileHostController - file host upload operations.
"""

import pytest
from unittest.mock import Mock, patch, MagicMock

from PyQt6.QtCore import QMutex, Qt

from src.gui.file_host_controller import FileHostController
from src.storage.queue_manager import GalleryQueueItem


class TestFileHostControllerConstruction:
    """Test suite for FileHostController construction."""

    @pytest.fixture
    def mock_main_window(self):
        """Create a mock main window with required attributes."""
        mw = Mock()
        mw.queue_manager = Mock()
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.items = {}
        mw.queue_manager.store = Mock()
        mw.gallery_table = Mock()
        mw.path_to_row = {}
        mw.row_to_path = {}
        mw.worker_signal_handler = Mock()
        mw._file_host_startup_complete = False
        mw._scan_status_cache = {}
        mw._file_host_uploads_cache = {}
        mw.gallery_queue_controller = Mock()
        return mw

    def test_construction_with_mock_main_window(self, mock_main_window):
        """Verify controller can be constructed with a mock main window."""
        controller = FileHostController(mock_main_window)
        assert controller._main_window is mock_main_window

    def test_controller_initializes_db_id_to_path_cache(self, mock_main_window):
        """Verify controller initializes an empty _db_id_to_path cache."""
        controller = FileHostController(mock_main_window)
        assert controller._db_id_to_path == {}


class TestStartUploadForItem:
    """Test suite for start_upload_for_item method."""

    @pytest.fixture
    def mock_main_window(self):
        """Create a mock main window with required attributes."""
        mw = Mock()
        mw.queue_manager = Mock()
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.items = {}
        mw.queue_manager.store = Mock()
        mw._update_specific_gallery_display = Mock()
        return mw

    @pytest.fixture
    def controller(self, mock_main_window):
        """Create controller with mocked main window."""
        return FileHostController(mock_main_window)

    def test_starts_ready_item(self, controller, mock_main_window):
        """Verify start_upload_for_item starts a ready item and returns True."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "ready"
        mock_main_window.queue_manager.get_item.return_value = item
        mock_main_window.queue_manager.start_item.return_value = True

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is True
        mock_main_window.queue_manager.start_item.assert_called_once_with("/test/gallery")
        mock_main_window._update_specific_gallery_display.assert_called_once_with("/test/gallery")

    def test_starts_paused_item(self, controller, mock_main_window):
        """Verify start_upload_for_item starts a paused item."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "paused"
        mock_main_window.queue_manager.get_item.return_value = item
        mock_main_window.queue_manager.start_item.return_value = True

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is True

    def test_starts_incomplete_item(self, controller, mock_main_window):
        """Verify start_upload_for_item starts an incomplete item."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "incomplete"
        mock_main_window.queue_manager.get_item.return_value = item
        mock_main_window.queue_manager.start_item.return_value = True

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is True

    def test_starts_upload_failed_item(self, controller, mock_main_window):
        """Verify start_upload_for_item starts an upload_failed item."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "upload_failed"
        mock_main_window.queue_manager.get_item.return_value = item
        mock_main_window.queue_manager.start_item.return_value = True

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is True

    def test_rejects_uploading_item(self, controller, mock_main_window):
        """Verify start_upload_for_item rejects an uploading item."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "uploading"
        mock_main_window.queue_manager.get_item.return_value = item

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is False
        mock_main_window.queue_manager.start_item.assert_not_called()

    def test_rejects_completed_item(self, controller, mock_main_window):
        """Verify start_upload_for_item rejects a completed item."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "completed"
        mock_main_window.queue_manager.get_item.return_value = item

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is False

    def test_returns_false_for_missing_item(self, controller, mock_main_window):
        """Verify start_upload_for_item returns False for non-existent item."""
        mock_main_window.queue_manager.get_item.return_value = None

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/nonexistent/gallery")

        assert result is False

    def test_returns_false_when_start_fails(self, controller, mock_main_window):
        """Verify start_upload_for_item returns False when queue_manager.start_item fails."""
        item = GalleryQueueItem(path="/test/gallery")
        item.status = "ready"
        mock_main_window.queue_manager.get_item.return_value = item
        mock_main_window.queue_manager.start_item.return_value = False

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is False

    def test_handles_exception_gracefully(self, controller, mock_main_window):
        """Verify start_upload_for_item handles exceptions and returns False."""
        mock_main_window.queue_manager.get_item.side_effect = Exception("DB error")

        with patch('src.gui.file_host_controller.log'):
            result = controller.start_upload_for_item("/test/gallery")

        assert result is False


class TestRefreshFileHostWidgetsForDbId:
    """Test suite for _refresh_file_host_widgets_for_db_id method."""

    @pytest.fixture
    def mock_main_window(self):
        """Create a mock main window with required attributes."""
        mw = Mock()
        mw.queue_manager = Mock()
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.items = {}
        mw.queue_manager.store = Mock()
        mw.gallery_table = Mock()
        mw.path_to_row = {}
        mw.row_to_path = {}
        mw._file_host_uploads_cache = {}
        return mw

    @pytest.fixture
    def controller(self, mock_main_window):
        """Create controller with mocked main window."""
        return FileHostController(mock_main_window)

    def test_skips_unknown_db_id_without_crashing(self, controller, mock_main_window):
        """Verify _refresh_file_host_widgets_for_db_id handles unknown db_id gracefully."""
        mock_main_window.queue_manager.get_all_items.return_value = []

        with patch('src.gui.file_host_controller.log'):
            # Should not raise
            controller._refresh_file_host_widgets_for_db_id(99999)

    def test_skips_when_path_not_in_table(self, controller, mock_main_window):
        """Verify method exits when path has no corresponding table row."""
        # Cache a path for the db_id
        controller._db_id_to_path[42] = "/test/gallery"
        mock_main_window.path_to_row = {}  # No row mapping

        with patch('src.gui.file_host_controller.log'):
            controller._refresh_file_host_widgets_for_db_id(42)

        # Should not crash, should not call get_file_host_uploads
        mock_main_window.queue_manager.store.get_file_host_uploads.assert_not_called()

    def test_uses_cached_path(self, controller, mock_main_window):
        """Verify method uses cached db_id -> path mapping."""
        controller._db_id_to_path[10] = "/cached/gallery"
        mock_main_window.path_to_row = {"/cached/gallery": 0}

        # Mock table item
        mock_item = Mock()
        mock_main_window.gallery_table.table.item.return_value = mock_item
        mock_main_window.queue_manager.store.get_file_host_uploads.return_value = []

        with patch('src.gui.file_host_controller.log'):
            controller._refresh_file_host_widgets_for_db_id(10)

        mock_main_window.queue_manager.store.get_file_host_uploads.assert_called_once_with("/cached/gallery")

    def test_falls_back_to_queue_search_on_cache_miss(self, controller, mock_main_window):
        """Verify method searches queue items when db_id not in cache."""
        item = GalleryQueueItem(path="/found/gallery")
        item.db_id = 7
        mock_main_window.queue_manager.get_all_items.return_value = [item]
        mock_main_window.path_to_row = {"/found/gallery": 1}

        mock_table_item = Mock()
        mock_main_window.gallery_table.table.item.return_value = mock_table_item
        mock_main_window.queue_manager.store.get_file_host_uploads.return_value = []

        with patch('src.gui.file_host_controller.log'):
            controller._refresh_file_host_widgets_for_db_id(7)

        # Should have cached the path
        assert controller._db_id_to_path[7] == "/found/gallery"


class TestHandleActionButton:
    """Test suite for _handle_action_button method."""

    @pytest.fixture
    def mock_main_window(self):
        """Create a mock main window with required attributes."""
        mw = Mock()
        mw.start_single_item = Mock()
        mw.gallery_queue_controller = Mock()
        mw.view_bbcode_files = Mock()
        mw._show_error_details = Mock()
        return mw

    @pytest.fixture
    def controller(self, mock_main_window):
        """Create controller with mocked main window."""
        return FileHostController(mock_main_window)

    def test_start_action(self, controller, mock_main_window):
        """Verify 'start' action delegates to start_single_item."""
        controller._handle_action_button("/test", "start")
        mock_main_window.start_single_item.assert_called_once_with("/test")

    def test_stop_action(self, controller, mock_main_window):
        """Verify 'stop' action delegates to gallery_queue_controller.stop_gallery."""
        controller._handle_action_button("/test", "stop")
        mock_main_window.gallery_queue_controller.stop_gallery.assert_called_once_with("/test")

    def test_cancel_action(self, controller, mock_main_window):
        """Verify 'cancel' action delegates to gallery_queue_controller.cancel_gallery."""
        controller._handle_action_button("/test", "cancel")
        mock_main_window.gallery_queue_controller.cancel_gallery.assert_called_once_with("/test")

    def test_view_action(self, controller, mock_main_window):
        """Verify 'view' action delegates to view_bbcode_files."""
        controller._handle_action_button("/test", "view")
        mock_main_window.view_bbcode_files.assert_called_once_with("/test")

    def test_view_error_action(self, controller, mock_main_window):
        """Verify 'view_error' action delegates to _show_error_details."""
        controller._handle_action_button("/test", "view_error")
        mock_main_window._show_error_details.assert_called_once_with("/test")


class TestOnFileHostsEnabledChanged:
    """Test suite for _on_file_hosts_enabled_changed method."""

    @pytest.fixture
    def mock_main_window(self):
        mw = Mock()
        mw.queue_manager = Mock()
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.items = {}
        mw.queue_manager.store = Mock()
        mw.gallery_table = Mock()
        mw.gallery_table.table = Mock()
        mw.path_to_row = {}
        mw.row_to_path = {}
        mw.worker_signal_handler = Mock()
        mw._file_host_startup_complete = False
        return mw

    @pytest.fixture
    def controller(self, mock_main_window):
        return FileHostController(mock_main_window)

    def test_skips_during_startup(self, controller, mock_main_window):
        """Verify _on_file_hosts_enabled_changed skips when startup not complete."""
        mock_main_window._file_host_startup_complete = False

        with patch('src.gui.file_host_controller.log'):
            controller._on_file_hosts_enabled_changed(["host1", "host2"])

        # Should not touch queue_manager or gallery_table since startup not complete
        mock_main_window.queue_manager.get_all_items.assert_not_called()

    def test_refreshes_after_startup(self, controller, mock_main_window):
        """Verify _on_file_hosts_enabled_changed refreshes widgets after startup."""
        mock_main_window._file_host_startup_complete = True
        mock_main_window.queue_manager.get_all_items.return_value = []
        mock_main_window.gallery_table.rowCount.return_value = 0

        with patch('src.gui.file_host_controller.log'):
            controller._on_file_hosts_enabled_changed(["host1"])

        mock_main_window.worker_signal_handler._on_enabled_workers_changed.assert_called_once_with(["host1"])
        mock_main_window.queue_manager.get_all_items.assert_called_once()


class TestQueueFileHostUpload:
    """Test suite for _queue_file_host_upload method."""

    @pytest.fixture
    def mock_main_window(self):
        mw = Mock()
        mw.queue_manager = Mock()
        mw.queue_manager.store = Mock()
        mw.queue_manager.store.add_file_host_upload.return_value = 42
        mw._update_specific_gallery_display = Mock()
        return mw

    @pytest.fixture
    def controller(self, mock_main_window):
        return FileHostController(mock_main_window)

    @patch('os.path.exists', return_value=True)
    def test_calls_store_add_file_host_upload(self, mock_exists, controller, mock_main_window):
        """Verify _queue_file_host_upload calls store.add_file_host_upload."""
        host = Mock()
        host.name = "Filedot"
        mock_config = Mock()
        mock_config.get_host.return_value = host

        with patch('src.gui.file_host_controller.log'), \
             patch('src.core.file_host_config.get_config_manager', return_value=mock_config), \
             patch('PyQt6.QtWidgets.QMessageBox'):
            controller._queue_file_host_upload("/test/gallery", "filedot", "Filedot")

        mock_main_window.queue_manager.store.add_file_host_upload.assert_called_once_with(
            gallery_path="/test/gallery",
            host_name="filedot",
            status='pending'
        )
        mock_main_window._update_specific_gallery_display.assert_called_once_with("/test/gallery")

    @patch('os.path.exists', return_value=True)
    def test_skips_when_host_config_not_found(self, mock_exists, controller, mock_main_window):
        """Verify _queue_file_host_upload shows warning when host config not found."""
        mock_config = Mock()
        mock_config.get_host.return_value = None

        with patch('src.gui.file_host_controller.log'), \
             patch('src.core.file_host_config.get_config_manager', return_value=mock_config), \
             patch('PyQt6.QtWidgets.QMessageBox') as MockMsgBox:
            controller._queue_file_host_upload("/test/gallery", "unknown_host", "Unknown")

        MockMsgBox.warning.assert_called_once()
        mock_main_window.queue_manager.store.add_file_host_upload.assert_not_called()

    @pytest.mark.parametrize("kwargs, box_shown", [({}, True), ({'quiet': False}, True), ({'quiet': True}, False)])
    @patch('os.path.exists', return_value=True)
    def test_quiet_skips_the_queued_message_box(self, mock_exists, controller, mock_main_window,
                                                kwargs, box_shown):
        host = Mock()
        host.name = "Filedot"
        mock_config = Mock()
        mock_config.get_host.return_value = host

        with patch('src.gui.file_host_controller.log'), \
             patch('src.core.file_host_config.get_config_manager', return_value=mock_config), \
             patch('PyQt6.QtWidgets.QMessageBox') as MockMsgBox:
            controller._queue_file_host_upload("/test/gallery", "filedot", "Filedot", **kwargs)

        assert MockMsgBox.information.called is box_shown
        # Quiet or not, the upload is queued
        mock_main_window.queue_manager.store.add_file_host_upload.assert_called_once()

    @patch('os.path.exists', return_value=True)
    def test_returns_true_when_it_queued(self, mock_exists, controller, mock_main_window):
        host = Mock()
        host.name = "Filedot"
        cfg = Mock()
        cfg.get_host.return_value = host
        with patch('src.gui.file_host_controller.log'),              patch('src.core.file_host_config.get_config_manager', return_value=cfg),              patch('PyQt6.QtWidgets.QMessageBox'):
            assert controller._queue_file_host_upload("/test/gallery", "filedot", "Filedot", quiet=True) is True

    @patch('os.path.exists', return_value=True)
    def test_returns_false_for_an_unknown_host(self, mock_exists, controller, mock_main_window):
        cfg = Mock()
        cfg.get_host.return_value = None
        with patch('src.gui.file_host_controller.log'),              patch('src.core.file_host_config.get_config_manager', return_value=cfg),              patch('PyQt6.QtWidgets.QMessageBox'):
            assert controller._queue_file_host_upload("/test/gallery", "nope", "Nope") is False
        mock_main_window.queue_manager.store.add_file_host_upload.assert_not_called()

    @patch('os.path.exists', return_value=False)
    def test_returns_false_when_the_folder_is_missing_and_not_relocated(self, mock_exists, controller,
                                                                        mock_main_window):
        with patch.object(controller, '_handle_missing_gallery_folder', return_value=None):
            assert controller._queue_file_host_upload("/test/gallery", "filedot", "Filedot") is False
        mock_main_window.queue_manager.store.add_file_host_upload.assert_not_called()

    def _queue(self, controller, host_display="Filedot"):
        host = Mock()
        host.name = host_display
        cfg = Mock()
        cfg.get_host.return_value = host
        with patch('src.gui.file_host_controller.log') as mock_log, \
             patch('src.core.file_host_config.get_config_manager', return_value=cfg), \
             patch('PyQt6.QtWidgets.QMessageBox'):
            controller._queue_file_host_upload("/test/gallery", "filedot", host_display)
        return mock_log

    @patch('os.path.exists', return_value=True)
    def test_logs_single_queued_line(self, mock_exists, controller, mock_main_window):
        with patch.object(controller, '_describe_queued_upload', return_value="'Set.zip'"):
            mock_log = self._queue(controller)

        messages = [c.args[0] for c in mock_log.call_args_list]
        assert messages == ["Filedot: Queued 'Set.zip' (upload_id=42)"]

    def test_describe_predicts_name_when_not_cached(self, controller, mock_main_window):
        mock_main_window.queue_manager.store.get_pending_file_host_uploads.return_value = [
            {'id': 41, 'gallery_fk': 1, 'gallery_name': 'Other'},
            {'id': 42, 'gallery_fk': 2328, 'gallery_name': 'Nubiles (Vivi) Set'},
        ]
        am = Mock()
        am.predict_archive_name.return_value = "Nubiles Vivi Set.zip"
        am.get_cached_paths.return_value = []
        with patch('src.utils.archive_manager.get_archive_manager', return_value=am), \
             patch('src.utils.paths.load_user_defaults', return_value={'archive_format': 'zip'}):
            desc = controller._describe_queued_upload("/test/gallery", "filedot", 42)

        assert desc == "'Nubiles Vivi Set.zip'"
        am.predict_archive_name.assert_called_once_with(2328, 'Nubiles (Vivi) Set', 'zip')
        am.get_cached_paths.assert_called_once_with(2328)

    def test_describe_uses_cached_file_name_and_total_size(self, controller, mock_main_window, tmp_path):
        """A cached archive is what the worker will send, whatever the prediction says."""
        from src.utils.format_utils import format_binary_size
        part1 = tmp_path / "bbdrop_2328_Set.z01"
        part1.write_bytes(b"x" * 3000)
        final = tmp_path / "bbdrop_2328_Set.zip"
        final.write_bytes(b"x" * 1000)
        mock_main_window.queue_manager.store.get_pending_file_host_uploads.return_value = [
            {'id': 42, 'gallery_fk': 2328, 'gallery_name': 'Set'},
        ]
        am = Mock()
        am.predict_archive_name.return_value = "Predicted.7z"
        am.get_cached_paths.return_value = [part1, final]
        with patch('src.utils.archive_manager.get_archive_manager', return_value=am), \
             patch('src.utils.paths.load_user_defaults', return_value={}):
            desc = controller._describe_queued_upload("/test/gallery", "filedot", 42)

        assert desc == f"'Set.z01' ({format_binary_size(4000)})"

    def test_describe_single_file_uses_its_name_and_size(self, controller, tmp_path):
        from src.utils.format_utils import format_binary_size
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"x" * 2048)

        desc = controller._describe_queued_upload(str(video), "filedot", 42)

        assert desc == f"'clip.mp4' ({format_binary_size(2048)})"

    def test_describe_falls_back_to_folder_name_on_error(self, controller, mock_main_window):
        mock_main_window.queue_manager.store.get_pending_file_host_uploads.side_effect = \
            RuntimeError("db locked")

        with patch('src.gui.file_host_controller.log'):
            desc = controller._describe_queued_upload("/test/My Gallery", "filedot", 42)

        assert desc == "'My Gallery'"

    def test_describe_falls_back_when_row_not_found(self, controller, mock_main_window):
        mock_main_window.queue_manager.store.get_pending_file_host_uploads.return_value = []

        desc = controller._describe_queued_upload("/test/My Gallery", "filedot", 42)

        assert desc == "'My Gallery'"


class TestRefreshFileHostWidgetsErrorHandling:
    """Test suite for error handling in _refresh_file_host_widgets_for_db_id."""

    @pytest.fixture
    def mock_main_window(self):
        """Create a mock main window with required attributes."""
        mw = Mock()
        mw.queue_manager = Mock()
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.items = {}
        mw.queue_manager.store = Mock()
        mw.gallery_table = Mock()
        mw.path_to_row = {"/test/gallery": 0}
        mw.row_to_path = {0: "/test/gallery"}
        mw._file_host_uploads_cache = {}
        return mw

    @pytest.fixture
    def controller(self, mock_main_window):
        """Create controller with mocked main window."""
        return FileHostController(mock_main_window)

    def test_logs_error_level_on_get_file_host_uploads_exception(self, controller, mock_main_window):
        """Verify that when get_file_host_uploads raises, log is called at level='error'."""
        # Setup cache hit
        controller._db_id_to_path[42] = "/test/gallery"

        # Mock table item to return a valid item
        mock_table_item = Mock()
        mock_main_window.gallery_table.table.item.return_value = mock_table_item

        # Make store.get_file_host_uploads raise an exception
        mock_main_window.queue_manager.store.get_file_host_uploads.side_effect = Exception("DB connection failed")

        # Patch the log function to capture calls
        with patch('src.gui.file_host_controller.log') as mock_log:
            controller._refresh_file_host_widgets_for_db_id(42)

            # Verify log was called at level="error" (not "warning")
            # The call should be for "Failed to load file host uploads: ..."
            log_calls = mock_log.call_args_list
            # Find the call with level="error"
            error_log_found = any(
                call[1].get('level') == 'error' for call in log_calls
                if 'Failed to load' in str(call[0])
            )
            assert error_log_found, f"Expected log call with level='error', got: {log_calls}"
