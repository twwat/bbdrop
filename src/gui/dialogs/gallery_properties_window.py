"""
Gallery Properties Window
One non-modal window per gallery: an Overview tab (attention bar on top, the
properties panel on the left, the journey on the right) and a Files tab (the
gallery's files, changes held until Apply), with the gallery menu behind the
tab row's ⋯ button.

The window only assembles the parts and feeds them. Every action lives in the
parts or in the code they call; the window reads the database only through
``load_gallery_snapshot`` on its own thread pool, and drops a result that is
older than the latest request. GalleryPropertiesController (in
src/gui/gallery_properties_controller.py) opens it and routes live updates.
"""

import os
from typing import Dict, List, Optional

from PyQt6.QtCore import QPoint, QSettings, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSplitter, QStyle, QTabWidget,
    QToolButton, QVBoxLayout, QWidget,
)

from src.core.file_host_config import get_config_manager
from src.core.host_registry import get_all_host_ids, get_display_name
from src.gui.gallery_details.snapshot import (
    AttentionItem, GallerySnapshot, attention_items, image_online_states, load_gallery_snapshot,
)
from src.gui.widgets.gallery_attention_bar import GalleryAttentionBar
from src.gui.widgets.gallery_files_panel import GalleryFilesPanel
from src.gui.widgets.gallery_journey import run_fix, GalleryJourney
from src.gui.widgets.gallery_properties_panel import GalleryPropertiesPanel
from src.processing.tasks import BackgroundTask
from src.utils.format_utils import format_binary_size
from src.utils.logger import log

GEOMETRY_KEY = "GalleryPropertiesWindow/geometry"
DEFAULT_SIZE = (800, 600)
RELOAD_DEBOUNCE_MS = 150
STATUS_MS = 5000

TAB_OVERVIEW, TAB_FILES = 'overview', 'files'
_TABS = (TAB_OVERVIEW, TAB_FILES)

# Files can't be added or removed while the gallery is in (or waiting for) an upload
LOCKED_STATUSES = ('uploading', 'queued')
LOCKED_REASON = "Files can't change while the gallery is uploading"

CLOSE_QUESTION = "Apply changes to the files before closing?"
START_QUESTION = "Apply the file changes first?"
FIX_QUESTION_TITLE = "Run these fixes?"
LOAD_ERROR_TEXT = "Couldn't read this gallery's details."


def _settings() -> QSettings:
    return QSettings("BBDropUploader", "BBDropGUI")


def _enabled_file_hosts() -> List[str]:
    """Enabled file hosts, in the File Hosts column's order."""
    try:
        return sorted(get_config_manager().get_enabled_hosts().keys(), key=str.lower)
    except Exception as e:
        log(f"Could not read the enabled file hosts: {e}", level="warning", category="ui")
        return []


def _load(gen: int, store, gallery_fk: int, kwargs: dict):
    """Runs on a pool thread: (request number, snapshot or None, error text).

    The enabled hosts are read here too: that parses the INI once per host.
    """
    try:
        enabled = _enabled_file_hosts()
        names: Dict[str, str] = {host_id: get_display_name(host_id) for host_id in get_all_host_ids()}
        return gen, load_gallery_snapshot(store, gallery_fk, enabled, names, **kwargs), ''
    except Exception as e:
        return gen, None, str(e)


