"""
Loading keeps each gallery's database number.

Galleries now take their number from the database when they're added
(see test_gallery_number_from_database.py), so there's no in-memory counter
to keep ahead of orphaned rows any more. What remains to check here: a
loaded gallery has its row's id, and orphaned rows (non-completed galleries
whose folders are gone) aren't loaded.
"""

import os
import tempfile
import time

import pytest
from unittest.mock import Mock, patch

from src.storage.queue_manager import QueueManager
from src.storage.database import QueueStore
from src.core.constants import QUEUE_STATE_READY


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_db():
    """Create a temporary test database."""
    fd, path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture
def queue_store(temp_db):
    """Create a QueueStore instance with temporary database."""
    store = QueueStore(db_path=temp_db)
    yield store
    if hasattr(store, '_executor'):
        store._executor.shutdown(wait=True)


@pytest.fixture
def existing_dir(tmp_path):
    """Create a real directory that os.path.exists will find."""
    d = tmp_path / "existing_gallery"
    d.mkdir()
    return str(d)


@pytest.fixture
def mock_store(existing_dir):
    """Mock QueueStore returning data that simulates orphaned rows.

    Row layout:
      id=5  path=/gone/orphan   status=ready   <- path does NOT exist (orphan)
      id=3  path=<existing_dir> status=ready   <- path exists (loaded)

    """
    store = Mock()
    store.load_all_items.return_value = [
        {
            'db_id': 5,
            'path': '/gone/orphan_gallery',
            'name': 'Orphan',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main',
            'insertion_order': 2,
        },
        {
            'db_id': 3,
            'path': existing_dir,
            'name': 'Valid',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main',
            'insertion_order': 1,
        },
    ]
    store.bulk_upsert.return_value = None
    store.bulk_upsert_async.return_value = None
    store.delete_by_paths.return_value = 1
    store.update_item_custom_field.return_value = True
    store.migrate_from_qsettings_if_needed.return_value = None
    return store


@pytest.fixture
def queue_manager(mock_store):
    """Create QueueManager with the mock_store wired in."""
    import queue as _q

    with patch('src.storage.queue_manager.QueueStore', return_value=mock_store):
        with patch('src.storage.queue_manager.QSettings'):
            manager = QueueManager()
            yield manager
            # Cleanup
            manager._scan_worker_running = False
            try:
                manager._scan_queue.put(None, timeout=0.1)
            except (_q.Full, AttributeError):
                pass
            if manager._scan_worker and manager._scan_worker.is_alive():
                manager._scan_worker.join(timeout=3.0)


# ---------------------------------------------------------------------------
# QueueManager tests
# ---------------------------------------------------------------------------

class TestLoadedNumbers:
    """Loaded galleries keep their database numbers; orphans are skipped."""

    def test_loaded_item_has_correct_id(self, queue_manager, existing_dir):
        """Only the non-orphan item (id=3) should be loaded into memory."""
        assert len(queue_manager.items) == 1
        loaded_item = queue_manager.items[existing_dir]
        assert loaded_item.db_id == 3
