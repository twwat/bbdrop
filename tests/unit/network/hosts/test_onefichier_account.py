"""1fichier adapter: guarded API calls, account info and the credential test.

1fichier bans the IP and account after repeated 401/403/404/410 answers,
allows 3 API requests a second and one user/info.cgi call per 5 minutes per
account. These tests pin every one of those guards.
"""

import configparser
import json
import threading
import time as real_time

import pytest

import src.network.hosts.onefichier as onefichier
from src.core.file_host_config import get_file_host_setting, save_file_host_setting
from src.network.file_host_client import UploadRejectedError
from src.network.hosts import get_adapter
from src.network.hosts.onefichier import (
    ACCOUNT_REFUSED,
    ACCOUNT_TTL,
    KEY_REJECTED,
    KEY_REJECTED_TEST,
    NO_KEY,
    NOT_RECHECKED,
    RATE_LIMITED,
    RATE_LIMITED_ACCOUNT,
    STOPPED_STATUS,
    OneFichierAdapter,
    OneFichierError,
    OneFichierRateLimited,
    _scrub,
    api_call,
    key_digest,
)
from tests.unit.network.hosts.conftest import _clear_state
from tests.unit.network.hosts.fake_client import FakeClient

pytestmark = pytest.mark.unit

INFO_URL = "https://api.1fichier.com/v1/user/info.cgi"


def _ok(**fields):
    return (200, {}, json.dumps(fields).encode())


def _info(offer=0, hot=100, cold=50, avail=850, email="a@b"):
    fields = {"offer": offer, "hot_storage": hot, "cold_storage": cold, "email": email}
    if avail is not None:
        fields["available_storage"] = avail
    return _ok(**fields)


def _ini_value(tmp_path, key):
    cfg = configparser.ConfigParser()
    cfg.read(tmp_path / "bbdrop.ini", encoding="utf-8")
    return cfg.getint("FILE_HOSTS", f"1fichier_{key}")


# ---------------------------------------------------------------- account info

def test_user_info_maps_storage_and_tier():
    c = FakeClient([(200, {}, json.dumps({"offer": 0, "hot_storage": 100, "cold_storage": 50,
                                           "available_storage": 850, "email": "a@b"}).encode())])
    info = OneFichierAdapter().get_user_info(c)
    assert (info["storage_used"], info["storage_left"], info["storage_total"]) == (150, 850, 1000)
    assert info["is_premium"] is False and info["tier"] == "Free" and "email" not in info["raw_response"]
    call = c.calls[0]
    assert call.url == "https://api.1fichier.com/v1/user/info.cgi" and call.headers["Authorization"] == "Bearer KEY123"
    assert call.follow_redirects is False and call.reauth is False
    assert call.method == "POST" and call.headers["Content-Type"] == "application/json"
    assert json.loads(call.body) == {}


@pytest.mark.parametrize("offer,tier", [(1, "Premium"), (2, "Access"), (3, "Premium GOLD"),
                                        (4, "Premium Light 500G"), (5, "Premium Light 1000G"),
                                        (9, "offer 9")])
def test_paid_tiers(offer, tier):
    info = OneFichierAdapter().get_user_info(FakeClient([_info(offer=offer)]))
    assert info["tier"] == tier and info["is_premium"] is True


@pytest.mark.parametrize("avail", [-150, 0, None])
def test_no_positive_available_storage_returns_used_only(avail):
    info = OneFichierAdapter().get_user_info(FakeClient([_info(avail=avail)]))
    assert info["storage_used"] == 150
    assert "storage_total" not in info and "storage_left" not in info


def test_email_and_key_reach_no_log_or_result():
    c = FakeClient([_info(email="secret@mail.example")])
    info = OneFichierAdapter().get_user_info(c)
    text = repr(info) + repr(c.logs) + repr(onefichier._account_cache)
    assert "secret@mail.example" not in text and "KEY123" not in text


def test_user_info_is_cached_for_five_minutes(clock):
    c = FakeClient([_info(), _info(hot=200)])
    adapter = OneFichierAdapter()
    adapter.get_user_info(c)
    clock.advance(299)
    assert adapter.get_user_info(c)["storage_used"] == 150
    assert len(c.calls) == 1
    clock.advance(2)
    assert adapter.get_user_info(c)["storage_used"] == 250
    assert len(c.calls) == 2


