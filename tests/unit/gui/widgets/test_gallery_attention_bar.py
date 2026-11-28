#!/usr/bin/env python3
"""
pytest-qt tests for GalleryAttentionBar (the bar under the Properties window's tab row).
"""

import pytest
from PyQt6.QtCore import QPoint

from src.gui.gallery_details.snapshot import AttentionItem, attention_items
from src.gui.theme_manager import get_online_status_colors
from src.gui.widgets.gallery_attention_bar import GalleryAttentionBar
from tests.visual.gallery_window_mockup_data import make_mockup_folder, mockup_item, mockup_snapshot


def _offline(host="k2s", name="Keep2Share"):
    return AttentionItem('host_offline', host, f"the {name} link is offline", f"Reupload to {name}")


def _failed(host="filejoker", name="FileJoker"):
    return AttentionItem('host_failed', host, f"the {name} upload failed", f"Retry {name}")


def _gallery_failed():
    return AttentionItem('gallery_failed', None, "the upload failed", "Retry the upload")


def _images_offline():
    return AttentionItem('images_offline', None, "3 images are offline on IMX.to", None)


@pytest.fixture(scope="module")
def mockup_folder(tmp_path_factory):
    """The mockup's 87-JPEG folder, encoded once for this module."""
    return make_mockup_folder(str(tmp_path_factory.mktemp("mockup")))


@pytest.fixture
def bar(qtbot):
    b = GalleryAttentionBar()
    qtbot.addWidget(b)
    return b


def test_attention_bar_mockup_text(bar, mockup_folder):
    snapshot = mockup_snapshot(mockup_folder, now=1_800_000_000)
    bar.set_items(attention_items(mockup_item(mockup_folder), snapshot, image_host_name='IMX.to'))
    assert bar.text_label.text() == (
        "<b>2 things need attention:</b> the Keep2Share link is offline · the FileJoker upload failed")
    assert bar.fix_button.text() == "Fix both"


def test_attention_bar_three_fixes_reads_fix_all_3(bar):
    bar.set_items([_offline(), _failed(), _gallery_failed()])
    assert bar.fix_button.text() == "Fix all 3"


def test_attention_bar_one_problem_singular(bar):
    bar.set_items([_offline()])
    assert bar.text_label.text().startswith("<b>1 thing needs attention:</b>")
    assert bar.fix_button.text() == "Reupload to Keep2Share"
    assert not bar.fix_button.isHidden()


def test_offline_images_text_is_a_link_to_files(bar, qtbot):
    bar.set_items([_offline(), _images_offline()])
    text = bar.text_label.text()
    assert '<a href="offline"' in text
    assert "3 images are offline on IMX.to</a>" in text
    with qtbot.waitSignal(bar.show_offline_images_requested):
        bar.text_label.linkActivated.emit("offline")


def test_no_separate_offline_images_button(bar):
    bar.set_items([_images_offline()])
    assert not hasattr(bar, 'offline_images_button')


def test_attention_dot_still_coloured(bar, qtbot):
    from unittest.mock import patch
    from src.gui.widgets.gallery_widgets import StatusDot
    assert isinstance(bar.dot, StatusDot)
    partial = get_online_status_colors()['partial']
    with patch.object(bar.dot, 'set_color', wraps=bar.dot.set_color) as set_color:
        bar.set_items([_offline()])
    set_color.assert_called_once_with(partial)
    bar.show()
    qtbot.waitExposed(bar)
    assert (bar.dot.width(), bar.dot.height()) == (8, 8)
    centre = bar.dot.grab().toImage().pixelColor(QPoint(4, 4))
    assert centre.name() == partial.name()


def test_images_offline_not_counted_in_the_fixes(bar):
    bar.set_items([_offline(), _images_offline()])
    assert bar.fix_button.text() == "Reupload to Keep2Share"
    bar.set_items([_offline(), _failed(), _images_offline()])
    assert bar.fix_button.text() == "Fix both"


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
    assert text.startswith("<b>3 things need attention:</b>")
    for item in (_offline(), _failed(), _images_offline()):
        assert item.text in text
    assert "…" not in text and "..." not in text


def test_host_names_are_escaped(bar):
    bar.set_items([_offline(name="A<b>&C")])
    assert "the A&lt;b&gt;&amp;C link is offline" in bar.text_label.text()


def test_fix_button_emits_only_fixable_items(bar, qtbot):
    items = [_offline(), _images_offline(), _failed()]
    bar.set_items(items)
    with qtbot.waitSignal(bar.fix_requested) as blocker:
        bar.fix_button.click()
    assert blocker.args[0] == [items[0], items[2]]


def test_fix_button_is_a_normal_button(bar):
    assert bar.fix_button.property('galleryStyle') == 'b'
