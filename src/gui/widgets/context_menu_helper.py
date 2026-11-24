"""
Context menu helper for gallery table operations.
Helps organize context menu functionality to avoid bloating main_window.py.
"""

from PyQt6.QtWidgets import QMenu
from PyQt6.QtCore import QObject, pyqtSignal, Qt, QMutexLocker
from src.gui.gallery_events import get_gallery_events
from src.utils.logger import log


class GalleryContextMenuHelper(QObject):
    """Helper class for managing gallery table context menu operations"""
    
    # Signals for communicating with main window
    template_change_requested = pyqtSignal(list, str)  # paths, template_name
    image_host_change_requested = pyqtSignal(list, str)  # paths, host_id
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.main_window = None
    
    def set_main_window(self, main_window):
        """Set reference to main window for accessing queue manager, etc."""
        self.main_window = main_window
    
    def create_context_menu(self, position, selected_paths, for_window: bool = False,
                            before_start=None):
        """Create and return the complete context menu.

        for_window is True when the menu is shown from a gallery window for one
        gallery: its actions use the given paths instead of the table's
        selection, "Properties..." is left out, and "Move to" excludes the
        gallery's own tab.

        before_start, when given, runs before "Start Selected" starts anything;
        it returns False to start nothing (the gallery window asks about its
        pending file changes there).
        """
        menu = QMenu()
        
        if selected_paths:
            # Add all menu items for selected galleries
            self._add_action_items(menu, selected_paths, for_window, before_start)
            self._add_file_operations(menu, selected_paths, for_window)
            self._add_status_operations(menu, selected_paths)
            self._add_forum_posting_items(menu, selected_paths)
            self._add_template_submenu(menu, selected_paths)
            self._add_image_host_submenu(menu, selected_paths)
            self._add_cover_submenu(menu, selected_paths)
            self._add_move_to_submenu(menu, selected_paths, for_window)
        else:
            # No selection: offer Add Folders
            self._add_no_selection_items(menu)
        
        return menu
    
    def show_context_menu_for_table(self, table_widget, position):
        """Show context menu for a specific table widget"""
        from PyQt6.QtCore import Qt
        
        # Position is already in viewport coordinates
        viewport_pos = position
        global_pos = table_widget.viewport().mapToGlobal(position)

        # Select row under cursor if not already selected using model index for reliability
        index = table_widget.indexAt(viewport_pos)
        if index.isValid():
            row = index.row()
            if row != table_widget.currentRow():
                table_widget.clearSelection()
                table_widget.selectRow(row)
        
        # Build selected rows robustly via selection model (target column 1)
        selected_paths = []
        sel_model = table_widget.selectionModel()
        if sel_model is not None:
            for idx in sel_model.selectedRows(1):
                row = idx.row()
                # Skip hidden rows - they're filtered out by tab but still in selection model
                if table_widget.isRowHidden(row):
                    continue
                name_item = table_widget.item(row, 1)
                if name_item:
                    path = name_item.data(Qt.ItemDataRole.UserRole)
                    if path:
                        selected_paths.append(path)

        # Create and show the context menu
        menu = self.create_context_menu(position, selected_paths)
        
        # Only show menu if there are actions
        if menu.actions():
            menu.exec(global_pos)
    
    def _add_action_items(self, menu, selected_paths, for_window=False, before_start=None):
        """Add start/delete/cancel actions"""
        if not self.main_window:
            return
            
        # Start Selected
        can_start_any = self._check_can_start(selected_paths)
        start_action = menu.addAction("Start Selected")
        start_action.setEnabled(can_start_any)
        # In a gallery window the table's selection is some other row, so pass
        # the paths explicitly.
        explicit = (list(selected_paths),) if for_window else ()

        def start():
            if before_start is None or before_start():
                self._delegate_to_main_window('start_selected_via_menu', *explicit)
        start_action.triggered.connect(start)
        
        # Delete
        delete_action = menu.addAction("Delete Selected")
        delete_action.triggered.connect(
            lambda: self._delegate_to_main_window('delete_selected_via_menu', *explicit))
        
        # Cancel (for queued items)
        queued_paths = self._get_paths_by_status(selected_paths, "queued")
        if queued_paths:
            cancel_action = menu.addAction("Cancel Upload")
            cancel_action.triggered.connect(lambda: self._delegate_to_main_window('cancel_selected_via_menu', queued_paths))
    
    def _add_file_operations(self, menu, selected_paths, for_window=False):
        """Add file operation actions"""
        if not self.main_window:
            return
            
        # Open Folder
        open_action = menu.addAction("Open Folder")
        open_action.triggered.connect(lambda: self._delegate_to_main_window('open_folders_via_menu', selected_paths))
        
        # Properties / Rename / Preview (single selection only)
        if len(selected_paths) == 1:
            path = selected_paths[0]
            item = self._get_queue_item(path)
            is_video = bool(item and getattr(item, 'media_type', '') == 'video')

            # The window's own menu is already inside Properties
            if not for_window:
                properties_action = menu.addAction("Properties...")
                properties_action.triggered.connect(
                    lambda: self._delegate_to_main_window('open_gallery_properties', path))

            # Rename Gallery (single selection only)
            rename_action = menu.addAction("✏️ Rename Gallery")
            rename_action.triggered.connect(lambda: self._delegate_to_main_window('rename_gallery', path))

            # Preview Screenshot Sheet (single selection, video only)
            if is_video:
                preview_action = menu.addAction("Preview Screenshot Sheet")
                preview_action.triggered.connect(lambda: self._delegate_to_main_window('preview_screenshot_sheet', path))
    
    def _add_status_operations(self, menu, selected_paths):
        """Add retry/rescan/reset actions"""
        if not self.main_window:
            return
            
        # Get paths by status for conditional menus
        failed_paths = self._get_paths_by_status(selected_paths, ["scan_failed", "upload_failed", "failed"])
        rescannable_paths = self._get_rescannable_paths(selected_paths)
        rescan_all_paths = self._get_rescan_all_paths(selected_paths)
        
        # Retry actions
        upload_failed_paths = self._get_paths_by_status(selected_paths, "upload_failed")
        if upload_failed_paths:
            retry_action = menu.addAction("🔄 Retry Upload")
            retry_action.setToolTip("Retry failed upload")
            retry_action.triggered.connect(lambda: self._delegate_to_main_window('retry_selected_via_menu', upload_failed_paths))
        
        generic_failed_paths = self._get_paths_by_status(selected_paths, "failed")
        if generic_failed_paths:
            retry_generic_action = menu.addAction("🔄 Retry")
            retry_generic_action.setToolTip("Retry failed operation")
            retry_generic_action.triggered.connect(lambda: self._delegate_to_main_window('retry_selected_via_menu', generic_failed_paths))
        
        # Rescan actions
        if rescannable_paths:
            rescan_action = menu.addAction("🔍 Rescan for New Images")
            rescan_action.setToolTip("Scan for new images added to folder (preserves existing uploads)")
            rescan_action.triggered.connect(lambda: self._delegate_to_main_window('rescan_additive_via_menu', rescannable_paths))
        
        if rescan_all_paths:
            rescan_all_action = menu.addAction("🔄 Rescan All Items")
            rescan_all_action.setToolTip("Rescan all items in gallery (preserves successful uploads)")
            rescan_all_action.triggered.connect(lambda: self._delegate_to_main_window('rescan_all_items_via_menu', rescan_all_paths))
        
        # Reset action
        reset_action = menu.addAction("🗑️ Reset Gallery")
        reset_action.setToolTip("Completely reset gallery and rescan from scratch")
        reset_action.triggered.connect(lambda: self._delegate_to_main_window('reset_gallery_via_menu', selected_paths))
        
        # Copy BBCode and open links for completed items
        completed_paths = self._get_paths_by_status(selected_paths, "completed")
        if completed_paths:
            # View BBCode (single selection only)
            if len(completed_paths) == 1:
                view_bbcode_action = menu.addAction("View BBCode")
                view_bbcode_action.triggered.connect(lambda: self._delegate_to_main_window('handle_view_button', completed_paths[0]))

            copy_action = menu.addAction("Copy BBCode")
            copy_action.triggered.connect(lambda: self._delegate_to_main_window('copy_bbcode_via_menu_multi', completed_paths))

            # Regenerate BBCode
            regenerate_action = menu.addAction("Regenerate BBCode")
            if len(completed_paths) == 1:
                regenerate_action.triggered.connect(lambda: self._delegate_to_main_window('regenerate_bbcode_for_gallery', completed_paths[0]))
            else:
                regenerate_action.triggered.connect(lambda: self._delegate_to_main_window('regenerate_bbcode_for_gallery_multi', completed_paths))

            open_link_action = menu.addAction("Open Gallery Link")
            open_link_action.triggered.connect(lambda: self._delegate_to_main_window('open_gallery_links_via_menu', completed_paths))

            # Check Image Status (verify images still exist on imx.to)
            check_status_action = menu.addAction("Check Online Status (imx.to)")
            check_status_action.triggered.connect(
                lambda: self._delegate_to_main_window('check_image_status_via_menu', completed_paths)
            )
    
    def _add_forum_posting_items(self, menu, selected_paths):
        """Add 'Post to forum…' and (when stale) 'Update stale post' items."""
        if not self.main_window or not selected_paths:
            return
        qm = getattr(self.main_window, 'queue_manager', None)
        if qm is None:
            return
        gallery_ids = []
        for path in selected_paths:
            item = qm.get_item(path)
            if item is not None and getattr(item, 'db_id', None):
                gallery_ids.append(item.db_id)
        if not gallery_ids:
            return
        menu.addSeparator()
        post_action = menu.addAction("Post to forum…")
        post_action.triggered.connect(
            lambda checked, ids=gallery_ids:
            self.main_window.open_forum_composer(ids),
        )
        if len(gallery_ids) == 1:
            stale_post_id = self._stale_forum_post_id_for_gallery(gallery_ids[0])
            if stale_post_id is not None:
                update_action = menu.addAction("Update stale post")
                update_action.triggered.connect(
                    lambda checked, pid=stale_post_id:
                    self.main_window.update_forum_post_from_ui(pid),
                )

    def _stale_forum_post_id_for_gallery(self, gallery_id: int):
        """Return the most recent 'stale' forum_post id for this gallery,
        or None if there isn't one. Defensive — returns None on any error."""
        conn = getattr(self.main_window, '_forum_db_conn', None)
        if conn is None:
            return None
        try:
            row = conn.execute(
                "SELECT id FROM forum_posts "
                "WHERE gallery_fk=? AND status='stale' "
                "ORDER BY updated_ts DESC, id DESC LIMIT 1",
                (gallery_id,),
            ).fetchone()
            return int(row[0]) if row else None
        except Exception:
            return None

    def _add_move_to_submenu(self, menu, selected_paths, for_window=False):
        """Add Move to... submenu"""
        if not self.main_window or not hasattr(self.main_window, 'tab_manager'):
            return
        
        tab_manager = self.main_window.tab_manager
        if not tab_manager:
            return
            
        available_tabs = tab_manager.get_visible_tab_names()
        current_tab = getattr(self.main_window.gallery_table, 'current_tab', 'Main')
        if for_window:
            # The window isn't tied to the table's tab: exclude the gallery's own
            item = self._get_queue_item(selected_paths[0]) if selected_paths else None
            current_tab = getattr(item, 'tab_name', current_tab)

        # Create "Move to" submenu with tabs other than the current one and excluding "All Tabs"
        other_tabs = [tab for tab in available_tabs if tab != current_tab and tab != "All Tabs"]
        if other_tabs:
            move_menu = menu.addMenu("Move to tab...")
            for tab_name in other_tabs:
                move_action = move_menu.addAction(tab_name)
                move_action.triggered.connect(
                    lambda checked, target_tab=tab_name: self._delegate_to_main_window('_move_selected_to_tab', selected_paths, target_tab)
                )
    
    def _add_no_selection_items(self, menu):
        """Add menu items when no galleries are selected"""
        add_action = menu.addAction("Add Folders...")
        add_action.triggered.connect(lambda: self._delegate_to_main_window('browse_for_folders'))
    
    def _check_can_start(self, selected_paths):
        """Check if any selected items can be started"""
        if not self.main_window or not hasattr(self.main_window, 'queue_manager'):
            return False

        for path in selected_paths:
            item = self.main_window.queue_manager.get_item(path)
            if item and item.status in ("ready", "paused", "incomplete"):
                return True
        return False

    def _get_queue_item(self, path):
        """Get queue item for a given path."""
        if not self.main_window or not hasattr(self.main_window, 'queue_manager'):
            return None
        return self.main_window.queue_manager.get_item(path)

    def _get_paths_by_status(self, selected_paths, statuses):
        """Get paths that match the given status(es)"""
        if not self.main_window or not hasattr(self.main_window, 'queue_manager'):
            return []
        
        if isinstance(statuses, str):
            statuses = [statuses]
            
        matching_paths = []
        for path in selected_paths:
            item = self.main_window.queue_manager.get_item(path)
            if item and item.status in statuses:
                matching_paths.append(path)
        return matching_paths
    
    def _get_rescannable_paths(self, selected_paths):
        """Get paths that can benefit from additive rescan"""
        return self._get_paths_by_status(selected_paths, 
            ["scan_failed", "completed", "incomplete", "upload_failed", "failed", "scanning", "ready"])
    
    def _get_rescan_all_paths(self, selected_paths):
        """Get paths that can benefit from full rescan"""
        if not self.main_window or not hasattr(self.main_window, 'queue_manager'):
            return []
        
        rescan_all_paths = []
        for path in selected_paths:
            item = self.main_window.queue_manager.get_item(path)
            if item:
                # Check if gallery is 100% complete
                total_images = getattr(item, 'total_images', 0) or 0
                uploaded_images = getattr(item, 'uploaded_images', 0) or 0
                is_100_percent_complete = (item.status == "completed" and 
                                         total_images > 0 and 
                                         uploaded_images >= total_images)
                
                # Allow rescan all for stuck scanning galleries (0 images counted)
                is_stuck_scanning = (item.status == "scanning" and total_images == 0)
                
                rescannable = [
                    "scan_failed", "completed", "incomplete",
                    "upload_failed", "failed", "ready",
                ]
                if not is_100_percent_complete and (
                    item.status in rescannable or is_stuck_scanning
                ):
                    rescan_all_paths.append(path)
        
        return rescan_all_paths
    
    def _delegate_to_main_window(self, method_name, *args):
        """Delegate action to table widget or main window method"""
        if not self.main_window:
            return
            
        # First try to find the method on the table widget
        table_widget = None
        if hasattr(self.main_window, 'gallery_table'):
            if hasattr(self.main_window.gallery_table, 'table'):
                # Tabbed widget case
                table_widget = self.main_window.gallery_table.table
            else:
                # Direct table case
                table_widget = self.main_window.gallery_table
        
        # Try table widget first, then main window
        if table_widget and hasattr(table_widget, method_name):
            method = getattr(table_widget, method_name)
        elif hasattr(self.main_window, method_name):
            method = getattr(self.main_window, method_name)
        else:
            log(f"Method {method_name} not found on table or main window", level="warning", category="ui")
            return
            
        if args:
            method(*args)
        else:
            method()
    
    def _add_cover_submenu(self, menu, selected_paths):
        """Add cover photo operations to context menu."""
        if not self.main_window or not selected_paths:
            return

        # Only show for single selection (cover is per-gallery)
        if len(selected_paths) != 1:
            return

        path = selected_paths[0]
        item = self.main_window.queue_manager.items.get(path)
        if not item:
            return

        menu.addSeparator()
        cover_menu = menu.addMenu("Cover Photo")

        # Set as Cover — pick from gallery's image files
        action_set = cover_menu.addAction("Set as Cover...")
        action_set.triggered.connect(lambda: self._set_cover(path))

        # Clear Cover — only when cover is set
        if item.cover_source_path:
            action_clear = cover_menu.addAction("Clear Cover")
            action_clear.triggered.connect(lambda: self._clear_cover(path))

    def _set_cover(self, gallery_path):
        """Open file picker for cover image selection within gallery folder."""
        import os
        from PyQt6.QtWidgets import QFileDialog
        from src.core.constants import IMAGE_EXTENSIONS

        qm = self.main_window.queue_manager
        item = qm.items.get(gallery_path)
        if not item:
            return

        # Build filter for image files
        ext_filter = "Image files (" + " ".join(f"*{ext}" for ext in IMAGE_EXTENSIONS) + ")"

        file_path, _ = QFileDialog.getOpenFileName(
            self.main_window,
            "Select Cover Photo",
            gallery_path,
            ext_filter,
        )

        if file_path:
            self.apply_cover(gallery_path, file_path)

    def _clear_cover(self, gallery_path):
        """Remove cover from gallery item."""
        self.apply_cover(gallery_path, None)

    def apply_cover(self, gallery_path: str, file_path):
        """Set the gallery's cover to file_path, or clear it when file_path is None."""
        qm = self.main_window.queue_manager
        item = qm.items.get(gallery_path)
        if not item:
            return

        item.cover_source_path = file_path
        if file_path is None:
            item.cover_result = None
        qm._schedule_debounced_save([gallery_path])
        # Refresh the table row
        row = self.main_window._get_row_for_path(gallery_path)
        if row is not None:
            self.main_window._populate_table_row(row, item)
        get_gallery_events().gallery_changed.emit(gallery_path)

    def _add_template_submenu(self, menu: QMenu, selected_paths: list):
        """Add 'Set template to...' submenu to the context menu"""
        if not selected_paths:
            return
            
        try:
            from src.utils.templates import load_templates
            templates = load_templates()
            template_names = list(templates.keys())
            
            if template_names:
                template_menu = menu.addMenu("Set template to...")
                if template_menu:
                    for template_name in template_names:
                        template_action = template_menu.addAction(template_name)
                        template_action.triggered.connect(
                            lambda checked, target_template=template_name:
                            self._handle_template_selection(selected_paths, target_template)
                        )
        except Exception as e:
            log(f"Error loading templates for context menu: {e}", level="error", category="ui")
    
    def _handle_template_selection(self, gallery_paths: list, template_name: str):
        """Handle template selection for multiple galleries"""
        self.template_change_requested.emit(gallery_paths, template_name)

    def _add_image_host_submenu(self, menu: QMenu, selected_paths: list):
        """Add 'Set image host to...' submenu to the context menu"""
        if not selected_paths:
            return
        try:
            from src.core.image_host_config import get_image_host_config_manager
            enabled = get_image_host_config_manager().get_enabled_hosts()
            if len(enabled) > 1:
                host_menu = menu.addMenu("Set image host to...")
                if host_menu:
                    for host_id, config in enabled.items():
                        action = host_menu.addAction(config.name)
                        action.triggered.connect(
                            lambda checked, hid=host_id:
                            self.image_host_change_requested.emit(selected_paths, hid)
                        )
        except Exception as e:
            log(f"Error loading hosts for context menu: {e}", level="error", category="ui")
    
    def set_template_for_galleries(self, gallery_paths: list, template_name: str):
        """Update template for multiple galleries - called by main window"""
        if not gallery_paths or not template_name or not self.main_window:
            return
        
        updated_count = 0
        bbcode_regenerated = 0
        
        try:
            from src.utils.format_utils import timestamp
            import os
            
            # Update each gallery's template
            for gallery_path in gallery_paths:
                try:
                    # Update database
                    success = self.main_window.queue_manager.store.update_item_template(
                        gallery_path, template_name
                    )
                    
                    if success:
                        updated_count += 1
                        
                        # Update in-memory queue item (thread-safe)
                        gallery_item = None
                        with QMutexLocker(self.main_window.queue_manager.mutex):
                            if gallery_path in self.main_window.queue_manager.items:
                                gallery_item = self.main_window.queue_manager.items[gallery_path]
                                gallery_item.template_name = template_name
                                self.main_window.queue_manager._inc_version()

                        # For completed galleries, regenerate BBCode
                        if gallery_item and gallery_item.status == "completed":
                            try:
                                # regenerate_gallery_bbcode lives on
                                # artifact_handler (artifact_handler.py:339),
                                # not on the main window -- calling it here
                                # raised AttributeError for every completed
                                # gallery. gallery_table_controller.py:480
                                # does it correctly.
                                self.main_window.artifact_handler.regenerate_gallery_bbcode(
                                    gallery_path, template_name)
                                bbcode_regenerated += 1
                            except Exception as e:
                                log(f"Failed to regenerate BBCode for {gallery_path}: {e}", level="error", category="ui")

                        # After the in-memory item holds the new template
                        get_gallery_events().gallery_changed.emit(gallery_path)
                                
                except Exception as e:
                    log(f"Error updating template for {gallery_path}: {e}", level="error", category="ui")
            
            # Update table display for visible items
            self._update_table_display(gallery_paths, template_name)
            
            # Add log message
            if updated_count > 0:
                galleries_word = "gallery" if updated_count == 1 else "galleries"
                message = f"{timestamp()} Template changed to '{template_name}' for {updated_count} {galleries_word}"
                
                if bbcode_regenerated > 0:
                    bbcode_word = "gallery" if bbcode_regenerated == 1 else "galleries"
                    message += f", BBCode regenerated for {bbcode_regenerated} {bbcode_word}"
                
                self.main_window.add_log_message(message)
                
        except Exception as e:
            log(f"Error in batch template update: {e}", level="error", category="ui")
    
    def _update_table_display(self, gallery_paths: list, template_name: str):
        """Update table display for galleries with new template"""
        if not self.main_window:
            return
            
        try:
            # Get table reference (handle both tabbed and direct table)
            if hasattr(self.main_window.gallery_table, 'table'):
                table = self.main_window.gallery_table.table
            else:
                table = self.main_window.gallery_table
                
            if not table:
                return
                
            # Update visible rows where gallery path matches
            from src.gui.widgets.gallery_table import GalleryTableWidget
            COL_NAME = GalleryTableWidget.COL_NAME
            COL_TEMPLATE = GalleryTableWidget.COL_TEMPLATE
            for row in range(table.rowCount()):
                name_item = table.item(row, COL_NAME)
                if name_item:
                    # Qt.ItemDataRole.UserRole, not table.UserRole -- the
                    # widget has no such attribute, so this raised
                    # AttributeError and silently aborted the refresh.
                    # table_row_manager.py:236 stores the path under this role.
                    gallery_path = name_item.data(Qt.ItemDataRole.UserRole)
                    if gallery_path in gallery_paths:
                        template_item = table.item(row, COL_TEMPLATE)
                        if template_item:
                            template_item.setText(template_name)
                            
        except Exception as e:
            log(f"Error updating table display: {e}", level="error", category="ui")
