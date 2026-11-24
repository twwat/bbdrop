"""copy_files_into_gallery: the copy step shared by the Files panel and gallery-table drops."""

import os
from unittest.mock import patch

import pytest

from src.storage.gallery_management import copy_files_into_gallery

pytestmark = pytest.mark.unit


@pytest.fixture
def gallery(tmp_path):
    g = tmp_path / "gallery"
    g.mkdir()
    return g


@pytest.fixture
def source(tmp_path):
    s = tmp_path / "source"
    s.mkdir()
    return s


def test_copies_each_source_and_returns_names(gallery, source):
    a = source / "a.jpg"
    b = source / "b.jpg"
    a.write_bytes(b"aaa")
    b.write_bytes(b"bbbb")

    copied, failed = copy_files_into_gallery(str(gallery), [str(a), str(b)])

    assert copied == ["a.jpg", "b.jpg"]
    assert failed == []
    assert (gallery / "a.jpg").read_bytes() == b"aaa"
    assert (gallery / "b.jpg").read_bytes() == b"bbbb"
    assert a.exists() and b.exists()


def test_never_overwrites_a_file_already_in_the_gallery(gallery, source):
    (gallery / "a.jpg").write_bytes(b"original")
    src = source / "a.jpg"
    src.write_bytes(b"newer")

    copied, failed = copy_files_into_gallery(str(gallery), [str(src)])

    assert copied == []
    assert len(failed) == 1 and failed[0][0] == "a.jpg"
    assert (gallery / "a.jpg").read_bytes() == b"original"


def test_source_already_in_gallery_counts_as_copied(gallery):
    inside = gallery / "here.jpg"
    inside.write_bytes(b"x")

    copied, failed = copy_files_into_gallery(str(gallery), [str(inside)])

    assert copied == ["here.jpg"]
    assert failed == []
    assert inside.read_bytes() == b"x"


def test_failure_reports_name_and_error(gallery, source):
    missing = source / "gone.jpg"

    copied, failed = copy_files_into_gallery(str(gallery), [str(missing)])

    assert copied == []
    assert failed[0][0] == "gone.jpg"
    assert failed[0][1]
    assert not os.path.exists(gallery / "gone.jpg")


def test_dest_appearing_after_the_check_is_never_overwritten(gallery, source):
    """Even if the exists() check misses it, the exclusive create refuses an existing file."""
    (gallery / "a.jpg").write_bytes(b"original")
    src = source / "a.jpg"
    src.write_bytes(b"newer")
    real_exists = os.path.exists

    def blind_to_dest(path):
        return False if os.path.normcase(str(path)) == os.path.normcase(str(gallery / "a.jpg")) else real_exists(path)

    with patch('os.path.exists', side_effect=blind_to_dest):
        copied, failed = copy_files_into_gallery(str(gallery), [str(src)])

    assert copied == []
    assert failed == [("a.jpg", "a file with this name is already in the gallery folder")]
    assert (gallery / "a.jpg").read_bytes() == b"original"


def test_failed_copy_leaves_no_partial_file(gallery, source):
    src = source / "a.jpg"
    src.write_bytes(b"data")

    with patch('shutil.copyfileobj', side_effect=OSError("disk full")):
        copied, failed = copy_files_into_gallery(str(gallery), [str(src)])

    assert copied == []
    assert failed == [("a.jpg", "disk full")]
    assert not (gallery / "a.jpg").exists()


def test_copy_keeps_modification_time(gallery, source):
    src = source / "a.jpg"
    src.write_bytes(b"data")
    os.utime(src, (1_600_000_000, 1_600_000_000))

    copy_files_into_gallery(str(gallery), [str(src)])

    assert int((gallery / "a.jpg").stat().st_mtime) == 1_600_000_000
