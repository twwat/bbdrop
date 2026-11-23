#!/usr/bin/env python3
"""
File Host Configuration Dialog
Provides credential setup, testing, and configuration for file host uploads
"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout, QLabel, QGroupBox,
    QPushButton, QLineEdit, QCheckBox, QProgressBar, QComboBox, QWidget, QListWidget,
    QSplitter, QSpinBox, QSizePolicy, QPlainTextEdit, QMessageBox
)
from PyQt6.QtCore import QSettings, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from datetime import datetime
from typing import Optional
import re
import time

from src.utils.format_utils import format_binary_size, format_binary_rate
from src.gui.widgets.custom_widgets import CopyableLogListWidget
from src.gui.widgets.simple_proxy_dropdown import SimpleProxyDropdown
from src.gui.widgets.info_button import InfoButton
from src.gui.dialogs.connection_test_dialog import ConnectionTestDialog
from src.gui.dialogs.bbcode_link_format_dialog import PlaceholderEditorDialog, LINK_PLACEHOLDERS
from src.gui.dialogs.credential_test_dialog import CredentialTestDialog
from src.gui.dialogs.host_signup_dialog import REPLACE_TOKEN, HostSignUpDialog
from src.network.hosts import get_adapter, network_check_url, supports_storage


class AsteriskPasswordEdit(QLineEdit):
    """Password field with show/hide toggle using Qt's built-in EchoMode"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEchoMode(QLineEdit.EchoMode.Password)

    def set_masked(self, masked: bool):
        """Toggle between masked (dots) and visible mode"""
        if masked:
            self.setEchoMode(QLineEdit.EchoMode.Password)
        else:
            self.setEchoMode(QLineEdit.EchoMode.Normal)


