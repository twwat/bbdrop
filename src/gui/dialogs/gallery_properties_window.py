"""
Gallery Properties Window
One non-modal window per gallery, laid out as the approved mockup
(docs/superpowers/specs/2026-11-25-gallery-window-mockups/theme-check.html):
the tab row (Overview, and Files (N); the gallery menu behind the Actions ▾
button at the row's right end), then on the Overview the attention bar and one
scrolling body: the properties panel in a fixed 270 px left column, the journey
in the right column. The Files tab holds the gallery's files, changes held
until Apply; while any are pending, the Apply / Discard strip shows under its toolbar.
A status line at the bottom of the window shows the result of what was started in it.

The window only assembles the parts and feeds them. Every action lives in the
parts or in the code they call; the window reads the database only through
``load_gallery_snapshot`` on its own thread pool, and drops a result that is
older than the latest request. GalleryPropertiesController (in
src/gui/gallery_properties_controller.py) opens it and routes live updates.
"""

import os
from typing import Dict, List, Optional

from PyQt6.QtCore import QEvent, QPoint, QSettings, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QStatusBar,
    QStyle, QTabWidget, QVBoxLayout, QWidget,
)

from src.core.file_host_config import get_config_manager
from src.core.host_registry import get_all_host_ids, get_display_name
from src.gui import theme_manager
from src.gui.gallery_details.snapshot import (
    AttentionItem, GallerySnapshot, attention_items, image_online_states, load_gallery_snapshot,
)
from src.gui.widgets.gallery_attention_bar import GalleryAttentionBar
from src.gui.widgets.gallery_files_panel import GalleryFilesPanel
from src.gui.widgets.gallery_journey import run_fix, GalleryJourney
from src.gui.widgets.gallery_properties_panel import GalleryPropertiesPanel
from src.gui.widgets.gallery_widgets import refresh_icons
from src.processing.tasks import BackgroundTask
from src.utils.logger import log

# A new name, so the size an earlier layout saved doesn't carry over
GEOMETRY_KEY = "GalleryPropertiesWindow/geometry3"
DEFAULT_SIZE = (1100, 820)  # at 980 px the host rows' columns don't fit
SCREEN_FRACTION = 0.95      # the most of a screen's available area the default size takes
RELOAD_DEBOUNCE_MS = 150
STATUS_MS = 5000

TAB_OVERVIEW, TAB_FILES = 'overview', 'files'
_TABS = (TAB_OVERVIEW, TAB_FILES)

# The mockup's sizes, in logical pixels (its CSS pixels)
LEFT_COLUMN_WIDTH = 270
BODY_PADDING = 14
COLUMN_GAP = 16
TAB_ROW_TOP = 6
TAB_ROW_SIDE = 10
STRIP_PADDING = (14, 6)  # the pending strip, as the attention bar (.attn): padding 6px 14px, 10 apart
STRIP_GAP = 10

# Files can't be added or removed while the gallery is in (or waiting for) an upload
LOCKED_STATUSES = ('uploading', 'queued')
LOCKED_REASON = "Files can't change while the gallery is uploading"

CLOSE_QUESTION = "Apply changes to the files before closing?"
START_QUESTION = "Apply the file changes first?"
PENDING_TITLE = "Pending Changes"
LOCKED_TITLE = "Files Can't Change Now"
LOAD_ERROR_TEXT = "Couldn't read this gallery's details."

