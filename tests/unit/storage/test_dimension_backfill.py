"""One-time backfill of sizes in pixels, measured from the files that still exist.

Every test uses tmp DBs, tmp gallery folders and tmp record directories.
"""

import json
import os
import queue
import sqlite3
import threading
from unittest.mock import patch

import pytest
from PIL import Image

from src.storage import dimension_backfill
from src.storage.database import QueueStore
from src.storage.dimension_backfill import MARKER_KEY, backfill_missing_dimensions

pytestmark = pytest.mark.unit


@pytest.fixture
def store(tmp_path):
    s = QueueStore(db_path=str(tmp_path / "t.db"))
    yield s
    s._executor.shutdown(wait=True)


@pytest.fixture
def central(tmp_path):
    d = tmp_path / "central"
    d.mkdir()
    return str(d)


def _jpg(path, size):
    Image.new("RGB", size, (10, 20, 30)).save(path, "JPEG")


def _image(w=0, h=0, size=100):
    return {'image_url': 'https://h/i/x', 'thumb_url': 'https://h/t/x.jpg',
            'size_bytes': size, 'width': w, 'height': h}


def _add_gallery(store, path, images, gallery_id="GID1", name="Gal"):
    store.bulk_upsert([{
        'path': path, 'name': name, 'status': 'completed', 'gallery_id': gallery_id,
        'uploaded_images': len(images), 'total_images': len(images), 'tab_name': 'Main',
        'uploaded_files': [f for f, _ in images],
        'uploaded_images_data': list(images),
    }])


def _db_sizes(store, path):
    return {f: (d['width'], d['height']) for f, d in store.get_uploaded_images(path)}


