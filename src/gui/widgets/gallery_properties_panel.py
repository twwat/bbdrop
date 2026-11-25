"""
Gallery Properties Panel
The left column of the gallery Properties window's Overview tab, as the approved
mockup draws it (docs/superpowers/specs/2026-11-25-gallery-window-mockups/theme-check.html):
the cover with its caption, a strip of thumbnails, and the Properties list.
Template, Image host and the Custom and Ext fields are edited in place.

The panel does no network or database work on the GUI thread, and no
filesystem checks: it reads the queue item it is given and the file list (and
the folder's existence) the window passes in, and loads images on its own
thread pool.
"""

import os
import re
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QEvent, QMimeData, QRectF, QSize, Qt, QThreadPool, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QImageReader, QPainter, QPen, QPixmap, QTextOption
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QLabel, QLineEdit, QMenu, QSizePolicy, QSpacerItem, QStackedWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from src.core.host_registry import get_display_name
from src.gui.table_row_manager import format_timestamp_for_display
from src.gui.widgets.gallery_style import (
    STATUS_PROPERTY, link_label, paint_rounded_pixmap, repolish, set_status_color,
)
from src.gui.widgets.gallery_table import GalleryTableWidget
from src.gui.widgets.video_sheet_utils import resolve_sheet_path
from src.processing.tasks import BackgroundTask
from src.utils.format_utils import format_binary_rate, format_binary_size
from src.utils.logger import log

# Sizes, in logical pixels, from the mockup's CSS
COVER_WIDTH, COVER_HEIGHT = 270, 170   # .cover (the column is 270 wide)
COVER_RADIUS = 4
CAPTION_INSET = 8                      # .cover span: left 8, bottom 8
STRIP_GAP_ABOVE = 5                    # .thumbs margin-top
TILE_HEIGHT = 36                       # .thumbs div
TILE_GAP = 4
TILE_RADIUS = 3
STRIP_SLOTS = 5                        # repeat(5, 1fr)
HEADING_GAP_ABOVE = 12                 # .hdg margin-top
GRID_GAP_ABOVE = 6                     # .props margin-top (the .hdg's 2 px bottom margin collapses into it)
LABEL_COLUMN = 88                      # grid-template-columns: 88px 1fr
ROW_GAP = 5                            # row-gap

COVER_CAPTION = "cover"
FIRST_IMAGE_CAPTION = "first image"
SHEET_CAPTION = "screenshot sheet"
NO_PREVIEW = "No preview"
NO_PREVIEW_FOLDER_MISSING = "No preview, the folder is missing"
PLACEHOLDER = "click to add"
DASH = "—"
DROP = " ▾"     # a value that opens a menu, and folded fields
UNFOLD = " ▴"   # the More link once the folded fields show
# set_image_host_for_galleries skips galleries in these states
HOST_LOCKED_STATUSES = ("uploading", "completed")
HOST_LOCKED_TOOLTIP = "The image host can't be changed once a gallery has started uploading or has completed."

_CUSTOM_COLUMNS = ('CUSTOM1', 'CUSTOM2', 'CUSTOM3', 'CUSTOM4', 'EXT1', 'EXT2', 'EXT3', 'EXT4')
_LONG_RUN = re.compile(r'(\S{24})(?=\S)')

def _field_label(name: str) -> str:
    """'CUSTOM3' -> 'Custom 3', 'EXT1' -> 'Ext 1'."""
    kind, number = name.rstrip('1234'), name[len(name.rstrip('1234')):]
    return f"{kind.capitalize()} {number}"


def _fold_text(names: List[str]) -> str:
    """The folded fields as the More link lists them: 'Custom 3–4, Ext 2–4'."""
    parts = []
    for kind in ('CUSTOM', 'EXT'):
        numbers = [int(n[len(kind):]) for n in names if n.startswith(kind)]
        runs: List[List[int]] = []
        for number in numbers:
            if runs and number == runs[-1][-1] + 1:
                runs[-1].append(number)
            else:
                runs.append([number])
        if runs:
            spans = [f"{r[0]}–{r[-1]}" if len(r) > 1 else str(r[0]) for r in runs]
            parts.append(f"{kind.capitalize()} {', '.join(spans)}")
    return ", ".join(parts)


def _breakable(text: str) -> str:
    """Let a long unbroken run wrap: a zero-width space every 24 characters (a label wraps only at breaks)."""
    return _LONG_RUN.sub('\\1\u200b', text)


_ZWSP, _WORD_JOINER, _NBSP = '\u200b', '\u2060', '\u00a0'
_PATH_SEPARATORS = '\\/'


