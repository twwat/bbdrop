"""1fichier file manager: folder listings (cached 30 s), rename, move, copy, delete."""

import json

import pytest

import src.network.hosts.onefichier as onefichier
from src.network.file_manager.client import BatchResult, FileManagerCapabilities
from src.network.file_manager.onefichier_client import OneFichierFileManagerClient
from src.network.hosts import get_adapter
from src.network.hosts.onefichier import (
    FOLDER_TTL,
    TRASH_NOTE,
    OneFichierError,
    folder_listing,
    key_digest,
    paris_time,
)
from tests.unit.network.hosts.fake_client import FakeClient, onefichier_isolated

pytestmark = pytest.mark.unit

API = "https://api.1fichier.com/v1/"
LS = API + "folder/ls.cgi"
WAIT = "1fichier allows one listing per folder every 30 seconds — try again shortly"


@pytest.fixture(autouse=True)
def onefichier_isolation(tmp_path):
    with onefichier_isolated(tmp_path) as clock:
        yield clock


@pytest.fixture
def clock(onefichier_isolation):
    return onefichier_isolation


def _ok(**fields):
    return (200, {}, json.dumps(fields).encode())


def _item(fid, name="a.zip", size=100, date="2026-07-15 12:00:00", host="1fichier.com"):
    return {"url": f"https://{host}/?{fid}", "filename": name, "size": size, "date": date,
            "checksum": "x", "content-type": "application/zip", "pass": 0, "acl": 0, "cdn": 0}


def _sub(fid, name, date="2026-06-01 09:00:00"):
    return {"id": fid, "name": name, "create_date": date, "pass": 0, "files": 0, "size": 0}


def _ls(folder_id=0, name="", subs=(), items=()):
    return _ok(folder_id=folder_id, name=name, sub_folders=list(subs), items=list(items))


def _bodies(c):
    return [(call.url.replace(API, ""), json.loads(call.body)) for call in c.calls]


def _fm(responses):
    c = FakeClient(responses)
    return OneFichierFileManagerClient(c), c


def _root():
    return _ls(0, "", subs=[_sub(12, "Photos")], items=[_item("abcde12345", "b.zip")])


# ---------------------------------------------------------------- listing

def test_root_listing_shows_folders_then_files():
    fm, c = _fm([_root()])
    result = fm.list_files("/")
    assert _bodies(c) == [("folder/ls.cgi", {"folder_id": 0, "files": 1})]
    assert [(f.id, f.name, f.is_folder) for f in result.files] == [
        ("12", "Photos", True), ("abcde12345", "b.zip", False)]
    folder, file = result.files
    assert folder.created == paris_time("2026-06-01 09:00:00")
    assert (file.size, file.content_type, file.created) == (
        100, "application/zip", paris_time("2026-07-15 12:00:00"))
    assert result.total == 2 and result.page == 1


def test_numeric_folder_id_is_sent_as_a_number():
    fm, c = _fm([_ls(12, "Photos")])
    fm.list_files("12")
    assert _bodies(c) == [("folder/ls.cgi", {"folder_id": 12, "files": 1})]


def test_files_on_other_link_domains_are_listed_by_id():
    fm, _ = _fm([_ls(0, "", items=[_item("abcde12345", host="cjoint.net")])])
    assert fm.list_files("/").files[0].id == "abcde12345"


def test_sorted_with_folders_first_then_paged():
    fm, c = _fm([_ls(0, "", subs=[_sub(2, "b"), _sub(1, "a")],
                     items=[_item("ccccc11111", "z", size=1), _item("ddddd11111", "y", size=9),
                            _item("eeeee11111", "x", size=5)])])
    page1 = fm.list_files("/", page=1, per_page=3, sort_by="size", sort_dir="desc")
    assert [f.name for f in page1.files][2:] == ["y"]
    assert [f.is_folder for f in page1.files] == [True, True, False]
    page2 = fm.list_files("/", page=2, per_page=3, sort_by="size", sort_dir="desc")
    assert [f.name for f in page2.files] == ["x", "z"]
    assert page2.total == 5 and len(c.calls) == 1


