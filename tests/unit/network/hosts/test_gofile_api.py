"""Gofile's api_call: the guards, how an answer is read, and the registry entry."""

import json
import threading
import time as real_time
from unittest.mock import patch

import pytest

import src.network.hosts as hosts
import src.network.hosts.gofile as gofile
from src.network.file_host_client import UploadRejectedError
from src.network.hosts import get_adapter
from src.network.hosts.base import NeedsPremium
from src.network.hosts.gofile import (
    API,
    NEEDS_PREMIUM,
    NO_TOKEN,
    RATE_LIMITED,
    REFUSED,
    TOKEN_REJECTED,
    GofileAdapter,
    GofileError,
    GofileNotFound,
    GofileRateLimited,
    api_call,
)
from tests.unit.network.hosts.fake_client import FakeClient

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"   # never appears in any output


def _answer(http=200, status="ok", data=None):
    body = {"status": status}
    if data is not None:
        body["data"] = data
    return (http, {}, json.dumps(body).encode())


def _html(http):
    return (http, {}, b"<html>Bad gateway</html>")


def _client(*responses, key=TOKEN, clock=None):
    return FakeClient(list(responses), key=key, host_id="gofile", clock=clock)


def test_ok_returns_data_and_sends_bearer_json_body():
    c = _client(_answer(data={"x": 1}))
    data = api_call(c, "DELETE", "contents", body={"contentsId": "a"})
    assert data == {"x": 1}
    call = c.calls[0]
    assert (call.method, call.url) == ("DELETE", API + "contents")
    assert call.headers["Authorization"] == f"Bearer {TOKEN}"
    assert call.headers["Content-Type"] == "application/json"
    assert json.loads(call.body) == {"contentsId": "a"}
    assert call.follow_redirects is False and call.reauth is False


def test_ok_without_data_is_empty_dict():
    assert api_call(_client(_answer()), "GET", "accounts/getid") == {}


def test_query_is_url_encoded():
    c = _client(_answer())
    api_call(c, "GET", "contents/search", query={"a b": "x&y=z"})
    assert c.calls[0].url == API + "contents/search?a+b=x%26y%3Dz"
    assert c.calls[0].body is None
    assert "Content-Type" not in c.calls[0].headers


def test_token_argument_overrides_client_token():
    c = _client(_answer(), key="other_token_value")
    api_call(c, "GET", "accounts/getid", token=TOKEN)
    assert c.calls[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_auth_false_sends_no_authorization_header():
    c = _client(_answer(), key="")
    api_call(c, "POST", "accounts", body={}, auth=False)
    assert "Authorization" not in c.calls[0].headers


def test_no_token_raises_without_request():
    c = _client(key="  ")
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "accounts/getid")
    assert str(e.value) == NO_TOKEN
    assert c.calls == []


def test_errors_are_never_retried_by_the_worker():
    assert issubclass(GofileError, UploadRejectedError)
    assert issubclass(GofileRateLimited, GofileError)
    assert issubclass(GofileNotFound, GofileError)


def test_refused_token_is_never_sent_again():
    c = _client(_answer(401, "error-auth"), _answer())
    with pytest.raises(GofileError) as first:
        api_call(c, "GET", "accounts/getid")
    assert str(first.value) == TOKEN_REJECTED
    with pytest.raises(GofileError) as second:
        api_call(c, "GET", "accounts/getid")
    assert str(second.value) == TOKEN_REJECTED
    assert len(c.calls) == 1
    GofileAdapter().on_credentials_saved()
    assert api_call(c, "GET", "accounts/getid") == {}
    assert len(c.calls) == 2


@pytest.mark.parametrize("answer", [
    _answer(200, "error-token"),
    _answer(200, "error-auth"),
    _answer(200, "error-wrongToken"),
    _answer(200, "error-notAuthenticated"),
    _answer(403, "error-unauthorized"),
    (401, {}, b""),
])
def test_token_or_auth_status_or_401_is_a_refusal(answer):
    c = _client(answer)
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "accounts/getid")
    assert str(e.value) == TOKEN_REJECTED
    assert not isinstance(e.value, GofileRateLimited)


