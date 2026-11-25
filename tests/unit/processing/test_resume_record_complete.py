"""A resumed upload ends with a complete record: earlier images keep their time and
get their size in pixels from the file; new images have both. Video sheets too."""
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
from PIL import Image

from src.core.engine import UploadEngine
from src.storage.queue_manager import GalleryQueueItem

pytestmark = pytest.mark.unit

EARLIER_TS = 1763000000


def _jpeg(path, size):
    Image.new('RGB', size, (10, 120, 10)).save(path, 'JPEG')


def _worker():
    from src.processing.upload_workers import UploadWorker
    with patch('src.processing.upload_workers.RenameWorker'):
        worker = UploadWorker(Mock())
    worker.rename_worker = MagicMock()
    worker.global_byte_counter = MagicMock()
    worker.current_gallery_counter = MagicMock()
    worker.progress_updated = MagicMock()
    worker._bw_last_bytes = 0
    worker._bw_last_time = 0
    worker.uploader = MagicMock()
    worker.uploader.get_thumbnail_url.return_value = 'https://t/x.jpg'
    return worker


def _restored_row(name, ts=None):
    """What get_uploaded_images gives back for a row saved before this fix."""
    return (name, {'image_url': f'https://h/i/{name}', 'thumb_url': f'https://h/t/{name}',
                   'size_bytes': 0, 'width': 0, 'height': 0, 'uploaded_ts': ts})


def test_resume_fills_zero_dims_from_header(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (37, 23))
    _jpeg(tmp_path / 'b.jpg', (41, 29))
    worker = _worker()
    item = GalleryQueueItem(path=str(tmp_path), name='g', gallery_id='G1')
    item.uploaded_images_data = [_restored_row('a.jpg'), _restored_row('b.jpg')]
    worker.current_item = item

    merged = worker._merge_resume_results(item, {'images': []}, str(tmp_path))

    by_name = {i['original_filename']: i for i in merged['images']}
    assert (by_name['a.jpg']['width'], by_name['a.jpg']['height']) == (37, 23)
    assert (by_name['b.jpg']['width'], by_name['b.jpg']['height']) == (41, 29)
    assert by_name['a.jpg']['size_bytes'] == (tmp_path / 'a.jpg').stat().st_size
    # A time that was never recorded is not invented
    assert by_name['a.jpg']['uploaded_ts'] is None
    assert by_name['b.jpg']['uploaded_ts'] is None


def test_resume_keeps_recorded_times_and_real_sizes(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (37, 23))
    worker = _worker()
    item = GalleryQueueItem(path=str(tmp_path), name='g', gallery_id='G1')
    row = _restored_row('a.jpg', EARLIER_TS)
    row[1].update(width=900, height=700, size_bytes=1234)
    item.uploaded_images_data = [row]
    worker.current_item = item

    merged = worker._merge_resume_results(item, {'images': []}, str(tmp_path))

    only = merged['images'][0]
    assert (only['width'], only['height'], only['size_bytes'], only['uploaded_ts']) == (900, 700, 1234, EARLIER_TS)


def test_resume_with_the_folder_gone_leaves_the_row_as_recorded(tmp_path):
    worker = _worker()
    gone = tmp_path / 'moved'
    item = GalleryQueueItem(path=str(gone), name='g', gallery_id='G1')
    item.uploaded_images_data = [_restored_row('a.jpg', EARLIER_TS)]
    worker.current_item = item

    merged = worker._merge_resume_results(item, {'images': []}, str(gone))

    # Nothing to measure and no crash: the results come back unchanged
    assert merged == {'images': []}


def test_full_resume_run_gives_a_complete_record(tmp_path):
    """Earlier images (restored, no size) + new images from the engine -> one complete list."""
    _jpeg(tmp_path / 'a.jpg', (11, 12))
    _jpeg(tmp_path / 'b.jpg', (21, 22))
    _jpeg(tmp_path / 'c.jpg', (31, 32))
    worker = _worker()
    item = GalleryQueueItem(path=str(tmp_path), name='g', gallery_id='G1')
    item.uploaded_images_data = [_restored_row('a.jpg', EARLIER_TS)]
    item.uploaded_files = {'a.jpg'}
    worker.current_item = item

    up = MagicMock()
    up.config = MagicMock(max_file_size_mb=None)
    up.supports_gallery_rename.return_value = False
    up.sanitize_gallery_name.side_effect = lambda n: n
    up.get_gallery_url.return_value = 'https://imx.to/g/G1'
    up.get_thumbnail_url.return_value = 'https://t/x.jpg'
    up.fetch_batch_results.return_value = {}
    counter = iter(range(1, 100))
    up.upload_image.side_effect = lambda path, **k: {
        'status': 'success',
        'data': {'image_url': f'https://imx.to/i/{next(counter)}', 'thumb_url': 'https://t/t.jpg'}}
    worker.uploader = up
    worker.rename_worker = MagicMock()

    before = int(time.time())
    with patch('src.processing.upload_workers.UploadEngine',
               lambda *a, **k: UploadEngine(up, rename_worker=MagicMock())):
        results = worker._run_upload_engine(item, thumbnail_size=3, thumbnail_format=2,
                                            max_retries=0, parallel_batch_size=2)
    after = int(time.time()) + 1

    images = {i['original_filename']: i for i in results['images']}
    assert set(images) == {'a.jpg', 'b.jpg', 'c.jpg'}
    assert images['a.jpg']['uploaded_ts'] == EARLIER_TS
    assert (images['a.jpg']['width'], images['a.jpg']['height']) == (11, 12)
    for name, size in (('b.jpg', (21, 22)), ('c.jpg', (31, 32))):
        assert (images[name]['width'], images[name]['height']) == size
        assert before <= images[name]['uploaded_ts'] <= after
        assert images[name]['size_bytes'] > 0


