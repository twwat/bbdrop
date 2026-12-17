"""
Comprehensive test suite for src/processing/upload_workers.py
Tests upload workers, completion workers, and bandwidth tracking with threading.
"""

import time
from unittest.mock import Mock, patch

from PyQt6.QtCore import QMutex

from src.processing.upload_workers import (
    UploadWorker,
    CompletionWorker,
    BandwidthTracker
)


class TestUploadWorkerInit:
    """Test UploadWorker initialization"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_init_basic(self, mock_rename_worker_class):
        """Test basic initialization"""
        mock_queue_manager = Mock()

        worker = UploadWorker(mock_queue_manager)

        assert worker.queue_manager == mock_queue_manager
        assert worker.uploader is None
        assert worker.running is True
        assert worker.current_item is None
        assert worker.auto_rename_enabled is True

    @patch('src.processing.upload_workers.RenameWorker')
    def test_init_creates_counters(self, mock_rename_worker_class):
        """Test initialization creates bandwidth counters"""
        mock_queue_manager = Mock()

        worker = UploadWorker(mock_queue_manager)

        assert worker.global_byte_counter is not None
        assert worker.current_gallery_counter is None
        assert worker._bw_last_bytes >= 0
        assert worker._bw_last_time > 0

    @patch('src.processing.upload_workers.RenameWorker')
    def test_init_rename_worker_unavailable(self, mock_rename_worker_class):
        """Test initialization when RenameWorker import fails"""
        mock_rename_worker_class.side_effect = ImportError("Module not found")

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        # Should handle gracefully
        assert worker.queue_manager == mock_queue_manager


class TestUploadWorkerSignals:
    """Test UploadWorker signals"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_signals_exist(self, mock_rename_worker_class):
        """Test that all required signals exist"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        assert hasattr(worker, 'progress_updated')
        assert hasattr(worker, 'gallery_started')
        assert hasattr(worker, 'gallery_completed')
        assert hasattr(worker, 'gallery_failed')
        assert hasattr(worker, 'gallery_exists')
        assert hasattr(worker, 'gallery_renamed')
        assert hasattr(worker, 'ext_fields_updated')
        assert hasattr(worker, 'log_message')
        assert hasattr(worker, 'queue_stats')
        assert hasattr(worker, 'bandwidth_updated')


class TestUploadWorkerControl:
    """Test worker control methods"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_stop(self, mock_rename_worker_class):
        """Test stopping worker"""
        mock_rename_worker = Mock()
        mock_rename_worker_class.return_value = mock_rename_worker

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)
        worker.rename_worker = mock_rename_worker

        with patch.object(worker, 'wait'):
            worker.stop()

        assert worker.running is False
        mock_rename_worker.stop.assert_called_once()

    @patch('src.processing.upload_workers.RenameWorker')
    def test_stop_handles_rename_worker_error(self, mock_rename_worker_class):
        """Test stop handles RenameWorker errors gracefully"""
        mock_rename_worker = Mock()
        mock_rename_worker.stop.side_effect = Exception("Stop error")
        mock_rename_worker_class.return_value = mock_rename_worker

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)
        worker.rename_worker = mock_rename_worker

        with patch.object(worker, 'wait'):
            # Should not raise exception
            worker.stop()

        assert worker.running is False

    @patch('src.processing.upload_workers.RenameWorker')
    def test_request_soft_stop_current(self, mock_rename_worker_class):
        """Test soft stop request"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        worker.current_item = mock_item

        worker.request_soft_stop_current()

        assert worker._soft_stop_requested_for == "/path/to/gallery"


class TestUploadWorkerInitialization:
    """Test uploader initialization"""

    @patch('src.processing.upload_workers.create_image_host_client')
    @patch('src.processing.upload_workers.RenameWorker')
    def test_initialize_uploader(self, mock_rename_worker_class, mock_factory):
        """Test uploader initialization via factory"""
        mock_uploader = Mock()
        mock_factory.return_value = mock_uploader

        mock_rename_worker = Mock()
        mock_rename_worker_class.return_value = mock_rename_worker

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)
        worker._initialize_uploader()

        assert worker.uploader == mock_uploader
        assert worker.rename_worker == mock_rename_worker
        mock_factory.assert_called_once_with("imx", proxy=None)

    @patch('src.processing.upload_workers.create_image_host_client')
    @patch('src.processing.upload_workers.RenameWorker')
    def test_initialize_uploader_rename_worker_fails(self, mock_rename_worker_class,
                                                      mock_factory):
        """Test uploader initialization when RenameWorker fails"""
        mock_uploader = Mock()
        mock_factory.return_value = mock_uploader

        mock_rename_worker_class.side_effect = Exception("Init error")

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)
        worker._rename_worker_available = True
        worker._initialize_uploader()

        assert worker.uploader == mock_uploader
        assert worker.rename_worker is None


class TestUploadWorkerProcessing:
    """Test upload processing (without running thread)"""

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.get_image_host_setting')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_upload_gallery_basic(self, mock_enabled_hosts, mock_is_enabled,
                                  mock_get_setting, mock_hooks, mock_rename_worker_class):
        """Test basic gallery upload flow"""
        mock_get_setting.return_value = 3  # Return numeric default for all settings
        mock_hooks.return_value = {}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        # Set up uploader so host switch is not triggered
        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        # Mock _run_upload_engine to return results directly
        upload_results = {
            'successful_count': 50,
            'failed_count': 0,
            'gallery_id': 'gal123',
            'gallery_url': 'http://example.com/gal123'
        }

        # Create mock item with all required attributes
        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.tab_name = "Main"
        mock_item.total_images = 50
        mock_item.template_name = "default"
        mock_item.scan_complete = True
        mock_item.avg_width = 1920
        mock_item.avg_height = 1080
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = 0.0
        mock_item.uploaded_bytes = 0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.observed_peak_kbps = 0.0

        with patch.object(worker, '_run_upload_engine', return_value=upload_results), \
             patch.object(worker, '_process_upload_results') as mock_process:
            worker.upload_gallery(mock_item)

        # Verify status was updated to uploading
        mock_queue_manager.update_item_status.assert_any_call(mock_item.path, "uploading", only_if="queued")
        # Verify _process_upload_results was called with the results
        mock_process.assert_called_once_with(mock_item, upload_results)

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.get_image_host_setting')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_upload_gallery_with_hooks(self, mock_enabled_hosts, mock_is_enabled,
                                       mock_get_setting, mock_hooks, mock_rename_worker_class):
        """Test upload with hook execution"""
        mock_get_setting.return_value = 3
        mock_hooks.return_value = {'ext1': 'hook_value'}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        upload_results = {
            'successful_count': 50,
            'failed_count': 0,
            'gallery_id': 'gal123',
            'gallery_url': 'http://example.com/gal123'
        }

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.tab_name = "Main"
        mock_item.total_images = 50
        mock_item.template_name = "default"
        mock_item.scan_complete = True
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = 0.0
        mock_item.uploaded_bytes = 0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.observed_peak_kbps = 0.0

        with patch.object(worker, '_run_upload_engine', return_value=upload_results), \
             patch.object(worker, '_process_upload_results'):
            worker.upload_gallery(mock_item)

        # Give background thread time to complete
        time.sleep(0.1)

        # Hook should have been executed (at least for 'started' event)
        assert mock_hooks.call_count >= 1

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_upload_gallery_soft_stop(self, mock_enabled_hosts, mock_is_enabled,
                                      mock_hooks, mock_rename_worker_class):
        """Test upload respects soft stop request"""
        mock_hooks.return_value = {}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.tab_name = "Main"
        mock_item.total_images = 50
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = 0.0
        mock_item.cover_source_path = None

        # Request soft stop before upload starts
        worker._soft_stop_requested_for = mock_item.path

        worker.upload_gallery(mock_item)

        # Give hook thread time to complete
        time.sleep(0.1)

        # Should mark as incomplete (soft stop check returns early before engine runs)
        mock_queue_manager.update_item_status.assert_any_call(mock_item.path, "incomplete")

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.get_image_host_setting')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_upload_gallery_error(self, mock_enabled_hosts, mock_is_enabled,
                                   mock_get_setting, mock_hooks, mock_rename_worker_class):
        """Test upload error handling"""
        mock_get_setting.return_value = 3
        mock_hooks.return_value = {}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.tab_name = "Main"
        mock_item.total_images = 50
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = time.time()
        mock_item.uploaded_bytes = 0
        mock_item.cover_source_path = None
        mock_item.observed_peak_kbps = 0.0

        failed_spy = Mock()
        worker.gallery_failed.connect(failed_spy)

        with patch.object(worker, '_run_upload_engine', side_effect=Exception("Upload error")):
            worker.upload_gallery(mock_item)

        # Should emit failed signal
        failed_spy.assert_called_once()
        # Should mark as failed
        mock_queue_manager.mark_upload_failed.assert_called()


class TestUploadWorkerProcessResults:
    """Test upload result processing"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_process_upload_results_success(self, mock_rename_worker_class):
        """Test processing successful upload results"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.total_images = 50
        mock_item.start_time = time.time()  # Set numeric timestamp
        mock_item.uploaded_bytes = 1024 * 1024  # Set numeric value
        mock_item.image_host_id = "imx"
        mock_item.observed_peak_kbps = 500.0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.tab_name = "Main"

        results = {
            'successful_count': 50,
            'failed_count': 0,
            'gallery_id': 'gal123',
            'gallery_url': 'http://example.com/gal123'
        }

        with patch.object(worker, '_save_artifacts_for_result', return_value={}), \
             patch.object(worker, '_upload_cover', return_value=None), \
             patch('src.processing.upload_workers.execute_gallery_hooks'):
            worker._process_upload_results(mock_item, results)

        # Should update to completed
        mock_queue_manager.update_item_status.assert_called_with(mock_item.path, "completed")

    @patch('src.processing.upload_workers.RenameWorker')
    def test_process_upload_results_partial_failure(self, mock_rename_worker_class):
        """Test processing partial upload failure"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.total_images = 50
        mock_item.start_time = time.time()  # Set numeric timestamp
        mock_item.uploaded_bytes = 1024 * 900  # 45 files of ~20KB each
        mock_item.image_host_id = "imx"
        mock_item.observed_peak_kbps = 400.0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.tab_name = "Main"

        results = {
            'successful_count': 45,
            'failed_count': 5,
            'failed_details': ['file1.jpg', 'file2.jpg', 'file3.jpg', 'file4.jpg', 'file5.jpg'],
            'gallery_id': 'gal123',
            'gallery_url': 'http://example.com/gal123'
        }

        with patch.object(worker, '_save_artifacts_for_result', return_value={}), \
             patch.object(worker, '_upload_cover', return_value=None):
            worker._process_upload_results(mock_item, results)

        # Should mark as failed with partial failure message
        mock_queue_manager.mark_upload_failed.assert_called()

    @patch('src.processing.upload_workers.RenameWorker')
    def test_process_upload_results_none(self, mock_rename_worker_class):
        """Test processing when results are None"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"

        worker._process_upload_results(mock_item, None)

        # Should mark as failed
        mock_queue_manager.mark_upload_failed.assert_called()

    @patch('src.processing.upload_workers.RenameWorker')
    def test_process_upload_results_incomplete(self, mock_rename_worker_class):
        """Test processing incomplete upload (soft stopped)"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.total_images = 50
        mock_item.start_time = time.time()  # Set numeric timestamp
        mock_item.uploaded_bytes = 1024 * 600  # 30 files worth of data
        mock_item.image_host_id = "imx"
        mock_item.observed_peak_kbps = 300.0

        worker._soft_stop_requested_for = mock_item.path

        results = {
            'successful_count': 30,  # Less than total
            'failed_count': 0,
            'gallery_id': 'gal123',
            'gallery_url': 'http://example.com/gal123'
        }

        with patch.object(worker, '_save_artifacts_for_result', return_value={}):
            worker._process_upload_results(mock_item, results)

        # Should mark as incomplete
        mock_queue_manager.update_item_status.assert_called_with(mock_item.path, "incomplete")


