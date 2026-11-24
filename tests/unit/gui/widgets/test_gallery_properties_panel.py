#!/usr/bin/env python3
"""
pytest-qt tests for GalleryPropertiesPanel (the Properties window's Overview left column).

Every panel is shut down at teardown, so no test leaves image-loading tasks running.
"""

import io
from unittest.mock import Mock, create_autospec

import pytest
from PyQt6.QtWidgets import QLineEdit

from src.gui.gallery_table_controller import GalleryTableController
from src.gui.progress_tracker import ProgressTracker
from src.gui.widgets.context_menu_helper import GalleryContextMenuHelper
from src.gui.widgets.gallery_properties_panel import (
    GalleryPropertiesPanel, _ValueText, THUMB_COUNT, COVER_SIZE,
)
from src.gui.widgets.gallery_table import GalleryTableWidget
from src.storage.queue_manager import GalleryQueueItem, QueueManager
from src.utils.format_utils import format_binary_size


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

    def _make(item_=None, hidden=(), sources=None, refresh=True):
        mw = FakeMainWindow(hidden_columns=hidden)
        panel = GalleryPropertiesPanel(mw, (item_ or item).path)
        qtbot.addWidget(panel)
        panel.mw = mw
        mw.queue_manager.get_item.return_value = item_ or item
        panels.append(panel)
        if refresh:
            panel.refresh(item_ or item)
        if sources is not None:
            panel.set_thumbnail_sources(sources)
        return panel

    yield _make
    for panel in panels:
        panel.shutdown()


def panel_text(panel):
    """Every value the panel shows, as one string."""
    parts = []
    for widget in panel.value_widgets.values():
        if isinstance(widget, _ValueText):
            parts.append(widget.value())
        elif isinstance(widget, QLineEdit):
            parts.append(widget.text())
        else:
            parts.append(widget.currentText())
    return "\n".join(parts)


class TestRows:
    def test_shows_hidden_column_values(self, make_panel, item):
        item.gallery_id = '7xk2Pq'
        item.custom1 = 'Beach, sunset'
        panel = make_panel(hidden=(GalleryTableWidget.COL_GALLERY_ID, GalleryTableWidget.COL_CUSTOM1))
        text = panel_text(panel)
        assert '7xk2Pq' in text
        assert 'Beach, sunset' in text
        assert not panel.value_widgets['CUSTOM1'].isHidden()

    def test_shows_folder_and_tab_rows(self, make_panel, item):
        panel = make_panel()
        assert panel.value_widgets['path'].value() == item.path
        assert panel.value_widgets['tab'].value() == "Holidays"

    def test_archive_source_replaces_folder(self, make_panel, item):
        item.is_from_archive = True
        item.source_archive_path = "C:/archives/trip.zip"
        panel = make_panel()
        assert panel.value_widgets['path'].value() == "C:/archives/trip.zip"

    def test_rows_labelled_with_column_headers_and_formatted_like_the_table(self, make_panel):
        panel = make_panel()
        assert panel.value_widgets['SIZE'].value() == format_binary_size(5 * 1024 * 1024, precision=2)
        assert panel.value_widgets['UPLOADED'].value() == "1/3"
        label, _widget = panel._row_widgets['GALLERY_ID']
        assert label.text() == 'gallery_id'
        for excluded in ('ORDER', 'PROGRESS', 'ACTION', 'HOSTS_STATUS', 'HOSTS_ACTION', 'FORUM_POST', 'COVER'):
            assert excluded not in panel.value_widgets

    def test_long_path_is_shown_in_full(self, make_panel, item):
        item.path = "C:/" + "very_long_folder_name_" * 12
        panel = make_panel(item_=item)
        assert panel.value_widgets['path'].value() == item.path


