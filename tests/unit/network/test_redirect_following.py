"""The one helper that follows redirects by hand, by the same-site rule.

FOLLOWLOCATION is never True: every hop is its own handle and each redirect
goes through `_follow_site_redirect`, so a key, token or password is never
sent to another site.
"""

import json
from unittest.mock import MagicMock, patch

import pycurl
import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network import file_host_client as fhc
from src.network.file_host_client import FileHostClient, SessionExpiredError
from tests.unit.network.test_filejoker_host import UPLOAD_OK

pytestmark = pytest.mark.unit

SITE = "https://filedot.to/"


@pytest.fixture(autouse=True)
def clear_live_hosts():
    fhc._live_hosts.clear()
    yield
    fhc._live_hosts.clear()


@pytest.fixture
def client(project_root):
    """A client built from the real shipped config, not a Mock."""
    data = json.loads((project_root / "assets" / "hosts" / "filedot.json").read_text(encoding="utf-8"))
    return FileHostClient(host_config=HostConfig.from_dict(data), bandwidth_counter=AtomicCounter())


def make_handle(status, headers=b"", body=b"", redirect_url=None):
    """A pycurl.Curl stand-in that replays a canned response."""
    curl = MagicMock()

    def _getinfo(option):
        if option == pycurl.RESPONSE_CODE:
            return status
        if option == pycurl.REDIRECT_URL:
            return redirect_url
        return None

    def _perform():
        for call_item in curl.setopt.call_args_list:
            if call_item[0][0] == pycurl.HEADERFUNCTION:
                call_item[0][1](headers)
            elif call_item[0][0] == pycurl.WRITEDATA:
                call_item[0][1].write(body)

    curl.getinfo.side_effect = _getinfo
    curl.perform.side_effect = _perform
    return curl


def url_of(handle):
    return next(c[0][1] for c in handle.setopt.call_args_list if c[0][0] == pycurl.URL)


def recorder():
    """A setup callback that records as_get for every hop."""
    seen = []

    def setup(curl, hop_url, as_get):
        seen.append(as_get)

    return setup, seen


def no_setup(curl, hop_url, as_get):
    pass


class TestPerformFollowing:

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_same_host_302_is_followed(self, mock_curl, client):
        h1 = make_handle(302, redirect_url="https://filedot.to/b")
        h2 = make_handle(200, body=b"ok")
        mock_curl.side_effect = [h1, h2]

        resp = client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert resp.status == 200
        assert resp.body == b"ok"
        assert resp.effective_url == "https://filedot.to/b"
        assert mock_curl.call_count == 2
        assert url_of(h1) == "https://filedot.to/a"
        assert url_of(h2) == "https://filedot.to/b"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_post_then_302_becomes_get(self, mock_curl, client):
        mock_curl.side_effect = [
            make_handle(302, redirect_url="https://filedot.to/b"),
            make_handle(200),
        ]
        setup, seen = recorder()

        client._perform_following("https://filedot.to/a", setup, site_url=SITE, what="Thing")

        assert seen == [False, True]

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_307_repeats_the_request(self, mock_curl, client):
        mock_curl.side_effect = [
            make_handle(307, redirect_url="https://filedot.to/b"),
            make_handle(200),
        ]
        setup, seen = recorder()

        client._perform_following("https://filedot.to/a", setup, site_url=SITE, what="Thing")

        assert seen == [False, False]

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_redirect_to_other_site_raises_naming_only_site(self, mock_curl, client):
        h1 = make_handle(302, redirect_url="https://evil.example/x?key=SECRET")
        mock_curl.side_effect = [h1]

        with pytest.raises(ValueError) as exc:
            client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert "https://evil.example" in str(exc.value)
        assert "SECRET" not in str(exc.value)
        assert mock_curl.call_count == 1
        h1.perform.assert_called_once()

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_https_to_http_raises(self, mock_curl, client):
        mock_curl.side_effect = [make_handle(302, redirect_url="http://filedot.to/x")]

        with pytest.raises(ValueError, match="from https"):
            client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_tld_move_is_followed_and_recorded(self, mock_curl, client):
        h2 = make_handle(200)
        mock_curl.side_effect = [make_handle(301, redirect_url="https://filedot.sc/x"), h2]

        client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert fhc._live_hosts == {"filedot.to": "filedot.sc"}
        assert url_of(h2) == "https://filedot.sc/x"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_relative_location_resolves_against_current_url(self, mock_curl, client):
        h2 = make_handle(200)
        mock_curl.side_effect = [make_handle(302, redirect_url="/?op=login"), h2]

        client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert url_of(h2) == "https://filedot.to/?op=login"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_too_many_hops_raises(self, mock_curl, client):
        mock_curl.side_effect = lambda: make_handle(302, redirect_url="https://filedot.to/again")

        with pytest.raises(ValueError) as exc:
            client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert str(exc.value) == "Thing redirected more than 5 times"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_redirect_without_location_is_returned(self, mock_curl, client):
        mock_curl.side_effect = [make_handle(302, body=b"moved")]

        resp = client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert resp.status == 302
        assert resp.body == b"moved"
        assert mock_curl.call_count == 1

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_headers_from_every_hop_are_kept(self, mock_curl, client):
        mock_curl.side_effect = [
            make_handle(302, headers=b"Set-Cookie: a=1\r\n", redirect_url="https://filedot.to/b"),
            make_handle(200, headers=b"Set-Cookie: b=2\r\n"),
        ]

        resp = client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        assert "Set-Cookie: a=1" in resp.header_text
        assert "Set-Cookie: b=2" in resp.header_text

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_every_handle_is_closed(self, mock_curl, client):
        h1 = make_handle(302, redirect_url="https://filedot.to/b")
        h2 = make_handle(200)
        mock_curl.side_effect = [h1, h2]

        client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        h1.close.assert_called_once()
        h2.close.assert_called_once()

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_handle_is_closed_when_the_redirect_is_refused(self, mock_curl, client):
        h1 = make_handle(302, redirect_url="https://evil.example/x")
        mock_curl.side_effect = [h1]

        with pytest.raises(ValueError):
            client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        h1.close.assert_called_once()

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_followlocation_never_true(self, mock_curl, client):
        handles = [
            make_handle(302, redirect_url="https://filedot.to/b"),
            make_handle(301, redirect_url="https://filedot.sc/c"),
            make_handle(307, redirect_url="https://filedot.sc/d"),
            make_handle(200),
        ]
        mock_curl.side_effect = handles

        client._perform_following("https://filedot.to/a", no_setup, site_url=SITE, what="Thing")

        for handle in handles:
            values = [c[0][1] for c in handle.setopt.call_args_list
                      if c[0][0] == pycurl.FOLLOWLOCATION]
            assert values and not any(values)


