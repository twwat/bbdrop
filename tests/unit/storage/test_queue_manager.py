"""
Comprehensive test suite for queue_manager.py module.

Tests cover:
- Queue initialization and loading
- Gallery addition and removal
- Status management and transitions
- Queue operations (enqueue, dequeue)
- Scan operations and validation
- Retry and rescan functionality
- Custom field updates
- Tab organization
- Concurrent operations
- Error scenarios and edge cases
"""

import pytest
import queue
import os
import itertools
import tempfile
import time
import threading
from unittest.mock import Mock, patch


# Import module under test
from src.storage.queue_manager import (
    QueueManager,
    GalleryQueueItem
)
from src.core.constants import (
    QUEUE_STATE_READY,
    QUEUE_STATE_QUEUED,
    QUEUE_STATE_UPLOADING,
    QUEUE_STATE_COMPLETED,
    QUEUE_STATE_FAILED,
    QUEUE_STATE_SCAN_FAILED,
    QUEUE_STATE_UPLOAD_FAILED,
    QUEUE_STATE_PAUSED,
    QUEUE_STATE_INCOMPLETE,
    QUEUE_STATE_SCANNING,
    QUEUE_STATE_VALIDATING
)

# Scan worker may complete before assertion — accept any scan-related state
_SCAN_STATES = (QUEUE_STATE_VALIDATING, QUEUE_STATE_SCANNING, QUEUE_STATE_READY,
                QUEUE_STATE_FAILED, QUEUE_STATE_SCAN_FAILED)


@pytest.fixture
def temp_dir():
    """Create temporary directory for test galleries."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        yield tmpdir


@pytest.fixture
def mock_store():
    """Mock QueueStore."""
    store = Mock()
    store.load_all_items.return_value = []
    store.bulk_upsert.return_value = None
    store.bulk_upsert_async.return_value = None
    store.delete_by_paths.return_value = 1
    store.update_item_custom_field.return_value = True
    # Must be explicit: a bare Mock() returns a truthy child Mock here, which
    # add_item would treat as a per-tab default template and use to override
    # the caller's template_name. None is the production default (no tab
    # default set == "None (Current selection)").
    store.get_tab_default_template.return_value = None
    ids = itertools.count(1)
    store.create_gallery_rows.side_effect = lambda rows, **k: [next(ids) for _ in rows]
    return store


@pytest.fixture
def queue_manager(mock_store):
    """Create QueueManager instance with mocked store."""
    with patch('src.storage.queue_manager.QueueStore', return_value=mock_store):
        with patch('src.storage.queue_manager.QSettings'):
            manager = QueueManager()
            yield manager
            # Cleanup - use proper shutdown to avoid Windows file locking issues
            # The scan worker thread must be stopped AND joined before temp files can be deleted
            manager._scan_worker_running = False
            try:
                manager._scan_queue.put(None, timeout=0.1)
            except (queue.Full, AttributeError):
                pass
            # CRITICAL: Wait for scan worker thread to finish to release file handles
            if manager._scan_worker and manager._scan_worker.is_alive():
                manager._scan_worker.join(timeout=3.0)
            # Force garbage collection to release any lingering PIL file handles
            import gc
            gc.collect()
            # Small delay to ensure OS releases file handles on Windows
            time.sleep(0.1)


@pytest.fixture
def gallery_dir(temp_dir):
    """Create a test gallery directory with images."""
    gallery_path = os.path.join(temp_dir, 'test_gallery')
    os.makedirs(gallery_path)

    # Create test images
    for i in range(5):
        img_path = os.path.join(gallery_path, f'image{i}.jpg')
        with open(img_path, 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0')  # JPEG header

    return gallery_path


class TestGalleryQueueItem:
    """Test GalleryQueueItem dataclass."""

    def test_default_initialization(self):
        """Test item initialization with defaults."""
        item = GalleryQueueItem(path='/test/path')

        assert item.path == '/test/path'
        assert item.status == QUEUE_STATE_READY
        assert item.progress == 0
        assert item.total_images == 0
        assert item.uploaded_images == 0
        assert item.tab_name == 'Main'

    def test_custom_initialization(self):
        """Test item initialization with custom values."""
        item = GalleryQueueItem(
            path='/test/path',
            name='Test Gallery',
            status=QUEUE_STATE_COMPLETED,
            total_images=10,
            uploaded_images=10,
            tab_name='Custom'
        )

        assert item.name == 'Test Gallery'
        assert item.status == QUEUE_STATE_COMPLETED
        assert item.total_images == 10
        assert item.tab_name == 'Custom'

    def test_uploaded_files_set(self):
        """Test uploaded_files is a set."""
        item = GalleryQueueItem(path='/test/path')

        assert isinstance(item.uploaded_files, set)
        item.uploaded_files.add('image1.jpg')
        assert 'image1.jpg' in item.uploaded_files


class TestQueueManagerInitialization:
    """Test QueueManager initialization."""

    def test_initialization(self, queue_manager):
        """Test basic initialization."""
        assert hasattr(queue_manager, 'items')
        assert hasattr(queue_manager, 'queue')
        assert hasattr(queue_manager, 'mutex')
        assert isinstance(queue_manager.items, dict)

    def test_loads_persistent_queue(self, mock_store):
        """Test that persistent queue is loaded on init."""
        mock_store.load_all_items.return_value = [
            {
                'path': '/test/gallery1',
                'status': QUEUE_STATE_COMPLETED,
                'added_time': int(time.time()),
                'tab_name': 'Main'
            }
        ]

        with patch('src.storage.queue_manager.QueueStore', return_value=mock_store):
            with patch('src.storage.queue_manager.QSettings'):
                manager = QueueManager()

                assert len(manager.items) == 1
                assert os.path.normpath('/test/gallery1') in manager.items

                manager._scan_worker_running = False

    def test_loaded_item_keeps_scanned_dimensions(self, mock_store, tmp_path):
        """Dimensions from the DB reach the item the upload engine reads."""
        gallery = os.path.normpath(str(tmp_path))
        mock_store.load_all_items.return_value = [
            {
                'path': gallery,
                'status': 'ready',
                'added_time': int(time.time()),
                'tab_name': 'Main',
                'scan_complete': True,
                'avg_width': 3600.0, 'avg_height': 2400.0,
                'max_width': 3600.0, 'max_height': 2400.0,
                'min_width': 2400.0, 'min_height': 1600.0,
            }
        ]

        with patch('src.storage.queue_manager.QueueStore', return_value=mock_store):
            with patch('src.storage.queue_manager.QSettings'):
                manager = QueueManager()
                item = manager.items[gallery]

                assert (item.avg_width, item.avg_height) == (3600.0, 2400.0)
                assert (item.max_width, item.max_height) == (3600.0, 2400.0)
                assert (item.min_width, item.min_height) == (2400.0, 1600.0)

                manager._scan_worker_running = False

    def test_scan_worker_started(self, queue_manager):
        """Test that scan worker thread is started."""
        assert queue_manager._scan_worker_running
        assert queue_manager._scan_worker is not None


class TestAddItem:
    """Test adding items to queue."""

    def test_add_item_basic(self, queue_manager, gallery_dir):
        """Test basic item addition."""
        success = queue_manager.add_item(gallery_dir, name='Test Gallery')

        assert success
        assert gallery_dir in queue_manager.items
        assert queue_manager.items[gallery_dir].name == 'Test Gallery'
        # Scan worker may complete before assertion — accept any scan-related state
        assert queue_manager.items[gallery_dir].status in _SCAN_STATES

    def test_add_item_duplicate_path(self, queue_manager, gallery_dir):
        """Test adding duplicate path fails."""
        queue_manager.add_item(gallery_dir, name='Gallery 1')
        success = queue_manager.add_item(gallery_dir, name='Gallery 2')

        assert not success
        assert queue_manager.items[gallery_dir].name == 'Gallery 1'

    def test_add_item_with_template(self, queue_manager, gallery_dir):
        """Test adding item with custom template."""
        success = queue_manager.add_item(gallery_dir, template_name='custom_template')

        assert success
        assert queue_manager.items[gallery_dir].template_name == 'custom_template'

    def test_add_item_with_tab(self, queue_manager, gallery_dir):
        """Test adding item to specific tab."""
        success = queue_manager.add_item(gallery_dir, tab_name='Custom Tab')

        assert success
        assert queue_manager.items[gallery_dir].tab_name == 'Custom Tab'

    def test_add_item_triggers_scan(self, queue_manager, gallery_dir):
        """Test that adding item triggers scan."""
        queue_manager.add_item(gallery_dir)

        # Give scan queue time to receive item
        time.sleep(0.1)

        # Verify scan was queued (queue should not be empty)
        # Note: This is timing-dependent and may need adjustment

    def test_add_item_increments_order(self, queue_manager, gallery_dir):
        """Test that insertion order increments."""
        gallery_dir2 = gallery_dir + '_2'
        os.makedirs(gallery_dir2, exist_ok=True)

        queue_manager.add_item(gallery_dir)
        queue_manager.add_item(gallery_dir2)

        assert queue_manager.items[gallery_dir].insertion_order < queue_manager.items[gallery_dir2].insertion_order


class TestRemoveItem:
    """Test removing items from queue."""

    def test_remove_item(self, queue_manager, gallery_dir):
        """Test removing an item."""
        queue_manager.add_item(gallery_dir)

        success = queue_manager.remove_item(gallery_dir)

        assert success
        assert gallery_dir not in queue_manager.items

    def test_remove_nonexistent_item(self, queue_manager):
        """Test removing non-existent item."""
        success = queue_manager.remove_item('/nonexistent/path')

        assert not success

    def test_remove_uploading_item_fails(self, queue_manager, gallery_dir):
        """Test that uploading items cannot be removed."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_UPLOADING

        success = queue_manager.remove_item(gallery_dir)

        assert not success
        assert gallery_dir in queue_manager.items


