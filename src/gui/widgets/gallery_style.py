"""
Gallery Style
The shared looks of the Gallery Properties window, from the approved mockup
(docs/superpowers/specs/2026-11-25-gallery-window-mockups/theme-check.html):

    galleryStyle "b"         normal button (.b)
    galleryStyle "bPrimary"  primary button (.b.pr): outlined and written in the accent colour
    galleryStyle "ic"        22 x 22 icon button (.ic); its border shows on hover; glyphFont
                             picks the glyph's font, as the mockup's browser does
    galleryStyle "link"      blue label link (.link / .blu)
    galleryStyle "mut"       muted text (.mut)
    galleryStyle "badge"     count badge (.cnt)

Each helper only tags its widget with the dynamic property ``galleryStyle``; the
theme QSS (light.qss and dark.qss, under QDialog#galleryPropertiesWindow) draws it,
so a theme switch restyles them at once.

The online, partial and offline colours exist only in Python
(``get_online_status_colors``), so ``set_status_color`` sets them on the widget
itself; call it again at each refresh so a theme switch reaches them.
"""

from typing import Dict, Optional

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPalette, QPixmap, QTransform
from PyQt6.QtWidgets import QLabel, QPushButton, QSizePolicy, QToolButton, QWidget

from src.gui.theme_manager import get_color_token, get_online_status_colors

STYLE_PROPERTY = 'galleryStyle'
STATUS_PROPERTY = 'statusColor'
GLYPH_FONT_PROPERTY = 'glyphFont'
ICON_BUTTON_SIZE = 22

# The font the mockup's browser falls back to for each glyph Segoe UI draws differently (matched
# pixel by pixel against the mockup's render). The theme QSS maps 'symbol' to Segoe UI Symbol and
# 'math' to Cambria Math. Without it ⋯ draws as 1 px dots against the mockup's 2 x 2, ✕ in hairlines,
# and ⧉ ⟳ ↻ ⤢ a size smaller.
GLYPH_FONTS = {"⋯": 'math', "✕": 'symbol', "⧉": 'math', "⟳": 'math', "↻": 'math', "⤢": 'math'}

# Glyphs the mockup's browser sets off-centre in their box: the theme QSS pads the box on the
# other side (glyphNudge) so the ink lands where the mockup's does. ⧉ sits 2 px left everywhere;
# the Image host row's ↗ sits 5 px left and 2 px up ('arrow'), the Forum row's only 2 px up
# ('arrowUp'). Each row sets its own: the two arrows sit differently.
GLYPH_NUDGE_PROPERTY = 'glyphNudge'
GLYPH_NUDGES = {"⧉": 'copy'}

# Keys for set_status_color: the first three from get_online_status_colors, the
# last two from the theme QSS (text.secondary and text.muted)
_ONLINE_KEYS = ('online', 'partial', 'offline')
_QSS_KEYS = ('secondary', 'placeholder')
STATUS_KEYS = _ONLINE_KEYS + _QSS_KEYS


