"""One-time backfill of image sizes in pixels, measured where the files still exist.

A bug left width and height at 0 for most uploaded images. This job lists the
galleries that have such rows, skips those whose folder is gone (one
``os.path.isdir`` each, so it never stats thousands of missing files), reads
the sizes from the image headers and writes them to the database.

It writes no record file. Each gallery it changed is handed to ``regenerate``
(``ArtifactHandler.queue_regeneration``), whose regeneration copies the sizes
from the database into the gallery's record files. It doesn't wait for that or
retry it: a regeneration that fails is logged, and the next regeneration of the
gallery writes the sizes, since the database already holds them.

It starts from ``QueueManager.start_background_jobs()`` and never from a
constructor. ``dimension_backfill_v1_done`` in the ``settings`` table marks a run
that was not stopped; once it is set the job does nothing.
"""

import os
from typing import Callable, Dict, List, Optional, Tuple

from src.storage.database import _ConnectionContext
from src.utils.logger import log
from src.utils.sampling_utils import read_image_size

MARKER_KEY = "dimension_backfill_v1_done"
BATCH_SIZE = 500


def backfill_missing_dimensions(store, regenerate: Optional[Callable[[str], None]],
                                should_stop: Callable[[], bool]) -> int:
    """Measure the images whose width is 0 and write what was measured to the DB.

    ``regenerate`` is called with the path of each gallery whose rows changed.
    ``should_stop`` is checked between galleries. Returns the rows fixed.
    """
    if _marker_is_set(store):
        return 0

    rows_fixed = 0
    galleries_done = 0
    complete = True

    for gallery_fk, path in _galleries_with_zero_width(store):
        if should_stop():
            complete = False
            break
        # One isdir per gallery: a gallery whose folder moved costs nothing
        if not path or not os.path.isdir(path):
            continue
        try:
            fixed = _backfill_gallery(store, gallery_fk, path)
        except Exception as e:
            complete = False
            log(f"Dimension backfill failed for {path}: {e}", level="warning", category="database")
            continue
        if not fixed:
            continue
        rows_fixed += fixed
        galleries_done += 1
        if regenerate is not None:
            try:
                regenerate(path)
            except Exception as e:
                log(f"Dimension backfill: regeneration of {path} not queued: {e}",
                    level="warning", category="database")

    if complete:
        _set_marker(store)
    log(f"Dimension backfill {'finished' if complete else 'incomplete, will retry at next start'}: "
        f"{rows_fixed} image sizes filled in {galleries_done} galleries",
        level="info", category="database")
    return rows_fixed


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


def _galleries_with_zero_width(store) -> List[Tuple[int, str]]:
    with _ConnectionContext(store.db_path) as conn:
        rows = conn.execute(
            """
            SELECT g.id, g.path FROM galleries g
            WHERE EXISTS (SELECT 1 FROM images i WHERE i.gallery_fk = g.id AND i.width = 0)
            ORDER BY g.id
            """
        ).fetchall()
    return [(int(r[0]), r[1] or "") for r in rows]


def _zero_width_filenames(store, gallery_fk: int) -> List[str]:
    with _ConnectionContext(store.db_path) as conn:
        rows = conn.execute(
            "SELECT filename FROM images WHERE gallery_fk = ? AND width = 0 ORDER BY filename",
            (gallery_fk,),
        ).fetchall()
    return [r[0] for r in rows]


def _backfill_gallery(store, gallery_fk: int, folder: str) -> int:
    """Measure one gallery's zero-width images and write them. Returns rows fixed."""
    measured: Dict[str, Tuple[int, int]] = {}
    for filename in _zero_width_filenames(store, gallery_fk):
        width, height = read_image_size(os.path.join(folder, filename))
        if width > 0 and height > 0:
            measured[filename] = (width, height)

    items = list(measured.items())
    rows_fixed = 0
    for start in range(0, len(items), BATCH_SIZE):
        batch = {name: (w, h, 0) for name, (w, h) in items[start:start + BATCH_SIZE]}
        rows_fixed += store.fill_missing_image_sizes(gallery_fk, batch)
    return rows_fixed