def test_same_folder_inside_30s_is_not_fetched_again_even_by_a_new_client(clock):
    fm, c = _fm([_root()])
    fm.list_files("/")
    clock.advance(FOLDER_TTL - 1)
    again = OneFichierFileManagerClient(FakeClient([]))   # no answers: any request fails
    assert [f.id for f in again.list_files("/").files] == ["12", "abcde12345"]
    assert len(c.calls) == 1


def test_folder_is_fetched_again_after_30s(clock):
    fm, c = _fm([_root(), _ls(0, "", items=[_item("fffff11111", "new.zip")])])
    fm.list_files("/")
    clock.advance(FOLDER_TTL + 1)
    assert [f.id for f in fm.list_files("/").files] == ["fffff11111"]
    assert len(c.calls) == 2


def test_failed_listing_is_not_retried_inside_30s(clock):
    fm, c = _fm([(500, {}, b"oops")])
    with pytest.raises(Exception, match="500"):
        fm.list_files("/")
    clock.advance(10)
    with pytest.raises(OneFichierError, match=WAIT):
        fm.list_files("/")
    with pytest.raises(OneFichierError, match=WAIT):
        OneFichierFileManagerClient(c).list_folders("/")
    assert len(c.calls) == 1
    clock.advance(FOLDER_TTL)
    c.responses.append(_root())
    assert len(fm.list_files("/").files) == 2
    assert len(c.calls) == 2


def test_refused_answer_counts_as_a_failed_listing(clock):
    fm, c = _fm([_ok(status="KO", message="no such folder")])
    with pytest.raises(OneFichierError, match="no such folder"):
        fm.list_files("5")
    with pytest.raises(OneFichierError, match=WAIT):
        fm.list_files("5")
    assert len(c.calls) == 1


def test_listing_refused_locally_is_not_recorded_as_a_failure():
    onefichier._rejected.add(key_digest("KEY123"))
    c = FakeClient([])
    with pytest.raises(OneFichierError, match=onefichier.KEY_REJECTED):
        folder_listing(c, 0)
    onefichier._rejected.clear()
    c.responses.append(_root())
    assert folder_listing(c, 0)["folder_id"] == 0


def test_two_folders_are_cached_separately():
    fm, c = _fm([_root(), _ls(12, "Photos", items=[_item("fffff11111", "p.jpg")])])
    fm.list_files("/")
    assert [f.id for f in fm.list_files("12").files] == ["fffff11111"]
    fm.list_files("/")
    fm.list_files("12")
    assert len(c.calls) == 2


def test_list_folders_and_breadcrumb():
    fm, _ = _fm([_ls(0, "", subs=[_sub(12, "Photos")]),
                 _ls(12, "Photos", subs=[_sub(13, "2026")]),
                 _ls(13, "2026")])
    assert [(f.id, f.name) for f in fm.list_folders("/").folders] == [("12", "Photos")]
    assert fm.list_folders("/").breadcrumb == [("/", "Root")]
    inner = fm.list_folders("12")
    assert [(f.id, f.name) for f in inner.folders] == [("13", "2026")]
    assert inner.breadcrumb == [("/", "Root"), ("12", "Photos")]
    assert fm.list_folders("13").breadcrumb == [
        ("/", "Root"), ("12", "Photos"), ("13", "2026")]


# ---------------------------------------------------------------- rename

def test_rename_file_and_folder_use_their_endpoints():
    fm, c = _fm([
        _ok(status="OK", renamed=1, urls=[{"url": "https://cjoint.net/?abcde12345",
                                           "old_filename": "a", "new_filename": "n.zip"}]),
        _ok(status="OK", old_name="Photos", new_name="Pics"),
    ])
    assert fm.rename("abcde12345", "n.zip").success
    assert fm.rename("12", "Pics").success
    assert _bodies(c) == [
        ("file/rename.cgi", {"urls": [{"url": "https://1fichier.com/?abcde12345",
                                       "filename": "n.zip"}]}),
        ("folder/mv.cgi", {"folder_id": 12, "rename": "Pics"}),
    ]


def test_rename_file_fails_when_the_answer_does_not_list_it():
    fm, _ = _fm([_ok(status="KO", renamed=0, urls=[], message="bad name")])
    result = fm.rename("abcde12345", "n.zip")
    assert not result.success and "bad name" in result.message


