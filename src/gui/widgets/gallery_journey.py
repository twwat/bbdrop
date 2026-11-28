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

from PyQt6.QtCore import QRect, QRectF, Qt, QThreadPool, QTimer, QUrl, pyqtProperty, pyqtSignal
from PyQt6.QtGui import (
    QColor, QDesktopServices, QPainter, QPainterPath, QTextBlockFormat, QTextCursor, QTextOption,
)
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSpacerItem, QTextEdit, QToolButton, QVBoxLayout, QWidget,
)

from src.core.file_host_config import get_config_manager
from src.core.host_registry import get_display_name
from src.gui.gallery_details.snapshot import (
    AttentionItem, GallerySnapshot, HostRow, IMAGE_NOT_CHECKED, IMAGE_OFFLINE,
    IMAGE_ONLINE, STATE_DONE_UNCHECKED, STATE_FAILED, STATE_NOT_SENT, STATE_OFFLINE,
    STATE_ONLINE, STATE_PENDING, STATE_UPLOADING, good_host_count, image_online_states, sent_host_count,
)
from src.gui.icon_manager import get_icon_manager
from src.gui.single_link_check import (
    BUSY_TEXT, NO_IMX_LOGIN_TEXT, check_outcome_message, get_single_link_checker,
)
from src.gui.widgets.gallery_style import (
    GLYPH_NUDGE_PROPERTY, icon_button, link_label, set_status_color, styled_button,
)
from src.gui.widgets.gallery_widgets import ValueText, repolish as _repolish
from src.gui.table_row_manager import status_label
from src.gui import theme_manager
from src.gui.theme_manager import get_color_token, get_online_status_colors
from src.processing.tasks import BackgroundTask
from src.utils.artifact_finder import resolve_gallery_bbcode
from src.utils.format_utils import format_binary_rate, format_binary_size, format_day_time, format_time_ago
from src.utils.logger import log

STEP_NAMES = ("Images", "Image host", "File hosts", "BBCode", "Forum")

# Step states. Each is also the circle kind that shows it, as are FAILED and POSTED (see _Step.set_circle).
DONE, ATTENTION, ACTIVE, TODO = 'done', 'attention', 'active', 'todo'
FAILED, POSTED = 'failed', 'posted'
# A circle's fill: a status colour (get_online_status_colors) or a theme token
_CIRCLE_STATUS = {DONE: 'online', ATTENTION: 'partial', FAILED: 'offline'}
_CIRCLE_TOKEN = {TODO: 'border.default', ACTIVE: 'progress.uploading', POSTED: 'accent.primary'}

# The mockup's geometry (theme-check.html: .tl, .st, .n, .row, .bar2), in pixels
TIMELINE_INDENT = 26   # .tl padding-left: the cards sit this far in
LINE_X, LINE_WIDTH, LINE_INSET = 9, 2, 10  # the line: 2 px at x = 9, 10 px in from each end
CARD_GAP = 8           # .st margin-bottom
CIRCLE_SIZE = 20
# .n is left -26 px, top 8 px from the card's padding box, which starts inside its 1 px border
CIRCLE_LEFT, CIRCLE_TOP = TIMELINE_INDENT + 1 - 26, 1 + 8
LOGO_HEIGHT = 17
LOGO_MAX_WIDTH = 110
LOGO_COLUMN = 118
ROW_GAP = 10
ROW_PADDING = 5
ROW_LINE = 15            # the row text's line box: Segoe UI 11.5 px at line-height normal
ACTIONS_HEIGHT = 24      # buttons sit in a 24 px line box there (22 px .ic / .b on the text's baseline)
BUTTON_GAP = 2           # the mockup's .b ends 4 px before the next .ic: 2 more than the icons' 2 px
# The mockup's .ic is 22 px wide plus a 1 px border each side (content-box): a 24 px box. A 22 px icon
# button centred where the mockup's glyph sits keeps this much more room on each side.
IC_SIDE = 1
BAR_WIDTH, BAR_HEIGHT, BAR_GAP, BAR_RADIUS = 230, 5, 5, 3
FOCUS_MS = 1500
PREVIEW_LINES = 3        # the BBCode box shows the first lines; the whole text is under ⤢
CODE_LINE = 16           # .code: Consolas 11 px at line-height 1.45
CODE_GAP = 6             # .code's margin-top

_START_STATUSES = ('ready', 'paused', 'incomplete')
_ACTIVE_STATUSES = ('uploading', 'queued', 'scanning', 'validating')
_FAILED_STATUSES = ('failed', 'upload_failed', 'scan_failed')
# Host states whose upload finished, so a link check makes sense
_SENT_STATES = (STATE_ONLINE, STATE_OFFLINE, STATE_DONE_UNCHECKED)
# Rows that show ⧉ beside ⋯ (the mockup's Online row; Sent is the same with no check yet).
# An offline link is dead: its Copy link stays in the ⋯ menu.
_COPY_STATES = (STATE_ONLINE, STATE_DONE_UNCHECKED)
SEND_LINK_TEXT = "+ Send to another host"
POST_ELSEWHERE_TEXT = "+ Post somewhere else"
_ROW_BUTTONS = {STATE_NOT_SENT: "Upload", STATE_FAILED: "Retry", STATE_OFFLINE: "Reupload"}

LOADING_TEXT = "Loading"
BUSY_TOOLTIP = BUSY_TEXT
NO_IMX_LOGIN_TOOLTIP = NO_IMX_LOGIN_TEXT


# ---------------------------------------------------------------------- fixes

def _get_manager(main_window):
    """The file host worker manager, or None when it failed to start."""
    return getattr(main_window, 'file_host_manager', None)


def _get_worker(main_window, host_id: str):
    """The host's running worker, or None (also when the worker manager failed to start)."""
    manager = _get_manager(main_window)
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

    return False


# ------------------------------------------------------------------- helpers

