"""The file manager borrows a session host's worker session; it never logs in
on the GUI thread itself (a login can wait 15 s on FileJoker's captcha)."""
from unittest.mock import MagicMock, patch

import pytest

from src.gui import file_manager_controller as fmc
from tests.unit.gui.test_file_manager_controller_persistence import _make_controller

pytestmark = pytest.mark.unit

HOST = "filejoker"


def _controller_with_worker(worker):
    c = _make_controller()
    manager = MagicMock()
    manager.get_worker.return_value = worker
    c._resolve_worker_manager = lambda: manager
    return c


def test_filejoker_is_a_session_host():
    assert HOST in fmc._SESSION_BASED_HOSTS


def test_worker_still_signing_in_is_not_logged_in_again(qtbot):
    worker = MagicMock()
    worker.has_session.return_value = False
    c = _controller_with_worker(worker)

    with patch.object(fmc, "get_config_manager"):
        caps, message = c._probe_host(HOST)

    assert caps is None
    assert message == "FileJoker is still signing in. Try again in a moment."
    worker._create_client.assert_not_called()
    # Not cached: the next probe looks again
    assert HOST not in c._session_workers


def test_signed_in_worker_lends_its_session(qtbot):
    worker = MagicMock()
    worker.has_session.return_value = True
    c = _controller_with_worker(worker)

    with patch.object(fmc, "get_config_manager"), \
            patch("src.network.file_manager.factory.create_file_manager_client") as create:
        caps, message = c._probe_host(HOST)

    worker._create_client.assert_called_once()
    assert c._session_workers[HOST] is worker
    assert message is None
    assert caps is create.return_value.get_capabilities.return_value