def test_cache_is_per_key(clock):
    adapter = OneFichierAdapter()
    adapter.get_user_info(FakeClient([_info()], key="KEY_A"))
    other = FakeClient([], key="KEY_B")
    # A different key has no cached answer; it still waits out 1fichier's
    # once-a-minute-per-IP limit since the last account check.
    with pytest.raises(OneFichierRateLimited) as exc:
        adapter.get_user_info(other)
    assert exc.value.retry_at == int(clock.time()) + 60
    assert other.calls == []
    clock.advance(61)
    other.responses = [_info(hot=1)]
    assert adapter.get_user_info(other)["storage_used"] == 51
    assert len(other.calls) == 1
    assert len(onefichier._account_cache) == 2


def test_cache_holds_no_key_text():
    c = FakeClient([_info()])
    OneFichierAdapter().get_user_info(c)
    assert len(onefichier._account_cache) == 1
    assert all("KEY123" not in k for k in onefichier._account_cache)
    assert list(onefichier._account_cache) == [key_digest("KEY123")]


def test_key_digest_is_sha256_hex():
    import hashlib
    assert key_digest("KEY123") == hashlib.sha256(b"KEY123").hexdigest()


def test_restart_inside_five_minutes_makes_no_request(clock):
    save_file_host_setting("1fichier", "last_account_check", int(clock.time()) - 120)
    c = FakeClient([])
    with pytest.raises(OneFichierRateLimited) as exc:
        OneFichierAdapter().get_user_info(c)
    assert str(exc.value) == RATE_LIMITED_ACCOUNT
    assert c.calls == []


def test_saved_check_time_in_the_future_counts_as_never(clock):
    save_file_host_setting("1fichier", "last_account_check", int(clock.time()) + 10_000)
    c = FakeClient([_info()])
    OneFichierAdapter().get_user_info(c)
    assert len(c.calls) == 1


def test_check_time_saved_before_request(clock, tmp_path):
    seen = []

    def boom(call):
        seen.append(get_file_host_setting("1fichier", "last_account_check", "int"))
        raise RuntimeError("Connection failed")

    c = FakeClient([boom])
    with pytest.raises(RuntimeError):
        OneFichierAdapter().get_user_info(c)
    assert seen == [int(clock.time())]
    assert _ini_value(tmp_path, "last_account_check") == int(clock.time())
    assert onefichier._account_cache == {}


def test_failures_are_not_cached(clock):
    c = FakeClient([(500, {}, b"")])
    with pytest.raises(Exception, match="1fichier API answered 500"):
        OneFichierAdapter().get_user_info(c)
    assert onefichier._account_cache == {}


def test_two_threads_missing_cache_make_one_request():
    started, release = threading.Event(), threading.Event()

    def slow(call):
        started.set()
        release.wait(5)
        return _info()

    c = FakeClient([slow])
    adapter = OneFichierAdapter()
    results, errors = [], []

    def run():
        try:
            results.append(adapter.get_user_info(c))
        except Exception as e:  # noqa: BLE001 - recorded for the assert
            errors.append(e)

    t1 = threading.Thread(target=run)
    t1.start()
    assert started.wait(5)
    t2 = threading.Thread(target=run)
    t2.start()
    real_time.sleep(0.2)          # t2 is now waiting for t1's answer
    release.set()
    t1.join(5)
    t2.join(5)
    assert errors == []
    assert len(results) == 2 and all(r["storage_used"] == 150 for r in results)
    assert len(c.calls) == 1


# ------------------------------------------------------------------- api_call

def test_no_key_makes_no_request():
    c = FakeClient([], key="")
    with pytest.raises(OneFichierError, match=NO_KEY):
        api_call(c, "file/ls.cgi", {})
    assert c.calls == []


@pytest.mark.parametrize("status", [401, 403])
def test_401_and_403_raise_key_rejected_and_are_remembered(status):
    c = FakeClient([(status, {}, b'{"status":"KO","message":"Not authenticated #247"}')])
    with pytest.raises(OneFichierError) as exc:
        api_call(c, "file/ls.cgi", {"folder_id": 0})
    assert str(exc.value) == KEY_REJECTED
    assert not isinstance(exc.value, OneFichierRateLimited)
    assert key_digest("KEY123") in onefichier._rejected
    for path, account in (("file/ls.cgi", False), ("user/info.cgi", True), ("upload/get_upload_server.cgi", False)):
        with pytest.raises(OneFichierError, match=KEY_REJECTED):
            api_call(c, path, {}, account=account)
    with pytest.raises(OneFichierError, match=KEY_REJECTED):
        OneFichierAdapter().get_user_info(c)
    assert len(c.calls) == 1


