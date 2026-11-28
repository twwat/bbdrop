"""Tests for the gallery Properties window snapshot data layer."""

import os
from unittest.mock import patch

import pytest

from src.gui.gallery_details.snapshot import (
    AttentionItem, GallerySnapshot, HostRow, SourceListing,
    attention_items, build_host_rows, good_host_count, image_online_states,
    latest_image_upload_ts, list_source, load_gallery_snapshot, sent_host_count,
)
from tests.visual.gallery_window_mockup_data import (
    make_mockup_folder, mockup_item, mockup_snapshot,
)

IMGS = [('a.jpg', {'image_url': 'u1', 'thumb_url': 't1'}), ('b.jpg', {'image_url': 'u2', 'thumb_url': 't2'})]


@pytest.mark.unit
def test_image_never_checked_is_not_checked():
    assert image_online_states(IMGS[:1], None, 100) == {'a.jpg': 'not_checked'}


@pytest.mark.unit
def test_all_online_without_detail_is_online():
    scan = {'status': 'online', 'online_count': 2, 'total_count': 2, 'offline_urls': None, 'checked_ts': 500}
    assert image_online_states(IMGS, scan, 100) == {'a.jpg': 'online', 'b.jpg': 'online'}


@pytest.mark.unit
def test_all_offline_without_detail_is_offline():
    scan = {'status': 'offline', 'online_count': 0, 'total_count': 2, 'offline_urls': None, 'checked_ts': 500}
    assert image_online_states(IMGS, scan, 100) == {'a.jpg': 'offline', 'b.jpg': 'offline'}


@pytest.mark.unit
def test_partial_without_detail_is_not_checked_not_online():
    scan = {'status': 'partial', 'online_count': 1, 'total_count': 2, 'offline_urls': None, 'checked_ts': 500}
    assert image_online_states(IMGS, scan, 100) == {'a.jpg': 'not_checked', 'b.jpg': 'not_checked'}


@pytest.mark.unit
def test_offline_url_marks_image_offline():
    scan = {'status': 'partial', 'online_count': 1, 'total_count': 2, 'offline_urls': ['u2'], 'checked_ts': 500}
    assert image_online_states(IMGS, scan, 100) == {'a.jpg': 'online', 'b.jpg': 'offline'}


@pytest.mark.unit
def test_offline_thumb_url_marks_image_offline():  # Turbo/Pixhost are checked by thumbnail
    scan = {'status': 'partial', 'online_count': 1, 'total_count': 2, 'offline_urls': ['t1'], 'checked_ts': 500}
    assert image_online_states(IMGS, scan, 100) == {'a.jpg': 'offline', 'b.jpg': 'online'}


TEN = [(f'{i}.jpg', {'image_url': f'u{i}', 'thumb_url': f't{i}'}) for i in range(10)]


@pytest.mark.unit
def test_early_exit_lists_only_some_offline_all_are_offline():
    """Turbo/Pixhost early exit: the first 5 were offline, the other 5 counted offline unlisted."""
    scan = {'status': 'offline', 'online_count': 0, 'total_count': 10,
            'offline_urls': [f't{i}' for i in range(5)], 'checked_ts': 500}
    assert image_online_states(TEN, scan, 100) == {name: 'offline' for name, _ in TEN}


@pytest.mark.unit
def test_errored_images_are_not_called_online():
    """7 online, 1 listed offline, 2 errors: only the listed one is known offline; the rest unknown."""
    scan = {'status': 'partial', 'online_count': 7, 'total_count': 10,
            'offline_urls': ['t3'], 'checked_ts': 500}
    states = image_online_states(TEN, scan, 100)
    assert states['3.jpg'] == 'offline'
    assert [n for n, s in states.items() if s == 'not_checked'] == [n for n, _ in TEN if n != '3.jpg']


@pytest.mark.unit
def test_image_scan_older_than_finish_is_not_checked():
    scan = {'status': 'online', 'online_count': 2, 'total_count': 2, 'offline_urls': None, 'checked_ts': 50}
    assert image_online_states(IMGS, scan, 100) == {'a.jpg': 'not_checked', 'b.jpg': 'not_checked'}


