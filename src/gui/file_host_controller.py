"""File host upload controller for BBDrop GUI.

Handles all file host upload operations: triggering uploads, managing icons
(a click opens the gallery's Properties window at that host), handling missing
folders, and sibling gallery detection.
"""

import os
import queue
import threading
import traceback
from typing import TYPE_CHECKING, Dict, List, Optional, Set

from PyQt6.QtCore import QObject, Qt, pyqtSignal

from src.gui.single_link_check import (
    BUSY_TEXT, NO_IMX_LOGIN_TEXT, check_outcome_message, get_single_link_checker,
)
from src.utils.archive_manager import get_archive_manager
from src.utils.logger import log

if TYPE_CHECKING:
    from src.gui.main_window import BBDropGUI


class FileHostController(QObject):
    """Controls file host upload operations and UI interactions."""

    # (gallery path, message): what a send from a gallery's Properties window reports, so that
    # window can show it in its own status line (the main window's status bar gets it too)
    status_message = pyqtSignal(str, str)

    def __init__(self, main_window: 'BBDropGUI'):
        super().__init__()
        self._main_window = main_window
        self._db_id_to_path = {}
        self._forget_queue = None
        self._wired_link_checker = None
        self._link_check_label = None
        # send_after_spinup: host id -> gallery paths to queue once that host has started
        self._sends_after_spinup: Dict[str, Set[str]] = {}
        self._spinup_source = None  # the worker manager whose spinup_complete is connected
        removed = getattr(getattr(main_window, 'queue_manager', None), 'galleries_removed', None)
        if removed is not None:
            removed.connect(self._forget_galleries)

    def _forget_galleries(self, db_ids: list) -> None:
        """Removed galleries: drop their lookups and (off the GUI thread) their cached archives."""
        for db_id in db_ids:
            self._db_id_to_path.pop(db_id, None)

        # The archive lock can be held for minutes while a zip is built, so
        # this never runs on the GUI thread: one reusable worker takes them in turn.
        if self._forget_queue is None:
            self._forget_queue = queue.Queue()
            threading.Thread(target=self._forget_archives_worker, daemon=True,
                             name="forget-archives").start()
        self._forget_queue.put(list(db_ids))

    def _forget_archives_worker(self) -> None:
        while True:
            db_ids = self._forget_queue.get()
            manager = get_archive_manager()
            for db_id in db_ids:
                try:
                    manager.forget_gallery(db_id)
                except Exception as e:
                    log(f"Couldn't drop the cached archive for #{db_id}: {e}",
                        level="warning", category="file_hosts")

    def _refresh_file_host_widgets_for_db_id(self, db_id: int, gallery_path: str = ""):
        """Refresh file host widgets for a specific gallery ID - OPTIMIZED VERSION

        This method is called asynchronously via QTimer to avoid blocking signal emission.
        Prefer passing gallery_path (from the worker signal) — it is authoritative.
        Resolving db_id against item.db_id is the fallback; item.db_id is the
        database's own number (assigned when the gallery is added).
        """
        try:
            from src.gui.widgets.gallery_table import GalleryTableWidget

            if gallery_path:
                self._db_id_to_path[db_id] = gallery_path
            else:
                gallery_path = self._db_id_to_path.get(db_id)

            if not gallery_path:
                for item in self._main_window.queue_manager.get_all_items():
                    if item.db_id and item.db_id == db_id:
                        gallery_path = item.path
                        self._db_id_to_path[db_id] = gallery_path
                        break

            if not gallery_path:
                log(f"File host widget refresh skipped: no gallery path for #{db_id}",
                    level="warning", category="file_hosts")
                return

            row = self._main_window.path_to_row.get(gallery_path)
            if row is None:
                log(f"File host widget refresh skipped: no table row for {gallery_path}",
                    level="warning", category="file_hosts")
                return

            hosts_item = self._main_window.gallery_table.table.item(row, GalleryTableWidget.COL_HOSTS_STATUS)
            if hosts_item is None:
                log(f"File host widget refresh skipped: no hosts cell at row {row} for {gallery_path}",
                    level="warning", category="file_hosts")
                return

            host_uploads = {}
            try:
                uploads_list = self._main_window.queue_manager.store.get_file_host_uploads(gallery_path)
                host_uploads = {upload['host_name']: upload for upload in uploads_list}
            except Exception as e:
                # error, not warning: unlike the skip cases above (which are
                # expected for rows not on screen), a failed DB read means the
                # display silently goes stale.
                log(f"Failed to load file host uploads: {e}", level="error", category="file_hosts")
                return

            hosts_item.setData(Qt.ItemDataRole.UserRole + 1, host_uploads)

            table = self._main_window.gallery_table.table
            table.viewport().update(table.visualItemRect(hosts_item))

            if hasattr(self._main_window, '_file_host_uploads_cache') and gallery_path:
                self._main_window._file_host_uploads_cache[gallery_path] = uploads_list

        except Exception as e:
            log(f"Error refreshing file host widgets: {e}", level="error", category="file_hosts")
            traceback.print_exc()

    def start_upload_for_item(self, path: str):
        """Start upload for a specific item"""
        try:
            item = self._main_window.queue_manager.get_item(path)
            if not item:
                return False

            if item.status in ("ready", "paused", "incomplete", "upload_failed"):
                success = self._main_window.queue_manager.start_item(path)
                if success:
                    self._main_window._update_specific_gallery_display(path)  # Update only this item
                    return True
                else:
                    log(f"Failed to start upload for: {path}", level="warning", category="queue")
                    return False
            else:
                log(f"Cannot start upload for item with status: {item.status}", level="debug", category="queue")
                return False
        except Exception as e:
            log(f"Exception starting upload for {path}: {e}", level="error", category="queue")
            return False

    def _on_file_host_icon_clicked(self, gallery_path: str, host_name: str):
        """A File Hosts icon: open the gallery's Properties window at that host's row."""
        from src.gui.gallery_properties_controller import open_gallery_properties
        log(f"File host icon clicked: {host_name} for {os.path.basename(gallery_path)}",
            level="debug", category="file_hosts")
        open_gallery_properties(self._main_window, gallery_path, 'overview', host_name)

    def _queue_file_host_upload(self, gallery_path: str, host_name: str, display_name: str,
                                quiet: bool = False) -> bool:
        """Queue a file host upload for a gallery.

        Returns True when the upload was added, False when it bailed out (folder
        missing and not relocated, or the host isn't configured).

        ``quiet`` skips the "Upload Queued" message box, for callers that queue
        several uploads in one go and show their own feedback.
        """
        from PyQt6.QtWidgets import QMessageBox

        if not os.path.exists(gallery_path):
            new_path = self._handle_missing_gallery_folder(gallery_path, host_name)
            if new_path:
                gallery_path = new_path
            else:
                return False

        from src.core.file_host_config import get_config_manager
        config_manager = get_config_manager()
        host_config = config_manager.get_host(host_name)
        if not host_config:
            QMessageBox.warning(self._main_window, "Error", f"Host configuration not found: {host_name}")
            return False

        # Manual single-host queue: no family designation needed. If this host is
        # in a backend family, the worker's pre-upload family-mirror path will
        # dedup via sibling md5s automatically (see src/processing/file_host_workers.py).
        upload_id = self._main_window.queue_manager.store.queue_file_host_upload(
            gallery_path=gallery_path,
            host_name=host_name,
            status='pending'
        )
        log(f"{host_config.name}: Queued "
            f"{self._describe_queued_upload(gallery_path, host_name, upload_id)} "
            f"(upload_id={upload_id})", level="info", category="file_hosts")
        self._main_window.worker_signal_handler._update_filehost_queue_for_host(host_name)
        self._main_window._update_specific_gallery_display(gallery_path)
        if not quiet:
            QMessageBox.information(self._main_window, "Upload Queued",
                f"Gallery queued for upload to {display_name}.\nThe upload will begin shortly.")
        return True

    def send_after_spinup(self, gallery_path: str, host_id: str) -> None:
        """Switch a host on for good, as Settings does, and queue the gallery once it has started.

        The Properties window's "+ Send to another host" calls this after the user said Yes. The
        pending send lives here, not in the window, so closing the window during the start-up
        doesn't drop it. The worker re-reads the INI before every upload, so the upload waits for
        the manager's spinup_complete, which comes after the setting is saved. A failed start
        queues nothing for that host and says why on the status bar.
        """
        from src.core.host_registry import get_display_name
        name = get_display_name(host_id)
        manager = getattr(self._main_window, 'file_host_manager', None)
        if manager is None:
            self._show_send_status(f"Couldn't switch on {name}: the file hosts aren't running.", [gallery_path])
            return
        if manager.get_worker(host_id) is not None:
            # Already running (switched on in Settings meanwhile): no start-up will come
            self._queue_sent(gallery_path, host_id)
            return
        self._sends_after_spinup.setdefault(host_id, set()).add(gallery_path)
        if self._spinup_source is not manager:
            manager.spinup_complete.connect(self._on_spinup_for_send)
            self._spinup_source = manager
        self._show_send_status(f"Starting {name}; the upload is queued once it is running.", [gallery_path])
        manager.enable_host(host_id, persist=True)

    def pending_sends_for(self, gallery_path: str) -> List[str]:
        """Hosts a send_after_spinup for this gallery is still waiting on, sorted."""
        return sorted(h for h, paths in self._sends_after_spinup.items() if gallery_path in paths)

    def _on_spinup_for_send(self, host_id: str, error: str) -> None:
        paths = self._sends_after_spinup.pop(host_id, None)
        if not paths:
            return
        if error:
            from src.core.host_registry import get_display_name
            self._show_send_status(f"{get_display_name(host_id)} couldn't start: {error}", sorted(paths))
            return
        for path in sorted(paths):
            self._queue_sent(path, host_id)

    def _queue_sent(self, gallery_path: str, host_id: str) -> None:
        from src.core.host_registry import get_display_name
        name = get_display_name(host_id)
        queued = self._queue_file_host_upload(gallery_path, host_id, name, quiet=True)
        self._show_send_status(
            f"Queued upload to {name}." if queued else f"Couldn't queue an upload to {name}.", [gallery_path])

    def _describe_queued_upload(self, gallery_path: str, host_name: str,
                                upload_id: Optional[int]) -> str:
        """Quoted name of the file the host will receive, plus size if known.

        The archive usually doesn't exist yet at queue time, so the name is
        predicted from the same row data the worker will read (gallery_fk and
        galleries.name). Size is shown
        only for a single file or an archive already built for another host.
        Never raises: logging must not block queueing.
        """
        from src.utils.format_utils import format_binary_size
        fallback = f"'{os.path.basename(os.path.normpath(gallery_path))}'"
        try:
            if os.path.isfile(gallery_path):
                return f"{fallback} ({format_binary_size(os.path.getsize(gallery_path))})"

            from src.utils.archive_manager import get_archive_manager
            from src.utils.paths import load_user_defaults

            rows = self._main_window.queue_manager.store.get_pending_file_host_uploads(host_name)
            row = next((r for r in rows if r.get('id') == upload_id), None)
            if row is None:
                return fallback

            archive_manager = get_archive_manager()
            gallery_fk = row['gallery_fk']
            name = archive_manager.predict_archive_name(
                gallery_fk, row.get('gallery_name'),
                load_user_defaults().get('archive_format', 'zip'),
            )
            cached = archive_manager.get_cached_paths(gallery_fk)
            if cached:
                # The worker reuses a cached archive whatever the current
                # settings, so its real filename beats the prediction.
                from src.network.file_host_client import get_clean_filename
                size = sum(p.stat().st_size for p in cached)
                return f"'{get_clean_filename(cached[0].name)}' ({format_binary_size(size)})"
            return f"'{name}'"
        except Exception as e:
            log(f"Could not describe queued upload for {gallery_path}: {e}",
                level="debug", category="file_hosts")
            return fallback

    def _live_check_file_host(self, gallery_path: str, host_name: str, display_name: str, parent_dialog=None):
        """Check one gallery's links on one file host (ScanCoordinator, one gallery)."""
        mw = self._main_window
        item = mw.queue_manager.get_item(gallery_path)
        if item is None:
            return
        checker = get_single_link_checker(mw)
        self._wire_link_checker(checker)
        result = checker.check(item.db_id, gallery_path, 'file', host_name)
        if result == 'started':
            # Its outcome arrives later on the GUI thread (queued signals).
            self._link_check_label = display_name
        elif result == 'busy':
            self._show_status(BUSY_TEXT)
        elif result == 'no_imx_login':
            self._show_status(NO_IMX_LOGIN_TEXT)

    def _wire_link_checker(self, checker) -> None:
        """Connect the checker's outcome signals to status-bar messages, once."""
        if self._wired_link_checker is checker:
            return
        self._wired_link_checker = checker
        checker.refused.connect(self._on_link_check_refused)
        checker.finished.connect(self._on_link_check_finished)

    def _show_status(self, message: str) -> None:
        self._main_window.statusBar().showMessage(message, 5000)

    def _show_send_status(self, message: str, gallery_paths: List[str]) -> None:
        """A send's message: on the main window's status bar (the window may be closed) and, for
        each gallery, to that gallery's Properties window if one is open."""
        self._show_status(message)
        for path in gallery_paths:
            self.status_message.emit(path, message)

    def _on_link_check_refused(self, path: str, host_id: str, reason: str) -> None:
        label = self._link_check_label
        self._link_check_label = None
        message = check_outcome_message(label, refused=reason) if label else None
        if message:
            self._show_status(message)

    def _on_link_check_finished(self, path: str, summary: dict) -> None:
        label = self._link_check_label
        self._link_check_label = None
        message = check_outcome_message(label, summary=summary) if label else None
        if message:
            self._show_status(message)

    def _handle_missing_gallery_folder(self, gallery_path: str, host_name: str) -> Optional[str]:
        """Handle missing gallery folder - offer to relocate or remove.

        Args:
            gallery_path: Path to the missing gallery
            host_name: Name of the file host (for context in messages)

        Returns:
            New path if user relocated the gallery, None if cancelled/removed
        """
        from PyQt6.QtWidgets import QMessageBox, QFileDialog

        gallery_name = os.path.basename(gallery_path)
        old_parent = os.path.dirname(gallery_path)

        # Create dialog with options
        msg = QMessageBox(self._main_window)
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setWindowTitle("Gallery Folder Not Found")
        msg.setText(f"The gallery folder no longer exists:\n{gallery_path}")
        msg.setInformativeText("Would you like to locate it?")

        browse_btn = msg.addButton("Browse...", QMessageBox.ButtonRole.ActionRole)
        remove_btn = msg.addButton("Remove from Queue", QMessageBox.ButtonRole.DestructiveRole)
        msg.addButton(QMessageBox.StandardButton.Cancel)

        msg.exec()
        clicked = msg.clickedButton()

        if clicked == browse_btn:
            # Let user browse for new location
            new_path = QFileDialog.getExistingDirectory(
                self._main_window,
                f"Locate Gallery: {gallery_name}",
                os.path.dirname(old_parent) if os.path.exists(os.path.dirname(old_parent)) else "",
                QFileDialog.Option.ShowDirsOnly
            )

            if new_path and os.path.isdir(new_path):
                # Update database
                success = self._main_window.queue_manager.store.update_gallery_path(gallery_path, new_path)

                if success:
                    log(f"User relocated gallery: {gallery_path} -> {new_path}", level="info", category="file_hosts")
                    self._main_window.queue_manager.gallery_path_changed.emit(gallery_path, new_path)

                    # Rebuild table from queue since gallery path changed in DB
                    self._main_window._rebuild_path_mappings()
                    self._main_window._initialize_table_from_queue()

                    # Check for sibling galleries that might also need updating
                    self._check_sibling_galleries(old_parent, os.path.dirname(new_path), gallery_path)

                    return new_path
                else:
                    QMessageBox.warning(self._main_window, "Error", "Failed to update gallery path in database.")
                    return None

        elif clicked == remove_btn:
            # Remove gallery from queue
            try:
                self._main_window.queue_manager.remove_item(gallery_path)
                self._main_window._remove_gallery_from_table(gallery_path)
                log(f"User removed missing gallery from queue: {gallery_path}", level="info", category="file_hosts")
            except Exception as e:
                log(f"Error removing gallery: {e}", level="error", category="file_hosts")

        return None

    def _check_sibling_galleries(self, old_parent: str, new_parent: str, already_relocated: str):
        """Check if other galleries from the same parent folder need updating.

        Args:
            old_parent: Original parent folder
            new_parent: New parent folder where gallery was relocated
            already_relocated: Path that was just relocated (skip this one)
        """
        from PyQt6.QtWidgets import QMessageBox, QCheckBox, QVBoxLayout, QDialog, QDialogButtonBox, QLabel

        # Get all galleries that were in the same parent folder
        try:
            siblings = self._main_window.queue_manager.store.get_galleries_by_parent_folder(old_parent)
        except Exception as e:
            log(f"Error checking sibling galleries: {e}", level="error", category="ui")
            return

        # Filter to only those that are missing but exist in new location
        relocatable = []
        for gal in siblings:
            if gal['path'] == already_relocated:
                continue
            if os.path.isdir(gal['path']):
                continue  # Still exists, no need to relocate

            # Check if it exists under the new parent
            gallery_name = os.path.basename(gal['path'])
            potential_new_path = os.path.join(new_parent, gallery_name)
            if os.path.isdir(potential_new_path):
                relocatable.append({
                    'old_path': gal['path'],
                    'new_path': potential_new_path,
                    'name': gal['name'] or gallery_name
                })

        if not relocatable:
            return

        # Show dialog to update siblings
        dialog = QDialog(self._main_window)
        dialog.setWindowTitle("Update Related Galleries")
        layout = QVBoxLayout(dialog)

        layout.addWidget(QLabel(
            f"Found {len(relocatable)} other galleries from the same folder\n"
            f"that also exist in the new location.\n\n"
            f"Select which ones to update:"
        ))

        checkboxes = []
        for item in relocatable:
            cb = QCheckBox(f"{item['name']}")
            cb.setChecked(True)
            cb.setProperty("paths", (item['old_path'], item['new_path']))
            checkboxes.append(cb)
            layout.addWidget(cb)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            updated = 0
            for cb in checkboxes:
                if cb.isChecked():
                    old_path, new_path = cb.property("paths")
                    if self._main_window.queue_manager.store.update_gallery_path(old_path, new_path):
                        updated += 1
                        self._main_window.queue_manager.gallery_path_changed.emit(old_path, new_path)

            if updated > 0:
                log(f"Batch relocated {updated} sibling galleries", level="info", category="file_hosts")
                # Rebuild table from queue since gallery paths changed in DB
                self._main_window._rebuild_path_mappings()
                self._main_window._initialize_table_from_queue()

    def _on_file_hosts_manage_clicked(self, gallery_path: str):
        """Handle 'Manage' button click - show File Host Details Dialog"""
        log(f"File hosts manage clicked for {os.path.basename(gallery_path)}", level="debug", category="file_hosts")

        # TODO: Phase 6 - Implement File Host Details Dialog
        from PyQt6.QtWidgets import QMessageBox
        QMessageBox.information(
            self._main_window,
            "File Hosts",
            f"File Host Details Dialog will be implemented in Phase 6.\n\nGallery: {os.path.basename(gallery_path)}"
        )

    def _on_file_hosts_enabled_changed(self, _enabled_worker_ids: list):
        """Refresh all file host widgets when enabled hosts change."""
        from src.gui.widgets.gallery_table import GalleryTableWidget

        # Skip during startup - icons are created via normal widget creation
        if not self._main_window._file_host_startup_complete:
            return

        # Remove disabled workers from status widget
        self._main_window.worker_signal_handler._on_enabled_workers_changed(_enabled_worker_ids)

        # Get all gallery paths
        items = self._main_window.queue_manager.get_all_items()

        # Batch query for all file host uploads - fetch all in ONE query instead of per-row
        paths = [item.path for item in items]
        try:
            rows_by_path = self._main_window.queue_manager.store.get_file_host_uploads_for_paths(paths)
        except Exception as e:
            log(f"Failed to batch-load file host uploads: {e}", level="warning", category="file_hosts")
            rows_by_path = {}

        # Build map using original paths (keying by os.path.normpath to match batch query keys)
        file_host_uploads_map = {}
        for item in items:
            rows = rows_by_path.get(os.path.normpath(item.path), [])
            file_host_uploads_map[item.path] = {u['host_name']: u for u in rows}

        # Update all file host status table items for delegate rendering
        table = self._main_window.gallery_table.table
        for row in range(self._main_window.gallery_table.rowCount()):
            path = self._main_window.row_to_path.get(row)
            if path:
                hosts_item = table.item(row, GalleryTableWidget.COL_HOSTS_STATUS)
                if hosts_item:
                    host_uploads = file_host_uploads_map.get(path, {})
                    hosts_item.setData(Qt.ItemDataRole.UserRole + 1, host_uploads)
        # Force full table repaint
        table.viewport().update()

    def _on_file_host_icon_right_clicked(self, gallery_path: str, host_name: str, global_pos):
        """Show context menu on right-click of file host icon."""
        from PyQt6.QtWidgets import QMenu, QApplication
        from src.core.host_registry import get_display_name

        display_name = get_display_name(host_name)

        try:
            uploads = self._main_window.queue_manager.store.get_file_host_uploads(gallery_path)
            upload = next((u for u in uploads if u['host_name'] == host_name), None)
        except Exception:
            upload = None

        menu = QMenu(self._main_window)

        if upload and upload.get('download_url'):
            copy_action = menu.addAction("Copy Link")
            copy_action.triggered.connect(lambda: (
                QApplication.clipboard().setText(upload['download_url']),
                log(f"Copied {host_name} link to clipboard", level="info", category="file_hosts")
            ))

        check_action = menu.addAction("Check Online Status")
        check_action.triggered.connect(
            lambda: self._live_check_file_host(gallery_path, host_name, display_name))
        if not upload or upload.get('status') != 'completed':
            check_action.setEnabled(False)

        reupload_action = menu.addAction(f"Reupload to {display_name}")
        reupload_action.triggered.connect(
            lambda: self._queue_file_host_upload(gallery_path, host_name, display_name))

        menu.exec(global_pos)

    def _on_file_host_icon_double_clicked(self, gallery_path: str, host_name: str):
        """Same as a click: a double-click also delivers the click, so it can't mean "reupload"."""
        self._on_file_host_icon_clicked(gallery_path, host_name)

    def _handle_file_host_click(self, path: str, host_name: str) -> None:
        """Handle file host icon clicks from delegate.

        Args:
            path: Gallery path
            host_name: Name of the clicked host
        """
        # Delegate to existing handler
        self._on_file_host_icon_clicked(path, host_name)

    def _handle_action_button(self, path: str, action: str) -> None:
        """Handle action button clicks from delegate.

        Args:
            path: Gallery path
            action: Action to perform (start, stop, cancel, view, view_error)
        """
        if action == "start":
            self._main_window.start_single_item(path)
        elif action == "stop":
            self._main_window.gallery_queue_controller.stop_gallery(path)
        elif action == "cancel":
            self._main_window.gallery_queue_controller.cancel_gallery(path)
        elif action == "view":
            self._main_window.view_bbcode_files(path)
        elif action == "view_error":
            self._main_window._show_error_details(path)
