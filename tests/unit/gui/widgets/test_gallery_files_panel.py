#!/usr/bin/env python3
"""
pytest-qt tests for GalleryFilesPanel (the Properties window's Files tab).

Every test works in tmp directories, and QFile.moveToTrash is patched for the
whole module: no test may send a real file to the real Recycle Bin.
"""

import io
import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtWidgets import (
    QApplication, QMessageBox, QFileDialog, QProgressDialog, QWidget,
)
from PyQt6.QtCore import Qt, QMimeData, QRectF, QUrl, QFile
from PyQt6.QtGui import QDragEnterEvent, QDropEvent
from PyQt6.QtTest import QTest

# Add src to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent.parent))

import src.gui.widgets.gallery_files_panel as panel_module
from src.gui.widgets.gallery_files_panel import (
    GalleryFilesPanel, FileScanner, SWATCH_ROLE,
)
from src.gui.gallery_details.snapshot import SourceListing, list_source
from src.storage.queue_manager import QueueManager, GalleryQueueItem
from src.utils.format_utils import format_binary_size

COL_NAME, COL_DIMS, COL_SIZE, COL_STATUS, COL_UPLOADED, COL_HOST = range(6)


def _write_jpeg(path: Path, size=(1, 1)) -> Path:
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, color='red').save(buf, format='JPEG')
    path.write_bytes(buf.getvalue())
    return path


# Test Fixtures

@pytest.fixture(autouse=True)
def trash(tmp_path_factory):
    """Patch QFile.moveToTrash for every test: nothing reaches the real Recycle Bin.

    The fake moves the file into a tmp "trash" folder and answers like PyQt6,
    (True, path_in_trash). Tests change its behaviour through side_effect;
    ``trash.move(path)`` is the default fake, for side effects that record and then move.
    """
    fake_bin = tmp_path_factory.mktemp("fake_recycle_bin")

    def move(path):
        dest = fake_bin / f"{len(os.listdir(fake_bin))}_{os.path.basename(path)}"
        os.replace(path, dest)
        return True, str(dest)

    with patch.object(QFile, 'moveToTrash', side_effect=move) as mock_trash:
        mock_trash.move = move
        yield mock_trash


@pytest.fixture(autouse=True)
def msgbox():
    """Patch every QMessageBox entry point so no test can block on a modal box."""
    with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as q, \
            patch.object(QMessageBox, 'warning') as w, \
            patch.object(QMessageBox, 'information') as i, \
            patch.object(QMessageBox, 'critical') as c:
        yield SimpleNamespace(question=q, warning=w, information=i, critical=c)


@pytest.fixture
def temp_gallery_dir(tmp_path):
    """Create temporary gallery directory with test images"""
    gallery_dir = tmp_path / "test_gallery"
    gallery_dir.mkdir()
    for i in range(5):
        _write_jpeg(gallery_dir / f"image_{i}.jpg")
    yield gallery_dir


@pytest.fixture
def source_dir(tmp_path):
    """A folder outside the gallery to add files from"""
    d = tmp_path / "elsewhere"
    d.mkdir()
    return d


@pytest.fixture
def gallery_item(temp_gallery_dir):
    return GalleryQueueItem(path=str(temp_gallery_dir), status="ready", total_images=5)


@pytest.fixture
def mock_queue_manager(gallery_item):
    """QueueManager mock with the real class as spec"""
    manager = Mock(spec=QueueManager)
    manager.get_item.return_value = gallery_item
    return manager


@pytest.fixture
def make_panel(qtbot, mock_queue_manager, temp_gallery_dir):
    """Build panels; every one is shut down at teardown so no scanner outlives the test."""
    panels = []

    def _make(path=None, queue_manager=None, load=True, wait=True):
        panel = GalleryFilesPanel(str(path or temp_gallery_dir), queue_manager or mock_queue_manager)
        qtbot.addWidget(panel)
        panels.append(panel)
        if load:
            list_panel(panel)
            if wait:
                wait_scanned(qtbot, panel)
        return panel

    yield _make
    for panel in panels:
        panel.shutdown()
        assert not panel.is_scanning()


def list_panel(panel):
    """List the panel as the window does: from what the snapshot read off the GUI thread."""
    panel.load(list_source(panel.gallery_path, getattr(panel.gallery_item, 'media_type', 'image')))


def wait_scanned(qtbot, panel):
    qtbot.waitUntil(lambda: not panel.is_scanning(), timeout=5000)


def row(panel, filename):
    for i in range(panel.file_list.topLevelItemCount()):
        item = panel.file_list.topLevelItem(i)
        if item.data(0, Qt.ItemDataRole.UserRole) == filename:
            return item
    return None


def select(panel, *filenames):
    panel.file_list.clearSelection()
    for name in filenames:
        row(panel, name).setSelected(True)


def add_with_dialog(panel, paths):
    with patch.object(QFileDialog, 'getOpenFileNames', return_value=([str(p) for p in paths], "")):
        panel.add_files()


# Test Classes

class TestGalleryFilesPanelInit:
    """Test panel construction"""

    def test_panel_creates(self, make_panel):
        panel = make_panel(load=False)
        assert isinstance(panel, QWidget)

    def test_panel_properties_initialized(self, make_panel, temp_gallery_dir, mock_queue_manager):
        panel = make_panel(load=False)
        assert panel.gallery_path == str(temp_gallery_dir)
        assert panel.queue_manager is mock_queue_manager
        assert panel.has_pending_changes() is False
        assert isinstance(panel.original_files, set)
        assert isinstance(panel.removed_files, set)
        assert isinstance(panel.added_files, dict)
        assert isinstance(panel.file_status, dict)

    # Window title, size and modality moved to the Properties window (interim: gallery_table's dialog).

    def test_ui_components_created(self, make_panel):
        panel = make_panel(load=False)
        for name in ('file_list', 'add_btn', 'remove_btn', 'select_all_btn',
                     'select_invalid_btn', 'select_offline_btn',
                     'preview_box', 'cover_btn', 'preview_sheet_btn'):
            assert hasattr(panel, name)

    def test_constructor_does_no_scan_and_no_dialog(self, qtbot, make_panel, msgbox):
        with patch.object(panel_module, 'FileScanner', side_effect=FileScanner) as scanner_cls:
            panel = make_panel(load=False)
            scanner_cls.assert_not_called()
            assert panel.findChildren(QProgressDialog) == []
            assert not any(isinstance(w, (QProgressDialog, QMessageBox)) and w.isVisible()
                           for w in QApplication.topLevelWidgets())
            msgbox.warning.assert_not_called()
            msgbox.information.assert_not_called()
            msgbox.question.assert_not_called()

            list_panel(panel)
            scanner_cls.assert_called_once()
            wait_scanned(qtbot, panel)
        assert panel.findChildren(QProgressDialog) == []

    def test_host_column_widens_for_a_long_host_name(self, make_panel):
        """"On TurboImageHost" shows in full: the column grows past its usual width to the header's text
        (bold, as the theme draws it) and its slack, and shrinks back after."""
        from PyQt6.QtGui import QFont, QFontMetricsF
        panel = make_panel(load=False)
        header = panel.file_list.header()
        font = QFont(header.font())
        font.setBold(True)
        usual = panel_module.COLUMN_WIDTHS[COL_HOST]

        def needed(name):
            return math.ceil(QFontMetricsF(font).horizontalAdvance(f"On {name}")) + panel_module.HOST_COLUMN_SLACK

        panel.set_image_host_name("TurboImageHost")
        assert header.sectionSize(COL_HOST) == max(usual, needed("TurboImageHost"))
        assert header.sectionSize(COL_HOST) > usual
        panel.set_image_host_name("X")
        assert header.sectionSize(COL_HOST) == usual


class TestFileScanner:
    """Test FileScanner thread"""

    def test_scanner_creates(self, temp_gallery_dir):
        files = {"image_0.jpg": str(temp_gallery_dir / "image_0.jpg")}
        scanner = FileScanner(files)
        assert scanner.files == files
        assert scanner._stop is False

    def test_scanner_validates_existing_file(self, qtbot, temp_gallery_dir):
        scanner = FileScanner({"image_0.jpg": str(temp_gallery_dir / "image_0.jpg")})
        scanned, infos = [], []
        scanner.file_scanned.connect(lambda name, valid, error: scanned.append((name, valid, error)))
        scanner.file_info.connect(lambda name, size, w, h: infos.append((name, size, w, h)))

        with qtbot.waitSignal(scanner.finished, timeout=5000):
            scanner.start()
        scanner.wait()

        assert scanned == [("image_0.jpg", True, "")]
        size = (temp_gallery_dir / "image_0.jpg").stat().st_size
        assert infos == [("image_0.jpg", size, 1, 1)]

    def test_scanner_reads_each_file_at_its_mapped_path(self, qtbot, source_dir):
        src = _write_jpeg(source_dir / "far_away.jpg", size=(3, 2))
        scanner = FileScanner({"far_away.jpg": str(src)})
        scanned, infos = [], []
        scanner.file_scanned.connect(lambda name, valid, error: scanned.append((name, valid)))
        scanner.file_info.connect(lambda name, size, w, h: infos.append((w, h)))
        with qtbot.waitSignal(scanner.finished, timeout=5000):
            scanner.start()
        scanner.wait()
        assert scanned == [("far_away.jpg", True)]
        assert infos == [(3, 2)]

    def test_scanner_detects_missing_file(self, qtbot, temp_gallery_dir):
        scanner = FileScanner({"nonexistent.jpg": str(temp_gallery_dir / "nonexistent.jpg")})
        scanned, infos = [], []
        scanner.file_scanned.connect(lambda name, valid, error: scanned.append((name, valid, error)))
        scanner.file_info.connect(lambda name, size, w, h: infos.append((name, size, w, h)))
        with qtbot.waitSignal(scanner.finished, timeout=5000):
            scanner.start()
        scanner.wait()
        assert len(scanned) == 1
        assert infos == [("nonexistent.jpg", -1, 0, 0)]
        assert scanned[0][0] == "nonexistent.jpg"
        assert scanned[0][1] is False
        assert "not found" in scanned[0][2].lower()

    def test_scanner_detects_non_image_extension(self, qtbot, temp_gallery_dir):
        non_image = temp_gallery_dir / "test.txt"
        non_image.write_text("Not an image")
        scanner = FileScanner({"test.txt": str(non_image)})
        scanned = []
        scanner.file_scanned.connect(lambda name, valid, error: scanned.append((name, valid, error)))
        with qtbot.waitSignal(scanner.finished, timeout=5000):
            scanner.start()
        scanner.wait()
        assert len(scanned) == 1
        assert scanned[0][1] is False
        assert "not an image" in scanned[0][2].lower()

    def test_scanner_can_stop(self, temp_gallery_dir):
        scanner = FileScanner({f"image_{i}.jpg": str(temp_gallery_dir / f"image_{i}.jpg") for i in range(5)})
        scanner.stop()
        assert scanner._stop is True

    def test_scanner_progress_signals(self, qtbot, temp_gallery_dir):
        scanner = FileScanner({n: str(temp_gallery_dir / n) for n in ("image_0.jpg", "image_1.jpg")})
        progress_updates = []
        scanner.progress.connect(lambda curr, total: progress_updates.append((curr, total)))
        with qtbot.waitSignal(scanner.finished, timeout=5000):
            scanner.start()
        scanner.wait()
        assert len(progress_updates) == 2
        assert progress_updates[-1] == (2, 2)