def _shown_text(text: str) -> str:
    """The characters a wrapped display text stands for: break marks dropped, spaces given back."""
    return text.replace(_ZWSP, '').replace(_WORD_JOINER, '').replace(_NBSP, ' ')


def _wrap_anywhere(text: str) -> str:
    """Text that wraps between any two characters and keeps every space visible (no word boundaries)."""
    return _ZWSP.join(_NBSP if c == ' ' else c for c in text)


def _path_wrap_text(path: str, fits) -> str:
    """A path that wraps only after its separators, never dropping a character.

    Spaces become non-breaking and the characters of a segment are joined, so the
    break points are after each separator. A segment that ``fits(text)`` says is
    too wide for a line may also break after its spaces (each space stays at the
    end of its line), and a word in it too wide for a line may break anywhere, so
    it starts on the line it follows instead of leaving that line short.
    """
    segments, current = [], ''
    for c in path:
        current += c
        if c in _PATH_SEPARATORS:
            segments.append(current)
            current = ''
    if current:
        segments.append(current)

    def glued(text: str) -> str:
        glue = _WORD_JOINER if fits(text) else _ZWSP
        return glue.join(_NBSP if c == ' ' else c for c in text)

    out = []
    for segment in segments:
        if fits(segment) or ' ' not in segment:
            out.append(glued(segment))
        else:
            words = segment.split(' ')
            # joined before the space too: after a hyphen a non-breaking space still allows a break
            out.append((_WORD_JOINER + _NBSP + _ZWSP).join(glued(word) for word in words))
    return _ZWSP.join(out)


@dataclass(frozen=True)
class _SheetLookup:
    """A video's screenshot sheet, found on the pool thread: finding it checks files."""
    path: str
    in_memory: str


def _read_cover(source, side: int) -> tuple:
    """(the file read, its image) for a path or a _SheetLookup (runs on a pool thread)."""
    if isinstance(source, _SheetLookup):
        path = resolve_sheet_path(SimpleNamespace(path=source.path, screenshot_sheet_path=source.in_memory))
    else:
        path = source
    if not path:
        return '', None
    return path, read_cover_image(path, side)


def read_cover_image(path: str, side: int) -> QImage:
    """Read an image scaled so its short side is at least `side` (runs on a pool thread).

    Enough to fill a box up to side x side, cropped, whatever the image's orientation.
    """
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid():
        target = size.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
        if target.width() < size.width():
            reader.setScaledSize(target)
    return reader.read()


def cover_crop(image: QImage, size: QSize) -> QImage:
    """The image scaled to cover size, centred and cropped to it (safe on a pool thread)."""
    scaled = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                          Qt.TransformationMode.SmoothTransformation)
    return scaled.copy((scaled.width() - size.width()) // 2, (scaled.height() - size.height()) // 2,
                       size.width(), size.height())


