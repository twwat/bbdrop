"""
Gallery Journey
The right column of the gallery Properties window's Overview tab: a vertical
timeline of the five steps a gallery goes through (Images, Image host, File
hosts, BBCode, Forum). Each step shows its state and offers that step's actions.

Every action calls code that already exists (the file host controller, the
context menu's delegates, the main window's BBCode and forum methods, the
shared single-gallery link checker); nothing is reimplemented here. The journey
never reads the database or the disk on the GUI thread: it draws what the
snapshot (built on a worker thread) and the queue item hold, and reads the
BBCode preview on its own thread pool.

``run_fix`` is the one place an attention-bar fix becomes an action.
"""

import html
import os
from typing import Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThreadPool, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from src.core.host_registry import get_display_name
from src.gui.gallery_details.snapshot import (
    AttentionItem, GallerySnapshot, HostRow, IMAGE_NOT_CHECKED, IMAGE_OFFLINE,
    IMAGE_ONLINE, STATE_DONE_UNCHECKED, STATE_FAILED, STATE_NOT_SENT, STATE_OFFLINE,
    STATE_ONLINE, STATE_PENDING, STATE_UPLOADING, image_online_states,
)
from src.gui.icon_manager import get_icon_manager
from src.gui.single_link_check import (
    BUSY_TEXT, NO_IMX_LOGIN_TEXT, check_outcome_message, get_single_link_checker,
)
from src.gui.widgets.gallery_properties_panel import _ValueText
from src.gui.table_row_manager import format_timestamp_for_display, status_label
from src.gui.theme_manager import get_online_status_colors
from src.processing.tasks import BackgroundTask
from src.utils.artifact_finder import resolve_gallery_bbcode
from src.utils.format_utils import format_binary_rate, format_binary_size
from src.utils.logger import log

STEP_NAMES = ("Images", "Image host", "File hosts", "BBCode", "Forum")

# Dot states, matched by the QFrame[journeyStep=...] rules in the theme files
DONE, ATTENTION, ACTIVE, TODO = 'done', 'attention', 'active', 'todo'

LOGO_HEIGHT = 18
FOCUS_MS = 1500
PREVIEW_LINES = 6
STATUS_MS = 5000

_START_STATUSES = ('ready', 'paused', 'incomplete')
_ACTIVE_STATUSES = ('uploading', 'queued', 'scanning', 'validating')
_FAILED_STATUSES = ('failed', 'upload_failed', 'scan_failed')
# Host states whose upload finished, so a link check makes sense
_SENT_STATES = (STATE_ONLINE, STATE_OFFLINE, STATE_DONE_UNCHECKED)
_ROW_BUTTONS = {STATE_NOT_SENT: "Upload", STATE_FAILED: "Retry", STATE_OFFLINE: "Reupload"}

LOADING_TEXT = "Loading"
BUSY_TOOLTIP = BUSY_TEXT
NO_IMX_LOGIN_TOOLTIP = NO_IMX_LOGIN_TEXT


# ---------------------------------------------------------------------- fixes

def _get_worker(main_window, host_id: str):
    """The host's running worker, or None (also when the worker manager failed to start)."""
    manager = getattr(main_window, 'file_host_manager', None)
    return manager.get_worker(host_id) if manager is not None else None


def run_fix(main_window, item, snapshot_row_or_none: Optional[HostRow],
            attention_item: AttentionItem, quiet: bool) -> bool:
    """Run one attention fix through the code the menus already use.

    ``quiet`` skips the per-upload "Upload Queued" box, for a caller that runs
    several fixes and reports once. Returns True when an action was started,
    False when there was nothing to run (offline images have no fix, a host
    whose worker isn't running would only queue an upload that never starts)
    or the file host controller didn't queue the upload.
    """
    kind = attention_item.kind
    if kind in ('host_offline', 'host_failed'):
        host_id = attention_item.host_id
        if not host_id or _get_worker(main_window, host_id) is None:
            log(f"Fix skipped: {host_id} isn't running", level="warning", category="ui")
            return False
        display_name = snapshot_row_or_none.display_name if snapshot_row_or_none else get_display_name(host_id)
        # False when the controller bailed out (folder missing, host not configured)
        return bool(main_window.file_host_controller._queue_file_host_upload(
            item.path, host_id, display_name, quiet=quiet))

    if kind == 'gallery_failed':
        method = 'rescan_additive_via_menu' if item.status == 'scan_failed' else 'retry_selected_via_menu'
        main_window.context_menu_helper._delegate_to_main_window(method, [item.path])
        return True

    if kind == 'post_stale':
        if attention_item.post_id is None:
            return False
        main_window.update_forum_post_from_ui(attention_item.post_id)
        return True

    return False


# ------------------------------------------------------------------- helpers

