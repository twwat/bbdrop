"""Gofile file manager: Premium listings, free accounts say "Needs Gofile Premium", mutations."""

import json

import pytest

import src.network.hosts.gofile as gofile
from src.network.file_manager.client import FileManagerCapabilities
from src.network.file_manager.gofile_client import GofileFileManagerClient
from src.network.hosts import get_adapter
from src.network.hosts.base import NeedsPremium
from src.network.hosts.gofile import BAD_ID, REFUSED, GofileError, key_digest
from tests.unit.network.hosts.fake_client import FakeClient, onefichier_isolated

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"   # never appears in any output
ACCOUNT_ID = "8b9c0d1e-2f3a-4b4c-ad5e-6f7a8b9c0d1e"
ROOT = "9f8e7d6c-5b4a-3928-1716-151413121110"
API = "https://api.gofile.io/"
DIGEST = key_digest(TOKEN)

F1 = "11111111-1111-4111-8111-111111111111"
F2 = "22222222-2222-4222-8222-222222222222"
FILE_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
FILE_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def isolation(tmp_path):
    with onefichier_isolated(tmp_path) as clock:
        yield clock


def _ok(data=None, **extra):
    return (200, {}, json.dumps({"status": "ok", "data": data or {}, **extra}).encode())


def _err(status, http=200):
    return (http, {}, json.dumps({"status": status}).encode())


def _account(tier="premium"):
    return [
        _ok({"id": ACCOUNT_ID, "tier": tier}),
        _ok({"id": ACCOUNT_ID, "tier": tier, "rootFolder": ROOT,
             "statsCurrent": {"storage": 2481621, "fileCount": 1, "folderCount": 2}}),
    ]


def _file(ident, name="a.zip", size=10, create=1754512800, mime="application/zip"):
    return {"id": ident, "type": "file", "name": name, "size": size,
            "createTime": create, "mimetype": mime}


def _folder(ident, name="gal", create=1754512800):
    return {"id": ident, "type": "folder", "name": name, "createTime": create}


def _listing(folder_id, children, name="x", total=None, has_next=False, page=1):
    data = {"id": folder_id, "type": "folder", "name": name,
            "childrenCount": len(children), "children": {c["id"]: c for c in children}}
    meta = {"page": page, "pageSize": 100, "totalCount": len(children) if total is None else total,
            "totalPages": 1, "hasNextPage": has_next}
    return _ok(data, metadata=meta)


def _fm(*responses, tier="premium", account=True):
    pre = _account(tier) if account else []
    c = FakeClient(pre + list(responses), key=TOKEN, host_id="gofile")
    return GofileFileManagerClient(c), c


def _tail(c, skip=2):
    return [(x.method, x.url.replace(API, ""), json.loads(x.body) if x.body else None)
            for x in c.calls[skip:]]


# ---------------------------------------------------------------- creation and tiers

def test_create_file_manager_makes_no_request():
    c = FakeClient([], key=TOKEN, host_id="gofile")
    fm = get_adapter("gofile").create_file_manager(c)
    assert isinstance(fm, GofileFileManagerClient)
    assert c.calls == []


def test_free_account_listing_needs_premium():
    fm, c = _fm(tier="standard")
    with pytest.raises(NeedsPremium) as e:
        fm.list_folders("/")
    assert str(e.value) == "Needs Gofile Premium"
    with pytest.raises(NeedsPremium):
        fm.list_files("/")
    with pytest.raises(NeedsPremium):
        fm.get_info([F1])
    assert all("contents" not in x.url for x in c.calls)


def test_free_account_info_says_free():
    fm, _ = _fm(tier="standard")
    info = fm.get_account_info()
    assert info["is_premium"] is False and info["tier"] == "Free"
    assert info["storage_used"] == 2481621


def test_premium_account_info():
    fm, _ = _fm()
    info = fm.get_account_info()
    assert (info["is_premium"], info["tier"]) == (True, "Premium")


def test_free_account_can_create_and_rename_without_a_tier_check():
    fm, c = _fm(_ok({"id": F2, "type": "folder", "name": "New", "parentFolder": F1}), _ok({}),
                account=False)
    assert fm.create_folder("New", F1).success
    assert fm.rename(F2, "Newer").success
    assert [x.method for x in c.calls] == ["POST", "PUT"]     # no account request


# ---------------------------------------------------------------- listing