@pytest.mark.parametrize("answer,error", [
    ((401, {}, b""), KEY_REJECTED),
    ((429, {}, b""), RATE_LIMITED),
])
def test_request_queued_behind_a_rejection_or_rate_limit_is_never_sent(answer, error):
    started, release = threading.Event(), threading.Event()

    def slow(call):
        started.set()
        release.wait(5)
        return answer

    c = FakeClient([slow, _ok(status="OK")])
    errors = []

    def run():
        try:
            api_call(c, "file/ls.cgi", {})
        except Exception as e:  # noqa: BLE001 - recorded for the assert
            errors.append(str(e))

    t1 = threading.Thread(target=run)
    t1.start()
    assert started.wait(5)
    t2 = threading.Thread(target=run)
    t2.start()
    real_time.sleep(0.2)          # t2 passed its first check and is queued
    release.set()
    t1.join(5)
    t2.join(5)
    assert errors == [error, error]
    assert len(c.calls) == 1


def test_rejection_beats_a_cached_account_answer(clock):
    c = FakeClient([_info(), (401, {}, b"")])
    adapter = OneFichierAdapter()
    adapter.get_user_info(c)
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    with pytest.raises(OneFichierError, match=KEY_REJECTED):
        adapter.get_user_info(c)
    assert len(c.calls) == 2


def _restart():
    """What an app restart keeps: the INI, not the module state."""
    _clear_state()