# The gallery menu's actions whose result is certain once they return, and what the status line
# says for each. Start Selected isn't here: a guard can cancel it.
MENU_STATUS: Dict[str, str] = {
    "Copy BBCode": "BBCode copied",
    "Retry Upload": "Retry queued",
    "Rescan for New Images": "Rescan started",
    "Rescan All Items": "Rescan started",
    "Regenerate BBCode": "Regenerating BBCode",
}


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
        self._files_loaded = False  # the Files tab has been shown
        self._files_listed = False  # ... and listed from a snapshot (the first after it was shown)
        self._closed = False
        self._force = False
        self._dark = theme_manager.is_dark_mode()  # the theme the parts were last coloured for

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
        layout.setContentsMargins(0, TAB_ROW_TOP, 0, 0)
        layout.setSpacing(0)

        # The tab row: the theme's tabs, the Actions ▾ button at its right end
        self.tabs = QTabWidget()
        self.tabs.setObjectName("galleryTabs")
        self.actions_button = QPushButton("Actions ▾")
        self.actions_button.setToolTip("Gallery actions")
        self.actions_button.clicked.connect(self._show_gallery_menu)
        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, TAB_ROW_SIDE, 0)
        corner_layout.addWidget(self.actions_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        layout.addWidget(self.tabs, 1)

        # Overview: the attention bar, then one scrolling body
        overview = QWidget()
        overview.setObjectName("galleryOverview")
        overview_layout = QVBoxLayout(overview)
        overview_layout.setContentsMargins(0, 0, 0, 0)
        overview_layout.setSpacing(0)
        # Shown while the last read of the gallery failed; the next read that works hides it
        self.load_error_label = QLabel(LOAD_ERROR_TEXT)
        self.load_error_label.setProperty("class", "status-warning")
        self.load_error_label.setWordWrap(True)
        self.load_error_label.setVisible(False)
        overview_layout.addWidget(self.load_error_label)
        self.attention_bar = GalleryAttentionBar()
        self.attention_bar.fix_all_requested.connect(self._on_fix_all)
        self.attention_bar.item_activated.connect(self._on_attention_item)
        self.attention_bar.show_offline_images_requested.connect(self._show_offline_images)
        overview_layout.addWidget(self.attention_bar)

        # The body: a fixed 270 px left column and the rest, 16 apart, 14 px padding
        self.body_scroll = QScrollArea()
        self.body_scroll.setObjectName("galleryBodyScroll")
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        # A window narrower than the host rows need scrolls sideways instead of clipping them
        self.body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        body = QWidget()
        body.setObjectName("galleryBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(BODY_PADDING, BODY_PADDING, BODY_PADDING, BODY_PADDING)
        body_layout.setSpacing(COLUMN_GAP)

        self.left_column = QWidget()
        self.left_column.setObjectName("galleryLeftColumn")
        self.left_column.setFixedWidth(LEFT_COLUMN_WIDTH)
        left_layout = QVBoxLayout(self.left_column)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.properties_panel = GalleryPropertiesPanel(self._mw, self.gallery_path)
        self.properties_panel.show_files_requested.connect(self._show_file)
        self.properties_panel.status_message.connect(self.show_status)
        left_layout.addWidget(self.properties_panel)

        self.right_column = QWidget()
        self.right_column.setObjectName("galleryRightColumn")
        right_layout = QVBoxLayout(self.right_column)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.journey = GalleryJourney(self._mw, self.gallery_path)
        self.journey.set_start_guard(self._settle_files_before_start)
        self.journey.set_scroll_area(self.body_scroll)
        self.journey.status_message.connect(self.show_status)
        # A send to another host is carried on by the shared file host controller, which outlives
        # this window: it reports here too, for this gallery
        controller = getattr(self._mw, 'file_host_controller', None)
        signal = getattr(controller, 'status_message', None)
        if signal is not None:
            signal.connect(self._on_controller_status)
        right_layout.addWidget(self.journey)

        body_layout.addWidget(self.left_column)
        body_layout.addWidget(self.right_column, 1)
        self.body_scroll.setWidget(body)
        overview_layout.addWidget(self.body_scroll, 1)
        self.tabs.addTab(overview, "Overview")

        # Files: the panel, with the Apply / Discard strip under its toolbar while changes are pending
        files = QWidget()
        files.setObjectName("galleryFilesPage")
        files_layout = QVBoxLayout(files)
        files_layout.setContentsMargins(0, 0, 0, 0)
        self.files_panel = GalleryFilesPanel(self.gallery_path, self._mw.queue_manager)
        helper = self._mw.context_menu_helper
        self.files_panel.cover_requested.connect(
            lambda file_path: helper.apply_cover(self.gallery_path, file_path))
        self.files_panel.preview_sheet_requested.connect(
            lambda: helper._delegate_to_main_window('preview_screenshot_sheet', self.gallery_path))
        self.files_panel.changes_applied.connect(self._on_files_applied)
        self.files_panel.status_message.connect(self.show_status)
        self.files_panel.pending_changed.connect(self._on_pending_changed)
        files_layout.addWidget(self.files_panel, 1)

        # The pending strip, styled as the attention bar: the panel's text, Apply (primary), Discard.
        # The QSS bottom border is drawn inside the strip, so the bottom margin counts it too.
        self.apply_bar = QWidget()
        self.apply_bar.setObjectName("galleryPendingStrip")
        self.apply_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar = QHBoxLayout(self.apply_bar)
        bar.setContentsMargins(STRIP_PADDING[0], STRIP_PADDING[1], STRIP_PADDING[0], STRIP_PADDING[1] + 1)
        bar.setSpacing(STRIP_GAP)
        self.pending_label = QLabel()
        self.pending_label.setObjectName("pendingText")
        self.pending_label.setWordWrap(True)
        bar.addWidget(self.pending_label, 1)
        self.apply_button = QPushButton("Apply")
        self.apply_button.clicked.connect(self._apply_files)
        self.discard_button = QPushButton("Discard")
        self.discard_button.clicked.connect(self.files_panel.discard_changes)
        bar.addWidget(self.apply_button, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addWidget(self.discard_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.apply_bar.setVisible(False)
        self.files_panel.pending_text_changed.connect(self.pending_label.setText)
        self.files_panel.set_pending_strip(self.apply_bar)
        self.tabs.addTab(files, "Files")  # reads Files (N) once the first snapshot has arrived

        self.tabs.currentChanged.connect(self._on_tab_changed)

        # The status line: the result of what was started in this window, never the main window's
        self.status_line = QStatusBar()
        self.status_line.setSizeGripEnabled(False)
        layout.addWidget(self.status_line)

    def _restore_geometry(self) -> None:
        geometry = _settings().value(GEOMETRY_KEY)
        if geometry is None or not self.restoreGeometry(geometry):
            width, height = DEFAULT_SIZE
            screen = self.screen()
            if screen is not None:
                available = screen.availableGeometry()
                width = min(width, int(available.width() * SCREEN_FRACTION))
                height = min(height, int(available.height() * SCREEN_FRACTION))
            self.resize(width, height)

    # ----------------------------------------------------------- status line

    def show_status(self, message: str) -> None:
        """Show a result at the bottom of the window for a few seconds (one trailing full stop dropped)."""
        text = message[:-1] if message.endswith('.') else message
        self.status_line.showMessage(text, STATUS_MS)

    def _on_controller_status(self, gallery_path: str, message: str) -> None:
        if not self._closed and os.path.normpath(gallery_path) == os.path.normpath(self.gallery_path):
            self.show_status(message)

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

    def event(self, event) -> bool:
        """A theme switch: the icons, status words, circles and dots take their colours from the theme at
        each refresh, and nothing else tells the window, so it reads the gallery again (the refresh ends in
        every re-colour). The app sets its palette on a switch (ThemeManager.apply_theme). Seen in event(),
        not changeEvent(): QWidget handles ApplicationPaletteChange without passing it to changeEvent."""
        handled = super().event(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            dark = theme_manager.is_dark_mode()
            if dark != self._dark:
                self._dark = dark
                self.reload_snapshot()
        return handled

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
            self._files_listed = False  # listed again from the next snapshot, read at the new path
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
        self._set_files_count(snapshot)
        self.properties_panel.set_thumbnail_sources(snapshot.source.files, folder_exists=snapshot.source.exists)
        self.properties_panel.set_renamed(snapshot.renamed)
        self.journey.refresh(item, snapshot)
        host_id = getattr(item, 'image_host_id', None)
        self.attention_bar.set_items(attention_items(
            item, snapshot, get_display_name(host_id) if host_id else 'the image host'))
        self._push_files_data(item)
        refresh_icons(self)  # a theme switched since the last load reaches the icons here

    def _set_files_count(self, snapshot: GallerySnapshot) -> None:
        """The Files tab's count: the files the tab lists from disk (a video file counts one), or the
        images recorded at upload when the folder (or video file) is missing.

        No filesystem call here: the snapshot read the folder on the pool thread.
        """
        source = snapshot.source
        count = source.listed_count if source.exists else len(snapshot.images)
        self.tabs.setTabText(_TABS.index(TAB_FILES), f"Files ({count})")

    def _refresh_item(self, item) -> None:
        """What the in-memory queue item alone decides."""
        name = item.name or os.path.basename(item.path)
        self.setWindowTitle(name)
        self.properties_panel.refresh(item)
        host_id = getattr(item, 'image_host_id', None)
        self.files_panel.set_image_host_name(get_display_name(host_id) if host_id else '')
        if getattr(item, 'status', None) in LOCKED_STATUSES:
            self.files_panel.set_editable(False, LOCKED_REASON)
        else:
            self.files_panel.set_editable(True)

    def _push_files_data(self, item) -> None:
        """Feed the Files tab the latest snapshot: its first listing, then the folder's comings and
        goings while the window is open (gone: read-only recorded images; back: listed again)."""
        snapshot = self._snapshot
        if not self._files_loaded or snapshot is None:
            return
        panel = self.files_panel
        panel.set_image_links(snapshot.images)
        if not self._files_listed:
            self._files_listed = True
            panel.load(snapshot.source)
        else:
            panel.follow_folder(snapshot.source)
        panel.set_online_states(image_online_states(
            snapshot.images, snapshot.image_scan, getattr(item, 'finished_time', None)))

    # ----------------------------------------------------------------- tabs

    def _on_tab_changed(self, index: int) -> None:
        if index == _TABS.index(TAB_FILES) and not self._files_loaded:
            self._files_loaded = True  # listed from the snapshot (now, or when the first arrives)
            item = self._item()
            if item is not None:
                self._refresh_item(item)
                self._push_files_data(item)

    def _show_file(self, name: str) -> None:
        """A thumbnail was clicked: open the Files tab with its file selected ('' for "+N": none,
        clearing an earlier selection)."""
        self.select_tab(TAB_FILES)
        self.files_panel.select_file(name)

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
                self, LOCKED_TITLE,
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
            self, PENDING_TITLE, question,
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
        if not pending and self.files_panel.folder_missing():
            self.reload_snapshot()  # changes kept while the folder was gone: see whether it is back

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
        action = menu.exec(self.actions_button.mapToGlobal(self.actions_button.rect().bottomLeft()))
        message = MENU_STATUS.get(action.text()) if action is not None else None
        if message:
            self.show_status(message)

    # ----------------------------------------------------------------- fixes

    def _on_attention_item(self, attention: AttentionItem) -> None:
        """A link in the attention bar: show what it names (the row's own button does the fix)."""
        if attention.kind in ('host_offline', 'host_failed') and attention.host_id:
            self.journey.focus_host(attention.host_id)
        elif attention.kind == 'gallery_failed':
            self.journey.focus_step("Images")
        elif attention.kind == 'folder_missing':
            self.select_tab(TAB_FILES)

    def _on_fix_all(self, fixes: list) -> None:
        """Run every fix the bar offers, without asking: queuing uploads isn't destructive."""
        item = self._item()
        if item is None or not fixes:
            return
        rows = {r.host_id: r for r in self._snapshot.host_rows} if self._snapshot else {}
        not_run = [f.fix_label for f in fixes
                   if not run_fix(self._mw, item, rows.get(f.host_id), f, quiet=True)]
        ran = len(fixes) - len(not_run)
        message = f"Queued {ran} fix" + ("" if ran == 1 else "es")
        if not_run:
            message += ". Couldn't run: " + ", ".join(not_run)
        self.show_status(message)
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