def test_rename_folder_ko_returns_message():
    fm, _ = _fm([_ok(status="KO", message="name taken")])
    result = fm.rename("12", "Pics")
    assert (result.success, result.message) == (False, "name taken")


def test_rename_then_relist_inside_30s_shows_new_name_without_fetch():
    fm, c = _fm([
        _root(),
        _ok(status="OK", urls=[{"url": "https://1fichier.com/?abcde12345"}]),
        _ok(status="OK"),
    ])
    fm.list_files("/")
    fm.rename("abcde12345", "n.zip")
    fm.rename("12", "Pics")
    names = {f.id: f.name for f in fm.list_files("/").files}
    assert names == {"12": "Pics", "abcde12345": "n.zip"}
    assert [p for p, _ in _bodies(c)] == ["folder/ls.cgi", "file/rename.cgi", "folder/mv.cgi"]


def test_renamed_folder_changes_its_breadcrumb_name():
    fm, _ = _fm([_ls(0, "", subs=[_sub(12, "Photos")]), _ls(12, "Photos"), _ok(status="OK")])
    fm.list_folders("/")
    fm.list_folders("12")
    fm.rename("12", "Pics")
    assert fm.list_folders("12").breadcrumb == [("/", "Root"), ("12", "Pics")]


# ---------------------------------------------------------------- move

def test_move_files_in_one_call_matches_by_link_id_and_updates_listings():
    fm, c = _fm([
        _ls(0, "", subs=[_sub(12, "Photos")],
            items=[_item("aaaaa11111", "a"), _item("bbbbb11111", "b"), _item("ccccc11111", "c")]),
        _ls(12, "Photos"),
        # 1fichier answers KO but moved two files, on another domain; ccccc is not listed
        _ok(status="KO", moved=2, urls=["https://cjoint.net/?aaaaa11111",
                                        "https://1fichier.com/?bbbbb11111"]),
    ])
    fm.list_files("/")
    fm.list_files("12")
    result = fm.move(["aaaaa11111", "bbbbb11111", "ccccc11111"], "12")
    assert _bodies(c)[2] == ("file/mv.cgi", {
        "urls": ["https://1fichier.com/?aaaaa11111", "https://1fichier.com/?bbbbb11111",
                 "https://1fichier.com/?ccccc11111"],
        "destination_folder_id": 12})
    assert result.succeeded == ["aaaaa11111", "bbbbb11111"]
    assert [i for i, _ in result.failed] == ["ccccc11111"]
    assert [f.id for f in fm.list_files("/").files if not f.is_folder] == ["ccccc11111"]
    assert sorted(f.id for f in fm.list_files("12").files) == ["aaaaa11111", "bbbbb11111"]
    assert len(c.calls) == 3          # no listing was fetched again


def test_move_to_root_sends_folder_zero():
    fm, c = _fm([_ok(status="OK", urls=["https://1fichier.com/?aaaaa11111"])])
    assert fm.move(["aaaaa11111"], "/").succeeded == ["aaaaa11111"]
    assert _bodies(c)[0][1]["destination_folder_id"] == 0


def test_move_folder_uses_folder_mv_and_updates_listings():
    fm, c = _fm([
        _ls(0, "", subs=[_sub(12, "Photos"), _sub(13, "Docs")]),
        _ls(13, "Docs"),
        _ok(status="OK"),
    ])
    fm.list_files("/")
    fm.list_files("13")
    result = fm.move(["12"], "13")
    assert _bodies(c)[2] == ("folder/mv.cgi", {"folder_id": 12, "destination_folder_id": 13})
    assert result.succeeded == ["12"] and result.all_succeeded
    assert [f.name for f in fm.list_files("/").files] == ["Docs"]
    assert [f.name for f in fm.list_files("13").files] == ["Photos"]
    assert len(c.calls) == 3


def test_move_folder_ko_fails_it_with_the_message():
    fm, _ = _fm([_ok(status="KO", message="not allowed")])
    result = fm.move(["12"], "13")
    assert result.succeeded == [] and result.failed == [("12", "not allowed")]