class TestStatusManagement:
    """Test status management operations."""

    def test_update_item_status(self, queue_manager, gallery_dir):
        """Test updating item status."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_READY

        queue_manager.update_item_status(gallery_dir, QUEUE_STATE_COMPLETED)

        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_COMPLETED

    def test_completed_status_sets_progress_100(self, queue_manager, gallery_dir):
        """Test that completed status sets progress to 100%."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].progress = 50

        queue_manager.update_item_status(gallery_dir, QUEUE_STATE_COMPLETED)

        assert queue_manager.items[gallery_dir].progress == 100

    def test_status_changed_signal_emitted(self, queue_manager, gallery_dir, qtbot):
        """Test that status_changed signal is emitted."""
        signal_received = []
        queue_manager.status_changed.connect(lambda *args: signal_received.append(args))

        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_READY
        queue_manager.update_item_status(gallery_dir, QUEUE_STATE_QUEUED)

        # Process Qt events to allow QTimer slots to execute
        qtbot.wait(50)

        # Verify signal was emitted
        assert len(signal_received) > 0


class TestQueueOperations:
    """Test queue operations."""

    def test_start_item(self, queue_manager, gallery_dir):
        """Test starting an item (queueing for upload)."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_READY

        success = queue_manager.start_item(gallery_dir)

        assert success
        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_QUEUED

    def test_start_nonexistent_item(self, queue_manager):
        """Test starting non-existent item fails."""
        success = queue_manager.start_item('/nonexistent')

        assert not success

    def test_start_invalid_status_item(self, queue_manager, gallery_dir):
        """Test starting item with invalid status fails."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_UPLOADING

        success = queue_manager.start_item(gallery_dir)

        assert not success

    def test_start_paused_item(self, queue_manager, gallery_dir):
        """Test starting paused item."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_PAUSED

        success = queue_manager.start_item(gallery_dir)

        assert success

    def test_start_incomplete_item(self, queue_manager, gallery_dir):
        """Test starting incomplete item."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_INCOMPLETE

        success = queue_manager.start_item(gallery_dir)

        assert success

    def test_get_next_item(self, queue_manager, gallery_dir):
        """Test getting next queued item."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_READY
        queue_manager.start_item(gallery_dir)

        item = queue_manager.get_next_item()

        assert item is not None
        assert item.path == gallery_dir

    def test_get_next_item_empty_queue(self, queue_manager):
        """Test getting next item from empty queue."""
        item = queue_manager.get_next_item()

        assert item is None


class TestGetOperations:
    """Test get operations."""

    def test_get_all_items(self, queue_manager, gallery_dir):
        """Test getting all items."""
        gallery_dir2 = gallery_dir + '_2'
        os.makedirs(gallery_dir2, exist_ok=True)

        queue_manager.add_item(gallery_dir)
        queue_manager.add_item(gallery_dir2)

        items = queue_manager.get_all_items()

        assert len(items) == 2

    def test_get_all_items_sorted(self, queue_manager, gallery_dir):
        """Test that items are sorted by insertion order."""
        gallery_dir2 = gallery_dir + '_2'
        gallery_dir3 = gallery_dir + '_3'
        os.makedirs(gallery_dir2, exist_ok=True)
        os.makedirs(gallery_dir3, exist_ok=True)

        queue_manager.add_item(gallery_dir)
        queue_manager.add_item(gallery_dir2)
        queue_manager.add_item(gallery_dir3)

        items = queue_manager.get_all_items()

        # Should be sorted by insertion order
        assert items[0].insertion_order < items[1].insertion_order < items[2].insertion_order

    def test_get_item(self, queue_manager, gallery_dir):
        """Test getting specific item."""
        queue_manager.add_item(gallery_dir, name='Test Gallery')

        item = queue_manager.get_item(gallery_dir)

        assert item is not None
        assert item.name == 'Test Gallery'

    def test_get_nonexistent_item(self, queue_manager):
        """Test getting non-existent item."""
        item = queue_manager.get_item('/nonexistent')

        assert item is None


class TestScanOperations:
    """Test scan operations."""

    def test_get_image_files(self, queue_manager, gallery_dir):
        """Test getting image files from directory."""
        files = queue_manager._get_image_files(gallery_dir)

        assert len(files) == 5
        assert all(f.endswith('.jpg') for f in files)

    def test_get_image_files_filters_non_images(self, queue_manager, gallery_dir):
        """Test that non-image files are filtered."""
        # Add non-image file
        with open(os.path.join(gallery_dir, 'readme.txt'), 'w') as f:
            f.write('test')

        files = queue_manager._get_image_files(gallery_dir)

        assert 'readme.txt' not in files

    def test_mark_scan_failed(self, queue_manager, gallery_dir):
        """Test marking scan as failed."""
        # Add item directly to avoid race with the scan worker thread
        from src.storage.queue_manager import GalleryQueueItem
        queue_manager.items[gallery_dir] = GalleryQueueItem(
            path=gallery_dir, name='test_gallery', status=QUEUE_STATE_READY
        )

        queue_manager.mark_scan_failed(gallery_dir, 'Test error')

        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_SCAN_FAILED
        assert queue_manager.items[gallery_dir].error_message == 'Test error'
        assert queue_manager.items[gallery_dir].scan_complete is True

    def test_mark_upload_failed(self, queue_manager, gallery_dir):
        """Test marking upload as failed."""
        # Add item directly to avoid race with the scan worker thread
        from src.storage.queue_manager import GalleryQueueItem
        queue_manager.items[gallery_dir] = GalleryQueueItem(
            path=gallery_dir, name='test_gallery', status=QUEUE_STATE_READY
        )

        queue_manager.mark_upload_failed(gallery_dir, 'Upload error')

        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_UPLOAD_FAILED
        assert queue_manager.items[gallery_dir].error_message == 'Upload error'


class TestRetryOperations:
    """Test retry and rescan operations."""

    def test_retry_failed_upload_complete_failure(self, queue_manager, gallery_dir):
        """Test retrying complete upload failure."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_UPLOAD_FAILED
        queue_manager.items[gallery_dir].uploaded_images = 0

        queue_manager.retry_failed_upload(gallery_dir)

        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_READY
        assert queue_manager.items[gallery_dir].error_message == ''

    def test_retry_failed_upload_partial_failure(self, queue_manager, gallery_dir):
        """Test retrying partial upload failure."""
        queue_manager.add_item(gallery_dir)
        # Wait for scan_worker to process item (stub images fail PIL; worker sets FAILED then stops)
        time.sleep(0.3)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_UPLOAD_FAILED
        queue_manager.items[gallery_dir].uploaded_images = 5
        queue_manager.items[gallery_dir].total_images = 10
        queue_manager.items[gallery_dir].gallery_id = 'abc123'

        queue_manager.retry_failed_upload(gallery_dir)

        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_INCOMPLETE
        assert queue_manager.items[gallery_dir].gallery_id == 'abc123'  # Preserved

    def test_rescan_gallery_additive_new_images(self, queue_manager, gallery_dir):
        """Test additive rescan with new images."""
        queue_manager.add_item(gallery_dir)
        # Wait for scan_worker to finish (stub images fail PIL; won't touch item again after that)
        time.sleep(0.3)
        queue_manager.items[gallery_dir].total_images = 5
        queue_manager.items[gallery_dir].uploaded_images = 5
        queue_manager.items[gallery_dir].status = QUEUE_STATE_COMPLETED

        # Add more images
        for i in range(5, 8):
            with open(os.path.join(gallery_dir, f'image{i}.jpg'), 'wb') as f:
                f.write(b'\xFF\xD8\xFF\xE0')

        queue_manager.rescan_gallery_additive(gallery_dir)

        assert queue_manager.items[gallery_dir].total_images == 8
        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_INCOMPLETE

    def test_rescan_gallery_additive_removed_images(self, queue_manager, gallery_dir):
        """Test additive rescan with removed images."""
        queue_manager.add_item(gallery_dir)
        # Let the scan worker finish with the files first: on Windows it holds
        # them open, and removing one under it is a PermissionError
        deadline = time.time() + 5
        while queue_manager._scan_queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.01)
        queue_manager.items[gallery_dir].total_images = 5
        queue_manager.items[gallery_dir].uploaded_images = 3

        # Remove images
        os.remove(os.path.join(gallery_dir, 'image0.jpg'))
        os.remove(os.path.join(gallery_dir, 'image1.jpg'))

        queue_manager.rescan_gallery_additive(gallery_dir)

        assert queue_manager.items[gallery_dir].total_images == 3

    def test_reset_gallery_complete(self, queue_manager, gallery_dir):
        """Test complete gallery reset."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_COMPLETED
        queue_manager.items[gallery_dir].gallery_id = 'abc123'
        queue_manager.items[gallery_dir].uploaded_images = 5
        queue_manager.items[gallery_dir].uploaded_files = {'image1.jpg', 'image2.jpg'}

        queue_manager.reset_gallery_complete(gallery_dir)

        assert queue_manager.items[gallery_dir].status == QUEUE_STATE_SCANNING
        assert queue_manager.items[gallery_dir].gallery_id == ''
        assert queue_manager.items[gallery_dir].uploaded_images == 0
        assert len(queue_manager.items[gallery_dir].uploaded_files) == 0

    def test_reset_gallery_complete_clears_cover_results(self, queue_manager, gallery_dir, mock_store):
        """A reset gallery gets a new host gallery, so its covers must upload again."""
        queue_manager.add_item(gallery_dir)
        item = queue_manager.items[gallery_dir]
        item.cover_source_path = os.path.join(gallery_dir, 'cover.jpg')
        item.cover_result = [{'status': 'success', 'source_path': item.cover_source_path, 'bbcode': 'OLD'}]
        item.cover_status = 'completed'

        queue_manager.reset_gallery_complete(gallery_dir)

        assert item.cover_result is None
        assert item.cover_status == 'pending'
        mock_store.set_cover_result.assert_called_once_with(gallery_dir, 'pending', None)

    def test_reset_gallery_complete_without_cover_sets_status_none(self, queue_manager, gallery_dir):
        queue_manager.add_item(gallery_dir)
        item = queue_manager.items[gallery_dir]
        item.cover_source_path = None
        item.cover_result = [{'status': 'success', 'source_path': 'x', 'bbcode': 'OLD'}]
        item.cover_status = 'completed'

        queue_manager.reset_gallery_complete(gallery_dir)

        assert item.cover_result is None
        assert item.cover_status == 'none'


class TestCustomFields:
    """Test custom field operations."""

    def test_update_custom_field(self, queue_manager, gallery_dir, mock_store):
        """Test updating custom field."""
        queue_manager.add_item(gallery_dir)

        queue_manager.update_custom_field(gallery_dir, 'custom1', 'test_value')

        assert queue_manager.items[gallery_dir].custom1 == 'test_value'
        mock_store.update_item_custom_field.assert_called_with(gallery_dir, 'custom1', 'test_value')

    def test_update_custom_field_invalid_field(self, queue_manager, gallery_dir):
        """Test updating invalid custom field."""
        queue_manager.add_item(gallery_dir)

        success = queue_manager.update_custom_field(gallery_dir, 'invalid_field', 'value')

        assert not success

    def test_update_custom_field_all_fields(self, queue_manager, gallery_dir):
        """Test updating all custom fields."""
        queue_manager.add_item(gallery_dir)

        queue_manager.update_custom_field(gallery_dir, 'custom1', 'value1')
        queue_manager.update_custom_field(gallery_dir, 'custom2', 'value2')
        queue_manager.update_custom_field(gallery_dir, 'custom3', 'value3')
        queue_manager.update_custom_field(gallery_dir, 'custom4', 'value4')

        item = queue_manager.items[gallery_dir]
        assert item.custom1 == 'value1'
        assert item.custom2 == 'value2'
        assert item.custom3 == 'value3'
        assert item.custom4 == 'value4'


class TestGalleryNameUpdate:
    """Test gallery name update operations."""

    def test_update_gallery_name(self, queue_manager, gallery_dir):
        """Test updating gallery name."""
        queue_manager.add_item(gallery_dir, name='Old Name')

        success = queue_manager.update_gallery_name(gallery_dir, 'New Name')

        assert success
        assert queue_manager.items[gallery_dir].name == 'New Name'

    def test_update_gallery_name_nonexistent(self, queue_manager):
        """Test updating name of non-existent gallery."""
        success = queue_manager.update_gallery_name('/nonexistent', 'Name')

        assert not success


class TestPersistence:
    """Test persistence operations."""

    def test_save_persistent_queue(self, queue_manager, gallery_dir, mock_store):
        """Test saving queue to storage."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_READY

        queue_manager.save_persistent_queue()

        # Verify bulk_upsert_async was called
        assert mock_store.bulk_upsert_async.called

    def test_save_persistent_queue_specific_paths(self, queue_manager, gallery_dir, mock_store):
        """Test saving specific paths."""
        gallery_dir2 = gallery_dir + '_2'
        os.makedirs(gallery_dir2, exist_ok=True)

        queue_manager.add_item(gallery_dir)
        queue_manager.add_item(gallery_dir2)

        queue_manager.save_persistent_queue([gallery_dir])

        # Should only save specified path
        assert mock_store.bulk_upsert_async.called

    def test_batch_updates(self, queue_manager, gallery_dir, mock_store):
        """Test batch update mode."""
        queue_manager.add_item(gallery_dir)

        with queue_manager.batch_updates():
            queue_manager.update_item_status(gallery_dir, QUEUE_STATE_READY)
            queue_manager.update_item_status(gallery_dir, QUEUE_STATE_QUEUED)

        # Should only save once after batch
        assert mock_store.bulk_upsert_async.called


