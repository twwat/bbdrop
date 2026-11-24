#!/usr/bin/env python3
"""
Gallery Table Widget
Displays gallery queue with sortable columns, progress tracking, and interactive controls
"""

import os
import json
from datetime import datetime
from pathlib import Path
from typing import List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from src.storage.queue_manager import QueueManager
    from src.gui.tab_manager import TabManager
    from src.gui.icon_manager import IconManager

from PyQt6.QtWidgets import (
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QStyledItemDelegate, QStyleOptionViewItem, QMessageBox, QFileDialog,
    QDialog, QApplication, QInputDialog, QVBoxLayout, QDialogButtonBox
)
from PyQt6.QtCore import Qt, pyqtSignal, QSize, QUrl, QMimeData, QTimer, QModelIndex
from PyQt6.QtGui import (
    QDragEnterEvent, QDropEvent, QIcon, QFont, QColor, QBrush,
    QPainter, QDrag, QPen, QPixmap, QFontMetrics, QDesktopServices, QPalette
)

# Import existing utilities
from src.core.constants import IMAGE_EXTENSIONS
from src.utils.logger import log
from src.gui.widgets.custom_widgets import TableProgressWidget, ActionButtonWidget
from src.gui.icon_manager import get_icon_manager

from src.gui.widgets.gallery_files_panel import GalleryFilesPanel
from src.storage.gallery_management import copy_files_into_gallery

# Import dialogs
from src.gui.dialogs.message_factory import show_warning


class NumericColumnDelegate(QStyledItemDelegate):
    """Delegate for numeric/timestamp columns with smaller font (0.95em) and right alignment"""

    def paint(self, painter, option, index):
        # Create a copy of the option and scale font to 0.95 of current size
        new_option = QStyleOptionViewItem(option)
        font = new_option.font
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() * 0.95)
        elif font.pixelSize() > 0:
            font.setPixelSize(int(font.pixelSize() * 0.95))
        new_option.font = font

        # Right-align text
        new_option.displayAlignment = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

        # Paint with modified options
        super().paint(painter, new_option, index)


class OnlineStatusSortItem(QTableWidgetItem):
    """Custom QTableWidgetItem for Online (IMX) column with special sorting.

    Sorts by:
    1. Offline count DESCENDING (most offline files first) - always
    2. Date ASCENDING/DESCENDING (toggles with sort direction)

    This ensures galleries with the most offline files appear at the top
    regardless of whether ascending or descending sort is selected.
    """

    def __lt__(self, other: QTableWidgetItem) -> bool:
        """Compare for sorting: offline count DESC, then date by sort direction."""
        # Get sort data: (offline_count, timestamp, date_sort_direction_multiplier)
        self_data = self.data(Qt.ItemDataRole.UserRole)
        other_data = other.data(Qt.ItemDataRole.UserRole)

        # Handle missing data
        if self_data is None or not isinstance(self_data, tuple):
            return True  # Items without data sort first
        if other_data is None or not isinstance(other_data, tuple):
            return False

        self_offline, self_ts = self_data[0], self_data[1]
        other_offline, other_ts = other_data[0], other_data[1]

        # Primary sort: offline count DESCENDING (more offline = "less than" for sorting first)
        if self_offline != other_offline:
            return self_offline > other_offline  # Reversed for descending

        # Secondary sort: timestamp (normal comparison, direction handled by Qt)
        return self_ts < other_ts


