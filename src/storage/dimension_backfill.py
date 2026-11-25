"""One-time backfill of image sizes in pixels, measured where the files still exist.

A bug left width and height at 0 for most uploaded images. This job lists the
galleries that have such rows, skips those whose folder is gone (one
``os.path.isdir`` each, so it never stats thousands of missing files), reads
the sizes from the image headers and writes them to the database and to both
copies of the gallery's record file: the one in ``<gallery folder>/.uploaded``
and the one in the central store.

It starts from ``QueueManager.start_background_jobs()`` and never from a
constructor. ``dimension_backfill_v1_done`` in the ``settings`` table marks a run
that was not stopped; once it is set the job does nothing.
"""

import enum
import json
import os
from typing import Callable, Dict, List, Optional, Tuple

from src.storage.database import _ConnectionContext
from src.utils.artifact_finder import find_gallery_json_in_dir
from src.utils.logger import log
from src.utils.sampling_utils import read_image_size

MARKER_KEY = "dimension_backfill_v1_done"
BATCH_SIZE = 500


class _Record(enum.Enum):
    UPDATED = "updated"
    UNCHANGED = "unchanged"     # nothing in it needed a size
    FAILED = "failed"           # could not be written: its gallery is retried next run


def backfill_missing_dimensions(store, record_dirs: List[str],
                                should_stop: Callable[[], bool]) -> Tuple[int, int]:
    """Measure the images whose width is 0 and write what was measured.

    ``record_dirs`` holds the central record directories; each gallery's own
    ``.uploaded`` folder is added to them. ``should_stop`` is checked between
    galleries. Returns (rows fixed, record files updated).
    """
    if _marker_is_set(store):
        return 0, 0

    rows_fixed = 0
    records_updated = 0
    galleries_done = 0
    complete = True

    for gallery_fk, path, gallery_id in _galleries_with_zero_width(store):
        if should_stop():
            complete = False
            break
        # One isdir per gallery: a gallery whose folder moved costs nothing
        if not path or not os.path.isdir(path):
            continue
        try:
            fixed, records, record_failed = _backfill_gallery(
                store, gallery_fk, path, gallery_id, record_dirs)
        except Exception as e:
            complete = False
            log(f"Dimension backfill failed for {path}: {e}", level="warning", category="database")
            continue
        records_updated += records
        if record_failed:
            # Its DB rows were left at 0 so the next run finds the gallery again
            complete = False
            continue
        rows_fixed += fixed
        galleries_done += 1

    if complete:
        _set_marker(store)
    log(f"Dimension backfill {'finished' if complete else 'incomplete, will retry at next start'}: "
        f"{rows_fixed} image sizes filled in {galleries_done} galleries, "
        f"{records_updated} record files updated",
        level="info", category="database")
    return rows_fixed, records_updated


def _marker_is_set(store) -> bool:
    with _ConnectionContext(store.db_path) as conn:
        row = conn.execute("SELECT value_text FROM settings WHERE key = ?",
                           (MARKER_KEY,)).fetchone()
    return bool(row and row[0])


def _set_marker(store) -> None:
    def job():
        with _ConnectionContext(store.db_path) as conn:
            conn.execute("INSERT OR REPLACE INTO settings(key, value_text) VALUES(?, ?)",
                         (MARKER_KEY, "1"))
    # Through the store's single writer, like every other write
    store._executor.submit(job).result(timeout=30)


def _galleries_with_zero_width(store) -> List[Tuple[int, str, str]]:
    with _ConnectionContext(store.db_path) as conn:
        rows = conn.execute(
            """
            SELECT g.id, g.path, g.gallery_id FROM galleries g
            WHERE EXISTS (SELECT 1 FROM images i WHERE i.gallery_fk = g.id AND i.width = 0)
            ORDER BY g.id
            """
        ).fetchall()
    return [(int(r[0]), r[1] or "", r[2] or "") for r in rows]


def _zero_width_filenames(store, gallery_fk: int) -> List[str]:
    with _ConnectionContext(store.db_path) as conn:
        rows = conn.execute(
            "SELECT filename FROM images WHERE gallery_fk = ? AND width = 0 ORDER BY filename",
            (gallery_fk,),
        ).fetchall()
    return [r[0] for r in rows]


def _backfill_gallery(store, gallery_fk: int, folder: str, gallery_id: str,
                      record_dirs: List[str]) -> Tuple[int, int, bool]:
    """Returns (rows fixed, records updated, a record could not be written)."""
    measured: Dict[str, Tuple[int, int]] = {}
    for filename in _zero_width_filenames(store, gallery_fk):
        width, height = read_image_size(os.path.join(folder, filename))
        if width > 0 and height > 0:
            measured[filename] = (width, height)
    if not measured:
        return 0, 0, False

    # Record files first. If the run dies after this, the DB rows are still 0
    # and the next run finishes the DB; the other order would leave a record at
    # 0 with nothing left to find it. The same holds when a record can't be
    # written: the DB rows stay at 0, so DB and records never disagree for good.
    records_updated = 0
    record_failed = False
    for record_path in _record_copies(folder, gallery_id, record_dirs):
        result = _update_record(record_path, measured)
        if result is _Record.UPDATED:
            records_updated += 1
        elif result is _Record.FAILED:
            record_failed = True
    if record_failed:
        return 0, records_updated, True

    items = list(measured.items())
    rows_fixed = 0
    for start in range(0, len(items), BATCH_SIZE):
        batch = {name: (w, h, 0) for name, (w, h) in items[start:start + BATCH_SIZE]}
        rows_fixed += store.fill_missing_image_sizes(gallery_fk, batch)
    return rows_fixed, records_updated, False


def _record_copies(folder: str, gallery_id: str, record_dirs: List[str]) -> List[str]:
    """Both copies of a gallery's record: ``.uploaded`` and the central store."""
    found: List[str] = []
    seen = set()
    for directory in [os.path.join(folder, ".uploaded"), *record_dirs]:
        for path in find_gallery_json_in_dir(directory, gallery_id):
            key = os.path.normcase(os.path.abspath(path))
            if key not in seen:
                seen.add(key)
                found.append(path)
    return found


def _update_record(path: str, measured: Dict[str, Tuple[int, int]]) -> _Record:
    """Fill the 0 widths and heights of one record file."""
    tmp_path: Optional[str] = None
    try:
        mtime_before = os.stat(path).st_mtime_ns
        with open(path, encoding="utf-8") as f:
            record = json.load(f)
        by_name = {name.lower(): size for name, size in measured.items()}
        changed = False
        for entry in record.get("images") or []:
            size = by_name.get((entry.get("original_filename") or "").lower())
            if not size:
                continue
            if not entry.get("width"):
                entry["width"] = size[0]
                changed = True
            if not entry.get("height"):
                entry["height"] = size[1]
                changed = True
        if not changed:
            return _Record.UNCHANGED

        tmp_path = f"{path}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        # A template regeneration rewrote it since we read it: leave it be
        if os.stat(path).st_mtime_ns != mtime_before:
            log(f"Dimension backfill: {path} changed while it was read, skipped",
                level="info", category="database")
            return _Record.FAILED
        os.replace(tmp_path, path)
        tmp_path = None
        return _Record.UPDATED
    except (OSError, ValueError, AttributeError) as e:
        log(f"Dimension backfill: skipped record {path}: {e}", level="warning", category="database")
        return _Record.FAILED
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
