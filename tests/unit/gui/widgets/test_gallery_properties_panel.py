#!/usr/bin/env python3
"""
pytest-qt tests for GalleryPropertiesPanel (the Properties window's Overview left column):
the cover, the thumbnail strip and the Properties list of the approved mockup
(docs/superpowers/specs/2026-11-25-gallery-window-mockups/theme-check.html).

Every panel is shut down at teardown, so no test leaves image-loading tasks running.
"""

import io
import os
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec, patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QMenu, QVBoxLayout, QWidget

from src.gui.gallery_table_controller import GalleryTableController
from src.gui.progress_tracker import ProgressTracker
from src.gui.widgets.context_menu_helper import GalleryContextMenuHelper
from src.gui.widgets.gallery_properties_panel import (
    COVER_HEIGHT, COVER_WIDTH, GalleryPropertiesPanel, HOST_LOCKED_TOOLTIP, TILE_HEIGHT,
)
from src.gui.widgets.gallery_widgets import shown_text
from src.gui.widgets.gallery_table import GalleryTableWidget
from src.storage.queue_manager import GalleryQueueItem, QueueManager
from src.utils.format_utils import format_binary_rate, format_binary_size
from tests.visual.gallery_window_mockup_data import make_mockup_folder, mockup_item

MIB = 1024 * 1024
# The Custom/Ext columns the mockup's table shows; the rest are hidden
_SHOWN = ('CUSTOM1', 'CUSTOM2', 'EXT1')
_HIDEABLE = ('CUSTOM1', 'CUSTOM2', 'CUSTOM3', 'CUSTOM4', 'EXT1', 'EXT2', 'EXT3', 'EXT4')
MOCKUP_HIDDEN = tuple(getattr(GalleryTableWidget, f'COL_{n}') for n in _HIDEABLE if n not in _SHOWN)


def _write_jpeg(path, size=(64, 48)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, color='red').save(buf, format='JPEG')
    path.write_bytes(buf.getvalue())
    return path


class FakeMainWindow:
    """Only the attributes the panel uses; the collaborators are spec'd mocks."""

    def __init__(self, hidden_columns=()):
        self.gallery_table = Mock(spec=GalleryTableWidget)
        self.gallery_table.isColumnHidden.side_effect = lambda col: col in hidden_columns
        self.gallery_table_controller = Mock(spec=GalleryTableController)
        self.gallery_table_controller.set_custom_field.return_value = True
        self.context_menu_helper = Mock(spec=GalleryContextMenuHelper)
        # Same signature as BBDropGUI.set_image_host_for_galleries (which forwards to the controller)
        self.set_image_host_for_galleries = create_autospec(
            GalleryTableController, instance=True).set_image_host_for_galleries
        self.queue_manager = Mock(spec=QueueManager)
        self.progress_tracker = Mock(spec=ProgressTracker)
        self.progress_tracker.display_status.side_effect = lambda item: item.status


@pytest.fixture(scope="module")
def mockup_folder(tmp_path_factory):
    """The mockup's 87 images, made once for the module (R1)."""
    return make_mockup_folder(str(tmp_path_factory.mktemp("mockup")))


@pytest.fixture
def mock_item(mockup_folder):
    return mockup_item(mockup_folder)


def mockup_sources(folder):
    return [os.path.join(folder, n) for n in sorted(os.listdir(folder))]


@pytest.fixture
def gallery_dir(tmp_path):
    d = tmp_path / "gallery"
    d.mkdir()
    return d


@pytest.fixture
def item(gallery_dir):
    return GalleryQueueItem(path=str(gallery_dir), name="Beach day", tab_name="Holidays",
                            total_images=3, uploaded_images=1, total_size=5 * 1024 * 1024)


@pytest.fixture
def make_panel(qtbot, item):
    panels = []

    def _make(item_=None, hidden=(), sources=None, refresh=True, show=False, folder_exists=True):
        it = item_ or item
        mw = FakeMainWindow(hidden_columns=hidden)
        holder = QWidget()
        holder.setFixedWidth(COVER_WIDTH)  # the window's 270 px left column
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        panel = GalleryPropertiesPanel(mw, it.path)
        lay.addWidget(panel)
        qtbot.addWidget(holder)
        panel.mw = mw
        panel.holder = holder
        mw.queue_manager.get_item.return_value = it
        panels.append(panel)
        if refresh:
            panel.refresh(it)
        if sources is not None:
            panel.set_thumbnail_sources(sources, folder_exists=folder_exists)
        if show:
            holder.show()
            qtbot.waitExposed(holder)
        return panel

    yield _make
    for panel in panels:
        panel.shutdown()


