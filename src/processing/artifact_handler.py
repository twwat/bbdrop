#!/usr/bin/env python3
"""Artifact handling for gallery completion processing and BBCode regeneration.

This module provides classes for managing gallery artifacts (BBCode, JSON, HTML files)
after upload completion and for regenerating BBCode when templates change.

Classes:
    CompletionWorker: Background thread for post-upload artifact processing
    ArtifactHandler: Manager for BBCode regeneration and artifact operations

Thread Safety:
    CompletionWorker runs in a separate QThread to avoid blocking the GUI.
    Uses Queue for thread-safe task submission from main thread.
"""

import os
import json
import queue
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from datetime import datetime

from PyQt6.QtCore import QThread, QTimer, pyqtSignal, QObject
from PyQt6.QtWidgets import QMessageBox

from src.utils.logger import log


# When a file host completion arrives, regen is deferred by this window; any
# later completion for the same gallery replaces the pending timer so a burst
# of sibling completions (e.g. K2S family dedup hits settling near-simultaneously)
# collapses into a single regen with the final link set.
AUTO_REGEN_DEBOUNCE_MS = 2000


class CompletionWorker(QThread):
    """Background worker thread for post-upload gallery processing.

    Handles time-intensive tasks after gallery upload completes to avoid blocking
    the main GUI thread. Processes items from a queue sequentially.

    Tasks Performed:
        - BBCode file generation from templates
        - Gallery artifact saving (HTML, JSON, BBCode files)
        - Unnamed gallery tracking for auto-rename feature
        - Central storage coordination

    Signals:
        completion_processed(str): Emitted when processing finishes (gallery path)
        log_message(str): Emitted to send log messages to main thread

    Thread Safety:
        Uses Queue.Queue for thread-safe task submission from main thread.
        All heavy I/O and file operations run in this background thread.

    Example:
        >>> worker = CompletionWorker(parent=self)
        >>> worker.completion_processed.connect(self.on_completion_done)
        >>> worker.start()
        >>> worker.process_completion(path, results, gui_parent)
    """

    # Signals
    completion_processed = pyqtSignal(str)  # path - signals when completion processing is done
    log_message = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.completion_queue = Queue()
        self.running = True

    def stop(self):
        self.running = False
        self.completion_queue.put(None)  # Signal to exit

    def process_completion(self, path: str, results: dict, gui_parent):
        """Queue a gallery completion for background processing.

        Args:
            path: Absolute filesystem path to the gallery folder
            results: Upload results dict containing:
                - gallery_id: IMX.to gallery ID
                - gallery_name: Gallery display name
                - images: List of uploaded image data with BBCode
                - failed_details: List of (filename, error) tuples
                - total_size: Total bytes uploaded
                - avg_width/height: Image dimension statistics
            gui_parent: Reference to BBDropGUI for queue_manager access

        Note:
            This method returns immediately; actual processing happens in background thread.
        """
        # Read UI settings on GUI thread to avoid widget access from worker thread
        ui_settings = {}
        try:
            from src.gui.thumbnail_size_combo import selected_thumbnail_size_id
            ui_settings['thumbnail_size'] = selected_thumbnail_size_id(gui_parent.thumbnail_size_combo)
            ui_settings['thumbnail_format'] = gui_parent.thumbnail_format_combo.currentIndex() + 1
        except Exception:
            # If reading fails, worker will use safe defaults
            pass

        self.completion_queue.put((path, results, gui_parent, ui_settings))

    def run(self):
        """Process completions in background thread"""
        while self.running:
            try:
                item = self.completion_queue.get(timeout=1.0)
                if item is None:  # Exit signal
                    break

                path, results, gui_parent, ui_settings = item
                self._process_completion_background(path, results, gui_parent, ui_settings)
                self.completion_processed.emit(path)

            except queue.Empty:
                continue
            except Exception as e:
                log(f"Completion processing error: {e}", level="error", category="fileio")

    def _process_completion_background(self, path: str, results: dict, gui_parent, ui_settings: dict = None):
        """Do the heavy completion processing in background thread"""
        if ui_settings is None:
            ui_settings = {}
        try:
            # Create gallery files with new naming format
            gallery_id = results.get('gallery_id', '')
            gallery_name = results.get('gallery_name', os.path.basename(path))

            if not gallery_name:
                return

            # Only track for renaming if gallery is actually unnamed (skip for video items without gallery_id)
            try:
                from src.storage.gallery_management import save_unnamed_gallery, get_unnamed_galleries, check_gallery_renamed
                # Check if gallery is already renamed
                is_renamed = check_gallery_renamed(gallery_id) if gallery_id else True
                if not is_renamed:
                    # Check if already in unnamed tracking
                    existing_unnamed = get_unnamed_galleries()  # Returns Dict[str, str]
                    if gallery_id not in existing_unnamed:
                        save_unnamed_gallery(gallery_id, gallery_name)
                        log(f"Tracking gallery for auto-rename: {gallery_name}", level="debug", category="renaming")
            except Exception as e:
                log(f"Error tracking gallery for rename: {e}", level="error", category="renaming")
                raise

            # Use cached template functions to avoid blocking import
            getattr(self, '_generate_bbcode_from_template', lambda *args, **kwargs: "")

            # Prepare template data (include successes; failed shown separately)
            all_images_bbcode = ""
            for image_data in results.get('images', []):
                all_images_bbcode += (image_data.get('bbcode') or '') + "  "
            failed_details = results.get('failed_details', [])
            if failed_details:
                failed_summary_lines = [f"[b]Failed ({len(failed_details)}):[/b]"]
                for fname, reason in failed_details[:20]:
                    failed_summary_lines.append(f"- {fname}: {reason}")
                if len(failed_details) > 20:
                    failed_summary_lines.append(f"... and {len(failed_details) - 20} more")
                "\n" + "\n".join(failed_summary_lines)

            # Calculate statistics (always, not only when failures exist)
            queue_item = gui_parent.queue_manager.get_item(path)
            total_size = results.get('total_size', 0) or (queue_item.total_size if queue_item and getattr(queue_item, 'total_size', 0) else 0)
            try:
                format_binary_size = getattr(self, '_format_binary_size', lambda size, precision=2: f"{size} B" if size else "")
                format_binary_size(total_size, precision=1)
            except Exception:
                pass
            # Get most common extension from uploaded images
            extensions = []
            for image_data in results.get('images', []):
                if 'image_url' in image_data:
                    url = image_data['image_url']
                    if '.' in url:
                        ext = url.split('.')[-1].upper()
                        if ext in ['JPG', 'PNG', 'GIF', 'BMP', 'WEBP']:
                            extensions.append(ext)
            max(set(extensions), key=extensions.count) if extensions else "JPG"

            # Get template name and custom fields from the item
            item = gui_parent.queue_manager.get_item(path)
            template_name = item.template_name if item else "default"

            # Prepare custom fields dict
            custom_fields = {
                'custom1': item.custom1 if item else '',
                'custom2': item.custom2 if item else '',
                'custom3': item.custom3 if item else '',
                'custom4': item.custom4 if item else '',
                'ext1': item.ext1 if item else '',
                'ext2': item.ext2 if item else '',
                'ext3': item.ext3 if item else '',
                'ext4': item.ext4 if item else ''
            }

            # Use centralized save_gallery_artifacts function
            try:
                from src.utils.templates import save_gallery_artifacts
                from src.utils.paths import load_user_defaults
                written = save_gallery_artifacts(
                    folder_path=path,
                    results={
                        **results,
                        'started_at': (
                            datetime.fromtimestamp(queue_item.start_time).strftime('%Y-%m-%d %H:%M:%S')
                            if queue_item and getattr(queue_item, 'start_time', None)
                            else None
                        ),
                        'thumbnail_size': ui_settings.get('thumbnail_size', 1),
                        'thumbnail_format': ui_settings.get('thumbnail_format', 1),
                        'parallel_batch_size': load_user_defaults().get('parallel_batch_size', 4),
                    },
                    template_name=template_name,
                    custom_fields=custom_fields,
                    image_host_id=(getattr(item, 'image_host_id', '') or '') if item else '',
                )
                try:
                    parts = []
                    if written.get('central'):
                        parts.append(f"central: {os.path.dirname(list(written['central'].values())[0])}")
                    if written.get('uploaded'):
                        parts.append(f"folder: {os.path.dirname(list(written['uploaded'].values())[0])}")
                    if parts:
                        log(f"Saved gallery files to {', '.join(parts)}", category="fileio", level="debug")
                except Exception as e:
                    log(f"Error logging artifact paths: {e}", level="error", category="fileio")
            except Exception as e:
                log(f"Artifact save error: {e}", level="error", category="fileio")

        except Exception as e:
            log(f"Background completion processing error: {e}", level="error", category="fileio")