class TestStatusAndRenamed:
    def test_status_text_uses_the_tables_display_status(self, make_panel, item):
        item.status = 'completed'
        item.finished_time = 1700000000
        panel = make_panel(refresh=False)
        panel.mw.progress_tracker.display_status.side_effect = lambda it: 'hosts_incomplete'
        panel.refresh(item)
        assert panel.value_widgets['STATUS_TEXT'].value() == "File hosts incomplete"
        panel.mw.progress_tracker.display_status.assert_called_with(item)

    def test_finished_blank_while_display_status_is_uploading(self, make_panel, item):
        item.status = 'completed'
        item.finished_time = 1700000000
        panel = make_panel(refresh=False)
        panel.mw.progress_tracker.display_status.side_effect = lambda it: 'uploading'
        panel.refresh(item)
        assert panel.value_widgets['FINISHED'].value() == ""

    def test_status_falls_back_to_item_status_without_tracker(self, make_panel, item):
        item.status = 'failed'
        panel = make_panel(refresh=False)
        del panel.mw.progress_tracker
        panel.refresh(item)
        assert panel.value_widgets['STATUS_TEXT'].value() == "Failed"

    @pytest.mark.parametrize("renamed, shown", [(True, "Yes"), (False, "No"), (None, "—")])
    def test_set_renamed(self, make_panel, renamed, shown):
        panel = make_panel()
        panel.set_renamed(renamed)
        assert panel.value_widgets['RENAMED'].value() == shown
        label, _w = panel._row_widgets['RENAMED']
        assert label.text() == 'renamed'

    def test_renamed_is_unknown_until_set(self, make_panel):
        panel = make_panel()
        assert panel.value_widgets['RENAMED'].value() == "—"

    def test_renamed_survives_refresh(self, make_panel, item):
        panel = make_panel()
        panel.set_renamed(True)
        panel.refresh(item)
        assert panel.value_widgets['RENAMED'].value() == "Yes"


class TestMoreFields:
    def test_empty_fields_with_hidden_columns_collapse(self, make_panel, item):
        item.custom1 = "kept"
        hidden = (GalleryTableWidget.COL_CUSTOM1, GalleryTableWidget.COL_CUSTOM2, GalleryTableWidget.COL_EXT1)
        panel = make_panel(hidden=hidden)
        assert not panel.value_widgets['CUSTOM1'].isHidden()   # has a value
        assert panel.value_widgets['CUSTOM2'].isHidden()       # empty and hidden column
        assert panel.value_widgets['EXT1'].isHidden()
        assert not panel.value_widgets['CUSTOM3'].isHidden()   # empty but its column is shown
        assert not panel.more_button.isHidden()

    def test_more_fields_button_reveals_them(self, make_panel):
        panel = make_panel(hidden=(GalleryTableWidget.COL_CUSTOM2,))
        assert panel.value_widgets['CUSTOM2'].isHidden()
        panel.more_button.setChecked(True)
        assert not panel.value_widgets['CUSTOM2'].isHidden()

    def test_no_button_when_nothing_collapsed(self, make_panel):
        panel = make_panel()
        assert panel.more_button.isHidden()


class TestEditing:
    def test_custom_field_edit_saves_once(self, make_panel):
        panel = make_panel()
        edit = panel.value_widgets['CUSTOM1']
        edit.setText('new')
        edit.editingFinished.emit()
        edit.editingFinished.emit()  # focus loss after Return
        panel.mw.gallery_table_controller.set_custom_field.assert_called_once_with(
            panel.gallery_path, 'custom1', 'new')

    def test_unchanged_custom_field_saves_nothing(self, make_panel, item):
        item.ext2 = 'same'
        panel = make_panel()
        edit = panel.value_widgets['EXT2']
        edit.editingFinished.emit()
        panel.mw.gallery_table_controller.set_custom_field.assert_not_called()

    def test_failed_save_restores_stored_value(self, make_panel):
        panel = make_panel()
        panel.mw.gallery_table_controller.set_custom_field.return_value = False
        edit = panel.value_widgets['CUSTOM3']
        edit.setText('lost')
        edit.editingFinished.emit()
        assert edit.text() == ''

    def test_template_change_uses_helper(self, make_panel, item):
        item.template_name = 'other'
        panel = make_panel()
        combo = panel.value_widgets['TEMPLATE']
        index = combo.findData('default')
        assert index >= 0
        combo.activated.emit(index)
        panel.mw.context_menu_helper.set_template_for_galleries.assert_called_once_with(
            [panel.gallery_path], 'default')

    def test_selecting_the_current_template_does_nothing(self, make_panel, item):
        item.template_name = 'default'
        panel = make_panel()
        combo = panel.value_widgets['TEMPLATE']
        combo.activated.emit(combo.findData('default'))
        panel.mw.context_menu_helper.set_template_for_galleries.assert_not_called()

    def test_image_host_change_uses_main_window(self, make_panel, item):
        item.image_host_id = 'gone-host'  # not enabled: the combo still shows it
        panel = make_panel()
        combo = panel.value_widgets['IMAGE_HOST']
        assert combo.findData('gone-host') >= 0
        other = next(i for i in range(combo.count()) if combo.itemData(i) != 'gone-host')
        combo.activated.emit(other)
        panel.mw.set_image_host_for_galleries.assert_called_once_with(
            [panel.gallery_path], combo.itemData(other))

    def test_refresh_keeps_a_field_being_typed_in(self, make_panel, item, qtbot):
        panel = make_panel()
        panel.show()
        edit = panel.value_widgets['CUSTOM1']
        edit.setFocus()
        qtbot.waitUntil(lambda: bool(edit.hasFocus()), timeout=2000)
        edit.setText('typing')
        item.custom1 = 'stored'
        panel.refresh(item)
        assert edit.text() == 'typing'