@pytest.fixture
def mockup_panel(make_panel, mock_item, mockup_folder):
    def _make(**kw):
        panel = make_panel(item_=mock_item, hidden=MOCKUP_HIDDEN, sources=mockup_sources(mockup_folder), **kw)
        panel.set_renamed(True)
        return panel
    return _make


@pytest.fixture
def themed(qtbot):
    """Apply a real theme's QSS; put the app's stylesheet and palette back afterwards."""
    from src.gui.theme_manager import ThemeManager
    app = QApplication.instance()
    sheet, palette = app.styleSheet(), app.palette()
    themes = ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                          refresh_all_status_icons=lambda: None))
    yield themes.apply_theme
    app.setStyleSheet(sheet)
    app.setPalette(palette)


def choose_from_menu(data):
    """Patch QMenu.exec to pick the action carrying `data`."""
    def _exec(menu, *args, **kwargs):
        return next((a for a in menu.actions() if a.data() == data), None)
    return patch.object(QMenu, 'exec', _exec)


# ----------------------------------------------------------------- rows

class TestRows:
    def test_rows_and_labels_match_mockup(self, mockup_panel):
        panel = mockup_panel()
        assert panel.row_labels() == [
            'Folder', 'Added', 'Finished', 'Size', 'Avg speed', 'Template',
            'Image host', 'Renamed', 'Custom 1', 'Custom 2', 'Ext 1', 'More']
        assert panel.more_link.text() == "Custom 3–4, Ext 2–4 ▾"

    def test_values_match_mockup(self, mockup_panel, mock_item):
        mock_item.status = 'ready'  # the image host can still change: the ▾ shows
        panel = mockup_panel()
        assert panel.value_text('FOLDER') == mock_item.path
        assert panel.value_text('ADDED') == "2026-11-20 13:55"
        assert panel.value_text('FINISHED') == "2026-11-20 14:02"
        assert panel.value_text('SIZE') == format_binary_size(int(412.6 * MIB), 1) + " · 87 images"
        assert panel.value_text('SPEED') == format_binary_rate(9.8 * 1024, 1)
        assert panel.value_text('TEMPLATE') == "Default ▾"
        assert panel.value_text('IMAGE_HOST') == "IMX.to ▾"
        assert panel.value_text('RENAMED') == "Yes"
        assert panel.value_text('CUSTOM1') == "Beach, sunset"
        assert panel.value_text('EXT1') == "tagged-ok"

    def test_finished_and_speed_dash_before_finish(self, make_panel, item):
        item.status = 'uploading'
        item.current_kibps = 4000.0
        panel = make_panel()
        assert panel.value_text('FINISHED') == "—"
        assert panel.value_text('SPEED') == "—"

    def test_finished_dash_while_display_status_is_uploading(self, make_panel, item):
        item.status = 'completed'
        item.finished_time = 1700000000
        item.final_kibps = 2048.0
        panel = make_panel(refresh=False)
        panel.mw.progress_tracker.display_status.side_effect = lambda it: 'uploading'
        panel.refresh(item)
        assert panel.value_text('FINISHED') == "—"
        assert panel.value_text('SPEED') == "—"

    def test_video_size_reads_video(self, make_panel, item, monkeypatch):
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path', lambda it: "")
        panel = make_panel()
        assert panel.value_text('SIZE') == format_binary_size(5 * MIB, 1) + " · video"

    def test_one_image_is_singular(self, make_panel, item):
        item.total_images = 1
        panel = make_panel()
        assert panel.value_text('SIZE').endswith(" · 1 image")

    def test_archive_source_replaces_folder(self, make_panel, item):
        item.is_from_archive = True
        item.source_archive_path = "C:/archives/trip.zip"
        panel = make_panel()
        assert panel.value_text('FOLDER') == os.path.normpath("C:/archives/trip.zip")

    def test_folder_shows_native_separators(self, make_panel, item):
        item.path = "C:/Galleries/Summer Trip 2026"
        panel = make_panel(item_=item)
        assert panel.value_text('FOLDER') == os.path.normpath("C:/Galleries/Summer Trip 2026")
        if os.sep == '\\':
            assert panel.value_text('FOLDER') == "C:\\Galleries\\Summer Trip 2026"

    def test_archive_shows_native_separators(self, make_panel, item):
        item.is_from_archive = True
        item.source_archive_path = "D:/archives/trip.zip"
        panel = make_panel()
        assert panel.value_text('FOLDER') == os.path.normpath("D:/archives/trip.zip")

    def _folder_lines(self, make_panel, item, path):
        """Show the path; check every character is kept and every break is after a separator,
        or, in a segment too wide for a line, after a space or inside a word too wide for a line
        (widths from the widget's own font)."""
        from PyQt6.QtGui import QFontMetricsF
        item.path = path
        panel = make_panel(item_=item, show=True)
        folder = panel.value_widgets['FOLDER']
        lines = folder.wrapped_lines()
        assert "".join(lines) == path  # every character, spaces included
        metrics, width = QFontMetricsF(folder.font()), folder.viewport().width()
        assert all(metrics.horizontalAdvance(line) <= width for line in lines)
        pos = 0
        for line in lines[:-1]:
            pos += len(line)
            if path[pos - 1] in '\\/':
                continue
            start = max(path.rfind('\\', 0, pos), path.rfind('/', 0, pos)) + 1
            ends = [i for i in (path.find('\\', pos), path.find('/', pos)) if i >= 0]
            segment = path[start:(min(ends) + 1 if ends else len(path))]
            assert metrics.horizontalAdvance(segment) > width, f"broke inside {segment!r}"
            if path[pos - 1] != ' ':  # not after a space: only inside a word wider than a line
                word_start = path.rfind(' ', start, pos) + 1
                word_end = path.find(' ', pos)
                word = path[word_start:word_end if 0 <= word_end < start + len(segment) else start + len(segment)]
                assert metrics.horizontalAdvance(word) > width, f"broke inside the word {word!r}"
        return folder, lines

    def test_folder_wraps_after_separators(self, make_panel, item, themed):
        themed('dark')
        path = "C:\\Users\\Jimbo\\AppData\\Local\\Temp\\claude\\shots\\mockup-folder\\Summer Trip 2026"
        _folder, lines = self._folder_lines(make_panel, item, path)
        assert len(lines) > 1

    def test_folder_long_first_segment_does_not_strand_the_drive(self, make_panel, item, themed):
        themed('dark')
        path = "C:\\AVeryLongFirstFolderNameThatIsWiderThanTheWholeColumn\\b"
        _folder, lines = self._folder_lines(make_panel, item, path)
        assert lines[0] not in ("C:", "C:\\")
        assert lines[0].startswith("C:\\AVery")

    def test_folder_keeps_a_space_at_a_wrap_point(self, make_panel, item, themed):
        themed('dark')
        path = ("W:\\NUBILES.NET\\Nubiles2026\\- 2026.11\\Nubiles 2026-11-10 Lexy Heart (Lya Cutie)"
                " - Set 1 Tube Top (x60) (3600px) (24, HU)")
        _folder, lines = self._folder_lines(make_panel, item, path)
        # "- 2026.11\\" fits a line, so it is never split, and its leading space-hyphen survives
        assert any(line.startswith("- 2026.11\\") or "\\- 2026.11\\" in line for line in lines)

    def test_folder_copies_as_plain_path(self, make_panel, item, themed):
        themed('dark')
        path = "C:\\Users\\Jimbo\\AppData\\Local\\Temp\\claude\\shots\\mockup-folder\\Summer Trip 2026"
        folder, _lines = self._folder_lines(make_panel, item, path)
        folder.selectAll()
        assert folder.createMimeDataFromSelection().text() == path
        # a refresh keeps the selection (the text isn't set again)
        folder.set_value(path)
        assert folder.textCursor().hasSelection()

    def test_long_path_wraps_inside_270(self, make_panel, item, qtbot):
        item.path = "D:\\" + "\\".join(["Summer_Trip_2026_long_folder_name"] * 4) + "\\x" * 2
        assert len(item.path) >= 140
        panel = make_panel(item_=item, show=True)
        folder = panel.value_widgets['FOLDER']
        assert panel.value_text('FOLDER') == item.path  # in full
        assert panel.holder.width() == COVER_WIDTH  # the column did not grow
        assert panel.width() == COVER_WIDTH
        assert folder.geometry().right() < COVER_WIDTH
        line = folder.fontMetrics().lineSpacing()
        assert folder.height() >= 3 * line  # wrapped onto several lines

    def test_no_old_rows(self, make_panel):
        panel = make_panel()
        for gone in ('Tab', 'gallery name', 'uploaded', 'status text', 'gallery_id', 'type', 'online (imx)'):
            assert gone not in panel.row_labels()