def _repolish(widget: QWidget) -> None:
    """Re-apply the stylesheet after a property the QSS selects on changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _tool_button(glyph: str, tooltip: str) -> QToolButton:
    button = QToolButton()
    button.setText(glyph)
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setAutoRaise(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _label(text: str = "", role: str = "", wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(wrap)
    if wrap:
        label.setMinimumWidth(1)  # a wrapped label can shrink (0 means "unset"); its default minimum would widen the column
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if role:
        label.setProperty('journeyRole', role)
    return label


def _wrapped_text(role: str) -> _ValueText:
    """Read-only, selectable text that wraps anywhere (a URL has no spaces to wrap at)."""
    widget = _ValueText()
    widget.setProperty('journeyRole', role)
    return widget


def _timestamp(ts) -> str:
    return format_timestamp_for_display(ts)[0] if ts else ""


# ----------------------------------------------------------------- host rows

class _HostRow(QFrame):
    """One file host: logo, status word, times, link, and its one labelled button."""

    action_requested = pyqtSignal(str, str)  # host_id, action

    _MENU = (("Check now", 'check'), ("Reupload", 'upload'), ("Copy link", 'copy'),
             ("Open link", 'open'), ("Show error", 'error'))

    def __init__(self, host_id: str, parent=None):
        super().__init__(parent)
        self.host_id = host_id
        self.data: Optional[HostRow] = None
        self._logo: Optional[QWidget] = None
        self.setProperty('journeyRole', 'hostRow')
        self.setProperty('hostState', STATE_NOT_SENT)
        self.setProperty('focused', 'false')

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 6)
        outer.setSpacing(4)

        # Three short lines so the row reflows in a narrow column: who and how it is,
        # when, then the buttons.
        top = QHBoxLayout()
        top.setSpacing(6)
        self._logo_holder = QHBoxLayout()
        self._logo_holder.setContentsMargins(0, 0, 0, 0)
        top.addLayout(self._logo_holder)
        self.status_label = _label(role='status')
        self.status_label.setTextFormat(Qt.TextFormat.RichText)
        top.addWidget(self.status_label)
        top.addStretch(1)
        outer.addLayout(top)

        self.times_label = _label(role='times')
        outer.addWidget(self.times_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.action_button = QPushButton()
        self.action_button.clicked.connect(lambda: self._emit_action('upload'))
        buttons.addWidget(self.action_button)
        buttons.addStretch(1)
        self.copy_button = _tool_button("⧉", "Copy link")
        self.copy_button.clicked.connect(lambda: self._emit_action('copy'))
        buttons.addWidget(self.copy_button)
        self.cancel_button = _tool_button("✕", "Cancel this upload")
        self.cancel_button.clicked.connect(lambda: self._emit_action('cancel'))
        buttons.addWidget(self.cancel_button)
        self.more_button = _tool_button("⋯", "More")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.more_button)
        self._actions = {}
        for text, name in self._MENU:
            act = self.menu.addAction(text)
            act.triggered.connect(lambda _=False, n=name: self._emit_action(n))
            self._actions[text] = act
        self.more_button.setMenu(self.menu)
        buttons.addWidget(self.more_button)
        outer.addLayout(buttons)

        self.link_label = _wrapped_text('link')
        outer.addWidget(self.link_label)
        self.error_label = _wrapped_text('error')
        outer.addWidget(self.error_label)

        bar_row = QVBoxLayout()
        bar_row.setSpacing(2)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setProperty('status', 'uploading')
        self.progress_bar.setFixedHeight(10)
        bar_row.addWidget(self.progress_bar)
        self._live_progress = None  # (uploaded, total, speed) last reported live
        self.progress_label = _label(role='progress')
        bar_row.addWidget(self.progress_label)
        self._bar_row_widgets = (self.progress_bar, self.progress_label)
        outer.addLayout(bar_row)

    # -- test and caller access

    def action(self, text: str):
        return self._actions[text]

    def button(self, text: str) -> Optional[QPushButton]:
        return self.action_button if self.action_button.text() == text else None

    def labelled_buttons(self) -> List[str]:
        return [b.text() for b in self.findChildren(QPushButton) if not b.isHidden()]

    def progress_text(self) -> str:
        return self.progress_label.text()

    def _emit_action(self, name: str) -> None:
        self.action_requested.emit(self.host_id, name)

    def set_focused(self, focused: bool) -> None:
        self.setProperty('focused', 'true' if focused else 'false')
        _repolish(self)

    # -- state

    def _set_logo(self, display_name: str) -> None:
        if self._logo is not None:
            return
        icons = get_icon_manager()
        logo = icons.make_file_host_logo_label(self.host_id, LOGO_HEIGHT) if icons else None
        if logo is None:
            logo = QLabel(display_name)
            logo.setProperty('journeyRole', 'hostName')
        logo.setToolTip(display_name)
        self._logo = logo
        self._logo_holder.addWidget(logo)

    def update_row(self, row: HostRow, *, running: bool, mine_uploading: bool, busy: bool) -> None:
        self.data = row
        state = row.state
        self._set_logo(row.display_name)
        self.setProperty('hostState', state)
        _repolish(self)

        self.status_label.setText(self._status_html(row))
        self.times_label.setText(self._times_text(row))

        label = _ROW_BUTTONS.get(state)
        self.action_button.setVisible(label is not None)
        if label:
            self.action_button.setText(label)

        has_url = bool(row.download_url)
        self.link_label.setVisible(has_url)
        self.link_label.set_value(row.download_url)
        font = self.link_label.font()
        font.setStrikeOut(state == STATE_OFFLINE)
        self.link_label.setFont(font)
        self.copy_button.setVisible(has_url)

        self.error_label.setVisible(state == STATE_FAILED and bool(row.error))
        self.error_label.set_value(row.error)

        uploading = state == STATE_UPLOADING
        for widget in self._bar_row_widgets:
            widget.setVisible(uploading)
        if not uploading:
            self._live_progress = None
        elif self._live_progress is None:
            self._show_progress(*(row.progress or (0, 0)), None)
        # else: keep the live figures; a snapshot's bytes are older and carry no speed
        self.cancel_button.setVisible(uploading)

        self._actions["Check now"].setVisible(state in _SENT_STATES)
        self._actions["Reupload"].setVisible(state in (STATE_ONLINE, STATE_DONE_UNCHECKED))
        self._actions["Copy link"].setVisible(has_url)
        self._actions["Open link"].setVisible(has_url)
        self._actions["Show error"].setVisible(bool(row.error))
        self.more_button.setVisible(any(a.isVisible() for a in self._actions.values()))
        self.apply_context(running, mine_uploading, busy)

    def apply_context(self, running: bool, mine_uploading: bool, busy: bool) -> None:
        """Enable what depends on the host's worker and the link checker."""
        if self.data is None:
            return
        name = self.data.display_name
        self.action_button.setEnabled(running)
        self.action_button.setToolTip("" if running else f"{name} isn't running")
        can_cancel = running and mine_uploading
        self.cancel_button.setEnabled(can_cancel)
        self.cancel_button.setToolTip(
            "Cancel this upload" if can_cancel else f"{name} isn't uploading this gallery")
        self._actions["Reupload"].setEnabled(running)
        check = self._actions["Check now"]
        check.setEnabled(not busy)
        check.setToolTip(BUSY_TOOLTIP if busy else "")

    def _status_html(self, row: HostRow) -> str:
        state = row.state
        colors = get_online_status_colors()
        words = {
            STATE_ONLINE: ("Online", 'online'),
            STATE_OFFLINE: ("Offline", 'offline'),
            STATE_FAILED: ("Failed", 'offline'),
            STATE_UPLOADING: ("Uploading", None),
            STATE_PENDING: ("Queued", 'gray'),
            STATE_NOT_SENT: ("Not sent", 'gray'),
            STATE_DONE_UNCHECKED: ("Sent, not checked", 'gray'),
        }
        word, key = words.get(state, (state, 'gray'))
        if state == STATE_DONE_UNCHECKED and row.check_unknown:
            word = "Sent"  # checked, but the check couldn't tell: the times line says so
        text = html.escape(word)
        if key is None:
            return text
        return f'<span style="color:{colors[key].name()}">{text}</span>'

    @staticmethod
    def _times_text(row: HostRow) -> str:
        parts = []
        if row.sent_ts:
            parts.append(f"sent {_timestamp(row.sent_ts)}")
        if row.state in (STATE_ONLINE, STATE_OFFLINE) and row.checked_ts:
            parts.append(f"checked {_timestamp(row.checked_ts)}")
        elif row.state == STATE_DONE_UNCHECKED and row.check_unknown and row.checked_ts:
            parts.append(f"checked {_timestamp(row.checked_ts)}, result unknown")
        elif row.state == STATE_DONE_UNCHECKED:
            parts.append("not checked since the upload")
        return " · ".join(parts)

    def set_progress(self, uploaded: int, total: int, speed_bps: float) -> None:
        if self.data is None or self.data.state != STATE_UPLOADING:
            return  # a late signal from an earlier upload must not colour the next one
        self._live_progress = (uploaded, total, speed_bps)
        self._show_progress(uploaded, total, speed_bps)

    def _show_progress(self, uploaded: int, total: int, speed_bps: Optional[float]) -> None:
        percent = int(uploaded * 100 / total) if total else 0
        self.progress_bar.setValue(max(0, min(100, percent)))
        text = f"{percent}%"
        if total:
            text += f" · {format_binary_size(uploaded)} of {format_binary_size(total)}"
        if speed_bps:
            text += f" · {format_binary_rate(speed_bps / 1024)}"
        self.progress_label.setText(text)