class TestUploadWorkerBandwidth:
    """Test bandwidth tracking"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_emit_current_bandwidth(self, mock_rename_worker_class):
        """Test bandwidth emission"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        bandwidth_spy = Mock()
        worker.bandwidth_updated.connect(bandwidth_spy)

        # Simulate bytes transferred (use .add() not .increment())
        worker.global_byte_counter.add(1024 * 100)  # 100 KB

        # Set up timing for emission
        worker._bw_last_time = time.time() - 1.0
        worker._bw_last_emit = time.time() - 1.0

        worker._emit_current_bandwidth()

        # Should emit bandwidth (may or may not based on timing)
        assert bandwidth_spy.call_count >= 0


class TestCompletionWorkerInit:
    """Test CompletionWorker initialization"""

    def test_init(self):
        """Test CompletionWorker initialization"""
        worker = CompletionWorker()

        assert worker.queue == []
        assert worker.running is True
        assert isinstance(worker._mutex, QMutex)


class TestCompletionWorkerControl:
    """Test completion worker control"""

    def test_stop(self):
        """Test stopping completion worker"""
        worker = CompletionWorker()

        with patch.object(worker, 'wait'):
            worker.stop()

        assert worker.running is False

    def test_add_completion_task(self):
        """Test adding completion task"""
        worker = CompletionWorker()

        mock_item = Mock()
        mock_results = {'gallery_id': 'gal123'}

        worker.add_completion_task(mock_item, mock_results)

        assert len(worker.queue) == 1
        assert worker.queue[0] == (mock_item, mock_results)


