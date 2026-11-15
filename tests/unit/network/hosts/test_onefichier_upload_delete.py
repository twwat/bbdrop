"""1fichier upload (node, send, end.pl) and delete (file/rm.cgi)."""

import json
from unittest.mock import ANY, patch

import pytest

import src.network.hosts.onefichier as onefichier
from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.file_host_client import FileHostClient, UploadRejectedError
from src.network.file_manager.client import FileInfo
from src.network.hosts.onefichier import (
    BAD_NODE,
    DELETE_REFUSED,
    KEY_REJECTED,
    NO_LINK,
    TRASH_NOTE,
    OneFichierAdapter,
    OneFichierError,
    key_digest,
    link_id,
    remove_files,
)
from tests.unit.network.hosts.fake_client import FakeClient, Sent

pytestmark = pytest.mark.unit

NODE_URL = "https://api.1fichier.com/v1/upload/get_upload_server.cgi"
RM_URL = "https://api.1fichier.com/v1/file/rm.cgi"
LINK = "https://1fichier.com/?k3j4h5g6f7"


def _ok(**fields):
    return (200, {}, json.dumps(fields).encode())


def _node(url="up7.1fichier.com", uid="AbCdE12345"):
    return _ok(url=url, id=uid)


def _end(download=LINK, name="a.zip", size="123"):
    return _ok(incoming=0, links=[{"download": download, "filename": name, "size": size,
                                   "remove": "", "whirlpool": "00"}])


def _no_links():
    return _ok(incoming=0, links=[])


@pytest.fixture
def f(tmp_path):
    path = tmp_path / "a.zip"
    path.write_bytes(b"data")
    return path


def _upload(c, f):
    return OneFichierAdapter().upload(c, f)


# ----------------------------------------------------------------- link_id

def test_link_id_strips_affiliate_suffix():
    assert link_id("https://1fichier.com/?abcde12345&af=99") == "abcde12345"


def test_link_id_on_another_domain():
    assert link_id("https://dl4free.com/?abcde12345") == "abcde12345"


@pytest.mark.parametrize("url", [
    "https://1fichier.com/?AB",                 # too short
    "https://1fichier.com/?ABCDE12345",         # upper case is not lowercased
    "https://1fichier.com/?" + "a" * 21,        # too long
    "https://1fichier.com/",                    # no ?
    "https://1fichier.com/?abc/def12",
    "",
    None,
])
def test_link_id_rejects_junk(url):
    assert link_id(url) is None


# ------------------------------------------------------------------ upload

def test_upload_runs_the_three_steps(f):
    c = FakeClient([_node(), _end()], send_results=[Sent(302)])
    r = _upload(c, f)
    assert r == {"status": "success", "url": LINK, "upload_id": "k3j4h5g6f7",
                 "file_id": "k3j4h5g6f7", "raw_response": ANY}
    assert r["raw_response"]["links"][0]["download"] == LINK
    sent = c.sent[0]
    assert sent["url"] == "https://up7.1fichier.com/upload.cgi?id=AbCdE12345"
    assert sent["file_path"] == f
    assert sent["file_field"] == "file[]"
    assert sent["follow_redirects"] is False and sent["http11"] is True
    assert sent["headers"] == ["Authorization: Bearer KEY123"]
    assert c.calls[0].url == NODE_URL
    end = c.calls[-1]
    assert end.method == "GET"
    assert end.url == "https://up7.1fichier.com/end.pl?xid=AbCdE12345"
    assert end.headers == {"JSON": "1"}
    assert end.follow_redirects is False and end.reauth is False
    assert len(c.calls) == 2


def test_node_name_is_lowercased(f):
    c = FakeClient([_node(url="UP7.1FICHIER.COM"), _end()], send_results=[Sent(302)])
    _upload(c, f)
    assert c.sent[0]["url"].startswith("https://up7.1fichier.com/")


def test_link_on_another_domain_keeps_that_domain(f):
    c = FakeClient([_node(), _end(download="https://dl4free.com/?abcde12345")],
                   send_results=[Sent(302)])
    r = _upload(c, f)
    assert r["url"] == "https://dl4free.com/?abcde12345"
    assert r["file_id"] == r["upload_id"] == "abcde12345"


def test_upload_records_the_file_for_this_session(f):
    digest = key_digest("KEY123")
    onefichier._inventory[digest] = (1.0, {})
    c = FakeClient([_node(), _end(name="Name.zip", size="456")], send_results=[Sent(302)])
    _upload(c, f)
    expected = FileInfo(id="k3j4h5g6f7", name="Name.zip", is_folder=False, size=456)
    assert onefichier._session_uploads[digest]["k3j4h5g6f7"] == expected
    assert onefichier._inventory[digest][1]["k3j4h5g6f7"] == expected


