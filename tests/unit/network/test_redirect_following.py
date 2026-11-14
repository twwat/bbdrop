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
from src.network.file_host_client import FileHostClient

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
