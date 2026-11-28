#!/usr/bin/env python3
"""
pytest-qt tests for GalleryPropertiesPanel (the Properties window's Overview left column, headed
Details): the whole-image cover, the thumbnail strip and one fact per field.

Every panel is shut down at teardown, so no test leaves image-loading tasks running.
"""

import io
import os
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec, patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QLabel, QLineEdit, QMenu, QPushButton, QVBoxLayout, QWidget,
)

from src.gui.gallery_table_controller import GalleryTableController
from src.gui.progress_tracker import ProgressTracker
from src.gui.table_row_manager import format_timestamp_for_display, format_transfer_text
from src.gui.widgets.context_menu_helper import GalleryContextMenuHelper
from src.gui.widgets import gallery_properties_panel as panel_module
from src.gui.widgets.gallery_properties_panel import (
    COVER_MAX_HEIGHT, COVER_WIDTH, GalleryPropertiesPanel, HOST_LOCKED_TOOLTIP, TILE_HEIGHT,
)
from src.gui.widgets.gallery_table import GalleryTableWidget
from src.gui.widgets.gallery_widgets import FIT, ImageBox, PathText, ValueText
from src.storage.queue_manager import GalleryQueueItem, QueueManager
from src.utils.format_utils import format_binary_size
from tests.visual.gallery_window_mockup_data import make_mockup_folder, mockup_item

MIB = 1024 * 1024
LABELS = ["Folder:", "Tab:", "Added:", "Finished:", "Images:", "Size:", "Transfer:", "Template:",
          "Image host:", "Gallery ID:", "Renamed:", "Cover:", "Custom1:", "Custom2:", "Custom3:",
          "Custom4:", "Ext1:", "Ext2:", "Ext3:", "Ext4:"]
CUSTOM_KEYS = ('CUSTOM1', 'CUSTOM2', 'CUSTOM3', 'CUSTOM4', 'EXT1', 'EXT2', 'EXT3', 'EXT4')


def _jpeg_bytes(size, orientation=None):
    from PIL import Image
    buf = io.BytesIO()
    image = Image.new('RGB', size, color='red')
    if orientation is None:
        image.save(buf, format='JPEG')
    else:
        exif = Image.Exif()
        exif[0x0112] = orientation
        image.save(buf, format='JPEG', exif=exif)
    return buf.getvalue()


def _write_jpeg(path, size=(64, 48), orientation=None):
    path.write_bytes(_jpeg_bytes(size, orientation))
    return path


class FakeMainWindow:
    """Only the attributes the panel uses; the collaborators are spec'd mocks."""

    def __init__(self):
        self.gallery_table = Mock(spec=GalleryTableWidget)
        # The panel no longer reads the table's columns: any call is a failure
        self.gallery_table.isColumnHidden.side_effect = AssertionError("the panel read a table column")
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

    def _make(item_=None, sources=None, refresh=True, show=False, folder_exists=True):
        it = item_ or item
        mw = FakeMainWindow()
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
        panel = make_panel(item_=mock_item, sources=mockup_sources(mockup_folder), **kw)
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


def fill_custom(item_):
    for key in CUSTOM_KEYS:
        setattr(item_, key.lower(), f"{key.lower()} value")


# ----------------------------------------------------------------- rows

