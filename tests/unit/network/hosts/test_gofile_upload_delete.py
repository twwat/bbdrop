"""Gofile upload (one multipart POST to the upload fleet) and delete."""

import json

import pytest

import src.network.hosts.gofile as gofile
from src.network.file_manager.client import FileInfo
from src.network.hosts.base import NeedsPremium
from src.network.hosts.gofile import (
    BAD_ID,
    DELETE_NOTE,
    LIMITS,
    NO_LINK,
    NO_TOKEN,
    TOKEN_REJECTED,
    UPLOAD_URL,
    GofileAdapter,
    GofileError,
    GofileRateLimited,
    account,
    key_digest,
)
from tests.unit.network.hosts.fake_client import FakeClient, Sent

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"   # never appears in any output
FOLDER = "9f8e7d6c-5b4a-3928-1716-151413121110"
FILE_ID = "d4c5e6f7-a8b9-4c0d-9e1f-2a3b4c5d6e7f"
LINK = "https://gofile.io/d/x7k2p9Qm"


def _body(status="ok", **data):
    out = {"status": status}
    if data:
        out["data"] = data
    return json.dumps(out).encode()


def _good(**over):
    data = {"downloadPage": LINK, "parentFolder": FOLDER, "id": FILE_ID, "name": "a.zip",
            "code": "Qp9w8eR7", "size": 4}
    data.update(over)
    return Sent(200, _body(**data))


@pytest.fixture
def f(tmp_path):
    path = tmp_path / "a.zip"
    path.write_bytes(b"data")
    return path


def _client(send_results=None, responses=None, key=TOKEN):
    return FakeClient(responses, key=key, host_id="gofile", send_results=send_results)


def test_upload_returns_folder_link(f):
    c = _client([_good()])
    r = GofileAdapter().upload(c, f)
    assert (r["url"], r["file_id"], r["upload_id"]) == (LINK, FOLDER, FOLDER)
    assert r["status"] == "success"
    assert r["raw_response"]["id"] == FILE_ID
    sent = c.sent[0]
    assert sent["url"] == UPLOAD_URL == "https://upload.gofile.io/uploadfile"
    assert sent["file_path"] == f
    assert sent["file_field"] == "file" and sent["follow_redirects"] is False
    assert sent["headers"] == [f"Authorization: Bearer {TOKEN}"]
    assert c.calls == []


def test_upload_without_a_token_sends_nothing(f):
    c = _client([_good()], key="")
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == NO_TOKEN
    assert c.sent == []


@pytest.mark.parametrize("over", [
    {"downloadPage": "https://evil.example/d/x7k2p9Qm"},
    {"downloadPage": "https://gofile.io/d/x7k2p9Qm/../../x"},
    {"downloadPage": "http://gofile.io/d/x7k2p9Qm"},
    {"downloadPage": None},
    {"parentFolder": "../x"},
    {"parentFolder": None},
])
def test_upload_without_usable_link_is_not_retried(f, over):
    c = _client([_good(**over)])
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == NO_LINK
    assert gofile._session_uploads == {}


def test_upload_data_not_a_dict_is_no_link(f):
    c = _client([Sent(200, b'{"status": "ok", "data": []}')])
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == NO_LINK


def test_upload_error_limits_message(f):
    c = _client([Sent(200, _body("error-limits"))])
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == LIMITS


def test_upload_not_premium(f):
    c = _client([Sent(200, _body("error-notPremium"))])
    with pytest.raises(NeedsPremium):
        GofileAdapter().upload(c, f)


def test_upload_refused_token_is_remembered(f):
    c = _client([Sent(401, _body("error-auth")), _good()])
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == TOKEN_REJECTED
    with pytest.raises(GofileError):
        GofileAdapter().upload(c, f)
    assert len(c.sent) == 1


def test_rate_limit_stops_everything_for_300s(f, clock):
    c = _client([Sent(200, _body("error-rateLimit")), _good(), _good()],
                responses=[(200, {}, _body()), (200, {}, _body())])
    with pytest.raises(GofileRateLimited):
        GofileAdapter().upload(c, f)
    with pytest.raises(GofileRateLimited):
        account(c)
    with pytest.raises(GofileRateLimited):
        GofileAdapter().upload(c, f)
    assert len(c.sent) == 1 and c.calls == []
    clock.advance(300)
    assert GofileAdapter().upload(c, f)["url"] == LINK
    assert len(c.sent) == 2


def test_upload_http_429_is_a_cooldown(f, clock):
    c = _client([Sent(429, b"slow down"), _good()])
    with pytest.raises(GofileRateLimited):
        GofileAdapter().upload(c, f)
    with pytest.raises(GofileRateLimited):
        GofileAdapter().upload(c, f)
    assert len(c.sent) == 1


