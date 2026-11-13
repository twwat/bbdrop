"""Following a file host that moved to another TLD (filedot.to -> filedot.sc).

On 2026-11-13 filedot.to began answering every request with
`301 -> https://filedot.sc/...`. The login GET did not follow redirects, so it
saw no form and no cookies, and the POST was turned into a GET by the 301 --
login failed with "No session cookies received". Login now follows a redirect
only to the same name on another TLD and sends the session's requests there.
"""

from unittest.mock import MagicMock, Mock, patch

import pycurl
import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network import file_host_client as fhc
from src.network.file_host_client import FileHostClient

LOGIN_FORM = (
    '<form method="POST" action="https://filedot.sc/" name="FL">'
    '<input type="hidden" name="op" value="login">'
    '<input type="hidden" name="token" value="tok123">'
    '<input type="text" name="login" value="">'
    '</form>'
)


@pytest.fixture(autouse=True)
def clear_live_hosts():
    fhc._live_hosts.clear()
    yield
    fhc._live_hosts.clear()


@pytest.fixture
def filedot_config():
    config = Mock(spec=HostConfig)
    config.name = "Filedot"
    config.requires_auth = True
    config.auth_type = "session"
    config.login_url = "https://filedot.to/login"
    config.login_fields = {
        "op": "login", "login": "{username}", "password": "{password}", "redirect": ""}
    config.captcha_regex = None
    config.captcha_field = "code"
    config.captcha_transform = None
    config.session_token_ttl = 3600
    config.stale_token_patterns = []
    config.check_body_on_success = False
    return config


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


def build_client(config):
    return FileHostClient(host_config=config, bandwidth_counter=AtomicCounter())


@pytest.mark.unit
class TestIsDomainMove:

    @pytest.mark.parametrize("target", ["filedot.sc", "filedot.st", "FILEDOT.XYZ"])
    def test_same_name_other_tld(self, target):
        assert fhc._is_domain_move("filedot.to", target)

    @pytest.mark.parametrize("target", [
        "filedot.to",            # not a move
        "evil.com",
        "filedot.evil.com",
        "notfiledot.sc",
        "filedot.sc.evil.com",
    ])
    def test_rejected(self, target):
        assert not fhc._is_domain_move("filedot.to", target)

    def test_configured_host_with_subdomain_never_moves(self):
        assert not fhc._is_domain_move("www.filedot.to", "www.filedot.sc")


@pytest.mark.unit
class TestSiteUrl:

    def test_unchanged_when_site_has_not_moved(self):
        assert fhc._site_url("https://filedot.to/upload") == "https://filedot.to/upload"

    def test_rewrites_host_keeps_path_and_query(self):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        assert fhc._site_url("https://filedot.to/files/?fld_id=0") == "https://filedot.sc/files/?fld_id=0"
        assert fhc._site_url("https://filedot.to/") == "https://filedot.sc/"

    def test_other_hosts_untouched(self):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        assert fhc._site_url("https://fs32.cobytes.cc/cgi-bin/upload.cgi") == \
            "https://fs32.cobytes.cc/cgi-bin/upload.cgi"
        assert fhc._site_url("{server}/upload.cgi") == "{server}/upload.cgi"
        assert fhc._site_url("") == ""


@pytest.mark.unit
class TestLoginFollowsMovedSite:

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_login_follows_move_and_posts_to_new_domain(self, mock_curl, filedot_config):
        moved = make_handle(301, redirect_url="https://filedot.sc/login")
        page = make_handle(200, body=LOGIN_FORM.encode())
        post = make_handle(
            200, headers=b"HTTP/1.1 200 OK\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n")
        mock_curl.side_effect = [moved, page, post]

        client = build_client(filedot_config)
        client._login_session_based("user:pass")

        assert url_of(moved) == "https://filedot.to/login"
        assert url_of(page) == "https://filedot.sc/login"
        assert url_of(post) == "https://filedot.sc/login"
        fields = next(c[0][1] for c in post.setopt.call_args_list
                      if c[0][0] == pycurl.POSTFIELDS)
        assert "token=tok123" in fields and "login=user" in fields
        assert client.cookie_jar == {"xfss": "abc"}
        assert fhc._live_hosts == {"filedot.to": "filedot.sc"}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_later_login_starts_on_live_domain(self, mock_curl, filedot_config):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        page = make_handle(200, body=LOGIN_FORM.encode())
        post = make_handle(
            200, headers=b"HTTP/1.1 200 OK\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n")
        mock_curl.side_effect = [page, post]

        build_client(filedot_config)._login_session_based("user:pass")

        assert url_of(page) == "https://filedot.sc/login"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_moving_again_updates_live_domain(self, mock_curl, filedot_config):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        moved = make_handle(301, redirect_url="https://filedot.st/login")
        page = make_handle(200, body=LOGIN_FORM.encode())
        post = make_handle(
            200, headers=b"HTTP/1.1 200 OK\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n")
        mock_curl.side_effect = [moved, page, post]

        build_client(filedot_config)._login_session_based("user:pass")

        assert url_of(page) == "https://filedot.st/login"
        assert fhc._live_hosts == {"filedot.to": "filedot.st"}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_redirect_to_unrelated_site_is_not_followed(self, mock_curl, filedot_config):
        moved = make_handle(302, redirect_url="https://phish.example/login")
        mock_curl.side_effect = [moved]

        with pytest.raises(ValueError, match="another site"):
            build_client(filedot_config)._login_session_based("user:pass")

        assert mock_curl.call_count == 1  # credentials never posted
        assert fhc._live_hosts == {}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_https_to_http_redirect_is_not_followed(self, mock_curl, filedot_config):
        mock_curl.side_effect = [make_handle(301, redirect_url="http://filedot.sc/login")]

        with pytest.raises(ValueError, match="from https"):
            build_client(filedot_config)._login_session_based("user:pass")

        assert mock_curl.call_count == 1

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_redirect_loop_gives_up(self, mock_curl, filedot_config):
        mock_curl.side_effect = [
            make_handle(302, redirect_url="https://filedot.to/login")
            for _ in range(fhc._MAX_LOGIN_REDIRECTS + 1)
        ]

        with pytest.raises(ValueError, match="redirected more than"):
            build_client(filedot_config)._login_session_based("user:pass")


@pytest.mark.unit
class TestSessionRequestsUseLiveDomain:

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_request_goes_to_live_domain(self, mock_curl, filedot_config):
        """The file manager reaches Filedot through client.request()."""
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        handle = make_handle(200, body=b"<html></html>")
        mock_curl.return_value = handle
        client = build_client(filedot_config)
        client.cookie_jar = {"xfss": "abc"}

        client.request("GET", "https://filedot.to/files/?fld_id=0")

        assert url_of(handle) == "https://filedot.sc/files/?fld_id=0"

    def test_new_links_use_live_domain(self, filedot_config):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        filedot_config.response_type = "json"
        filedot_config.link_path = ["file_code"]
        filedot_config.link_prefix = "https://filedot.to/"
        filedot_config.link_suffix = ""
        filedot_config.link_regex = None
        filedot_config.file_id_path = ["file_code"]

        result = build_client(filedot_config)._parse_response('{"file_code": "abc123"}', 200)

        assert result["url"] == "https://filedot.sc/abc123"