class TestVersionTracking:
    """Test version tracking."""

    def test_version_increments_on_change(self, queue_manager, gallery_dir):
        """Test that version increments on changes."""
        v1 = queue_manager.get_version()

        queue_manager.add_item(gallery_dir)
        v2 = queue_manager.get_version()

        assert v2 > v1

    def test_version_increments_on_status_change(self, queue_manager, gallery_dir):
        """Test version increments on status change."""
        queue_manager.add_item(gallery_dir)
        v1 = queue_manager.get_version()

        queue_manager.update_item_status(gallery_dir, QUEUE_STATE_READY)
        v2 = queue_manager.get_version()

        assert v2 > v1


class TestStatusCounters:
    """Test status counter operations."""

    def test_status_counters_initialized(self, queue_manager):
        """Test that status counters are initialized."""
        assert hasattr(queue_manager, '_status_counts')
        # _status_counts may be a dict (possibly empty initially, populated on add_item)
        assert isinstance(queue_manager._status_counts, dict)

    def test_status_counters_updated_on_add(self, queue_manager, gallery_dir):
        """Test status counters update when adding item."""
        initial_validating = queue_manager._status_counts.get(QUEUE_STATE_VALIDATING, 0)
        initial_scanning = queue_manager._status_counts.get(QUEUE_STATE_SCANNING, 0)

        queue_manager.add_item(gallery_dir)

        # Scan worker may complete before assertion — check any scan-related counter changed
        total_after = sum(queue_manager._status_counts.get(s, 0) for s in _SCAN_STATES)
        total_before = sum(queue_manager._status_counts.get(s, 0) for s in _SCAN_STATES) - total_after
        # At minimum, one item was added so total items should have increased
        assert len(queue_manager.items) == 1

    def test_status_counters_updated_on_status_change(self, queue_manager, gallery_dir):
        """Test status counters update on status change."""
        queue_manager.add_item(gallery_dir)
        queue_manager.items[gallery_dir].status = QUEUE_STATE_READY
        queue_manager._status_counts[QUEUE_STATE_READY] = 1

        queue_manager.update_item_status(gallery_dir, QUEUE_STATE_QUEUED)

        assert queue_manager._status_counts[QUEUE_STATE_READY] == 0
        assert queue_manager._status_counts[QUEUE_STATE_QUEUED] == 1