class TestLoad:
    """Listing and scanning the folder"""

    def test_load_lists_and_scans_every_image(self, make_panel):
        panel = make_panel()
        assert panel.file_list.topLevelItemCount() == 5
        assert set(panel.file_status) == {f"image_{i}.jpg" for i in range(5)}
        assert all(valid for valid, _ in panel.file_status.values())

    def test_scan_progress_is_inline(self, make_panel):
        panel = make_panel(load=False)
        list_panel(panel)
        # The progress bar belongs to the panel, not to a separate dialog
        assert panel.scan_progress.parent() is not None
        assert panel.findChildren(QProgressDialog) == []

    def test_missing_folder_shows_inline_message_no_raise(self, make_panel, tmp_path, msgbox):
        missing = tmp_path / "does_not_exist"
        panel = make_panel(path=missing)
        assert panel.notice_label.text() == f"Folder missing: {missing}"
        assert panel.file_list.topLevelItemCount() == 0
        msgbox.warning.assert_not_called()
        msgbox.critical.assert_not_called()
        msgbox.information.assert_not_called()


    def test_a_folder_that_cant_be_listed_says_why(self, make_panel, temp_gallery_dir):
        panel = make_panel(load=False)
        panel.load(SourceListing(str(temp_gallery_dir), exists=True, error="Access is denied"))
        assert panel.notice_label.text() == \
            f"Couldn't read this gallery's folder: {temp_gallery_dir} (Access is denied)"
        assert panel.file_list.topLevelItemCount() == 0
        assert not panel.add_btn.isEnabled()

    def test_load_reads_nothing_from_disk(self, make_panel, temp_gallery_dir):
        """The listing was read on the snapshot's pool thread; the panel only shows it."""
        panel = make_panel(load=False)
        listing = list_source(str(temp_gallery_dir))
        with patch.object(panel_module.os, 'listdir', side_effect=AssertionError("listdir")), \
                patch.object(panel_module.os.path, 'isfile', side_effect=AssertionError("isfile")), \
                patch.object(panel_module.os.path, 'exists', side_effect=AssertionError("exists")), \
                patch.object(panel_module, 'FileScanner') as scanner:  # its thread reads the files
            panel.load(listing)
        assert panel.file_list.topLevelItemCount() == 5
        scanner.assert_called_once()
        panel.scanner = None  # the stand-in never ran


class TestFollowFolder:
    """The window's later reads of the gallery's path, while the tab is open"""

    def test_gone_then_back(self, make_panel, temp_gallery_dir):
        panel = make_panel()
        path = str(temp_gallery_dir)
        panel.follow_folder(SourceListing(path, exists=False))
        assert panel.folder_missing() and not panel.add_btn.isEnabled()
        panel.follow_folder(list_source(path))
        assert not panel.folder_missing() and panel.add_btn.isEnabled()
        assert panel.file_list.topLevelItemCount() == 5

    def test_a_read_of_another_path_is_ignored(self, make_panel, tmp_path):
        """Relocated while changes were pending: the panel keeps its own path until they go."""
        panel = make_panel()
        panel.follow_folder(SourceListing(str(tmp_path / "elsewhere"), exists=False))
        assert not panel.folder_missing()

    def test_the_same_path_written_differently_is_followed(self, make_panel, temp_gallery_dir):
        panel = make_panel()
        panel.follow_folder(SourceListing(str(temp_gallery_dir).upper().replace("\\", "/") + "/", exists=False))
        assert panel.folder_missing()

    def test_nothing_happens_before_the_first_listing(self, make_panel, temp_gallery_dir):
        panel = make_panel(load=False)
        panel.follow_folder(SourceListing(str(temp_gallery_dir), exists=False))
        assert not panel.folder_missing() and not panel.is_listed()


RECORDED = [
    ('b_002.jpg', {'image_url': 'https://imx.to/i/bbb', 'thumb_url': 'https://imx.to/u/t/bbb.jpg',
                   'size_bytes': 2 * 1024 * 1024, 'width': 2400, 'height': 3600}),
    ('a_001.jpg', {'image_url': 'https://imx.to/i/aaa', 'thumb_url': 'https://imx.to/u/t/aaa.jpg',
                   'size_bytes': 1536 * 1024, 'width': 3600, 'height': 2400}),
]


