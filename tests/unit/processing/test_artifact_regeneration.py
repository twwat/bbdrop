"""BBCode regeneration keeps the upload facts in the record and fills what is missing from the DB."""
import copy
import json
import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

from src.processing.artifact_handler import ArtifactHandler
from src.storage.database import QueueStore

pytestmark = pytest.mark.unit

GALLERY_ID = "1nz9k"
NAME = "Test Gallery"


def _write_json(gallery_dir, stats, settings, started_at="2026-10-24 08:48:05"):
    uploaded = os.path.join(gallery_dir, ".uploaded")
    os.makedirs(uploaded, exist_ok=True)
    path = os.path.join(uploaded, f"{NAME}_{GALLERY_ID}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({
            "meta": {"gallery_name": NAME, "gallery_id": GALLERY_ID,
                     "gallery_url": "https://imx.to/g/1nz9k",
                     "started_at": started_at, "media_type": "image"},
            "settings": settings,
            "stats": stats,
            "images": [],
            "failures": [],
        }, f)
    return path


def _item(gallery_dir, **dims):
    return SimpleNamespace(
        path=gallery_dir, name=NAME, gallery_id=GALLERY_ID,
        gallery_url="https://imx.to/g/1nz9k", cover_result=None, db_id=None,
        custom1="", custom2="", custom3="", custom4="",
        ext1="", ext2="", ext3="", ext4="", **dims,
    )


def _no_db_rows():
    return SimpleNamespace(get_uploaded_images=lambda p: [])


def _regenerate(gallery_dir, item):
    qm = SimpleNamespace(get_item=lambda p: item, store=_no_db_rows())
    handler = ArtifactHandler(qm, {})
    with patch("src.utils.templates.save_gallery_artifacts") as save:
        handler.regenerate_gallery_bbcode(gallery_dir, "default")
    return save.call_args.kwargs["results"]


FULL_STATS = {
    "total_images": 67, "successful_count": 67, "failed_count": 0,
    "upload_time": 11.197, "total_size": 129632047, "uploaded_size": 129632047,
    "avg_width": 3600.0, "avg_height": 2400.0, "max_width": 3600.0,
    "max_height": 2700.0, "min_width": 2400.0, "min_height": 1600.0,
    "transfer_speed_mb_s": 11.04,
}
SETTINGS = {"thumbnail_size": 3, "thumbnail_format": 2, "template_name": "Nubiles",
            "parallel_batch_size": 4, "video_details_template": ""}


def test_regeneration_keeps_upload_stats(tmp_path):
    gallery = str(tmp_path)
    _write_json(gallery, FULL_STATS, SETTINGS)

    results = _regenerate(gallery, _item(gallery))

    assert results["upload_time"] == 11.197
    assert results["uploaded_size"] == 129632047
    assert results["transfer_speed"] == pytest.approx(11.04 * 1024 * 1024)
    assert results["total_images"] == 67
    assert results["started_at"] == "2026-10-24 08:48:05"
    assert results["thumbnail_size"] == 3
    assert results["thumbnail_format"] == 2
    assert results["parallel_batch_size"] == 4
    assert results["max_height"] == 2700.0


def test_regeneration_fills_zero_dimensions_from_gallery_record(tmp_path):
    gallery = str(tmp_path)
    zero_dims = {**FULL_STATS, "avg_width": 0.0, "avg_height": 0.0, "max_width": 0.0,
                 "max_height": 0.0, "min_width": 0.0, "min_height": 0.0}
    _write_json(gallery, zero_dims, SETTINGS)
    item = _item(gallery, avg_width=3600.0, avg_height=2400.0, max_width=3600.0,
                 max_height=2700.0, min_width=2400.0, min_height=1600.0)

    results = _regenerate(gallery, item)

    assert (results["avg_width"], results["avg_height"]) == (3600.0, 2400.0)
    assert (results["max_width"], results["max_height"]) == (3600.0, 2700.0)
    assert (results["min_width"], results["min_height"]) == (2400.0, 1600.0)


def _regenerate_host(gallery_dir, item):
    qm = SimpleNamespace(get_item=lambda p: item, store=_no_db_rows())
    with patch("src.utils.templates.save_gallery_artifacts") as save:
        ArtifactHandler(qm, {}).regenerate_gallery_bbcode(gallery_dir, "default")
    return save.call_args.kwargs["image_host_id"]


