"""Tests for RapidgatorFileManagerClient parsers."""
import json
from unittest.mock import create_autospec

import pytest

from src.network.file_host_client import FileHostClient
from src.network.file_manager.rapidgator_client import (
    RapidgatorFileManagerClient,
    _RGAuthError,
)


def _fake_fhc(token="stale", answer=None, status=200, raw=None):
    """A FileHostClient fake whose request() keeps the real signature."""
    fake = create_autospec(FileHostClient, instance=True)
    fake.auth_token = token
    body = raw if raw is not None else json.dumps(answer or {}).encode()
    fake.request.return_value = (status, {}, body)
    return fake


def test_parse_file_copies_raw_dict_into_metadata():
    raw = {
        "file_id": "abc123",
        "mode": 0,
        "mode_label": "Public",
        "folder_id": "5106611",
        "name": "test.zip",
        "hash": "deadbeef",
        "size": 147,
        "created": 1775273358,
        "url": "https://rapidgator.net/file/abc123/test.zip.html",
        "nb_downloads": 42,
    }
    fi = RapidgatorFileManagerClient._parse_file(raw)
    assert fi.metadata == raw
    assert fi.metadata["nb_downloads"] == 42
    assert fi.metadata["url"] == "https://rapidgator.net/file/abc123/test.zip.html"
    assert fi.metadata["mode_label"] == "Public"


def test_parse_folder_copies_raw_dict_into_metadata():
    raw = {
        "folder_id": "7686821",
        "mode": 0,
        "mode_label": "Public",
        "parent_folder_id": "5106611",
        "name": "test",
        "url": "https://rapidgator.net/folder/7686821/test.html",
        "nb_folders": 3,
        "nb_files": 10,
        "size_files": 4951733274,
        "created": 1775704734,
    }
    fi = RapidgatorFileManagerClient._parse_folder(raw)
    assert fi.metadata == raw
    assert fi.metadata["nb_files"] == 10
    assert fi.metadata["nb_folders"] == 3
    assert fi.metadata["size_files"] == 4951733274


def test_parse_file_metadata_is_independent_copy():
    """Mutating metadata must not mutate the source dict."""
    raw = {"file_id": "x", "name": "y", "nb_downloads": 1}
    fi = RapidgatorFileManagerClient._parse_file(raw)
    fi.metadata["nb_downloads"] = 999
    assert raw["nb_downloads"] == 1


class _FakeCall:
    """Scripts _api_call_once responses across multiple invocations."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def __call__(self, endpoint, params=None):
        self.calls.append((endpoint, dict(params or {})))
        outcome = self._responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_api_call_retries_once_after_refresh():
    client = RapidgatorFileManagerClient(
        _fake_fhc("stale"), refresh_token=lambda: "fresh",
    )
    fake = _FakeCall([_RGAuthError("401"), {"status": 200, "response": {}}])
    client._api_call_once = fake

    result = client._api_call("folder/content", {"folder_id": "/"})

    assert result == {"status": 200, "response": {}}
    assert client.token == "fresh"
    assert len(fake.calls) == 2


def test_api_call_gives_up_when_refresh_returns_same_token():
    client = RapidgatorFileManagerClient(
        _fake_fhc("stale"), refresh_token=lambda: "stale",
    )
    fake = _FakeCall([_RGAuthError("401")])
    client._api_call_once = fake

    with pytest.raises(RuntimeError):
        client._api_call("folder/content")
    assert len(fake.calls) == 1


def test_api_call_gives_up_when_retry_also_fails():
    client = RapidgatorFileManagerClient(
        _fake_fhc("stale"), refresh_token=lambda: "fresh",
    )
    fake = _FakeCall([_RGAuthError("401"), _RGAuthError("401 again")])
    client._api_call_once = fake

    with pytest.raises(RuntimeError):
        client._api_call("folder/content")
    assert len(fake.calls) == 2


def test_api_call_raises_runtime_error_when_no_refresh_configured():
    client = RapidgatorFileManagerClient(_fake_fhc("stale"))
    fake = _FakeCall([_RGAuthError("401")])
    client._api_call_once = fake

    with pytest.raises(RuntimeError):
        client._api_call("folder/content")
    assert len(fake.calls) == 1


def test_rg_auth_error_is_not_runtime_error():
    """The in-module wrong-item-type fallbacks use `except RuntimeError:`
    as a sentinel — _RGAuthError must NOT subclass RuntimeError or a dead
    session would trigger doomed folder-variant retries."""
    assert not issubclass(_RGAuthError, RuntimeError)


def test_api_call_does_not_retry_on_non_auth_errors():
    refresh_calls = []

    def _refresh():
        refresh_calls.append(1)
        return "fresh"

    client = RapidgatorFileManagerClient(_fake_fhc("stale"), refresh_token=_refresh)
    fake = _FakeCall([RuntimeError("RG API folder/content returned HTTP 500")])
    client._api_call_once = fake

    with pytest.raises(RuntimeError):
        client._api_call("folder/content")
    assert len(fake.calls) == 1
    assert refresh_calls == []


def test_api_call_once_raises_auth_error_on_inner_401():
    body = (
        '{"status": 401, '
        '"response": {"error": "Session doesn\'t exist. Login to get new token."}}'
    )
    client = RapidgatorFileManagerClient(_fake_fhc("stale", raw=body.encode()))
    with pytest.raises(_RGAuthError):
        client._api_call_once("folder/content")


def test_api_call_once_detects_auth_phrase_with_non_401_status():
    """Some older RG endpoints return a different numeric status but
    still embed an auth-error phrase in the message — catch those too."""
    body = (
        '{"status": 500, '
        '"response": {"error": "Invalid token supplied"}}'
    )
    client = RapidgatorFileManagerClient(_fake_fhc("stale", raw=body.encode()))
    with pytest.raises(_RGAuthError):
        client._api_call_once("folder/content")


def test_api_call_once_non_auth_500_stays_runtime_error():
    body = (
        '{"status": 500, '
        '"response": {"error": "Internal server error"}}'
    )
    client = RapidgatorFileManagerClient(_fake_fhc("stale", raw=body.encode()))
    with pytest.raises(RuntimeError) as exc_info:
        client._api_call_once("folder/content")
    assert not isinstance(exc_info.value, _RGAuthError)


def test_api_call_once_raises_auth_error_on_outer_401():
    client = RapidgatorFileManagerClient(_fake_fhc("stale", status=401, raw=b""))
    with pytest.raises(_RGAuthError):
        client._api_call_once("folder/content")


def test_rg_api_call_once_uses_shared_client():
    fake = _fake_fhc("TOK", {"status": 200, "response": {}})
    client = RapidgatorFileManagerClient(fake)
    assert client.token == "TOK"

    result = client._api_call_once("folder/content", {"folder_id": "/"})

    assert result == {"status": 200, "response": {}}
    fake.request.assert_called_once_with(
        "GET",
        "https://rapidgator.net/api/v2/folder/content?folder_id=%2F&token=TOK",
        timeout=30,
        reauth=False,
    )


def test_rg_401_still_raises_auth_error():
    fake = _fake_fhc("TOK", status=401, raw=b"")
    client = RapidgatorFileManagerClient(fake)
    with pytest.raises(_RGAuthError):
        client._api_call_once("folder/content")