class TestRows:
    def test_field_labels_in_order(self, mockup_panel, mock_item):
        fill_custom(mock_item)
        panel = mockup_panel()
        assert panel.row_labels() == LABELS
        assert list(panel.value_widgets) == [
            'FOLDER', 'TAB', 'ADDED', 'FINISHED', 'IMAGES', 'SIZE', 'TRANSFER', 'TEMPLATE', 'IMAGE_HOST',
            'GALLERY_ID', 'RENAMED', 'COVER', *CUSTOM_KEYS]

    def test_values_use_app_formats(self, mockup_panel, mock_item):
        mock_item.status = 'ready'  # the image host can still change
        mock_item.total_size = 143_583_232
        mock_item.total_images = mock_item.uploaded_images = 74
        panel = mockup_panel()
        added = format_timestamp_for_display(mock_item.added_time)
        assert panel.value_text('ADDED') == added[0] == "2026-11-20 13:55"
        assert panel.value_widgets['ADDED'].toolTip() == added[1]
        finished = format_timestamp_for_display(mock_item.finished_time)
        assert panel.value_text('FINISHED') == finished[0]
        assert panel.value_widgets['FINISHED'].toolTip() == finished[1]
        assert panel.value_text('SIZE') == format_binary_size(143_583_232, precision=2)
        assert panel.value_text('IMAGES') == "74/74"
        assert panel.value_text('TRANSFER') == format_transfer_text(mock_item) != ""
        assert panel.value_text('TAB') == "Main"
        assert panel.value_text('GALLERY_ID') == "7xk2Pq"
        assert panel.value_text('FOLDER') == os.path.normpath(mock_item.path)
        assert panel.value_text('TEMPLATE') == "Default ▾"
        assert panel.value_text('IMAGE_HOST') == "IMX.to ▾"
        assert panel.value_text('COVER') == "IMG_0412.jpg"
        assert panel.value_text('CUSTOM1') == "Beach, sunset"
        assert panel.value_text('EXT1') == "tagged-ok"

    def test_empty_values_are_dashes(self, make_panel, item):
        item.gallery_id = ""
        item.added_time = None
        panel = make_panel()
        for key in ('ADDED', 'FINISHED', 'TRANSFER', 'GALLERY_ID', 'COVER', 'RENAMED'):
            assert panel.value_text(key) == "—", key
        assert panel.value_text('IMAGES') == "1/3"
        assert panel.value_text('TAB') == "Holidays"

    def test_finished_dash_while_display_status_is_uploading(self, make_panel, item):
        item.status = 'completed'
        item.finished_time = 1700000000
        item.final_kibps = 2048.0
        panel = make_panel(refresh=False)
        panel.mw.progress_tracker.display_status.side_effect = lambda it: 'uploading'
        panel.refresh(item)
        assert panel.value_text('FINISHED') == "—"
        assert panel.value_text('TRANSFER') == format_transfer_text(item)  # the table's rule: not gated on finishing

    def test_video_hides_images_row(self, make_panel, item, monkeypatch):
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path', lambda it: "")
        panel = make_panel()
        assert "Images:" not in panel.row_labels()
        assert panel.value_text('SIZE') == format_binary_size(5 * MIB, precision=2)
        panel.refresh(GalleryQueueItem(path=item.path, total_images=3))  # an image gallery shows it again
        assert "Images:" in panel.row_labels()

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

    def test_folder_is_a_path_in_the_theme_font(self, make_panel):
        panel = make_panel()
        folder = panel.value_widgets['FOLDER']
        assert isinstance(folder, PathText)
        assert folder.font().family() == QApplication.font().family()
        assert not folder.font().fixedPitch() or QApplication.font().fixedPitch()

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

    def test_heading_is_details(self, make_panel):
        panel = make_panel()
        assert panel.heading.text() == "Details"
        assert panel.heading.font().bold()

    def test_no_old_rows(self, make_panel):
        panel = make_panel()
        for gone in ('Avg speed', 'Properties', 'More', 'Custom 1', 'Folder', 'Speed'):
            assert gone not in panel.row_labels()
        assert not hasattr(panel, 'more_link')
        assert not hasattr(panel, 'cover_caption')

    def test_values_are_plain_text_with_no_private_role(self, make_panel):
        panel = make_panel()
        for widget in panel.findChildren(QWidget):
            assert widget.property('propertiesRole') is None
        assert all(w.property('plainLook') == 'true' for w in panel.findChildren(ValueText))


