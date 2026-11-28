#!/usr/bin/env python3
"""
Render the real Gallery Properties window offscreen, to compare with the mockups.

Usage:
    python tests/visual/render_gallery_window.py --base DIR --out DIR
        [--theme dark|light|both] [--db-galleries 2495,2496] [--scenarios all|name,name]

--base is a COPY of the BBDrop base folder (bbdrop.db, bbdrop.ini): it becomes
BBDROP_BASE_PATH, and the script refuses the real ~/.bbdrop. Nothing is shown
on screen and no network is used. Every QSettings goes to a temporary INI, so the user's
real settings are never read or written.

Writes to --out:
    mockup-data-{theme}-overview.png        the window at 980 x 760, fed the mockup's data
    mockup-data-{theme}-files.png           the same window on the Files tab, IMG_0412.jpg selected
    mockup-data-{theme}-files-pending.png   the same, with two files waiting to be added (the
                                            pending strip; nothing is copied, the changes are discarded)
    mockup-data-{theme}-overview-full.png   the whole Overview at its full height
    scenario-{name}-{theme}-{overview|overview-full|files}.png
                                            for each --scenarios name (tests/visual/gallery_window_mockup_data.py's
                                            SCENARIO_NAMES), the mockup's data with one thing changed
    g{id}-{theme}-{overview|overview-full|files}.png
                                            for each --db-galleries id, read from --base's DB
                                            (Files: its first file selected)

Not collected by pytest (the name has no test_ prefix).
"""

import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[2]

WINDOW_SIZE = (980, 760)
FULL_HEIGHT = 2000  # before the Overview scrolls, the window is simply made this tall
MIB = 1024 * 1024
# Custom/Ext columns the mockup's table shows; the other Custom/Ext columns are hidden
VISIBLE_COLUMNS = ("CUSTOM1", "CUSTOM2", "EXT1")
ALL_HIDEABLE_COLUMNS = ("CUSTOM1", "CUSTOM2", "CUSTOM3", "CUSTOM4", "EXT1", "EXT2", "EXT3", "EXT4")

MOCKUP_SELECTED_FILE = "IMG_0412.jpg"
MOCKUP_BBCODE = (
    "[b]Summer Trip 2026[/b] — 87 images\n"
    "[url=https://imx.to/g/7xk2Pq][img]https://imx.to/u/t/2026/11/20/cover.jpg[/img][/url]\n"
    "Download: [url=https://rapidgator.net/file/3f9c2a7e1b0d4e55]Rapidgator[/url]"
)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Render the Gallery Properties window offscreen.")
    parser.add_argument("--base", required=True, help="a copy of the base folder (BBDROP_BASE_PATH)")
    parser.add_argument("--out", required=True, help="folder the PNGs are written to")
    parser.add_argument("--theme", choices=("dark", "light", "both"), default="both")
    parser.add_argument("--db-galleries", default="",
                        help="comma-separated gallery ids to render from the DB in --base")
    parser.add_argument("--scenarios", default="",
                        help="'all', or comma-separated scenario names, rendered from the mockup's data")
    args = parser.parse_args(argv)
    args.ids = [int(x) for x in args.db_galleries.split(",") if x.strip()]
    return args


def parse_scenarios(text: str) -> list:
    """The scenario names --scenarios asks for. It imports src, so it runs once the settings are isolated."""
    from tests.visual.gallery_window_mockup_data import SCENARIO_NAMES
    names = [x.strip() for x in text.split(",") if x.strip()]
    if names == ["all"]:
        return list(SCENARIO_NAMES)
    unknown = [n for n in names if n not in SCENARIO_NAMES]
    if unknown:
        sys.exit(f"Unknown scenario(s) {', '.join(unknown)}; choose from all, {', '.join(SCENARIO_NAMES)}.")
    return names


def refuse_real_base(base: str) -> None:
    real = os.path.realpath(os.path.expanduser("~/.bbdrop"))
    if os.path.realpath(base) == real:
        sys.exit(f"Refusing to use the real BBDrop folder {real}: pass a copy as --base.")


