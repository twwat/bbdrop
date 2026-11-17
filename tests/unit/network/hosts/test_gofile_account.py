"""Gofile account info and the credential test."""

import json
import time as real_time

import pytest

import src.network.hosts.gofile as gofile
from src.network.hosts.gofile import (
    NOT_CHECKED,
    REFUSED,
    TEST_OK_FREE,
    TEST_OK_PREMIUM,
    TOKEN_REJECTED,
    TOKEN_REJECTED_TEST,
    GofileAdapter,
    GofileError,
    GofileRateLimited,
    account,
)
from src.utils.format_utils import format_host_storage_size
from tests.unit.network.hosts.fake_client import FakeClient

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"   # never appears in any output
EMAIL = "a@b.c"
ACCOUNT_ID = "8b9c0d1e-2f3a-4b4c-ad5e-6f7a8b9c0d1e"
ROOT = "9f8e7d6c-5b4a-3928-1716-151413121110"


def _ok(**data):
    return (200, {}, json.dumps({"status": "ok", "data": data}).encode())


def _getid(tier="standard", ident=ACCOUNT_ID):
    return _ok(id=ident, email=EMAIL, tier=tier)


def _details(tier="standard", root=ROOT, storage=2481621, files=40, folders=41):
    return _ok(id=ACCOUNT_ID, email=EMAIL, tier=tier, token=TOKEN, rootFolder=root,
               statsCurrent={"storage": storage, "fileCount": files, "folderCount": folders})


def _client(*responses, key=TOKEN):
    return FakeClient(list(responses), key=key, host_id="gofile")


def test_account_items_and_tier():
    c = _client(_getid("standard"), _details("standard"))
    info = account(c)
    assert info == {"id": ACCOUNT_ID, "tier": "Free", "root_folder": ROOT,
                    "storage_used": 2481621, "items": 81, "is_premium": False}
    assert [(x.method, x.url) for x in c.calls] == [
        ("GET", "https://api.gofile.io/accounts/getid"),
        ("GET", f"https://api.gofile.io/accounts/{ACCOUNT_ID}")]


@pytest.mark.parametrize("tier,shown,premium", [
    ("premium", "Premium", True), ("standard", "Free", False), ("free", "Free", False),
    ("guest", "Guest", False), ("enterprise", "Enterprise", False)])
def test_tier_names(tier, shown, premium):
    info = account(_client(_getid(tier), _details(tier)))
    assert (info["tier"], info["is_premium"]) == (shown, premium)


def test_account_never_holds_token_or_email():
    c = _client(_getid(), _details())
    result = GofileAdapter().get_user_info(c)
    assert set(result) == {"storage_used", "is_premium", "tier", "items", "raw_response"}
    assert "storage_total" not in result and "storage_left" not in result
    for text in (repr(result), repr(account(c)), repr(gofile._account_cache), repr(gofile._id_cache),
                 repr(c.logs), repr(c.calls[0].url), repr(c.calls[1].url)):
        assert TOKEN not in text and EMAIL not in text


def test_account_bad_root_folder_raises():
    c = _client(_getid(), _details(root="../x"))
    with pytest.raises(GofileError) as e:
        account(c)
    assert str(e.value) == "Gofile sent an unreadable account answer"


def test_account_bad_id_is_never_put_in_a_url():
    c = _client(_getid(ident="../../contents"))
    with pytest.raises(GofileError):
        account(c)
    assert len(c.calls) == 1


def test_account_missing_stats_raises():
    c = _client(_getid(), _ok(id=ACCOUNT_ID, tier="standard", rootFolder=ROOT))
    with pytest.raises(GofileError):
        account(c)


def test_id_cached_and_account_cached_60s(clock):
    c = _client(_getid(), _details(), _details(files=1, folders=1))
    first = account(c)
    assert account(c) == first and len(c.calls) == 2
    clock.advance(61)
    again = account(c)
    assert again["items"] == 2
    assert [x.url.rsplit("/", 1)[1] for x in c.calls] == ["getid", ACCOUNT_ID, ACCOUNT_ID]


def test_cached_result_is_a_copy():
    c = _client(_getid(), _details())
    account(c)["items"] = 0
    assert account(c)["items"] == 81


def test_caches_are_per_token():
    first = _client(_getid(), _details())
    account(first)
    second = _client(_getid(ident="1b9c0d1e-2f3a-4b4c-ad5e-6f7a8b9c0d1e"), _details(files=1, folders=0),
                     key="another_token_value")
    assert account(second)["items"] == 1