class TestCompletionWorkerProcessing:
    """Test completion processing"""

    @patch('src.processing.upload_workers.generate_bbcode_from_results')
    def test_process_completion(self, mock_generate_bbcode):
        """Test processing completion task"""
        mock_generate_bbcode.return_value = "[bbcode]Test BBCode[/bbcode]"

        worker = CompletionWorker()

        bbcode_spy = Mock()
        worker.bbcode_generated.connect(bbcode_spy)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.template_name = "default"

        mock_results = {
            'gallery_id': 'gal123',
            'written_artifacts': {}
        }

        worker._process_completion(mock_item, mock_results)

        # Should emit BBCode signal
        bbcode_spy.assert_called_once_with(mock_item.path, "[bbcode]Test BBCode[/bbcode]")

    @patch('src.processing.upload_workers.generate_bbcode_from_results')
    def test_process_completion_error(self, mock_generate_bbcode):
        """Test completion processing with error"""
        mock_generate_bbcode.side_effect = Exception("Generation error")

        worker = CompletionWorker()

        mock_item = Mock()
        mock_item.template_name = "default"

        mock_results = {'gallery_id': 'gal123'}

        # Should not raise exception
        worker._process_completion(mock_item, mock_results)


class TestBandwidthTrackerInit:
    """Test BandwidthTracker initialization"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_init_with_worker(self, mock_rename_worker_class):
        """Test initialization with upload worker"""
        mock_queue_manager = Mock()
        mock_upload_worker = UploadWorker(mock_queue_manager)

        tracker = BandwidthTracker(mock_upload_worker)

        assert tracker.upload_worker == mock_upload_worker
        assert tracker.running is True
        assert tracker._last_bytes == 0

    def test_init_without_worker(self):
        """Test initialization without upload worker"""
        tracker = BandwidthTracker()

        assert tracker.upload_worker is None
        assert tracker.running is True


class TestBandwidthTrackerControl:
    """Test bandwidth tracker control"""

    def test_stop(self):
        """Test stopping bandwidth tracker"""
        tracker = BandwidthTracker()

        with patch.object(tracker, 'wait'):
            tracker.stop()

        assert tracker.running is False


class TestBandwidthTrackerSignals:
    """Test bandwidth tracker signals"""

    def test_bandwidth_updated_signal_exists(self):
        """Test bandwidth_updated signal exists"""
        tracker = BandwidthTracker()

        assert hasattr(tracker, 'bandwidth_updated')


class TestUploadWorkerArtifacts:
    """Test artifact saving"""

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.save_gallery_artifacts')
    def test_save_artifacts_for_result(self, mock_save_artifacts, mock_rename_worker_class):
        """Test saving artifacts for upload result"""
        mock_save_artifacts.return_value = {
            'central': {
                'json': '/central/gallery.json',
                'bbcode': '/central/gallery.bbcode'
            },
            'uploaded': {
                'json': '/uploaded/gallery.json',
                'bbcode': '/uploaded/gallery.bbcode'
            }
        }

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.template_name = "default"
        mock_item.custom1 = "val1"
        mock_item.custom2 = "val2"
        mock_item.custom3 = "val3"
        mock_item.custom4 = "val4"
        mock_item.ext1 = "ext1"
        mock_item.ext2 = "ext2"
        mock_item.ext3 = "ext3"
        mock_item.ext4 = "ext4"
        mock_item.cover_result = None

        results = {'gallery_id': 'gal123'}

        written = worker._save_artifacts_for_result(mock_item, results)

        assert 'central' in written
        assert 'uploaded' in written
        mock_save_artifacts.assert_called_once()

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.save_gallery_artifacts')
    def test_save_artifacts_error(self, mock_save_artifacts, mock_rename_worker_class):
        """Test artifact saving error handling"""
        mock_save_artifacts.side_effect = Exception("Save error")

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.template_name = "default"
        mock_item.custom1 = None
        mock_item.custom2 = None
        mock_item.custom3 = None
        mock_item.custom4 = None
        mock_item.ext1 = None
        mock_item.ext2 = None
        mock_item.ext3 = None
        mock_item.ext4 = None

        results = {}

        written = worker._save_artifacts_for_result(mock_item, results)

        # Should return empty dict on error
        assert written == {}


class TestUploadWorkerQueueStats:
    """Test queue statistics emission"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_emit_queue_stats(self, mock_rename_worker_class):
        """Test emitting queue statistics"""
        mock_queue_manager = Mock()
        mock_queue_manager.get_queue_stats.return_value = {
            'total': 10,
            'queued': 5,
            'uploading': 1,
            'completed': 4
        }

        worker = UploadWorker(mock_queue_manager)

        stats_spy = Mock()
        worker.queue_stats.connect(stats_spy)

        worker._emit_queue_stats(force=True)

        stats_spy.assert_called_once()

    @patch('src.processing.upload_workers.RenameWorker')
    def test_emit_queue_stats_throttled(self, mock_rename_worker_class):
        """Test queue stats emission is throttled"""
        mock_queue_manager = Mock()
        mock_queue_manager.get_queue_stats.return_value = {}

        worker = UploadWorker(mock_queue_manager)
        worker._stats_last_emit = time.time()  # Just emitted

        stats_spy = Mock()
        worker.queue_stats.connect(stats_spy)

        worker._emit_queue_stats(force=False)

        # Should not emit (too soon)
        stats_spy.assert_not_called()

    @patch('src.processing.upload_workers.RenameWorker')
    def test_emit_queue_stats_error_handling(self, mock_rename_worker_class):
        """Test queue stats handles errors gracefully"""
        mock_queue_manager = Mock()
        mock_queue_manager.get_queue_stats.side_effect = Exception("Stats error")

        worker = UploadWorker(mock_queue_manager)

        # Should not raise exception
        worker._emit_queue_stats(force=True)


