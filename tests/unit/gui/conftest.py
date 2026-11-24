#!/usr/bin/env python3
"""
pytest fixtures for unit tests in tests/unit/gui/

This conftest provides fixtures needed by settings_dialog tests and other
GUI unit tests in this directory.
"""

import os
import sys
import configparser
from pathlib import Path
from typing import Generator

import pytest

# Ensure Qt uses offscreen platform for headless testing
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")



# Add src to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent))


@pytest.fixture
def temp_config_dir(tmp_path) -> Generator[Path, None, None]:
    """
    Temporary configuration directory for testing.
    Creates a clean config directory that's cleaned up after tests.
    """
    config_dir = tmp_path / ".bbdrop"
    config_dir.mkdir(parents=True, exist_ok=True)
    yield config_dir


@pytest.fixture
def mock_config_file(temp_config_dir) -> Generator[Path, None, None]:
    """
    Create a temporary bbdrop.ini config file for testing.
    Returns path to the config file.
    """
    config_path = temp_config_dir / "bbdrop.ini"
    config = configparser.ConfigParser()

    config['credentials'] = {
        'username': 'testuser',
        'password': 'testpass',
        'api_key': 'testapikey',
    }

    config['templates'] = {
        'default': '[b]{name}[/b]',
    }

    config['SCANNING'] = {
        'fast_scanning': 'true',
        'sampling_method': '0',
        'sampling_fixed_count': '25',
        'sampling_percentage': '10',
        'exclude_first': 'false',
        'exclude_last': 'false',
        'exclude_small_images': 'false',
        'exclude_small_threshold': '50',
        'exclude_patterns': '',
        'exclude_outliers': 'false',
        'average_method': '1',
    }

    config['HOOKS'] = {
        'execution_mode': 'parallel',
        'added_enabled': 'false',
        'added_command': '',
        'added_show_console': 'false',
        'started_enabled': 'false',
        'started_command': '',
        'completed_enabled': 'false',
        'completed_command': '',
    }

    config['upload'] = {
        'timeout': '30',
        'retries': '3',
        'batch_size': '5',
    }

    with open(config_path, 'w') as f:
        config.write(f)

    yield config_path


@pytest.fixture
def mock_bbdrop_functions(monkeypatch, tmp_path):
    """
    Mock core bbdrop functions to avoid external dependencies.
    Patches common functions from the bbdrop module.
    """
    config_path = tmp_path / ".bbdrop"
    config_path.mkdir(parents=True, exist_ok=True)

    # Mock credential functions (accept optional host_id parameter)
    monkeypatch.setattr('src.utils.credentials.get_credential', lambda x, host_id=None: None)
    monkeypatch.setattr('src.utils.credentials.set_credential', lambda x, y, host_id=None: True)
    monkeypatch.setattr('src.utils.credentials.remove_credential', lambda x, host_id=None: True)
    monkeypatch.setattr('src.utils.credentials.encrypt_password', lambda x: f"encrypted_{x}")
    monkeypatch.setattr('src.utils.credentials.decrypt_password', lambda x: x.replace("encrypted_", ""))

    # Mock path functions
    monkeypatch.setattr('src.utils.paths.get_config_path', lambda: str(config_path / "bbdrop.ini"))
    monkeypatch.setattr('src.utils.paths.get_project_root', lambda: str(tmp_path))
    monkeypatch.setattr('src.utils.paths.get_central_store_base_path', lambda: str(config_path))
    monkeypatch.setattr('src.utils.paths.get_default_central_store_base_path', lambda: str(config_path))
    monkeypatch.setattr('src.utils.paths.get_base_path', lambda: str(config_path))

    # Mock version function
    monkeypatch.setattr('src.utils.paths.get_version', lambda: '1.0.0-test')

    # Prevent Tor probe background thread from running during tests
    monkeypatch.setattr(
        'src.gui.settings.proxy_tab.ProxySettingsWidget._check_tor_status',
        lambda self: None
    )


@pytest.fixture
def default_settings():
    """Return default settings values for testing"""
    return {
        'max_retries': 3,
        'parallel_batch_size': 4,
        'upload_connect_timeout': 30,
        'upload_read_timeout': 90,
        'thumbnail_size': 4,
        'thumbnail_format': 2,
        'confirm_delete': True,
        'auto_rename': True,
        'auto_regenerate_bbcode': True,
        'auto_start_upload': False,
        'auto_clear_completed': False,
        'store_in_uploaded': True,
        'store_in_central': True,
    }


@pytest.fixture(autouse=True)
def mock_tab_config_paths(monkeypatch, tmp_path):
    """Patch get_config_path and load_user_defaults at the correct tab module namespaces.

    After the settings dialog refactor, these functions are no longer imported in
    settings_dialog.py — they're imported at the top level of individual tab modules
    (general_tab, scanning_tab, hooks_tab). Tests must patch them there.
    """
    config_dir = tmp_path / ".bbdrop_settings_test"
    config_dir.mkdir(exist_ok=True)
    config_file = config_dir / "bbdrop.ini"

    config = configparser.ConfigParser()
    config['SCANNING'] = {
        'fast_scanning': 'true', 'sampling_method': '0',
        'sampling_fixed_count': '25', 'sampling_percentage': '10',
        'exclude_first': 'false', 'exclude_last': 'false',
        'exclude_small_images': 'false', 'exclude_small_threshold': '50',
        'exclude_patterns': '', 'exclude_outliers': 'false',
        'average_method': '1',
    }
    config['HOOKS'] = {
        'execution_mode': 'parallel',
        'added_enabled': 'false', 'added_command': '', 'added_show_console': 'false',
        'started_enabled': 'false', 'started_command': '',
        'completed_enabled': 'false', 'completed_command': '',
    }
    with open(config_file, 'w') as f:
        config.write(f)

    config_path = str(config_file)

    monkeypatch.setattr('src.gui.settings.general_tab.get_config_path', lambda: config_path)
    monkeypatch.setattr('src.gui.settings.general_tab.load_user_defaults', lambda: {})
    monkeypatch.setattr('src.gui.settings.scanning_tab.get_config_path', lambda: config_path)
    monkeypatch.setattr('src.gui.settings.hooks_tab.get_config_path', lambda: config_path)


