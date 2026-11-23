"""A login the host answers with a captcha is a failed login.

FileJoker 2026-11-22: the login POST answered ``302 -> /login&captcha`` with
only a ``msg`` cookie, and the page there held a picture captcha. Any cookie
counted as a session, so the login "worked", the session check then found
itself logged out, and logging in again seconds later got a 503.
"""

import json
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote, urljoin

import pycurl
import pytest
from PIL import Image

from src.core.file_host_config import HostConfig
from src.network import file_host_client as fhc
from src.network.captcha.xcaptcha import parse_challenge
from src.utils.log_entry import short_reason
from tests.unit.network.test_file_host_domain_move import (
    build_client, make_handle, url_of)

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

SITE = "https://filejoker.net"
CAPTCHA_URL = SITE + "/login&captcha"
REFUSED_URL = SITE + "/login&captcha&r=2"
CAPTCHA_MESSAGE = (
    "Login failed: the login page asks for a captcha, which BBDrop can't answer yet"
    " ({url})")

# The fixture challenge the solved-flow tests replay: 12 pictures (6 of them
# the answer) plus the example, so 13 PNG GETs.
FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "xcaptcha"
CHALLENGE_ID = "01f1dcda9296"
API_JS = (FIXTURE_ROOT / CHALLENGE_ID / "api.js").read_text(encoding="utf-8")
CHALLENGE = parse_challenge(API_JS)
ANSWER = json.loads((FIXTURE_ROOT / "labels.json").read_text(encoding="utf-8"))[CHALLENGE_ID]["answer"]
PNG_URLS = [urljoin(CAPTCHA_URL, u) for u in (CHALLENGE.example_url, *(u for u, _ in CHALLENGE.pictures))]
API_URL = SITE + "/xcaptcha/api.js"
assert len(PNG_URLS) == 13 and ANSWER

_BLANK = BytesIO()
Image.new("RGB", (40, 40), (255, 255, 255)).save(_BLANK, "PNG")
BLANK_PNG = _BLANK.getvalue()

SET_MSG = b"HTTP/1.1 302 Found\r\nSet-Cookie: msg=x; path=/\r\n\r\n"
SET_SESSION = b"HTTP/1.1 302 Found\r\nSet-Cookie: xfss=abc; path=/\r\n\r\n"


def make_url_handle(bodies_by_url):
    """A pycurl.Curl stand-in that answers by the URL set on it, not by the
    order it was made in. A value is a body (status 200) or (status, body);
    a URL that is not listed answers 404."""
    curl = MagicMock()

    def _answer():
        url = url_of(curl)
        value = bodies_by_url.get(url, (404, b""))
        return value if isinstance(value, tuple) else (200, value)

    def _getinfo(option):
        if option == pycurl.RESPONSE_CODE:
            return _answer()[0]
        return None

    def _perform():
        for call_item in curl.setopt.call_args_list:
            if call_item[0][0] == pycurl.WRITEDATA:
                call_item[0][1].write(_answer()[1])

    curl.getinfo.side_effect = _getinfo
    curl.perform.side_effect = _perform
    return curl


def captcha_bodies(*, blank=False, api_js=None):
    bodies = {API_URL: (API_JS if api_js is None else api_js).encode()}
    for url in PNG_URLS:
        bodies[url] = BLANK_PNG if blank else (FIXTURE_ROOT / CHALLENGE_ID / Path(url).name).read_bytes()
    return bodies


def opening_handles():
    """Login GET, POST (302 to the captcha page, setting msg), captcha page GET:
    3 handles."""
    return [
        make_handle(200, body=LOGIN_PAGE % b""),
        make_handle(302, headers=SET_MSG, redirect_url=CAPTCHA_URL),
        make_handle(200, body=LOGIN_PAGE % CAPTCHA_WIDGET),
    ]


