"""Data layer for the per-gallery Properties window.

Builds an immutable ``GallerySnapshot`` from the database on a worker thread,
plus pure helpers that turn raw upload and scan records into the rows and
attention items the window renders. Nothing here touches Qt.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from src.core.constants import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from src.utils.file_sort import explorer_sort
from src.storage.database import _connect
from src.storage.gallery_management import get_unnamed_galleries
from src.storage.forum_posting import (
    get_effective_destinations,
    list_forum_posts_for_gallery,
)

# Host row states
STATE_NOT_SENT = 'not_sent'
STATE_PENDING = 'pending'
STATE_UPLOADING = 'uploading'
STATE_ONLINE = 'online'
STATE_OFFLINE = 'offline'
STATE_FAILED = 'failed'
STATE_DONE_UNCHECKED = 'done_unchecked'

# Per-image online states
IMAGE_ONLINE = 'online'
IMAGE_OFFLINE = 'offline'
IMAGE_NOT_CHECKED = 'not_checked'

_NOT_GOOD_STATES = (STATE_OFFLINE, STATE_FAILED, STATE_NOT_SENT)

_GALLERY_FAILED_LABELS = {
    'upload_failed': 'Retry Upload',
    'failed': 'Retry Upload',
    'scan_failed': 'Rescan for New Images',
}


@dataclass
class HostRow:
    host_id: str
    display_name: str
    state: str
    sent_ts: Optional[int]
    checked_ts: Optional[int]
    download_url: str  # every part's link, in part order, joined by "\n"
    error: str
    progress: Optional[Tuple[int, int]]  # (uploaded_bytes, total_bytes) while uploading
    file_size: Optional[int]
    part_count: int = 1
    # done_unchecked because a check after the upload couldn't tell (status 'unknown'),
    # not because none has run since
    check_unknown: bool = False
    failed_ts: Optional[int] = None  # when the failed part whose error shows (the last to finish) finished


@dataclass
class AttentionItem:
    kind: str  # host_offline | host_failed | gallery_failed | images_offline | folder_missing
    host_id: Optional[str]
    text: str
    fix_label: Optional[str]


@dataclass
class SourceListing:
    """What is on disk at a gallery's path (list_source), read off the GUI thread: a moved
    gallery may be on a slow or disconnected mapped drive. The Files tab is listed from it."""
    path: str = ''
    exists: bool = True  # the folder is there (for a single video, its file)
    is_video_file: bool = False  # the gallery is one video file, not a folder
    files: List[str] = field(default_factory=list)  # full paths of the folder's images, in Explorer order
    error: str = ''  # the folder is there but couldn't be listed
    video_size: Optional[int] = None  # the video file's size, when it could be read

    @property
    def listed_count(self) -> int:
        """The files the Files tab lists from disk: the folder's images, or the one video file."""
        if self.is_video_file:
            return 1 if self.exists else 0
        return len(self.files)


@dataclass
class GallerySnapshot:
    path: str  # the gallery's current path in the DB (changes on relocation)
    gallery_fk: Optional[int]
    host_rows: List[HostRow]
    image_scan: Optional[Dict[str, Any]]
    images: List[Tuple[str, Dict[str, Any]]]
    forum_posts: List[Dict[str, Any]] = field(default_factory=list)
    destinations: List[Dict[str, Any]] = field(default_factory=list)
    renamed: Optional[bool] = None  # IMX only: renamed on the host; None when unknown or not IMX
    # The file hosts switched on in Settings when this was read (read off the GUI thread: it parses
    # the INI); None when unknown. Every host with a config that isn't here is switched off.
    enabled_host_ids: Optional[List[str]] = None
    source: SourceListing = field(default_factory=SourceListing)  # what is on disk at path


def list_source(path: str, media_type: str = 'image') -> SourceListing:
    """Read what is at a gallery's path. File I/O: call it off the GUI thread.

    A video gallery is one video file, or a folder of videos (listed as a folder, as the
    Files tab always has). A video gallery that is gone counts as a file when its name is a video's.
    """
    listing = SourceListing(path=path, exists=False)
    if not path:
        return listing
    if media_type == 'video':
        if os.path.isfile(path):
            listing.is_video_file = listing.exists = True
            try:
                listing.video_size = os.path.getsize(path)
            except OSError:
                pass
            return listing
        if not os.path.isdir(path):
            listing.is_video_file = path.lower().endswith(VIDEO_EXTENSIONS)
            return listing
    listing.exists = os.path.isdir(path)
    if listing.exists:
        try:
            names = os.listdir(path)
        except OSError as e:
            listing.error = str(e)
        else:
            listing.files = [os.path.join(path, n) for n in explorer_sort(
                [n for n in names
                 if n.lower().endswith(IMAGE_EXTENSIONS)
                 and os.path.isfile(os.path.join(path, n))])]
    return listing


