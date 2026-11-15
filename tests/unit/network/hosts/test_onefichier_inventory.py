"""1fichier's hourly full listing: time zone, the once-an-hour rule, session uploads."""

import json
import threading
from datetime import datetime, timezone

import pytest

import src.network.hosts.onefichier as onefichier
from src.core.file_host_config import get_file_host_setting, save_file_host_setting
from src.network.file_manager.client import FileInfo
from src.network.hosts.onefichier import (
    INVENTORY_TTL,
    SCAN_WAIT,
    ListingNotAllowedYet,
    OneFichierAdapter,
    key_digest,
    paris_time,
    paris_to_utc,
    remove_files,
)
from tests.unit.network.hosts.fake_client import FakeClient, Sent

pytestmark = pytest.mark.unit

LS_URL = "https://api.1fichier.com/v1/file/ls.cgi"
DIGEST = key_digest("KEY123")


def _ok(**fields):
    return (200, {}, json.dumps(fields).encode())


def _item(fid, name="a.zip", size=100, date="2026-07-15 12:00:00", host="1fichier.com"):
    return {"url": f"https://{host}/?{fid}", "filename": name, "size": size, "date": date,
            "checksum": "x", "content-type": "application/zip", "pass": 0, "acl": 0, "cdn": 0}


def _listing(*items):
    return _ok(status="OK", count=len(items), items=list(items))


def _saved():
    return get_file_host_setting("1fichier", "last_full_listing", "int")


# ----------------------------------------------------------------- time zone

@pytest.mark.parametrize("text,utc", [
    ("2026-01-15 12:00:00", "2026-01-15 11:00:00"),   # winter, CET
    ("2026-07-15 12:00:00", "2026-07-15 10:00:00"),   # summer, CEST
    ("2026-03-29 01:59:59", "2026-03-29 00:59:59"),   # last moment of CET
    ("2026-03-29 03:00:00", "2026-03-29 01:00:00"),   # first moment of CEST
    ("2026-10-25 02:30:00", "2026-10-25 00:30:00"),   # repeated hour -> first (CEST) reading
    ("2026-10-25 03:00:00", "2026-10-25 02:00:00"),   # back on CET
])
def test_paris_to_utc(text, utc):
    assert paris_to_utc(text) == datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", [None, "", "yesterday", "2026-13-01 00:00:00", 5])
def test_paris_to_utc_bad_text_is_none(bad):
    assert paris_to_utc(bad) is None
    assert paris_time(bad) is None


def test_paris_to_utc_out_of_range_is_none():
    # Year 1 minus the UTC offset falls before datetime.min
    assert paris_to_utc("0001-01-01 00:30:00") is None
    assert paris_time("0001-01-01 00:30:00") is None


