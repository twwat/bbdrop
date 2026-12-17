"""Tests that the controller wires load/save through to the cache store."""
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QObject
from src.network.file_manager.client import FileInfo, FileListResult


def _make_controller(monkeypatch=None):
    """Construct a FileManagerController with fully mocked dialog and worker.

    ``super().__init__(dialog)`` passes the dialog as a Qt parent, which
    rejects a plain MagicMock.  We sidestep this by patching QObject.__init__
    to a no-op for the duration of construction.
    """
    from src.gui.file_manager_controller import FileManagerController

    dialog = MagicMock()
    dialog.file_list = MagicMock()
    dialog.folder_tree = MagicMock()
    dialog.toolbar = MagicMock()
    dialog.parent.return_value = None
    dialog.reapply_filter = MagicMock()

    with patch("src.gui.file_manager_controller.FileManagerWorker"), \
         patch.object(QObject, "__init__", lambda self, *a, **kw: None):
        c = FileManagerController.__new__(FileManagerController)
        FileManagerController.__init__(c, dialog)

    return c


def test_on_files_loaded_calls_cache_store_save(qtbot, monkeypatch):
    """When the worker emits files_loaded, the controller writes through to SQLite."""
    c = _make_controller()

    c._current_host = "rapidgator"
    c._current_folder = "/"
    c._in_trash = False

    # Register a pending request so _on_files_loaded knows where the
    # response belongs.
    op_id = "op1"
    c._pending_file_folders[op_id] = ("rapidgator", "/", 1)

    result = FileListResult(files=[], total=0, page=1, per_page=100)

    save_spy = MagicMock()
    monkeypatch.setattr("src.gui.file_manager_cache_store.save", save_spy)

    c._on_files_loaded(op_id, result)

    assert save_spy.called, "cache_store.save should be called after files_loaded"
    called_host, called_folder, called_result, called_ts = save_spy.call_args[0]
    assert called_host == "rapidgator"
    assert called_folder == "/"
    assert called_result is result
    assert isinstance(called_ts, float)


def test_set_host_warms_file_cache_from_store(qtbot, monkeypatch):
    """set_host should pre-fill _file_cache from persistent storage."""
    from src.network.file_manager.client import FileManagerCapabilities

    c = _make_controller()

    # Stub out the probe so set_host reaches the warm-then-load stage.
    monkeypatch.setattr(c, "_probe_host",
                        lambda h: (FileManagerCapabilities(), None))
    monkeypatch.setattr(c, "_load_files", lambda: None)
    monkeypatch.setattr(c, "_load_folder_tree", lambda p: None)
    monkeypatch.setattr(c, "_load_account_info", lambda: None)

    cached_result = FileListResult(files=[], total=0, page=1, per_page=100)
    load_all_spy = MagicMock(return_value={"/": (cached_result, 1234.0)})
    monkeypatch.setattr("src.gui.file_manager_cache_store.load_all", load_all_spy)

    c.set_host("rapidgator")

    load_all_spy.assert_called_once_with("rapidgator")
    # Persistent cache stores page 1 only; the warm-start keys in-memory
    # entries at page=1 so the first render hits the cache.
    assert ("rapidgator", "/", 1) in c._file_cache
    result, ts = c._file_cache[("rapidgator", "/", 1)]
    assert result is cached_result
    assert ts == 1234.0


def test_on_files_loaded_populates_gallery_map_before_set_files(qtbot, monkeypatch):
    """Controller looks up gallery names for the result and passes them to
    the file list widget before rendering."""
    c = _make_controller()

    c._current_host = "rapidgator"
    c._current_folder = "/"
    c._in_trash = False

    op_id = "opG"
    c._pending_file_folders[op_id] = ("rapidgator", "/", 1)

    fi1 = FileInfo(id="abc123", name="x.zip", is_folder=False)
    fi2 = FileInfo(id="folder1", name="pics", is_folder=True)
    result = FileListResult(files=[fi1, fi2], total=2, page=1, per_page=100)

    # Make save a no-op so the test is not coupled to filesystem.
    monkeypatch.setattr("src.gui.file_manager_cache_store.save", lambda *a, **k: None)

    # lookup returns the gallery name for abc123 only.
    lookup_spy = MagicMock(return_value={"abc123": "My Gallery"})
    monkeypatch.setattr("src.gui.file_manager_cache_store.lookup_galleries", lookup_spy)

    c._on_files_loaded(op_id, result)

    # Lookup only asked about non-folder ids.
    lookup_spy.assert_called_once()
    called_host, called_ids = lookup_spy.call_args[0]
    assert called_host == "rapidgator"
    assert set(called_ids) == {"abc123"}   # folder id excluded

    # set_gallery_map received the mapping before set_files was called.
    c._dialog.file_list.set_gallery_map.assert_called_once_with({"abc123": "My Gallery"})

    # Ordering: set_gallery_map must come before set_files.
    gm_idx = next(i for i, call in enumerate(c._dialog.file_list.mock_calls)
                  if call[0] == "set_gallery_map")
    sf_idx = next(i for i, call in enumerate(c._dialog.file_list.mock_calls)
                  if call[0] == "set_files")
    assert gm_idx < sf_idx, "set_gallery_map must be called before set_files"


