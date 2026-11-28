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

from PyQt6.QtCore import QRect, Qt, QThreadPool, QTimer, QUrl, pyqtProperty, pyqtSignal
from PyQt6.QtGui import (
    QColor, QDesktopServices, QFontDatabase, QPainter, QTextBlockFormat, QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSpacerItem, QTextEdit, QToolButton, QVBoxLayout, QWidget,
)

from src.core.file_host_config import get_config_manager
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
from src.gui.widgets.gallery_properties_panel import DASH
from src.gui.widgets.gallery_style import (
    GLYPH_NUDGE_PROPERTY, icon_button as glyph_button, link_label, styled_button,
)
from src.gui.widgets.gallery_widgets import StatusDot, ValueText, icon_button, repolish as _repolish
from src.gui.table_row_manager import format_timestamp_for_display, format_transfer_text
from src.gui import theme_manager
from src.gui.theme_manager import get_color_token, get_online_status_colors
from src.processing.tasks import BackgroundTask
from src.utils.artifact_finder import resolve_gallery_bbcode
from src.utils.format_utils import format_binary_rate, format_binary_size, format_day_time, format_time_ago
from src.utils.logger import log

STEP_NAMES = ("Images", "Image host", "File hosts", "BBCode", "Forum")

# Step states. Each is also the kind of the circle that shows it (see _Step.set_state).
DONE, ATTENTION, FAILED, ACTIVE, TODO = 'done', 'attention', 'failed', 'active', 'todo'
# A circle's fill: a status colour (get_online_status_colors); active and todo take the border.default token
_CIRCLE_STATUS = {DONE: 'online', ATTENTION: 'partial', FAILED: 'offline'}
_CIRCLE_GLYPH = {DONE: "✓", ATTENTION: "!", FAILED: "!"}
_NEUTRAL_TOKEN = 'border.default'

# Row columns, set once for every step's rows (host rows and forum rows), so they line up
# across the steps. The link stretches; the actions fit their content.
ROW_COLUMNS = {'name': 120, 'status': 100, 'sent': 105, 'checked': 105}
ROW_ORDER = ('name', 'status', 'sent', 'checked', 'link', 'actions')

# Geometry the journey keeps from the mockup (theme-check.html: .tl, .st, .n, .row), in pixels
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
ROW_LINE = 15            # the host row text's line box: Segoe UI 11.5 px at line-height normal
ACTIONS_HEIGHT = 24      # buttons sit in a 24 px line box there (22 px .ic / .b on the text's baseline)
BUTTON_GAP = 2           # the mockup's .b ends 4 px before the next .ic: 2 more than the icons' 2 px
BAR_WIDTH, BAR_GAP = 230, 5
FOCUS_MS = 1500
BODY_GAP = 6             # between a step's title, its fields and its buttons
FIELD_LABEL_WIDTH = 90   # the label column of a step's fields
PREVIEW_LINES = 3        # the BBCode box shows the first lines; View BBCode opens the whole text

_START_STATUSES = ('ready', 'paused', 'incomplete')
_ACTIVE_STATUSES = ('uploading', 'queued', 'scanning', 'validating')
_FAILED_STATUSES = ('failed', 'upload_failed', 'scan_failed')
# Host states whose upload finished, so a link check makes sense
_SENT_STATES = (STATE_ONLINE, STATE_OFFLINE, STATE_DONE_UNCHECKED)
# Rows that show ⧉ beside ⋯ (the mockup's Online row; Sent is the same with no check yet).
# An offline link is dead: its Copy link stays in the ⋯ menu.
_COPY_STATES = (STATE_ONLINE, STATE_DONE_UNCHECKED)
SEND_LINK_TEXT = "+ Send to another host"
POST_TO_FORUM_TEXT = "Post to Forum…"
POST_TO_FORUM_LOCKED_TIP = "Available once the upload has completed"
NO_DESTINATION_TEXT = "No destination set for this tab"
BBCODE_NOT_MADE_TEXT = "Not made yet"
_ROW_BUTTONS = {STATE_NOT_SENT: "Upload", STATE_FAILED: "Retry", STATE_OFFLINE: "Reupload"}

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

_STATUS_KEYS = ('online', 'partial', 'offline')


