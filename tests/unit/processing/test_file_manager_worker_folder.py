"""The file manager worker hands the open folder to session-host clients only."""
from unittest.mock import MagicMock

import pytest

from src.processing.file_manager_worker import FileManagerWorker


def _worker_with(client):
    worker = FileManagerWorker()
    worker._get_client = MagicMock(return_value=client)
    return worker


@pytest.mark.unit
@pytest.mark.parametrize("action", ["delete", "move"])
def test_worker_passes_folder_id_to_session_hosts_only(qtbot, action):
    extra = {"dest_folder_id": "7"} if action == "move" else {}
    for host_id, expect_folder in (("filespace", True), ("filedot", True),
                                   ("filejoker", True), ("keep2share", False)):
        client = MagicMock()
        op = {"action": action, "host_id": host_id, "op_id": "o1",
              "item_ids": ["a", "b"], "folder_id": "123", **extra}

        _worker_with(client)._process(op)

        call = getattr(client, action).call_args
        assert call.kwargs.get("folder_id") == ("123" if expect_folder else None), host_id
        assert call.kwargs["item_ids"] == ["a", "b"]
        if not expect_folder:
            assert "folder_id" not in call.kwargs


@pytest.mark.unit
def test_worker_without_folder_id_keeps_the_old_call(qtbot):
    client = MagicMock()
    op = {"action": "delete", "host_id": "filespace", "op_id": "o1", "item_ids": ["a"]}

    _worker_with(client)._process(op)

    client.delete.assert_called_once_with(item_ids=["a"])