def test_move_files_and_folders_together():
    fm, c = _fm([_ok(status="OK", urls=["https://1fichier.com/?aaaaa11111"]), _ok(status="OK")])
    result = fm.move(["12", "aaaaa11111"], "13")
    assert [p for p, _ in _bodies(c)] == ["file/mv.cgi", "folder/mv.cgi"]
    assert sorted(result.succeeded) == ["12", "aaaaa11111"]


def test_move_request_error_fails_those_items_without_raising():
    fm, _ = _fm([(500, {}, b"x")])
    result = fm.move(["aaaaa11111"], "12")
    assert result.succeeded == [] and result.failed[0][0] == "aaaaa11111"


# ---------------------------------------------------------------- copy

def test_copy_files_matches_from_url_and_adds_copies_to_a_cached_destination():
    fm, c = _fm([
        _ls(0, "", subs=[_sub(12, "Photos")], items=[_item("aaaaa11111", "a"), _item("bbbbb11111", "b")]),
        _ls(12, "Photos"),
        _ok(status="OK", copied=1, urls=[{"from_url": "https://cjoint.net/?aaaaa11111",
                                          "to_url": "https://1fichier.com/?zzzzz99999"}]),
    ])
    fm.list_files("/")
    fm.list_files("12")
    result = fm.copy(["aaaaa11111", "bbbbb11111"], "12")
    assert _bodies(c)[2] == ("file/cp.cgi", {
        "urls": ["https://1fichier.com/?aaaaa11111", "https://1fichier.com/?bbbbb11111"],
        "folder_id": 12})
    assert result.succeeded == ["aaaaa11111"]
    assert [i for i, _ in result.failed] == ["bbbbb11111"]
    assert [(f.id, f.name) for f in fm.list_files("12").files] == [("zzzzz99999", "a")]
    assert len(fm.list_files("/").files) == 3           # the source is untouched
    assert len(c.calls) == 3


def test_copy_folder_fails_plainly():
    fm, c = _fm([])
    result = fm.copy(["12"], "13")
    assert result.succeeded == []
    assert result.failed == [("12", "1fichier can't copy folders")]
    assert c.calls == []


# ---------------------------------------------------------------- delete

def test_delete_files_uses_remove_files_and_sets_trash_message():
    fm, c = _fm([
        _ls(0, "", items=[_item("aaaaa11111", "a"), _item("bbbbb11111", "b")]),
        _ok(status="OK", removed=2, urls=["https://1fichier.com/?aaaaa11111",
                                          "https://1fichier.com/?bbbbb11111"]),
    ])
    fm.list_files("/")
    result = fm.delete(["aaaaa11111", "bbbbb11111"])
    assert _bodies(c)[1] == ("file/rm.cgi", {"files": [
        {"url": "https://1fichier.com/?aaaaa11111"}, {"url": "https://1fichier.com/?bbbbb11111"}]})
    assert result.succeeded == ["aaaaa11111", "bbbbb11111"] and result.all_succeeded
    assert result.message == TRASH_NOTE
    assert fm.list_files("/").files == [] and len(c.calls) == 2


def test_delete_refused_file_fails_with_the_delete_message_and_no_note():
    fm, _ = _fm([_ok(status="KO", removed=0, urls=[], message="Confirm multiple")])
    result = fm.delete(["aaaaa11111"])
    assert result.succeeded == [] and result.message == ""
    assert result.failed[0][0] == "aaaaa11111"
    assert "Confirm multiple" in result.failed[0][1]
    assert "Confirm Deletion of Multiple Files" in result.failed[0][1]


def test_delete_folder_uses_folder_rm_and_has_no_trash_note():
    fm, c = _fm([_ls(0, "", subs=[_sub(12, "Photos")]), _ok(status="OK")])
    fm.list_files("/")
    result = fm.delete(["12"])
    assert _bodies(c)[1] == ("folder/rm.cgi", {"folder_id": 12})
    assert result.succeeded == ["12"] and result.message == ""
    assert fm.list_files("/").files == []


def test_delete_folder_ko_fails_it():
    fm, _ = _fm([_ok(status="KO", message="folder not empty")])
    assert fm.delete(["12"]).failed == [("12", "folder not empty")]