@pytest.fixture(autouse=True)
def mock_qmessagebox_for_unit_tests(monkeypatch):
    """
    CRITICAL: Mock QMessageBox to prevent modal dialogs from blocking test teardown.

    Many dialogs show confirmation messages in closeEvent, which blocks pytest-qt's
    internal _close_widgets() function during teardown.

    This fixture auto-returns Discard for all warning/question dialogs.
    """
    from PyQt6.QtWidgets import QMessageBox

    def mock_warning(*args, **kwargs):
        return QMessageBox.StandardButton.Discard

    def mock_question(*args, **kwargs):
        return QMessageBox.StandardButton.Yes

    def mock_information(*args, **kwargs):
        return QMessageBox.StandardButton.Ok

    def mock_critical(*args, **kwargs):
        return QMessageBox.StandardButton.Ok

    # Patch all static dialog methods
    monkeypatch.setattr(QMessageBox, 'warning', mock_warning)
    monkeypatch.setattr(QMessageBox, 'question', mock_question)
    monkeypatch.setattr(QMessageBox, 'information', mock_information)
    monkeypatch.setattr(QMessageBox, 'critical', mock_critical)

    # Patch instance methods to prevent blocking modal dialogs during teardown.
    # ComprehensiveSettingsDialog.closeEvent -> save_current_tab -> general_tab.save_settings()
    # uses QMessageBox().exec() which blocks indefinitely in offscreen/headless mode.
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: 0)
    monkeypatch.setattr(QMessageBox, 'open', lambda self: None)

    yield


@pytest.fixture(autouse=True)
def auto_shutdown_bbdrop_windows():
    """Auto-shutdown any BBDropGUI instances after each test to prevent
    background threads from crashing xdist workers."""
    yield
    # No main window module loaded means no BBDropGUI can exist. Importing it
    # here would load main_window and everything it imports while a test's
    # monkeypatches (e.g. a fake QSettings) are still active, and those
    # modules would keep the fake for the rest of the run.
    import sys
    if 'src.gui.main_window' not in sys.modules:
        return
    try:
        from src.gui.main_window import BBDropGUI
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app:
            for widget in app.topLevelWidgets():
                if isinstance(widget, BBDropGUI):
                    shutdown_bbdrop_window(widget)
    except Exception:
        pass


def shutdown_bbdrop_window(window):
    """Shut down BBDropGUI background threads to prevent fatal aborts.

    Call this in fixture teardown (after yield) for any test that
    instantiates BBDropGUI.
    """
    if hasattr(window, 'artifact_handler'):
        try:
            window.artifact_handler.stop()
        except Exception:
            pass
    if hasattr(window, 'queue_manager'):
        try:
            window.queue_manager.shutdown()
        except Exception:
            pass
    if hasattr(window, '_loader_thread') and window._loader_thread is not None:
        try:
            window._loader_thread.stop()
            window._loader_thread.wait(2000)
        except Exception:
            pass


@pytest.fixture(autouse=True)
def _disconnect_forum_controllers():
    """Disconnect every ForumController from the global bbcode_regenerated hub
    after each test, so leaked handlers can't fire into later tests' closed DBs,
    and stop any real posting worker left running (BBDropGUI starts one and only
    stops it in closeEvent, which window tests replace)."""
    from PyQt6.QtCore import QThread
    from src.gui.forum_controller import ForumController

    created = []
    original_init = ForumController.__init__

    def tracking_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        created.append(self)

    ForumController.__init__ = tracking_init
    yield
    ForumController.__init__ = original_init
    for ctrl in created:
        ctrl.cleanup()
        worker = getattr(ctrl, '_worker', None)
        if isinstance(worker, QThread) and worker.isRunning():
            ctrl.stop()


@pytest.fixture(autouse=True)
def _reset_gallery_events_hub():
    """Drop the global gallery event hub after each test, so slots connected
    by one test (or by a leaked gallery window) can't fire into later tests."""
    yield
    import sys
    events = sys.modules.get('src.gui.gallery_events')
    if events is not None:
        events._events = None


class _EveryHost:
    """Container that reports every file host id as present."""

    def __contains__(self, host):
        return True


@pytest.fixture
def all_file_hosts_enabled(monkeypatch):
    """Treat every file host as switched on for the row-status rule.

    The isolated test config has no hosts enabled, which would make every
    queued file host row look stranded.
    """
    from src.gui.progress_tracker import ProgressTracker
    monkeypatch.setattr(ProgressTracker, "_enabled_file_hosts", lambda self: _EveryHost())