class _Palette:
    """The theme's colours, read once per refresh: reading one asks the settings which theme is
    on, too slow for every row render and progress tick. A theme switch shows at the next refresh."""

    def __init__(self):
        self.is_dark = theme_manager.is_dark_mode()  # through the module, so one patch covers every reader
        self.status = get_online_status_colors(self.is_dark)

    def token(self, path: str) -> QColor:
        return get_color_token(path, self.is_dark)


def _bar() -> QProgressBar:
    """The theme's progress bar (text off, 0 to 100), for the host rows until their rebuild."""
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setTextVisible(False)
    bar.setMinimumWidth(1)  # its default minimum would widen a narrow column
    return bar


def _color_text(widget: QWidget, color: Optional[QColor]) -> None:
    """Colour a widget's text (or give the theme's own colour back with None).

    A widget stylesheet, since the theme's own ``QWidget`` colour rule outranks a palette (and the
    app's ``online-status`` rules aren't in the assembled theme). The colours are the journey's
    palette, so a theme switch shows at the next refresh.
    """
    widget.setStyleSheet(f"color: {color.name()};" if color is not None else "")


def _error_line() -> ValueText:
    """A read-only ``Error: <text>`` line, hidden until it has text; ``_paint_error`` colours it."""
    line = ValueText()
    line.set_document_margin(0)
    line.setVisible(False)
    return line


def _paint_error(line: ValueText, text: str, palette: _Palette) -> None:
    """Show ``Error: <text>`` in the offline colour; hide the line when there is no text."""
    line.set_value(f"Error: {text}" if text else "")
    _color_text(line, palette.status['offline'])
    line.setVisible(bool(text))


def _fields_grid() -> QGridLayout:
    """A step's fields: a label column and a value column, as the Details column's."""
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(0)
    grid.setVerticalSpacing(2)
    grid.setColumnMinimumWidth(0, FIELD_LABEL_WIDTH)
    grid.setColumnStretch(1, 1)
    return grid


def _add_field(grid: QGridLayout, text: str, value: QWidget) -> QLabel:
    """A ``Label:`` and its value on the next row of the grid; returns the label."""
    row = grid.rowCount()
    label = QLabel(text)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
    grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignTop)
    return label


def _field_value() -> QLabel:
    label = QLabel()
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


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
    """A host row's first line: the coloured status, then the details, wrapping as one sentence.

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


class _CodeText(ValueText):
    """The BBCode preview: the theme's own text box, in the system's fixed font (the one place
    the window uses it), its lines never wrapped (the box's edge clips them) and the box as tall
    as its lines."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty('plainLook', 'false')  # the theme's own box, unlike the plain values
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.setMinimumWidth(1)  # a long line is clipped, not a reason to widen the window

    def _fit(self) -> None:
        # The theme's border and padding sit around the lines: the box is the lines plus whatever they leave
        super()._fit()
        frame = self.height() - self.contentsRect().height()
        self.setFixedHeight(int(self.document().size().height()) + frame)


class _ColumnRow(QFrame):
    """One row of a step's table: a grid whose columns are ROW_COLUMNS, then the link (it stretches)
    and the actions (they fit their content). Every step's rows share the widths, so they line up.

    ``cell(column)`` is the widget of a column (made on first use; ``span`` makes it cover more
    columns, for a cell that has no column of its own). A row has a divider above it and, once
    ``set_error`` gives it text, an ``Error:`` line under it. The host rows (Task 7) are these rows.
    """

    def __init__(self, parent=None, header: bool = False):
        super().__init__(parent)
        self.setObjectName('journeyRow')
        self.setProperty('focused', 'false')
        self.setProperty('rowHeader', 'true' if header else 'false')
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, ROW_PADDING, 0, ROW_PADDING)
        self._grid.setHorizontalSpacing(ROW_GAP)
        self._grid.setVerticalSpacing(0)
        self._grid.setColumnStretch(ROW_ORDER.index('link'), 1)
        self._cells: Dict[str, QWidget] = {}
        self.error_text: Optional[ValueText] = None

    def cell(self, column: str, span: int = 1) -> QWidget:
        """The widget at a column, with a zero-margin layout for the caller's widgets."""
        cell = self._cells.get(column)
        if cell is None:
            cell = QWidget()
            box = QHBoxLayout(cell)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(2)
            if column in ROW_COLUMNS and span == 1:
                cell.setFixedWidth(ROW_COLUMNS[column])
            else:
                cell.setMinimumWidth(1)
            self._grid.addWidget(cell, 0, ROW_ORDER.index(column), 1, span, Qt.AlignmentFlag.AlignTop)
            self._cells[column] = cell
        return cell

    def add_to_cell(self, column: str, widget: QWidget, span: int = 1) -> QWidget:
        self.cell(column, span).layout().addWidget(widget)
        return widget

    def set_error(self, text: str, palette: _Palette) -> None:
        """The ``Error: <text>`` line under the row, in the offline colour; none when ``text`` is empty."""
        if self.error_text is None:
            if not text:
                return
            self.error_text = _error_line()
            self._grid.addWidget(self.error_text, 1, 0, 1, len(ROW_ORDER))
        _paint_error(self.error_text, text, palette)

    def set_focused(self, focused: bool) -> None:
        self.setProperty('focused', 'true' if focused else 'false')
        _repolish(self)