def test_delete_files_and_folders_in_one_batch():
    fm, c = _fm([_ok(status="OK", removed=1, urls=["https://1fichier.com/?aaaaa11111"]),
                 _ok(status="OK")])
    result = fm.delete(["12", "aaaaa11111"])
    assert [p for p, _ in _bodies(c)] == ["file/rm.cgi", "folder/rm.cgi"]
    assert sorted(result.succeeded) == ["12", "aaaaa11111"] and result.message == TRASH_NOTE


def test_delete_nothing_makes_no_request():
    fm, c = _fm([])
    assert fm.delete([]) == BatchResult(succeeded=[])
    assert c.calls == []


# ---------------------------------------------------------------- mkdir

def test_mkdir_ok_adds_the_folder_to_the_cached_parent():
    fm, c = _fm([_ls(0, "", items=[_item("aaaaa11111", "a")]),
                 _ok(status="OK", folder_id=77, name="New")])
    fm.list_files("/")
    result = fm.create_folder("New", "/")
    assert _bodies(c)[1] == ("folder/mkdir.cgi", {"name": "New", "folder_id": 0})
    assert result.success and result.data["id"] == "77"
    assert [(f.id, f.name, f.is_folder) for f in fm.list_files("/").files] == [
        ("77", "New", True), ("aaaaa11111", "a", False)]
    assert len(c.calls) == 2


def test_mkdir_in_a_subfolder_sends_its_number():
    fm, c = _fm([_ok(status="OK", folder_id=78, name="Inner")])
    assert fm.create_folder("Inner", "12").success
    assert _bodies(c)[0][1] == {"name": "Inner", "folder_id": 12}


def test_mkdir_ko_returns_message():
    fm, _ = _fm([_ok(status="KO", message="Folder name too long")])
    result = fm.create_folder("x" * 300, "/")
    assert (result.success, result.message) == (False, "Folder name too long")


# ---------------------------------------------------------------- the rest

def test_get_info_never_calls_the_api():
    fm, c = _fm([_root()])
    assert fm.get_info(["abcde12345"]) == []          # nothing cached yet
    fm.list_files("/")
    info = fm.get_info(["abcde12345", "12", "nope1234567"])
    assert sorted((i.id, i.is_folder) for i in info) == [("12", True), ("abcde12345", False)]
    assert [p for p, _ in _bodies(c)] == ["folder/ls.cgi"]
    assert not any("info.cgi" in call.url for call in c.calls)


def test_capabilities():
    caps = OneFichierFileManagerClient(FakeClient([])).get_capabilities()
    assert caps == FileManagerCapabilities(
        can_rename=True, can_move=True, can_delete=True, can_copy=True,
        can_create_folder=True, can_trash=False, can_get_download_link=False,
        list_files_includes_folders=True)


def test_account_info_is_the_clients_guarded_user_info():
    class Client(FakeClient):
        def get_user_info(self):
            return {"tier": "Free"}

    assert OneFichierFileManagerClient(Client([])).get_account_info() == {"tier": "Free"}


def test_adapter_creates_the_client():
    c = FakeClient([])
    assert isinstance(get_adapter("1fichier").create_file_manager(c), OneFichierFileManagerClient)


# ------------------------------------------- 404/410 stop the action, ids are remembered

GONE = (404, {}, b"")
STOPPED = "1fichier answered 404 — stopped so repeated errors don't lock the account"


def test_delete_stops_at_the_first_404():
    fm, c = _fm([GONE, GONE, GONE])
    result = fm.delete(["12", "13", "14"])
    assert len(c.calls) == 1
    assert result.succeeded == [] and result.failed == [
        ("12", STOPPED), ("13", STOPPED), ("14", STOPPED)]


def test_move_stops_at_the_first_404_of_the_file_call():
    fm, c = _fm([GONE, GONE, GONE])
    result = fm.move(["aaaaa11111", "12", "13"], "/")
    assert len(c.calls) == 1
    assert result.succeeded == [] and result.failed == [
        ("aaaaa11111", STOPPED), ("12", STOPPED), ("13", STOPPED)]


