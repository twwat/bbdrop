#!/usr/bin/env python3
"""
pytest-qt tests for GalleryAttentionBar (the bar under the Properties window's tab row): one link
per problem, Fix All for two or more fixes, and red for a failure and amber for the rest.
"""

import re
from pathlib import Path

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtWidgets import QLabel, QPushButton

from src.gui.gallery_details.snapshot import AttentionItem, attention_items
from src.gui.theme_manager import get_online_status_colors
from src.gui.dialogs.gallery_properties_window import DEFAULT_SIZE
from src.gui.widgets.gallery_attention_bar import GalleryAttentionBar
from src.gui.widgets.gallery_widgets import shown_text
from tests.visual.gallery_window_mockup_data import make_mockup_folder, mockup_item, mockup_snapshot


def _offline(host="k2s", name="Keep2Share"):
    return AttentionItem('host_offline', host, f"{name} link is offline", f"Reupload to {name}")


def _failed(host="filejoker", name="FileJoker"):
    return AttentionItem('host_failed', host, f"{name} upload failed", f"Retry {name}")


def _gallery_failed():
    return AttentionItem('gallery_failed', None, "Upload failed", "Retry Upload")


def _images_offline():
    return AttentionItem('images_offline', None, "3 images are offline on IMX.to", None)


def _folder_missing():
    return AttentionItem('folder_missing', None, "Folder missing: C:\\gone", None)


@pytest.fixture(scope="module")
def mockup_folder(tmp_path_factory):
    """The mockup's 87-JPEG folder, encoded once for this module."""
    return make_mockup_folder(str(tmp_path_factory.mktemp("mockup")))


@pytest.fixture
def bar(qtbot):
    b = GalleryAttentionBar()
    qtbot.addWidget(b)
    return b


def _dot_colour(bar, qtbot):
    bar.show()
    qtbot.waitExposed(bar)
    return bar.dot.grab().toImage().pixelColor(QPoint(4, 4)).name()


def test_failure_and_warning_looks(bar, qtbot):
    colours = get_online_status_colors()
    bar.set_items([_failed()])
    assert bar.property('severity') == bar.severity == 'failure'
    assert _dot_colour(bar, qtbot) == colours['offline'].name()

    bar.set_items([_offline(), _folder_missing()])
    assert bar.severity == 'warning'
    assert _dot_colour(bar, qtbot) == colours['partial'].name()

    # a failed gallery is a failure too; one failure among warnings makes the bar red
    bar.set_items([_gallery_failed()])
    assert bar.severity == 'failure'
    bar.set_items([_offline(), _images_offline(), _failed()])
    assert bar.severity == 'failure'


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_both_severities_share_the_background_rule(theme):
    """The QSS has one background for both; [severity="failure"] changes only the border."""
    root = Path(__file__).resolve().parents[4]
    qss = (root / 'assets' / 'styles' / 'themes' / f'{theme}.qss').read_text(encoding='utf-8')
    rules = re.findall(r'QWidget#galleryAttentionBar(\[severity="failure"\])?\s*\{([^}]*)\}', qss)
    base = [body for sel, body in rules if not sel]
    failure = [body for sel, body in rules if sel]
    assert len(base) == 1 and f'$colors.{theme}.status.attention_bg' in base[0]
    assert len(failure) == 1
    assert [d.split(':')[0].strip() for d in failure[0].split(';') if d.strip()] == ['border-bottom']
    assert f'$colors.{theme}.status.error' in failure[0]


def test_items_listed_one_per_line_as_links(bar, mockup_folder):
    snapshot = mockup_snapshot(mockup_folder, now=1_800_000_000)
    bar.set_items(attention_items(mockup_item(mockup_folder), snapshot, image_host_name='IMX.to'))
    bar.show()
    assert bar.lead_label.text() == "2 things need attention:"
    assert bar.lead_label.font().bold()
    assert len(bar.item_labels) == 2
    for i, (label, text) in enumerate(zip(bar.item_labels, ("Keep2Share link is offline",
                                                              "FileJoker upload failed"))):
        assert isinstance(label, QLabel)
        assert label.text() == f'<a href="item:{i}">{text}</a>'
        assert 'color' not in label.text()  # the palette's link colour
    texts = [bar.lead_label.text()] + [label.text() for label in bar.item_labels]
    assert not any(" · " in t for t in texts)
    # one per line: stacked, each under the one before
    ys = [label.geometry().y() for label in bar.item_labels]
    assert ys == sorted(ys) and len(set(ys)) == 2


def test_lead_is_singular_for_one(bar):
    bar.set_items([_offline()])
    assert bar.lead_label.text() == "1 thing needs attention:"
    assert len(bar.item_labels) == 1