class _PostRow(_ColumnRow):
    """One forum post, or the gallery's not-posted row: Destination | Status | Posted | Link, then the
    row's buttons. The link takes the Checked column's place too, which a post doesn't have."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.destination = ValueText()
        self.destination.set_document_margin(0)
        self.add_to_cell('name', self.destination)
        self.status = QLabel()
        self.add_to_cell('status', self.status)
        self.posted = QLabel()
        self.add_to_cell('sent', self.posted)
        self.link = ValueText()
        self.link.set_document_margin(0)
        self.add_to_cell('checked', self.link, span=2)
        self.update_button: Optional[QPushButton] = None
        self.open_button: Optional[QPushButton] = None
        for widget in (self.destination, self.link):
            widget.setMinimumWidth(1)

    def show_post(self, destination: str, word: str, health: Optional[str], posted_ts, url: str,
                  palette: _Palette) -> None:
        """The row's words. ``health`` is the status word's colour: 'online', 'partial', 'offline' or None."""
        self.destination.set_value(destination)
        self.status.setText(word)
        self.status.setProperty('online-status', health)  # the app's name for it (labels.qss)
        _color_text(self.status, palette.status[health] if health else None)
        shown, tip = format_timestamp_for_display(posted_ts)
        self.posted.setText(shown)
        self.posted.setToolTip(tip)
        self.link.set_value(url or "")

    def add_button(self, text: str) -> QPushButton:
        button = QPushButton(text)
        self.add_to_cell('actions', button)
        return button

    def add_open(self, url: str) -> QPushButton:
        button = icon_button('open_in_new', "Open Link")
        button.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
        self.add_to_cell('actions', button)
        self.open_button = button
        return button

    def labelled_buttons(self) -> List[str]:
        return [b.text() for b in self.findChildren(QPushButton) if b.text() and not b.isHidden()]


def _header_row(*columns) -> _ColumnRow:
    """A table's header: the column names in bold, in the columns of the rows below (a (column, text, span) each)."""
    row = _ColumnRow(header=True)
    for column, text, span in columns:
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        row.add_to_cell(column, label, span)
    return row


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
        self.open_button = glyph_button("↗", "Open gallery")
        self.open_button.setProperty(GLYPH_NUDGE_PROPERTY, 'arrow')  # the mockup's ↗ sits left of centre here
        self.open_button.clicked.connect(lambda: self._emit_action('open'))
        self.copy_button = glyph_button("⧉", "Copy link")
        self.copy_button.clicked.connect(lambda: self._emit_action('copy'))
        self.check_button = glyph_button("⟳", "Check now")
        self.check_button.clicked.connect(lambda: self._emit_action('check'))
        self.cancel_button = glyph_button("✕", "Cancel this upload")
        self.cancel_button.clicked.connect(lambda: self._emit_action('cancel'))
        self.more_button = glyph_button("⋯", "More")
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
    """One step: its circle on the timeline, and a card with the step's name, its body and its buttons.

    The header is the name and nothing else. The body holds the step's fields and rows; the
    ``button_row`` ends it (``add_button`` puts a button in it, left-aligned).
    """

    def __init__(self, title: str, number: int, palette: _Palette, parent=None):
        super().__init__(parent)
        self.title = title
        self.number = number
        self.palette = palette  # the journey's, set again at each refresh
        self.state = TODO
        outer = QHBoxLayout(self)
        outer.setContentsMargins(TIMELINE_INDENT, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame()
        self.card.setObjectName('journeyStepCard')
        self.card.setProperty('focused', 'false')
        outer.addWidget(self.card)
        column = QVBoxLayout(self.card)
        column.setContentsMargins(11, 8, 11, 8)
        column.setSpacing(BODY_GAP)

        self.header = QHBoxLayout()
        self.title_label = QLabel(title)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.header.addWidget(self.title_label)
        column.addLayout(self.header)

        # Hidden, like the card's rows, until the first refresh gives the step its data
        self.body_host = QWidget()
        host = QVBoxLayout(self.body_host)
        host.setContentsMargins(0, 0, 0, 0)
        host.setSpacing(BODY_GAP)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(BODY_GAP)
        host.addLayout(self.body)
        self.button_row = QHBoxLayout()  # the body ends with it; it takes no room while it has no button
        self.button_row.setContentsMargins(0, 0, 0, 0)
        self.button_row.addStretch(1)
        host.addLayout(self.button_row)
        self.body_host.setVisible(False)
        column.addWidget(self.body_host)

        # On the timeline, outside the card: placed by hand, beside the card's top
        self.circle = StatusDot(CIRCLE_SIZE, parent=self)
        self.circle.move(CIRCLE_LEFT, CIRCLE_TOP)
        self.set_state(TODO)

    def set_focused(self, focused: bool) -> None:
        """Highlight the card (the QSS reads its ``focused`` property)."""
        self.card.setProperty('focused', 'true' if focused else 'false')
        _repolish(self.card)

    def add_button(self, button: QWidget) -> QWidget:
        """Put a button in the button row, after the ones already there."""
        self.button_row.insertWidget(self.button_row.count() - 1, button)
        return button

    def show_contents(self) -> None:
        self.body_host.setVisible(True)

    def set_state(self, state: str) -> None:
        """The step's state, shown by the circle: ✓ on the online colour (DONE), ! on the offline (FAILED)
        or partial (ATTENTION) colour, and the step's number on the border.default token (ACTIVE, TODO).

        The fill comes from the journey's palette, so a theme switch reaches it at the next refresh.
        """
        if state not in (DONE, ATTENTION, FAILED, ACTIVE, TODO):
            raise ValueError(f"Unknown step state {state!r}")
        self.state = state
        status = _CIRCLE_STATUS.get(state)
        color = self.palette.status[status] if status else self.palette.token(_NEUTRAL_TOKEN)
        self.circle.kind = state
        self.circle.set_glyph(_CIRCLE_GLYPH.get(state, str(self.number)))
        self.circle.set_color(color)

    def text(self) -> str:
        """Every text the step shows (hidden widgets left out)."""
        parts = [l.text() for l in self.findChildren(QLabel) if l.text() and l.isVisibleTo(self)]
        parts += [w.value() for w in self.findChildren(ValueText) if w.value() and w.isVisibleTo(self)]
        return "\n".join(parts)

    def clear_body(self) -> None:
        """Drop the body's widgets (not the button row)."""
        self._drop_layout(self.body)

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
        self._bbcode_made = False  # the BBCode read returned text
        self._forum_open_buttons: List[QPushButton] = []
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
        # Fields: Uploaded N/M, and Transfer while uploading; then the theme's bar and the error
        grid = _fields_grid()
        self.images_uploaded = _field_value()
        self.images_uploaded_label = _add_field(grid, "Uploaded:", self.images_uploaded)
        self.images_transfer = _field_value()
        self.images_transfer_label = _add_field(grid, "Transfer:", self.images_transfer)
        step.body.addLayout(grid)
        self.images_bar = QProgressBar()  # the theme's own, with its percentage text
        self.images_bar.setRange(0, 100)
        step.body.addWidget(self.images_bar)
        self.images_error = _error_line()
        step.body.addWidget(self.images_error)

        self.start_button = QPushButton("Start")
        self.start_button.clicked.connect(self._with_item(self._start))
        self.retry_button = QPushButton("Retry Upload")
        self.retry_button.clicked.connect(lambda: self._delegate('retry_selected_via_menu', "Retry queued"))
        self.rescan_button = QPushButton("Rescan for New Images")
        self.rescan_button.clicked.connect(lambda: self._delegate('rescan_additive_via_menu', "Rescan started"))
        self.folder_button = icon_button('folder', "Open Folder")
        self.folder_button.clicked.connect(lambda: self._delegate('open_folders_via_menu'))
        for button in (self.start_button, self.retry_button, self.rescan_button, self.folder_button):
            step.add_button(button)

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
        step.add_button(self.send_link)
        self._hosts_layout = QVBoxLayout()
        self._hosts_layout.setSpacing(0)  # each row draws its own line above
        step.body.addLayout(self._hosts_layout)

    def _build_bbcode_step(self, step: _Step) -> None:
        self.bbcode_note = QLabel(BBCODE_NOT_MADE_TEXT)  # until the upload has completed
        step.body.addWidget(self.bbcode_note)
        self.preview_label = _CodeText()  # the first lines, unwrapped
        step.body.addWidget(self.preview_label)

        self.bbcode_copy_button = QPushButton("Copy BBCode")
        self.bbcode_copy_button.clicked.connect(self._with_item(self._copy_bbcode))
        self.regenerate_button = QPushButton("Regenerate BBCode")
        self.regenerate_button.clicked.connect(self._with_item(self._regenerate_bbcode))
        self.full_view_button = QPushButton("View BBCode")
        self.full_view_button.clicked.connect(
            self._with_item(lambda it: self._mw.view_bbcode_files(it.path)))
        self._bbcode_buttons = (self.bbcode_copy_button, self.regenerate_button, self.full_view_button)
        for button in self._bbcode_buttons:
            step.add_button(button)

    def _build_forum_step(self, step: _Step) -> None:
        self._forum_rows: List[_PostRow] = []
        self._forum_header: Optional[_ColumnRow] = None
        self.post_to_forum_button = QPushButton(POST_TO_FORUM_TEXT)  # the one way to post, with or without posts
        self.post_to_forum_button.clicked.connect(
            self._with_item(lambda it: self._mw.open_forum_composer([it.db_id])))
        step.add_button(self.post_to_forum_button)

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
        self._show_status("Upload started")

    def set_progress(self, completed: int, total: int) -> None:
        """Live image-upload progress: Uploaded, the bar and the Transfer rate the queue item holds."""
        if self._item is None:
            return
        self._show_count(completed, total)
        self.images_transfer.setText(format_transfer_text(self._item) or DASH)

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

        failed = status in _FAILED_STATUSES
        if status == 'completed':
            step.set_state(DONE)
        elif status in _ACTIVE_STATUSES:
            step.set_state(ACTIVE)
        elif failed:
            step.set_state(FAILED)
        elif status == 'incomplete':
            step.set_state(ATTENTION)
        else:
            step.set_state(TODO)

        uploading = status == 'uploading'
        self._show_count(uploaded, total)
        self.images_transfer_label.setVisible(uploading)
        self.images_transfer.setVisible(uploading)
        self.images_transfer.setText(format_transfer_text(item) or DASH)
        self.images_bar.setVisible(uploading)
        _paint_error(self.images_error, (item.error_message or "") if failed else "", self._palette)

        self.start_button.setVisible(status in _START_STATUSES)
        self.retry_button.setVisible(status in ('failed', 'upload_failed'))
        self.rescan_button.setVisible(status == 'scan_failed')

    def _show_count(self, uploaded: int, total: int) -> None:
        """Uploaded ``N/M`` and the bar at that share."""
        self.images_uploaded.setText(f"{uploaded}/{total}" if total else DASH)
        self.images_bar.setValue(int(uploaded * 100 / total) if total else 0)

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
        for b in self._bbcode_buttons:
            b.setVisible(completed)
        self.bbcode_note.setVisible(not completed)
        self.preview_label.setVisible(completed)
        if not completed:
            self._bbcode_made = False
            self._preview_key = None
            step.set_state(TODO)
            return

        # ✓ once the read returns text; the number until then (and when there is none)
        step.set_state(DONE if self._bbcode_made else TODO)
        key = (item.path, item.template_name, item.finished_time, item.gallery_id,
               tuple((r.host_id, r.download_url) for r in snapshot.host_rows))
        if key != self._preview_key:
            self._preview_key = key
            self._load_preview(item, key)

    def _copy_bbcode(self, item) -> None:
        self._mw.copy_bbcode_to_clipboard(item.path)
        self._show_status("BBCode copied")

    def _regenerate_bbcode(self, item) -> None:
        self._mw.regenerate_bbcode_for_gallery(item.path)
        self._show_status("Regenerating BBCode")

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
            self._bbcode_made = False
            self._steps["BBCode"].set_state(TODO)
            self.preview_label.set_value("The BBCode could not be read.")

    def _on_preview_loaded(self, result) -> None:
        gen, text = result
        self._live_signals.pop(gen, None)
        if gen != self._preview_gen:
            return
        # The first lines only, each clipped at the box's edge; View BBCode opens the whole text
        shown = "\n".join((text or "").splitlines()[:PREVIEW_LINES])
        self.preview_label.set_value(shown or "No BBCode yet.")
        self._bbcode_made = bool((text or "").strip())  # the text resolved: the step is verified
        self._steps["BBCode"].set_state(DONE if self._bbcode_made else TODO)

    # ---------------------------------------------------------------- Forum

    def _refresh_forum(self, item, snapshot: GallerySnapshot) -> None:
        step = self._steps["Forum"]
        completed = item.status == 'completed'
        posts = snapshot.forum_posts
        colors = self._palette.status
        self.post_to_forum_button.setEnabled(completed)
        self.post_to_forum_button.setToolTip("" if completed else POST_TO_FORUM_LOCKED_TIP)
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
        elif 'failed' in statuses:
            state = FAILED
        elif 'stale' in statuses:
            state = ATTENTION
        elif statuses & {'queued', 'posting'}:
            state = ACTIVE
        else:
            state = DONE
        step.set_state(state)

        self._forum_header = _header_row(('name', "Destination", 1), ('status', "Status", 1),
                                         ('sent', "Posted", 1), ('checked', "Link", 2))
        step.body.addWidget(self._forum_header)
        if posts:
            for post in posts:
                self._add_forum_row(self._post_row(post, names, forum_names))
            return

        # Not posted yet: where it would go, or that no destination is set
        row = _PostRow()
        if snapshot.destinations:
            where = ", ".join(self._destination_text(d.get('forum_fk'), d.get('target_id'), names,
                                                     forum_names, d.get('kind'))
                              for d in snapshot.destinations)
            row.show_post(where, "Not posted", None, None, "", self._palette)
        else:
            row.show_post("", "Not posted", None, None, NO_DESTINATION_TEXT, self._palette)
        self._add_forum_row(row)

    def forum_header(self) -> List[str]:
        """The forum table's column names, left to right."""
        if self._forum_header is None:
            return []
        return [label.text() for label in self._forum_header.findChildren(QLabel)]

    def _add_forum_row(self, row: _PostRow) -> None:
        self._steps["Forum"].body.addWidget(row)
        self._forum_rows.append(row)

    @staticmethod
    def _destination_text(forum_fk, target_id, names, forum_names, kind) -> str:
        dest = names.get((forum_fk, target_id)) or {}
        forum = forum_names.get(forum_fk) or f"Forum {forum_fk}"
        target = dest.get('target_name') or (f"{kind} {target_id}" if kind else str(target_id))
        return f"{forum} › {target}"

    _POST_WORDS = {'posted': ("Posted", 'online'), 'stale': ("Stale", 'partial'), 'failed': ("Failed", 'offline'),
                   'queued': ("Queued", None), 'posting': ("Posting", None)}

    def _post_row(self, post: dict, names, forum_names) -> _PostRow:
        """Destination, Status (in its colour), Posted and Link; the reason under a failed post,
        Update Stale Post on a stale one and Open Link on one with a link."""
        status = post.get('status') or ""
        word, health = self._POST_WORDS.get(status, (status.capitalize() or "Unknown", None))
        where = self._destination_text(post.get('forum_fk'), post.get('target_id'), names, forum_names,
                                       post.get('kind'))
        url = post.get('posted_url') or ""
        row = _PostRow()
        row.show_post(where, word, health, post.get('posted_ts'), url, self._palette)
        if status == 'failed' and post.get('last_error'):
            row.set_error(post['last_error'], self._palette)
        if status == 'stale':
            row.update_button = row.add_button("Update Stale Post")
            row.update_button.clicked.connect(
                lambda _=False, pid=post.get('id'): self._mw.update_forum_post_from_ui(pid))
        if url:
            self._forum_open_buttons.append(row.add_open(url))
        return row

    # ---------------------------------------------------------------- misc

    def _delegate(self, method: str, message: str = "") -> None:
        if self._item is not None:
            self._mw.context_menu_helper._delegate_to_main_window(method, [self._item.path])
            if message:
                self._show_status(message)

    def _with_item(self, action):
        """A click handler that does nothing until the first refresh has given the journey its item."""
        def slot(*_args):
            if self._item is not None:
                action(self._item)
        return slot