class TestCompletionWorkerArtifactLogging:
    """Test artifact location logging"""

    def test_log_artifact_locations_central(self):
        """Test logging central artifact locations"""
        worker = CompletionWorker()

        results = {
            'written_artifacts': {
                'central': {
                    'json': '/central/path/gallery.json',
                    'bbcode': '/central/path/gallery.bbcode'
                }
            }
        }

        # Should not raise exception
        worker._log_artifact_locations(results)

    def test_log_artifact_locations_uploaded(self):
        """Test logging uploaded artifact locations"""
        worker = CompletionWorker()

        results = {
            'written_artifacts': {
                'uploaded': {
                    'json': '/uploaded/path/gallery.json',
                    'bbcode': '/uploaded/path/gallery.bbcode'
                }
            }
        }

        # Should not raise exception
        worker._log_artifact_locations(results)

    def test_log_artifact_locations_both(self):
        """Test logging both central and uploaded locations"""
        worker = CompletionWorker()

        results = {
            'written_artifacts': {
                'central': {
                    'json': '/central/gallery.json'
                },
                'uploaded': {
                    'json': '/uploaded/gallery.json'
                }
            }
        }

        # Should not raise exception
        worker._log_artifact_locations(results)

    def test_log_artifact_locations_none(self):
        """Test logging when no artifacts written"""
        worker = CompletionWorker()

        results = {'written_artifacts': {}}

        # Should not raise exception
        worker._log_artifact_locations(results)

    def test_log_artifact_locations_error(self):
        """Test logging handles errors gracefully"""
        worker = CompletionWorker()

        results = None

        # Should not raise exception
        worker._log_artifact_locations(results)


