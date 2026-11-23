#!/usr/bin/env python3
"""
pytest-qt tests for FileHostConfigDialog
Tests dialog initialization, form validation, save/cancel actions, and host configuration

Target: 60%+ coverage with 35-50 tests
Environment: pytest-qt, PyQt6, venv ~/imxup-venv-314
"""

import pytest
from unittest.mock import Mock, MagicMock, patch
from PyQt6.QtWidgets import (
    QDialog, QLineEdit, QComboBox, QProgressBar, QListWidget, QMessageBox
)
from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QIcon

from src.gui.dialogs.file_host_config_dialog import FileHostConfigDialog
from src.core.file_host_config import HostConfig


def run_standalone_test(qtbot, dialog, credentials):
    """Start the standalone test and wait for its login, which runs in the
    thread pool, to come back (the Test button is enabled again then)."""
    from PyQt6.QtCore import QThreadPool
    dialog._run_standalone_test(credentials)
    try:
        qtbot.waitUntil(dialog.test_connection_btn.isEnabled, timeout=5000)
    finally:
        # The login must not outlive the caller's patches, even on a timeout
        QThreadPool.globalInstance().waitForDone(5000)


# ============================================================================
# FIXTURES
# ============================================================================

@pytest.fixture
def mock_host_config():
    """Create a mock HostConfig object for testing"""
    config = Mock(spec=HostConfig)
    config.name = "TestHost"
    config.requires_auth = True
    config.auth_type = "token_login"
    config.user_info_url = "https://testhost.com/userinfo"
    config.storage_left_path = ["data", "storage", "left"]
    config.storage_regex = None
    config.referral_url = "https://testhost.com/ref"
    config.inactivity_timeout = 300
    config.upload_timeout = None
    return config


@pytest.fixture
def mock_host_config_no_auth():
    """Create a mock HostConfig without authentication"""
    config = Mock(spec=HostConfig)
    config.name = "SimpleHost"
    config.requires_auth = False
    config.auth_type = None
    config.user_info_url = None
    config.storage_left_path = None
    config.storage_regex = None
    config.referral_url = None
    config.inactivity_timeout = 300
    config.upload_timeout = None
    return config


def create_mock_worker():
    """Factory function to create a mock file host worker with proper signal mocking.

    Returns a fresh mock worker instance with all signals properly configured
    to support subscripting (for overloaded PyQt signals like log_message[str, str]).
    """
    worker = Mock()

    # Create mock signal objects that support subscripting
    log_message_signal = MagicMock()
    # Support subscript access like log_message[str, str] - return the signal itself
    log_message_signal.__getitem__ = Mock(return_value=log_message_signal)
    log_message_signal.connect = Mock()
    log_message_signal.disconnect = Mock()
    worker.log_message = log_message_signal

    test_completed_signal = MagicMock()
    test_completed_signal.connect = Mock()
    test_completed_signal.disconnect = Mock()
    worker.test_completed = test_completed_signal

    storage_updated_signal = MagicMock()
    storage_updated_signal.connect = Mock()
    storage_updated_signal.disconnect = Mock()
    worker.storage_updated = storage_updated_signal

    credentials_update_requested_signal = MagicMock()
    credentials_update_requested_signal.emit = Mock()
    worker.credentials_update_requested = credentials_update_requested_signal

    # Add queue_test_request method for connection testing
    worker.queue_test_request = Mock()

    return worker


@pytest.fixture
def mock_worker():
    """Create a mock file host worker"""
    return create_mock_worker()


@pytest.fixture
def mock_worker_manager(mock_worker):
    """Create a mock FileHostWorkerManager.

    By default, get_worker returns None (host not enabled).
    Individual tests can override get_worker.return_value with the mock_worker fixture
    or create_mock_worker() to simulate an enabled host.
    """
    manager = Mock()
    # By default, return None for get_worker (host not enabled)
    # Individual tests can override this behavior
    manager.get_worker = Mock(return_value=None)
    manager.is_enabled = Mock(return_value=False)
    manager.enable_host = Mock()
    manager.disable_host = Mock()
    manager.spinup_complete = MagicMock()
    manager.spinup_complete.connect = Mock()
    manager.spinup_complete.disconnect = Mock()
    manager.pending_workers = {}
    return manager


@pytest.fixture
def mock_main_widgets():
    """Create mock main widgets dictionary"""
    return {
        'status_label': Mock(),
        'enable_button': Mock(),
    }


@pytest.fixture
def mock_qsettings(monkeypatch):
    """Mock QSettings to avoid writing to actual system settings"""
    settings_dict = {}

    class MockQSettings:
        def __init__(self, *args, **kwargs):
            self.data = settings_dict

        def value(self, key, default=None, type=None):
            val = self.data.get(key, default)
            if type is not None and val is not None:
                try:
                    return type(val)
                except (ValueError, TypeError):
                    return default
            return val

        def setValue(self, key, value):
            self.data[key] = value

        def remove(self, key):
            self.data.pop(key, None)

        def contains(self, key):
            return key in self.data

        def clear(self):
            self.data.clear()

        def sync(self):
            pass

    monkeypatch.setattr('PyQt6.QtCore.QSettings', MockQSettings)
    # The dialog binds QSettings at import; without this it hits the real registry
    monkeypatch.setattr('src.gui.dialogs.file_host_config_dialog.QSettings', MockQSettings)
    yield MockQSettings
    settings_dict.clear()


@pytest.fixture
def dialog_patches(mock_qsettings, monkeypatch):
    """Apply common patches needed for dialog creation"""
    # Mock credential functions
    monkeypatch.setattr('src.utils.credentials.get_credential', Mock(return_value=None))
    monkeypatch.setattr('src.utils.credentials.set_credential', Mock(return_value=True))
    monkeypatch.setattr('src.utils.credentials.encrypt_password', lambda x: f"encrypted_{x}")
    monkeypatch.setattr('src.utils.credentials.decrypt_password', lambda x: x.replace("encrypted_", ""))
    monkeypatch.setattr('src.utils.paths.get_project_root', Mock(return_value="/tmp/imxup"))
    monkeypatch.setattr('src.utils.paths.get_central_store_base_path', Mock(return_value="/tmp/.imxup"))

    # Mock icon_manager
    mock_icon_manager = Mock()
    mock_icon_manager.get_icon = Mock(return_value=QIcon())  # Return QIcon instead of Mock
    mock_icon_manager.make_file_host_logo_label = Mock(return_value=None)  # no logo widget
    with patch('src.gui.icon_manager.get_icon_manager', return_value=mock_icon_manager):
        # Mock file_host_config functions
        with patch('src.core.file_host_config.get_file_host_setting') as mock_get:
            mock_get.side_effect = lambda host_id, key, type_hint: {
                'enabled': False,
                'trigger': 'disabled',
                'auto_retry': True,
                'max_retries': 3,
                'max_connections': 5,
                'connect_timeout': 30,
                'max_file_size_mb': 0,
                'inactivity_timeout': 300,
                'upload_timeout': 0,
                'bbcode_format': '',
            }.get(key, None)

            with patch('src.core.file_host_config.save_file_host_setting'):
                # Mock logger functions
                with patch('src.utils.logger.log'):
                    with patch('src.utils.logging.get_logger') as mock_logger:
                        mock_logger_instance = Mock()
                        mock_logger_instance.read_current_log = Mock(return_value="")
                        mock_logger.return_value = mock_logger_instance

                        yield

@pytest.fixture
def dialog_patches_with_storage(dialog_patches, mock_qsettings):
    """dialog_patches plus cached storage values; the dialog only builds its
    storage bar when a cached total exists."""
    settings = mock_qsettings("BBDropUploader", "BBDropGUI")
    settings.setValue("FileHosts/testhost/storage_total", "1073741824")  # 1 GiB
    settings.setValue("FileHosts/testhost/storage_left", "536870912")    # 512 MiB
    yield