def solving_handles(**kwargs):
    """api.js GET plus the 13 PNG GETs: 14 handles."""
    bodies = captcha_bodies(**kwargs)
    return [make_url_handle(bodies) for _ in range(1 + len(PNG_URLS))]


def post_fields(handle):
    return option_of(handle, pycurl.POSTFIELDS)


def option_of(handle, option):
    return next(c[0][1] for c in handle.setopt.call_args_list if c[0][0] == option)


def post_count(handles):
    return sum(1 for h in handles
               if any(c[0][0] == pycurl.POST for c in h.setopt.call_args_list))


@pytest.fixture(autouse=True)
def clear_live_hosts():
    fhc._live_hosts.clear()
    yield
    fhc._live_hosts.clear()


# The real wait before an answer, read before the fixture below zeroes it.
ANSWER_WAIT = fhc.FileHostClient._CAPTCHA_ANSWER_WAIT


@pytest.fixture(autouse=True)
def no_answer_wait(monkeypatch):
    """The flow tests don't sit out the wait; the wait has its own tests."""
    monkeypatch.setattr(fhc.FileHostClient, "_CAPTCHA_ANSWER_WAIT", 0.0)


class FakeTime:
    """Stands in for the time module inside file_host_client: a clock that
    only moves when something sleeps."""

    def __init__(self, on_sleep=None):
        self.now = 1000.0
        self.slept = []
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep()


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
    api_js = make_url_handle({API_URL: (404, b"")})
    mock_curl.side_effect = [page, bounce, captcha_page, api_js]

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert mock_curl.call_count == 4  # login GET, POST, captcha page, api.js (404)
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
    api_js = make_url_handle({API_URL: (404, b"")})
    mock_curl.side_effect = [page, answer, api_js]

    client = build_client(filejoker_config)
    with pytest.raises(ValueError, match="asks for a captcha"):
        client._login_session_based("me@example.com:pass")

    assert mock_curl.call_count == 3  # login GET, POST, api.js (404)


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


@patch("src.network.file_host_client.pycurl.Curl")
def test_captcha_is_solved_and_login_reposted(mock_curl, filejoker_config):
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=SET_SESSION, redirect_url=SITE + "/files"),
        make_handle(200, body=b'<a href="/logout">Logout</a>'),
    ]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    client._login_session_based("me@example.com:pass")

    # login GET + POST + captcha page + api.js + 13 PNGs + re-POST + /files
    assert mock_curl.call_count == 19
    assert client.cookie_jar["xfss"] == "abc"
    assert url_of(handles[3]) == SITE + "/xcaptcha/api.js"
    repost = handles[17]
    assert url_of(repost) == SITE + "/login"
    fields = post_fields(repost)
    answer = quote(f"{CHALLENGE_ID}_" + "-".join(ANSWER))
    assert f"g-recaptcha-response={answer}" in fields
    assert "op=login" in fields
    assert f"email={quote('me@example.com')}" in fields
    assert "password=pass" in fields
    assert "msg=" in option_of(repost, pycurl.COOKIE)
    assert f"Referer: {CAPTCHA_URL}" in option_of(repost, pycurl.HTTPHEADER)


def test_answer_wait_is_fifteen_seconds():
    """FileJoker 2026-11-23: answers sent 1-2 s and 10 s after the captcha
    page got 503 "You have exceeded the allowed number of login requests";
    answers sent 15 s and 20 s after the page worked."""
    assert ANSWER_WAIT == 15.0


@patch("src.network.file_host_client.pycurl.Curl")
def test_answer_is_sent_only_after_the_wait(mock_curl, filejoker_config, monkeypatch):
    monkeypatch.setattr(fhc.FileHostClient, "_CAPTCHA_ANSWER_WAIT", ANSWER_WAIT)
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=SET_SESSION, redirect_url=SITE + "/files"),
        make_handle(200, body=b'<a href="/logout">Logout</a>'),
    ]
    mock_curl.side_effect = handles
    repost = handles[17]
    reposted_during_wait = []
    clock = FakeTime(on_sleep=lambda: reposted_during_wait.append(repost.perform.called))

    with patch("src.network.file_host_client.time", clock):
        client = build_client(filejoker_config)
        client._login_session_based("me@example.com:pass")

    assert sum(clock.slept) == pytest.approx(ANSWER_WAIT)
    assert reposted_during_wait and not any(reposted_during_wait)
    assert repost.perform.called
    assert client.cookie_jar["xfss"] == "abc"