class GalleryPropertiesWindow(QDialog):
    """Everything about one gallery, kept live by GalleryPropertiesController."""

    closed = pyqtSignal(object)  # this window, once it has shut down

    def __init__(self, main_window, gallery_path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryPropertiesWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setModal(False)
        self.setWindowFlag(Qt.WindowType.WindowMinMaxButtonsHint, True)
        self._mw = main_window
        self.gallery_path = gallery_path
        item = self._item()
        self.db_id: Optional[int] = getattr(item, 'db_id', None)

        self._snapshot: Optional[GallerySnapshot] = None
        self._request_gen = 0
        self._live_signals: dict = {}  # request number -> task signals, kept until delivered
        self._files_loaded = False
        self._closed = False
        self._force = False

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(RELOAD_DEBOUNCE_MS)
        self._reload_timer.timeout.connect(self._start_snapshot_load)

        self._build_ui()
        self._restore_geometry()

        if item is not None:
            self._refresh_item(item)
        self._start_snapshot_load()

    # ------------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        self.tabs = QTabWidget()
        self.more_button = QToolButton()
        self.more_button.setText("⋯")
        self.more_button.setToolTip("Gallery actions")
        self.more_button.setAutoRaise(True)
        self.more_button.clicked.connect(self._show_gallery_menu)
        self.tabs.setCornerWidget(self.more_button, Qt.Corner.TopRightCorner)
        layout.addWidget(self.tabs)

        # Overview: attention bar on top, properties left, journey right
        overview = QWidget()
        overview_layout = QVBoxLayout(overview)
        overview_layout.setContentsMargins(0, 6, 0, 0)
        # Shown while the last read of the gallery failed; the next read that works hides it
        self.load_error_label = QLabel(LOAD_ERROR_TEXT)
        self.load_error_label.setProperty("class", "status-warning")
        self.load_error_label.setWordWrap(True)
        self.load_error_label.setVisible(False)
        overview_layout.addWidget(self.load_error_label)
        self.attention_bar = GalleryAttentionBar()
        self.attention_bar.fix_requested.connect(self._on_fix_requested)
        self.attention_bar.show_offline_images_requested.connect(self._show_offline_images)
        overview_layout.addWidget(self.attention_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.properties_panel = GalleryPropertiesPanel(self._mw, self.gallery_path)
        self.properties_panel.show_files_requested.connect(lambda: self.select_tab(TAB_FILES))
        self.journey = GalleryJourney(self._mw, self.gallery_path)
        self.journey.show_files_requested.connect(lambda: self.select_tab(TAB_FILES))
        self.journey.set_start_guard(self._settle_files_before_start)
        splitter.addWidget(self.properties_panel)
        splitter.addWidget(self.journey)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 5)
        overview_layout.addWidget(splitter, 1)
        self.tabs.addTab(overview, "Overview")

        # Files: the panel, then an Apply / Discard bar while changes are pending
        files = QWidget()
        files_layout = QVBoxLayout(files)
        files_layout.setContentsMargins(0, 6, 0, 0)
        self.files_panel = GalleryFilesPanel(self.gallery_path, self._mw.queue_manager)
        helper = self._mw.context_menu_helper
        self.files_panel.cover_requested.connect(
            lambda file_path: helper.apply_cover(self.gallery_path, file_path))
        self.files_panel.preview_sheet_requested.connect(
            lambda: helper._delegate_to_main_window('preview_screenshot_sheet', self.gallery_path))
        self.files_panel.changes_applied.connect(self._on_files_applied)
        self.files_panel.pending_changed.connect(self._on_pending_changed)
        files_layout.addWidget(self.files_panel, 1)

        self.apply_bar = QWidget()
        bar = QHBoxLayout(self.apply_bar)
        bar.setContentsMargins(0, 4, 0, 0)
        bar.addWidget(QLabel("Changes wait until you apply them."), 1)
        self.discard_button = QPushButton("Discard")
        self.discard_button.clicked.connect(self.files_panel.discard_changes)
        self.apply_button = QPushButton("Apply")
        self.apply_button.clicked.connect(self._apply_files)
        bar.addWidget(self.discard_button)
        bar.addWidget(self.apply_button)
        self.apply_bar.setVisible(False)
        files_layout.addWidget(self.apply_bar)
        self.tabs.addTab(files, "Files")

        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _restore_geometry(self) -> None:
        geometry = _settings().value(GEOMETRY_KEY)
        if geometry is None or not self.restoreGeometry(geometry):
            self.resize(*DEFAULT_SIZE)

    # ------------------------------------------------------------ public API

    @property
    def snapshot(self) -> Optional[GallerySnapshot]:
        """The last snapshot shown (None until the first load arrives)."""
        return self._snapshot

    def tab_names(self) -> List[str]:
        return [self.tabs.tabText(i) for i in range(self.tabs.count())]

    def current_tab(self) -> str:
        return _TABS[self.tabs.currentIndex()]

    def select_tab(self, name: str) -> None:
        """'overview' or 'files'. The Files tab lists its files the first time it is shown."""
        if name not in _TABS:
            log(f"Unknown gallery window tab '{name}'", level="warning", category="ui")
            name = TAB_OVERVIEW
        self.tabs.setCurrentIndex(_TABS.index(name))
        self._on_tab_changed(self.tabs.currentIndex())

    def focus_host(self, host_id: str) -> None:
        """Show the Overview with this file host's row scrolled into view and highlighted."""
        self.select_tab(TAB_OVERVIEW)
        self.journey.focus_host(host_id)

    def step_clear_of(self, others: List['GalleryPropertiesWindow']) -> None:
        """Move down and right by a title bar while this window sits exactly on another one.

        Wraps to the screen's top-left when that would push the title bar off screen.
        """
        taken = {(w.pos().x(), w.pos().y()) for w in others if w is not self}
        if not taken:
            return
        step = max(24, self.style().pixelMetric(QStyle.PixelMetric.PM_TitleBarHeight))
        screen = self.screen()
        avail = screen.availableGeometry() if screen is not None else None
        pos = self.pos()
        for _ in range(len(taken) + 1):
            if (pos.x(), pos.y()) not in taken:
                break
            pos = QPoint(pos.x() + step, pos.y() + step)
            if avail is not None and (pos.x() > avail.right() - 4 * step
                                      or pos.y() > avail.bottom() - 2 * step):
                pos = avail.topLeft()
        if pos != self.pos():
            self.move(pos)

    def reload_snapshot(self) -> None:
        """Read the gallery again (debounced: a burst of changes costs one read)."""
        if not self._closed:
            self._reload_timer.start()

    def pending_loads(self) -> int:
        """Snapshot reads not yet delivered."""
        return len(self._live_signals)

    def set_gallery_path(self, path: str) -> None:
        """The queue now knows the gallery by a new path (it was relocated)."""
        self.gallery_path = path
        self.properties_panel.gallery_path = path
        self.journey.gallery_path = path
        if not self.files_panel.has_pending_changes():
            self.files_panel.gallery_path = path
            if self._files_loaded:
                self.files_panel.load()
        self.reload_snapshot()

    def on_gallery_changed(self) -> None:
        """The gallery's queue item changed: show it now, and read the rest again."""
        item = self._item()
        if item is not None:
            self._refresh_item(item)
        self.reload_snapshot()

    def force_close(self) -> None:
        """Close without asking: pending file changes are discarded (gallery removed, app quitting)."""
        self._force = True
        if self._files_loaded and self.files_panel.has_pending_changes():
            self.files_panel.discard_changes()
        self.close()

    # -------------------------------------------------------------- snapshot

    def _item(self):
        try:
            return self._mw.queue_manager.get_item(self.gallery_path)
        except Exception as e:
            log(f"Could not read the gallery {self.gallery_path}: {e}", level="debug", category="ui")
            return None

    def _start_snapshot_load(self) -> None:
        if self._closed:
            return
        item = self._item()
        if item is not None and self.db_id is None:
            self.db_id = item.db_id
        if self.db_id is None:
            return
        self._request_gen += 1
        gen = self._request_gen
        kwargs = dict(
            media_type=getattr(item, 'media_type', None) or 'image',
            image_host_id=getattr(item, 'image_host_id', None),
            gallery_id=getattr(item, 'gallery_id', '') or '',
        )
        task = BackgroundTask(_load, gen, self._mw.queue_manager.store, self.db_id, kwargs)
        task.signals.finished.connect(self._on_snapshot_loaded)
        self._live_signals[gen] = task.signals
        self._pool.start(task)

    def _on_snapshot_loaded(self, result) -> None:
        gen, snapshot, error = result
        self._live_signals.pop(gen, None)
        if self._closed or gen != self._request_gen:
            return  # an older request than the latest: its data may be stale
        if snapshot is None:
            log(f"Could not read gallery #{self.db_id} for its window: {error}", level="warning", category="ui")
            self.load_error_label.setVisible(True)
            return
        self.load_error_label.setVisible(False)
        item = self._item()
        if item is None:
            return
        self._snapshot = snapshot
        self._refresh_item(item)
        self.properties_panel.set_thumbnail_sources(snapshot.local_files)
        self.properties_panel.set_renamed(snapshot.renamed)
        self.journey.set_renamed(snapshot.renamed)
        self.journey.refresh(item, snapshot)
        host_id = getattr(item, 'image_host_id', None)
        self.attention_bar.set_items(attention_items(
            item, snapshot, get_display_name(host_id) if host_id else 'the image host'))
        self._push_files_data(item)

    def _refresh_item(self, item) -> None:
        """What the in-memory queue item alone decides."""
        self.setWindowTitle(item.name or os.path.basename(item.path))
        self.properties_panel.refresh(item)
        if getattr(item, 'status', None) in LOCKED_STATUSES:
            self.files_panel.set_editable(False, LOCKED_REASON)
        else:
            self.files_panel.set_editable(True)

    def _push_files_data(self, item) -> None:
        snapshot = self._snapshot
        if not self._files_loaded or snapshot is None:
            return
        self.files_panel.set_image_links(snapshot.images)
        self.files_panel.set_online_states(image_online_states(
            snapshot.images, snapshot.image_scan, getattr(item, 'finished_time', None)))

    # ----------------------------------------------------------------- tabs

    def _on_tab_changed(self, index: int) -> None:
        if index == _TABS.index(TAB_FILES) and not self._files_loaded:
            self._files_loaded = True
            self.files_panel.load()
            item = self._item()
            if item is not None:
                self._refresh_item(item)
                self._push_files_data(item)

    def _show_offline_images(self) -> None:
        self.select_tab(TAB_FILES)
        self.files_panel.select_offline()

    def _apply_files(self) -> None:
        """Apply the Files tab's changes, or say why they can't be applied yet."""
        item = self._item()
        if item is not None:
            self._refresh_item(item)  # the gallery may have started uploading a moment ago
        if getattr(item, 'status', None) in LOCKED_STATUSES:
            QMessageBox.information(
                self, "Files can't change now",
                f"{LOCKED_REASON}. Your changes are kept: apply them once the upload has "
                "finished, or discard them.")
            return
        self.files_panel.apply_changes()

    def _apply_or_show(self) -> bool:
        """Apply the pending file changes; True when none are left.

        Changes still pending (the gallery started uploading, or its folder is
        missing or locked) are explained on the Files tab, so that tab is shown.
        """
        self._apply_files()
        if self.files_panel.has_pending_changes():
            self.select_tab(TAB_FILES)
            return False
        return True

    def _ask_about_pending_files(self, question: str) -> bool:
        """Apply / Discard / Cancel for the pending file changes; False means stop."""
        if not (self._files_loaded and self.files_panel.has_pending_changes()):
            return True
        answer = QMessageBox.question(
            self, "Pending changes", question,
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Apply:
            return self._apply_or_show()
        if answer == QMessageBox.StandardButton.Discard:
            self.files_panel.discard_changes()
            return True
        return False

    def _settle_files_before_start(self) -> bool:
        """Before the window starts an upload: the upload would send the pending changes' files as they are."""
        return self._ask_about_pending_files(START_QUESTION)

    def _on_pending_changed(self, pending: bool) -> None:
        self.apply_bar.setVisible(pending)

    def _on_files_applied(self) -> None:
        refresh_filter = getattr(self._mw, 'refresh_filter', None)
        if callable(refresh_filter):
            refresh_filter()
        self.reload_snapshot()

    # ----------------------------------------------------------------- menu

    def _show_gallery_menu(self) -> None:
        menu = self._mw.context_menu_helper.create_context_menu(
            None, [self.gallery_path], for_window=True, before_start=self._settle_files_before_start)
        if menu is None:
            return
        menu.exec(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))

    # ----------------------------------------------------------------- fixes

    def _fix_text(self, attention: AttentionItem, rows: dict) -> str:
        """The fix's label, with the upload size for a reupload."""
        row = rows.get(attention.host_id)
        if attention.kind == 'host_offline' and row is not None and row.file_size:
            return f"{attention.fix_label} ({format_binary_size(row.file_size)})"
        return attention.fix_label or ""

    def _on_fix_requested(self, fixes: list) -> None:
        item = self._item()
        if item is None or not fixes:
            return
        rows = {r.host_id: r for r in self._snapshot.host_rows} if self._snapshot else {}
        if len(fixes) == 1:
            if not run_fix(self._mw, item, rows.get(fixes[0].host_id), fixes[0], quiet=False):
                self._mw.statusBar().showMessage(f"Couldn't run: {fixes[0].fix_label}", STATUS_MS)
            return

        listing = "\n".join(self._fix_text(f, rows) for f in fixes)
        answer = QMessageBox.question(
            self, FIX_QUESTION_TITLE, f"{FIX_QUESTION_TITLE}\n\n{listing}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        not_run = [f.fix_label for f in fixes
                   if not run_fix(self._mw, item, rows.get(f.host_id), f, quiet=True)]
        ran = len(fixes) - len(not_run)
        message = f"Queued {ran} fix" + ("" if ran == 1 else "es")
        if not_run:
            message += ". Couldn't run: " + ", ".join(not_run)
        self._mw.statusBar().showMessage(message, STATUS_MS)
        self.reload_snapshot()

    # --------------------------------------------------------------- closing

    def _may_close(self) -> bool:
        """Ask about pending file changes; False keeps the window open."""
        if self._closed or self._force:
            return True
        return self._ask_about_pending_files(CLOSE_QUESTION)

    def _shutdown(self) -> None:
        """Stop every timer, thread and pool task; runs once, on whichever close path comes first."""
        if self._closed:
            return
        self._closed = True
        try:
            _settings().setValue(GEOMETRY_KEY, self.saveGeometry())
        except Exception as e:
            log(f"Could not save the gallery window's size: {e}", level="debug", category="ui")
        self._reload_timer.stop()
        self._request_gen += 1  # drops any read still in flight
        self.files_panel.shutdown()
        self.properties_panel.shutdown()
        self.journey.shutdown()
        self._pool.clear()
        self._pool.waitForDone(2000)
        self._live_signals.clear()
        self.closed.emit(self)

    def closeEvent(self, event) -> None:
        if not self._may_close():
            event.ignore()
            return
        self._shutdown()
        super().closeEvent(event)

    def reject(self) -> None:
        # Escape closes a dialog through reject(), which doesn't pass through closeEvent
        if not self._may_close():
            return
        self._shutdown()
        super().reject()