def test_video_sheet_entry_is_complete(tmp_path):
    sheet = tmp_path / 'sheet.png'
    Image.new('RGB', (640, 360)).save(sheet, 'PNG')
    worker = _worker()
    worker.uploader.upload_image.return_value = {
        'status': 'success',
        'data': {'image_url': 'https://imx.to/i/s', 'thumb_url': 'https://t/s.jpg',
                 'gallery_id': 'G9', 'bbcode': '[img]x[/img]'},
    }
    item = SimpleNamespace(
        path=str(tmp_path / 'v.mkv'), name='Video', uploaded_bytes=0, start_time=None,
        video_metadata={'width': 1920, 'height': 1080}, screenshot_sheet_path=str(sheet))

    before = int(time.time())
    with patch('src.processing.upload_workers.get_image_host_setting', return_value=3), \
         patch.object(worker, '_get_video_settings', return_value={}):
        results = worker._upload_video_gallery(item, 'imx')

    entry = results['images'][0]
    assert (entry['width'], entry['height']) == (640, 360)
    assert entry['size_bytes'] == sheet.stat().st_size
    assert before <= entry['uploaded_ts'] <= int(time.time()) + 1
    assert entry['original_filename'] == 'sheet.png'


def test_resume_fills_zero_dims_in_db_and_record(tmp_path, monkeypatch):
    """The sizes measured at resume reach the DB row and the record file alike."""
    import json
    from src.storage.database import QueueStore
    from src.utils.templates import save_gallery_artifacts

    base = tmp_path / "appdata"
    base.mkdir()
    monkeypatch.setenv("BBDROP_BASE_PATH", str(base))

    folder = tmp_path / "Trip"
    folder.mkdir()
    for name, size in (('a.jpg', (11, 12)), ('b.jpg', (21, 22)), ('c.jpg', (31, 32))):
        _jpeg(folder / name, size)

    store = QueueStore(db_path=str(tmp_path / "t.db"))
    try:
        # Saved before this fix: the first two images have 0 sizes and no time
        old = [_restored_row('a.jpg'), _restored_row('b.jpg')]
        store.bulk_upsert([{
            'path': str(folder), 'name': 'Trip', 'status': 'incomplete', 'gallery_id': 'G1',
            'uploaded_images': 2, 'total_images': 3, 'tab_name': 'Main',
            'uploaded_files': [f for f, _ in old], 'uploaded_images_data': old,
        }])

        worker = _worker()
        worker.queue_manager = Mock()
        worker.queue_manager.store = store
        item = GalleryQueueItem(path=str(folder), name='Trip', gallery_id='G1')
        worker.current_item = item

        up = MagicMock()
        up.config = MagicMock(max_file_size_mb=None)
        up.supports_gallery_rename.return_value = False
        up.sanitize_gallery_name.side_effect = lambda n: n
        up.get_gallery_url.return_value = 'https://imx.to/g/G1'
        up.get_thumbnail_url.return_value = 'https://t/x.jpg'
        up.fetch_batch_results.return_value = {}
        up.upload_image.side_effect = lambda path, **k: {
            'status': 'success', 'data': {'image_url': 'https://imx.to/i/c', 'thumb_url': 'https://t/c.jpg'}}
        worker.uploader = up

        with patch('src.processing.upload_workers.UploadEngine',
                   lambda *a, **k: UploadEngine(up, rename_worker=MagicMock())):
            results = worker._run_upload_engine(item, thumbnail_size=3, thumbnail_format=2,
                                                max_retries=0, parallel_batch_size=2)
        written = save_gallery_artifacts(str(folder), results, store_in_uploaded=False,
                                         store_in_central=True, image_host_id='imx')

        a_size = (folder / 'a.jpg').stat().st_size
        b_size = (folder / 'b.jpg').stat().st_size

        # The DB rows
        db = {f: d for f, d in store.get_uploaded_images(str(folder))}
        assert (db['a.jpg']['width'], db['a.jpg']['height'], db['a.jpg']['size_bytes']) == (11, 12, a_size)
        assert (db['b.jpg']['width'], db['b.jpg']['height'], db['b.jpg']['size_bytes']) == (21, 22, b_size)
        assert db['a.jpg']['uploaded_ts'] is None and db['b.jpg']['uploaded_ts'] is None

        # The record file
        with open(written['central']['json'], encoding='utf-8') as f:
            record = {i['original_filename']: i for i in json.load(f)['images']}
        assert str(base) in written['central']['json']
        for name, size, nbytes in (('a.jpg', (11, 12), a_size), ('b.jpg', (21, 22), b_size)):
            assert (record[name]['width'], record[name]['height'], record[name]['size_bytes']) == (*size, nbytes)
            assert record[name]['uploaded_ts'] is None
        # The in-memory item agrees with both
        mem = dict(item.uploaded_images_data)
        assert (mem['a.jpg']['width'], mem['a.jpg']['height']) == (11, 12)
    finally:
        store._executor.shutdown(wait=True)