def repolish(widget: QWidget) -> None:
    """Let the stylesheet see a changed dynamic property."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_gallery_style(widget: QWidget, name: str) -> None:
    widget.setProperty(STYLE_PROPERTY, name)
    repolish(widget)


def styled_button(text: str, primary: bool = False) -> QPushButton:
    """A normal (.b) or primary (.b.pr) button.

    Its text is laid out with fractional advances (hinted only vertically), as the mockup's browser
    lays it out: full hinting rounds each glyph's advance, which drew the semibold Retry 2 px
    narrower than the mockup's 51 x 22 box. The theme QSS sets the size and weight.
    """
    button = QPushButton(text)
    font = button.font()
    font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
    button.setFont(font)
    button.setProperty(STYLE_PROPERTY, 'bPrimary' if primary else 'b')
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def icon_button(glyph: str, tooltip: str) -> QToolButton:
    """A 22 x 22 glyph button (.ic) with a tooltip, which is also its accessible name."""
    button = QToolButton()
    button.setText(glyph)
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setProperty(STYLE_PROPERTY, 'ic')
    font = GLYPH_FONTS.get(glyph)
    if font:
        button.setProperty(GLYPH_FONT_PROPERTY, font)
    nudge = GLYPH_NUDGES.get(glyph)
    if nudge:
        button.setProperty(GLYPH_NUDGE_PROPERTY, nudge)
    button.setFixedSize(ICON_BUTTON_SIZE, ICON_BUTTON_SIZE)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class _LinkLabel(QLabel):
    """Plain text that acts as a link: its colour comes from the QSS, not the palette's link colour.

    A click emits ``linkActivated`` with the label's text; a disabled link does nothing.
    """

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self._sync_cursor()

    def _sync_cursor(self) -> None:
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.isEnabled() else Qt.CursorShape.ArrowCursor)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == event.Type.EnabledChange:
            self._sync_cursor()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if (event.button() == Qt.MouseButton.LeftButton and self.isEnabled()
                and self.rect().contains(event.position().toPoint())):
            self.linkActivated.emit(self.text())


def link_label(text: str) -> QLabel:
    """A blue label link (.link): emits ``linkActivated`` when clicked."""
    label = _LinkLabel(text)
    # Fully hinted, unlike the buttons: measured against the mockup, vertical-only hinting drew the bold
    # 8.625 pt "+ Send to another host" 129 px wide (mockup 124, hinted 127) and "See files" 46 (44, 47)
    label.setProperty(STYLE_PROPERTY, 'link')
    return label


def accent_color() -> QColor:
    """accent.primary, for a link inside rich text (QSS can't colour an anchor)."""
    return get_color_token('accent.primary')


def set_status_color(widget: QWidget, key: str, colors: Optional[Dict[str, QColor]] = None) -> None:
    """Colour a widget's text (or a StatusDot) with a status colour.

    'online', 'partial' and 'offline' come from ``colors`` (get_online_status_colors(), read
    here when not given) and are set on the widget's own stylesheet, which this helper owns.
    'secondary' (text.secondary, everything the spec calls muted) and 'placeholder'
    (text.muted: "click to add" and struck-through links only) come from the theme QSS.
    """
    if key not in STATUS_KEYS:
        raise ValueError(f"Unknown status colour {key!r}; expected one of {STATUS_KEYS}")
    if key in _ONLINE_KEYS:
        colors = colors if colors is not None else get_online_status_colors()
        widget.setStyleSheet(f"color: {colors[key].name()};")
    else:
        widget.setStyleSheet("")
    widget.setProperty(STATUS_PROPERTY, key)
    repolish(widget)


def paint_rounded_pixmap(painter: QPainter, rect: QRectF, pixmap: QPixmap, radius: float) -> None:
    """Paint a pixmap into rect with rounded, antialiased corners (QSS radius doesn't clip a pixmap).

    The pixmap is drawn 1:1 in device pixels: make it rect's size times the device pixel ratio, or
    give it that ratio (setDevicePixelRatio), which the brush applies by itself.
    """
    ratio = max(1.0, pixmap.deviceIndependentSize().width() / rect.width()) if rect.width() > 0 else 1.0
    brush = QBrush(pixmap)
    brush.setTransform(QTransform().translate(rect.x(), rect.y()).scale(1 / ratio, 1 / ratio))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(brush)
    painter.drawRoundedRect(rect, radius, radius)
    painter.restore()


class StatusDot(QWidget):
    """A round dot (the mockup's .dot) in its text colour; colour it with set_status_color."""

    def __init__(self, diameter: int = 8, parent=None):
        super().__init__(parent)
        self.setFixedSize(diameter, diameter)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.palette().color(QPalette.ColorRole.WindowText))
        painter.drawEllipse(self.rect())
        painter.end()
