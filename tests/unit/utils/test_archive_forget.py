"""ArchiveManager.forget_gallery: drop a removed gallery's cached archive, unless a host is using it."""

from unittest.mock import patch

import pytest

from src.utils.archive_manager import ArchiveManager


@pytest.fixture
def am(tmp_path):
    return ArchiveManager(temp_dir=tmp_path)


def _zip(tmp_path, name="bbdrop_5_x.zip"):
    p = tmp_path / name
    p.write_bytes(b"zip")
    return p


@pytest.mark.unit
class TestForgetGallery:

    def test_forget_unknown_gallery_is_silent(self, am):
        with patch("src.utils.archive_manager.log") as log:
            am.forget_gallery(99)
        assert not any(c.kwargs.get("level") in ("warning", "error") for c in log.call_args_list)

    def test_forget_unused_archive_deletes_it(self, am, tmp_path):
        z = _zip(tmp_path)
        am.archive_cache[5] = ([z], 0)
        am.forget_gallery(5)
        assert not z.exists() and 5 not in am.archive_cache

    def test_forget_archive_in_use_keeps_it(self, am, tmp_path):
        z = _zip(tmp_path)
        am.archive_cache[5] = ([z], 1)
        am.forget_gallery(5)
        assert z.exists() and am.archive_cache[5] == ([z], 1)
