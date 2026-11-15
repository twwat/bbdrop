"""The inventory match shared by the XFS-web hosts and 1fichier."""

import pytest

from src.network.file_manager.client import FileInfo
from src.network.inventory_check import check_gallery_from_inventory

pytestmark = pytest.mark.unit


def _info(code, available=True):
    return FileInfo(id=code, name=code, is_folder=False, is_available=available)


URLS = {"aaa": "https://h/aaa", "bbb": "https://h/bbb"}


def test_all_found_is_online():
    r = check_gallery_from_inventory(URLS, {"aaa": _info("aaa"), "bbb": _info("bbb")})
    assert r == {"status": "online", "online": 2, "offline": 0, "errors": 0,
                 "total": 2, "offline_urls": []}


def test_none_found_is_offline():
    r = check_gallery_from_inventory(URLS, {})
    assert r["status"] == "offline"
    assert (r["online"], r["offline"], r["total"]) == (0, 2, 2)
    assert r["offline_urls"] == ["https://h/aaa", "https://h/bbb"]


def test_some_is_partial():
    r = check_gallery_from_inventory(URLS, {"aaa": _info("aaa")})
    assert r["status"] == "partial"
    assert (r["online"], r["offline"]) == (1, 1)
    assert r["offline_urls"] == ["https://h/bbb"]


def test_unavailable_file_counts_as_offline():
    r = check_gallery_from_inventory({"aaa": "u"}, {"aaa": _info("aaa", available=False)})
    assert r["status"] == "offline"


def test_empty_is_unknown():
    assert check_gallery_from_inventory({}, {"aaa": _info("aaa")}) == {
        "status": "unknown", "online": 0, "offline": 0, "errors": 0, "total": 0,
        "offline_urls": []}