def test_tier_follows_the_account_answer_after_an_upgrade(clock):
    c = _client(_getid("standard"), _details("standard"), _details("premium"))
    assert account(c)["tier"] == "Free"
    clock.advance(61)
    assert account(c)["tier"] == "Premium"


def test_test_credentials_free_message():
    c = _client(_getid(), _details(storage=2481621))
    r = GofileAdapter().test_credentials(c)
    used = format_host_storage_size("gofile", 2481621)
    assert r["success"] is True
    assert r["message"] == TEST_OK_FREE.format(tier="Free", used=used, items=81)
    assert r["message"] == f"Token accepted — Free account, {used} in 81 of 10,000 items"
    assert r["user_info"]["items"] == 81
    assert TOKEN not in repr(r)


def test_test_credentials_premium_message():
    c = _client(_getid("premium"), _details("premium"))
    r = GofileAdapter().test_credentials(c)
    assert r["message"] == TEST_OK_PREMIUM.format(tier="Premium", used=format_host_storage_size(
        "gofile", 2481621))
    assert r["message"].endswith(" used")


def test_test_credentials_refused_token():
    c = _client((401, {}, json.dumps({"status": "error-auth"}).encode()))
    r = GofileAdapter().test_credentials(c)
    assert r["success"] is False
    assert r["message"] == TOKEN_REJECTED_TEST
    assert r["error"]
    assert TOKEN not in repr(r)


def test_test_credentials_remembered_refusal_sends_nothing():
    c = _client((401, {}, b""))
    GofileAdapter().test_credentials(c)
    again = GofileAdapter().test_credentials(c)
    assert again["success"] is False and again["message"] == TOKEN_REJECTED_TEST
    assert len(c.calls) == 1


def test_test_credentials_in_cooldown_is_unverified(clock):
    c = _client((429, {}, b""))
    with pytest.raises(GofileRateLimited):
        account(c)
    r = GofileAdapter().test_credentials(c)
    hhmm = real_time.strftime("%H:%M", real_time.localtime(clock.time() + 300))
    assert r == {"success": True, "unverified": True, "message": NOT_CHECKED.format(hhmm=hhmm)}
    assert "{hhmm}" not in r["message"]
    assert len(c.calls) == 1


def test_test_credentials_without_a_token_does_not_raise():
    r = GofileAdapter().test_credentials(_client(key=""))
    assert r["success"] is False and r["message"] == gofile.NO_TOKEN


def test_test_credentials_unreadable_answer_does_not_raise():
    r = GofileAdapter().test_credentials(_client((502, {}, b"<html>")))
    assert r["success"] is False and r["message"] == "Gofile answered 502"


def test_test_credentials_never_shows_the_token_in_an_error():
    def boom(call):
        raise RuntimeError(f"failed with {TOKEN}")
    r = GofileAdapter().test_credentials(_client(boom))
    assert r["success"] is False
    assert TOKEN not in repr(r)


def test_on_credentials_saved_forgets_refused_tokens():
    c = _client((401, {}, b""), _getid(), _details())
    with pytest.raises(GofileError) as e:
        account(c)
    assert str(e.value) == TOKEN_REJECTED
    GofileAdapter().on_credentials_saved()
    assert account(c)["items"] == 81


def test_test_credentials_long_refusal_message_comes_back_whole():
    status = "error-" + "x" * 150
    r = GofileAdapter().test_credentials(_client(
        (200, {}, json.dumps({"status": status}).encode())))
    assert r["success"] is False
    assert r["message"] == REFUSED.format(status=status[:100])
    assert len(r["message"]) > 100
    assert r["error"] == r["message"]


def test_test_credentials_long_error_is_not_cut_but_loses_the_token():
    def boom(call):
        raise RuntimeError("failed " + "y" * 150 + f" with {TOKEN} for {EMAIL} " + "z" * 150)
    r = GofileAdapter().test_credentials(_client(boom))
    assert r["message"] == "failed " + "y" * 150 + " with [token] for [email] " + "z" * 150
    assert TOKEN not in repr(r) and EMAIL not in repr(r)


def test_account_checks_the_guards_before_the_cache(monkeypatch, clock):
    c = _client(_getid(), _details())
    account(c)
    assert len(c.calls) == 2
    monkeypatch.setattr(gofile, "_cooldown_until", clock.time() + 300)
    with pytest.raises(GofileRateLimited):
        account(c)
    monkeypatch.setattr(gofile, "_cooldown_until", 0.0)
    assert account(c)["items"] == 81        # cache again once the cool-down is over
    gofile._rejected.add(gofile.key_digest(TOKEN))
    with pytest.raises(GofileError) as e:
        account(c)
    assert str(e.value) == TOKEN_REJECTED
    assert len(c.calls) == 2