class TestMissingFolderListsRecordedImages:
    """A moved or deleted folder still lists the images recorded when it was uploaded,
    as the old Manage Files did."""

    @pytest.fixture
    def missing(self, tmp_path, gallery_item):
        path = tmp_path / "moved_away"
        gallery_item.path = str(path)
        gallery_item.status = "completed"
        return path

    def names(self, panel):
        return [panel.file_list.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                for i in range(panel.file_list.topLevelItemCount())]

    def test_links_set_before_load_are_listed(self, make_panel, missing):
        panel = make_panel(path=missing, load=False)
        panel.set_image_links(RECORDED)
        list_panel(panel)
        assert self.names(panel) == ['a_001.jpg', 'b_002.jpg']
        a = row(panel, 'a_001.jpg')
        assert a.text(COL_DIMS) == "3600 × 2400"
        assert a.text(COL_SIZE) == format_binary_size(1536 * 1024, precision=2)
        assert a.text(COL_STATUS) == "Uploaded"
        assert panel.folder_missing() is True
        assert panel.notice_label.text() == f"Folder missing: {missing}"

    def test_links_arriving_after_load_are_listed(self, make_panel, missing):
        panel = make_panel(path=missing)
        assert self.names(panel) == []
        panel.set_image_links(RECORDED)
        assert self.names(panel) == ['a_001.jpg', 'b_002.jpg']

    def test_online_state_and_links_show_for_recorded_rows(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        panel.set_online_states({'a_001.jpg': 'offline', 'b_002.jpg': 'online'})
        assert row(panel, 'a_001.jpg').text(COL_HOST) == "Offline"
        select(panel, 'a_001.jpg')
        assert 'https://imx.to/i/aaa' in panel.details_plain_text()
        assert panel.copy_link_btn.isEnabled()

    def test_recorded_rows_are_read_only(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        select(panel, 'a_001.jpg')
        for btn in (panel.add_btn, panel.remove_btn, panel.cover_btn,
                    panel.open_btn, panel.show_folder_btn):
            assert not btn.isEnabled(), btn.text()

    def test_a_later_snapshot_replaces_the_list(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        panel.set_image_links(RECORDED[:1])
        assert self.names(panel) == ['b_002.jpg']
        assert panel.notice_label.text() == f"Folder missing: {missing}"

    def test_missing_folder_actions_say_why(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        select(panel, 'a_001.jpg')
        for btn in (panel.add_btn, panel.remove_btn, panel.cover_btn,
                    panel.open_btn, panel.show_folder_btn):
            assert not btn.isEnabled(), btn.text()
            assert btn.toolTip() == f"Folder missing: {missing}", btn.text()
        assert panel.copy_link_btn.isEnabled()

    def test_missing_folder_tooltip_beats_lock(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        select(panel, 'a_001.jpg')
        panel.set_editable(False, "locked")
        assert panel.add_btn.toolTip() == f"Folder missing: {missing}"
        assert panel.remove_btn.toolTip() == f"Folder missing: {missing}"

    def test_missing_folder_no_records_is_empty_no_crash(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links([])
        assert panel.folder_missing() is True
        assert self.names(panel) == []
        assert panel.notice_label.text() == f"Folder missing: {missing}"
        panel.select_all()
        panel.on_selection_changed()
        assert not panel.copy_link_btn.isEnabled()

    def test_rows_are_in_explorer_order(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links([(n, {'image_url': 'u'}) for n in ('img10.jpg', 'img2.jpg', 'img1.jpg')])
        assert self.names(panel) == ['img1.jpg', 'img2.jpg', 'img10.jpg']

    def test_unrecorded_dimensions_and_size_are_blank(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links([('z.jpg', {'image_url': 'u', 'size_bytes': 0, 'width': 0, 'height': 0})])
        r = row(panel, 'z.jpg')
        assert r.text(COL_DIMS) == ""
        assert r.text(COL_SIZE) == ""

    def test_present_folder_is_not_missing(self, make_panel):
        panel = make_panel()
        assert panel.folder_missing() is False
        assert not panel.notice_label.isVisibleTo(panel)

    def test_present_folder_lists_disk_files_only(self, make_panel, temp_gallery_dir):
        panel = make_panel()
        panel.set_image_links(RECORDED)
        assert 'a_001.jpg' not in self.names(panel)
        assert panel.file_list.topLevelItemCount() == 5


class TestFileOperations:
    """Add and remove wait for Apply"""

    def test_add_files_dialog_cancelled(self, make_panel):
        panel = make_panel()
        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([], "")):
            panel.add_files()
        assert panel.file_list.topLevelItemCount() == 5
        assert panel.has_pending_changes() is False

    def test_add_files_single_file_is_pending(self, make_panel, temp_gallery_dir, source_dir):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "new_image.jpg")
        add_with_dialog(panel, [new_file])

        assert panel.has_pending_changes() is True
        assert panel.added_files == {"new_image.jpg": str(new_file)}
        assert row(panel, "new_image.jpg").text(COL_NAME) == "new_image.jpg (new)"
        # Nothing is copied before Apply
        assert not (temp_gallery_dir / "new_image.jpg").exists()

    def test_add_files_replace_existing(self, make_panel, source_dir, msgbox):
        panel = make_panel()
        replacement = _write_jpeg(source_dir / "image_0.jpg", size=(4, 4))
        add_with_dialog(panel, [replacement])
        msgbox.question.assert_called_once()
        assert panel.added_files == {"image_0.jpg": str(replacement)}
        assert panel.has_pending_changes() is True

    def test_add_files_skip_existing(self, make_panel, source_dir, msgbox):
        panel = make_panel()
        existing = _write_jpeg(source_dir / "image_0.jpg")
        msgbox.question.return_value = QMessageBox.StandardButton.No
        add_with_dialog(panel, [existing])
        assert panel.has_pending_changes() is False
        assert panel.added_files == {}

    def test_remove_selected_no_selection(self, make_panel):
        panel = make_panel()
        panel.remove_selected()
        assert panel.has_pending_changes() is False

    def test_remove_selected_cancelled(self, make_panel, temp_gallery_dir, msgbox):
        panel = make_panel()
        select(panel, "image_0.jpg")
        msgbox.question.return_value = QMessageBox.StandardButton.No
        panel.remove_selected()
        assert panel.has_pending_changes() is False
        assert (temp_gallery_dir / "image_0.jpg").exists()

    def test_remove_is_pending_until_apply(self, make_panel, temp_gallery_dir, trash):
        panel = make_panel()
        select(panel, "image_0.jpg")
        panel.remove_selected()

        target = temp_gallery_dir / "image_0.jpg"
        assert target.exists()
        assert "image_0.jpg" in panel.removed_files
        assert row(panel, "image_0.jpg").font(COL_NAME).strikeOut()
        trash.assert_not_called()

        panel.apply_changes()

        trash.assert_called_once_with(str(target))
        assert not target.exists()
        assert row(panel, "image_0.jpg") is None
        assert panel.has_pending_changes() is False

    def test_trash_success_but_file_still_there_is_a_failure(self, make_panel, temp_gallery_dir, trash,
                                                             msgbox, mock_queue_manager):
        """Qt can answer (True, '') when the shell cancelled the delete (a drive without a Recycle Bin)."""
        panel = make_panel()
        trash.side_effect = lambda path: (True, '')
        select(panel, "image_0.jpg")
        panel.remove_selected()
        panel.apply_changes()

        assert (temp_gallery_dir / "image_0.jpg").exists()
        assert row(panel, "image_0.jpg") is not None
        assert "image_0.jpg" in panel.original_files
        text = msgbox.warning.call_args[0][2]
        assert "image_0.jpg" in text and "nothing was deleted" in text
        mock_queue_manager.rescan_gallery_additive.assert_not_called()

    def test_replace_when_trash_leaves_original_is_skipped(self, make_panel, temp_gallery_dir, source_dir,
                                                           trash, msgbox):
        panel = make_panel()
        original_bytes = (temp_gallery_dir / "image_0.jpg").read_bytes()
        replacement = _write_jpeg(source_dir / "image_0.jpg", size=(4, 4))
        add_with_dialog(panel, [replacement])
        trash.side_effect = lambda path: (True, '')

        panel.apply_changes()

        assert (temp_gallery_dir / "image_0.jpg").read_bytes() == original_bytes
        text = msgbox.warning.call_args[0][2]
        assert "image_0.jpg" in text and "nothing was deleted" in text
        assert "is in the Recycle Bin" not in text
        assert row(panel, "image_0.jpg").text(COL_NAME) == "image_0.jpg"

    def test_apply_with_folder_gone_keeps_changes(self, make_panel, temp_gallery_dir, tmp_path, trash,
                                                  mock_queue_manager, msgbox):
        panel = make_panel()
        select(panel, "image_0.jpg")
        panel.remove_selected()
        panel._preview_pool.waitForDone(5000)  # the preview's reader holds the file open: a move then fails on Windows
        os.replace(temp_gallery_dir, tmp_path / "moved_away")

        panel.apply_changes()

        trash.assert_not_called()
        mock_queue_manager.rescan_gallery_additive.assert_not_called()
        assert panel.has_pending_changes() is True
        assert "image_0.jpg" in panel.removed_files
        # The folder went after it was listed: the tab says so the way a missing folder does, read-only
        assert panel.folder_missing() is True
        assert panel.notice_label.isVisibleTo(panel)
        assert panel.notice_label.text() == f"Folder missing: {temp_gallery_dir}"
        assert not panel.add_btn.isEnabled()
        assert panel.add_btn.toolTip() == f"Folder missing: {temp_gallery_dir}"
        msgbox.warning.assert_not_called()

    def test_trash_failure_warns_and_keeps_row(self, make_panel, trash, msgbox):
        panel = make_panel()
        trash.side_effect = lambda path: (False, None)
        select(panel, "image_0.jpg")
        panel.remove_selected()
        panel.apply_changes()

        msgbox.warning.assert_called_once()
        assert "image_0.jpg" in msgbox.warning.call_args[0][2]
        assert row(panel, "image_0.jpg") is not None
        assert "image_0.jpg" in panel.original_files

    def test_remove_added_file_drops_it(self, make_panel, source_dir, temp_gallery_dir):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "new_file.jpg")
        add_with_dialog(panel, [new_file])
        select(panel, "new_file.jpg")
        panel.remove_selected()

        assert "new_file.jpg" not in panel.added_files
        assert "new_file.jpg" not in panel.removed_files
        assert row(panel, "new_file.jpg") is None
        assert new_file.exists()
        assert panel.has_pending_changes() is False

    def test_replace_trashes_original_first(self, make_panel, temp_gallery_dir, source_dir, trash):
        panel = make_panel()
        replacement = _write_jpeg(source_dir / "image_0.jpg", size=(4, 4))
        add_with_dialog(panel, [replacement])

        order = []
        trash.side_effect = lambda path: order.append(('trash', path)) or trash.move(path)

        def fake_copy(gallery_path, sources):
            order.append(('copy', list(sources)))
            return [os.path.basename(s) for s in sources], []

        with patch.object(panel_module, 'copy_files_into_gallery', side_effect=fake_copy):
            panel.apply_changes()

        assert order == [
            ('trash', str(temp_gallery_dir / "image_0.jpg")),
            ('copy', [str(replacement)]),
        ]

    def test_replace_skipped_when_trash_fails(self, make_panel, source_dir, trash, msgbox):
        panel = make_panel()
        replacement = _write_jpeg(source_dir / "image_0.jpg", size=(4, 4))
        add_with_dialog(panel, [replacement])
        trash.side_effect = lambda path: (False, None)

        with patch.object(panel_module, 'copy_files_into_gallery', return_value=([], [])) as copy:
            panel.apply_changes()

        assert all(str(replacement) not in c.args[1] for c in copy.call_args_list)
        assert row(panel, "image_0.jpg").text(COL_NAME) == "image_0.jpg"
        msgbox.warning.assert_called_once()
        assert "image_0.jpg" in msgbox.warning.call_args[0][2]

    def test_discard_restores_removed_and_drops_added(self, make_panel, temp_gallery_dir, source_dir):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "added.jpg")
        add_with_dialog(panel, [new_file])
        select(panel, "image_1.jpg")
        panel.remove_selected()

        panel.discard_changes()

        assert not (temp_gallery_dir / "added.jpg").exists()
        assert row(panel, "added.jpg") is None
        assert row(panel, "image_1.jpg") is not None
        assert not row(panel, "image_1.jpg").font(COL_NAME).strikeOut()
        assert panel.has_pending_changes() is False

    def test_pending_added_file_scanned_at_source(self, qtbot, make_panel, source_dir):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "fresh.jpg", size=(7, 5))
        add_with_dialog(panel, [new_file])
        wait_scanned(qtbot, panel)

        item = row(panel, "fresh.jpg")
        assert item.text(COL_SIZE) == format_binary_size(new_file.stat().st_size)
        assert item.text(COL_DIMS) == "7 × 5"
        assert item.text(COL_UPLOADED) != "Invalid"
        assert panel.file_status["fresh.jpg"] == (True, "")

    def test_adding_two_files_keeps_running_scan(self, qtbot, make_panel, source_dir):
        import threading
        import PIL.Image
        a = _write_jpeg(source_dir / "a_new.jpg")
        b = _write_jpeg(source_dir / "b_new.jpg")
        gate = threading.Event()
        real_open = PIL.Image.open

        def held_open(*args, **kwargs):
            gate.wait(5)  # hold the first scan until both files are queued
            return real_open(*args, **kwargs)

        try:
            with patch.object(PIL.Image, 'open', side_effect=held_open), \
                    patch.object(FileScanner, 'stop') as stop, \
                    patch.object(FileScanner, 'terminate') as terminate:
                panel = make_panel(wait=False)
                first_scanner = panel.scanner
                assert first_scanner is not None and first_scanner.isRunning()

                add_with_dialog(panel, [a, b])

                assert panel.scanner is first_scanner and first_scanner.isRunning()
                assert set(panel._scan_backlog) == {"a_new.jpg", "b_new.jpg"}
                gate.set()
                wait_scanned(qtbot, panel)
                stop.assert_not_called()
                terminate.assert_not_called()
        finally:
            gate.set()
        expected = {f"image_{i}.jpg" for i in range(5)} | {"a_new.jpg", "b_new.jpg"}
        assert set(panel.file_status) == expected

    @pytest.mark.parametrize("halt", ["shutdown", "apply"])
    def test_halting_a_busy_scan_never_terminates_it(self, qtbot, make_panel, halt, trash):
        """A scanner stuck in a read is asked to stop and left to finish, its signals ignored."""
        import threading
        import PIL.Image
        gate = threading.Event()
        reading = threading.Event()
        real_open = PIL.Image.open

        def held_open(*args, **kwargs):
            reading.set()
            gate.wait(10)
            return real_open(*args, **kwargs)

        try:
            with patch.object(PIL.Image, 'open', side_effect=held_open), \
                    patch.object(panel_module, 'SCANNER_WAIT_MS', 50), \
                    patch.object(FileScanner, 'terminate') as terminate:
                panel = make_panel(wait=False)
                scanner = panel.scanner
                assert scanner is not None and scanner.isRunning()
                assert reading.wait(5)  # the scanner is inside a read
                if halt == "shutdown":
                    panel.shutdown()
                else:
                    select(panel, "image_4.jpg")
                    panel.remove_selected()
                    panel.apply_changes()

                terminate.assert_not_called()
                assert panel.scanner is not scanner
                assert scanner.isRunning()  # still in its read: kept alive, not destroyed
                assert scanner in panel_module._RETIRED_SCANNERS
                seen = dict(panel.file_status)

                gate.set()
                qtbot.waitUntil(lambda: scanner not in panel_module._RETIRED_SCANNERS, timeout=5000)
                assert not scanner.isRunning()
                terminate.assert_not_called()
                if halt == "shutdown":
                    assert panel.file_status == seen  # the old scan's results were ignored
        finally:
            gate.set()

    def test_apply_calls_rescan_additive_once(self, make_panel, temp_gallery_dir, source_dir, mock_queue_manager):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "added.jpg")
        add_with_dialog(panel, [new_file])
        select(panel, "image_2.jpg")
        panel.remove_selected()

        spy = Mock()
        panel.changes_applied.connect(spy)
        panel.apply_changes()

        mock_queue_manager.rescan_gallery_additive.assert_called_once_with(str(temp_gallery_dir))
        spy.assert_called_once()
        assert (temp_gallery_dir / "added.jpg").exists()
        assert row(panel, "added.jpg").text(COL_NAME) == "added.jpg"
        assert panel.has_pending_changes() is False

    def test_apply_without_changes_does_nothing(self, make_panel, mock_queue_manager, trash):
        panel = make_panel()
        panel.apply_changes()
        mock_queue_manager.rescan_gallery_additive.assert_not_called()
        trash.assert_not_called()

    def test_apply_copy_failure_warns(self, make_panel, source_dir, msgbox):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "test.jpg")
        add_with_dialog(panel, [new_file])
        with patch('shutil.copyfileobj', side_effect=PermissionError("Access denied")):
            panel.apply_changes()
        msgbox.warning.assert_called_once()
        text = msgbox.warning.call_args[0][2]
        assert "test.jpg" in text and "Access denied" in text


class TestEditability:
    """Status and lock rules for Add and Remove"""

    def test_completed_gallery_allows_add_not_remove(self, make_panel, gallery_item):
        gallery_item.status = "completed"
        panel = make_panel()
        select(panel, "image_0.jpg")
        assert panel.add_btn.isEnabled()
        assert not panel.remove_btn.isEnabled()
        assert panel.remove_btn.toolTip() == "Completed galleries can't be changed"

    def test_completed_gallery_refuses_replace(self, make_panel, gallery_item, temp_gallery_dir,
                                               source_dir, msgbox, trash):
        gallery_item.status = "completed"
        panel = make_panel()
        original_bytes = (temp_gallery_dir / "image_0.jpg").read_bytes()
        add_with_dialog(panel, [_write_jpeg(source_dir / "image_0.jpg", size=(4, 4))])

        msgbox.question.assert_not_called()
        msgbox.information.assert_called_once()
        text = msgbox.information.call_args[0][2]
        assert "Completed galleries can't be changed" in text and "image_0.jpg" in text
        assert panel.added_files == {}
        assert panel.has_pending_changes() is False
        panel.apply_changes()
        trash.assert_not_called()
        assert (temp_gallery_dir / "image_0.jpg").read_bytes() == original_bytes

    def test_removal_marked_before_completion_is_refused_on_apply(self, make_panel, gallery_item,
                                                                    temp_gallery_dir, trash, msgbox,
                                                                    mock_queue_manager):
        """Marked while ready, the gallery uploads and completes, then Apply: nothing is trashed."""
        panel = make_panel()
        select(panel, "image_0.jpg")
        panel.remove_selected()
        assert panel.removed_files == {"image_0.jpg"}

        gallery_item.status = "completed"
        panel.apply_changes()

        trash.assert_not_called()
        mock_queue_manager.rescan_gallery_additive.assert_not_called()
        assert (temp_gallery_dir / "image_0.jpg").exists()
        assert panel.has_pending_changes() is False
        assert not row(panel, "image_0.jpg").font(COL_NAME).strikeOut()
        msgbox.warning.assert_called_once()
        text = msgbox.warning.call_args[0][2]
        assert "image_0.jpg: Completed galleries can't be changed, so it wasn't removed" in text

    def test_completed_gallery_can_drop_a_pending_add(self, make_panel, gallery_item, source_dir):
        gallery_item.status = "completed"
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "oops.jpg")])
        select(panel, "oops.jpg")
        assert panel.remove_btn.isEnabled()

    def test_editable_false_disables_add_remove(self, make_panel):
        panel = make_panel()
        select(panel, "image_0.jpg")
        reason = "Files can't change while the gallery is uploading"
        panel.set_editable(False, reason)
        assert not panel.add_btn.isEnabled()
        assert not panel.remove_btn.isEnabled()
        assert panel.add_btn.toolTip() == reason
        assert panel.remove_btn.toolTip() == reason

        panel.set_editable(True)
        assert panel.add_btn.isEnabled()
        assert panel.remove_btn.isEnabled()

    def test_apply_waits_while_locked(self, make_panel, trash, mock_queue_manager):
        panel = make_panel()
        select(panel, "image_0.jpg")
        panel.remove_selected()
        panel.set_editable(False, "busy")
        panel.apply_changes()
        trash.assert_not_called()
        mock_queue_manager.rescan_gallery_additive.assert_not_called()
        assert panel.has_pending_changes() is True

    def test_pending_changed_signal(self, qtbot, make_panel):
        panel = make_panel()
        select(panel, "image_0.jpg")
        with qtbot.waitSignal(panel.pending_changed, timeout=1000) as blocker:
            panel.remove_selected()
        assert blocker.args == [True]
        with qtbot.waitSignal(panel.pending_changed, timeout=1000) as blocker:
            panel.discard_changes()
        assert blocker.args == [False]


