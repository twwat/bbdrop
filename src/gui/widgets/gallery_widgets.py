"""
Gallery Widgets
The widgets and image helpers the gallery Properties window's parts share (the properties
panel, the journey and the Files tab):

    ValueText      a read-only value that wraps anywhere, selectable, always in full
    PathText       a path in full, wrapping only after its separators
    ClickLabel     a label that emits ``clicked``, with the mockup's dashed underline when editable
    RoundedImage   an image clipped to rounded corners, covering or fitting its box

and ``read_scaled_image`` / ``cover_crop``, which read and crop images on a pool thread.
"""

from typing import List, Optional

from PyQt6.QtCore import QEvent, QMimeData, QRectF, QSize, Qt, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QImageReader, QPainter, QPen, QPixmap, QTextOption
from PyQt6.QtWidgets import QFrame, QLabel, QSizePolicy, QTextEdit

from src.gui.widgets.gallery_style import paint_rounded_pixmap

FIT = Qt.AspectRatioMode.KeepAspectRatio              # read_scaled_image: the whole image inside the box
COVER = Qt.AspectRatioMode.KeepAspectRatioByExpanding  # ... enough to cover the box, to be cropped

ZWSP, WORD_JOINER, NBSP = '\u200b', '\u2060', '\u00a0'
_PATH_SEPARATORS = '\\/'


def shown_text(text: str) -> str:
    """The characters a wrapped display text stands for: break marks dropped, spaces given back."""
    return text.replace(ZWSP, '').replace(WORD_JOINER, '').replace(NBSP, ' ')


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
        glue = WORD_JOINER if fits(text) else ZWSP
        return glue.join(NBSP if c == ' ' else c for c in text)

    out = []
    for segment in segments:
        if fits(segment) or ' ' not in segment:
            out.append(glued(segment))
        else:
            words = segment.split(' ')
            # joined before the space too: after a hyphen a non-breaking space still allows a break
            out.append((WORD_JOINER + NBSP + ZWSP).join(glued(word) for word in words))
    return ZWSP.join(out)


def read_scaled_image(path: str, side: int, mode: Qt.AspectRatioMode = FIT) -> QImage:
    """Read an image scaled down for a side x side box, never up (runs on a pool thread).

    FIT: to fit inside the box, whole. COVER: its short side at least ``side``, enough to
    fill the box once cropped (cover_crop), whatever the image's orientation.
    """
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid():
        target = size.scaled(side, side, mode)
        if target.width() < size.width() or target.height() < size.height():
            reader.setScaledSize(target)
    return reader.read()


def cover_crop(image: QImage, size: QSize) -> QImage:
    """The image scaled to cover size, centred and cropped to it (safe on a pool thread)."""
    scaled = image.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                          Qt.TransformationMode.SmoothTransformation)
    return scaled.copy((scaled.width() - size.width()) // 2, (scaled.height() - size.height()) // 2,
                       size.width(), size.height())


class ValueText(QTextEdit):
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


class PathText(ValueText):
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
        data.setText(shown_text(self.textCursor().selectedText()))
        return data

    def wrapped_lines(self) -> List[str]:
        """The lines as laid out, in the characters they show."""
        lines = []
        block = self.document().begin()
        while block.isValid():
            layout = block.layout()
            for i in range(layout.lineCount()):
                line = layout.lineAt(i)
                lines.append(shown_text(block.text()[line.textStart():line.textStart() + line.textLength()]))
            block = block.next()
        return lines


class ClickLabel(QLabel):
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


class RoundedImage(ClickLabel):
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