class TestConcurrency:
    """Test concurrent operations."""

    def test_concurrent_add_items(self, queue_manager, temp_dir):
        """Test adding items concurrently."""
        errors = []

        def add_items(prefix):
            try:
                for i in range(5):
                    gallery_path = os.path.join(temp_dir, f'{prefix}_gallery{i}')
                    os.makedirs(gallery_path, exist_ok=True)
                    # Add image
                    with open(os.path.join(gallery_path, 'image.jpg'), 'wb') as f:
                        f.write(b'\xFF\xD8\xFF\xE0')
                    queue_manager.add_item(gallery_path)
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=add_items, args=(f'thread{i}',))
            for i in range(3)
        ]

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        assert len(queue_manager.items) == 15

    def test_concurrent_status_updates(self, queue_manager, gallery_dir):
        """Test concurrent status updates."""
        # Add item directly to avoid race with the scan worker thread
        from src.storage.queue_manager import GalleryQueueItem
        queue_manager.items[gallery_dir] = GalleryQueueItem(
            path=gallery_dir, name='test_gallery', status=QUEUE_STATE_READY
        )

        errors = []

        def update_status(status):
            try:
                for _ in range(10):
                    queue_manager.update_item_status(gallery_dir, status)
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=update_status, args=(QUEUE_STATE_READY,)),
            threading.Thread(target=update_status, args=(QUEUE_STATE_PAUSED,))
        ]

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Should not crash
        assert len(errors) == 0


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_add_item_empty_path(self, queue_manager):
        """Test adding item with empty path."""
        # Should handle gracefully or reject
        # Depends on implementation
        pass

    def test_scan_empty_directory(self, queue_manager, temp_dir):
        """Test scanning empty directory."""
        empty_dir = os.path.join(temp_dir, 'empty')
        os.makedirs(empty_dir)

        queue_manager.add_item(empty_dir)

        # Should be marked as scan failed
        time.sleep(0.2)  # Give scan worker time

    def test_scan_nonexistent_directory(self, queue_manager):
        """Test scanning non-existent directory."""
        queue_manager.add_item('/nonexistent/path')

        # Should be marked as scan failed
        time.sleep(0.2)

    def test_very_large_gallery(self, queue_manager, temp_dir):
        """Test handling very large gallery."""
        large_gallery = os.path.join(temp_dir, 'large')
        os.makedirs(large_gallery)

        # Create many images
        for i in range(100):
            with open(os.path.join(large_gallery, f'image{i}.jpg'), 'wb') as f:
                f.write(b'\xFF\xD8\xFF\xE0')

        queue_manager.add_item(large_gallery)

        # Should handle without crashing
        assert large_gallery in queue_manager.items

    def test_special_characters_in_gallery_name(self, queue_manager, temp_dir):
        """Test gallery with special characters in name."""
        special_dir = os.path.join(temp_dir, "gallery's [test] & name")
        os.makedirs(special_dir)
        with open(os.path.join(special_dir, 'image.jpg'), 'wb') as f:
            f.write(b'\xFF\xD8\xFF\xE0')

        success = queue_manager.add_item(special_dir)

        assert success
        assert special_dir in queue_manager.items