@pytest.mark.parametrize("http", [200, 403])
def test_per_item_not_authorized_status_does_not_refuse_the_token(http):
    c = _client(_answer(http, "error-notAuthorizedForThisItem"), _answer())
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "contents/x")
    assert str(e.value) == REFUSED.format(status="error-notAuthorizedForThisItem")
    assert not isinstance(e.value, GofileRateLimited)
    assert gofile._rejected == set()
    assert api_call(c, "GET", "accounts/getid") == {}
    assert len(c.calls) == 2


def test_refusal_without_auth_records_nothing():
    c = _client(_answer(401, "error-token"), _answer(), key=TOKEN)
    with pytest.raises(GofileError) as e:
        api_call(c, "POST", "accounts", body={}, auth=False)
    assert str(e.value) == REFUSED.format(status="error-token")
    assert gofile._rejected == set()
    assert api_call(c, "GET", "accounts/getid") == {}


def test_refusal_is_per_token():
    c = _client(_answer(401, "error-auth"), _answer())
    with pytest.raises(GofileError):
        api_call(c, "GET", "accounts/getid")
    other = _client(_answer(), key="a_different_token")
    assert api_call(other, "GET", "accounts/getid") == {}


def test_rate_limit_stops_everything_for_300s(clock):
    c = _client(_answer(200, "error-rateLimit"), _answer(), _answer())
    start = clock.time()
    with pytest.raises(GofileRateLimited) as e:
        api_call(c, "GET", "accounts/getid")
    assert e.value.retry_at == start + 300
    for _ in range(2):
        with pytest.raises(GofileRateLimited):
            api_call(c, "GET", "accounts/getid")
    assert len(c.calls) == 1
    clock.advance(300)
    assert api_call(c, "GET", "accounts/getid") == {}
    assert len(c.calls) == 2


def test_http_429_starts_cooldown(clock):
    c = _client((429, {}, b"too many"), _answer())
    with pytest.raises(GofileRateLimited):
        api_call(c, "GET", "accounts/getid")
    with pytest.raises(GofileRateLimited):
        api_call(c, "GET", "accounts/getid")
    assert len(c.calls) == 1


def test_edge_403_starts_cooldown(clock):
    c = _client(_html(403), _answer())
    with pytest.raises(GofileRateLimited):
        api_call(c, "GET", "accounts/getid")
    with pytest.raises(GofileRateLimited):
        api_call(c, "GET", "accounts/getid")
    assert len(c.calls) == 1
    assert any(level == "warning" for level, _ in c.logs)


def test_403_with_json_is_not_a_cooldown():
    c = _client(_answer(403, "error-owner"), _answer())
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "accounts/getid")
    assert not isinstance(e.value, GofileRateLimited)
    assert str(e.value) == REFUSED.format(status="error-owner")
    assert api_call(c, "GET", "accounts/getid") == {}


def test_cooldown_applies_to_calls_without_a_token(clock):
    c = _client(_answer(429, "error-rateLimit"), _answer(), key="")
    with pytest.raises(GofileRateLimited):
        api_call(c, "POST", "accounts", body={}, auth=False)
    with pytest.raises(GofileRateLimited):
        api_call(c, "POST", "accounts", body={}, auth=False)
    assert len(c.calls) == 1


def test_rate_limited_message_has_time(clock):
    c = _client(_answer(429, "error-rateLimit"))
    with pytest.raises(GofileRateLimited) as e:
        api_call(c, "GET", "accounts/getid")
    expected = real_time.strftime("%H:%M", real_time.localtime(clock.time() + 300))
    assert "{hhmm}" not in str(e.value)
    assert str(e.value) == RATE_LIMITED.format(hhmm=expected)
    with pytest.raises(GofileRateLimited) as again:      # the guard raises the same
        api_call(c, "GET", "accounts/getid")
    assert str(again.value) == str(e.value)


def test_gap_between_api_calls(clock):
    c = _client(_answer(), _answer(), clock=clock)
    api_call(c, "GET", "accounts/getid")
    api_call(c, "GET", "accounts/getid")
    assert c.times[1] - c.times[0] >= 1.0


def test_not_premium_raises_needs_premium():
    c = _client(_answer(200, "error-notPremium"))
    with pytest.raises(NeedsPremium) as e:
        api_call(c, "GET", "contents/abc")
    assert str(e.value) == NEEDS_PREMIUM == "Needs Gofile Premium"
    assert gofile._rejected == set()