class TestRenamed:
    def test_renamed_dash_when_not_applicable(self, make_panel, item):
        item.image_host_id = 'turbo'
        item.gallery_id = '7xk2Pq'
        panel = make_panel()
        panel.set_renamed(True)
        assert panel.value_text('RENAMED') == "—"
        assert 'Renamed:' in panel.row_labels()  # the row stays (finding 44)

    @pytest.mark.parametrize("host, gallery_id, renamed", [
        ('turbo', '7xk2Pq', True), ('imx', '', True), ('imx', '7xk2Pq', None)])
    def test_not_applicable_or_unknown_is_a_dash(self, make_panel, item, host, gallery_id, renamed):
        item.image_host_id = host
        item.gallery_id = gallery_id
        panel = make_panel()
        panel.set_renamed(renamed)
        assert panel.value_text('RENAMED') == "—"

    def test_yes_and_no_for_imx_with_a_gallery_id(self, make_panel, item):
        item.image_host_id = 'imx'
        item.gallery_id = '7xk2Pq'
        panel = make_panel()
        value = panel.value_widgets['RENAMED']
        panel.set_renamed(True)
        assert panel.value_text('RENAMED') == "Yes"
        assert value.property('online-status') == 'online'
        panel.set_renamed(False)
        assert panel.value_text('RENAMED') == "No"
        assert value.property('online-status') == 'partial'
        panel.set_renamed(None)
        assert value.property('online-status') in (None, '')

    @pytest.mark.parametrize("theme", ["dark", "light"])
    def test_renamed_takes_the_status_colours(self, make_panel, item, themed, qtbot, theme):
        """With a real theme on, Yes is painted in the online colour and No in the partial colour
        (the labels.qss online-status rules never load, so the property alone colours nothing); a
        dash keeps the theme's own colour."""
        from src.gui.theme_manager import get_color_token, get_online_status_colors
        item.image_host_id = 'imx'
        item.gallery_id = '7xk2Pq'
        themed(theme)
        colours = get_online_status_colors(theme == 'dark')
        panel = make_panel(item_=item, show=True)
        value = panel.value_widgets['RENAMED']

        def colour():
            QApplication.processEvents()
            value.ensurePolished()
            return value.palette().color(value.foregroundRole()).name()

        with patch.object(panel_module.theme_manager, 'is_dark_mode', return_value=theme == 'dark'):
            panel.set_renamed(True)
            assert value.text() == "Yes" and value.property('online-status') == 'online'
            assert colour() == colours['online'].name()
            panel.set_renamed(False)
            assert value.text() == "No" and value.property('online-status') == 'partial'
            assert colour() == colours['partial'].name()
            panel.set_renamed(True)
            panel.refresh(item)  # a refresh paints it again
            assert colour() == colours['online'].name()
            panel.set_renamed(None)
        assert value.text() == "—" and value.property('online-status') is None
        assert value.styleSheet() == ""
        assert colour() == get_color_token('text.primary', is_dark=theme == 'dark').name()

    def test_renamed_colours_follow_a_theme_switch_at_the_next_refresh(self, make_panel, item):
        from src.gui.theme_manager import get_online_status_colors
        item.image_host_id = 'imx'
        item.gallery_id = '7xk2Pq'
        panel = make_panel(item_=item)
        panel.set_renamed(True)
        for dark in (True, False):
            with patch.object(panel_module.theme_manager, 'is_dark_mode', return_value=dark):
                panel.refresh(item)
            assert get_online_status_colors(dark)['online'].name() in panel.value_widgets['RENAMED'].styleSheet()

    def test_renamed_survives_refresh(self, make_panel, item):
        item.image_host_id = 'imx'
        item.gallery_id = '7xk2Pq'
        panel = make_panel()
        panel.set_renamed(True)
        panel.refresh(item)
        assert panel.value_text('RENAMED') == "Yes"


# ------------------------------------------------------- cover and strip

