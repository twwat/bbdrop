"""Every log entry is one line in the file and in every view."""
import io
import sys
from unittest.mock import Mock, patch

import pytest

from src.utils import logger
from src.utils.log_entry import SEP

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def clean_logger_state():
    saved = (logger._main_window, list(logger._log_viewers), logger._app_logger, logger._debug_mode)
    logger._main_window = None
    logger._log_viewers.clear()
    logger._app_logger = None
    yield
    logger._main_window, viewers, logger._app_logger, logger._debug_mode = saved
    logger._log_viewers[:] = viewers


def _file_logger():
    app = Mock()
    app.should_emit_file.return_value = True
    app.should_emit_gui.return_value = True
    return app


def test_log_writes_one_line_to_file():
    app = _file_logger()
    with patch.object(logger, "_get_app_logger", return_value=app):
        logger.log("Scan: ✓ #1 a\nFiles: 6", category="scan")
    message = app.log_to_file.call_args[0][0]
    assert f"Scan: ✓ #1 a{SEP}Files: 6" in message
    assert "\n" not in message


def test_log_sends_one_line_to_gui_and_viewers():
    app = _file_logger()
    window = Mock()
    viewer = Mock()
    logger.set_main_window(window)
    logger.register_log_viewer(viewer)
    with patch.object(logger, "_get_app_logger", return_value=app):
        logger.log("Scan: ✓ #1 a\nFiles: 6", category="scan")
    shown = window.add_log_message.call_args[0][0]
    viewed = viewer.append_message.call_args[1]["message"]
    for text in (shown, viewed):
        assert f"Scan: ✓ #1 a{SEP}Files: 6" in text and "\n" not in text


def test_level_prefix_only_counts_at_the_start():
    app = _file_logger()
    with patch.object(logger, "_get_app_logger", return_value=app):
        logger.log("Katfile: ✗ #1 a — Upload error: x\nHost said: Error: y",
                   level="error", category="file_hosts")
    message = app.log_to_file.call_args[0][0]
    body = message.split(" ", 1)[1]
    assert body.startswith(f"ERROR: [file_hosts] Katfile: ✗ #1 a — Upload error: x{SEP}")


def test_console_prints_details_on_lines(capsys):
    logger._debug_mode = True
    with patch.object(logger, "_get_app_logger", return_value=None):
        logger.log("Scan: ✓ #1 a\nFiles: 6", category="scan")
    out = capsys.readouterr().out
    assert "Scan: ✓ #1 a\n    Files: 6" in out


def test_console_survives_unencodable_stderr():
    logger._debug_mode = False
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
    with patch.object(logger, "_get_app_logger", return_value=None), patch.object(sys, "stderr", stream):
        logger.log("✗ x ↻", level="error")


@patch('src.processing.file_host_workers.get_config_manager')
@patch('src.processing.file_host_workers.get_coordinator')
@patch('src.processing.file_host_workers.get_archive_manager')
@patch('src.processing.file_host_workers.QSettings')
def test_file_host_worker_log_signal_is_one_line(_qs, _am, _co, config_mgr):
    from src.processing.file_host_workers import FileHostWorker
    config_mgr.return_value.get_host.return_value = Mock(name="cfg")
    worker = FileHostWorker("katfile", Mock())
    seen = []
    worker.log_message[str, str].connect(lambda level, msg: seen.append((level, msg)))
    with patch('src.processing.file_host_workers.log'):
        worker._log("✓ #3 g\nLink: u")
    assert seen == [("info", f"✓ #3 g{SEP}Link: u")]


@patch('src.processing.hooks_executor.subprocess.run')
def test_hook_output_uses_real_newlines(mock_run):
    from src.processing.hooks_executor import HooksExecutor
    mock_run.return_value = Mock(returncode=0, stdout="a\nb\n", stderr="")
    config = {'completed': {'enabled': True, 'command': 'echo x', 'show_console': False}}
    with patch('src.processing.hooks_executor.log') as mock_log:
        HooksExecutor()._execute_hook_with_config('completed', {'gallery_name': 'G'}, config)
    messages = [c.args[0] for c in mock_log.call_args_list]
    assert "Hook 'completed' output\n[stdout]\na\nb" in messages
    assert not any("\\n" in m for m in messages)


def test_failing_viewer_does_not_deadlock():
    import threading
    viewer = Mock()
    viewer.append_message.side_effect = RuntimeError("closed")
    logger.register_log_viewer(viewer)
    done = threading.Event()

    def run():
        with patch.object(logger, "_get_app_logger", return_value=None):
            logger.log("x")
        done.set()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert done.wait(2), "log() deadlocked removing a failing viewer"
    assert viewer not in logger._log_viewers
