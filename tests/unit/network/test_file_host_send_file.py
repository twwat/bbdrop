"""FileHostClient.send_file: the one place a file is streamed to a host."""

import os
from unittest.mock import Mock

import pycurl
import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.file_host_client import FileHostClient, _Response

pytestmark = pytest.mark.unit

URL = "https://up.example.com/upload"


@pytest.fixture
def client():
    return FileHostClient(HostConfig(name="T"), AtomicCounter())


def _ok():
    return _Response(200, b"ok", "", URL)


def _capture_once(client):
    """Patch _perform_once; return the list its calls are recorded in."""
    calls = []

    def fake(url, setup, as_get=False):
        calls.append((url, setup, as_get))
        return _ok(), None

    client._perform_once = fake
    return calls


def _opts(curl):
    """setopt calls as a dict (last value wins)."""
    return {c.args[0]: c.args[1] for c in curl.setopt.call_args_list}


def _file(tmp_path, name="a.zip"):
    path = tmp_path / name
    path.write_bytes(b"data")
    return path


def test_send_file_posts_multipart_with_extra_fields(client, tmp_path):
    path = _file(tmp_path)
    calls = _capture_once(client)

    response = client.send_file(
        URL, path, file_field="file[]", extra_fields=[("did", "0")],
        headers=["Authorization: Bearer K"], follow_redirects=False)

    assert response.status == 200
    curl = Mock()
    calls[0][1](curl, URL, False)
    opts = _opts(curl)
    assert opts[pycurl.HTTPPOST] == [
        ("file[]", (pycurl.FORM_FILE, os.fsencode(str(path)),
                    pycurl.FORM_FILENAME, "a.zip")),
        ("did", "0"),
    ]
    assert opts[pycurl.HTTPHEADER] == ["Authorization: Bearer K", "Expect:"]
    assert opts[pycurl.USERAGENT] == client._USER_AGENT
    assert opts[pycurl.NOPROGRESS] is False
    assert opts[pycurl.LOW_SPEED_LIMIT] == 1024
    assert opts[pycurl.LOW_SPEED_TIME] == client.config.inactivity_timeout
    assert pycurl.COOKIE not in opts
    assert pycurl.TIMEOUT not in opts


def test_send_file_sets_cookie_and_total_timeout(client, tmp_path):
    client.config.upload_timeout = 99
    calls = _capture_once(client)
    client.send_file(URL, _file(tmp_path), file_field="f", cookie_str="a=b",
                     follow_redirects=False)
    curl = Mock()
    calls[0][1](curl, URL, False)
    opts = _opts(curl)
    assert opts[pycurl.COOKIE] == "a=b"
    assert opts[pycurl.TIMEOUT] == 99
    assert opts[pycurl.HTTPHEADER] == ["Expect:"]


def test_send_file_without_following_makes_one_request(client, tmp_path):
    client._perform_once = Mock(return_value=(_ok(), None))
    client._perform_following = Mock()

    client.send_file(URL, _file(tmp_path), file_field="f", follow_redirects=False)

    client._perform_once.assert_called_once()
    assert client._perform_once.call_args.args[0] == URL
    client._perform_following.assert_not_called()


def test_send_file_following_uses_perform_following(client, tmp_path):
    client._perform_following = Mock(return_value=_ok())
    client._perform_once = Mock()

    client.send_file(URL, _file(tmp_path), file_field="f", what="Upload")

    client._perform_following.assert_called_once()
    args = client._perform_following.call_args
    assert args.args[0] == URL
    assert args.kwargs["what"] == "Upload"
    assert args.kwargs["site_url"] == client._site_base_url(URL)
    client._perform_once.assert_not_called()


def test_send_file_http11_sets_http_version(client, tmp_path):
    calls = _capture_once(client)
    client.send_file(URL, _file(tmp_path), file_field="f", http11=True,
                     follow_redirects=False)
    curl = Mock()
    calls[0][1](curl, URL, False)
    assert _opts(curl)[pycurl.HTTP_VERSION] == pycurl.CURL_HTTP_VERSION_1_1

    calls.clear()
    client.send_file(URL, _file(tmp_path), file_field="f", follow_redirects=False)
    curl = Mock()
    calls[0][1](curl, URL, False)
    assert pycurl.HTTP_VERSION not in _opts(curl)


def test_send_file_reports_progress_through_xferinfo(client, tmp_path):
    calls = _capture_once(client)
    client.send_file(URL, _file(tmp_path), file_field="f", follow_redirects=False)
    curl = Mock()
    calls[0][1](curl, URL, False)
    opts = _opts(curl)
    assert opts[pycurl.XFERINFOFUNCTION] == client._xferinfo_callback
    assert opts[pycurl.NOPROGRESS] is False


def test_send_file_put_rewinds_on_each_hop(client, tmp_path):
    path = _file(tmp_path)
    positions = []
    option_sets = []

    def fake(url, setup, as_get=False):
        # Two hops through the same setup (a 307/308 repeats the upload).
        for _hop in range(2):
            curl = Mock()
            setup(curl, url, as_get)
            opts = _opts(curl)
            option_sets.append(opts)
            body = opts[pycurl.READDATA]
            positions.append(body.tell())
            body.read(2)  # the hop consumes part of the file
        return _ok(), None

    client._perform_once = fake
    client.send_file(URL, path, file_field="f", put=True, follow_redirects=False)

    assert positions == [0, 0]
    assert option_sets[0][pycurl.UPLOAD] == 1
    assert option_sets[0][pycurl.INFILESIZE] == 4
    assert pycurl.HTTPPOST not in option_sets[0]
    # The file handle is closed once send_file returns.
    assert option_sets[0][pycurl.READDATA].closed


def test_send_file_after_redirect_sends_get_without_file(client, tmp_path):
    calls = _capture_once(client)
    client.send_file(URL, _file(tmp_path), file_field="f", follow_redirects=False)
    curl = Mock()
    calls[0][1](curl, URL, True)
    opts = _opts(curl)
    assert opts[pycurl.HTTPGET] == 1
    assert pycurl.HTTPPOST not in opts
    assert pycurl.UPLOAD not in opts