# ------------------------------------------------------- cover and strip

class TestCover:
    def test_cover_box_and_caption(self, mockup_panel, make_panel, mockup_folder, qtbot):
        panel = mockup_panel(show=True)
        box, caption = panel.cover_box, panel.cover_caption
        assert (box.width(), box.height()) == (COVER_WIDTH, COVER_HEIGHT) == (270, 170)
        assert panel.caption_text() == shown_text(caption.text()) == "cover · IMG_0412.jpg"
        assert caption.parentWidget() is box
        assert caption.isHidden()  # it sits on the image, so it waits for it
        qtbot.waitUntil(box.has_image, timeout=5000)
        assert caption.isVisibleTo(box)
        assert caption.x() == 8
        assert box.height() - caption.geometry().bottom() - 1 == 8

        plain = mockup_item(mockup_folder)
        plain.cover_source_path = None
        other = make_panel(item_=plain, sources=mockup_sources(mockup_folder))
        assert other.caption_text() == "first image · IMG_0398.jpg"

    def test_cover_loads(self, mockup_panel, qtbot):
        panel = mockup_panel()
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)

    def test_missing_folder_shows_no_preview_box(self, make_panel, item, tmp_path):
        item.path = str(tmp_path / "gone")
        item.cover_source_path = str(tmp_path / "gone" / "a.jpg")
        panel = make_panel(item_=item, sources=[], folder_exists=False)
        assert panel.cover_box.text() == "No preview, the folder is missing"
        assert not panel.cover_box.has_image()
        assert panel.thumb_strip.isHidden()
        assert panel.cover_caption.isHidden()
        panel.holder.show()
        # no strip, no strip gap: the heading sits 12 px under the box
        assert panel.heading.y() - panel.cover_box.geometry().bottom() - 1 == 12

    def test_archive_source_shows_no_preview(self, make_panel, item, gallery_dir):
        item.is_from_archive = True
        item.source_archive_path = "C:/a.zip"
        panel = make_panel(sources=[str(_write_jpeg(gallery_dir / "a.jpg"))])
        assert panel.cover_box.text() == "No preview"
        assert panel.thumb_strip.isHidden()
        assert panel.cover_caption.isHidden()

    def test_no_images_shows_no_preview(self, make_panel):
        panel = make_panel(sources=[])
        assert panel.cover_box.text() == "No preview"
        assert panel.thumb_strip.isHidden()

    def test_video_uses_screenshot_sheet(self, make_panel, item, gallery_dir, monkeypatch, qtbot):
        sheet = _write_jpeg(gallery_dir / "sheet.jpg")
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path',
                            lambda it: str(sheet))
        panel = make_panel(sources=[], folder_exists=False)  # a video's path is a file, not a folder
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        assert panel.caption_text() == "screenshot sheet · sheet.jpg"

    def test_video_sheet_is_found_off_the_gui_thread(self, make_panel, item, gallery_dir, monkeypatch, qtbot):
        """resolve_sheet_path checks files: every check must run on the pool thread."""
        import threading
        sheet = _write_jpeg(gallery_dir / "sheet.jpg")
        item.media_type = 'video'
        item.screenshot_sheet_path = str(sheet)
        real_isfile = os.path.isfile

        def isfile(path):
            if threading.current_thread() is threading.main_thread():
                raise AssertionError(f"os.path.isfile({path!r}) on the GUI thread")
            return real_isfile(path)
        monkeypatch.setattr(os.path, 'isfile', isfile)
        panel = make_panel(refresh=False)
        panel.refresh(item)
        panel.set_thumbnail_sources([], folder_exists=False)
        panel.refresh(item)
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        assert panel.caption_text() == "screenshot sheet · sheet.jpg"

    def test_video_without_sheet_shows_no_preview(self, make_panel, item, monkeypatch, qtbot):
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path', lambda it: "")
        panel = make_panel(sources=[], folder_exists=False)
        qtbot.waitUntil(lambda: not panel._live_signals, timeout=5000)
        assert panel.cover_box.text() == "No preview"
        assert panel.cover_caption.isHidden()

    def test_long_cover_name_wraps_inside_the_cover(self, make_panel, item, gallery_dir, qtbot, themed):
        themed('dark')
        name = ("Nubiles_2026-11-10_Lexy_Heart_Lya_Cutie_Set_1_Tube_Top_x60_3600px_24_HU_"
                "cover_image_0001.jpg")
        name = name[:87 - len(name)] + ".jpg" if len(name) > 91 else name
        name = name.replace(".jpg", "") .ljust(87, "x") + ".jpg"
        assert len(name) == 91 and ' ' not in name
        cover = _write_jpeg(gallery_dir / name)
        item.cover_source_path = str(cover)
        panel = make_panel(sources=[str(cover)], show=True)
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        box, caption = panel.cover_box, panel.cover_caption
        assert caption.isVisibleTo(box)
        # every character is there, in order
        assert shown_text(caption.text()) == "cover · " + name
        # inside the cover, 8 px from its left and bottom, on more than one line
        assert caption.x() == 8
        assert caption.width() <= COVER_WIDTH - 16
        assert box.height() - caption.geometry().bottom() - 1 == 8
        assert caption.y() >= 0
        assert caption.height() > 2 * caption.fontMetrics().height()

    def test_caption_font_is_10_px(self, mockup_panel, themed):
        themed('light')
        panel = mockup_panel()
        panel.cover_caption.ensurePolished()
        assert panel.cover_caption.font().pointSizeF() == 7.5

    def test_unreadable_image_shows_placeholder(self, make_panel, gallery_dir, qtbot):
        bad = gallery_dir / "bad.jpg"
        bad.write_bytes(b"not an image")
        panel = make_panel(sources=[str(bad)])
        qtbot.waitUntil(lambda: not panel._live_signals, timeout=5000)
        assert panel.cover_box.text() == "No preview"
        assert panel.cover_caption.isHidden()

    def test_stale_result_is_dropped(self, make_panel, gallery_dir):
        a = _write_jpeg(gallery_dir / "a.jpg")
        b = _write_jpeg(gallery_dir / "b.jpg")
        panel = make_panel(sources=[str(a)])
        panel.set_thumbnail_sources([str(b)])
        assert panel._cover_source == str(b)
        stale = panel._gens['cover'] - 1
        panel._on_image_loaded((('cover', stale), 'cover', '', None))
        assert panel.cover_box.text() == ""  # a stale failure did not put the placeholder back