class StatusColorDelegate(NumericColumnDelegate):
    """Delegate that preserves status-specific colors even when row is selected.

    Inherits font scaling from NumericColumnDelegate and modifies the palette
    to preserve foreground color set via setForeground() for status display.
    Used for the Online (IMX) column to maintain green/amber/red status colors.
    """

    def initStyleOption(self, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """Initialize style option with item's foreground color preserved."""
        super().initStyleOption(option, index)

        # Get the item's foreground color (set via setForeground())
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if foreground and isinstance(foreground, QBrush):
            # Override the palette text color with the item's foreground
            # This ensures the color survives QSS :selected styling
            option.palette.setColor(QPalette.ColorRole.Text, foreground.color())
            option.palette.setColor(QPalette.ColorRole.HighlightedText, foreground.color())


class GalleryTableWidget(QTableWidget):
    """Table widget for gallery queue with resizable columns, sorting, and action buttons
    """

    # Type hints for attributes set externally by parent (BBDropGUI)
    queue_manager: 'QueueManager'  # Set by parent after instantiation
    tab_manager: Optional['TabManager']  # Set by parent after instantiation
    icon_manager: Optional['IconManager']  # Set by parent after instantiation

    # Column index type hints for mypy (values set dynamically below)
    COL_ORDER: int
    COL_NAME: int
    COL_UPLOADED: int
    COL_PROGRESS: int
    COL_STATUS: int
    COL_COVER: int
    COL_STATUS_TEXT: int
    COL_ADDED: int
    COL_FINISHED: int
    COL_ACTION: int
    COL_SIZE: int
    COL_TRANSFER: int
    COL_RENAMED: int
    COL_TEMPLATE: int
    COL_IMAGE_HOST: int
    COL_GALLERY_ID: int
    COL_CUSTOM1: int
    COL_CUSTOM2: int
    COL_CUSTOM3: int
    COL_CUSTOM4: int
    COL_EXT1: int
    COL_EXT2: int
    COL_EXT3: int
    COL_EXT4: int
    COL_HOSTS_STATUS: int
    COL_HOSTS_ACTION: int
    COL_ONLINE_IMX: int
    COL_MEDIA_TYPE: int
    COL_FORUM_POST: int

    # Column definitions - single source of truth for all column metadata
    COLUMNS = [
        # (index, name, header_label, default_width, resize_mode, hidden_by_default, header_align_left)
        (0,  'ORDER',       '#',            40,  'Fixed',       False, False),
        (1,  'NAME',        'gallery name', 300, 'Interactive', False, True),
        (2,  'UPLOADED',    'uploaded',     100, 'Interactive', False, False),
        (3,  'PROGRESS',    'progress',     200, 'Interactive', False, False),
        (4,  'STATUS',      'status',       40,  'Interactive', False, False),
        (5,  'COVER',       'cover',        28,  'Fixed',       False, False),
        (6,  'STATUS_TEXT', 'status text',  100, 'Interactive', True,  False),
        (7,  'ADDED',       'added',        120, 'Interactive', False, False),
        (8,  'FINISHED',    'finished',     120, 'Interactive', False, False),
        (9,  'ACTION',      'action',       50,  'Interactive', False, True),
        (10, 'SIZE',        'size',         110, 'Interactive', False, False),
        (11, 'TRANSFER',    'transfer',     120, 'Interactive', True,  False),
        (12, 'RENAMED',     'renamed',      40,  'Interactive', False, True),
        (13, 'TEMPLATE',    'template',     140, 'Interactive', False, True),
        (14, 'IMAGE_HOST',  'image host',   110, 'Interactive', False, True),
        (15, 'GALLERY_ID',  'gallery_id',   90,  'Interactive', True,  True),
        (16, 'CUSTOM1',     'Custom1',      100, 'Interactive', True,  True),
        (17, 'CUSTOM2',     'Custom2',      100, 'Interactive', True,  True),
        (18, 'CUSTOM3',     'Custom3',      100, 'Interactive', True,  True),
        (19, 'CUSTOM4',     'Custom4',      100, 'Interactive', True,  True),
        (20, 'EXT1',          'ext1',         100, 'Interactive', True,  True),
        (21, 'EXT2',          'ext2',         100, 'Interactive', True,  True),
        (22, 'EXT3',          'ext3',         100, 'Interactive', True,  True),
        (23, 'EXT4',          'ext4',         100, 'Interactive', True,  True),
        (24, 'HOSTS_STATUS',  'file hosts',   150, 'Interactive', False, True),
        (25, 'HOSTS_ACTION',  'hosts action', 80,  'Interactive', False, True),
        (26, 'ONLINE_IMX',    'online (imx)', 130, 'Interactive', True,  False),
        (27, 'MEDIA_TYPE',    'type',         40,  'Fixed',       False, False),
        (28, 'FORUM_POST',    'forum post',   140, 'Interactive', True,  True),
    ]

    # Create class attributes dynamically from COLUMNS definition
    for idx, name, *_ in COLUMNS:
        locals()[f'COL_{name}'] = idx

    def __init__(self, parent=None):
        super().__init__(parent)

        # Drag and drop state
        self._drag_start_position = None
        self._is_dragging = False

        # Enable drag and drop for internal gallery moves and file drops
        self.setDragEnabled(True)
        self.setAcceptDrops(True)  # Accept drops for adding files to galleries
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)

        # Setup table from COLUMNS definition
        self.setColumnCount(len(self.COLUMNS))
        self.setHorizontalHeaderLabels([col[2] for col in self.COLUMNS])

        # Set icon size for Status column icons
        self.setIconSize(QSize(20, 20))
        try:
            # Left-align the 'gallery name' header specifically
            hn = self.horizontalHeaderItem(1)
            if hn:
                hn.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                # Gallery name column gets slightly larger font
                hn.setFont(QFont(hn.font().family(), 9))

            # Left-align headers as specified in COLUMNS definition
            for idx, name, label, width, resize_mode, hidden, align_left in self.COLUMNS:
                if align_left:
                    header_item = self.horizontalHeaderItem(idx)
                    if header_item:
                        header_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

            # Configure columns from COLUMNS definition
            header = self.horizontalHeader()
            header.setStretchLastSection(False)
            # Disable cascading resizes for Excel-like behavior (independent column resizing)
            header.setCascadingSectionResizes(False)

            # Set resize modes from COLUMNS definition
            for idx, _, _, _, resize_mode, _, _ in self.COLUMNS:
                mode = getattr(QHeaderView.ResizeMode, resize_mode)
                header.setSectionResizeMode(idx, mode)

            # Allow headers to shrink more
            header.setMinimumSectionSize(24)

            # Keep widths fixed unless user drags; prevent automatic shuffling
            header.setSectionsClickable(True)
            header.setHighlightSections(False)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        except Exception as e:
            log(f"Exception in gallery_table init (header setup): {e}", level="error", category="ui")
            raise

        # Set column widths and visibility from COLUMNS definition
        for idx, _, _, width, _, hidden, _ in self.COLUMNS:
            self.setColumnWidth(idx, width)
            if hidden:
                self.setColumnHidden(idx, True)

        # Apply numeric column delegate for smaller font and right alignment
        numeric_delegate = NumericColumnDelegate(self)
        numeric_cols = [
            self.COL_UPLOADED, self.COL_ADDED, self.COL_FINISHED,
            self.COL_SIZE, self.COL_TRANSFER, self.COL_STATUS_TEXT,
            self.COL_GALLERY_ID, self.COL_CUSTOM1, self.COL_CUSTOM2,
            self.COL_CUSTOM3, self.COL_CUSTOM4, self.COL_EXT1,
            self.COL_EXT2, self.COL_EXT3, self.COL_EXT4,
        ]
        for col in numeric_cols:
            self.setItemDelegateForColumn(col, numeric_delegate)

        # Apply StatusColorDelegate to Online IMX column to preserve status colors when selected
        status_delegate = StatusColorDelegate(self)
        self.setItemDelegateForColumn(self.COL_ONLINE_IMX, status_delegate)

        # Pill-based status delegate for the Forum Post column.
        from src.gui.delegates.forum_posts_status_delegate import ForumPostsStatusDelegate
        self._forum_post_delegate = ForumPostsStatusDelegate(self)
        self.setItemDelegateForColumn(
            self.COL_FORUM_POST, self._forum_post_delegate,
        )

        # Enable sorting but start with no sorting (insertion order)
        self.setSortingEnabled(True)
        self.horizontalHeader().setSortIndicatorShown(False)  # No initial sort indicator

        # Let styles.qss handle the styling for proper theme support
        self.setShowGrid(True)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(24)  # Slightly shorter rows

        # Column visibility is managed by window settings; defaults applied in restore_table_settings

        # Disable auto-expansion behavior; make columns behave like Excel (no auto-resize of others)
        try:
            header.setSectionsMovable(True)
            header.setStretchLastSection(False)
            self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        except Exception as e:
            log(f"Exception in gallery_table init (scroll setup): {e}", level="error", category="ui")
            raise

        # Connect vertical scrollbar to refresh icons when scrolling
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

        # Track if we need full icon refresh (after theme change)
        self._needs_full_icon_refresh = False

    def _on_scroll(self):
        """Refresh icons for newly visible rows when scrolling (only if needed after theme change)"""
        if self._needs_full_icon_refresh:
            # Find parent BBDropGUI to call refresh
            from PyQt6.QtWidgets import QWidget, QMainWindow
            parent = self.parent()
            while parent and not isinstance(parent, QMainWindow):
                parent = parent.parent()
            if parent:
                # Refresh both status icons and renamed icons for newly visible rows
                if hasattr(parent, 'refresh_all_status_icons'):
                    parent.refresh_all_status_icons()
                if hasattr(parent, '_refresh_button_icons'):
                    parent._refresh_button_icons()
                # Note: flag stays True so scrolling continues to refresh new rows
                # It will be cleared when all rows are eventually visible or manually cleared

    def _edit_next_cell(self, row, column):
        """Helper to start editing a specific cell (used after Enter key)"""
        item = self.item(row, column)
        if item:
            self.setCurrentItem(item)
            self.editItem(item)

    def keyPressEvent(self, event):
        """Handle key press events with per-tab isolation"""
        # HOME/END KEYS: Only affect VISIBLE rows in the current tab
        if event.key() == Qt.Key.Key_Home:
            # Find first visible row
            for row in range(self.rowCount()):
                if not self.isRowHidden(row):
                    self.selectRow(row)
                    self.setCurrentCell(row, self.currentColumn())
                    return
        elif event.key() == Qt.Key.Key_End:
            # Find last visible row
            for row in range(self.rowCount() - 1, -1, -1):
                if not self.isRowHidden(row):
                    self.selectRow(row)
                    self.setCurrentCell(row, self.currentColumn())
                    return
        elif event.key() == Qt.Key.Key_Delete:
            # Find the main GUI window by walking up the parent chain
            widget = self
            while widget:
                if hasattr(widget, 'delete_selected_items'):
                    widget.delete_selected_items()
                    return
                widget = widget.parent()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Check if we're editing a custom or ext column
            current_index = self.currentIndex()
            if current_index.isValid():
                column = current_index.column()
                row = current_index.row()

                # Handle Enter key for editable columns (custom1-4, ext1-4, forum post)
                if (GalleryTableWidget.COL_CUSTOM1 <= column <= GalleryTableWidget.COL_CUSTOM4) or \
                   (GalleryTableWidget.COL_EXT1 <= column <= GalleryTableWidget.COL_EXT4) or \
                   column == GalleryTableWidget.COL_FORUM_POST:
                    # Let Qt's default behavior commit the data FIRST (closes editor if open)
                    super().keyPressEvent(event)

                    # Find the next VISIBLE row (skip hidden rows when table is filtered)
                    next_row = row + 1
                    while next_row < self.rowCount() and self.isRowHidden(next_row):
                        next_row += 1

                    # If we found a visible row, edit it
                    if next_row < self.rowCount():
                        # Verify the next row has a valid item at this column
                        next_item = self.item(next_row, column)
                        if next_item is not None:
                            QTimer.singleShot(0, lambda r=next_row, c=column: self._edit_next_cell(r, c))
                    # If no next visible row or no valid item, we're done (already called super, so it's saved)

                    return  # Event handled

            # For other columns, use default Enter behavior (commented out above)
            # self.handle_enter_or_double_click()
        elif event.modifiers() == Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_C:
            # Handle Ctrl+C for copying BBCode
            self.handle_copy_bbcode()
            return  # Don't call super() to prevent default table copy behavior

        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        """Handle double-click events"""
        if event.button() == Qt.MouseButton.LeftButton:
            self.handle_enter_or_double_click()
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):
        """Keep focus behavior on left-click; do not interfere with context menu events"""
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            # Store position for potential drag start
            self._drag_start_position = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """Handle mouse move events for drag and drop"""
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            super().mouseMoveEvent(event)
            return

        if self._drag_start_position is None:
            super().mouseMoveEvent(event)
            return

        # Check if we've moved far enough to start a drag
        if ((event.position().toPoint() - self._drag_start_position).manhattanLength() <
            QApplication.startDragDistance()):
            super().mouseMoveEvent(event)
            return

        # Start drag if we have selected items
        selected_items = self.selectedItems()
        if selected_items:
            self._start_gallery_drag()

        super().mouseMoveEvent(event)

    def _start_gallery_drag(self):
        """Start a drag operation with selected galleries"""
        # Get selected gallery paths
        selected_rows = sorted({item.row() for item in self.selectedItems()})
        gallery_paths = []
        gallery_names = []

        for row in selected_rows:
            name_item = self.item(row, GalleryTableWidget.COL_NAME)
            if name_item:
                path = name_item.data(Qt.ItemDataRole.UserRole)
                if path:
                    gallery_paths.append(path)
                    gallery_names.append(name_item.text())

        if not gallery_paths:
            return

        # Create mime data for internal gallery transfer
        mime_data = QMimeData()
        mime_data.setData("application/x-bbdrop-galleries",
                         "\n".join(gallery_paths).encode('utf-8'))

        # Add text representation for debugging
        if len(gallery_names) == 1:
            mime_data.setText(f"Gallery: {gallery_names[0]}")
        else:
            mime_data.setText(f"{len(gallery_names)} galleries")

        # Create drag object
        drag = QDrag(self)
        drag.setMimeData(mime_data)

        # Set up drag pixmap (visual feedback)
        pixmap = self._create_drag_pixmap(gallery_names)
        drag.setPixmap(pixmap)
        from PyQt6.QtCore import QPoint
        drag.setHotSpot(QPoint(pixmap.width() // 2, 10))

        # Execute drag
        self._is_dragging = True
        drop_action = drag.exec(Qt.DropAction.MoveAction)
        self._is_dragging = False

    def _create_drag_pixmap(self, gallery_names):
        """Create a pixmap for drag visual feedback"""
        # Create font for text measurement
        font = QFont()
        metrics = QFontMetrics(font)

        if len(gallery_names) == 1:
            text = gallery_names[0][:30]  # Truncate long names
            if len(gallery_names[0]) > 30:
                text += "..."
        else:
            text = f"{len(gallery_names)} galleries"

        text_width = metrics.horizontalAdvance(text)
        text_height = metrics.height()

        # Create pixmap with padding
        pixmap_width = text_width + 20
        pixmap_height = text_height + 10
        pixmap = QPixmap(pixmap_width, pixmap_height)
        pixmap.fill(QColor(100, 150, 200, 180))  # Semi-transparent blue

        # Draw text
        painter = QPainter(pixmap)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(10, text_height + 2, text)
        painter.end()

        return pixmap

    def resizeEvent(self, event):
        """Excel-like behavior - columns don't auto-resize on window resize.
        User manually resizes columns, horizontal scrollbar appears if needed."""
        super().resizeEvent(event)
        # Removed auto-resize logic to maintain Excel-like independent column behavior
        # Columns now stay at their user-defined widths regardless of window size

    def handle_enter_or_double_click(self):
        """Handle Enter key or double-click for viewing items (BBCode for completed, file manager for others)"""
        current_row = self.currentRow()
        if current_row >= 0:
            name_item = self.item(current_row, GalleryTableWidget.COL_NAME)
            if name_item:
                path = name_item.data(Qt.ItemDataRole.UserRole)
                if path:
                    # Find the main GUI window and use the smart view handler
                    widget = self
                    while widget:
                        if hasattr(widget, 'handle_view_button'):
                            widget.handle_view_button(path)
                            return
                        widget = widget.parent()

    def handle_copy_bbcode(self):
        """Handle Ctrl+C for copying BBCode for all selected completed items"""
        # Collect selected completed item paths
        selected_rows = sorted({it.row() for it in self.selectedItems()})
        paths = []
        for row in selected_rows:
            name_item = self.item(row, GalleryTableWidget.COL_NAME)
            if name_item:
                path = name_item.data(Qt.ItemDataRole.UserRole)
                if path:
                    paths.append(path)
        if not paths:
            return
        # Filter for completed items only (like context menu does)
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()
        completed_paths = []
        if widget and hasattr(widget, 'queue_manager'):
            for path in paths:
                item = widget.queue_manager.get_item(path)
                if item and item.status == "completed":
                    completed_paths.append(path)
        # Delegate to the multi-copy helper to aggregate
        self.copy_bbcode_via_menu_multi(completed_paths)

    def show_context_menu(self, position):
        """Show context menu for table items"""
        # Position is already in viewport coordinates
        viewport_pos = position
        global_pos = self.viewport().mapToGlobal(position)

        # Select row under cursor if not already selected using model index for reliability
        index = self.indexAt(viewport_pos)
        if index.isValid():
            row = index.row()
            if row != self.currentRow():
                self.clearSelection()
                self.selectRow(row)

        # Build selected rows robustly via selection model (target column 1)
        selected_paths = []
        sel_model = self.selectionModel()
        if sel_model is not None:
            for idx in sel_model.selectedRows(1):
                row = idx.row()
                # Skip hidden rows - they're filtered out by tab but still in selection model
                if self.isRowHidden(row):
                    continue
                name_item = self.item(row, GalleryTableWidget.COL_NAME)
                if name_item:
                    path = name_item.data(Qt.ItemDataRole.UserRole)
                    if path:
                        selected_paths.append(path)

        # Use context menu helper to create the menu
        if hasattr(self, 'context_menu_helper'):
            # Find the main window reference
            from PyQt6.QtWidgets import QMainWindow
            widget = self
            while widget and not hasattr(widget, 'queue_manager'):
                widget = widget.parent()

            if widget:
                self.context_menu_helper.main_window = widget
                menu = self.context_menu_helper.create_context_menu(position, selected_paths)

                # Only show menu if there are actions
                if menu.actions():
                    menu.exec(global_pos)

    def _move_selected_to_tab(self, gallery_paths, target_tab):
        """Move selected galleries to the specified tab"""
        if not gallery_paths or not target_tab:
            return

        # Find the tabbed gallery widget to access tab manager
        tabbed_widget = self
        while tabbed_widget and not hasattr(tabbed_widget, 'tab_manager'):
            tabbed_widget = tabbed_widget.parent()

        if tabbed_widget and hasattr(tabbed_widget, 'tab_manager') and tabbed_widget.tab_manager:
            try:
                moved_count = tabbed_widget.tab_manager.move_galleries_to_tab(gallery_paths, target_tab)

                # Update queue manager's in-memory items to match database
                # Find the widget with queue_manager
                queue_widget = tabbed_widget
                while queue_widget and not hasattr(queue_widget, 'queue_manager'):
                    queue_widget = queue_widget.parent()

                if moved_count > 0 and queue_widget and hasattr(queue_widget, 'queue_manager') and tabbed_widget.tab_manager:
                    # Get the tab_id for the target tab
                    tab_info = tabbed_widget.tab_manager.get_tab_by_name(target_tab)
                    tab_id = tab_info.id if tab_info else 1

                    for path in gallery_paths:
                        item = queue_widget.queue_manager.get_item(path)
                        if item:
                            item.tab_name = target_tab
                            item.tab_id = tab_id

                # Invalidate caches and refresh display
                if moved_count > 0:
                    tabbed_widget.tab_manager.invalidate_tab_cache()
                    tabbed_widget.refresh_filter()

                    # Update tab tooltips to reflect new counts
                    if hasattr(tabbed_widget, '_update_tab_tooltips'):
                        tabbed_widget._update_tab_tooltips()
                    log(f"Moved {moved_count} galler{'y' if moved_count == 1 else 'ies'} to '{target_tab}' tab", level="debug", category="ui")

            except Exception as e:
                log(f"Error moving galleries to tab '{target_tab}': {e}", level="error", category="ui")


    def manage_gallery_files(self, path: str):
        """Open a gallery's files in a dialog (interim host of the Files panel until the
        Properties window takes it over)."""
        # Find the parent BBDropGUI window
        from PyQt6.QtWidgets import QMainWindow
        parent_window = self
        while parent_window and not isinstance(parent_window, QMainWindow):
            parent_window = parent_window.parent()

        if parent_window:
            dialog, panel = self._build_files_dialog(path, parent_window)
            try:
                dialog.exec()
            finally:
                panel.shutdown()
                dialog.deleteLater()

    def _build_files_dialog(self, path: str, parent_window):
        """A plain dialog hosting GalleryFilesPanel, wired as the Properties window wires it.

        Close leaves pending changes unapplied (the panel's discard).
        """
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Manage Files - {os.path.basename(path)}")
        dialog.resize(800, 600)
        layout = QVBoxLayout(dialog)

        panel = GalleryFilesPanel(path, parent_window.queue_manager, dialog)
        layout.addWidget(panel)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Close
        )
        apply_btn = buttons.button(QDialogButtonBox.StandardButton.Apply)
        apply_btn.setEnabled(False)
        apply_btn.clicked.connect(panel.apply_changes)
        panel.pending_changed.connect(apply_btn.setEnabled)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        helper = getattr(parent_window, 'context_menu_helper', None)
        if helper is not None:
            panel.cover_requested.connect(lambda file_path: helper.apply_cover(path, file_path))
            panel.preview_sheet_requested.connect(
                lambda: helper._delegate_to_main_window('preview_screenshot_sheet', path))
        if hasattr(parent_window, 'refresh_filter'):
            panel.changes_applied.connect(parent_window.refresh_filter)

        item = parent_window.queue_manager.get_item(path)
        if item is not None:
            panel.set_image_links(list(getattr(item, 'uploaded_images_data', None) or []))
        panel.load()
        return dialog, panel

    def rename_gallery(self, path: str):
        """Handle gallery rename from context menu"""
        # Find the parent BBDropGUI window
        from PyQt6.QtWidgets import QMainWindow
        parent_window = self
        while parent_window and not isinstance(parent_window, QMainWindow):
            parent_window = parent_window.parent()

        if not parent_window:
            return

        item = parent_window.queue_manager.get_item(path)
        if not item:
            return

        current_name = item.name or os.path.basename(path)

        # Create a properly sized input dialog
        dialog = QInputDialog(parent_window)
        dialog.setWindowTitle("Rename Gallery")
        dialog.setLabelText("New gallery name:")
        dialog.setTextValue(current_name)

        # Make dialog wide enough to show the full gallery name
        # Calculate width based on text length, with reasonable min/max bounds
        text_width = len(current_name) * 8  # Approximate character width
        dialog_width = max(400, min(800, text_width + 100))  # Min 400px, max 800px
        dialog.resize(dialog_width, dialog.sizeHint().height())

        ok = dialog.exec()
        new_name = dialog.textValue()

        if ok and new_name and new_name.strip() != current_name:
            new_name = new_name.strip()
            # Update in queue manager
            if parent_window.queue_manager.update_gallery_name(path, new_name):
                # Update table display for this specific item
                if hasattr(parent_window, '_update_specific_gallery_display'):
                    parent_window._update_specific_gallery_display(path)
                # Log the change
                log(f"Renamed gallery to: {new_name}", level="debug")

                # Auto-regenerate BBCode (setting checked inside function)
                try:
                    parent_window.regenerate_bbcode_for_gallery(path)
                    # Only log if regeneration actually happened (could check if enabled first)
                    from src.utils.paths import load_user_defaults
                    defaults = load_user_defaults()
                    if defaults.get('auto_regenerate_bbcode', True):
                        log(f"BBCode regenerated for renamed gallery: {new_name}", level="debug")
                except Exception as e:
                    log(f"Error auto-regenerating BBCode for renamed gallery {path}: {e}", level="error")

    def preview_screenshot_sheet(self, path: str):
        """Show screenshot sheet preview dialog for a video item."""
        from PyQt6.QtWidgets import QMainWindow
        from src.gui.dialogs.screenshot_sheet_preview import ScreenshotSheetPreviewDialog
        from src.core.constants import VIDEO_EXTENSIONS

        # Walk parent chain to find queue_manager
        widget = self
        while widget and not isinstance(widget, QMainWindow):
            widget = widget.parent()
        if not widget or not hasattr(widget, 'queue_manager'):
            return

        item = widget.queue_manager.get_item(path)
        if not item or getattr(item, 'media_type', '') != 'video':
            return

        # For single files, use the path directly; for folders, find the video
        video_path = item.path
        if os.path.isdir(video_path):
            for f in os.listdir(video_path):
                if f.lower().endswith(VIDEO_EXTENSIONS):
                    video_path = os.path.join(video_path, f)
                    break

        from src.gui.widgets.video_sheet_utils import resolve_sheet_path
        sheet_path = resolve_sheet_path(item)
        dialog = ScreenshotSheetPreviewDialog(video_path, item.name, sheet_path=sheet_path, parent=self)
        dialog.exec()

    def dragEnterEvent(self, event):
        """Handle drag enter events"""
        # Check if we're dragging files
        if event.mimeData().hasUrls():
            # Check if any URLs are image files
            has_images = False
            for url in event.mimeData().urls():
                path = url.toLocalFile()
                if os.path.isfile(path) and path.lower().endswith(IMAGE_EXTENSIONS):
                    has_images = True
                    break

            if has_images:
                event.acceptProposedAction()
                return

        # Otherwise, use default handling for gallery moves
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        """Handle drag move events"""
        if event.mimeData().hasUrls():
            # Highlight the row under cursor
            pos = event.position().toPoint()
            index = self.indexAt(pos)
            if index.isValid():
                event.acceptProposedAction()
            else:
                event.ignore()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        """Handle drop events - both gallery moves and file drops"""
        # Check if we're dropping files
        if event.mimeData().hasUrls():
            # Get the row where files are being dropped
            pos = event.position().toPoint()
            index = self.indexAt(pos)

            if index.isValid():
                row = index.row()
                # Get the gallery path from the row
                name_item = self.item(row, GalleryTableWidget.COL_NAME)
                if name_item:
                    gallery_path = name_item.data(Qt.ItemDataRole.UserRole)
                    if gallery_path:
                        # Filter for image files
                        image_files = []
                        for url in event.mimeData().urls():
                            path = url.toLocalFile()
                            if os.path.isfile(path) and path.lower().endswith(IMAGE_EXTENSIONS):
                                image_files.append(path)

                        if image_files:
                            # Ask for confirmation
                            gallery_name = os.path.basename(gallery_path)
                            file_word = "file" if len(image_files) == 1 else "files"
                            reply = QMessageBox.question(
                                self,
                                "Add Files to Gallery",
                                f"Add {len(image_files)} {file_word} to '{gallery_name}'?",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                            )

                            if reply == QMessageBox.StandardButton.Yes:
                                # Add files to the gallery
                                self.add_files_to_gallery(gallery_path, image_files)
                                event.acceptProposedAction()
                                return

            event.ignore()
        else:
            # Default handling for gallery moves
            super().dropEvent(event)

    def add_files_to_gallery(self, gallery_path: str, files: List[str]):
        """Add files to a gallery"""
        # Find the parent BBDropGUI window to access queue manager
        from PyQt6.QtWidgets import QMainWindow
        parent_window = self
        while parent_window and not isinstance(parent_window, QMainWindow):
            parent_window = parent_window.parent()

        if not parent_window or not hasattr(parent_window, 'queue_manager'):
            return

        queue_manager = parent_window.queue_manager
        gallery_item = queue_manager.get_item(gallery_path)

        if not gallery_item:
            return

        # Copy files to gallery folder
        copied, failed_files = copy_files_into_gallery(gallery_path, files)
        added_count = len(copied)

        if added_count > 0:
            # The additive rescan counts the new files and turns a completed
            # gallery incomplete so the new files can be uploaded
            queue_manager.rescan_gallery_additive(gallery_path)

            # Show success message
            gallery_name = os.path.basename(gallery_path)
            log(f"Added {added_count} file(s) to {gallery_name}", level="info")

            # Refresh display to show updated status
            if hasattr(parent_window, 'refresh_filter'):
                parent_window.refresh_filter()
            elif hasattr(parent_window, '_update_specific_gallery_display'):
                parent_window._update_specific_gallery_display(gallery_path)

        # Show error if any files failed
        if failed_files:
            error_msg = f"Failed to add {len(failed_files)} file(s):\n"
            for filename, error in failed_files[:5]:  # Show first 5 errors
                error_msg += f"\n• {filename}: {error}"
            if len(failed_files) > 5:
                error_msg += f"\n... and {len(failed_files) - 5} more"
            QMessageBox.warning(self, "Some Files Failed", error_msg)

    def contextMenuEvent(self, event):
        """Fallback to ensure context menu always appears on right-click"""
        try:
            viewport_pos = self.viewport().mapFromGlobal(event.globalPos())
        except Exception:
            viewport_pos = event.pos()
        self.show_context_menu(viewport_pos)

    def delete_selected_via_menu(self, paths=None):
        """Delete items via context menu.

        paths=None deletes the table's selection. With paths (the gallery
        window's menu), deletes exactly those, ignoring the selection.
        """
        # Find the main GUI window
        widget = self
        if paths is None:
            while widget:
                if hasattr(widget, 'delete_selected_items'):
                    widget.delete_selected_items()
                    return
                widget = widget.parent()
            return
        while widget and not hasattr(widget, 'gallery_queue_controller'):
            widget = widget.parent()
        if not widget:
            return
        names = []
        existing = []
        for path in paths:
            item = widget.queue_manager.get_item(path)
            if item:
                existing.append(path)
                names.append(item.name)
        if existing:
            widget.gallery_queue_controller.delete_items(existing, names)

    def start_selected_via_menu(self, paths=None):
        """Start items in their current visual order.

        paths=None starts the table's selection. With paths (the gallery
        window's menu), starts exactly those, ignoring the selection.
        """
        if paths is None:
            # Determine selected rows in visual order as shown
            selected_rows = sorted({it.row() for it in self.selectedItems()})
            if not selected_rows:
                return
            # Gather paths from column 1 for those rows
            paths_in_order = []
            for row in selected_rows:
                name_item = self.item(row, GalleryTableWidget.COL_NAME)
                if name_item:
                    path = name_item.data(Qt.ItemDataRole.UserRole)
                    if path:
                        paths_in_order.append(path)
        else:
            paths_in_order = list(paths)
        if not paths_in_order:
            return
        # Delegate to main window to start items individually preserving order
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()
        if not widget:
            return
        started = 0
        started_paths = []
        # Use batch context to group all database saves into a single transaction
        with widget.queue_manager.batch_updates():
            for path in paths_in_order:
                if widget.queue_manager.start_item(path):
                    started += 1
                    started_paths.append(path)
        if started:
            log(f"Started {started} selected item(s)", level="info")
            # Update only the affected rows instead of full table refresh
            if hasattr(widget, '_update_specific_gallery_display'):
                for path in started_paths:
                    widget._update_specific_gallery_display(path)

    def open_folders_via_menu(self, paths):
        """Open the given gallery folders in the OS file manager"""
        for path in paths:
            if os.path.isdir(path):
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def cancel_selected_via_menu(self, queued_paths):
        """Cancel upload for selected queued items"""
        widget = self
        while widget and not hasattr(widget, 'cancel_single_item'):
            widget = widget.parent()
        if widget and hasattr(widget, 'cancel_single_item'):
            # Use batch processing for multiple cancellations to prevent GUI hang
            if len(queued_paths) > 1:
                widget.cancel_multiple_items(queued_paths)
            else:
                widget.cancel_single_item(queued_paths[0])

    def retry_selected_via_menu(self, failed_paths):
        """Retry failed uploads for selected items"""
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()

        if widget and hasattr(widget, 'queue_manager'):
            for path in failed_paths:
                try:
                    widget.queue_manager.retry_failed_upload(path)
                    item = widget.queue_manager.get_item(path)
                    gallery_name = item.name if item else os.path.basename(path)
                    log(f"Retrying upload for {gallery_name}", level="info")
                except Exception as e:
                    log(f"Error retrying {path}: {e}", level="info")

    def rescan_additive_via_menu(self, paths):
        """Smart rescan - only detect new images, preserve existing uploads"""
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()

        if widget and hasattr(widget, 'queue_manager'):
            for path in paths:
                try:
                    # Use the worker queue instead of blocking direct scan
                    widget.queue_manager._scan_queue.put(path)
                    item = widget.queue_manager.get_item(path)
                    gallery_name = item.name if item else os.path.basename(path)
                    log(f"Queued {gallery_name} for rescan", level="info")
                except Exception as e:
                    log(f"Error queuing scan for {path}: {e}", level="info")

    def rescan_all_items_via_menu(self, paths):
        """Rescan all items in gallery - refresh failed/incomplete items while preserving successful uploads"""
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()

        if widget and hasattr(widget, 'queue_manager'):
            for path in paths:
                try:
                    # Use the worker queue instead of blocking methods
                    widget.queue_manager._scan_queue.put(path)
                    item = widget.queue_manager.get_item(path)
                    gallery_name = item.name if item else os.path.basename(path)
                    log(f"Queued {gallery_name} for complete rescan", level="info")
                except Exception as e:
                    log(f"Error queuing rescan for {path}: {e}", level="error")

    def reset_gallery_via_menu(self, paths):
        """Complete gallery reset with confirmation dialog"""
        # Show confirmation dialog
        count = len(paths)
        gallery_word = "gallery" if count == 1 else "galleries"

        msg = QMessageBox()
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setWindowTitle("Reset Gallery")
        msg.setText(f"Reset {count} {gallery_word}?")
        msg.setInformativeText(
            "This will permanently clear all upload progress and rescan from scratch.\n"
            "Any existing gallery links will be lost.\n\n"
            "Use this when you've replaced/renamed files or want to re-upload everything."
        )
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)

        if msg.exec() == QMessageBox.StandardButton.Yes:
            widget = self
            while widget and not hasattr(widget, 'queue_manager'):
                widget = widget.parent()

            if widget and hasattr(widget, 'queue_manager'):
                for path in paths:
                    try:
                        widget.queue_manager.reset_gallery_complete(path)
                        item = widget.queue_manager.get_item(path)
                        gallery_name = item.name if item else os.path.basename(path)
                        log(f"Reset {gallery_name} - starting fresh scan", level="info")
                    except Exception as e:
                        log(f"Error resetting {path}: {e}", level="info", category="queue")

                # Force refresh of the display to show scanning status
                if hasattr(widget, 'refresh_filter'):
                    QTimer.singleShot(200, widget.refresh_filter)

                # Trigger scanning using the worker queue for each reset path
                for path in paths:
                    try:
                        # Add to scan queue to trigger actual scanning
                        widget.queue_manager._scan_queue.put(path)
                        log(f"Added {path} to scan queue after reset", level="debug", category="queue")
                    except Exception as e:
                        log(f"Error queuing scan for {path}: {e}", level="info", category="queue")

    def rescan_selected_via_menu(self, scan_failed_paths):
        """Legacy method - redirect to additive rescan"""
        self.rescan_additive_via_menu(scan_failed_paths)

    def copy_bbcode_via_menu_multi(self, paths):
        """Copy BBCode for multiple completed items (concatenated with separators)"""
        # Find the main GUI window
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()
        if not widget:
            log(f"No widget with queue_manager found", level="warning", category="fileio")
            return
        # Aggregate BBCode contents.
        #
        # Single source of truth: galleries.bbcode in the database (post-v19),
        # with disk fallback through resolve_gallery_bbcode for legacy rows
        # that haven't been re-saved since the migration. Both paths converge
        # on the same canonical {name}_{gallery_id}_bbcode.txt naming.
        from src.utils.artifact_finder import resolve_gallery_bbcode
        contents = []
        for path in paths:
            item = widget.queue_manager.get_item(path)
            if not item:
                log(f"No item found for path: {path}", level="debug")
                continue
            if item.status != "completed":
                continue
            text, _source = resolve_gallery_bbcode(
                gallery_path=path,
                gallery_name=item.name or os.path.basename(path),
                gallery_id=getattr(item, 'gallery_id', '') or "",
            )
            text = (text or "").strip()
            if text:
                contents.append(text)
        num_posts = len(contents)
        if num_posts:
            QApplication.clipboard().setText("\n\n".join(contents))
            # Notify user via log and brief status message
            try:
                message = f"Copied BBCode to clipboard for {num_posts} post" + ("s" if num_posts != 1 else "")
                log(f"{message}", level="info")
                # Status bar brief message
                if hasattr(widget, 'statusBar') and widget.statusBar():
                    widget.statusBar().showMessage(message, 2500)
            except Exception as e:
                log(f"Exception in gallery_table: {e}", level="error", category="ui")
                raise
        else:
            # Inform user nothing was copied
            try:
                message = "No completed posts selected to copy BBCode"
                log(f"{message}", level="warning")
                if hasattr(widget, 'statusBar') and widget.statusBar():
                    widget.statusBar().showMessage(message, 2500)
            except Exception as e:
                log(f"Exception in gallery_table: {e}", level="error", category="ui")
                raise

    def open_gallery_links_via_menu(self, paths):
        """Open gallery link(s) in the system browser for completed items."""
        # Find the main GUI window for access to queue_manager and logging
        widget = self
        while widget and not hasattr(widget, 'queue_manager'):
            widget = widget.parent()
        if not widget:
            return
        opened = 0
        for path in paths:
            try:
                item = widget.queue_manager.get_item(path)
            except Exception:
                item = None
            if not item or item.status != "completed":
                continue
            url = (item.gallery_url or "").strip()
            if not url:
                # Fallback: attempt to read JSON and extract meta.gallery_url
                try:
                    folder_name = os.path.basename(path)
                    from src.utils.paths import get_central_storage_path
                    from src.storage.gallery_management import build_gallery_filenames
                    json_path_candidates = []
                    uploaded_subdir = os.path.join(path, ".uploaded")
                    if item.gallery_id and (item.name or folder_name):
                        _, json_filename, _ = build_gallery_filenames(item.name or folder_name, item.gallery_id)
                        json_path_candidates.append(os.path.join(uploaded_subdir, json_filename))
                        json_path_candidates.append(os.path.join(get_central_storage_path(), json_filename))
                    # As a last resort, consider any JSON inside .uploaded
                    if os.path.isdir(uploaded_subdir):
                        for fname in os.listdir(uploaded_subdir):
                            if fname.lower().endswith('.json'):
                                json_path_candidates.append(os.path.join(uploaded_subdir, fname))
                    for jp in json_path_candidates:
                        if os.path.exists(jp):
                            with open(jp, 'r', encoding='utf-8') as f:
                                data = json.load(f)
                                url = ((data.get('meta') or {}).get('gallery_url') or "").strip()
                            if url:
                                break
                except Exception:
                    url = ""
            if url:
                try:
                    QDesktopServices.openUrl(QUrl(url))
                    opened += 1
                except Exception as e:
                    log(f"Exception in gallery_table: {e}", level="error", category="ui")
                    raise
        # Brief user feedback
        try:
            if opened:
                message = f"Opened {opened} gallery link" + ("s" if opened != 1 else "")
            else:
                message = "No gallery link found to open"
                log(f"{message}", level="debug")
            if hasattr(widget, 'statusBar') and widget.statusBar():
                widget.statusBar().showMessage(message, 2500)
        except Exception as e:
            log(f"Exception in gallery_table: {e}", level="error", category="ui")
            raise

    def set_online_imx_status(self, row: int, online_count: int, total_count: int, check_datetime: Optional[str] = None):
        """Set the Online (imx) column value for a specific row.

        Displays a status icon with the check date:
        - Green checkmark: All images online
        - X/disabled icon: Some or all images offline

        Sorting behavior (via OnlineStatusSortItem):
        - Primary: Offline count DESCENDING (most offline files first)
        - Secondary: Date (direction toggles with column header clicks)

        Args:
            row: The table row index
            online_count: Number of images currently online
            total_count: Total number of images in the gallery
            check_datetime: ISO format datetime string when the check was performed
        """
        if row < 0 or row >= self.rowCount():
            return

        from src.gui.icon_manager import get_icon

        # Calculate offline count for sorting and styling
        offline_count = total_count - online_count

        # Determine icon based on online status
        # Checkmark = all online, X = any offline
        status_icon = None
        if total_count > 0:
            if online_count == total_count:
                # All online -> green checkmark
                status_icon = get_icon('status_online')
            else:
                # Any offline (partial or all) -> X/disabled icon
                status_icon = get_icon('status_offline')

        # Parse check_datetime and build display text and tooltip
        display_text = ""
        tooltip_text = ""
        timestamp = 0  # For sorting
        if check_datetime and total_count > 0:
            try:
                # Parse the ISO format datetime
                check_dt = datetime.fromisoformat(check_datetime)
                # Display only the date portion
                display_text = check_dt.strftime("%Y-%m-%d")
                # Store timestamp for secondary sort
                timestamp = int(check_dt.timestamp())

                # Calculate days ago
                now = datetime.now()
                delta = now - check_dt
                days_ago = delta.days

                if days_ago < 0:
                    days_ago_text = "in the future"
                elif days_ago == 0:
                    days_ago_text = "today"
                elif days_ago == 1:
                    days_ago_text = "1 day ago"
                else:
                    days_ago_text = f"{days_ago} days ago"

                # Build rich tooltip with status
                status_text = "Online" if online_count == total_count else f"Offline: {offline_count}"
                formatted_datetime = check_dt.strftime("%Y-%m-%d %H:%M")
                tooltip_text = f"Status: {status_text}\nImages online: {online_count}/{total_count}\nLast checked: {formatted_datetime} ({days_ago_text})"
            except (ValueError, TypeError):
                # Fallback if datetime parsing fails
                display_text = ""
                tooltip_text = ""

        item = self.item(row, self.COL_ONLINE_IMX)
        if item is None or not isinstance(item, OnlineStatusSortItem):
            # Create OnlineStatusSortItem for custom sorting behavior
            item = OnlineStatusSortItem()
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.setItem(row, self.COL_ONLINE_IMX, item)

        item.setText(display_text)
        # Store (offline_count, timestamp) for custom sorting:
        # Primary: offline count DESC (most offline first)
        # Secondary: timestamp (direction toggles with sort)
        item.setData(Qt.ItemDataRole.UserRole, (offline_count, timestamp))

        # Set status icon
        if status_icon is not None and not status_icon.isNull():
            item.setIcon(status_icon)
        else:
            item.setIcon(QIcon())  # Clear icon if none

        # Reset font to normal (no bold needed with icons)
        font = item.font()
        font.setBold(False)
        item.setFont(font)

        item.setToolTip(tooltip_text)

    def clear_online_imx_status(self, row: int):
        """Clear the Online (imx) column value for a specific row."""
        if row < 0 or row >= self.rowCount():
            return

        item = self.item(row, self.COL_ONLINE_IMX)
        if item is not None:
            item.setText("")
            item.setIcon(QIcon())  # Clear the status icon
            item.setData(Qt.ItemDataRole.UserRole, -1)
            item.setToolTip("")
            # Reset foreground color to default
            item.setForeground(self.palette().color(QPalette.ColorRole.WindowText))

    def set_online_status(
        self,
        row: int,
        online_count: int,
        total_count: int,
        check_datetime: Optional[str] = None,
        host_details: Optional[list] = None,
    ):
        """Set the Online column value with optional multi-host tooltip.

        Displays worst-case status across all hosts. If host_details is provided,
        the tooltip shows a per-host breakdown.

        Args:
            row: Table row index
            online_count: Aggregate online items across all hosts
            total_count: Aggregate total items across all hosts
            check_datetime: ISO datetime string of most recent check
            host_details: Optional list of dicts with keys: host_id, online, total, status
        """
        self.set_online_imx_status(row, online_count, total_count, check_datetime)

        if host_details and row < self.rowCount():
            item = self.item(row, self.COL_ONLINE_IMX)
            if item:
                lines = []
                for h in host_details:
                    hid = h.get('host_id', '?').upper()
                    ho = h.get('online', 0)
                    ht = h.get('total', 0)
                    hs = h.get('status', 'unknown')
                    lines.append(f"{hid}: {ho}/{ht} ({hs})")
                item.setToolTip('\n'.join(lines))