def test_load_files_cached_path_populates_gallery_map(qtbot, monkeypatch):
    """When _load_files renders from cache, the Gallery column must still be populated.

    Regression guard for the integration gap where warm-start rendered instantly
    but with a blank Gallery column until the background fetch completed.
    """
    c = _make_controller()

    c._current_host = "rapidgator"
    c._current_folder = "/"
    c._in_trash = False

    # Seed the in-memory cache so _load_files hits the cached branch.
    fi = FileInfo(id="abc123", name="x.zip", is_folder=False)
    result = FileListResult(files=[fi], total=1, page=1, per_page=100)
    import time
    # _load_files uses _current_page (defaults to 1) as part of the key.
    c._file_cache[("rapidgator", "/", 1)] = (result, time.time())

    lookup_spy = MagicMock(return_value={"abc123": "My Gallery"})
    monkeypatch.setattr("src.gui.file_manager_cache_store.lookup_galleries", lookup_spy)

    c._load_files()

    lookup_spy.assert_called_once()
    called_host, called_ids = lookup_spy.call_args[0]
    assert called_host == "rapidgator"
    assert list(called_ids) == ["abc123"]
    c._dialog.file_list.set_gallery_map.assert_called_once_with({"abc123": "My Gallery"})
    # set_gallery_map must precede set_files.
    gm_idx = next(i for i, call in enumerate(c._dialog.file_list.mock_calls)
                  if call[0] == "set_gallery_map")
    sf_idx = next(i for i, call in enumerate(c._dialog.file_list.mock_calls)
                  if call[0] == "set_files")
    assert gm_idx < sf_idx


def _batch_status(result, action="delete"):
    c = _make_controller()
    c.refresh = MagicMock()
    c._pending_ops["op1"] = action
    c._on_operation_complete("op1", result)
    return c._dialog.show_status.call_args


def test_status_line_appends_batch_message(qtbot):
    from src.network.file_manager.client import BatchResult
    from src.network.hosts.onefichier import TRASH_NOTE
    args, kwargs = _batch_status(BatchResult(["a"], message=TRASH_NOTE))
    assert args[0] == f"1 item(s) deleted \u2014 {TRASH_NOTE}"
    assert args[0].startswith("1 item(s) deleted \u2014 moved to 1fichier's Trash")


def test_status_line_unchanged_without_batch_message(qtbot):
    from src.network.file_manager.client import BatchResult
    args, kwargs = _batch_status(BatchResult(["a", "b"]))
    assert args[0] == "2 item(s) deleted"


def _controller_in_folder(folder):
    c = _make_controller()
    c._current_folder = folder
    c._submit = MagicMock()
    c._dialog.file_list.get_selected_files.return_value = [
        FileInfo(id="abc", name="a.jpg", is_folder=False)]
    return c


def test_delete_submission_carries_the_open_folder():
    from PyQt6.QtWidgets import QMessageBox
    c = _controller_in_folder("123")
    with patch("src.gui.file_manager_controller.QMessageBox.question",
               return_value=QMessageBox.StandardButton.Yes):
        c.delete_selected()
    c._submit.assert_called_once_with("delete", {"item_ids": ["abc"], "folder_id": "123"})


def test_move_submissions_carry_the_open_folder():
    c = _controller_in_folder("123")
    with patch("src.gui.file_manager_controller.QInputDialog.getText",
               return_value=("9", True)):
        c.move_selected()
    c.on_files_dropped("9")
    assert [call.args[1] for call in c._submit.call_args_list] == [
        {"item_ids": ["abc"], "dest_folder_id": "9", "folder_id": "123"}] * 2
