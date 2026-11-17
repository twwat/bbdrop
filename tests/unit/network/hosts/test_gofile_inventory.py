"""Gofile's Premium link scan: one paged walk of the whole account, and what it refuses to guess."""

import json
from datetime import datetime

import pytest

import src.network.hosts.gofile as gofile
from src.network.file_manager.client import FileInfo
from src.network.hosts import get_adapter
from src.network.hosts.base import NeedsPremium
from src.network.hosts.gofile import (
    NEEDS_PREMIUM,
    GofileAdapter,
    GofileError,
    key_digest,
)
from src.network.inventory_check import check_gallery_from_inventory
from tests.unit.network.hosts.fake_client import FakeClient

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"   # never appears in any output
ACCOUNT_ID = "8b9c0d1e-2f3a-4b4c-ad5e-6f7a8b9c0d1e"
ROOT = "9f8e7d6c-5b4a-3928-1716-151413121110"
DIGEST = key_digest(TOKEN)
CONTENTS = "https://api.gofile.io/contents/"

F1 = "11111111-1111-4111-8111-111111111111"
F2 = "22222222-2222-4222-8222-222222222222"
F3 = "33333333-3333-4333-8333-333333333333"
F4 = "44444444-4444-4444-8444-444444444444"
FILE_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
FILE_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _ok(data, **extra):
    return (200, {}, json.dumps({"status": "ok", "data": data, **extra}).encode())


def _account(tier="premium"):
    return [
        _ok({"id": ACCOUNT_ID, "tier": tier}),
        _ok({"id": ACCOUNT_ID, "tier": tier, "rootFolder": ROOT,
             "statsCurrent": {"storage": 5, "fileCount": 3, "folderCount": 2}}),
    ]


def _details(tier="premium"):
    return _ok({"id": ACCOUNT_ID, "tier": tier, "rootFolder": ROOT,
                "statsCurrent": {"storage": 5, "fileCount": 3, "folderCount": 2}})


def _file(ident, name="a.zip", size=10, create=1754512800):
    return {"id": ident, "type": "file", "name": name, "size": size, "createTime": create}


def _folder(ident, name="gal", children=None, count=None, create=1754512800):
    node = {"id": ident, "type": "folder", "name": name, "createTime": create}
    if children is not None:
        node["children"] = {c["id"]: c for c in children}
        node["childrenCount"] = len(children) if count is None else count
    elif count is not None:
        node["childrenCount"] = count
    return node


def _page(children, *, number=1, has_next=False, total=None):
    root = {"id": ROOT, "type": "folder", "name": "root",
            "childrenCount": len(children),
            "children": {c["id"]: c for c in children}}
    meta = {"page": number, "pageSize": 1000, "totalCount": total or len(children),
            "totalPages": 1, "hasNextPage": has_next}
    return _ok(root, metadata=meta)


def _client(*responses, tier="premium"):
    return FakeClient(_account(tier) + list(responses), key=TOKEN, host_id="gofile")


def _contents_calls(c):
    return [call for call in c.calls if call.url.startswith(CONTENTS)]


def test_registry_flags():
    adapter = get_adapter("gofile")
    assert adapter.has_inventory_scan and adapter.has_file_manager


def test_free_account_inventory_needs_premium():
    c = _client(tier="standard")
    with pytest.raises(NeedsPremium) as e:
        GofileAdapter().get_inventory(c)
    assert str(e.value) == NEEDS_PREMIUM == "Needs Gofile Premium"
    assert _contents_calls(c) == []
    assert gofile._inventory == {}


