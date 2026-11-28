"""IconManager.make_file_host_logo_label: theme-switched vs plain host logos."""

import os
import shutil

import pytest
from PyQt6.QtGui import QPixmap

from src.gui.icon_manager import IconManager, scale_logo_to_height


@pytest.fixture
def icon_manager(qtbot, project_root):
    return IconManager(os.path.join(str(project_root), "assets"))


@pytest.fixture
def app_stylesheet(qapp):
    """Set the app stylesheet for a test and put the old one back after."""
    old = qapp.styleSheet()
    yield qapp.setStyleSheet
    qapp.setStyleSheet(old)


def theme_qss(project_root, theme):
    return (project_root / "assets" / "styles" / "themes" / f"{theme}.qss").read_text(encoding="utf-8")


@pytest.mark.unit
class TestFileHostLogoLabel:

    def test_host_with_light_dark_pair_is_styled_by_the_theme(self, icon_manager, app_stylesheet, project_root):
        """filejoker-light.png / -dark.png: themes/*.qss supply the image."""
        app_stylesheet(theme_qss(project_root, "light"))
        label = icon_manager.make_file_host_logo_label("filejoker", 22)

        assert label.property("hostLogo") == "filejoker"
        assert label.pixmap() is None or label.pixmap().isNull()
        # 419x100 source scaled to 22px tall keeps its aspect ratio; minimum,
        # not fixed, so it widens to fill a table cell like a pixmap label
        assert (label.minimumWidth(), label.minimumHeight()) == (92, 22)
        assert label.maximumHeight() == 22
        assert label.maximumWidth() > 92

    def test_pair_without_theme_rule_shows_a_pixmap(self, qtbot, tmp_path, project_root, app_stylesheet):
        """Both PNGs but no stylesheet rule names the host: never a blank label."""
        logo_dir = tmp_path / "assets" / "hosts" / "logo"
        logo_dir.mkdir(parents=True)
        src = project_root / "assets" / "hosts" / "logo"
        shutil.copy(src / "filejoker-light.png", logo_dir / "fakehost-light.png")
        shutil.copy(src / "filejoker-dark.png", logo_dir / "fakehost-dark.png")
        app_stylesheet("")

        label = IconManager(str(tmp_path / "assets")).make_file_host_logo_label("fakehost", 22)

        assert label.property("hostLogo") is None
        assert round(label.pixmap().deviceIndependentSize().height()) == 22

    def test_host_without_pair_shows_its_png(self, icon_manager):
        label = icon_manager.make_file_host_logo_label("filedot", 22)

        assert label.property("hostLogo") is None
        assert round(label.pixmap().deviceIndependentSize().height()) == 22

    def test_unknown_host_has_no_logo(self, icon_manager):
        assert icon_manager.make_file_host_logo_label("no-such-host", 22) is None

    @pytest.mark.parametrize("bad", ["../logo/filejoker", "../filejoker", "file joker", "", "x" * 101])
    def test_bad_host_names_get_no_logo(self, icon_manager, bad):
        assert icon_manager.make_file_host_logo_label(bad, 22) is None

    def test_plain_logo_is_scaled_at_the_screens_real_resolution(self, icon_manager, monkeypatch):
        """The label's pixmap comes from scale_logo_to_height.

        QLabel converts a pixmap to its own screen's ratio, and the test
        screen is 1.0, so the label's pixmap can't show the 125% result;
        TestScaleLogoToHeight covers what the helper makes.
        """
        import src.gui.icon_manager as im
        calls = []
        real = im.scale_logo_to_height

        def spy(pixmap, height, ratio=None):
            calls.append(height)
            return real(pixmap, height, ratio)

        monkeypatch.setattr(im, "scale_logo_to_height", spy)

        icon_manager.make_file_host_logo_label("filedot", 22)

        assert calls == [22]

    @pytest.mark.parametrize("theme", ["light", "dark"])
    def test_each_theme_file_names_the_matching_logo(self, project_root, theme):
        qss = theme_qss(project_root, theme)
        # image-position: left keeps the logo at the cell's left edge like the
        # pixmap logos, instead of centring it in a widened label
        assert (f'QLabel[hostLogo="filejoker"] {{ image: url(assets:hosts/logo/filejoker-{theme}.png); '
                f'image-position: left; }}' in qss)
        assert (project_root / "assets" / "hosts" / "logo" / f"filejoker-{theme}.png").exists()

    def test_the_themed_label_has_a_size_but_draws_only_through_the_assets_search_path(
            self, icon_manager, app_stylesheet, project_root, qtbot, tmp_path):
        """Why FileJoker's logo could draw nothing (gallery window cleanup, task 7).

        The label has no pixmap (the theme's ``image:`` rule draws it), but it isn't 0 x 0: the
        icon manager gives it the logo's width at the asked height as its minimum size. What it
        draws comes only from the ``assets:`` search path that BBDropGUI registers at start-up: in a
        process without it the same label is an empty box of that size.
        """
        from PyQt6.QtCore import QDir
        from PyQt6.QtWidgets import QHBoxLayout, QWidget
        logo = project_root / "assets" / "hosts" / "logo" / "filejoker-light.png"
        for name in ("without.png", "with.png"):  # Qt remembers an image by its URL, so one file for each run
            (tmp_path / name).write_bytes(logo.read_bytes())
        saved = QDir.searchPaths("assets")

        def ink(search_paths, image):
            QDir.setSearchPaths("assets", search_paths)
            app_stylesheet(f'QLabel[hostLogo="filejoker"] {{ image: url(assets:{image}); image-position: left; }}')
            label = icon_manager.make_file_host_logo_label("filejoker", 17)
            box = QWidget()
            qtbot.addWidget(box)
            box.resize(200, 40)
            row = QHBoxLayout(box)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(label)
            row.addStretch(1)
            box.show()
            qtbot.waitExposed(box)
            picture = box.grab().toImage()
            background = picture.pixelColor(150, 20)
            drawn = sum(1 for x in range(label.width()) for y in range(label.height())
                        if picture.pixelColor(x, y) != background)
            return (label.width(), label.height()), drawn

        try:
            _, without_path = ink([], "without.png")
            size, with_path = ink([str(tmp_path)], "with.png")
        finally:
            QDir.setSearchPaths("assets", saved)

        assert size == (71, 17)  # 419 x 100 at 17 px tall: not 0 x 0
        assert with_path > 0
        assert without_path == 0

