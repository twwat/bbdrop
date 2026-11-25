"""Each uploaded image's record dict carries upload time, size in pixels and file size.

The dict is the one handed to on_image_uploaded (which the DB save reads), put in
results['images'] (which the record file is written from) and enriched at the end.
"""
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from src.core.engine import UploadEngine

pytestmark = pytest.mark.unit


def _jpeg(path, size):
    Image.new('RGB', size, (200, 30, 30)).save(path, 'JPEG')


def _uploader():
    up = MagicMock()
    up.config = MagicMock()
    up.config.max_file_size_mb = None
    up.supports_gallery_rename.return_value = False
    up.sanitize_gallery_name.side_effect = lambda n: n
    up.get_gallery_url.return_value = "https://imx.to/g/gal1"
    up.get_thumbnail_url.side_effect = lambda img_id, ext: f"https://t.imx.to/t/{img_id}{ext}"
    up.fetch_batch_results.return_value = {}
    counter = iter(range(1, 1000))

    def upload(path, **kwargs):
        n = next(counter)
        # The host's gallery_id is only on the first response
        data = {'image_url': f'https://imx.to/i/img{n}', 'thumb_url': f'https://t.imx.to/t/img{n}.jpg'}
        if kwargs.get('create_gallery'):
            data['gallery_id'] = 'gal1'
        return {'status': 'success', 'data': data}

    up.upload_image.side_effect = upload
    return up


def _run(folder, up=None, dims=None, callback=None, **kwargs):
    up = up or _uploader()
    engine = UploadEngine(up, rename_worker=MagicMock())
    params = dict(
        folder_path=str(folder),
        gallery_name="Test Gallery",
        thumbnail_size=3,
        thumbnail_format=2,
        max_retries=0,
        parallel_batch_size=2,
        template_name="default",
        precalculated_dimensions=SimpleNamespace(file_dimensions=dims if dims is not None else {}),
        on_image_uploaded=callback,
    )
    params.update(kwargs)
    return engine.run(**params)


def _collect():
    seen = {}

    def cb(fname, data, size_bytes):
        # Snapshot at call time: later enrichment must not be what the test sees
        seen[fname] = (dict(data), size_bytes)

    return seen, cb


def test_success_stamps_uploaded_ts(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (40, 30))
    _jpeg(tmp_path / 'b.jpg', (40, 30))
    seen, cb = _collect()

    before = int(time.time())
    result = _run(tmp_path, callback=cb, existing_gallery_id='gal1')
    after = int(time.time()) + 1

    assert set(seen) == {'a.jpg', 'b.jpg'}
    for fname, (data, _size) in seen.items():
        assert isinstance(data['uploaded_ts'], int)
        assert before <= data['uploaded_ts'] <= after
    for entry in result['images']:
        assert before <= entry['uploaded_ts'] <= after


