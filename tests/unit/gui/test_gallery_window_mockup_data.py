"""The data the Properties window render harness shows for the approved mockup."""

import os

import pytest
from PIL import Image
from PyQt6.QtCore import QByteArray

from tests.visual.gallery_window_mockup_data import (
    MOCKUP_FOLDER_NAME, make_mockup_folder, mockup_item, mockup_snapshot,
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
    assert len(snapshot.local_files) == 87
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


# ---------------------------------------------------------------- the harness's isolation

GEOMETRY_KEY = "GalleryPropertiesWindow/geometry"
SENTINEL = QByteArray(b"not a real geometry")  # restoreGeometry refuses it, as it would any junk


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


def test_harness_window_run_leaves_the_apps_settings_alone(qapp, tmp_path, empty_folder):
    from PyQt6.QtCore import QSettings

    app_settings = QSettings("BBDropUploader", "BBDropGUI")  # the suite routes this to a temp file
    app_settings.setValue(GEOMETRY_KEY, SENTINEL)
    app_settings.setValue("ui/show_worker_logos", False)
    app_settings.sync()

    _open_and_close_window(qapp, empty_folder, isolate=True, tmp_path=tmp_path)

    after = QSettings("BBDropUploader", "BBDropGUI")
    assert bytes(after.value(GEOMETRY_KEY)) == bytes(SENTINEL)
    # the window's own size went to the harness's file instead
    assert (tmp_path / "render-settings" / "BBDropUploader" / "BBDropGUI.ini").exists()


def test_the_window_does_write_the_apps_settings_without_the_harness_isolation(qapp, tmp_path, empty_folder):
    """The control: without isolate_settings the same run overwrites the size, so the test above bites."""
    from PyQt6.QtCore import QSettings

    app_settings = QSettings("BBDropUploader", "BBDropGUI")
    app_settings.setValue(GEOMETRY_KEY, SENTINEL)
    app_settings.sync()

    _open_and_close_window(qapp, empty_folder, isolate=False, tmp_path=tmp_path)

    assert bytes(QSettings("BBDropUploader", "BBDropGUI").value(GEOMETRY_KEY)) != bytes(SENTINEL)


def test_harness_shows_host_logos_whatever_the_users_setting(qapp):
    from contextlib import ExitStack

    from PyQt6.QtCore import QSettings

    from src.gui.icon_manager import should_show_host_logos
    from tests.visual import render_gallery_window as harness

    QSettings("BBDropUploader", "BBDropGUI").setValue("ui/show_worker_logos", False)
    assert should_show_host_logos() is False
    with ExitStack() as stack:
        harness.theme_patches(stack, "dark")
        from src.gui.icon_manager import should_show_host_logos as patched
        assert patched() is True