def test_upload_without_a_scanned_inventory_creates_none(f):
    c = FakeClient([_node(), _end()], send_results=[Sent(302)])
    _upload(c, f)
    assert onefichier._inventory == {}


@pytest.mark.parametrize("node,uid", [
    ("evil.example", "AbC123"),
    ("up.1fichier.com.evil.io", "AbC123"),
    ("evil.com/x.1fichier.com", "AbC123"),
    ("1fichier.com", "AbC123"),
    ("up7.1fichier.com", "a/b"),
    ("up7.1fichier.com", ""),
    ("up7.1fichier.com", "a" * 65),
])
def test_bad_upload_server_is_refused_and_gets_no_key(f, node, uid):
    c = FakeClient([_node(url=node, uid=uid)], send_results=[])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == BAD_NODE.format(site=node[:100])
    assert c.sent == []
    assert len(c.calls) == 1


def test_bad_upload_server_name_is_cut_to_100_characters(f):
    c = FakeClient([_node(url="x" * 300)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == BAD_NODE.format(site="x" * 100)


def test_missing_upload_server_is_refused(f):
    c = FakeClient([_ok(status="KO", message="no")])
    with pytest.raises(OneFichierError):
        _upload(c, f)
    assert c.sent == []


def test_upload_page_200_without_link_is_a_refusal_with_email_scrubbed(f):
    page = b"<html><body><p>Quota   exceeded\nfor a@b.c</p></body></html>"
    c = FakeClient([_node(), _no_links()], send_results=[Sent(200, page)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == "1fichier refused the upload: Quota exceeded for [email]"
    assert "a@b.c" not in str(e.value)
    assert isinstance(e.value, UploadRejectedError)
    assert len(c.sent) == 1
    assert sum(1 for call in c.calls if "end.pl" in call.url) == 1   # one try


def test_upload_page_text_is_cut_to_200_characters(f):
    page = ("<p>" + "x" * 500 + "</p>").encode()
    c = FakeClient([_node(), _no_links()], send_results=[Sent(200, page)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == "1fichier refused the upload: " + "x" * 200


def test_upload_page_200_with_link_is_success(f):
    c = FakeClient([_node(), _end()], send_results=[Sent(200, b"<html>ok</html>")])
    r = _upload(c, f)
    assert r["status"] == "success" and r["url"] == LINK


def test_upload_page_200_end_pl_failure_is_a_refusal_not_a_retry(f):
    def boom(call):
        raise OSError("network down")

    c = FakeClient([_node(), boom], send_results=[Sent(200, b"<p>Internal Error</p>")])
    with pytest.raises(OneFichierError):
        _upload(c, f)
    assert len(c.sent) == 1


def test_upload_key_rejected_is_remembered(f):
    c = FakeClient([_node()], send_results=[Sent(401)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == KEY_REJECTED
    assert key_digest("KEY123") in onefichier._rejected
    assert onefichier._saved_rejection() == key_digest("KEY123")
    calls, sent = len(c.calls), len(c.sent)
    with pytest.raises(OneFichierError) as e2:
        _upload(c, f)                     # no response is scripted: any request would raise
    assert str(e2.value) == KEY_REJECTED
    assert (len(c.calls), len(c.sent)) == (calls, sent)


def test_upload_403_is_a_rejection_too(f):
    c = FakeClient([_node()], send_results=[Sent(403)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == KEY_REJECTED
    assert key_digest("KEY123") in onefichier._rejected


def test_key_rejected_while_waiting_is_never_sent_to_the_node(f):
    """Another thread's 401 lands between the node request and the upload."""
    digest = key_digest("KEY123")

    def node_then_rejection(call):
        onefichier._record_rejection(c, digest)
        return _node()

    c = FakeClient([node_then_rejection], send_results=[])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == KEY_REJECTED
    assert c.sent == []


def test_upload_other_status_is_retryable(f):
    c = FakeClient([_node()], send_results=[Sent(500)])
    with pytest.raises(Exception) as e:
        _upload(c, f)
    assert str(e.value) == "1fichier upload answered 500"
    assert not isinstance(e.value, UploadRejectedError)


def test_end_pl_without_links_retries_then_stops(f, clock):
    c = FakeClient([_node()] + [_no_links()] * 5, send_results=[Sent(302)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == NO_LINK
    assert isinstance(e.value, ValueError)
    assert len(c.sent) == 1
    assert sum(1 for call in c.calls if "end.pl" in call.url) == 5
    assert clock.sleeps.count(2) == 4


def test_end_pl_link_on_third_read(f):
    c = FakeClient([_node(), _no_links(), _ok(links=[{"download": "junk"}]), _end()],
                   send_results=[Sent(302)])
    r = _upload(c, f)
    assert r["url"] == LINK
    assert len(c.sent) == 1


def test_end_pl_errors_never_cause_a_second_upload(f):
    def boom(call):
        raise OSError("reset")

    c = FakeClient([_node(), boom, (200, {}, b"not json"), (500, {}, b""), boom, boom],
                   send_results=[Sent(302)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == NO_LINK
    assert len(c.sent) == 1


def test_end_pl_does_not_carry_the_key(f):
    c = FakeClient([_node(), _end()], send_results=[Sent(302)])
    _upload(c, f)
    assert "KEY123" not in json.dumps(c.calls[-1].headers)
    assert all("KEY123" not in msg for _lvl, msg in c.logs)


# ------------------------------------------------------------------ delete

def test_remove_files_matches_by_link_id_on_any_domain():
    c = FakeClient([_ok(status="OK", removed=1, urls=["https://dl4free.com/?abcde12345&af=1"])])
    removed, answer = remove_files(c, ["abcde12345"])
    assert removed == {"abcde12345"}
    assert answer["removed"] == 1
    body = json.loads(c.calls[0].body)
    assert c.calls[0].url == RM_URL
    assert body == {"files": [{"url": "https://1fichier.com/?abcde12345"}]}


def test_remove_files_batch_counts_only_listed_ids():
    c = FakeClient([_ok(status="KO", removed=1, urls=["https://1fichier.com/?aaaaa11111"])])
    removed, _ = remove_files(c, ["aaaaa11111", "bbbbb22222"])
    assert removed == {"aaaaa11111"}


def test_remove_files_single_id_counts_when_removed_is_positive_but_urls_empty():
    c = FakeClient([_ok(status="KO", removed=1, urls=[])])
    removed, _ = remove_files(c, ["aaaaa11111"])
    assert removed == {"aaaaa11111"}


def test_remove_files_nothing_removed():
    c = FakeClient([_ok(status="KO", removed=0, urls=[])])
    removed, _ = remove_files(c, ["aaaaa11111"])
    assert removed == set()


def test_remove_files_drops_removed_ids_from_the_inventory():
    digest = key_digest("KEY123")
    keep = FileInfo(id="bbbbb22222", name="b", is_folder=False)
    gone = FileInfo(id="aaaaa11111", name="a", is_folder=False)
    onefichier._inventory[digest] = (1.0, {"aaaaa11111": gone, "bbbbb22222": keep})
    c = FakeClient([_ok(status="OK", removed=1, urls=["https://1fichier.com/?aaaaa11111"])])
    remove_files(c, ["aaaaa11111"])
    assert onefichier._inventory[digest][1] == {"bbbbb22222": keep}


def test_delete_ko_with_url_listed_is_success_and_notes_trash():
    digest = key_digest("KEY123")
    info = FileInfo(id="k3j4h5g6f7", name="a", is_folder=False)
    onefichier._session_uploads[digest] = {"k3j4h5g6f7": info}
    c = FakeClient([_ok(status="KO", removed=1, urls=[LINK])])
    r = OneFichierAdapter().delete(c, "k3j4h5g6f7")
    assert r == {"status": "success", "file_id": "k3j4h5g6f7", "message": TRASH_NOTE,
                 "raw_response": ANY}
    assert ("info", f"k3j4h5g6f7 {TRASH_NOTE}") in c.logs
    assert "k3j4h5g6f7" not in onefichier._session_uploads[digest]


def test_delete_refused_names_the_setting():
    c = FakeClient([_ok(status="KO", removed=0, urls=[], message="x")])
    with pytest.raises(OneFichierError) as e:
        OneFichierAdapter().delete(c, "k3j4h5g6f7")
    assert str(e.value) == DELETE_REFUSED.format(message="x")


def test_delete_goes_through_the_guards():
    c = FakeClient([(401, {}, b"")])
    with pytest.raises(OneFichierError):
        OneFichierAdapter().delete(c, "k3j4h5g6f7")
    assert key_digest("KEY123") in onefichier._rejected


# ------------------------------------------------- the real client's hand-off

def test_client_upload_file_reaches_adapter(f):
    with open("assets/hosts/1fichier.json", encoding="utf-8") as fh:
        config = HostConfig.from_dict(json.load(fh))
    client = FileHostClient(config, AtomicCounter(), credentials="KEY123", host_id="1fichier")
    requests = [_node(), _end()]
    with patch.object(client, "send_file", return_value=Sent(302)) as send, \
         patch.object(client, "request", side_effect=lambda *a, **k: requests.pop(0)) as req:
        r = client.upload_file(f)
    assert (r.get("upload_id") or r.get("file_id")) == "k3j4h5g6f7"
    assert r["url"] == LINK
    send.assert_called_once()
    assert send.call_args.kwargs["headers"] == ["Authorization: Bearer KEY123"]
    assert req.call_count == 2


# ------------------------------------------- 404/410 never repeat (ban rule)

@pytest.mark.parametrize("status", [404, 410])
def test_upload_node_404_410_stops_and_is_not_retried(f, status):
    from src.network.hosts.onefichier import STOPPED_STATUS, OneFichierGone

    c = FakeClient([_node()], send_results=[Sent(status)])
    with pytest.raises(OneFichierGone) as e:
        _upload(c, f)
    assert str(e.value) == STOPPED_STATUS.format(status=status)
    assert isinstance(e.value, UploadRejectedError)     # the worker never retries it
    assert onefichier._rejected == set()
    assert (len(c.calls), len(c.sent)) == (1, 1)        # no end.pl read either


@pytest.mark.parametrize("status", [404, 410])
def test_end_pl_404_410_stops_at_the_first_answer(f, clock, status):
    c = FakeClient([_node(), (status, {}, b"")], send_results=[Sent(302)])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == NO_LINK
    assert sum(1 for call in c.calls if "end.pl" in call.url) == 1
    assert clock.sleeps.count(2) == 0
    assert len(c.sent) == 1


def test_refused_upload_server_shows_1fichiers_message_scrubbed(f):
    c = FakeClient([_ok(status="KO", message="Upload forbidden for a@b.example - over quota")],
                   send_results=[])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == "1fichier refused the upload: Upload forbidden for [email] - over quota"
    assert "outside 1fichier.com" not in str(e.value)
    assert c.sent == [] and len(c.calls) == 1


# ---------------- a node or end.pl 404/410 stops every later upload with the key

@pytest.mark.parametrize("status", [404, 410])
def test_node_404_stops_the_next_galleries_without_a_request(f, status):
    from src.network.hosts.onefichier import STOPPED_STATUS, OneFichierGone

    c = FakeClient([_node()], send_results=[Sent(status)])
    with pytest.raises(OneFichierGone):
        _upload(c, f)                                   # gallery 1
    calls, sent = len(c.calls), len(c.sent)
    for _ in range(3):                                  # galleries 2..4
        with pytest.raises(OneFichierGone) as e:
            _upload(c, f)
        assert str(e.value) == STOPPED_STATUS.format(status=status)
    assert (len(c.calls), len(c.sent)) == (calls, sent) == (1, 1)


@pytest.mark.parametrize("status", [404, 410])
def test_end_pl_404_stops_the_next_galleries_without_a_request(f, status):
    from src.network.hosts.onefichier import STOPPED_STATUS, OneFichierGone

    c = FakeClient([_node(), (status, {}, b"")], send_results=[Sent(302)])
    with pytest.raises(OneFichierError) as first:
        _upload(c, f)                                   # gallery 1: the file was sent
    assert str(first.value) == NO_LINK
    with pytest.raises(OneFichierGone) as e:
        _upload(c, f)                                   # gallery 2
    assert str(e.value) == STOPPED_STATUS.format(status=status)
    assert (len(c.calls), len(c.sent)) == (2, 1)


def test_node_404_stop_is_per_key_and_forgotten_on_restart(f):
    from tests.unit.network.hosts.fake_client import clear_state

    c = FakeClient([_node(), _node(), _end(), _node(), _end()],
                   send_results=[Sent(404), Sent(302), Sent(302)])
    with pytest.raises(OneFichierError):
        _upload(c, f)
    c.auth_token = "OTHERKEY"
    assert _upload(c, f)["url"] == LINK                 # another key still uploads
    c.auth_token = "KEY123"
    clear_state()                                       # an app restart
    assert _upload(c, f)["url"] == LINK
    assert len(c.sent) == 3


@pytest.mark.parametrize("answer", [_ok(status="KO"), _ok(status="KO", message=""),
                                    _ok(status="KO", message=None)])
def test_refused_upload_server_without_a_message_says_so(f, answer):
    c = FakeClient([answer], send_results=[])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == "1fichier refused the upload: no reason given"


def test_upload_page_200_without_text_says_no_reason_given(f):
    c = FakeClient([_node(), _no_links()], send_results=[Sent(200, b"<html><body> </body></html>")])
    with pytest.raises(OneFichierError) as e:
        _upload(c, f)
    assert str(e.value) == "1fichier refused the upload: no reason given"