def test_delete_404_in_the_middle_sends_nothing_after_it():
    fm, c = _fm([_ok(status="OK", removed=1, urls=["https://1fichier.com/?aaaaa11111"]),
                 GONE, GONE])
    result = fm.delete(["aaaaa11111", "12", "13"])
    assert [p for p, _ in _bodies(c)] == ["file/rm.cgi", "folder/rm.cgi"]
    assert result.succeeded == ["aaaaa11111"]
    assert result.failed == [("12", STOPPED), ("13", STOPPED)]
    assert result.message == TRASH_NOTE


def test_move_404_in_the_middle_sends_nothing_after_it():
    fm, c = _fm([_ok(status="OK"), GONE, GONE])
    result = fm.move(["12", "13", "14"], "20")
    assert [b["folder_id"] for _, b in _bodies(c)] == [12, 13]
    assert result.succeeded == ["12"]
    assert result.failed == [("13", STOPPED), ("14", STOPPED)]


def test_rejected_key_stops_a_batch_too():
    fm, c = _fm([(401, {}, b""), GONE])
    result = fm.delete(["12", "13"])
    assert len(c.calls) == 1
    assert result.failed == [("12", onefichier.KEY_REJECTED), ("13", onefichier.KEY_REJECTED)]


def test_a_folder_that_answered_404_is_not_listed_again(clock):
    fm, c = _fm([GONE])
    with pytest.raises(OneFichierError, match="stopped"):
        fm.list_files("12")
    clock.advance(FOLDER_TTL + 1)
    with pytest.raises(OneFichierError, match="stopped"):
        fm.list_files("12")
    assert len(c.calls) == 1


def test_a_gone_folder_leaves_its_parents_listing_and_breadcrumb(clock):
    fm, c = _fm([_ls(0, "", subs=[_sub(12, "Photos"), _sub(13, "Docs")]), GONE])
    fm.list_files("/")
    with pytest.raises(OneFichierError):
        fm.list_files("12")
    assert [f.name for f in fm.list_files("/").files] == ["Docs"]
    assert fm.list_folders("/").breadcrumb == [("/", "Root")]
    assert [f.name for f in fm.list_folders("/").folders] == ["Docs"]
    assert len(c.calls) == 2


def test_a_file_that_answered_404_on_rename_is_not_sent_again():
    fm, c = _fm([_ls(0, "", items=[_item("aaaaa11111", "a")]), GONE])
    fm.list_files("/")
    first = fm.rename("aaaaa11111", "n")
    second = fm.rename("aaaaa11111", "m")
    assert (first.success, second.success) == (False, False)
    assert STOPPED in first.message and STOPPED in second.message
    assert len(c.calls) == 2
    assert fm.list_files("/").files == []


def test_a_folder_that_answered_404_on_rename_is_not_sent_again():
    fm, c = _fm([GONE])
    assert not fm.rename("12", "x").success
    assert not fm.rename("12", "y").success
    assert fm.move(["12"], "13").failed == [("12", STOPPED)]
    assert fm.delete(["12"]).failed == [("12", STOPPED)]
    assert len(c.calls) == 1


def test_files_of_a_404_batch_are_not_sent_again():
    fm, c = _fm([GONE])
    fm.copy(["aaaaa11111", "bbbbb11111"], "12")
    assert fm.copy(["aaaaa11111"], "12").failed == [("aaaaa11111", STOPPED)]
    assert fm.delete(["bbbbb11111"]).failed[0][1] == STOPPED
    assert len(c.calls) == 1


def test_a_gone_destination_fails_the_move_without_a_request(clock):
    fm, c = _fm([GONE])
    with pytest.raises(OneFichierError):
        fm.list_files("13")
    result = fm.move(["aaaaa11111", "12"], "13")
    assert result.failed == [("aaaaa11111", STOPPED), ("12", STOPPED)]
    assert len(c.calls) == 1


def test_gone_ids_are_per_key():
    fm, _ = _fm([GONE])
    fm.rename("12", "x")
    other = OneFichierFileManagerClient(FakeClient([_ok(status="OK")], key="OTHER"))
    assert other.rename("12", "x").success


