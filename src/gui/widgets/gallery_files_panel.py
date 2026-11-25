"""
Gallery Files Panel
The gallery Properties window's Files tab: lists the gallery's files, adds and
removes files, and shows each file's details. Changes wait for Apply: added
files are copied in then, and removed or replaced files go to the Recycle Bin.
"""

import html
import os
from typing import Dict, List, Mapping, Optional, Set

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QMessageBox,
    QFileDialog, QGroupBox, QSplitter, QTextBrowser, QTreeWidget,
    QTreeWidgetItem, QHeaderView, QAbstractItemView, QProgressBar, QApplication,
)
from PyQt6.QtCore import Qt, QFile, QThread, QThreadPool, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent, QImage, QImageReader, QPixmap

from src.core.constants import IMAGE_EXTENSIONS, QUEUE_STATE_COMPLETED
from src.gui.theme_manager import get_online_status_colors
from src.processing.tasks import BackgroundTask
from src.storage.gallery_management import copy_files_into_gallery
from src.utils.file_sort import explorer_sort
from src.utils.format_utils import format_binary_size
from src.utils.logger import log

COL_NAME, COL_DIMS, COL_SIZE, COL_HOST, COL_UPLOADED = range(5)
COLUMN_HEADERS = ["Name", "Dimensions", "Size", "On image host", "Uploaded"]
DASH = "—"
COMPLETED_TOOLTIP = "Cannot modify completed galleries"
FOLDER_MISSING_TOOLTIP = "The gallery's folder is missing"
PREVIEW_SIZE = 240

_STATE_LABELS = {'online': "Online", 'offline': "Offline", 'not_checked': "Not checked"}
_STATE_COLOR_KEYS = {'online': 'online', 'offline': 'offline', 'not_checked': 'partial'}


class FileScanner(QThread):
    """Background thread that checks each file is a readable image.

    Takes a mapping of filename to full path, so a file waiting to be added is
    read at its source.
    """
    progress = pyqtSignal(int, int)  # current, total
    file_info = pyqtSignal(str, int, int, int)  # filename, size_bytes (-1 if missing), width, height (0 if unknown)
    file_scanned = pyqtSignal(str, bool, str)  # filename, is_valid, error_msg

    def __init__(self, files: Mapping[str, str]):
        super().__init__()
        self.files: Dict[str, str] = dict(files)
        self._stop = False

    def run(self):
        """Scan files for validity using PIL"""
        from PIL import Image

        total = len(self.files)
        for i, (filename, filepath) in enumerate(self.files.items()):
            if self._stop:
                break

            is_valid = True
            error_msg = ""
            size_bytes = -1
            width = height = 0
            try:
                if not os.path.exists(filepath):
                    is_valid = False
                    error_msg = "File not found"
                else:
                    size_bytes = os.path.getsize(filepath)
                    if not filename.lower().endswith(IMAGE_EXTENSIONS):
                        is_valid = False
                        error_msg = "Not an image file"
                    else:
                        try:
                            with Image.open(filepath) as img:
                                _ = img.format  # Ensure format is identified
                                width, height = img.size
                        except Exception as pil_error:
                            is_valid = False
                            error_msg = f"Invalid or corrupt image: {pil_error}"
            except Exception as e:
                is_valid = False
                error_msg = str(e)

            self.file_info.emit(filename, int(size_bytes), int(width), int(height))
            self.file_scanned.emit(filename, is_valid, error_msg)
            self.progress.emit(i + 1, total)

    def stop(self):
        self._stop = True


# How long halting a scan waits for the scanner to finish its current file
SCANNER_WAIT_MS = 2000

# Scanners halted while still inside a read. Holding them here keeps each
# QThread from being destroyed while it runs; each leaves once its thread ends.
_RETIRED_SCANNERS: Set[FileScanner] = set()


def _retire_scanner(scanner: FileScanner) -> None:
    _RETIRED_SCANNERS.add(scanner)
    scanner.finished.connect(lambda: _forget_retired_scanner(scanner))
    if not scanner.isRunning():  # it ended before the connection was made
        _forget_retired_scanner(scanner)


def _forget_retired_scanner(scanner: FileScanner) -> None:
    if scanner not in _RETIRED_SCANNERS:
        return
    scanner.wait()  # 'finished' is emitted just before the thread really ends
    try:
        scanner.finished.disconnect()  # also lets go of the lambda holding the scanner
    except (RuntimeError, TypeError):
        pass
    _RETIRED_SCANNERS.discard(scanner)