class TestFileSelection:
    """Test file selection methods"""

    def test_select_all(self, make_panel):
        panel = make_panel()
        panel.select_all()
        assert len(panel.file_list.selectedItems()) == 5

    def test_select_invalid_no_invalid_files(self, make_panel):
        panel = make_panel()
        panel.select_invalid()
        assert len(panel.file_list.selectedItems()) == 0

    def test_select_invalid_with_invalid_files(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_1.jpg", False, "Invalid")
        panel.select_invalid()
        selected = panel.file_list.selectedItems()
        assert len(selected) == 1
        assert selected[0].text(0) == "image_1.jpg"

    def test_select_offline_selects_only_offline(self, make_panel, tmp_path, gallery_item):
        gallery = tmp_path / "ab"
        gallery.mkdir()
        _write_jpeg(gallery / "a.jpg")
        _write_jpeg(gallery / "b.jpg")
        gallery_item.path = str(gallery)
        panel = make_panel(path=gallery)
        panel.set_online_states({'a.jpg': 'online', 'b.jpg': 'offline'})
        panel.select_offline()
        assert [i.data(0, Qt.ItemDataRole.UserRole) for i in panel.file_list.selectedItems()] == ['b.jpg']

    def test_select_offline_button_follows_online_states(self, make_panel):
        panel = make_panel()
        button = panel.select_offline_btn
        assert button.text() == "Select Offline (0)"
        assert not button.isHidden()
        assert not button.isEnabled()

        panel.set_online_states({'image_0.jpg': 'online', 'image_3.jpg': 'offline'})
        assert button.isEnabled()
        assert button.text() == "Select Offline (1)"
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert [i.data(0, Qt.ItemDataRole.UserRole) for i in panel.file_list.selectedItems()] == ['image_3.jpg']

        panel.set_online_states({'image_0.jpg': 'online', 'image_3.jpg': 'not_checked'})
        assert not button.isEnabled()

    def test_select_offline_sits_next_to_select_invalid(self, make_panel):
        panel = make_panel()
        layout = panel.toolbar.layout()
        row_widgets = [layout.itemAt(j).widget() for j in range(layout.count())]
        at = row_widgets.index(panel.select_invalid_btn)
        assert row_widgets[at + 1] is panel.select_offline_btn

    def test_on_selection_changed_single_file(self, make_panel):
        panel = make_panel()
        select(panel, "image_0.jpg")
        assert panel.remove_btn.isEnabled()

    def test_on_selection_changed_multiple_files(self, make_panel):
        panel = make_panel()
        select(panel, "image_0.jpg", "image_1.jpg", "image_2.jpg")
        assert panel.remove_btn.isEnabled()
        assert "3 files selected" in panel.details_plain_text()

    def test_on_selection_changed_no_selection(self, make_panel):
        panel = make_panel()
        panel.file_list.clearSelection()
        assert not panel.remove_btn.isEnabled()


class TestButtonStates:
    """Test button state management"""

    def test_remove_button_initially_disabled(self, make_panel):
        panel = make_panel(load=False)
        assert not panel.remove_btn.isEnabled()

    def test_select_invalid_button_disabled_no_invalid(self, make_panel):
        panel = make_panel()
        assert not panel.select_invalid_btn.isEnabled()
        assert panel.select_invalid_btn.text() == "Select Invalid (0)"

    def test_select_invalid_button_enabled_with_invalid(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Invalid")
        assert panel.select_invalid_btn.isEnabled()
        assert panel.select_invalid_btn.text() == "Select Invalid (1)"


# The "Gallery Information" box (status, counts, source) is gone: the Overview tab covers it.


class TestHostColumns:
    """Status, Uploaded and On <image host> columns"""

    def test_pending_row_is_blank_in_the_host_columns(self, make_panel, source_dir):
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "new.jpg")])
        item = row(panel, "new.jpg")
        assert item.text(COL_STATUS) == "Added"
        assert item.text(COL_HOST) == ""
        assert item.text(COL_UPLOADED) == ""

    def test_online_states_shown_in_words(self, make_panel, gallery_item):
        gallery_item.uploaded_files = {"image_0.jpg", "image_1.jpg", "image_2.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_0.jpg': 'online', 'image_1.jpg': 'offline',
                                 'image_2.jpg': 'not_checked'})
        assert row(panel, "image_0.jpg").text(COL_HOST) == "Online"
        assert row(panel, "image_1.jpg").text(COL_HOST) == "Offline"
        assert row(panel, "image_2.jpg").text(COL_HOST) == "Not checked"
        assert row(panel, "image_0.jpg").text(COL_STATUS) == "Uploaded"
        assert row(panel, "image_3.jpg").text(COL_STATUS) == "Pending"

    def test_invalid_file_stays_visible_as_invalid(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Corrupted")
        item = row(panel, "image_0.jpg")
        assert item.text(COL_STATUS) == "Invalid"
        assert "Corrupted" in item.toolTip(0)

    def test_failed_upload_shown_as_failed(self, make_panel, gallery_item):
        gallery_item.failed_files = [("image_4.jpg", "Server said no")]
        panel = make_panel()
        assert row(panel, "image_4.jpg").text(COL_STATUS) == "Failed"


class TestFileDetails:
    """Side panel"""

    def test_show_file_details_valid_file(self, make_panel, temp_gallery_dir):
        panel = make_panel()
        select(panel, "image_0.jpg")
        details = panel.details_plain_text()
        assert "image_0.jpg" in details
        assert str(temp_gallery_dir / "image_0.jpg") in details
        assert "Problem:" not in panel.detail_labels()

    def test_show_file_details_invalid_file(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Corrupted file")
        select(panel, "image_0.jpg")
        assert panel.detail_value("Problem:") == "Corrupted file"

    def test_show_file_details_added_file_reads_source(self, make_panel, source_dir, qtbot):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "new_file.jpg")
        add_with_dialog(panel, [new_file])
        wait_scanned(qtbot, panel)
        select(panel, "new_file.jpg")
        assert panel.detail_value("Path:") == str(new_file)
        assert panel.detail_value("Size:") == format_binary_size(new_file.stat().st_size, precision=2)
        assert "added" in panel.note_label.text().lower()

    def test_show_file_details_removed_file(self, make_panel):
        panel = make_panel()
        select(panel, "image_0.jpg")
        panel.remove_selected()
        select(panel, "image_0.jpg")
        assert "recycle bin" in panel.note_label.text().lower()

    def test_side_panel_shows_full_links(self, make_panel, tmp_path, gallery_item):
        gallery = tmp_path / "linked"
        gallery.mkdir()
        _write_jpeg(gallery / "a.jpg")
        gallery_item.path = str(gallery)
        panel = make_panel(path=gallery)
        panel.set_image_links([('a.jpg', {'image_url': 'https://imx.to/i/5q8wz3',
                                          'thumb_url': 'https://imx.to/u/t/2026/11/20/5q8wz3.jpg'})])
        select(panel, "a.jpg")
        assert panel.detail_value("Image:") == 'https://imx.to/i/5q8wz3'
        assert panel.detail_value("Thumbnail:") == 'https://imx.to/u/t/2026/11/20/5q8wz3.jpg'
        assert '…' not in panel.details_plain_text()

    def test_set_as_cover_emits_cover_requested(self, qtbot, make_panel, temp_gallery_dir):
        panel = make_panel()
        select(panel, "image_3.jpg")
        assert panel.cover_btn.isEnabled()
        with qtbot.waitSignal(panel.cover_requested, timeout=1000) as blocker:
            panel.cover_btn.click()
        assert blocker.args == [str(temp_gallery_dir / "image_3.jpg")]

    def test_preview_loads_off_gui_thread(self, qtbot, make_panel):
        panel = make_panel()
        select(panel, "image_0.jpg")
        qtbot.waitUntil(lambda: panel.preview_box.has_image(), timeout=5000)


class TestVideoItem:
    """A single video file"""

    def test_video_item_shows_file_and_preview_button(self, qtbot, make_panel, tmp_path, mock_queue_manager):
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00" * 64)
        mock_queue_manager.get_item.return_value = GalleryQueueItem(path=str(video), media_type="video")
        panel = make_panel(path=video)

        assert panel.file_list.topLevelItemCount() == 1
        assert panel.file_list.topLevelItem(0).text(COL_NAME) == "clip.mp4"
        assert not panel.add_btn.isVisibleTo(panel)
        assert not panel.remove_btn.isVisibleTo(panel)
        assert panel.preview_sheet_btn.isVisibleTo(panel)
        with qtbot.waitSignal(panel.preview_sheet_requested, timeout=1000):
            panel.preview_sheet_btn.click()

    def test_a_missing_video_says_file_missing(self, make_panel, tmp_path, mock_queue_manager):
        video = tmp_path / "gone.mp4"
        mock_queue_manager.get_item.return_value = GalleryQueueItem(path=str(video), media_type="video")
        panel = make_panel(path=video)
        assert panel.folder_missing()
        assert panel.notice_label.text() == f"File missing: {video}"
        assert panel.add_btn.toolTip() == f"File missing: {video}"
        assert not panel.add_btn.isVisibleTo(panel) and not panel.preview_sheet_btn.isVisibleTo(panel)

    def test_image_gallery_hides_preview_sheet_button(self, make_panel):
        panel = make_panel()
        assert not panel.preview_sheet_btn.isVisibleTo(panel)


class TestDragDrop:
    """Test drag and drop functionality"""

    def test_drag_enter_with_image_files(self, make_panel, tmp_path):
        panel = make_panel()
        mime_data = QMimeData()
        test_file = tmp_path / "test.jpg"
        test_file.write_bytes(b'\xFF\xD8\xFF\xD9')
        mime_data.setUrls([QUrl.fromLocalFile(str(test_file))])
        event = QDragEnterEvent(panel.file_list.rect().center(), Qt.DropAction.CopyAction,
                                mime_data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        panel.dragEnterEvent(event)
        assert event.isAccepted()

    def test_drag_enter_with_non_image_files(self, make_panel, tmp_path):
        panel = make_panel()
        mime_data = QMimeData()
        test_file = tmp_path / "test.txt"
        test_file.write_text("Not an image")
        mime_data.setUrls([QUrl.fromLocalFile(str(test_file))])
        event = QDragEnterEvent(panel.file_list.rect().center(), Qt.DropAction.CopyAction,
                                mime_data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        panel.dragEnterEvent(event)
        assert not event.isAccepted()

    def test_drag_enter_rejected_while_locked(self, make_panel, tmp_path):
        panel = make_panel()
        panel.set_editable(False, "busy")
        mime_data = QMimeData()
        test_file = _write_jpeg(tmp_path / "test.jpg")
        mime_data.setUrls([QUrl.fromLocalFile(str(test_file))])
        event = QDragEnterEvent(panel.file_list.rect().center(), Qt.DropAction.CopyAction,
                                mime_data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        panel.dragEnterEvent(event)
        assert not event.isAccepted()

    def test_drop_image_files_is_pending(self, make_panel, source_dir, temp_gallery_dir):
        from PyQt6.QtCore import QPointF, QEvent
        panel = make_panel()
        test_file = _write_jpeg(source_dir / "dropped.jpg")
        mime_data = QMimeData()
        mime_data.setUrls([QUrl.fromLocalFile(str(test_file))])
        event = QDropEvent(QPointF(panel.file_list.rect().center()), Qt.DropAction.CopyAction,
                           mime_data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                           QEvent.Type.Drop)
        panel.dropEvent(event)
        assert event.isAccepted()
        assert "dropped.jpg" in panel.added_files
        assert not (temp_gallery_dir / "dropped.jpg").exists()


# Completed galleries no longer load from the artifact JSON: the folder is listed like any
# other, and the window pushes image links in through set_image_links (TestFileDetails).


class TestFileStatusTracking:
    """Test file status tracking"""

    def test_on_file_scanned_valid(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", True, "")
        assert panel.file_status["image_0.jpg"] == (True, "")
        assert panel.file_list.topLevelItemCount() == 5

    def test_on_file_scanned_invalid(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Corrupted")
        assert panel.file_status["image_0.jpg"] == (False, "Corrupted")
        assert "Corrupted" in row(panel, "image_0.jpg").toolTip(0)

    def test_on_file_scanned_unknown_file_ignored(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("stranger.jpg", True, "")
        assert "stranger.jpg" not in panel.file_status
        assert panel.file_list.topLevelItemCount() == 5

    def test_on_file_scanned_marks_new_files(self, make_panel, source_dir, qtbot):
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "new_file.jpg")])
        wait_scanned(qtbot, panel)
        assert "(new)" in row(panel, "new_file.jpg").text(0)


class TestFilesTabLayout:
    """The mockup's Files tab (layout-v3.html): toolbar, table and details pane, no group boxes."""

    def test_no_group_boxes(self, make_panel):
        from PyQt6.QtWidgets import QGroupBox, QSplitter
        panel = make_panel(load=False)
        assert panel.findChildren(QGroupBox) == []
        assert panel.findChildren(QSplitter) == []

    def test_toolbar_layout(self, make_panel):
        panel = make_panel()
        layout = panel.toolbar.layout()
        # 14 px in from the sides, 9 px top and bottom (the bottom border's pixel below that)
        margins = layout.contentsMargins()
        assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (14, 9, 14, 9 + 1)
        assert layout.spacing() == 8
        # no styling of its own: the theme's buttons
        for button in (panel.add_btn, panel.remove_btn, panel.select_all_btn, panel.select_invalid_btn,
                       panel.select_offline_btn, panel.preview_sheet_btn):
            assert button.property('galleryStyle') is None and button.property('class') is None
        # the Select buttons work
        QTest.mouseClick(panel.select_invalid_btn, Qt.MouseButton.LeftButton)
        assert panel.file_list.selectedItems() == []

    def test_select_all_button_selects_every_row(self, make_panel):
        panel = make_panel()
        QTest.mouseClick(panel.select_all_btn, Qt.MouseButton.LeftButton)
        assert len(panel.file_list.selectedItems()) == 5

    def test_details_pane_is_290(self, make_panel):
        panel = make_panel(load=False)
        assert panel.details_pane.minimumWidth() == 290
        assert panel.details_pane.maximumWidth() == 290
        margins = panel.details_pane.layout().contentsMargins()
        # padding 12 x 14 (the 1 px separator is the list's right border)
        assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (14, 12, 14, 12)

    def test_no_alternating_rows(self, make_panel):
        panel = make_panel(load=False)
        assert not panel.file_list.alternatingRowColors()

    def test_name_cell_swatch_and_cover_text(self, qtbot, make_panel, gallery_item, temp_gallery_dir, tmp_path):
        import threading
        threads = []
        real = panel_module.swatch_image

        def recording(path):
            threads.append(threading.current_thread() is threading.main_thread())
            return real(path)

        gallery_item.cover_source_path = str(temp_gallery_dir / "image_2.jpg")
        with patch.object(panel_module, 'swatch_image', side_effect=recording):
            panel = make_panel()
            qtbot.waitUntil(lambda: all(row(panel, f"image_{i}.jpg").data(COL_NAME, SWATCH_ROLE) is not None
                                        for i in range(5)), timeout=5000)
        assert threads and not any(threads)  # read off the GUI thread
        swatch = row(panel, "image_0.jpg").data(COL_NAME, SWATCH_ROLE)
        assert (swatch.deviceIndependentSize().width(), swatch.deviceIndependentSize().height()) == (26, 18)
        # the cover is told in the name cell's own text, after the name
        assert row(panel, "image_2.jpg").text(COL_NAME) == "image_2.jpg (cover)"
        assert row(panel, "image_0.jpg").text(COL_NAME) == "image_0.jpg"
        assert panel.file_list.itemDelegate() is panel._cell_delegate

        missing = tmp_path / "gone"
        gallery_item.path = str(missing)
        moved = make_panel(path=missing)
        moved.set_image_links(RECORDED)
        assert moved.is_scanning() is False
        assert row(moved, 'a_001.jpg').data(COL_NAME, SWATCH_ROLE) is None

    def test_rows_take_the_themes_height(self, make_panel):
        """No private row height: a one-line row is the style's own, at least as tall as the swatch."""
        panel = make_panel()
        assert panel.file_list.sizeHintForRow(0) >= panel_module.SWATCH_SIZE.height()
        assert panel.file_list.styleSheet() == ""

    def test_dimensions_use_times_sign(self, make_panel, tmp_path, gallery_item):
        gallery = tmp_path / "big"
        gallery.mkdir()
        _write_jpeg(gallery / "a.jpg", size=(40, 30))
        gallery_item.path = str(gallery)
        panel = make_panel(path=gallery)
        assert row(panel, "a.jpg").text(COL_DIMS) == "40 × 30"
        select(panel, "a.jpg")
        assert panel.detail_value("Dimensions:") == "40 × 30"

    def test_status_cells_take_the_status_colours(self, make_panel, gallery_item):
        from src.gui.theme_manager import get_online_status_colors
        gallery_item.uploaded_files = {"image_0.jpg", "image_1.jpg", "image_2.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_0.jpg': 'online', 'image_1.jpg': 'offline', 'image_2.jpg': 'not_checked'})
        colors = get_online_status_colors()
        assert row(panel, "image_0.jpg").foreground(COL_HOST).color() == colors['online']
        assert row(panel, "image_1.jpg").foreground(COL_HOST).color() == colors['offline']
        # "Not checked" and a plain status are the theme's own colour
        assert row(panel, "image_2.jpg").foreground(COL_HOST).style() == Qt.BrushStyle.NoBrush
        assert row(panel, "image_3.jpg").foreground(COL_STATUS).style() == Qt.BrushStyle.NoBrush

    def test_details_grid(self, make_panel, gallery_item, temp_gallery_dir, tmp_path, source_dir):
        gallery_item.failed_files = [("image_3.jpg", "Server said no")]
        panel = make_panel()
        assert panel.preview_box.height() == 210 or panel.preview_box.minimumHeight() == 210
        assert panel.preview_box.maximumHeight() == 210
        panel.set_image_links([('image_0.jpg', {'image_url': 'https://imx.to/i/aaa',
                                                'thumb_url': 'https://imx.to/u/t/aaa.jpg'})])
        select(panel, "image_0.jpg")
        assert panel.name_label.value() == "image_0.jpg"
        assert panel.detail_labels() == ["Path:", "Dimensions:", "Size:", "Image:", "Thumbnail:"]
        assert panel.detail_value("Path:") == str(temp_gallery_dir / "image_0.jpg")
        assert panel.detail_value("Image:") == 'https://imx.to/i/aaa'
        # the theme's buttons: no private looks, no filesRole styling
        assert panel.cover_btn.text() == "Set as Cover"
        assert panel.cover_btn.property('galleryStyle') is None
        assert all(w.property('filesRole') is None for w in panel.details_pane.findChildren(QWidget))
        assert not panel.note_label.isVisibleTo(panel)

        # A problem row only for an invalid or failed file, in the failure colour
        select(panel, "image_3.jpg")
        assert panel.detail_labels() == ["Path:", "Dimensions:", "Size:", "Image:", "Thumbnail:", "Problem:"]
        assert panel.detail_value("Problem:") == "Server said no"
        from src.gui.theme_manager import get_online_status_colors
        problem = panel._detail_rows['problem'][1]
        assert get_online_status_colors()['offline'].name() in problem.styleSheet()
        select(panel, "image_0.jpg")
        assert problem.styleSheet() == ""

        # A pending add: the note under the grid
        add_with_dialog(panel, [_write_jpeg(source_dir / "new.jpg")])
        select(panel, "new.jpg")
        assert panel.note_label.isVisibleTo(panel)
        assert "copied into the gallery" in panel.note_label.text()

        missing = tmp_path / "gone"
        gallery_item.path = str(missing)
        moved = make_panel(path=missing)
        moved.set_image_links(RECORDED)
        select(moved, 'a_001.jpg')
        assert not moved.preview_box.has_image()
        assert moved.preview_box.text() == "No preview"

    def test_pending_text(self, make_panel, source_dir):
        panel = make_panel()
        assert panel.pending_text() == ""
        add_with_dialog(panel, [_write_jpeg(source_dir / "a.jpg"), _write_jpeg(source_dir / "b.jpg")])
        assert panel.pending_text() == "2 files to add. Nothing changes on disk until you apply."
        select(panel, "image_0.jpg")
        panel.remove_selected()
        assert panel.pending_text() == "2 files to add, 1 to remove. Nothing changes on disk until you apply."
        panel.discard_changes()
        select(panel, "image_0.jpg")
        panel.remove_selected()
        assert panel.pending_text() == "1 file to remove. Nothing changes on disk until you apply."

    def test_pending_text_changed_signal_follows_every_change(self, qtbot, make_panel, source_dir):
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "a.jpg")])
        with qtbot.waitSignal(panel.pending_text_changed, timeout=1000) as blocker:
            add_with_dialog(panel, [_write_jpeg(source_dir / "b.jpg")])
        assert blocker.args == ["2 files to add. Nothing changes on disk until you apply."]

    def test_pending_strip_sits_under_the_toolbar(self, make_panel):
        panel = make_panel(load=False)
        strip = QWidget()
        panel.set_pending_strip(strip)
        layout = panel.layout()
        assert layout.indexOf(strip) == layout.indexOf(panel.toolbar) + 1


class TestReviewFixes:
    """Task 10 review, fix round 1."""

    def test_swatch_is_drawn_once_not_tiled(self, make_panel):
        """A swatch read at twice its size (device pixel ratio 2) fills its 26 x 18 box once."""
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QColor, QImage, QPainter
        panel = make_panel()
        source = QImage(52, 36, QImage.Format.Format_RGB32)
        source.fill(QColor('#ff0000'))
        painter = QPainter(source)
        painter.fillRect(26, 0, 26, 36, QColor('#0000ff'))  # right half blue
        painter.end()
        panel._on_file_swatch("image_0.jpg", source)
        swatch = row(panel, "image_0.jpg").data(COL_NAME, SWATCH_ROLE)
        for ratio in (1, 2):
            target = QImage(26 * ratio, 18 * ratio, QImage.Format.Format_RGB32)
            target.setDevicePixelRatio(ratio)
            target.fill(QColor('#ffffff'))
            painter = QPainter(target)
            painter.drawPixmap(QPointF(0, 0), swatch)  # as the delegate draws it: square, whole
            painter.end()
            sample = lambda x, y: target.pixelColor(x * ratio, y * ratio).name()  # noqa: E731
            # Tiled 2 x 2, x 10 would be the first tile's blue half and x 16 the second tile's red
            assert sample(4, 9) == sample(10, 9) == '#ff0000', ratio
            assert sample(16, 9) == sample(22, 9) == '#0000ff', ratio

    def test_paths_show_native_separators(self, make_panel, tmp_path, gallery_item):
        """877 galleries store "/" paths: the Path value and the missing-folder notice show "\\"."""
        gallery = tmp_path / "slashed"
        gallery.mkdir()
        _write_jpeg(gallery / "a.jpg")
        forward = str(gallery).replace('\\', '/')
        gallery_item.path = forward
        panel = make_panel(path=forward)
        select(panel, "a.jpg")
        assert panel.detail_value("Path:") == os.path.normpath(os.path.join(forward, "a.jpg"))
        assert panel._path_for("a.jpg") == os.path.join(forward, "a.jpg")  # the file is read as stored

        gone = str(tmp_path / "gone").replace('\\', '/')
        gallery_item.path = gone
        moved = make_panel(path=gone)
        assert moved.notice_label.text() == f"Folder missing: {os.path.normpath(gone)}"
        if os.sep == '\\':
            assert '/' not in moved.notice_label.text()

    def test_long_names_wrap_and_rows_grow(self, qtbot, make_panel, tmp_path, gallery_item):
        gallery = tmp_path / "long"
        gallery.mkdir()
        long_name = "Nubiles_2026-11-10_Lexy_Heart_Lya_Cutie_Set_1_Tube_Top_3600px_HU_s1-001.jpg"
        _write_jpeg(gallery / long_name)
        _write_jpeg(gallery / "a.jpg")
        gallery_item.path = str(gallery)
        panel = make_panel(path=gallery)
        panel.resize(700, 400)
        panel.show()
        qtbot.waitExposed(panel)
        rows = {panel.file_list.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole): i for i in range(2)}
        one_line = panel.file_list.sizeHintForRow(rows["a.jpg"])  # the theme's own row height
        long_index = panel.file_list.indexFromItem(row(panel, long_name))
        tall = panel.file_list.visualRect(long_index).height()
        assert tall > one_line
        # Every character is laid out, over more than one line
        delegate = panel._cell_delegate
        font = panel.file_list.font()
        layout = delegate._layout(long_name, font, delegate._name_width(
            font, panel.file_list.header().sectionSize(0), delegate._margin(panel.file_list)))
        lines = [layout.lineAt(i) for i in range(layout.lineCount())]
        assert len(lines) > 1
        assert "".join(long_name[ln.textStart():ln.textStart() + ln.textLength()] for ln in lines) == long_name
        # A wider Name column re-lays the rows out: the name fits on fewer lines
        panel.resize(1600, 400)
        qtbot.waitUntil(lambda: panel.file_list.visualRect(long_index).height() < tall, timeout=2000)

    def test_icon_buttons_are_greyed_when_disabled(self, make_panel, monkeypatch):
        """The detail pane's icon buttons use Qt's disabled icon mode, so a disabled one looks it."""
        from pathlib import Path
        from PyQt6.QtGui import QIcon
        import src.gui.icon_manager as icon_manager_module
        monkeypatch.setattr(icon_manager_module, '_icon_manager',
                            icon_manager_module.IconManager(str(Path(__file__).resolve().parents[4] / "assets")))
        panel = make_panel(load=False)
        for button in (panel.copy_link_btn, panel.open_btn, panel.show_folder_btn):
            icon = button.icon()
            assert not icon.isNull() and button.text() == ""
            normal = icon.pixmap(16, 16, QIcon.Mode.Normal).toImage()
            disabled = icon.pixmap(16, 16, QIcon.Mode.Disabled).toImage()
            assert normal != disabled, button.toolTip()

    def test_painting_reads_no_theme_colours(self, qtbot, make_panel, gallery_item, temp_gallery_dir):
        """Reading the status colours asks the settings for the theme: once per refresh, never per paint."""
        gallery_item.cover_source_path = str(temp_gallery_dir / "image_0.jpg")
        gallery_item.uploaded_files = {"image_1.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_1.jpg': 'not_checked'})
        panel.show()
        qtbot.waitExposed(panel)
        with patch.object(panel_module, 'get_online_status_colors') as colors:
            panel.file_list.viewport().grab()
            panel._update_row("image_1.jpg")
        colors.assert_not_called()


class TestExplorerOrder:
    """Rows keep Windows Explorer's order whatever order they arrive in."""

    def names(self, panel):
        return [panel.file_list.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                for i in range(panel.file_list.topLevelItemCount())]

    def test_rows_from_a_later_snapshot_take_their_place(self, make_panel, tmp_path, gallery_item):
        missing = tmp_path / "moved_away"
        gallery_item.path = str(missing)
        panel = make_panel(path=missing)
        panel.set_image_links([('img2.jpg', {'image_url': 'u'})])
        panel.set_image_links([(n, {'image_url': 'u'}) for n in ('img10.jpg', 'img2.jpg', 'img1.jpg')])
        assert self.names(panel) == ['img1.jpg', 'img2.jpg', 'img10.jpg']

    def test_an_added_file_takes_its_place(self, make_panel, source_dir):
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "image_1a.jpg")])
        assert self.names(panel) == ['image_0.jpg', 'image_1.jpg', 'image_1a.jpg', 'image_2.jpg',
                                     'image_3.jpg', 'image_4.jpg']


