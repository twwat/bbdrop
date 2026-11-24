"""Following a file host that moved to another TLD (filedot.to -> filedot.sc).

On 2026-11-13 filedot.to began answering every request with
`301 -> https://filedot.sc/...`. The login GET did not follow redirects, so it
saw no form and no cookies, and the POST was turned into a GET by the 301 --
login failed with "No session cookies received". Login now follows a redirect
only to the same name on another TLD and sends the session's requests there.
"""

import json
from unittest.mock import MagicMock, patch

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
def filedot_config(project_root):
    """The real shipped config, not a Mock: a Mock(spec=HostConfig) answers
    every unset field with a truthy Mock, which inverts production defaults."""
    data = json.loads((project_root / "assets" / "hosts" / "filedot.json").read_text(encoding="utf-8"))
    return HostConfig.from_dict(data)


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
            for _ in range(fhc._MAX_REDIRECTS + 1)
        ]

        with pytest.raises(ValueError, match="redirected more than"):
            build_client(filedot_config)._login_session_based("user:pass")


@pytest.mark.unit
class TestMoveIsNotAnnounced:
    """The move is handled on its own, so it is a debug line, not an info
    line on every app start; the worker's log already prefixes the host name."""

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_move_logged_once_at_debug_without_host_name(self, mock_curl, filedot_config):
        moved = make_handle(301, redirect_url="https://filedot.sc/login")
        page = make_handle(200, body=LOGIN_FORM.encode())
        post = make_handle(
            200, headers=b"HTTP/1.1 200 OK\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n")
        mock_curl.side_effect = [moved, page, post]
        logged = []
        client = FileHostClient(host_config=filedot_config, bandwidth_counter=AtomicCounter(),
                                log_callback=lambda msg, level="info": logged.append((msg, level)))

        client._login_session_based("user:pass")

        moves = [entry for entry in logged if "moved" in entry[0]]
        assert moves == [("site moved from filedot.to to filedot.sc", "debug")]

    def test_known_move_not_logged_again(self, filedot_config):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        logged = []
        client = FileHostClient(host_config=filedot_config, bandwidth_counter=AtomicCounter(),
                                log_callback=lambda msg, level="info": logged.append((msg, level)))

        client._follow_site_redirect("https://filedot.to/login", "https://filedot.sc/login",
                                     "https://filedot.to/login", "Login")

        assert logged == []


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

        result = build_client(filedot_config)._parse_response('[{"file_code": "abc123", "file_status": "OK"}]', 200)

        assert result["url"] == "https://filedot.sc/abc123"


@pytest.mark.unit
class TestEverySessionUrlUsesLiveDomain:
    """Once login has seen the move, every Filedot URL in the config is rewritten."""

    UPLOAD_PAGE = b'<input type="hidden" name="sess_id" value="SESSID000000000">'

    @pytest.fixture
    def moved_client(self, filedot_config):
        fhc._live_hosts["filedot.to"] = "filedot.sc"
        client = build_client(filedot_config)
        client.cookie_jar = {"xfss": "abc"}
        client.auth_token = "SESSID000000000"
        return client

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_upload_page(self, mock_curl, moved_client):
        handle = make_handle(200, body=self.UPLOAD_PAGE)
        mock_curl.return_value = handle
        moved_client._acquire_session_id("")
        assert url_of(handle) == "https://filedot.sc/upload"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_get_server(self, mock_curl, moved_client):
        handle = make_handle(200, body=b'{"status":200,"result":"https://s1.filedot.sc/cgi-bin/upload.cgi"}')
        mock_curl.return_value = handle
        try:
            moved_client._get_upload_server()
        except Exception:
            pass  # only the URL asked for matters here
        assert url_of(handle).startswith("https://filedot.sc/server")

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_delete(self, mock_curl, moved_client):
        handle = make_handle(200, body=b"<html>my files</html>")
        mock_curl.return_value = handle
        moved_client.delete_file("abc123")
        assert url_of(handle) == "https://filedot.sc/?op=my_files"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_user_info(self, mock_curl, moved_client):
        handle = make_handle(200, body=b"<td>Used space:</td><td><b>1 of 10 GB</b></td>")
        mock_curl.return_value = handle
        moved_client.get_user_info()
        assert url_of(handle) == "https://filedot.sc/account/"


@pytest.fixture
def katfile_config(project_root):
    data = json.loads((project_root / "assets" / "hosts" / "katfile.json").read_text(encoding="utf-8"))
    return HostConfig.from_dict(data)