@pytest.mark.parametrize("status", [401, 403])
def test_rejection_is_saved_in_the_ini(status):
    c = FakeClient([(status, {}, b"")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    assert get_file_host_setting("1fichier", "rejected_key_digest") == key_digest("KEY123")


def test_rejected_key_is_not_tried_after_a_restart():
    c = FakeClient([(401, {}, b"")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    _restart()
    with pytest.raises(OneFichierError) as exc:
        api_call(c, "file/ls.cgi", {})
    assert str(exc.value) == KEY_REJECTED
    with pytest.raises(OneFichierError, match=KEY_REJECTED):
        OneFichierAdapter().get_user_info(c)
    assert len(c.calls) == 1


def test_rejected_key_after_a_restart_fails_the_test_not_unverified(clock):
    # Inside 5 minutes of the last check: without the saved rejection this
    # would be an unverified success.
    c = FakeClient([(401, {}, b"")])
    assert OneFichierAdapter().test_credentials(c)["success"] is False
    _restart()
    clock.advance(60)
    r = OneFichierAdapter().test_credentials(c)
    assert r == {"success": False, "message": KEY_REJECTED_TEST, "error": KEY_REJECTED_TEST}
    assert len(c.calls) == 1


def test_new_key_after_a_restart_is_tried():
    c = FakeClient([(401, {}, b""), _ok(status="OK")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    _restart()
    c.auth_token = "OTHERKEY"
    assert api_call(c, "file/ls.cgi", {}) == {"status": "OK"}
    assert len(c.calls) == 2


def test_rate_limit_is_not_saved_as_a_rejection():
    flood = (403, {}, b'{"status":"KO","message":"Flood detected: IP Locked #12"}')
    with pytest.raises(OneFichierRateLimited):
        api_call(FakeClient([flood]), "file/ls.cgi", {})
    assert get_file_host_setting("1fichier", "rejected_key_digest") == ""


def test_new_key_after_rejection_is_tried():
    c = FakeClient([(401, {}, b""), _ok(status="OK")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    c.auth_token = "OTHERKEY"
    assert api_call(c, "file/ls.cgi", {}) == {"status": "OK"}
    assert c.calls[1].headers["Authorization"] == "Bearer OTHERKEY"


@pytest.mark.parametrize("status", [404, 410])
def test_404_and_410_stop(status):
    c = FakeClient([(status, {}, b"")])
    with pytest.raises(OneFichierError) as exc:
        api_call(c, "file/mv.cgi", {})
    assert str(exc.value) == STOPPED_STATUS.format(status=status)
    assert isinstance(exc.value, UploadRejectedError)
    assert onefichier._rejected == set()


def test_other_status_is_retryable_plain_exception():
    with pytest.raises(Exception) as exc:
        api_call(FakeClient([(502, {}, b"<html>")]), "file/ls.cgi", {})
    assert str(exc.value) == "1fichier API answered 502"
    assert not isinstance(exc.value, UploadRejectedError)


@pytest.mark.parametrize("body", [b"<html>not json</html>", b"[1, 2]"])
def test_unreadable_200(body):
    with pytest.raises(Exception, match="1fichier sent an unreadable answer") as exc:
        api_call(FakeClient([(200, {}, body)]), "file/ls.cgi", {})
    assert not isinstance(exc.value, UploadRejectedError)


def test_flood_message_on_403_is_rate_limit_not_rejection():
    c = FakeClient([(403, {}, b'{"status":"KO","message":"Flood detected: IP Locked #12"}')])
    with pytest.raises(OneFichierRateLimited) as exc:
        api_call(c, "file/ls.cgi", {})
    assert str(exc.value) == RATE_LIMITED
    assert key_digest("KEY123") not in onefichier._rejected


@pytest.mark.parametrize("answer", [(429, {}, b""),
                                    (200, {}, b'{"status":"KO","message":"Too many requests"}'),
                                    (400, {}, b'{"status":"KO","message":"Rate limit exceeded"}')])
def test_rate_limit_answers(answer):
    with pytest.raises(OneFichierRateLimited):
        api_call(FakeClient([answer]), "file/ls.cgi", {})


def test_rate_limit_cooldown_blocks_requests(clock):
    flood = (403, {}, b'{"status":"KO","message":"Flood detected: IP Locked #12"}')
    c = FakeClient([flood, _ok(status="OK")])
    with pytest.raises(OneFichierRateLimited):
        api_call(c, "user/info.cgi", {}, account=True)
    clock.advance(10)
    with pytest.raises(OneFichierRateLimited) as exc:
        api_call(c, "user/info.cgi", {}, account=True)
    assert str(exc.value) == RATE_LIMITED_ACCOUNT
    assert len(c.calls) == 1
    clock.advance(291)
    assert api_call(c, "user/info.cgi", {}, account=True) == {"status": "OK"}
    assert len(c.calls) == 2


def test_other_paths_cool_down_for_a_minute(clock):
    c = FakeClient([(429, {}, b""), _ok(status="OK")])
    with pytest.raises(OneFichierRateLimited):
        api_call(c, "file/ls.cgi", {})
    clock.advance(59)
    with pytest.raises(OneFichierRateLimited, match=RATE_LIMITED):
        api_call(c, "file/ls.cgi", {})
    clock.advance(2)
    api_call(c, "file/ls.cgi", {})
    assert len(c.calls) == 2


def test_calls_are_spaced_a_third_of_a_second(clock):
    c = FakeClient([_ok(), _ok(), _ok()], clock=clock)
    for _ in range(3):
        api_call(c, "file/ls.cgi", {})
    gaps = [b - a for a, b in zip(c.times, c.times[1:])]
    assert all(g >= 1 / 3 - 1e-9 for g in gaps), gaps


def test_no_wait_when_the_last_call_was_long_ago(clock):
    c = FakeClient([_ok(), _ok()], clock=clock)
    api_call(c, "file/ls.cgi", {})
    clock.advance(5)
    clock.sleeps.clear()
    api_call(c, "file/ls.cgi", {})
    assert all(s <= 0 for s in clock.sleeps)


def test_refused_account_check_is_an_error_and_not_cached():
    c = FakeClient([_ok(status="KO", message="Account locked")])
    with pytest.raises(OneFichierError) as exc:
        OneFichierAdapter().get_user_info(c)
    assert str(exc.value) == ACCOUNT_REFUSED.format(message="Account locked")
    assert not isinstance(exc.value, OneFichierRateLimited)
    assert onefichier._account_cache == {}


def test_refused_account_check_scrubs_the_email():
    c = FakeClient([_ok(status="KO", message="Account john.doe+x@mail.example.com is locked")])
    r = OneFichierAdapter().test_credentials(c)
    msg = ACCOUNT_REFUSED.format(message="Account [email] is locked")
    assert r == {"success": False, "message": msg, "error": msg}
    assert onefichier._account_cache == {}


def test_scrub_replaces_emails_and_cuts_to_200():
    assert _scrub("mail a@b.co and c.d@e.fr now") == "mail [email] and [email] now"
    assert _scrub("x" * 300) == "x" * 200
    assert _scrub("") == ""


# ------------------------------------------------------------ credential test

def test_credential_test_success_names_tier():
    r = OneFichierAdapter().test_credentials(FakeClient([_info(offer=1)]))
    assert r["success"] is True
    assert r["message"] == "API key accepted — Premium account"
    assert r["user_info"]["tier"] == "Premium"


def test_credential_test_from_cache_says_when(clock):
    c = FakeClient([_info(offer=0)])
    adapter = OneFichierAdapter()
    adapter.get_user_info(c)
    clock.advance(180)
    r = adapter.test_credentials(c)
    assert r["success"] is True
    assert r["message"] == "API key accepted — Free account (checked 3 min ago)"
    assert len(c.calls) == 1


def test_credential_test_rate_limited_is_unverified_success(clock):
    checked = int(clock.time()) - 120
    save_file_host_setting("1fichier", "last_account_check", checked)
    c = FakeClient([])
    r = OneFichierAdapter().test_credentials(c)
    assert r["success"] is True and r["unverified"] is True
    assert "Key not re-checked" in r["message"]
    hhmm = real_time.strftime("%H:%M", real_time.localtime(checked + ACCOUNT_TTL))
    assert r["message"] == NOT_RECHECKED.format(hhmm=hhmm)
    assert "user_info" not in r
    assert c.calls == []


def test_credential_test_rate_limit_answer_is_unverified_success(clock):
    c = FakeClient([(429, {}, b"")])
    r = OneFichierAdapter().test_credentials(c)
    assert r["success"] is True and r["unverified"] is True
    hhmm = real_time.strftime("%H:%M", real_time.localtime(clock.time() + 300))
    assert r["message"] == NOT_RECHECKED.format(hhmm=hhmm)
    assert len(c.calls) == 1


def test_credential_test_rejected_key():
    r = OneFichierAdapter().test_credentials(FakeClient([(401, {}, b"")]))
    assert r == {"success": False, "message": KEY_REJECTED_TEST, "error": KEY_REJECTED_TEST}


def test_credential_test_no_key():
    c = FakeClient([], key="")
    r = OneFichierAdapter().test_credentials(c)
    assert r == {"success": False, "message": NO_KEY, "error": NO_KEY}
    assert c.calls == []


def test_credential_test_other_error_never_retries():
    c = FakeClient([(404, {}, b"")])
    r = OneFichierAdapter().test_credentials(c)
    msg = STOPPED_STATUS.format(status=404)
    assert r == {"success": False, "message": msg, "error": msg}
    assert len(c.calls) == 1


# ------------------------------------------------------------------- adapter

def test_registered():
    assert isinstance(get_adapter("1fichier"), OneFichierAdapter)


def test_adapter_facts():
    a = OneFichierAdapter()
    assert a.host_id == "1fichier"
    assert a.api_url == "https://api.1fichier.com/"
    assert a.panel_url == "https://1fichier.com/console/index.pl"
    assert a.has_user_info and a.can_delete and a.has_file_manager and a.has_inventory_scan
    assert a.file_url("abc123") == "https://1fichier.com/?abc123"


def test_errors_are_non_retryable_upload_rejections():
    assert issubclass(OneFichierError, UploadRejectedError)
    assert issubclass(OneFichierRateLimited, OneFichierError)


# ------------------------------------- an endpoint that has gone away (404/410)

@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("path,account", [("upload/get_upload_server.cgi", False),
                                          ("user/info.cgi", True),
                                          ("file/ls.cgi", False)])
def test_404_on_an_id_less_path_is_remembered_until_restart(path, account, status):
    c = FakeClient([(status, {}, b"")])
    stopped = STOPPED_STATUS.format(status=status)
    with pytest.raises(onefichier.OneFichierGone, match=stopped):
        api_call(c, path, {}, account=account)
    for _ in range(3):                    # 50 queued galleries: no more requests
        with pytest.raises(onefichier.OneFichierGone) as exc:
            api_call(c, path, {}, account=account)
        assert str(exc.value) == stopped
    assert len(c.calls) == 1
    assert onefichier._rejected == set()


def test_remembered_404_path_is_per_key_and_per_path():
    c = FakeClient([(404, {}, b""), _ok(status="OK"), _ok(status="OK")])
    with pytest.raises(onefichier.OneFichierGone):
        api_call(c, "upload/get_upload_server.cgi", {})
    assert api_call(c, "file/ls.cgi", {}) == {"status": "OK"}          # another path
    c.auth_token = "OTHERKEY"
    assert api_call(c, "upload/get_upload_server.cgi", {}) == {"status": "OK"}  # another key
    assert len(c.calls) == 3


def test_remembered_404_path_is_forgotten_on_restart():
    c = FakeClient([(404, {}, b""), _ok(status="OK")])
    with pytest.raises(onefichier.OneFichierGone):
        api_call(c, "upload/get_upload_server.cgi", {})
    _restart()
    assert api_call(c, "upload/get_upload_server.cgi", {}) == {"status": "OK"}
    assert len(c.calls) == 2


def test_404_on_a_path_with_ids_is_not_remembered():
    c = FakeClient([(404, {}, b""), _ok(status="OK")])
    with pytest.raises(onefichier.OneFichierGone):
        api_call(c, "file/mv.cgi", {})
    assert api_call(c, "file/mv.cgi", {}) == {"status": "OK"}
    assert len(c.calls) == 2


def test_account_check_on_a_gone_endpoint_makes_no_request_and_saves_no_time(clock):
    c = FakeClient([(404, {}, b"")])
    adapter = OneFichierAdapter()
    assert adapter.test_credentials(c)["success"] is False
    saved = get_file_host_setting("1fichier", "last_account_check", "int")
    clock.advance(ACCOUNT_TTL + 1)
    r = adapter.test_credentials(c)
    msg = STOPPED_STATUS.format(status=404)
    assert r == {"success": False, "message": msg, "error": msg}
    assert get_file_host_setting("1fichier", "last_account_check", "int") == saved
    assert len(c.calls) == 1


def test_upload_on_a_gone_upload_server_endpoint_makes_no_request(tmp_path):
    f = tmp_path / "a.zip"
    f.write_bytes(b"data")
    c = FakeClient([(404, {}, b"")])
    adapter = OneFichierAdapter()
    for _ in range(3):
        with pytest.raises(onefichier.OneFichierGone):
            adapter.upload(c, f)
    assert len(c.calls) == 1 and c.sent == []


# ------------------------------------- saving the key again clears a rejection

def test_saving_credentials_clears_the_rejection_and_the_same_key_is_tried_again():
    c = FakeClient([(403, {}, b""), _ok(status="OK")])
    with pytest.raises(OneFichierError, match=KEY_REJECTED):
        api_call(c, "file/ls.cgi", {})
    assert get_file_host_setting("1fichier", "rejected_key_digest") == key_digest("KEY123")
    OneFichierAdapter().on_credentials_saved()
    assert onefichier._rejected == set()
    assert get_file_host_setting("1fichier", "rejected_key_digest") == ""
    assert api_call(c, "file/ls.cgi", {}) == {"status": "OK"}     # same key, one request
    assert len(c.calls) == 2


def test_saving_credentials_after_a_restart_clears_the_saved_rejection():
    c = FakeClient([(401, {}, b""), _ok(status="OK")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    _restart()
    get_adapter("1fichier").on_credentials_saved()
    assert api_call(c, "file/ls.cgi", {}) == {"status": "OK"}
    assert len(c.calls) == 2


def test_saving_credentials_without_a_rejection_sends_nothing():
    c = FakeClient([])
    OneFichierAdapter().on_credentials_saved()
    assert c.calls == []
    assert get_file_host_setting("1fichier", "rejected_key_digest") == ""


# --------------------- the 5-minute gate belongs to the key that made the check

def test_account_check_saves_the_digest_of_its_key(clock):
    seen = []

    def answer(call):
        seen.append(get_file_host_setting("1fichier", "last_account_check_key"))
        return _info()

    OneFichierAdapter().get_user_info(FakeClient([answer]))
    assert seen == [key_digest("KEY123")]           # saved before the request
    assert get_file_host_setting("1fichier", "last_account_check_key") == key_digest("KEY123")
    assert get_file_host_setting("1fichier", "last_account_check", "int") == int(clock.time())


def test_wrong_key_then_right_key_a_minute_later_is_checked(clock):
    adapter = OneFichierAdapter()
    wrong = FakeClient([(401, {}, b"")], key="WRONG")
    assert adapter.test_credentials(wrong)["message"] == KEY_REJECTED_TEST
    clock.advance(61)
    right = FakeClient([_info(offer=1)], key="RIGHT")
    r = adapter.test_credentials(right)
    assert r["success"] is True and "unverified" not in r
    assert r["message"] == "API key accepted — Premium account"
    assert len(right.calls) == 1
    assert get_file_host_setting("1fichier", "last_account_check_key") == key_digest("RIGHT")


def test_same_key_within_five_minutes_is_not_rechecked(clock):
    c = FakeClient([_info()])
    adapter = OneFichierAdapter()
    adapter.get_user_info(c)
    _restart()                      # no cached answer; the INI still holds the check
    clock.advance(200)
    r = adapter.test_credentials(c)
    assert r["success"] is True and r["unverified"] is True
    hhmm = real_time.strftime("%H:%M", real_time.localtime(clock.time() - 200 + ACCOUNT_TTL))
    assert r["message"] == NOT_RECHECKED.format(hhmm=hhmm)
    assert len(c.calls) == 1


def test_different_key_within_a_minute_is_not_rechecked(clock):
    adapter = OneFichierAdapter()
    adapter.get_user_info(FakeClient([_info()], key="KEY_A"))
    clock.advance(30)
    other = FakeClient([], key="KEY_B")
    r = adapter.test_credentials(other)
    assert r["success"] is True and r["unverified"] is True
    hhmm = real_time.strftime("%H:%M", real_time.localtime(clock.time() - 30 + 60))
    assert r["message"] == NOT_RECHECKED.format(hhmm=hhmm)
    assert other.calls == []


def test_check_time_saved_without_a_key_digest_counts_as_the_same_key(clock):
    # Saved by a version that didn't record the key: assume it was this key
    save_file_host_setting("1fichier", "last_account_check", int(clock.time()) - 120)
    c = FakeClient([], key="ANY")
    with pytest.raises(OneFichierRateLimited) as exc:
        OneFichierAdapter().get_user_info(c)
    assert exc.value.retry_at == int(clock.time()) - 120 + ACCOUNT_TTL
    assert c.calls == []


def test_saving_credentials_writes_the_ini_before_clearing_memory(monkeypatch):
    """Cleared memory with the digest still in the INI would let another
    thread's _check_allowed read the INI and re-add the rejection."""
    c = FakeClient([(401, {}, b"")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    digest = key_digest("KEY123")
    seen = []
    real_save = onefichier.save_file_host_setting

    def save(host_id, key, value):
        seen.append((key, value, digest in onefichier._rejected))
        real_save(host_id, key, value)

    monkeypatch.setattr(onefichier, "save_file_host_setting", save)
    OneFichierAdapter().on_credentials_saved()
    assert seen == [("rejected_key_digest", "", True)]   # memory still held it
    assert onefichier._rejected == set()


def test_rejection_is_not_re_added_by_a_check_between_ini_and_memory(monkeypatch):
    c = FakeClient([(401, {}, b""), _ok(status="OK")])
    with pytest.raises(OneFichierError):
        api_call(c, "file/ls.cgi", {})
    real_save = onefichier.save_file_host_setting

    def save_then_check(host_id, key, value):
        real_save(host_id, key, value)
        # another thread checks right after the INI write
        with pytest.raises(OneFichierError):
            onefichier._check_allowed(key_digest("KEY123"), account=False)

    monkeypatch.setattr(onefichier, "save_file_host_setting", save_then_check)
    OneFichierAdapter().on_credentials_saved()
    monkeypatch.setattr(onefichier, "save_file_host_setting", real_save)
    assert api_call(c, "file/ls.cgi", {}) == {"status": "OK"}
    assert len(c.calls) == 2


@pytest.mark.parametrize("answer", [_ok(status="KO"), _ok(status="KO", message="")])
def test_refused_account_check_without_a_message_says_so(answer):
    r = OneFichierAdapter().test_credentials(FakeClient([answer]))
    msg = ACCOUNT_REFUSED.format(message="no reason given")
    assert r == {"success": False, "message": msg, "error": msg}