def test_upload_unreadable_after_send_not_retryable(f):
    c = _client([Sent(502, b"<html>Bad gateway</html>")])
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert type(e.value) is GofileError
    assert str(e.value) == ("Gofile answered 502 after the upload — check your Gofile files "
                            "before uploading again")


def test_upload_empty_body_after_send_not_retryable(f):
    c = _client([Sent(200, b"")])
    with pytest.raises(GofileError):
        GofileAdapter().upload(c, f)


def test_upload_connection_failure_propagates_as_is(f):
    c = _client([ConnectionError("reset")])
    with pytest.raises(ConnectionError):
        GofileAdapter().upload(c, f)


def test_upload_records_session_upload_and_delete_forgets_it(f):
    c = _client([_good()], responses=[(200, {}, _body())])
    GofileAdapter().upload(c, f)
    digest = key_digest(TOKEN)
    assert gofile._session_uploads[digest] == {
        FOLDER: FileInfo(id=FOLDER, name="a.zip", is_folder=True)}
    GofileAdapter().delete(c, FOLDER)
    assert FOLDER not in gofile._session_uploads.get(digest, {})


def test_upload_raw_response_drops_tokens_and_email(f):
    c = _client([_good(guestToken="guest_secret", token="t2", email="a@b.c")])
    r = GofileAdapter().upload(c, f)
    text = repr(r)
    assert "guest_secret" not in text and "a@b.c" not in text and "'t2'" not in text


def test_upload_logs_never_hold_the_token(f):
    c = _client([Sent(401, _body("error-auth"))])
    with pytest.raises(GofileError):
        GofileAdapter().upload(c, f)
    assert all(TOKEN not in msg for _, msg in c.logs)
    assert any(level == "warning" for level, _ in c.logs)


@pytest.mark.parametrize("bad", ["https://gofile.io/d/x", "", "../x", FOLDER + "/x",
                                 FOLDER + ",other", "x7k2p9Qm"])
def test_delete_refuses_non_uuid_before_request(bad):
    c = _client()
    with pytest.raises(GofileError) as e:
        GofileAdapter().delete(c, bad)
    assert str(e.value) == BAD_ID.format(id=bad)
    assert c.calls == []


def test_delete_sends_contents_id():
    c = _client(responses=[(200, {}, _body())])
    r = GofileAdapter().delete(c, FOLDER)
    call = c.calls[0]
    assert (call.method, call.url) == ("DELETE", "https://api.gofile.io/contents")
    assert json.loads(call.body) == {"contentsId": FOLDER}
    assert call.headers["Authorization"] == f"Bearer {TOKEN}"
    assert r == {"status": "success", "file_id": FOLDER, "message": DELETE_NOTE,
                 "raw_response": {}}
    assert DELETE_NOTE == "deleted (in Gofile's recycle bin if it's switched on)"


def test_delete_failure_keeps_session_upload(f):
    c = _client([_good()], responses=[(200, {}, _body("error-owner"))])
    GofileAdapter().upload(c, f)
    with pytest.raises(GofileError):
        GofileAdapter().delete(c, FOLDER)
    assert FOLDER in gofile._session_uploads[key_digest(TOKEN)]


def test_delete_not_found_is_not_retried():
    c = _client(responses=[(200, {}, _body("error-notFound"))])
    with pytest.raises(GofileError):
        GofileAdapter().delete(c, FOLDER)


# ---- an account at its limit is remembered (no second archive streamed) ----

def _at_limit(f):
    c = _client([Sent(200, _body("error-limits")), _good(), _good()],
                responses=[(200, {}, _body())])
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == LIMITS
    assert len(c.sent) == 1
    return c


def test_limit_answer_stops_the_next_upload_before_it_sends(f):
    c = _at_limit(f)
    with pytest.raises(GofileError) as e:
        GofileAdapter().upload(c, f)
    assert str(e.value) == LIMITS
    assert len(c.sent) == 1 and c.calls == []


def test_limit_is_remembered_per_token(f):
    _at_limit(f)
    other = _client([_good()], key="tok_other_0123456789abcdef")
    assert GofileAdapter().upload(other, f)["url"] == LINK


def test_saving_credentials_clears_the_limit(f):
    c = _at_limit(f)
    GofileAdapter().on_credentials_saved()
    assert GofileAdapter().upload(c, f)["url"] == LINK
    assert len(c.sent) == 2


def test_a_delete_clears_the_limit(f):
    c = _at_limit(f)
    GofileAdapter().delete(c, FOLDER)
    assert GofileAdapter().upload(c, f)["url"] == LINK
    assert len(c.sent) == 2