class TestStrip:
    def test_strip_has_four_thumbs_and_plus_n(self, mockup_panel, qtbot):
        panel = mockup_panel(show=True)
        tiles = panel.thumb_tiles()
        assert [t.file_name for t in tiles] == ['IMG_0398.jpg', 'IMG_0401.jpg', 'IMG_0415.jpg', 'IMG_0419.jpg']
        assert all(t.height() == TILE_HEIGHT == 36 for t in tiles)
        assert panel.plus_tile.isVisibleTo(panel)
        assert panel.plus_tile.text() == "+82"
        # 5 equal tiles across the 270 px column, 4 px apart
        five = tiles + [panel.plus_tile]
        assert sum(t.width() for t in five) + 4 * 4 == COVER_WIDTH
        assert max(t.width() for t in five) - min(t.width() for t in five) <= 1
        assert panel.thumb_strip.y() - panel.cover_box.geometry().bottom() - 1 == 5

        with qtbot.waitSignal(panel.show_files_requested, timeout=1000) as blocker:
            qtbot.mouseClick(tiles[1], Qt.MouseButton.LeftButton)
        assert blocker.args == ['IMG_0401.jpg']
        with qtbot.waitSignal(panel.show_files_requested, timeout=1000) as blocker:
            qtbot.mouseClick(panel.plus_tile, Qt.MouseButton.LeftButton)
        assert blocker.args == ['']

    def test_tiles_follow_the_first_image_without_a_cover(self, make_panel, mock_item, mockup_folder):
        mock_item.cover_source_path = None
        panel = make_panel(item_=mock_item, sources=mockup_sources(mockup_folder))
        assert [t.file_name for t in panel.thumb_tiles()] == [
            'IMG_0401.jpg', 'IMG_0412.jpg', 'IMG_0415.jpg', 'IMG_0419.jpg']
        assert panel.plus_tile.text() == "+82"

    def test_five_or_fewer_images_show_without_plus_n(self, make_panel, gallery_dir):
        paths = [str(gallery_dir / f"img_{i}.jpg") for i in range(6)]  # the cover and 5 more
        panel = make_panel(sources=paths)
        assert len(panel.thumb_tiles()) == 5
        assert panel.plus_tile.isHidden()

    def test_tiles_load(self, mockup_panel, qtbot):
        panel = mockup_panel()
        qtbot.waitUntil(lambda: all(t.has_image() for t in panel.thumb_tiles()), timeout=5000)

    def test_shutdown_leaves_no_tasks_running(self, make_panel, gallery_dir):
        paths = [str(_write_jpeg(gallery_dir / f"img_{i}.jpg")) for i in range(8)]
        panel = make_panel(sources=paths)
        panel.shutdown()
        assert panel._pool.activeThreadCount() == 0