class TestSiteBaseUrl:

    def test_prefers_login_url(self, client):
        assert client._site_base_url("https://fallback.example/") == client.config.login_url

    def test_falls_back_to_user_info_url(self, client):
        client.config.login_url = None
        client.config.user_info_url = "https://filedot.to/info"
        assert client._site_base_url("https://fallback.example/") == "https://filedot.to/info"

    def test_falls_back_to_the_url_being_fetched(self, client):
        client.config.login_url = None
        client.config.user_info_url = None
        assert client._site_base_url("https://fallback.example/") == "https://fallback.example/"


# --- Every shared request goes through the helper -----------------------------

EVIL = "https://evil.example/"


def host_client(project_root, name, **attrs):
    """A client built from a shipped host config, with no login."""
    data = json.loads((project_root / "assets" / "hosts" / f"{name}.json").read_text(encoding="utf-8"))
    client = FileHostClient(host_config=HostConfig.from_dict(data), bandwidth_counter=AtomicCounter())
    for attr, value in attrs.items():
        setattr(client, attr, value)
    return client


def options(handle, option):
    return [c[0][1] for c in handle.setopt.call_args_list if c[0][0] == option]


def call_through(func, *args, **kwargs):
    return func(*args, **kwargs)


def test_no_followlocation_true_left_in_shared_layer(project_root):
    source = (project_root / "src" / "network" / "file_host_client.py").read_text(encoding="utf-8")
    assert "FOLLOWLOCATION, True" not in source
    assert "FOLLOWLOCATION, follow_redirects" not in source


@patch("src.network.file_host_client.pycurl.Curl")
def test_upload_302_to_result_page_sends_file_once(mock_curl, project_root, tmp_path):
    client = host_client(project_root, "filejoker", cookie_jar={"xfss": "abc"})
    client._upload_form = ("https://fs80.filejoker.net/upload/240", {"srv_id": "240"})
    upload = make_handle(302, redirect_url="https://filejoker.net/?op=upload_result&st=OK&fn=abc")
    result_page = make_handle(200, body=UPLOAD_OK.encode())
    mock_curl.side_effect = [upload, result_page]
    archive = tmp_path / "gallery.zip"
    archive.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    with patch.object(client, "_acquire_session_id", return_value="S"):
        result = client._upload_standard(archive)

    assert [bool(options(h, pycurl.HTTPPOST)) for h in (upload, result_page)] == [True, False]
    assert options(result_page, pycurl.HTTPGET) == [1]
    assert url_of(result_page) == "https://filejoker.net/?op=upload_result&st=OK&fn=abc"
    assert result["url"] == "https://filejoker.net/w560fbvz3t4g"