@patch("src.network.file_host_client.pycurl.Curl")
def test_wait_counts_from_when_the_captcha_page_came(mock_curl, filejoker_config, monkeypatch):
    """Time spent fetching and solving counts towards the wait."""
    monkeypatch.setattr(fhc.FileHostClient, "_CAPTCHA_ANSWER_WAIT", ANSWER_WAIT)
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=SET_SESSION, redirect_url=SITE + "/files"),
        make_handle(200, body=b'<a href="/logout">Logout</a>'),
    ]
    mock_curl.side_effect = handles
    clock = FakeTime()
    real_solve = fhc.solve

    def slow_solve(example, pictures):
        clock.now += 7.5
        return real_solve(example, pictures)

    with patch("src.network.file_host_client.time", clock), \
            patch("src.network.file_host_client.solve", slow_solve):
        client = build_client(filejoker_config)
        client._login_session_based("me@example.com:pass")

    assert sum(clock.slept) == pytest.approx(ANSWER_WAIT - 7.5)


@patch("src.network.file_host_client.pycurl.Curl")
def test_stop_during_the_wait_sends_no_answer(mock_curl, filejoker_config, monkeypatch):
    """The stop check given to the constructor reaches the login it runs."""
    monkeypatch.setattr(fhc.FileHostClient, "_CAPTCHA_ANSWER_WAIT", ANSWER_WAIT)
    handles = [*opening_handles(), *solving_handles()]
    mock_curl.side_effect = handles
    clock = FakeTime()

    with patch("src.network.file_host_client.time", clock):
        with pytest.raises(ValueError, match="Login cancelled"):
            fhc.FileHostClient(
                host_config=filejoker_config, bandwidth_counter=fhc.AtomicCounter(),
                credentials="me@example.com:pass",
                should_stop=lambda: clock.slept != [])

    assert mock_curl.call_count == 17  # no answer POST
    assert sum(clock.slept) < ANSWER_WAIT


@patch("src.network.file_host_client.pycurl.Curl")
def test_too_many_login_requests_says_so(mock_curl, filejoker_config):
    """FileJoker's 503 page names the reason; the error carries it."""
    page = make_handle(200, body=LOGIN_PAGE % b"")
    refused = make_handle(503, body=(
        b"<html><body>Sign Up Login You have exceeded the allowed number of"
        b" login requests. Please try again later.</body></html>"))
    mock_curl.side_effect = [page, refused]

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert str(caught.value) == (
        "Login failed with status 503: too many login requests, try again later")
    assert short_reason(str(caught.value)) == "503 Service Unavailable"


@patch("src.network.file_host_client.pycurl.Curl")
def test_refused_answer_is_one_extra_post(mock_curl, filejoker_config):
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=SET_MSG, redirect_url=REFUSED_URL),
        make_handle(200, body=LOGIN_PAGE % CAPTCHA_WIDGET),
    ]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    # login GET + POST + captcha page + api.js + 13 PNGs + re-POST + its page
    assert mock_curl.call_count == 19
    assert str(caught.value) == CAPTCHA_MESSAGE.format(url=REFUSED_URL)
    assert post_count(handles) == 2


@patch("src.network.file_host_client.pycurl.Curl")
def test_repost_without_new_session_cookie_fails(mock_curl, filejoker_config):
    """The first POST left a msg cookie in the jar; a re-POST that sets nothing
    new is not a session."""
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(200, body=b"<html>home</html>"),
    ]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError, match="Login failed: No session cookies received"):
        client._login_session_based("me@example.com:pass")

    # login GET + POST + captcha page + api.js + 13 PNGs + re-POST
    assert mock_curl.call_count == 18
    assert client.cookie_jar == {"msg": "x"}


