"""images.uploaded_ts is written by both inserts and read back by get_uploaded_images."""
import sqlite3

import pytest

from src.storage.database import QueueStore

pytestmark = pytest.mark.unit

TS = 1763000000


@pytest.fixture
def store(tmp_path):
    s = QueueStore(db_path=str(tmp_path / "t.db"))
    yield s
    s._executor.shutdown(wait=True)


def _image(n, ts=None, w=10, h=20):
    data = {'image_url': f'https://h/i/{n}', 'thumb_url': f'https://h/t/{n}.jpg',
            'size_bytes': 5, 'width': w, 'height': h}
    if ts is not None:
        data['uploaded_ts'] = ts
    return (f'{n}.jpg', data)


def _gallery(path, files):
    return {
        'path': path, 'name': 'g', 'status': 'incomplete', 'gallery_id': 'G1',
        'uploaded_images': len(files), 'total_images': 3, 'tab_name': 'Main',
        'uploaded_files': [fname for fname, _ in files],
        'uploaded_images_data': list(files),
    }


def _stored_ts(store, path):
    conn = sqlite3.connect(store.db_path)
    try:
        return dict(conn.execute(
            "SELECT i.filename, i.uploaded_ts FROM images i JOIN galleries g ON i.gallery_fk = g.id "
            "WHERE g.path = ?", (path,)).fetchall())
    finally:
        conn.close()


def test_insert_writes_uploaded_ts(store):
    store.bulk_upsert([_gallery("/g/one", [_image('a', TS)])])

    assert _stored_ts(store, "/g/one") == {'a.jpg': TS}
    assert store.get_uploaded_images("/g/one")[0][1]['uploaded_ts'] == TS


def test_row_without_a_time_stays_none_not_zero(store):
    store.bulk_upsert([_gallery("/g/one", [_image('a')])])

    assert _stored_ts(store, "/g/one") == {'a.jpg': None}
    assert store.get_uploaded_images("/g/one")[0][1]['uploaded_ts'] is None


def test_resumed_upload_keeps_earlier_rows(store):
    store.bulk_upsert([_gallery("/g/one", [_image('a', TS)])])

    # The resumed run saves the earlier rows again (restored with no time) plus new ones
    earlier = store.get_uploaded_images("/g/one")
    store.bulk_upsert([_gallery("/g/one", earlier + [_image('b', TS + 60)])])

    assert _stored_ts(store, "/g/one") == {'a.jpg': TS, 'b.jpg': TS + 60}


def test_legacy_migration_insert_writes_uploaded_ts(store):
    class Legacy:
        def value(self, key, default=None):
            return [_gallery("/g/legacy", [_image('a', TS)])] if key == "queue_items" else default

    store.migrate_from_qsettings_if_needed(Legacy())

    assert _stored_ts(store, "/g/legacy") == {'a.jpg': TS}


def _rows(store, path):
    return {fname: (d['width'], d['height'], d['size_bytes'])
            for fname, d in store.get_uploaded_images(path)}


def test_fill_missing_image_sizes_only_writes_zeros(store):
    real = _image('real', TS, w=900, h=700)
    real[1]['size_bytes'] = 1234
    empty = _image('empty', TS, w=0, h=0)
    empty[1]['size_bytes'] = 0
    store.bulk_upsert([_gallery("/g/one", [real, empty])])

    changed = store.fill_missing_image_sizes("/g/one", {
        'real.jpg': (11, 12, 13),        # a real value is untouched
        'empty.jpg': (37, 23, 555),      # a 0 value is filled
        'ghost.jpg': (1, 2, 3),          # an unknown filename is ignored
    })

    assert changed == 1
    assert _rows(store, "/g/one") == {'real.jpg': (900, 700, 1234), 'empty.jpg': (37, 23, 555)}
    assert store.get_uploaded_images("/g/one")[0][1]['uploaded_ts'] == TS


def test_fill_missing_image_sizes_is_per_field_and_never_writes_a_measured_zero(store):
    half = _image('half', w=640, h=0)
    half[1]['size_bytes'] = 0
    store.bulk_upsert([_gallery("/g/one", [half])])

    assert store.fill_missing_image_sizes("/g/one", {'half.jpg': (999, 480, 0)}) == 1
    assert _rows(store, "/g/one") == {'half.jpg': (640, 480, 0)}   # width kept, height filled
    assert store.fill_missing_image_sizes("/g/one", {'half.jpg': (0, 0, 0)}) == 0


def test_fill_missing_image_sizes_stays_in_its_gallery_and_takes_a_row_id(store):
    one = _image('a', w=0, h=0)
    store.bulk_upsert([_gallery("/g/one", [one]), _gallery("/g/two", [one])])

    assert store.fill_missing_image_sizes("/g/missing", {'a.jpg': (5, 6, 7)}) == 0
    assert store.fill_missing_image_sizes("/g/one", {'a.jpg': (5, 6, 7)}) == 1
    assert _rows(store, "/g/two") == {'a.jpg': (0, 0, 5)}
    conn = sqlite3.connect(store.db_path)
    try:
        fk = conn.execute("SELECT id FROM galleries WHERE path = '/g/two'").fetchone()[0]
    finally:
        conn.close()
    assert store.fill_missing_image_sizes(fk, {'a.jpg': (8, 9, 10)}) == 1
    assert _rows(store, "/g/two") == {'a.jpg': (8, 9, 5)}