def test_inventory_walks_nested_children_and_pages():
    inner = _folder(F2, "inner", [_file(FILE_B, "b.zip", 7)])
    outer = _folder(F1, "outer", [inner, _file(FILE_A, "a.zip", 4)])
    c = _client(_page([outer], has_next=True), _page([_folder(F3, "second")], number=2))
    inventory, age = GofileAdapter().get_inventory(c)

    assert set(inventory) == {F1, F2, F3, FILE_A, FILE_B}
    assert (inventory[F1].is_folder, inventory[F2].is_folder, inventory[FILE_A].is_folder) == (
        True, True, False)
    assert inventory[FILE_B].size == 7 and inventory[FILE_B].name == "b.zip"
    assert inventory[FILE_B].created == datetime.fromtimestamp(1754512800)
    assert inventory[FILE_B].parent_id == F2
    assert age == 0.0

    calls = _contents_calls(c)
    assert [(x.method, x.url) for x in calls] == [
        ("GET", f"{CONTENTS}{ROOT}?maxdepth=16&page=1&pageSize=1000"),
        ("GET", f"{CONTENTS}{ROOT}?maxdepth=16&page=2&pageSize=1000"),
    ]
    assert TOKEN not in repr([x.url for x in c.calls])


def test_inventory_is_cached_for_600_seconds(clock):
    # the account answer is only reused for 60 s, so each call re-reads it (one request)
    c = _client(_page([_folder(F1)]), _details(),
                _page([_folder(F1), _folder(F2)]))
    adapter = GofileAdapter()
    first, age = adapter.get_inventory(c)
    assert (set(first), age) == ({F1}, 0.0)
    clock.advance(580)
    again, age = adapter.get_inventory(c)
    assert set(again) == {F1} and age == pytest.approx(580, abs=10)
    assert len(_contents_calls(c)) == 1
    clock.advance(30)
    fresh, age = adapter.get_inventory(c)
    assert set(fresh) == {F1, F2} and age == 0.0
    assert len(_contents_calls(c)) == 2


def test_inventory_truncated_child_list_raises():
    broken = _folder(F1, "gal", [_file(FILE_A), _file(FILE_B)], count=3)
    c = _client(_page([broken]))
    with pytest.raises(GofileError) as e:
        GofileAdapter().get_inventory(c)
    assert str(e.value) == "Gofile returned part of a folder's contents — not marking anything offline"
    assert gofile._inventory == {}


def test_inventory_folder_with_count_but_no_children_raises():
    c = _client(_page([_folder(F1, "deep", count=2)]))
    with pytest.raises(GofileError):
        GofileAdapter().get_inventory(c)


def test_inventory_root_is_exempt_from_the_child_count():
    root_page = _page([_folder(F1)], has_next=True, total=5)
    data = json.loads(root_page[2])["data"]
    data["childrenCount"] = 5            # paged: only 1 of 5 children on this page
    c = _client(_ok(data, metadata={"page": 1, "pageSize": 1000, "totalCount": 5,
                                    "totalPages": 2, "hasNextPage": True}),
                _page([_folder(F2)], number=2))
    inventory, _ = GofileAdapter().get_inventory(c)
    assert set(inventory) == {F1, F2}


def test_inventory_page_failure_marks_nothing():
    c = _client(_page([_folder(F1)], has_next=True),
                (502, {}, b"<html>Bad gateway</html>"),
                _page([_folder(F1)]), )
    with pytest.raises(Exception):
        GofileAdapter().get_inventory(c)
    assert gofile._inventory == {}
    inventory, _ = GofileAdapter().get_inventory(c)     # asks again: nothing was cached
    assert set(inventory) == {F1}
    assert len(_contents_calls(c)) == 3


def test_inventory_too_many_pages_raises():
    answers = [_page([_folder(F1)], number=n, has_next=True) for n in range(1, 205)]
    c = _client(*answers)
    with pytest.raises(GofileError) as e:
        GofileAdapter().get_inventory(c)
    assert str(e.value) == "Gofile's file list is longer than BBDrop reads — not marking anything offline"
    assert len(_contents_calls(c)) == 200
    assert gofile._inventory == {}


@pytest.mark.parametrize("answer", [
    _ok({"id": ROOT, "type": "folder", "children": []}, metadata={"hasNextPage": False}),
    _ok({"id": ROOT, "type": "folder", "children": {"x": "not a node"}},
        metadata={"hasNextPage": False}),
    _ok({"id": ROOT, "type": "folder", "children": {}}),                     # no metadata
    _ok({"id": ROOT, "type": "folder"}, metadata={"hasNextPage": False}),    # no children
])
def test_inventory_unreadable_answer_raises(answer):
    c = _client(answer)
    with pytest.raises(GofileError):
        GofileAdapter().get_inventory(c)
    assert gofile._inventory == {}


