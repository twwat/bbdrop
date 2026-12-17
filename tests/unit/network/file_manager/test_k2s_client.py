"""Tests for K2SFileManagerClient parsers and its API call."""
import json
from unittest.mock import create_autospec

import pytest

from src.network.file_host_client import FileHostClient
from src.network.file_manager.k2s_client import K2SFileManagerClient


def _fake_fhc(answer=None, status=200, raw=None):
    """A FileHostClient fake whose request() keeps the real signature."""
    fake = create_autospec(FileHostClient, instance=True)
    fake.auth_token = "KEY"
    body = raw if raw is not None else json.dumps(answer or {}).encode()
    fake.request.return_value = (status, {}, body)
    return fake


def test_k2s_api_call_posts_json_through_shared_client():
    fake = _fake_fhc({"code": 200, "files": []})
    client = K2SFileManagerClient("keep2share", fake)

    result = client._api_call("getFilesList", {"parent": "/"})

    assert result == {"code": 200, "files": []}
    fake.request.assert_called_once()
    args, kwargs = fake.request.call_args
    assert args == ("POST", "https://k2s.cc/api/v2/getFilesList")
    assert kwargs["headers"] == {"Content-Type": "application/json"}
    assert json.loads(kwargs["body"]) == {"parent": "/", "access_token": "KEY"}
    assert kwargs["timeout"] == 30
    assert kwargs["reauth"] is False
    assert set(kwargs) == {"headers", "body", "timeout", "reauth"}


def test_k2s_http_error_message_unchanged():
    fake = _fake_fhc(status=500, raw=b'{"message":"boom"}')
    client = K2SFileManagerClient("keep2share", fake)
    with pytest.raises(RuntimeError) as exc_info:
        client._api_call("getFilesList")
    assert str(exc_info.value) == "K2S API getFilesList returned HTTP 500: boom"


def test_k2s_api_level_error_message_unchanged():
    fake = _fake_fhc({"code": 403, "message": "nope"})
    client = K2SFileManagerClient("keep2share", fake)
    with pytest.raises(RuntimeError) as exc_info:
        client._api_call("getFilesList")
    assert str(exc_info.value) == "K2S API getFilesList error 403: nope"


def test_parse_file_info_copies_raw_dict_into_metadata():
    raw = {
        "id": "91239a7cee5c5",
        "name": "example.mp4",
        "is_available": True,
        "is_folder": False,
        "date_created": "2024-08-26 20:28:44",
        "size": 583224258,
        "md5": "992402f7cafbd9d671e7b44ac3462c57",
        "extended_info": {
            "abuses": [],
            "storage_object": "available",
            "size": 583224258,
            "date_download_last": "2024-08-26 20:28:44",
            "access": "public",
            "content_type": "video/mp4",
        },
    }
    fi = K2SFileManagerClient._parse_file_info(raw)
    assert fi.metadata == raw
    assert fi.metadata["extended_info"]["date_download_last"] == "2024-08-26 20:28:44"
    assert fi.metadata["extended_info"]["storage_object"] == "available"


def test_parse_file_info_survives_missing_extended_info():
    """getFilesInfo (not getFilesList) omits extended_info entirely."""
    raw = {
        "id": "abc",
        "name": "x.zip",
        "is_available": True,
        "is_folder": False,
        "size": 100,
        "md5": "d41d",
        "access": "public",
    }
    fi = K2SFileManagerClient._parse_file_info(raw)
    assert fi.metadata == raw
    assert "extended_info" not in fi.metadata


def test_parse_file_info_metadata_is_independent_copy():
    raw = {"id": "x", "name": "y", "is_folder": False, "extended_info": {"k": 1}}
    fi = K2SFileManagerClient._parse_file_info(raw)
    fi.metadata["extended_info"]["k"] = 999
    assert raw["extended_info"]["k"] == 1, "metadata must deep-copy nested dicts"


# ---------------------------------------------------------------------------
# Batch results: only what the host confirmed
# ---------------------------------------------------------------------------

def _client_with_api(answers):
    """Client whose _api_call answers from a dict keyed on endpoint.

    A value that is an Exception instance is raised instead of returned.
    """
    client = K2SFileManagerClient("keep2share", _fake_fhc())

    def fake_api(endpoint, body=None):
        answer = answers[endpoint]
        if isinstance(answer, Exception):
            raise answer
        return answer

    client._api_call = fake_api
    return client


def _info(fid, storage_object="available", available=True):
    return {
        "id": fid,
        "is_available": available,
        "extended_info": {"storage_object": storage_object},
    }


def test_k2s_delete_all_confirmed():
    client = _client_with_api({"deleteFiles": {"deleted": 2}})
    result = client.delete(["a", "b"])
    assert result.succeeded == ["a", "b"]
    assert result.failed == []


def test_k2s_delete_partial_reads_back():
    client = _client_with_api({
        "deleteFiles": {"deleted": 1},
        "getFilesInfo": {"files": [_info("b")]},
    })
    result = client.delete(["a", "b"])
    assert result.succeeded == ["a"]
    assert result.failed == [("b", "Keep2Share didn't delete it")]


@pytest.mark.parametrize("state", ["removed", "deleted"])
def test_k2s_delete_partial_counts_removed_as_gone(state):
    client = _client_with_api({
        "deleteFiles": {"deleted": 1},
        "getFilesInfo": {"files": [_info("b", storage_object=state)]},
    })
    result = client.delete(["a", "b"])
    assert result.succeeded == ["a", "b"]
    assert result.failed == []


def test_k2s_delete_partial_omitted_id_counts_as_gone():
    client = _client_with_api({
        "deleteFiles": {"deleted": 1},
        "getFilesInfo": {"files": []},
    })
    result = client.delete(["a", "b"])
    assert result.succeeded == ["a", "b"]
    assert result.failed == []


def test_k2s_delete_partial_readback_error_fails_all():
    client = _client_with_api({
        "deleteFiles": {"deleted": 1},
        "getFilesInfo": RuntimeError("boom"),
    })
    result = client.delete(["a", "b"])
    reason = "Keep2Share deleted 1 of 2; couldn't check which: boom"
    assert result.succeeded == []
    assert result.failed == [("a", reason), ("b", reason)]


def test_k2s_batch_move_unlisted_ids_fail():
    client = _client_with_api({
        "updateFiles": {"files": [{"id": "a", "status": "success"}]},
    })
    result = client.move(["a", "b"], "dest")
    assert result.succeeded == ["a"]
    assert result.failed == [("b", "Keep2Share didn't confirm it")]


def test_k2s_batch_move_no_results_fails_all():
    client = _client_with_api({"updateFiles": {}})
    result = client.move(["a", "b"], "dest")
    assert result.succeeded == []
    assert result.failed == [("a", "Keep2Share didn't confirm it"),
                             ("b", "Keep2Share didn't confirm it")]


def test_k2s_batch_change_access_no_results_fails_all():
    client = _client_with_api({"updateFiles": {}})
    result = client.change_access(["a", "b"], "public")
    assert result.succeeded == []
    assert result.failed == [("a", "Keep2Share didn't confirm it"),
                             ("b", "Keep2Share didn't confirm it")]
