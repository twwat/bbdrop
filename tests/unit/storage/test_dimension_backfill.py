"""One-time backfill of sizes in pixels, measured from the files that still exist.

The backfill writes the DB only, then hands each gallery it changed to a
``regenerate`` callable; regeneration rewrites the record files. Every test uses
tmp DBs and tmp gallery folders.
"""

import json
import os
import queue
import sqlite3
import threading
from unittest.mock import Mock, patch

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


def _write_record(directory, name, gallery_id, images):
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{name}_{gallery_id}.json")
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'meta': {'gallery_id': gallery_id, 'gallery_name': name},
                   'images': images}, f, ensure_ascii=False, indent=2)
    return path


def _read_bytes(path):
    with open(path, 'rb') as f:
        return f.read()


def _never_stop():
    return False


def test_fills_zero_rows_from_file_headers(store, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "a.jpg", (30, 20))
    _jpg(folder / "b.jpg", (10, 10))          # the DB already says 5 x 6
    gpath = str(folder)
    _add_gallery(store, gpath, [("a.jpg", _image()), ("b.jpg", _image(5, 6)),
                                ("c.jpg", _image())])        # c.jpg is not on disk

    fixed = backfill_missing_dimensions(store, None, _never_stop)

    assert fixed == 1
    assert _db_sizes(store, gpath) == {"a.jpg": (30, 20), "b.jpg": (5, 6), "c.jpg": (0, 0)}


def test_skips_galleries_whose_folder_is_missing(store, tmp_path):
    gpath = str(tmp_path / "gone")
    _add_gallery(store, gpath, [("a.jpg", _image()), ("b.jpg", _image())])
    regenerate = Mock()

    with patch("os.path.getsize") as getsize, \
            patch.object(dimension_backfill, "read_image_size") as measure, \
            patch("PIL.Image.open") as pil_open:
        fixed = backfill_missing_dimensions(store, regenerate, _never_stop)

    assert fixed == 0
    getsize.assert_not_called()
    measure.assert_not_called()
    pil_open.assert_not_called()
    regenerate.assert_not_called()
    assert _db_sizes(store, gpath) == {"a.jpg": (0, 0), "b.jpg": (0, 0)}


def test_backfill_writes_db_then_hands_over(store, tmp_path):
    paths = []
    records = []
    for n in ("one", "two"):
        folder = tmp_path / n
        folder.mkdir()
        _jpg(folder / "IMG_1.JPG", (64, 48))
        _add_gallery(store, str(folder), [("IMG_1.JPG", _image())],
                     gallery_id=f"G{n}", name=n)
        paths.append(str(folder))
        records.append(_write_record(str(folder / ".uploaded"), n, f"G{n}",
                                     [{'original_filename': 'img_1.jpg', 'width': 0,
                                       'height': 0}]))
    # Nothing to measure: not handed over
    unchanged = tmp_path / "unchanged"
    unchanged.mkdir()
    (unchanged / "bad.jpg").write_bytes(b"not an image")
    _add_gallery(store, str(unchanged), [("bad.jpg", _image())], gallery_id="GU", name="u")
    before = {p: _read_bytes(p) for p in records}

    seen = {}

    def regenerate(path):
        seen[path] = _db_sizes(store, path)       # what the DB holds when handed over

    fixed = backfill_missing_dimensions(store, Mock(side_effect=regenerate), _never_stop)

    assert fixed == 2
    assert seen == {p: {"IMG_1.JPG": (64, 48)} for p in paths}
    for p in paths:
        assert _db_sizes(store, p) == {"IMG_1.JPG": (64, 48)}
    for p, data in before.items():
        assert _read_bytes(p) == data              # the backfill wrote no record
    assert _marker(store) == "1"


def test_backfill_skips_nothing_on_regen_failure(store, tmp_path):
    paths = []
    for n in ("one", "two", "three"):
        folder = tmp_path / n
        folder.mkdir()
        _jpg(folder / "a.jpg", (30, 20))
        _add_gallery(store, str(folder), [("a.jpg", _image())], gallery_id=f"G{n}", name=n)
        paths.append(str(folder))
    def fail_for_the_second(path):
        if path == paths[1]:
            raise OSError("locked")

    regenerate = Mock(side_effect=fail_for_the_second)

    with patch.object(dimension_backfill, "log") as log:
        fixed = backfill_missing_dimensions(store, regenerate, _never_stop)

    assert fixed == 3
    assert [c.args[0] for c in regenerate.call_args_list] == paths
    for p in paths:
        assert _db_sizes(store, p) == {"a.jpg": (30, 20)}
    assert _marker(store) == "1"
    assert any("locked" in c.args[0] for c in log.call_args_list)


def test_stops_when_asked_and_sets_no_marker(store, tmp_path):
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

    fixed = backfill_missing_dimensions(store, None, stop_after_first_gallery)

    assert fixed == 1
    sizes = [_db_sizes(store, p)["a.jpg"] for p in paths]
    assert sorted(sizes) == [(0, 0), (30, 20)]
    assert _marker(store) is None


def test_marker_makes_second_run_noop(store, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    _jpg(folder / "a.jpg", (30, 20))
    (folder / "bad.jpg").write_bytes(b"not an image")        # stays 0, run is still done
    gpath = str(folder)
    _add_gallery(store, gpath, [("a.jpg", _image()), ("bad.jpg", _image())])

    assert backfill_missing_dimensions(store, None, _never_stop) == 1
    assert _marker(store) == "1"
    assert _db_sizes(store, gpath)["bad.jpg"] == (0, 0)

    _jpg(folder / "bad.jpg", (9, 9))                        # would be measured by a rerun
    regenerate = Mock()
    with patch.object(dimension_backfill, "read_image_size") as measure:
        assert backfill_missing_dimensions(store, regenerate, _never_stop) == 0
    measure.assert_not_called()
    regenerate.assert_not_called()
    assert _db_sizes(store, gpath)["bad.jpg"] == (0, 0)


def test_runs_in_batches_of_500(store, tmp_path):
    folder = tmp_path / "gal"
    folder.mkdir()
    names = [f"i{n:04d}.jpg" for n in range(1100)]
    _add_gallery(store, str(folder), [(n, _image()) for n in names])

    batches = []
    real_fill = store.fill_missing_image_sizes

    def spy(gallery, sizes, *a, **kw):
        batches.append(len(sizes))
        return real_fill(gallery, sizes, *a, **kw)

    regenerate = Mock()
    with patch.object(store, "fill_missing_image_sizes", side_effect=spy), \
            patch.object(dimension_backfill, "read_image_size", return_value=(4, 3)):
        fixed = backfill_missing_dimensions(store, regenerate, _never_stop)

    assert batches == [500, 500, 100]
    assert fixed == 1100
    regenerate.assert_called_once_with(str(folder))          # once per gallery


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


def test_start_background_jobs_runs_the_backfill_once(queue_manager):
    done = threading.Event()
    calls = []

    def fake(store_arg, regenerate, should_stop):
        calls.append((store_arg, regenerate, should_stop))
        done.set()
        return 0

    def regenerate(path):
        pass

    with patch('src.storage.queue_manager.backfill_missing_dimensions', side_effect=fake):
        queue_manager.start_background_jobs(regenerate)
        queue_manager.start_background_jobs(regenerate)     # a second call does nothing
        assert done.wait(5)
        queue_manager._background_thread.join(timeout=5)

    assert len(calls) == 1
    assert calls[0][0] is queue_manager.store
    assert calls[0][1] is regenerate
    assert calls[0][2]() is False
    queue_manager._backfill_stop.set()
    assert calls[0][2]() is True
