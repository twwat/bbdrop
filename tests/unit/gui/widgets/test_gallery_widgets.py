#!/usr/bin/env python3
"""
pytest-qt tests for the Gallery Properties window's shared widgets (gallery_widgets.py):
the icon button, ImageBox and StatusDot.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QPushButton, QWidget

from src.gui import icon_manager as icon_manager_module
from src.gui.icon_manager import IconManager
from src.gui.widgets.gallery_widgets import ImageBox, StatusDot, icon_button, refresh_icons

pytestmark = pytest.mark.unit

ASSETS = Path(__file__).resolve().parents[4] / "assets"


@pytest.fixture
def icons(monkeypatch):
    """The real icon manager over the real assets, the global put back afterwards."""
    manager = IconManager(str(ASSETS))
    monkeypatch.setattr(icon_manager_module, '_icon_manager', manager)
    return manager


def _solid(width: int, height: int, colour: str) -> QImage:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(colour))
    return image


# ----------------------------------------------------------------- icon button

class TestIconButton:
    def test_icon_button_is_app_icon_button(self, qtbot, icons):
        b = icon_button('copy', 'Copy Link')
        qtbot.addWidget(b)
        assert type(b) is QPushButton
        assert b.property('class') == 'icon-btn'
        assert b.property('iconKey') == 'copy'
        assert b.toolTip() == 'Copy Link'
        assert b.accessibleName() == 'Copy Link'
        assert b.text() == ''
        assert not b.icon().isNull()
        assert (b.iconSize().width(), b.iconSize().height()) == (16, 16)

    def test_icon_button_disabled_looks_disabled(self, qtbot, icons):
        enabled, disabled = icon_button('copy', 'x'), icon_button('copy', 'x')
        disabled.setEnabled(False)
        for button in (enabled, disabled):
            qtbot.addWidget(button)
            button.resize(28, 28)
            button.show()
            qtbot.waitExposed(button)
        assert enabled.grab().toImage() != disabled.grab().toImage()

    def test_refresh_icons_follows_theme(self, qtbot, icons):
        parent = QWidget()
        qtbot.addWidget(parent)
        nested = QWidget(parent)
        button = icon_button('copy', 'Copy Link')
        button.setParent(nested)
        plain = QPushButton("no icon key", parent)
        with patch('src.gui.theme_manager.is_dark_mode', return_value=True):
            refresh_icons(parent)
            dark_key = button.icon().cacheKey()
        with patch('src.gui.theme_manager.is_dark_mode', return_value=False):
            refresh_icons(parent)
            light_key = button.icon().cacheKey()
        assert dark_key != light_key
        assert plain.icon().isNull()  # without an iconKey it is left alone

    def test_refresh_icons_without_an_icon_manager_keeps_the_buttons_working(self, qtbot, monkeypatch):
        monkeypatch.setattr(icon_manager_module, '_icon_manager', None)
        parent = QWidget()
        qtbot.addWidget(parent)
        icon_button('copy', 'x').setParent(parent)
        refresh_icons(parent)  # no exception


# ------------------------------------------------------------------- image box

class TestImageBox:
    def test_image_box_exact_fit(self, qtbot):
        image = _solid(270, 360, '#2060c0')
        for x, y, colour in ((0, 0, '#ff0000'), (269, 0, '#00ff00'), (0, 359, '#ffff00'), (269, 359, '#ff00ff')):
            image.setPixelColor(x, y, QColor(colour))
        box = ImageBox()
        qtbot.addWidget(box)
        box.resize(270, 360)
        box.set_image(image)
        grabbed = box.grab().toImage()
        assert box.has_image()
        assert grabbed.pixelColor(0, 0).name() == '#ff0000'
        assert grabbed.pixelColor(269, 0).name() == '#00ff00'
        assert grabbed.pixelColor(0, 359).name() == '#ffff00'
        assert grabbed.pixelColor(269, 359).name() == '#ff00ff'
        assert grabbed.pixelColor(135, 180).name() == '#2060c0'

    def test_image_box_letterbox(self, qtbot):
        box = ImageBox()
        qtbot.addWidget(box)
        box.resize(270, 360)
        background = box.grab().toImage().pixelColor(5, 5)
        box.set_image(_solid(400, 100, '#2060c0'))
        grabbed = box.grab().toImage()
        assert grabbed.pixelColor(5, 5) == background
        assert grabbed.pixelColor(5, 5).name() != '#2060c0'
        assert grabbed.pixelColor(135, 180).name() == '#2060c0'
        # whole, never cropped: the image's width spans the box
        assert grabbed.pixelColor(2, 180).name() == '#2060c0'
        assert grabbed.pixelColor(267, 180).name() == '#2060c0'

    def test_image_box_keeps_its_interface(self, qtbot):
        from src.gui.widgets.gallery_widgets import ClickLabel
        box = ImageBox()
        qtbot.addWidget(box)
        assert isinstance(box, ClickLabel)
        assert not box.has_image()
        assert box.file_name == ""
        box.set_image(_solid(10, 10, '#000000'))
        assert box.has_image()
        box.set_image(None)
        assert not box.has_image()
        box.set_image(QImage())  # a null image is no image
        assert not box.has_image()
        box.set_clickable(False)
        with qtbot.assertNotEmitted(box.clicked):
            qtbot.mouseClick(box, Qt.MouseButton.LeftButton)

    def test_image_box_has_no_radius_or_fit(self):
        assert not hasattr(ImageBox, 'radius')
        with pytest.raises(TypeError):
            ImageBox(4)  # the old radius argument is gone


# ------------------------------------------------------------------ status dot

class TestStatusDot:
    def test_status_dot_glyph(self, qtbot):
        colour = QColor('#206040')
        dot = StatusDot(20, "✓")
        qtbot.addWidget(dot)
        dot.set_color(colour)
        assert (dot.width(), dot.height()) == (20, 20)
        grabbed = dot.grab().toImage()
        assert grabbed.pixelColor(3, 10).name() == colour.name()  # the ring
        middle = [grabbed.pixelColor(x, y) for x in range(6, 15) for y in range(6, 15)]
        assert any(p.lightness() > colour.lightness() + 100 for p in middle)  # the white glyph

    def test_status_dot_without_a_glyph_is_a_plain_dot(self, qtbot):
        colour = QColor('#206040')
        dot = StatusDot(8)
        qtbot.addWidget(dot)
        dot.set_color(colour)
        grabbed = dot.grab().toImage()
        assert grabbed.pixelColor(4, 4).name() == colour.name()

    def test_status_dot_keeps_its_glyph_kind_and_colour(self, qtbot):
        dot = StatusDot(20)
        qtbot.addWidget(dot)
        assert dot.glyph == "" and dot.kind == "" and not dot.color().isValid()
        dot.kind = 'done'
        dot.set_glyph("✓")
        dot.set_color(QColor('#206040'))
        assert (dot.kind, dot.glyph, dot.color().name()) == ('done', "✓", '#206040')

    def test_set_color_repaints_in_the_new_colour(self, qtbot):
        dot = StatusDot(8)
        qtbot.addWidget(dot)
        dot.set_color(QColor('#ff0000'))
        assert dot.grab().toImage().pixelColor(4, 4).name() == '#ff0000'
        dot.set_color(QColor('#0000ff'))
        assert dot.grab().toImage().pixelColor(4, 4).name() == '#0000ff'


def test_value_text_is_plain_and_has_no_private_role(qtbot):
    from src.gui.widgets.gallery_widgets import PathText, ValueText
    for cls in (ValueText, PathText):
        box = cls()
        qtbot.addWidget(box)
        assert box.property('plainLook') == 'true'
        assert box.property('propertiesRole') is None


def test_click_label_has_no_underline_code(qtbot):
    from src.gui.widgets.gallery_widgets import ClickLabel
    label = ClickLabel("x")
    qtbot.addWidget(label)
    assert not hasattr(label, 'underlineColor')
    assert not hasattr(label, '_underline')