def test_inventory_empty_root_with_zero_count_is_empty():
    c = _client(_ok({"id": ROOT, "type": "folder", "childrenCount": 0},
                    metadata={"hasNextPage": False}))
    found, age = GofileAdapter().get_inventory(c)
    assert found == {} and age == 0.0
    assert len(_contents_calls(c)) == 1


@pytest.mark.parametrize("data", [
    {"id": ROOT, "type": "folder", "childrenCount": 3},        # says it has children
    {"id": ROOT, "type": "folder", "childrenCount": "0"},      # not the integer 0
    {"id": ROOT, "type": "folder", "childrenCount": None},
])
def test_inventory_root_without_children_and_not_zero_count_raises(data):
    c = _client(_ok(data, metadata={"hasNextPage": False}))
    with pytest.raises(GofileError) as e:
        GofileAdapter().get_inventory(c)
    assert str(e.value) == gofile.UNREADABLE_LISTING
    assert gofile._inventory == {}


def test_inventory_includes_session_uploads():
    c = _client(_page([_folder(F1)]))
    gofile._session_uploads[DIGEST] = {F4: FileInfo(id=F4, name="new", is_folder=True)}
    inventory, _ = GofileAdapter().get_inventory(c)
    assert set(inventory) == {F1, F4}
    again, _ = GofileAdapter().get_inventory(c)
    assert set(again) == {F1, F4}


def test_scan_matches_a_gallery_folder():
    c = _client(_page([_folder(F1)]))
    inventory, _ = GofileAdapter().get_inventory(c)
    result = check_gallery_from_inventory(
        {F1: "https://gofile.io/d/abc", F2: "https://gofile.io/d/def"}, inventory)
    assert (result["online"], result["offline"], result["status"]) == (1, 1, "partial")


def test_inventory_forgets_deleted_folder():
    c = _client(_page([_folder(F1, "gone", [_file(FILE_A)]), _folder(F2)]),
                _ok({}))                                 # the delete answer
    adapter = GofileAdapter()
    adapter.get_inventory(c)
    adapter.delete(c, F1)
    inventory, _ = adapter.get_inventory(c)
    assert set(inventory) == {F2}          # the folder and what was inside it
    assert len(_contents_calls(c)) == 1    # one listing; the DELETE is not a listing
    assert [x.method for x in c.calls][-1] == "DELETE"


def test_inventory_failure_does_not_touch_session_uploads():
    c = _client((502, {}, b"x"))
    gofile._session_uploads[DIGEST] = {F4: FileInfo(id=F4, name="new", is_folder=True)}
    with pytest.raises(Exception):
        GofileAdapter().get_inventory(c)
    assert F4 in gofile._session_uploads[DIGEST]


def test_clear_state_forgets_the_file_manager_names():
    gofile._known_folders[DIGEST] = {F1: ("x", "/")}
    gofile.clear_state()
    assert gofile._known_folders == {}


def test_folder_deleted_during_a_walk_is_not_listed_as_present():
    adapter = GofileAdapter()

    def delete_between_pages(_call):
        gofile.forget(c, [F1])         # what adapter.delete / the file manager's delete do
        return _page([_folder(F3)], number=2)

    c = _client(_page([_folder(F1, "gone", [_file(FILE_A)]), _folder(F2)], has_next=True),
                delete_between_pages)
    inventory, _ = adapter.get_inventory(c)
    assert set(inventory) == {F2, F3}                 # not F1, nor what was inside it
    again, _ = adapter.get_inventory(c)               # from the cache
    assert set(again) == {F2, F3}
    assert set(gofile._inventory[DIGEST][1]) == {F2, F3}
    assert gofile._walk_forgotten == {}               # the tombstones end with the walk


def test_tombstones_end_when_a_walk_fails():
    c = _client((502, {}, b"x"))
    with pytest.raises(Exception):
        GofileAdapter().get_inventory(c)
    assert gofile._walk_forgotten == {}