def _up(host, status, finished=10, url='https://h/x', part=0, size=5, err=None):
    return {'host_name': host, 'status': status, 'finished_ts': finished, 'download_url': url,
            'error_message': err, 'file_size': size, 'part_number': part}


@pytest.mark.unit
def test_host_rows_cover_records_and_enabled_hosts():
    rows = build_host_rows([_up('rapidgator', 'completed')], ['rapidgator', 'filedot'],
                           {'rapidgator': {'status': 'offline', 'checked_ts': 20}},
                           {'rapidgator': 'Rapidgator', 'filedot': 'Filedot'})
    # In the File Hosts column's order (host id, ignoring case), records or not
    assert [(r.host_id, r.state) for r in rows] == [('filedot', 'not_sent'), ('rapidgator', 'offline')]


@pytest.mark.unit
def test_host_rows_sorted_like_the_file_hosts_column():
    rows = build_host_rows([_up('rapidgator', 'completed'), _up('Gofile', 'completed')],
                           ['keep2share', 'filedot'], {}, {})
    assert [r.host_id for r in rows] == ['filedot', 'Gofile', 'keep2share', 'rapidgator']


@pytest.mark.unit
def test_completed_never_checked_is_done_unchecked():
    [r] = build_host_rows([_up('gofile', 'completed')], [], {}, {'gofile': 'Gofile'})
    assert r.state == 'done_unchecked'


@pytest.mark.unit
def test_offline_check_older_than_reupload_is_stale():
    [r] = build_host_rows([_up('keep2share', 'completed', finished=30)], [],
                          {'keep2share': {'status': 'offline', 'checked_ts': 20}}, {'keep2share': 'Keep2Share'})
    assert r.state == 'done_unchecked'


@pytest.mark.unit
@pytest.mark.parametrize('checked_ts,unknown', [(40, True), (20, False)])
def test_unknown_check_after_the_upload_is_marked(checked_ts, unknown):
    """An 'unknown' result newer than the upload was checked; an older one is just stale."""
    [r] = build_host_rows([_up('keep2share', 'completed', finished=30)], [],
                          {'keep2share': {'status': 'unknown', 'checked_ts': checked_ts}},
                          {'keep2share': 'Keep2Share'})
    assert (r.state, r.check_unknown) == ('done_unchecked', unknown)


@pytest.mark.unit
def test_never_checked_is_not_marked_unknown():
    [r] = build_host_rows([_up('gofile', 'completed')], [], {}, {'gofile': 'Gofile'})
    assert r.check_unknown is False


@pytest.mark.unit
def test_split_archive_is_one_row():
    rows = build_host_rows([_up('rapidgator', 'completed', url='https://r/1', part=1, size=3),
                            _up('rapidgator', 'failed', url='', part=2, size=None, err='timeout')],
                           [], {}, {'rapidgator': 'Rapidgator'})
    [r] = rows
    assert (r.state, r.part_count, r.download_url, r.file_size, r.error) == ('failed', 2, 'https://r/1', 3, 'timeout')


@pytest.mark.unit
@pytest.mark.parametrize('upload_status,scan_status,expected', [
    ('cancelled', None, 'not_sent'), ('blocked', None, 'pending'), ('pending', None, 'pending'),
    ('uploading', None, 'uploading'), ('completed', 'partial', 'offline'), ('completed', 'unknown', 'done_unchecked'),
    ('completed', 'online', 'online')])
def test_state_table(upload_status, scan_status, expected):
    scans = {'x': {'status': scan_status, 'checked_ts': 99}} if scan_status else {}
    [r] = build_host_rows([_up('x', upload_status)], [], scans, {'x': 'X'})
    assert r.state == expected


@pytest.fixture(scope="module")
def mockup_folder(tmp_path_factory):
    """The mockup's 87-JPEG folder, encoded once for this module."""
    return make_mockup_folder(str(tmp_path_factory.mktemp("mockup")))