class TestCover:
    def _cover_panel(self, make_panel, item, gallery_dir, size, orientation=None, show=True):
        cover = _write_jpeg(gallery_dir / "cover.jpg", size, orientation)
        item.cover_source_path = str(cover)
        return make_panel(sources=[str(cover)], show=show)

    @pytest.mark.parametrize("size, height", [((300, 400), 360), ((400, 300), 202), ((400, 99), 67)])
    def test_cover_box_follows_image_shape(self, make_panel, item, gallery_dir, qtbot, size, height):
        assert COVER_MAX_HEIGHT == 360
        panel = self._cover_panel(make_panel, item, gallery_dir, size)
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        assert isinstance(panel.cover_box, ImageBox)
        assert not panel.cover_box.isHidden()
        assert (panel.cover_box.width(), panel.cover_box.height()) == (270, height)

    def test_cover_shape_uses_exif_rotation(self, make_panel, item, gallery_dir, qtbot):
        """A 400 x 300 photo turned by its EXIF orientation is a portrait: the box follows what shows."""
        panel = self._cover_panel(make_panel, item, gallery_dir, (400, 300), orientation=6)
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        assert (panel.cover_box.width(), panel.cover_box.height()) == (270, 360)

    def test_cover_read_at_full_box_size(self, make_panel, item, gallery_dir, qtbot):
        reads = []
        real = panel_module.read_scaled_image

        def spy(path, side, mode=FIT):
            reads.append((os.path.basename(path), side, mode))
            return real(path, side, mode)

        names = [f"img_{i}.jpg" for i in range(4)]
        paths = [str(_write_jpeg(gallery_dir / name)) for name in names]
        item.cover_source_path = paths[0]
        with patch.object(panel_module, 'read_scaled_image', spy):
            panel = make_panel(sources=paths)
            qtbot.waitUntil(lambda: panel.cover_box.has_image() and all(t.has_image() for t in panel.thumb_tiles()),
                            timeout=5000)
        cover_reads = [r for r in reads if r[0] == names[0]]
        assert len(cover_reads) == 1 and cover_reads[0][1] >= COVER_MAX_HEIGHT and cover_reads[0][2] == FIT
        tile_reads = [r for r in reads if r[0] != names[0]]
        assert len(tile_reads) == 3 and all(r[2] == FIT for r in tile_reads)

    def test_cover_field_names_file(self, make_panel, item, gallery_dir):
        panel = make_panel()
        assert panel.value_text('COVER') == "—"
        item.cover_source_path = str(gallery_dir / "beach" / "IMG_0412.jpg") + ";" + str(gallery_dir / "x.jpg")
        panel.refresh(item)
        assert panel.value_text('COVER') == "IMG_0412.jpg"
        assert not hasattr(panel, 'cover_caption')

    def test_no_cover_set_shows_the_first_image(self, make_panel, item, gallery_dir, qtbot):
        first = _write_jpeg(gallery_dir / "a.jpg", (200, 100))
        panel = make_panel(sources=[str(first)])
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        assert panel.value_text('COVER') == "—"
        assert panel.cover_box.height() == 135

    def test_cover_loads(self, mockup_panel, qtbot):
        panel = mockup_panel()
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)

    def test_no_cover_and_no_images_means_no_box(self, make_panel):
        panel = make_panel(sources=[])
        assert panel.cover_box.isHidden()
        assert panel.thumb_strip.isHidden()

    def test_missing_folder_no_box(self, make_panel, item, tmp_path):
        item.path = str(tmp_path / "gone")
        item.cover_source_path = str(tmp_path / "gone" / "a.jpg")
        panel = make_panel(item_=item, sources=[], folder_exists=False, show=True)
        assert panel.cover_box.isHidden()
        assert not panel.cover_box.has_image()
        assert panel.thumb_strip.isHidden()
        texts = [w.text() for w in panel.findChildren(QLabel)] + [w.toPlainText() for w in panel.findChildren(ValueText)]
        assert not any("folder is missing" in t.lower() for t in texts)
        # nothing above it: the heading starts the column
        assert panel.heading.y() == 0

    def test_archive_source_shows_no_box(self, make_panel, item, gallery_dir):
        item.is_from_archive = True
        item.source_archive_path = "C:/a.zip"
        panel = make_panel(sources=[str(_write_jpeg(gallery_dir / "a.jpg"))])
        assert panel.cover_box.isHidden()
        assert panel.thumb_strip.isHidden()

    def test_video_uses_screenshot_sheet(self, make_panel, item, gallery_dir, monkeypatch, qtbot):
        sheet = _write_jpeg(gallery_dir / "sheet.jpg")
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path',
                            lambda it: str(sheet))
        panel = make_panel(sources=[], folder_exists=False)  # a video's path is a file, not a folder
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
        assert not panel.cover_box.isHidden()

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

    def test_video_without_sheet_has_no_box(self, make_panel, item, monkeypatch, qtbot):
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path', lambda it: "")
        panel = make_panel(sources=[], folder_exists=False)
        qtbot.waitUntil(lambda: not panel._live_signals, timeout=5000)
        assert panel.cover_box.isHidden()

    def test_unreadable_image_has_no_box(self, make_panel, gallery_dir, qtbot):
        bad = gallery_dir / "bad.jpg"
        bad.write_bytes(b"not an image")
        panel = make_panel(sources=[str(bad)])
        qtbot.waitUntil(lambda: not panel._live_signals, timeout=5000)
        assert panel.cover_box.isHidden()

    def test_stale_result_is_dropped(self, make_panel, gallery_dir):
        a = _write_jpeg(gallery_dir / "a.jpg")
        b = _write_jpeg(gallery_dir / "b.jpg")
        panel = make_panel(sources=[str(a)])
        panel.set_thumbnail_sources([str(b)])
        assert panel._cover_source == str(b)
        stale = panel._gens['cover'] - 1
        panel._on_image_loaded((('cover', stale), 'cover', '', None))
        assert not panel.cover_box.has_image()
        assert panel.cover_box.isHidden()