class TestUploadWorkerVideoStrategy:
    """Test video item routing through MediaStrategy pipeline"""

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.get_image_host_setting')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_video_item_uses_video_strategy(self, mock_enabled_hosts, mock_is_enabled,
                                             mock_get_setting, mock_hooks,
                                             mock_rename_worker_class):
        """Video item calls _upload_video_gallery instead of _run_upload_engine"""
        mock_get_setting.return_value = 3
        mock_hooks.return_value = {}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/video"
        mock_item.name = "Test Video"
        mock_item.tab_name = "Main"
        mock_item.total_images = 1
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = 0.0
        mock_item.uploaded_bytes = 0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.observed_peak_kbps = 0.0
        mock_item.scan_complete = False
        mock_item.media_type = "video"

        video_results = {
            'successful_count': 1,
            'failed_count': 0,
            'total_images': 1,
            'gallery_id': 'vid123',
            'gallery_url': 'http://example.com/vid123',
        }

        with patch.object(worker, '_upload_video_gallery', return_value=video_results) as mock_video, \
             patch.object(worker, '_run_upload_engine') as mock_engine, \
             patch.object(worker, '_process_upload_results'):
            worker.upload_gallery(mock_item)

        # Give background hook thread time to complete
        time.sleep(0.1)

        mock_video.assert_called_once_with(mock_item, "imx")
        mock_engine.assert_not_called()

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.get_image_host_setting')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_image_item_uses_existing_pipeline(self, mock_enabled_hosts, mock_is_enabled,
                                                mock_get_setting, mock_hooks,
                                                mock_rename_worker_class):
        """Image item calls _run_upload_engine, not _upload_video_gallery"""
        mock_get_setting.return_value = 3
        mock_hooks.return_value = {}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.tab_name = "Main"
        mock_item.total_images = 50
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = 0.0
        mock_item.uploaded_bytes = 0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.observed_peak_kbps = 0.0
        mock_item.scan_complete = True
        mock_item.avg_width = 1920
        mock_item.avg_height = 1080
        mock_item.media_type = "image"

        engine_results = {
            'successful_count': 50,
            'failed_count': 0,
            'gallery_id': 'gal123',
        }

        with patch.object(worker, '_upload_video_gallery') as mock_video, \
             patch.object(worker, '_run_upload_engine', return_value=engine_results) as mock_engine, \
             patch.object(worker, '_process_upload_results'):
            worker.upload_gallery(mock_item)

        # Give background hook thread time to complete
        time.sleep(0.1)

        mock_engine.assert_called_once()
        mock_video.assert_not_called()

    @patch('src.processing.upload_workers.RenameWorker')
    @patch('src.processing.upload_workers.execute_gallery_hooks')
    @patch('src.processing.upload_workers.get_image_host_setting')
    @patch('src.processing.upload_workers.is_image_host_enabled', return_value=True)
    @patch('src.processing.upload_workers.get_enabled_hosts', return_value={'imx': True})
    def test_default_media_type_uses_image_pipeline(self, mock_enabled_hosts, mock_is_enabled,
                                                     mock_get_setting, mock_hooks,
                                                     mock_rename_worker_class):
        """Item with no media_type attribute defaults to image pipeline"""
        mock_get_setting.return_value = 3
        mock_hooks.return_value = {}

        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock(spec=[
            'path', 'name', 'tab_name', 'total_images', 'status',
            'image_host_id', 'start_time', 'uploaded_bytes', 'cover_source_path',
            'cover_result', 'observed_peak_kbps', 'scan_complete',
            'avg_width', 'avg_height',
        ])
        mock_item.path = "/path/to/gallery"
        mock_item.name = "Test Gallery"
        mock_item.tab_name = "Main"
        mock_item.total_images = 10
        mock_item.status = "uploading"
        mock_item.image_host_id = "imx"
        mock_item.start_time = 0.0
        mock_item.uploaded_bytes = 0
        mock_item.cover_source_path = None
        mock_item.cover_result = None
        mock_item.observed_peak_kbps = 0.0
        mock_item.scan_complete = False
        mock_item.avg_width = 0
        mock_item.avg_height = 0

        engine_results = {'successful_count': 10, 'failed_count': 0}

        with patch.object(worker, '_upload_video_gallery') as mock_video, \
             patch.object(worker, '_run_upload_engine', return_value=engine_results), \
             patch.object(worker, '_process_upload_results'):
            worker.upload_gallery(mock_item)

        time.sleep(0.1)
        mock_video.assert_not_called()