@patch("src.network.file_host_client.pycurl.Curl")
def test_refusal_that_resets_msg_is_not_a_session(mock_curl, filejoker_config):
    """A refusal that only re-sets the flash cookie (msg) the first POST already
    set, and lands on a page that is neither the captcha nor the login page,
    must not pass as a session."""
    refusal = b"HTTP/1.1 302 Found\r\nSet-Cookie: msg=Wrong; path=/\r\n\r\n"
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=refusal, redirect_url=SITE + "/"),
        make_handle(200, body=b"<html>home</html>"),
    ]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    # login GET + POST + captcha page + api.js + 13 PNGs + re-POST + its redirect target
    assert mock_curl.call_count == 19
    assert str(caught.value) == "Login failed: No session cookies received"
    assert post_count(handles) == 2


@patch("src.network.file_host_client.pycurl.Curl")
def test_picture_url_that_cannot_be_built_is_a_captcha_refusal(mock_curl, filejoker_config):
    """A script whose picture URL is not a URL gives the captcha message, not
    an unrelated ValueError the worker might retry."""
    first_url = CHALLENGE.pictures[0][0]
    js = API_JS.replace(first_url, "http://[::1/x.png", 1)
    assert js != API_JS
    handles = [*opening_handles(), make_url_handle(captcha_bodies(api_js=js))]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert mock_curl.call_count == 4  # login GET, POST, captcha page, api.js
    assert str(caught.value) == CAPTCHA_MESSAGE.format(url=CAPTCHA_URL)
    assert post_count(handles) == 1


@pytest.mark.parametrize("sides, text", [(0, "(circle)"), (4, "(4 sides)")])
def test_solved_debug_line_names_the_shape(filejoker_config, sides, text):
    client = build_client(filejoker_config)
    lines = []
    client._log_callback = lambda message, level: lines.append(message)
    page = MagicMock(effective_url=CAPTCHA_URL, body=b"/xcaptcha/")
    with patch.object(fhc, "parse_challenge", return_value=CHALLENGE), \
            patch.object(fhc, "solve", return_value=["v1"]), \
            patch.object(fhc, "count_sides", return_value=sides), \
            patch.object(client, "request", return_value=(200, {}, b"x")):
        answer = client._answer_xcaptcha(page)

    assert answer == f"{CHALLENGE.challenge_id}_v1"
    solved = [line for line in lines if line.startswith("Solved login captcha")]
    assert len(solved) == 1 and solved[0].endswith(text)
    assert "circle sides" not in solved[0]


@patch("src.network.file_host_client.pycurl.Curl")
def test_unsolvable_captcha_sends_no_extra_post(mock_curl, filejoker_config):
    handles = [*opening_handles(), *solving_handles(blank=True)]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    # login GET + POST + captcha page + api.js + 13 blank PNGs
    assert mock_curl.call_count == 17
    assert str(caught.value) == CAPTCHA_MESSAGE.format(url=CAPTCHA_URL)
    assert post_count(handles) == 1


@patch("src.network.file_host_client.pycurl.Curl")
def test_changed_script_sends_no_extra_post(mock_curl, filejoker_config):
    handles = [*opening_handles(), make_url_handle({API_URL: b""})]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert mock_curl.call_count == 4  # login GET, POST, captcha page, api.js
    assert str(caught.value) == CAPTCHA_MESSAGE.format(url=CAPTCHA_URL)
    assert post_count(handles) == 1