# --------------------------------------------------------------- editing

class TestEditableLook:
    def test_editable_values_are_text_not_boxes(self, mockup_panel, mock_item):
        mock_item.status = 'ready'
        panel = mockup_panel(show=True)
        for key in ('TEMPLATE', 'IMAGE_HOST'):
            label = panel.value_widgets[key]
            assert isinstance(label, QLabel)
            assert label.property('propertiesRole') == 'editable'
        for key in ('CUSTOM1', 'CUSTOM2', 'EXT1'):
            label = panel.value_widgets[key].label
            assert isinstance(label, QLabel)
            assert label.property('propertiesRole') == 'editable'
        assert panel.findChildren(QComboBox) == []
        assert not any(e.isVisible() for e in panel.findChildren(QLineEdit))

    def test_empty_custom_shows_click_to_add(self, mockup_panel, themed, qtbot):
        themed('dark')
        panel = mockup_panel(show=True)
        label = panel.value_widgets['CUSTOM2'].label
        assert label.text() == "click to add"
        label.ensurePolished()
        QApplication.processEvents()
        assert label.font().italic()
        from src.gui.theme_manager import get_color_token
        assert label.palette().color(label.foregroundRole()).name() == \
            get_color_token('text.muted', is_dark=True).name()
        filled = panel.value_widgets['CUSTOM1'].label
        assert not filled.font().italic()

    def test_image_host_locked_is_plain_text_with_tooltip(self, mockup_panel):
        panel = mockup_panel()  # completed
        label = panel.value_widgets['IMAGE_HOST']
        assert label.property('propertiesRole') == 'plain'
        assert label.text() == "IMX.to"
        assert "▾" not in label.text()
        assert label.toolTip() == HOST_LOCKED_TOOLTIP

    @pytest.mark.parametrize("status, locked", [
        ("ready", False), ("queued", False), ("failed", False), ("uploading", True), ("completed", True)])
    def test_image_host_locked_where_the_change_is_refused(self, make_panel, item, status, locked):
        item.status = status
        item.image_host_id = 'imx'
        panel = make_panel()
        label = panel.value_widgets['IMAGE_HOST']
        assert (label.property('propertiesRole') == 'plain') is locked
        assert (label.toolTip() == HOST_LOCKED_TOOLTIP) is locked

    def test_locked_image_host_click_opens_nothing(self, mockup_panel, qtbot):
        panel = mockup_panel(show=True)
        with patch.object(QMenu, 'exec') as exec_:
            qtbot.mouseClick(panel.value_widgets['IMAGE_HOST'], Qt.MouseButton.LeftButton)
        exec_.assert_not_called()