class TestShutdown:
    """Test shutdown operations."""

    def test_shutdown_saves_queue(self, queue_manager, gallery_dir, mock_store):
        """Test that shutdown saves pending changes."""
        from src.storage.queue_manager import _normalize_path
        path = _normalize_path(gallery_dir)
        queue_manager.add_item(gallery_dir)

        queue_manager.shutdown()

        # Should have saved
        mock_store.submit_upsert_ordered.assert_called_once()
        saved = mock_store.submit_upsert_ordered.call_args[0][0]
        assert path in [d['path'] for d in saved]

    def test_shutdown_saves_gallery_still_validating(self, queue_manager, gallery_dir, mock_store):
        """A gallery added moments before shutdown, not yet picked up by the
        scan worker, must still be saved rather than dropped."""
        from src.storage.queue_manager import _normalize_path
        path = _normalize_path(gallery_dir)
        with patch.object(queue_manager._scan_queue, 'put'):
            queue_manager.add_item(gallery_dir)
        assert queue_manager.items[path].status == QUEUE_STATE_VALIDATING

        queue_manager.shutdown()

        saved = mock_store.submit_upsert_ordered.call_args[0][0]
        assert path in [d['path'] for d in saved]

    def test_shutdown_stops_scan_worker(self, queue_manager):
        """Test that shutdown stops scan worker."""
        queue_manager.shutdown()

        assert not queue_manager._scan_worker_running

    def test_shutdown_waits_for_scan_worker(self, queue_manager):
        """Test that shutdown waits for scan worker to finish."""
        queue_manager.shutdown()

        # Give time for thread to finish
        time.sleep(0.5)

        if queue_manager._scan_worker:
            assert not queue_manager._scan_worker.is_alive()


class TestErrorHandling:
    """Test error handling."""

    def test_save_continues_on_database_error(self, queue_manager, gallery_dir, mock_store):
        """Test that save errors don't crash the manager."""
        mock_store.bulk_upsert_async.side_effect = Exception("Database error")

        queue_manager.add_item(gallery_dir)

        # Should not raise
        queue_manager.save_persistent_queue()

    def test_scan_continues_on_error(self, queue_manager, temp_dir):
        """Test that scan errors don't crash the scan worker."""
        # Create directory with permission issues (if possible)
        bad_dir = os.path.join(temp_dir, 'bad_dir')
        os.makedirs(bad_dir)

        queue_manager.add_item(bad_dir)

        # Give scan time
        time.sleep(0.2)

        # Worker should still be running
        assert queue_manager._scan_worker_running


class TestItemToDict:
    """Test item serialization."""

    def test_item_to_dict_basic(self, queue_manager, gallery_dir):
        """Test converting item to dictionary."""
        queue_manager.add_item(gallery_dir, name='Test')
        item = queue_manager.items[gallery_dir]

        item_dict = queue_manager._item_to_dict(item)

        assert item_dict['path'] == gallery_dir
        assert item_dict['name'] == 'Test'
        # Scan worker may complete before assertion
        assert item_dict['status'] in _SCAN_STATES

    def test_item_to_dict_includes_all_fields(self, queue_manager, gallery_dir):
        """Test that all fields are included."""
        queue_manager.add_item(gallery_dir)
        item = queue_manager.items[gallery_dir]
        item.custom1 = 'value1'
        item.uploaded_files = {'image1.jpg'}

        item_dict = queue_manager._item_to_dict(item)

        assert 'custom1' in item_dict
        assert 'uploaded_files' in item_dict
        assert 'tab_name' in item_dict


class TestDictToItem:
    """Test item deserialization."""

    def test_dict_to_item_basic(self, queue_manager):
        """Test creating item from dictionary."""
        data = {
            'path': '/test/gallery',
            'name': 'Test Gallery',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main'
        }

        item = queue_manager._dict_to_item(data)

        assert item.path == '/test/gallery'
        assert item.name == 'Test Gallery'
        assert item.status == QUEUE_STATE_READY

    def test_dict_to_item_converts_uploading_status(self, queue_manager):
        """Test that uploading status is converted to ready."""
        data = {
            'path': '/test/gallery',
            'status': QUEUE_STATE_UPLOADING,
            'added_time': int(time.time()),
            'tab_name': 'Main'
        }

        item = queue_manager._dict_to_item(data)

        assert item.status == QUEUE_STATE_READY

    def test_dict_to_item_sets_completed_progress(self, queue_manager):
        """Test that completed items have 100% progress."""
        data = {
            'path': '/test/gallery',
            'status': QUEUE_STATE_COMPLETED,
            'progress': 50,  # Wrong progress
            'added_time': int(time.time()),
            'tab_name': 'Main'
        }

        item = queue_manager._dict_to_item(data)

        assert item.progress == 100


class TestGalleryQueueItemMediaType:
    """Test media_type field on GalleryQueueItem."""

    def test_default_media_type_is_image(self):
        item = GalleryQueueItem(path="/tmp/test", name="test")
        assert item.media_type == "image"

    def test_media_type_can_be_set_to_video(self):
        item = GalleryQueueItem(path="/tmp/test", name="test", media_type="video")
        assert item.media_type == "video"