def read_scaled_image(path: str, max_side: int) -> QImage:
    """Read an image scaled to fit max_side x max_side (runs on a pool thread)."""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and (size.width() > max_side or size.height() > max_side):
        reader.setScaledSize(size.scaled(max_side, max_side, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


class GalleryFilesPanel(QWidget):
    """Files of one gallery, with changes held until apply_changes()."""

    pending_changed = pyqtSignal(bool)
    changes_applied = pyqtSignal()
    cover_requested = pyqtSignal(str)  # full path of the file to use as the cover
    preview_sheet_requested = pyqtSignal()

    def __init__(self, gallery_path: str, queue_manager, parent=None):
        super().__init__(parent)
        self.gallery_path = gallery_path
        self.queue_manager = queue_manager
        self.gallery_item = queue_manager.get_item(gallery_path)

        self.scanner: Optional[FileScanner] = None
        self._scan_backlog: Dict[str, str] = {}

        # Files on disk when listed, and the changes waiting for Apply
        self.original_files: Set[str] = set()
        self.removed_files: Set[str] = set()
        self.added_files: Dict[str, str] = {}  # filename -> source path
        self.file_status: Dict[str, tuple[bool, str]] = {}  # filename -> (is_valid, error_msg)
        self._sizes: Dict[str, int] = {}
        self._dims: Dict[str, tuple[int, int]] = {}
        self._rows: Dict[str, QTreeWidgetItem] = {}

        # Pushed in by the window
        self._online_states: Dict[str, str] = {}
        self._image_links: Dict[str, dict] = {}

        self._editable = True
        self._lock_reason = ''
        self._folder_ok = False
        # set by load(): the folder is gone, so the rows are the images recorded at upload
        self._folder_missing = False
        self._is_video = False  # set by load(): a single video file, not a folder
        self._last_pending = False
        self._colors = get_online_status_colors()

        self._preview_pool = QThreadPool(self)
        self._preview_pool.setMaxThreadCount(1)
        self._preview_gen = 0
        self._preview_signals = None  # keeps the running task's signals alive

        self.setup_ui()

    # ----------------------------------------------------------------- UI

    @property
    def _is_completed(self) -> bool:
        return getattr(self.gallery_item, 'status', None) == QUEUE_STATE_COMPLETED

    def setup_ui(self):
        """Build the widgets; nothing is read from disk here."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.notice_label = QLabel()
        self.notice_label.setProperty("class", "status-warning")
        self.notice_label.setWordWrap(True)
        self.notice_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice_label.setVisible(False)
        layout.addWidget(self.notice_label)

        scan_row = QHBoxLayout()
        self.scan_label = QLabel("Scanning files")
        self.scan_label.setProperty("class", "status-muted")
        self.scan_progress = QProgressBar()
        self.scan_progress.setTextVisible(True)
        scan_row.addWidget(self.scan_label)
        scan_row.addWidget(self.scan_progress, 1)
        self.scan_label.setVisible(False)
        self.scan_progress.setVisible(False)
        layout.addLayout(scan_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left side - file list
        left_widget = QGroupBox("Files")
        left_layout = QVBoxLayout()

        self.file_list = QTreeWidget()
        self.file_list.setHeaderLabels(COLUMN_HEADERS)
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_list.setRootIsDecorated(False)
        self.file_list.setAlternatingRowColors(True)
        self.file_list.itemSelectionChanged.connect(self.on_selection_changed)
        self.file_list.setAcceptDrops(True)
        self.file_list.dragEnterEvent = self.dragEnterEvent
        self.file_list.dragMoveEvent = self.dragMoveEvent
        self.file_list.dropEvent = self.dropEvent
        header = self.file_list.header()
        if header:
            header.setStretchLastSection(False)
            header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
            for col in (COL_DIMS, COL_SIZE, COL_HOST, COL_UPLOADED):
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        left_layout.addWidget(self.file_list)

        button_layout = QHBoxLayout()
        self.add_btn = QPushButton("Add Files...")
        self.add_btn.clicked.connect(self.add_files)
        button_layout.addWidget(self.add_btn)

        self.remove_btn = QPushButton("Remove Selected")
        self.remove_btn.clicked.connect(self.remove_selected)
        self.remove_btn.setEnabled(False)
        button_layout.addWidget(self.remove_btn)

        self.select_all_btn = QPushButton("Select All")
        self.select_all_btn.clicked.connect(self.select_all)
        button_layout.addWidget(self.select_all_btn)

        self.select_invalid_btn = QPushButton("Select Invalid")
        self.select_invalid_btn.clicked.connect(self.select_invalid)
        self.select_invalid_btn.setEnabled(False)
        button_layout.addWidget(self.select_invalid_btn)

        self.select_offline_btn = QPushButton("Select Offline")
        self.select_offline_btn.clicked.connect(self.select_offline)
        self.select_offline_btn.setEnabled(False)
        button_layout.addWidget(self.select_offline_btn)

        self.preview_sheet_btn = QPushButton("Preview screenshot sheet")
        self.preview_sheet_btn.clicked.connect(self.preview_sheet_requested.emit)
        self.preview_sheet_btn.setVisible(False)
        button_layout.addWidget(self.preview_sheet_btn)

        left_layout.addLayout(button_layout)
        left_widget.setLayout(left_layout)
        splitter.addWidget(left_widget)

        # Right side - preview and details
        right_widget = QGroupBox("Details")
        right_layout = QVBoxLayout()

        self.preview_label = QLabel()
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumHeight(PREVIEW_SIZE // 2)
        right_layout.addWidget(self.preview_label)

        self.details_text = QTextBrowser()
        self.details_text.setOpenExternalLinks(True)
        right_layout.addWidget(self.details_text, 1)

        actions = QHBoxLayout()
        self.cover_btn = QPushButton("Set as cover")
        self.cover_btn.clicked.connect(self._request_cover)
        self.copy_link_btn = QPushButton("Copy link")
        self.copy_link_btn.clicked.connect(self._copy_link)
        self.open_btn = QPushButton("Open")
        self.open_btn.clicked.connect(self._open_file)
        self.show_folder_btn = QPushButton("Show in folder")
        self.show_folder_btn.clicked.connect(self._show_in_folder)
        for btn in (self.cover_btn, self.copy_link_btn, self.open_btn, self.show_folder_btn):
            btn.setEnabled(False)
            actions.addWidget(btn)
        right_layout.addLayout(actions)

        right_widget.setLayout(right_layout)
        splitter.addWidget(right_widget)

        splitter.setSizes([500, 300])
        layout.addWidget(splitter, 1)

        self._update_edit_buttons()

    # ------------------------------------------------------------- loading

    def load(self) -> None:
        """List the gallery's files and scan them in the background."""
        self._halt_scanning()
        self.file_list.clear()
        self._rows.clear()
        self.original_files.clear()
        self.removed_files.clear()
        self.added_files.clear()
        self.file_status.clear()
        self._sizes.clear()
        self._dims.clear()
        self.gallery_item = self.queue_manager.get_item(self.gallery_path)
        self._colors = get_online_status_colors()
        self.notice_label.setVisible(False)
        self._folder_ok = False
        self._folder_missing = False

        is_video = (getattr(self.gallery_item, 'media_type', 'image') == 'video'
                    and os.path.isfile(self.gallery_path))
        self._is_video = is_video
        self.add_btn.setVisible(not is_video)
        self.remove_btn.setVisible(not is_video)
        self.preview_sheet_btn.setVisible(is_video)

        if not os.path.exists(self.gallery_path):
            self._folder_missing = True
            self._list_recorded_images()
        elif is_video:
            self._folder_ok = True
            self._load_video()
        else:
            try:
                names = [n for n in os.listdir(self.gallery_path)
                         if n.lower().endswith(IMAGE_EXTENSIONS)
                         and os.path.isfile(os.path.join(self.gallery_path, n))]
            except OSError as e:
                self._show_notice(f"Couldn't read this gallery's folder: {self.gallery_path} ({e})")
            else:
                self._folder_ok = True
                ordered = explorer_sort(names)
                for name in ordered:
                    self.original_files.add(name)
                    self._update_row(name)
                self._scan({n: self._path_for(n) for n in ordered})

        self._update_edit_buttons()
        self.update_button_states()
        self._emit_pending()

    def _show_notice(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_label.setVisible(True)

    def _list_recorded_images(self) -> None:
        """With the folder gone, list the images recorded when the gallery was uploaded.

        The rows follow the window's latest snapshot (set_image_links) and are
        read-only: there is no file on disk to open, remove or make the cover.
        """
        for name in [n for n in self._rows if n not in self._image_links]:
            self.original_files.discard(name)
            self._drop_row(name)
        for name in explorer_sort(list(self._image_links)):
            data = self._image_links[name]
            self.original_files.add(name)
            try:
                size = int(data.get('size_bytes') or 0)
                width, height = int(data.get('width') or 0), int(data.get('height') or 0)
            except (TypeError, ValueError):
                size = width = height = 0
            if size > 0:
                self._sizes[name] = size
            if width > 0 and height > 0:
                self._dims[name] = (width, height)
            self._update_row(name)

        self._show_notice(self.summary_text())

    def folder_missing(self) -> bool:
        """True when the gallery's folder is gone and the rows are the recorded images."""
        return self._folder_missing

    def summary_text(self) -> str:
        """One line about the folder's state, empty while the folder is there."""
        if not self._folder_missing:
            return ""
        text = f"Folder missing: {self.gallery_path}"
        count = len(self._image_links)
        if count:
            noun = "image" if count == 1 else "images"
            text += f". Showing the {count} {noun} recorded at upload."
        return text

    def _load_video(self) -> None:
        """A single video file: one row, no scan."""
        name = os.path.basename(self.gallery_path)
        self.original_files.add(name)
        try:
            self._sizes[name] = os.path.getsize(self.gallery_path)
        except OSError:
            pass
        meta = getattr(self.gallery_item, 'video_metadata', None) or {}
        try:
            w, h = int(meta.get('width') or 0), int(meta.get('height') or 0)
            if w and h:
                self._dims[name] = (w, h)
        except (TypeError, ValueError, AttributeError):
            pass
        self._update_row(name)

    def _path_for(self, filename: str) -> str:
        """Full path a row reads from: the source for a pending add."""
        if self._is_video:
            return self.gallery_path
        if filename in self.added_files:
            return self.added_files[filename]
        return os.path.join(self.gallery_path, filename)

    # ------------------------------------------------------------ scanning

    def is_scanning(self) -> bool:
        return self.scanner is not None or bool(self._scan_backlog)

    def _scan(self, files: Mapping[str, str]) -> None:
        """Scan files; while a scan runs they wait in one batch behind it."""
        if not files:
            return
        if self.scanner is not None:
            self._scan_backlog.update(files)
            return
        self._start_scanner(dict(files))

    def _start_scanner(self, files: Dict[str, str]) -> None:
        self.scanner = FileScanner(files)
        self.scanner.file_info.connect(self._on_file_info)
        self.scanner.file_scanned.connect(self.on_file_scanned)
        self.scanner.progress.connect(self._on_scan_progress)
        self.scanner.finished.connect(self._on_scan_finished)
        self.scan_progress.setRange(0, len(files))
        self.scan_progress.setValue(0)
        self.scan_label.setVisible(True)
        self.scan_progress.setVisible(True)
        self.scanner.start()

    def _from_old_scanner(self) -> bool:
        """True in a slot run for a scanner that was halted: its results are ignored."""
        sender = self.sender()
        return isinstance(sender, QThread) and sender is not self.scanner

    def _on_scan_progress(self, current: int, total: int) -> None:
        if self._from_old_scanner():
            return
        self.scan_progress.setValue(current)

    @pyqtSlot()
    def _on_scan_finished(self) -> None:
        """A scanner thread ended: start the queued batch, if any."""
        finished = self.sender()
        if finished is None or finished is not self.scanner:
            return  # a scanner already halted and released
        self._release_scanner(finished)
        self.scanner = None
        if self._scan_backlog:
            batch, self._scan_backlog = self._scan_backlog, {}
            self._start_scanner(batch)
        else:
            self.scan_label.setVisible(False)
            self.scan_progress.setVisible(False)

    @staticmethod
    def _release_scanner(scanner: FileScanner) -> None:
        """Drop a scanner's signals and ask it to stop; never terminate() it.

        Terminating a thread inside Python or PIL can hang or crash the app.
        The scanner checks its stop flag between files, so the bounded wait
        normally sees it end; one still inside a read is kept alive until its
        thread ends, its results ignored.
        """
        for sig in (scanner.file_info, scanner.file_scanned, scanner.progress, scanner.finished):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        if scanner.isRunning():
            scanner.stop()
            scanner.wait(SCANNER_WAIT_MS)
        if scanner.isRunning():
            _retire_scanner(scanner)
        else:
            scanner.wait()

    def _halt_scanning(self) -> None:
        """Stop the running scan and drop the queued batch."""
        self._scan_backlog.clear()
        if self.scanner is not None:
            self._release_scanner(self.scanner)
            self.scanner = None
        self.scan_label.setVisible(False)
        self.scan_progress.setVisible(False)

    def _on_file_info(self, filename: str, size_bytes: int, width: int, height: int) -> None:
        if filename not in self._rows or self._from_old_scanner():
            return
        if size_bytes >= 0:
            self._sizes[filename] = size_bytes
        else:
            self._sizes.pop(filename, None)
        if width and height:
            self._dims[filename] = (width, height)
        else:
            self._dims.pop(filename, None)

    def on_file_scanned(self, filename: str, is_valid: bool, error_msg: str):
        """Handle a file scan result"""
        if filename not in self._rows or self._from_old_scanner():
            return  # dropped while it was being scanned, or from a halted scan
        self.file_status[filename] = (is_valid, error_msg)
        self._update_row(filename)
        self.update_button_states()
        if self._selected_names() == [filename]:
            self.show_file_details(filename)

    def shutdown(self) -> None:
        """Stop background work. The window calls this whenever it closes."""
        self._halt_scanning()
        self._preview_gen += 1
        self._preview_pool.clear()
        self._preview_pool.waitForDone(2000)

    # --------------------------------------------------------------- rows

    def _upload_status(self, filename: str):
        """('uploaded' | 'failed' | 'pending', error or None) from the gallery item."""
        item = self.gallery_item
        failed_files = getattr(item, 'failed_files', None) if item else None
        if isinstance(failed_files, list):
            for entry in failed_files:
                if isinstance(entry, (list, tuple)) and len(entry) >= 2 and entry[0] == filename:
                    return 'failed', entry[1]
        uploaded = getattr(item, 'uploaded_files', None) if item else None
        if isinstance(uploaded, (set, list, frozenset)) and filename in uploaded:
            return 'uploaded', None
        if filename in self._image_links:
            return 'uploaded', None
        return 'pending', None

    def _file_dims(self, filename: str):
        if filename in self._dims:
            return self._dims[filename]
        if filename in self.added_files:
            return None
        dims = getattr(self.gallery_item, 'file_dimensions', None) if self.gallery_item else None
        if isinstance(dims, dict) and filename in dims:
            d = dims[filename]
            if isinstance(d, (list, tuple)) and len(d) >= 2:
                try:
                    return int(d[0]), int(d[1])
                except (TypeError, ValueError):
                    return None
        return None

    def _update_row(self, filename: str) -> None:
        """Create or refresh a row from the panel's state."""
        item = self._rows.get(filename)
        if item is None:
            item = QTreeWidgetItem([""] * len(COLUMN_HEADERS))
            item.setData(COL_NAME, Qt.ItemDataRole.UserRole, filename)
            item.setTextAlignment(COL_SIZE, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.file_list.addTopLevelItem(item)
            self._rows[filename] = item

        pending = filename in self.added_files
        removed = filename in self.removed_files
        scanned = self.file_status.get(filename)
        is_valid = scanned[0] if scanned else True
        error_msg = scanned[1] if scanned else ""
        upload_status, upload_error = self._upload_status(filename)

        dims = self._file_dims(filename)
        size_bytes = self._sizes.get(filename)

        item.setText(COL_NAME, f"{filename} (new)" if pending else filename)
        item.setText(COL_DIMS, f"{dims[0]} x {dims[1]}" if dims else "")
        item.setText(COL_SIZE, format_binary_size(size_bytes) if size_bytes is not None else "")

        # On image host
        host_key = None
        if pending or self._is_video:
            host_text = DASH
        else:
            state = self._online_states.get(filename)
            if state is None and upload_status == 'uploaded':
                state = 'not_checked'
            if state in _STATE_LABELS:
                host_text = _STATE_LABELS[state]
                host_key = _STATE_COLOR_KEYS[state]
            else:
                host_text = DASH
        item.setText(COL_HOST, host_text)
        self._set_foreground(item, COL_HOST, host_key)

        # Uploaded
        bad = False
        style = self.style()
        icon = style.StandardPixmap.SP_DialogApplyButton if style is not None else None
        if pending or self._is_video:
            uploaded_text = DASH
            tooltip = "Added: copied into the gallery when you click Apply" if pending else ""
            if style is not None:
                icon = style.StandardPixmap.SP_FileDialogNewFolder if pending else icon
        elif not is_valid:
            uploaded_text, tooltip, bad = "Invalid", f"Invalid: {error_msg}", True
            if style is not None:
                icon = style.StandardPixmap.SP_DialogCancelButton
        elif upload_status == 'failed':
            uploaded_text, tooltip, bad = "Failed", f"Upload failed: {upload_error or 'unknown error'}", True
            if style is not None:
                icon = style.StandardPixmap.SP_DialogCancelButton
        elif upload_status == 'uploaded':
            uploaded_text, tooltip = "Uploaded", "Uploaded successfully"
        else:
            uploaded_text, tooltip = "Pending", "Not uploaded yet"
            if style is not None:
                icon = style.StandardPixmap.SP_ArrowRight
        if removed:
            tooltip = "Removed: goes to the Recycle Bin when you click Apply"
        item.setText(COL_UPLOADED, uploaded_text)
        item.setToolTip(COL_NAME, tooltip)
        item.setToolTip(COL_UPLOADED, tooltip)
        self._set_foreground(item, COL_NAME, 'offline' if bad else None)
        self._set_foreground(item, COL_UPLOADED, 'offline' if bad else None)
        if style is not None and icon is not None:
            item.setIcon(COL_NAME, style.standardIcon(icon))

        for col in range(len(COLUMN_HEADERS)):
            font = item.font(col)
            font.setStrikeOut(removed)
            item.setFont(col, font)

    def _set_foreground(self, item: QTreeWidgetItem, col: int, color_key: Optional[str]) -> None:
        if color_key:
            item.setForeground(col, self._colors[color_key])
        else:
            item.setData(col, Qt.ItemDataRole.ForegroundRole, None)

    def _drop_row(self, filename: str) -> None:
        item = self._rows.pop(filename, None)
        if item is not None:
            idx = self.file_list.indexOfTopLevelItem(item)
            if idx >= 0:
                self.file_list.takeTopLevelItem(idx)
        self.file_status.pop(filename, None)
        self._sizes.pop(filename, None)
        self._dims.pop(filename, None)

    def _refresh_all_rows(self) -> None:
        self._colors = get_online_status_colors()
        for filename in list(self._rows):
            self._update_row(filename)
        self.update_button_states()
        self._update_action_buttons()
        single = self._single_selected()
        if single is not None:
            self.show_file_details(single)

    # -------------------------------------------------- data from the window

    def set_online_states(self, states: Dict[str, str]) -> None:
        """Per-image state on the image host: 'online', 'offline' or 'not_checked'."""
        self._online_states = dict(states or {})
        self._refresh_all_rows()

    def set_image_links(self, images: List[tuple]) -> None:
        """[(filename, {'image_url', 'thumb_url', ...}), ...] for the uploaded images."""
        links: Dict[str, dict] = {}
        for entry in images or []:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2 and isinstance(entry[1], dict):
                links[entry[0]] = entry[1]
        self._image_links = links
        if self._folder_missing:
            self._list_recorded_images()
        self._refresh_all_rows()

    # ------------------------------------------------------ pending changes

    def has_pending_changes(self) -> bool:
        return bool(self.added_files or self.removed_files)

    def _emit_pending(self) -> None:
        pending = self.has_pending_changes()
        if pending != self._last_pending:
            self._last_pending = pending
            self.pending_changed.emit(pending)

    def add_files(self):
        """Pick files to add to the gallery"""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Images to Add",
            "",
            "Images (*.jpg *.jpeg *.png *.gif);;All Files (*.*)"
        )
        if files:
            self.add_paths(files)

    def add_paths(self, paths: List[str]) -> None:
        """Queue files to be copied in on Apply (Add Files and drop-in)."""
        if not self._can_edit():
            return
        batch: Dict[str, str] = {}
        refused: List[str] = []
        for source in paths:
            filename = os.path.basename(source)
            dest = os.path.join(self.gallery_path, filename)
            if os.path.normcase(os.path.abspath(source)) == os.path.normcase(os.path.abspath(dest)):
                continue  # already this gallery's file
            if self._is_completed and filename in self.original_files:
                refused.append(filename)  # replacing an uploaded file would desync the gallery
                continue
            if filename in self.original_files or filename in self.added_files or filename in batch:
                reply = QMessageBox.question(
                    self,
                    "File Exists",
                    f"{filename} already exists. Replace it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                if reply != QMessageBox.StandardButton.Yes:
                    continue
            batch[filename] = source

        if refused:
            QMessageBox.information(
                self,
                "Not Replaced",
                f"{COMPLETED_TOOLTIP}, so these files weren't replaced:\n" + "\n".join(refused)
            )
        if not batch:
            return
        for filename, source in batch.items():
            self.removed_files.discard(filename)
            self.added_files[filename] = source
            self.file_status.pop(filename, None)
            self._sizes.pop(filename, None)
            self._dims.pop(filename, None)
            self._update_row(filename)
        self._scan(batch)
        self.update_button_states()
        self._emit_pending()
        self.on_selection_changed()

    def remove_selected(self):
        """Mark the selected files for removal (or drop selected pending adds)."""
        selected = self._selected_names()
        if not selected:
            return
        count = len(selected)
        reply = QMessageBox.question(
            self,
            "Confirm Removal",
            f"Remove {count} file(s) from the gallery?\n\n"
            "Removed files go to the Recycle Bin when you click Apply.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        can_remove_originals = self._can_edit() and not self._is_completed
        restore: Dict[str, str] = {}
        for filename in selected:
            if filename in self.added_files:
                del self.added_files[filename]
                if filename in self.original_files:
                    restore[filename] = self._forget_scan(filename)
                else:
                    self._drop_row(filename)
            elif filename in self.original_files and can_remove_originals:
                self.removed_files.add(filename)
                self._update_row(filename)
        self._scan(restore)
        self.update_button_states()
        self._emit_pending()
        self.on_selection_changed()

    def _forget_scan(self, filename: str) -> str:
        """An original row shows its own file again; returns the path to rescan."""
        self.file_status.pop(filename, None)
        self._sizes.pop(filename, None)
        self._dims.pop(filename, None)
        self._update_row(filename)
        return self._path_for(filename)

    def discard_changes(self) -> None:
        """Drop every pending change; nothing on disk is touched."""
        restore: Dict[str, str] = {}
        for filename in list(self.added_files):
            del self.added_files[filename]
            if filename in self.original_files:
                restore[filename] = self._forget_scan(filename)
            else:
                self._drop_row(filename)
        removed, self.removed_files = self.removed_files, set()
        for filename in removed:
            self._update_row(filename)
        self._scan(restore)
        self.update_button_states()
        self._emit_pending()
        self.on_selection_changed()

    def apply_changes(self) -> None:
        """Replace, copy in and trash files as queued, then rescan the gallery once."""
        if not self.has_pending_changes():
            return
        if not self._editable:
            # Locked (the gallery is uploading): the changes stay pending.
            log(f"Files of {self.gallery_path} are locked; changes not applied yet", level="info", category="ui")
            return
        if not os.path.isdir(self.gallery_path):
            # Moved or gone since it was listed: keep the changes, touch nothing.
            self._show_notice(f"This gallery's folder is missing: {self.gallery_path}")
            return
        # The gallery may have uploaded since the changes were made
        self.gallery_item = self.queue_manager.get_item(self.gallery_path) or self.gallery_item
        # The scanner holds each image open while it reads it; trashing an open
        # file fails on Windows. Unscanned rows are scanned again afterwards.
        self._halt_scanning()

        problems: List[str] = []
        changed = False

        to_copy: Dict[str, str] = {}
        replaced: Set[str] = set()
        for filename, source in list(self.added_files.items()):
            if filename in self.original_files:
                if self._is_completed:
                    problems.append(f"{filename}: {COMPLETED_TOOLTIP}, so it wasn't replaced")
                    del self.added_files[filename]
                    self._forget_scan(filename)
                    continue
                dest = os.path.join(self.gallery_path, filename)
                if os.path.exists(dest):
                    reason = self._move_to_trash(dest)
                    if reason:
                        problems.append(f"{filename}: the existing file {reason}, so it wasn't replaced")
                        del self.added_files[filename]
                        self._forget_scan(filename)
                        continue
                    changed = True
                    replaced.add(filename)
            to_copy[filename] = source

        if to_copy:
            copied, failures = copy_files_into_gallery(self.gallery_path, list(to_copy.values()))
            for filename in copied:
                self.added_files.pop(filename, None)
                self.original_files.add(filename)
                self._update_row(filename)
                changed = True
            for filename, error in failures:
                note = " (the file it replaces is in the Recycle Bin)" if filename in replaced else ""
                problems.append(f"{filename}: couldn't be copied into the gallery: {error}{note}")
                self.added_files.pop(filename, None)
                if filename in self.original_files and not os.path.exists(
                        os.path.join(self.gallery_path, filename)):
                    self.original_files.discard(filename)  # the old file is in the Recycle Bin
                if filename in self.original_files:
                    self._forget_scan(filename)
                else:
                    self._drop_row(filename)

        kept: List[str] = []
        for filename in sorted(self.removed_files):
            if self._is_completed:
                # Marked before the upload, which has since sent it: removing it now
                # would desync the completed gallery's counts.
                problems.append(f"{filename}: {COMPLETED_TOOLTIP}, so it wasn't removed")
                kept.append(filename)
                continue
            target = os.path.join(self.gallery_path, filename)
            if os.path.exists(target):
                reason = self._move_to_trash(target)
                if reason:
                    problems.append(f"{filename}: {reason}")
                    kept.append(filename)
                    continue
            self.original_files.discard(filename)
            self._drop_row(filename)
            changed = True
        self.removed_files = set()
        for filename in kept:
            self._update_row(filename)

        if changed:
            self.queue_manager.rescan_gallery_additive(self.gallery_path)
            self.changes_applied.emit()

        self._scan({n: self._path_for(n) for n in self._rows if n not in self.file_status})
        self.update_button_states()
        self._emit_pending()
        self.on_selection_changed()

        if problems:
            QMessageBox.warning(self, "Some changes weren't applied", "\n".join(problems))

    @staticmethod
    def _move_to_trash(path: str) -> Optional[str]:
        """Move one file to the Recycle Bin. Returns None when it went, else why not.

        Qt can report success while the shell cancelled the delete (a drive with
        no Recycle Bin), so the file must also be gone from its place.
        """
        ok, trash_path = QFile.moveToTrash(path)
        if not ok:
            return "couldn't be moved to the Recycle Bin (it may be open in another program)"
        if os.path.exists(path):
            return "couldn't be moved to the Recycle Bin (this drive may not have one); nothing was deleted"
        log(f"Moved {path} to the Recycle Bin ({trash_path})", level="info", category="ui")
        return None

    # -------------------------------------------------------- edit locking

    def set_editable(self, editable: bool, reason: str = '') -> None:
        """Lock or unlock Add and Remove (for example while the gallery uploads)."""
        self._editable = editable
        self._lock_reason = reason if not editable else ''
        self._update_edit_buttons()

    def _can_edit(self) -> bool:
        return self._editable and self._folder_ok and not self._is_video

    def _update_edit_buttons(self) -> None:
        can_edit = self._can_edit()
        self.add_btn.setEnabled(can_edit)
        if self._folder_missing:
            self.add_btn.setToolTip(FOLDER_MISSING_TOOLTIP)
        else:
            self.add_btn.setToolTip(self._lock_reason if not self._editable else "")
        self.file_list.setAcceptDrops(can_edit)

        selected = self._selected_names()
        only_pending = bool(selected) and all(n in self.added_files for n in selected)
        blocked_by_status = self._is_completed and not only_pending
        self.remove_btn.setEnabled(can_edit and bool(selected) and not blocked_by_status)
        if self._folder_missing:
            self.remove_btn.setToolTip(FOLDER_MISSING_TOOLTIP)
        elif not self._editable:
            self.remove_btn.setToolTip(self._lock_reason)
        elif self._is_completed:
            self.remove_btn.setToolTip("" if only_pending else COMPLETED_TOOLTIP)
        else:
            self.remove_btn.setToolTip("")

    def update_button_states(self):
        """Select Invalid: a file is invalid or failed to upload. Select Offline: the last check found one offline."""
        has_bad = any(not v for v, _ in self.file_status.values())
        if not has_bad:
            has_bad = any(self._upload_status(n)[0] == 'failed' for n in self._rows)
        self.select_invalid_btn.setEnabled(has_bad)
        self.select_offline_btn.setEnabled(any(
            n not in self.added_files and self._online_states.get(n) == 'offline' for n in self._rows))

    # ----------------------------------------------------------- selection

    def _selected_names(self) -> List[str]:
        names = []
        for item in self.file_list.selectedItems():
            name = item.data(COL_NAME, Qt.ItemDataRole.UserRole)
            if name is not None:
                names.append(name)
        return names

    def select_all(self):
        self.file_list.selectAll()

    def select_invalid(self):
        """Select invalid files and failed uploads"""
        self.file_list.clearSelection()
        for filename, item in self._rows.items():
            valid = self.file_status.get(filename, (True, ""))[0]
            if not valid or self._upload_status(filename)[0] == 'failed':
                item.setSelected(True)

    def select_offline(self) -> None:
        """Select the images the last check found offline."""
        self.file_list.clearSelection()
        first = None
        for filename, item in self._rows.items():
            if filename not in self.added_files and self._online_states.get(filename) == 'offline':
                item.setSelected(True)
                first = first or item
        if first is not None:
            self.file_list.scrollToItem(first)

    def select_file(self, name: str) -> bool:
        """Select the row of this file alone and scroll to it; False when it isn't listed.

        '' (or a name not listed) leaves nothing selected.
        """
        self.file_list.clearSelection()
        item = self._rows.get(name) if name else None
        if item is None:
            return False
        self.file_list.setCurrentItem(item)
        item.setSelected(True)
        self.file_list.scrollToItem(item)
        return True

    def _update_action_buttons(self) -> None:
        self._update_edit_buttons()
        single = self._single_selected()
        on_disk = single is not None and single not in self.added_files and not self._folder_missing
        self.cover_btn.setEnabled(on_disk and single not in self.removed_files and not self._is_video)
        self.copy_link_btn.setEnabled(bool(single and (self._image_links.get(single) or {}).get('image_url')))
        self.open_btn.setEnabled(single is not None and not self._folder_missing)
        self.show_folder_btn.setEnabled(single is not None and not self._folder_missing)
        why = FOLDER_MISSING_TOOLTIP if self._folder_missing else ""
        for btn in (self.cover_btn, self.open_btn, self.show_folder_btn):
            btn.setToolTip(why)

    def on_selection_changed(self):
        """Update buttons, details and preview for the selection"""
        selected = self._selected_names()
        single = selected[0] if len(selected) == 1 else None
        self._update_action_buttons()

        if single is not None:
            self.show_file_details(single)
            self._load_preview(self._path_for(single))
        else:
            self._preview_gen += 1
            self.preview_label.clear()
            if selected:
                self.details_text.setText(f"{len(selected)} files selected")
            else:
                self.details_text.clear()

    # -------------------------------------------------------- side panel

    def show_file_details(self, filename: str):
        """Full details of one file, read from its source while it waits to be added"""
        esc = html.escape
        path = self._path_for(filename)
        lines = [f"<b>File:</b> {esc(filename)}", f"<b>Path:</b> {esc(path)}"]

        size_bytes = self._sizes.get(filename)
        if size_bytes is not None:
            lines.append(f"<b>Size:</b> {esc(format_binary_size(size_bytes))}")
        dims = self._file_dims(filename)
        if dims:
            lines.append(f"<b>Dimensions:</b> {dims[0]} x {dims[1]}")

        if filename in self.file_status:
            is_valid, error_msg = self.file_status[filename]
            lines.append("<b>Status:</b> Valid image" if is_valid
                         else f"<b>Status:</b> {esc(error_msg)}")

        if filename not in self.added_files and not self._is_video:
            upload_status, upload_error = self._upload_status(filename)
            if upload_status == 'uploaded':
                lines.append("<b>Upload:</b> Uploaded")
            elif upload_status == 'failed':
                lines.append(f"<b>Upload:</b> Failed: {esc(upload_error or 'unknown error')}")
            else:
                lines.append("<b>Upload:</b> Not uploaded yet")
            state = self._online_states.get(filename)
            if state in _STATE_LABELS:
                lines.append(f"<b>On image host:</b> {_STATE_LABELS[state]}")
            data = self._image_links.get(filename) or {}
            image_url = data.get('image_url') or ''
            thumb_url = data.get('thumb_url') or data.get('thumbnail_url') or ''
            if image_url:
                lines.append(f"<b>Image link:</b> <a href='{esc(image_url, quote=True)}'>{esc(image_url)}</a>")
            if thumb_url:
                lines.append(f"<b>Thumbnail link:</b> <a href='{esc(thumb_url, quote=True)}'>{esc(thumb_url)}</a>")

        if not os.path.exists(path):
            lines.append("<b>Note:</b> File not found on disk")
        if filename in self.added_files:
            if filename in self.original_files:
                lines.append("<i>Added in this session. It replaces the gallery's file of the same name, "
                             "which goes to the Recycle Bin when you click Apply.</i>")
            else:
                lines.append("<i>Added in this session. It is copied into the gallery when you click Apply.</i>")
        elif filename in self.removed_files:
            lines.append("<i>Marked for removal. It goes to the Recycle Bin when you click Apply.</i>")

        self.details_text.setHtml("<br>".join(lines))

    def _load_preview(self, path: str) -> None:
        """Load a scaled preview on the panel's pool thread."""
        self._preview_gen += 1
        self.preview_label.clear()
        task = BackgroundTask(lambda gen=self._preview_gen: (gen, read_scaled_image(path, PREVIEW_SIZE)))
        task.signals.finished.connect(self._on_preview_loaded)
        self._preview_signals = task.signals
        self._preview_pool.start(task)

    def _on_preview_loaded(self, result) -> None:
        gen, image = result
        if gen != self._preview_gen:
            return
        if image is None or image.isNull():
            self.preview_label.setText("No preview")
            return
        self.preview_label.setPixmap(QPixmap.fromImage(image))

    def _single_selected(self) -> Optional[str]:
        names = self._selected_names()
        return names[0] if len(names) == 1 else None

    def _request_cover(self) -> None:
        name = self._single_selected()
        if name is not None:
            self.cover_requested.emit(self._path_for(name))

    def _copy_link(self) -> None:
        name = self._single_selected()
        url = (self._image_links.get(name) or {}).get('image_url') if name else None
        clipboard = QApplication.clipboard()
        if url and clipboard is not None:
            clipboard.setText(url)

    def _open_file(self) -> None:
        name = self._single_selected()
        if name is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._path_for(name)))

    def _show_in_folder(self) -> None:
        name = self._single_selected()
        if name is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(self._path_for(name))))

    # -------------------------------------------------------- drag and drop

    def dragEnterEvent(self, event: QDragEnterEvent | None) -> None:
        if event is None:
            return
        mime_data = event.mimeData()
        if self._can_edit() and mime_data is not None and mime_data.hasUrls():
            for url in mime_data.urls():
                if url.toLocalFile().lower().endswith(IMAGE_EXTENSIONS):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dragMoveEvent(self, event) -> None:
        if event is None:
            return
        mime_data = event.mimeData()
        if self._can_edit() and mime_data is not None and mime_data.hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent | None) -> None:
        """Queue dropped image files to be added"""
        if event is None:
            return
        mime_data = event.mimeData()
        if self._can_edit() and mime_data is not None and mime_data.hasUrls():
            files = [url.toLocalFile() for url in mime_data.urls()]
            files = [p for p in files if os.path.isfile(p) and p.lower().endswith(IMAGE_EXTENSIONS)]
            if files:
                event.acceptProposedAction()
                self.add_paths(files)
                return
        event.ignore()