class TestRefusedChanges:
    """A change the app refuses must not leave the combo showing the new pick."""

    def test_refused_image_host_change_reverts_the_combo(self, make_panel, item):
        item.image_host_id = 'gone-host'
        panel = make_panel()  # set_image_host_for_galleries is a mock: nothing is saved
        combo = panel.value_widgets['IMAGE_HOST']
        other = next(i for i in range(combo.count()) if combo.itemData(i) != 'gone-host')
        combo.setCurrentIndex(other)
        combo.activated.emit(other)
        assert combo.currentData() == 'gone-host'

    def test_refused_template_change_reverts_the_combo(self, make_panel, item):
        item.template_name = 'other'
        panel = make_panel()
        combo = panel.value_widgets['TEMPLATE']
        index = combo.findData('default')
        combo.setCurrentIndex(index)
        combo.activated.emit(index)
        assert combo.currentData() == 'other'

    def test_accepted_template_change_stays(self, make_panel, item):
        item.template_name = 'other'
        panel = make_panel()
        panel.mw.context_menu_helper.set_template_for_galleries.side_effect = (
            lambda paths, name: setattr(item, 'template_name', name))
        combo = panel.value_widgets['TEMPLATE']
        index = combo.findData('default')
        combo.setCurrentIndex(index)
        combo.activated.emit(index)
        assert combo.currentData() == 'default'

    @pytest.mark.parametrize("status, enabled", [
        ("ready", True), ("queued", True), ("failed", True),
        ("uploading", False), ("completed", False)])
    def test_image_host_combo_locked_where_the_change_is_refused(self, make_panel, item, status, enabled):
        item.status = status
        panel = make_panel()
        combo = panel.value_widgets['IMAGE_HOST']
        assert combo.isEnabled() is enabled
        assert (combo.toolTip() == "") is enabled
        if not enabled:
            assert "uploading" in combo.toolTip()