# --------------------------------------------------------------------- steps

class _Step(QWidget):
    """One step: a dot and line on the left, a header and a body on the right."""

    def __init__(self, title: str, last: bool, parent=None):
        super().__init__(parent)
        self.title = title
        self.state = TODO
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        rail = QVBoxLayout()
        rail.setContentsMargins(0, 4, 0, 0)
        rail.setSpacing(2)
        self.dot = QFrame()
        self.dot.setFixedSize(12, 12)
        self.dot.setProperty('journeyRole', 'dot')
        self.dot.setProperty('journeyStep', TODO)
        rail.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignHCenter)
        self.line = QFrame()
        self.line.setFixedWidth(2)
        self.line.setProperty('journeyRole', 'line')
        self.line.setVisible(not last)
        rail.addWidget(self.line, 1, Qt.AlignmentFlag.AlignHCenter)
        outer.addLayout(rail)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 12)
        column.setSpacing(4)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.title_label = QLabel(title)
        self.title_label.setProperty('journeyRole', 'stepTitle')
        header.addWidget(self.title_label)
        self.summary = _label(role='summary')
        header.addWidget(self.summary, 1)
        column.addLayout(header)
        # Hidden until the journey's first refresh, so no control shows (or can be clicked) without data
        self.body_host = QWidget()
        self.body = QVBoxLayout(self.body_host)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(4)
        self.body_host.setVisible(False)
        self.summary.setText(LOADING_TEXT)
        column.addWidget(self.body_host)
        outer.addLayout(column, 1)

    def set_state(self, state: str) -> None:
        self.state = state
        self.dot.setProperty('journeyStep', state)
        _repolish(self.dot)

    def text(self) -> str:
        parts = [l.text() for l in self.findChildren(QLabel) if l.text()]
        parts += [w.value() for w in self.findChildren(_ValueText) if w.value()]
        return "\n".join(parts)

    def clear_body(self) -> None:
        while self.body.count():
            child = self.body.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif child.layout() is not None:
                self._drop_layout(child.layout())

    @staticmethod
    def _drop_layout(layout) -> None:
        while layout.count():
            child = layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif child.layout() is not None:
                _Step._drop_layout(child.layout())