class TestStrip:
    def test_strip_has_four_thumbs_and_plus_n(self, mockup_panel, qtbot):
        panel = mockup_panel(show=True)
        qtbot.waitUntil(panel.cover_box.has_image, timeout=5000)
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

    def test_plus_tile_is_button(self, make_panel, gallery_dir):
        paths = [str(gallery_dir / f"img_{i}.jpg") for i in range(8)]  # the cover and 7 more: 4 shown, +3
        panel = make_panel(sources=paths)
        assert isinstance(panel.plus_tile, QPushButton)
        assert panel.plus_tile.text() == "+3"
        assert panel.plus_tile.toolTip() == "Show All Files"
        assert not panel.plus_tile.isHidden()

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

class TestEmptyFields:
    def _unfilled(self, item):
        item.custom1 = "Beach"
        return item

    def test_empty_fields_fold_always(self, make_panel, item):
        panel = make_panel(item_=self._unfilled(item))
        labels = panel.row_labels()
        assert [x for x in labels if x.startswith(("Custom", "Ext"))] == ["Custom1:"]
        button = panel.show_empty_button
        assert isinstance(button, QPushButton)
        assert button.text() == "Show Empty Fields ▾"
        assert not button.isHidden()

        button.click()
        shown = [x for x in panel.row_labels() if x.startswith(("Custom", "Ext"))]
        assert shown == ["Custom1:", "Custom2:", "Custom3:", "Custom4:", "Ext1:", "Ext2:", "Ext3:", "Ext4:"]
        assert button.text() == "Hide Empty Fields ▴"

        button.click()
        assert [x for x in panel.row_labels() if x.startswith(("Custom", "Ext"))] == ["Custom1:"]
        assert button.text() == "Show Empty Fields ▾"
        panel.mw.gallery_table.isColumnHidden.assert_not_called()  # the table's columns don't matter

    def test_unfolded_state_survives_a_refresh(self, make_panel, item):
        panel = make_panel(item_=self._unfilled(item))
        panel.show_empty_button.click()
        panel.refresh(item)
        assert len([x for x in panel.row_labels() if x.startswith(("Custom", "Ext"))]) == 8

    def test_no_button_when_every_field_is_filled(self, make_panel, item):
        fill_custom(item)
        panel = make_panel(item_=item)
        assert panel.show_empty_button.isHidden()
        assert len([x for x in panel.row_labels() if x.startswith(("Custom", "Ext"))]) == 8

    def test_a_filled_field_shows_whatever_the_table_hides(self, make_panel, item):
        item.ext3 = 'kept'
        panel = make_panel(item_=item)
        assert "Ext3:" in panel.row_labels()
        assert "Ext4:" not in panel.row_labels()


