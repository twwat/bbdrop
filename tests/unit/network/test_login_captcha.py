"""A login the host answers with a captcha is a failed login.

FileJoker 2026-11-22: the login POST answered ``302 -> /login&captcha`` with
only a ``msg`` cookie, and the page there held a picture captcha. Any cookie
counted as a session, so the login "worked", the session check then found
itself logged out, and logging in again seconds later got a 503.
"""

import json
from unittest.mock import patch

import pytest

from src.core.file_host_config import HostConfig
from src.network import file_host_client as fhc
from src.utils.log_entry import short_reason
from tests.unit.network.test_file_host_domain_move import build_client, make_handle

pytestmark = pytest.mark.unit

LOGIN_PAGE = (
    b'<form action="/login" method="post" name="FL" data-type="login">'
    b'<input type="email" name="email" value="">'
    b'<input type="password" name="password">'
    b'<div class="form-group captcha">%s</div>'
    b'<input type="hidden" name="op" value="login">'
    b'<input type="hidden" name="redirect" value="">'
    b'<input type="hidden" name="rand" value="">'
    b'</form>'
)
CAPTCHA_WIDGET = (
    b'<script src="https://filejoker.net/xcaptcha/api.js" async defer></script>'
    b'<div class="g-recaptcha" data-callback="imNotARobot" data-sitekey="d1d53ad768bbEskdfm32Mal"></div>'
)


@pytest.fixture(autouse=True)
def clear_live_hosts():
    fhc._live_hosts.clear()
    yield
    fhc._live_hosts.clear()


@pytest.fixture
def filejoker_config(project_root):
    data = json.loads((project_root / "assets" / "hosts" / "filejoker.json").read_text(encoding="utf-8"))
    return HostConfig.from_dict(data)


@patch("src.network.file_host_client.pycurl.Curl")
def test_captcha_answer_is_a_failed_login(mock_curl, filejoker_config):
    page = make_handle(200, body=LOGIN_PAGE % b"")
    bounce = make_handle(
        302, headers=b"HTTP/1.1 302 Found\r\nSet-Cookie: msg=x; path=/\r\n\r\n",
        redirect_url="https://filejoker.net/login&captcha")
    captcha_page = make_handle(200, body=LOGIN_PAGE % CAPTCHA_WIDGET)
    mock_curl.side_effect = [page, bounce, captcha_page]

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert str(caught.value) == (
        "Login failed: the login page asks for a captcha, which BBDrop can't answer yet"
        " (https://filejoker.net/login&captcha)")
    # The log line's note and the no-retry rule both read this text
    assert short_reason(str(caught.value)) == "captcha required"
    assert "login failed" in str(caught.value).lower()


@patch("src.network.file_host_client.pycurl.Curl")
def test_captcha_widget_off_the_login_page_is_not_a_captcha(mock_curl, filejoker_config):
    """A logged-in page that happens to carry a widget is a normal login."""
    page = make_handle(200, body=LOGIN_PAGE % b"")
    ok = make_handle(
        302, headers=b"HTTP/1.1 302 Found\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n",
        redirect_url="https://filejoker.net/files")
    files = make_handle(200, body=CAPTCHA_WIDGET + b'<a href="/logout">Logout</a>')
    mock_curl.side_effect = [page, ok, files]

    client = build_client(filejoker_config)
    client._login_session_based("me@example.com:pass")

    assert client.cookie_jar == {"xfss": "abc"}


@patch("src.network.file_host_client.pycurl.Curl")
def test_login_page_without_widget_is_not_called_a_captcha(mock_curl, filejoker_config):
    page = make_handle(200, body=LOGIN_PAGE % b"")
    again = make_handle(200, body=LOGIN_PAGE % b"")
    mock_curl.side_effect = [page, again]

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert "captcha" not in str(caught.value)


@patch("src.network.file_host_client.pycurl.Curl")
def test_captcha_widget_on_login_page_is_a_failed_login(mock_curl, filejoker_config):
    """Landing back on the login page with a captcha, without '&captcha' in the URL."""
    page = make_handle(200, body=LOGIN_PAGE % b"")
    answer = make_handle(200, body=LOGIN_PAGE % CAPTCHA_WIDGET)
    mock_curl.side_effect = [page, answer]

    client = build_client(filejoker_config)
    with pytest.raises(ValueError, match="asks for a captcha"):
        client._login_session_based("me@example.com:pass")


@patch("src.network.file_host_client.pycurl.Curl")
def test_normal_login_still_works(mock_curl, filejoker_config):
    page = make_handle(200, body=LOGIN_PAGE % b"")
    ok = make_handle(
        302, headers=b"HTTP/1.1 302 Found\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n",
        redirect_url="https://filejoker.net/files")
    files = make_handle(200, body=b'<a href="/logout">Logout</a>')
    mock_curl.side_effect = [page, ok, files]

    client = build_client(filejoker_config)
    client._login_session_based("me@example.com:pass")

    assert client.cookie_jar == {"xfss": "abc"}