def test_fm_root_maps_to_root_folder():
    fm, c = _fm(_listing(ROOT, [_folder(F1, "Photos", 1754512800), _file(FILE_A, "b.zip", 99)],
                         total=2))
    result = fm.list_files("/")
    assert _tail(c)[0][:2] == ("GET", f"contents/{ROOT}?page=1&pageSize=100&sortField=name&sortDirection=1")
    assert [(f.id, f.name, f.is_folder, f.size) for f in result.files] == [
        (F1, "Photos", True, 0), (FILE_A, "b.zip", False, 99)]
    assert all(f.parent_id == "/" for f in result.files)
    assert (result.total, result.page, result.per_page) == (2, 1, 100)
    assert result.files[1].content_type == "application/zip"


def test_list_files_sort_and_total_from_metadata():
    fm, c = _fm(_listing(F1, [_file(FILE_A)], name="inner", total=2500, has_next=True, page=3))
    result = fm.list_files(F1, page=3, per_page=1000, sort_by="created", sort_dir="desc")
    assert _tail(c)[0][1] == (f"contents/{F1}?page=3&pageSize=1000"
                              "&sortField=createTime&sortDirection=-1")
    assert result.total == 2500 and result.page == 3
    assert result.files[0].parent_id == F1
    gofile.clear_state()
    fm2, c2 = _fm(_listing(F1, []))
    fm2.list_files(F1, sort_by="size")
    assert "sortField=size&sortDirection=1" in _tail(c2)[0][1]


def test_list_folders_breadcrumb_from_listings_seen():
    fm, c = _fm(_listing(ROOT, [_folder(F1, "Photos"), _file(FILE_A)]),
                _listing(F1, [_folder(F2, "2026")], name="Photos"),
                _listing(F2, [], name="2026"))
    top = fm.list_folders("/")
    assert [(f.id, f.name) for f in top.folders] == [(F1, "Photos")]
    assert top.breadcrumb == [("/", "Root")]
    mid = fm.list_folders(F1)
    assert [(f.id, f.name, f.parent_id) for f in mid.folders] == [(F2, "2026", F1)]
    assert mid.breadcrumb == [("/", "Root"), (F1, "Photos")]
    deep = fm.list_folders(F2)
    assert deep.breadcrumb == [("/", "Root"), (F1, "Photos"), (F2, "2026")]


def test_list_folders_reads_every_page():
    page1 = _listing(ROOT, [_folder(F1, "A")], total=2, has_next=True)
    page2 = _listing(ROOT, [_folder(F2, "B")], total=2, page=2)
    fm, c = _fm(page1, page2)
    result = fm.list_folders("/")
    assert [f.id for f in result.folders] == [F1, F2]
    assert [("page=1" in u, "page=2" in u) for _, u, _ in _tail(c)] == [(True, False), (False, True)]


def test_get_info():
    fm, c = _fm(_ok(_file(FILE_A, "a.zip", 5)),
                _err("error-notFound"),
                _ok(_folder(F1, "gal")))
    found, missing, folder = fm.get_info([FILE_A, FILE_B, F1])
    assert (found.id, found.name, found.size, found.is_folder, found.is_available) == (
        FILE_A, "a.zip", 5, False, True)
    assert (missing.id, missing.name, missing.is_folder, missing.is_available) == (
        FILE_B, "", False, False)
    assert (folder.id, folder.is_folder) == (F1, True)
    assert [u for _, u, _ in _tail(c)] == [f"contents/{FILE_A}", f"contents/{FILE_B}",
                                           f"contents/{F1}"]


def test_get_info_rejects_non_uuid():
    fm, c = _fm(account=False)
    with pytest.raises(GofileError) as e:
        fm.get_info(["x"])
    assert str(e.value) == BAD_ID.format(id="x") and c.calls == []


# ---------------------------------------------------------------- mutations

def test_create_folder_request_and_result():
    fm, c = _fm(_ok({"id": F2, "type": "folder", "name": "New", "parentFolder": ROOT}))
    result = fm.create_folder("New", "/")
    assert result.success and result.data == {"id": F2}
    assert _tail(c) == [("POST", "contents/createFolder",
                         {"parentFolderId": ROOT, "folderName": "New"})]


def test_create_folder_refused_returns_message():
    fm, _ = _fm(_err("error-limits"))
    result = fm.create_folder("New", "/")
    assert result.success is False and "10,000" in result.message


def test_fm_rename_move_copy_delete_requests():
    fm, c = _fm(_ok({}), _ok({}), _ok({}), _ok({}), account=False)
    assert fm.rename(F1, "New name").success
    moved = fm.move([FILE_A, F2], F1)
    copied = fm.copy([FILE_A], F1)
    deleted = fm.delete([FILE_A, F2])
    assert _tail(c, 0) == [
        ("PUT", f"contents/{F1}/update", {"attribute": "name", "attributeValue": "New name"}),
        ("PUT", "contents/move", {"contentsId": f"{FILE_A},{F2}", "folderId": F1}),
        ("POST", "contents/copy", {"contentsId": FILE_A, "folderId": F1}),
        ("DELETE", "contents", {"contentsId": f"{FILE_A},{F2}"}),
    ]
    assert moved.succeeded == [FILE_A, F2] and moved.failed == []
    assert copied.succeeded == [FILE_A] and deleted.succeeded == [FILE_A, F2]