def test_host_names_are_escaped(bar):
    bar.set_items([_offline(name="A<b>&C")])
    assert bar.item_labels[0].text() == '<a href="item:0">A&lt;b&gt;&amp;C link is offline</a>'


def test_every_problem_is_listed_in_full(bar):
    bar.set_items([_offline(), _failed(), _images_offline(), _folder_missing()])
    assert bar.lead_label.text() == "4 things need attention:"
    shown = " ".join(label.text() for label in bar.item_labels)
    for item in (_offline(), _failed(), _images_offline()):
        assert item.text in shown
    assert "Folder missing: C:\\gone" in shown_text(shown)  # a path's break marks aren't text
    assert "…" not in shown and "..." not in shown


def test_activating_item_emits_it(bar, qtbot):
    items = [_offline(), _folder_missing(), _images_offline()]
    bar.set_items(items)
    with qtbot.waitSignal(bar.item_activated) as blocker:
        bar.item_labels[0].linkActivated.emit("item:0")
    assert blocker.args == [items[0]]
    with qtbot.waitSignal(bar.item_activated) as blocker:
        bar.item_labels[1].linkActivated.emit("item:1")
    assert blocker.args == [items[1]]
    # offline images open the Files tab on them, and nothing else
    with qtbot.assertNotEmitted(bar.item_activated):
        with qtbot.waitSignal(bar.show_offline_images_requested):
            bar.item_labels[2].linkActivated.emit("item:2")


def test_fix_all_only_for_two_or_more(bar):
    bar.set_items([_offline(), _images_offline()])
    assert bar.fix_button.isHidden()
    bar.set_items([_offline(), _failed()])
    assert not bar.fix_button.isHidden()
    assert bar.fix_button.text() == "Fix All (2)"
    assert isinstance(bar.fix_button, QPushButton)
    bar.set_items([_offline(), _failed(), _gallery_failed()])
    assert bar.fix_button.text() == "Fix All (3)"
    # offline images and a missing folder have no fix: not counted
    bar.set_items([_offline(), _images_offline(), _folder_missing()])
    assert bar.fix_button.isHidden()


def test_fix_all_emits_fixable(bar, qtbot):
    items = [_offline(), _images_offline(), _failed()]
    bar.set_items(items)
    with qtbot.waitSignal(bar.fix_all_requested) as blocker:
        bar.fix_button.click()
    assert blocker.args[0] == [items[0], items[2]]


def test_fix_all_is_a_plain_button(bar):
    """No private look: the theme's buttons only."""
    assert bar.fix_button.property('galleryStyle') is None


def test_attention_dot_is_a_status_dot(bar):
    from src.gui.widgets.gallery_widgets import StatusDot
    assert isinstance(bar.dot, StatusDot)
    assert (bar.dot.width(), bar.dot.height()) == (8, 8)


def test_hidden_when_empty(bar):
    bar.set_items([_offline()])
    assert not bar.isHidden()
    bar.set_items([])
    assert bar.isHidden()
    assert bar.item_labels == []


def test_set_items_replaces_the_old_labels(bar, qtbot):
    bar.set_items([_offline(), _failed()])
    first = list(bar.item_labels)
    bar.set_items([_offline()])
    assert len(bar.item_labels) == 1
    qtbot.waitUntil(lambda: sip.isdeleted(first[0]) and sip.isdeleted(first[1]), timeout=2000)


def test_links_can_be_reached_by_keyboard_as_well_as_mouse(bar):
    bar.set_items([_offline(), _failed()])
    wanted = Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    for label in bar.item_labels:
        assert label.textInteractionFlags() & wanted == wanted


def test_a_long_path_does_not_widen_the_bar(bar):
    # QLabel breaks at spaces only: a path with none gave the bar its full width, and the bar sits outside the scroll
    path = "C:\\" + "\\".join(f"folder{n:03d}" for n in range(30))
    assert len(path) > 250
    bar.set_items([AttentionItem('folder_missing', None, f"Folder missing: {path}", None)])
    assert bar.minimumSizeHint().width() < DEFAULT_SIZE[0] // 2
    assert shown_text(bar.item_labels[0].text()) == f'<a href="item:0">Folder missing: {path}</a>'


def test_a_long_path_with_spaces_still_wraps_inside_the_window(bar):
    path = "D:\\" + "\\".join(f"My Holiday Photos {n:03d}" for n in range(12))
    bar.set_items([AttentionItem('folder_missing', None, f"Folder missing: {path}", None)])
    assert bar.minimumSizeHint().width() < DEFAULT_SIZE[0] // 2
