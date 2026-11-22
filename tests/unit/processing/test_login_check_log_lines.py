"""One login check line per host, with the host's own answer."""
from unittest.mock import Mock, patch

import pytest

from src.processing.file_host_worker_manager import FileHostWorkerManager
from src.processing.file_host_workers import FileHostWorker
from src.storage.database import QueueStore
from src.utils.log_entry import one_line, split_entry

pytestmark = pytest.mark.unit


def _worker(host_id, name, requires_auth=True, credentials="user:pass"):
    with patch('src.processing.file_host_workers.get_config_manager') as cm, \
            patch('src.processing.file_host_workers.get_coordinator'), \
            patch('src.processing.file_host_workers.get_archive_manager'), \
            patch('src.processing.file_host_workers.QSettings'):
        cfg = Mock(requires_auth=requires_auth)
        cfg.name = name
        cm.return_value.get_host.return_value = cfg
        worker = FileHostWorker(host_id, Mock())
    worker.config_manager = Mock()
    worker.config_manager.get_host.return_value = cfg
    worker.host_credentials = {host_id: credentials} if credentials else {}
    return worker


def _spin_up(worker, client=None, settings=None):
    """Run the worker's spinup (it returns after a failure) and the manager's handler."""
    settings = settings or {}
    errors = []
    worker.spinup_complete.connect(lambda host, err: errors.append(err))
    manager = FileHostWorkerManager(Mock(spec=QueueStore))
    manager.pending_workers[worker.host_id] = worker
    worker.wait = Mock()
    with patch('src.processing.file_host_workers.log') as worker_log, \
            patch('src.processing.file_host_worker_manager.log') as manager_log, \
            patch.object(worker, '_create_client', return_value=client or Mock()), \
            patch('src.processing.file_host_workers.get_file_host_setting',
                  side_effect=lambda h, k, t=None: settings.get(k)), \
            patch.object(worker, '_wait_with_countdown', return_value=True), \
            patch.object(worker, '_persist_on_spinup', False, create=True):
        worker.run()
        manager._on_spinup_complete(worker.host_id, errors[0])
    calls = worker_log.call_args_list + manager_log.call_args_list
    return [(c.kwargs.get("level"), split_entry(one_line(c.args[0]))) for c in calls]


def _loud(lines):
    return [(first, det) for lvl, (first, det) in lines if lvl in ("warning", "error", "critical")]


def test_failed_login_one_line():
    worker = _worker("fileboom", "FileBoom")
    client = Mock()
    client.test_credentials.side_effect = ValueError("Forbidden: Access denied (403)")
    loud = _loud(_spin_up(worker, client, {"spinup_retry_enabled": False}))
    assert loud == [("FileBoom: ✗ login check — 403 Forbidden",
                     ["Host said: Forbidden: Access denied (403)"])]


def test_no_credentials_one_line():
    worker = _worker("katfile", "Katfile", credentials=None)
    loud = _loud(_spin_up(worker))
    assert [first for first, _ in loud] == ["Katfile: ✗ login check — no credentials set"]


def test_retry_exhausted_keeps_host_answer():
    worker = _worker("katfile", "Katfile")
    client = Mock()
    client.test_credentials.side_effect = ConnectionError("timed out")
    with patch.object(worker, '_is_spinup_network_error', return_value=True), \
            patch.object(worker, '_get_spinup_retry_delay', return_value=0), \
            patch('src.processing.file_host_workers.time.time', side_effect=[0, 0, 1000, 1000, 1000, 1000]):
        lines = _spin_up(worker, client, {"spinup_retry_enabled": True, "spinup_retry_max_time": 10})
    loud = _loud(lines)
    assert len(loud) == 1
    first, details = loud[0]
    assert first == "Katfile: ✗ login check — timed out"
    assert details == ["Host said: timed out", "Gave up: Max retries exhausted"]


def test_ready_line_auth_host():
    worker = Mock(spinup_checked_login=True, spinup_storage=None)
    assert FileHostWorkerManager._login_ok_entry(worker, "katfile") == "✓ login check"


def test_ready_line_no_auth_host():
    worker = Mock(spinup_checked_login=False, spinup_storage=None)
    assert FileHostWorkerManager._login_ok_entry(worker, "gofile") == "ready"


def test_expired_session_with_refused_relogin_is_one_line():
    """FileJoker 2026-11-17: the session had expired and logging in again got a
    503. One line, the refusal as the note, the whole answer once, nothing cut."""
    worker = _worker("filejoker", "FileJoker")
    worker.log_prefix = "FileJoker"
    answer = ("FileJoker: account page redirected to login (https://filejoker.net/login)"
              " — session expired — logging in again failed: Login failed with status 503")
    client = Mock()
    client.test_credentials.return_value = {
        "success": False, "message": f"Credential validation failed: {answer}", "error": answer}
    loud = _loud(_spin_up(worker, client, {"spinup_retry_enabled": True}))
    assert loud == [("FileJoker: ✗ login check — 503 Service Unavailable",
                     ["Host said: account page redirected to login (https://filejoker.net/login)"
                      " — session expired — logging in again failed: Login failed with status 503"])]


def test_captcha_login_is_one_line_and_not_retried():
    """FileJoker 2026-11-22: the login page asked for a captcha."""
    worker = _worker("filejoker", "FileJoker")
    worker.log_prefix = "FileJoker"
    answer = ("Login failed: the login page asks for a captcha, which BBDrop can't answer yet"
              " (https://filejoker.net/login&captcha)")
    client = Mock()
    client.test_credentials.return_value = {
        "success": False, "message": f"Credential validation failed: {answer}", "error": answer}
    lines = _spin_up(worker, client, {"spinup_retry_enabled": True})
    assert client.test_credentials.call_count == 1
    assert _loud(lines) == [("FileJoker: ✗ login check — captcha required",
                             [f"Host said: {answer}"])]


def test_unknown_error_classification_is_not_cut():
    worker = _worker("filejoker", "FileJoker")
    long_text = "x" * 150 + " the end"
    with patch('src.processing.file_host_workers.log') as worker_log:
        worker._is_spinup_network_error(None, long_text)
    lines = [(c.kwargs.get("level"), c.args[0]) for c in worker_log.call_args_list]
    assert [lvl for lvl, line in lines if long_text in line] == ["debug"]