@pytest.mark.unit
def test_failed_row_has_failed_ts():
    """The latest finish among the failed parts; a host with no failed part has none."""
    [failed] = build_host_rows([_up('a', 'failed', finished=11, part=1, err='x'),
                                _up('a', 'completed', finished=99, part=2),
                                _up('a', 'failed', finished=15, part=3, err='y')],
                               [], {}, {})
    [ok] = build_host_rows([_up('b', 'completed')], [], {}, {})
    [unsent] = build_host_rows([], ['c'], {}, {})
    assert failed.failed_ts == 15
    assert ok.failed_ts is None and unsent.failed_ts is None


@pytest.mark.unit
def test_failed_ts_ignores_a_failed_part_with_no_finish_time():
    [r] = build_host_rows([_up('a', 'failed', finished=None, err='x')], [], {}, {})
    assert r.failed_ts is None


@pytest.mark.unit
def test_failed_split_archive_pairs_the_reason_with_its_own_time():
    """The row's reason and time come from one part: the failed part that finished last."""
    [r] = build_host_rows([_up('a', 'failed', finished=11, part=1, err='timeout'),
                           _up('a', 'failed', finished=15, part=2, err='quota exceeded'),
                           _up('a', 'completed', finished=99, part=3)],
                          [], {}, {})
    assert (r.error, r.failed_ts) == ('quota exceeded', 15)


@pytest.mark.unit
def test_good_count_matches_mockup(mockup_folder):
    snap = mockup_snapshot(mockup_folder, now=1_800_000_000)
    assert good_host_count(snap.host_rows) == 3
    assert sent_host_count(snap.host_rows) == 5


@pytest.mark.unit
def test_host_counts_by_state():
    def row(state):
        return HostRow('h', 'H', state, None, None, '', '', None, None)
    rows = [row(s) for s in ('online', 'offline', 'failed', 'not_sent', 'pending',
                             'uploading', 'done_unchecked')]
    assert good_host_count(rows) == 4      # online, pending, uploading, done_unchecked
    assert sent_host_count(rows) == 6      # all but not_sent
    assert good_host_count([]) == sent_host_count([]) == 0


@pytest.mark.unit
def test_attention_texts_are_mockup_wording(mockup_folder):
    snap = mockup_snapshot(mockup_folder, now=1_800_000_000)
    items = attention_items(mockup_item(mockup_folder), snap, 'IMX.to')
    assert [i.text for i in items] == ["Keep2Share link is offline",
                                       "FileJoker upload failed"]


@pytest.mark.unit
def test_stale_post_is_not_attention(make_item):
    snap = GallerySnapshot('p', 1, [], None, [], [{'id': 42, 'status': 'stale', 'forum_fk': 1}], [])
    assert attention_items(make_item(), snap) == []


@pytest.mark.unit
@pytest.mark.parametrize('count,text', [
    (3, "3 images are offline on IMX.to"), (1, "1 image is offline on IMX.to")])
def test_offline_images_text_names_host(make_item, count, text):
    images = [(f'{i}.jpg', {'image_url': f'u{i}', 'thumb_url': f't{i}'}) for i in range(5)]
    scan = {'status': 'partial', 'online_count': 5 - count, 'total_count': 5,
            'offline_urls': [f'u{i}' for i in range(count)], 'checked_ts': 10**10}
    snap = GallerySnapshot('p', 1, [], scan, images, [], [])
    [i] = attention_items(make_item(), snap, 'IMX.to')
    assert (i.kind, i.text, i.fix_label) == ('images_offline', text, None)


@pytest.mark.unit
def test_offline_images_text_defaults_to_the_image_host(make_item):
    scan = {'status': 'offline', 'online_count': 0, 'total_count': 2,
            'offline_urls': None, 'checked_ts': 10**10}
    snap = GallerySnapshot('p', 1, [], scan, IMGS, [], [])
    [i] = attention_items(make_item(), snap)
    assert i.text == "2 images are offline on the image host"