def test_regeneration_passes_the_items_image_host(tmp_path):
    gallery = str(tmp_path)
    _write_json(gallery, FULL_STATS, SETTINGS)
    item = _item(gallery)
    item.image_host_id = "turbo"

    assert _regenerate_host(gallery, item) == "turbo"


def test_regeneration_keeps_the_host_already_in_the_record(tmp_path):
    gallery = str(tmp_path)
    path = _write_json(gallery, FULL_STATS, SETTINGS)
    with open(path, encoding="utf-8") as f:
        record = json.load(f)
    record["meta"]["image_host"] = "pixhost"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f)

    # An item with no host of its own: the record's stays
    assert _regenerate_host(gallery, _item(gallery)) == "pixhost"


# --------------------------------------------- regeneration keeps the record true

DB_TS = 1764000000          # when the DB says a.jpg was uploaded
REAL_TS = 1763000000        # a time the record already holds
BOTH_COPIES = {'store_in_uploaded': True, 'store_in_central': True}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A real DB, a gallery folder and a central record dir, all under tmp."""
    base = tmp_path / "appdata"
    base.mkdir()
    monkeypatch.setenv("BBDROP_BASE_PATH", str(base))
    from src.utils.paths import get_central_storage_path
    store = QueueStore()
    folder = tmp_path / "gallery"
    folder.mkdir()
    store.bulk_upsert([{
        'path': str(folder), 'name': NAME, 'status': 'completed', 'gallery_id': GALLERY_ID,
        'uploaded_images': 2, 'total_images': 2, 'tab_name': 'Main',
        'uploaded_files': ['a.jpg', 'b.jpg'],
        'uploaded_images_data': [
            ('a.jpg', {'image_url': 'https://imx.to/i/a', 'thumb_url': 'https://t/a.jpg',
                       'width': 4032, 'height': 3024, 'size_bytes': 5000000,
                       'uploaded_ts': DB_TS}),
            # The record's B.JPG already holds real values: the DB's never replace them
            ('b.jpg', {'image_url': 'https://imx.to/i/b', 'thumb_url': 'https://t/b.jpg',
                       'width': 999, 'height': 999, 'size_bytes': 1, 'uploaded_ts': DB_TS}),
        ],
    }])
    yield SimpleNamespace(store=store, folder=str(folder), central=get_central_storage_path())
    store._executor.shutdown(wait=True)


def _full_record():
    return {
        "meta": {"gallery_name": NAME, "gallery_title": NAME, "gallery_id": GALLERY_ID,
                 "gallery_url": "https://imx.to/g/1nz9k", "status": "completed",
                 "started_at": "2026-10-24 08:48:05", "finished_at": "2026-10-24 08:49:00",
                 "uploader_version": "0.9.1", "media_type": "image", "image_host": "imx"},
        "settings": {"thumbnail_size": 3, "thumbnail_format": 2, "template_name": "Old",
                     "parallel_batch_size": 4, "video_details_template": ""},
        "video_metadata": {},
        "stats": {**FULL_STATS, "total_images": 3, "successful_count": 2, "failed_count": 1},
        "images": [
            {"original_filename": "a.jpg", "image_url": "https://imx.to/i/a",
             "thumb_url": "https://t/a.jpg", "width": 0, "height": 0, "size_bytes": 0},
            {"original_filename": "B.JPG", "image_url": "https://imx.to/i/b",
             "thumb_url": "https://t/b.jpg", "width": 800, "height": 600,
             "size_bytes": 1234, "uploaded_ts": REAL_TS},
        ],
        "cover_result": [],
        "file_hosts": [],
        "failures": [{"filename": "c.jpg", "failed_at": "2026-10-24 08:49:00",
                      "reason": "HTTP 500"}],
        "bbcode_full": "old bbcode",
    }


def _record_path(directory):
    return os.path.join(directory, f"{NAME}_{GALLERY_ID}.json")


def _put(directory, record):
    os.makedirs(directory, exist_ok=True)
    path = _record_path(directory)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f)
    return path


def _get(directory):
    with open(_record_path(directory), encoding="utf-8") as f:
        return json.load(f)


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _uploaded(env):
    return os.path.join(env.folder, ".uploaded")


def _real_item(env, **extra):
    item = _item(env.folder, **extra)
    item.status = "completed"
    item.template_name = "default"
    item.image_host_id = "imx"
    return item


def _regenerate_real(env, item, defaults=BOTH_COPIES):
    qm = SimpleNamespace(get_item=lambda p: item, store=env.store)
    with patch("src.utils.templates.load_user_defaults", return_value=dict(defaults)):
        ArtifactHandler(qm, {}).regenerate_gallery_bbcode(env.folder, "default")


def _images(record):
    return {i["original_filename"]: i for i in record["images"]}


def test_regeneration_fills_sizes_from_db(env):
    _put(_uploaded(env), _full_record())
    _put(env.central, _full_record())

    _regenerate_real(env, _real_item(env))

    for directory in (_uploaded(env), env.central):
        images = _images(_get(directory))
        a = images["a.jpg"]
        assert (a["width"], a["height"], a["size_bytes"]) == (4032, 3024, 5000000)
        assert a["uploaded_ts"] == DB_TS
        # A real record value is untouched; B.JPG matched b.jpg case-insensitively
        b = images["B.JPG"]
        assert (b["width"], b["height"], b["size_bytes"]) == (800, 600, 1234)
        assert b["uploaded_ts"] == REAL_TS


def test_regeneration_fills_sizes_only_in_the_enabled_copy(env):
    _put(_uploaded(env), _full_record())
    central_path = _put(env.central, _full_record())
    central_before = _read_bytes(central_path)

    _regenerate_real(env, _real_item(env),
                     defaults={'store_in_uploaded': True, 'store_in_central': False})

    assert _images(_get(_uploaded(env)))["a.jpg"]["width"] == 4032
    assert _read_bytes(central_path) == central_before


def test_regeneration_only_writes_its_fields(env):
    before = _full_record()
    # Nothing in it is missing, so nothing may be filled
    before["images"][0].update(width=10, height=20, size_bytes=30, uploaded_ts=REAL_TS)
    _put(_uploaded(env), before)
    _put(env.central, before)

    _regenerate_real(env, _real_item(env))

    for directory in (_uploaded(env), env.central):
        after = _get(directory)
        regenerated_at = after["meta"].pop("regenerated_at")
        datetime.strptime(regenerated_at, "%Y-%m-%d %H:%M:%S")
        assert after["settings"]["template_name"] == "default"
        assert after["bbcode_full"] != "old bbcode"
        expected = copy.deepcopy(before)
        expected["settings"]["template_name"] = "default"
        expected["bbcode_full"] = after["bbcode_full"]
        assert after == expected
        assert after["meta"]["finished_at"] == "2026-10-24 08:49:00"
        assert after["meta"]["started_at"] == "2026-10-24 08:48:05"
        assert after["meta"]["uploader_version"] == "0.9.1"
        assert after["stats"] == before["stats"]
        assert after["failures"] == before["failures"]


def test_owned_fills_only_when_missing(env):
    empty = _full_record()
    empty["stats"].update(avg_width=0, avg_height=0, max_width=9999, max_height=0,
                          min_width=0, min_height=0)
    empty["meta"].update(gallery_url="", image_host="", gallery_id="OLDSYNTH")
    _put(_uploaded(env), empty)
    kept = _full_record()
    kept["meta"].update(gallery_url="https://keep.example/g", image_host="pixhost")
    _put(env.central, kept)
    item = _real_item(env, avg_width=3600.0, avg_height=2400.0, max_width=3600.0,
                      max_height=2700.0, min_width=2400.0, min_height=1600.0)
    item.image_host_id = "turbo"

    _regenerate_real(env, item)

    filled = _get(_uploaded(env))
    assert filled["stats"]["avg_width"] == 3600.0
    assert filled["stats"]["avg_height"] == 2400.0
    assert filled["stats"]["max_width"] == 9999           # non-zero: untouched
    assert filled["stats"]["max_height"] == 2700.0
    assert (filled["stats"]["min_width"], filled["stats"]["min_height"]) == (2400.0, 1600.0)
    assert filled["meta"]["gallery_url"] == "https://imx.to/g/1nz9k"
    assert filled["meta"]["image_host"] == "turbo"
    assert filled["meta"]["gallery_id"] == GALLERY_ID    # the stale id is replaced

    untouched = _get(env.central)
    assert untouched["meta"]["gallery_url"] == "https://keep.example/g"
    assert untouched["meta"]["image_host"] == "pixhost"
    assert untouched["stats"] == kept["stats"]


def test_each_copy_starts_from_its_own_file(env):
    mine = _full_record()
    mine["failures"] = [{"filename": "x.jpg", "failed_at": "t1", "reason": "uploaded copy"}]
    theirs = _full_record()
    theirs["failures"] = [{"filename": "y.jpg", "failed_at": "t2", "reason": "central copy"}]
    _put(_uploaded(env), mine)
    _put(env.central, theirs)

    _regenerate_real(env, _real_item(env))

    assert _get(_uploaded(env))["failures"] == mine["failures"]
    assert _get(env.central)["failures"] == theirs["failures"]
    for directory in (_uploaded(env), env.central):
        assert _images(_get(directory))["a.jpg"]["width"] == 4032


def _bad_sections(**override):
    return json.dumps({**_full_record(), **override})


@pytest.mark.parametrize("damage", [
    None,                                               # missing
    "{not json",                                        # corrupt
    "[1, 2]",                                           # not an object
    _bad_sections(meta=None),
    _bad_sections(settings=None),
    _bad_sections(stats=[]),
    _bad_sections(images=None),
    _bad_sections(images=["a.jpg"]),
], ids=["missing", "corrupt", "not-an-object", "meta-null", "settings-null",
        "stats-list", "images-null", "image-not-object"])
def test_a_missing_or_corrupt_copy_starts_from_the_loaded_record(env, damage):
    mine = _full_record()
    mine["failures"] = [{"filename": "x.jpg", "failed_at": "t1", "reason": "uploaded copy"}]
    _put(_uploaded(env), mine)
    if damage is not None:
        with open(_record_path(env.central), "w", encoding="utf-8") as f:
            f.write(damage)

    _regenerate_real(env, _real_item(env))

    central = _get(env.central)
    assert central["failures"] == mine["failures"]
    assert central["meta"]["finished_at"] == "2026-10-24 08:49:00"
    assert _images(central)["a.jpg"]["width"] == 4032


def test_regenerate_entry_point_skips_incomplete(env):
    """The backfill's callable only ever touches completed galleries."""
    up = _put(_uploaded(env), _full_record())
    ce = _put(env.central, _full_record())
    snapshot = {p: _read_bytes(p) for p in (up, ce)}
    item = _real_item(env)
    item.status = "incomplete"
    qm = SimpleNamespace(get_item=lambda p: item, store=env.store)

    with patch("src.utils.paths.load_user_defaults",
               return_value={'auto_regenerate_bbcode': True, **BOTH_COPIES}), \
            patch("src.utils.templates.load_user_defaults", return_value=dict(BOTH_COPIES)):
        ArtifactHandler(qm, {}).regenerate_bbcode_for_gallery(env.folder, False)

    for path, data in snapshot.items():
        assert _read_bytes(path) == data
    assert not env.store.get_gallery_bbcode(env.folder)


