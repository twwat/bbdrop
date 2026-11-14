"""Tests for XFSFileManagerClient parsers and its API call."""
import json
from unittest.mock import create_autospec

import pytest

from src.network.file_host_client import FileHostClient
from src.network.file_manager.xfs_client import XFSFileManagerClient


def _fake_fhc(answer=None, status=200):
    """A FileHostClient fake whose request() keeps the real signature."""
    fake = create_autospec(FileHostClient, instance=True)
    fake.auth_token = "KEY"
    fake.request.return_value = (status, {}, json.dumps(answer or {}).encode())
    return fake


def test_xfs_api_call_gets_through_shared_client():
    fake = _fake_fhc({"status": 200, "result": {}})
    client = XFSFileManagerClient("katfile", fake)

    result = client._api_call("file/list", {"fld_id": "0"})

    assert result == {"status": 200, "result": {}}
    fake.request.assert_called_once_with(
        "GET",
        "https://katfile.cloud/api/file/list?fld_id=0&key=KEY",
        timeout=30,
        reauth=False,
    )


def test_xfs_http_error_message_unchanged():
    client = XFSFileManagerClient("katfile", _fake_fhc(status=500))
    with pytest.raises(RuntimeError) as exc_info:
        client._api_call("file/list")
    assert str(exc_info.value) == "XFS API file/list returned HTTP 500"


def _make_client():
    # Bypass __init__ validation; _parse_file is effectively a method
    # that does not use self for most of its logic.
    c = XFSFileManagerClient.__new__(XFSFileManagerClient)
    c.host_id = "katfile"
    c._link_prefixes = {"katfile": "https://katfile.cloud/"}
    return c


def test_parse_file_copies_raw_dict_into_metadata():
    raw = {
        "file_code": "abc123",
        "file_title": "example.zip",
        "file_size": 1024,
        "file_md5": "deadbeef",
        "file_public": 1,
        "file_content_type": "application/zip",
        "created": "2024-08-26T00:00:00",
    }
    c = _make_client()
    fi = c._parse_file(raw)
    assert fi.metadata == raw
    assert fi.metadata["file_md5"] == "deadbeef"


def test_parse_folder_copies_raw_dict_into_metadata():
    raw = {"fld_id": "42", "name": "docs", "parent_id": "0"}
    fi = XFSFileManagerClient._parse_folder(raw)
    assert fi.metadata == raw