class ArtifactHandler(QObject):
    """Manager for BBCode regeneration and artifact operations.

    This class provides methods for regenerating BBCode files for completed galleries,
    either individually or in batch. It handles loading gallery data from JSON artifacts
    and regenerating output files with updated templates.

    Attributes:
        _queue_manager: QueueManager for gallery item lookup
        _db_id_to_path: Mapping from database row IDs to gallery filesystem paths
        _parent_widget: Optional parent widget for dialog parenting

    Example:
        >>> handler = ArtifactHandler(queue_manager, db_id_to_path, parent_widget=window)
        >>> handler.regenerate_bbcode_for_gallery(gallery_path, force=True)
    """

    def __init__(self, queue_manager, db_id_to_path: dict, parent_widget=None):
        """Initialize the artifact handler.

        Args:
            queue_manager: QueueManager instance for gallery item lookup
            db_id_to_path: Dict mapping database IDs to gallery paths
            parent_widget: Optional parent widget for QMessageBox dialogs
        """
        super().__init__()
        self._queue_manager = queue_manager
        self._db_id_to_path = db_id_to_path
        self._parent_widget = parent_widget
        self._pending_regen_timers: dict[int, QTimer] = {}
        # Auto-regen does JSON reads + artifact writes (the .uploaded/ copy
        # may live on a network share), so it must not run on the GUI
        # thread — completion bursts were freezing the UI for seconds.
        # A single worker also serializes regens, matching the previous
        # one-at-a-time event-loop behavior.
        self._regen_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='bbcode-regen'
        )
        removed = getattr(queue_manager, 'galleries_removed', None)
        if removed is not None:
            removed.connect(self._forget_galleries)

    def _forget_galleries(self, db_ids: list) -> None:
        """Removed galleries: drop their lookups and any pending BBCode regeneration."""
        for db_id in db_ids:
            self._db_id_to_path.pop(db_id, None)
            timer = self._pending_regen_timers.pop(db_id, None)
            if timer is not None:
                timer.stop()
                timer.deleteLater()

    def regenerate_bbcode_for_gallery(self, gallery_path: str, force: bool = False):
        """Regenerate BBCode for a gallery using its current template.

        Args:
            gallery_path: Absolute path to the gallery folder
            force: If True, regenerate even if auto-regeneration is disabled
        """
        # Check if auto-regeneration is enabled (unless forced)
        if not force and not self.should_auto_regenerate_bbcode(gallery_path):
            return

        # Get the current template for this gallery
        item = self._queue_manager.get_item(gallery_path)
        if item and item.template_name:
            template_name = item.template_name
        else:
            # Fall back to default template
            template_name = "default"

        # Call the existing regeneration method
        self.regenerate_gallery_bbcode(gallery_path, template_name)

    def regenerate_bbcode_for_gallery_multi(self, paths):
        """Regenerate BBCode for multiple completed galleries using their current templates.

        Args:
            paths: List of gallery paths to regenerate
        """
        success_count = 0
        error_count = 0

        for path in paths:
            try:
                item = self._queue_manager.get_item(path)
                if not item or item.status != "completed":
                    continue

                # Get template for this gallery
                template_name = item.template_name if item.template_name else "default"

                # Call the existing regeneration method
                self.regenerate_gallery_bbcode(path, template_name)
                success_count += 1

            except Exception as e:
                error_count += 1
                log(f"Error regenerating BBCode for {path}: {e}", category="fileio", level="warning")

        # Show summary message
        if success_count > 0 or error_count > 0:
            if error_count == 0:
                QMessageBox.information(self._parent_widget, "Success", f"Regenerated BBCode for {success_count} galleries.")
            else:
                QMessageBox.warning(self._parent_widget, "Partial Failure", f"Regenerated {success_count}, failed {error_count}")
        else:
            QMessageBox.information(self._parent_widget, "No Action", "No completed galleries found to regenerate.")

    def regenerate_gallery_bbcode(self, gallery_path, new_template):
        """Regenerate BBCode for an uploaded gallery using its JSON artifact.

        Args:
            gallery_path: Absolute path to the gallery folder
            new_template: Name of the template to use for regeneration

        Raises:
            Exception: If gallery not found, no JSON artifact, or regeneration fails
        """
        from src.utils.templates import save_gallery_artifacts

        # Get gallery info
        item = self._queue_manager.get_item(gallery_path)
        if not item:
            raise Exception("Gallery not found in database")

        # Resolve the canonical JSON artifact. resolve_gallery_json handles
        # both the post-v19 {name}_{id}.json shape and the legacy duplicated
        # {name}_{name}.json shape, and renames legacy files to canonical
        # while it's at it (along with the sibling _bbcode.txt).
        from src.utils.artifact_finder import (
            resolve_gallery_json, find_gallery_json_by_id,
        )

        gallery_id = getattr(item, 'gallery_id', None) or ""
        if not gallery_id:
            try:
                from src.storage.database import QueueStore
                gallery_id = QueueStore().get_gallery_id(gallery_path)
            except Exception:
                gallery_id = ""

        gallery_name = item.name or os.path.basename(gallery_path)
        json_path = resolve_gallery_json(gallery_path, gallery_name, gallery_id)
        if not json_path:
            # Last-resort glob in case the row's name has shifted since save.
            json_path = find_gallery_json_by_id(gallery_id, gallery_path) if gallery_id else None
        if not json_path:
            log(
                f"No JSON artifact file found for gallery '{gallery_name}' "
                f"(id={gallery_id})",
                level="warning", category="artifact",
            )
            return

        # Load JSON data
        with open(json_path, 'r', encoding='utf-8') as f:
            json_data = json.load(f)

        stats = json_data.get('stats', {})
        settings = json_data.get('settings', {})
        dimension_keys = ('avg_width', 'avg_height', 'max_width', 'max_height',
                          'min_width', 'min_height')
        dimensions = {key: stats.get(key, 0) for key in dimension_keys}
        # Older uploads wrote 0x0 into the JSON; the gallery record may know better.
        if not (dimensions['avg_width'] and dimensions['avg_height']):
            if getattr(item, 'avg_width', 0) and getattr(item, 'avg_height', 0):
                dimensions = {key: getattr(item, key, 0) or 0 for key in dimension_keys}
            else:
                log(f"No stored dimensions for '{item.name}', BBCode will measure the folder",
                    level="debug", category="fileio")

        # Reuse existing save_gallery_artifacts function with the new template.
        # It will handle BBCode generation, file saving, and JSON updates.
        # Use the current gallery name and gallery_id from the database — the
        # in-memory item reflects post-v19 migration state, while the JSON
        # may carry a stale legacy synth id from before the migration.
        current_gallery_name = item.name if item.name else json_data['meta']['gallery_name']
        results = {
            'gallery_id': gallery_id or json_data['meta'].get('gallery_id', ''),
            'gallery_name': current_gallery_name,
            # Preserve gallery_url so #galleryLink# survives regeneration.
            # Prefer the DB-backed item value; fall back to the JSON meta.
            'gallery_url': (
                getattr(item, 'gallery_url', '')
                or json_data['meta'].get('gallery_url', '')
            ),
            'images': json_data.get('images', []),
            'total_images': stats.get('total_images', 0),
            'total_size': stats.get('total_size', 0),
            'successful_count': stats.get('successful_count', 0),
            'failed_count': stats.get('failed_count', 0),
            'failed_details': [(img.get('filename', ''), 'Previous failure') for img in json_data.get('failures', [])],
            **dimensions,
            # Upload-time stats and settings are only recorded once, at upload;
            # carry them over so regeneration doesn't reset them.
            'upload_time': stats.get('upload_time', 0),
            'uploaded_size': stats.get('uploaded_size', 0),
            'transfer_speed': (stats.get('transfer_speed_mb_s', 0) or 0) * 1024 * 1024,
            'started_at': json_data['meta'].get('started_at'),
            'thumbnail_size': settings.get('thumbnail_size'),
            'thumbnail_format': settings.get('thumbnail_format'),
            'parallel_batch_size': settings.get('parallel_batch_size'),
            # Preserve video fields so Video template renders correctly on regeneration
            'media_type': json_data['meta'].get('media_type', 'image'),
            'video_metadata': json_data.get('video_metadata') or {},
            'video_details_template': json_data.get('settings', {}).get('video_details_template', ''),
            # Preserve cover_result so the cover BBCode survives regeneration
            # (triggered automatically on every file-host upload completion).
            # Prefer the in-memory item's cover_result (sourced from the
            # galleries.cover_result column, which is only written when a
            # cover upload actually succeeded) over the JSON copy. JSON
            # cover_result can be stale on rows that were regen'd before
            # this fix landed — those JSONs got rewritten with cover_result
            # = [], even though the DB still has the real cover.
            'cover_result': (
                getattr(item, 'cover_result', None)
                or json_data.get('cover_result', [])
                or []
            ),
        }

        # Prepare custom fields dict from the item
        custom_fields = {
            'custom1': getattr(item, 'custom1', ''),
            'custom2': getattr(item, 'custom2', ''),
            'custom3': getattr(item, 'custom3', ''),
            'custom4': getattr(item, 'custom4', ''),
            'ext1': getattr(item, 'ext1', ''),
            'ext2': getattr(item, 'ext2', ''),
            'ext3': getattr(item, 'ext3', ''),
            'ext4': getattr(item, 'ext4', '')
        }

        # Use existing save_gallery_artifacts function to regenerate with new template
        save_gallery_artifacts(
            folder_path=gallery_path,
            results=results,
            template_name=new_template,
            custom_fields=custom_fields,
            # The record names its host: the item's, else the one already in the file
            image_host_id=(
                getattr(item, 'image_host_id', '')
                or json_data['meta'].get('image_host', '')
                or ''
            ),
        )

        # Notify forum-posting hub so any tracked forum_post can be stale-flagged
        db_id = getattr(item, 'db_id', None)
        if db_id:
            try:
                from src.utils.forum_signals import emit_manual_rerender
                emit_manual_rerender(int(db_id))
            except Exception as e:
                log(f"forum: manual_rerender emit failed: {e}",
                    level="warning", category="forum")

    def should_auto_regenerate_bbcode(self, path: str) -> bool:
        """Check if BBCode should be auto-regenerated for a gallery.

        Args:
            path: Gallery path to check

        Returns:
            True if auto-regeneration is enabled and gallery is completed
        """
        # Check if auto-regeneration is enabled
        from src.utils.paths import load_user_defaults
        defaults = load_user_defaults()
        if not defaults.get('auto_regenerate_bbcode', True):
            return False

        # Check if gallery is completed
        item = self._queue_manager.get_item(path)
        if not item or item.status != "completed":
            return False

        return True

    def auto_regenerate_for_db_id(self, db_id: int, gallery_path: str = ""):
        """Schedule debounced artifact regen for gallery by ID.

        A burst of file host completions for the same gallery (K2S family
        dedup hits settling together, etc.) produces only one regen with
        the fully-settled link set. Manual single-host completions still
        regen — they just land after the debounce window.

        Prefer passing gallery_path (from the worker signal); resolving
        db_id against item.db_id (the database's own number) is the fallback.

        Must be called from the GUI thread (QTimer requires it).
        """
        if gallery_path:
            self._db_id_to_path[db_id] = gallery_path
        delay_ms = self._get_regen_debounce_ms()
        existing = self._pending_regen_timers.pop(db_id, None)
        if existing is not None:
            existing.stop()
            existing.deleteLater()

        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._run_auto_regen(db_id, gallery_path))
        self._pending_regen_timers[db_id] = timer
        timer.start(delay_ms)

    def shutdown(self):
        """Stop and clear any pending debounced regen timers.

        Called from the shutdown path so a pending timer can't fire
        during teardown and touch a half-dismantled queue manager.
        """
        for timer in self._pending_regen_timers.values():
            timer.stop()
            timer.deleteLater()
        self._pending_regen_timers.clear()
        self._regen_executor.shutdown(wait=False, cancel_futures=True)

    def _run_auto_regen(self, db_id: int, gallery_path: str = ""):
        """Hand the deferred regen to the background executor.

        Runs on the GUI thread (QTimer); the actual regen work is file
        I/O heavy and must happen off-thread.
        """
        timer = self._pending_regen_timers.pop(db_id, None)
        if timer is not None:
            timer.deleteLater()
        try:
            self._regen_executor.submit(self._auto_regen_background, db_id, gallery_path)
        except RuntimeError:
            # Executor already shut down — app is tearing down, skip.
            pass

    def _auto_regen_background(self, db_id: int, gallery_path: str = ""):
        """Regenerate artifacts for the gallery (worker thread).

        gallery_path from the worker signal is authoritative; db_id
        resolution against item.db_id is a legacy fallback only.
        """
        try:
            path = gallery_path or self._db_id_to_path.get(db_id)
            if not path:
                for item in self._queue_manager.get_all_items():
                    if item.db_id == db_id:
                        path = item.path
                        self._db_id_to_path[db_id] = path
                        break
            if not path:
                log(f"Auto-regen skipped: no gallery path for #{db_id}",
                    level="warning", category="artifact")
                return
            if self.should_auto_regenerate_bbcode(path):
                self.regenerate_bbcode_for_gallery(path, force=False)
        except Exception as e:
            log(f"Auto-regen failed for #{db_id}: {e}",
                level="warning", category="artifact")

    def _get_regen_debounce_ms(self) -> int:
        """Read the debounce window from the [Advanced] INI section."""
        try:
            from src.utils.paths import read_config
            config = read_config()
            raw = config.get('Advanced', 'artifacts/regen_debounce_ms', fallback=None)
            if raw is not None:
                value = int(str(raw).strip())
                if value >= 0:
                    return value
        except Exception:
            pass
        return AUTO_REGEN_DEBOUNCE_MS
