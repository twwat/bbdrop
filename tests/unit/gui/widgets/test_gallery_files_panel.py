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
    GalleryFilesPanel, FileScanner, FOLDER_MISSING_TOOLTIP, SWATCH_ROLE, COVER_ROLE,
)
from src.gui.gallery_details.snapshot import SourceListing, list_source
from src.storage.queue_manager import QueueManager, GalleryQueueItem
from src.utils.format_utils import format_binary_size

COL_NAME, COL_DIMS, COL_SIZE, COL_HOST, COL_UPLOADED = range(5)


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
        for name in ('file_list', 'add_btn', 'remove_btn', 'select_all_link',
                     'select_invalid_link', 'select_offline_link', 'summary_label',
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

    def test_columns(self, make_panel):
        panel = make_panel(load=False)
        header = panel.file_list.headerItem()
        assert [header.text(i) for i in range(header.columnCount())] == \
            ["Name", "Dimensions", "Size", "On image host", "Uploaded"]
        panel.set_image_host_name("IMX.to")
        assert [header.text(i) for i in range(header.columnCount())] == \
            ["Name", "Dimensions", "Size", "On IMX.to", "Uploaded"]
        assert panel.select_offline_link.text() == "offline on IMX.to (0)"

    def test_host_column_widens_for_a_long_host_name(self, make_panel):
        """"On TurboImageHost" shows in full: the column grows past its 94 px to the header's text
        (drawn at the theme's weight 600) and its 8 px padding each side, and shrinks back after."""
        from PyQt6.QtGui import QFont, QFontMetricsF
        panel = make_panel(load=False)
        header = panel.file_list.header()
        font = QFont(header.font())
        font.setWeight(QFont.Weight.DemiBold)

        def needed(name):
            return math.ceil(QFontMetricsF(font).horizontalAdvance(f"On {name}")) + 2 * panel_module.CELL_PADDING

        panel.set_image_host_name("TurboImageHost")
        assert header.sectionSize(COL_HOST) == max(94, needed("TurboImageHost"))
        assert header.sectionSize(COL_HOST) > 94
        panel.set_image_host_name("X")
        assert header.sectionSize(COL_HOST) == 94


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
        assert panel.summary_label.value() == f"Folder missing: {missing}"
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
        assert a.text(COL_SIZE) == format_binary_size(1536 * 1024)
        assert a.text(COL_UPLOADED) == "Uploaded"
        expected = f"Folder missing: {missing}. Showing the 2 images recorded at upload."
        assert panel.folder_missing() is True
        assert panel.summary_text() == expected
        assert panel.summary_label.value() == expected

    def test_links_arriving_after_load_are_listed(self, make_panel, missing):
        panel = make_panel(path=missing)
        assert self.names(panel) == []
        panel.set_image_links(RECORDED)
        assert self.names(panel) == ['a_001.jpg', 'b_002.jpg']

    def test_online_state_and_links_show_for_recorded_rows(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        panel.set_online_states({'a_001.jpg': 'offline', 'b_002.jpg': 'online'})
        assert row(panel, 'a_001.jpg').text(COL_HOST) == "● Offline"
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
        assert panel.summary_text() == (
            f"Folder missing: {missing}. Showing the 1 image recorded at upload.")
        assert panel.summary_label.value() == panel.summary_text()

    def test_missing_folder_actions_say_why(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        select(panel, 'a_001.jpg')
        for btn in (panel.add_btn, panel.remove_btn, panel.cover_btn,
                    panel.open_btn, panel.show_folder_btn):
            assert not btn.isEnabled(), btn.text()
            assert btn.toolTip() == FOLDER_MISSING_TOOLTIP, btn.text()
        assert panel.copy_link_btn.isEnabled()

    def test_missing_folder_tooltip_beats_lock(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links(RECORDED)
        select(panel, 'a_001.jpg')
        panel.set_editable(False, "locked")
        assert panel.add_btn.toolTip() == FOLDER_MISSING_TOOLTIP
        assert panel.remove_btn.toolTip() == FOLDER_MISSING_TOOLTIP

    def test_missing_folder_no_records_is_empty_no_crash(self, make_panel, missing):
        panel = make_panel(path=missing)
        panel.set_image_links([])
        assert panel.folder_missing() is True
        assert self.names(panel) == []
        assert panel.summary_text() == f"Folder missing: {missing}"
        assert panel.summary_label.value() == f"Folder missing: {missing}"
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
        assert not panel.summary_text().startswith("Folder missing")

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
        assert panel.summary_text() == f"Folder missing: {temp_gallery_dir}"
        assert panel.summary_label.value() == panel.summary_text()
        assert not panel.notice_label.isVisibleTo(panel)
        assert not panel.add_btn.isEnabled()
        assert panel.add_btn.toolTip() == FOLDER_MISSING_TOOLTIP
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
        assert panel.remove_btn.toolTip() == "Cannot modify completed galleries"

    def test_completed_gallery_refuses_replace(self, make_panel, gallery_item, temp_gallery_dir,
                                               source_dir, msgbox, trash):
        gallery_item.status = "completed"
        panel = make_panel()
        original_bytes = (temp_gallery_dir / "image_0.jpg").read_bytes()
        add_with_dialog(panel, [_write_jpeg(source_dir / "image_0.jpg", size=(4, 4))])

        msgbox.question.assert_not_called()
        msgbox.information.assert_called_once()
        text = msgbox.information.call_args[0][2]
        assert "Cannot modify completed galleries" in text and "image_0.jpg" in text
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
        assert "image_0.jpg: Cannot modify completed galleries, so it wasn't removed" in text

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

    def test_select_offline_link_follows_online_states(self, make_panel):
        panel = make_panel()
        link = panel.select_offline_link
        assert link.text() == "offline on image host (0)"
        assert not link.isHidden()
        assert not link.isEnabled()

        panel.set_online_states({'image_0.jpg': 'online', 'image_3.jpg': 'offline'})
        assert link.isEnabled()
        assert link.text() == "offline on image host (1)"
        QTest.mouseClick(link, Qt.MouseButton.LeftButton)
        assert [i.data(0, Qt.ItemDataRole.UserRole) for i in panel.file_list.selectedItems()] == ['image_3.jpg']

        panel.set_online_states({'image_0.jpg': 'online', 'image_3.jpg': 'not_checked'})
        assert not link.isEnabled()

    def test_select_offline_sits_next_to_select_invalid(self, make_panel):
        panel = make_panel()
        layout = panel.toolbar.layout()
        row_widgets = [layout.itemAt(j).widget() for j in range(layout.count())]
        at = row_widgets.index(panel.select_invalid_link)
        assert row_widgets[at + 1] is panel.select_offline_link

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

    def test_select_invalid_link_disabled_no_invalid(self, make_panel):
        panel = make_panel()
        assert not panel.select_invalid_link.isEnabled()
        assert panel.select_invalid_link.text() == "invalid (0)"

    def test_select_invalid_link_enabled_with_invalid(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Invalid")
        assert panel.select_invalid_link.isEnabled()
        assert panel.select_invalid_link.text() == "invalid (1)"


# The "Gallery Information" box (status, counts, source) is gone: the Overview tab covers it.


class TestHostColumns:
    """On image host and Uploaded columns"""

    def test_pending_row_shows_dash_in_host_columns(self, make_panel, source_dir):
        panel = make_panel()
        add_with_dialog(panel, [_write_jpeg(source_dir / "new.jpg")])
        item = row(panel, "new.jpg")
        assert item.text(COL_HOST) == "—"
        assert item.text(COL_UPLOADED) == "—"

    def test_online_states_shown_in_words(self, make_panel, gallery_item):
        gallery_item.uploaded_files = {"image_0.jpg", "image_1.jpg", "image_2.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_0.jpg': 'online', 'image_1.jpg': 'offline',
                                 'image_2.jpg': 'not_checked'})
        assert row(panel, "image_0.jpg").text(COL_HOST) == "● Online"
        assert row(panel, "image_1.jpg").text(COL_HOST) == "● Offline"
        assert row(panel, "image_2.jpg").text(COL_HOST) == "Not checked"
        assert row(panel, "image_0.jpg").text(COL_UPLOADED) == "Uploaded"
        assert row(panel, "image_3.jpg").text(COL_UPLOADED) == "Pending"

    def test_invalid_file_stays_visible_as_invalid(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Corrupted")
        item = row(panel, "image_0.jpg")
        assert item.text(COL_UPLOADED) == "Invalid"
        assert "Corrupted" in item.toolTip(0)

    def test_failed_upload_shown_as_failed(self, make_panel, gallery_item):
        gallery_item.failed_files = [("image_4.jpg", "Server said no")]
        panel = make_panel()
        assert row(panel, "image_4.jpg").text(COL_UPLOADED) == "Failed"


class TestFileDetails:
    """Side panel"""

    def test_show_file_details_valid_file(self, make_panel, temp_gallery_dir):
        panel = make_panel()
        select(panel, "image_0.jpg")
        details = panel.details_plain_text()
        assert "image_0.jpg" in details
        assert str(temp_gallery_dir / "image_0.jpg") in details
        assert "Problem" not in panel.detail_labels()

    def test_show_file_details_invalid_file(self, make_panel):
        panel = make_panel()
        panel.on_file_scanned("image_0.jpg", False, "Corrupted file")
        select(panel, "image_0.jpg")
        assert panel.detail_value("Problem") == "Corrupted file"

    def test_show_file_details_added_file_reads_source(self, make_panel, source_dir, qtbot):
        panel = make_panel()
        new_file = _write_jpeg(source_dir / "new_file.jpg")
        add_with_dialog(panel, [new_file])
        wait_scanned(qtbot, panel)
        select(panel, "new_file.jpg")
        assert panel.detail_value("Path") == str(new_file)
        assert panel.detail_value("Size") == format_binary_size(new_file.stat().st_size)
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
        assert panel.detail_value("Image") == 'https://imx.to/i/5q8wz3'
        assert panel.detail_value("Thumbnail") == 'https://imx.to/u/t/2026/11/20/5q8wz3.jpg'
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
        assert panel.summary_text() == f"File missing: {video}"
        assert panel.add_btn.toolTip() == panel_module.FILE_MISSING_TOOLTIP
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

    def test_toolbar_mockup(self, make_panel):
        panel = make_panel()
        layout = panel.toolbar.layout()
        widgets = [layout.itemAt(i).widget() for i in range(layout.count())
                   if layout.itemAt(i).widget() is not None and not layout.itemAt(i).widget().isHidden()]
        assert widgets == [panel.add_btn, panel.remove_btn, panel.select_label, panel.select_all_link,
                           panel.select_invalid_link, panel.select_offline_link, panel.summary_label]
        assert [panel.add_btn.text(), panel.remove_btn.text()] == ["Add files", "Remove"]
        assert panel.add_btn.property('galleryStyle') == 'b'
        assert panel.remove_btn.property('galleryStyle') == 'b'
        assert panel.select_label.text() == "Select:"
        assert panel.select_label.property('galleryStyle') == 'mut'
        assert [w.text() for w in (panel.select_all_link, panel.select_invalid_link, panel.select_offline_link)] \
            == ["all", "invalid (0)", "offline on image host (0)"]
        for link in (panel.select_all_link, panel.select_invalid_link, panel.select_offline_link):
            assert link.property('galleryStyle') == 'link'
        # A count of 0 is not clickable (the QSS shows a disabled link in text.secondary)
        assert panel.select_all_link.isEnabled()
        assert not panel.select_invalid_link.isEnabled()
        assert not panel.select_offline_link.isEnabled()
        QTest.mouseClick(panel.select_invalid_link, Qt.MouseButton.LeftButton)
        assert panel.file_list.selectedItems() == []
        # The summary takes the rest of the row, its text at the right end
        assert layout.stretch(layout.indexOf(panel.summary_label)) == 1
        assert panel.summary_label.document().defaultTextOption().alignment() & Qt.AlignmentFlag.AlignRight
        assert panel.summary_label.property('filesRole') == 'summary'
        assert panel.summary_label.value() == panel.summary_text()
        # 14 px in from the sides, 9 px top and bottom (the bottom border's pixel below that)
        margins = layout.contentsMargins()
        assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (14, 9, 14, 9 + 1)
        assert layout.spacing() == 8

    def test_select_all_link_selects_every_row(self, make_panel):
        panel = make_panel()
        QTest.mouseClick(panel.select_all_link, Qt.MouseButton.LeftButton)
        assert len(panel.file_list.selectedItems()) == 5

    def test_summary_texts(self, make_panel, gallery_item, temp_gallery_dir, tmp_path):
        names = [f"image_{i}.jpg" for i in range(5)]
        total = sum((temp_gallery_dir / n).stat().st_size for n in names)
        gallery_item.uploaded_files = set(names)
        panel = make_panel()
        assert panel.summary_text() == f"5 images, {format_binary_size(total, 1)}, all uploaded"
        assert panel.summary_label.value() == panel.summary_text()

        gallery_item.uploaded_files = set(names[:2])
        panel.set_image_links([])  # a refresh
        assert panel.summary_text() == "2 of 5 uploaded"
        assert panel.summary_label.value() == "2 of 5 uploaded"

        missing = tmp_path / "gone"
        gallery_item.path = str(missing)
        moved = make_panel(path=missing)
        moved.set_image_links(RECORDED)
        assert moved.summary_text() == f"Folder missing: {missing}. Showing the 2 images recorded at upload."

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

    def test_name_cell_swatch_and_cover_badge(self, qtbot, make_panel, gallery_item, temp_gallery_dir, tmp_path):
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
        assert row(panel, "image_2.jpg").data(COL_NAME, COVER_ROLE) is True
        assert not row(panel, "image_0.jpg").data(COL_NAME, COVER_ROLE)
        assert panel.file_list.itemDelegate() is panel._cell_delegate

        missing = tmp_path / "gone"
        gallery_item.path = str(missing)
        moved = make_panel(path=missing)
        moved.set_image_links(RECORDED)
        assert moved.is_scanning() is False
        assert row(moved, 'a_001.jpg').data(COL_NAME, SWATCH_ROLE) is None

    def test_rows_are_26_px_with_a_1_px_divider(self, make_panel):
        panel = make_panel()
        assert panel.file_list.sizeHintForRow(0) == 27

    def test_dimensions_use_times_sign(self, make_panel, tmp_path, gallery_item):
        gallery = tmp_path / "big"
        gallery.mkdir()
        _write_jpeg(gallery / "a.jpg", size=(40, 30))
        gallery_item.path = str(gallery)
        panel = make_panel(path=gallery)
        assert row(panel, "a.jpg").text(COL_DIMS) == "40 × 30"
        select(panel, "a.jpg")
        assert panel.detail_value("Dimensions") == "40 × 30"

    def test_uploaded_column_time_or_state(self, make_panel, gallery_item):
        from datetime import datetime
        from src.gui.theme_manager import get_online_status_colors
        gallery_item.failed_files = [("image_3.jpg", "Server said no")]
        panel = make_panel()
        ts = int(datetime(2026, 11, 20, 13, 57).timestamp())
        panel.set_image_links([('image_0.jpg', {'image_url': 'u0', 'uploaded_ts': ts}),
                               ('image_1.jpg', {'image_url': 'u1'})])
        panel.on_file_scanned("image_4.jpg", False, "Corrupted")
        offline = get_online_status_colors()['offline']
        assert row(panel, "image_0.jpg").text(COL_UPLOADED) == "20 Nov 13:57"
        assert row(panel, "image_1.jpg").text(COL_UPLOADED) == "Uploaded"
        assert row(panel, "image_2.jpg").text(COL_UPLOADED) == "Pending"
        failed, invalid = row(panel, "image_3.jpg"), row(panel, "image_4.jpg")
        assert failed.text(COL_UPLOADED) == "Failed"
        assert failed.foreground(COL_UPLOADED).color() == offline
        assert invalid.text(COL_UPLOADED) == "Invalid"
        assert invalid.foreground(COL_UPLOADED).color() == offline
        # "invalid (N)" counts the Invalid and the Failed rows
        assert panel.select_invalid_link.text() == "invalid (2)"

    def test_host_column_not_checked_is_secondary(self, make_panel, gallery_item):
        from src.gui.theme_manager import get_color_token, get_online_status_colors
        gallery_item.uploaded_files = {"image_0.jpg", "image_1.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_0.jpg': 'online', 'image_1.jpg': 'not_checked'})
        online, not_checked = row(panel, "image_0.jpg"), row(panel, "image_1.jpg")
        assert online.foreground(COL_HOST).color() == get_online_status_colors()['online']
        assert not_checked.text(COL_HOST) == "Not checked"
        assert not_checked.foreground(COL_HOST).color() == get_color_token('text.secondary')

    def test_details_grid_mockup(self, make_panel, gallery_item, temp_gallery_dir, tmp_path, source_dir):
        gallery_item.failed_files = [("image_3.jpg", "Server said no")]
        panel = make_panel()
        assert panel.preview_box.height() == 210 or panel.preview_box.minimumHeight() == 210
        assert panel.preview_box.maximumHeight() == 210
        assert panel.preview_box.radius() == 6
        panel.set_image_links([('image_0.jpg', {'image_url': 'https://imx.to/i/aaa',
                                                'thumb_url': 'https://imx.to/u/t/aaa.jpg'})])
        select(panel, "image_0.jpg")
        assert panel.name_label.value() == "image_0.jpg"
        assert panel.name_label.property('filesRole') == 'name'
        assert panel.detail_labels() == ["Path", "Dimensions", "Size", "Image", "Thumbnail"]
        assert panel.detail_value("Path") == str(temp_gallery_dir / "image_0.jpg")
        assert panel.detail_value("Image") == 'https://imx.to/i/aaa'
        assert [panel.cover_btn.text(), panel.copy_link_btn.text(), panel.open_btn.text()] == \
            ["Set as cover", "⧉", "↗"]
        assert not panel.show_folder_btn.icon().isNull()  # 📂, drawn as an icon
        assert panel.cover_btn.property('galleryStyle') == 'b'
        assert [b.toolTip() for b in (panel.copy_link_btn, panel.open_btn, panel.show_folder_btn)] == \
            ["Copy image link", "Open", "Show in folder"]
        assert not panel.note_label.isVisibleTo(panel)

        # A problem row only for an invalid or failed file
        select(panel, "image_3.jpg")
        assert panel.detail_labels() == ["Path", "Dimensions", "Size", "Image", "Thumbnail", "Problem"]
        assert panel.detail_value("Problem") == "Server said no"

        # A pending add: the note, muted, under the grid
        add_with_dialog(panel, [_write_jpeg(source_dir / "new.jpg")])
        select(panel, "new.jpg")
        assert panel.note_label.isVisibleTo(panel)
        assert panel.note_label.property('galleryStyle') == 'mut'
        assert "copied into the gallery" in panel.note_label.text()

        missing = tmp_path / "gone"
        gallery_item.path = str(missing)
        moved = make_panel(path=missing)
        moved.set_image_links(RECORDED)
        select(moved, 'a_001.jpg')
        assert not moved.preview_box.has_image()
        assert moved.preview_box.text() == "No preview, the folder is missing"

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
        from PyQt6.QtGui import QColor, QImage, QPainter
        from src.gui.widgets.gallery_style import paint_rounded_pixmap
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
            paint_rounded_pixmap(painter, QRectF(0, 0, 26, 18), swatch, 3)
            painter.end()
            sample = lambda x, y: target.pixelColor(x * ratio, y * ratio).name()  # noqa: E731
            # Tiled 2 x 2, x 10 would be the first tile's blue half and x 16 the second tile's red
            assert sample(4, 9) == sample(10, 9) == '#ff0000', ratio
            assert sample(16, 9) == sample(22, 9) == '#0000ff', ratio

    def test_paths_show_native_separators(self, make_panel, tmp_path, gallery_item):
        """877 galleries store "/" paths: the Path value and the missing-folder summary show "\\"."""
        gallery = tmp_path / "slashed"
        gallery.mkdir()
        _write_jpeg(gallery / "a.jpg")
        forward = str(gallery).replace('\\', '/')
        gallery_item.path = forward
        panel = make_panel(path=forward)
        select(panel, "a.jpg")
        assert panel.detail_value("Path") == os.path.normpath(os.path.join(forward, "a.jpg"))
        assert panel._path_for("a.jpg") == os.path.join(forward, "a.jpg")  # the file is read as stored

        gone = str(tmp_path / "gone").replace('\\', '/')
        gallery_item.path = gone
        moved = make_panel(path=gone)
        assert moved.summary_text() == f"Folder missing: {os.path.normpath(gone)}"
        if os.sep == '\\':
            assert '/' not in moved.summary_text()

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
        assert panel.file_list.sizeHintForRow(rows["a.jpg"]) == 27  # a one-line row: 26 and its divider
        long_index = panel.file_list.indexFromItem(row(panel, long_name))
        tall = panel.file_list.visualRect(long_index).height()
        assert tall > 27
        # Every character is laid out, over more than one line
        delegate = panel._cell_delegate
        font = panel.file_list.font()
        layout = delegate._layout(long_name, font, delegate._name_width(
            long_index, font, panel.file_list.header().sectionSize(0)))
        lines = [layout.lineAt(i) for i in range(layout.lineCount())]
        assert len(lines) > 1
        assert "".join(long_name[ln.textStart():ln.textStart() + ln.textLength()] for ln in lines) == long_name
        # A wider Name column re-lays the rows out: the name fits on fewer lines
        panel.resize(1600, 400)
        qtbot.waitUntil(lambda: panel.file_list.visualRect(long_index).height() < tall, timeout=2000)

    def test_folder_button_is_an_icon_greyed_when_disabled(self, make_panel):
        from PyQt6.QtGui import QIcon
        panel = make_panel(load=False)
        icon = panel.show_folder_btn.icon()
        assert panel.show_folder_btn.text() == ""
        normal = icon.pixmap(24, 24, QIcon.Mode.Normal).toImage()
        disabled = icon.pixmap(24, 24, QIcon.Mode.Disabled).toImage()
        assert normal != disabled

    def test_painting_reads_no_theme_tokens(self, qtbot, make_panel, gallery_item, temp_gallery_dir):
        """Reading a token asks the settings for the theme: once per refresh, never per paint."""
        gallery_item.cover_source_path = str(temp_gallery_dir / "image_0.jpg")
        gallery_item.uploaded_files = {"image_1.jpg"}
        panel = make_panel()
        panel.set_online_states({'image_1.jpg': 'not_checked'})
        panel.show()
        qtbot.waitExposed(panel)
        with patch.object(panel_module, 'get_color_token') as token:
            panel.file_list.viewport().grab()
            panel._update_row("image_1.jpg")
        token.assert_not_called()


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


if __name__ == '__main__':
    pytest.main([__file__, '-v', '--tb=short'])