def _request_my_files(client):
    return client.request("GET", "https://filedot.to/?op=my_files", reauth=False)


def _get_user_info(client):
    with patch.object(client, "_with_token_retry", call_through):
        return client.get_user_info()


def _delete_file(client):
    with patch.object(client, "_with_token_retry", call_through):
        return client.delete_file("abc123")


@pytest.mark.parametrize("operation", [_request_my_files, _get_user_info, _delete_file])
@patch("src.network.file_host_client.pycurl.Curl")
def test_session_redirect_to_login_raises_session_expired(mock_curl, operation, project_root):
    client = host_client(project_root, "filedot", cookie_jar={"xfss": "abc"}, auth_token="S")
    mock_curl.side_effect = [make_handle(302, redirect_url="/?op=login"), make_handle(200, body=b"login")]

    with pytest.raises(SessionExpiredError):
        operation(client)

    assert mock_curl.call_count == 2


@patch("src.network.file_host_client.pycurl.Curl")
def test_request_follows_a_site_moving_back(mock_curl, project_root):
    client = host_client(project_root, "filedot")
    fhc._live_hosts["filedot.to"] = "filedot.sc"
    first = make_handle(301, redirect_url="https://filedot.to/x")
    mock_curl.side_effect = [first, make_handle(200, body=b"ok")]

    status, _headers, body = client.request("GET", "https://filedot.to/x", reauth=False)

    assert url_of(first) == "https://filedot.sc/x"
    assert (status, body) == (200, b"ok")
    assert fhc._live_hosts == {}


TOKEN_URL = "https://rapidgator.net/api/v2/file/info?token=SECRETTOK"


@pytest.mark.parametrize("answer", [
    lambda: make_handle(302, redirect_url=EVIL),
    lambda: make_handle(401),
    lambda: make_handle(302, redirect_url=TOKEN_URL),
], ids=["cross-site", "401", "endless"])
@patch("src.network.file_host_client.pycurl.Curl")
def test_request_errors_never_carry_the_token(mock_curl, answer, project_root):
    client = host_client(project_root, "rapidgator", auth_token="SECRETTOK")
    mock_curl.side_effect = lambda: answer()

    with patch.object(client, "_refresh_auth_token"):
        with pytest.raises(ValueError) as exc:
            client.request("GET", TOKEN_URL, reauth=True)

    assert "SECRETTOK" not in str(exc.value)


@patch("src.network.file_host_client.pycurl.Curl")
def test_request_reauth_false_returns_401_without_retry(mock_curl, project_root):
    client = host_client(project_root, "rapidgator", auth_token="T")
    mock_curl.side_effect = [make_handle(401, body=b"no")]

    with patch.object(client, "_refresh_auth_token") as refresh:
        status, _headers, body = client.request("GET", TOKEN_URL, reauth=False)

    assert (status, body) == (401, b"no")
    assert mock_curl.call_count == 1
    refresh.assert_not_called()


@pytest.mark.parametrize("host, attrs, operation", [
    ("rapidgator", {}, lambda c: c._login_token_based("u:p")),
    ("filedot", {"cookie_jar": {"xfss": "abc"}}, lambda c: c._acquire_session_id("")),
    ("filedot", {"cookie_jar": {"xfss": "abc"}}, lambda c: c._session_is_alive()),
    ("katfile", {"auth_token": "KEY"}, lambda c: c.get_user_info()),
    ("filejoker", {"cookie_jar": {"xfss": "abc"}, "auth_token": "S"}, lambda c: c.delete_file("abc123")),
], ids=["login_token_based", "acquire_session_id", "session_is_alive", "get_user_info", "delete_file"])
@patch("src.network.file_host_client.pycurl.Curl")
def test_cross_site_redirect_refused_for_every_operation(mock_curl, host, attrs, operation, project_root):
    client = host_client(project_root, host, **attrs)
    first = make_handle(302, redirect_url=EVIL)
    mock_curl.side_effect = [first]

    with pytest.raises(ValueError, match="https://evil.example"):
        operation(client)

    assert mock_curl.call_count == 1
    first.perform.assert_called_once()