class TestCustomFields:
    def test_custom_field_is_line_edit(self, make_panel, item):
        item.custom1 = "Beach"
        panel = make_panel(item_=item)
        edit = panel.value_widgets['CUSTOM1']
        assert type(edit) is QLineEdit
        assert edit.text() == "Beach"
        edit.setText("Dunes")
        edit.editingFinished.emit()
        panel.mw.gallery_table_controller.set_custom_field.assert_called_once_with(
            panel.gallery_path, 'custom1', 'Dunes')

    def test_unchanged_custom_field_saves_nothing(self, make_panel, item):
        item.ext2 = 'same'
        panel = make_panel(item_=item)
        panel.value_widgets['EXT2'].editingFinished.emit()
        panel.mw.gallery_table_controller.set_custom_field.assert_not_called()

    def test_panel_edit_status_lines(self, make_panel, item, qtbot):
        item.status = 'ready'
        item.template_name = 'Default'
        item.image_host_id = 'turbo'
        panel = make_panel(item_=item)
        messages = []
        panel.status_message.connect(messages.append)
        set_field = panel.mw.gallery_table_controller.set_custom_field

        panel.value_widgets['CUSTOM1'].setText("Dunes")
        panel.value_widgets['CUSTOM1'].editingFinished.emit()
        set_field.return_value = False
        panel.value_widgets['CUSTOM2'].setText("lost")
        panel.value_widgets['CUSTOM2'].editingFinished.emit()
        assert messages == ["Custom1 saved", "Couldn't save Custom2"]
        assert panel.value_widgets['CUSTOM2'].text() == ""  # the stored value shows again

        messages.clear()
        panel.mw.context_menu_helper.set_template_for_galleries.side_effect = (
            lambda paths, name: setattr(item, 'template_name', name))
        with patch.object(GalleryPropertiesPanel, '_template_choices', return_value=[('Nubiles', 'Nubiles')]):
            with choose_from_menu('Nubiles'):
                panel.value_widgets['TEMPLATE'].click()
        assert messages == ["Template set to Nubiles"]

        messages.clear()
        panel.mw.set_image_host_for_galleries.side_effect = (
            lambda paths, host_id: setattr(item, 'image_host_id', host_id))
        with patch.object(GalleryPropertiesPanel, '_image_host_choices', return_value=[('imx', 'IMX.to')]):
            with choose_from_menu('imx'):
                panel.value_widgets['IMAGE_HOST'].click()
        assert messages == ["Image host set to IMX.to"]

    def test_refused_changes_say_so(self, make_panel, item):
        item.status = 'ready'
        item.template_name = 'Default'
        item.image_host_id = 'turbo'
        panel = make_panel(item_=item)  # the helper and the main window are mocks: nothing is saved
        messages = []
        panel.status_message.connect(messages.append)
        with patch.object(GalleryPropertiesPanel, '_template_choices', return_value=[('Nubiles', 'Nubiles')]):
            with choose_from_menu('Nubiles'):
                panel.value_widgets['TEMPLATE'].click()
        with patch.object(GalleryPropertiesPanel, '_image_host_choices', return_value=[('imx', 'IMX.to')]):
            with choose_from_menu('imx'):
                panel.value_widgets['IMAGE_HOST'].click()
        assert messages == ["Couldn't change the template", "Couldn't change the image host"]
        assert panel.value_text('TEMPLATE') == "Default ▾"

    def test_failed_save_restores_stored_value(self, make_panel, item):
        panel = make_panel(item_=item)
        panel.mw.gallery_table_controller.set_custom_field.return_value = False
        edit = panel.value_widgets['CUSTOM3']
        edit.setText("lost")
        edit.editingFinished.emit()
        assert edit.text() == ""

    def test_refresh_skips_focused_edit(self, make_panel, item, qtbot):
        item.custom1 = "Beach"
        panel = make_panel(item_=item, show=True)
        edit = panel.value_widgets['CUSTOM1']
        edit.setFocus()
        qtbot.waitUntil(edit.hasFocus, timeout=2000)
        edit.selectAll()
        qtbot.keyClicks(edit, "typing")
        item.custom1 = 'stored'
        panel.refresh(item)
        assert edit.text() == 'typing'
        edit.clearFocus()
        panel.refresh(item)
        assert edit.text() == 'stored'


