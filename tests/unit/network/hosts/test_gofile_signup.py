"""Gofile sign-up: start_sign_up, token_from_link, finish_sign_up."""

import json

import pytest

import src.network.hosts.gofile as gofile
from src.network.hosts.gofile import (
    BAD_EMAIL,
    BAD_LINK,
    CHECK_EMAIL,
    LINK_REFUSED,
    SIGNUP_REFUSED,
    GofileAdapter,
    GofileError,
    token_from_link,
)
from tests.unit.network.hosts.fake_client import FakeClient

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"
EMAIL = "me@example.com"
ACCOUNT_ID = "8b9c0d1e-2f3a-4b4c-ad5e-6f7a8b9c0d1e"
ROOT = "9f8e7d6c-5b4a-3928-1716-151413121110"


def _ok(**data):
    return (200, {}, json.dumps({"status": "ok", "data": data}).encode())


def _getid():
    return _ok(id=ACCOUNT_ID, tier="standard")


def _details():
    return _ok(id=ACCOUNT_ID, tier="standard", rootFolder=ROOT,
               statsCurrent={"storage": 0, "fileCount": 0, "folderCount": 0})


def _client(*responses, key=None):
    return FakeClient(list(responses), key=key, host_id="gofile")


@pytest.mark.parametrize("pasted", [
    TOKEN,
    f"  {TOKEN}\n",
    f"<https://gofile.io/login/{TOKEN}>",
    f"https://gofile.io/login?token={TOKEN}",
    f'"https://gofile.io/?t={TOKEN}#x"',
    f"'{TOKEN}'",
    f"https://gofile.io/?other={TOKEN}",
    f"https://gofile.io/app#/login/{TOKEN}",
    f"https://gofile.io/app#token={TOKEN}",
    f"https://www.gofile.io/login/{TOKEN}",
    f"https://gofile.io/?x=short&accessToken={TOKEN}",
])
def test_token_from_link_finds_token(pasted):
    assert token_from_link(pasted) == TOKEN


@pytest.mark.parametrize("pasted", [
    "", "short", "   ", f"https://evil.example/login/{TOKEN}",
    "https://gofile.io/d/x7k2", f"https://notgofile.io/login/{TOKEN}",
    f"https://gofile.io.evil.example/login/{TOKEN}", "https://gofile.io/",
])
def test_token_from_link_rejects(pasted):
    assert token_from_link(pasted) is None


def test_token_from_link_prefers_token_key_over_other_values():
    other = "o" * 25
    link = f"https://gofile.io/login/{other}?x={other}&token={TOKEN}"
    assert token_from_link(link) == TOKEN


def test_token_from_link_longest_path_segment_first():
    short, long_ = "a" * 20, "b" * 30
    assert token_from_link(f"https://gofile.io/{short}/{long_}") == long_


def test_adapter_flags_sign_up():
    adapter = GofileAdapter()
    assert adapter.can_sign_up is True
    assert adapter.sign_up_check_email == CHECK_EMAIL
    assert "{email}" in CHECK_EMAIL


def test_start_sign_up_sends_email_without_auth():
    c = _client(_ok())
    assert GofileAdapter().start_sign_up(c, EMAIL) is None
    assert len(c.calls) == 1
    call = c.calls[0]
    assert (call.method, call.url) == ("POST", "https://api.gofile.io/accounts")
    assert "Authorization" not in call.headers
    assert json.loads(call.body) == {"email": EMAIL}


def test_start_sign_up_strips_the_email():
    c = _client(_ok())
    GofileAdapter().start_sign_up(c, f"  {EMAIL} \n")
    assert json.loads(c.calls[0].body) == {"email": EMAIL}


def test_start_sign_up_returns_token_the_answer_carries():
    c = _client(_ok(token=TOKEN, id=ACCOUNT_ID), _getid(), _details())
    assert GofileAdapter().start_sign_up(c, EMAIL) == TOKEN
    assert [x.url for x in c.calls][1:] == [
        "https://api.gofile.io/accounts/getid", f"https://api.gofile.io/accounts/{ACCOUNT_ID}"]
    assert c.calls[1].headers["Authorization"] == f"Bearer {TOKEN}"