# ------------------------------------------------------------ one save per upload

def test_one_save_per_upload_completion_worker_does_not_save():
    from src.processing.artifact_handler import CompletionWorker
    worker = CompletionWorker()
    try:
        with patch("src.utils.templates.save_gallery_artifacts") as save, \
                patch("src.storage.gallery_management.check_gallery_renamed",
                      return_value=False), \
                patch("src.storage.gallery_management.get_unnamed_galleries",
                      return_value={}), \
                patch("src.storage.gallery_management.save_unnamed_gallery") as track:
            worker.process_completion("/g", {"gallery_id": "G1", "gallery_name": "Gal"})
            queued = worker.completion_queue.get(timeout=1.0)
            worker._process_completion_background(*queued)
    finally:
        worker.stop()
        worker.wait(2000)

    save.assert_not_called()
    track.assert_called_once_with("G1", "Gal")     # its remaining job stays


def _upload_worker():
    from src.processing.upload_workers import UploadWorker
    with patch("src.processing.upload_workers.RenameWorker"):
        worker = UploadWorker(Mock())
    worker.rename_worker = MagicMock()
    worker.uploader = MagicMock()
    return worker


def test_one_save_per_upload_records_the_hosts_settings(env):
    """The upload save is the only one, and it holds the engine's settings."""
    item = _real_item(env)
    item.cover_result = None
    worker = _upload_worker()
    worker._join_started_hook = lambda: None
    results = {
        'gallery_id': GALLERY_ID, 'gallery_name': NAME, 'gallery_url': 'https://imx.to/g/1nz9k',
        'images': [{'original_filename': 'a.jpg', 'image_url': 'https://imx.to/i/a',
                    'thumb_url': 'https://t/a.jpg', 'width': 4032, 'height': 3024,
                    'size_bytes': 5000000, 'uploaded_ts': DB_TS}],
        'successful_count': 1, 'failed_count': 0, 'total_images': 1,
        'thumbnail_size': 6, 'thumbnail_format': 4, 'parallel_batch_size': 7,
        'started_at': '2026-11-25 10:00:00',
    }
    with patch("src.utils.templates.load_user_defaults", return_value=dict(BOTH_COPIES)):
        written = worker._save_artifacts_for_result(item, results)

    for where in ('uploaded', 'central'):
        with open(written[where]['json'], encoding='utf-8') as f:
            record = json.load(f)
        assert (record['settings']['thumbnail_size'], record['settings']['thumbnail_format'],
                record['settings']['parallel_batch_size']) == (6, 4, 7)
        assert record['meta']['started_at'] == '2026-11-25 10:00:00'


