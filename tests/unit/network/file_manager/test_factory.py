"""Unit tests for create_file_manager_client factory."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import create_autospec, patch

import pytest

from src.network.file_host_client import FileHostClient

from src.network.file_manager.factory import create_file_manager_client
from src.network.file_manager.filedot_client import FiledotFileManagerClient
from src.network.file_manager.filespace_client import FilespaceFileManagerClient


# ---------------------------------------------------------------------------
# Minimal stub — only needs to be structurally compatible with FileHostClient
# ---------------------------------------------------------------------------

class _StubFileHostClient:
    """Minimal duck-type stub; no network calls made in factory tests."""

    def request(self, method, url, *, headers=None, body=None,
                follow_redirects=True, count_bandwidth=True, timeout=60,
                reauth=True):
        return 200, {}, b""


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_factory_rejects_filedot_without_client():
    """factory raises ValueError when filedot is requested without file_host_client."""
    with pytest.raises(ValueError) as exc_info:
        create_file_manager_client("filedot")
    assert "Enable Filedot" in str(exc_info.value)


def test_factory_accepts_filedot_with_client():
    """factory returns a FiledotFileManagerClient wired to the injected client."""
    fake = _StubFileHostClient()
    client = create_file_manager_client("filedot", file_host_client=fake)
    assert isinstance(client, FiledotFileManagerClient)
    assert client._http is fake


def test_factory_rejects_filespace_without_client():
    """factory raises ValueError when filespace is requested without file_host_client."""
    with pytest.raises(ValueError) as exc_info:
        create_file_manager_client("filespace")
    assert "Enable Filespace" in str(exc_info.value)


def test_factory_accepts_filespace_with_client():
    """factory returns a FilespaceFileManagerClient wired to the injected client."""
    fake = _StubFileHostClient()
    client = create_file_manager_client("filespace", file_host_client=fake)
    assert isinstance(client, FilespaceFileManagerClient)


def _fake_service_client(token="KEY"):
    fake = create_autospec(FileHostClient, instance=True)
    fake.auth_token = token
    return fake


@pytest.mark.parametrize("host_id", ["keep2share", "tezfiles", "fileboom", "katfile", "rapidgator"])
def test_factory_api_hosts_use_service_client(host_id):
    """API-key hosts are built from the shared service client for the host."""
    fake = _fake_service_client()
    with patch(
        "src.network.file_manager.factory.build_service_client",
        return_value=fake,
    ) as build:
        client = create_file_manager_client(host_id)
    build.assert_called_once_with(host_id)
    assert client._http is fake


def test_factory_rg_refresh_uses_client_refresh():
    """RapidGator's refresh callback is the client's own token refresh."""
    fake = _fake_service_client("old")

    def _refresh():
        fake.auth_token = "new"

    fake._refresh_auth_token.side_effect = _refresh
    with patch(
        "src.network.file_manager.factory.build_service_client",
        return_value=fake,
    ):
        client = create_file_manager_client("rapidgator")
    assert client.token == "old"
    assert client._refresh_token() == "new"
    fake._refresh_auth_token.assert_called_once_with()


def test_factory_reuses_given_client():
    fake = _fake_service_client()
    with patch(
        "src.network.file_manager.factory.build_service_client",
    ) as build:
        client = create_file_manager_client("keep2share", file_host_client=fake)
    build.assert_not_called()
    assert client._http is fake


def test_factory_no_credentials_error_comes_from_service_client():
    with patch(
        "src.network.file_manager.factory.build_service_client",
        side_effect=ValueError("No credentials available for keep2share"),
    ):
        with pytest.raises(ValueError, match="credentials"):
            create_file_manager_client("keep2share")


def test_no_file_manager_module_opens_its_own_connection():
    root = Path(__file__).resolve().parents[4] / "src" / "network" / "file_manager"
    for name in ("k2s_client.py", "rapidgator_client.py", "xfs_client.py"):
        assert "import pycurl" not in (root / name).read_text(encoding="utf-8"), name


def test_factory_rejects_filejoker_without_client():
    with pytest.raises(ValueError) as exc_info:
        create_file_manager_client("filejoker")
    assert "Enable FileJoker" in str(exc_info.value)


def test_factory_accepts_filejoker_with_client():
    from src.network.file_manager.filejoker_client import FilejokerFileManagerClient
    fake = _StubFileHostClient()
    client = create_file_manager_client("filejoker", file_host_client=fake)
    assert isinstance(client, FilejokerFileManagerClient)
    assert client._http is fake


def test_session_host_lists_are_the_factory_list():
    """The controller and the worker use the factory's session-host list,
    so a new session host is added in one place."""
    from src.gui import file_manager_controller
    from src.network.file_manager.factory import SESSION_HOSTS
    from src.processing import file_manager_worker
    assert SESSION_HOSTS == {"filedot", "filespace", "filejoker"}
    assert file_manager_controller._SESSION_BASED_HOSTS is SESSION_HOSTS
    assert file_manager_worker.SESSION_HOSTS is SESSION_HOSTS


# ---------------------------------------------------------------------------
# 1fichier: an adapter host with a file manager
# ---------------------------------------------------------------------------

def test_factory_builds_1fichier_client():
    from src.network.file_manager.onefichier_client import OneFichierFileManagerClient
    fake = _StubFileHostClient()
    client = create_file_manager_client("1fichier", file_host_client=fake)
    assert isinstance(client, OneFichierFileManagerClient)


def test_factory_builds_service_client_when_no_worker():
    from src.network.file_manager.onefichier_client import OneFichierFileManagerClient
    fake = _StubFileHostClient()
    with patch("src.network.file_manager.factory.build_service_client",
               return_value=fake) as build:
        client = create_file_manager_client("1fichier")
    build.assert_called_once_with("1fichier")
    assert isinstance(client, OneFichierFileManagerClient)


def test_1fichier_is_supported():
    from src.network.file_manager.factory import get_supported_hosts, is_host_supported
    assert is_host_supported("1fichier")
    assert "1fichier" in get_supported_hosts()


def test_existing_hosts_still_supported_and_unknown_rejected():
    from src.network.file_manager.factory import (
        SUPPORTED_HOSTS, get_supported_hosts, is_host_supported,
    )
    assert set(SUPPORTED_HOSTS) <= set(get_supported_hosts())
    assert not is_host_supported("nonesuch")
    with pytest.raises(ValueError):
        create_file_manager_client("nonesuch")