def image_online_states(
    images: List[Tuple[str, Dict[str, Any]]],
    image_scan: Optional[Dict[str, Any]],
    finished_ts: Optional[int],
) -> Dict[str, str]:
    """Map each image filename to 'online', 'offline' or 'not_checked'."""
    not_checked = {name: IMAGE_NOT_CHECKED for name, _ in images}
    if not image_scan:
        return not_checked
    checked_ts = image_scan.get('checked_ts')
    if finished_ts is not None and (checked_ts is None or checked_ts < finished_ts):
        return not_checked

    status = image_scan.get('status')
    online_count = image_scan.get('online_count') or 0
    total_count = image_scan.get('total_count') or 0

    offline_urls = image_scan.get('offline_urls')
    if offline_urls is not None:
        offline = set(offline_urls)
        # The list can be incomplete: the thumbnail checker's early exit counts the
        # unchecked rest offline without listing them, and a thumbnail that errored
        # is neither online nor listed. Unlisted images are online only when the
        # counts say every one of them was.
        if online_count == total_count - len(offline_urls):
            unlisted = IMAGE_ONLINE
        elif status == 'offline' and online_count == 0:
            unlisted = IMAGE_OFFLINE
        else:
            unlisted = IMAGE_NOT_CHECKED
        return {
            name: IMAGE_OFFLINE
            if (info.get('image_url') in offline or info.get('thumb_url') in offline)
            else unlisted
            for name, info in images
        }

    if status == 'online' and online_count == total_count and total_count > 0:
        return {name: IMAGE_ONLINE for name, _ in images}
    if status == 'offline' and online_count == 0:
        return {name: IMAGE_OFFLINE for name, _ in images}
    return not_checked


def _aggregate_state(parts: List[Dict[str, Any]], scan: Optional[Dict[str, Any]]) -> str:
    statuses = [p.get('status') for p in parts]
    if 'failed' in statuses:
        return STATE_FAILED
    if 'uploading' in statuses:
        return STATE_UPLOADING
    if 'pending' in statuses or 'blocked' in statuses:
        return STATE_PENDING
    if statuses and all(s == 'completed' for s in statuses):
        if not scan:
            return STATE_DONE_UNCHECKED
        latest_finish = max((p.get('finished_ts') or 0) for p in parts)
        scan_checked = scan.get('checked_ts')
        if scan_checked is None or scan_checked < latest_finish:
            return STATE_DONE_UNCHECKED
        scan_status = scan.get('status')
        if scan_status == 'online':
            return STATE_ONLINE
        if scan_status in ('offline', 'partial'):
            return STATE_OFFLINE
        return STATE_DONE_UNCHECKED
    return STATE_NOT_SENT


def build_host_rows(
    uploads: List[Dict[str, Any]],
    enabled_host_ids: List[str],
    scan_by_host: Dict[str, Dict[str, Any]],
    display_names: Dict[str, str],
) -> List[HostRow]:
    """One row per file host: every host with an upload record (parts
    aggregated) and every enabled host with no record ('not_sent'), sorted
    by host id ignoring case, as the File Hosts column orders its icons."""
    by_host: Dict[str, List[Dict[str, Any]]] = {}
    for up in uploads:
        by_host.setdefault(up['host_name'], []).append(up)

    rows: List[HostRow] = []
    for host_id, parts in by_host.items():
        parts = sorted(parts, key=lambda p: p.get('part_number') or 0)
        scan = scan_by_host.get(host_id)
        state = _aggregate_state(parts, scan)

        completed_ts = [p.get('finished_ts') for p in parts
                        if p.get('status') == 'completed' and p.get('finished_ts') is not None]
        sizes = [p['file_size'] for p in parts if p.get('file_size') is not None]
        # The reason and the time come from one part: the failed part that finished last
        # (a part with no finish time counts as earliest)
        failed_parts = [p for p in parts if p.get('status') == 'failed']
        latest_failed = max(failed_parts, default=None,
                            key=lambda p: (p.get('finished_ts') is not None, p.get('finished_ts') or 0))
        error = (latest_failed.get('error_message') or '') if latest_failed else ''
        failed_ts = latest_failed.get('finished_ts') if latest_failed else None

        checked_ts = scan.get('checked_ts') if scan else None
        latest_finish = max((p.get('finished_ts') or 0) for p in parts)
        check_unknown = (state == STATE_DONE_UNCHECKED and checked_ts is not None
                         and checked_ts >= latest_finish)

        progress = None
        if state == STATE_UPLOADING:
            progress = (
                sum(p.get('uploaded_bytes') or 0 for p in parts),
                sum(p.get('total_bytes') or 0 for p in parts),
            )

        rows.append(HostRow(
            host_id=host_id,
            display_name=display_names.get(host_id, host_id),
            state=state,
            sent_ts=max(completed_ts) if completed_ts else None,
            checked_ts=checked_ts,
            download_url='\n'.join(p['download_url'] for p in parts if p.get('download_url')),
            error=error,
            progress=progress,
            file_size=sum(sizes) if sizes else None,
            part_count=len(parts),
            check_unknown=check_unknown,
            failed_ts=failed_ts,
        ))

    for host_id in enabled_host_ids:
        if host_id in by_host:
            continue
        rows.append(HostRow(
            host_id=host_id,
            display_name=display_names.get(host_id, host_id),
            state=STATE_NOT_SENT,
            sent_ts=None, checked_ts=None, download_url='', error='',
            progress=None, file_size=None, part_count=1,
        ))
    rows.sort(key=lambda r: r.host_id.lower())
    return rows


