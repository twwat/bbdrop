"""
Gallery Widgets
The widgets and image helpers the gallery Properties window's parts share (the properties
panel, the journey and the Files tab):

    ValueText      a read-only value that wraps anywhere, selectable, always in full, drawn without a box
    PathText       a path in full, wrapping only after its separators
    ClickLabel     a label that emits ``clicked``
    ImageBox       an image drawn whole and square, centred in its box
    StatusDot      a painted circle in a status colour, with an optional glyph
    glyph_color    the text colour that reads on a fill
    icon_button    the app's icon button (``QPushButton`` of class ``icon-btn``) for an icon key
    refresh_icons  re-sets the icons of the buttons below a widget, so a theme switch reaches them
    repolish       lets the stylesheet see a changed dynamic property
    color_text     colours a widget's text from a widget stylesheet
    paint_status   a status word's ``online-status`` property and its status colour

and ``read_scaled_image``, which reads an image scaled down on a pool thread.
"""

from typing import Dict, List, Optional

from PyQt6.QtCore import QEvent, QMimeData, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QImageReader, QPainter, QPalette, QPixmap, QTextOption
from PyQt6.QtWidgets import QAbstractButton, QFrame, QLabel, QPushButton, QSizePolicy, QTextEdit, QWidget

from src.gui.icon_manager import get_icon_manager
from src.gui.theme_manager import get_color_token

FIT = Qt.AspectRatioMode.KeepAspectRatio  # read_scaled_image: the whole image inside the box

ICON_KEY_PROPERTY = 'iconKey'
ICON_SIZE = 16

# What an image box says when it has no image
NO_PREVIEW = "No preview"

ZWSP, WORD_JOINER, NBSP = '\u200b', '\u2060', '\u00a0'
_PATH_SEPARATORS = '\\/'