class TestRenamed:
    def test_renamed_yes_pending_hidden(self, make_panel, item):
        item.image_host_id = 'imx'
        item.gallery_id = '7xk2Pq'
        panel = make_panel()
        label, value = panel._rows['RENAMED']
        panel.set_renamed(True)
        assert value.text() == "Yes"
        assert value.property('statusColor') == 'online'
        assert not label.isHidden()
        panel.set_renamed(False)
        assert value.text() == "Pending"
        assert value.property('statusColor') == 'secondary'
        assert 'Renamed' in panel.row_labels()

    @pytest.mark.parametrize("host, gallery_id, renamed", [
        ('turbo', '7xk2Pq', True), ('imx', '', True), ('imx', '7xk2Pq', None)])
    def test_renamed_row_hidden(self, make_panel, item, host, gallery_id, renamed):
        item.image_host_id = host
        item.gallery_id = gallery_id
        panel = make_panel()
        panel.set_renamed(renamed)
        assert 'Renamed' not in panel.row_labels()

    def test_renamed_survives_refresh(self, make_panel, item):
        item.image_host_id = 'imx'
        item.gallery_id = '7xk2Pq'
        panel = make_panel()
        panel.set_renamed(True)
        panel.refresh(item)
        assert panel.value_text('RENAMED') == "Yes"