def test_not_found_is_gofile_not_found():
    c = _client(_answer(200, "error-notFound"))
    with pytest.raises(GofileNotFound) as e:
        api_call(c, "DELETE", "contents", body={})
    assert str(e.value) == REFUSED.format(status="error-notFound")


def test_other_error_status_is_a_refusal_not_retried():
    c = _client(_answer(200, "error-whatever"))
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "accounts/getid")
    assert str(e.value) == REFUSED.format(status="error-whatever")


def test_error_limits_message():
    c = _client(_answer(200, "error-limits"))
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "accounts/getid")
    assert str(e.value) == gofile.LIMITS


def test_unreadable_answer_is_retryable():
    c = _client(_html(502))
    with pytest.raises(Exception) as e:
        api_call(c, "GET", "accounts/getid")
    assert not isinstance(e.value, GofileError)
    assert str(e.value) == "Gofile answered 502"


def test_refusal_text_never_holds_the_token():
    c = _client(_answer(200, f"error-{TOKEN}"))
    with pytest.raises(GofileError) as e:
        api_call(c, "GET", "accounts/getid")
    assert TOKEN not in str(e.value)
    assert all(TOKEN not in msg for _, msg in c.logs)


def test_request_failure_propagates_unchanged():
    def boom(call):
        raise ConnectionError("down")
    c = _client(boom)
    with pytest.raises(ConnectionError):
        api_call(c, "GET", "accounts/getid")


def test_logs_never_hold_the_token():
    c = _client(_answer(401, "error-auth"))
    with pytest.raises(GofileError):
        api_call(c, "GET", "accounts/getid")
    assert c.logs and all(TOKEN not in msg for _, msg in c.logs)
    assert any(level == "warning" for level, _ in c.logs)


def test_registry_returns_gofile_adapter():
    adapter = get_adapter("gofile")
    assert adapter.host_id == "gofile"
    assert isinstance(adapter, GofileAdapter)
    assert "gofile" in hosts.adapter_host_ids()


def test_adapter_flags_and_urls():
    a = GofileAdapter()
    assert (a.api_url, a.panel_url) == ("https://api.gofile.io/", "https://gofile.io/myfiles")
    assert a.has_user_info and a.can_delete
    assert a.can_sign_up
    assert a.has_file_manager and a.has_inventory_scan
    assert a.file_url("9f8e7d6c-5b4a-3928-1716-151413121110") == \
        "https://gofile.io/d/9f8e7d6c-5b4a-3928-1716-151413121110"


def _second_caller_waits_behind_first(first_answer):
    """Thread A holds the spacer slot with a request that blocks, then answers
    ``first_answer``. Thread B starts after its first guard check has passed
    and so waits for the slot. A is released. Returns (B's result, A's result,
    the client): an exception instance or the data."""
    in_request = threading.Event()
    release = threading.Event()

    def blocked(call):
        in_request.set()
        assert release.wait(10)
        return first_answer

    c = _client(blocked, _answer(data={"sent": "by B"}))
    results = {}

    def run(name):
        try:
            results[name] = api_call(c, "GET", "accounts/getid")
        except BaseException as e:      # the test compares the exception
            results[name] = e

    a = threading.Thread(target=run, args=("a",))
    b = threading.Thread(target=run, args=("b",))
    b_checked = threading.Event()
    original = gofile._check_allowed

    def spy(digest):
        original(digest)
        if threading.current_thread() is b:
            b_checked.set()

    with patch.object(gofile, "_check_allowed", spy):
        a.start()
        assert in_request.wait(10)
        b.start()
        assert b_checked.wait(10)       # B passed its first check; A has not answered
        release.set()
        a.join(10)
        b.join(10)
    assert not a.is_alive() and not b.is_alive()
    return results["b"], results["a"], c


def test_queued_call_is_not_sent_after_a_rate_limit_answer():
    b, a, c = _second_caller_waits_behind_first(_answer(429, "error-rateLimit"))
    assert isinstance(a, GofileRateLimited)
    assert isinstance(b, GofileRateLimited)
    assert len(c.calls) == 1


def test_queued_call_is_not_sent_after_a_refused_token():
    b, a, c = _second_caller_waits_behind_first(_answer(401, "error-auth"))
    assert isinstance(a, GofileError) and str(a) == TOKEN_REJECTED
    assert isinstance(b, GofileError) and str(b) == TOKEN_REJECTED
    assert len(c.calls) == 1