def test_retry_success_is_stamped_too(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (40, 30))
    up = _uploader()
    ok = up.upload_image.side_effect
    calls = {'n': 0}

    def flaky(path, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            return {'status': 'error', 'error': 'boom'}
        return ok(path, **kwargs)

    up.upload_image.side_effect = flaky
    seen, cb = _collect()

    before = int(time.time())
    _run(tmp_path, up=up, callback=cb, existing_gallery_id='gal1', max_retries=1)

    assert seen['a.jpg'][0]['uploaded_ts'] >= before
    assert seen['a.jpg'][0]['width'] == 40


def test_dims_read_from_header_when_map_missing(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (37, 23))
    seen, cb = _collect()

    result = _run(tmp_path, dims={}, callback=cb, existing_gallery_id='gal1')

    assert (seen['a.jpg'][0]['width'], seen['a.jpg'][0]['height']) == (37, 23)
    assert seen['a.jpg'][0]['size_bytes'] == (tmp_path / 'a.jpg').stat().st_size
    assert (result['images'][0]['width'], result['images'][0]['height']) == (37, 23)


def test_dimension_map_wins_over_the_header(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (37, 23))
    seen, cb = _collect()

    _run(tmp_path, dims={'a.jpg': (500, 400)}, callback=cb, existing_gallery_id='gal1')

    assert (seen['a.jpg'][0]['width'], seen['a.jpg'][0]['height']) == (500, 400)


def test_unreadable_image_gets_zero_size_not_a_crash(tmp_path):
    (tmp_path / 'a.jpg').write_bytes(b'\xff\xd8\xff\xe0' + b'\x00' * 100)
    seen, cb = _collect()

    result = _run(tmp_path, callback=cb, existing_gallery_id='gal1')

    assert (seen['a.jpg'][0]['width'], seen['a.jpg'][0]['height']) == (0, 0)
    assert result['successful_count'] == 1


def test_first_image_dims_before_callback(tmp_path):
    """A one-image folder only ever takes the first-image (gallery create) path."""
    _jpeg(tmp_path / 'only.jpg', (37, 23))
    seen, cb = _collect()

    before = int(time.time())
    result = _run(tmp_path, dims={}, callback=cb)

    data, size_bytes = seen['only.jpg']
    assert (data['width'], data['height']) == (37, 23)
    assert data['uploaded_ts'] >= before
    assert size_bytes > 0
    assert result['images'][0]['uploaded_ts'] == data['uploaded_ts']
    assert result['gallery_id'] == 'gal1'


def test_first_image_and_the_rest_all_complete(tmp_path):
    _jpeg(tmp_path / 'a.jpg', (11, 12))
    _jpeg(tmp_path / 'b.jpg', (21, 22))
    _jpeg(tmp_path / 'c.jpg', (31, 32))
    seen, cb = _collect()

    result = _run(tmp_path, callback=cb)

    sizes = {fname: (d['width'], d['height']) for fname, (d, _) in seen.items()}
    assert sizes == {'a.jpg': (11, 12), 'b.jpg': (21, 22), 'c.jpg': (31, 32)}
    assert all(d['uploaded_ts'] for d, _ in seen.values())
    assert [(i['width'], i['height']) for i in result['images']] == [(11, 12), (21, 22), (31, 32)]


def test_enrichment_replaces_a_zero_width_from_the_header(tmp_path):
    """A host response (or an earlier step) that left 0 doesn't survive enrichment."""
    _jpeg(tmp_path / 'a.jpg', (37, 23))
    up = _uploader()
    up.upload_image.side_effect = lambda path, **k: {
        'status': 'success',
        'data': {'image_url': 'https://imx.to/i/x', 'thumb_url': 't', 'width': 0, 'height': 0},
    }

    result = _run(tmp_path, up=up, existing_gallery_id='gal1')

    assert (result['images'][0]['width'], result['images'][0]['height']) == (37, 23)


def test_record_file_is_complete_without_the_folder(tmp_path, monkeypatch):
    """The record file describes the upload on its own: folder deleted, nothing missing."""
    import json
    import shutil

    from src.utils.templates import save_gallery_artifacts

    central_base = tmp_path / "appdata"
    central_base.mkdir()
    monkeypatch.setenv("BBDROP_BASE_PATH", str(central_base))

    folder = tmp_path / "Trip"
    folder.mkdir()
    sizes = {'a.jpg': (37, 23), 'b.jpg': (64, 48), 'c.jpg': (50, 80)}
    for name, size in sizes.items():
        _jpeg(folder / name, size)

    before = int(time.time())
    results = _run(folder, dims={}, parallel_batch_size=1)
    after = int(time.time()) + 1
    written = save_gallery_artifacts(
        str(folder), results, store_in_uploaded=True, store_in_central=True, image_host_id='imx')
    central_json = written['central']['json']
    assert central_json.startswith(str(central_base))

    shutil.rmtree(folder)
    with open(central_json, encoding='utf-8') as f:
        record = json.load(f)

    assert record['meta']['image_host'] == 'imx'
    assert [i['original_filename'] for i in record['images']] == ['a.jpg', 'b.jpg', 'c.jpg']
    for entry in record['images']:
        assert (entry['width'], entry['height']) == sizes[entry['original_filename']]
        assert entry['size_bytes'] > 0
        assert isinstance(entry['uploaded_ts'], int) and before <= entry['uploaded_ts'] <= after
        assert entry['image_url'].startswith('https://imx.to/i/')
        assert entry['thumb_url'].startswith('https://t.imx.to/t/')
        assert 'gallery_id' not in entry
    assert record['meta']['gallery_id'] == 'gal1'