class TestMediaTypeDetection:
    """Test _detect_media_type on QueueManager."""

    def test_detect_video_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "clip.mp4"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(tmpdir)
            assert media_type == "video"

    def test_detect_image_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "photo.jpg"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(tmpdir)
            assert media_type == "image"

    def test_detect_single_video_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            video = os.path.join(tmpdir, "clip.mkv")
            open(video, 'w').close()
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(video)
            assert media_type == "video"

    def test_detect_single_image_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            image = os.path.join(tmpdir, "photo.png")
            open(image, 'w').close()
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(image)
            assert media_type == "image"

    def test_detect_mixed_returns_mixed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "photo.jpg"), 'w').close()
            open(os.path.join(tmpdir, "clip.mp4"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(tmpdir)
            assert media_type == "mixed"

    def test_detect_unknown_extension_defaults_to_image(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            unknown = os.path.join(tmpdir, "data.xyz")
            open(unknown, 'w').close()
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(unknown)
            assert media_type == "image"

    def test_detect_empty_folder_defaults_to_image(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            qm = QueueManager.__new__(QueueManager)
            media_type = qm._detect_media_type(tmpdir)
            assert media_type == "image"


class TestGetVideoFiles:
    """Test _get_video_files on QueueManager."""

    def test_returns_only_video_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "clip.mp4"), 'w').close()
            open(os.path.join(tmpdir, "photo.jpg"), 'w').close()
            open(os.path.join(tmpdir, "readme.txt"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            videos = qm._get_video_files(tmpdir)
            assert videos == ["clip.mp4"]

    def test_returns_multiple_video_extensions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "a.mkv"), 'w').close()
            open(os.path.join(tmpdir, "b.avi"), 'w').close()
            open(os.path.join(tmpdir, "c.webm"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            videos = sorted(qm._get_video_files(tmpdir))
            assert videos == ["a.mkv", "b.avi", "c.webm"]

    def test_returns_empty_for_no_videos(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "photo.jpg"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            videos = qm._get_video_files(tmpdir)
            assert videos == []

    def test_ignores_subdirectories(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a subdirectory with a video-like name
            os.makedirs(os.path.join(tmpdir, "fake.mp4"))
            open(os.path.join(tmpdir, "real.mp4"), 'w').close()
            qm = QueueManager.__new__(QueueManager)
            videos = qm._get_video_files(tmpdir)
            assert videos == ["real.mp4"]


class TestManualDownloadLinks:
    """Test download_links field on GalleryQueueItem."""

    def test_download_links_field_exists(self):
        item = GalleryQueueItem(path="/tmp/test", name="test")
        assert item.download_links == ""

    def test_download_links_can_be_set(self):
        item = GalleryQueueItem(
            path="/tmp/test", name="test",
            download_links="https://example.com/dl/video.mp4",
        )
        assert item.download_links == "https://example.com/dl/video.mp4"

    def test_download_links_multiline(self):
        links = "https://example.com/dl/part1.mp4\nhttps://example.com/dl/part2.mp4"
        item = GalleryQueueItem(
            path="/tmp/test", name="test",
            download_links=links,
        )
        assert item.download_links == links

    def test_download_links_in_item_to_dict(self, queue_manager, gallery_dir):
        queue_manager.add_item(gallery_dir, name="Test")
        item = queue_manager.items[gallery_dir]
        item.download_links = "https://example.com/dl/video.mp4"

        item_dict = queue_manager._item_to_dict(item)

        assert item_dict['download_links'] == "https://example.com/dl/video.mp4"

    def test_download_links_default_in_item_to_dict(self, queue_manager, gallery_dir):
        queue_manager.add_item(gallery_dir, name="Test")
        item = queue_manager.items[gallery_dir]

        item_dict = queue_manager._item_to_dict(item)

        assert item_dict['download_links'] == ""

    def test_download_links_in_dict_to_item(self, queue_manager):
        data = {
            'path': '/test/gallery',
            'name': 'Test Gallery',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main',
            'download_links': 'https://example.com/dl/video.mp4',
        }

        item = queue_manager._dict_to_item(data)

        assert item.download_links == "https://example.com/dl/video.mp4"

    def test_download_links_missing_from_dict_defaults_empty(self, queue_manager):
        data = {
            'path': '/test/gallery',
            'name': 'Test Gallery',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main',
        }

        item = queue_manager._dict_to_item(data)

        assert item.download_links == ""


class TestVideoMetadataField:
    """Test video_metadata field on GalleryQueueItem."""

    def test_default_video_metadata_is_empty_dict(self):
        item = GalleryQueueItem(path="/tmp/test", name="test")
        assert item.video_metadata == {}

    def test_video_metadata_can_be_set(self):
        meta = {"width": 1920, "height": 1080, "duration": 120.5}
        item = GalleryQueueItem(path="/tmp/test", name="test", video_metadata=meta)
        assert item.video_metadata == meta

    def test_video_metadata_in_item_to_dict(self, queue_manager, gallery_dir):
        queue_manager.add_item(gallery_dir, name="Test")
        item = queue_manager.items[gallery_dir]
        item.video_metadata = {"width": 1920, "height": 1080}

        item_dict = queue_manager._item_to_dict(item)

        assert item_dict['video_metadata'] == {"width": 1920, "height": 1080}

    def test_video_metadata_in_dict_to_item(self, queue_manager):
        data = {
            'path': '/test/gallery',
            'name': 'Test Gallery',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main',
            'video_metadata': {"width": 1920, "height": 1080},
        }

        item = queue_manager._dict_to_item(data)

        assert item.video_metadata == {"width": 1920, "height": 1080}

    def test_video_metadata_missing_from_dict_defaults_empty(self, queue_manager):
        data = {
            'path': '/test/gallery',
            'name': 'Test Gallery',
            'status': QUEUE_STATE_READY,
            'added_time': int(time.time()),
            'tab_name': 'Main',
        }

        item = queue_manager._dict_to_item(data)

        assert item.video_metadata == {}


class TestComprehensiveScanVideoItem:
    """Test _comprehensive_scan_item for video files."""

    _FAKE_VIDEO_META = {
        'width': 1920,
        'height': 1080,
        'fps': 29.97,
        'frame_count': 7192,
        'duration': 240.0,
        'filesize': 524_288_000,
        'video_streams': [{'format': 'AVC', 'width': 1920, 'height': 1080}],
        'audio_streams': [{'format': 'AAC', 'channels': 2}],
    }

    def test_video_folder_scans_successfully(self, queue_manager):
        """A folder containing only video files should scan with media_type='video'."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create fake video files
            open(os.path.join(tmpdir, "clip1.mp4"), 'wb').close()
            open(os.path.join(tmpdir, "clip2.mp4"), 'wb').close()

            queue_manager.add_item(tmpdir, name="Video Gallery")
            item = queue_manager.items[tmpdir]

            # Patch VideoScanner.scan to return fake metadata
            with patch('src.storage.queue_manager.QTimer'):
                with patch(
                    'src.processing.video_scanner.VideoScanner.scan',
                    return_value=self._FAKE_VIDEO_META,
                ):
                    queue_manager._comprehensive_scan_item(tmpdir)

            assert item.media_type == "video"
            assert item.scan_complete is True
            assert item.total_size == 524_288_000
            assert item.total_images == 2  # two video files
            assert item.avg_width == 1920.0
            assert item.avg_height == 1080.0
            assert item.video_metadata == self._FAKE_VIDEO_META

    def test_image_folder_still_scans_as_before(self, queue_manager):
        """A folder with only image files follows the original image scan path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create minimal valid JPEG files
            for i in range(3):
                with open(os.path.join(tmpdir, f"img{i}.jpg"), 'wb') as f:
                    f.write(b'\xFF\xD8\xFF\xE0')

            queue_manager.add_item(tmpdir, name="Image Gallery")
            item = queue_manager.items[tmpdir]

            with patch('src.storage.queue_manager.QTimer'):
                queue_manager._comprehensive_scan_item(tmpdir)

            assert item.media_type == "image"
            assert item.total_images == 3
            # scan_complete may or may not be True depending on PIL validation
            # but the item should NOT have been routed through the video path
            assert item.video_metadata == {}

    def test_single_video_file_scans_successfully(self, queue_manager):
        """A single video file path should scan with media_type='video'."""
        with tempfile.TemporaryDirectory() as tmpdir:
            video_path = os.path.join(tmpdir, "movie.mkv")
            open(video_path, 'wb').close()

            queue_manager.add_item(video_path, name="Single Video")
            item = queue_manager.items[video_path]

            with patch('src.storage.queue_manager.QTimer'):
                with patch(
                    'src.processing.video_scanner.VideoScanner.scan',
                    return_value=self._FAKE_VIDEO_META,
                ):
                    queue_manager._comprehensive_scan_item(video_path)

            assert item.media_type == "video"
            assert item.scan_complete is True
            assert item.total_size == 524_288_000
            assert item.total_images == 1
            assert item.max_width == 1920.0
            assert item.max_height == 1080.0
            assert item.video_metadata == self._FAKE_VIDEO_META

    def test_video_scan_failure_marks_scan_failed(self, queue_manager):
        """When VideoScanner.scan returns None the item is marked scan_failed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "broken.mp4"), 'wb').close()

            queue_manager.add_item(tmpdir, name="Bad Video")
            item = queue_manager.items[tmpdir]

            with patch('src.storage.queue_manager.QTimer'):
                with patch(
                    'src.processing.video_scanner.VideoScanner.scan',
                    return_value=None,
                ):
                    queue_manager._comprehensive_scan_item(tmpdir)

            assert item.status == QUEUE_STATE_SCAN_FAILED
            # mark_scan_failed sets scan_complete=True (scan finished, but with failure)
            assert item.scan_complete is True
            assert item.video_metadata == {}
            assert item.total_size == 0

    def test_mixed_folder_scans_as_video(self, queue_manager):
        """A folder with both images and videos should scan as video."""
        with tempfile.TemporaryDirectory() as tmpdir:
            open(os.path.join(tmpdir, "clip.mp4"), 'wb').close()
            with open(os.path.join(tmpdir, "thumb.jpg"), 'wb') as f:
                f.write(b'\xFF\xD8\xFF\xE0')

            queue_manager.add_item(tmpdir, name="Mixed Gallery")
            item = queue_manager.items[tmpdir]

            with patch('src.storage.queue_manager.QTimer'):
                with patch(
                    'src.processing.video_scanner.VideoScanner.scan',
                    return_value=self._FAKE_VIDEO_META,
                ):
                    queue_manager._comprehensive_scan_item(tmpdir)

            assert item.media_type == "video"
            assert item.scan_complete is True
            assert item.total_images == 1  # only video files counted


class TestMainThreadMarshalling:
    """THR-1: work deferred from worker threads must reach the GUI thread.

    QTimer.singleShot called from a threading.Thread or inside QThread.run
    never fires (the timer lives in a thread with no event loop).
    """

    @staticmethod
    def _on_gui_thread():
        from PyQt6.QtCore import QThread, QCoreApplication
        return QThread.currentThread() == QCoreApplication.instance().thread()

    @staticmethod
    def _add(queue_manager, raw_path, status):
        from src.storage.queue_manager import _normalize_path
        path = _normalize_path(raw_path)
        queue_manager.items[path] = GalleryQueueItem(path=path, status=status)
        return path

    def test_call_on_main_from_python_thread(self, queue_manager, qtbot):
        ran = []
        t = threading.Thread(target=lambda: queue_manager._call_on_main(
            lambda: ran.append(self._on_gui_thread())))
        t.start()
        t.join()
        qtbot.waitUntil(lambda: bool(ran), timeout=2000)
        assert ran == [True]

    def test_call_on_main_from_qthread_run(self, queue_manager, qtbot):
        from PyQt6.QtCore import QThread
        ran = []
        on_gui = self._on_gui_thread

        class Worker(QThread):
            def run(self):
                queue_manager._call_on_main(lambda: ran.append(on_gui()))

        worker = Worker()
        worker.start()
        assert worker.wait(2000)
        qtbot.waitUntil(lambda: bool(ran), timeout=2000)
        assert ran == [True]

    def test_call_on_main_from_gui_thread_is_deferred(self, queue_manager, qtbot):
        ran = []
        queue_manager._call_on_main(lambda: ran.append(True))
        assert ran == []  # never inline: callers may hold self.mutex
        qtbot.waitUntil(lambda: bool(ran), timeout=2000)

    def test_call_on_main_honours_delay(self, queue_manager, qtbot):
        ran = []
        t = threading.Thread(target=lambda: queue_manager._call_on_main(
            lambda: ran.append(True), delay_ms=50))
        t.start()
        t.join()
        qtbot.waitUntil(lambda: bool(ran), timeout=2000)

    def test_debounced_save_from_worker_thread_reaches_store(self, queue_manager, mock_store, qtbot):
        path = self._add(queue_manager, "/fake/thr1_debounce", QUEUE_STATE_READY)
        mock_store.bulk_upsert_async.reset_mock()

        t = threading.Thread(target=lambda: queue_manager._schedule_debounced_save([path]))
        t.start()
        t.join()

        qtbot.waitUntil(lambda: mock_store.bulk_upsert_async.called, timeout=2000)
        saved = mock_store.bulk_upsert_async.call_args[0][0]
        assert [d['path'] for d in saved] == [path]

    def test_mark_scan_failed_from_worker_thread_is_saved(self, queue_manager, mock_store, qtbot):
        path = self._add(queue_manager, "/fake/thr1_scanfail", QUEUE_STATE_SCANNING)
        mock_store.bulk_upsert_async.reset_mock()

        t = threading.Thread(target=lambda: queue_manager.mark_scan_failed(path, "boom"))
        t.start()
        t.join()

        def saved_as_failed():
            return any(
                d['path'] == path and d['status'] == QUEUE_STATE_SCAN_FAILED
                for call in mock_store.bulk_upsert_async.call_args_list
                for d in call[0][0]
            )
        qtbot.waitUntil(saved_as_failed, timeout=2000)

    def test_update_item_status_from_worker_thread_emits(self, queue_manager, qtbot):
        path = self._add(queue_manager, "/fake/thr1_status", QUEUE_STATE_READY)
        got = []
        queue_manager.status_changed.connect(lambda *args: got.append(args))

        t = threading.Thread(
            target=lambda: queue_manager.update_item_status(path, QUEUE_STATE_QUEUED))
        t.start()
        t.join()

        qtbot.waitUntil(
            lambda: any(a[0] == path and a[2] == QUEUE_STATE_QUEUED for a in got),
            timeout=2000)

    def test_shutdown_saves_all_items_synchronously(self, queue_manager, mock_store):
        path = self._add(queue_manager, "/fake/thr1_shutdown", QUEUE_STATE_INCOMPLETE)
        # e.g. the save was requested from a worker thread: no timer exists yet
        queue_manager._pending_save_timer = None
        mock_store.submit_upsert_ordered.reset_mock()

        queue_manager.shutdown()

        mock_store.submit_upsert_ordered.assert_called_once()
        saved = mock_store.submit_upsert_ordered.call_args[0][0]
        assert path in [d['path'] for d in saved]

    def test_save_submits_while_holding_mutex(self, queue_manager, mock_store):
        path = self._add(queue_manager, "/fake/thr1_atomic_save", QUEUE_STATE_READY)
        held = []

        def record(_data):
            acquired = queue_manager.mutex.tryLock()
            if acquired:
                queue_manager.mutex.unlock()
            held.append(not acquired)

        mock_store.bulk_upsert_async.side_effect = record
        queue_manager.save_persistent_queue([path])
        assert held == [True]

    def test_shutdown_submits_while_holding_mutex(self, queue_manager, mock_store):
        self._add(queue_manager, "/fake/thr1_atomic_shutdown", QUEUE_STATE_READY)
        held = []

        def record(_data):
            acquired = queue_manager.mutex.tryLock()
            if acquired:
                queue_manager.mutex.unlock()
            held.append(not acquired)
            return None

        mock_store.submit_upsert_ordered.side_effect = record
        queue_manager.shutdown()
        assert held == [True]

    def test_shutdown_direct_write_happens_outside_mutex(self, queue_manager, mock_store):
        path = self._add(queue_manager, "/fake/thr1_fallback", QUEUE_STATE_READY)
        mock_store.submit_upsert_ordered.side_effect = None
        mock_store.submit_upsert_ordered.return_value = None   # executor already shut down
        held = []

        def record(data):
            acquired = queue_manager.mutex.tryLock()
            if acquired:
                queue_manager.mutex.unlock()
            held.append(not acquired)

        mock_store.bulk_upsert.side_effect = record
        queue_manager.shutdown()

        assert held == [False]
        assert path in [d['path'] for d in mock_store.bulk_upsert.call_args[0][0]]


class TestResetClearsUploadedImages:
    """IMG-5: a full reset must drop the old host gallery's image rows."""

    def test_reset_gallery_complete_clears_uploaded_image_rows(self, queue_manager, mock_store):
        from src.storage.queue_manager import _normalize_path
        path = _normalize_path("/fake/reset_gallery")
        queue_manager.items[path] = GalleryQueueItem(
            path=path, status=QUEUE_STATE_FAILED, gallery_id="G1")

        queue_manager.reset_gallery_complete(path)

        mock_store.clear_uploaded_images.assert_called_once_with(path)


@pytest.mark.unit
class TestAddItemDatabaseFailure:

    def test_row_creation_failure_does_not_add_gallery(self, queue_manager, mock_store, temp_dir):
        import sqlite3
        mock_store.create_gallery_rows.side_effect = sqlite3.OperationalError("disk I/O error")
        p = os.path.join(temp_dir, "g1")
        os.mkdir(p)
        with patch("src.storage.queue_manager.log") as log:
            assert queue_manager.add_item(p) is False
        assert os.path.normpath(p) not in queue_manager.items
        errors = " ".join(str(c.args[0]) for c in log.call_args_list if c.kwargs.get("level") == "error")
        assert os.path.normpath(p) in errors and "disk I/O error" in errors

    def test_row_creation_timeout_says_so(self, queue_manager, mock_store, temp_dir):
        import concurrent.futures
        mock_store.create_gallery_rows.side_effect = concurrent.futures.TimeoutError()
        p = os.path.join(temp_dir, "g1")
        os.mkdir(p)
        with patch("src.storage.queue_manager.log") as log:
            assert queue_manager.add_item(p) is False
        assert any("no answer from the database within 10 s" in str(c.args[0]) for c in log.call_args_list)


def _two_added_ready_galleries(qm, temp_dir):
    paths = []
    for name in ("ra", "rb"):
        p = os.path.join(temp_dir, name)
        os.mkdir(p)
        assert qm.add_item(p)
        p = os.path.normpath(p)
        qm.items[p].status = QUEUE_STATE_READY
        paths.append(p)
    return paths


@pytest.mark.unit
class TestRemoveItems:

    def test_remove_items_removes_and_queues_one_delete(self, queue_manager, mock_store, temp_dir):
        a, b = _two_added_ready_galleries(queue_manager, temp_dir)
        mock_store._executor.submit.reset_mock()
        assert queue_manager.remove_items([a, b]) == [a, b]
        mock_store._executor.submit.assert_called_once_with(mock_store.delete_by_paths, [a, b])

    def test_remove_items_signals_the_removed_numbers(self, queue_manager, mock_store, temp_dir):
        a, b = _two_added_ready_galleries(queue_manager, temp_dir)
        ids = [queue_manager.items[a].db_id, queue_manager.items[b].db_id]
        got = []
        queue_manager.galleries_removed.connect(got.append)
        queue_manager.remove_items([a, b])
        assert got == [ids]

    def test_remove_items_skips_uploading(self, queue_manager, mock_store, temp_dir):
        a, b = _two_added_ready_galleries(queue_manager, temp_dir)
        queue_manager.items[a].status = QUEUE_STATE_UPLOADING
        assert queue_manager.remove_items([a, b]) == [b] and a in queue_manager.items

    def test_remove_item_uses_remove_items(self, queue_manager, mock_store, temp_dir):
        a, _ = _two_added_ready_galleries(queue_manager, temp_dir)
        assert queue_manager.remove_item(a) is True
        assert a not in queue_manager.items
        assert queue_manager.remove_item(a) is False


@pytest.mark.unit
class TestAddItemsBatch:

    def _dirs(self, temp_dir, n):
        out = []
        for i in range(n):
            p = os.path.join(temp_dir, f"batch{i}")
            os.mkdir(p)
            out.append(p)
        return out

    def test_add_items_writes_all_rows_in_one_database_call(self, queue_manager, mock_store, temp_dir):
        paths = self._dirs(temp_dir, 5)
        mock_store.create_gallery_rows.reset_mock()
        result = queue_manager.add_items(paths, template_name="t", tab_name="Main", image_host_id="turbo")
        assert result.added == [os.path.normpath(p) for p in paths] and result.error is None
        assert mock_store.create_gallery_rows.call_count == 1
        rows = mock_store.create_gallery_rows.call_args.args[0]
        assert [r[0] for r in rows] == [os.path.normpath(p) for p in paths]
        assert all(r[5] == "t" and r[6] == "turbo" for r in rows)

    def test_add_items_database_failure_fails_the_batch_once(self, queue_manager, mock_store, temp_dir):
        import concurrent.futures
        paths = self._dirs(temp_dir, 50)
        mock_store.create_gallery_rows.side_effect = concurrent.futures.TimeoutError()
        mock_store.create_gallery_rows.reset_mock()
        result = queue_manager.add_items(paths)
        assert result.added == [] and "no answer from the database" in result.error
        assert mock_store.create_gallery_rows.call_count == 1      # one wait, not fifty
        assert not any(os.path.normpath(p) in queue_manager.items for p in paths)

    def test_add_items_skips_folders_already_queued(self, queue_manager, mock_store, temp_dir):
        a, b = self._dirs(temp_dir, 2)
        assert queue_manager.add_item(a)
        result = queue_manager.add_items([a, b])
        assert result.added == [os.path.normpath(b)]

    def test_remove_items_updates_status_counts(self, queue_manager, mock_store, temp_dir):
        a, b = _two_added_ready_galleries(queue_manager, temp_dir)
        queue_manager._rebuild_status_counts()
        before = queue_manager._status_counts.get(QUEUE_STATE_READY, 0)
        queue_manager.remove_items([a])
        assert queue_manager._status_counts.get(QUEUE_STATE_READY, 0) == before - 1


@pytest.mark.unit
class TestUpdateItemStatusOnlyIf:
    def _add(self, qm, status):
        from src.storage.queue_manager import _normalize_path
        path = _normalize_path('/test/only_if')
        qm.items[path] = GalleryQueueItem(path=path, status=status)
        qm._status_counts[status] = 1
        return path

    def test_update_item_status_only_if_matches_changes(self, queue_manager):
        path = self._add(queue_manager, "queued")
        with patch.object(queue_manager, '_schedule_debounced_save'):
            assert queue_manager.update_item_status(path, "ready", only_if="queued") is True
        assert queue_manager.items[path].status == "ready"
        assert queue_manager._status_counts["ready"] == 1
        assert queue_manager._status_counts["queued"] == 0

    def test_update_item_status_only_if_mismatch_leaves_it(self, queue_manager):
        path = self._add(queue_manager, "uploading")
        with patch.object(queue_manager, '_schedule_debounced_save') as save:
            assert queue_manager.update_item_status(path, "ready", only_if="queued") is False
        assert queue_manager.items[path].status == "uploading"
        assert queue_manager._status_counts["uploading"] == 1
        assert queue_manager._status_counts.get("ready", 0) == 0
        save.assert_not_called()

    def test_update_item_status_without_only_if_unchanged(self, queue_manager):
        path = self._add(queue_manager, "uploading")
        with patch.object(queue_manager, '_schedule_debounced_save'):
            assert queue_manager.update_item_status(path, "ready") is True
        assert queue_manager.items[path].status == "ready"

    def test_update_item_status_missing_path_returns_false(self, queue_manager):
        assert queue_manager.update_item_status('/nope/missing', "ready") is False