def test_start_sign_up_unaccepted_token_means_check_email():
    c = _client(_ok(token=TOKEN), (401, {}, json.dumps({"status": "error-token"}).encode()))
    assert GofileAdapter().start_sign_up(c, EMAIL) is None


@pytest.mark.parametrize("email", ["nope", "a@b", "a b@c.d", "@c.d", "a@.", "", "a@b c.d"])
def test_start_sign_up_bad_email_sends_nothing(email):
    c = _client()
    with pytest.raises(ValueError) as e:
        GofileAdapter().start_sign_up(c, email)
    assert str(e.value) == BAD_EMAIL
    assert c.calls == []


def test_start_sign_up_refused_message():
    c = _client((200, {}, json.dumps({"status": "error-emailExists"}).encode()))
    with pytest.raises(ValueError) as e:
        GofileAdapter().start_sign_up(c, EMAIL)
    assert str(e.value) == SIGNUP_REFUSED.format(status="error-emailExists")
    assert "error-emailExists" in str(e.value) and "gofile.io/myprofile" in str(e.value)
    assert not isinstance(e.value, GofileError)


def test_start_sign_up_refusal_hides_an_email_in_the_status():
    c = _client((200, {}, json.dumps({"status": f"error-exists-{EMAIL}"}).encode()))
    with pytest.raises(ValueError) as e:
        GofileAdapter().start_sign_up(c, EMAIL)
    assert EMAIL not in str(e.value)


def test_start_sign_up_other_gofile_errors_pass_through():
    c = _client((429, {}, b""))
    with pytest.raises(GofileError):
        GofileAdapter().start_sign_up(c, EMAIL)


def test_start_sign_up_never_logs_the_email_or_token():
    c = _client(_ok(token=TOKEN), _getid(), _details())
    GofileAdapter().start_sign_up(c, EMAIL)
    assert EMAIL not in repr(c.logs) and TOKEN not in repr(c.logs)


def test_finish_sign_up_verifies_once():
    c = _client(_getid(), _details())
    link = f"https://gofile.io/login/{TOKEN}"
    assert GofileAdapter().finish_sign_up(c, link) == TOKEN
    assert [x.url for x in c.calls] == [
        "https://api.gofile.io/accounts/getid", f"https://api.gofile.io/accounts/{ACCOUNT_ID}"]
    assert all(x.headers["Authorization"] == "Bearer " + TOKEN for x in c.calls)


def test_finish_sign_up_one_verify_request_per_click_when_refused():
    c = _client((401, {}, b""))
    with pytest.raises(ValueError):
        GofileAdapter().finish_sign_up(c, TOKEN)
    assert len(c.calls) == 1


def test_finish_sign_up_refused_link():
    c = _client((401, {}, json.dumps({"status": "error-token"}).encode()))
    with pytest.raises(ValueError) as e:
        GofileAdapter().finish_sign_up(c, TOKEN)
    assert str(e.value) == LINK_REFUSED
    assert not isinstance(e.value, GofileError)
    assert TOKEN not in str(e.value)


def test_finish_sign_up_bad_link_sends_nothing():
    c = _client()
    with pytest.raises(ValueError) as e:
        GofileAdapter().finish_sign_up(c, "https://evil.example/x")
    assert str(e.value) == BAD_LINK
    assert c.calls == []


def test_finish_sign_up_rate_limit_is_not_called_a_bad_link(clock):
    c = _client((429, {}, b""))
    with pytest.raises(gofile.GofileRateLimited):
        GofileAdapter().finish_sign_up(c, TOKEN)


def test_messages_are_the_agreed_text():
    assert BAD_EMAIL == "That doesn't look like an email address"
    assert SIGNUP_REFUSED.startswith("Gofile refused the sign-up ({status}).")
    assert BAD_LINK.startswith("That isn't a Gofile sign-in link or token")
    assert LINK_REFUSED.startswith("Gofile didn't accept the token in that link")
