"""
Gallery Files Panel
The gallery Properties window's Files tab, as the approved mockup
(docs/superpowers/specs/2026-11-25-gallery-window-mockups/layout-v3.html, in the
theme's colours): a toolbar strip (Add files, Remove, the Select links and a
summary), then the file list and a fixed 290 px details pane. It lists the
gallery's files, adds and removes files, and shows each file's details. Changes
wait for Apply: added files are copied in then, and removed or replaced files go
to the Recycle Bin. The window puts its Apply / Discard strip under the toolbar
(set_pending_strip).
"""

import math
import os
from bisect import bisect_left
from typing import Dict, List, Mapping, Optional, Set

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QMessageBox, QFileDialog, QTreeWidget,
    QTreeWidgetItem, QHeaderView, QAbstractItemView, QProgressBar, QApplication, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem,
)
from PyQt6.QtCore import (
    QFile, QPointF, QRectF, QSize, Qt, QThread, QThreadPool, QTimer, QUrl, pyqtSignal, pyqtSlot,
)
from PyQt6.QtGui import (
    QColor, QDesktopServices, QDragEnterEvent, QDropEvent, QFont, QFontMetricsF, QIcon, QImage, QImageReader,
    QPainter, QPalette, QPixmap, QTextLayout, QTextOption,
)

from src.core.constants import IMAGE_EXTENSIONS, QUEUE_STATE_COMPLETED
from src.gui.gallery_details.snapshot import SourceListing
from src.gui.theme_manager import get_color_token, get_online_status_colors
from src.gui.widgets.gallery_properties_panel import (
    NO_PREVIEW, NO_PREVIEW_FOLDER_MISSING, _PathText, _RoundedImage, _ValueText, cover_crop, read_cover_image,
)
from src.gui.widgets.gallery_style import (
    GLYPH_NUDGE_PROPERTY, icon_button, link_label, paint_rounded_pixmap, set_gallery_style, set_status_color,
    styled_button,
)
from src.processing.tasks import BackgroundTask
from src.storage.gallery_management import copy_files_into_gallery
from src.utils.file_sort import explorer_sort, explorer_sort_key
from src.utils.format_utils import format_binary_size, format_day_time
from src.utils.logger import log

COL_NAME, COL_DIMS, COL_SIZE, COL_HOST, COL_UPLOADED = range(5)
DEFAULT_HOST_NAME = "image host"
DASH = "—"
COMPLETED_TOOLTIP = "Cannot modify completed galleries"
FOLDER_MISSING_TOOLTIP = "The gallery's folder is missing"
FILE_MISSING_TOOLTIP = "The gallery's video file is missing"
PENDING_TAIL = "Nothing changes on disk until you apply."

# The mockup's sizes, in logical pixels (its CSS pixels)
TOOLBAR_PADDING = (14, 9)          # padding 9px 14px
TOOLBAR_GAP = 8                    # gap 8px
SELECT_LABEL_INDENT = 6            # "Select:" margin-left 6px
DETAILS_WIDTH = 290                # grid-template-columns: 1fr 290px
DETAILS_PADDING = (14, 12)         # padding 12px 14px
PREVIEW_HEIGHT = 210               # .prev
PREVIEW_RADIUS = 6
PREVIEW_READ_SIDE = 2 * (DETAILS_WIDTH - 2 * DETAILS_PADDING[0])  # sharp at a device pixel ratio of 2
NAME_GAP_ABOVE = 8                 # the filename's margin-top
GRID_GAP_ABOVE = 10                # .kv2 margin-top
LABEL_COLUMN = 78                  # .kv2 grid-template-columns: 78px 1fr
GRID_ROW_GAP = 5                   # .kv2 row-gap
BUTTONS_GAP_ABOVE = 10             # the buttons' margin-top
FILES_BUTTON_SIZE = 24             # layout-v3's .ic box
ICON_GAP = 2                       # .ic margin-left
ROW_HEIGHT = 26 + 1                # td: a 26 px row and its 1 px divider
CELL_PADDING = 8                   # td padding 4px 8px
ROW_PADDING = 4
SWATCH_SIZE = QSize(26, 18)        # .sw
SWATCH_RADIUS = 3
SWATCH_GAP = 7                     # .sw margin-right
SWATCH_SCALE = 2                   # swatches are read at twice their size: sharp on a high-DPI screen
BADGE_TEXT = "cover"
BADGE_HEIGHT = 15                  # .cnt at 11 px
BADGE_PADDING = 6                  # .cnt padding 0 6px
BADGE_GAP = 3                      # .cnt margin-left, after a space
BADGE_POINT_SIZE = 8.25            # 11 px
# The table's column widths, as the mockup's auto layout gives them; Name takes the rest
COLUMN_WIDTHS = {COL_DIMS: 125, COL_SIZE: 84, COL_HOST: 94, COL_UPLOADED: 130}
HEADER_WEIGHT = QFont.Weight.DemiBold  # the theme QSS draws the header sections at font-weight 600

SWATCH_ROLE = Qt.ItemDataRole.UserRole + 1  # QPixmap: the Name cell's swatch
COVER_ROLE = Qt.ItemDataRole.UserRole + 2   # bool: the gallery's cover, badged "cover"

_STATE_LABELS = {'online': "● Online", 'offline': "● Offline", 'not_checked': "Not checked"}
_STATE_COLOR_KEYS = {'online': 'online', 'offline': 'offline', 'not_checked': 'secondary'}
_DETAIL_ROWS = (('path', "Path"), ('dims', "Dimensions"), ('size', "Size"), ('image', "Image"),
                ('thumb', "Thumbnail"), ('problem', "Problem"))