def pump(app, seconds: float) -> None:
    from PyQt6.QtCore import QThreadPool
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        QThreadPool.globalInstance().waitForDone(50)


def wait_for_snapshot(app, window, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while window._snapshot is None and time.time() < end:
        pump(app, 0.1)
    if window._snapshot is None:
        raise RuntimeError("The window never received its snapshot")


def patch_everywhere(stack: ExitStack, name: str, original, replacement) -> None:
    """Replace `original` by `replacement` in every loaded module that holds it under `name`.

    Modules bind `from x import name` at import, so patching the defining module is not enough.
    """
    for module in list(sys.modules.values()):
        if getattr(module, name, None) is original:
            stack.enter_context(patch.object(module, name, replacement))


def isolate_settings(stack: ExitStack, root: str) -> None:
    """Send every QSettings(org, app) to an INI file under `root`, so a render never touches
    the user's real settings (the registry on Windows).

    The window, the queue and the theme code all name the app's own ("BBDropUploader",
    "BBDropGUI") and friends explicitly, so the BBDropRenderTest application name doesn't
    isolate them. Explicit file paths pass through unchanged.
    """
    from PyQt6 import QtCore
    real = QtCore.QSettings

    class RenderQSettings(real):
        def __init__(self, *args, **kwargs):
            if len(args) >= 2 and isinstance(args[0], str) and isinstance(args[1], real.Format):
                super().__init__(*args, **kwargs)  # QSettings(fileName, format)
                return
            names = [a for a in args if isinstance(a, str)]
            org = names[0] if names else (QtCore.QCoreApplication.organizationName() or "default")
            app = names[1] if len(names) > 1 else (QtCore.QCoreApplication.applicationName() or org)
            safe = lambda text: "".join(c if c.isalnum() or c in "-_." else "_" for c in text)  # noqa: E731
            folder = os.path.join(root, safe(org))
            os.makedirs(folder, exist_ok=True)
            super().__init__(os.path.join(folder, f"{safe(app)}.ini"), real.Format.IniFormat)

    patch_everywhere(stack, "QSettings", real, RenderQSettings)


def theme_patches(stack: ExitStack, theme: str) -> None:
    """Make every is_dark_mode (the function and each module's own name for it) answer for `theme`,
    and show host logos whatever the user's 'Show host logos' setting is."""
    import src.gui.icon_manager as icon_manager
    import src.gui.theme_manager as theme_manager
    patch_everywhere(stack, "is_dark_mode", theme_manager.is_dark_mode, lambda: theme == "dark")
    patch_everywhere(stack, "should_show_host_logos", icon_manager.should_show_host_logos, lambda: True)


def make_stub_main_window(queue_manager):
    """The part of BBDropGUI the window and ThemeManager reach into."""
    from PyQt6.QtWidgets import QMainWindow
    mw = QMainWindow()
    mw.queue_manager = queue_manager
    for name in ("context_menu_helper", "copy_bbcode_to_clipboard", "file_host_controller",
                 "open_forum_composer", "regenerate_bbcode_for_gallery", "start_single_item",
                 "update_forum_post_from_ui", "view_bbcode_files", "set_image_host_for_galleries",
                 "gallery_table_controller", "file_host_manager", "gallery_table"):
        setattr(mw, name, MagicMock())
    mw._refresh_button_icons = lambda: None
    mw.refresh_all_status_icons = lambda: None
    return mw


def make_mockup_main_window(item):
    """A stub main window for the mockup's data: no queue, no DB, no workers."""
    from src.gui.widgets.gallery_table import GalleryTableWidget
    queue_manager = MagicMock()
    queue_manager.get_item.side_effect = lambda path: item
    mw = make_stub_main_window(queue_manager)

    def worker_for(host_id):
        worker = MagicMock()
        # Gofile is the host uploading this gallery, so its Cancel is active; the others are idle
        worker.current_db_id = item.db_id if host_id == "gofile" else None
        return worker
    mw.file_host_manager.get_worker.side_effect = worker_for

    shown = {getattr(GalleryTableWidget, f"COL_{name}") for name in VISIBLE_COLUMNS}
    hidden = {getattr(GalleryTableWidget, f"COL_{name}") for name in ALL_HIDEABLE_COLUMNS} - shown
    mw.gallery_table.isColumnHidden.side_effect = lambda col: col in hidden
    mw.gallery_table.table.isColumnHidden.side_effect = lambda col: col in hidden

    mw.worker = MagicMock()
    mw.worker.rename_worker.login_successful = True  # IMX link checks are allowed
    return mw


def grab_overview_full(app, window):
    """The whole Overview at its full height."""
    scroll = getattr(window, "body_scroll", None)
    if scroll is not None:
        return scroll.widget().grab()
    window.resize(WINDOW_SIZE[0], FULL_HEIGHT)
    pump(app, 1.0)
    pixmap = window.grab()
    window.resize(*WINDOW_SIZE)
    pump(app, 1.0)
    return pixmap


def save(pixmap, out: str, name: str, written: list) -> None:
    path = os.path.join(out, name)
    if not pixmap.save(path):
        raise RuntimeError(f"Could not write {path}")
    written.append(path)
    print(f"  wrote {path}  ({pixmap.width()} x {pixmap.height()})")


def new_window(mw, path):
    from PyQt6.QtCore import Qt
    from src.gui.dialogs.gallery_properties_window import GalleryPropertiesWindow
    window = GalleryPropertiesWindow(mw, path)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.resize(*WINDOW_SIZE)
    window.show()
    return window


def render_mockup(app, mw, folder: str, snapshot, theme: str, out: str, written: list,
                  scenario: str = "") -> None:
    """The mockup's data (scenario ''): overview, overview-full, files and files-pending as
    mockup-data-*.png. A scenario: overview, overview-full and files as scenario-<name>-*.png."""
    from src.gui.dialogs import gallery_properties_window
    from src.gui.widgets import gallery_journey
    with patch.object(gallery_properties_window, "load_gallery_snapshot", lambda *a, **k: snapshot), \
            patch.object(gallery_journey, "resolve_gallery_bbcode",
                         lambda *a, **k: (MOCKUP_BBCODE, "database")):
        window = new_window(mw, snapshot.path)
        wait_for_snapshot(app, window)
        pump(app, 3.0)
        if any(row.state == "uploading" for row in snapshot.host_rows):
            window.journey.set_host_progress("gofile", int(167.2 * MIB), int(398.1 * MIB), 6.1 * MIB)
        pump(app, 0.5)
        prefix = f"scenario-{scenario}" if scenario else "mockup-data"
        save(window.grab(), out, f"{prefix}-{theme}-overview.png", written)
        save(grab_overview_full(app, window), out, f"{prefix}-{theme}-overview-full.png", written)
        window.select_tab("files")
        pump(app, 4.0)
        window.files_panel.select_file(MOCKUP_SELECTED_FILE)  # the mockup's selected row, when listed
        pump(app, 1.0)
        save(window.grab(), out, f"{prefix}-{theme}-files.png", written)
        if scenario:
            window.close()
            return
        window.files_panel.add_paths(pending_sources(out))
        pump(app, 1.0)
        save(window.grab(), out, f"{prefix}-{theme}-files-pending.png", written)
        window.force_close()  # discards the pending adds: nothing is copied


def pending_sources(out: str) -> list:
    """Two small JPEGs outside the gallery whose names it doesn't hold, for the pending strip's render."""
    from PIL import Image
    folder = os.path.join(out, "pending-source")
    os.makedirs(folder, exist_ok=True)
    paths = []
    for name, colour in (("IMG_0601.jpg", (200, 180, 160)), ("IMG_0602.jpg", (160, 180, 200))):
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            Image.new("RGB", (400, 300), colour).save(path, quality=60)
        paths.append(path)
    return paths


def render_db_galleries(app, mw, ids, base: str, theme: str, out: str, written: list) -> None:
    from PyQt6.QtCore import Qt
    con = sqlite3.connect(os.path.join(base, "bbdrop.db"))
    try:
        for gid in ids:
            row = con.execute("select path from galleries where id=?", (gid,)).fetchone()
            if row is None:
                raise RuntimeError(f"No gallery {gid} in {base}")
            window = new_window(mw, row[0])
            pump(app, 4.0)
            save(window.grab(), out, f"g{gid}-{theme}-overview.png", written)
            save(grab_overview_full(app, window), out, f"g{gid}-{theme}-overview-full.png", written)
            window.select_tab("files")
            pump(app, 4.0)
            first = window.files_panel.file_list.topLevelItem(0)
            if first is not None:
                window.files_panel.select_file(first.data(0, Qt.ItemDataRole.UserRole))
                pump(app, 1.0)
            save(window.grab(), out, f"g{gid}-{theme}-files.png", written)
            window.close()
    finally:
        con.close()


def main(argv=None) -> list:
    args = parse_args(argv)
    refuse_real_base(args.base)
    os.environ["BBDROP_BASE_PATH"] = args.base
    # The Windows platform plugin (offscreen has no fonts), at 1x: no high-DPI scaling and fonts
    # at 96 DPI whatever the display scaling is, so a logical pixel is a mockup CSS pixel.
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    os.environ["QT_FONT_DPI"] = "96"
    sys.path.insert(0, str(PROJECT_ROOT))
    os.makedirs(args.out, exist_ok=True)

    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtWidgets import QApplication
    QCoreApplication.setOrganizationName("BBDropRenderTest")
    QCoreApplication.setApplicationName("BBDropRenderTest")
    app = QApplication(sys.argv[:1])

    settings_root = tempfile.mkdtemp(prefix="bbdrop-render-settings-")
    try:
        with ExitStack() as run:
            # Before any src import: modules bind QSettings when they are imported
            isolate_settings(run, settings_root)
            return render_all(app, args)
    finally:
        shutil.rmtree(settings_root, ignore_errors=True)


def render_all(app, args) -> list:
    from PyQt6.QtCore import QDir
    from src.gui.icon_manager import init_icon_manager
    from src.gui.theme_manager import ThemeManager, get_assets_dir
    from tests.visual.gallery_window_mockup_data import (
        make_mockup_folder, mockup_item, mockup_snapshot, scenario_data,
    )
    scenarios = parse_scenarios(args.scenarios)

    # What main_window.py does at start-up: the stylesheets' url(assets:...) images (FileJoker's
    # logo, the combo, spin and check indicators) load through this search path
    QDir.addSearchPath("assets", get_assets_dir())

    folder = make_mockup_folder(os.path.join(args.out, "mockup-folder"))
    item = mockup_item(folder)
    now = time.time()
    snapshot = mockup_snapshot(folder, now=now)
    db_mw = None
    if args.ids:
        from src.storage.queue_manager import QueueManager
        db_mw = make_stub_main_window(QueueManager())

    written: list = []
    for theme in (("dark", "light") if args.theme == "both" else (args.theme,)):
        print(f"[{theme}]")
        with ExitStack() as stack:
            theme_patches(stack, theme)
            mockup_mw = make_mockup_main_window(item)
            for mw in (mockup_mw, db_mw):
                if mw is not None:
                    ThemeManager(mw).apply_theme(theme)
            init_icon_manager(get_assets_dir())
            pump(app, 1.0)
            render_mockup(app, mockup_mw, folder, snapshot, theme, args.out, written)
            for name in scenarios:
                scenario_item, scenario_snapshot = scenario_data(name, folder, now)
                scenario_mw = make_mockup_main_window(scenario_item)
                render_mockup(app, scenario_mw, folder, scenario_snapshot, theme, args.out, written,
                              scenario=name)
            if db_mw is not None:
                render_db_galleries(app, db_mw, args.ids, args.base, theme, args.out, written)
    print(f"{len(written)} images written to {args.out}")
    return written


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