def _texts(panel):
    """Every text and tooltip a widget of the panel shows."""
    from PyQt6.QtWidgets import QTextEdit
    out = []
    for w in panel.findChildren(QWidget):
        out.append(w.toolTip())
        if isinstance(w, QTextEdit):
            out.append(w.toPlainText())
        elif hasattr(w, 'text') and callable(w.text):
            out.append(w.text())
    return [t for t in out if t]


class TestFilesTabConventions:
    """Task 8: the Files tab as the app's own conventions (the cleanup design's Files tab section)."""

    def test_toolbar_buttons(self, make_panel, tmp_path, mock_queue_manager):
        from PyQt6.QtWidgets import QLabel, QPushButton
        panel = make_panel()
        shown = lambda p: [b.text() for b in p.toolbar.findChildren(QPushButton) if b.isVisibleTo(p)]  # noqa: E731
        assert shown(panel) == ["Add Files", "Remove", "Select All", "Select Invalid (0)", "Select Offline (0)"]
        assert panel.select_all_btn.isEnabled()
        assert not panel.select_invalid_btn.isEnabled() and not panel.select_offline_btn.isEnabled()
        assert panel.toolbar.findChildren(QLabel) == []  # no "Select:" label, no summary
        assert not hasattr(panel, 'summary_label') and not hasattr(panel, 'summary_text')

        panel.on_file_scanned("image_1.jpg", False, "Corrupted")
        panel.set_online_states({'image_2.jpg': 'offline'})
        assert panel.select_invalid_btn.text() == "Select Invalid (1)" and panel.select_invalid_btn.isEnabled()
        assert panel.select_offline_btn.text() == "Select Offline (1)" and panel.select_offline_btn.isEnabled()
        panel.select_offline_btn.click()
        assert [i.data(0, Qt.ItemDataRole.UserRole) for i in panel.file_list.selectedItems()] == ['image_2.jpg']
        panel.select_invalid_btn.click()
        assert [i.data(0, Qt.ItemDataRole.UserRole) for i in panel.file_list.selectedItems()] == ['image_1.jpg']
        panel.select_all_btn.click()
        assert len(panel.file_list.selectedItems()) == 5

        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00" * 64)
        mock_queue_manager.get_item.return_value = GalleryQueueItem(path=str(video), media_type="video")
        clip = make_panel(path=video)
        assert "Preview Screenshot Sheet" in shown(clip)
        assert "Add Files" not in shown(clip) and "Remove" not in shown(clip)

    def test_columns(self, make_panel):
        panel = make_panel(load=False)
        assert (panel_module.COL_NAME, panel_module.COL_DIMS, panel_module.COL_SIZE, panel_module.COL_STATUS,
                panel_module.COL_UPLOADED, panel_module.COL_HOST) == tuple(range(6))
        header = panel.file_list.headerItem()
        panel.set_image_host_name("IMX.to")
        assert [header.text(i) for i in range(header.columnCount())] == \
            ["Name", "Dimensions", "Size", "Status", "Uploaded", "On IMX.to"]

    def test_status_and_uploaded_cells(self, make_panel, gallery_item, source_dir, tmp_path, mock_queue_manager):
        from datetime import datetime
        from src.gui.table_row_manager import format_timestamp_for_display
        from src.gui.theme_manager import get_online_status_colors
        gallery_item.failed_files = [("image_3.jpg", "Server said no")]
        panel = make_panel()
        ts = int(datetime(2026, 11, 20, 13, 57, 12).timestamp())
        panel.set_image_links([('image_0.jpg', {'image_url': 'u0', 'uploaded_ts': ts}),
                               ('image_1.jpg', {'image_url': 'u1'})])
        panel.on_file_scanned("image_4.jpg", False, "Corrupted")
        cells = lambda name: (row(panel, name).text(COL_STATUS), row(panel, name).text(COL_UPLOADED))  # noqa: E731
        assert cells("image_0.jpg") == ("Uploaded", format_timestamp_for_display(ts)[0])
        assert row(panel, "image_0.jpg").toolTip(COL_UPLOADED) == format_timestamp_for_display(ts)[1]
        assert cells("image_1.jpg") == ("Uploaded", "")
        assert cells("image_2.jpg") == ("Pending", "")
        offline = get_online_status_colors()['offline']
        assert cells("image_3.jpg") == ("Failed", "")
        assert cells("image_4.jpg") == ("Invalid", "")
        assert row(panel, "image_4.jpg").foreground(COL_STATUS).color() == offline
        assert row(panel, "image_3.jpg").foreground(COL_STATUS).color() == offline

        add_with_dialog(panel, [_write_jpeg(source_dir / "new.jpg")])
        assert cells("new.jpg") == ("Added", "")
        select(panel, "image_2.jpg")
        panel.remove_selected()
        assert cells("image_2.jpg") == ("Removed", "")

        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00" * 64)
        mock_queue_manager.get_item.return_value = GalleryQueueItem(path=str(video), media_type="video")
        clip = make_panel(path=video)
        assert row(clip, "clip.mp4").text(COL_HOST) == ""

    def test_online_column_words(self, make_panel, gallery_item):
        gallery_item.uploaded_files = {"image_0.jpg", "image_1.jpg", "image_2.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_0.jpg': 'online', 'image_1.jpg': 'offline', 'image_2.jpg': 'not_checked'})
        assert [row(panel, f"image_{i}.jpg").text(COL_HOST) for i in range(5)] == \
            ["Online", "Offline", "Not checked", "", ""]
        every_cell = [row(panel, f"image_{i}.jpg").text(c) for i in range(5) for c in range(6)]
        assert not any("●" in t or t == "—" for t in every_cell)

    def test_size_precision_two(self, make_panel, temp_gallery_dir):
        panel = make_panel()
        size = (temp_gallery_dir / "image_0.jpg").stat().st_size
        assert row(panel, "image_0.jpg").text(COL_SIZE) == format_binary_size(size, precision=2)
        select(panel, "image_0.jpg")
        assert panel.detail_value("Size:") == format_binary_size(size, precision=2)

    def test_folder_missing_one_wording(self, make_panel, tmp_path, gallery_item, mock_queue_manager):
        missing = tmp_path / "moved_away"
        gallery_item.path = str(missing)
        gallery_item.status = "completed"
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        assert panel.notice_label.isVisibleTo(panel)
        assert panel.notice_label.text() == "Folder missing: " + os.path.normpath(str(missing))
        select(panel, 'a_001.jpg')
        assert panel.preview_box.text() == "No preview"
        for text in _texts(panel):
            assert "folder is missing" not in text.lower() and "The gallery's folder" not in text, text

        video = tmp_path / "gone.mp4"
        mock_queue_manager.get_item.return_value = GalleryQueueItem(path=str(video), media_type="video")
        clip = make_panel(path=video)
        assert clip.notice_label.text() == "File missing: " + os.path.normpath(str(video))
        for text in _texts(clip):
            assert "is missing" not in text.lower() and "video file" not in text.lower(), text

    def test_scan_row_plain(self, make_panel):
        from PyQt6.QtWidgets import QProgressBar
        panel = make_panel(load=False)
        assert panel.scan_label.property('class') is None
        assert type(panel.scan_progress) is QProgressBar

    def test_swatch_fits_whole_image(self, tmp_path):
        path = _write_jpeg(tmp_path / "tall.jpg", size=(100, 400))
        image = panel_module.swatch_image(str(path))
        scale = panel_module.SWATCH_SCALE
        assert (image.width(), image.height()) == (26 * scale, 18 * scale)
        assert image.hasAlphaChannel()
        assert all(image.pixelColor(0, y).alpha() == 0 for y in range(image.height()))  # the whole image, centred
        assert image.pixelColor(image.width() // 2, image.height() // 2).alpha() == 255
        assert image.pixelColor(image.width() // 2, 0).alpha() == 255  # as tall as the swatch

    def test_detail_pane_buttons(self, make_panel):
        from PyQt6.QtWidgets import QPushButton
        panel = make_panel()
        buttons = panel.details_pane.findChildren(QPushButton)
        assert buttons == [panel.cover_btn, panel.copy_link_btn, panel.open_btn, panel.show_folder_btn]
        assert panel.cover_btn.text() == "Set as Cover"
        assert [(b.property('iconKey'), b.toolTip()) for b in buttons[1:]] == \
            [('copy', "Copy Image Link"), ('open_in_new', "Open"), ('folder', "Show in Folder")]
        assert not any(b.isEnabled() for b in buttons)
        assert panel.preview_box.text() == "No file selected"
        assert panel.name_label.font().bold()

    def test_detail_labels_have_colons(self, make_panel, gallery_item):
        from PyQt6.QtWidgets import QLabel
        gallery_item.failed_files = [("image_3.jpg", "Server said no")]
        panel = make_panel()
        select(panel, "image_3.jpg")
        assert panel.detail_labels() == ["Path:", "Dimensions:", "Size:", "Image:", "Thumbnail:", "Problem:"]
        assert all(label.text().endswith(":") for label in panel.details_grid.findChildren(QLabel))

    def test_files_status_lines(self, qtbot, make_panel, source_dir):
        panel = make_panel()
        said = []
        panel.status_message.connect(said.append)
        panel.set_image_links([('image_3.jpg', {'image_url': 'https://imx.to/i/ddd'})])
        select(panel, "image_3.jpg")
        panel.cover_btn.click()
        assert said == ["Cover set"]
        panel.copy_link_btn.click()
        assert said == ["Cover set", "Image link copied"]
        assert QApplication.clipboard().text() == 'https://imx.to/i/ddd'
        add_with_dialog(panel, [_write_jpeg(source_dir / "added.jpg")])
        wait_scanned(qtbot, panel)
        panel.apply_changes()
        assert said[-1] == "Changes applied" and len(said) == 3

    def test_dialog_titles_and_plurals(self, make_panel, gallery_item, source_dir, msgbox, trash):
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "image_0.jpg")])
        assert msgbox.question.call_args[0][1] == "File Exists"
        panel.discard_changes()

        select(panel, "image_1.jpg")
        panel.remove_selected()
        assert msgbox.question.call_args[0][1] == "Confirm Removal"
        assert msgbox.question.call_args[0][2].startswith("Remove 1 file from the gallery?")
        select(panel, "image_2.jpg", "image_3.jpg")
        panel.remove_selected()
        assert msgbox.question.call_args[0][2].startswith("Remove 2 files from the gallery?")
        trash.side_effect = lambda path: (False, None)
        panel.apply_changes()
        assert msgbox.warning.call_args[0][1] == "Some Changes Weren't Applied"

        with patch.object(QFileDialog, 'getOpenFileNames', return_value=([], "")) as dialog:
            panel.add_files()
        assert dialog.call_args[0][1] == "Select Images to Add"

        gallery_item.status = "completed"
        add_with_dialog(panel, [_write_jpeg(source_dir / "image_0.jpg", size=(4, 4))])
        assert msgbox.information.call_args[0][1] == "Not Replaced"

    def test_an_empty_detail_shows_a_dash_and_an_empty_cell_stays_blank(self, make_panel, tmp_path, gallery_item):
        missing = tmp_path / "moved_away"
        gallery_item.path = str(missing)
        panel = make_panel(path=missing)
        panel.set_image_links([('z.jpg', {'image_url': 'https://imx.to/i/z', 'size_bytes': 0})])
        assert row(panel, 'z.jpg').text(COL_DIMS) == "" and row(panel, 'z.jpg').text(COL_SIZE) == ""
        select(panel, 'z.jpg')
        assert [panel.detail_value(t) for t in ("Dimensions:", "Size:", "Image:", "Thumbnail:")] == \
            ["—", "—", "https://imx.to/i/z", "—"]

    def test_completed_tooltip(self):
        assert panel_module.COMPLETED_TOOLTIP == "Completed galleries can't be changed"


