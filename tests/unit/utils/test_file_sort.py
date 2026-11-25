"""explorer_sort: Explorer's order, and natural order when comparing fails."""

from unittest.mock import patch

import pytest

import src.utils.file_sort as file_sort

pytestmark = pytest.mark.unit


def test_explorer_order():
    assert file_sort.explorer_sort(["img10.jpg", "img2.jpg", "img1.jpg"]) == ["img1.jpg", "img2.jpg", "img10.jpg"]


def test_a_failing_comparison_falls_back_to_natural_order():
    def broken_key():
        def key(_name):
            raise OSError("StrCmpLogicalW unavailable")
        return key

    with patch.object(file_sort, 'explorer_sort_key', broken_key):
        assert file_sort.explorer_sort(["img10.jpg", "img2.jpg"]) == ["img2.jpg", "img10.jpg"]
