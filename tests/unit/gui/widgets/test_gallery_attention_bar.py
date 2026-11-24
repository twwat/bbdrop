#!/usr/bin/env python3
"""
pytest-qt tests for GalleryAttentionBar (the bar above the Properties window's journey).
"""

import pytest

from src.gui.gallery_details.snapshot import AttentionItem
from src.gui.widgets.gallery_attention_bar import GalleryAttentionBar


def _offline(host="k2s", name="Keep2Share"):
    return AttentionItem('host_offline', host, f"{name} reports this upload as offline",
                         f"Reupload to {name}")


def _failed(host="filejoker", name="FileJoker"):
    return AttentionItem('host_failed', host, f"Upload to {name} failed: timeout", f"Retry {name}")


def _images_offline():
    return AttentionItem('images_offline', None, "3 of 87 images are offline", None)


@pytest.fixture
def bar(qtbot):
    b = GalleryAttentionBar()
    qtbot.addWidget(b)
    return b


def test_single_fix_button_label(bar):
    bar.set_items([_offline()])
    assert bar.fix_button.text() == "Reupload to Keep2Share"
    assert not bar.fix_button.isHidden()


def test_multi_fix_button_label(bar):
    bar.set_items([_offline(), _failed()])
    assert bar.fix_button.text() == "Fix 2"


def test_images_offline_not_counted_in_fix_n(bar):
    bar.set_items([_offline(), _images_offline()])
    assert bar.fix_button.text() == "Reupload to Keep2Share"
    bar.set_items([_offline(), _failed(), _images_offline()])
    assert bar.fix_button.text() == "Fix 2"


def test_only_offline_images_has_no_fix_button(bar):
    bar.set_items([_images_offline()])
    assert not bar.isHidden()
    assert bar.fix_button.isHidden()


def test_hidden_when_empty(bar):
    bar.set_items([_offline()])
    assert not bar.isHidden()
    bar.set_items([])
    assert bar.isHidden()


def test_text_lists_every_problem_in_full(bar):
    bar.set_items([_offline(), _failed(), _images_offline()])
    text = bar.text_label.text()
    assert text.startswith("3 things need attention")
    for item in (_offline(), _failed(), _images_offline()):
        assert item.text in text
    assert "…" not in text and "..." not in text


def test_single_problem_wording(bar):
    bar.set_items([_offline()])
    assert bar.text_label.text().startswith("1 thing needs attention")


def test_fix_button_emits_only_fixable_items(bar, qtbot):
    items = [_offline(), _images_offline(), _failed()]
    bar.set_items(items)
    with qtbot.waitSignal(bar.fix_requested) as blocker:
        bar.fix_button.click()
    assert blocker.args[0] == [items[0], items[2]]


def test_offline_images_link_emits(bar, qtbot):
    bar.set_items([_images_offline()])
    assert not bar.offline_images_button.isHidden()
    with qtbot.waitSignal(bar.show_offline_images_requested):
        bar.offline_images_button.click()


def test_offline_images_link_hidden_without_offline_images(bar):
    bar.set_items([_offline()])
    assert bar.offline_images_button.isHidden()
