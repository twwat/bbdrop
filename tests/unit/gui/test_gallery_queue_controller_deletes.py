"""Removing galleries: the database delete is queued before the table rows go,
and everything held in memory under a removed gallery's number is forgotten."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QMutex, QObject, pyqtSignal

from src.gui.gallery_queue_controller import GalleryQueueController
from src.gui.gallery_queue_controller import COL_NAME

P = r"C:\galleries\g1"


class _QM(QObject):
    galleries_removed = pyqtSignal(list)


@pytest.fixture
def order():
    return []


@pytest.fixture
def mock_main_window(order):
    mw = Mock()
    mw.queue_manager = Mock()
    mw.queue_manager.mutex = QMutex()
    mw.queue_manager.items = {}
    mw.queue_manager.store = Mock()
    mw.queue_manager.remove_items = Mock(side_effect=lambda paths: order.append("db") or [P])
    mw._confirm_removal = Mock(return_value=True)
    mw._remove_galleries_batch = Mock(side_effect=lambda paths, callback=None: order.append("table"))
    return mw


@pytest.fixture
def controller(mock_main_window):
    return GalleryQueueController(mock_main_window)


@pytest.mark.unit
class TestDeletesQueuedFirst:

    def test_clear_completed_queues_delete_before_table_removal(self, controller, mock_main_window, order):
        item = SimpleNamespace(path=P, status="completed")
        mock_main_window._get_current_tab_items.return_value = [item]
        controller.clear_completed()
        assert order == ["db", "table"]
        mock_main_window.queue_manager.remove_items.assert_called_once_with([P])

    def test_delete_selected_queues_delete_before_table_removal(self, controller, mock_main_window, order):
        table = mock_main_window.gallery_table.table
        cell = Mock()
        cell.row.return_value = 0
        table.selectedItems.return_value = [cell]
        name_item = Mock()
        name_item.data.return_value = P
        name_item.text.return_value = "g1"
        table.item.side_effect = lambda row, col: name_item if col == COL_NAME else None
        mock_main_window.queue_manager.get_item.return_value = SimpleNamespace(path=P, status="ready")
        controller.delete_selected_items()
        assert order == ["db", "table"]
        mock_main_window.queue_manager.remove_items.assert_called_once_with([P])


@pytest.mark.unit
class TestForgetRemovedNumbers:

    def test_file_host_controller_forgets_removed_numbers(self, qtbot):
        from src.gui.file_host_controller import FileHostController
        qm = _QM()
        mw = Mock()
        mw.queue_manager = qm
        am = Mock()
        threads = []
        am.forget_gallery.side_effect = lambda i: threads.append(threading.current_thread())
        with patch("src.gui.file_host_controller.get_archive_manager", return_value=am):
            fhc = FileHostController(mw)
            fhc._db_id_to_path.update({7: "a", 8: "b"})
            qm.galleries_removed.emit([7])
            qtbot.waitUntil(lambda: bool(threads), timeout=3000)
        assert fhc._db_id_to_path == {8: "b"}
        am.forget_gallery.assert_called_once_with(7)
        assert threads[0] is not threading.main_thread()

    def test_artifact_handler_forgets_removed_numbers_and_stops_regen(self, qtbot):
        from src.processing.artifact_handler import ArtifactHandler
        qm = _QM()
        handler = ArtifactHandler(qm, {7: "a", 8: "b"})
        try:
            handler.auto_regenerate_for_db_id(7, "a")
            timer = handler._pending_regen_timers[7]
            qm.galleries_removed.emit([7])
            assert 7 not in handler._db_id_to_path and 8 in handler._db_id_to_path
            assert 7 not in handler._pending_regen_timers
            assert not timer.isActive()
        finally:
            handler.shutdown()

    def test_artifact_handler_without_the_signal_still_builds(self):
        from src.processing.artifact_handler import ArtifactHandler
        handler = ArtifactHandler(SimpleNamespace(get_item=lambda p: None), {})
        handler.shutdown()


@pytest.mark.unit
class TestForgetWorker:

    def test_removals_reuse_one_worker_thread(self, qtbot):
        from src.gui.file_host_controller import FileHostController
        qm = _QM()
        mw = Mock()
        mw.queue_manager = qm
        am = Mock()
        threads = []
        am.forget_gallery.side_effect = lambda i: threads.append(threading.current_thread())
        with patch("src.gui.file_host_controller.get_archive_manager", return_value=am):
            fhc = FileHostController(mw)       # kept alive: its slot receives the signal
            for i in range(3):
                qm.galleries_removed.emit([i])
            qtbot.waitUntil(lambda: len(threads) == 3, timeout=3000)
        assert len({id(t) for t in threads}) == 1
        assert fhc._forget_queue is not None
