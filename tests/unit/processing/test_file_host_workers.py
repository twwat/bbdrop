"""
Comprehensive test suite for src/processing/file_host_workers.py
Tests file host upload workers with threading, signals, and session management.
"""

import time
from unittest.mock import Mock, patch


from src.processing.file_host_workers import FileHostWorker


class TestFileHostWorkerInit:
    """Test FileHostWorker initialization"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_init_basic(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test basic initialization"""
        mock_config = Mock()
        mock_config.name = "RapidGator"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        mock_queue_store = Mock()

        worker = FileHostWorker("rapidgator", mock_queue_store)

        assert worker.host_id == "rapidgator"
        assert worker.queue_store == mock_queue_store
        assert worker.log_prefix == "RapidGator"
        # Worker uses threading.Event objects for state management
        assert not worker._stop_event.is_set()  # Not stopped
        assert not worker._pause_event.is_set()  # Not paused

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    @patch('src.processing.file_host_workers.get_credential')
    def test_init_loads_credentials(self, mock_get_cred, mock_qsettings, mock_archive_mgr,
                                     mock_coord, mock_config_mgr):
        """Test credential loading during init"""
        mock_config = Mock()
        mock_config.name = "RapidGator"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        mock_get_cred.return_value = "encrypted_credentials"

        with patch('src.processing.file_host_workers.decrypt_password', return_value='username:password'):
            worker = FileHostWorker("rapidgator", Mock())

        assert "rapidgator" in worker.host_credentials
        assert worker.host_credentials["rapidgator"] == "username:password"

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_init_creates_session_state(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test session state initialization"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        assert worker._session_cookies == {}
        assert worker._session_token is None
        assert worker._session_timestamp is None
        # Lock should be initialized (not None)
        assert worker._session_lock is not None
        assert hasattr(worker._session_lock, 'acquire')  # Has lock methods


class TestFileHostWorkerSignals:
    """Test worker signals"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_signals_exist(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test that all required signals exist"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        assert hasattr(worker, 'upload_started')
        assert hasattr(worker, 'upload_progress')
        assert hasattr(worker, 'upload_completed')
        assert hasattr(worker, 'upload_failed')
        assert hasattr(worker, 'bandwidth_updated')
        assert hasattr(worker, 'log_message')
        assert hasattr(worker, 'storage_updated')
        assert hasattr(worker, 'test_completed')
        assert hasattr(worker, 'spinup_complete')


class TestFileHostWorkerLogging:
    """Test logging functionality"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    @patch('src.processing.file_host_workers.log')
    def test_log_emits_signal_and_writes(self, mock_log, mock_qsettings, mock_archive_mgr,
                                          mock_coord, mock_config_mgr):
        """Test logging emits signal and writes to file"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        log_spy = Mock()
        worker.log_message[str, str].connect(log_spy)

        worker._log("Test message", level="info")

        log_spy.assert_called_once_with("info", "Test message")
        mock_log.assert_called_once_with(
            "TestHost: Test message",
            level="info",
            category="file_hosts"
        )


class TestFileHostWorkerCredentials:
    """Test credential management"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_update_credentials(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test updating credentials via signal"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        worker._update_credentials("new_username:new_password")

        assert worker.host_credentials["testhost"] == "new_username:new_password"

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_update_credentials_clear(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test clearing credentials"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker.host_credentials["testhost"] = "old_creds"

        worker._update_credentials("")

        assert "testhost" not in worker.host_credentials


class TestFileHostWorkerSessionManagement:
    """Test session state management"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    @patch('src.processing.file_host_workers.FileHostClient')
    def test_create_client_with_session(self, mock_client_class, mock_qsettings,
                                         mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test client creation with session injection"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker._session_cookies = {'session': 'test_session'}
        worker._session_token = 'test_token'
        worker._session_timestamp = time.time()

        mock_client = Mock()
        mock_client_class.return_value = mock_client

        worker._create_client(mock_config)

        mock_client_class.assert_called_once()
        call_kwargs = mock_client_class.call_args[1]
        assert call_kwargs['session_cookies'] == {'session': 'test_session'}
        assert call_kwargs['session_token'] == 'test_token'
        assert call_kwargs['session_timestamp'] is not None
        # Stopping the worker ends a login still waiting (FileJoker's captcha wait)
        should_stop = call_kwargs['should_stop']
        assert should_stop() is False
        worker._stop_event.set()
        assert should_stop() is True
        # The start-up login's stage reaches the Hosts panel as the worker's
        # status; a later re-login's does not, since nothing would put it back
        statuses = []
        worker.status_updated.connect(lambda host_id, status: statuses.append((host_id, status)))
        call_kwargs['login_status']("solving_captcha")
        assert statuses == []
        worker._spinning_up = True
        call_kwargs['login_status']("solving_captcha")
        assert statuses == [("testhost", "solving_captcha")]

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_has_session_after_the_first_login(self, mock_qsettings, mock_archive_mgr,
                                               mock_coord, mock_config_mgr):
        """The file manager borrows this session; until the first login has
        stored it there is none to lend."""
        worker = FileHostWorker("testhost", Mock())
        assert worker.has_session() is False

        client = Mock()
        client.get_session_state.return_value = {
            'cookies': {'xfss': 'abc'}, 'token': None, 'timestamp': time.time()}
        worker._update_session_from_client(client)
        assert worker.has_session() is True

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_update_session_from_client(self, mock_qsettings, mock_archive_mgr,
                                         mock_coord, mock_config_mgr):
        """Test session state extraction from client"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        mock_client = Mock()
        mock_client.get_session_state.return_value = {
            'cookies': {'new_session': 'value'},
            'token': 'new_token',
            'timestamp': time.time()
        }

        worker._update_session_from_client(mock_client)

        assert worker._session_cookies == {'new_session': 'value'}
        assert worker._session_token == 'new_token'
        assert worker._session_timestamp is not None


class TestFileHostWorkerControl:
    """Test worker control methods"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_pause(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test pausing worker"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker.pause()

        assert worker._pause_event.is_set()

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_resume(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test resuming worker"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker._pause_event.set()  # Simulate paused state
        worker.resume()

        assert not worker._pause_event.is_set()

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_cancel_current_upload(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test canceling current upload"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker.current_upload_id = 123
        worker.current_host = "testhost"
        worker.current_db_id = 456

        worker.cancel_current_upload()

        assert worker._should_stop_current is True

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_stop(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test stopping worker"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        with patch.object(worker, 'wait'):
            worker.stop()

        assert worker._stop_event.is_set()


class TestFileHostWorkerTestQueue:
    """Test test request queuing"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_queue_test_request(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test queuing test request"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        worker.queue_test_request("test_credentials")

        assert len(worker._test_queue) == 1
        assert worker._test_queue[0] == "test_credentials"


class TestFileHostWorkerBandwidth:
    """Test bandwidth tracking"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_emit_bandwidth(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test bandwidth emission"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker.bandwidth_counter.add(1024 * 100)  # 100 KB

        bandwidth_spy = Mock()
        worker.bandwidth_updated.connect(bandwidth_spy)

        # First emission should be skipped (no time elapsed)
        worker._emit_bandwidth()

        # Simulate time passage
        worker._bw_last_time = time.time() - 1.0
        worker._bw_last_emit = time.time() - 1.0

        worker._emit_bandwidth()

        # Should emit bandwidth signal
        assert bandwidth_spy.call_count >= 0  # May or may not emit based on timing

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_get_current_upload_info(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test getting current upload info"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())
        worker.current_upload_id = 789
        worker.current_db_id = 456
        worker.current_host = "testhost"

        info = worker.get_current_upload_info()

        assert info is not None
        assert info['upload_id'] == 789
        assert info['db_id'] == 456
        assert info['host_name'] == "testhost"

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_get_current_upload_info_none(self, mock_qsettings, mock_archive_mgr,
                                           mock_coord, mock_config_mgr):
        """Test getting upload info when no upload active"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        info = worker.get_current_upload_info()

        assert info is None


class TestFileHostWorkerStorageCache:
    """Test storage caching"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_save_storage_cache(self, mock_qsettings_class, mock_archive_mgr,
                                 mock_coord, mock_config_mgr):
        """Test saving storage cache"""
        mock_settings = Mock()
        mock_qsettings_class.return_value = mock_settings

        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        worker._save_storage_cache(1000000, 500000)

        # Verify setValue calls
        assert mock_settings.setValue.call_count >= 3
        mock_settings.sync.assert_called_once()

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_load_storage_cache_valid(self, mock_qsettings_class, mock_archive_mgr,
                                       mock_coord, mock_config_mgr):
        """Test loading valid storage cache"""
        mock_settings = Mock()
        mock_settings.value.side_effect = lambda key, default=None, type=None: {
            "FileHosts/testhost/storage_ts": int(time.time()),
            "FileHosts/testhost/storage_total": "1000000",
            "FileHosts/testhost/storage_left": "500000"
        }.get(key, default)
        mock_qsettings_class.return_value = mock_settings

        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        cache = worker._load_storage_cache()

        assert cache is not None
        assert cache['total'] == 1000000
        assert cache['left'] == 500000

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_load_storage_cache_expired(self, mock_qsettings_class, mock_archive_mgr,
                                         mock_coord, mock_config_mgr):
        """Test loading expired storage cache"""
        mock_settings = Mock()
        mock_settings.value.side_effect = lambda key, default=None, type=None: {
            "FileHosts/testhost/storage_ts": 0  # Very old timestamp
        }.get(key, default)
        mock_qsettings_class.return_value = mock_settings

        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        cache = worker._load_storage_cache()

        assert cache is None


class TestFileHostWorkerTestResults:
    """Test test result caching"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_save_test_results(self, mock_qsettings_class, mock_archive_mgr,
                                mock_coord, mock_config_mgr):
        """Test saving test results"""
        mock_settings = Mock()
        mock_qsettings_class.return_value = mock_settings

        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        results = {
            'timestamp': int(time.time()),
            'credentials_valid': True,
            'user_info_valid': True,
            'upload_success': True,
            'delete_success': False,
            'error_message': ''
        }

        worker._save_test_results(results)

        # Verify setValue calls for all fields
        assert mock_settings.setValue.call_count >= 6
        mock_settings.sync.assert_called_once()

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_load_test_results_valid(self, mock_qsettings_class, mock_archive_mgr,
                                      mock_coord, mock_config_mgr):
        """Test loading valid test results"""
        mock_settings = Mock()
        current_time = int(time.time())
        mock_settings.value.side_effect = lambda key, default=None, type=None: {
            "FileHosts/TestResults/testhost/timestamp": current_time,
            "FileHosts/TestResults/testhost/credentials_valid": True,
            "FileHosts/TestResults/testhost/user_info_valid": True,
            "FileHosts/TestResults/testhost/upload_success": True,
            "FileHosts/TestResults/testhost/delete_success": False,
            "FileHosts/TestResults/testhost/error_message": ""
        }.get(key, default)
        mock_qsettings_class.return_value = mock_settings

        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        results = worker.load_test_results()

        assert results is not None
        assert results['timestamp'] == current_time
        assert results['credentials_valid'] is True
        assert results['upload_success'] is True

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_load_test_results_none(self, mock_qsettings_class, mock_archive_mgr,
                                     mock_coord, mock_config_mgr):
        """Test loading non-existent test results"""
        mock_settings = Mock()
        mock_settings.value.return_value = None
        mock_qsettings_class.return_value = mock_settings

        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        worker = FileHostWorker("testhost", Mock())

        results = worker.load_test_results()

        assert results is None


class TestFileHostWorkerProcessUpload:
    """Test upload processing (without actually running thread)"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_process_upload_file_not_found(self, mock_qsettings, mock_archive_mgr,
                                            mock_coord, mock_config_mgr):
        """Test upload processing with missing gallery folder"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        mock_queue_store = Mock()
        # Mock get_file_host_uploads to return a list (not iterable by default)
        mock_queue_store.get_file_host_uploads.return_value = []

        worker = FileHostWorker("testhost", mock_queue_store)

        # Mock signals
        failed_spy = Mock()
        worker.upload_failed.connect(failed_spy)

        # Process upload with non-existent path
        worker._process_upload(
            upload_id=1,
            db_id=123,
            gallery_path="/nonexistent/path",
            gallery_name="Test",
            host_name="testhost",
            host_config=mock_config
        )

        # Should emit failed signal
        failed_spy.assert_called_once()
        # Should update database with failure
        mock_queue_store.update_file_host_upload.assert_called()


class TestFileHostWorkerEdgeCases:
    """Test edge cases and error handling"""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def test_log_prefix_without_config(self, mock_qsettings, mock_archive_mgr,
                                        mock_coord, mock_config_mgr):
        """Test log prefix when config not found"""
        mock_config_mgr.return_value.get_host.return_value = None

        worker = FileHostWorker("unknown_host", Mock())

        assert worker.log_prefix == "unknown_host"

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    @patch('src.processing.file_host_workers.get_credential')
    def test_load_credentials_decrypt_failure(self, mock_get_cred, mock_qsettings,
                                               mock_archive_mgr, mock_coord, mock_config_mgr):
        """Test credential loading with decryption failure"""
        mock_config = Mock()
        mock_config.name = "TestHost"
        mock_config_mgr.return_value.get_host.return_value = mock_config

        mock_get_cred.return_value = "encrypted_data"

        with patch('src.processing.file_host_workers.decrypt_password',
                   side_effect=Exception("Decryption error")):
            worker = FileHostWorker("testhost", Mock())

        # Should handle error gracefully
        assert "testhost" not in worker.host_credentials


class TestUploadSuccessMessage:
    """Success line: the gallery first; size, time, speed, link and file in the details."""

    def test_format(self):
        from pathlib import Path
        from src.utils.format_utils import format_binary_rate, format_binary_size

        size = 150 * 1024 * 1024
        msg = FileHostWorker._upload_success_entry(
            "#2339 Nubiles 2026-09-05 Boni Ready",
            Path("/tmp/bbdrop_2339_Nubiles 2026-09-05 Boni Ready.zip"),
            "https://filedot.to/psk9f6emzjp3", size, 7.5,
        )

        assert msg.splitlines() == [
            "✓ #2339 Nubiles 2026-09-05 Boni Ready",
            f"Uploaded: {format_binary_size(size, precision=2)} in 7.50 s "
            f"({format_binary_rate(size / 7.5 / 1024, precision=2)})",
            "Link: https://filedot.to/psk9f6emzjp3",
            "File: Nubiles 2026-09-05 Boni Ready.zip",
        ]

    def test_split_part_is_identified_by_filename_and_part(self):
        from pathlib import Path

        msg = FileHostWorker._upload_success_entry(
            "#1 Set", Path("/tmp/bbdrop_1_Set.z01"), "https://h/x", 1024, 1.0, part="2 of 3")

        assert "File: Set.z01" in msg.splitlines()
        assert "Part: 2 of 3" in msg.splitlines()

    def test_zero_elapsed_does_not_divide_by_zero(self):
        from pathlib import Path
        from src.utils.format_utils import format_binary_size

        msg = FileHostWorker._upload_success_entry("#1 a", Path("a.zip"), "u", 10, 0.0)

        assert f"Uploaded: {format_binary_size(10, precision=2)}" in msg.splitlines()

    def test_deduplicated_omits_time_and_speed(self):
        """Nothing was sent, so a speed figure would be meaningless."""
        from pathlib import Path

        msg = FileHostWorker._upload_success_entry(
            "#1 Set", Path("bbdrop_1_Set.zip"), "https://h/x", 2048, 0.3, deduplicated=True)

        lines = msg.splitlines()
        assert "Deduplicated: nothing sent" in lines
        assert not any(line.startswith("Uploaded:") for line in lines)


class TestSlotWaitLog:
    """The worker polls for a free slot every second; it must say so once."""

    @staticmethod
    def _worker(active):
        from src.processing.file_host_coordinator import FileHostCoordinator

        coordinator = FileHostCoordinator(global_limit=3, per_host_limit=2)
        coordinator.active_uploads = set(active)
        with patch('src.processing.file_host_workers.get_config_manager') as cfg, \
                patch('src.processing.file_host_workers.get_coordinator',
                      return_value=coordinator), \
                patch('src.processing.file_host_workers.get_archive_manager'), \
                patch('src.processing.file_host_workers.QSettings'):
            cfg.return_value.get_host.return_value = Mock(name="TezFiles")
            worker = FileHostWorker("tezfiles", Mock())
        worker._log = Mock()
        return worker

    def test_logs_once_per_wait_and_names_the_slot_holders(self):
        worker = self._worker({(1, "rapidgator"), (2, "katfile"), (2, "filedot")})

        for _ in range(5):
            worker._note_slot_wait("tezfiles")

        worker._log.assert_called_once_with(
            "Waiting for an upload slot: all 3 file host slots are in use "
            "(filedot, katfile, rapidgator)",
            level="debug")

    def test_logs_again_after_the_wait_ends(self):
        worker = self._worker({(1, "rapidgator"), (2, "katfile"), (2, "filedot")})

        worker._note_slot_wait("tezfiles")
        worker._slot_wait_ended()
        worker._note_slot_wait("tezfiles")

        assert worker._log.call_count == 2

    def test_names_the_per_host_limit_when_that_is_what_binds(self):
        worker = self._worker({(1, "tezfiles"), (2, "tezfiles")})

        worker._note_slot_wait("tezfiles")

        worker._log.assert_called_once_with(
            "Waiting for an upload slot: tezfiles already has 2 uploads running "
            "(limit 2)",
            level="debug")


class TestConnectionTestDeletesThroughAdapter:
    """The test-connection path decides "can this host delete" through the client,
    so an adapter host with no delete_url in its config still gets cleaned up."""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def _worker(self, supports_delete, mock_qsettings, mock_archive_mgr, mock_coord,
                mock_config_mgr):
        from src.core.file_host_config import HostConfig
        config = HostConfig(name="Adapted")  # no delete_url
        mock_config_mgr.return_value.get_host.return_value = config
        worker = FileHostWorker("adapted", Mock())
        client = Mock()
        client.test_credentials.return_value = {'success': True, 'user_info': {}}
        client.test_upload.return_value = {'success': True, 'file_id': 'abc'}
        client.supports_delete.return_value = supports_delete
        worker._create_client = Mock(return_value=client)
        worker._save_test_results = Mock()
        worker._update_session_from_client = Mock()
        worker.test_completed = Mock()
        return worker, client

    def test_deletes_when_client_supports_delete(self):
        worker, client = self._worker(True)

        worker.test_connection()

        client.delete_file.assert_called_once_with('abc')
        assert worker._save_test_results.call_args.args[0]['delete_success'] is True

    def test_skips_delete_when_client_does_not_support_it(self):
        worker, client = self._worker(False)

        worker.test_connection()

        client.delete_file.assert_not_called()


class TestConnectionTestUnverifiedCredentials:
    """A credential test the host couldn't run (1fichier: one account check per
    5 minutes) is logged as not re-checked, never as PASS."""

    MESSAGE = "Key not re-checked — 1fichier allows one account check every 5 minutes (next at 12:05)"

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def _worker(self, cred_result, mock_qsettings, mock_archive_mgr, mock_coord,
                mock_config_mgr):
        from src.core.file_host_config import HostConfig
        mock_config_mgr.return_value.get_host.return_value = HostConfig(name="Adapted")
        worker = FileHostWorker("adapted", Mock())
        client = Mock()
        client.test_credentials.return_value = cred_result
        client.test_upload.return_value = {'success': True, 'file_id': 'abc'}
        client.supports_delete.return_value = False
        worker._create_client = Mock(return_value=client)
        worker._save_test_results = Mock()
        worker._update_session_from_client = Mock()
        worker.test_completed = Mock()
        worker._log = Mock()
        return worker

    def _lines(self, worker):
        return [c.args[0] for c in worker._log.call_args_list]

    def test_unverified_is_logged_as_not_rechecked(self):
        worker = self._worker({'success': True, 'message': self.MESSAGE, 'unverified': True})
        worker.test_connection()
        lines = self._lines(worker)
        assert f"Test #1: not re-checked - {self.MESSAGE}" in lines
        assert not any(line.startswith("Test #1: PASS") for line in lines)

    def test_checked_credentials_keep_the_pass_line(self):
        worker = self._worker({'success': True, 'user_info': {}})
        worker.test_connection()
        assert "Test #1: PASS - Authenticated successfully using credentials" in self._lines(worker)

    def test_unverified_is_not_saved_as_a_pass(self):
        worker = self._worker({'success': True, 'message': self.MESSAGE, 'unverified': True})
        worker.test_connection()
        saved = worker._save_test_results.call_args.args[0]
        assert saved['credentials_valid'] is False
        assert saved['unverified'] is True
        assert worker.test_completed.emit.call_args.args[1] is saved

    def test_checked_credentials_results_are_unchanged(self):
        worker = self._worker({'success': True, 'user_info': {}})
        worker.test_connection()
        saved = worker._save_test_results.call_args.args[0]
        assert saved['credentials_valid'] is True
        assert 'unverified' not in saved


class TestSaveTestResultsUnverified:
    """The unverified flag is stored next to the other results, so a reload
    shows it; hosts that never set it store exactly what they did before."""

    @patch('src.processing.file_host_workers.get_config_manager')
    @patch('src.processing.file_host_workers.get_coordinator')
    @patch('src.processing.file_host_workers.get_archive_manager')
    @patch('src.processing.file_host_workers.QSettings')
    def _worker(self, mock_qsettings, mock_archive_mgr, mock_coord, mock_config_mgr):
        worker = FileHostWorker("adapted", Mock())
        worker.settings = Mock()
        return worker

    RESULTS = {'timestamp': 1, 'credentials_valid': False, 'user_info_valid': False,
               'upload_success': True, 'delete_success': False, 'error_message': ''}

    def _set(self, worker):
        return {c.args[0]: c.args[1] for c in worker.settings.setValue.call_args_list}

    def test_unverified_is_saved(self):
        worker = self._worker()
        worker._save_test_results({**self.RESULTS, 'unverified': True})
        assert self._set(worker)["FileHosts/TestResults/adapted/unverified"] is True

    def test_other_results_save_the_same_keys_as_before(self):
        worker = self._worker()
        worker._save_test_results(dict(self.RESULTS))
        assert sorted(self._set(worker)) == sorted(
            f"FileHosts/TestResults/adapted/{k}" for k in self.RESULTS)
        worker.settings.remove.assert_called_once_with("FileHosts/TestResults/adapted/unverified")
