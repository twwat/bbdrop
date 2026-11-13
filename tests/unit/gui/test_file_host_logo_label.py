"""IconManager.make_file_host_logo_label: theme-switched vs plain host logos."""

import os

import pytest

from src.gui.icon_manager import IconManager


@pytest.fixture
def icon_manager(qtbot, project_root):
    return IconManager(os.path.join(str(project_root), "assets"))


@pytest.mark.unit
class TestFileHostLogoLabel:

    def test_host_with_light_dark_pair_is_styled_by_the_theme(self, icon_manager):
        """filejoker-light.png / -dark.png: themes/*.qss supply the image."""
        label = icon_manager.make_file_host_logo_label("filejoker", 22)

        assert label.property("hostLogo") == "filejoker"
        assert label.pixmap() is None or label.pixmap().isNull()
        # 419x100 source scaled to 22px tall keeps its aspect ratio; minimum,
        # not fixed, so it widens to fill a table cell like a pixmap label
        assert (label.minimumWidth(), label.minimumHeight()) == (92, 22)
        assert label.maximumHeight() == 22
        assert label.maximumWidth() > 92

    def test_host_without_pair_shows_its_png(self, icon_manager):
        label = icon_manager.make_file_host_logo_label("filedot", 22)

        assert label.property("hostLogo") is None
        assert label.pixmap().height() == 22

    def test_unknown_host_has_no_logo(self, icon_manager):
        assert icon_manager.make_file_host_logo_label("no-such-host", 22) is None

    @pytest.mark.parametrize("theme", ["light", "dark"])
    def test_each_theme_file_names_the_matching_logo(self, project_root, theme):
        qss = (project_root / "assets" / "styles" / "themes" / f"{theme}.qss").read_text(encoding="utf-8")
        # image-position: left keeps the logo at the cell's left edge like the
        # pixmap logos, instead of centring it in a widened label
        assert (f'QLabel[hostLogo="filejoker"] {{ image: url(assets:hosts/logo/filejoker-{theme}.png); '
                f'image-position: left; }}' in qss)
        assert (project_root / "assets" / "hosts" / "logo" / f"filejoker-{theme}.png").exists()
