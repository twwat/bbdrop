#!/usr/bin/env python3
"""
Log Viewer Dialog for bbdrop application
Provides log viewing, filtering, and configuration capabilities
"""

import os
from typing import Any, Dict

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGroupBox, QGridLayout, QCheckBox,
    QComboBox, QSpinBox, QLabel, QPushButton, QTabWidget, QWidget,
    QTableWidget, QTableWidgetItem, QLineEdit, QDialogButtonBox, QHeaderView, QAbstractItemView, QApplication
)
from PyQt6.QtCore import Qt, QSettings, QThread, pyqtSignal
from PyQt6.QtGui import QFont
from src.gui.widgets.custom_widgets import CopyableLogTableWidget
from src.utils.logger import log
from src.utils import log_entry


_ENTRY_ROLE = Qt.ItemDataRole.UserRole


class LogViewerDialog(QDialog):
    """Popout viewer for application logs."""

    _message_from_other_thread = pyqtSignal(str, str, str)

    def __init__(self, initial_text: str = "", parent=None):
        super().__init__(parent)
        self._message_from_other_thread.connect(
            self._append_message_now, Qt.ConnectionType.QueuedConnection)
        self.setWindowTitle("Log Viewer")
        self.setModal(False)
        self.resize(1000, 720)
        self._center_on_parent()

        self.follow_enabled = True

        layout = QVBoxLayout(self)

        # Prepare logger for reading logs
        try:
            from src.utils.logging import get_logger as _get_logger
            self._logger: Any = _get_logger()
        except Exception:
            self._logger = None

        # Build Logs UI
        logs_container = QWidget()
        logs_vbox = QVBoxLayout(logs_container)

        # Toolbar row
        toolbar = QHBoxLayout()
        self.cmb_file_select = QComboBox()
        self.cmb_tail = QComboBox()
        self.cmb_tail.addItems(["128 KB", "512 KB", "2 MB", "Full"])
        self.cmb_tail.setCurrentIndex(2)
        self.chk_follow = QCheckBox("Follow")
        self.chk_follow.setChecked(True)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_clear = QPushButton("Clear View")
        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Find...")
        toolbar.addWidget(QLabel("File:"))
        toolbar.addWidget(self.cmb_file_select, 2)
        toolbar.addWidget(QLabel("Tail:"))
        toolbar.addWidget(self.cmb_tail)
        toolbar.addStretch()
        toolbar.addWidget(self.chk_follow)
        toolbar.addWidget(self.btn_refresh)
        toolbar.addWidget(self.btn_clear)
        toolbar.addWidget(self.find_input, 1)
        logs_vbox.addLayout(toolbar)

        # Filters row
        self._filters_row: Dict[str, QCheckBox] = {}
        filters_bar = QHBoxLayout()
        filters_bar.addWidget(QLabel("Category:"))
        cats = [
            ("uploads", "Uploads"),
            ("auth", "Auth"),
            ("network", "Network"),
            ("ui", "UI"),
            ("queue", "Queue"),
            ("renaming", "Renaming"),
            ("hooks", "Hooks"),
            ("fileio", "FileIO"),
            ("db", "DB"),
            ("timing", "Timing"),
            ("general", "General"),
        ]
        for cat_key, cat_label in cats:
            cb = QCheckBox(cat_label)
            cb.setChecked(True)
            self._filters_row[cat_key] = cb
            filters_bar.addWidget(cb)

        # Add log level filter dropdown
        filters_bar.addWidget(QLabel("  Level:"))
        self.cmb_level_filter = QComboBox()
        self.cmb_level_filter.addItems(["All", "TRACE+", "DEBUG+", "INFO+", "WARNING+", "ERROR+"])
        self.cmb_level_filter.setToolTip("Filter by minimum log level")
        
        # Load saved level filter from QSettings
        settings = QSettings("bbdrop", "bbdrop")
        settings.beginGroup("log_viewer")
        saved_level = settings.value("level_filter", "INFO+")
        settings.endGroup()
        self.cmb_level_filter.setCurrentText(saved_level)
        
        filters_bar.addWidget(self.cmb_level_filter)

        filters_bar.addStretch()
        logs_vbox.addLayout(filters_bar)

        # Body: log view table with timestamp, level, category, message columns
        body_hbox = QHBoxLayout()
        self.log_view = CopyableLogTableWidget()
        self.log_view.setColumnCount(4)
        self.log_view.setHorizontalHeaderLabels(["Timestamp", "Level", "Category", "Message"])
        self.log_view.setAlternatingRowColors(True)
        self.log_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.log_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        # Keep vertical header visible but style it like regular cells
        vert_header = self.log_view.verticalHeader()
        if vert_header:
            vert_header.setVisible(True)
        # Enable grid with semi-transparent styling
        self.log_view.setShowGrid(True)
        # Set monospace font
        _log_font = QFont("Consolas", 9)
        _log_font.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(_log_font)
        # Column sizing
        header = self.log_view.horizontalHeader()
        if header:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)  # Timestamp
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)  # Level
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)  # Category
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)  # Message
        self.log_view.setProperty("class", "log-viewer")

        # Apply inline stylesheet for semi-transparent gridlines
        # Get theme mode from palette
        from PyQt6.QtWidgets import QApplication
        palette = QApplication.palette()
        theme_mode = 'dark' if palette.window().color().lightness() < 128 else 'light'
        gridline_color = "rgba(102, 102, 102, 0.2)" if theme_mode == 'dark' else "rgba(204, 204, 204, 0.2)"
        self.log_view.setStyleSheet(f"""
            QTableWidget {{
                gridline-color: {gridline_color};
            }}
        """)

        body_hbox.addWidget(self.log_view, 1)
        logs_vbox.addLayout(body_hbox)
        # Connect selection handler for auto-expand
        self.log_view.itemSelectionChanged.connect(self._on_selection_changed)
        # Message cells currently showing their details (items, not row
        # numbers: live rows are inserted at the top and shift every row)
        self._expanded_items: list = []


        # Just show the logs tab (no tabs needed)
        layout.addWidget(logs_container)

        # Populate initial log content via loader (with tail selection default)
        def _tail_bytes_from_choice(text: str) -> int | None:
            t = (text or "").lower()
            if "full" in t:
                return None
            if "128" in t:
                return 128 * 1024
            if "512" in t:
                return 512 * 1024
            return 2 * 1024 * 1024

        def _normalize_dates(block: str) -> str:
            if not block:
                return ""
            try:
                from datetime import datetime as _dt
                today = _dt.now().strftime("%Y-%m-%d ")
                lines = block.splitlines()
                out = []
                for line in lines:
                    if len(line) >= 8 and line[2:3] == ":" and line[5:6] == ":":
                        out.append(today + line)
                    else:
                        out.append(line)
                return "\n".join(out)
            except Exception:
                return block

        def _load_logs_list():
            self.cmb_file_select.clear()
            self.cmb_file_select.addItem("Current (bbdrop.log)", userData="__current__")
            try:
                if self._logger:
                    logs_dir = self._logger.get_logs_dir()
                    files = []
                    for name in os.listdir(logs_dir):
                        if name.startswith("bbdrop.log"):
                            files.append(name)
                    files.sort(reverse=True)
                    for name in files:
                        self.cmb_file_select.addItem(name, userData=os.path.join(logs_dir, name))
            except Exception:
                pass

        def _read_selected_file() -> str:
            # Read according to file selection and tail size
            tail = _tail_bytes_from_choice(self.cmb_tail.currentText())
            try:
                if self.cmb_file_select.currentData() == "__current__" and self._logger:
                    return self._logger.read_current_log(tail_bytes=tail) or ""
                # Else fallback to reading the selected path
                path = self.cmb_file_select.currentData()
                if not path:
                    return ""
                if str(path).endswith(".gz"):
                    import gzip
                    with gzip.open(path, "rb") as f:
                        data = f.read()
                    if tail:
                        data = data[-int(tail):]
                    return data.decode("utf-8", errors="replace")
                else:
                    if tail and os.path.exists(path):
                        size = os.path.getsize(path)
                        with open(path, "rb") as f:
                            if size > tail:
                                f.seek(-tail, os.SEEK_END)
                            data = f.read()
                        return data.decode("utf-8", errors="replace")
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        return f.read()
            except Exception:
                return ""

        def _decode_unicode(text: str) -> str:
            """Pass through — log messages are already proper Unicode."""
            return text

        def _parse_log_line(line: str) -> tuple:
            """Parse a log line into (timestamp, level, category, message)

            Used when reading log files from disk.
            """
            try:
                # Check for timestamp at start: YYYY-MM-DD HH:MM:SS
                if len(line) >= 19 and line[4] == '-' and line[7] == '-' and line[10] == ' ' and line[13] == ':' and line[16] == ':':
                    timestamp = line[:19]
                    rest = line[20:].lstrip()
                else:
                    timestamp = ""
                    rest = line

                # Extract level from prefix (TRACE:, DEBUG:, INFO:, WARNING:, ERROR:, CRITICAL:)
                level = "INFO"  # Default
                level_prefixes = ["TRACE:", "DEBUG:", "INFO:", "WARNING:", "ERROR:", "CRITICAL:"]
                for prefix in level_prefixes:
                    if rest.startswith(prefix):
                        level = prefix[:-1]  # Remove the colon
                        rest = rest[len(prefix):].lstrip()
                        break

                # Extract category from [category] or [category:subtype]
                category = "general"
                if rest.startswith("[") and "]" in rest:
                    close_idx = rest.find("]")
                    tag = rest[1:close_idx]
                    # Split on : to get category
                    category = tag.split(":")[0] if ":" in tag else tag
                    message = rest[close_idx + 1:].lstrip()
                else:
                    message = rest

                return timestamp, level, category, message
            except Exception:
                return "", "INFO", "general", line

        def _apply_initial_content():
            try:
                block = initial_text or _read_selected_file()
            except Exception:
                block = initial_text
            norm = _normalize_dates(block)
            # Add lines in reverse order (newest first)
            self.log_view.setRowCount(0)
            if norm:
                lines = norm.splitlines()
                row_num = 1
                for line in reversed(lines):
                    timestamp, level, category, message = _parse_log_line(line)

                    # Apply level filter (use default INFO+ for initial load)
                    if hasattr(self, 'cmb_level_filter') and not self._should_show_level(level):
                        continue

                    row = self.log_view.rowCount()
                    self.log_view.insertRow(row)
                    self.log_view.setVerticalHeaderItem(row, QTableWidgetItem(str(row_num)))
                    self.log_view.setItem(row, 0, QTableWidgetItem(timestamp))
                    self.log_view.setItem(row, 1, QTableWidgetItem(level))
                    self.log_view.setItem(row, 2, QTableWidgetItem(category))
                    self.log_view.setItem(row, 3, self._message_item(_decode_unicode(message)))
                    row_num += 1

        _load_logs_list()
        _apply_initial_content()

        # Register with logger to receive live log messages with metadata
        from src.utils.logger import register_log_viewer
        register_log_viewer(self)

        # Wire toolbar actions
        def _strip_datetime_prefix(s: str) -> str:
            try:
                t = s.lstrip()
                # YYYY-MM-DD HH:MM:SS
                if len(t) >= 19 and t[4] == '-' and t[7] == '-' and t[10] == ' ' and t[13] == ':' and t[16] == ':':
                    return t[19:].lstrip()
                # HH:MM:SS
                if len(t) >= 8 and t[2] == ':' and t[5] == ':':
                    return t[8:].lstrip()
                return s
            except Exception:
                return s

        def _filter_block_by_view_cats(block: str) -> str:
            if not block:
                return ""
            try:
                lines = block.splitlines()
                out = []
                for line in lines:
                    # Extract token after optional date/time prefix
                    head = _strip_datetime_prefix(line)
                    cat = "general"
                    if head.startswith("[") and "]" in head:
                        token = head[1:head.find("]")]
                        cat = token.split(":")[0] or "general"
                    if cat in self._filters_row and not self._filters_row[cat].isChecked():
                        continue
                    out.append(line)
                return "\n".join(out)
            except Exception:
                return block

        def on_refresh():
            text = _normalize_dates(_read_selected_file())
            text = _filter_block_by_view_cats(text)
            # Add lines in reverse order (newest first)
            self.log_view.setRowCount(0)
            if text:
                lines = text.splitlines()
                row_num = 1
                for line in reversed(lines):
                    timestamp, level, category, message = _parse_log_line(line)

                    # Apply level filter
                    if not self._should_show_level(level):
                        continue

                    row = self.log_view.rowCount()
                    self.log_view.insertRow(row)
                    self.log_view.setVerticalHeaderItem(row, QTableWidgetItem(str(row_num)))
                    self.log_view.setItem(row, 0, QTableWidgetItem(timestamp))
                    self.log_view.setItem(row, 1, QTableWidgetItem(level))
                    self.log_view.setItem(row, 2, QTableWidgetItem(category))
                    self.log_view.setItem(row, 3, self._message_item(_decode_unicode(message)))
                    row_num += 1
            
            # Apply find filter to maintain search during refresh
            self._apply_find_filter_to_all_rows()

        self.btn_refresh.clicked.connect(on_refresh)
        self.cmb_file_select.currentIndexChanged.connect(on_refresh)
        self.cmb_tail.currentIndexChanged.connect(on_refresh)

        # Changing view filters should refilter the current view
        def on_filter_changed(_=None):
            # Re-apply filtering to current content by simulating a refresh
            on_refresh()
        # Bind filters row checkboxes
        for _key, cb in self._filters_row.items():
            try:
                cb.toggled.connect(on_filter_changed)
            except Exception:
                pass
        # Bind level dropdown with QSettings save
        def on_level_filter_changed(_=None):
            # Save to QSettings with group structure
            settings = QSettings("bbdrop", "bbdrop")
            settings.beginGroup("log_viewer")
            settings.setValue("level_filter", self.cmb_level_filter.currentText())
            settings.endGroup()
            settings.sync()  # Ensure immediate write
            # Apply filter
            on_filter_changed()
        
        self.cmb_level_filter.currentTextChanged.connect(on_level_filter_changed)

        def on_clear():
            self.log_view.setRowCount(0)
        self.btn_clear.clicked.connect(on_clear)

        def on_follow_toggle(_=None):
            self.follow_enabled = self.chk_follow.isChecked()
        self.chk_follow.toggled.connect(on_follow_toggle)

        # Find functionality - live filtering as user types
        def on_find_text_changed():
            """Filter table rows based on search text"""
            self._apply_find_filter_to_all_rows()
        
        # Connect to textChanged for live filtering
        self.find_input.textChanged.connect(on_find_text_changed)

        # Bottom button row
        button_layout = QHBoxLayout()
        log_settings_btn = QPushButton("Log Settings")
        log_settings_btn.clicked.connect(self.open_log_settings)
        button_layout.addWidget(log_settings_btn)
        button_layout.addStretch()

        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        button_box.rejected.connect(self.reject)
        button_layout.addWidget(button_box)
        layout.addLayout(button_layout)

    def open_log_settings(self):
        """Open comprehensive settings to the Log tab"""
        try:
            # Get main window by traversing parent chain
            widget = self.parent()
            main_window = None
            while widget:
                if hasattr(widget, 'open_comprehensive_settings'):
                    main_window = widget
                    break
                widget = widget.parent() if hasattr(widget, 'parent') else None

            if main_window:
                # Open settings to Log tab - keep this dialog open
                from src.gui.settings import TabIndex
                main_window.open_comprehensive_settings(tab_index=TabIndex.LOGS)
        except Exception as e:
            log(f"Error opening log settings: {e}", level="error", category="ui")

    def append_message(self, message: str, level: str = "info", category: str = "general"):
        """
        Append live log message with metadata (from logger.py).

        Args:
            message: Formatted log message
            level: Log level (trace/debug/info/warning/error/critical)
            category: Log category (uploads/auth/network/etc.)

        Safe from any thread: log() calls it from worker threads, so those
        calls are queued to the dialog's own thread.
        """
        if QThread.currentThread() is not self.thread():
            self._message_from_other_thread.emit(message, level, category)
            return
        self._append_message_now(message, level, category)

    def _message_item(self, text: str) -> QTableWidgetItem:
        """A message cell: the entry's first line (▸ when it has details), full text kept."""
        item = QTableWidgetItem(log_entry.collapsed(text))
        item.setData(_ENTRY_ROLE, text)
        return item

    def _append_message_now(self, message: str, level: str = "info", category: str = "general"):
        try:
            # Extract timestamp from message
            timestamp = ""
            msg_text = message

            # Check for timestamp at start: HH:MM:SS or YYYY-MM-DD HH:MM:SS
            if len(message) >= 19 and message[4] == '-' and message[7] == '-':
                # Full timestamp: YYYY-MM-DD HH:MM:SS
                timestamp = message[:19]
                msg_text = message[20:].lstrip()
            elif len(message) >= 8 and message[2] == ':' and message[5] == ':':
                # Time only: HH:MM:SS - add today's date
                from datetime import datetime as _dt
                today = _dt.now().strftime("%Y-%m-%d")
                timestamp = f"{today} {message[:8]}"
                msg_text = message[9:].lstrip()

            # Strip level prefix and category tag from message for clean display
            level_prefixes = ["TRACE:", "DEBUG:", "INFO:", "WARNING:", "ERROR:", "CRITICAL:"]
            for prefix in level_prefixes:
                if msg_text.startswith(prefix):
                    msg_text = msg_text[len(prefix):].lstrip()
                    break

            # Strip [category] or [category:subtype] tag
            if msg_text.startswith("[") and "]" in msg_text:
                close_idx = msg_text.find("]")
                msg_text = msg_text[close_idx + 1:].lstrip()

            # Apply category filter
            if category in self._filters_row and not self._filters_row[category].isChecked():
                return

            # Apply level filter
            if not self._should_show_level(level):
                return

            # Prepend to table (newest first)
            self.log_view.insertRow(0)

            # Update row numbers for all rows
            for row in range(self.log_view.rowCount()):
                self.log_view.setVerticalHeaderItem(row, QTableWidgetItem(str(row + 1)))

            # Set data for new row (4 columns)
            self.log_view.setItem(0, 0, QTableWidgetItem(timestamp))
            self.log_view.setItem(0, 1, QTableWidgetItem(level.upper()))
            self.log_view.setItem(0, 2, QTableWidgetItem(category))
            self.log_view.setItem(0, 3, self._message_item(msg_text))

            # Scroll to top if follow enabled
            if self.follow_enabled:
                self.log_view.scrollToTop()
            
            # Apply find filter to newly inserted row (critical for live filtering)
            pattern = (self.find_input.text() or "").strip().lower()
            self._apply_find_filter_to_row(0, pattern)
        except Exception:
            pass

    def _should_show_level(self, level: str) -> bool:
        """Check if a log level should be shown based on the level filter dropdown.

        Args:
            level: Log level string (trace/debug/info/warning/error/critical)

        Returns:
            True if the level should be shown, False otherwise
        """
        try:
            filter_text = self.cmb_level_filter.currentText()
            if filter_text == "All":
                return True

            # Map level strings to numeric values
            level_values = {
                "trace": 5,
                "debug": 10,
                "info": 20,
                "warning": 30,
                "error": 40,
                "critical": 50
            }

            # Map filter choices to minimum level
            filter_minimums = {
                "TRACE+": 5,
                "DEBUG+": 10,
                "INFO+": 20,
                "WARNING+": 30,
                "ERROR+": 40
            }

            level_num = level_values.get(level.lower(), 20)  # Default to INFO
            min_level = filter_minimums.get(filter_text, 20)  # Default to INFO+

            return level_num >= min_level
        except Exception:
            return True  # Show by default if error

    def _apply_find_filter_to_row(self, row: int, pattern: str) -> None:
        """Apply search filter to a single row.
        
        Args:
            row: Row index to filter
            pattern: Lowercase search pattern (already stripped)
        """
        if not pattern:
            self.log_view.setRowHidden(row, False)
            return
        
        match_found = False
        for col in range(4):  # 4 columns: timestamp, level, category, message
            item = self.log_view.item(row, col)
            if not item:
                continue
            full = item.data(_ENTRY_ROLE)
            text = log_entry.as_text(full) if isinstance(full, str) else item.text()
            if pattern in text.lower():
                match_found = True
                break
        self.log_view.setRowHidden(row, not match_found)

    def _apply_find_filter_to_all_rows(self) -> None:
        """Apply current search filter to all rows."""
        pattern = (self.find_input.text() or "").strip().lower()
        for row in range(self.log_view.rowCount()):
            self._apply_find_filter_to_row(row, pattern)
    def _on_selection_changed(self):
        """Selected entries show their details; deselected ones close again."""
        try:
            selected = [i for i in self.log_view.selectedItems() if i.column() == 3]
            still_open = []
            for item in self._expanded_items:
                try:
                    if any(item is s for s in selected):
                        still_open.append(item)
                        continue
                    full = item.data(_ENTRY_ROLE)
                    if isinstance(full, str):
                        item.setText(log_entry.collapsed(full))
                    self.log_view.setRowHeight(item.row(), self.log_view.verticalHeader().defaultSectionSize())
                except RuntimeError:
                    pass  # the row was cleared
            for item in selected:
                if any(item is o for o in still_open):
                    continue
                # Every selected row grows to show its full text (a long line
                # wraps, as before); only rows with details change their text
                full = item.data(_ENTRY_ROLE)
                if isinstance(full, str) and log_entry.has_details(full):
                    item.setText(log_entry.expanded(full))
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                self.log_view.resizeRowToContents(item.row())
                still_open.append(item)
            self._expanded_items = still_open
        except Exception:
            # Silently handle any errors in selection handling
            pass
    
    def closeEvent(self, event):
        """Unregister from logger when dialog closes"""
        from src.utils.logger import unregister_log_viewer
        unregister_log_viewer(self)
        super().closeEvent(event)
    def _center_on_parent(self):
        """Center dialog on parent window or screen"""
        if self.parent():
            # Center on parent window
            parent_geo = self.parent().geometry()
            dialog_geo = self.frameGeometry()
            x = parent_geo.x() + (parent_geo.width() - dialog_geo.width()) // 2
            y = parent_geo.y() + (parent_geo.height() - dialog_geo.height()) // 2
            self.move(x, y)
        else:
            # Center on screen if no parent
            screen = QApplication.primaryScreen()
            if screen:
                screen_geo = screen.geometry()
                dialog_geo = self.frameGeometry()
                x = (screen_geo.width() - dialog_geo.width()) // 2
                y = (screen_geo.height() - dialog_geo.height()) // 2
                self.move(x, y)
