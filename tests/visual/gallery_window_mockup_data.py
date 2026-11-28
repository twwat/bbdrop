"""The data behind the approved Gallery Properties mockup (Summer Trip 2026).

The render harness feeds it to the real window, so a render can be laid next to
the mockup. Nothing here touches the database or the network.
"""

import colorsys
import dataclasses
import os
import time
from typing import List, Tuple

from PIL import Image

from src.gui.gallery_details.snapshot import (
    STATE_DONE_UNCHECKED, STATE_FAILED, STATE_NOT_SENT, STATE_OFFLINE, STATE_ONLINE, STATE_UPLOADING,
    GallerySnapshot, HostRow, SourceListing,
)
from src.storage.queue_manager import GalleryQueueItem

MOCKUP_FOLDER_NAME = "Summer Trip 2026"
IMAGE_COUNT = 87
MIB = 1024 * 1024

LANDSCAPE = (4032, 3024)
PORTRAIT = (3024, 4032)
WIDE = (4032, 2268)

# (filename, pixel size, swatch colour, size in MiB, uploaded at): the mockup's rows, in order.
_MOCKUP_FILES = (
    ('IMG_0398.jpg', LANDSCAPE, '#c9d6e8', 4.8, (13, 57, 20)),
    ('IMG_0401.jpg', LANDSCAPE, '#e6dcc2', 5.1, (13, 57, 40)),
    ('IMG_0412.jpg', PORTRAIT, '#e8c9c9', 4.6, (13, 58, 5)),
    ('IMG_0415.jpg', LANDSCAPE, '#cfe3cf', 4.9, (13, 58, 25)),
    ('IMG_0419.jpg', WIDE, '#d6cfe8', 3.7, (13, 58, 45)),
    ('IMG_0420.jpg', LANDSCAPE, '#c2dbe6', 5.3, (13, 59, 5)),
    ('IMG_0427.jpg', PORTRAIT, '#e6c2d6', 4.4, (13, 59, 25)),
    ('IMG_0433.jpg', LANDSCAPE, '#dfe6c2', 5.0, (13, 59, 45)),
)
_COVER = 'IMG_0412.jpg'
_FIRST_GENERATED = 434  # IMG_0434.jpg onwards fill the rest
_REMAINING_MIB = (412.6 - sum(f[3] for f in _MOCKUP_FILES)) / (IMAGE_COUNT - len(_MOCKUP_FILES))


def _local(year, month, day, hour, minute, second=0) -> int:
    return int(time.mktime((year, month, day, hour, minute, second, 0, 0, -1)))


def _nov20(hour, minute, second=0) -> int:
    return _local(2026, 11, 20, hour, minute, second)


def _hex_to_rgb(colour: str):
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _mockup_files() -> List[tuple]:
    """(name, (width, height), (r, g, b), size in bytes, uploaded_ts) for all 87 images."""
    files = [(n, dims, _hex_to_rgb(colour), int(mib * MIB), _nov20(*when))
             for n, dims, colour, mib, when in _MOCKUP_FILES]
    for i in range(IMAGE_COUNT - len(_MOCKUP_FILES)):
        r, g, b = colorsys.hsv_to_rgb((i * 0.137) % 1.0, 0.25, 0.92)
        files.append((f'IMG_{_FIRST_GENERATED + i:04d}.jpg', LANDSCAPE,
                      (int(r * 255), int(g * 255), int(b * 255)),
                      int(_REMAINING_MIB * MIB), _nov20(14, 0, 0) + i))
    return files


def make_mockup_folder(root: str) -> str:
    """Create root/Summer Trip 2026/ with the mockup's 87 solid-colour JPEGs; return its path.

    Made only once: a folder that already holds all of them is left as it is.
    """
    folder = os.path.join(root, MOCKUP_FOLDER_NAME)
    os.makedirs(folder, exist_ok=True)
    existing = set(os.listdir(folder))
    for name, dims, rgb, _size, _ts in _mockup_files():
        if name not in existing:
            Image.new('RGB', dims, rgb).save(os.path.join(folder, name), quality=60)
    return folder


def mockup_item(folder: str) -> GalleryQueueItem:
    return GalleryQueueItem(
        path=folder, name=MOCKUP_FOLDER_NAME, tab_name="Main", status="completed", db_id=1,
        added_time=_nov20(13, 55), finished_time=_nov20(14, 2),
        total_size=int(412.6 * MIB), final_kibps=9.8 * 1024,
        total_images=IMAGE_COUNT, uploaded_images=IMAGE_COUNT,
        template_name="Default", image_host_id="imx",
        gallery_id="7xk2Pq", gallery_url="https://imx.to/g/7xk2Pq",
        custom1="Beach, sunset", ext1="tagged-ok",
        cover_source_path=os.path.join(folder, _COVER),
    )


def _host_row(host_id, display_name, state, **fields) -> HostRow:
    return HostRow(
        host_id=host_id, display_name=display_name, state=state,
        sent_ts=fields.pop('sent_ts', None), checked_ts=fields.pop('checked_ts', None),
        download_url=fields.pop('download_url', ''), error=fields.pop('error', ''),
        progress=fields.pop('progress', None), file_size=int(398.1 * MIB), **fields)