def test_link_ids_matches_on_any_domain_for_links_and_dicts():
    assert onefichier.link_ids(["https://cjoint.net/?aaaaa11111", "junk"]) == {"aaaaa11111"}
    assert onefichier.link_ids([{"from_url": "https://1fichier.com/?bbbbb11111"}],
                               "from_url") == {"bbbbb11111"}
    assert onefichier.link_ids(None) == set()


# ------------------------------------------------------------------ fix round 2

def test_remove_files_counts_only_plain_string_urls_as_removed():
    c = FakeClient([_ok(status="KO", removed=0, urls=[{"url": "https://1fichier.com/?aaaaa11111"}])])
    removed, _answer = onefichier.remove_files(c, ["aaaaa11111", "bbbbb11111"])
    assert removed == set()


def test_link_ids_without_a_field_skips_dict_entries():
    urls = ["https://1fichier.com/?aaaaa11111", {"url": "https://1fichier.com/?bbbbb11111"}]
    assert onefichier.link_ids(urls, None) == {"aaaaa11111"}


def test_a_gone_file_with_an_all_digit_id_stays_gone():
    fm, c = _fm([_ls(0, "", items=[_item("12345", "a")]), GONE])
    fm.list_files("/")
    assert not fm.rename("12345", "n").success
    again = fm.rename("12345", "m")
    assert not again.success and STOPPED in again.message
    assert [p for p, _ in _bodies(c)] == ["folder/ls.cgi", "file/rename.cgi"]
    assert fm.delete(["12345"]).failed == [("12345", STOPPED)]
    assert len(c.calls) == 2


# ------------------------------------- a malformed file id is never sent

BAD_IDS = ["/", "AB"]


def _bad(fid):
    return f"Not a 1fichier file id: {fid}"


@pytest.mark.parametrize("fid", BAD_IDS)
def test_rename_of_a_bad_file_id_sends_nothing(fid):
    fm, c = _fm([])
    result = fm.rename(fid, "new.zip")
    assert (result.success, result.message) == (False, _bad(fid))
    assert c.calls == []


@pytest.mark.parametrize("fid", BAD_IDS)
@pytest.mark.parametrize("action", ["move", "copy"])
def test_move_and_copy_skip_a_bad_file_id(fid, action):
    good = "abcde12345"
    answer = (_ok(status="OK", urls=[f"https://1fichier.com/?{good}"]) if action == "move" else
              _ok(status="OK", urls=[{"from_url": f"https://1fichier.com/?{good}",
                                      "to_url": "https://1fichier.com/?zzzzz99999"}]))
    fm, c = _fm([answer])
    result = getattr(fm, action)([fid, good], "/")
    assert result.failed == [(fid, _bad(fid))]
    assert result.succeeded == [good]
    assert len(c.calls) == 1
    assert json.loads(c.calls[0].body)["urls"] == [f"https://1fichier.com/?{good}"]


@pytest.mark.parametrize("fid", BAD_IDS)
def test_move_of_only_a_bad_file_id_sends_nothing(fid):
    fm, c = _fm([])
    result = fm.move([fid], "/")
    assert result.failed == [(fid, _bad(fid))] and result.succeeded == []
    assert c.calls == []


@pytest.mark.parametrize("fid", BAD_IDS)
def test_delete_of_a_bad_file_id_sends_nothing(fid):
    fm, c = _fm([])
    result = fm.delete([fid])
    assert result.failed == [(fid, _bad(fid))] and result.succeeded == []
    assert c.calls == []


@pytest.mark.parametrize("fid", BAD_IDS)
def test_remove_files_refuses_a_bad_file_id_before_sending(fid):
    from src.network.hosts.onefichier import OneFichierAdapter, remove_files

    c = FakeClient([])
    with pytest.raises(OneFichierError) as e:
        remove_files(c, ["abcde12345", fid])
    assert str(e.value) == _bad(fid)
    with pytest.raises(OneFichierError):
        OneFichierAdapter().delete(c, fid)
    assert c.calls == []


@pytest.mark.parametrize("fid", BAD_IDS)
def test_link_building_refuses_a_bad_file_id(fid):
    from src.network.file_manager.onefichier_client import _link

    with pytest.raises(OneFichierError, match="Not a 1fichier file id"):
        _link(fid)