class _ValueText(QTextEdit):
    """A read-only value that wraps anywhere, can be selected and always shows in full."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setProperty('propertiesRole', 'value')
        self.document().setDocumentMargin(2)
        self._value = ""
        self._fit()

    def value(self) -> str:
        """The text as given (the document turns a non-breaking space into a plain one)."""
        return self._value

    def set_value(self, text: str) -> None:
        if self._value != text:
            self._value = text
            self.setPlainText(text)
        self._fit()

    def set_document_margin(self, margin: int) -> None:
        self.document().setDocumentMargin(margin)
        self._fit()

    def _fit(self) -> None:
        width = self.viewport().width()
        doc = self.document()
        doc.setTextWidth(width if width > 0 else 200)
        self.setFixedHeight(int(doc.size().height()) + 2 * self.frameWidth())

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._fit()  # a theme's font reaches the document only now

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class _PathText(_ValueText):
    """A path in full, wrapping only after its separators; a copy gives the plain path back."""

    _shown = ""

    def set_value(self, text: str) -> None:
        self._value = text
        self._show()

    def _show(self) -> None:
        metrics = self.fontMetrics()
        width = self.viewport().width() or 200
        shown = _path_wrap_text(self._value, lambda segment: metrics.horizontalAdvance(segment) <= width)
        # Compared with what was set, not toPlainText() (which turns a non-breaking space into a
        # plain one): setting it again would drop the user's selection at every refresh
        if shown != self._shown:
            self._shown = shown
            self.setPlainText(shown)
        self._fit()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._show()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._show()

    def createMimeDataFromSelection(self) -> QMimeData:
        data = QMimeData()
        data.setText(_shown_text(self.textCursor().selectedText()))
        return data

    def wrapped_lines(self) -> List[str]:
        """The lines as laid out, in the characters they show."""
        lines = []
        block = self.document().begin()
        while block.isValid():
            layout = block.layout()
            for i in range(layout.lineCount()):
                line = layout.lineAt(i)
                lines.append(_shown_text(block.text()[line.textStart():line.textStart() + line.textLength()]))
            block = block.next()
        return lines


class _ClickLabel(QLabel):
    """A label that emits ``clicked`` on a left click while it is clickable.

    With ``propertiesRole="editable"`` it draws the mockup's dashed underline (.ed: 1 px
    dashed border.default) along its bottom row: 3 px dashes, 2 px gaps, as the browser draws
    it. QSS's own dashed border is a dotted half-tone at 1 px. The theme QSS sets the colour
    through ``qproperty-underlineColor`` and keeps the row free with ``padding-bottom``.
    """

    clicked = pyqtSignal()

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._clickable = True
        self._underline = QColor()
        self.setIndent(0)  # QLabel indents its text when the style gives it a frame
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _get_underline(self) -> QColor:
        return self._underline

    def _set_underline(self, color) -> None:
        self._underline = QColor(color)
        self.update()

    underlineColor = pyqtProperty(QColor, _get_underline, _set_underline)

    def set_clickable(self, clickable: bool) -> None:
        self._clickable = clickable
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.property('propertiesRole') == 'editable' and self._underline.isValid():
            painter = QPainter(self)
            pen = QPen(self._underline, 1)
            pen.setDashPattern([3, 2])
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            y = self.height() - 1
            painter.drawLine(0, y, self.width(), y)
            painter.end()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()


class _RoundedImage(_ClickLabel):
    """An image clipped to rounded corners: scaled to cover the widget, centred and cropped, or
    with ``fit`` scaled to fit inside it, centred, whole.

    Without an image it is a plain label: the theme QSS draws its fill and text. With ``fit``
    the fill also shows around the image.
    """

    def __init__(self, radius: int, parent=None, fit: bool = False):
        super().__init__("", parent)
        self._radius = radius
        self._fit = fit
        self._image: Optional[QImage] = None
        self._cache: Optional[QPixmap] = None
        self.file_name = ""  # the file a thumbnail tile shows

    def radius(self) -> int:
        return self._radius

    def set_image(self, image: Optional[QImage]) -> None:
        self._image = image if image is not None and not image.isNull() else None
        self._cache = None
        self.update()

    def has_image(self) -> bool:
        return self._image is not None

    def _target(self) -> QRectF:
        """Where the image goes: the whole widget, or with ``fit`` the image's shape fitted and centred."""
        if not self._fit:
            return QRectF(self.rect())
        size = self._image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                      max(1, size.width()), max(1, size.height()))

    def _scaled(self, target: QRectF, ratio: float) -> QPixmap:
        size = QSize(max(1, round(target.width() * ratio)), max(1, round(target.height() * ratio)))
        if self._cache is None or self._cache.size() != size:
            self._cache = QPixmap.fromImage(cover_crop(self._image, size))
        return self._cache

    def paintEvent(self, event) -> None:
        if self._image is None:
            super().paintEvent(event)
            return
        if self._fit:
            super().paintEvent(event)  # the QSS box (rounded fill) shows around a fitted image
        target = self._target()
        painter = QPainter(self)
        paint_rounded_pixmap(painter, target, self._scaled(target, max(1.0, self.devicePixelRatioF())),
                             self._radius)
        painter.end()