@pytest.mark.unit
def test_attention_fix_labels(make_item):
    snap = GallerySnapshot('p', 1, [HostRow('keep2share', 'Keep2Share', 'offline', 1, 2, 'u', '', None, 417_438_106),
                                    HostRow('filejoker', 'FileJoker', 'failed', None, None, '', 'Login captcha not answered', None, None)],
                           {'status': 'partial', 'online_count': 0, 'total_count': 1, 'offline_urls': ['u9'], 'checked_ts': 10**10},
                           [('z.jpg', {'image_url': 'u9', 'thumb_url': 't9'})], [], [])
    items = attention_items(make_item(status='completed', finished_time=100), snap)
    assert [(i.kind, i.fix_label) for i in items] == [
        ('host_offline', 'Reupload to Keep2Share'), ('host_failed', 'Retry FileJoker'), ('images_offline', None)]
    assert [i.text for i in items] == ["Keep2Share link is offline", "FileJoker upload failed",
                                       "1 image is offline on the image host"]


@pytest.mark.unit
@pytest.mark.parametrize('status,label,text', [
    ('upload_failed', 'Retry Upload', "Upload failed"), ('failed', 'Retry Upload', "Upload failed"),
    ('scan_failed', 'Rescan for New Images', "Scan failed")])
def test_gallery_failed_fix_labels(make_item, status, label, text):
    snap = GallerySnapshot('p', 1, [], None, [], [], [])
    [i] = attention_items(make_item(status=status, finished_time=None), snap)
    assert (i.kind, i.fix_label, i.text) == ('gallery_failed', label, text)


@pytest.mark.unit
def test_split_archive_parts_aggregate_sent_ts_and_size():
    [r] = build_host_rows([_up('rapidgator', 'completed', url='https://r/2', part=2, finished=12),
                           _up('rapidgator', 'completed', url='https://r/1', part=1, finished=11)],
                          [], {}, {'rapidgator': 'Rapidgator'})
    assert r.download_url == 'https://r/1\nhttps://r/2'
    assert r.sent_ts == 12 and r.file_size == 10


@pytest.mark.unit
def test_load_snapshot_reads_forum_rows(tmp_db_with_gallery_post_and_tab_destination):
    store, fk, db_path = tmp_db_with_gallery_post_and_tab_destination  # real tmp DB; one forum post, one tab destination
    snap = load_gallery_snapshot(store, fk, [], {}, db_path=db_path)
    assert len(snap.forum_posts) == 1 and len(snap.destinations) == 1


@pytest.mark.unit
def test_load_snapshot_missing_folder(store_with_gallery):
    store, path, fk = store_with_gallery  # the fixture's path does not exist on disk
    snap = load_gallery_snapshot(store, fk, [], {})
    assert snap.source.files == []
    assert snap.source.exists is False
    assert snap.source.listed_count == 0


@pytest.mark.unit
def test_load_snapshot_says_the_folder_exists_even_when_it_holds_no_images(store_with_gallery):
    """Read on the pool thread, so the window never stats the folder (it may be on a slow mapped drive)."""
    store, path, fk = store_with_gallery
    os.makedirs(path)
    snap = load_gallery_snapshot(store, fk, [], {})
    assert snap.source.exists is True and snap.source.files == []


@pytest.mark.unit
def test_load_snapshot_lists_images_sorted_by_filename(store_with_gallery):
    store, path, fk = store_with_gallery
    os.makedirs(path)
    for name in ('b.jpg', 'A.png', 'notes.txt', 'c.gif'):
        open(os.path.join(path, name), 'wb').close()
    snap = load_gallery_snapshot(store, fk, [], {})
    assert [os.path.basename(f) for f in snap.source.files] == ['A.png', 'b.jpg', 'c.gif']
    assert snap.path == path


@pytest.mark.unit
def test_a_video_file_is_its_source(tmp_path):
    """A video gallery's path is its file: it exists when the file does, and the Files tab lists it."""
    video = tmp_path / 'clip.mp4'
    video.write_bytes(b'x' * 1234)
    source = list_source(str(video), 'video')
    assert (source.exists, source.is_video_file, source.files, source.video_size) == (True, True, [], 1234)
    assert source.listed_count == 1