def good_host_count(rows: List[HostRow]) -> int:
    """File hosts that are neither offline, failed nor unsent."""
    return sum(1 for r in rows if r.state not in _NOT_GOOD_STATES)


def sent_host_count(rows: List[HostRow]) -> int:
    """File hosts the gallery has been sent to, or is being sent to."""
    return sum(1 for r in rows if r.state != STATE_NOT_SENT)


def latest_image_upload_ts(images: List[Tuple[str, Dict[str, Any]]]) -> Optional[int]:
    """The latest time an image was uploaded (the images' own ``uploaded_ts``), or None when none is recorded."""
    stamps = [data.get('uploaded_ts') for _name, data in images]
    stamps = [ts for ts in stamps if ts is not None]
    return max(stamps) if stamps else None


def attention_items(item, snapshot: GallerySnapshot,
                    image_host_name: str = 'the image host') -> List[AttentionItem]:
    """Problems worth the user's attention, in display order: offline hosts, failed hosts,
    a failed gallery, offline images, and last the gallery's missing folder (or video file).
    A stale forum post is not one: the Forum step shows it."""
    items: List[AttentionItem] = []

    for row in snapshot.host_rows:
        if row.state == STATE_OFFLINE:
            items.append(AttentionItem(
                'host_offline', row.host_id,
                f"{row.display_name} link is offline",
                f"Reupload to {row.display_name}"))
    for row in snapshot.host_rows:
        if row.state == STATE_FAILED:
            items.append(AttentionItem(
                'host_failed', row.host_id,
                f"{row.display_name} upload failed",
                f"Retry {row.display_name}"))

    status = getattr(item, 'status', None)
    if status in _GALLERY_FAILED_LABELS:
        items.append(AttentionItem(
            'gallery_failed', None, "Scan failed" if status == 'scan_failed' else "Upload failed",
            _GALLERY_FAILED_LABELS[status]))

    states = image_online_states(
        snapshot.images, snapshot.image_scan, getattr(item, 'finished_time', None))
    offline_count = sum(1 for s in states.values() if s == IMAGE_OFFLINE)
    if offline_count:
        noun = "1 image is" if offline_count == 1 else f"{offline_count} images are"
        items.append(AttentionItem(
            'images_offline', None, f"{noun} offline on {image_host_name}", None))

    source = snapshot.source
    path = source.path or snapshot.path
    if path and not source.exists and not getattr(item, 'is_from_archive', False):
        what = "File" if source.is_video_file else "Folder"
        # Native separators (many galleries are stored as C:/...); normpath is string work only
        items.append(AttentionItem('folder_missing', None, f"{what} missing: {os.path.normpath(path)}", None))

    return items


def _is_renamed(store, gallery_id: str) -> bool:
    """check_gallery_renamed's answer, read through the given store instead of a new one.

    Falls back the way check_gallery_renamed does (get_unnamed_galleries: the
    database, then the config file) when the store can't be read.
    """
    try:
        unnamed = store.get_unnamed_galleries()
    except Exception:
        unnamed = get_unnamed_galleries()
    return gallery_id not in unnamed


def load_gallery_snapshot(
    store,
    gallery_fk: int,
    enabled_host_ids: List[str],
    display_names: Dict[str, str],
    media_type: str = 'image',
    db_path: Optional[str] = None,
    image_host_id: Optional[str] = None,
    gallery_id: str = '',
) -> GallerySnapshot:
    """Read everything the Properties window shows for one gallery.

    Runs on a worker thread. Forum data is read through a connection of its
    own (``store.db_path`` unless ``db_path`` is given), closed before return.
    ``renamed`` is read (with the table's Renamed column's rule) only for an
    IMX gallery that has a gallery id.
    """
    path = store.get_gallery_path(gallery_fk) or ''
    uploads = store.get_file_host_uploads(path) if path else []
    images = store.get_uploaded_images(path) if path else []

    scan_rows = store.get_scan_results_for_gallery(gallery_fk)
    scan_by_host = {r['host_id']: r for r in scan_rows if r['host_type'] == 'file'}
    image_scan = next((r for r in scan_rows if r['host_type'] == 'image'), None)

    host_rows = build_host_rows(uploads, enabled_host_ids, scan_by_host, display_names)

    source = list_source(path, media_type)

    conn = _connect(db_path or store.db_path)
    try:
        conn.row_factory = sqlite3.Row
        forum_posts = list_forum_posts_for_gallery(conn, gallery_fk)
        destinations = get_effective_destinations(conn, gallery_fk)
    finally:
        conn.close()

    return GallerySnapshot(
        path=path,
        gallery_fk=gallery_fk,
        host_rows=host_rows,
        image_scan=image_scan,
        images=images,
        forum_posts=forum_posts,
        destinations=destinations,
        renamed=_is_renamed(store, gallery_id) if image_host_id == 'imx' and gallery_id else None,
        source=source,
        enabled_host_ids=list(enabled_host_ids),
    )