class TestCustomFields:
    def _start_edit(self, panel, key, qtbot):
        stack = panel.value_widgets[key]
        qtbot.mouseClick(stack.label, Qt.MouseButton.LeftButton)
        assert stack.currentWidget() is stack.edit
        qtbot.waitUntil(lambda: bool(stack.edit.hasFocus()), timeout=2000)
        return stack

    def test_clicking_custom_edits_in_place_and_saves(self, mockup_panel, qtbot):
        panel = mockup_panel(show=True)
        set_field = panel.mw.gallery_table_controller.set_custom_field

        # Enter saves
        stack = self._start_edit(panel, 'CUSTOM1', qtbot)
        assert stack.edit.text() == "Beach, sunset"
        stack.edit.selectAll()
        qtbot.keyClicks(stack.edit, "Dunes")
        qtbot.keyClick(stack.edit, Qt.Key.Key_Return)
        set_field.assert_called_once_with(panel.gallery_path, 'custom1', 'Dunes')
        assert stack.currentWidget() is stack.label
        assert stack.label.text() == "Dunes"

        # Escape cancels
        set_field.reset_mock()
        stack = self._start_edit(panel, 'CUSTOM2', qtbot)
        qtbot.keyClicks(stack.edit, "nope")
        qtbot.keyClick(stack.edit, Qt.Key.Key_Escape)
        set_field.assert_not_called()
        assert stack.currentWidget() is stack.label
        assert stack.label.text() == "click to add"

        # Leaving the field saves
        stack = self._start_edit(panel, 'EXT1', qtbot)
        stack.edit.selectAll()
        qtbot.keyClicks(stack.edit, "checked")
        stack.edit.clearFocus()
        qtbot.waitUntil(lambda: set_field.called, timeout=2000)
        set_field.assert_called_once_with(panel.gallery_path, 'ext1', 'checked')
        assert stack.currentWidget() is stack.label

    def test_unchanged_custom_field_saves_nothing(self, make_panel, item, qtbot):
        item.ext2 = 'same'
        panel = make_panel(show=True)
        stack = self._start_edit(panel, 'EXT2', qtbot)
        qtbot.keyClick(stack.edit, Qt.Key.Key_Return)
        panel.mw.gallery_table_controller.set_custom_field.assert_not_called()

    def test_failed_save_restores_stored_value(self, make_panel, qtbot):
        panel = make_panel(show=True)
        panel.mw.gallery_table_controller.set_custom_field.return_value = False
        stack = self._start_edit(panel, 'CUSTOM3', qtbot)
        qtbot.keyClicks(stack.edit, "lost")
        qtbot.keyClick(stack.edit, Qt.Key.Key_Return)
        assert stack.label.text() == "click to add"

    def test_refresh_keeps_a_field_being_typed_in(self, make_panel, item, qtbot):
        panel = make_panel(show=True)
        stack = self._start_edit(panel, 'CUSTOM1', qtbot)
        qtbot.keyClicks(stack.edit, "typing")
        item.custom1 = 'stored'
        panel.refresh(item)
        assert stack.currentWidget() is stack.edit
        assert stack.edit.text() == 'typing'

    def test_more_unfolds_the_folded_fields(self, mockup_panel, qtbot):
        panel = mockup_panel(show=True)
        assert 'Custom 3' not in panel.row_labels()
        qtbot.mouseClick(panel.more_link, Qt.MouseButton.LeftButton)
        labels = panel.row_labels()
        for name in ('Custom 3', 'Custom 4', 'Ext 2', 'Ext 3', 'Ext 4'):
            assert name in labels
        assert labels[-1] == 'More'
        assert panel.more_link.text() == "Custom 3–4, Ext 2–4 ▴"

    def test_no_more_row_when_nothing_folded(self, make_panel):
        panel = make_panel()
        assert 'More' not in panel.row_labels()

    def test_hidden_column_with_a_value_stays(self, make_panel, item):
        item.custom3 = 'kept'
        panel = make_panel(hidden=(GalleryTableWidget.COL_CUSTOM3, GalleryTableWidget.COL_CUSTOM4))
        labels = panel.row_labels()
        assert 'Custom 3' in labels
        assert 'Custom 4' not in labels
        assert panel.more_link.text() == "Custom 4 ▾"


