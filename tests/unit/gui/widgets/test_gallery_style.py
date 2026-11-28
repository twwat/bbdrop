"""gallery_style's glyph buttons and styled buttons, which the Files tab still uses (the journey's rows moved
to the app's icon buttons and the theme's own buttons). Task 8 retires gallery_style and this file with it."""

import os

import pytest

pytestmark = pytest.mark.unit

THEMES = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'assets', 'styles', 'themes')


def theme_text(name):
    with open(os.path.join(THEMES, name), encoding='utf-8') as f:
        return f.read()


class TestGlyphButtons:
    def test_icon_button_has_an_accessible_name(self, qapp):
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button("⧉", "Copy link").accessibleName() == "Copy link"

    @pytest.mark.parametrize("glyph, font", [("⋯", 'math'), ("✕", 'symbol'), ("⧉", 'math'),
                                             ("⟳", 'math'), ("↻", 'math'), ("⤢", 'math'), ("↗", None)])
    def test_glyphs_use_the_mockups_font(self, qapp, glyph, font):
        """The mockup's browser draws these from Segoe UI Symbol or Cambria Math: its ⋯ has 2 x 2 dots."""
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button(glyph, "x").property('glyphFont') == font

    @pytest.mark.parametrize("glyph, nudge", [("⧉", 'copy'), ("↗", None), ("⋯", None)])
    def test_off_centre_glyphs_are_nudged(self, qapp, glyph, nudge):
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button(glyph, "x").property('glyphNudge') == nudge

    @pytest.mark.parametrize("name", ['light.qss', 'dark.qss'])
    def test_glyph_font_and_nudge_rules_exist_in_both_themes(self, name):
        text = theme_text(name)
        assert '[glyphFont="symbol"]' in text and 'Segoe UI Symbol' in text
        assert '[glyphFont="math"]' in text and 'Cambria Math' in text
        assert '[glyphNudge="arrow"]' in text and '[glyphNudge="copy"]' in text


class TestStyledButtons:
    def test_buttons_use_unhinted_advances(self, qapp):
        from PyQt6.QtGui import QFont
        from src.gui.widgets.gallery_style import styled_button
        for primary in (True, False):
            font = styled_button("Retry", primary=primary).font()
            assert font.hintingPreference() == QFont.HintingPreference.PreferVerticalHinting

    @pytest.mark.parametrize("name", ['light', 'dark'])
    def test_primary_buttons_are_semibold_in_both_themes(self, name):
        with open(os.path.join(THEMES, f'{name}.qss'), encoding='utf-8') as f:
            rule = next(line for line in f if 'QPushButton[galleryStyle="bPrimary"] {' in line)
        assert 'font-weight: 600;' in rule and 'padding: 2px 10px;' in rule