@patch("src.network.file_host_client.pycurl.Curl")
def test_foreign_picture_url_is_not_fetched(mock_curl, filejoker_config):
    first_url = CHALLENGE.pictures[0][0]
    js = API_JS.replace(first_url, "https://cdn.example/x.png", 1)
    assert js != API_JS
    handles = [*opening_handles(), make_url_handle(captcha_bodies(api_js=js))]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert mock_curl.call_count == 4  # login GET, POST, captcha page, api.js
    assert not any("cdn.example" in url_of(h) for h in handles)
    assert str(caught.value) == CAPTCHA_MESSAGE.format(url=CAPTCHA_URL)
    assert post_count(handles) == 1


@patch("src.network.file_host_client.pycurl.Curl")
def test_other_captcha_unchanged(mock_curl, filejoker_config):
    other = LOGIN_PAGE % b'<div class="g-recaptcha" data-sitekey="k"></div>'
    handles = [
        make_handle(200, body=LOGIN_PAGE % b""),
        make_handle(302, headers=SET_MSG, redirect_url=CAPTCHA_URL),
        make_handle(200, body=other),
    ]
    mock_curl.side_effect = handles

    client = build_client(filejoker_config)
    with pytest.raises(ValueError) as caught:
        client._login_session_based("me@example.com:pass")

    assert mock_curl.call_count == 3  # login GET, POST, captcha page
    assert str(caught.value) == CAPTCHA_MESSAGE.format(url=CAPTCHA_URL)


@patch("src.network.file_host_client.pycurl.Curl")
def test_login_reports_solving_the_captcha_then_authenticating(mock_curl, filejoker_config, monkeypatch):
    """The Hosts panel shows "Solving captcha" through the solve and the wait,
    then "Authenticating" once the answer goes out."""
    monkeypatch.setattr(fhc.FileHostClient, "_CAPTCHA_ANSWER_WAIT", ANSWER_WAIT)
    handles = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=SET_SESSION, redirect_url=SITE + "/files"),
        make_handle(200, body=b'<a href="/logout">Logout</a>'),
    ]
    mock_curl.side_effect = handles
    before_answer = len(opening_handles()) + len(solving_handles())
    repost = handles[before_answer]
    clock = FakeTime()
    seen = []

    def report(status):
        seen.append((status, mock_curl.call_count, sum(clock.slept), repost.perform.called))

    with patch("src.network.file_host_client.time", clock):
        client = build_client(filejoker_config)
        client._login_status = report
        client._login_session_based("me@example.com:pass")

    assert [s[0] for s in seen] == ["solving_captcha", "authenticating"]
    # solving: right after the captcha page, before any picture is fetched or any wait
    assert seen[0][1:] == (len(opening_handles()), 0, False)
    # authenticating: after the whole wait, before the answer is sent
    assert seen[1][2] == pytest.approx(ANSWER_WAIT) and seen[1][3] is False


@patch("src.network.file_host_client.pycurl.Curl")
def test_login_without_a_captcha_reports_nothing(mock_curl, filejoker_config):
    mock_curl.side_effect = [
        make_handle(200, body=LOGIN_PAGE % b""),
        make_handle(302, headers=SET_SESSION, redirect_url=SITE + "/files"),
        make_handle(200, body=b'<a href="/logout">Logout</a>'),
    ]
    seen = []
    client = build_client(filejoker_config)
    client._login_status = seen.append
    client._login_session_based("me@example.com:pass")
    assert seen == []


@patch("src.network.file_host_client.pycurl.Curl")
def test_a_failing_status_display_does_not_fail_the_login(mock_curl, filejoker_config):
    """A worker torn down mid-login makes its status emit raise; the login goes on."""
    mock_curl.side_effect = [
        *opening_handles(),
        *solving_handles(),
        make_handle(302, headers=SET_SESSION, redirect_url=SITE + "/files"),
        make_handle(200, body=b'<a href="/logout">Logout</a>'),
    ]

    def gone(status):
        raise RuntimeError("wrapped C/C++ object has been deleted")

    client = build_client(filejoker_config)
    client._login_status = gone
    client._login_session_based("me@example.com:pass")
    assert client.cookie_jar["xfss"] == "abc"