class TestMenus:
    def test_template_click_opens_menu_and_saves(self, mockup_panel, qtbot):
        panel = mockup_panel(show=True)
        with choose_from_menu('default'):
            qtbot.mouseClick(panel.value_widgets['TEMPLATE'], Qt.MouseButton.LeftButton)
        panel.mw.context_menu_helper.set_template_for_galleries.assert_called_once_with(
            [panel.gallery_path], 'default')

    def test_choosing_the_current_template_does_nothing(self, make_panel, item, qtbot):
        item.template_name = 'default'
        panel = make_panel(show=True)
        with choose_from_menu('default'):
            qtbot.mouseClick(panel.value_widgets['TEMPLATE'], Qt.MouseButton.LeftButton)
        panel.mw.context_menu_helper.set_template_for_galleries.assert_not_called()

    def test_refused_template_change_shows_the_stored_one(self, make_panel, item, qtbot):
        item.template_name = 'other'
        panel = make_panel(show=True)  # the helper is a mock: nothing is saved
        with choose_from_menu('default'):
            qtbot.mouseClick(panel.value_widgets['TEMPLATE'], Qt.MouseButton.LeftButton)
        assert panel.value_text('TEMPLATE') == "other ▾"

    def test_accepted_template_change_shows(self, make_panel, item, qtbot):
        item.template_name = 'other'
        panel = make_panel(show=True)
        panel.mw.context_menu_helper.set_template_for_galleries.side_effect = (
            lambda paths, name: setattr(item, 'template_name', name))
        with choose_from_menu('default'):
            qtbot.mouseClick(panel.value_widgets['TEMPLATE'], Qt.MouseButton.LeftButton)
        assert panel.value_text('TEMPLATE') == "default ▾"

    def test_image_host_click_opens_menu_and_saves(self, make_panel, item, qtbot):
        item.image_host_id = 'gone-host'  # not enabled: the menu still lists it
        panel = make_panel(show=True)
        with patch.object(GalleryPropertiesPanel, '_image_host_choices',
                          return_value=[('imx', 'IMX.to'), ('gone-host', 'gone-host')]):
            with choose_from_menu('imx'):
                qtbot.mouseClick(panel.value_widgets['IMAGE_HOST'], Qt.MouseButton.LeftButton)
        panel.mw.set_image_host_for_galleries.assert_called_once_with([panel.gallery_path], 'imx')
        assert panel.value_text('IMAGE_HOST') == "gone-host ▾"  # refused (a mock): the stored one shows

    def test_image_host_menu_lists_the_current_host(self, make_panel, item):
        item.image_host_id = 'gone-host'
        panel = make_panel()
        assert 'gone-host' in [host_id for host_id, _name in panel._image_host_choices()]