def test_one_save_per_upload_video_results_have_started_at(tmp_path):
    from PIL import Image
    sheet = tmp_path / 'sheet.png'
    Image.new('RGB', (64, 36)).save(sheet, 'PNG')
    worker = _upload_worker()
    worker.progress_updated = MagicMock()
    worker.uploader.upload_image.return_value = {
        'status': 'success',
        'data': {'image_url': 'https://imx.to/i/s', 'thumb_url': 'https://t/s.jpg',
                 'gallery_id': 'G9', 'bbcode': '[img]x[/img]'},
    }
    start = datetime(2026, 11, 25, 9, 30, 15).timestamp()
    item = SimpleNamespace(
        path=str(tmp_path / 'v.mkv'), name='Video', uploaded_bytes=0, start_time=start,
        video_metadata={'width': 1920, 'height': 1080}, screenshot_sheet_path=str(sheet))

    with patch('src.processing.upload_workers.get_image_host_setting', return_value=3), \
            patch.object(worker, '_get_video_settings', return_value={}):
        results = worker._upload_video_gallery(item, 'imx')

    assert results['started_at'] == '2026-11-25 09:30:15'


# ------------------------------------------------------------- queue_regeneration

def test_queue_regeneration_runs_the_auto_regen_on_its_executor():
    handler = ArtifactHandler(SimpleNamespace(get_item=lambda p: None), {})
    handler._regen_executor.shutdown(wait=True)
    handler._regen_executor = Mock()

    handler.queue_regeneration("/g")

    handler._regen_executor.submit.assert_called_once_with(
        handler._auto_regen_background, 0, "/g")


def test_queue_regeneration_logs_failures():
    handler = ArtifactHandler(SimpleNamespace(get_item=lambda p: None), {})
    with patch.object(handler, "should_auto_regenerate_bbcode", return_value=True), \
            patch.object(handler, "regenerate_bbcode_for_gallery",
                         side_effect=OSError("locked")), \
            patch("src.processing.artifact_handler.log") as log:
        handler.queue_regeneration("/g")
        handler._regen_executor.shutdown(wait=True)

    messages = [c.args[0] for c in log.call_args_list]
    assert any("Auto-regen failed" in m and "locked" in m and "/g" in m for m in messages)


def test_queue_regeneration_after_shutdown_is_quiet():
    handler = ArtifactHandler(SimpleNamespace(get_item=lambda p: None), {})
    handler.shutdown()

    handler.queue_regeneration("/g")        # no RuntimeError
