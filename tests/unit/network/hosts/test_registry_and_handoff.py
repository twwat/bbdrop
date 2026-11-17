"""Adapter registry, the support helpers and FileHostClient's hand-off."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import src.network.hosts as hosts
from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.file_host_client import FileHostClient
from src.network.hosts import (
    adapter_host_ids,
    get_adapter,
    network_check_url,
    supports_delete,
    supports_storage,
    supports_user_info,
)
from src.network.hosts.base import FileHostAdapter

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]


class FakeAdapter(FileHostAdapter):
    host_id = "fake"
    api_url = "https://api.fake.example/v1/"
    panel_url = "https://fake.example/console"
    delete_message = "moved to Trash"

    def __init__(self):
        self.calls = []

    def upload(self, client, file_path):
        self.calls.append(("upload", file_path))
        return {"status": "success", "url": "https://fake.example/?abc", "file_id": "abc",
                "upload_id": "abc", "raw_response": ""}

    def delete(self, client, file_id):
        self.calls.append(("delete", file_id))
        result = {"status": "success", "file_id": file_id, "raw_response": ""}
        if self.delete_message:
            result["message"] = self.delete_message
        return result

    def get_user_info(self, client):
        self.calls.append(("user_info",))
        return {"storage_used": 5, "is_premium": False, "tier": "Free", "raw_response": ""}

    def test_credentials(self, client):
        self.calls.append(("test",))
        return {"success": True, "message": "ok"}


@pytest.fixture(autouse=True)
def clean_registry():
    hosts._instances.clear()
    yield
    hosts._instances.clear()


@pytest.fixture
def own_tempdir(tmp_path):
    """test_upload writes a fixed file name in the temp folder; xdist workers
    sharing %TEMP% collide on it, so each test gets its own."""
    with patch("tempfile.gettempdir", return_value=str(tmp_path)):
        yield tmp_path


@pytest.fixture
def fake_registered():
    with patch.dict(hosts._LOADERS, {"fake": lambda: FakeAdapter}):
        yield get_adapter("fake")


def _client():
    return FileHostClient(HostConfig(name="Fake"), AtomicCounter(), host_id="fake")


def test_host_without_adapter_gets_none():
    assert get_adapter("katfile") is None and get_adapter(None) is None


def test_get_adapter_returns_one_instance(fake_registered):
    assert get_adapter("fake") is get_adapter("fake")
    assert isinstance(get_adapter("fake"), FakeAdapter)


def test_adapter_host_ids_imports_nothing():
    calls = []

    def loader():
        calls.append(1)
        return FakeAdapter

    with patch.dict(hosts._LOADERS, {"fake": loader}):
        assert "fake" in adapter_host_ids()
    assert calls == []


def test_loader_import_error_propagates():
    def loader():
        raise ImportError("boom")

    with patch.dict(hosts._LOADERS, {"fake": loader}):
        with pytest.raises(ImportError):
            get_adapter("fake")


def test_base_defaults():
    adapter = FakeAdapter()
    assert adapter.create_file_manager(None) is None
    with pytest.raises(NotImplementedError):
        adapter.file_url("x")
    with pytest.raises(NotImplementedError):
        adapter.get_inventory(None)
    assert adapter.has_user_info and adapter.can_delete
    assert not adapter.has_file_manager and not adapter.has_inventory_scan


def test_base_on_credentials_saved_does_nothing():
    assert FakeAdapter().on_credentials_saved() is None


def test_client_hands_upload_to_adapter(fake_registered, tmp_path):
    client = _client()
    assert client.upload_file(tmp_path / "a.zip")["status"] == "success"
    assert fake_registered.calls == [("upload", tmp_path / "a.zip")]


def test_client_hands_delete_user_info_and_test_to_adapter(fake_registered):
    client = _client()
    assert client.delete_file("abc")["file_id"] == "abc"
    assert client.get_user_info()["tier"] == "Free"
    assert client.test_credentials() == {"success": True, "message": "ok"}
    assert fake_registered.calls == [("delete", "abc"), ("user_info",), ("test",)]


def test_client_built_without_init_has_no_adapter():
    assert FileHostClient.__new__(FileHostClient).adapter is None


def test_client_for_plain_host_has_no_adapter():
    client = FileHostClient(HostConfig(name="K"), AtomicCounter(), host_id="katfile")
    assert client.adapter is None


def test_client_support_checks_follow_adapter(fake_registered):
    client = _client()
    assert client.supports_delete() is True and client.supports_user_info() is True
    fake_registered.can_delete = False
    assert client.supports_delete() is False


def test_supports_checks_use_adapter_then_config():
    assert supports_delete("katfile", HostConfig(name="K")) is False
    assert supports_delete("katfile", HostConfig(name="K", delete_url="https://x/d")) is True
    assert supports_user_info("katfile", HostConfig(name="K")) is False
    assert supports_user_info("katfile", HostConfig(name="K", user_info_url="https://x/i")) is True


def test_supports_checks_ask_adapter_first(fake_registered):
    bare = HostConfig(name="Fake")
    assert supports_delete("fake", bare) and supports_user_info("fake", bare)
    assert supports_storage("fake", bare)


def test_supports_storage_keeps_old_rule_for_plain_hosts():
    assert supports_storage("x", HostConfig(name="X", user_info_url="https://x/i")) is False
    assert supports_storage("x", HostConfig(name="X", user_info_url="https://x/i", storage_regex="r")) is True
    assert supports_storage("x", HostConfig(name="X", storage_regex="r")) is False


def test_network_check_url_asks_adapter_first(fake_registered):
    assert network_check_url("fake", HostConfig(name="F", user_info_url="https://x/i")) == fake_registered.api_url


def test_network_check_url_falls_back_through_config():
    assert network_check_url("x", HostConfig(name="X", user_info_url="https://x/i", login_url="https://x/l")) == "https://x/i"
    assert network_check_url("x", HostConfig(name="X", login_url="https://x/l")) == "https://x/l"
    assert network_check_url("x", HostConfig(name="X")) == ""


def test_test_upload_cleans_up_through_adapter_and_shows_its_message(fake_registered, own_tempdir):
    result = _client().test_upload()
    assert result["success"] is True
    assert result["message"].endswith("(test file moved to Trash)")
    assert ("delete", "abc") in fake_registered.calls


def test_test_upload_plain_message_when_delete_has_none(fake_registered, own_tempdir):
    fake_registered.delete_message = None
    result = _client().test_upload()
    assert result["message"].endswith("(test file deleted)")


@pytest.mark.parametrize("mod", ["src.network.hosts", "src.network.file_host_client",
                                 "src.network.file_manager.factory",
                                 "src.network.hosts.onefichier"])
def test_importing_hosts_and_client_first_has_no_cycle(mod):
    r = subprocess.run([sys.executable, "-c", f"import {mod}"], cwd=REPO,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_base_sign_up_defaults():
    class A(FileHostAdapter):
        def upload(self, c, p): ...
        def delete(self, c, f): ...
        def get_user_info(self, c): ...
        def test_credentials(self, c): ...

    assert A.can_sign_up is False and A.sign_up_check_email == ""
    with pytest.raises(NotImplementedError):
        A().start_sign_up(object(), "a@b.c")
    with pytest.raises(NotImplementedError):
        A().finish_sign_up(object(), "pasted")


def test_needs_premium_is_a_value_error_with_user_text():
    from src.network.hosts.base import NeedsPremium

    assert issubclass(NeedsPremium, ValueError)
    assert str(NeedsPremium("Needs Gofile Premium")) == "Needs Gofile Premium"
