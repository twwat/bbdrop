"""The record file names the image host, and its images carry no per-image gallery_id."""
import json
from unittest.mock import patch

import pytest

from src.utils.templates import save_gallery_artifacts

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _base_under_tmp(tmp_path, monkeypatch):
    """The central record dir, and the DB the helper touches, live under tmp."""
    base = tmp_path / "appdata"
    base.mkdir()
    monkeypatch.setenv("BBDROP_BASE_PATH", str(base))
    return base


def _results():
    return {
        'gallery_id': 'GAL1',
        'gallery_name': 'My Gallery',
        'gallery_url': 'https://imx.to/g/GAL1',
        'total_images': 2,
        'successful_count': 2,
        'images': [
            {'original_filename': 'a.jpg', 'image_url': 'https://imx.to/i/a', 'thumb_url': 'https://t/a.jpg',
             'gallery_id': 'GAL1', 'width': 10, 'height': 20, 'size_bytes': 5, 'uploaded_ts': 1763000000},
            {'original_filename': 'b.jpg', 'image_url': 'https://imx.to/i/b', 'thumb_url': 'https://t/b.jpg',
             'gallery_id': None, 'width': 10, 'height': 20, 'size_bytes': 5, 'uploaded_ts': 1763000001},
        ],
        'avg_width': 10, 'avg_height': 20, 'max_width': 10, 'max_height': 20,
        'min_width': 10, 'min_height': 20,
    }


def _read(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def test_artifact_meta_names_image_host_and_images_have_no_gallery_id(tmp_path):
    folder = tmp_path / "My Gallery"
    folder.mkdir()
    results = _results()

    written = save_gallery_artifacts(
        str(folder), results, store_in_uploaded=True, store_in_central=True, image_host_id='imx')

    for where in ('uploaded', 'central'):
        record = _read(written[where]['json'])
        assert record['meta']['image_host'] == 'imx'
        assert record['meta']['gallery_id'] == 'GAL1'
        assert len(record['images']) == 2
        assert all('gallery_id' not in image for image in record['images'])
        assert record['images'][0]['uploaded_ts'] == 1763000000
    assert str(tmp_path / "appdata") in written['central']['json']


def test_caller_results_are_not_stripped(tmp_path):
    folder = tmp_path / "My Gallery"
    folder.mkdir()
    results = _results()

    save_gallery_artifacts(str(folder), results, store_in_uploaded=True, store_in_central=False,
                           image_host_id='imx')

    assert results['images'][0]['gallery_id'] == 'GAL1'


def test_no_host_id_writes_an_empty_image_host(tmp_path):
    folder = tmp_path / "My Gallery"
    folder.mkdir()

    written = save_gallery_artifacts(str(folder), _results(), store_in_uploaded=True, store_in_central=False)

    assert _read(written['uploaded']['json'])['meta']['image_host'] == ''


def _store_with_gallery(folder):
    from src.storage.database import QueueStore
    store = QueueStore()
    store.bulk_upsert([{'path': str(folder), 'name': 'My Gallery', 'status': 'completed',
                        'gallery_id': 'GAL1', 'total_images': 2, 'tab_name': 'Main'}])
    return store


def test_file_hosts_record_when_each_finished(tmp_path):
    from datetime import datetime
    folder = tmp_path / "My Gallery"
    folder.mkdir()
    store = _store_with_gallery(folder)
    try:
        finished = {'rapidgator': 1764000123, 'gofile': 1764100456}
        for host, ts in finished.items():
            upload_id = store.add_file_host_upload(str(folder), host, status='completed')
            store.update_file_host_upload(upload_id, download_url=f'https://{host}/f',
                                          finished_ts=ts)

        written = save_gallery_artifacts(str(folder), _results(), store_in_uploaded=True,
                                         store_in_central=False, image_host_id='imx')
    finally:
        store._executor.shutdown(wait=True)

    hosts = {h['host']: h for h in _read(written['uploaded']['json'])['file_hosts']}
    assert set(hosts) == set(finished)
    for host, ts in finished.items():
        assert hosts[host]['uploaded_at'] == datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')


def test_bbcode_mirrored_before_files(tmp_path):
    import builtins
    folder = tmp_path / "My Gallery"
    folder.mkdir()
    store = _store_with_gallery(folder)
    real_open = builtins.open

    def no_writes(file, mode='r', *args, **kwargs):
        if 'w' in mode:
            raise PermissionError(13, 'locked by a reader', str(file))
        return real_open(file, mode, *args, **kwargs)

    try:
        with patch('builtins.open', side_effect=no_writes), pytest.raises(PermissionError):
            save_gallery_artifacts(str(folder), _results(), store_in_uploaded=True,
                                   store_in_central=True, image_host_id='imx')
        mirrored = store.get_gallery_bbcode(str(folder))
    finally:
        store._executor.shutdown(wait=True)

    assert 'https://imx.to/i/a' in mirrored