@pytest.fixture
def restore_app_style():
    """Put the application's stylesheet and palette back after a test that applies a theme."""
    app = QApplication.instance()
    sheet, palette = app.styleSheet(), app.palette()
    yield
    app.setStyleSheet(sheet)
    app.setPalette(palette)


class TestSelectedRowText:
    """A selected row draws its text in the selection's colour: a status colour on the selection's
    fill is unreadable (green and red on the light theme's blue)."""

    @staticmethod
    def _ink(panel, name, column):
        """The colour of a cell's text: the painted pixel farthest from the cell's background."""
        image = panel.file_list.viewport().grab().toImage()
        rect = panel.file_list.visualRect(panel.file_list.indexFromItem(row(panel, name), column))
        background = image.pixelColor(rect.x() + 1, rect.y() + 1)

        def distance(c):
            return (abs(c.red() - background.red()) + abs(c.green() - background.green())
                    + abs(c.blue() - background.blue()))

        pixels = [image.pixelColor(x, y) for x in range(rect.x() + 2, rect.right() - 1)
                  for y in range(rect.y() + 2, rect.bottom() - 1)]
        return max(pixels, key=distance)

    @staticmethod
    def _near(a, b, tolerance=60):
        return abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue()) <= tolerance

    @pytest.mark.parametrize("theme", ['dark', 'light'])
    def test_selected_cells_use_the_highlighted_text_colour(self, qtbot, make_panel, gallery_item,
                                                            restore_app_style, theme):
        from types import SimpleNamespace
        from PyQt6.QtGui import QPalette
        from src.gui.theme_manager import ThemeManager, get_online_status_colors
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme(theme)
        gallery_item.uploaded_files = {"image_0.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_0.jpg': 'online'})
        panel.on_file_scanned("image_1.jpg", False, "Corrupted")
        panel.resize(900, 400)
        panel.show()
        qtbot.waitExposed(panel)
        colors = get_online_status_colors()
        cells = (("image_0.jpg", COL_HOST, colors['online']), ("image_1.jpg", COL_STATUS, colors['offline']))

        panel.file_list.clearSelection()
        for name, column, status in cells:
            assert self._near(self._ink(panel, name, column), status), (theme, name, "unselected")

        select(panel, "image_0.jpg", "image_1.jpg")
        highlighted = panel.file_list.palette().color(QPalette.ColorRole.HighlightedText)
        for name, column, status in cells:
            ink = self._ink(panel, name, column)
            assert self._near(ink, highlighted), (theme, name, ink.name(), highlighted.name())
            assert not self._near(ink, status), (theme, name, "still the status colour")


if __name__ == '__main__':
    pytest.main([__file__, '-v', '--tb=short'])
