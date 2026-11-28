"""The data the Properties window render harness shows for the approved mockup."""

import os

import pytest
from PIL import Image
from PyQt6.QtCore import QByteArray

from tests.visual.gallery_window_mockup_data import (
    MOCKUP_FOLDER_NAME, SCENARIO_NAMES, make_mockup_folder, mockup_item, mockup_snapshot, scenario_data,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    return make_mockup_folder(str(tmp_path_factory.mktemp("mockup")))


def test_mockup_snapshot_matches_mockup(folder):
    snapshot = mockup_snapshot(folder, now=1_800_000_000)

    assert [r.host_id for r in snapshot.host_rows] == [
        'rapidgator', 'keep2share', 'filejoker', 'gofile', 'filedot']
    assert [r.state for r in snapshot.host_rows] == [
        'online', 'offline', 'failed', 'uploading', 'online']
    assert len(snapshot.images) == 87
    assert len(snapshot.source.files) == 87
    assert snapshot.forum_posts[0]['status'] == 'stale'
    assert snapshot.destinations[0]['forum_name'] == 'ExampleBoard'
    assert snapshot.destinations[0]['target_name'] == 'Galleries'
    assert snapshot.destinations[0]['forum_fk'] == snapshot.forum_posts[0]['forum_fk']
    assert snapshot.destinations[0]['target_id'] == snapshot.forum_posts[0]['target_id']
    assert snapshot.renamed is True
    assert snapshot.image_scan['online_count'] == snapshot.image_scan['total_count'] == 87
    assert snapshot.image_scan['checked_ts'] == 1_800_000_000 - 2 * 3600


def test_mockup_folder_has_mockup_files(folder):
    assert os.path.basename(folder) == MOCKUP_FOLDER_NAME == "Summer Trip 2026"
    names = sorted(os.listdir(folder))
    assert len(names) == 87
    assert names[:3] == ['IMG_0398.jpg', 'IMG_0401.jpg', 'IMG_0412.jpg']
    assert 'IMG_0434.jpg' in names and names[-1] == 'IMG_0512.jpg'
    sizes = {}
    for n in ('IMG_0412.jpg', 'IMG_0419.jpg', 'IMG_0398.jpg'):
        with Image.open(os.path.join(folder, n)) as image:
            sizes[n] = image.size
    assert sizes == {'IMG_0412.jpg': (3024, 4032), 'IMG_0419.jpg': (4032, 2268), 'IMG_0398.jpg': (4032, 3024)}


def test_mockup_folder_is_created_only_once(tmp_path):
    first = make_mockup_folder(str(tmp_path))
    marker = os.path.join(first, 'IMG_0398.jpg')
    stamp = os.stat(marker).st_mtime_ns
    assert make_mockup_folder(str(tmp_path)) == first
    assert os.stat(marker).st_mtime_ns == stamp


def test_mockup_item_fields(folder):
    item = mockup_item(folder)

    assert item.cover_source_path == os.path.join(folder, 'IMG_0412.jpg')
    assert item.tab_name == "Main"
    assert (item.name, item.status, item.db_id, item.path) == ("Summer Trip 2026", "completed", 1, folder)
    assert item.gallery_url == "https://imx.to/g/7xk2Pq"
    assert item.finished_time - item.added_time == 7 * 60
    assert item.total_size == int(412.6 * 1024 * 1024)
    assert item.final_kibps == pytest.approx(9.8 * 1024)


# ---------------------------------------------------------------- the render scenarios

def _scenario(name, folder):
    return scenario_data(name, folder, now=1_800_000_000)


def test_every_scenario_is_the_mockup_with_its_one_change(folder):
    mockup_row_states = [r.state for r in mockup_snapshot(folder, now=1_800_000_000).host_rows]
    for name in SCENARIO_NAMES:
        item, snapshot = _scenario(name, folder)
        assert item.name == MOCKUP_FOLDER_NAME and snapshot.path in (folder, item.path)
    # portrait changes nothing: the mockup's cover is already a portrait
    item, snapshot = _scenario('portrait', folder)
    assert item == mockup_item(folder)
    assert [r.state for r in snapshot.host_rows] == mockup_row_states


def test_scenarios_change_what_they_name(folder):
    item, _ = _scenario('wide', folder)
    assert item.cover_source_path == os.path.join(folder, 'IMG_0419.jpg')

    item, snapshot = _scenario('uploading', folder)
    assert (item.status, item.uploaded_images, item.current_kibps) == ('uploading', 41, 6246.4)
    assert {r.host_id: r.state for r in snapshot.host_rows}['gofile'] == 'uploading'

    _, snapshot = _scenario('folder-missing', folder)
    assert snapshot.source.path == folder and snapshot.source.exists is False

    _, snapshot = _scenario('forum', folder)
    assert [(p['status'], bool(p['posted_url']), p.get('last_error')) for p in snapshot.forum_posts] == [
        ('posted', True, None), ('stale', True, None), ('failed', False, 'HTTP 403')]
    assert {(d['forum_fk'], d['target_id']) for d in snapshot.destinations} == {
        (p['forum_fk'], p['target_id']) for p in snapshot.forum_posts}

    item, snapshot = _scenario('failed', folder)
    assert (item.status, item.uploaded_images, item.total_images, item.error_message, item.gallery_id) == (
        'upload_failed', 0, 111, 'Connection reset', '1o94m')
    assert {r.state for r in snapshot.host_rows} == {'not_sent'}

    _, snapshot = _scenario('unchecked', folder)
    assert snapshot.image_scan is None
    assert [r.state for r in snapshot.host_rows] == [
        'done_unchecked', 'done_unchecked', 'failed', 'uploading', 'done_unchecked']


def test_video_scenario_is_one_video_file_on_disk(folder):
    item, snapshot = _scenario('video', folder)

    assert item.media_type == 'video' and item.path == snapshot.path
    assert snapshot.path.endswith('.mp4') and os.path.isfile(snapshot.path)
    assert snapshot.source.is_video_file and snapshot.source.exists
    assert snapshot.source.listed_count == 1


def test_unknown_scenario_is_refused(folder):
    with pytest.raises(ValueError):
        _scenario('no-such-scenario', folder)


# ---------------------------------------------------------------- the harness's isolation

from src.gui.dialogs.gallery_properties_window import GEOMETRY_KEY  # noqa: E402  (the key the window saves)

SENTINEL = QByteArray(b"not a real geometry")  # restoreGeometry refuses it, as it would any junk


def _require_file_backed(settings, root) -> None:
    """Refuse to go on unless these settings live in an INI file under `root` (never the registry)."""
    from pathlib import Path

    from PyQt6.QtCore import QSettings
    in_root = Path(settings.fileName()).resolve().is_relative_to(Path(root).resolve())
    if settings.format() != QSettings.Format.IniFormat or not in_root:
        pytest.fail(f"refusing to write settings kept outside {root}: {settings.fileName()!r}", pytrace=False)


@pytest.fixture
def app_settings(qapp, tmp_path):
    """The app's own settings (BBDropUploader/BBDropGUI), backed by a temp file made here.

    Does not rely on tests/conftest.py: it redirects QSettings itself, and checks that it worked
    before anything is written. Returns a function that opens the app's settings.
    """
    from contextlib import ExitStack

    from tests.visual import render_gallery_window as harness
    # Import first what binds QSettings at import time: a module first imported while the
    # redirect is on would keep the redirected class after the test, which patches can't undo
    import src.gui.dialogs.gallery_properties_window  # noqa: F401
    import src.gui.icon_manager  # noqa: F401
    import src.gui.theme_manager  # noqa: F401

    root = tmp_path / "app-settings"
    with ExitStack() as stack:
        harness.isolate_settings(stack, str(root))

        def open_settings():
            from PyQt6.QtCore import QSettings  # looked up now, after the redirect
            settings = QSettings("BBDropUploader", "BBDropGUI")
            _require_file_backed(settings, root)
            return settings

        open_settings()  # fails the test here, before any value is written
        yield open_settings


def test_the_file_backed_guard_refuses_the_registry():
    from PyQt6.QtCore import QSettings

    class RegistrySettings:  # what QSettings looks like when it is the Windows registry
        def format(self):
            return QSettings.Format.NativeFormat

        def fileName(self):
            return r"HKEY_CURRENT_USER\Software\BBDropUploader\BBDropGUI"

    with pytest.raises(pytest.fail.Exception):
        _require_file_backed(RegistrySettings(), "C:/tmp/anywhere")


def test_the_file_backed_guard_refuses_an_ini_file_outside_the_root(tmp_path):
    from PyQt6.QtCore import QSettings

    elsewhere = QSettings(str(tmp_path / "elsewhere.ini"), QSettings.Format.IniFormat)
    with pytest.raises(pytest.fail.Exception):
        _require_file_backed(elsewhere, tmp_path / "root")


def _open_and_close_window(qapp, folder, isolate: bool, tmp_path):
    """Open and close a Properties window the way the harness does, with or without its isolation."""
    from contextlib import ExitStack
    from unittest.mock import patch

    from src.gui.dialogs import gallery_properties_window
    from tests.visual import render_gallery_window as harness

    snapshot = mockup_snapshot(folder, now=1_800_000_000)
    with ExitStack() as stack:
        if isolate:
            harness.isolate_settings(stack, str(tmp_path / "render-settings"))
        harness.theme_patches(stack, "light")
        stack.enter_context(patch.object(
            gallery_properties_window, "load_gallery_snapshot", lambda *a, **k: snapshot))
        window = harness.new_window(harness.make_mockup_main_window(mockup_item(folder)), folder)
        harness.wait_for_snapshot(qapp, window)
        window.close()
        harness.pump(qapp, 0.1)


@pytest.fixture
def empty_folder(tmp_path):
    folder = tmp_path / "Summer Trip 2026"
    folder.mkdir()
    return str(folder)


def test_harness_window_run_leaves_the_apps_settings_alone(qapp, tmp_path, empty_folder, app_settings):
    app_settings().setValue(GEOMETRY_KEY, SENTINEL)

    _open_and_close_window(qapp, empty_folder, isolate=True, tmp_path=tmp_path)

    assert bytes(app_settings().value(GEOMETRY_KEY)) == bytes(SENTINEL)
    # the window's own size went to the harness's file instead
    assert (tmp_path / "render-settings" / "BBDropUploader" / "BBDropGUI.ini").exists()


def test_the_window_does_write_the_apps_settings_without_the_harness_isolation(
        qapp, tmp_path, empty_folder, app_settings):
    """The control: without isolate_settings the same run overwrites the size, so the test above bites.

    It writes only to the stand-in the app_settings fixture made, never to the real settings."""
    app_settings().setValue(GEOMETRY_KEY, SENTINEL)

    _open_and_close_window(qapp, empty_folder, isolate=False, tmp_path=tmp_path)

    assert bytes(app_settings().value(GEOMETRY_KEY)) != bytes(SENTINEL)


def test_harness_shows_host_logos_whatever_the_users_setting(app_settings):
    from contextlib import ExitStack

    from src.gui import icon_manager
    from tests.visual import render_gallery_window as harness

    app_settings().setValue("ui/show_worker_logos", False)
    assert icon_manager.should_show_host_logos() is False
    with ExitStack() as stack:
        harness.theme_patches(stack, "dark")
        assert icon_manager.should_show_host_logos() is True