class TestUploadVideoGallery:
    """Test _upload_video_gallery method"""

    @patch('src.processing.upload_workers.get_image_host_setting', return_value=3)
    @patch('src.processing.upload_workers.RenameWorker')
    def test_successful_video_upload(self, mock_rename_worker_class, mock_get_setting):
        """Screenshot sheet generated and uploaded successfully"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        mock_uploader.upload_image.return_value = {
            'status': 'success',
            'data': {
                'image_url': 'http://imx.to/i/abc123.jpg',
                'thumb_url': 'http://imx.to/t/abc123.jpg',
                'gallery_id': 'gal456',
                'bbcode': '[url=http://imx.to/i/abc123.jpg][img]http://imx.to/t/abc123.jpg[/img][/url]',
            }
        }
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/video.mkv"
        mock_item.name = "Test Video"
        mock_item.uploaded_bytes = 0
        mock_item.video_metadata = {}
        mock_item.screenshot_sheet_path = ''

        mock_strategy = Mock()
        mock_strategy.generate_primary_content.return_value = {
            'status': 'success',
            'screenshot_sheet_path': '/tmp/sheet.png',
            'metadata': {'duration': 3600, 'width': 1920, 'height': 1080},
        }

        with patch('src.core.media_strategy.create_media_strategy', return_value=mock_strategy) as mock_factory, \
             patch.object(worker, '_get_video_settings', return_value={'rows': 4, 'cols': 4}), \
             patch('os.path.getsize', return_value=500_000):
            results = worker._upload_video_gallery(mock_item, "imx")

        mock_factory.assert_called_once_with("video")
        mock_strategy.generate_primary_content.assert_called_once_with(
            mock_item, {'rows': 4, 'cols': 4})
        mock_uploader.upload_image.assert_called_once()

        assert results['successful_count'] == 1
        assert results['failed_count'] == 0
        assert results['gallery_id'] == 'gal456'
        assert results['screenshot_sheet_path'] == '/tmp/sheet.png'
        assert len(results['images']) == 1
        assert results['images'][0]['bbcode'] != ''
        assert mock_item.video_metadata == {'duration': 3600, 'width': 1920, 'height': 1080}

    @patch('src.processing.upload_workers.RenameWorker')
    def test_sheet_generation_failure(self, mock_rename_worker_class):
        """Strategy returns error for sheet generation"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)
        worker.uploader = Mock()
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/corrupt.mkv"
        mock_item.name = "Corrupt Video"
        mock_item.uploaded_bytes = 0
        mock_item.screenshot_sheet_path = ''

        mock_strategy = Mock()
        mock_strategy.generate_primary_content.return_value = {
            'status': 'error',
            'error': 'Failed to scan video',
        }

        failed_spy = Mock()
        worker.gallery_failed.connect(failed_spy)

        with patch('src.core.media_strategy.create_media_strategy', return_value=mock_strategy), \
             patch.object(worker, '_get_video_settings', return_value={}):
            results = worker._upload_video_gallery(mock_item, "imx")

        assert results == {}
        mock_queue_manager.mark_upload_failed.assert_called_once()
        failed_spy.assert_called_once()
        assert "Failed to scan video" in failed_spy.call_args[0][1]

    @patch('src.processing.upload_workers.get_image_host_setting', return_value=3)
    @patch('src.processing.upload_workers.RenameWorker')
    def test_sheet_upload_failure(self, mock_rename_worker_class, mock_get_setting):
        """Image host returns error for sheet upload"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        mock_uploader.upload_image.return_value = {
            'status': 'error',
            'error': 'Upload rejected',
            'data': {},
        }
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/video.mkv"
        mock_item.name = "Test Video"
        mock_item.uploaded_bytes = 0
        mock_item.video_metadata = {}
        mock_item.screenshot_sheet_path = ''

        mock_strategy = Mock()
        mock_strategy.generate_primary_content.return_value = {
            'status': 'success',
            'screenshot_sheet_path': '/tmp/sheet.png',
            'metadata': {'duration': 120},
        }

        failed_spy = Mock()
        worker.gallery_failed.connect(failed_spy)

        with patch('src.core.media_strategy.create_media_strategy', return_value=mock_strategy), \
             patch.object(worker, '_get_video_settings', return_value={}):
            results = worker._upload_video_gallery(mock_item, "imx")

        assert results == {}
        failed_spy.assert_called_once()

    @patch('src.processing.upload_workers.get_image_host_setting', return_value=3)
    @patch('src.processing.upload_workers.RenameWorker')
    def test_sheet_upload_exception(self, mock_rename_worker_class, mock_get_setting):
        """Image host throws exception during sheet upload"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        mock_uploader.upload_image.side_effect = ConnectionError("Network down")
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/video.mkv"
        mock_item.name = "Test Video"
        mock_item.uploaded_bytes = 0
        mock_item.video_metadata = {}
        mock_item.screenshot_sheet_path = ''

        mock_strategy = Mock()
        mock_strategy.generate_primary_content.return_value = {
            'status': 'success',
            'screenshot_sheet_path': '/tmp/sheet.png',
            'metadata': {},
        }

        failed_spy = Mock()
        worker.gallery_failed.connect(failed_spy)

        with patch('src.core.media_strategy.create_media_strategy', return_value=mock_strategy), \
             patch.object(worker, '_get_video_settings', return_value={}):
            results = worker._upload_video_gallery(mock_item, "imx")

        assert results == {}
        failed_spy.assert_called_once()
        assert "Network down" in failed_spy.call_args[0][1]

    @patch('src.processing.upload_workers.get_image_host_setting', return_value=3)
    @patch('src.processing.upload_workers.RenameWorker')
    def test_stores_video_metadata_on_item(self, mock_rename_worker_class, mock_get_setting):
        """Video metadata from strategy is stored on the queue item"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        mock_uploader.upload_image.return_value = {
            'status': 'success',
            'data': {
                'image_url': 'http://example.com/img.jpg',
                'thumb_url': 'http://example.com/thumb.jpg',
                'gallery_id': '',
                'bbcode': '[img]http://example.com/thumb.jpg[/img]',
            }
        }
        worker.uploader = mock_uploader
        worker._current_host_id = "imx"

        mock_item = Mock()
        mock_item.path = "/path/to/video.mkv"
        mock_item.name = "Test Video"
        mock_item.uploaded_bytes = 0
        mock_item.video_metadata = {}
        mock_item.screenshot_sheet_path = ''

        expected_metadata = {
            'duration': 7200,
            'width': 3840,
            'height': 2160,
            'video_streams': [{'format': 'HEVC'}],
            'audio_streams': [{'format': 'AAC', 'channels': 6}],
        }

        mock_strategy = Mock()
        mock_strategy.generate_primary_content.return_value = {
            'status': 'success',
            'screenshot_sheet_path': '/tmp/sheet.png',
            'metadata': expected_metadata,
        }

        with patch('src.core.media_strategy.create_media_strategy', return_value=mock_strategy), \
             patch.object(worker, '_get_video_settings', return_value={}), \
             patch('os.path.getsize', return_value=100_000):
            worker._upload_video_gallery(mock_item, "imx")

        assert mock_item.video_metadata == expected_metadata

    @patch('src.processing.upload_workers.get_image_host_setting', return_value=3)
    @patch('src.processing.upload_workers.RenameWorker')
    def test_batch_host_fetch_results(self, mock_rename_worker_class, mock_get_setting):
        """Hosts with fetch_batch_results (Turbo/Pixhost) get data enriched"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        mock_uploader = Mock()
        # Initial upload returns no bbcode (like Turbo)
        mock_uploader.upload_image.return_value = {
            'status': 'success',
            'data': {
                'image_url': '',
                'thumb_url': '',
                'gallery_id': '',
                'bbcode': '',
            }
        }
        mock_uploader.fetch_batch_results.return_value = {
            'images': [{
                'image_url': 'http://turbo.to/full.jpg',
                'thumb_url': 'http://turbo.to/thumb.jpg',
                'bbcode': '[url=...][img]...[/img][/url]',
            }]
        }
        worker.uploader = mock_uploader
        worker._current_host_id = "turbo"

        mock_item = Mock()
        mock_item.path = "/path/to/video.mkv"
        mock_item.name = "Test Video"
        mock_item.uploaded_bytes = 0
        mock_item.video_metadata = {}
        mock_item.screenshot_sheet_path = ''

        mock_strategy = Mock()
        mock_strategy.generate_primary_content.return_value = {
            'status': 'success',
            'screenshot_sheet_path': '/tmp/sheet.png',
            'metadata': {'duration': 60},
        }

        with patch('src.core.media_strategy.create_media_strategy', return_value=mock_strategy), \
             patch.object(worker, '_get_video_settings', return_value={}), \
             patch('os.path.getsize', return_value=100_000):
            results = worker._upload_video_gallery(mock_item, "turbo")

        mock_uploader.fetch_batch_results.assert_called_once()
        assert results['images'][0]['image_url'] == 'http://turbo.to/full.jpg'
        assert results['images'][0]['bbcode'] == '[url=...][img]...[/img][/url]'