def _same_path(a: str, b: str) -> bool:
    """The same path, whatever its case or separators (string work only, no file I/O)."""
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def swatch_image(path: str) -> QImage:
    """The Name cell's swatch: the image scaled to cover 26 x 18 (at SWATCH_SCALE), centred and
    cropped. Runs on the scanner's thread; a null image when it can't be read."""
    target = SWATCH_SIZE * SWATCH_SCALE
    image = read_cover_image(path, max(target.width(), target.height()))
    return image if image.isNull() else cover_crop(image, target)


FOLDER_GLYPH = "📂"
FOLDER_GLYPH_PX = 14               # .ic font-size 14px
FOLDER_INK_AT = (10, 7)            # where the mockup's browser puts the glyph's ink in its 24 px box
_FOLDER_ICON: Optional[QIcon] = None


def folder_icon() -> QIcon:
    """📂 drawn into a 24 px box with its ink at the mockup's place (made once, on the GUI thread)."""
    global _FOLDER_ICON
    if _FOLDER_ICON is not None:
        return _FOLDER_ICON
    scale = SWATCH_SCALE  # sharp on a high-DPI screen
    side = FILES_BUTTON_SIZE * scale
    canvas = QImage(side * 4, side * 4, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    font = QFont("Segoe UI Emoji")
    font.setPixelSize(FOLDER_GLYPH_PX * scale)
    painter.setFont(font)
    painter.drawText(QPointF(side, side * 2), FOLDER_GLYPH)
    painter.end()
    ink = _alpha_bounds(canvas)
    out = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    if ink is not None:
        painter = QPainter(out)
        painter.drawImage(QPointF(FOLDER_INK_AT[0] * scale - ink[0], FOLDER_INK_AT[1] * scale - ink[1]), canvas)
        painter.end()
    pixmap = QPixmap.fromImage(out)
    pixmap.setDevicePixelRatio(scale)
    _FOLDER_ICON = QIcon(pixmap)
    return _FOLDER_ICON


def _alpha_bounds(image: QImage) -> Optional[tuple]:
    """(left, top) of an ARGB32 image's painted pixels, or None when nothing was painted."""
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    data = bytes(bits)
    stride = image.bytesPerLine()
    rows = [y for y in range(image.height()) if any(data[y * stride + 3:(y + 1) * stride:4])]
    if not rows:
        return None
    left = min(next(x for x in range(image.width()) if data[y * stride + 4 * x + 3])
               for y in rows)
    return left, rows[0]


class FileScanner(QThread):
    """Background thread that checks each file is a readable image, and reads its swatch.

    Takes a mapping of filename to full path, so a file waiting to be added is
    read at its source.
    """
    progress = pyqtSignal(int, int)  # current, total
    file_info = pyqtSignal(str, int, int, int)  # filename, size_bytes (-1 if missing), width, height (0 if unknown)
    file_scanned = pyqtSignal(str, bool, str)  # filename, is_valid, error_msg
    file_swatch = pyqtSignal(str, QImage)  # filename, its swatch (valid images only)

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
            if is_valid and not self._stop:
                swatch = swatch_image(filepath)
                if not swatch.isNull():
                    self.file_swatch.emit(filename, swatch)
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


class _CellDelegate(QStyledItemDelegate):
    """Every cell of the file list: the style draws its box (the theme QSS's background, selection
    and divider) and the text is painted here, in the item's own colour when it has one.

    QSS gives an item's text one colour, which would hide the status colours (get_online_status_colors)
    the rows set. The Name cell adds a 26 x 18 rounded swatch and 7 px before the filename, and the
    cover's "cover" badge after it. A filename too long for its column wraps (anywhere, when it has
    no spaces) and the row grows to hold it; a one-line row is the mockup's 26 px and its divider.
    The swatch's slot is kept while the gallery's folder is there, so the names line up before the
    swatches arrive. The badge's colours are the panel's, read at each refresh (set_badge_colors).
    """

    def __init__(self, view: QTreeWidget):
        super().__init__(view)
        self._view = view
        self.show_swatches = False
        self._badge_bg = QColor()
        self._badge_fg = QColor()

    def set_badge_colors(self, background: QColor, text: QColor) -> None:
        self._badge_bg, self._badge_fg = QColor(background), QColor(text)

    @staticmethod
    def _badge_font(font: QFont) -> QFont:
        badge_font = QFont(font)
        badge_font.setStrikeOut(False)
        badge_font.setPointSizeF(BADGE_POINT_SIZE)
        return badge_font

    def _badge_width(self, font: QFont) -> float:
        return QFontMetricsF(self._badge_font(font)).horizontalAdvance(BADGE_TEXT) + 2 * BADGE_PADDING

    def _name_width(self, index, font: QFont, cell_width: float) -> float:
        """The width the filename wraps at: the cell less its padding, the swatch's slot and the badge."""
        width = cell_width - 2 * CELL_PADDING
        if self.show_swatches:
            width -= SWATCH_SIZE.width() + SWATCH_GAP
        if index.data(COVER_ROLE):
            width -= QFontMetricsF(font).horizontalAdvance(" ") + BADGE_GAP + self._badge_width(font)
        return max(1.0, width)

    @staticmethod
    def _layout(text: str, font: QFont, width: float) -> QTextLayout:
        layout = QTextLayout(text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        y = 0.0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, y))
            y += line.height()
        layout.endLayout()
        return layout

    def sizeHint(self, option, index) -> QSize:
        hint = super().sizeHint(option, index)
        if index.column() != COL_NAME:
            return QSize(hint.width(), ROW_HEIGHT)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        width = self._name_width(index, opt.font, self._view.header().sectionSize(COL_NAME))
        text_height = self._layout(opt.text, opt.font, width).boundingRect().height()
        # td padding 4px above and below; a one-line row stays the mockup's 26 px
        body = max(ROW_HEIGHT - 1, math.ceil(text_height) + 2 * ROW_PADDING)
        return QSize(hint.width() + SWATCH_SIZE.width() + SWATCH_GAP, body + 1)

    def paint(self, painter: QPainter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        opt.icon = QIcon()
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        # td padding 4px 8px: the text 8 px in, centred in the row above its 1 px divider
        body = QRectF(opt.rect.x() + CELL_PADDING, opt.rect.y(),
                      opt.rect.width() - 2 * CELL_PADDING, opt.rect.height() - 1)
        name_cell = index.column() == COL_NAME
        color = index.data(Qt.ItemDataRole.ForegroundRole)
        color = color.color() if color is not None else opt.palette.color(QPalette.ColorRole.Text)

        painter.save()
        painter.setClipRect(opt.rect)
        if not name_cell:
            painter.setFont(opt.font)
            painter.setPen(color)
            painter.drawText(body, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            painter.restore()
            return

        layout = self._layout(text, opt.font, self._name_width(index, opt.font, opt.rect.width()))
        lines = [layout.lineAt(i) for i in range(layout.lineCount())]
        text_height = layout.boundingRect().height()
        top = body.y() + (body.height() - text_height) / 2
        x = body.x()
        if self.show_swatches:
            swatch = index.data(SWATCH_ROLE)
            first_line = lines[0].height() if lines else text_height
            # .sw: 18 px, its middle on the first line's (4 px below a one-line row's top)
            box = QRectF(x, math.floor(top + (first_line - SWATCH_SIZE.height()) / 2),
                         SWATCH_SIZE.width(), SWATCH_SIZE.height())
            if isinstance(swatch, QPixmap) and not swatch.isNull():
                paint_rounded_pixmap(painter, box, swatch, SWATCH_RADIUS)
            x += SWATCH_SIZE.width() + SWATCH_GAP
        painter.setPen(color)
        layout.draw(painter, QPointF(x, top))

        if index.data(COVER_ROLE) and lines:
            last = lines[-1]
            left = x + last.naturalTextWidth() + QFontMetricsF(opt.font).horizontalAdvance(" ") + BADGE_GAP
            middle = top + last.y() + last.height() / 2
            badge = QRectF(round(left), math.floor(middle - BADGE_HEIGHT / 2),
                           self._badge_width(opt.font), BADGE_HEIGHT)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._badge_bg)
            painter.drawRoundedRect(badge, BADGE_HEIGHT / 2, BADGE_HEIGHT / 2)
            painter.setFont(self._badge_font(opt.font))
            painter.setPen(self._badge_fg)
            painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), BADGE_TEXT)
        painter.restore()