@pytest.mark.unit
class TestScaleLogoToHeight:

    @pytest.fixture
    def source(self, qtbot, project_root):
        return QPixmap(str(project_root / "assets" / "hosts" / "logo" / "filedot.png"))  # 355x100

    @pytest.mark.parametrize("ratio, real_height", [(1.0, 22), (1.25, 28), (1.5, 33), (2.0, 44)])
    def test_real_pixels_follow_the_screen_scale(self, source, ratio, real_height):
        scaled = scale_logo_to_height(source, 22, ratio)

        assert scaled.height() == real_height
        assert scaled.devicePixelRatio() == ratio
        assert round(scaled.deviceIndependentSize().height()) == 22

    def test_keeps_the_aspect_ratio(self, source):
        scaled = scale_logo_to_height(source, 22, 1.25)

        assert scaled.width() == round(355 * 28 / 100)

    def test_without_a_ratio_uses_the_screens(self, source, monkeypatch):
        import src.gui.icon_manager as im
        monkeypatch.setattr(im, "_screen_pixel_ratio", lambda: 1.5)

        assert scale_logo_to_height(source, 22).height() == 33


@pytest.mark.unit
class TestHostLogoLabel:
    """make_host_logo_label: one call for image hosts and file hosts."""

    def test_image_host_gets_its_config_logo(self, icon_manager):
        label = icon_manager.make_host_logo_label("imx", 20)
        assert label is not None
        pixmap = label.pixmap()
        assert not pixmap.isNull()
        assert round(pixmap.height() / pixmap.devicePixelRatio()) == 20

    def test_file_host_gets_its_file_host_logo(self, icon_manager):
        label = icon_manager.make_host_logo_label("rapidgator", 20)
        assert label is not None

    def test_unknown_host_has_none(self, icon_manager):
        assert icon_manager.make_host_logo_label("nosuchhost", 20) is None
        assert icon_manager.make_image_host_logo_label("rapidgator", 20) is None