class _ThumbStrip(QWidget):
    """Five equal slots, 4 px apart, filled in order by the visible tiles (the mockup's .thumbs grid)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(TILE_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.tiles: List[QWidget] = []

    def sizeHint(self) -> QSize:
        return QSize(COVER_WIDTH, TILE_HEIGHT)

    def relayout(self) -> None:
        shown = [t for t in self.tiles if not t.isHidden()][:STRIP_SLOTS]
        pitch = (self.width() + TILE_GAP) / STRIP_SLOTS
        for i, tile in enumerate(shown):
            x = round(i * pitch)
            tile.setGeometry(x, 0, round((i + 1) * pitch) - TILE_GAP - x, TILE_HEIGHT)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()


class _InlineEdit(QLineEdit):
    """The line edit a Custom or Ext value turns into; Escape emits ``cancelled``."""

    cancelled = pyqtSignal()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _InPlaceEditor(QStackedWidget):
    """A Custom or Ext value: dashed-underlined text that turns into a line edit when clicked.

    Enter or leaving the field emits ``committed`` with the text; Escape puts the value back.
    It is as tall as the page showing, so at rest a row is the label's height.
    """

    committed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.value = ""
        self._active = False
        self.label = _ClickLabel()
        self.label.setProperty('propertiesRole', 'editable')
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.edit = _InlineEdit()
        self.edit.setProperty('propertiesRole', 'inlineEdit')
        # The stacked layout sizes itself by every page's minimum, shown or not: at rest the
        # line edit must not hold the row at its own height
        self.edit.setMinimumHeight(1)
        self.addWidget(self.label)
        self.addWidget(self.edit)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.label.clicked.connect(self.start_edit)
        self.edit.editingFinished.connect(self._finish)
        self.edit.cancelled.connect(self._cancel)
        self.currentChanged.connect(lambda _index: self.updateGeometry())
        self._show_value()

    def sizeHint(self) -> QSize:
        return self.currentWidget().sizeHint()

    def minimumSizeHint(self) -> QSize:
        return self.currentWidget().minimumSizeHint()

    def hasHeightForWidth(self) -> bool:
        return self.currentWidget().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        return self.currentWidget().heightForWidth(width)

    def editing(self) -> bool:
        return self._active

    def set_value(self, value: str) -> None:
        """The stored value; the text being typed is left alone."""
        self.value = value
        if not self._active:
            self._show_value()

    def _show_value(self) -> None:
        if self.value:
            self.label.setText(_breakable(self.value))
            if self.label.property(STATUS_PROPERTY) is not None:
                self.label.setProperty(STATUS_PROPERTY, None)
                repolish(self.label)
        else:
            self.label.setText(PLACEHOLDER)
            if self.label.property(STATUS_PROPERTY) != 'placeholder':
                set_status_color(self.label, 'placeholder')

    def start_edit(self) -> None:
        self._active = True
        self.edit.setMinimumHeight(self.edit.sizeHint().height())
        self.edit.setText(self.value)
        self.setCurrentWidget(self.edit)
        self.edit.setFocus(Qt.FocusReason.MouseFocusReason)
        self.edit.selectAll()

    def _finish(self) -> None:
        if not self._active:
            return
        self._active = False
        text = self.edit.text()
        self._show_value()
        self.edit.setMinimumHeight(1)
        self.setCurrentWidget(self.label)
        self.committed.emit(text)

    def _cancel(self) -> None:
        if not self._active:
            return
        self._active = False
        self.edit.setText(self.value)
        self._show_value()
        self.edit.setMinimumHeight(1)
        self.setCurrentWidget(self.label)


class GalleryPropertiesPanel(QWidget):
    """The cover, the thumbnail strip and the Properties list of one gallery."""

    # A thumbnail's filename, or '' for "+N": the window opens the Files tab on it
    show_files_requested = pyqtSignal(str)

    def __init__(self, main_window, gallery_path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("galleryPropertiesPanel")
        self._main_window = main_window
        self.gallery_path = gallery_path
        self._item = None
        self._renamed: Optional[bool] = None

        self._sources: List[str] = []
        self._folder_exists = True  # until a snapshot says otherwise
        self._shown_strip: Optional[tuple] = None
        self._cover_source = None  # a path, a _SheetLookup or None
        self._cover_file = ""      # the file the cover shows (a sheet's once found)
        self._caption_word = ""
        self._saved: Dict[str, str] = {}  # custom/ext field -> value last known to be stored
        self._unfolded = False

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        # A result is used only while its group's generation is current
        self._gens = {'cover': 0, 'thumbs': 0}
        self._live_signals: dict = {}  # (group, gen, key) -> task signals, kept until delivered
        self._targets: Dict[str, _RoundedImage] = {}

        self.value_widgets: Dict[str, QWidget] = {}
        self._rows: Dict[str, Tuple[QLabel, QWidget]] = {}  # key -> (label, value widget), in order

        self._build_ui()

    # ----------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        # No scroll area of its own: the window's body scrolls as one page
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # The cover, with its caption overlaid bottom-left
        self.cover_box = _RoundedImage(COVER_RADIUS)
        self.cover_box.setProperty('propertiesRole', 'cover')
        self.cover_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_box.setWordWrap(True)
        self.cover_box.setFixedSize(COVER_WIDTH, COVER_HEIGHT)
        self.cover_box.set_clickable(False)
        self.cover_box.setText(NO_PREVIEW)
        self._targets['cover'] = self.cover_box
        self.cover_caption = QLabel(self.cover_box)
        self.cover_caption.setProperty('propertiesRole', 'caption')
        self.cover_caption.setVisible(False)
        layout.addWidget(self.cover_box)

        # The strip: four thumbnails and "+N", or up to five thumbnails
        self._strip_gap = QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        layout.addItem(self._strip_gap)  # 5 px while the strip shows
        self.thumb_strip = _ThumbStrip()
        self._tiles: List[_RoundedImage] = []
        for i in range(STRIP_SLOTS):
            tile = _RoundedImage(TILE_RADIUS, self.thumb_strip)
            tile.setObjectName(f"thumb{i}")
            tile.setProperty('propertiesRole', 'thumb')
            tile.clicked.connect(lambda t=tile: self.show_files_requested.emit(t.file_name))
            tile.setVisible(False)
            self._tiles.append(tile)
            self._targets[tile.objectName()] = tile
        self.plus_tile = _RoundedImage(TILE_RADIUS, self.thumb_strip)
        self.plus_tile.setProperty('propertiesRole', 'plusTile')
        self.plus_tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.plus_tile.setToolTip("Show all files")
        self.plus_tile.clicked.connect(lambda: self.show_files_requested.emit(''))
        self.plus_tile.setVisible(False)
        self.thumb_strip.tiles = self._tiles + [self.plus_tile]
        self.thumb_strip.setVisible(False)
        layout.addWidget(self.thumb_strip)

        layout.addSpacing(HEADING_GAP_ABOVE)
        self.heading = QLabel("Properties")
        self.heading.setProperty('propertiesRole', 'heading')
        layout.addWidget(self.heading)
        layout.addSpacing(GRID_GAP_ABOVE)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(ROW_GAP)
        grid.setColumnMinimumWidth(0, LABEL_COLUMN)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self._grid = grid

        folder = _PathText()
        folder.setProperty('propertiesRole', 'path')
        folder.set_document_margin(0)
        self._add_row('FOLDER', "Folder", folder)
        for key, text in (('ADDED', "Added"), ('FINISHED', "Finished"), ('SIZE', "Size"), ('SPEED', "Avg speed")):
            self._add_row(key, text, self._plain_value())
        self._add_row('TEMPLATE', "Template", self._menu_value(self._open_template_menu))
        self._add_row('IMAGE_HOST', "Image host", self._menu_value(self._open_image_host_menu))
        self._add_row('RENAMED', "Renamed", self._plain_value())
        for name in _CUSTOM_COLUMNS:
            editor = _InPlaceEditor()
            editor.committed.connect(lambda text, f=name.lower(): self._commit_custom(f, text))
            self._add_row(name, _field_label(name), editor)
        self.more_link = link_label("")
        self.more_link.linkActivated.connect(self._toggle_folded)
        self._add_row('MORE', "More", self.more_link)
        layout.addStretch(1)

    @staticmethod
    def _plain_value() -> QLabel:
        label = QLabel()
        label.setProperty('propertiesRole', 'value')
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        return label

    @staticmethod
    def _menu_value(on_click) -> _ClickLabel:
        label = _ClickLabel()
        label.setProperty('propertiesRole', 'editable')
        label.setProperty('propertiesDrop', True)  # a drop-down: the QSS gives it the mockup's taller row
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.clicked.connect(on_click)
        return label

    def _add_row(self, key: str, label_text: str, widget: QWidget) -> None:
        label = QLabel(label_text)
        label.setProperty('propertiesRole', 'label')
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        row = self._grid.rowCount()
        self._grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
        self._grid.addWidget(widget, row, 1)
        self.value_widgets[key] = widget
        self._rows[key] = (label, widget)

    def _set_row_visible(self, key: str, visible: bool) -> None:
        for widget in self._rows[key]:
            widget.setVisible(visible)

    def row_labels(self) -> List[str]:
        """The labels of the rows showing, top to bottom."""
        return [label.text() for label, _widget in self._rows.values() if not label.isHidden()]

    def value_text(self, key: str) -> str:
        """The value a row shows (a Custom or Ext row: its stored value, '' when empty)."""
        widget = self.value_widgets[key]
        if isinstance(widget, _ValueText):
            return widget.value()
        if isinstance(widget, _InPlaceEditor):
            return widget.value
        return widget.text()

    # --------------------------------------------------------------- values

    def refresh(self, item) -> None:
        """Show the item's current values. Safe to call on every change."""
        self._item = item
        if item is None:
            return

        is_archive = bool(getattr(item, 'is_from_archive', False))
        source = (getattr(item, 'source_archive_path', None) if is_archive else None) or item.path
        # Native separators (many galleries are stored as C:/...); normpath is string work only
        self.value_widgets['FOLDER'].set_value(os.path.normpath(source) if source else "")
        self.value_widgets['ADDED'].setText(
            format_timestamp_for_display(getattr(item, 'added_time', None))[0] or DASH)
        finished = self._finished(item)
        self.value_widgets['FINISHED'].setText(
            format_timestamp_for_display(getattr(item, 'finished_time', None))[0] if finished else DASH)
        final = float(getattr(item, 'final_kibps', 0.0) or 0.0)
        self.value_widgets['SPEED'].setText(format_binary_rate(final, precision=1) if finished and final > 0 else DASH)
        self.value_widgets['SIZE'].setText(self._size_text(item))

        template = getattr(item, 'template_name', "") or ""
        self.value_widgets['TEMPLATE'].setText((template or DASH) + DROP)
        self._show_image_host(item)
        self._show_renamed()

        for name in _CUSTOM_COLUMNS:
            field = name.lower()
            value = str(getattr(item, field, "") or "")
            self._saved[field] = value
            self.value_widgets[name].set_value(value)

        self._apply_folding()
        self._apply_sources()
        self._update_cover()

    def set_renamed(self, renamed: Optional[bool]) -> None:
        """Whether the gallery has been renamed on its image host; None when not known or not applicable."""
        self._renamed = renamed
        self._show_renamed()

    def _display_status(self, item) -> str:
        """The status the table shows (it waits for file hosts); the item's own status without a tracker."""
        tracker = getattr(self._main_window, 'progress_tracker', None)
        if tracker is not None:
            try:
                return tracker.display_status(item)
            except Exception as e:
                log(f"Could not get the display status: {e}", level="debug", category="ui")
        return getattr(item, 'status', "") or ""

    def _finished(self, item) -> bool:
        return bool(getattr(item, 'finished_time', None)) and self._display_status(item) != 'uploading'

    @staticmethod
    def _size_text(item) -> str:
        """'412.6 MiB · 87 images', or '<size> · video'."""
        parts = []
        size = getattr(item, 'total_size', 0) or 0
        if size > 0:
            parts.append(format_binary_size(size, precision=1))
        if (getattr(item, 'media_type', 'image') or 'image') == 'video':
            parts.append("video")
        else:
            count = getattr(item, 'total_images', 0) or 0
            if count > 0:
                parts.append(f"{count} image" + ("" if count == 1 else "s"))
        return " · ".join(parts) or DASH

    def _show_image_host(self, item) -> None:
        label = self.value_widgets['IMAGE_HOST']
        host_id = getattr(item, 'image_host_id', "") or ""
        name = get_display_name(host_id) if host_id else DASH
        locked = getattr(item, 'status', "") in HOST_LOCKED_STATUSES
        # Once it can't change, it doesn't look editable: plain text, and the tooltip says why
        label.setText(name if locked else name + DROP)
        label.setToolTip(HOST_LOCKED_TOOLTIP if locked else "")
        label.set_clickable(not locked)
        role = 'plain' if locked else 'editable'
        if label.property('propertiesRole') != role:
            label.setProperty('propertiesRole', role)
            repolish(label)

    def _show_renamed(self) -> None:
        """IMX galleries with a gallery ID: "Yes", or "Pending" while on the rename backlog."""
        item = self._item
        shown = (item is not None and self._renamed is not None
                 and getattr(item, 'image_host_id', None) == 'imx' and bool(getattr(item, 'gallery_id', None)))
        self._set_row_visible('RENAMED', shown)
        if shown:
            value = self.value_widgets['RENAMED']
            value.setText("Yes" if self._renamed else "Pending")
            set_status_color(value, 'online' if self._renamed else 'secondary')

    def _column_hidden(self, name: str) -> bool:
        """True when the table's header hides this column right now."""
        try:
            gallery_table = self._main_window.gallery_table
            table = getattr(gallery_table, 'table', gallery_table)
            return bool(table.isColumnHidden(getattr(GalleryTableWidget, f'COL_{name}')))
        except Exception as e:
            log(f"Could not read the table's column state: {e}", level="debug", category="ui")
            return False

    def _apply_folding(self) -> None:
        """Fold the Custom and Ext fields that are empty and whose table column is hidden under More."""
        folded = [name for name in _CUSTOM_COLUMNS
                  if not self._saved.get(name.lower()) and not self.value_widgets[name].editing()
                  and self._column_hidden(name)]
        if not folded:
            self._unfolded = False
        for name in _CUSTOM_COLUMNS:
            self._set_row_visible(name, self._unfolded or name not in folded)
        self._set_row_visible('MORE', bool(folded))
        if folded:
            self.more_link.setText(_fold_text(folded) + (UNFOLD if self._unfolded else DROP))

    def _toggle_folded(self, _text: str = "") -> None:
        self._unfolded = not self._unfolded
        self._apply_folding()

    # -------------------------------------------------------------- editing

    def _commit_custom(self, field: str, value: str) -> None:
        editor = self.value_widgets[field.upper()]
        saved = self._saved.get(field, "")
        if value == saved:
            return
        controller = self._main_window.gallery_table_controller
        if controller.set_custom_field(self.gallery_path, field, value):
            self._saved[field] = value
            editor.set_value(value)
        else:
            editor.set_value(saved)

    def _popup(self, label: QLabel, choices: List[Tuple[str, str]], current: str) -> Optional[str]:
        """Show a drop-down of (data, text) choices under the label; the chosen data, or None."""
        menu = QMenu(self)
        for data, text in choices:
            action = menu.addAction(text)
            action.setData(data)
            action.setCheckable(True)
            action.setChecked(data == current)
        chosen = menu.exec(label.mapToGlobal(label.rect().bottomLeft()))
        menu.deleteLater()
        return chosen.data() if chosen is not None else None

    def _template_choices(self) -> List[Tuple[str, str]]:
        names: List[str] = []
        try:
            from src.utils.templates import load_templates
            names = list(load_templates().keys())
        except Exception as e:
            log(f"Could not load templates for the properties panel: {e}", level="error", category="ui")
        current = getattr(self._item, 'template_name', "") or ""
        if current and current not in names:
            names.append(current)
        return [(name, name) for name in names]

    def _image_host_choices(self) -> List[Tuple[str, str]]:
        """The enabled image hosts, and the gallery's own even when it is disabled."""
        host_ids: List[str] = []
        try:
            from src.core.image_host_config import get_image_host_config_manager
            host_ids = list(get_image_host_config_manager().get_enabled_hosts().keys())
        except Exception as e:
            log(f"Could not load image hosts for the properties panel: {e}", level="error", category="ui")
        current = getattr(self._item, 'image_host_id', "") or ""
        if current and current not in host_ids:
            host_ids.append(current)
        return [(host_id, get_display_name(host_id)) for host_id in host_ids]

    def _open_template_menu(self) -> None:
        if self._item is None:
            return
        current = getattr(self._item, 'template_name', "") or ""
        name = self._popup(self.value_widgets['TEMPLATE'], self._template_choices(), current)
        if not name or name == current:
            return
        self._main_window.context_menu_helper.set_template_for_galleries([self.gallery_path], name)
        self._resync()

    def _open_image_host_menu(self) -> None:
        item = self._item
        if item is None or getattr(item, 'status', "") in HOST_LOCKED_STATUSES:
            return
        current = getattr(item, 'image_host_id', "") or ""
        host_id = self._popup(self.value_widgets['IMAGE_HOST'], self._image_host_choices(), current)
        if not host_id or host_id == current:
            return
        self._main_window.set_image_host_for_galleries([self.gallery_path], host_id)
        self._resync()

    def _resync(self) -> None:
        """Show what was really saved: a change can be refused, and then no gallery_changed follows."""
        try:
            current = self._main_window.queue_manager.get_item(self.gallery_path)
        except Exception as e:
            log(f"Could not re-read the gallery: {e}", level="debug", category="ui")
            return
        if current is not None:
            self.refresh(current)

    # ------------------------------------------------------- cover and strip

    def set_thumbnail_sources(self, paths: List[str], folder_exists: bool = True) -> None:
        """Full paths of the gallery's images, in Explorer order (GallerySnapshot.source.files),
        and whether its folder exists (GallerySnapshot.source.exists, read on a pool thread)."""
        self._sources = list(paths or [])
        self._folder_exists = bool(folder_exists)
        self._apply_sources()
        self._update_cover()

    def _is_image_folder(self) -> bool:
        item = self._item
        return (item is not None and not getattr(item, 'is_from_archive', False)
                and (getattr(item, 'media_type', 'image') or 'image') != 'video')

    def _folder_missing(self) -> bool:
        return self._is_image_folder() and not self._folder_exists

    def _cover_choice(self) -> tuple:
        """(caption word, the source: an image path, a _SheetLookup or None, the text shown without an image)."""
        item = self._item
        if item is None:
            return "", None, NO_PREVIEW
        if self._folder_missing():
            return "", None, NO_PREVIEW_FOLDER_MISSING
        parts = [p.strip() for p in (getattr(item, 'cover_source_path', None) or "").split(";")]
        cover = next((p for p in parts if p), "")
        if cover:
            return COVER_CAPTION, cover, NO_PREVIEW
        if getattr(item, 'is_from_archive', False):
            return "", None, NO_PREVIEW
        if (getattr(item, 'media_type', 'image') or 'image') == 'video':
            # Finding the sheet checks files: the load task does it on the pool thread
            lookup = _SheetLookup(getattr(item, 'path', '') or '', getattr(item, 'screenshot_sheet_path', '') or '')
            return SHEET_CAPTION, lookup, NO_PREVIEW
        if self._sources:
            return FIRST_IMAGE_CAPTION, self._sources[0], NO_PREVIEW
        return "", None, NO_PREVIEW

    def _strip_files(self) -> List[str]:
        """The images after the one the cover shows."""
        if not self._is_image_folder() or self._folder_missing():
            return []
        _word, cover, _text = self._cover_choice()
        key = os.path.normcase(os.path.normpath(cover)) if isinstance(cover, str) else None
        return [p for p in self._sources if os.path.normcase(os.path.normpath(p)) != key]

    def _apply_sources(self) -> None:
        rest = self._strip_files()
        if len(rest) <= STRIP_SLOTS:
            shown, extra = rest, 0
        else:
            shown, extra = rest[:STRIP_SLOTS - 1], len(rest) - (STRIP_SLOTS - 1)
        key = (tuple(shown), extra)
        if key == self._shown_strip:
            return
        self._shown_strip = key
        self._gens['thumbs'] += 1
        for i, tile in enumerate(self._tiles):
            path = shown[i] if i < len(shown) else None
            tile.set_image(None)
            tile.file_name = os.path.basename(path) if path else ""
            tile.setToolTip(tile.file_name)
            tile.setVisible(path is not None)
            if path is not None:
                self._load('thumbs', tile.objectName(), path, TILE_HEIGHT * 2)
        self.plus_tile.setText(f"+{extra}" if extra else "")
        self.plus_tile.setVisible(extra > 0)
        self.thumb_strip.setVisible(bool(shown))
        self._strip_gap.changeSize(0, STRIP_GAP_ABOVE if shown else 0,
                                   QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.layout().invalidate()
        self.thumb_strip.relayout()

    def thumb_tiles(self) -> List[_RoundedImage]:
        """The thumbnail tiles showing, left to right (not "+N")."""
        return [t for t in self._tiles if not t.isHidden()]

    def _update_cover(self) -> None:
        word, source, empty_text = self._cover_choice()
        self._caption_word = word
        if source == self._cover_source:
            if source is None:
                self.cover_box.setText(empty_text)
            self._show_caption()
            return
        self._cover_source = source
        self._cover_file = source if isinstance(source, str) else ""  # a sheet's file is known once found
        self._gens['cover'] += 1  # drops a load of the previous cover
        self.cover_box.set_image(None)
        self._show_caption()
        if source is None:
            self.cover_box.setText(empty_text)
            return
        self.cover_box.setText("")
        self._load('cover', 'cover', source, COVER_WIDTH)

    def caption_text(self) -> str:
        """What the caption says, in full ('' without one)."""
        if not (self._caption_word and self._cover_file):
            return ""
        return f"{self._caption_word} · {os.path.basename(self._cover_file)}"

    def _show_caption(self) -> None:
        """The caption sits on the image, 8 px from its bottom-left corner; no image, no caption.

        A name too long for one line wraps inside the cover's width (between any two
        characters: filenames often have no spaces), still anchored bottom-left.
        """
        caption = self.cover_caption
        text = self.caption_text()
        caption.ensurePolished()
        caption.setWordWrap(False)
        caption.setText(text)
        width, height = caption.sizeHint().width(), caption.sizeHint().height()
        widest = COVER_WIDTH - 2 * CAPTION_INSET
        if width > widest:
            caption.setText(_wrap_anywhere(text))
            caption.setWordWrap(True)
            width = widest
            height = caption.heightForWidth(width)
        caption.resize(width, height)
        caption.move(CAPTION_INSET, self.cover_box.height() - CAPTION_INSET - height)
        caption.setVisible(bool(text) and self.cover_box.has_image())

    def _load(self, group: str, key: str, source, side: int) -> None:
        """Read an image, or find a video's sheet and read it, on the pool thread."""
        gen = self._gens[group]
        side = round(side * max(1.0, self.devicePixelRatioF()))
        task = BackgroundTask(lambda: ((group, gen), key) + _read_cover(source, side))
        task.signals.finished.connect(self._on_image_loaded)
        self._live_signals[(group, gen, key)] = task.signals
        self._pool.start(task)

    def _on_image_loaded(self, result) -> None:
        (group, gen), key, path, image = result
        self._live_signals.pop((group, gen, key), None)
        if gen != self._gens[group]:
            return
        target = self._targets.get(key)
        if target is None:
            return
        ok = image is not None and not image.isNull()
        target.set_image(image if ok else None)
        if key == 'cover':
            self._cover_file = path if ok else ""
            self.cover_box.setText("" if ok else NO_PREVIEW)
            self._show_caption()

    # ------------------------------------------------------------ lifecycle

    def shutdown(self) -> None:
        """Stop image loading. The window calls this whenever it closes."""
        for group in self._gens:
            self._gens[group] += 1
        self._pool.clear()
        self._pool.waitForDone(2000)