@pytest.mark.unit
def test_a_missing_video_file_counts_none(tmp_path):
    source = list_source(str(tmp_path / 'gone.mp4'), 'video')
    assert (source.exists, source.is_video_file, source.listed_count) == (False, True, 0)


@pytest.mark.unit
def test_a_video_folder_is_listed_as_a_folder(tmp_path):
    """A video gallery can be a folder of videos: the Files tab lists it as a folder."""
    open(tmp_path / 'a.jpg', 'wb').close()
    open(tmp_path / 'b.mp4', 'wb').close()
    source = list_source(str(tmp_path), 'video')
    assert (source.exists, source.is_video_file) == (True, False)
    assert [os.path.basename(f) for f in source.files] == ['a.jpg']
    assert source.listed_count == 1


@pytest.mark.unit
def test_a_folder_that_cant_be_listed_says_why(tmp_path):
    with patch('src.gui.gallery_details.snapshot.os.listdir', side_effect=PermissionError("Access is denied")):
        source = list_source(str(tmp_path), 'image')
    assert (source.exists, source.files, source.error) == (True, [], "Access is denied")


@pytest.mark.unit
def test_load_snapshot_reads_a_video_file(store_with_gallery):
    store, path, fk = store_with_gallery
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:  # the fixture's gallery path, as a single video file
        f.write(b'x' * 10)
    snap = load_gallery_snapshot(store, fk, [], {}, media_type='video')
    assert (snap.source.exists, snap.source.is_video_file, snap.source.listed_count) == (True, True, 1)


@pytest.mark.unit
def test_load_snapshot_local_files_use_explorer_order(store_with_gallery):
    """Same order the upload engine uses: case-insensitive, digit runs as numbers."""
    store, path, fk = store_with_gallery
    os.makedirs(path)
    for name in ('img10.jpg', 'B.jpg', 'img2.jpg', 'a.jpg'):
        open(os.path.join(path, name), 'wb').close()
    snap = load_gallery_snapshot(store, fk, [], {})
    assert [os.path.basename(f) for f in snap.source.files] == ['a.jpg', 'B.jpg', 'img2.jpg', 'img10.jpg']


@pytest.mark.unit
@pytest.mark.parametrize("host, gallery_id, unnamed, expected", [
    ('imx', 'abc123', {}, True),
    ('imx', 'abc123', {'abc123': 'Summer'}, False),
    ('imx', '', {}, None),           # not created on IMX yet
    ('turbo', 'abc123', {}, None),   # renaming is IMX-only
])
def test_load_snapshot_renamed_for_imx_galleries(store_with_gallery, host, gallery_id, unnamed, expected):
    """Renamed is read off the GUI thread, from the given store, only for an IMX gallery with an id."""
    from unittest.mock import patch
    store, path, fk = store_with_gallery
    with patch.object(store, 'get_unnamed_galleries', return_value=unnamed) as read:
        snap = load_gallery_snapshot(store, fk, [], {}, image_host_id=host, gallery_id=gallery_id)
    assert snap.renamed is expected
    assert read.called == (expected is not None)


@pytest.mark.unit
def test_load_snapshot_renamed_reads_the_given_store_not_a_new_one(store_with_gallery):
    from unittest.mock import patch
    from src.storage import database
    store, path, fk = store_with_gallery
    store.add_unnamed_gallery('abc123', 'Summer')
    with patch.object(database, 'QueueStore', side_effect=AssertionError("built a fresh QueueStore")):
        snap = load_gallery_snapshot(store, fk, [], {}, image_host_id='imx', gallery_id='abc123')
    assert snap.renamed is False


@pytest.mark.unit
def test_load_snapshot_renamed_falls_back_like_check_gallery_renamed(store_with_gallery):
    """A failing store read falls back to get_unnamed_galleries (database, then config file)."""
    from unittest.mock import patch
    from src.gui.gallery_details import snapshot as snapshot_module
    store, path, fk = store_with_gallery
    with patch.object(store, 'get_unnamed_galleries', side_effect=RuntimeError("locked")), \
            patch.object(snapshot_module, 'get_unnamed_galleries', return_value={'abc123': 'Summer'}) as fallback:
        snap = load_gallery_snapshot(store, fk, [], {}, image_host_id='imx', gallery_id='abc123')
    fallback.assert_called_once_with()
    assert snap.renamed is False