class TestCover:
    def test_no_cover_shows_first_image_label(self, make_panel, gallery_dir):
        img = _write_jpeg(gallery_dir / "a.jpg")
        panel = make_panel(sources=[str(img)])
        assert panel.cover_caption.text() == "First image"

    def test_cover_set_shows_cover_label(self, make_panel, item, gallery_dir, qtbot):
        cover = _write_jpeg(gallery_dir / "cover.jpg")
        other = _write_jpeg(gallery_dir / "other.jpg")
        item.cover_source_path = f"{cover};{other}"
        panel = make_panel(sources=[str(other)])
        assert panel.cover_caption.text() == "Cover"
        assert panel._cover_source == str(cover)
        qtbot.waitUntil(lambda: panel.cover_label.pixmap() is not None
                        and not panel.cover_label.pixmap().isNull(), timeout=5000)

    def test_first_image_loads_into_cover_and_thumbnail(self, make_panel, gallery_dir, qtbot):
        img = _write_jpeg(gallery_dir / "a.jpg")
        panel = make_panel(sources=[str(img)])
        qtbot.waitUntil(lambda: panel.cover_label.pixmap() is not None
                        and not panel.cover_label.pixmap().isNull(), timeout=5000)
        thumb = panel._thumb_labels[0]
        qtbot.waitUntil(lambda: thumb.pixmap() is not None and not thumb.pixmap().isNull(), timeout=5000)
        assert max(panel.cover_label.pixmap().width(), panel.cover_label.pixmap().height()) <= COVER_SIZE

    def test_missing_folder_placeholder_no_raise(self, make_panel, item, tmp_path):
        item.path = str(tmp_path / "gone")
        panel = make_panel(item_=item, sources=[])
        assert panel.cover_label.text() == "No preview"
        assert panel.cover_caption.text() == "First image"
        assert panel.thumb_strip.isHidden()

    def test_archive_source_shows_placeholder(self, make_panel, item, gallery_dir):
        item.is_from_archive = True
        item.source_archive_path = "C:/a.zip"
        panel = make_panel(sources=[str(_write_jpeg(gallery_dir / "a.jpg"))])
        assert panel.cover_label.text() == "No preview"
        assert panel.thumb_strip.isHidden()

    def test_video_uses_screenshot_sheet(self, make_panel, item, gallery_dir, monkeypatch):
        sheet = _write_jpeg(gallery_dir / "sheet.jpg")
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path',
                            lambda it: str(sheet))
        panel = make_panel()
        assert panel._cover_source == str(sheet)
        assert panel.cover_caption.text() == "Screenshot sheet"

    def test_video_without_sheet_keeps_first_image_caption(self, make_panel, item, monkeypatch):
        item.media_type = 'video'
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path', lambda it: "")
        panel = make_panel()
        assert panel.cover_label.text() == "No preview"
        assert panel.cover_caption.text() == "First image"

    def test_video_with_cover_set_says_cover(self, make_panel, item, gallery_dir, monkeypatch):
        cover = _write_jpeg(gallery_dir / "cover.jpg")
        item.media_type = 'video'
        item.cover_source_path = str(cover)
        monkeypatch.setattr('src.gui.widgets.gallery_properties_panel.resolve_sheet_path', lambda it: "x")
        panel = make_panel()
        assert panel.cover_caption.text() == "Cover"

    def test_unreadable_image_shows_placeholder(self, make_panel, gallery_dir, qtbot):
        bad = gallery_dir / "bad.jpg"
        bad.write_bytes(b"not an image")
        panel = make_panel(sources=[str(bad)])
        qtbot.waitUntil(lambda: not panel._live_signals, timeout=5000)
        assert panel.cover_label.text() == "No preview"

    def test_stale_result_is_dropped(self, make_panel, gallery_dir):
        a = _write_jpeg(gallery_dir / "a.jpg")
        b = _write_jpeg(gallery_dir / "b.jpg")
        panel = make_panel(sources=[str(a)])
        panel.set_thumbnail_sources([str(b)])
        assert panel._cover_source == str(b)
        stale = panel._gens['cover'] - 1
        panel._on_image_loaded((('cover', stale), 'cover', None))
        assert panel.cover_label.text() == ""  # a stale failure did not put the placeholder back


class TestThumbnails:
    def test_plus_n_tile_emits_show_files(self, make_panel, gallery_dir, qtbot):
        paths = [str(gallery_dir / f"img_{i:02d}.jpg") for i in range(87)]
        panel = make_panel(sources=paths)
        assert len(panel._thumb_labels) == THUMB_COUNT == 5
        assert panel.plus_tile.text() == "+82"
        with qtbot.waitSignal(panel.show_files_requested, timeout=1000):
            panel.plus_tile.click()

    def test_no_tile_when_all_images_fit(self, make_panel, gallery_dir):
        paths = [str(gallery_dir / f"img_{i}.jpg") for i in range(THUMB_COUNT)]
        panel = make_panel(sources=paths)
        assert panel.plus_tile is None
        assert len(panel._thumb_labels) == THUMB_COUNT

    def test_shutdown_leaves_no_tasks_running(self, make_panel, gallery_dir):
        paths = [str(_write_jpeg(gallery_dir / f"img_{i}.jpg")) for i in range(8)]
        panel = make_panel(sources=paths)
        panel.shutdown()
        assert panel._pool.activeThreadCount() == 0
