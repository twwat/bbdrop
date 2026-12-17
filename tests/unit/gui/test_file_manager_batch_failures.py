"""The file manager status line and log say which items failed and why."""
from unittest.mock import MagicMock, patch

from src.network.file_manager.client import BatchResult
from tests.unit.gui.test_file_manager_controller_persistence import _make_controller

LONG_ID = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def _complete(result, action="delete", host="keep2share"):
    c = _make_controller()
    c.refresh = MagicMock()
    c._current_host = host
    c._submit(action, {})
    op_id = next(iter(c._pending_ops))
    with patch("src.gui.file_manager_controller.log") as log:
        c._on_operation_complete(op_id, result)
    return c, log


def test_partial_failure_status_names_first_reason(qtbot):
    result = BatchResult(succeeded=["a"], failed=[
        ("b", "Keep2Share didn't delete it"), ("c", "x")])
    c, _ = _complete(result)
    c._dialog.show_status.assert_called_with(
        "1 succeeded, 2 failed \u2014 Keep2Share didn't delete it", error=True)
    c.refresh.assert_called_once()


def test_partial_failure_logs_every_failed_item_in_full(qtbot):
    result = BatchResult(succeeded=["a"], failed=[
        (LONG_ID, "Keep2Share didn't delete it"), ("c", "not found")])
    _, log = _complete(result)
    log.assert_called_once()
    msg = log.call_args.args[0]
    assert log.call_args.kwargs == {"level": "warning", "category": "file_manager"}
    assert "Keep2Share" in msg
    assert "2 of 3 not done" in msg
    assert "delete" in msg
    assert LONG_ID in msg and "Keep2Share didn't delete it" in msg
    assert "not found" in msg


def test_failure_log_names_the_submitting_host(qtbot):
    c = _make_controller()
    c.refresh = MagicMock()
    c._current_host = "keep2share"
    c._submit("delete", {})
    op_id = next(iter(c._pending_ops))
    c._current_host = "filespace"
    with patch("src.gui.file_manager_controller.log") as log:
        c._on_operation_complete(op_id, BatchResult(succeeded=[], failed=[("b", "no")]))
    assert "Keep2Share" in log.call_args.args[0]
    assert "Filespace" not in log.call_args.args[0]


def test_success_text_unchanged(qtbot):
    c, log = _complete(BatchResult(succeeded=["a", "b", "c"]))
    assert c._dialog.show_status.call_args.args[0] == "3 item(s) deleted"
    log.assert_not_called()


def test_host_record_is_dropped_after_completion_and_error(qtbot):
    c, _ = _complete(BatchResult(succeeded=["a"]))
    assert c._pending_op_hosts == {}
    c._submit("delete", {})
    op_id = next(iter(c._pending_ops))
    with patch("src.gui.file_manager_controller.log"), \
         patch("src.gui.file_manager_controller.QMessageBox"):
        c._on_error(op_id, "boom")
    assert c._pending_op_hosts == {}


def _submitted(action):
    c = _make_controller()
    c._current_host = "keep2share"
    c._submit(action, {})
    return c, next(iter(c._pending_ops))


def test_host_record_is_dropped_by_every_load_handler(qtbot):
    from src.network.file_manager.client import FileListResult, FolderListResult
    for action, call in [
        ("list_files", lambda c, o: c._on_files_loaded(o, FileListResult(files=[], total=0, page=1, per_page=50))),
        ("list_folders", lambda c, o: c._on_folders_loaded(o, FolderListResult(folders=[]))),
        ("get_file_info", lambda c, o: c._on_file_info_loaded(o, [])),
        ("get_account_info", lambda c, o: c._on_account_info(o, {})),
    ]:
        c, op_id = _submitted(action)
        call(c, op_id)
        assert c._pending_op_hosts == {}, action