@pytest.mark.unit
def test_snapshot_renamed_defaults_to_unknown(store_with_gallery):
    store, path, fk = store_with_gallery
    assert load_gallery_snapshot(store, fk, [], {}).renamed is None


@pytest.mark.unit
def test_load_snapshot_carries_the_enabled_hosts(store_with_gallery):
    """Read with the rest on the pool thread: the journey tells switched-off hosts from them
    without parsing the INI on the GUI thread."""
    store, path, fk = store_with_gallery
    snap = load_gallery_snapshot(store, fk, ['rapidgator', 'filedot'], {})
    assert snap.enabled_host_ids == ['rapidgator', 'filedot']


@pytest.mark.unit
def test_snapshot_enabled_hosts_default_to_unknown():
    assert GallerySnapshot('p', 1, [], None, []).enabled_host_ids is None


@pytest.mark.unit
def test_scan_failed_text_is_scan_failed(make_item):
    snap = GallerySnapshot('p', 1, [], None, [], [], [])
    [i] = attention_items(make_item(status='scan_failed', finished_time=None), snap)
    assert (i.kind, i.text) == ('gallery_failed', "Scan failed")


@pytest.mark.unit
def test_latest_image_upload_ts():
    def image(ts):
        return ('x.jpg', {'image_url': 'u', 'thumb_url': 't', 'uploaded_ts': ts})
    assert latest_image_upload_ts([image(100), image(None), image(200)]) == 200
    assert latest_image_upload_ts([image(None), image(None)]) is None
    assert latest_image_upload_ts([]) is None


def _missing(path, **source):
    return GallerySnapshot(path, 1, [], None, [], [], [], source=SourceListing(path=path, exists=False, **source))


@pytest.mark.unit
def test_attention_folder_missing(make_item, tmp_path):
    path = str(tmp_path / 'gone').replace(os.sep, '/')
    snap = _missing(path)
    items = attention_items(make_item(path=path), snap)
    assert items[-1] == AttentionItem('folder_missing', None, f"Folder missing: {os.path.normpath(path)}", None)

    # it comes last, after the problems with the gallery's uploads
    snap.host_rows = [HostRow('k2s', 'Keep2Share', 'offline', 1, 2, 'u', '', None, 1)]
    items = attention_items(make_item(path=path, status='failed'), snap)
    assert [i.kind for i in items] == ['host_offline', 'gallery_failed', 'folder_missing']

    # a video file says so
    video = _missing(path + '/clip.mp4', is_video_file=True)
    [i] = attention_items(make_item(path=video.path), video)
    assert i.text == f"File missing: {os.path.normpath(video.path)}"


@pytest.mark.unit
def test_attention_folder_missing_left_out(make_item, tmp_path):
    path = str(tmp_path / 'gone')
    assert attention_items(make_item(path=path, is_from_archive=True), _missing(path)) == []
    assert attention_items(make_item(path=''), _missing('')) == []
    present = GallerySnapshot(path, 1, [], None, [], [], [], source=SourceListing(path=path, exists=True))
    assert attention_items(make_item(path=path), present) == []


@pytest.mark.unit
def test_attention_texts(make_item):
    rows = [HostRow('keep2share', 'Keep2Share', 'offline', 1, 2, 'u', '', None, 1),
            HostRow('filejoker', 'FileJoker', 'failed', None, None, '', 'x', None, None)]
    scan = {'status': 'offline', 'online_count': 0, 'total_count': 2, 'offline_urls': None, 'checked_ts': 10**10}
    snap = GallerySnapshot('p', 1, rows, scan, IMGS, [], [])
    assert [i.text for i in attention_items(make_item(status='upload_failed'), snap, 'IMX.to')] == [
        "Keep2Share link is offline", "FileJoker upload failed", "Upload failed",
        "2 images are offline on IMX.to"]