class FileHostConfigDialog(QDialog):
    """Configuration dialog for a single file host"""

    browse_files_requested = pyqtSignal(str)  # host_id — user clicked Browse Files

    def __init__(self, parent, host_id: str, host_config, main_widgets: dict, worker_manager=None):
        """
        Args:
            parent: Parent settings dialog or widget
            host_id: Host identifier (e.g., 'rapidgator')
            host_config: HostConfig object
            main_widgets: Dictionary of widgets from main File Hosts tab
            worker_manager: FileHostWorkerManager instance (optional)
        """
        super().__init__(parent)
        self.parent_dialog = parent
        self.host_id = host_id
        self.host_config = host_config
        self.main_widgets = main_widgets
        self.worker_manager = worker_manager
        self.worker = worker_manager.get_worker(host_id) if worker_manager else None

        # Connect to spinup_complete signal for credential failures
        if self.worker_manager:
            self.worker_manager.spinup_complete.connect(self._on_spinup_complete)

        self.settings = QSettings("BBDropUploader", "BBDropGUI")

        # Initialize saved values for cache (updated when Apply/Enable/Disable clicked)
        # These values are returned by get_*() methods when dialog closes
        from src.core.file_host_config import get_file_host_setting
        self.saved_enabled = get_file_host_setting(host_id, "enabled", "bool")
        self.saved_credentials = None  # Updated in setup_ui() if host requires auth

        # Load trigger setting from INI (single string value, not three booleans)
        self.saved_trigger = get_file_host_setting(host_id, "trigger", "str")

        # Track dirty state (unsaved changes)
        self.has_unsaved_changes = False

        # Connection test dialog (lazily created)
        self._test_dialog = None

        self.setWindowTitle(f"File Host Configuration: {host_config.name}")
        self.setModal(True)
        self.resize(900, 650)  # Wider for horizontal split

        # Connect to worker signals if available (using helper to prevent duplicates)
        self._connect_worker_signals()

        self.setup_ui()

    def setup_ui(self):
        """Setup the dialog UI"""
        # Get actual enabled state from manager (source of truth)
        actual_enabled = self.worker_manager.is_enabled(self.host_id) if self.worker_manager else False

        # Load trigger setting from INI (single string value)
        from src.core.file_host_config import get_file_host_setting
        current_trigger = get_file_host_setting(self.host_id, "trigger", "str")


        layout = QVBoxLayout(self)

        # Host info header with logo
        header_layout = QHBoxLayout()

        # Host name and description (left side)
        info_label = QLabel(f"<h2>{self.host_config.name}</h2><p>Configure host settings, credentials, and test connection</p>")
        header_layout.addWidget(info_label, 1)

        # Host logo (if available) - positioned in top right corner with spacing
        logo_label = self._load_host_logo(self.host_id)
        if logo_label:
            header_layout.addWidget(logo_label)
            header_layout.addSpacing(100)  # 100px empty space to the right of logo

        layout.addLayout(header_layout)

        # Enable/Disable button - power button paradigm
        button_row = QHBoxLayout()

        self.enable_button = QPushButton()
        self.enable_button.setMinimumWidth(200)
        self.enable_button.clicked.connect(self._on_enable_button_clicked)
        button_row.addWidget(self.enable_button)

        # Browse Files button (file manager entry point for this host)
        from src.network.file_manager.factory import is_host_supported
        self.browse_files_btn = QPushButton("Browse Files...")
        self.browse_files_btn.clicked.connect(self._on_browse_files_clicked)
        self._browse_files_supported = is_host_supported(self.host_id)
        if not self._browse_files_supported:
            self.browse_files_btn.setToolTip("File manager not supported for this host")
        button_row.addWidget(self.browse_files_btn)

        # Error label beside button
        self.enable_error_label = QLabel()
        # Use QSS class for theme-aware styling
        self.enable_error_label.setProperty("class", "status-error")
        self.enable_error_label.setWordWrap(True)
        button_row.addWidget(self.enable_error_label, 1)

        layout.addLayout(button_row)

        # Create splitter for resizable horizontal split between controls and logs
        self.content_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.content_container = self.content_splitter  # Alias for compatibility with disable logic
        layout.addWidget(self.content_splitter)

        # Update button text based on whether worker is running
        self._update_enable_button_state(actual_enabled)

        # Left column for existing widgets
        left_widget = QWidget()
        content_layout = QVBoxLayout(left_widget)  # Keep this name for minimal changes below
        content_layout.setContentsMargins(0, 0, 0, 0)

        # Credentials section - Dynamic multi-field layout
        self.creds_api_key_input = None
        self.creds_username_input = None
        self.creds_password_input = None

        if self.host_config.requires_auth:
            from src.gui.icon_manager import get_icon_manager
            icon_manager = get_icon_manager()

            creds_group = QGroupBox("Credentials")
            creds_layout = QFormLayout(creds_group)
            creds_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
            creds_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            creds_layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

            # Load current credentials from encrypted storage
            from src.utils.credentials import get_credential, decrypt_password
            from src.utils.logger import log

            encrypted_creds = get_credential(f"file_host_{self.host_id}_credentials")
            decrypted = None
            api_key_val = ""
            username_val = ""
            password_val = ""

            if encrypted_creds:
                try:
                    decrypted = decrypt_password(encrypted_creds)
                    if decrypted:
                        # Parse based on auth type
                        if self.host_config.auth_type in ["api_key", "bearer"]:
                            api_key_val = decrypted
                        elif "|" in decrypted:  # Mixed auth: api_key|username:password
                            parts = decrypted.split("|", 1)
                            api_key_val = parts[0]
                            if ":" in parts[1]:
                                username_val, password_val = parts[1].split(":", 1)
                        elif ":" in decrypted:  # username:password
                            username_val, password_val = decrypted.split(":", 1)
                except Exception as e:
                    log(f"Failed to load credentials for {self.host_id}: {e}", level="error", category="file_hosts")

            # Initialize cached credentials
            self.saved_credentials = decrypted if decrypted else None

            # Determine which fields to show based on auth_type
            if self.host_config.auth_type in ["api_key", "bearer"]:
                # API Key only
                self.creds_api_key_input = AsteriskPasswordEdit()
                self.creds_api_key_input.setFont(QFont("Consolas", 10))
                self.creds_api_key_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.creds_api_key_input.setPlaceholderText("Enter API key...")
                self.creds_api_key_input.blockSignals(True)
                self.creds_api_key_input.setText(api_key_val)
                self.creds_api_key_input.blockSignals(False)

                api_key_row = QHBoxLayout()
                api_key_row.addWidget(self.creds_api_key_input)

                show_api_btn = QPushButton()
                show_api_btn.setIcon(icon_manager.get_icon('action_view'))
                show_api_btn.setMaximumWidth(30)
                show_api_btn.setCheckable(True)
                show_api_btn.setToolTip("Show/hide API key")
                show_api_btn.clicked.connect(
                    lambda checked: self.creds_api_key_input.set_masked(not checked)
                )
                api_key_row.addWidget(show_api_btn)

                # Hosts whose adapter can sign a new account up get a button for it
                sign_up_adapter = get_adapter(self.host_id)
                if sign_up_adapter is not None and sign_up_adapter.can_sign_up:
                    self.create_account_btn = QPushButton("Create account…")
                    self.create_account_btn.setToolTip(
                        f"Create a new {self.host_config.name} account and save its key")
                    self.create_account_btn.clicked.connect(self._on_create_account_clicked)
                    api_key_row.addWidget(self.create_account_btn)

                api_key_label = QWidget()
                _l = QHBoxLayout(api_key_label)
                _l.setContentsMargins(0, 0, 0, 0)
                _l.addWidget(QLabel("API Key"))
                _l.addWidget(InfoButton(
                    f"Your {self.host_config.name} API key authenticates your uploads. "
                    "Find it in your account settings on the host's website."
                ))
                creds_layout.addRow(api_key_label, api_key_row)

            elif self.host_config.auth_type == "mixed":
                # Both API key and username/password
                self.creds_api_key_input = AsteriskPasswordEdit()
                self.creds_api_key_input.setFont(QFont("Consolas", 10))
                self.creds_api_key_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.creds_api_key_input.setPlaceholderText("Enter API key...")
                self.creds_api_key_input.blockSignals(True)
                self.creds_api_key_input.setText(api_key_val)
                self.creds_api_key_input.blockSignals(False)

                api_key_row = QHBoxLayout()
                api_key_row.addWidget(self.creds_api_key_input)

                show_api_btn = QPushButton()
                show_api_btn.setIcon(icon_manager.get_icon('action_view'))
                show_api_btn.setMaximumWidth(30)
                show_api_btn.setCheckable(True)
                show_api_btn.setToolTip("Show/hide API key")
                show_api_btn.clicked.connect(
                    lambda checked: self.creds_api_key_input.set_masked(not checked)
                )
                api_key_row.addWidget(show_api_btn)

                api_key_label = QWidget()
                _l = QHBoxLayout(api_key_label)
                _l.setContentsMargins(0, 0, 0, 0)
                _l.addWidget(QLabel("API Key"))
                _l.addWidget(InfoButton(
                    f"Your {self.host_config.name} API key authenticates your uploads. "
                    "Find it in your account settings on the host's website."
                ))
                creds_layout.addRow(api_key_label, api_key_row)

                self.creds_username_input = AsteriskPasswordEdit()
                self.creds_username_input.setFont(QFont("Consolas", 10))
                self.creds_username_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.creds_username_input.setPlaceholderText("Enter username...")
                self.creds_username_input.blockSignals(True)
                self.creds_username_input.setText(username_val)
                self.creds_username_input.blockSignals(False)

                username_row = QHBoxLayout()
                username_row.addWidget(self.creds_username_input)

                show_user_btn = QPushButton()
                show_user_btn.setIcon(icon_manager.get_icon('action_view'))
                show_user_btn.setMaximumWidth(30)
                show_user_btn.setCheckable(True)
                show_user_btn.setToolTip("Show/hide username")
                show_user_btn.clicked.connect(
                    lambda checked: self.creds_username_input.set_masked(not checked)
                )
                username_row.addWidget(show_user_btn)

                username_label = QWidget()
                _l = QHBoxLayout(username_label)
                _l.setContentsMargins(0, 0, 0, 0)
                _l.addWidget(QLabel("Username"))
                _l.addWidget(InfoButton(
                    f"Your {self.host_config.name} login credentials are used to "
                    "authenticate uploads and track your account storage usage."
                ))
                creds_layout.addRow(username_label, username_row)

                self.creds_password_input = AsteriskPasswordEdit()
                self.creds_password_input.setFont(QFont("Consolas", 10))
                self.creds_password_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.creds_password_input.setPlaceholderText("Enter password...")
                self.creds_password_input.blockSignals(True)
                self.creds_password_input.setText(password_val)
                self.creds_password_input.blockSignals(False)

                password_row = QHBoxLayout()
                password_row.addWidget(self.creds_password_input)

                show_pass_btn = QPushButton()
                show_pass_btn.setIcon(icon_manager.get_icon('action_view'))
                show_pass_btn.setMaximumWidth(30)
                show_pass_btn.setCheckable(True)
                show_pass_btn.setToolTip("Show/hide password")
                show_pass_btn.clicked.connect(
                    lambda checked: self.creds_password_input.set_masked(not checked)
                )
                password_row.addWidget(show_pass_btn)

                creds_layout.addRow("Password:", password_row)

            else:
                # Username and password only (token_login, session, etc.)
                self.creds_username_input = AsteriskPasswordEdit()
                self.creds_username_input.setFont(QFont("Consolas", 10))
                self.creds_username_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.creds_username_input.setPlaceholderText("Enter username...")
                self.creds_username_input.blockSignals(True)
                self.creds_username_input.setText(username_val)
                self.creds_username_input.blockSignals(False)

                username_row = QHBoxLayout()
                username_row.addWidget(self.creds_username_input)

                show_user_btn = QPushButton()
                show_user_btn.setIcon(icon_manager.get_icon('action_view'))
                show_user_btn.setMaximumWidth(30)
                show_user_btn.setCheckable(True)
                show_user_btn.setToolTip("Show/hide username")
                show_user_btn.clicked.connect(
                    lambda checked: self.creds_username_input.set_masked(not checked)
                )
                username_row.addWidget(show_user_btn)

                username_label = QWidget()
                _l = QHBoxLayout(username_label)
                _l.setContentsMargins(0, 0, 0, 0)
                _l.addWidget(QLabel("Username"))
                _l.addWidget(InfoButton(
                    f"Your {self.host_config.name} login credentials are used to authenticate "
                    "uploads and track your account storage usage."
                ))
                creds_layout.addRow(username_label, username_row)

                self.creds_password_input = AsteriskPasswordEdit()
                self.creds_password_input.setFont(QFont("Consolas", 10))
                self.creds_password_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.creds_password_input.setPlaceholderText("Enter password...")
                self.creds_password_input.blockSignals(True)
                self.creds_password_input.setText(password_val)
                self.creds_password_input.blockSignals(False)

                password_row = QHBoxLayout()
                password_row.addWidget(self.creds_password_input)

                show_pass_btn = QPushButton()
                show_pass_btn.setIcon(icon_manager.get_icon('action_view'))
                show_pass_btn.setMaximumWidth(30)
                show_pass_btn.setCheckable(True)
                show_pass_btn.setToolTip("Show/hide password")
                show_pass_btn.clicked.connect(
                    lambda checked: self.creds_password_input.set_masked(not checked)
                )
                password_row.addWidget(show_pass_btn)

                creds_layout.addRow("Password:", password_row)

            self.setup_test_results_section(creds_group.layout())

            security_row = QHBoxLayout()
            security_label = QLabel("<small>Credentials are securely stored and encrypted</small>")
            security_label.setProperty("class", "label-muted")
            security_label.setStyleSheet("opacity: 0.55;")
            security_row.addWidget(security_label)
            security_row.addWidget(InfoButton(
                "Your credentials are protected with multiple layers of security:<br><br>"
                "<b>Encryption:</b> Credentials are encrypted using Fernet, which combines "
                "AES-128 encryption (the same standard used by banks) with HMAC-SHA256 "
                "to detect any tampering.<br><br>"
                "<b>Key generation:</b> The encryption key is generated using a "
                "cryptographically secure random number generator (CSPRNG), meaning "
                "it's truly random and not derived from a password that could be guessed.<br><br>"
                "<b>Secure storage:</b> Encrypted credentials are stored in your operating "
                "system's keyring \u2014 Windows Credential Manager, macOS Keychain, or Linux "
                "Secret Service. They're tied to your user account and protected by your "
                "OS login.<br><br>"
                "This means credentials won't transfer to other computers and can't be "
                "read by other users on the same machine."
            ))
            security_row.addStretch()
            test_creds_btn = QPushButton("Test Credentials")
            test_creds_btn.setToolTip("Test credentials — opens diagnostic dialog with live output")
            test_creds_btn.clicked.connect(self._open_cred_test_modal)
            security_row.addWidget(test_creds_btn)
            creds_group.layout().addRow("", security_row)

            content_layout.addWidget(creds_group)
        # Storage section
        self.storage_bar = None
        from src.core.file_host_config import get_host_family
        is_k2s_family = get_host_family(self.host_id) == 'k2s'

        has_storage_support = is_k2s_family or supports_storage(self.host_id, self.host_config)

        has_cached_data = False
        if is_k2s_family:
            from src.core.file_host_config import get_k2s_family_storage
            used, total = get_k2s_family_storage()
            has_cached_data = total > 0
        elif has_storage_support:
            total_str = self.settings.value(f"FileHosts/{self.host_id}/storage_total", "0")
            has_cached_data = bool(total_str) and total_str != "0"

        self._traffic_reset_label = None
        self._reset_timer = None

        if has_storage_support and has_cached_data:
            storage_group = QGroupBox("Storage")
            storage_layout = QVBoxLayout(storage_group)

            from src.gui.widgets.custom_widgets import StorageTrafficBar
            self.storage_bar = StorageTrafficBar()

            if is_k2s_family:
                self.storage_bar.setCursor(Qt.CursorShape.PointingHandCursor)
                self.storage_bar.setToolTip("Click to edit storage quota")
                self.storage_bar.mousePressEvent = self._on_storage_bar_clicked

            storage_layout.addWidget(self.storage_bar)
            content_layout.addWidget(storage_group)

            if is_k2s_family:
                from src.gui.widgets.custom_widgets import TrafficBar

                traffic_group = QGroupBox("Traffic")
                traffic_layout = QVBoxLayout(traffic_group)

                self.traffic_bar = TrafficBar()
                self.traffic_bar.setCursor(Qt.CursorShape.PointingHandCursor)
                self.traffic_bar.setToolTip("Click to edit daily traffic ceiling")
                self.traffic_bar.mousePressEvent = self._on_traffic_bar_clicked
                traffic_layout.addWidget(self.traffic_bar)

                reset_row = QHBoxLayout()
                reset_row.addStretch()
                self._traffic_reset_label = QLabel("")
                self._traffic_reset_label.setProperty("class", "label-muted")
                self._traffic_reset_label.setStyleSheet("font-size: 8pt; font-style: italic;")
                reset_row.addWidget(self._traffic_reset_label)
                traffic_layout.addLayout(reset_row)

                content_layout.addWidget(traffic_group)

                self._reset_timer = QTimer(self)
                self._reset_timer.timeout.connect(self._update_traffic_reset_label)
                self._reset_timer.start(1000)
            else:
                self.traffic_bar = None

            # Load storage from cache immediately if available
            self._load_storage_from_cache()
            self._update_traffic_reset_label()

        # Trigger settings - SINGLE DROPDOWN (not checkboxes)
        triggers_group = QGroupBox("Auto-Upload Trigger")
        triggers_layout = QVBoxLayout(triggers_group)

        trigger_label_row = QHBoxLayout()
        trigger_label_row.addWidget(QLabel(
            "Select when to automatically upload galleries to this host:"
        ))
        trigger_label_row.addWidget(InfoButton(
            "When to automatically start uploading galleries to this file host. "
            "'On Completed' waits until all images are uploaded. 'On Started' "
            "begins as soon as gallery upload starts. 'On Added' triggers when "
            "a gallery is added to the queue."
        ))
        trigger_label_row.addStretch()
        triggers_layout.addLayout(trigger_label_row)

        self.trigger_combo = QComboBox()
        self.trigger_combo.addItem("Disabled / Manual", None)
        self.trigger_combo.addItem("On Added", "on_added")
        self.trigger_combo.addItem("On Started", "on_started")
        self.trigger_combo.addItem("On Completed", "on_completed")

        # Select current trigger (from INI file - single string value)
        # Block signals during initial load to prevent false dirty state
        self.trigger_combo.blockSignals(True)
        if current_trigger == "on_added":
            self.trigger_combo.setCurrentIndex(1)
        elif current_trigger == "on_started":
            self.trigger_combo.setCurrentIndex(2)
        elif current_trigger == "on_completed":
            self.trigger_combo.setCurrentIndex(3)
        else:  # "disabled" or any other value
            self.trigger_combo.setCurrentIndex(0)  # Disabled
        self.trigger_combo.blockSignals(False)

        triggers_layout.addWidget(self.trigger_combo)
        content_layout.addWidget(triggers_group)

        # Connect change signals to mark dirty state
        if self.creds_api_key_input:
            self.creds_api_key_input.textChanged.connect(self._mark_dirty)
        if self.creds_username_input:
            self.creds_username_input.textChanged.connect(self._mark_dirty)
        if self.creds_password_input:
            self.creds_password_input.textChanged.connect(self._mark_dirty)
        self.trigger_combo.currentIndexChanged.connect(self._mark_dirty)

        # Connection Settings - 2-column grid layout for proper alignment
        settings_group = QGroupBox("Connection Settings")
        settings_layout = QGridLayout(settings_group)
        settings_layout.setColumnStretch(1, 1)
        settings_layout.setColumnStretch(3, 1)
        settings_layout.setHorizontalSpacing(12)
        settings_layout.setVerticalSpacing(6)

        # Load current values
        max_file_size_mb = get_file_host_setting(self.host_id, "max_file_size_mb", "int")

        # Row 0: auto_retry + max_retries - unified full-width row
        retry_row = QHBoxLayout()

        retry_label = QLabel("Auto-retry")
        retry_row.addWidget(retry_label)
        retry_row.addWidget(InfoButton(
            "When enabled, failed uploads are automatically retried up to the "
            "specified number of times. Each retry uses a fresh connection. "
            "The delay between retries increases with each attempt."
        ))
        self.auto_retry_check = QCheckBox()
        self.auto_retry_check.setChecked(get_file_host_setting(self.host_id, 'auto_retry', 'bool'))
        self.auto_retry_check.stateChanged.connect(self._mark_dirty)
        retry_row.addWidget(self.auto_retry_check)

        separator = QLabel("|")
        separator.setProperty("class", "label-muted")
        retry_row.addWidget(separator)

        retry_row.addWidget(QLabel("Max retries"))
        self.max_retries_spin = QSpinBox()
        self.max_retries_spin.setRange(1, 10)
        self.max_retries_spin.setValue(get_file_host_setting(self.host_id, 'max_retries', 'int'))
        self.max_retries_spin.setEnabled(self.auto_retry_check.isChecked())
        self.max_retries_spin.valueChanged.connect(self._mark_dirty)
        self.auto_retry_check.toggled.connect(self.max_retries_spin.setEnabled)
        retry_row.addWidget(self.max_retries_spin)
        retry_row.addStretch()

        retry_row_widget = QWidget()
        retry_row_widget.setLayout(retry_row)
        settings_layout.addWidget(retry_row_widget, 0, 0, 1, 4)

        # Row 1 left: Concurrent uploads - fixed at 1 (not user-configurable yet)
        concurrent_label_widget = QWidget()
        concurrent_label_row = QHBoxLayout(concurrent_label_widget)
        concurrent_label_row.setContentsMargins(0, 0, 0, 0)
        concurrent_label_row.addWidget(QLabel("Concurrent uploads"))
        concurrent_label_row.addWidget(InfoButton(
            "Number of simultaneous uploads to this host. Currently fixed at 1 "
            "— per-host concurrency will be configurable in a future release."
        ))
        concurrent_label_row.addStretch()

        self.max_connections_spin = QSpinBox()
        self.max_connections_spin.setRange(1, 1)
        self.max_connections_spin.setValue(1)
        self.max_connections_spin.setEnabled(False)
        self.max_connections_spin.setMaximumWidth(80)
        self.max_connections_spin.setToolTip("Concurrent uploads is currently fixed at 1")
        settings_layout.addWidget(concurrent_label_widget, 1, 0)
        settings_layout.addWidget(self.max_connections_spin, 1, 1)

        # Row 1 right: Max upload time
        upload_timeout = get_file_host_setting(self.host_id, "upload_timeout", "int")
        if upload_timeout is None:
            upload_timeout = self.host_config.upload_timeout if self.host_config else None

        upload_timeout_label_widget = QWidget()
        upload_timeout_label_row = QHBoxLayout(upload_timeout_label_widget)
        upload_timeout_label_row.setContentsMargins(0, 0, 0, 0)
        upload_timeout_label_row.addWidget(QLabel("Max upload time"))
        upload_timeout_label_row.addWidget(InfoButton(
            "Maximum total time allowed for a single file upload. Set to 0 to "
            "disable. Large archives can take a long time — set this high enough "
            "to accommodate your largest uploads on your connection speed."
        ))
        upload_timeout_label_row.addStretch()

        self.upload_timeout_spin = QSpinBox()
        self.upload_timeout_spin.setRange(0, 7200)
        self.upload_timeout_spin.setValue(upload_timeout if upload_timeout else 0)
        self.upload_timeout_spin.setSuffix("s")
        self.upload_timeout_spin.setSpecialValueText("Off")
        self.upload_timeout_spin.setMaximumWidth(80)
        self.upload_timeout_spin.setToolTip("Maximum total upload time (0 = unlimited, not recommended)")
        self.upload_timeout_spin.valueChanged.connect(self._mark_dirty)
        settings_layout.addWidget(upload_timeout_label_widget, 1, 2)
        settings_layout.addWidget(self.upload_timeout_spin, 1, 3)

        # Row 2 left: Connect timeout
        connect_timeout = get_file_host_setting(self.host_id, 'connect_timeout', 'int')

        connect_timeout_label_widget = QWidget()
        connect_timeout_label_row = QHBoxLayout(connect_timeout_label_widget)
        connect_timeout_label_row.setContentsMargins(0, 0, 0, 0)
        connect_timeout_label_row.addWidget(QLabel("Connect timeout"))
        connect_timeout_label_row.addWidget(InfoButton(
            "How long to wait when establishing a connection to the host before "
            "giving up. Increase if you're on a slow or unreliable network. "
            "Most connections complete in under 10 seconds."
        ))
        connect_timeout_label_row.addStretch()

        self.connect_timeout_spin = QSpinBox()
        self.connect_timeout_spin.setRange(10, 180)
        self.connect_timeout_spin.setSuffix("s")
        self.connect_timeout_spin.setMaximumWidth(80)
        self.connect_timeout_spin.setValue(connect_timeout if connect_timeout is not None else 30)
        self.connect_timeout_spin.valueChanged.connect(self._mark_dirty)
        settings_layout.addWidget(connect_timeout_label_widget, 2, 0)
        settings_layout.addWidget(self.connect_timeout_spin, 2, 1)

        # Row 2 right: Inactivity timeout
        inactivity_timeout = get_file_host_setting(self.host_id, "inactivity_timeout", "int")
        if inactivity_timeout is None:
            inactivity_timeout = self.host_config.inactivity_timeout if self.host_config else 300

        inactivity_label_widget = QWidget()
        inactivity_label_row = QHBoxLayout(inactivity_label_widget)
        inactivity_label_row.setContentsMargins(0, 0, 0, 0)
        inactivity_label_row.addWidget(QLabel("Inactivity timeout"))
        inactivity_label_row.addWidget(InfoButton(
            "How long to wait for data during an active upload before treating it "
            "as stalled. File host uploads can be large (multiple GB), so brief "
            "pauses are normal. Increase for slow connections."
        ))
        inactivity_label_row.addStretch()

        self.inactivity_timeout_spin = QSpinBox()
        self.inactivity_timeout_spin.setRange(30, 3600)
        self.inactivity_timeout_spin.setValue(inactivity_timeout)
        self.inactivity_timeout_spin.setSuffix("s")
        self.inactivity_timeout_spin.setMaximumWidth(80)
        self.inactivity_timeout_spin.setToolTip("Abort upload if no progress for this many seconds (default: 300)")
        self.inactivity_timeout_spin.valueChanged.connect(self._mark_dirty)
        settings_layout.addWidget(inactivity_label_widget, 2, 2)
        settings_layout.addWidget(self.inactivity_timeout_spin, 2, 3)

        # Row 3: Proxy - label col 0, widget spans cols 1-3
        proxy_label_widget = QWidget()
        proxy_label_row = QHBoxLayout(proxy_label_widget)
        proxy_label_row.setContentsMargins(0, 0, 0, 0)
        proxy_label_row.addWidget(QLabel("Proxy"))
        proxy_label_row.addWidget(InfoButton(
            "Route uploads through a proxy server. Select a proxy profile from "
            "your configured proxy pools, or use 'Direct' for no proxy. Click "
            "'Test' to verify the proxy can reach this host."
        ))
        proxy_label_row.addStretch()

        proxy_widget = QWidget()
        proxy_layout = QHBoxLayout(proxy_widget)
        proxy_layout.setContentsMargins(0, 0, 0, 0)
        proxy_layout.setSpacing(4)

        self.proxy_dropdown = SimpleProxyDropdown(
            category="file_hosts",
            service_id=self.host_id
        )
        self.proxy_dropdown.value_changed.connect(self._mark_dirty)
        self.proxy_dropdown.value_changed.connect(self._update_proxy_test_button)
        proxy_layout.addWidget(self.proxy_dropdown)

        self.proxy_test_btn = QPushButton("Test")
        self.proxy_test_btn.setFixedWidth(60)
        self.proxy_test_btn.setToolTip("Test proxy connection")
        self.proxy_test_btn.clicked.connect(self._test_proxy)
        proxy_layout.addWidget(self.proxy_test_btn)

        self._update_proxy_section_state()
        self._update_proxy_test_button()

        settings_layout.addWidget(proxy_label_widget, 3, 0)
        settings_layout.addWidget(proxy_widget, 3, 1, 1, 3)

        content_layout.addWidget(settings_group)

        # Upload Settings: max file size and BBCode link format
        upload_group = QGroupBox("Upload Settings")
        upload_layout = QFormLayout(upload_group)
        upload_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        upload_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        max_file_size_label_widget = QWidget()
        max_file_size_label_row = QHBoxLayout(max_file_size_label_widget)
        max_file_size_label_row.setContentsMargins(0, 0, 0, 0)
        max_file_size_label_row.addWidget(QLabel("Max file size"))
        max_file_size_label_row.addWidget(InfoButton(
            "Maximum file size this host accepts. Files larger than this will be "
            "skipped. The default is the host's documented limit — increase only "
            "if your account has higher limits."
        ))

        self.max_file_size_spin = QSpinBox()
        self.max_file_size_spin.setRange(0, 10000)
        self.max_file_size_spin.setValue(max_file_size_mb if max_file_size_mb else 0)
        self.max_file_size_spin.setSuffix(" MiB")
        self.max_file_size_spin.setSpecialValueText("No limit")
        self.max_file_size_spin.setMaximumWidth(150)
        self.max_file_size_spin.setToolTip("Maximum file size for uploads (0 = no limit)")
        self.max_file_size_spin.valueChanged.connect(self._mark_dirty)
        upload_layout.addRow(max_file_size_label_widget, self.max_file_size_spin)

        bbcode_format = get_file_host_setting(self.host_id, "bbcode_format", "str")

        bbcode_label_widget = QWidget()
        bbcode_label_row = QHBoxLayout(bbcode_label_widget)
        bbcode_label_row.setContentsMargins(0, 0, 0, 0)
        bbcode_label_row.addWidget(QLabel("BBCode link format"))
        bbcode_label_row.addWidget(InfoButton(
            "Template for the download link BBCode. Click the field to open "
            "the full editor with all available placeholders. This is inserted "
            "into your gallery template's #hostLinks# placeholder."
        ))

        self.bbcode_format_edit = QPlainTextEdit()
        self.bbcode_format_edit.setReadOnly(True)
        self.bbcode_format_edit.setPlainText(bbcode_format if bbcode_format else "")
        self.bbcode_format_edit.setPlaceholderText("[url=#link#]#hostName#[/url]")
        self.bbcode_format_edit.setToolTip(
            "Format for download links in BBCode. Click to open the full editor. "
            "Leave empty for raw URL."
        )
        self.bbcode_format_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bbcode_format_edit.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.bbcode_format_edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bbcode_format_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bbcode_format_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        line_height = self.bbcode_format_edit.fontMetrics().lineSpacing()
        self.bbcode_format_edit.setMinimumHeight(line_height + 12)
        self.bbcode_format_edit.setMaximumHeight(line_height * 3 + 12)
        self.bbcode_format_edit.textChanged.connect(self._mark_dirty)
        self.bbcode_format_edit.textChanged.connect(self._adjust_bbcode_height)
        self._adjust_bbcode_height()
        upload_layout.addRow(bbcode_label_widget, self.bbcode_format_edit)
        self.bbcode_format_edit.viewport().installEventFilter(self)

        content_layout.addWidget(upload_group)

        # Test Results section (only for no-auth hosts; auth hosts have it in credentials group)
        if not self.host_config.requires_auth:
            self.setup_test_results_section(content_layout)

        content_layout.addStretch()

        # Add left column to splitter
        self.content_splitter.addWidget(left_widget)

        # Right column: Worker logs
        logs_group = QGroupBox("Worker Logs")
        logs_layout = QVBoxLayout(logs_group)

        self.log_list = CopyableLogListWidget()
        self.log_list.setProperty("class", "console")
        logs_layout.addWidget(self.log_list)

        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.log_list.clear)
        logs_layout.addWidget(clear_btn)

        # Metrics display section with grid layout
        metrics_group = QGroupBox("Host Metrics")
        metrics_layout = QVBoxLayout(metrics_group)

        metrics_grid = QGridLayout()
        metrics_grid.setSpacing(8)

        # Dictionary to store metric value labels for easy updating
        self._metric_labels = {}

        # Row 0: Headers (bold)
        header_font = QFont()
        header_font.setBold(True)

        headers = ["Metric", "Session", "Today", "All Time"]
        for col, header_text in enumerate(headers):
            header = QLabel(header_text)
            header.setFont(header_font)
            header.setAlignment(Qt.AlignmentFlag.AlignCenter if col > 0 else Qt.AlignmentFlag.AlignLeft)
            metrics_grid.addWidget(header, 0, col)

        # Row 1: Uploaded bytes
        metrics_grid.addWidget(QLabel("Uploaded"), 1, 0)
        for i, period in enumerate(['session', 'today', 'alltime']):
            label = QLabel("--")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._metric_labels[f'bytes_{period}'] = label
            metrics_grid.addWidget(label, 1, i + 1)

        # Row 2: Files
        metrics_grid.addWidget(QLabel("Files"), 2, 0)
        for i, period in enumerate(['session', 'today', 'alltime']):
            label = QLabel("--")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._metric_labels[f'files_{period}'] = label
            metrics_grid.addWidget(label, 2, i + 1)

        # Row 3: Avg Speed
        metrics_grid.addWidget(QLabel("Avg Speed"), 3, 0)
        for i, period in enumerate(['session', 'today', 'alltime']):
            label = QLabel("--")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._metric_labels[f'avg_speed_{period}'] = label
            metrics_grid.addWidget(label, 3, i + 1)

        # Row 4: Peak Speed
        metrics_grid.addWidget(QLabel("Peak Speed"), 4, 0)
        for i, period in enumerate(['session', 'today', 'alltime']):
            label = QLabel("--")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._metric_labels[f'peak_speed_{period}'] = label
            metrics_grid.addWidget(label, 4, i + 1)

        # Row 5: Success %
        metrics_grid.addWidget(QLabel("Success %"), 5, 0)
        for i, period in enumerate(['session', 'today', 'alltime']):
            label = QLabel("--")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._metric_labels[f'success_{period}'] = label
            metrics_grid.addWidget(label, 5, i + 1)

        metrics_layout.addLayout(metrics_grid)

        logs_layout.addWidget(metrics_group)

        # Add logs to splitter
        self.content_splitter.addWidget(logs_group)

        # Set initial splitter sizes (50/50 split) and restore saved state
        self.content_splitter.setSizes([450, 450])  # Initial equal split
        settings = QSettings("BBDropUploader", "BBDropGUI")
        splitter_state = settings.value(f"FileHostConfigDialog/{self.host_id}/splitter_state")
        if splitter_state:
            self.content_splitter.restoreState(splitter_state)

        # Load initial logs (signal connection handled by _connect_worker_signals in constructor)
        self._load_initial_logs()

        # Load initial metrics data (deferred to avoid blocking UI)
        QTimer.singleShot(100, self._update_metrics_display)

        # Button layout
        button_layout = QHBoxLayout()
        button_layout.addStretch()

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(cancel_btn)

        self.apply_btn = QPushButton("Apply")
        self.apply_btn.clicked.connect(self._on_apply_clicked)
        self.apply_btn.setEnabled(False)  # Disabled until changes made
        button_layout.addWidget(self.apply_btn)

        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self._on_save_clicked)
        save_btn.setDefault(True)
        button_layout.addWidget(save_btn)

        layout.addLayout(button_layout)

    def setup_test_results_section(self, parent_layout):
        """Setup compact test connection row: button + inline status label.

        Full test results are shown in the ConnectionTestDialog, opened via
        the "Test Connection..." button. The inline status label shows a
        one-line summary (e.g. "✓ 4/4 passed 2h ago" or "Not tested").

        When parent_layout is a QFormLayout (credentials group), the row is
        added directly. When it's a QVBoxLayout (no-auth hosts), it's wrapped
        in a group box.
        """
        # Compact row: full test button (quick cred test is inline per-field)
        self.test_status_label = QLabel("")  # internal sink — not shown in layout
        self.test_connection_btn = QPushButton("Test Connection...")
        self.test_connection_btn.setToolTip("Open connection test dialog (full test: credentials, upload, delete)")
        self.test_connection_btn.setEnabled(True)
        self.test_connection_btn.setVisible(False)

        self.test_status_label = QLabel("Not tested")

        test_row_widget = QWidget()
        test_row_layout = QHBoxLayout(test_row_widget)
        test_row_layout.setContentsMargins(0, 0, 0, 0)
        test_row_layout.addWidget(self.test_connection_btn)
        test_row_layout.addStretch()

        if isinstance(parent_layout, QFormLayout):
            parent_layout.addRow("", test_row_widget)
        else:
            test_group = QGroupBox("Connection Test (optional)")
            test_group_layout = QVBoxLayout(test_group)
            test_group_layout.addWidget(test_row_widget)
            parent_layout.addWidget(test_group)

        # Load cached results into the inline status label
        self._load_inline_test_status()

        # Connect button
        self.test_connection_btn.clicked.connect(self._open_test_dialog)

    def _open_test_dialog(self):
        """Open (or show) the ConnectionTestDialog."""
        if self._test_dialog is None:
            self._test_dialog = ConnectionTestDialog(self.host_config.name, parent=self)
            self._test_dialog.test_btn.clicked.connect(self.run_full_test)
            # Non-modal: user can leave it open
            self._test_dialog.setModal(False)
            # Load cached results into the dialog
            self._load_dialog_test_results()

        self._test_dialog.show()
        self._test_dialog.raise_()
        self._test_dialog.activateWindow()

    def _load_inline_test_status(self):
        """Load cached test results into the inline status label."""
        prefix = f"FileHosts/TestResults/{self.host_id}"
        timestamp = self.settings.value(f"{prefix}/timestamp", 0, type=int)

        if timestamp <= 0:
            self.test_status_label.setText("Not tested")
            return

        test_results = {
            'credentials_valid': self.settings.value(f"{prefix}/credentials_valid", False, type=bool),
            'user_info_valid': self.settings.value(f"{prefix}/user_info_valid", False, type=bool),
            'upload_success': self.settings.value(f"{prefix}/upload_success", False, type=bool),
            'delete_success': self.settings.value(f"{prefix}/delete_success", False, type=bool),
        }

        passed = sum(1 for v in test_results.values() if v)
        total = 4

        # Format relative time
        test_time = datetime.fromtimestamp(timestamp)
        time_str = test_time.strftime("%Y-%m-%d %H:%M")

        if passed == total:
            self.test_status_label.setText(f"✓ {passed}/{total} passed ({time_str})")
            self.test_status_label.setProperty("class", "status-success")
        elif passed == 0:
            self.test_status_label.setText(f"✗ {passed}/{total} passed ({time_str})")
            self.test_status_label.setProperty("class", "status-error")
        else:
            self.test_status_label.setText(f"⚠ {passed}/{total} passed ({time_str})")
            self.test_status_label.setProperty("class", "status-warning")
        self.test_status_label.style().unpolish(self.test_status_label)
        self.test_status_label.style().polish(self.test_status_label)

    def _update_inline_test_status(self, passed: int, total: int, time_str: str):
        """Update the inline status label with test results summary."""
        if passed == total:
            self.test_status_label.setText(f"✓ {passed}/{total} passed ({time_str})")
            self.test_status_label.setProperty("class", "status-success")
        elif passed == 0:
            self.test_status_label.setText(f"✗ {passed}/{total} passed ({time_str})")
            self.test_status_label.setProperty("class", "status-error")
        else:
            self.test_status_label.setText(f"⚠ {passed}/{total} passed ({time_str})")
            self.test_status_label.setProperty("class", "status-warning")
        self.test_status_label.style().unpolish(self.test_status_label)
        self.test_status_label.style().polish(self.test_status_label)

    def _load_dialog_test_results(self):
        """Load cached test results into the ConnectionTestDialog labels."""
        if not self._test_dialog:
            return

        prefix = f"FileHosts/TestResults/{self.host_id}"
        test_results = {
            'timestamp': self.settings.value(f"{prefix}/timestamp", 0, type=int),
            'credentials_valid': self.settings.value(f"{prefix}/credentials_valid", False, type=bool),
            'user_info_valid': self.settings.value(f"{prefix}/user_info_valid", False, type=bool),
            'upload_success': self.settings.value(f"{prefix}/upload_success", False, type=bool),
            'delete_success': self.settings.value(f"{prefix}/delete_success", False, type=bool),
            'error_message': self.settings.value(f"{prefix}/error_message", '', type=str)
        }

        if test_results['timestamp'] > 0:
            test_time = datetime.fromtimestamp(test_results['timestamp'])
            time_str = test_time.strftime("%Y-%m-%d %H:%M")

            tests = [
                test_results.get('credentials_valid'),
                test_results.get('user_info_valid'),
                test_results.get('upload_success'),
                test_results.get('delete_success')
            ]
            passed = sum(1 for t in tests if t)
            total = 4

            self._test_dialog.set_timestamp(f"{time_str} ({passed}/{total} tests passed)")

            self._set_dialog_test_label('credentials', test_results.get('credentials_valid'))
            if self.settings.value(f"{prefix}/unverified", False, type=bool):
                self._set_dialog_not_rechecked()
            self._set_dialog_test_label('userinfo', test_results.get('user_info_valid'))
            self._set_dialog_test_label('upload', test_results.get('upload_success'))

            # Delete test can be skipped
            if test_results.get('delete_success'):
                self._set_dialog_test_label('delete', True)
            elif test_results.get('upload_success') and not test_results.get('delete_success'):
                self._test_dialog.test_delete_label.setText("Unknown")
                self._test_dialog.test_delete_label.setProperty("class", "status-warning-light")
                self._test_dialog.test_delete_label.style().unpolish(self._test_dialog.test_delete_label)
                self._test_dialog.test_delete_label.style().polish(self._test_dialog.test_delete_label)
            else:
                self._set_dialog_test_label('delete', False)

            if test_results.get('error_message'):
                self._test_dialog.set_error(test_results['error_message'])
            else:
                self._test_dialog.set_error("")

    def _set_dialog_test_label(self, step: str, passed):
        """Helper to set a test label in the ConnectionTestDialog with QSS styling.

        Args:
            step: One of 'credentials', 'userinfo', 'upload', 'delete'
            passed: True/False/None for pass/fail/unknown
        """
        if not self._test_dialog:
            return

        label_map = {
            'credentials': self._test_dialog.test_credentials_label,
            'userinfo': self._test_dialog.test_userinfo_label,
            'upload': self._test_dialog.test_upload_label,
            'delete': self._test_dialog.test_delete_label,
        }
        label = label_map.get(step)
        if not label:
            return

        if passed is True:
            label.setText("Pass")
            label.setProperty("class", "status-success")
        elif passed is False:
            label.setText("Fail")
            label.setProperty("class", "status-error")
        else:
            label.setText("Unknown")
            label.setProperty("class", "status-warning-light")
        label.style().unpolish(label)
        label.style().polish(label)

    def _set_dialog_not_rechecked(self):
        """Show a credential test the host couldn't run now (1fichier: one
        account check per 5 minutes): neither a pass nor a fail."""
        if not self._test_dialog:
            return
        self._set_dialog_test_label('credentials', None)
        self._test_dialog.test_credentials_label.setText("○ Not re-checked")

    def _load_host_logo(self, host_id: str) -> Optional[QLabel]:
        """Load and create a clickable QLabel with the host's logo.

        Args:
            host_id: Host identifier (used to find logo file)

        Returns:
            Clickable QLabel with scaled logo pixmap, or None if logo not found
        """
        from src.gui.icon_manager import get_icon_manager

        icon_manager = get_icon_manager()
        if not icon_manager:
            return None

        try:
            # 40px tall for the dialog header
            logo_label = icon_manager.make_file_host_logo_label(host_id, 40)
            if logo_label is None:
                return None
            logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

            # Make clickable if referral URL exists
            if self.host_config.referral_url:
                from PyQt6.QtGui import QCursor, QDesktopServices
                from PyQt6.QtCore import QUrl

                logo_label.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                logo_label.setToolTip(f"Click to visit {self.host_config.name}")

                # Install event handler to detect clicks
                def open_referral_url(event):
                    if event.button() == Qt.MouseButton.LeftButton:
                        QDesktopServices.openUrl(QUrl(self.host_config.referral_url))
                        event.accept()

                logo_label.mousePressEvent = open_referral_url

            return logo_label
        except Exception:
            return None

    def _update_enable_button_state(self, enabled: bool):
        """Update button text and style based on worker state"""
        # Use QSS classes for theme-aware styling (defined in styles.qss)
        if enabled:
            self.enable_button.setText(f"Disable {self.host_config.name}")
            self.enable_button.setProperty("class", "host-disable-btn")
            self.enable_button.style().unpolish(self.enable_button)
            self.enable_button.style().polish(self.enable_button)
        else:
            self.enable_button.setText(f"Enable {self.host_config.name}")
            self.enable_button.setProperty("class", "host-enable-btn")
            self.enable_button.style().unpolish(self.enable_button)
            self.enable_button.style().polish(self.enable_button)

        # Browse Files button is enabled only when host is enabled and supported
        can_browse = enabled and self._browse_files_supported
        self.browse_files_btn.setEnabled(can_browse)
        if self._browse_files_supported and not enabled:
            self.browse_files_btn.setToolTip("Enable the host to browse its files")
        elif self._browse_files_supported:
            self.browse_files_btn.setToolTip("Open the file manager for this host")

    def _on_create_account_clicked(self):
        """Create an account on the host and save the token it gives, like a typed key."""
        host_name = self.host_config.name
        if self.saved_credentials:
            answer = QMessageBox.question(
                self, "Create account", REPLACE_TOKEN.format(host=host_name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return

        def client_factory():
            from src.network.service_client import build_service_client
            # credentials="" keeps the saved token out of the sign-up client
            return build_service_client(self.host_id, credentials="", require_credentials=False)

        dialog = HostSignUpDialog(self, self.host_id, get_adapter(self.host_id),
                                  client_factory, host_name=host_name)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        token = dialog.token if accepted else None
        dialog.deleteLater()    # parented to this dialog: don't keep one per click
        if token:
            self.creds_api_key_input.setText(token)
            self._on_apply_clicked()

    def _on_browse_files_clicked(self):
        """Emit browse_files_requested and close the dialog.

        The dialog is modal, so it must close before the (non-modal) file
        manager can be interacted with. Callers connect the signal and open
        the file manager via QTimer.singleShot to defer past exec() return.

        If there are unsaved edits, require Apply (or Cancel) — we don't offer
        a silent-discard path here because closing the dialog would drop the
        user's in-progress form changes.
        """
        if self.has_unsaved_changes:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.warning(
                self,
                "Unsaved Changes",
                "Apply your pending changes before opening the file manager?",
                QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Apply,
            )
            if reply != QMessageBox.StandardButton.Apply:
                return
            self._on_apply_clicked()
            if self.has_unsaved_changes:  # apply failed — abort
                return
        host_id = self.host_id
        self.browse_files_requested.emit(host_id)
        self.reject()

    def _on_enable_button_clicked(self):
        """Handle enable/disable button click - power button paradigm"""
        # Warn about unsaved changes
        if not self._check_unsaved_changes("Enabling/disabling the host"):
            return

        # Check if worker is currently running
        is_enabled = self.worker_manager.is_enabled(self.host_id) if self.worker_manager else False

        if is_enabled:
            # Disconnect ALL worker signals before disable
            if self.worker:
                try:
                    self.worker.log_message[str, str].disconnect(self._add_log)
                except TypeError:
                    pass
                try:
                    self.worker.test_completed.disconnect(self._on_worker_test_completed)
                except TypeError:
                    pass
                try:
                    self.worker.storage_updated.disconnect(self._on_worker_storage_updated)
                except TypeError:
                    pass

            # Disable: Manager handles worker shutdown AND INI persistence
            self.worker_manager.disable_host(self.host_id)
            self._update_enable_button_state(False)
            self.enable_error_label.setText("")

            # UPDATE CACHED VALUE - Critical for stale cache bug fix
            self.saved_enabled = False

            # Clear logs (worker is stopped)
            self.log_list.clear()
            self.worker = None
        else:
            # Enable: Manager handles worker spinup AND INI persistence on success
            self.worker_manager.enable_host(self.host_id)

            # Get worker from pending_workers (not workers yet) to catch ALL startup logs
            self.worker = self.worker_manager.pending_workers.get(self.host_id)
            if self.worker:
                self._connect_worker_signals()

            # Show enabling state - wait for spinup_complete signal
            self.enable_button.setText(f"Enabling {self.host_config.name}...")
            self.enable_button.setEnabled(False)
            self.enable_error_label.setText("")

    def _on_spinup_complete(self, host_id: str, error: str) -> None:
        """Handle worker spinup result from manager signal.

        Args:
            host_id: Host that completed spinup
            error: Error message (empty = success)
        """
        # Only handle if this is our host
        if host_id != self.host_id:
            return

        # Re-enable button
        self.enable_button.setEnabled(True)

        if error:
            # Spinup failed - disconnect signals and clear logs
            if self.worker:
                try:
                    self.worker.log_message[str, str].disconnect(self._add_log)
                    self.worker.test_completed.disconnect(self._on_worker_test_completed)
                    self.worker.storage_updated.disconnect(self._on_worker_storage_updated)
                except TypeError:
                    pass

            self._update_enable_button_state(False)
            #self.log_list.clear()  # Clear failed spinup logs
            self.worker = None

            # UPDATE CACHED VALUE - Critical for stale cache bug fix
            self.saved_enabled = False

            MAX_ERROR_LENGTH = 150
            display_error = error if len(error) <= MAX_ERROR_LENGTH else error[:MAX_ERROR_LENGTH] + "..."
            self.enable_error_label.setText(f"Failed to enable: {display_error}")
            self.enable_error_label.setToolTip(f"Failed to enable: {error}")
        else:
            # Spinup succeeded - ensure worker reference is set and signals connected
            # Bug fix: Set worker reference after spinup succeeds
            # Without this, test connection fails with "Host not enabled"
            if not self.worker:
                self.worker = self.worker_manager.get_worker(self.host_id)
                if self.worker:
                    self._connect_worker_signals()
                else:
                    from src.utils.logger import log
                    log(f"Worker spinup succeeded but get_worker returned None for {self.host_id}", level="warning", category="file_hosts")

            self._update_enable_button_state(True)
            self.enable_error_label.setText("")
            self.enable_error_label.setToolTip("")

            # UPDATE CACHED VALUE - Critical for stale cache bug fix
            self.saved_enabled = True



    def _load_storage_from_cache(self):
        """Load and display storage from cache if available"""
        if not self.storage_bar:
            return

        from src.core.file_host_config import get_host_family
        if get_host_family(self.host_id) == 'k2s':
            from src.core.file_host_config import get_k2s_family_storage
            used, total = get_k2s_family_storage()
            if total <= 0:
                return
            left = total - used
        else:
            # Read from QSettings cache directly (same as File Hosts tab)
            # Bug fix: Use QSettings instead of worker cache to avoid dependency on worker existence
            total_str = self.settings.value(f"FileHosts/{self.host_id}/storage_total", "0")
            left_str = self.settings.value(f"FileHosts/{self.host_id}/storage_left", "0")

            try:
                total = int(total_str) if total_str else 0
                left = int(left_str) if left_str else 0
            except (ValueError, TypeError) as e:
                from src.utils.logger import log
                log(f"Failed to parse cached storage for {self.host_id}: {e}", level="debug", category="file_hosts")
                return

            # Only update if we have valid cached data
            if total == 0 and left == 0:
                from src.utils.logger import log
                log(f"No cached storage data for {self.host_id}", level="debug", category="file_hosts")
                return

            if total <= 0 or left < 0 or left > total:
                from src.utils.logger import log
                log(f"Invalid cached storage for {self.host_id}: total={total}, left={left}", level="warning", category="file_hosts")
                return

        self.storage_bar.update_storage(
            total_bytes=total,
            left_bytes=left,
            host_id=self.host_id,
        )
        from src.core.file_host_config import get_host_family
        if get_host_family(self.host_id) == "k2s":
            from PyQt6.QtCore import QSettings
            s = QSettings("BBDropUploader", "BBDropGUI")
            prefix = f"FileHosts/{self.host_id}"
            try:
                avail = int(s.value(f"{prefix}/traffic_available", "0") or 0)
                ceiling = int(s.value(f"{prefix}/traffic_ceiling", "0") or 0)
            except (TypeError, ValueError):
                avail, ceiling = 0, 0
            reset_at = s.value(f"{prefix}/traffic_reset_at", "", type=str) or ""
            self.traffic_bar.update_traffic(avail, ceiling, reset_at, self.host_id)

    def load_and_display_test_results(self):
        """Load and display existing test results from QSettings cache.

        Updates both the inline status label and the ConnectionTestDialog
        (if it is open).
        """
        # Update inline status label
        self._load_inline_test_status()
        # Update dialog labels if open
        self._load_dialog_test_results()

    def _run_network_check(self, host_config) -> dict:
        """DNS resolve and TCP connect timing for the host.

        Returns dict with keys: hostname, ip, rtt_ms, error. When the host
        connects through a proxy the direct check is skipped (it would bypass
        the proxy and expose the user's IP) and ``ip`` carries the skip text.
        """
        import socket
        import time as _time
        from urllib.parse import urlparse
        from src.network.service_client import network_check_skip_reason

        result = {'hostname': None, 'ip': None, 'rtt_ms': None, 'error': None}

        try:
            skip_reason = network_check_skip_reason(self.host_id)
        except Exception as e:
            result['error'] = f"Proxy: {e}"
            return result
        if skip_reason:
            result['ip'] = skip_reason
            return result

        url = network_check_url(self.host_id, host_config)
        if not url:
            result['error'] = "No URL available"
            return result

        parsed = urlparse(url)
        hostname = parsed.hostname
        result['hostname'] = hostname
        if not hostname:
            result['error'] = "Could not extract hostname"
            return result

        port = parsed.port or (443 if parsed.scheme == 'https' else 80)

        try:
            result['ip'] = socket.gethostbyname(hostname)
        except socket.gaierror as e:
            result['error'] = f"DNS: {e}"
            return result

        try:
            t0 = _time.monotonic()
            sock = socket.create_connection((hostname, port), timeout=5)
            result['rtt_ms'] = (_time.monotonic() - t0) * 1000
            sock.close()
        except Exception as e:
            result['error'] = f"Connect: {e}"

        return result

    def _open_cred_test_modal(self):
        """Open the credential test modal with live diagnostic output."""
        credentials = self.get_credentials()
        if not credentials:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "No Credentials", "Enter credentials before testing.")
            return

        from src.core.file_host_config import get_config_manager
        host_config = get_config_manager().get_host(self.host_id)
        if not host_config:
            return

        dlg = CredentialTestDialog(host_config, self.host_id, credentials, parent=self)
        dlg.exec()

    def _run_standalone_test(self, credentials: str):
        """Run standalone test without worker (for disabled hosts).

        Builds a service client (the host's proxy, the app's bandwidth counter)
        to test credentials only.
        Does not test upload/delete (requires full worker context).

        Args:
            credentials: Credentials string to test
        """
        from PyQt6.QtCore import QThreadPool
        from src.utils.logger import log
        from src.network.service_client import build_service_client
        from src.core.file_host_config import get_config_manager
        from src.processing.tasks import BackgroundTask

        # Owned here too, not only by run_full_test: enabled again when the
        # test finishes.
        self.test_connection_btn.setEnabled(False)
        self._standalone_results = {
            'timestamp': int(time.time()),
            'credentials_valid': False,
            'user_info_valid': False,
            'upload_success': False,
            'delete_success': False,
            'error_message': ''
        }

        try:
            config_manager = get_config_manager()
            host_config = config_manager.get_host(self.host_id)
            if not host_config:
                raise Exception(f"Host config not found: {self.host_id}")

            # Network diagnostics before credential test
            net = self._run_network_check(host_config)
            if self._test_dialog:
                if net['error'] and not net['ip']:
                    self._test_dialog.set_network_info(f"Error: {net['error']}", None)
                else:
                    self._test_dialog.set_network_info(net['ip'] or "—", net['rtt_ms'])
        except Exception as e:
            self._standalone_test_failed(str(e))
            return

        def test_credentials():
            # Test credentials only (no upload/delete without worker)
            client = build_service_client(
                self.host_id,
                credentials=credentials,
                host_config=host_config,
                log_callback=lambda msg, level="info": log(f"{host_config.name} Test: {msg}", level=level, category="file_hosts")
            )
            return client.test_credentials()

        # Logging in can take 15 s or more (FileJoker answers its login
        # captcha after a 15 s wait), so it runs off the GUI thread.
        task = BackgroundTask(test_credentials)
        task.signals.finished.connect(self._standalone_test_done)
        task.signals.error.connect(self._standalone_test_failed)
        self._standalone_task = task  # its signals object outlives the emit
        QThreadPool.globalInstance().start(task)

    def _standalone_test_failed(self, error_message: str):
        """The standalone test's login or setup raised."""
        from src.utils.logger import log
        log(f"Standalone test failed for {self.host_id}: {error_message}", level="warning", category="file_hosts")
        self._standalone_results['error_message'] = error_message
        self._finish_standalone_test('', '')

    def _standalone_test_done(self, cred_result: dict):
        """The standalone test's login came back (on the GUI thread)."""
        try:
            success_message, unverified_message = self._read_standalone_result(cred_result)
        except Exception as e:
            # As before the login moved off the GUI thread: a failure here is
            # the test's error, and the results are still saved and shown.
            self._standalone_test_failed(str(e))
            return
        self._finish_standalone_test(success_message, unverified_message)

    def _read_standalone_result(self, cred_result: dict):
        """Fill the results from the host's answer and cache its storage.

        Returns (success_message, unverified_message)."""
        from src.utils.logger import log
        results = self._standalone_results
        # The host's own words for a passed credential test (e.g. 1fichier's tier)
        success_message = ''
        # The host's words when it couldn't check the credentials now: not a pass
        unverified_message = ''

        if cred_result.get('success') and cred_result.get('unverified'):
            # e.g. 1fichier's one account check per 5 minutes: shown, not saved as a pass
            unverified_message = cred_result.get('message') or 'Credentials not re-checked'
        elif cred_result.get('success'):
            results['credentials_valid'] = True
            results['user_info_valid'] = bool(cred_result.get('user_info'))
            success_message = cred_result.get('message') or ''

            # Cache storage if available
            user_info = cred_result.get('user_info', {})
            if user_info:
                storage_total = user_info.get('storage_total')
                storage_left = user_info.get('storage_left')
                if storage_total is not None and storage_left is not None:
                    try:
                        total = int(storage_total)
                        left = int(storage_left)
                        # Save to QSettings cache
                        self.settings.setValue(f"FileHosts/{self.host_id}/storage_ts", int(time.time()))
                        self.settings.setValue(f"FileHosts/{self.host_id}/storage_total", str(total))
                        self.settings.setValue(f"FileHosts/{self.host_id}/storage_left", str(left))
                        self.settings.sync()
                        # Update storage bar if present
                        if self.storage_bar:
                            self._load_storage_from_cache()
                    except (ValueError, TypeError) as e:
                        log(f"Failed to parse storage during standalone test: {e}", level="debug", category="file_hosts")
        else:
            results['error_message'] = cred_result.get('message', 'Credential test failed')

        return success_message, unverified_message

    def _finish_standalone_test(self, success_message: str, unverified_message: str):
        """Save the standalone test's results and show them."""
        results = self._standalone_results

        # Save test results to cache
        prefix = f"FileHosts/TestResults/{self.host_id}"
        self.settings.setValue(f"{prefix}/timestamp", results['timestamp'])
        self.settings.setValue(f"{prefix}/credentials_valid", results['credentials_valid'])
        self.settings.setValue(f"{prefix}/user_info_valid", results['user_info_valid'])
        self.settings.setValue(f"{prefix}/upload_success", results['upload_success'])
        self.settings.setValue(f"{prefix}/delete_success", results['delete_success'])
        self.settings.setValue(f"{prefix}/error_message", results['error_message'])
        # Only a credential test the host couldn't run stores this flag
        if unverified_message:
            self.settings.setValue(f"{prefix}/unverified", True)
        else:
            self.settings.remove(f"{prefix}/unverified")
        self.settings.sync()

        # Re-enable buttons
        self.test_connection_btn.setEnabled(True)

        # Update timestamp for summary
        test_time = datetime.fromtimestamp(results['timestamp'])
        time_str = test_time.strftime("%Y-%m-%d %H:%M")

        tests_passed = sum([
            results['credentials_valid'],
            results['user_info_valid']
        ])

        # Update inline status label
        self._update_inline_test_status(tests_passed, 2, time_str)

        # Update dialog labels if open
        if self._test_dialog:
            self._test_dialog.test_btn.setEnabled(True)
            self._set_dialog_test_label(
                'credentials', None if unverified_message else results['credentials_valid'])
            if results['credentials_valid'] and success_message:
                self._test_dialog.test_credentials_label.setText(f"Pass — {success_message}")
            elif unverified_message:
                self._test_dialog.test_credentials_label.setText(f"○ {unverified_message}")
            self._set_dialog_test_label('userinfo', results['user_info_valid'])
            # Mark upload/delete as "Not tested" for standalone test
            self._test_dialog.test_upload_label.setText("Not tested (host disabled)")
            self._test_dialog.test_upload_label.setProperty("class", "status-warning-light")
            self._test_dialog.test_upload_label.style().unpolish(self._test_dialog.test_upload_label)
            self._test_dialog.test_upload_label.style().polish(self._test_dialog.test_upload_label)
            self._test_dialog.test_delete_label.setText("Not tested (host disabled)")
            self._test_dialog.test_delete_label.setProperty("class", "status-warning-light")
            self._test_dialog.test_delete_label.style().unpolish(self._test_dialog.test_delete_label)
            self._test_dialog.test_delete_label.style().polish(self._test_dialog.test_delete_label)
            self._test_dialog.set_error(results['error_message'])
            self._test_dialog.set_timestamp(f"{time_str} ({tests_passed}/2 credential tests passed)")

    def run_full_test(self):
        """Run complete test sequence via worker: credentials, user info, upload, delete"""
        # Get credentials from live field values (no save required)
        credentials = self.get_credentials()
        if not credentials:
            self.test_status_label.setText("✗ No credentials entered")
            self.test_status_label.setProperty("class", "status-error")
            self.test_status_label.style().unpolish(self.test_status_label)
            self.test_status_label.style().polish(self.test_status_label)
            if self._test_dialog:
                self._test_dialog.set_timestamp("Error: No credentials entered")
            return

        # Check if worker available - use standalone test if not
        if not self.worker:
            # Update UI to show testing
            self.test_connection_btn.setEnabled(False)
            self.test_status_label.setText("Testing...")
            if self._test_dialog:
                self._test_dialog.test_btn.setEnabled(False)
                self._test_dialog.set_timestamp("Testing credentials (host disabled)...")
                self._test_dialog.test_credentials_label.setText("Running...")
                self._test_dialog.test_userinfo_label.setText("Waiting...")
                self._test_dialog.test_upload_label.setText("Skipped (host disabled)")
                self._test_dialog.test_delete_label.setText("Skipped (host disabled)")
                self._test_dialog.set_error("")
            # Run standalone test (credentials only, no upload/delete)
            self._run_standalone_test(credentials)
            return

        # Update UI to show testing
        self.test_connection_btn.setEnabled(False)
        self.test_status_label.setText("Testing...")
        if self._test_dialog:
            self._test_dialog.test_btn.setEnabled(False)
            self._test_dialog.set_timestamp("Testing...")
            self._test_dialog.set_all_running()

        # Network diagnostics (fast, runs on calling thread before worker picks up)
        if self._test_dialog and self.host_config:
            net = self._run_network_check(self.host_config)
            if net['error'] and not net['ip']:
                self._test_dialog.set_network_info(f"Error: {net['error']}", None)
            else:
                self._test_dialog.set_network_info(net['ip'] or "—", net['rtt_ms'])

        # Queue test request to be processed in worker's run() loop (non-blocking)
        # This ensures test executes in worker thread context where it belongs
        self.worker.queue_test_request(credentials)

    def _on_worker_test_completed(self, host_id: str, results: dict):
        """Handle test completion from worker.

        Updates both the inline status label and the ConnectionTestDialog
        (if it is open).
        """
        if host_id != self.host_id:
            return  # Not for us

        # Re-enable buttons
        self.test_connection_btn.setEnabled(True)

        # Calculate summary
        test_time = datetime.fromtimestamp(results['timestamp'])
        time_str = test_time.strftime("%Y-%m-%d %H:%M")

        tests_passed = sum([
            results.get('credentials_valid', False),
            results.get('user_info_valid', False),
            results.get('upload_success', False),
            results.get('delete_success', False)
        ])

        # Update inline status label
        self._update_inline_test_status(tests_passed, 4, time_str)

        # Update dialog labels if open
        if self._test_dialog:
            self._test_dialog.test_btn.setEnabled(True)
            self._set_dialog_test_label('credentials', results.get('credentials_valid', False))
            if results.get('unverified'):
                self._set_dialog_not_rechecked()
            self._set_dialog_test_label('userinfo', results.get('user_info_valid', False))
            self._set_dialog_test_label('upload', results.get('upload_success', False))
            self._set_dialog_test_label('delete', results.get('delete_success', False))
            self._test_dialog.set_error(results.get('error_message', ''))
            self._test_dialog.set_timestamp(f"{time_str} ({tests_passed}/4 tests passed)")

    def _on_worker_storage_updated(self, host_id: str, total, left):
        """Handle storage update from worker"""
        from src.core.file_host_config import get_host_family
        is_family_match = (
            get_host_family(self.host_id) == 'k2s' and
            get_host_family(host_id) == 'k2s'
        )
        if host_id != self.host_id and not is_family_match:
            return
        if not self.storage_bar:
            return

        # Update storage bar
        self.storage_bar.update_storage(
            total_bytes=total,
            left_bytes=left,
            host_id=self.host_id,
        )
        from src.core.file_host_config import get_host_family
        if get_host_family(self.host_id) == "k2s":
            from PyQt6.QtCore import QSettings
            s = QSettings("BBDropUploader", "BBDropGUI")
            prefix = f"FileHosts/{self.host_id}"
            try:
                avail = int(s.value(f"{prefix}/traffic_available", "0") or 0)
                ceiling = int(s.value(f"{prefix}/traffic_ceiling", "0") or 0)
            except (TypeError, ValueError):
                avail, ceiling = 0, 0
            reset_at = s.value(f"{prefix}/traffic_reset_at", "", type=str) or ""
            self.traffic_bar.update_traffic(avail, ceiling, reset_at, self.host_id)

    def _on_storage_bar_clicked(self, event):
        """Open dialog to edit K2S family storage quota."""
        from PyQt6.QtWidgets import QInputDialog
        from src.core.file_host_config import get_k2s_family_storage, save_k2s_family_quota

        used, total = get_k2s_family_storage()
        current_gib = total / (1024 * 1024 * 1024)

        new_gib, ok = QInputDialog.getInt(
            self, "K2S Family Storage Quota",
            "Total storage quota (GiB):\n\n"
            "This quota is shared across Keep2Share, TezFiles, and FileBoom.",
            value=int(current_gib),
            min=1,
            max=1000000,
        )

        if ok and new_gib > 0:
            new_total = new_gib * 1024 * 1024 * 1024
            save_k2s_family_quota(new_total)
            self._load_storage_from_cache()
            # Propagate to sibling K2S dialogs via storage_updated signal
            from src.core.file_host_config import get_family_members
            left = new_total - used
            main_win = self.parent()
            if main_win is not None:
                mgr = getattr(main_win, 'file_host_manager', None)
                if mgr is not None:
                    for host_id in get_family_members('k2s'):
                        mgr.storage_updated.emit(host_id, new_total, left)

    def _on_traffic_bar_clicked(self, event):
        """Open dialog to edit per-host daily traffic ceiling."""
        from PyQt6.QtWidgets import QInputDialog
        from PyQt6.QtCore import QSettings

        s = QSettings("BBDropUploader", "BBDropGUI")
        prefix = f"FileHosts/{self.host_id}"
        try:
            ceiling = int(s.value(f"{prefix}/traffic_ceiling", "0") or 0)
        except (ValueError, TypeError):
            ceiling = 0
        current_gib = ceiling // (1024 * 1024 * 1024) if ceiling > 0 else 0

        new_gib, ok = QInputDialog.getInt(
            self, "Daily Traffic Ceiling",
            "Daily traffic limit (GiB):",
            value=int(current_gib),
            min=1,
            max=1000000,
        )
        if ok and new_gib > 0:
            s.setValue(f"{prefix}/traffic_ceiling", str(new_gib * 1024 * 1024 * 1024))
            s.sync()
            self._load_storage_from_cache()
            self._update_traffic_reset_label()

    def _update_traffic_reset_label(self):
        """Update the 'Resets in H:MM:SS' countdown label."""
        if not self._traffic_reset_label:
            return
        reset_at = getattr(self.traffic_bar, '_traffic_reset_at', "") if self.traffic_bar else ""
        if not reset_at:
            self._traffic_reset_label.setText("")
            return
        try:
            from datetime import datetime, timezone
            reset_dt = datetime.fromisoformat(reset_at)
            secs = int((reset_dt - datetime.now(timezone.utc)).total_seconds())
            if secs <= 0:
                self._traffic_reset_label.setText("Resetting...")
            else:
                h, rem = divmod(secs, 3600)
                m, s = divmod(rem, 60)
                if h > 0:
                    self._traffic_reset_label.setText(f"Resets in {h}:{m:02d}:{s:02d}")
                else:
                    self._traffic_reset_label.setText(f"Resets in {m}:{s:02d}")
        except (ValueError, TypeError):
            self._traffic_reset_label.setText("")

    def _update_metrics_display(self):
        """Update metrics grid labels from MetricsStore."""
        try:
            from src.utils.metrics_store import get_metrics_store

            store = get_metrics_store()
            if not store:
                return

            # Get metrics for all three periods
            session = store.get_session_metrics(self.host_id) or {}
            today = store.get_aggregated_metrics(self.host_id, 'today') or {}
            all_time = store.get_aggregated_metrics(self.host_id, 'all_time') or {}

            periods = [
                ('session', session),
                ('today', today),
                ('alltime', all_time)
            ]

            # Update all metric labels
            for period_key, metrics in periods:
                # Uploaded bytes
                bytes_val = metrics.get('bytes_uploaded', 0)
                bytes_text = format_binary_size(bytes_val) if bytes_val > 0 else "--"
                self._metric_labels[f'bytes_{period_key}'].setText(bytes_text)

                # Files uploaded
                files_val = metrics.get('files_uploaded', 0)
                files_text = str(files_val) if files_val > 0 else "--"
                self._metric_labels[f'files_{period_key}'].setText(files_text)

                # Avg Speed (convert bytes/s to KiB/s)
                avg_speed = metrics.get('avg_speed', 0)
                avg_text = format_binary_rate(avg_speed / 1024) if avg_speed > 0 else "--"
                self._metric_labels[f'avg_speed_{period_key}'].setText(avg_text)

                # Peak Speed (convert bytes/s to KiB/s)
                peak_speed = metrics.get('peak_speed', 0)
                peak_text = format_binary_rate(peak_speed / 1024) if peak_speed > 0 else "--"
                self._metric_labels[f'peak_speed_{period_key}'].setText(peak_text)

                # Success Rate
                success_rate = metrics.get('success_rate', 0)
                files_uploaded = metrics.get('files_uploaded', 0)
                files_failed = metrics.get('files_failed', 0)
                total_files = files_uploaded + files_failed

                if total_files > 0:
                    success_text = f"{success_rate:.1f}%"
                else:
                    success_text = "--"
                self._metric_labels[f'success_{period_key}'].setText(success_text)

        except Exception as e:
            from src.utils.logger import log
            log(f"Failed to update metrics display: {e}", level="warning", category="file_hosts")
            # Set all labels to error state
            for label in self._metric_labels.values():
                label.setText("--")

    def get_trigger_settings(self):
        """Get trigger setting from dropdown as single string value"""
        selected_trigger = self.trigger_combo.currentData()
        return selected_trigger if selected_trigger else "disabled"

    def get_credentials(self):
        """Get entered credentials from multi-field layout.

        Returns credential string in format:
        - "api_key" for API key only hosts
        - "username:password" for session/token_login hosts
        - "api_key|username:password" for mixed auth hosts
        """
        # Build credentials from dynamic fields based on auth type
        if self.host_config.auth_type in ["api_key", "bearer"]:
            # API key only
            if self.creds_api_key_input:
                api_key = self.creds_api_key_input.text().strip()
                return api_key if api_key else None
            return None

        elif self.host_config.auth_type == "mixed":
            # Both API key and username/password
            api_key = self.creds_api_key_input.text().strip() if self.creds_api_key_input else ""
            username = self.creds_username_input.text().strip() if self.creds_username_input else ""
            password = self.creds_password_input.text().strip() if self.creds_password_input else ""

            # Build mixed format: api_key|username:password
            if api_key and username and password:
                return f"{api_key}|{username}:{password}"
            elif api_key:
                return api_key  # Partial: API key only
            elif username and password:
                return f"{username}:{password}"  # Partial: session only
            return None

        else:
            # Username and password only (token_login, session, etc.)
            if self.creds_username_input and self.creds_password_input:
                username = self.creds_username_input.text().strip()
                password = self.creds_password_input.text().strip()
                if username and password:
                    return f"{username}:{password}"
            return None


    def get_enabled_state(self):
        """Get enabled checkbox state"""
        return self.worker_manager.is_enabled(self.host_id) if self.worker_manager else False

    def _load_initial_logs(self):
        """Load existing worker logs from file (called once on dialog open).

        Limits to 100 most recent entries from current session to prevent memory bloat.
        """
        try:
            from src.utils.logging import get_logger
            logger = get_logger()
            log_content = logger.read_current_log()

            # Find most recent "GUI loaded" to mark session start
            lines = log_content.splitlines()
            session_start_index = None
            for i in range(len(lines) - 1, -1, -1):  # Search backwards
                if "GUI loaded" in lines[i]:
                    session_start_index = i
                    break

            # Only process lines from session start onwards (or last 1000 if no marker)
            if session_start_index is not None:
                lines = lines[session_start_index:]
            else:
                lines = lines[-1000:]  # Fallback limit to prevent unbounded loading

            # Filter for this host's messages (limit to most recent 100).
            # Must match FileHostWorker._log's "<name>: " prefix; anchored on
            # the category tag so other modules' lines mentioning
            # "<name>: " don't leak in.
            worker_identifier = f"[file_hosts] {self.host_config.name}: "
            matching_lines = [line for line in lines if worker_identifier in line]

            # Take only last 100 (most recent) and insert in reverse order (newest first)
            for line in matching_lines[-100:]:
                # Strip log level prefixes and category tags for cleaner display
                # (the level only where it sits, after the date and time, and the
                # first tag, so an entry's details stay as written)
                cleaned_line = re.sub(r"^(\S+ \S+ )DEBUG: ", r"\1", line, count=1)
                cleaned_line = cleaned_line.replace("[file_hosts] ", "", 1)
                self.log_list.add_entry(cleaned_line)  # Most recent at top
        except Exception:
            pass  # Silent fail if logging disabled

    def _add_log(self, level: str, message: str):
        """Add new log message from worker signal"""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # One line per entry; details open on double-click. Keep 100 entries.
        self.log_list.add_entry(f"{timestamp} {message}", max_rows=100)

    def _connect_worker_signals(self):
        """Connect to worker signals (disconnects first to prevent duplicates).

        This method is idempotent - safe to call multiple times.
        Used in both constructor (initial connection) and spinup callback (reconnection to new worker).
        """
        if not self.worker:
            return

        # Disconnect old connections (prevents duplicate signal connections)
        try:
            self.worker.log_message[str, str].disconnect(self._add_log)
        except TypeError:
            pass  # Not connected yet

        try:
            self.worker.test_completed.disconnect(self._on_worker_test_completed)
        except TypeError:
            pass  # Not connected yet

        try:
            self.worker.storage_updated.disconnect(self._on_worker_storage_updated)
        except TypeError:
            pass  # Not connected yet

        # Connect to current worker with explicit QueuedConnection
        self.worker.log_message[str, str].connect(self._add_log, Qt.ConnectionType.QueuedConnection)
        self.worker.test_completed.connect(self._on_worker_test_completed, Qt.ConnectionType.QueuedConnection)
        self.worker.storage_updated.connect(self._on_worker_storage_updated, Qt.ConnectionType.QueuedConnection)

    def _mark_dirty(self):
        """Mark dialog as having unsaved changes"""
        self.has_unsaved_changes = True
        self.apply_btn.setEnabled(True)

    def _update_proxy_section_state(self):
        """Disable proxy dropdown when global/category is No Proxy or OS Proxy."""
        from src.proxy.storage import ProxyStorage
        _SPECIAL_VALUES = (
            SimpleProxyDropdown.VALUE_DIRECT,
            SimpleProxyDropdown.VALUE_OS_PROXY,
            SimpleProxyDropdown.VALUE_TOR,
        )
        storage = ProxyStorage()

        # Check category-level first
        category_pool = storage.get_pool_assignment("file_hosts", None)

        # Category overrides global
        if category_pool:
            # Category has explicit setting
            if category_pool in _SPECIAL_VALUES:
                is_locked = True
                is_direct = category_pool == SimpleProxyDropdown.VALUE_DIRECT
                is_tor = category_pool == SimpleProxyDropdown.VALUE_TOR
            else:
                # Category has a pool - allow per-host override
                is_locked = False
                is_direct = False
                is_tor = False
        else:
            # No category override - check global
            global_pool = storage.get_global_default_pool()
            use_os = storage.get_use_os_proxy()

            if global_pool and global_pool in _SPECIAL_VALUES:
                # Global is a special value - lock per-host dropdown
                is_locked = True
                is_direct = global_pool == SimpleProxyDropdown.VALUE_DIRECT
                is_tor = global_pool == SimpleProxyDropdown.VALUE_TOR
            elif global_pool:
                # Global has a pool - allow per-host override
                is_locked = False
                is_direct = False
                is_tor = False
            elif use_os:
                # Legacy OS proxy fallback
                is_locked = True
                is_direct = False
                is_tor = False
            else:
                # Nothing set - direct by default
                is_locked = True
                is_direct = True
                is_tor = False

        self.proxy_dropdown.setEnabled(not is_locked)
        self.proxy_test_btn.setEnabled(not is_locked)

        if is_locked:
            # Clear any stale service-level pool assignment so the resolver
            # doesn't pick up an old pool when global/category says direct.
            storage.clear_pool_assignment("file_hosts", self.host_id)

            # Set dropdown to show the effective value
            self.proxy_dropdown.blockSignals(True)
            if is_tor:
                target_value = SimpleProxyDropdown.VALUE_TOR
            elif is_direct:
                target_value = SimpleProxyDropdown.VALUE_DIRECT
            else:
                target_value = SimpleProxyDropdown.VALUE_OS_PROXY
            for i in range(self.proxy_dropdown.count()):
                if self.proxy_dropdown.itemData(i) == target_value:
                    self.proxy_dropdown.setCurrentIndex(i)
                    break
            self.proxy_dropdown.blockSignals(False)

            if is_direct:
                self.proxy_dropdown.setToolTip("Proxy disabled globally (Direct Connection)")
            elif is_tor:
                self.proxy_dropdown.setToolTip("Using Tor (set at category or global level)")
            else:
                self.proxy_dropdown.setToolTip("Using OS system proxy (set globally)")

    def _update_proxy_test_button(self):
        """Update proxy test button state based on current selection."""
        # Skip if already disabled by global setting
        if not self.proxy_dropdown.isEnabled():
            return
        value = self.proxy_dropdown.currentData()
        # Disable for Direct Connection or OS System Proxy
        is_pool = value not in (SimpleProxyDropdown.VALUE_DIRECT, SimpleProxyDropdown.VALUE_OS_PROXY, SimpleProxyDropdown.VALUE_TOR, SimpleProxyDropdown.VALUE_USE_DEFAULT, None)
        self.proxy_test_btn.setEnabled(is_pool)
        self.proxy_test_btn.setToolTip("Test proxy connection" if is_pool else "Select a proxy pool to test")

    def _test_proxy(self):
        """Test the currently selected proxy pool."""
        from src.proxy.storage import ProxyStorage
        from src.proxy.tester import ProxyTester
        from PyQt6.QtWidgets import QMessageBox

        value = self.proxy_dropdown.currentData()
        if value in (SimpleProxyDropdown.VALUE_DIRECT, SimpleProxyDropdown.VALUE_OS_PROXY, SimpleProxyDropdown.VALUE_TOR, SimpleProxyDropdown.VALUE_USE_DEFAULT, None):
            QMessageBox.information(self, "No Proxy", "Select a proxy pool to test.")
            return

        storage = ProxyStorage()
        pool = storage.get_pool(value)
        if not pool or not pool.proxies:
            QMessageBox.warning(self, "Empty Pool", "Selected pool has no proxies.")
            return

        proxy = pool.proxies[0]
        self.proxy_test_btn.setEnabled(False)
        self.proxy_test_btn.setText("Testing...")

        try:
            tester = ProxyTester()
            result = tester.test_proxy(proxy)
            if result.success:
                QMessageBox.information(self, "Success", f"Proxy {proxy.host}:{proxy.port} working.\nResponse: {result.response_time_ms:.0f}ms")
            else:
                QMessageBox.warning(self, "Failed", f"Proxy {proxy.host}:{proxy.port} failed.\nError: {result.error}")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Test error: {e}")
        finally:
            self.proxy_test_btn.setEnabled(True)
            self.proxy_test_btn.setText("Test")

    def _adjust_bbcode_height(self):
        """Adjust BBCode format text edit height based on content (1-3 lines)."""
        doc = self.bbcode_format_edit.document()
        line_count = doc.blockCount()
        line_height = self.bbcode_format_edit.fontMetrics().lineSpacing()
        # Clamp between 1 and 3 lines
        visible_lines = max(1, min(3, line_count))
        new_height = line_height * visible_lines + 12  # 12px for padding/margins
        self.bbcode_format_edit.setFixedHeight(new_height)

    def eventFilter(self, obj, event):
        """Open the BBCode link format editor when the field is clicked.

        Filter is installed on the QPlainTextEdit's viewport rather than the
        widget itself so FocusIn doesn't trigger a reopen loop after the
        dialog closes and focus returns to the field.
        """
        if (
            obj is self.bbcode_format_edit.viewport()
            and event.type() == event.Type.MouseButtonPress
        ):
            self._open_bbcode_link_format_editor()
            return True
        return super().eventFilter(obj, event)

    def _open_bbcode_link_format_editor(self):
        """Open the BBCode link format editor dialog."""
        dialog = PlaceholderEditorDialog(
            title="BBCode Link Format",
            placeholders=LINK_PLACEHOLDERS,
            initial_text=self.bbcode_format_edit.toPlainText(),
            parent=self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_text = dialog.get_text()
            if new_text != self.bbcode_format_edit.toPlainText():
                self.bbcode_format_edit.setPlainText(new_text)
                self._mark_dirty()

    def _check_unsaved_changes(self, action_name: str) -> bool:
        """Check for unsaved changes and warn user.

        Returns:
            True if should proceed (no changes or user confirmed), False otherwise
        """
        if not self.has_unsaved_changes:
            return True

        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.warning(
            self,
            "Unsaved Changes",
            f"You have unsaved changes. {action_name} will use the currently saved settings.\n\n"
            f"Click 'Apply' first to use the new settings, or click 'Proceed' to continue with saved settings.",
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel |
            QMessageBox.StandardButton.Yes,  # Yes = "Proceed"
            QMessageBox.StandardButton.Apply
        )

        if reply == QMessageBox.StandardButton.Apply:
            self._on_apply_clicked()  # Apply changes then proceed
            return True
        elif reply == QMessageBox.StandardButton.Yes:  # Proceed without applying
            return True
        else:  # Cancel
            return False

    def _on_apply_clicked(self):
        """Apply changes without closing dialog.

        Saves credentials to encrypted storage and trigger settings to INI file.
        Only resets dirty flag if all operations succeed. Reports granular errors
        to distinguish partial vs complete failures.
        """
        from PyQt6.QtWidgets import QMessageBox

        # Disable Apply button during save to prevent rapid clicks
        self.apply_btn.setEnabled(False)
        errors = []  # Collect all errors for granular reporting

        # Save credentials from multi-field layout (separate try-except)
        credentials = self.get_credentials()  # Use get_credentials() to build from fields
        if credentials:
                try:
                    # Bug fix: Correct function name is set_credential, not store_credential
                    from src.utils.credentials import set_credential, encrypt_password
                    encrypted = encrypt_password(credentials)
                    set_credential(f"file_host_{self.host_id}_credentials", encrypted)

                    # Update worker with new credentials (thread-safe via signal)
                    if self.worker:
                        self.worker.credentials_update_requested.emit(credentials)

                    # Let the host's adapter react (e.g. forget a rejected key)
                    adapter = get_adapter(self.host_id)
                    if adapter:
                        adapter.on_credentials_saved()
                except (ValueError, TypeError) as e:
                    errors.append(f"Credentials encryption failed: {str(e)}")
                except IOError as e:
                    errors.append(f"Credentials storage failed: {str(e)}")
                except Exception as e:
                    errors.append(f"Credentials: {str(e)}")

        # Save trigger settings to INI (separate try-except)
        try:
            from src.core.file_host_config import save_file_host_setting

            selected = self.trigger_combo.currentData()
            trigger_value = selected if selected else "disabled"
            save_file_host_setting(self.host_id, "trigger", trigger_value)
        except IOError as e:
            errors.append(f"Trigger settings file I/O failed: {str(e)}")
        except Exception as e:
            errors.append(f"Trigger settings: {str(e)}")

        # Save host settings to INI (separate try-except for granular error reporting)
        try:
            from src.core.file_host_config import save_file_host_setting

            # Save each setting individually
            save_file_host_setting(self.host_id, "auto_retry", self.auto_retry_check.isChecked())
            save_file_host_setting(self.host_id, "max_retries", self.max_retries_spin.value())
            save_file_host_setting(self.host_id, "max_connections", self.max_connections_spin.value())
            save_file_host_setting(self.host_id, "connect_timeout", self.connect_timeout_spin.value())

            # Handle nullable max_file_size_mb (0 = None)
            file_size_value = self.max_file_size_spin.value()
            save_file_host_setting(self.host_id, "max_file_size_mb", file_size_value if file_size_value > 0 else None)

            # Save timeout settings
            save_file_host_setting(self.host_id, "inactivity_timeout", self.inactivity_timeout_spin.value())

            # Handle nullable upload_timeout (0 = None)
            upload_timeout_value = self.upload_timeout_spin.value()
            save_file_host_setting(self.host_id, "upload_timeout", upload_timeout_value if upload_timeout_value > 0 else None)

            # Save BBCode format (empty string if not set)
            from src.core.file_host_config import get_file_host_setting
            old_bbcode_format = get_file_host_setting(self.host_id, "bbcode_format", "str") or ""
            bbcode_format_value = self.bbcode_format_edit.toPlainText().strip()
            save_file_host_setting(self.host_id, "bbcode_format", bbcode_format_value if bbcode_format_value else "")
            if bbcode_format_value != old_bbcode_format:
                from src.utils.forum_signals import emit_link_format_changed
                emit_link_format_changed()

        except IOError as e:
            errors.append(f"Host settings file I/O failed: {str(e)}")
        except Exception as e:
            errors.append(f"Host settings: {str(e)}")

        # Handle results
        if errors:
            # Partial or complete failure - keep dirty flag and re-enable Apply for retry
            self.apply_btn.setEnabled(True)
            error_details = "\n".join(f"• {err}" for err in errors)
            QMessageBox.critical(
                self,
                "Save Failed",
                f"Failed to save the following settings:\n\n{error_details}\n\n"
                f"Your changes have been only partially applied. Please try again or check logs for details.",
                QMessageBox.StandardButton.Ok
            )
            from src.utils.logger import log
            log(f"Failed to apply settings for {self.host_id}: {errors}", level="error", category="file_hosts")
        else:
            # Complete success - mark clean and leave button disabled
            self.has_unsaved_changes = False
            self.apply_btn.setEnabled(False)

            # UPDATE CACHED VALUES - Critical fix for stale cache bug!
            # Parent widget calls get_*() methods which return these cached values.
            # If we don't update them, parent will overwrite INI with stale data.
            # Update cached credentials from multi-field layout
            self.saved_credentials = self.get_credentials()

            selected = self.trigger_combo.currentData()
            self.saved_trigger = selected if selected else "disabled"

            # saved_enabled is updated by enable button click, not here
            # (enable button directly calls worker_manager.enable/disable_host)

            #QMessageBox.information(self, "Settings Applied", "Settings have been applied successfully.", QMessageBox.StandardButton.Ok)

    def _on_save_clicked(self):
        """Handle Save button click - apply changes and close"""
        self._on_apply_clicked()  # Apply changes first
        self.accept()  # Then close

    def accept(self):
        """Override accept to prevent double-saving (values already saved in _on_save_clicked)"""
        # Just close the dialog, values were already saved by _on_save_clicked
        super().accept()

    def closeEvent(self, event):
        """Clean up signal connections when dialog closes"""
        # Check for unsaved changes before closing
        if self.has_unsaved_changes:
            from PyQt6.QtWidgets import QMessageBox
            reply = QMessageBox.warning(
                self,
                "Unsaved Changes",
                "You have unsaved changes. Do you want to save them before closing?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save
            )

            if reply == QMessageBox.StandardButton.Save:
                self._on_apply_clicked()  # Save changes
                # Only close if save succeeded (no errors)
                if self.has_unsaved_changes:
                    event.ignore()  # Save failed, don't close
                    return
            elif reply == QMessageBox.StandardButton.Cancel:
                event.ignore()  # User canceled, don't close
                return
            # Discard falls through to close normally

        # Disconnect ALL worker signals to prevent multiple connections if dialog reopened
        if self.worker:
            try:
                self.worker.log_message[str, str].disconnect(self._add_log)
            except TypeError:
                pass  # Already disconnected or never connected

            try:
                self.worker.test_completed.disconnect(self._on_worker_test_completed)
            except TypeError:
                pass

            try:
                self.worker.storage_updated.disconnect(self._on_worker_storage_updated)
            except TypeError:
                pass

        # Disconnect manager signal
        if self.worker_manager:
            try:
                self.worker_manager.spinup_complete.disconnect(self._on_spinup_complete)
            except TypeError:
                pass  # Already disconnected or never connected

        # Save splitter state to preserve user's layout preference
        settings = QSettings("BBDropUploader", "BBDropGUI")
        settings.setValue(f"FileHostConfigDialog/{self.host_id}/splitter_state", self.content_splitter.saveState())

        super().closeEvent(event)