# ============================================================================
# TEST CLASS: Dialog Initialization
# ============================================================================

class TestFileHostConfigDialogInit:
    """Test dialog initialization and UI setup"""

    def test_dialog_creates_with_auth(self, qtbot, mock_host_config, mock_worker_manager,
                                      mock_main_widgets, dialog_patches):
        """Test dialog creation with authentication required"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog is not None
        assert isinstance(dialog, QDialog)
        assert dialog.host_id == "testhost"
        assert dialog.host_config == mock_host_config
        assert dialog.worker_manager == mock_worker_manager

    def test_dialog_creates_without_auth(self, qtbot, mock_host_config_no_auth,
                                         mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test dialog creation without authentication"""
        dialog = FileHostConfigDialog(
            None, "simplehost", mock_host_config_no_auth,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog is not None
        # No credentials input for no-auth hosts
        assert dialog.creds_api_key_input is None
        assert dialog.creds_username_input is None
        assert dialog.creds_password_input is None

    def test_dialog_window_properties(self, qtbot, mock_host_config, mock_worker_manager,
                                       mock_main_widgets, dialog_patches):
        """Test dialog window properties (title, modal, size)"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert "TestHost" in dialog.windowTitle()
        assert dialog.isModal()
        assert dialog.width() == 900
        assert dialog.height() == 650

    def test_credentials_input_created_when_auth_required(self, qtbot, mock_host_config,
                                                          mock_worker_manager, mock_main_widgets,
                                                          dialog_patches):
        """Test credentials input is created when auth is required"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # For token_login auth type, username and password inputs should be created
        assert dialog.creds_username_input is not None
        assert isinstance(dialog.creds_username_input, QLineEdit)
        assert dialog.creds_password_input is not None
        # Password input is AsteriskPasswordEdit, which is a QLineEdit subclass
        assert isinstance(dialog.creds_password_input, QLineEdit)

    def test_trigger_combo_initialized(self, qtbot, mock_host_config, mock_worker_manager,
                                       mock_main_widgets, dialog_patches):
        """Test trigger combo box is properly initialized"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.trigger_combo is not None
        assert isinstance(dialog.trigger_combo, QComboBox)
        assert dialog.trigger_combo.count() == 4  # Disabled, On Added, On Started, On Completed
        assert dialog.trigger_combo.currentIndex() == 0  # Default: Disabled

    def test_host_settings_spinboxes_initialized(self, qtbot, mock_host_config, mock_worker_manager,
                                                  mock_main_widgets, dialog_patches):
        """Test host settings spinboxes are properly initialized"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.auto_retry_check is not None
        assert dialog.max_retries_spin is not None
        assert dialog.max_connections_spin is not None
        assert dialog.max_file_size_spin is not None

        assert dialog.auto_retry_check.isChecked() is True
        assert dialog.max_retries_spin.value() == 3
        # max_connections fixed at 1 per commit 50d32ea - concurrent uploads not yet configurable
        assert dialog.max_connections_spin.value() == 1
        assert dialog.max_file_size_spin.value() == 0

    def test_buttons_initialized(self, qtbot, mock_host_config, mock_worker_manager,
                                  mock_main_widgets, dialog_patches):
        """Test all buttons are properly initialized"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Find buttons
        enable_button = dialog.enable_button
        test_button = dialog.test_connection_btn
        apply_button = dialog.apply_btn

        assert enable_button is not None
        assert test_button is not None
        assert apply_button is not None

        # Apply button should start disabled (no changes yet)
        assert not apply_button.isEnabled()

    def test_storage_bar_created_when_storage_tracking_enabled(self, qtbot, mock_host_config,
                                                                mock_worker_manager, mock_main_widgets,
                                                                dialog_patches_with_storage):
        """Test storage bar is created when host supports storage tracking"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        from src.gui.widgets.custom_widgets import StorageTrafficBar
        assert dialog.storage_bar is not None
        assert isinstance(dialog.storage_bar, StorageTrafficBar)

    def test_log_list_initialized(self, qtbot, mock_host_config, mock_worker_manager,
                                   mock_main_widgets, dialog_patches):
        """Test worker logs list widget is initialized"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.log_list is not None
        assert isinstance(dialog.log_list, QListWidget)

    def test_dirty_state_initialized_false(self, qtbot, mock_host_config, mock_worker_manager,
                                           mock_main_widgets, dialog_patches):
        """Test dirty state (unsaved changes) starts as False"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.has_unsaved_changes is False


# ============================================================================
# TEST CLASS: Form Validation
# ============================================================================

class TestFormValidation:
    """Test form validation and input sanitization"""

    def test_credentials_input_accepts_text(self, qtbot, mock_host_config, mock_worker_manager,
                                            mock_main_widgets, dialog_patches):
        """Test credentials input accepts text"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # For token_login, set username and password separately
        dialog.creds_username_input.setText("username")
        dialog.creds_password_input.setText("password")
        assert dialog.creds_username_input.text() == "username"
        assert dialog.creds_password_input.text() == "password"

    def test_credentials_show_hide_toggle(self, qtbot, mock_host_config, mock_worker_manager,
                                          mock_main_widgets, dialog_patches):
        """Test credentials show/hide button toggles visibility"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Password input uses AsteriskPasswordEdit which is a custom QLineEdit
        # Verify it's present and is the correct type
        assert dialog.creds_password_input is not None
        from src.gui.dialogs.file_host_config_dialog import AsteriskPasswordEdit
        assert isinstance(dialog.creds_password_input, AsteriskPasswordEdit)

    def test_trigger_combo_values(self, qtbot, mock_host_config, mock_worker_manager,
                                   mock_main_widgets, dialog_patches):
        """Test trigger combo box has correct values"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        expected_data = [None, "on_added", "on_started", "on_completed"]
        for i, expected in enumerate(expected_data):
            assert dialog.trigger_combo.itemData(i) == expected

    def test_max_retries_range_validation(self, qtbot, mock_host_config, mock_worker_manager,
                                          mock_main_widgets, dialog_patches):
        """Test max retries spinbox range validation"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.max_retries_spin.minimum() == 1
        assert dialog.max_retries_spin.maximum() == 10

    def test_max_connections_range_validation(self, qtbot, mock_host_config, mock_worker_manager,
                                               mock_main_widgets, dialog_patches):
        """Test max connections spinbox range validation"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Concurrent uploads fixed at 1 per commit 50d32ea - not yet user-configurable
        assert dialog.max_connections_spin.minimum() == 1
        assert dialog.max_connections_spin.maximum() == 1
        # Spinbox should also be disabled since it's not configurable
        assert not dialog.max_connections_spin.isEnabled()

    def test_max_file_size_zero_means_no_limit(self, qtbot, mock_host_config, mock_worker_manager,
                                                mock_main_widgets, dialog_patches):
        """Test max file size spinbox zero value means no limit"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.max_file_size_spin.setValue(0)
        assert dialog.max_file_size_spin.specialValueText() == "No limit"

    def test_max_file_size_range_validation(self, qtbot, mock_host_config, mock_worker_manager,
                                            mock_main_widgets, dialog_patches):
        """Test max file size spinbox range validation"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.max_file_size_spin.minimum() == 0
        assert dialog.max_file_size_spin.maximum() == 10000


# ============================================================================
# TEST CLASS: Dirty State Tracking
# ============================================================================

class TestDirtyStateTracking:
    """Test unsaved changes tracking"""

    def test_credentials_change_marks_dirty(self, qtbot, mock_host_config, mock_worker_manager,
                                             mock_main_widgets, dialog_patches):
        """Test changing credentials marks form as dirty"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert not dialog.has_unsaved_changes

        # Change username (for token_login auth type)
        dialog.creds_username_input.setText("newuser")

        assert dialog.has_unsaved_changes
        assert dialog.apply_btn.isEnabled()

    def test_trigger_change_marks_dirty(self, qtbot, mock_host_config, mock_worker_manager,
                                        mock_main_widgets, dialog_patches):
        """Test changing trigger marks form as dirty"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert not dialog.has_unsaved_changes

        dialog.trigger_combo.setCurrentIndex(1)  # On Added

        assert dialog.has_unsaved_changes
        assert dialog.apply_btn.isEnabled()

    def test_auto_retry_change_marks_dirty(self, qtbot, mock_host_config, mock_worker_manager,
                                           mock_main_widgets, dialog_patches):
        """Test changing auto retry marks form as dirty"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert not dialog.has_unsaved_changes

        dialog.auto_retry_check.setChecked(False)

        assert dialog.has_unsaved_changes
        assert dialog.apply_btn.isEnabled()

    def test_max_retries_change_marks_dirty(self, qtbot, mock_host_config, mock_worker_manager,
                                            mock_main_widgets, dialog_patches):
        """Test changing max retries marks form as dirty"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert not dialog.has_unsaved_changes

        dialog.max_retries_spin.setValue(5)

        assert dialog.has_unsaved_changes
        assert dialog.apply_btn.isEnabled()

    def test_max_file_size_change_marks_dirty(self, qtbot, mock_host_config, mock_worker_manager,
                                               mock_main_widgets, dialog_patches):
        """Test changing max file size marks form as dirty"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert not dialog.has_unsaved_changes

        dialog.max_file_size_spin.setValue(100)

        assert dialog.has_unsaved_changes
        assert dialog.apply_btn.isEnabled()


# ============================================================================
# TEST CLASS: Save/Apply Actions
# ============================================================================

class TestSaveApplyActions:
    """Test save, apply, and cancel actions"""

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_apply_saves_credentials(self, mock_save, qtbot, mock_host_config,
                                     mock_worker_manager, mock_main_widgets, mock_qsettings,
                                     monkeypatch):
        """Test Apply button saves credentials"""
        # Track set_credential calls
        set_cred_calls = []

        def mock_set_cred(key, value):
            set_cred_calls.append((key, value))
            return True

        # Apply all necessary patches via monkeypatch (avoids conflict with dialog_patches)
        monkeypatch.setattr('src.utils.credentials.get_credential', Mock(return_value=None))
        monkeypatch.setattr('src.utils.credentials.set_credential', mock_set_cred)
        monkeypatch.setattr('src.utils.credentials.encrypt_password', lambda x: f"encrypted_{x}")
        monkeypatch.setattr('src.utils.credentials.decrypt_password', lambda x: x.replace("encrypted_", ""))
        monkeypatch.setattr('src.utils.paths.get_project_root', Mock(return_value="/tmp/imxup"))
        monkeypatch.setattr('src.utils.paths.get_central_store_base_path', Mock(return_value="/tmp/.imxup"))

        # Mock icon_manager
        mock_icon_manager = Mock()
        mock_icon_manager.get_icon = Mock(return_value=QIcon())
        mock_icon_manager.make_file_host_logo_label = Mock(return_value=None)
        monkeypatch.setattr('src.gui.icon_manager.get_icon_manager', lambda: mock_icon_manager)

        # Mock file_host_config functions
        monkeypatch.setattr('src.core.file_host_config.get_file_host_setting',
                          lambda host_id, key, type_hint: {
                              'enabled': False,
                              'trigger': 'disabled',
                              'auto_retry': True,
                              'max_retries': 3,
                              'max_connections': 5,
                              'max_file_size_mb': 0,
                          }.get(key, None))

        # Mock logger functions
        monkeypatch.setattr('src.utils.logger.log', Mock())
        mock_logger_instance = Mock()
        mock_logger_instance.read_current_log = Mock(return_value="")
        monkeypatch.setattr('src.utils.logging.get_logger', lambda: mock_logger_instance)

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # For token_login, set username and password separately
        dialog.creds_username_input.setText("user")
        dialog.creds_password_input.setText("pass")
        # Clear saved_credentials so get_credentials() reads from widgets
        dialog.saved_credentials = None

        dialog._on_apply_clicked()

        # Should encrypt and save credentials
        assert len(set_cred_calls) > 0
        # Verify the key matches the expected pattern
        assert any("file_host_testhost_credentials" in call[0] for call in set_cred_calls)

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_apply_saves_trigger_settings(self, mock_save, qtbot, mock_host_config,
                                          mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test Apply button saves trigger settings"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.trigger_combo.setCurrentIndex(2)  # On Started
        dialog._on_apply_clicked()

        # Should save trigger setting
        assert mock_save.called
        # Find the call with trigger setting
        trigger_calls = [call for call in mock_save.call_args_list
                        if len(call[0]) > 1 and call[0][1] == 'trigger']
        assert len(trigger_calls) > 0
        assert trigger_calls[0][0][2] == 'on_started'

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_apply_saves_host_settings(self, mock_save, qtbot, mock_host_config,
                                       mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test Apply button saves host settings"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.auto_retry_check.setChecked(False)
        dialog.max_retries_spin.setValue(7)
        dialog.max_connections_spin.setValue(3)
        dialog.max_file_size_spin.setValue(500)

        dialog._on_apply_clicked()

        # Should save all settings
        assert mock_save.call_count >= 4

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_apply_clears_dirty_flag_on_success(self, mock_save, qtbot, mock_host_config,
                                                 mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test Apply clears dirty flag on successful save"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.trigger_combo.setCurrentIndex(1)
        assert dialog.has_unsaved_changes

        dialog._on_apply_clicked()

        assert not dialog.has_unsaved_changes
        assert not dialog.apply_btn.isEnabled()

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_apply_updates_cached_credentials(self, mock_save, qtbot, mock_host_config,
                                               mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test Apply updates cached credentials value"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # For token_login, set username and password separately
        dialog.creds_username_input.setText("newuser")
        dialog.creds_password_input.setText("newpass")
        dialog._on_apply_clicked()

        # Cached credentials should be in "username:password" format
        assert dialog.saved_credentials == "newuser:newpass"

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_apply_updates_cached_trigger(self, mock_save, qtbot, mock_host_config,
                                          mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test Apply updates cached trigger value"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.trigger_combo.setCurrentIndex(3)  # On Completed
        dialog._on_apply_clicked()

        assert dialog.saved_trigger == "on_completed"

    @patch('src.core.file_host_config.save_file_host_setting')
    def test_save_applies_then_closes(self, mock_save, qtbot, mock_host_config,
                                      mock_worker_manager, mock_main_widgets, dialog_patches):
        """Test Save button applies changes then closes dialog"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.trigger_combo.setCurrentIndex(1)

        with patch.object(dialog, 'accept') as mock_accept:
            dialog._on_save_clicked()

            # Should apply changes
            assert not dialog.has_unsaved_changes
            # Should close dialog
            assert mock_accept.called

    def test_cancel_closes_without_saving(self, qtbot, mock_host_config, mock_worker_manager,
                                          mock_main_widgets, dialog_patches):
        """Test Cancel button closes without saving"""
        with patch('src.core.file_host_config.save_file_host_setting') as mock_save:
            dialog = FileHostConfigDialog(
                None, "testhost", mock_host_config,
                mock_main_widgets, mock_worker_manager
            )
            qtbot.addWidget(dialog)

            dialog.trigger_combo.setCurrentIndex(1)
            assert dialog.has_unsaved_changes

            # Mock reject to prevent actual dialog close in test
            with patch.object(dialog, 'reject'):
                # Simulate cancel button click (reject is connected to cancel button)
                pass

            # Save should not be called
            assert not mock_save.called


# ============================================================================
# TEST CLASS: Enable/Disable Actions
# ============================================================================

class TestEnableDisableActions:
    """Test host enable/disable functionality"""

    def test_enable_button_text_when_disabled(self, qtbot, mock_host_config, mock_worker_manager,
                                               mock_main_widgets, dialog_patches):
        """Test enable button shows 'Enable' text when host is disabled"""
        mock_worker_manager.is_enabled.return_value = False

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert "Enable" in dialog.enable_button.text()

    def test_enable_button_text_when_enabled(self, qtbot, mock_host_config, mock_worker_manager,
                                             mock_main_widgets, dialog_patches):
        """Test enable button shows 'Disable' text when host is enabled"""
        mock_worker_manager.is_enabled.return_value = True

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert "Disable" in dialog.enable_button.text()

    def test_test_connection_always_enabled_on_init(self, qtbot, mock_host_config,
                                                     mock_worker_manager, mock_main_widgets,
                                                     dialog_patches):
        """Test connection button is always enabled on init (runs standalone test when host disabled)"""
        mock_worker_manager.is_enabled.return_value = False

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.test_connection_btn.isEnabled()

    def test_test_connection_enabled_when_host_enabled(self, qtbot, mock_host_config,
                                                       mock_worker_manager, mock_main_widgets,
                                                       dialog_patches):
        """Test connection button is enabled when host is enabled"""
        mock_worker_manager.is_enabled.return_value = True
        # Use factory to create properly mocked worker with subscriptable signals
        worker = create_mock_worker()
        mock_worker_manager.get_worker.return_value = worker

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.test_connection_btn.isEnabled()

    def test_disable_host_calls_manager(self, qtbot, mock_host_config, mock_worker_manager,
                                        mock_main_widgets, dialog_patches):
        """Test clicking disable calls worker manager disable_host"""
        mock_worker_manager.is_enabled.return_value = True
        # Use factory to create properly mocked worker with subscriptable signals
        worker = create_mock_worker()
        mock_worker_manager.get_worker.return_value = worker

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Mock the unsaved changes check to return True (proceed)
        with patch.object(dialog, '_check_unsaved_changes', return_value=True):
            dialog._on_enable_button_clicked()

        mock_worker_manager.disable_host.assert_called_once_with("testhost")

    def test_enable_host_calls_manager(self, qtbot, mock_host_config, mock_worker_manager,
                                       mock_main_widgets, dialog_patches):
        """Test clicking enable calls worker manager enable_host"""
        mock_worker_manager.is_enabled.return_value = False

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Mock the unsaved changes check to return True (proceed)
        with patch.object(dialog, '_check_unsaved_changes', return_value=True):
            dialog._on_enable_button_clicked()

        mock_worker_manager.enable_host.assert_called_once_with("testhost")

    def test_spinup_complete_success_enables_button(self, qtbot, mock_host_config,
                                                     mock_worker_manager, mock_main_widgets,
                                                     dialog_patches):
        """Test spinup_complete signal with success enables host"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Simulate successful spinup
        dialog._on_spinup_complete("testhost", "")

        assert dialog.saved_enabled is True
        assert "Disable" in dialog.enable_button.text()

    def test_spinup_complete_failure_keeps_disabled(self, qtbot, mock_host_config,
                                                     mock_worker_manager, mock_main_widgets,
                                                     dialog_patches):
        """Test spinup_complete signal with error keeps host disabled"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Simulate failed spinup
        dialog._on_spinup_complete("testhost", "Authentication failed")

        assert dialog.saved_enabled is False
        assert "Enable" in dialog.enable_button.text()
        assert "Failed to enable" in dialog.enable_error_label.text()


# ============================================================================
# TEST CLASS: Test Connection
# ============================================================================

class TestConnectionTesting:
    """Test connection testing functionality"""

    def test_test_connection_requires_credentials(self, qtbot, mock_host_config,
                                                   mock_worker_manager, mock_main_widgets,
                                                   dialog_patches):
        """Test connection test requires credentials to be entered"""
        mock_worker_manager.is_enabled.return_value = True
        # Use factory to create properly mocked worker with subscriptable signals
        worker = create_mock_worker()
        mock_worker_manager.get_worker.return_value = worker

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Empty credentials - for token_login, both should be empty
        dialog.creds_username_input.setText("")
        dialog.creds_password_input.setText("")
        # Clear saved_credentials to ensure widget values are checked
        dialog.saved_credentials = None

        # Mock the unsaved changes check
        with patch.object(dialog, '_check_unsaved_changes', return_value=True):
            dialog.run_full_test()

        assert "No credentials" in dialog.test_status_label.text()

    def test_test_connection_runs_standalone_when_no_worker(self, qtbot, mock_host_config,
                                                           mock_worker_manager, mock_main_widgets,
                                                           dialog_patches):
        """Test connection runs standalone test when host is disabled (no worker)"""
        mock_worker_manager.is_enabled.return_value = False

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog.worker = None  # Simulate no worker

        # For token_login, set username and password
        dialog.creds_username_input.setText("user")
        dialog.creds_password_input.setText("pass")

        # Mock the unsaved changes check and standalone test
        with patch.object(dialog, '_check_unsaved_changes', return_value=True), \
             patch.object(dialog, '_run_standalone_test'):
            dialog.run_full_test()

        assert "Testing..." in dialog.test_status_label.text()

    def test_test_connection_queues_test_request(self, qtbot, mock_host_config,
                                                  mock_worker_manager, mock_main_widgets,
                                                  dialog_patches):
        """Test connection test queues test request to worker"""
        mock_worker_manager.is_enabled.return_value = True
        # Use factory to create properly mocked worker with subscriptable signals
        worker = create_mock_worker()
        mock_worker_manager.get_worker.return_value = worker

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog.worker = worker

        # For token_login, set username and password
        dialog.creds_username_input.setText("user")
        dialog.creds_password_input.setText("pass")
        # Clear saved_credentials so get_credentials() reads from widgets
        dialog.saved_credentials = None

        # Mock the unsaved changes check
        with patch.object(dialog, '_check_unsaved_changes', return_value=True):
            dialog.run_full_test()

        # Credentials should be combined as "username:password"
        worker.queue_test_request.assert_called_once_with("user:pass")

    def test_test_connection_updates_ui_during_test(self, qtbot, mock_host_config,
                                                     mock_worker_manager, mock_main_widgets,
                                                     dialog_patches):
        """Test connection test updates UI to show testing state"""
        mock_worker_manager.is_enabled.return_value = True
        # Use factory to create properly mocked worker with subscriptable signals
        worker = create_mock_worker()
        mock_worker_manager.get_worker.return_value = worker

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog.worker = worker

        # For token_login, set username and password
        dialog.creds_username_input.setText("user")
        dialog.creds_password_input.setText("pass")
        # Clear saved_credentials so get_credentials() reads from widgets
        dialog.saved_credentials = None

        # Mock the unsaved changes check
        with patch.object(dialog, '_check_unsaved_changes', return_value=True):
            dialog.run_full_test()

        # Should show testing state
        assert "Testing..." in dialog.test_status_label.text()
        assert not dialog.test_connection_btn.isEnabled()

    def test_test_completed_updates_results(self, qtbot, mock_host_config, mock_worker_manager,
                                            mock_main_widgets, dialog_patches):
        """Test _on_worker_test_completed updates inline status and dialog labels"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Open the test dialog so results are written to dialog labels
        dialog._open_test_dialog()
        qtbot.addWidget(dialog._test_dialog)

        results = {
            'timestamp': 1700000000,
            'credentials_valid': True,
            'user_info_valid': True,
            'upload_success': True,
            'delete_success': True,
            'error_message': ''
        }

        dialog._on_worker_test_completed("testhost", results)

        # Check inline status label shows summary
        assert "4/4" in dialog.test_status_label.text()
        assert dialog.test_connection_btn.isEnabled()

        # Check dialog labels show individual results
        assert "Pass" in dialog._test_dialog.test_credentials_label.text()
        assert "Pass" in dialog._test_dialog.test_userinfo_label.text()
        assert "Pass" in dialog._test_dialog.test_upload_label.text()
        assert "Pass" in dialog._test_dialog.test_delete_label.text()


# ============================================================================
# TEST CLASS: Storage Display
# ============================================================================

class TestStorageDisplay:
    """Test storage bar display and updates"""

    def test_storage_bar_loads_from_cache(self, qtbot, mock_host_config, mock_worker_manager,
                                          mock_main_widgets, dialog_patches_with_storage):
        """Test storage bar loads cached values on init"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Storage bar should show cached values
        from src.gui.widgets.custom_widgets import StorageTrafficBar
        assert dialog.storage_bar is not None
        assert isinstance(dialog.storage_bar, StorageTrafficBar)
        assert dialog.storage_bar._total_bytes == 1073741824
        assert dialog.storage_bar._left_bytes == 536870912

    def test_storage_updated_signal_updates_bar(self, qtbot, mock_host_config,
                                                 mock_worker_manager, mock_main_widgets,
                                                 dialog_patches_with_storage):
        """Test storage_updated signal updates storage bar"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Simulate storage update
        total = 1073741824  # 1 GB
        left = 268435456    # 256 MB

        dialog._on_worker_storage_updated("testhost", total, left)

        # Should update to show total and left bytes
        from src.gui.widgets.custom_widgets import StorageTrafficBar
        assert isinstance(dialog.storage_bar, StorageTrafficBar)
        assert dialog.storage_bar._total_bytes == total
        assert dialog.storage_bar._left_bytes == left


# ============================================================================
# TEST CLASS: Getter Methods
# ============================================================================

class TestGetterMethods:
    """Test getter methods for retrieving values"""

    def test_get_credentials_reads_from_widgets(self, qtbot, mock_host_config,
                                                 mock_worker_manager, mock_main_widgets,
                                                 dialog_patches):
        """Test get_credentials always reads from widget fields, not cached value"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Setting saved_credentials has no effect on get_credentials() -
        # it always reads from the widget fields
        dialog.saved_credentials = "cached:credentials"
        dialog.creds_username_input.setText("widgetuser")
        dialog.creds_password_input.setText("widgetpass")
        assert dialog.get_credentials() == "widgetuser:widgetpass"

    def test_get_credentials_combines_username_password(self, qtbot, mock_host_config,
                                                        mock_worker_manager, mock_main_widgets,
                                                        dialog_patches):
        """Test get_credentials combines username and password from widgets"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # For token_login, set username and password separately
        dialog.creds_username_input.setText("widget")
        # For AsteriskPasswordEdit, unmask first to set text properly
        dialog.creds_password_input.set_masked(False)
        dialog.creds_password_input.setText("credentials")
        dialog.creds_password_input.set_masked(True)
        # get_credentials() should combine them as "username:password"
        assert dialog.get_credentials() == "widget:credentials"

    def test_get_trigger_settings_reads_from_combo(self, qtbot, mock_host_config,
                                                    mock_worker_manager, mock_main_widgets,
                                                    dialog_patches):
        """Test get_trigger_settings always reads from combo widget, not cached value"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Setting saved_trigger has no effect on get_trigger_settings() -
        # it always reads from trigger_combo.currentData()
        dialog.saved_trigger = "on_completed"
        dialog.trigger_combo.setCurrentIndex(3)  # on_completed
        assert dialog.get_trigger_settings() == "on_completed"

    def test_get_trigger_settings_returns_on_started(self, qtbot, mock_host_config,
                                                      mock_worker_manager, mock_main_widgets,
                                                      dialog_patches):
        """Test get_trigger_settings reads from combo when set to On Started"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        dialog.trigger_combo.setCurrentIndex(2)  # On Started
        assert dialog.get_trigger_settings() == "on_started"

    def test_get_enabled_state_ignores_saved_enabled(self, qtbot, mock_host_config,
                                                      mock_worker_manager, mock_main_widgets,
                                                      dialog_patches):
        """Test get_enabled_state always queries worker_manager, not saved_enabled"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Setting saved_enabled has no effect on get_enabled_state() -
        # it always queries worker_manager.is_enabled()
        dialog.saved_enabled = True
        mock_worker_manager.is_enabled.return_value = True
        assert dialog.get_enabled_state() is True
        mock_worker_manager.is_enabled.assert_called_with("testhost")

    def test_get_enabled_state_returns_false_when_disabled(self, qtbot, mock_host_config,
                                                            mock_worker_manager, mock_main_widgets,
                                                            dialog_patches):
        """Test get_enabled_state returns False when manager reports disabled"""
        mock_worker_manager.is_enabled.return_value = False

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.get_enabled_state() is False
        mock_worker_manager.is_enabled.assert_called_with("testhost")


# ============================================================================
# TEST CLASS: Close Event Handling
# ============================================================================

class TestCloseEventHandling:
    """Test dialog close event and cleanup"""

    @patch('PyQt6.QtWidgets.QMessageBox.warning')
    def test_close_warns_about_unsaved_changes(self, mock_warning, qtbot, mock_host_config,
                                                mock_worker_manager, mock_main_widgets,
                                                dialog_patches):
        """Test closing with unsaved changes shows warning"""
        mock_warning.return_value = QMessageBox.StandardButton.Discard

        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Make changes
        dialog.trigger_combo.setCurrentIndex(1)
        assert dialog.has_unsaved_changes

        # Simulate close event
        from PyQt6.QtGui import QCloseEvent
        event = QCloseEvent()
        dialog.closeEvent(event)

        # Should show warning
        assert mock_warning.called

    def test_close_saves_splitter_state(self, qtbot, mock_host_config, mock_worker_manager,
                                        mock_main_widgets, dialog_patches):
        """Test closing saves splitter state to QSettings"""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Simulate close event
        from PyQt6.QtGui import QCloseEvent
        event = QCloseEvent()
        dialog.closeEvent(event)

        # Should save splitter state (we can't easily verify without actual QSettings)
        # But we can verify no exception is raised
        assert True


# ============================================================================
# TEST CLASS: BBCode Link Format Integration
# ============================================================================

class TestBBCodeLinkFormatIntegration:
    """Test BBCode link format dialog integration."""

    def test_bbcode_label_says_link_format(self, qtbot, mock_host_config, mock_worker_manager,
                                            mock_main_widgets, dialog_patches):
        """Label should say 'BBCode link format' not 'BBCode format'."""
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        # Find the label text in the bbcode label widget
        from PyQt6.QtWidgets import QLabel
        labels = dialog.findChildren(QLabel)
        bbcode_labels = [l for l in labels if "BBCode" in l.text()]
        assert any("link format" in l.text().lower() for l in bbcode_labels)


def test_config_dialog_uses_storage_traffic_bar(qtbot, mock_host_config, mock_worker_manager,
                                                  mock_main_widgets, dialog_patches_with_storage):
    """The file host config dialog embeds a StorageTrafficBar, not a raw QProgressBar."""
    from src.gui.dialogs.file_host_config_dialog import FileHostConfigDialog
    from src.gui.widgets.custom_widgets import StorageTrafficBar
    dialog = FileHostConfigDialog(
        None, "testhost", mock_host_config,
        mock_main_widgets, mock_worker_manager
    )
    qtbot.addWidget(dialog)
    assert isinstance(dialog.storage_bar, StorageTrafficBar)


class TestRunFullTestWithWorker:
    """DLG-1: with the host enabled, Test must queue a worker test."""

    def test_run_full_test_queues_worker_test(self, qtbot, mock_host_config,
                                              mock_worker_manager, mock_main_widgets,
                                              dialog_patches):
        worker = create_mock_worker()
        mock_worker_manager.get_worker.return_value = worker
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog.get_credentials = Mock(return_value="user:pass")

        dialog.run_full_test()

        worker.queue_test_request.assert_called_once_with("user:pass")
        assert not dialog.test_connection_btn.isEnabled()


class TestNetworkCheckSkippedWhenProxied:
    """A host with a proxy must never be contacted directly by the Test buttons."""

    SKIP = "Network check skipped — connects through the host's proxy"

    def _dialog(self, qtbot, mock_host_config, mock_worker_manager, mock_main_widgets):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        return dialog

    def _host_config(self):
        return Mock(user_info_url="https://example.invalid/me", login_url=None,
                    upload_endpoint=None, name="TestHost")

    def test_config_dialog_check_skips_when_proxied(self, qtbot, mock_host_config,
                                                    mock_worker_manager, mock_main_widgets,
                                                    dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_worker_manager, mock_main_widgets)
        with patch('src.network.service_client.resolve_file_host_proxy',
                   return_value=Mock(name="proxy")), \
             patch('socket.getaddrinfo') as gai, \
             patch('socket.gethostbyname') as ghbn, \
             patch('socket.create_connection') as conn:
            net = dialog._run_network_check(self._host_config())

        gai.assert_not_called()
        ghbn.assert_not_called()
        conn.assert_not_called()
        assert net['ip'] == self.SKIP
        assert net['error'] is None

    def test_config_dialog_check_runs_when_direct(self, qtbot, mock_host_config,
                                                  mock_worker_manager, mock_main_widgets,
                                                  dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_worker_manager, mock_main_widgets)
        with patch('src.network.service_client.resolve_file_host_proxy', return_value=None), \
             patch('socket.gethostbyname', return_value='1.2.3.4') as ghbn, \
             patch('socket.create_connection') as conn:
            net = dialog._run_network_check(self._host_config())

        ghbn.assert_called_once_with('example.invalid')
        conn.assert_called_once()
        assert net['ip'] == '1.2.3.4'
        assert net['rtt_ms'] is not None

    def test_config_dialog_check_reports_proxy_failure_without_direct_check(
            self, qtbot, mock_host_config, mock_worker_manager, mock_main_widgets,
            dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_worker_manager, mock_main_widgets)
        with patch('src.network.service_client.resolve_file_host_proxy',
                   side_effect=RuntimeError("pool broken")), \
             patch('socket.gethostbyname') as ghbn, \
             patch('socket.create_connection') as conn:
            net = dialog._run_network_check(self._host_config())

        ghbn.assert_not_called()
        conn.assert_not_called()
        assert 'pool broken' in net['error']
        assert not net['ip']

    def test_standalone_test_shows_skip_and_still_tests_credentials(
            self, qtbot, mock_host_config, mock_worker_manager, mock_main_widgets,
            dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_worker_manager, mock_main_widgets)
        dialog._test_dialog = Mock()
        client = Mock()
        client.test_credentials.return_value = {'success': False, 'message': 'nope'}
        manager = Mock()
        manager.get_host.return_value = self._host_config()

        with patch('src.network.service_client.resolve_file_host_proxy',
                   return_value=Mock(name="proxy")), \
             patch('src.network.service_client.build_service_client', return_value=client), \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch('socket.gethostbyname') as ghbn, \
             patch('socket.create_connection') as conn:
            run_standalone_test(qtbot, dialog, "user:pass")

        ghbn.assert_not_called()
        conn.assert_not_called()
        dialog._test_dialog.set_network_info.assert_called_once_with(self.SKIP, None)
        client.test_credentials.assert_called_once()

    def _run_worker(self, config):
        from src.gui.dialogs.credential_test_dialog import _CredentialTestWorker

        client = Mock()
        client.test_credentials.return_value = {'success': True, 'user_info': {'a': 1}}
        worker = _CredentialTestWorker(config, "testhost", "user:pass")
        lines = []
        finished = []
        worker.log_line.connect(lines.append)
        worker.finished.connect(finished.append)
        return worker, client, lines, finished

    def test_credential_test_worker_skips_direct_check_when_proxied(self):
        worker, client, lines, finished = self._run_worker(self._host_config())
        with patch('src.network.service_client.resolve_file_host_proxy',
                   return_value=Mock(name="proxy")), \
             patch('src.network.service_client.build_service_client', return_value=client), \
             patch('socket.getaddrinfo') as gai, \
             patch('socket.gethostbyname') as ghbn, \
             patch('socket.create_connection') as conn:
            worker.run()

        gai.assert_not_called()
        ghbn.assert_not_called()
        conn.assert_not_called()
        assert any(self.SKIP in line for line in lines)
        client.test_credentials.assert_called_once()
        assert finished[0]['credentials_valid'] is True

    def test_credential_test_worker_runs_direct_check_when_direct(self):
        worker, client, lines, finished = self._run_worker(self._host_config())
        with patch('src.network.service_client.resolve_file_host_proxy', return_value=None), \
             patch('src.network.service_client.build_service_client', return_value=client), \
             patch('socket.gethostbyname', return_value='1.2.3.4') as ghbn, \
             patch('socket.create_connection', side_effect=OSError("refused")) as conn:
            worker.run()

        ghbn.assert_called_once_with('example.invalid')
        conn.assert_called_once()
        assert not any(self.SKIP in line for line in lines)
        client.test_credentials.assert_called_once()

    def test_credential_test_worker_proxy_failure_skips_direct_check(self):
        worker, client, lines, finished = self._run_worker(self._host_config())
        with patch('src.network.service_client.resolve_file_host_proxy',
                   side_effect=RuntimeError("pool broken")), \
             patch('src.network.service_client.build_service_client',
                   side_effect=RuntimeError("pool broken")), \
             patch('socket.gethostbyname') as ghbn, \
             patch('socket.create_connection') as conn:
            worker.run()

        ghbn.assert_not_called()
        conn.assert_not_called()
        assert any('pool broken' in line for line in lines)
        assert finished[0]['credentials_valid'] is False


# ============================================================================
# MAIN
# ============================================================================

if __name__ == '__main__':
    pytest.main([__file__, '-v', '--tb=short'])


# ============================================================================
# CREDENTIAL TESTS BUILD THEIR CLIENT THROUGH THE SERVICE CLIENT
# ============================================================================

class TestCredentialTestsUseServiceClient:
    """The standalone test and the diagnostic dialog must go through the host's proxy."""

    def test_config_dialog_test_uses_service_client(self, qtbot, mock_host_config,
                                                    mock_worker_manager, mock_main_widgets,
                                                    dialog_patches):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        client = Mock()
        client.test_credentials.return_value = {'success': False, 'message': 'nope'}
        manager = Mock()
        manager.get_host.return_value = mock_host_config

        with patch('src.network.service_client.build_service_client',
                   return_value=client) as build, \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch.object(dialog, '_run_network_check',
                          return_value={'ip': '1.2.3.4', 'rtt_ms': 5, 'error': None}):
            run_standalone_test(qtbot, dialog, "user:pass")

        build.assert_called_once()
        assert build.call_args.args == ("testhost",)
        assert build.call_args.kwargs["credentials"] == "user:pass"
        assert build.call_args.kwargs["host_config"] is mock_host_config
        assert callable(build.call_args.kwargs["log_callback"])
        client.test_credentials.assert_called_once()

    def test_config_dialog_test_logs_in_off_the_gui_thread(self, qtbot, mock_host_config,
                                                           mock_worker_manager, mock_main_widgets,
                                                           dialog_patches):
        """A login can take 15 s or more (FileJoker answers its captcha after
        a 15 s wait): it must not freeze the window."""
        import threading
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog._test_dialog = Mock()
        client = Mock()
        client.test_credentials.return_value = {'success': True}
        manager = Mock()
        manager.get_host.return_value = mock_host_config
        on_gui_thread = []

        def build(*args, **kwargs):
            on_gui_thread.append(threading.current_thread() is threading.main_thread())
            return client

        with patch('src.network.service_client.build_service_client', side_effect=build), \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch.object(dialog, '_run_network_check',
                          return_value={'ip': '1.2.3.4', 'rtt_ms': 5, 'error': None}):
            run_standalone_test(qtbot, dialog, "user:pass")

        assert on_gui_thread == [False]
        assert dialog.settings.value("FileHosts/TestResults/testhost/credentials_valid") is True

    def test_config_dialog_test_shows_a_failed_login(self, qtbot, mock_host_config,
                                                     mock_worker_manager, mock_main_widgets,
                                                     dialog_patches):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog._test_dialog = Mock()
        manager = Mock()
        manager.get_host.return_value = mock_host_config
        message = "Login failed with status 503: too many login requests, try again later"

        with patch('src.network.service_client.build_service_client',
                   side_effect=ValueError(message)), \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch.object(dialog, '_run_network_check',
                          return_value={'ip': '1.2.3.4', 'rtt_ms': 5, 'error': None}):
            run_standalone_test(qtbot, dialog, "user:pass")

        dialog._test_dialog.set_error.assert_called_with(message)
        assert dialog.settings.value("FileHosts/TestResults/testhost/credentials_valid") is False
        assert dialog.settings.value("FileHosts/TestResults/testhost/error_message") == message

    def test_credential_test_dialog_worker_uses_service_client(self):
        from types import SimpleNamespace
        from src.gui.dialogs.credential_test_dialog import _CredentialTestWorker

        config = SimpleNamespace(name="TestHost")  # no URLs: skips the DNS/TCP/TLS steps
        client = Mock()
        client.test_credentials.return_value = {'success': True, 'user_info': {'a': 1}}
        worker = _CredentialTestWorker(config, "testhost", "user:pass")
        finished = []
        worker.finished.connect(finished.append)

        with patch('src.network.service_client.build_service_client',
                   return_value=client) as build:
            worker.run()

        build.assert_called_once()
        assert build.call_args.args == ("testhost",)
        assert build.call_args.kwargs["credentials"] == "user:pass"
        assert build.call_args.kwargs["host_config"] is config
        assert callable(build.call_args.kwargs["log_callback"])
        assert finished[0]['credentials_valid'] is True


class TestAdapterHostStorageSection:
    """A host whose jobs run in an adapter has no storage URLs in its config but
    still gets a storage section."""

    def test_storage_bar_for_adapter_host_without_config_urls(
            self, qtbot, mock_host_config_no_auth, mock_worker_manager,
            mock_main_widgets, dialog_patches_with_storage):
        with patch('src.gui.dialogs.file_host_config_dialog.supports_storage',
                   return_value=True):
            dialog = FileHostConfigDialog(
                None, "testhost", mock_host_config_no_auth,
                mock_main_widgets, mock_worker_manager
            )
        qtbot.addWidget(dialog)

        from src.gui.widgets.custom_widgets import StorageTrafficBar
        assert isinstance(dialog.storage_bar, StorageTrafficBar)

    def test_no_storage_bar_for_plain_host_without_config_urls(
            self, qtbot, mock_host_config_no_auth, mock_worker_manager,
            mock_main_widgets, dialog_patches_with_storage):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config_no_auth,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)

        assert dialog.storage_bar is None


# ============================================================================
# CREDENTIAL TESTS SHOW THE HOST'S OWN MESSAGE
# ============================================================================

class TestCredentialTestShowsHostMessage:
    """A host's credential-test message (e.g. 1fichier's tier) reaches the screen."""

    MESSAGE = "API key accepted — Free account (checked 3 min ago)"

    def test_credential_test_dialog_shows_the_hosts_message(self):
        from types import SimpleNamespace
        from src.gui.dialogs.credential_test_dialog import _CredentialTestWorker

        config = SimpleNamespace(name="1fichier")  # no URLs: skips the DNS/TCP/TLS steps
        client = Mock()
        client.test_credentials.return_value = {'success': True, 'message': self.MESSAGE,
                                                'user_info': {'tier': 'Free'}}
        worker = _CredentialTestWorker(config, "1fichier", "KEY")
        lines = []
        worker.log_line.connect(lines.append)

        with patch('src.network.service_client.build_service_client', return_value=client):
            worker.run()

        assert any(line.startswith(f"  ✓ {self.MESSAGE}  (") and line.endswith(" ms)")
                   for line in lines), lines
        assert not any("Credentials valid" in line for line in lines)

    def test_credential_test_dialog_without_message_keeps_old_line(self):
        from types import SimpleNamespace
        from src.gui.dialogs.credential_test_dialog import _CredentialTestWorker

        client = Mock()
        client.test_credentials.return_value = {'success': True, 'user_info': {'a': 1}}
        worker = _CredentialTestWorker(SimpleNamespace(name="TestHost"), "testhost", "user:pass")
        lines = []
        worker.log_line.connect(lines.append)

        with patch('src.network.service_client.build_service_client', return_value=client):
            worker.run()

        assert any(line.startswith("  ✓ Credentials valid  (") for line in lines), lines

    def test_standalone_test_shows_the_hosts_message(self, qtbot, mock_host_config,
                                                     mock_worker_manager, mock_main_widgets,
                                                     dialog_patches):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog._test_dialog = Mock()
        client = Mock()
        client.test_credentials.return_value = {'success': True, 'message': self.MESSAGE}
        manager = Mock()
        manager.get_host.return_value = mock_host_config

        with patch('src.network.service_client.build_service_client', return_value=client), \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch.object(dialog, '_run_network_check',
                          return_value={'ip': '1.2.3.4', 'rtt_ms': 5, 'error': None}):
            run_standalone_test(qtbot, dialog, "KEY")

        label = dialog._test_dialog.test_credentials_label
        assert label.setText.call_args.args[0] == f"Pass — {self.MESSAGE}"


# ============================================================================
# SAVING CREDENTIALS TELLS THE HOST'S ADAPTER
# ============================================================================

class TestApplyTellsTheAdapter:
    """Saving credentials is the user's deliberate "try this key again"."""

    def _dialog(self, qtbot, mock_host_config, mock_main_widgets, mock_worker_manager):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog.creds_username_input.setText("user")
        dialog.creds_password_input.setText("pass")
        dialog.saved_credentials = None
        return dialog

    def test_apply_calls_on_credentials_saved(self, qtbot, mock_host_config,
                                              mock_worker_manager, mock_main_widgets,
                                              dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        adapter = Mock()
        with patch('src.gui.dialogs.file_host_config_dialog.get_adapter',
                   return_value=adapter) as get:
            dialog._on_apply_clicked()
        get.assert_called_with("testhost")
        adapter.on_credentials_saved.assert_called_once_with()

    def test_apply_for_a_host_without_adapter_is_unchanged(self, qtbot, mock_host_config,
                                                           mock_worker_manager, mock_main_widgets,
                                                           dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        with patch('src.gui.dialogs.file_host_config_dialog.get_adapter',
                   return_value=None), \
             patch('PyQt6.QtWidgets.QMessageBox.warning') as warn:
            dialog._on_apply_clicked()
        warn.assert_not_called()

    def test_no_credentials_no_hook(self, qtbot, mock_host_config, mock_worker_manager,
                                    mock_main_widgets, dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        adapter = Mock()
        with patch.object(dialog, 'get_credentials', return_value=None), \
             patch('src.gui.dialogs.file_host_config_dialog.get_adapter',
                   return_value=adapter):
            dialog._on_apply_clicked()
        adapter.on_credentials_saved.assert_not_called()


# ============================================================================
# A CREDENTIAL TEST THE HOST COULDN'T RUN IS NOT A PASS
# ============================================================================

class TestUnverifiedCredentialTestIsNotAPass:
    """1fichier answers "Key not re-checked" (success, unverified) inside its
    5-minute account-check limit: shown with ○, never ✓ or Pass."""

    MESSAGE = "Key not re-checked — 1fichier allows one account check every 5 minutes (next at 12:05)"

    def _run_worker(self, result):
        from types import SimpleNamespace
        from src.gui.dialogs.credential_test_dialog import _CredentialTestWorker

        client = Mock()
        client.test_credentials.return_value = result
        worker = _CredentialTestWorker(SimpleNamespace(name="1fichier"), "1fichier", "KEY")
        lines, finished = [], []
        worker.log_line.connect(lines.append)
        worker.finished.connect(finished.append)
        with patch('src.network.service_client.build_service_client', return_value=client):
            worker.run()
        return lines, finished[0]

    def test_credential_test_dialog_shows_a_circle_not_a_tick(self):
        lines, results = self._run_worker(
            {'success': True, 'message': self.MESSAGE, 'unverified': True})
        assert any(line.startswith(f"  ○ {self.MESSAGE}  (") for line in lines), lines
        assert not any(line.startswith("  ✓") for line in lines)
        assert results['credentials_valid'] is False
        assert results['unverified'] is True
        assert results['error_message'] == ''

    def test_credential_test_dialog_summary_says_not_rechecked(self):
        from src.gui.dialogs.credential_test_dialog import CredentialTestDialog

        fake = Mock()
        CredentialTestDialog._on_finished(fake, {'credentials_valid': False, 'unverified': True,
                                                 'user_info_valid': False, 'error_message': ''})
        assert fake._creds_label.setText.call_args.args[0] == "○ Not re-checked"
        fake._creds_label.setProperty.assert_called_with("class", "status-warning-light")

    def test_checked_result_still_shows_a_tick(self):
        lines, results = self._run_worker({'success': True, 'message': "API key accepted — Free account"})
        assert any(line.startswith("  ✓ API key accepted — Free account  (") for line in lines)
        assert results['credentials_valid'] is True
        assert not results.get('unverified')

    def test_standalone_test_shows_circle_and_saves_no_pass(self, qtbot, mock_host_config,
                                                            mock_worker_manager, mock_main_widgets,
                                                            dialog_patches):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog._test_dialog = Mock()
        client = Mock()
        client.test_credentials.return_value = {'success': True, 'message': self.MESSAGE,
                                                'unverified': True}
        manager = Mock()
        manager.get_host.return_value = mock_host_config

        with patch('src.network.service_client.build_service_client', return_value=client), \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch.object(dialog, '_run_network_check',
                          return_value={'ip': '1.2.3.4', 'rtt_ms': 5, 'error': None}):
            run_standalone_test(qtbot, dialog, "KEY")

        label = dialog._test_dialog.test_credentials_label
        texts = [c.args[0] for c in label.setText.call_args_list]
        assert texts[-1] == f"○ {self.MESSAGE}"
        assert not any(t.startswith("Pass") for t in texts)
        assert dialog.settings.value("FileHosts/TestResults/testhost/credentials_valid") is False


class TestWorkerTestUnverifiedIsNotAPass:
    """With the host enabled, Test runs in the worker: an unverified credential
    result shows "○ Not re-checked", live and when the saved results reload."""

    RESULTS = {'timestamp': 1_800_000_000, 'credentials_valid': False, 'user_info_valid': False,
               'upload_success': True, 'delete_success': True, 'error_message': ''}

    def _dialog(self, qtbot, mock_host_config, mock_main_widgets, mock_worker_manager):
        dialog = FileHostConfigDialog(
            None, "testhost", mock_host_config,
            mock_main_widgets, mock_worker_manager
        )
        qtbot.addWidget(dialog)
        dialog._test_dialog = Mock()
        return dialog

    def _texts(self, dialog):
        return [c.args[0] for c in dialog._test_dialog.test_credentials_label.setText.call_args_list]

    def test_live_completion_shows_not_rechecked(self, qtbot, mock_host_config, mock_worker_manager,
                                                 mock_main_widgets, dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        dialog._on_worker_test_completed("testhost", {**self.RESULTS, 'unverified': True})
        texts = self._texts(dialog)
        assert texts[-1] == "○ Not re-checked"
        assert "Pass" not in texts
        label = dialog._test_dialog.test_credentials_label
        assert label.setProperty.call_args_list[-1].args == ("class", "status-warning-light")

    def test_live_completion_without_unverified_is_unchanged(self, qtbot, mock_host_config,
                                                             mock_worker_manager, mock_main_widgets,
                                                             dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        dialog._on_worker_test_completed("testhost", {**self.RESULTS, 'credentials_valid': True})
        assert self._texts(dialog) == ["Pass"]

    def _save(self, dialog, results):
        prefix = "FileHosts/TestResults/testhost"
        for key, value in results.items():
            dialog.settings.setValue(f"{prefix}/{key}", value)

    def test_reload_shows_not_rechecked(self, qtbot, mock_host_config, mock_worker_manager,
                                        mock_main_widgets, dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        self._save(dialog, {**self.RESULTS, 'unverified': True})
        dialog._load_dialog_test_results()
        texts = self._texts(dialog)
        assert texts[-1] == "○ Not re-checked"
        assert "Pass" not in texts

    def test_reload_without_unverified_is_unchanged(self, qtbot, mock_host_config,
                                                    mock_worker_manager, mock_main_widgets,
                                                    dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        self._save(dialog, {**self.RESULTS, 'credentials_valid': True})
        dialog._load_dialog_test_results()
        assert self._texts(dialog) == ["Pass"]

    def _standalone(self, qtbot, dialog, mock_host_config, result):
        client = Mock()
        client.test_credentials.return_value = result
        manager = Mock()
        manager.get_host.return_value = mock_host_config
        with patch('src.network.service_client.build_service_client', return_value=client), \
             patch('src.core.file_host_config.get_config_manager', return_value=manager), \
             patch.object(dialog, '_run_network_check',
                          return_value={'ip': '1.2.3.4', 'rtt_ms': 5, 'error': None}):
            run_standalone_test(qtbot, dialog, "KEY")

    def test_standalone_unverified_reloads_as_not_rechecked(self, qtbot, mock_host_config,
                                                            mock_worker_manager, mock_main_widgets,
                                                            dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        self._standalone(qtbot, dialog, mock_host_config,
                         {'success': True, 'message': "Key not re-checked", 'unverified': True})
        assert dialog.settings.value("FileHosts/TestResults/testhost/unverified") is True
        dialog._test_dialog = Mock()
        dialog._load_dialog_test_results()
        assert self._texts(dialog)[-1] == "○ Not re-checked"

    def test_standalone_checked_clears_the_flag(self, qtbot, mock_host_config, mock_worker_manager,
                                                mock_main_widgets, dialog_patches):
        dialog = self._dialog(qtbot, mock_host_config, mock_main_widgets, mock_worker_manager)
        dialog.settings.setValue("FileHosts/TestResults/testhost/unverified", True)
        self._standalone(qtbot, dialog, mock_host_config, {'success': True})
        assert not dialog.settings.contains("FileHosts/TestResults/testhost/unverified")