class TestDropDowns:
    def test_template_is_menu_button(self, make_panel, item):
        item.template_name = "Nubiles"
        panel = make_panel(item_=item)
        button = panel.value_widgets['TEMPLATE']
        assert isinstance(button, QPushButton)
        assert button.text() == "Nubiles ▾"
        assert panel.findChildren(QComboBox) == []

    def test_image_host_is_menu_button_until_locked(self, make_panel, item):
        item.status = 'ready'
        item.image_host_id = 'imx'
        panel = make_panel(item_=item)
        button = panel.value_widgets['IMAGE_HOST']
        assert isinstance(button, QPushButton)
        assert button.text() == "IMX.to ▾"
        assert button.toolTip() == ""

    def test_locked_image_host_is_plain_label(self, mockup_panel):
        panel = mockup_panel()  # completed
        label = panel.value_widgets['IMAGE_HOST']
        assert isinstance(label, QLabel) and not isinstance(label, QPushButton)
        assert label.text() == "IMX.to"
        assert label.toolTip() == HOST_LOCKED_TOOLTIP
        assert panel.value_text('IMAGE_HOST') == "IMX.to"

    @pytest.mark.parametrize("status, locked", [
        ("ready", False), ("queued", False), ("failed", False), ("uploading", True), ("completed", True)])
    def test_image_host_locked_where_the_change_is_refused(self, make_panel, item, status, locked):
        item.status = status
        item.image_host_id = 'imx'
        panel = make_panel()
        widget = panel.value_widgets['IMAGE_HOST']
        assert isinstance(widget, QLabel) is locked
        assert (widget.toolTip() == HOST_LOCKED_TOOLTIP) is locked

    def test_locking_and_unlocking_swaps_the_widget(self, make_panel, item):
        item.status = 'ready'
        panel = make_panel(item_=item)
        assert isinstance(panel.value_widgets['IMAGE_HOST'], QPushButton)
        item.status = 'completed'
        panel.refresh(item)
        assert not isinstance(panel.value_widgets['IMAGE_HOST'], QPushButton)
        assert len([w for w in panel.findChildren(QPushButton) if w.text().startswith(("IMX", "—"))
                    and not w.isHidden()]) == 0
        item.status = 'ready'
        panel.refresh(item)
        assert isinstance(panel.value_widgets['IMAGE_HOST'], QPushButton)

    def test_template_menu_saves(self, mockup_panel, qtbot):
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

    def test_image_host_menu_saves(self, make_panel, item, qtbot):
        item.status = 'ready'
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