def test_paris_time_is_local_naive():
    assert paris_time("2026-07-15 12:00:00") == \
        datetime(2026, 7, 15, 10, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


# ------------------------------------------------------------------- listing

def test_first_listing_calls_ls_with_minus_one_and_saves_time_first(clock):
    seen = {}

    def boom(call):
        seen["saved_at_request"] = _saved()
        raise RuntimeError("network down")

    c = FakeClient([boom])
    with pytest.raises(RuntimeError):
        OneFichierAdapter().get_inventory(c)
    assert c.calls[0].url == LS_URL
    assert json.loads(c.calls[0].body) == {"folder_id": -1}
    assert seen["saved_at_request"] == int(clock.time())   # saved before the request
    assert _saved() == int(clock.time())                   # and kept after it failed


def test_listing_builds_file_info(clock):
    c = FakeClient([_listing(_item("abcde12345", name="x.zip", size="2048"))])
    inv, age = OneFichierAdapter().get_inventory(c)
    assert age == 0
    info = inv["abcde12345"]
    assert (info.id, info.name, info.is_folder, info.size) == ("abcde12345", "x.zip", False, 2048)
    assert info.created == paris_time("2026-07-15 12:00:00")
    assert onefichier._inventory[DIGEST][1]["abcde12345"] is info


def test_failed_listing_then_retry_inside_hour_makes_no_request(clock):
    c = FakeClient([_ok(status="KO", message="nope")])
    a = OneFichierAdapter()
    with pytest.raises(Exception):
        a.get_inventory(c)
    clock.advance(30)
    with pytest.raises(ListingNotAllowedYet):
        a.get_inventory(c)
    assert len(c.calls) == 1


def test_http_error_listing_then_retry_makes_no_request(clock):
    c = FakeClient([(500, {}, b"")])
    a = OneFichierAdapter()
    with pytest.raises(Exception):
        a.get_inventory(c)
    with pytest.raises(ListingNotAllowedYet):
        a.get_inventory(c)
    assert len(c.calls) == 1


def test_unreadable_listing_is_an_error_and_not_stored(clock):
    c = FakeClient([_ok(status="OK")])    # no items list: must not read as "no files"
    with pytest.raises(Exception):
        OneFichierAdapter().get_inventory(c)
    assert DIGEST not in onefichier._inventory


def test_second_listing_inside_hour_reuses_and_logs_age(clock):
    c = FakeClient([_listing(_item("abcde12345"))])
    a = OneFichierAdapter()
    first, _ = a.get_inventory(c)
    clock.advance(1200)
    second, age = a.get_inventory(c)
    assert len(c.calls) == 1
    assert second.keys() == first.keys()
    assert age == 1200
    assert ("info", "Reusing the file list from 20 min ago") in c.logs


def test_after_restart_inside_hour_raises_not_allowed(clock):
    save_file_host_setting("1fichier", "last_full_listing", int(clock.time()) - 600)
    c = FakeClient([])
    with pytest.raises(ListingNotAllowedYet) as e:
        OneFichierAdapter().get_inventory(c)
    assert e.value.next_allowed == int(clock.time()) - 600 + INVENTORY_TTL
    assert "next scan possible at" in str(e.value)
    assert str(e.value) == SCAN_WAIT.format(
        hhmm=clock.strftime("%H:%M", clock.localtime(e.value.next_allowed)))
    assert c.calls == []


def test_future_listing_time_is_ignored(clock):
    save_file_host_setting("1fichier", "last_full_listing", int(clock.time()) + 5000)
    c = FakeClient([_listing(_item("abcde12345"))])
    inv, _ = OneFichierAdapter().get_inventory(c)
    assert len(c.calls) == 1 and "abcde12345" in inv
    assert _saved() == int(clock.time())


def test_after_an_hour_lists_again(clock):
    c = FakeClient([_listing(_item("aaaaa11111")), _listing(_item("bbbbb22222"))])
    a = OneFichierAdapter()
    a.get_inventory(c)
    clock.advance(INVENTORY_TTL + 1)
    inv, age = a.get_inventory(c)
    assert len(c.calls) == 2
    assert list(inv) == ["bbbbb22222"] and age == 0


def test_two_threads_make_one_request(clock):
    gate = threading.Event()

    def slow(call):
        gate.wait(5)
        return _listing(_item("abcde12345"))

    c = FakeClient([slow])
    a = OneFichierAdapter()
    outcomes = []

    def run():
        try:
            outcomes.append(a.get_inventory(c)[0])
        except ListingNotAllowedYet as e:
            outcomes.append(e)

    t1, t2 = threading.Thread(target=run), threading.Thread(target=run)
    t1.start()
    t2.start()
    gate.set()
    t1.join(10)
    t2.join(10)
    assert len(c.calls) == 1
    assert len(outcomes) == 2 and all(isinstance(o, dict) for o in outcomes)


def test_session_uploads_count_as_present(clock, tmp_path):
    a = OneFichierAdapter()
    # an upload just before a listing that lacks it
    onefichier._session_uploads[DIGEST] = {
        "zzzzz99999": FileInfo(id="zzzzz99999", name="z", is_folder=False)}
    c = FakeClient([_listing(_item("abcde12345"))])
    inv, _ = a.get_inventory(c)
    assert set(inv) == {"abcde12345", "zzzzz99999"}

    # an upload after the listing, via the real upload path
    f = tmp_path / "n.zip"
    f.write_bytes(b"d")
    up = FakeClient([
        _ok(url="up7.1fichier.com", id="AbCdE12345"),
        _ok(incoming=0, links=[{"download": "https://1fichier.com/?newnew1234",
                                "filename": "n.zip", "size": "1"}]),
    ], send_results=[Sent(302)])
    a.upload(up, f)
    clock.advance(60)
    inv, _ = a.get_inventory(c)
    assert set(inv) == {"abcde12345", "zzzzz99999", "newnew1234"}
    assert len(c.calls) == 1


def test_returned_inventory_is_a_copy(clock):
    c = FakeClient([_listing(_item("abcde12345"))])
    a = OneFichierAdapter()
    inv, _ = a.get_inventory(c)
    inv.clear()
    again, _ = a.get_inventory(c)
    assert "abcde12345" in again


def test_delete_removes_from_inventory(clock):
    c = FakeClient([_listing(_item("abcde12345"), _item("fghij67890")),
                    _ok(status="OK", removed=1, urls=["https://1fichier.com/?abcde12345"])])
    a = OneFichierAdapter()
    a.get_inventory(c)
    a.delete(c, "abcde12345")
    inv, _ = a.get_inventory(c)
    assert set(inv) == {"fghij67890"}


def test_remove_files_drops_ids_from_inventory_and_session_uploads():
    keep = FileInfo(id="bbbbb22222", name="b", is_folder=False)
    gone = FileInfo(id="aaaaa11111", name="a", is_folder=False)
    onefichier._inventory[DIGEST] = (1.0, {"aaaaa11111": gone, "bbbbb22222": keep})
    onefichier._session_uploads[DIGEST] = {"aaaaa11111": gone, "bbbbb22222": keep}
    c = FakeClient([_ok(status="OK", removed=1, urls=["https://1fichier.com/?aaaaa11111"])])
    remove_files(c, ["aaaaa11111"])
    assert onefichier._inventory[DIGEST][1] == {"bbbbb22222": keep}
    assert onefichier._session_uploads[DIGEST] == {"bbbbb22222": keep}


def test_remove_files_with_no_ids_makes_no_request():
    c = FakeClient([])
    assert remove_files(c, []) == (set(), {})
    assert c.calls == []


def test_items_without_link_id_are_skipped(clock):
    bad = {"filename": "hidden", "size": 1, "date": "2026-07-15 12:00:00"}   # no url
    c = FakeClient([_listing(_item("abcde12345"), bad,
                             {"url": "https://1fichier.com/", "filename": "x", "size": 1},
                             {"url": "https://1fichier.com/?bad id!", "filename": "x", "size": 1},
                             "not a dict")])
    inv, _ = OneFichierAdapter().get_inventory(c)
    assert list(inv) == ["abcde12345"]


def test_link_domains_other_than_1fichier_are_matched(clock):
    c = FakeClient([_listing(_item("abcde12345", host="dl4free.com"))])
    inv, _ = OneFichierAdapter().get_inventory(c)
    assert "abcde12345" in inv


def test_bad_date_leaves_created_none(clock):
    c = FakeClient([_listing(_item("abcde12345", date="garbage"))])
    inv, _ = OneFichierAdapter().get_inventory(c)
    assert inv["abcde12345"].created is None


def test_scan_refused_locally_does_not_use_up_the_hour():
    onefichier._rejected.add(DIGEST)
    c = FakeClient([])
    with pytest.raises(onefichier.OneFichierError, match=onefichier.KEY_REJECTED):
        OneFichierAdapter().get_inventory(c)
    assert c.calls == []
    assert not _saved()


def test_listing_on_a_gone_endpoint_makes_no_request_and_keeps_the_hour_free(clock):
    from src.network.hosts.onefichier import OneFichierGone

    c = FakeClient([(404, {}, b"")])
    adapter = OneFichierAdapter()
    with pytest.raises(OneFichierGone):
        adapter.get_inventory(c)
    clock.advance(INVENTORY_TTL + 1)
    saved = _saved()
    with pytest.raises(OneFichierGone):
        adapter.get_inventory(c)
    assert _saved() == saved          # refused locally: the hour is not used up
    assert len(c.calls) == 1


# ------------------------------------- a capped listing marks nothing offline

def test_listing_shorter_than_its_count_is_refused_and_not_cached(clock):
    from src.network.hosts.onefichier import OneFichierError

    answer = _ok(status="OK", count=5, items=[_item("aaaaa11111"), _item("bbbbb22222")])
    c = FakeClient([answer])
    adapter = OneFichierAdapter()
    with pytest.raises(OneFichierError) as e:
        adapter.get_inventory(c)
    assert str(e.value) == "1fichier returned 2 of 5 files — not marking anything offline"
    assert onefichier._inventory == {}
    assert _saved() == int(clock.time())      # the hour is used: no second listing
    clock.advance(60)
    with pytest.raises(ListingNotAllowedYet):
        adapter.get_inventory(c)
    assert len(c.calls) == 1


@pytest.mark.parametrize("count", [2, 1, "9", None, True, 9.0])
def test_listing_count_not_above_items_or_not_an_int_is_accepted(count):
    fields = {"status": "OK", "items": [_item("aaaaa11111"), _item("bbbbb22222")]}
    if count is not None:
        fields["count"] = count
    inventory, age = OneFichierAdapter().get_inventory(FakeClient([_ok(**fields)]))
    assert set(inventory) == {"aaaaa11111", "bbbbb22222"} and age == 0.0