def mockup_snapshot(folder: str, now: float) -> GallerySnapshot:
    files = _mockup_files()
    checked = int(now) - 2 * 3600
    host_rows = [
        _host_row('rapidgator', 'Rapidgator', STATE_ONLINE, sent_ts=_nov20(14, 9), checked_ts=checked,
                  download_url='https://rapidgator.net/file/3f9c2a7e1b0d4e55'),
        _host_row('keep2share', 'Keep2Share', STATE_OFFLINE, sent_ts=_nov20(14, 10),
                  checked_ts=_local(2026, 11, 23, 9, 11),
                  download_url='https://k2s.cc/file/a81d93c0e2f47'),
        _host_row('filejoker', 'FileJoker', STATE_FAILED, failed_ts=_nov20(14, 12),
                  error='Login captcha not answered'),
        _host_row('gofile', 'Gofile', STATE_UPLOADING, progress=(int(167.2 * MIB), int(398.1 * MIB))),
        _host_row('filedot', 'Filedot', STATE_ONLINE, sent_ts=_nov20(14, 11), checked_ts=checked,
                  download_url='https://filedot.sc/9kq2m4tz0wbe'),
    ]
    images = []
    for i, (name, (width, height), _rgb, size, uploaded_ts) in enumerate(files):
        image_id = '5q8wz3' if name == _COVER else f'{(i * 7919 + 104729) % 36 ** 6:06x}'[:6]
        images.append((name, {
            'image_url': f'https://imx.to/i/{image_id}',
            'thumb_url': f'https://imx.to/u/t/2026/11/20/{image_id}.jpg',
            'size_bytes': size, 'width': width, 'height': height, 'uploaded_ts': uploaded_ts,
        }))
    return GallerySnapshot(
        path=folder, gallery_fk=1, host_rows=host_rows,
        image_scan={'host_type': 'image', 'host_id': 'imx', 'status': 'online',
                    'online_count': IMAGE_COUNT, 'total_count': IMAGE_COUNT, 'checked_ts': checked},
        images=images,
        source=SourceListing(path=folder, files=[os.path.join(folder, f[0]) for f in files]),
        forum_posts=[{'id': 1, 'gallery_fk': 1, 'forum_fk': 1, 'target_id': 1, 'kind': 'forum',
                      'status': 'stale', 'posted_ts': _nov20(14, 20),
                      'posted_url': 'https://forum.example.invalid/threads/1'}],
        destinations=[{'forum_fk': 1, 'forum_name': 'ExampleBoard', 'target_id': 1,
                       'kind': 'forum', 'target_name': 'Galleries', 'body_template_name': None}],
        renamed=True,
        # Switched on in Settings: the five rows. Every other host with a config is switched off,
        # so the header offers "+ Send to another host".
        enabled_host_ids=[r.host_id for r in host_rows],
    )


# The render tool's scenarios: the mockup's data with one thing changed (see scenario_data)
SCENARIO_NAMES = ('portrait', 'wide', 'uploading', 'folder-missing', 'forum', 'failed', 'video', 'unchecked')


def _forum_post(post_id, target_id, status, **fields) -> dict:
    return {'id': post_id, 'gallery_fk': 1, 'forum_fk': 1, 'target_id': target_id, 'kind': 'forum',
            'status': status, 'posted_ts': _nov20(14, 20), 'posted_url': '', **fields}


def scenario_data(name: str, folder: str, now: float) -> Tuple[GalleryQueueItem, GallerySnapshot]:
    """The queue item and snapshot for one render scenario: the mockup's, with what the scenario
    changes. Nothing is written to any database; only 'video' writes a placeholder file, next to
    the folder, since the window lists a video file from disk."""
    if name not in SCENARIO_NAMES:
        raise ValueError(f"Unknown scenario {name!r}; the scenarios are {', '.join(SCENARIO_NAMES)}")
    item = mockup_item(folder)
    snapshot = mockup_snapshot(folder, now)
    replace = dataclasses.replace

    if name == 'wide':
        wide = next(n for n, dims, *_ in _MOCKUP_FILES if dims == WIDE)
        item = replace(item, cover_source_path=os.path.join(folder, wide))
    elif name == 'uploading':
        item = replace(item, status='uploading', uploaded_images=41, current_kibps=6246.4)
    elif name == 'folder-missing':
        snapshot = replace(snapshot, source=SourceListing(path=folder, exists=False))
    elif name == 'forum':
        snapshot = replace(
            snapshot,
            forum_posts=[
                _forum_post(1, 1, 'posted', posted_url='https://forum.example.invalid/threads/1'),
                _forum_post(2, 2, 'stale', posted_url='https://forum.example.invalid/threads/2'),
                _forum_post(3, 3, 'failed', last_error='HTTP 403'),
            ],
            destinations=[
                {'forum_fk': 1, 'forum_name': 'ExampleBoard', 'target_id': target_id, 'kind': 'forum',
                 'target_name': target_name, 'body_template_name': None}
                for target_id, target_name in ((1, 'Galleries'), (2, 'Mirrors'), (3, 'Requests'))])
    elif name == 'failed':
        item = replace(item, status='upload_failed', uploaded_images=0, total_images=111,
                       error_message='Connection reset', gallery_id='1o94m')
        snapshot = replace(snapshot, host_rows=[
            _host_row(row.host_id, row.display_name, STATE_NOT_SENT) for row in snapshot.host_rows])
    elif name == 'video':
        video = os.path.join(os.path.dirname(folder), MOCKUP_FOLDER_NAME + '.mp4')
        if not os.path.exists(video):
            with open(video, 'wb') as f:
                f.write(b'\x00' * 1024)  # a placeholder: the window only lists the file
        item = replace(item, path=video, media_type='video', cover_source_path='')
        snapshot = replace(snapshot, path=video, images=[], image_scan=None,
                           source=SourceListing(path=video, exists=True, is_video_file=True,
                                                video_size=os.path.getsize(video)))
    elif name == 'unchecked':
        snapshot = replace(snapshot, image_scan=None, host_rows=[
            replace(row, state=STATE_DONE_UNCHECKED, checked_ts=None)
            if row.state in (STATE_ONLINE, STATE_OFFLINE) else row
            for row in snapshot.host_rows])
    return item, snapshot