@pytest.mark.unit
class TestUploadServerFollowsMovedSite:
    """2026-11-13: katfile.cloud began answering every request with
    `301 -> https://katfile.com/...`. The upload-server lookup didn't follow
    it and read the redirect page as JSON ("Expecting value: line 1 column 1").
    The lookup carries the API key, so it follows a move only to the same
    name on another TLD."""

    SERVER_JSON = b'{"status":200,"result":"https://s9.katfile.com/cgi-bin/upload.cgi","sess_id":"abc123"}'

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_follows_move_and_records_live_domain(self, mock_curl, katfile_config):
        moved = make_handle(301, redirect_url="https://katfile.com/api/upload/server?key=KEY")
        answer = make_handle(200, body=self.SERVER_JSON)
        mock_curl.side_effect = [moved, answer]
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        server, sess_id = client._get_upload_server()

        assert url_of(moved) == "https://katfile.cloud/api/upload/server?key=KEY"
        assert url_of(answer) == "https://katfile.com/api/upload/server?key=KEY"
        assert (server, sess_id) == ("https://s9.katfile.com/cgi-bin/upload.cgi", "abc123")
        assert fhc._live_hosts == {"katfile.cloud": "katfile.com"}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_later_lookups_start_on_live_domain(self, mock_curl, katfile_config):
        fhc._live_hosts["katfile.cloud"] = "katfile.com"
        answer = make_handle(200, body=self.SERVER_JSON)
        mock_curl.side_effect = [answer]
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        client._get_upload_server()

        assert url_of(answer) == "https://katfile.com/api/upload/server?key=KEY"

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_redirect_to_unrelated_site_keeps_the_key(self, mock_curl, katfile_config):
        moved = make_handle(301, redirect_url="https://evil.example/steal?key=KEY")
        mock_curl.side_effect = [moved]
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        with pytest.raises(ValueError, match="another site"):
            client._get_upload_server()
        assert mock_curl.call_count == 1
        assert fhc._live_hosts == {}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_moving_back_clears_the_recorded_move(self, mock_curl, katfile_config):
        """katfile.cloud -> katfile.com -> back to katfile.cloud: follow it home."""
        fhc._live_hosts["katfile.cloud"] = "katfile.com"
        back = make_handle(301, redirect_url="https://katfile.cloud/api/upload/server?key=KEY")
        answer = make_handle(200, body=self.SERVER_JSON)
        mock_curl.side_effect = [back, answer]
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        client._get_upload_server()

        assert url_of(back) == "https://katfile.com/api/upload/server?key=KEY"
        assert url_of(answer) == "https://katfile.cloud/api/upload/server?key=KEY"
        assert fhc._live_hosts == {}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_moving_to_a_third_tld_replaces_the_move(self, mock_curl, katfile_config):
        fhc._live_hosts["katfile.cloud"] = "katfile.com"
        moved = make_handle(301, redirect_url="https://katfile.net/api/upload/server?key=KEY")
        answer = make_handle(200, body=self.SERVER_JSON)
        mock_curl.side_effect = [moved, answer]
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        client._get_upload_server()

        assert fhc._live_hosts == {"katfile.cloud": "katfile.net"}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_refused_redirect_message_does_not_carry_the_key(self, mock_curl, katfile_config):
        """Errors land in the log, the error column, the DB and notifications."""
        mock_curl.side_effect = [make_handle(301, redirect_url="http://katfile.com/api/upload/server?key=SECRETKEY")]
        client = build_client(katfile_config)
        client.auth_token = "SECRETKEY"

        with pytest.raises(ValueError) as exc_info:
            client._get_upload_server()
        assert "from https" in str(exc_info.value)
        assert "SECRETKEY" not in str(exc_info.value)

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_endless_redirects_give_up(self, mock_curl, katfile_config):
        mock_curl.side_effect = lambda: make_handle(
            302, redirect_url="https://katfile.cloud/api/upload/server?key=KEY")
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        with pytest.raises(ValueError, match="redirected more than"):
            client._get_upload_server()

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_refused_redirect_message_drops_userinfo(self, mock_curl, katfile_config):
        mock_curl.side_effect = [make_handle(301, redirect_url="https://user:secretpw@evil.example/x")]
        client = build_client(katfile_config)
        client.auth_token = "KEY"

        with pytest.raises(ValueError) as exc_info:
            client._get_upload_server()
        assert "evil.example" in str(exc_info.value)
        assert "secretpw" not in str(exc_info.value)


@pytest.mark.unit
@patch("src.network.file_host_client.pycurl.Curl")
def test_delete_redirect_message_does_not_carry_the_token(mock_curl, project_root):
    """A delete URL can carry a token (RapidGator's &token=); the error names
    only the site it was redirected to."""
    data = json.loads((project_root / "assets" / "hosts" / "filejoker.json").read_text(encoding="utf-8"))
    client = build_client(HostConfig.from_dict(data))
    client.cookie_jar = {"xfss": "abc"}
    client.auth_token = "SESSID"
    handle = make_handle(302)
    handle.getinfo.side_effect = lambda option: {
        pycurl.RESPONSE_CODE: 302,
        pycurl.EFFECTIVE_URL: "https://evil.example/landing?token=SECRETTOK",
    }.get(option)
    mock_curl.return_value = handle

    with pytest.raises(ValueError) as exc_info:

        client.delete_file("w560fbvz3t4g")
    assert "evil.example" in str(exc_info.value)
    assert "SECRETTOK" not in str(exc_info.value)