class GalleryJourney(QWidget):
    """The five-step journey of one gallery, with each step's actions."""

    show_files_requested = pyqtSignal()

    def __init__(self, main_window, gallery_path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryJourney")
        self._mw = main_window
        self.gallery_path = gallery_path
        self._item = None
        self._snapshot: Optional[GallerySnapshot] = None
        self._renamed: Optional[bool] = None
        self._rows: Dict[str, _HostRow] = {}
        self._pending_focus: Optional[str] = None
        self._my_check = None  # (path, host_id, label) of the check this journey started
        self._forum_signature = None
        self._forum_open_buttons: List[QToolButton] = []
        self._start_guard: Optional[Callable[[], bool]] = None

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._preview_gen = 0
        self._preview_key = None
        self._preview_text = ""
        self._live_signals: dict = {}

        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.timeout.connect(self._clear_focus)
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.timeout.connect(self._scroll_to_focused)
        self._focused_row: Optional[_HostRow] = None

        self._build_ui()

        self._checker = get_single_link_checker(main_window)
        self._checker.busy_changed.connect(self._on_busy_changed)
        self._checker.refused.connect(self._on_check_refused)
        self._checker.finished.connect(self._on_check_finished)

    # ------------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea()
        self._scroll.setObjectName("journeyScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self._scroll)

        content = QWidget()
        content.setObjectName("journeyContent")
        self._content = content
        self._scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(0)

        self._steps: Dict[str, _Step] = {}
        for index, name in enumerate(STEP_NAMES):
            step = _Step(name, last=index == len(STEP_NAMES) - 1)
            self._steps[name] = step
            layout.addWidget(step)
        layout.addStretch(1)

        self._build_images_step(self._steps["Images"])
        self._build_image_host_step(self._steps["Image host"])
        self._build_file_hosts_step(self._steps["File hosts"])
        self._build_bbcode_step(self._steps["BBCode"])

    def _build_images_step(self, step: _Step) -> None:
        self.images_error = _wrapped_text('error')
        step.body.addWidget(self.images_error)
        self.images_bar = QProgressBar()
        self.images_bar.setRange(0, 100)
        self.images_bar.setTextVisible(False)
        self.images_bar.setFixedHeight(10)
        self.images_bar.setProperty('status', 'uploading')
        step.body.addWidget(self.images_bar)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start")
        self.start_button.clicked.connect(self._with_item(self._start))
        self.retry_button = QPushButton("Retry")
        self.retry_button.clicked.connect(lambda: self._delegate('retry_selected_via_menu'))
        self.rescan_button = QPushButton("Rescan")
        self.rescan_button.clicked.connect(lambda: self._delegate('rescan_additive_via_menu'))
        self.see_files_button = QPushButton("See files")
        self.see_files_button.clicked.connect(self.show_files_requested)
        self.folder_button = _tool_button("Folder", "Open the gallery's folder")
        self.folder_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.folder_button.clicked.connect(lambda: self._delegate('open_folders_via_menu'))
        for b in (self.start_button, self.retry_button, self.rescan_button, self.see_files_button,
                  self.folder_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        step.body.addLayout(buttons)

    def _build_image_host_step(self, step: _Step) -> None:
        row = QHBoxLayout()
        row.setSpacing(6)
        self._image_logo_holder = QHBoxLayout()
        self._image_logo_holder.setContentsMargins(0, 0, 0, 0)
        self._image_logo = None
        self._image_logo_host = None
        row.addLayout(self._image_logo_holder)
        self.image_detail = _label(role='detail')
        row.addWidget(self.image_detail, 1)
        self.open_gallery_button = _tool_button("↗", "Open the gallery on the image host")
        self.open_gallery_button.clicked.connect(lambda: self._delegate('open_gallery_links_via_menu'))
        self.copy_gallery_button = _tool_button("⧉", "Copy the gallery link")
        self.copy_gallery_button.clicked.connect(self._copy_gallery_link)
        self.image_check_button = _tool_button("⟳", "Check that the images are still online")
        self.image_check_button.clicked.connect(self._check_images)
        for b in (self.open_gallery_button, self.copy_gallery_button, self.image_check_button):
            row.addWidget(b)
        step.body.addLayout(row)

    def _build_file_hosts_step(self, step: _Step) -> None:
        self._hosts_layout = QVBoxLayout()
        self._hosts_layout.setSpacing(6)
        step.body.addLayout(self._hosts_layout)

    def _build_bbcode_step(self, step: _Step) -> None:
        self.preview_label = _wrapped_text('preview')
        step.body.addWidget(self.preview_label)
        buttons = QHBoxLayout()
        self.bbcode_copy_button = QPushButton("Copy")
        self.bbcode_copy_button.clicked.connect(
            self._with_item(lambda it: self._mw.copy_bbcode_to_clipboard(it.path)))
        self.regenerate_button = _tool_button("↻", "Regenerate the BBCode")
        self.regenerate_button.clicked.connect(
            self._with_item(lambda it: self._mw.regenerate_bbcode_for_gallery(it.path)))
        self.full_view_button = _tool_button("⤢", "Open the full BBCode")
        self.full_view_button.clicked.connect(
            self._with_item(lambda it: self._mw.view_bbcode_files(it.path)))
        for b in (self.bbcode_copy_button, self.regenerate_button, self.full_view_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        self._bbcode_buttons = (self.bbcode_copy_button, self.regenerate_button, self.full_view_button)
        step.body.addLayout(buttons)

    # ------------------------------------------------------- test and window API

    def step_names(self) -> List[str]:
        return [s.title for s in self._steps.values()]

    def step_widget(self, name: str) -> QWidget:
        return self._steps[name]

    def step_state(self, name: str) -> str:
        return self._steps[name].state

    def step_text(self, name: str) -> str:
        return self._steps[name].text()

    def step_button(self, name: str, text: str) -> Optional[QPushButton]:
        for button in self._steps[name].findChildren(QPushButton):
            if button.text() == text and not button.isHidden():
                return button
        return None

    def host_row(self, host_id: str) -> _HostRow:
        return self._rows[host_id]

    def host_ids(self) -> List[str]:
        return list(self._rows)

    def forum_open_buttons(self) -> List[QToolButton]:
        return list(self._forum_open_buttons)

    def scroll_bar_value(self) -> int:
        return self._scroll.verticalScrollBar().value()

    # -------------------------------------------------------------- refresh

    def refresh(self, item, snapshot: GallerySnapshot) -> None:
        """Show the item and snapshot. Safe to call on every change."""
        self._item = item
        self._snapshot = snapshot
        for step in self._steps.values():
            step.body_host.setVisible(True)  # the first refresh gives every step its data
        self.gallery_path = item.path
        self._refresh_images(item)
        self._refresh_image_host(item, snapshot)
        self._refresh_file_hosts(item, snapshot)
        self._refresh_bbcode(item, snapshot)
        self._refresh_forum(item, snapshot)
        if self._pending_focus and self._pending_focus in self._rows:
            self.focus_host(self._pending_focus)

    def set_start_guard(self, guard: Optional[Callable[[], bool]]) -> None:
        """Called before Start starts the upload; returning False starts nothing."""
        self._start_guard = guard

    def _start(self, item) -> None:
        if self._start_guard is not None and not self._start_guard():
            return
        self._mw.start_single_item(item.path)

    def set_renamed(self, renamed: Optional[bool]) -> None:
        """Whether the gallery has been renamed on its image host (None: unknown or not applicable)."""
        self._renamed = renamed
        if self._item is not None and self._snapshot is not None:
            self._refresh_image_host(self._item, self._snapshot)

    def set_progress(self, completed: int, total: int) -> None:
        """Live image-upload progress."""
        if self._item is None:
            return
        self._steps["Images"].summary.setText(f"{completed} of {total} uploaded")
        self.images_bar.setValue(int(completed * 100 / total) if total else 0)

    def set_host_progress(self, host_id: str, uploaded: int, total: int, speed_bps: float) -> None:
        """Live progress of one file host's upload; other rows are untouched."""
        row = self._rows.get(host_id)
        if row is not None:
            row.set_progress(uploaded, total, speed_bps)

    def focus_host(self, host_id: str) -> None:
        """Scroll to a host's row and highlight it for 1500 ms."""
        row = self._rows.get(host_id)
        if row is None:
            self._pending_focus = host_id  # applied once the snapshot brings the row
            return
        self._pending_focus = None
        self._clear_focus()
        self._focused_row = row
        row.set_focused(True)
        self._scroll_to_focused()
        self._scroll_timer.start(0)  # again once the layout has settled
        self._focus_timer.start(FOCUS_MS)

    def _scroll_to_focused(self) -> None:
        if self._focused_row is not None:
            self._content.layout().activate()
            self._scroll.ensureWidgetVisible(self._focused_row)

    def _clear_focus(self) -> None:
        if self._focused_row is not None:
            self._focused_row.set_focused(False)
            self._focused_row = None

    def shutdown(self) -> None:
        """Stop background reads and timers. The window calls this whenever it closes."""
        self._preview_gen += 1
        self._focus_timer.stop()
        self._scroll_timer.stop()
        self._pool.clear()
        self._pool.waitForDone(2000)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_enablement()  # a worker or the IMX login may have come up since the last refresh

    # --------------------------------------------------------------- Images

    def _refresh_images(self, item) -> None:
        step = self._steps["Images"]
        status = item.status
        total = item.total_images or 0
        uploaded = item.uploaded_images or 0

        if status == 'ready':
            summary = "Not started"
        elif total > 0:
            summary = f"{uploaded} of {total} uploaded"
        else:
            summary = status_label(status)
        step.summary.setText(summary)

        if status == 'completed':
            state = DONE
        elif status in _ACTIVE_STATUSES:
            state = ACTIVE
        elif status in _FAILED_STATUSES or status == 'incomplete':
            state = ATTENTION
        else:
            state = TODO
        step.set_state(state)

        failed = status in _FAILED_STATUSES
        self.images_error.setVisible(failed and bool(item.error_message))
        self.images_error.set_value(item.error_message or "")
        self.images_bar.setVisible(status == 'uploading')
        self.images_bar.setValue(int(uploaded * 100 / total) if total else 0)

        self.start_button.setVisible(status in _START_STATUSES)
        self.retry_button.setVisible(status in ('failed', 'upload_failed'))
        self.rescan_button.setVisible(status == 'scan_failed')

    # ----------------------------------------------------------- Image host

    def _refresh_image_host(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["Image host"]
        host_id = item.image_host_id or 'imx'
        self._set_image_logo(host_id)

        status = item.status
        has_images = (item.uploaded_images or 0) > 0 or status == 'completed'
        states = image_online_states(snapshot.images, snapshot.image_scan, item.finished_time)
        counts = {k: sum(1 for s in states.values() if s == k)
                  for k in (IMAGE_ONLINE, IMAGE_OFFLINE, IMAGE_NOT_CHECKED)}

        if not has_images:
            summary = "Not uploaded yet"
            state = ACTIVE if status in _ACTIVE_STATUSES else TODO
        else:
            n = len(states) or (item.uploaded_images or 0)
            checked = counts[IMAGE_ONLINE] + counts[IMAGE_OFFLINE]
            if checked == 0:
                summary = f"{n} image{'s' if n != 1 else ''} uploaded, not checked"
            else:
                summary = f"{counts[IMAGE_ONLINE]}/{n} online"
                if counts[IMAGE_NOT_CHECKED]:
                    summary += f", {counts[IMAGE_NOT_CHECKED]} not checked"
                scan_ts = (snapshot.image_scan or {}).get('checked_ts')
                if scan_ts:
                    summary += f", checked {_timestamp(scan_ts)}"
            if status == 'completed':
                state = ATTENTION if counts[IMAGE_OFFLINE] else DONE
            else:
                state = ACTIVE
        step.summary.setText(summary)
        step.set_state(state)

        detail = []
        if item.gallery_id:
            detail.append(f"Gallery {item.gallery_id}")
        if host_id == 'imx' and self._renamed is not None:
            detail.append("Renamed" if self._renamed else "Not renamed yet")
        self.image_detail.setText(" · ".join(detail))
        self.image_detail.setVisible(bool(detail))

        link_ok = status == 'completed' and bool(item.gallery_url)
        self.open_gallery_button.setVisible(link_ok)
        self.copy_gallery_button.setVisible(link_ok)
        self.image_check_button.setVisible(has_images)
        self._apply_enablement()

    def _set_image_logo(self, host_id: str) -> None:
        if self._image_logo_host == host_id:
            return
        if self._image_logo is not None:
            self._image_logo.setParent(None)
            self._image_logo.deleteLater()
        icons = get_icon_manager()
        logo = icons.make_image_host_logo_label(host_id, LOGO_HEIGHT) if icons else None
        if logo is None:
            logo = QLabel(get_display_name(host_id))
            logo.setProperty('journeyRole', 'hostName')
        logo.setToolTip(get_display_name(host_id))
        self._image_logo = logo
        self._image_logo_host = host_id
        self._image_logo_holder.addWidget(logo)

    def _copy_gallery_link(self) -> None:
        # The menu only has "Open Gallery Link"; copying is the same URL on the clipboard.
        if self._item is not None:
            QApplication.clipboard().setText(self._item.gallery_url)

    # ----------------------------------------------------------- File hosts

    def _worker_state(self, host_id: str):
        """(running, this gallery is the one it is uploading)."""
        worker = _get_worker(self._mw, host_id)
        if worker is None:
            return False, False
        return True, worker.current_db_id == self._item.db_id

    def _refresh_file_hosts(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["File hosts"]
        rows = snapshot.host_rows
        busy = self._checker.is_busy()

        wanted = {r.host_id for r in rows}
        for host_id in [h for h in self._rows if h not in wanted]:
            row = self._rows.pop(host_id)
            if row is self._focused_row:
                self._focused_row = None
            self._hosts_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        for index, data in enumerate(rows):
            row = self._rows.get(data.host_id)
            if row is None:
                row = _HostRow(data.host_id)
                row.action_requested.connect(self._on_host_action)
                self._rows[data.host_id] = row
            self._hosts_layout.removeWidget(row)
            self._hosts_layout.insertWidget(index, row)
            running, mine = self._worker_state(data.host_id)
            row.update_row(data, running=running, mine_uploading=mine, busy=busy)

        good = sum(1 for r in rows if r.state == STATE_ONLINE)
        unchecked = sum(1 for r in rows if r.state == STATE_DONE_UNCHECKED and not r.check_unknown)
        unknown = sum(1 for r in rows if r.state == STATE_DONE_UNCHECKED and r.check_unknown)
        if rows:
            summary = f"{good} of {len(rows)} good"
            if unchecked:
                summary += f", {unchecked} not checked"
            if unknown:
                summary += f", {unknown} result unknown"
            sizes = [r.file_size for r in rows if r.file_size]
            if sizes:
                summary += f" · {format_binary_size(max(sizes))}"
        else:
            summary = "No file hosts enabled"
        step.summary.setText(summary)

        states = {r.state for r in rows}
        if states & {STATE_OFFLINE, STATE_FAILED}:
            state = ATTENTION
        elif states & {STATE_UPLOADING, STATE_PENDING}:
            state = ACTIVE
        elif rows and states <= {STATE_ONLINE, STATE_DONE_UNCHECKED}:
            state = DONE
        else:
            state = TODO
        step.set_state(state)

    def _on_host_action(self, host_id: str, action: str) -> None:
        row = self._rows.get(host_id)
        item = self._item
        if row is None or row.data is None or item is None:
            return
        data = row.data
        if action == 'upload':
            # quiet: the row flips to Pending, so the modal "Upload Queued" box adds nothing here
            queued = self._mw.file_host_controller._queue_file_host_upload(
                item.path, host_id, data.display_name, quiet=True)
            self._show_status(f"Queued upload to {data.display_name}." if queued
                              else f"Couldn't queue an upload to {data.display_name}.")
        elif action == 'cancel':
            worker = _get_worker(self._mw, host_id)
            if worker is not None and worker.current_db_id == item.db_id:
                worker.cancel_current_upload()
        elif action == 'check':
            self._check('file', host_id, data.display_name)
        elif action == 'copy':
            QApplication.clipboard().setText(data.download_url)
        elif action == 'open':
            first = data.download_url.split("\n")[0].strip()
            if first:
                QDesktopServices.openUrl(QUrl(first))
        elif action == 'error':
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(f"{data.display_name} upload error")
            box.setText(data.error)
            box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box.open()

    # ---------------------------------------------------------- link checks

    def _check(self, host_type: str, host_id: str, label: str) -> None:
        item = self._item
        result = self._checker.check(item.db_id, item.path, host_type, host_id)
        if result == 'started':
            self._my_check = (item.path, host_id, label)
        elif result == 'busy':
            self._show_status(BUSY_TOOLTIP)
        elif result == 'no_imx_login':
            self._show_status(NO_IMX_LOGIN_TOOLTIP)

    def _check_images(self) -> None:
        if self._item is None:
            return
        host_id = self._item.image_host_id or 'imx'
        self._check('image', host_id, get_display_name(host_id))

    def _show_status(self, message: str) -> None:
        self._mw.statusBar().showMessage(message, STATUS_MS)

    def _is_my_check(self, path: str, host_id: Optional[str] = None) -> bool:
        mine = self._my_check
        return mine is not None and mine[0] == path and (host_id is None or mine[1] == host_id)

    def _on_check_refused(self, path: str, host_id: str, reason: str) -> None:
        if not self._is_my_check(path, host_id):
            return
        label = self._my_check[2]
        self._my_check = None
        message = check_outcome_message(label, refused=reason)
        if message:
            self._show_status(message)

    def _on_check_finished(self, path: str, summary: dict) -> None:
        if not self._is_my_check(path):
            return
        label = self._my_check[2]
        self._my_check = None
        message = check_outcome_message(label, summary=summary)
        if message:
            self._show_status(message)

    def _on_busy_changed(self, _busy: bool) -> None:
        self._apply_enablement()

    def _apply_enablement(self) -> None:
        """Enable or disable what depends on the link checker and the workers."""
        item = self._item
        if item is None:
            return
        busy = self._checker.is_busy()
        for host_id, row in self._rows.items():
            if row.data is None:
                continue
            running, mine = self._worker_state(host_id)
            row.apply_context(running, mine, busy)

        host_id = item.image_host_id or 'imx'
        can = self._checker.can_check_image(host_id)
        self.image_check_button.setEnabled(can and not busy)
        if busy:
            self.image_check_button.setToolTip(BUSY_TOOLTIP)
        elif not can:
            self.image_check_button.setToolTip(NO_IMX_LOGIN_TOOLTIP)
        else:
            self.image_check_button.setToolTip("Check that the images are still online")

    # --------------------------------------------------------------- BBCode

    def _refresh_bbcode(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["BBCode"]
        completed = item.status == 'completed'
        step.set_state(DONE if completed else TODO)
        for b in self._bbcode_buttons:
            b.setVisible(completed)
        self.preview_label.setVisible(completed)
        if not completed:
            step.summary.setText("The BBCode is made once the upload finishes.")
            self._preview_key = None
            return

        step.summary.setText(f"Built from the links above, template {item.template_name}")
        key = (item.path, item.template_name, item.finished_time, item.gallery_id,
               tuple((r.host_id, r.download_url) for r in snapshot.host_rows))
        if key != self._preview_key:
            self._preview_key = key
            self._load_preview(item, key)

    def _load_preview(self, item, key) -> None:
        self._preview_gen += 1
        gen = self._preview_gen
        path, name, gallery_id = item.path, item.name or os.path.basename(item.path), item.gallery_id or ""
        task = BackgroundTask(lambda: (gen, resolve_gallery_bbcode(
            gallery_path=path, gallery_name=name, gallery_id=gallery_id)[0]))
        task.signals.finished.connect(self._on_preview_loaded)
        task.signals.error.connect(lambda message, g=gen: self._on_preview_failed(g, message))
        self._live_signals[gen] = task.signals
        self._pool.start(task)

    def _on_preview_failed(self, gen: int, message: str) -> None:
        self._live_signals.pop(gen, None)
        log(f"Could not read the BBCode preview: {message}", level="warning", category="ui")
        if gen == self._preview_gen:
            self._preview_key = None  # try again on the next refresh
            self.preview_label.set_value("The BBCode could not be read.")

    def _on_preview_loaded(self, result) -> None:
        gen, text = result
        self._live_signals.pop(gen, None)
        if gen != self._preview_gen:
            return
        lines = (text or "").splitlines()
        shown = "\n".join(lines[:PREVIEW_LINES])
        if len(lines) > PREVIEW_LINES:
            shown += f"\n({len(lines) - PREVIEW_LINES} more lines in the full view)"
        self.preview_label.set_value(shown or "No BBCode yet.")

    # ---------------------------------------------------------------- Forum

    def _refresh_forum(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["Forum"]
        completed = item.status == 'completed'
        posts = snapshot.forum_posts
        signature = (completed, item.db_id,
                     tuple((p.get('id'), p.get('status'), p.get('posted_url'), p.get('posted_ts'),
                            p.get('last_error'), p.get('forum_fk'), p.get('target_id')) for p in posts),
                     tuple((d.get('forum_fk'), d.get('forum_name'), d.get('target_id'), d.get('target_name'))
                           for d in snapshot.destinations))
        if signature == self._forum_signature:
            return
        self._forum_signature = signature

        step.clear_body()
        self._forum_open_buttons = []
        names = {(d.get('forum_fk'), d.get('target_id')): d for d in snapshot.destinations}
        forum_names = {d.get('forum_fk'): d.get('forum_name') for d in snapshot.destinations}

        statuses = {p.get('status') for p in posts}
        if not posts:
            state = TODO
        elif statuses & {'stale', 'failed'}:
            state = ATTENTION
        elif statuses & {'queued', 'posting'}:
            state = ACTIVE
        else:
            state = DONE
        step.set_state(state)

        if posts:
            step.summary.setText(f"{len(posts)} post{'s' if len(posts) != 1 else ''}")
            for post in posts:
                step.body.addWidget(self._post_line(post, names, forum_names))
            more = QPushButton("+ Post somewhere else")
            more.setFlat(True)
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.clicked.connect(lambda: self._mw.open_forum_composer([self._item.db_id]))
            step.body.addWidget(more, 0, Qt.AlignmentFlag.AlignLeft)
            return

        if snapshot.destinations:
            step.summary.setText("Not posted yet")
            lines = ["Will post to:"] + [
                "  " + self._destination_text(d.get('forum_fk'), d.get('target_id'), names, forum_names,
                                              d.get('kind'))
                for d in snapshot.destinations]
            step.body.addWidget(_label("\n".join(lines)))
        else:
            step.summary.setText("Not posted yet, and no forum destination is set for this gallery's tab")
        if completed:
            post = QPushButton("Post")
            post.clicked.connect(lambda: self._mw.open_forum_composer([self._item.db_id]))
            step.body.addWidget(post, 0, Qt.AlignmentFlag.AlignLeft)

    @staticmethod
    def _destination_text(forum_fk, target_id, names, forum_names, kind) -> str:
        dest = names.get((forum_fk, target_id)) or {}
        forum = forum_names.get(forum_fk) or f"Forum {forum_fk}"
        target = dest.get('target_name') or (f"{kind} {target_id}" if kind else str(target_id))
        return f"{forum} › {target}"

    def _post_line(self, post: dict, names, forum_names) -> QWidget:
        colors = get_online_status_colors()
        status = post.get('status') or ""
        words = {'posted': ("Posted", 'online'), 'stale': ("Out of date", 'partial'),
                 'failed': ("Failed", 'offline')}
        word, key = words.get(status, (status.capitalize() or "Unknown", 'gray'))

        line = QWidget()
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        where = self._destination_text(post.get('forum_fk'), post.get('target_id'), names, forum_names,
                                       post.get('kind'))
        when = _timestamp(post.get('posted_ts'))
        text = html.escape(where) + (f", posted {html.escape(when)}" if when else "")
        text += f' · <span style="color:{colors[key].name()}">{html.escape(word)}</span>'
        if status == 'failed' and post.get('last_error'):
            text += f" · {html.escape(post['last_error'])}"
        label = _label(role='post')
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setText(text)
        layout.addWidget(label, 1)

        if status == 'stale':
            update = QPushButton("Update post")
            update.clicked.connect(lambda _=False, pid=post.get('id'): self._mw.update_forum_post_from_ui(pid))
            layout.addWidget(update)
        url = post.get('posted_url')
        if url:
            open_button = _tool_button("↗", "Open the post")
            open_button.clicked.connect(
                lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            layout.addWidget(open_button)
            self._forum_open_buttons.append(open_button)
        return line

    # ---------------------------------------------------------------- misc

    def _delegate(self, method: str) -> None:
        if self._item is not None:
            self._mw.context_menu_helper._delegate_to_main_window(method, [self._item.path])

    def _with_item(self, action):
        """A click handler that does nothing until the first refresh has given the journey its item."""
        def slot(*_args):
            if self._item is not None:
                action(self._item)
        return slot
