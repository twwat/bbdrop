"""Tests for the per-gallery scan reads used by the gallery Properties window."""

import json
import os
import time

import pytest

from src.storage.database import QueueStore, _connect


@pytest.fixture
def store_with_gallery(tmp_path):
    """A real QueueStore on a tmp DB with one completed gallery. Returns (store, path, fk)."""
    store = QueueStore(db_path=str(tmp_path / 'test.db'))
    path = os.path.normpath(str(tmp_path / 'gal'))  # not created on disk
    conn = _connect(store.db_path)
    conn.execute(
        "INSERT INTO galleries (path, name, status, added_ts) VALUES (?, ?, ?, ?)",
        (path, 'gal', 'completed', int(time.time())),
    )
    fk = conn.execute("SELECT id FROM galleries WHERE path = ?", (path,)).fetchone()[0]
    conn.close()
    return store, path, fk


@pytest.fixture
def store_with_gallery_and_rapidgator_upload(store_with_gallery):
    """Same, plus one completed Rapidgator upload that has a link."""
    store, path, fk = store_with_gallery
    upload_id = store.add_file_host_upload(path, 'rapidgator', status='completed')
    conn = _connect(store.db_path)
    conn.execute(
        "UPDATE file_host_uploads SET download_url = ?, file_id = ? WHERE id = ?",
        ('https://rapidgator.net/file/abc', 'abc', upload_id),
    )
    conn.commit()
    conn.close()
    return store, path, fk


@pytest.mark.unit
def test_offline_urls_parsed(store_with_gallery):
    store, path, fk = store_with_gallery
    store.bulk_upsert_scan_results([(fk, 'image', 'imx', 'partial', 85, 87, 1000,
                                     json.dumps({'offline_urls': ['https://imx.to/i/a', 'https://imx.to/i/b']}))])
    [r] = store.get_scan_results_for_gallery(fk)
    assert r['offline_urls'] == ['https://imx.to/i/a', 'https://imx.to/i/b']
    assert (r['online_count'], r['total_count'], r['checked_ts']) == (85, 87, 1000)
    assert (r['host_type'], r['host_id'], r['status']) == ('image', 'imx', 'partial')


@pytest.mark.unit
def test_no_detail_gives_none(store_with_gallery):
    store, path, fk = store_with_gallery
    store.bulk_upsert_scan_results([(fk, 'image', 'imx', 'online', 87, 87, 1000, None)])
    assert store.get_scan_results_for_gallery(fk)[0]['offline_urls'] is None


@pytest.mark.unit
def test_detail_without_offline_urls_key_gives_none(store_with_gallery):
    store, path, fk = store_with_gallery
    store.bulk_upsert_scan_results([(fk, 'file', 'rapidgator', 'online', 1, 1, 1000,
                                     json.dumps({'something': 'else'}))])
    assert store.get_scan_results_for_gallery(fk)[0]['offline_urls'] is None


@pytest.mark.unit
def test_scan_results_only_for_that_gallery(store_with_gallery):
    store, path, fk = store_with_gallery
    store.bulk_upsert_scan_results([(fk, 'image', 'imx', 'online', 1, 1, 1000, None)])
    assert store.get_scan_results_for_gallery(fk + 999) == []


@pytest.mark.unit
def test_gallery_path_follows_relocation(store_with_gallery):
    store, path, fk = store_with_gallery
    new = os.path.join(os.path.dirname(path), 'moved')
    store.update_gallery_path(path, new)
    assert store.get_gallery_path(fk) == os.path.normpath(new)


@pytest.mark.unit
def test_gallery_path_unknown_id_is_none(store_with_gallery):
    store, path, fk = store_with_gallery
    assert store.get_gallery_path(fk + 999) is None


@pytest.mark.unit
def test_scan_inputs_match_dashboard_shape(store_with_gallery_and_rapidgator_upload):
    store, path, fk = store_with_gallery_and_rapidgator_upload
    one = store.get_scan_inputs_for_gallery(fk, 'rapidgator')
    everything = store.get_galleries_for_scan(0, 'rapidgator', 'age')
    assert one['file_uploads'] == [u for u in everything['file_uploads'] if u['gallery_fk'] == fk]
    assert one['file_uploads']  # the fixture's upload is completed with a link
    assert one['image_galleries'] == []


@pytest.mark.unit
def test_scan_inputs_image_host_matches_dashboard_shape(store_with_gallery):
    store, path, fk = store_with_gallery
    conn = _connect(store.db_path)
    conn.execute("UPDATE galleries SET image_host_id = 'imx' WHERE id = ?", (fk,))
    conn.execute("INSERT INTO images (gallery_fk, filename, url, thumb_url) VALUES (?, 'a.jpg', 'u1', 't1')", (fk,))
    conn.commit()
    conn.close()
    one = store.get_scan_inputs_for_gallery(fk, 'imx')
    everything = store.get_galleries_for_scan(0, 'imx', 'age')
    assert one['image_galleries'] == [g for g in everything['image_galleries'] if g['db_id'] == fk]
    assert one['image_galleries'][0]['image_urls'] == ['u1']
    assert one['file_uploads'] == []


@pytest.mark.unit
def test_scan_inputs_exclude_non_completed_upload(store_with_gallery):
    store, path, fk = store_with_gallery
    store.add_file_host_upload(path, 'rapidgator', status='failed')
    assert store.get_scan_inputs_for_gallery(fk, 'rapidgator')['file_uploads'] == []