class GalleryFilesPanel(QWidget):
    """Files of one gallery, with changes held until apply_changes()."""

    pending_changed = pyqtSignal(bool)
    pending_text_changed = pyqtSignal(str)  # pending_text(), at every change
    changes_applied = pyqtSignal()
    cover_requested = pyqtSignal(str)  # full path of the file to use as the cover
    preview_sheet_requested = pyqtSignal()

    def __init__(self, gallery_path: str, queue_manager, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryFilesPanel")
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
        self._sort_key = explorer_sort_key()

        # Pushed in by the window
        self._online_states: Dict[str, str] = {}
        self._image_links: Dict[str, dict] = {}
        self._host_name = DEFAULT_HOST_NAME

        self._editable = True
        self._lock_reason = ''
        self._folder_ok = False
        # set by load(): the folder is gone, so the rows are the images recorded at upload
        self._folder_missing = False
        self._is_video = False  # set by load(): a single video file, not a folder
        self._listed = False  # set by load()
        self._last_pending = False
        self._last_pending_text = ""
        self._colors = get_online_status_colors()
        self._secondary = get_color_token('text.secondary')

        self._preview_pool = QThreadPool(self)
        self._preview_pool.setMaxThreadCount(1)
        self._preview_gen = 0
        self._preview_signals = None  # keeps the running task's signals alive

        self.setup_ui()
        self._read_colors()

    # ----------------------------------------------------------------- UI

    def _read_colors(self) -> None:
        """The colours the rows and the cover badge paint with, read once per refresh (reading a
        theme token asks the settings which theme is on, too slow for every paint)."""
        self._colors = get_online_status_colors()
        self._secondary = get_color_token('text.secondary')
        self._cell_delegate.set_badge_colors(get_color_token('border.light'), self._secondary)

    @property
    def _is_completed(self) -> bool:
        return getattr(self.gallery_item, 'status', None) == QUEUE_STATE_COMPLETED

    def setup_ui(self):
        """Build the widgets; nothing is read from disk here."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_toolbar())

        # A folder that can't be read, and the scan's progress: under the toolbar, 14 px in
        self.notice_label = QLabel()
        self.notice_label.setProperty("class", "status-warning")
        self.notice_label.setWordWrap(True)
        self.notice_label.setContentsMargins(TOOLBAR_PADDING[0], 4, TOOLBAR_PADDING[0], 4)
        self.notice_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice_label.setVisible(False)
        layout.addWidget(self.notice_label)

        self.scan_row = QWidget()
        scan_layout = QHBoxLayout(self.scan_row)
        scan_layout.setContentsMargins(TOOLBAR_PADDING[0], 4, TOOLBAR_PADDING[0], 4)
        self.scan_label = QLabel("Scanning files")
        self.scan_label.setProperty("class", "status-muted")
        self.scan_progress = QProgressBar()
        self.scan_progress.setTextVisible(True)
        scan_layout.addWidget(self.scan_label)
        scan_layout.addWidget(self.scan_progress, 1)
        self.scan_row.setVisible(False)
        layout.addWidget(self.scan_row)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_file_list(), 1)
        body.addWidget(self._build_details_pane())
        layout.addLayout(body, 1)

        self._update_edit_buttons()
        self.update_button_states()
        self._show_selection_details()

    def _build_toolbar(self) -> QWidget:
        """Add files, Remove, "Select: all invalid (N) offline on <host> (N)", and the summary at the right."""
        self.toolbar = QWidget()
        self.toolbar.setObjectName("filesToolbar")
        self.toolbar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar = QHBoxLayout(self.toolbar)
        # The QSS bottom border is drawn inside the strip, so the bottom margin counts it too
        bar.setContentsMargins(TOOLBAR_PADDING[0], TOOLBAR_PADDING[1], TOOLBAR_PADDING[0], TOOLBAR_PADDING[1] + 1)
        bar.setSpacing(TOOLBAR_GAP)

        self.add_btn = styled_button("Add files")
        self.add_btn.clicked.connect(self.add_files)
        self.remove_btn = styled_button("Remove")
        self.remove_btn.clicked.connect(self.remove_selected)
        self.remove_btn.setEnabled(False)
        self.preview_sheet_btn = styled_button("Preview screenshot sheet")
        self.preview_sheet_btn.clicked.connect(self.preview_sheet_requested.emit)
        self.preview_sheet_btn.setVisible(False)

        self.select_label = QLabel("Select:")
        set_gallery_style(self.select_label, 'mut')
        self.select_label.setContentsMargins(SELECT_LABEL_INDENT, 0, 0, 0)
        self.select_all_link = link_label("all")
        self.select_all_link.linkActivated.connect(lambda _text: self.select_all())
        self.select_invalid_link = link_label("invalid (0)")
        self.select_invalid_link.linkActivated.connect(lambda _text: self.select_invalid())
        self.select_offline_link = link_label(f"offline on {self._host_name} (0)")
        self.select_offline_link.linkActivated.connect(lambda _text: self.select_offline())

        # The summary wraps anywhere (a missing folder's path has no spaces to break at)
        self.summary_label = _ValueText()
        self.summary_label.setProperty('filesRole', 'summary')
        self.summary_label.set_document_margin(0)
        self.summary_label.setMinimumWidth(1)
        self.summary_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # no caret in the toolbar
        option = self.summary_label.document().defaultTextOption()
        option.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.summary_label.document().setDefaultTextOption(option)

        for widget in (self.add_btn, self.remove_btn, self.preview_sheet_btn, self.select_label,
                       self.select_all_link, self.select_invalid_link, self.select_offline_link):
            bar.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        # The summary takes the rest of the row, its text at the right end (margin-left: auto)
        bar.addWidget(self.summary_label, 1, Qt.AlignmentFlag.AlignVCenter)
        return self.toolbar

    def _build_file_list(self) -> QTreeWidget:
        self.file_list = QTreeWidget()
        self.file_list.setObjectName("filesList")
        self.file_list.setHeaderLabels(self._column_headers())
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_list.setRootIsDecorated(False)
        self.file_list.setIndentation(0)
        self.file_list.setAlternatingRowColors(False)
        # A long filename wraps, so a row is as tall as its name: no uniform heights, and the rows are
        # laid out again when the Name column's width changes
        self.file_list.setUniformRowHeights(False)
        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(0)
        self._relayout_timer.timeout.connect(self.file_list.doItemsLayout)
        self.file_list.setTextElideMode(Qt.TextElideMode.ElideNone)  # values show in full, never "…"
        self.file_list.setFrameShape(QTreeWidget.Shape.NoFrame)
        self._cell_delegate = _CellDelegate(self.file_list)
        self.file_list.setItemDelegate(self._cell_delegate)
        self.file_list.itemSelectionChanged.connect(self.on_selection_changed)
        self.file_list.setAcceptDrops(True)
        self.file_list.dragEnterEvent = self.dragEnterEvent
        self.file_list.dragMoveEvent = self.dragMoveEvent
        self.file_list.dropEvent = self.dropEvent
        header = self.file_list.header()
        if header:
            header.setStretchLastSection(False)
            header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
            for col, width in COLUMN_WIDTHS.items():
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                header.resizeSection(col, width)
            header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            header.sectionResized.connect(self._on_section_resized)
        return self.file_list

    def _on_section_resized(self, index: int, _old: int, _new: int) -> None:
        if index == COL_NAME:
            self._relayout_timer.start()

    def _build_details_pane(self) -> QWidget:
        """The mockup's right column: preview, filename, the Path ... Thumbnail grid, then the buttons."""
        self.details_pane = QWidget()
        self.details_pane.setObjectName("filesDetails")
        self.details_pane.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.details_pane.setFixedWidth(DETAILS_WIDTH)
        pane = QVBoxLayout(self.details_pane)
        # The 1 px separator is the list's QSS right border, as in the mockup: the pane is 290 px of its own
        pane.setContentsMargins(DETAILS_PADDING[0], DETAILS_PADDING[1], DETAILS_PADDING[0], DETAILS_PADDING[1])
        pane.setSpacing(0)

        self.preview_box = _RoundedImage(PREVIEW_RADIUS, fit=True)
        self.preview_box.set_clickable(False)
        self.preview_box.setProperty('filesRole', 'preview')
        self.preview_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_box.setWordWrap(True)
        self.preview_box.setFixedHeight(PREVIEW_HEIGHT)
        pane.addWidget(self.preview_box)

        pane.addSpacing(NAME_GAP_ABOVE)
        self.name_label = _ValueText()
        self.name_label.setProperty('filesRole', 'name')
        # Hinted only vertically, as the buttons (styled_button): measured against the mockup, the
        # 13 px semibold "IMG_0412.jpg" is 78 px wide so (the mockup's 78) and 76 fully hinted
        font = self.name_label.font()
        font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
        self.name_label.setFont(font)
        self.name_label.set_document_margin(0)
        pane.addWidget(self.name_label)

        self.details_grid = QWidget()
        grid = QGridLayout(self.details_grid)
        grid.setContentsMargins(0, GRID_GAP_ABOVE, 0, 0)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(GRID_ROW_GAP)
        grid.setColumnMinimumWidth(0, LABEL_COLUMN)
        grid.setColumnStretch(1, 1)
        self._detail_rows: Dict[str, tuple] = {}
        for row_index, (key, text) in enumerate(_DETAIL_ROWS):
            label = QLabel(text)
            label.setProperty('filesRole', 'label')
            label.setFixedWidth(LABEL_COLUMN)
            value = _PathText() if key == 'path' else _ValueText()
            value.setProperty('filesRole', {'path': 'path', 'image': 'link', 'thumb': 'link'}.get(key, 'value'))
            value.set_document_margin(0)
            value.setMinimumWidth(1)
            grid.addWidget(label, row_index, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row_index, 1, Qt.AlignmentFlag.AlignTop)
            self._detail_rows[key] = (label, value)
        pane.addWidget(self.details_grid)

        self.note_label = QLabel()
        set_gallery_style(self.note_label, 'mut')
        self.note_label.setWordWrap(True)
        self.note_label.setContentsMargins(0, GRID_ROW_GAP, 0, 0)
        self.note_label.setVisible(False)
        pane.addWidget(self.note_label)

        pane.addSpacing(BUTTONS_GAP_ABOVE)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(ICON_GAP)
        self.cover_btn = styled_button("Set as cover")
        self.cover_btn.clicked.connect(self._request_cover)
        self.copy_link_btn = icon_button("⧉", "Copy image link")
        self.copy_link_btn.clicked.connect(self._copy_link)
        self.open_btn = icon_button("↗", "Open")
        self.open_btn.clicked.connect(self._open_file)
        # An icon, not a glyph: Qt greys a disabled icon (an emoji keeps its colours) and places it
        # at the mockup's pixel without padding, which would make Qt elide the glyph
        self.show_folder_btn = icon_button("", "Show in folder")
        self.show_folder_btn.setIcon(folder_icon())
        self.show_folder_btn.setIconSize(QSize(FILES_BUTTON_SIZE, FILES_BUTTON_SIZE))
        self.show_folder_btn.clicked.connect(self._show_in_folder)
        actions.addWidget(self.cover_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        # layout-v3's 24 px glyph boxes, each glyph where the mockup's browser sets it (the theme QSS
        # pads by glyphNudge): ⧉ centred, ↗ 2 px right of centre; 📂 is drawn in its icon
        for btn, nudge in ((self.copy_link_btn, None), (self.open_btn, 'filesArrow'),
                           (self.show_folder_btn, None)):
            btn.setFixedSize(FILES_BUTTON_SIZE, FILES_BUTTON_SIZE)
            btn.setProperty(GLYPH_NUDGE_PROPERTY, nudge)
            actions.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        actions.addStretch(1)
        for btn in (self.cover_btn, self.copy_link_btn, self.open_btn, self.show_folder_btn):
            btn.setEnabled(False)
        pane.addLayout(actions)
        pane.addStretch(1)
        return self.details_pane

    def _column_headers(self) -> List[str]:
        return ["Name", "Dimensions", "Size", f"On {self._host_name}", "Uploaded"]

    def set_image_host_name(self, name: str) -> None:
        """The image host's display name ("IMX.to"), for the "On ..." column and the offline link."""
        name = name or DEFAULT_HOST_NAME
        if name == self._host_name:
            return
        self._host_name = name
        self.file_list.headerItem().setText(COL_HOST, f"On {name}")
        self._fit_host_column()
        self.update_button_states()

    def _fit_host_column(self) -> None:
        """The "On ..." column: the mockup's 94 px, wider when the header's text needs it
        ("On TurboImageHost"), so the name shows in full."""
        header = self.file_list.header()
        header.ensurePolished()
        font = QFont(header.font())
        font.setWeight(HEADER_WEIGHT)
        text = math.ceil(QFontMetricsF(font).horizontalAdvance(f"On {self._host_name}"))
        header.resizeSection(COL_HOST, max(COLUMN_WIDTHS[COL_HOST], text + 2 * CELL_PADDING))

    def set_pending_strip(self, strip: QWidget) -> None:
        """Put the window's Apply / Discard strip directly under the toolbar."""
        layout = self.layout()
        layout.insertWidget(layout.indexOf(self.toolbar) + 1, strip)

    # ------------------------------------------------------------- loading

    def load(self, listing: SourceListing) -> None:
        """List the gallery's files from what the window's snapshot read on its pool thread
        (GallerySnapshot.source), then scan them in the background. No folder I/O here."""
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
        self._read_colors()
        self.notice_label.setVisible(False)
        self._folder_ok = False
        self._folder_missing = False
        self._listed = True

        self._is_video = listing.is_video_file
        self.add_btn.setVisible(not self._is_video)
        self.remove_btn.setVisible(not self._is_video)
        self.preview_sheet_btn.setVisible(self._is_video and listing.exists)
        self._cell_delegate.show_swatches = False

        if not listing.exists:
            self._folder_missing = True
            self._list_recorded_images()
        elif self._is_video:
            self._folder_ok = True
            self._load_video(listing.video_size)
        elif listing.error:
            self._show_notice(f"Couldn't read this gallery's folder: {self.gallery_path} ({listing.error})")
        else:
            self._folder_ok = True
            self._cell_delegate.show_swatches = True  # read by the scanner, off the GUI thread
            ordered = [os.path.basename(f) for f in listing.files]  # already in Explorer order
            for name in ordered:
                self.original_files.add(name)
                self._update_row(name)
            self._scan({n: self._path_for(n) for n in ordered})

        self._update_edit_buttons()
        self.update_button_states()
        self._emit_pending()
        self.on_selection_changed()

    def _show_notice(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_label.setVisible(True)

    def _list_recorded_images(self) -> None:
        """With the folder gone, list the images recorded when the gallery was uploaded.

        The rows follow the window's latest snapshot (set_image_links) and are
        read-only: there is no file on disk to open, remove or make the cover.
        Rows of changes still pending (the folder went after it was listed) stay
        until they are discarded.
        """
        for name in [n for n in self._rows if n not in self._image_links
                     and n not in self.added_files and n not in self.removed_files]:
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

    def is_listed(self) -> bool:
        """True once load() has listed the gallery."""
        return self._listed

    def follow_folder(self, listing: SourceListing) -> None:
        """Follow the window's latest read of the gallery's path while the tab is open.

        Gone: show what a missing folder shows, read-only, keeping any pending changes.
        Back (or readable again), with nothing pending: list it again. A read of another
        path (the gallery was relocated while changes were pending) is ignored.
        """
        if not self._listed or not _same_path(listing.path, self.gallery_path):
            return
        if not listing.exists:
            if not self._folder_missing:
                self._enter_folder_missing()
        elif not self._folder_ok and not listing.error and not self.has_pending_changes():
            self.load(listing)

    def _enter_folder_missing(self) -> None:
        """The folder went after it was listed: show what a missing folder shows, read-only.

        Pending changes are kept (Discard drops them); nothing on disk is touched.
        """
        self._halt_scanning()
        self._folder_missing = True
        self._folder_ok = False
        self.preview_sheet_btn.setVisible(False)
        self._cell_delegate.show_swatches = False  # the names get the swatch's slot back
        for item in self._rows.values():
            item.setData(COL_NAME, SWATCH_ROLE, None)
        self._relayout_timer.start()
        self._list_recorded_images()
        self._refresh_all_rows()
        self.on_selection_changed()

    def folder_missing(self) -> bool:
        """True when the gallery's folder is gone and the rows are the recorded images."""
        return self._folder_missing

    def _missing_tooltip(self) -> str:
        return FILE_MISSING_TOOLTIP if self._is_video else FOLDER_MISSING_TOOLTIP

    def summary_text(self) -> str:
        """The toolbar's summary: "87 images, 412.6 MiB, all uploaded", "41 of 87 uploaded",
        or, with the folder gone, "Folder missing: <path>" ("File missing" for a video file)
        and how many recorded images show.

        Pending adds aren't counted: they aren't in the gallery until Apply. The size shows
        once every file's size is known.
        """
        if self._folder_missing:
            # Native separators (many galleries are stored as C:/...); normpath is string work only
            what = "File" if self._is_video else "Folder"
            text = f"{what} missing: {os.path.normpath(self.gallery_path)}"
            count = len(self._image_links)
            if count:
                noun = "image" if count == 1 else "images"
                text += f". Showing the {count} {noun} recorded at upload."
            return text
        if not self._folder_ok:
            return ""
        names = [n for n in self._rows if n not in self.added_files]
        sizes = [self._sizes.get(n) for n in names]
        size = (format_binary_size(sum(sizes), 1)
                if names and all(s is not None for s in sizes) else "")
        if self._is_video:
            return f"1 video, {size}" if size else "1 video"
        total = len(names)
        if not total:
            return "No images"
        uploaded = sum(1 for n in names if self._upload_status(n)[0] == 'uploaded')
        if uploaded < total:
            return f"{uploaded} of {total} uploaded"
        noun = "image" if total == 1 else "images"
        return f"{total} {noun}, {size}, all uploaded" if size else f"{total} {noun}, all uploaded"

    def _load_video(self, size: Optional[int]) -> None:
        """A single video file: one row, no scan. Its size was read with the snapshot."""
        name = os.path.basename(self.gallery_path)
        self.original_files.add(name)
        if size is not None:
            self._sizes[name] = size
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
        self.scanner.file_swatch.connect(self._on_file_swatch)
        self.scanner.finished.connect(self._on_scan_finished)
        self.scan_progress.setRange(0, len(files))
        self.scan_progress.setValue(0)
        self.scan_row.setVisible(True)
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
            self.scan_row.setVisible(False)

    @staticmethod
    def _release_scanner(scanner: FileScanner) -> None:
        """Drop a scanner's signals and ask it to stop; never terminate() it.

        Terminating a thread inside Python or PIL can hang or crash the app.
        The scanner checks its stop flag between files, so the bounded wait
        normally sees it end; one still inside a read is kept alive until its
        thread ends, its results ignored.
        """
        for sig in (scanner.file_info, scanner.file_scanned, scanner.file_swatch, scanner.progress,
                    scanner.finished):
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
        self.scan_row.setVisible(False)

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

    def _on_file_swatch(self, filename: str, image: QImage) -> None:
        item = self._rows.get(filename)
        if item is None or self._from_old_scanner() or image.isNull():
            return
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(SWATCH_SCALE)
        item.setData(COL_NAME, SWATCH_ROLE, pixmap)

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

    def _insert_row(self, filename: str) -> QTreeWidgetItem:
        """A new row, at its place in Explorer's order whatever order the rows arrive in."""
        item = QTreeWidgetItem([""] * (COL_UPLOADED + 1))
        item.setData(COL_NAME, Qt.ItemDataRole.UserRole, filename)
        count = self.file_list.topLevelItemCount()
        last = self.file_list.topLevelItem(count - 1) if count else None
        key = self._sort_key
        if last is None or key(last.data(COL_NAME, Qt.ItemDataRole.UserRole)) < key(filename):
            self.file_list.addTopLevelItem(item)  # listing a folder: already in order
        else:
            names = [self.file_list.topLevelItem(i).data(COL_NAME, Qt.ItemDataRole.UserRole)
                     for i in range(count)]
            self.file_list.insertTopLevelItem(bisect_left(names, key(filename), key=key), item)
        self._rows[filename] = item
        return item

    def _is_cover(self, filename: str) -> bool:
        """The gallery's cover file (its first cover_source_path), as the Overview shows it."""
        if filename in self.added_files or self._is_video:
            return False
        parts = [p.strip() for p in (getattr(self.gallery_item, 'cover_source_path', None) or "").split(";")]
        cover = next((p for p in parts if p), "")
        if not cover:
            return False
        same = os.path.normcase(os.path.normpath(cover))
        return same == os.path.normcase(os.path.normpath(os.path.join(self.gallery_path, filename)))

    def _update_row(self, filename: str) -> None:
        """Create or refresh a row from the panel's state."""
        item = self._rows.get(filename)
        if item is None:
            item = self._insert_row(filename)

        pending = filename in self.added_files
        removed = filename in self.removed_files
        scanned = self.file_status.get(filename)
        is_valid = scanned[0] if scanned else True
        error_msg = scanned[1] if scanned else ""
        upload_status, upload_error = self._upload_status(filename)

        dims = self._file_dims(filename)
        size_bytes = self._sizes.get(filename)

        item.setText(COL_NAME, f"{filename} (new)" if pending else filename)
        item.setData(COL_NAME, COVER_ROLE, self._is_cover(filename))
        item.setText(COL_DIMS, f"{dims[0]} × {dims[1]}" if dims else "")
        item.setText(COL_SIZE, format_binary_size(size_bytes, 1) if size_bytes is not None else "")

        # On <image host>: the status word, or "Not checked" in text.secondary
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

        # Uploaded: the upload time when one is recorded, else the state
        bad = False
        if pending or self._is_video:
            uploaded_text = DASH
            tooltip = "Added: copied into the gallery when you click Apply" if pending else ""
        elif not is_valid:
            uploaded_text, tooltip, bad = "Invalid", f"Invalid: {error_msg}", True
        elif upload_status == 'failed':
            uploaded_text, tooltip, bad = "Failed", f"Upload failed: {upload_error or 'unknown error'}", True
        elif upload_status == 'uploaded':
            ts = (self._image_links.get(filename) or {}).get('uploaded_ts')
            uploaded_text = format_day_time(ts) or "Uploaded"
            tooltip = "Uploaded successfully"
        else:
            uploaded_text, tooltip = "Pending", "Not uploaded yet"
        if removed:
            tooltip = "Removed: goes to the Recycle Bin when you click Apply"
        item.setText(COL_UPLOADED, uploaded_text)
        item.setToolTip(COL_NAME, tooltip)
        item.setToolTip(COL_UPLOADED, tooltip)
        self._set_foreground(item, COL_UPLOADED, 'offline' if bad else None)

        for col in range(COL_UPLOADED + 1):
            font = item.font(col)
            font.setStrikeOut(removed)
            item.setFont(col, font)

    def _set_foreground(self, item: QTreeWidgetItem, col: int, color_key: Optional[str]) -> None:
        """A status colour (get_online_status_colors) or text.secondary; None leaves the QSS colour."""
        if color_key == 'secondary':
            item.setForeground(col, self._secondary)
        elif color_key:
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
        self._read_colors()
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
        """[(filename, {'image_url', 'thumb_url', 'size_bytes', 'width', 'height', 'uploaded_ts'}), ...]
        for the uploaded images (GallerySnapshot.images)."""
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

    def pending_text(self) -> str:
        """The pending strip's text: "2 files to add, 1 to remove. Nothing changes on disk until you apply."
        Empty with nothing pending."""
        adds, removes = len(self.added_files), len(self.removed_files)
        parts = []
        if adds:
            parts.append(f"{adds} file{'' if adds == 1 else 's'} to add")
        if removes:
            noun = "" if adds else (" file" if removes == 1 else " files")
            parts.append(f"{removes}{noun} to remove")
        return f"{', '.join(parts)}. {PENDING_TAIL}" if parts else ""

    def _emit_pending(self) -> None:
        pending = self.has_pending_changes()
        if pending != self._last_pending:
            self._last_pending = pending
            self.pending_changed.emit(pending)
        text = self.pending_text()
        if text != self._last_pending_text:
            self._last_pending_text = text
            self.pending_text_changed.emit(text)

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
            # Moved or gone since it was listed: keep the changes, touch nothing, and show
            # the tab as a missing folder shows it (the recorded images, read-only)
            self._enter_folder_missing()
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
            self.add_btn.setToolTip(self._missing_tooltip())
        else:
            self.add_btn.setToolTip(self._lock_reason if not self._editable else "")
        self.file_list.setAcceptDrops(can_edit)

        selected = self._selected_names()
        only_pending = bool(selected) and all(n in self.added_files for n in selected)
        blocked_by_status = self._is_completed and not only_pending
        self.remove_btn.setEnabled(can_edit and bool(selected) and not blocked_by_status)
        if self._folder_missing:
            self.remove_btn.setToolTip(self._missing_tooltip())
        elif not self._editable:
            self.remove_btn.setToolTip(self._lock_reason)
        elif self._is_completed:
            self.remove_btn.setToolTip("" if only_pending else COMPLETED_TOOLTIP)
        else:
            self.remove_btn.setToolTip("")

    def update_button_states(self):
        """The Select links' counts and the summary.

        "invalid (N)" counts the invalid files and the failed uploads; "offline on <host> (N)" the
        images the last check found offline. A link with a count of 0 is disabled (not clickable).
        """
        invalid = sum(1 for n in self._rows if not self.file_status.get(n, (True, ""))[0]
                      or self._upload_status(n)[0] == 'failed')
        offline = sum(1 for n in self._rows
                      if n not in self.added_files and self._online_states.get(n) == 'offline')
        self.select_all_link.setEnabled(bool(self._rows))
        self.select_invalid_link.setText(f"invalid ({invalid})")
        self.select_invalid_link.setEnabled(invalid > 0)
        self.select_offline_link.setText(f"offline on {self._host_name} ({offline})")
        self.select_offline_link.setEnabled(offline > 0)
        self.summary_label.set_value(self.summary_text())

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
        # A glyph button's tooltip is its name, so it keeps one
        for btn, name in ((self.cover_btn, ""), (self.open_btn, "Open"), (self.show_folder_btn, "Show in folder")):
            btn.setToolTip(self._missing_tooltip() if self._folder_missing else name)

    def on_selection_changed(self):
        """Update buttons, details and preview for the selection"""
        self._update_action_buttons()
        self._show_selection_details()

    # -------------------------------------------------------- side panel

    def _show_selection_details(self) -> None:
        selected = self._selected_names()
        single = selected[0] if len(selected) == 1 else None
        if single is not None:
            self.show_file_details(single)
            if self._folder_missing:
                self._preview_gen += 1
                self.preview_box.set_image(None)
                self.preview_box.setText(NO_PREVIEW_FOLDER_MISSING)  # nothing is downloaded
            else:
                self._load_preview(self._path_for(single))
            return
        self._preview_gen += 1
        self.preview_box.set_image(None)
        self.preview_box.setText(f"{len(selected)} files selected" if selected else "No file selected")
        self.name_label.setVisible(False)
        self.details_grid.setVisible(False)
        self.note_label.setVisible(False)

    def show_file_details(self, filename: str):
        """One file's name, its Path ... Thumbnail grid (a Problem row for an invalid file or a
        failed upload) and a note for a pending change. A file waiting to be added is read at its source."""
        self.name_label.set_value(filename)
        self.name_label.setVisible(True)

        dims = self._file_dims(filename)
        size_bytes = self._sizes.get(filename)
        data = {} if filename in self.added_files else (self._image_links.get(filename) or {})
        problem = ""
        if filename in self.file_status and not self.file_status[filename][0]:
            problem = self.file_status[filename][1]
        elif filename not in self.added_files and not self._is_video:
            upload_status, upload_error = self._upload_status(filename)
            if upload_status == 'failed':
                problem = upload_error or "The upload failed"
        values = {
            'path': os.path.normpath(self._path_for(filename)),  # shown with native separators
            'dims': f"{dims[0]} × {dims[1]}" if dims else "",
            'size': format_binary_size(size_bytes, 1) if size_bytes is not None else "",
            'image': data.get('image_url') or "",
            'thumb': data.get('thumb_url') or data.get('thumbnail_url') or "",
            'problem': problem,
        }
        for key, (label, value) in self._detail_rows.items():
            value.set_value(values[key])
            shown = key != 'problem' or bool(problem)
            label.setVisible(shown)
            value.setVisible(shown)
        if problem:
            set_status_color(self._detail_rows['problem'][1], 'offline')
        self.details_grid.setVisible(True)

        note = ""
        if filename in self.added_files:
            if filename in self.original_files:
                note = ("Added in this session. It replaces the gallery's file of the same name, "
                        "which goes to the Recycle Bin when you click Apply.")
            else:
                note = "Added in this session. It is copied into the gallery when you click Apply."
        elif filename in self.removed_files:
            note = "Marked for removal. It goes to the Recycle Bin when you click Apply."
        self.note_label.setText(note)
        self.note_label.setVisible(bool(note))

    def detail_labels(self) -> List[str]:
        """The details grid's labels showing, top to bottom."""
        if self.details_grid.isHidden():
            return []
        return [label.text() for label, _value in self._detail_rows.values() if not label.isHidden()]

    def detail_value(self, label_text: str) -> str:
        """The value beside a details label ("Path", "Size", ...), as given."""
        for label, value in self._detail_rows.values():
            if label.text() == label_text:
                return value.value()
        raise KeyError(label_text)

    def details_plain_text(self) -> str:
        """The details pane's text, line by line: what the preview box says, the name, the grid, the note."""
        lines = [] if self.preview_box.has_image() or not self.preview_box.text() else [self.preview_box.text()]
        if not self.name_label.isHidden():
            lines.append(self.name_label.value())
        lines += [f"{text}: {self.detail_value(text)}" for text in self.detail_labels()]
        if not self.note_label.isHidden():
            lines.append(self.note_label.text())
        return "\n".join(lines)

    def _load_preview(self, path: str) -> None:
        """Load a scaled preview on the panel's pool thread."""
        self._preview_gen += 1
        self.preview_box.set_image(None)
        self.preview_box.setText("")
        task = BackgroundTask(lambda gen=self._preview_gen: (gen, read_scaled_image(path, PREVIEW_READ_SIDE)))
        task.signals.finished.connect(self._on_preview_loaded)
        self._preview_signals = task.signals
        self._preview_pool.start(task)

    def _on_preview_loaded(self, result) -> None:
        gen, image = result
        if gen != self._preview_gen:
            return
        if image is None or image.isNull():
            self.preview_box.setText(NO_PREVIEW)
            return
        self.preview_box.set_image(image)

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