def repolish(widget: QWidget) -> None:
    """Let the stylesheet see a changed dynamic property."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def color_text(widget: QWidget, color: Optional[QColor]) -> None:
    """Colour a widget's text (or give the theme's own colour back with None).

    A widget stylesheet, since the theme's own ``QWidget`` colour rule outranks a palette (and the
    app's ``online-status`` rules aren't in the assembled theme). The caller reads the colour from the
    theme at each refresh, so a theme switch shows at the next one.
    """
    widget.setStyleSheet(f"color: {color.name()};" if color is not None else "")


def paint_status(label: QLabel, health: Optional[str], colours: Dict[str, QColor]) -> None:
    """A status word's colour: the app's ``online-status`` property (``online``, ``partial``,
    ``offline``; None for the theme's own colour) and, from ``colours`` (``get_online_status_colors``),
    the colour itself. Call it again at each refresh."""
    label.setProperty('online-status', health)
    color_text(label, colours[health] if health else None)


def _themed_icon(icon_key: str) -> QIcon:
    manager = get_icon_manager()
    return manager.get_icon(icon_key) if manager else QIcon()


def icon_button(icon_key: str, tooltip: str) -> QPushButton:
    """The app's icon button: a ``QPushButton`` of class ``icon-btn`` with a 16 px icon.

    It has no text; the tooltip is also its accessible name. The icon key is kept in the
    ``iconKey`` property so that ``refresh_icons`` can set the icon again when the theme changes.
    """
    button = QPushButton()
    button.setProperty('class', 'icon-btn')
    button.setProperty(ICON_KEY_PROPERTY, icon_key)
    button.setIcon(_themed_icon(icon_key))
    button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def refresh_icons(root: QWidget) -> None:
    """Set the icon of every button below root that has an ``iconKey`` again, for the current theme."""
    for button in root.findChildren(QAbstractButton):
        key = button.property(ICON_KEY_PROPERTY)
        if key:
            button.setIcon(_themed_icon(key))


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

    FIT: to fit inside the box, whole, whatever the image's orientation.
    """
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid():
        target = size.scaled(side, side, mode)
        if target.width() < size.width() or target.height() < size.height():
            reader.setScaledSize(target)
    return reader.read()


class ValueText(QTextEdit):
    """A read-only value that wraps anywhere, can be selected and always shows in full.

    It is plain text, not an edit box: ``plainLook="true"`` lets the window's QSS take the box away.
    A widget that wants the theme's own box sets it to ``"false"``. (Not ``plainText``: that is a
    QTextEdit property of its own, the document's text.)
    """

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
        self.setProperty('plainLook', 'true')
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
    """A label that emits ``clicked`` on a left click while it is clickable."""

    clicked = pyqtSignal()

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._clickable = True
        self.setIndent(0)  # QLabel indents its text when the style gives it a frame
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_clickable(self, clickable: bool) -> None:
        self._clickable = clickable
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()


class ImageBox(ClickLabel):
    """An image drawn whole and square: scaled to fit inside the widget, centred.

    Without an image it is a plain label: the theme QSS draws its fill and text. The fill
    also shows around an image that doesn't have the widget's shape.
    """

    def __init__(self, parent=None):
        super().__init__("", parent)
        self._image: Optional[QImage] = None
        self._cache: Optional[QPixmap] = None
        self.file_name = ""  # the file a thumbnail tile shows

    def set_image(self, image: Optional[QImage]) -> None:
        self._image = image if image is not None and not image.isNull() else None
        self._cache = None
        self.update()

    def has_image(self) -> bool:
        return self._image is not None

    def _target(self) -> QRect:
        """Where the image goes: its shape fitted into the widget and centred."""
        size = self._image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        size = QSize(max(1, size.width()), max(1, size.height()))
        return QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                     size.width(), size.height())

    def _scaled(self, target: QRect) -> QPixmap:
        ratio = max(1.0, self.devicePixelRatioF())
        size = QSize(max(1, round(target.width() * ratio)), max(1, round(target.height() * ratio)))
        if self._cache is None or self._cache.size() != size:
            self._cache = QPixmap.fromImage(self._image.scaled(
                size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self._cache.setDevicePixelRatio(ratio)
        return self._cache

    def paintEvent(self, event) -> None:
        super().paintEvent(event)  # the QSS box, and the text when there is no image
        if self._image is None:
            return
        target = self._target()
        painter = QPainter(self)
        painter.drawPixmap(target.topLeft(), self._scaled(target))
        painter.end()


def _relative_luminance(color: QColor) -> float:
    def linear(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * linear(color.redF()) + 0.7152 * linear(color.greenF()) + 0.0722 * linear(color.blueF())


def glyph_color(fill: QColor) -> QColor:
    """The text colour for a glyph on ``fill``: the one of the two themes' ``text.inverse`` tokens
    (black in the dark theme, white in the light one) that contrasts more with the fill, whichever
    theme is on. The fills are status colours and the border token, light in one theme and dark in
    the other, so neither theme's own text colour reads on all of them."""
    fill_lum = _relative_luminance(fill)

    def contrast(ink: QColor) -> float:
        hi, lo = sorted((_relative_luminance(ink), fill_lum), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    return max((get_color_token('text.inverse', True), get_color_token('text.inverse', False)), key=contrast)


class StatusDot(QWidget):
    """A painted circle in a status colour (``set_color``), with an optional glyph.

    The glyph is drawn centred in the app font, in bold, in whichever of the themes' inverse text
    colours reads better on the fill (``glyph_color``). Before ``set_color`` the circle takes
    the text colour. ``glyph`` is what it shows and ``kind`` is a word its owner keeps on it
    (the journey's step state), neither used for drawing beyond the glyph.
    """

    def __init__(self, diameter: int, glyph: str = "", parent=None):
        super().__init__(parent)
        self.glyph = glyph
        self.kind = ""
        self._color = QColor()
        self.setFixedSize(diameter, diameter)

    def set_color(self, color: QColor) -> None:
        self._color = QColor(color)
        self.update()

    def color(self) -> QColor:
        """The fill set by ``set_color`` (invalid before that)."""
        return QColor(self._color)

    def set_glyph(self, glyph: str) -> None:
        self.glyph = glyph
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color if self._color.isValid() else self.palette().color(QPalette.ColorRole.WindowText))
        painter.drawEllipse(self.rect())
        if self.glyph:
            font = self.font()
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(glyph_color(self._color) if self._color.isValid()
                           else self.palette().color(QPalette.ColorRole.Base))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.glyph)
        painter.end()