def test_move_to_root_uses_the_account_root():
    fm, c = _fm(_ok({}))
    assert fm.move([FILE_A], "/").succeeded == [FILE_A]
    assert _tail(c)[0][2] == {"contentsId": FILE_A, "folderId": ROOT}


def test_fm_batch_failure_marks_all_failed():
    fm, _ = _fm(_err("error-owner"), account=False)
    result = fm.move([FILE_A, F2], F1)
    assert result.succeeded == []
    assert result.failed == [(FILE_A, REFUSED.format(status="error-owner")),
                             (F2, REFUSED.format(status="error-owner"))]
    assert not result.all_succeeded


def test_free_account_move_and_copy_say_needs_premium():
    fm, _ = _fm(_err("error-notPremium"), _err("error-notPremium"), account=False)
    assert fm.move([FILE_A], F1).failed == [(FILE_A, "Needs Gofile Premium")]
    assert fm.copy([FILE_A], F1).failed == [(FILE_A, "Needs Gofile Premium")]


def test_rename_failure_returns_message():
    fm, _ = _fm(_err("error-owner"), account=False)
    result = fm.rename(F1, "x")
    assert result.success is False and "error-owner" in result.message


@pytest.mark.parametrize("call", [
    lambda fm: fm.rename("x", "n"),
    lambda fm: fm.rename("/", "n"),
    lambda fm: fm.move(["x"], F1),
    lambda fm: fm.move([FILE_A], "x"),
    lambda fm: fm.copy([FILE_A, "x"], F1),
    lambda fm: fm.delete([FILE_A, "x,y"]),
    lambda fm: fm.create_folder("n", "x"),
    lambda fm: fm.list_files("x"),
    lambda fm: fm.list_folders("../x"),
])
def test_fm_rejects_non_uuid_ids(call):
    fm, c = _fm(account=False)
    with pytest.raises(GofileError) as e:
        call(fm)
    assert str(e.value).startswith("Not a Gofile folder id")
    assert c.calls == []


def test_delete_removes_ids_and_descendants_from_the_held_inventory():
    from src.network.file_manager.client import FileInfo
    gofile._inventory[DIGEST] = (gofile.time.time(), {
        F1: FileInfo(id=F1, name="g", is_folder=True),
        FILE_A: FileInfo(id=FILE_A, name="a", is_folder=False, parent_id=F1),
        F2: FileInfo(id=F2, name="other", is_folder=True)})
    gofile._session_uploads[DIGEST] = {F1: FileInfo(id=F1, name="g", is_folder=True)}
    fm, _ = _fm(_ok({}), account=False)
    assert fm.delete([F1]).succeeded == [F1]
    assert set(gofile._inventory[DIGEST][1]) == {F2}
    assert F1 not in gofile._session_uploads[DIGEST]


def test_failed_delete_and_a_move_keep_the_held_inventory():
    from src.network.file_manager.client import FileInfo
    held = {F1: FileInfo(id=F1, name="g", is_folder=True)}
    gofile._inventory[DIGEST] = (gofile.time.time(), dict(held))
    fm, _ = _fm(_err("error-owner"), _ok({}), account=False)
    assert fm.delete([F1]).failed
    assert fm.move([F1], F2).succeeded == [F1]
    assert set(gofile._inventory[DIGEST][1]) == {F1}


def test_move_updates_the_breadcrumb_parent():
    fm, _ = _fm(_listing(ROOT, [_folder(F1, "A"), _folder(F2, "B")]), _ok({}),
                _listing(F1, [], name="A"))
    fm.list_folders("/")
    assert fm.move([F1], F2).succeeded == [F1]
    fm.list_folders(F1)
    assert gofile._known_folders[DIGEST][F1] == ("A", F2)


def test_rename_updates_the_breadcrumb_name():
    fm, _ = _fm(_listing(ROOT, [_folder(F1, "A")]), _ok({}))
    fm.list_folders("/")
    assert fm.rename(F1, "Z").success
    assert gofile._known_folders[DIGEST][F1][0] == "Z"


def test_capabilities():
    fm, _ = _fm(account=False)
    assert fm.get_capabilities() == FileManagerCapabilities(
        can_rename=True, can_move=True, can_delete=True, can_copy=True,
        can_create_folder=True, can_trash=False, can_remote_upload=False,
        can_change_access=False, list_files_includes_folders=True,
        max_items_per_page=1000)