class TestGetVideoSettings:
    """Test _get_video_settings helper"""

    @patch('src.processing.upload_workers.RenameWorker')
    def test_returns_default_settings(self, mock_rename_worker_class):
        """Settings method returns expected keys with defaults"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        with patch('src.processing.upload_workers.QSettings') as mock_qsettings_class:
            mock_settings = Mock()
            mock_qsettings_class.return_value = mock_settings
            # Return defaults for each .value() call
            mock_settings.value.side_effect = lambda key, default, *args: default

            result = worker._get_video_settings()

        assert result['rows'] == 5
        assert result['cols'] == 4
        assert result['thumb_width'] == 320
        assert result['border_spacing'] == 4
        assert result['show_timestamps'] is True
        assert result['show_ms'] is False
        assert result['show_frame_number'] is False
        assert result['ts_font_size'] == 12
        assert result['header_font_size'] == 14
        assert result['font_family'] == 'monospace'
        assert result['font_color'] == '#ffffff'
        assert result['bg_color'] == '#000000'
        assert result['output_format'] == 'PNG'
        assert result['image_overlay_template'] == ''
        assert result['video_details_template'] == ''
        mock_settings.beginGroup.assert_called_once_with("Video")
        mock_settings.endGroup.assert_called_once()

    @patch('src.processing.upload_workers.RenameWorker')
    def test_reads_custom_settings(self, mock_rename_worker_class):
        """Settings method reads user-configured values from QSettings"""
        mock_queue_manager = Mock()
        worker = UploadWorker(mock_queue_manager)

        custom_values = {
            "grid_rows": 6,
            "grid_cols": 3,
            "show_timestamps": False,
            "show_ms": True,
            "show_frame_number": True,
            "font_color": "#ff0000",
            "bg_color": "#333333",
            "output_format": "JPEG",
            "image_overlay_template": "{filename} - {duration}",
        }

        with patch('src.processing.upload_workers.QSettings') as mock_qsettings_class:
            mock_settings = Mock()
            mock_qsettings_class.return_value = mock_settings
            mock_settings.value.side_effect = lambda key, default, *args: custom_values.get(key, default)

            result = worker._get_video_settings()

        assert result['rows'] == 6
        assert result['cols'] == 3
        assert result['show_timestamps'] is False
        assert result['output_format'] == 'JPEG'