def _marker(store):
    conn = sqlite3.connect(store.db_path)
    try:
        row = conn.execute("SELECT value_text FROM settings WHERE key = ?",
                           (MARKER_KEY,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _write_record(directory, name, gallery_id, images, **extra):
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{name}_{gallery_id}.json")
    payload = {'meta': {'gallery_id': gallery_id, 'gallery_name': name},
               'images': images, **extra}
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return path, payload


def _never_stop():
    return False


def test_fills_zero_rows_from_file_headers(store, central, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "a.jpg", (30, 20))
    _jpg(folder / "b.jpg", (10, 10))          # the DB already says 5 x 6
    gpath = str(folder)
    _add_gallery(store, gpath, [("a.jpg", _image()), ("b.jpg", _image(5, 6)),
                                ("c.jpg", _image())])        # c.jpg is not on disk

    fixed, _ = backfill_missing_dimensions(store, [central], _never_stop)

    assert fixed == 1
    assert _db_sizes(store, gpath) == {"a.jpg": (30, 20), "b.jpg": (5, 6), "c.jpg": (0, 0)}


def test_skips_galleries_whose_folder_is_missing(store, central, tmp_path):
    gpath = str(tmp_path / "gone")
    _add_gallery(store, gpath, [("a.jpg", _image()), ("b.jpg", _image())])

    with patch("os.path.getsize") as getsize, \
            patch.object(dimension_backfill, "read_image_size") as measure, \
            patch("PIL.Image.open") as pil_open:
        fixed, records = backfill_missing_dimensions(store, [central], _never_stop)

    assert (fixed, records) == (0, 0)
    getsize.assert_not_called()
    measure.assert_not_called()
    pil_open.assert_not_called()
    assert _db_sizes(store, gpath) == {"a.jpg": (0, 0), "b.jpg": (0, 0)}


def test_updates_both_record_copies_case_insensitively(store, central, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "IMG_1.JPG", (64, 48))
    gpath = str(folder)
    _add_gallery(store, gpath, [("IMG_1.JPG", _image())])
    entry = {'original_filename': 'img_1.jpg', 'width': 0, 'height': 0, 'size_bytes': 100}
    up_path, _ = _write_record(str(folder / ".uploaded"), "Gal", "GID1", [dict(entry)])
    ce_path, _ = _write_record(central, "Gal", "GID1", [dict(entry)])

    fixed, records = backfill_missing_dimensions(store, [central], _never_stop)

    assert (fixed, records) == (1, 2)
    for p in (up_path, ce_path):
        with open(p, encoding='utf-8') as f:
            img = json.load(f)['images'][0]
        assert (img['width'], img['height']) == (64, 48)
    assert _db_sizes(store, gpath) == {"IMG_1.JPG": (64, 48)}


def test_record_write_is_atomic_and_minimal(store, central, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "a.jpg", (30, 20))
    _jpg(folder / "b.jpg", (11, 12))
    gpath = str(folder)
    _add_gallery(store, gpath, [("a.jpg", _image()), ("b.jpg", _image(7, 8))])
    images = [
        {'original_filename': 'a.jpg', 'width': 0, 'height': 0, 'image_url': 'ué'},
        {'original_filename': 'b.jpg', 'width': 7, 'height': 8, 'image_url': 'v'},
        {'original_filename': 'z.jpg', 'width': 0, 'height': 0},      # not in the DB
    ]
    up_dir = str(folder / ".uploaded")
    path, original = _write_record(up_dir, "Gal", "GID1", images,
                                   stats={'total_images': 3}, bbcode_full="café [img]")

    _, records = backfill_missing_dimensions(store, [central], _never_stop)

    assert records == 1
    with open(path, encoding='utf-8') as f:
        after = json.load(f)
    expected = json.loads(json.dumps(original))
    expected['images'][0]['width'] = 30
    expected['images'][0]['height'] = 20
    assert after == expected
    assert os.listdir(up_dir) == [os.path.basename(path)]       # no temp file left


def test_skips_record_changed_meanwhile(store, central, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "a.jpg", (30, 20))
    gpath = str(folder)
    _add_gallery(store, gpath, [("a.jpg", _image())])
    up_dir = str(folder / ".uploaded")
    path, _ = _write_record(up_dir, "Gal", "GID1",
                            [{'original_filename': 'a.jpg', 'width': 0, 'height': 0}])
    real_load = json.load

    def load_then_regenerate(fp, *a, **kw):
        data = real_load(fp, *a, **kw)
        # a template regeneration rewrites the file after we read it
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        return data

    with patch.object(dimension_backfill.json, "load", side_effect=load_then_regenerate):
        fixed, records = backfill_missing_dimensions(store, [central], _never_stop)

    assert records == 0
    with open(path, encoding='utf-8') as f:
        assert json.load(f)['images'][0]['width'] == 0
    assert os.listdir(up_dir) == [os.path.basename(path)]
    assert fixed == 0                      # its DB rows wait, so DB and record agree
    assert _db_sizes(store, gpath) == {"a.jpg": (0, 0)}
    assert _marker(store) is None


def test_failed_record_write_leaves_db_and_marker_for_retry(store, central, tmp_path):
    paths = {}
    for gid in ("GLOCK", "GFREE"):
        folder = tmp_path / gid
        folder.mkdir()
        _jpg(folder / "a.jpg", (30, 20))
        paths[gid] = str(folder)
        _add_gallery(store, str(folder), [("a.jpg", _image())], gallery_id=gid, name="n")
        entry = {'original_filename': 'a.jpg', 'width': 0, 'height': 0}
        _write_record(str(folder / ".uploaded"), "n", gid, [dict(entry)])
        _write_record(central, "n", gid, [dict(entry)])

    real_replace = os.replace

    def locked(src, dst):
        if "GLOCK" in os.path.basename(dst):
            raise PermissionError("locked")
        return real_replace(src, dst)

    with patch.object(dimension_backfill.os, "replace", side_effect=locked):
        fixed, records = backfill_missing_dimensions(store, [central], _never_stop)

    assert (fixed, records) == (1, 2)                   # only the free gallery
    assert _db_sizes(store, paths["GLOCK"]) == {"a.jpg": (0, 0)}
    assert _db_sizes(store, paths["GFREE"]) == {"a.jpg": (30, 20)}
    assert _marker(store) is None
    for d in (central, os.path.join(paths["GLOCK"], ".uploaded")):
        assert not [f for f in os.listdir(d) if f.endswith(".tmp")]

    fixed, records = backfill_missing_dimensions(store, [central], _never_stop)

    assert (fixed, records) == (1, 2)                   # both copies of the locked one
    assert _db_sizes(store, paths["GLOCK"]) == {"a.jpg": (30, 20)}
    for d in (central, os.path.join(paths["GLOCK"], ".uploaded")):
        with open(os.path.join(d, "n_GLOCK.json"), encoding='utf-8') as f:
            assert json.load(f)['images'][0]['width'] == 30
    assert _marker(store) == "1"


def test_stops_when_asked_and_sets_no_marker(store, central, tmp_path):
    paths = []
    for n in ("one", "two"):
        folder = tmp_path / n
        folder.mkdir()
        _jpg(folder / "a.jpg", (30, 20))
        paths.append(str(folder))
        _add_gallery(store, str(folder), [("a.jpg", _image())],
                     gallery_id=f"G{n}", name=n)

    calls = {"n": 0}

    def stop_after_first_gallery():
        calls["n"] += 1
        return calls["n"] > 1

    fixed, _ = backfill_missing_dimensions(store, [central], stop_after_first_gallery)

    assert fixed == 1
    sizes = [_db_sizes(store, p)["a.jpg"] for p in paths]
    assert sorted(sizes) == [(0, 0), (30, 20)]
    assert _marker(store) is None


def test_marker_makes_second_run_noop(store, central, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "a.jpg", (30, 20))
    (folder / "bad.jpg").write_bytes(b"not an image")        # stays 0, run is still done
    gpath = str(folder)
    _add_gallery(store, gpath, [("a.jpg", _image()), ("bad.jpg", _image())])

    assert backfill_missing_dimensions(store, [central], _never_stop) == (1, 0)
    assert _marker(store) == "1"
    assert _db_sizes(store, gpath)["bad.jpg"] == (0, 0)

    _jpg(folder / "bad.jpg", (9, 9))                        # would be measured by a rerun
    with patch.object(dimension_backfill, "read_image_size") as measure:
        assert backfill_missing_dimensions(store, [central], _never_stop) == (0, 0)
    measure.assert_not_called()
    assert _db_sizes(store, gpath)["bad.jpg"] == (0, 0)


def test_runs_in_batches_of_500(store, central, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    names = [f"i{n:04d}.jpg" for n in range(1100)]
    _add_gallery(store, str(folder), [(n, _image()) for n in names])

    batches = []
    real_fill = store.fill_missing_image_sizes

    def spy(gallery, sizes, *a, **kw):
        batches.append(len(sizes))
        return real_fill(gallery, sizes, *a, **kw)

    with patch.object(store, "fill_missing_image_sizes", side_effect=spy), \
            patch.object(dimension_backfill, "read_image_size", return_value=(4, 3)):
        fixed, _ = backfill_missing_dimensions(store, [central], _never_stop)

    assert batches == [500, 500, 100]
    assert fixed == 1100


# ---------------------------------------------------------------- QueueManager

@pytest.fixture
def queue_manager(store):
    from src.storage.queue_manager import QueueManager
    with patch('src.storage.queue_manager.QueueStore', return_value=store):
        with patch('src.storage.queue_manager.QSettings'):
            manager = QueueManager()
            yield manager
            manager._scan_worker_running = False
            try:
                manager._scan_queue.put(None, timeout=0.1)
            except (queue.Full, AttributeError):
                pass
            if manager._scan_worker and manager._scan_worker.is_alive():
                manager._scan_worker.join(timeout=3.0)
            thread = getattr(manager, "_background_thread", None)
            if thread is not None and thread.is_alive():
                manager._backfill_stop.set()
                thread.join(timeout=3.0)


def test_constructor_starts_no_backfill(store):
    from src.storage.queue_manager import QueueManager
    before = {t.name for t in threading.enumerate()}
    with patch('src.storage.queue_manager.backfill_missing_dimensions') as job, \
            patch('src.storage.queue_manager.QueueStore', return_value=store), \
            patch('src.storage.queue_manager.QSettings'):
        manager = QueueManager()
        try:
            started = {t.name for t in threading.enumerate()} - before
        finally:
            manager._scan_worker_running = False
            manager._scan_queue.put(None)
            manager._scan_worker.join(timeout=3.0)

    job.assert_not_called()
    assert not any("backfill" in name.lower() for name in started)
    assert getattr(manager, "_background_thread", None) is None


def test_start_background_jobs_runs_the_backfill_once(queue_manager, tmp_path):
    done = threading.Event()
    calls = []

    def fake(store_arg, record_dirs, should_stop):
        calls.append((store_arg, record_dirs, should_stop))
        done.set()
        return (0, 0)

    with patch('src.storage.queue_manager.backfill_missing_dimensions', side_effect=fake), \
            patch('src.utils.paths.get_central_storage_path', return_value=str(tmp_path)):
        queue_manager.start_background_jobs()
        queue_manager.start_background_jobs()           # a second call does nothing
        assert done.wait(5)
        queue_manager._background_thread.join(timeout=5)

    assert len(calls) == 1
    assert calls[0][0] is queue_manager.store
    assert calls[0][1] == [str(tmp_path)]
    assert calls[0][2]() is False
    queue_manager._backfill_stop.set()
    assert calls[0][2]() is True