def _label(text: str = "", role: str = "", wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(wrap)
    if wrap:
        label.setMinimumWidth(1)  # a wrapped label can shrink (0 means "unset"); its default minimum would widen the column
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if role:
        label.setProperty('journeyRole', role)
    return label


def _wrapped_text(role: str) -> ValueText:
    """Read-only, selectable text that wraps anywhere (a URL has no spaces to wrap at)."""
    widget = ValueText()
    widget.setProperty('journeyRole', role)
    return widget


_STATUS_KEYS = ('online', 'partial', 'offline')


class _Palette:
    """The theme's colours, read once per refresh: reading one asks the settings which theme is
    on, too slow for every row render and progress tick. A theme switch shows at the next refresh."""

    def __init__(self):
        self.is_dark = theme_manager.is_dark_mode()  # through the module, so one patch covers every reader
        self.status = get_online_status_colors(self.is_dark)

    def token(self, path: str) -> QColor:
        return get_color_token(path, self.is_dark)


class _Bar(QProgressBar):
    """The mockup's .bar2, painted: QSS drops the 3 px radius on a 5 px bar and leaves square ends.

    A rounded border.light track with the progress.uploading fill clipped to it, so the fill's
    left end is round and its leading edge square, as the browser draws it. The theme QSS sets
    both colours (qproperty-trackColor, qproperty-fillColor), so a theme switch reaches them at once.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._track = get_color_token('border.light')
        self._fill = get_color_token('progress.uploading')

    def _get_track(self) -> QColor:
        return self._track

    def _set_track(self, color: QColor) -> None:
        self._track = QColor(color)
        self.update()

    def _get_fill(self) -> QColor:
        return self._fill

    def _set_fill(self, color: QColor) -> None:
        self._fill = QColor(color)
        self.update()

    trackColor = pyqtProperty(QColor, fget=_get_track, fset=_set_track)
    fillColor = pyqtProperty(QColor, fget=_get_fill, fset=_set_fill)

    def paintEvent(self, event) -> None:
        rect = QRectF(self.rect())
        radius = min(BAR_RADIUS, rect.height() / 2)  # CSS shrinks a radius the box can't hold
        track = QPainterPath()
        track.addRoundedRect(rect, radius, radius)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(track, self._track)
        span = self.maximum() - self.minimum()
        done = (self.value() - self.minimum()) / span if span > 0 else 0.0
        if done > 0:
            painter.setClipPath(track)
            # Whole pixels, as the browser lays out the fill: a crisp leading edge
            painter.fillRect(QRectF(rect.x(), rect.y(), round(rect.width() * min(done, 1.0)), rect.height()),
                             self._fill)
        painter.end()


def _bar() -> QProgressBar:
    """The mockup's .bar2: 5 px high, a rounded border.light track and a progress.uploading fill."""
    bar = _Bar()
    bar.setRange(0, 100)
    bar.setTextVisible(False)
    bar.setProperty('journeyRole', 'bar')
    bar.setFixedHeight(BAR_HEIGHT)
    bar.setMinimumWidth(1)  # its default minimum would widen a narrow column
    return bar


class _RowText(ValueText):
    """A line of a host row: in the mockup's 15 px line box, wrapping anywhere, shrinking with its column."""

    LINE = ROW_LINE

    def __init__(self, role: str, parent=None):
        super().__init__(parent)
        self.setProperty('journeyRole', role)
        self.setMinimumWidth(1)  # it wraps: a narrow column makes it taller, not the row wider
        self.set_document_margin(0)

    def set_value(self, text: str) -> None:
        super().set_value(text)
        self._apply_line_height()

    def _apply_line_height(self) -> None:
        # Fixed, as the browser's line box: Qt sets the text on the line's foot, so the shorter
        # Segoe line moves up 1 px and the Consolas line down 2 px, where the mockup draws them
        cursor = QTextCursor(self.document())
        cursor.select(QTextCursor.SelectionType.Document)
        block = QTextBlockFormat()
        block.setLineHeight(self.LINE, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cursor.mergeBlockFormat(block)
        self._fit()


class _SentenceText(_RowText):
    """A row's first line: the coloured status, then the details, wrapping as one sentence.

    Rich text that wraps between words, and anywhere inside a word too long for the
    line (an error can quote a URL). ``text()`` gives back the HTML it was given.
    """

    def __init__(self, role: str, parent=None):
        super().__init__(role, parent)
        self._html = ""

    def text(self) -> str:
        return self._html

    def set_html(self, markup: str) -> None:
        if markup != self._html:
            self._html = markup
            self.setHtml(markup)
            self._value = self.toPlainText()  # value(): the plain sentence
            self._apply_line_height()


class _CodeText(_RowText):
    """The BBCode box (.code): its lines never wrap; the box's edge clips them, as the mockup's does."""

    LINE = CODE_LINE

    def __init__(self, parent=None):
        super().__init__('preview', parent)
        self.setProperty('plainLook', 'false')  # the theme's own box, unlike the plain values
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.setWordWrapMode(QTextOption.WrapMode.NoWrap)

    def _fit(self) -> None:
        # The QSS padding differs above, below and at the sides, so the frame isn't 2 x frameWidth()
        # tall: the lines, plus whatever the border and padding leave around them
        super()._fit()
        frame = self.height() - self.contentsRect().height()
        self.setFixedHeight(int(self.document().size().height()) + frame)


class _PostText(_SentenceText):
    """A forum row's sentence, from parts of (text, look): None (the label's text.primary), 'bold',
    'muted' (text.secondary) or a status colour ('online', 'partial', 'offline').

    The muted colour is the ``mutedColor`` property, which the theme QSS sets, so it follows a theme
    switch at once; the status colours are the journey's palette, given with the parts (a theme
    switch reaches them at the next refresh, as the host rows').
    """

    def __init__(self, parent=None):
        # Set before the base class runs: the QSS can call _set_muted (and so _render) once it polishes
        self._muted = get_color_token('text.secondary')
        self._sentence = []
        self._colors: Dict[str, QColor] = {}
        super().__init__('post', parent)

    def _get_muted(self) -> QColor:
        return self._muted

    def _set_muted(self, color: QColor) -> None:
        self._muted = QColor(color)
        self._render()

    mutedColor = pyqtProperty(QColor, fget=_get_muted, fset=_set_muted)

    def set_parts(self, parts, palette: _Palette) -> None:
        self._sentence = list(parts)
        self._colors = palette.status
        self._render()

    def _render(self) -> None:
        colors = self._colors
        markup = []
        for text, look in self._sentence:
            text = html.escape(text)
            if look == 'bold':
                markup.append(f"<b>{text}</b>")
            elif look == 'muted':
                markup.append(f'<span style="color:{self._muted.name()}">{text}</span>')
            elif look in _STATUS_KEYS:
                markup.append(f'<span style="color:{colors[look].name()}">{text}</span>')
            else:
                markup.append(text)
        self.set_html("".join(markup))


class _PostRow(QFrame):
    """One forum post, or the gallery's not-posted line: the mockup's Forum .row, text | actions,
    with the host rows' padding, gap, line above and 24 px actions line box."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty('journeyRole', 'postRow')
        row = QHBoxLayout(self)
        row.setContentsMargins(0, ROW_PADDING, 0, ROW_PADDING)
        row.setSpacing(ROW_GAP)
        self.text_label = _PostText()
        row.addWidget(self.text_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.actions = QWidget()
        self._buttons = QHBoxLayout(self.actions)
        self._buttons.setContentsMargins(0, 0, 0, 0)
        self._buttons.setSpacing(2)  # .ic's margin-left
        self.actions.setMinimumHeight(ACTIONS_HEIGHT)
        row.addWidget(self.actions, 0, Qt.AlignmentFlag.AlignVCenter)
        self.update_button: Optional[QPushButton] = None
        self.open_button: Optional[QToolButton] = None

    def add_button(self, text: str) -> QPushButton:
        """A normal button (.b) at the top of the line box, as the host rows' labelled button."""
        button = styled_button(text)
        self._buttons.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        return button

    def add_open(self, url: str) -> QToolButton:
        """↗, opening the post, centred in the mockup's 24 px .ic box: 3 px after a button, 1 px before the edge."""
        if self._buttons.count():
            self._buttons.addSpacing(IC_SIDE)  # .ic's 2 px margin, and its 1 px border
        self._buttons.setContentsMargins(0, 0, IC_SIDE, 0)
        button = icon_button("↗", "Open the post")
        button.setProperty(GLYPH_NUDGE_PROPERTY, 'arrowUp')  # centred across, as the mockup's, but 2 px up
        button.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
        self._buttons.addWidget(button)
        self.open_button = button
        return button

    def labelled_buttons(self) -> List[str]:
        return [b.text() for b in self.findChildren(QPushButton) if not b.isHidden()]


# ----------------------------------------------------------------- host rows

class _HostRow(QFrame):
    """One host, as the mockup's .row: logo 118 | text | actions, 10 px apart, a line above.

    The text column holds the status and its details as one wrapping sentence, then the
    link. A file host row has one labelled button and the ⋯ menu; the Image host step uses
    the same row through ``set_image_host``, with ↗ ⧉ ⟳ and no menu.
    """

    action_requested = pyqtSignal(str, str)  # host_id, action

    _MENU = (("Check now", 'check'), ("Reupload", 'upload'), ("Copy link", 'copy'),
             ("Open link", 'open'), ("Show error", 'error'))

    def __init__(self, host_id: str, palette: _Palette, parent=None):
        super().__init__(parent)
        self.host_id = host_id
        # The status colours: the journey's palette, set again at each refresh (not read at each render)
        self.palette = palette
        self.data: Optional[HostRow] = None
        self._logo: Optional[QWidget] = None
        self._logo_key = None
        self._status = ("", 'secondary')  # (word, colour key)
        self._parts: List[str] = []       # the details, joined by " · "
        self._progress_text = ""
        self._percent: Optional[int] = None  # while uploading with a known total
        self._live_progress = None  # (uploaded, total, speed) last reported live
        self.setProperty('journeyRole', 'hostRow')
        self.setProperty('hostState', STATE_NOT_SENT)
        self.setProperty('focused', 'false')

        row = QHBoxLayout(self)
        row.setContentsMargins(0, ROW_PADDING, 0, ROW_PADDING)
        row.setSpacing(ROW_GAP)

        self.logo_column = QWidget()
        self.logo_column.setFixedWidth(LOGO_COLUMN)
        self._logo_holder = QHBoxLayout(self.logo_column)
        self._logo_holder.setContentsMargins(0, 0, 0, 0)
        self._logo_holder.addStretch(1)
        row.addWidget(self.logo_column)

        # The text, centred against the actions: the stretches share whatever height is left
        text_column = QWidget()
        lines = QVBoxLayout(text_column)
        lines.setContentsMargins(0, 0, 0, 0)
        lines.setSpacing(0)
        lines.addStretch(1)
        self.status_label = _SentenceText('status')
        lines.addWidget(self.status_label)
        self.link_label = _RowText('link')
        lines.addWidget(self.link_label)
        self._bar_box = QWidget()
        bar_layout = QVBoxLayout(self._bar_box)
        bar_layout.setContentsMargins(0, BAR_GAP, 0, 0)
        self.progress_bar = _bar()
        self.progress_bar.setMaximumWidth(BAR_WIDTH)
        self.progress_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bar_layout.addWidget(self.progress_bar)
        lines.addWidget(self._bar_box)
        lines.addStretch(1)
        row.addWidget(text_column, 1)

        actions = QWidget()
        buttons = QHBoxLayout(actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(2)  # .ic's margin-left
        self.action_button = styled_button("", primary=True)
        self.action_button.clicked.connect(lambda: self._emit_action('upload'))
        self.open_button = icon_button("↗", "Open gallery")
        self.open_button.setProperty(GLYPH_NUDGE_PROPERTY, 'arrow')  # the mockup's ↗ sits left of centre here
        self.open_button.clicked.connect(lambda: self._emit_action('open'))
        self.copy_button = icon_button("⧉", "Copy link")
        self.copy_button.clicked.connect(lambda: self._emit_action('copy'))
        self.check_button = icon_button("⟳", "Check now")
        self.check_button.clicked.connect(lambda: self._emit_action('check'))
        self.cancel_button = icon_button("✕", "Cancel this upload")
        self.cancel_button.clicked.connect(lambda: self._emit_action('cancel'))
        self.more_button = icon_button("⋯", "More")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.more_button)
        self._actions = {}
        for text, name in self._MENU:
            act = self.menu.addAction(text)
            act.triggered.connect(lambda _=False, n=name: self._emit_action(n))
            self._actions[text] = act
        self.more_button.setMenu(self.menu)
        # The labelled button at the top of the 24 px line box, as the mockup's inline .b sits on its baseline
        buttons.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignTop)
        # Sized only while the button shows (a spacer takes no layout spacing of its own)
        self._button_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        buttons.addItem(self._button_gap)
        for button in (self.open_button, self.copy_button, self.check_button, self.cancel_button,
                       self.more_button):
            buttons.addWidget(button)
        self.open_button.hide()   # the Image host's own
        self.check_button.hide()
        actions.setMinimumHeight(ACTIONS_HEIGHT)
        row.addWidget(actions, 0, Qt.AlignmentFlag.AlignVCenter)

    # -- test and caller access

    def action(self, text: str):
        return self._actions[text]

    def button(self, text: str) -> Optional[QPushButton]:
        return self.action_button if self.action_button.text() == text else None

    def labelled_buttons(self) -> List[str]:
        return [b.text() for b in self.findChildren(QPushButton) if not b.isHidden()]

    def progress_text(self) -> str:
        return self._progress_text

    def _emit_action(self, name: str) -> None:
        self.action_requested.emit(self.host_id, name)

    def set_focused(self, focused: bool) -> None:
        self.setProperty('focused', 'true' if focused else 'false')
        _repolish(self)

    # -- state

    def _set_logo(self, display_name: str, image_host: bool) -> None:
        key = (self.host_id, image_host)
        if self._logo_key == key:
            return
        if self._logo is not None:
            self._logo.setParent(None)
            self._logo.deleteLater()
        icons = get_icon_manager()
        logo = None
        if icons is not None:
            make = icons.make_image_host_logo_label if image_host else icons.make_file_host_logo_label
            logo = make(self.host_id, LOGO_HEIGHT)
        if logo is None:
            logo = QLabel(display_name)
            logo.setProperty('journeyRole', 'hostName')
        else:
            _fit_logo(logo)
        logo.setToolTip(display_name)
        self._logo = logo
        self._logo_key = key
        self._logo_holder.insertWidget(0, logo)

    def _render(self) -> None:
        """The sentence: ``● word`` in its colour, then `` · details`` in text.secondary.

        Only the online, partial and offline colours are written into the text (they exist only in
        Python, and come from the journey's palette, so a theme switch reaches them at the next
        refresh); the rest is the label's own colour, text.secondary from the theme QSS, so it
        follows a theme switch at once.
        """
        word, key = self._status
        parts = list(self._parts)
        if self.data is not None and self.data.state == STATE_UPLOADING:
            if self._percent is not None:
                word = f"{word} {self._percent}%"  # "● Uploading 42%"
            parts.append(self._progress_text)
        details = "".join(f" · {part}" for part in parts if part)
        status = f"● {html.escape(word)}"
        if key in _STATUS_KEYS:
            status = f'<span style="color:{self.palette.status[key].name()}">{status}</span>'
        self.status_label.set_html(status + html.escape(details))

    def update_row(self, row: HostRow, *, running: bool, mine_uploading: bool, busy: bool,
                   switched_off: bool = False) -> None:
        self.data = row
        state = row.state
        self._set_logo(row.display_name, image_host=False)
        self.setProperty('hostState', state)
        _repolish(self)
        _repolish(self.link_label)  # its colour follows the row's state

        self._status = self._status_word(row)
        self._parts = self._time_parts(row)
        if state == STATE_FAILED and row.error:
            self._parts.append(row.error)

        label = _ROW_BUTTONS.get(state)
        self.action_button.setVisible(label is not None)
        self._set_button_gap(label is not None)
        if label:
            self.action_button.setText(label)

        has_url = bool(row.download_url)
        self.link_label.setVisible(has_url)
        self.link_label.set_value(row.download_url)
        font = self.link_label.font()
        font.setStrikeOut(state == STATE_OFFLINE)
        self.link_label.setFont(font)
        self.copy_button.setVisible(has_url and state in _COPY_STATES)

        uploading = state == STATE_UPLOADING
        self._bar_box.setVisible(uploading)
        if not uploading:
            self._live_progress = None
            self._progress_text = ""
            self._percent = None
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
        self._render()
        self.apply_context(running, mine_uploading, busy, switched_off=switched_off)

    def set_image_host(self, host_id: str, display_name: str, status: str, color_key: str,
                       details: List[str], *, can_open: bool, can_check: bool) -> None:
        """Show the gallery's image host: ``● <status>`` in ``color_key``, the details, and ↗ ⧉ ⟳.

        ↗ and ⧉ show when ``can_open`` (the gallery has a link), ⟳ when ``can_check``.
        The row emits 'open', 'copy' and 'check'.
        """
        self.data = None
        self.host_id = host_id
        self._set_logo(display_name, image_host=True)
        self._status = (status, color_key)
        self._parts = list(details)
        for widget in (self.link_label, self._bar_box, self.action_button, self.cancel_button,
                       self.more_button):
            widget.hide()
        self._set_button_gap(False)
        self.open_button.setVisible(can_open)
        self.copy_button.setVisible(can_open)
        self.check_button.setVisible(can_check)
        self._render()

    def _set_button_gap(self, shown: bool) -> None:
        self._button_gap.changeSize(BUTTON_GAP if shown else 0, 0,
                                    QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)
        self.action_button.parentWidget().layout().invalidate()

    def apply_context(self, running: bool, mine_uploading: bool, busy: bool,
                      switched_off: bool = False) -> None:
        """Enable what depends on the host's worker and the link checker.

        ``switched_off``: the host is off in Settings, so its button points to the one way to
        switch it on from here.
        """
        if self.data is None:
            return
        name = self.data.display_name
        self.action_button.setEnabled(running)
        if running:
            tip = ""
        elif switched_off:
            tip = f"{name} is switched off: use “{SEND_LINK_TEXT}”"
        else:
            tip = f"{name} isn't running"
        self.action_button.setToolTip(tip)
        can_cancel = running and mine_uploading
        self.cancel_button.setEnabled(can_cancel)
        self.cancel_button.setToolTip(
            "Cancel this upload" if can_cancel else f"{name} isn't uploading this gallery")
        self._actions["Reupload"].setEnabled(running)
        check = self._actions["Check now"]
        check.setEnabled(not busy)
        check.setToolTip(BUSY_TOOLTIP if busy else "")

    @staticmethod
    def _status_word(row: HostRow):
        """(word, colour key) for a file host's state."""
        state = row.state
        words = {
            STATE_ONLINE: ("Online", 'online'),
            STATE_OFFLINE: ("Offline", 'offline'),
            STATE_FAILED: ("Failed", 'offline'),
            STATE_UPLOADING: ("Uploading", 'partial'),
            STATE_PENDING: ("Queued", 'secondary'),
            STATE_NOT_SENT: ("Not sent", 'secondary'),
            STATE_DONE_UNCHECKED: ("Sent", 'secondary'),  # the details say whether a check could tell
        }
        return words.get(state, (state, 'secondary'))

    @staticmethod
    def _time_parts(row: HostRow) -> List[str]:
        """The details before the error or progress: absolute times as "20 Nov 14:09", checks as "2 h ago".

        A failed row shows when the attempt failed, not when an earlier one was sent (the mockup's
        "· 20 Nov 14:12 · <reason>").
        """
        state = row.state
        if state == STATE_FAILED:
            return [format_day_time(row.failed_ts)] if row.failed_ts else []
        if state in (STATE_UPLOADING, STATE_PENDING, STATE_NOT_SENT):
            return []  # the progress, or nothing: an earlier part's or upload's time would mislead
        parts = []
        if row.sent_ts:
            parts.append(f"sent {format_day_time(row.sent_ts)}")
        if state == STATE_ONLINE and row.checked_ts:
            parts.append(f"checked {format_time_ago(row.checked_ts)}")
        elif state == STATE_OFFLINE and row.checked_ts:
            parts.append(f"found offline {format_day_time(row.checked_ts)}")
        elif state == STATE_DONE_UNCHECKED and row.check_unknown and row.checked_ts:
            parts.append(f"checked {format_time_ago(row.checked_ts)}, result unknown")
        elif state == STATE_DONE_UNCHECKED:
            parts.append("not checked yet")
        return parts

    def set_progress(self, uploaded: int, total: int, speed_bps: float) -> None:
        if self.data is None or self.data.state != STATE_UPLOADING:
            return  # a late signal from an earlier upload must not colour the next one
        self._live_progress = (uploaded, total, speed_bps)
        self._show_progress(uploaded, total, speed_bps)
        self._render()

    def _show_progress(self, uploaded: int, total: int, speed_bps: Optional[float]) -> None:
        """The percent goes into the status word; the details read "167.2 of 398.1 MiB · 6.1 MiB/s"."""
        self._percent = max(0, min(100, round(uploaded * 100 / total))) if total else None
        self.progress_bar.setValue(self._percent or 0)
        parts = [_sizes_of(uploaded, total)] if total else []
        if speed_bps:
            parts.append(format_binary_rate(speed_bps / 1024, 1))
        self._progress_text = " · ".join(parts)


def _sizes_of(done: int, total: int) -> str:
    """"167.2 of 398.1 MiB": the unit once when both sizes share it, else "512.0 KiB of 2.0 GiB" (R4)."""
    first, second = format_binary_size(done, 1), format_binary_size(total, 1)
    number, _, unit = first.partition("\u00a0")
    if unit and second.endswith("\u00a0" + unit):
        first = number
    return f"{first} of {second}"


def _fit_logo(logo: QLabel) -> None:
    """At most LOGO_MAX_WIDTH wide (the mockup's max-width: 110px, object-fit: contain)."""
    pixmap = logo.pixmap()
    if pixmap is not None and not pixmap.isNull():
        if pixmap.deviceIndependentSize().width() > LOGO_MAX_WIDTH:
            ratio = pixmap.devicePixelRatio()
            logo.setPixmap(pixmap.scaled(
                int(LOGO_MAX_WIDTH * ratio), int(LOGO_HEIGHT * ratio),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
    logo.setMaximumWidth(LOGO_MAX_WIDTH)


# --------------------------------------------------------------------- steps

class _Step(QWidget):
    """One step: its circle on the timeline, and a card (.st) with a header and a body."""

    def __init__(self, title: str, number: int, palette: _Palette, parent=None):
        super().__init__(parent)
        self.title = title
        self.number = number
        self.palette = palette  # the journey's, set again at each refresh
        self.state = TODO
        self.circle_kind = TODO
        outer = QHBoxLayout(self)
        outer.setContentsMargins(TIMELINE_INDENT, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame()
        self.card.setProperty('journeyRole', 'stepCard')
        outer.addWidget(self.card)
        column = QVBoxLayout(self.card)
        column.setContentsMargins(11, 8, 11, 8)
        column.setSpacing(0)

        # The header (.st h5): the title, then the summary, then the actions on the right
        header = QHBoxLayout()
        header.setSpacing(2)  # with the glyphs' side bearings, the mockup's 3 px space between the words
        self.title_label = QLabel(title)
        self.title_label.setProperty('journeyRole', 'stepTitle')
        header.addWidget(self.title_label)
        self.summary = _label(role='summary')
        header.addWidget(self.summary, 1)
        # Hidden, like the body, until the first refresh gives the step its data
        self.actions_host = QWidget()
        self.actions_host.setProperty('journeyRole', 'headerActions')  # h5 is bold: so are its links
        self._header_actions = QHBoxLayout(self.actions_host)
        self._header_actions.setContentsMargins(0, 0, 0, 0)
        self._header_actions.setSpacing(2)
        self.actions_host.setVisible(False)
        header.addWidget(self.actions_host)
        column.addLayout(header)

        self.body_host = QWidget()
        self.body = QVBoxLayout(self.body_host)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(0)
        self.body_host.setVisible(False)
        self.summary.setText(LOADING_TEXT)
        column.addWidget(self.body_host)

        # On the timeline, outside the card: placed by hand, beside the card's top
        self.circle = QLabel(self)
        self.circle.setProperty('journeyRole', 'circle')
        self.circle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.circle.setGeometry(CIRCLE_LEFT, CIRCLE_TOP, CIRCLE_SIZE, CIRCLE_SIZE)
        self.set_circle(TODO, number)

    def set_focused(self, focused: bool) -> None:
        """Highlight the card (the QSS reads its ``focused`` property)."""
        self.card.setProperty('focused', 'true' if focused else 'false')
        _repolish(self.card)

    def header_actions(self) -> QHBoxLayout:
        """The header's right-hand side, for the step's buttons and links."""
        return self._header_actions

    def show_contents(self) -> None:
        self.body_host.setVisible(True)
        self.actions_host.setVisible(True)

    def set_state(self, state: str) -> None:
        """The step's state (done, attention, active or todo), shown by the circle of that kind."""
        self.state = state
        self.set_circle(state, self.number)

    def set_circle(self, kind: str, number: int) -> None:
        """✓ on the online colour (done) or accent.primary (posted); ! on the partial (attention) or
        offline colour (failed); the step number on border.default (todo) or progress.uploading (active).

        The fill is set on the widget from the journey's palette, so a theme switch reaches it at
        the next refresh.
        """
        if kind in _CIRCLE_STATUS:
            color = self.palette.status[_CIRCLE_STATUS[kind]]
        elif kind in _CIRCLE_TOKEN:
            color = self.palette.token(_CIRCLE_TOKEN[kind])
        else:
            raise ValueError(f"Unknown circle kind {kind!r}")
        self.circle_kind = kind
        if kind in (DONE, POSTED):
            glyph = "✓"
        elif kind in (ATTENTION, FAILED):
            glyph = "!"
        else:
            glyph = str(number)
        self.circle.setText(glyph)
        self.circle.setProperty('journeyCircle', kind)
        self.circle.setStyleSheet(f"background-color: {color.name()};")

    def text(self) -> str:
        """Every text the step shows (hidden widgets left out)."""
        parts = [l.text() for l in self.findChildren(QLabel) if l.text() and l.isVisibleTo(self)]
        parts += [w.value() for w in self.findChildren(ValueText) if w.value() and w.isVisibleTo(self)]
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
    status_message = pyqtSignal(str)  # a result to show; the window's status line takes it

    def __init__(self, main_window, gallery_path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryJourney")
        self._mw = main_window
        self.gallery_path = gallery_path
        self._item = None
        self._snapshot: Optional[GallerySnapshot] = None
        self._line_color = get_color_token('border.light')  # the theme QSS sets it (lineColor)
        self._palette = _Palette()  # read again at each refresh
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
        self._focused: Optional[QWidget] = None  # a host row or a step: it has set_focused
        self._scroll: Optional[QScrollArea] = None

        self._build_ui()

        self._checker = get_single_link_checker(main_window)
        self._checker.busy_changed.connect(self._on_busy_changed)
        self._checker.refused.connect(self._on_check_refused)
        self._checker.finished.connect(self._on_check_finished)

    # ------------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        # No scroll area of its own: the window's body scrolls as one page (set_scroll_area)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, CARD_GAP)
        layout.setSpacing(CARD_GAP)

        self._steps: Dict[str, _Step] = {}
        for index, name in enumerate(STEP_NAMES):
            step = _Step(name, index + 1, self._palette)
            self._steps[name] = step
            layout.addWidget(step)
        layout.addStretch(1)

        self._build_images_step(self._steps["Images"])
        self._build_image_host_step(self._steps["Image host"])
        self._build_file_hosts_step(self._steps["File hosts"])
        self._build_bbcode_step(self._steps["BBCode"])
        self._build_forum_step(self._steps["Forum"])

    # The timeline's line (.tl:before): painted here, behind the circles

    def _get_line_color(self) -> QColor:
        return self._line_color

    def _set_line_color(self, color: QColor) -> None:
        self._line_color = QColor(color)
        self.update()

    lineColor = pyqtProperty(QColor, fget=_get_line_color, fset=_set_line_color)

    def timeline_rect(self) -> QRect:
        """2 px at x = 9, from 10 px below the first card's top to 10 px above the timeline's end
        (the last card's bottom and its 8 px margin)."""
        steps = list(self._steps.values())
        top = steps[0].geometry().top() + LINE_INSET
        end = steps[-1].geometry().bottom() + 1 + CARD_GAP - LINE_INSET
        return QRect(LINE_X, top, LINE_WIDTH, max(0, end - top))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(self.timeline_rect(), self._line_color)
        painter.end()

    def _build_images_step(self, step: _Step) -> None:
        actions = step.header_actions()
        self.start_button = styled_button("Start", primary=True)
        self.start_button.clicked.connect(self._with_item(self._start))
        self.retry_button = styled_button("Retry", primary=True)
        self.retry_button.clicked.connect(lambda: self._delegate('retry_selected_via_menu'))
        self.rescan_button = styled_button("Rescan", primary=True)
        self.rescan_button.clicked.connect(lambda: self._delegate('rescan_additive_via_menu'))
        self.folder_button = icon_button("📂", "Open folder")
        self.folder_button.clicked.connect(lambda: self._delegate('open_folders_via_menu'))
        self.see_files_link = link_label("See files")
        self.see_files_link.setContentsMargins(0, 0, 0, 2)  # on the title's baseline, as in the mockup
        self.see_files_link.linkActivated.connect(lambda _text: self.show_files_requested.emit())
        # One of Start / Retry / Rescan at most, then 📂 (.ic's 2 px margin) and the link right after it
        actions.setSpacing(0)
        for widget in (self.start_button, self.retry_button, self.rescan_button):
            actions.addWidget(widget)
        actions.addSpacing(2)
        actions.addWidget(self.folder_button)
        actions.addWidget(self.see_files_link)
        step.actions_host.setMinimumHeight(ACTIONS_HEIGHT)  # 📂 is always there: a header with buttons

        # Below the header, only while there is something to show: the error, the progress bar
        step.body.setContentsMargins(0, BAR_GAP, 0, 0)
        step.body.setSpacing(BAR_GAP)
        self.images_error = _wrapped_text('error')
        self.images_error.set_document_margin(0)
        step.body.addWidget(self.images_error)
        self.images_bar = _bar()
        step.body.addWidget(self.images_bar)

    def _build_image_host_step(self, step: _Step) -> None:
        # The file hosts' row, with the Image host's ↗ ⧉ ⟳ (set_image_host)
        self.image_host_row = _HostRow('imx', self._palette)
        self.image_host_row.action_requested.connect(self._on_image_host_action)
        step.body.addWidget(self.image_host_row)
        self.open_gallery_button = self.image_host_row.open_button
        self.copy_gallery_button = self.image_host_row.copy_button
        self.image_check_button = self.image_host_row.check_button

    def _build_file_hosts_step(self, step: _Step) -> None:
        # "+ Send to another host": the hosts switched off in Settings (every switched-on host has a row)
        self.send_link = link_label(SEND_LINK_TEXT)
        self.send_link.setToolTip("Switch on a host and upload this gallery to it")
        self.send_link.linkActivated.connect(lambda _text: self._show_send_menu())
        self.send_link.setVisible(False)
        step.header_actions().addWidget(self.send_link)
        self._hosts_layout = QVBoxLayout()
        self._hosts_layout.setSpacing(0)  # each row draws its own line above
        step.body.addLayout(self._hosts_layout)

    def _build_bbcode_step(self, step: _Step) -> None:
        # The header: Copy (.b), then ↻ and ⤢, bold as the h5 makes them (theme QSS). In the mockup's
        # 24 px .ic boxes a regular glyph needs IC_SIDE either side, but bold ink sits 1 px further left,
        # so the boxes go flush right, 4 px apart: Copy and both glyphs land on the mockup's pixels
        actions = step.header_actions()
        self.bbcode_copy_button = styled_button("Copy")
        self.bbcode_copy_button.clicked.connect(
            self._with_item(lambda it: self._mw.copy_bbcode_to_clipboard(it.path)))
        self.regenerate_button = icon_button("↻", "Regenerate")
        self.regenerate_button.clicked.connect(
            self._with_item(lambda it: self._mw.regenerate_bbcode_for_gallery(it.path)))
        self.full_view_button = icon_button("⤢", "Open full")
        self.full_view_button.clicked.connect(
            self._with_item(lambda it: self._mw.view_bbcode_files(it.path)))
        actions.addWidget(self.bbcode_copy_button, 0, Qt.AlignmentFlag.AlignTop)
        actions.addSpacing(BUTTON_GAP)       # 4 px, as the host rows' button
        actions.addWidget(self.regenerate_button)
        actions.addSpacing(2 * IC_SIDE)      # 4 px: two borders and the margin
        actions.addWidget(self.full_view_button)
        self._bbcode_buttons = (self.bbcode_copy_button, self.regenerate_button, self.full_view_button)

        # The box (.code), 6 px below the header: the first lines, unwrapped
        step.body.setContentsMargins(0, CODE_GAP, 0, 0)
        self.preview_label = _CodeText()
        step.body.addWidget(self.preview_label)

    def _build_forum_step(self, step: _Step) -> None:
        # "+ Post somewhere else" once the gallery has a post; before that, the row's Post does it
        self.post_elsewhere_link = link_label(POST_ELSEWHERE_TEXT)
        self.post_elsewhere_link.setToolTip("Post this gallery to another forum")
        self.post_elsewhere_link.linkActivated.connect(
            self._with_item(lambda it: self._mw.open_forum_composer([it.db_id])))
        self.post_elsewhere_link.setVisible(False)
        step.header_actions().addWidget(self.post_elsewhere_link)
        self._forum_rows: List[_PostRow] = []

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

    def forum_rows(self) -> List[_PostRow]:
        return list(self._forum_rows)

    def set_scroll_area(self, area: Optional[QScrollArea]) -> None:
        """The scroll area that holds the journey (the window's body); focus_host scrolls it."""
        self._scroll = area

    def scroll_bar_value(self) -> int:
        return self._scroll.verticalScrollBar().value() if self._scroll is not None else 0

    # -------------------------------------------------------------- refresh

    def refresh(self, item, snapshot: GallerySnapshot) -> None:
        """Show the item and snapshot. Safe to call on every change."""
        self._item = item
        self._snapshot = snapshot
        self._palette = _Palette()  # once per refresh: a theme switch shows from here on
        for step in self._steps.values():
            step.palette = self._palette
            step.show_contents()  # the first refresh gives every step its data
        self.image_host_row.palette = self._palette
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

    def set_progress(self, completed: int, total: int, speed_bps: Optional[float] = None) -> None:
        """Live image-upload progress; without a speed, the item's live speed is shown when it has one."""
        if self._item is None:
            return
        self._steps["Images"].summary.setText(self._images_count(completed, total, speed_bps))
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
        self._focus(row)

    def focus_step(self, name: str) -> None:
        """Scroll to a step and highlight its card for 1500 ms."""
        self._focus(self._steps[name])

    def _focus(self, target: QWidget) -> None:
        self._clear_focus()
        self._focused = target
        target.set_focused(True)
        self._scroll_to_focused()
        self._scroll_timer.start(0)  # again once the layout has settled
        self._focus_timer.start(FOCUS_MS)

    def _scroll_to_focused(self) -> None:
        if self._focused is None or self._scroll is None:
            return
        content = self._scroll.widget()
        if content is not None and content.layout() is not None:
            content.layout().activate()
        self._scroll.ensureWidgetVisible(self._focused)

    def _clear_focus(self) -> None:
        if self._focused is not None:
            self._focused.set_focused(False)
            self._focused = None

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
            summary = "not started"
        elif total > 0:
            summary = self._images_count(uploaded, total)
        else:
            summary = status_label(status)
        step.summary.setText(summary)

        failed = status in _FAILED_STATUSES
        if status == 'completed':
            step.set_state(DONE)
        elif status in _ACTIVE_STATUSES:
            step.set_state(ACTIVE)
        elif failed or status == 'incomplete':
            step.set_state(ATTENTION)
        else:
            step.set_state(TODO)
        if failed:
            step.set_circle(FAILED, step.number)

        show_error = failed and bool(item.error_message)
        self.images_error.setVisible(show_error)
        self.images_error.set_value(item.error_message or "")
        set_status_color(self.images_error, 'offline', self._palette.status)
        uploading = status == 'uploading'
        self.images_bar.setVisible(uploading)
        self.images_bar.setValue(int(uploaded * 100 / total) if total else 0)
        step.body_host.setVisible(show_error or uploading)

        self.start_button.setVisible(status in _START_STATUSES)
        self.retry_button.setVisible(status in ('failed', 'upload_failed'))
        self.rescan_button.setVisible(status == 'scan_failed')

    def _images_count(self, uploaded: int, total: int, speed_bps: Optional[float] = None) -> str:
        """'41 of 87 uploaded', and ' · 6.1 MiB/s' while uploading at a known speed.

        The speed is the one given, else the queue item's live speed (the table's Speed column).
        """
        text = f"{uploaded} of {total} uploaded"
        item = self._item
        if speed_bps is None and item is not None and item.status == 'uploading':
            speed_bps = (getattr(item, 'current_kibps', 0) or 0) * 1024
        if speed_bps:
            text += f" · {format_binary_rate(speed_bps / 1024)}"
        return text

    # ----------------------------------------------------------- Image host

    def _refresh_image_host(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["Image host"]
        host_id = item.image_host_id or 'imx'
        status = item.status
        has_images = (item.uploaded_images or 0) > 0 or status == 'completed'
        states = image_online_states(snapshot.images, snapshot.image_scan, item.finished_time)
        counts = {k: sum(1 for s in states.values() if s == k)
                  for k in (IMAGE_ONLINE, IMAGE_OFFLINE, IMAGE_NOT_CHECKED)}

        details = [f"gallery {item.gallery_id}"] if item.gallery_id else []
        if not has_images:
            word, key = "not uploaded yet", 'secondary'
            state = ACTIVE if status in _ACTIVE_STATUSES else TODO
        else:
            n = len(states) or (item.uploaded_images or 0)
            checked = counts[IMAGE_ONLINE] + counts[IMAGE_OFFLINE]
            if checked == 0:
                word, key = "not checked", 'secondary'
            else:
                if counts[IMAGE_OFFLINE]:
                    word, key = f"{counts[IMAGE_OFFLINE]}/{n} offline", 'offline'
                else:
                    word, key = f"{counts[IMAGE_ONLINE]}/{n} online", 'online'
                scan_ts = (snapshot.image_scan or {}).get('checked_ts')
                if scan_ts:
                    details.append(f"checked {format_time_ago(scan_ts)}")
                if counts[IMAGE_NOT_CHECKED]:
                    details.append(f"{counts[IMAGE_NOT_CHECKED]} not checked")
            if status == 'completed':
                state = ATTENTION if counts[IMAGE_OFFLINE] else DONE
            else:
                # Still uploading, or stopped part way (failed, paused): not in progress then
                state = ACTIVE if status in _ACTIVE_STATUSES else TODO
        step.summary.setText("")
        step.set_state(state)
        self.image_host_row.set_image_host(
            host_id, get_display_name(host_id), word, key, details,
            can_open=status == 'completed' and bool(item.gallery_url), can_check=has_images)
        self._apply_enablement()

    def _on_image_host_action(self, _host_id: str, action: str) -> None:
        if action == 'open':
            self._delegate('open_gallery_links_via_menu')
        elif action == 'copy':
            self._copy_gallery_link()
        elif action == 'check':
            self._check_images()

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
            if row is self._focused:
                self._focused = None
            self._hosts_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        for index, data in enumerate(rows):
            row = self._rows.get(data.host_id)
            if row is None:
                row = _HostRow(data.host_id, self._palette)
                row.action_requested.connect(self._on_host_action)
                self._rows[data.host_id] = row
            row.palette = self._palette
            self._hosts_layout.removeWidget(row)
            self._hosts_layout.insertWidget(index, row)
            running, mine = self._worker_state(data.host_id)
            row.update_row(data, running=running, mine_uploading=mine, busy=busy,
                           switched_off=self._switched_off(data.host_id))

        step.summary.setText(self._file_hosts_summary(rows))
        self.send_link.setVisible(_get_manager(self._mw) is not None and bool(self.send_to_another_host_hosts()))

        # A host never sent to doesn't hold the step back: every enabled host has a row (as "good of sent")
        states = {r.state for r in rows} - {STATE_NOT_SENT}
        if states & {STATE_OFFLINE, STATE_FAILED}:
            state = ATTENTION
        elif states & {STATE_UPLOADING, STATE_PENDING}:
            state = ACTIVE
        elif states and states <= {STATE_ONLINE, STATE_DONE_UNCHECKED}:
            state = DONE
        else:
            state = TODO
        step.set_state(state)

    @staticmethod
    def _file_hosts_summary(rows: List[HostRow]) -> str:
        """"3 of 5 good · one archive, 398.1 MiB" (or "· 3 parts, <size>").

        Good of sent: Online, Uploading, Queued and Sent count as good (good_host_count); a host
        never sent to isn't counted. The archive is the largest one any host received.
        """
        if not rows:
            return "No file hosts enabled"
        sent = sent_host_count(rows)
        if not sent:
            return "not sent yet"
        summary = f"{good_host_count(rows)} of {sent} good"
        sized = [r for r in rows if r.file_size]
        if sized:
            biggest = max(sized, key=lambda r: r.file_size)
            what = "one archive" if biggest.part_count <= 1 else f"{biggest.part_count} parts"
            summary += f" · {what}, {format_binary_size(biggest.file_size, 1)}"
        return summary

    # -------------------------------------------------- Send to another host

    def send_to_another_host_hosts(self) -> List[str]:
        """The host ids with a config that are switched off in Settings, in the File Hosts column's order.

        Empty until a snapshot has said which hosts are switched on.
        """
        enabled = self._snapshot.enabled_host_ids if self._snapshot is not None else None
        if enabled is None:
            return []
        try:
            configured = get_config_manager().get_all_host_ids()
        except Exception as e:
            log(f"Could not read the file host configs: {e}", level="warning", category="ui")
            return []
        switched_on = set(enabled)
        return sorted((h for h in configured if h not in switched_on), key=str.lower)

    def _switched_off(self, host_id: str) -> bool:
        """Off in Settings, by the snapshot's list (False while that is unknown)."""
        enabled = self._snapshot.enabled_host_ids if self._snapshot is not None else None
        return enabled is not None and host_id not in enabled

    def send_menu(self) -> QMenu:
        """One entry per switched-off host; picking one asks, then switches it on and uploads."""
        menu = QMenu(self)
        for host_id in self.send_to_another_host_hosts():
            action = menu.addAction(get_display_name(host_id))
            action.triggered.connect(lambda _=False, h=host_id: self.send_to_host(h))
        return menu

    def _show_send_menu(self) -> None:
        if self._item is None:
            return
        link = self.send_link
        menu = self.send_menu()
        menu.exec(link.mapToGlobal(link.rect().bottomLeft()))
        menu.deleteLater()  # a new one each time: the switched-off hosts may have changed

    def send_to_host(self, host_id: str) -> None:
        """Ask, then hand the send to the file host controller (send_after_spinup), which switches
        the host on as Settings does and queues the upload once it has started."""
        item = self._item
        if item is None or _get_manager(self._mw) is None:
            return
        name = get_display_name(host_id)
        answer = QMessageBox.question(
            self, "Send to another host", f"Switch on {name} and upload this gallery to it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._mw.file_host_controller.send_after_spinup(item.path, host_id)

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
        self.status_message.emit(message)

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
            row.apply_context(running, mine, busy, switched_off=self._switched_off(host_id))

        host_id = item.image_host_id or 'imx'
        can = self._checker.can_check_image(host_id)
        self.image_check_button.setEnabled(can and not busy)
        if busy:
            self.image_check_button.setToolTip(BUSY_TOOLTIP)
        elif not can:
            self.image_check_button.setToolTip(NO_IMX_LOGIN_TOOLTIP)
        else:
            self.image_check_button.setToolTip("Check now")

    # --------------------------------------------------------------- BBCode

    def _refresh_bbcode(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["BBCode"]
        completed = item.status == 'completed'
        step.set_state(DONE if completed else TODO)
        for b in self._bbcode_buttons:
            b.setVisible(completed)
        # With its buttons the header is the 24 px line box; without, a 16 px text line
        step.actions_host.setMinimumHeight(ACTIONS_HEIGHT if completed else 0)
        step.body_host.setVisible(completed)  # no box, and no gap for it
        if not completed:
            step.summary.setText("made once the upload finishes")
            self._preview_key = None
            return

        step.summary.setText(f"built from the links above · template {item.template_name}")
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
        # The first lines only, each clipped at the box's edge as the mockup's; ⤢ opens the whole text
        shown = "\n".join((text or "").splitlines()[:PREVIEW_LINES])
        self.preview_label.set_value(shown or "No BBCode yet.")

    # ---------------------------------------------------------------- Forum

    def _refresh_forum(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["Forum"]
        completed = item.status == 'completed'
        posts = snapshot.forum_posts
        colors = self._palette.status
        # The status colours are in it, so a theme switch reaches the rows at the next refresh
        signature = (completed, item.db_id,
                     tuple((p.get('id'), p.get('status'), p.get('posted_url'), p.get('posted_ts'),
                            p.get('last_error'), p.get('forum_fk'), p.get('target_id')) for p in posts),
                     tuple((d.get('forum_fk'), d.get('forum_name'), d.get('target_id'), d.get('target_name'))
                           for d in snapshot.destinations),
                     tuple(color.name() for color in colors.values()))
        if signature == self._forum_signature:
            return
        self._forum_signature = signature

        step.clear_body()
        self._forum_rows = []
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
        # ✓ on accent.primary once anything is posted, stale or not
        if statuses & {'posted', 'stale'}:
            step.set_circle(POSTED, step.number)
        elif 'failed' in statuses:
            step.set_circle(FAILED, step.number)

        step.summary.setText("")  # the mockup's Forum header has none: the rows say it
        self.post_elsewhere_link.setVisible(bool(posts))
        if posts:
            for post in posts:
                self._add_forum_row(self._post_row(post, names, forum_names))
            return

        # "Not posted · <effective destination>", with Post once the BBCode exists
        if snapshot.destinations:
            where = ", ".join(self._destination_text(d.get('forum_fk'), d.get('target_id'), names,
                                                     forum_names, d.get('kind'))
                              for d in snapshot.destinations)
        else:
            where = "no forum destination is set for this gallery's tab"
        row = _PostRow()
        row.text_label.set_parts([("Not posted", None), (f" · {where}", 'muted')], self._palette)
        if completed:
            row.add_button("Post").clicked.connect(
                self._with_item(lambda it: self._mw.open_forum_composer([it.db_id])))
        self._add_forum_row(row)

    def _add_forum_row(self, row: _PostRow) -> None:
        self._steps["Forum"].body.addWidget(row)
        self._forum_rows.append(row)

    @staticmethod
    def _destination_text(forum_fk, target_id, names, forum_names, kind) -> str:
        dest = names.get((forum_fk, target_id)) or {}
        forum = forum_names.get(forum_fk) or f"Forum {forum_fk}"
        target = dest.get('target_name') or (f"{kind} {target_id}" if kind else str(target_id))
        return f"{forum} › {target}"

    def _post_row(self, post: dict, names, forum_names) -> _PostRow:
        """**Board › Section** · posted 20 Nov 14:20, then " · out of date" (partial) for a stale post,
        or " · failed" (offline) and the reason for a failed one. Update post for a stale post, ↗ for
        one with a link."""
        status = post.get('status') or ""
        where = self._destination_text(post.get('forum_fk'), post.get('target_id'), names, forum_names,
                                       post.get('kind'))
        parts = [(where, 'bold')]
        when = format_day_time(post.get('posted_ts'))
        if when:
            parts.append((f" · posted {when}", 'muted'))
        if status == 'stale':
            parts += [(" · ", None), ("out of date", 'partial')]
        elif status == 'failed':
            parts += [(" · ", None), ("failed", 'offline')]
            if post.get('last_error'):
                parts.append((f" · {post['last_error']}", 'muted'))
        elif status != 'posted':
            parts.append((f" · {status or 'unknown'}", 'muted'))  # queued, posting

        row = _PostRow()
        row.text_label.set_parts(parts, self._palette)
        if status == 'stale':
            row.update_button = row.add_button("Update post")
            row.update_button.clicked.connect(
                lambda _=False, pid=post.get('id'): self._mw.update_forum_post_from_ui(pid))
        url = post.get('posted_url')
        if url:
            self._forum_open_buttons.append(row.add_open(url))
        return row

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
