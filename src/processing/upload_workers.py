#!/usr/bin/env python3
"""
Upload worker threads for bbdrop
Handles gallery uploads and completion tracking in background threads
"""

import os
import time
import threading
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

from PyQt6.QtCore import QThread, pyqtSignal, QMutex, QSettings

from src.utils.templates import save_gallery_artifacts
from src.network.image_host_factory import create_image_host_client
from src.utils.logger import log
from src.utils.log_entry import FAIL, START, WARN, entry, item_ref, short_reason
from src.core.host_registry import get_display_name
from src.core.constants import QUEUE_STATE_UPLOAD_FAILED
from src.utils.file_sort import explorer_sort
from src.utils.format_utils import format_binary_size
from src.storage.queue_manager import GalleryQueueItem
from src.core.engine import (
    UploadEngine, AtomicCounter, COVER_THUMBNAIL_SIZE, cover_result_from_response,
    complete_image_record,
)
from src.core.image_host_config import get_image_host_setting, get_image_host_config_manager, is_image_host_enabled, get_enabled_hosts
from src.processing.hooks_executor import execute_gallery_hooks

# Import RenameWorker at module level for testing
try:
    from src.processing.rename_worker import RenameWorker
except ImportError:
    RenameWorker = None  # type: ignore[misc,assignment]  # Will be handled gracefully in __init__

# Stub for generate_bbcode_from_results (for testing - doesn't exist in bbdrop)
# Tests will patch this, real code imports locally
generate_bbcode_from_results = None


def _norm_cover_path(path: str) -> str:
    """Spelling-independent form of a cover path (case, slashes, '..')."""
    return os.path.normcase(os.path.normpath(path))


def resolve_cover_host(item: GalleryQueueItem, settings_host: str) -> str:
    """Host that uploads this item's covers: item, then the settings default, then the gallery host."""
    return item.cover_host_id or settings_host or item.image_host_id or "imx"


def current_cover_results(item: GalleryQueueItem) -> List[Dict[str, Any]]:
    """The item's stored cover results that belong to its current cover paths.

    "Set cover" changes ``cover_source_path`` without touching ``cover_result``, so a
    result for a replaced cover must not be merged, re-attached or posted as ``#cover#``.
    """
    current = {_norm_cover_path(p) for p in (item.cover_source_path or '').split(';') if p.strip()}
    return [
        r for r in (item.cover_result or [])
        if r.get('source_path') and _norm_cover_path(r['source_path']) in current
    ]


def imx_cover_plan(item: GalleryQueueItem, cover_host: str,
                   cover_gallery_setting: str) -> Tuple[List[str], Optional[str]]:
    """Covers the engine should upload for an IMX gallery, and the dedicated cover gallery.

    Only an IMX gallery whose covers also go to IMX qualifies: the engine has no host gate,
    so this is the one place that decides. Paths come back unchanged and in order, minus
    any that already have a successful result from an earlier run (resume).
    """
    if item.image_host_id != 'imx' or cover_host != 'imx' or not item.cover_source_path:
        return [], None
    paths = [p for p in item.cover_source_path.split(';') if p.strip()]
    done = {
        _norm_cover_path(r['source_path'])
        for r in (item.cover_result or [])
        if r.get('status') == 'success' and r.get('source_path')
    }
    todo = [p for p in paths if _norm_cover_path(p) not in done]
    return todo, (cover_gallery_setting or None)


def cover_status_from_results(results: List[Dict[str, Any]]) -> str:
    """'completed' when every cover succeeded, 'partial' when some did, else 'failed'."""
    successes = sum(1 for r in results if r.get('status') == 'success')
    if not results or successes == 0:
        return "failed"
    return "completed" if successes == len(results) else "partial"


def merge_cover_results(previous: Optional[List[Dict[str, Any]]],
                        new: List[Dict[str, Any]],
                        order: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Earlier successes plus this run's results; a new entry replaces the same source path.

    With ``order`` (the item's cover paths) the merged list follows that order, so a cover
    retried on resume keeps its place in the BBCode; unlisted entries go last.
    """
    replaced = {_norm_cover_path(r['source_path']) for r in new if r.get('source_path')}
    merged = [
        r for r in (previous or [])
        if r.get('status') == 'success' and _norm_cover_path(r.get('source_path') or '') not in replaced
    ] + list(new)
    if order:
        position = {_norm_cover_path(p): i for i, p in enumerate(order)}
        merged.sort(key=lambda r: position.get(_norm_cover_path(r.get('source_path') or ''), len(position)))
    return merged


class UploadWorker(QThread):
    """Worker thread for uploading galleries"""

    # Signals for communication with GUI
    progress_updated = pyqtSignal(str, int, int, int, str)  # path, completed, total, progress%, current_image
    gallery_started = pyqtSignal(str, int)  # path, total_images
    gallery_completed = pyqtSignal(str, dict)  # path, results
    gallery_failed = pyqtSignal(str, str)  # path, error_message
    gallery_exists = pyqtSignal(str, list)  # gallery_name, existing_files
    gallery_renamed = pyqtSignal(str)  # gallery_id
    ext_fields_updated = pyqtSignal(str, dict)  # path, ext_fields dict (for hook results)
    log_message = pyqtSignal(str)
    queue_stats = pyqtSignal(dict)  # aggregate status stats for GUI updates
    bandwidth_updated = pyqtSignal(float)  # Instantaneous KB/s from pycurl progress callbacks

    def __init__(self, queue_manager, peak_bandwidth_callback=None):
        """Initialize upload worker with queue manager

        Args:
            queue_manager: QueueManager instance for queue operations
            peak_bandwidth_callback: Optional callable returning peak bandwidth in KB/s.
                Injected by the GUI layer to decouple from BandwidthManager.
        """
        super().__init__()
        self.queue_manager = queue_manager
        self._peak_bandwidth_callback = peak_bandwidth_callback
        self.uploader = None
        self.running = True
        self.current_item = None
        self._soft_stop_requested_for = None
        self.auto_rename_enabled = True
        self._stats_last_emit = 0.0

        # Bandwidth tracking counters
        self.global_byte_counter = AtomicCounter()  # Persistent across ALL galleries (Speed box)
        self.current_gallery_counter: Optional[AtomicCounter] = None  # Per-gallery running average

        # Bandwidth calculation state - initialize to current counter to avoid initial spike
        self._bw_last_bytes = self.global_byte_counter.get()
        self._bw_last_time = time.time()
        self._bw_last_emit = 0.0

        # Initialize RenameWorker support
        self.rename_worker = None
        self._rename_worker_available = (RenameWorker is not None)

        # Track the started-hook thread for synchronization at artifact save
        self._started_hook_thread = None


    def stop(self):
        """Stop the worker thread"""
        self.running = False
        # Cleanup RenameWorker
        if hasattr(self, 'rename_worker') and self.rename_worker:
            try:
                self.rename_worker.stop()
            except Exception as e:
                log(f"Error stopping RenameWorker: {e}", level="error", category="renaming")
        self.wait()

    def request_soft_stop_current(self):
        """Request to stop the current item after in-flight uploads finish"""
        if self.current_item:
            self._soft_stop_requested_for = self.current_item.path

    def run(self):
        """Main worker thread loop"""
        try:
            # Initialize uploader and perform initial login
            self._initialize_uploader()

            # Main processing loop
            while self.running:
                # Get next item from queue
                item = self.queue_manager.get_next_item()

                if item is None:
                    # No items to process, emit stats and wait
                    self._emit_queue_stats()
                    time.sleep(0.1)
                    continue

                # Process items based on status
                if item.status == "queued":
                    # Check disk space before starting upload
                    if hasattr(self, 'disk_monitor') and self.disk_monitor and not self.disk_monitor.can_start_upload():
                        log("Upload paused: insufficient disk space",
                            level="warning", category="uploads")
                        self.queue_manager.update_item_status(item.path, "queued")
                        time.sleep(5)  # Wait before retrying
                        continue

                    self.current_item = item
                    self.upload_gallery(item)
                elif item.status == "paused":
                    # Skip paused items
                    self._emit_queue_stats()
                    time.sleep(0.1)
                else:
                    # Unexpected status, skip
                    self._emit_queue_stats()
                    time.sleep(0.1)

        except Exception:
            import traceback
            error_trace = traceback.format_exc()
            log(f"CRITICAL: Worker thread crashed: {error_trace}", level="critical", category="uploads")
            # Also print directly to ensure it's visible
            print(f"\n{'='*70}\nWORKER THREAD CRASH:\n{error_trace}\n{'='*70}\n", flush=True)

    @staticmethod
    def _host_display(host_id: Optional[str]) -> str:
        """The image host's display name for log lines (IMX.to, TurboImageHost, …)."""
        return get_display_name(host_id) if host_id else "Image host"

    def _log_gallery_failed(self, item: GalleryQueueItem, host_id: Optional[str], reason: str,
                            details=()) -> None:
        """The one ✗ line for a gallery that failed to upload."""
        log(entry(FAIL, item_ref(item), who=self._host_display(host_id),
                  note=reason, details=details), level="error", category="uploads")

    def _initialize_uploader(self, host_id: str = "imx"):
        """Initialize uploader with API-only mode and separate RenameWorker"""
        # Stop old RenameWorker before creating new one (prevent thread leak)
        if hasattr(self, 'rename_worker') and self.rename_worker is not None:
            try:
                self.rename_worker.stop()
                log("Stopped previous RenameWorker before host switch", level="debug", category="renaming")
            except Exception as e:
                log(f"Error stopping previous RenameWorker: {e}", level="warning", category="renaming")
            self.rename_worker = None

        # Resolve proxy for this image host (matches FileHostWorker pattern)
        proxy = None
        try:
            from src.proxy.resolver import ProxyResolver
            from src.proxy.models import ProxyContext
            resolver = ProxyResolver()
            context = ProxyContext(
                category="image_hosts",
                service_id=host_id,
                operation="upload",
            )
            proxy = resolver.resolve(context)
            if proxy:
                log(f"Resolved proxy for {host_id}: {proxy.host}:{proxy.port}",
                    level="debug", category="network")
        except Exception as e:
            log(f"Proxy resolution failed for {host_id}, using direct: {e}",
                level="warning", category="network")

        # Initialize uploader using factory pattern for multi-host support
        self.uploader = create_image_host_client(host_id, proxy=proxy)
        if hasattr(self.uploader, 'worker_thread'):
            self.uploader.worker_thread = self
        self._current_host_id = host_id

        # RenameWorker is IMX-specific — only create for IMX
        if host_id == 'imx' and self._rename_worker_available and RenameWorker is not None:
            try:
                self.rename_worker = RenameWorker()
                log("RenameWorker initialized", category="renaming", level="debug")
            except Exception as e:
                log(f"Failed to initialize RenameWorker: {e}", level="error", category="renaming")
                self.rename_worker = None
        else:
            self.rename_worker = None

        log(f"UploadWorker: initialized for host '{host_id}'", level="debug", category="auth")


    def upload_gallery(self, item: GalleryQueueItem):
        """Upload a single gallery"""
        # Start bandwidth polling thread for real-time updates
        import threading
        
        stop_polling = threading.Event()

        def poll_bandwidth():
            """Background thread that polls byte counter and emits bandwidth updates"""
            poll_last_bytes = self.global_byte_counter.get()  # Start from current cumulative value
            poll_last_time = time.time()

            while not stop_polling.is_set():
                time.sleep(0.2)  # Poll every 200ms

                try:
                    current_bytes = self.global_byte_counter.get()
                    current_time = time.time()

                    if current_bytes > poll_last_bytes:
                        time_diff = current_time - poll_last_time
                        if time_diff > 0:
                            instant_kbps = ((current_bytes - poll_last_bytes) / time_diff) / 1024.0
                            self.bandwidth_updated.emit(instant_kbps)
                            poll_last_bytes = current_bytes
                            poll_last_time = current_time
                except Exception:
                    pass

        polling_thread = threading.Thread(target=poll_bandwidth, daemon=True, name="BandwidthPoller")
        polling_thread.start()

        try:
            # Take the gallery only if it is still queued: Pause All may have reset it
            # to Ready after get_next_item. A resumed gallery is already "uploading".
            # Done before any host / login checks so a reset gallery is never failed by them.
            if not self.queue_manager.update_item_status(item.path, "uploading", only_if="queued"):
                current = self.queue_manager.get_item(item.path)
                if current is None:
                    skip_note = "skipped \u2014 removed from the queue before it started"
                elif getattr(current, 'status', None) != "uploading":
                    status_text = str(getattr(current, 'status', '')).replace('_', ' ').capitalize()
                    skip_note = f"skipped \u2014 set back to {status_text} before it started"
                else:
                    skip_note = None
                if skip_note:
                    log(entry(WARN, item_ref(item), who="Queue", note=skip_note),
                        category="uploads", level="info")
                    return

            # Determine which host to use for this item
            host_id = getattr(item, 'image_host_id', None)
            if not host_id:
                # No host set — use first enabled host
                enabled = get_enabled_hosts()
                host_id = next(iter(enabled)) if enabled else None
                if host_id:
                    item.image_host_id = host_id
                    log(f"No image host set, using '{host_id}'",
                        level="info", category="uploads")

            if not host_id:
                error_msg = "No image hosts are enabled. Enable one in Settings > Image Hosts."
                item.error_message = error_msg
                self._log_gallery_failed(item, None, "no image hosts enabled", [("Error", error_msg)])
                self.queue_manager.mark_upload_failed(item.path, error_msg)
                self.gallery_failed.emit(item.path, error_msg)
                return

            # If the item's host is disabled, fall back to any enabled host
            if not is_image_host_enabled(host_id):
                enabled = get_enabled_hosts()
                if enabled:
                    fallback_id = next(iter(enabled))
                    log(f"Host '{host_id}' is disabled, using '{fallback_id}' instead",
                        level="info", category="uploads")
                    host_id = fallback_id
                    item.image_host_id = fallback_id
                else:
                    error_msg = "No image hosts are enabled. Enable one in Settings > Image Hosts."
                    item.error_message = error_msg
                    self._log_gallery_failed(item, host_id, "no image hosts enabled", [("Error", error_msg)])
                    self.queue_manager.mark_upload_failed(item.path, error_msg)
                    self.gallery_failed.emit(item.path, error_msg)
                    return

            if not hasattr(self, '_current_host_id') or self._current_host_id != host_id:
                self._initialize_uploader(host_id)

            # Check if host requires credentials that aren't configured
            if self.uploader and not getattr(self.uploader, '_has_credentials', True):
                from src.core.image_host_config import get_image_host_config_manager
                config_mgr = get_image_host_config_manager()
                host_cfg = config_mgr.get_host(host_id)
                host_name = host_cfg.name if host_cfg else host_id
                if host_cfg and host_cfg.requires_auth:
                    error_msg = (
                        f"{host_name} requires credentials to upload. "
                        f"Set up your API key or login in Settings > Image Hosts."
                    )
                    item.error_message = error_msg
                    self._log_gallery_failed(item, host_id, "no credentials set", [("Error", error_msg)])
                    self.queue_manager.mark_upload_failed(item.path, error_msg)
                    self.gallery_failed.emit(item.path, error_msg)
                    return

            # Check for soft-stop request BEFORE clearing
            soft_stop_requested = getattr(self, '_soft_stop_requested_for', None) == item.path

            # Clear previous soft-stop request
            self._soft_stop_requested_for = None

            # Create per-gallery counter for running average
            self.current_gallery_counter = AtomicCounter()

            log(entry(START, item_ref(item), who=self._host_display(host_id), details=[
                    ("Images", item.total_images or None),
                    ("Size", format_binary_size(item.total_size, precision=2) if item.total_size else None)]),
                category="uploads", level="info")

            item.start_time = time.time()

            # Execute "started" hook in background
            def run_started_hook():
                try:
                    ext_fields = execute_gallery_hooks(
                        event_type='started',
                        gallery_path=item.path,
                        gallery_name=item.name,
                        tab_name=item.tab_name,
                        image_count=item.total_images or 0,
                        cover_path=item.cover_source_path or '',
                    )
                    # Update ext fields if hook returned any
                    if ext_fields:
                        # Handle cover from hook output before generic field update
                        self._apply_cover_from_hook(item, ext_fields)
                        # Set ext1-4 fields on item (skip cover keys)
                        for key, value in ext_fields.items():
                            if key not in ('cover_path', 'cover_url'):
                                setattr(item, key, value)
                        self.queue_manager._schedule_debounced_save([item.path])
                        log(f"Updated ext fields from started hook: {ext_fields}", level="info", category="hooks")
                        # Emit signal to update GUI
                        self.ext_fields_updated.emit(item.path, ext_fields)
                except Exception as e:
                    log(f"Error executing started hook: {e}", level="error", category="hooks")

            self._started_hook_thread = threading.Thread(target=run_started_hook, daemon=True)
            self._started_hook_thread.start()

            # Emit start signal
            self.gallery_started.emit(item.path, item.total_images or 0)
            self._emit_queue_stats(force=True)

            # Check for early soft stop request (using saved value from before clearing)
            if soft_stop_requested:
                self.queue_manager.update_item_status(item.path, "incomplete")
                return

            # Branch on media type
            if getattr(item, 'media_type', 'image') == 'video':
                results = self._upload_video_gallery(item, host_id)
            else:
                # Get per-host upload settings (3-tier fallback: INI -> JSON -> hardcoded)
                thumbnail_size = get_image_host_setting(host_id, 'thumbnail_size', 'int')
                thumbnail_format = get_image_host_setting(host_id, 'thumbnail_format', 'int')
                max_retries = get_image_host_setting(host_id, 'max_retries', 'int')
                parallel_batch_size = get_image_host_setting(host_id, 'parallel_batch_size', 'int')
                # Pass the item directly for precalculated dimensions (engine uses getattr on it)
                if item.scan_complete and (item.avg_width or item.avg_height):
                    log(f"Using precalculated dimensions for {item.name}: {item.avg_width}x{item.avg_height}", level="debug", category="uploads")

                # Run upload engine directly with any ImageHostClient (host-agnostic)
                results = self._run_upload_engine(
                    item, thumbnail_size, thumbnail_format,
                    max_retries, parallel_batch_size,
                )

            # Handle paused state
            if item.status == "paused":
                log(f"Upload paused: {item.name}", level="info", category="uploads")
                return

            # Store observed peak speed on item for metrics recording
            try:
                if self._peak_bandwidth_callback:
                    item.observed_peak_kbps = self._peak_bandwidth_callback()
                else:
                    item.observed_peak_kbps = None
            except Exception:
                item.observed_peak_kbps = None

            # Process results
            self._process_upload_results(item, results)

        except FileNotFoundError:
            error_msg = f"Gallery folder not found: {item.path}\nThe folder may have been moved or deleted."
            self._log_gallery_failed(item, host_id, "folder not found",
                                     [("Folder", item.path), ("Error", error_msg)])
            item.error_message = error_msg
            self.queue_manager.mark_upload_failed(item.path, error_msg)
            self.gallery_failed.emit(item.path, error_msg)
        except Exception as e:
            import traceback
            error_msg = str(e)
            error_trace = traceback.format_exc()
            self._log_gallery_failed(item, host_id, short_reason(error_msg),
                                     [("Error", error_msg), ("Traceback", error_trace)])

            # Record metrics for failed upload with dynamic host name
            from src.utils.metrics_store import get_metrics_store
            metrics_store = get_metrics_store()
            if metrics_store and item.start_time:
                transfer_time = time.time() - item.start_time
                metrics_store.record_transfer(
                    host_name=host_id,
                    bytes_uploaded=0,
                    transfer_time=transfer_time,
                    success=False,
                    observed_peak_kbps=None
                )

            item.error_message = error_msg
            self.queue_manager.mark_upload_failed(item.path, error_msg)
            self.gallery_failed.emit(item.path, error_msg)
        finally:
            # Stop bandwidth polling thread
            stop_polling.set()
            polling_thread.join(timeout=0.5)

            # Clear gallery counter
            self.current_gallery_counter = None

    def _apply_cover_from_hook(self, item: GalleryQueueItem, ext_fields: Dict[str, str]) -> None:
        """Set cover_source_path from hook output if no cover is already set.

        Handles two keys from the hook JSON result:
        - ``cover_path``: local file path used directly
        - ``cover_url``: remote URL downloaded to a temp file

        Manual / auto-detected covers take priority -- an existing
        ``cover_source_path`` is never overwritten.
        """
        if item.cover_source_path:
            return

        cover_path = ext_fields.get('cover_path')
        if cover_path:
            if os.path.isfile(cover_path):
                item.cover_source_path = cover_path
                log(f"Cover set from hook: {cover_path}", level="info", category="cover")
            else:
                log(f"Cover path from hook does not exist: {cover_path}", level="warning", category="cover")
            return

        cover_url = ext_fields.get('cover_url')
        if cover_url:
            import tempfile
            import requests
            try:
                resp = requests.get(cover_url, timeout=30)
                resp.raise_for_status()
                # Derive file extension from URL (strip query string first)
                suffix = os.path.splitext(cover_url.split('?')[0])[1] or '.jpg'
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, prefix='cover_') as tmp:
                    tmp.write(resp.content)
                    item.cover_source_path = tmp.name
                log(f"Downloaded cover from hook URL: {cover_url}", level="info", category="cover")
            except Exception as e:
                log(f"Failed to download cover from hook URL: {e}", level="warning", category="cover")

    def _upload_video_gallery(self, item: GalleryQueueItem, host_id: str) -> dict:
        """Process a video item: generate screenshot sheet and upload it.

        Uses VideoStrategy to generate a composite screenshot sheet from the
        video file, then uploads that single image to the configured image host.

        Returns a results dict compatible with ``_process_upload_results``.
        """
        from src.core.media_strategy import create_media_strategy

        strategy = create_media_strategy("video")
        video_settings = self._get_video_settings()

        # Reuse scan-time screenshot sheet if available (avoid regenerating)
        scan_sheet = getattr(item, 'screenshot_sheet_path', '')
        if scan_sheet and os.path.isfile(scan_sheet):
            sheet_path = scan_sheet
            log(f"Reusing scan-time screenshot sheet for {item.name}: {sheet_path}",
                level="info", category="uploads")
            # Ensure video metadata is populated (set during scan)
            if not item.video_metadata:
                from src.processing.video_scanner import VideoScanner
                meta = VideoScanner().scan(item.path)
                if meta:
                    item.video_metadata = meta
        else:
            # No scan-time sheet — generate one now
            self.progress_updated.emit(item.path, 0, 1, 0, "Generating screenshot sheet...")

            sheet_result = strategy.generate_primary_content(item, video_settings)
            if sheet_result['status'] == 'error':
                error_msg = sheet_result.get('error', 'Screenshot sheet generation failed')
                self._log_gallery_failed(item, host_id, short_reason(error_msg),
                                         [("Error", f"Video processing failed: {error_msg}")])
                self.queue_manager.mark_upload_failed(item.path, error_msg)
                self.gallery_failed.emit(item.path, error_msg)
                return {}

            # Store video metadata on the item
            if sheet_result.get('metadata'):
                item.video_metadata = sheet_result['metadata']

            sheet_path = sheet_result['screenshot_sheet_path']
            log(f"Screenshot sheet generated for {item.name}: {sheet_path}",
                level="info", category="uploads")

        # Upload the screenshot sheet to the image host
        self.progress_updated.emit(item.path, 0, 1, 0, "Uploading screenshot sheet...")

        thumbnail_size = get_image_host_setting(host_id, 'thumbnail_size', 'int')
        thumbnail_format = get_image_host_setting(host_id, 'thumbnail_format', 'int')

        try:
            response = self.uploader.upload_image(
                sheet_path,
                gallery_id=None,
                thumbnail_size=thumbnail_size,
                thumbnail_format=thumbnail_format,
            )
        except Exception as e:
            error_msg = f"Screenshot sheet upload failed: {e}"
            self._log_gallery_failed(item, host_id, short_reason(str(e)), [("Error", error_msg)])
            self.queue_manager.mark_upload_failed(item.path, error_msg)
            self.gallery_failed.emit(item.path, error_msg)
            return {}

        if not response or response.get('status') != 'success':
            error_msg = (response or {}).get('error', 'Screenshot sheet upload failed')
            self._log_gallery_failed(item, host_id, short_reason(error_msg),
                                     [("Error", f"Screenshot sheet upload failed: {error_msg}")])
            self.queue_manager.mark_upload_failed(item.path, error_msg)
            self.gallery_failed.emit(item.path, error_msg)
            return {}

        data = response.get('data', {})

        # For hosts that require fetch_batch_results (Turbo, Pixhost)
        if not data.get('bbcode') and hasattr(self.uploader, 'fetch_batch_results'):
            try:
                batch = self.uploader.fetch_batch_results()
                if batch:
                    for img in batch.get('images', []):
                        data['bbcode'] = img.get('bbcode', '') or data.get('bbcode', '')
                        data['image_url'] = img.get('image_url', '') or data.get('image_url', '')
                        data['thumb_url'] = img.get('thumb_url', '') or data.get('thumb_url', '')
            except Exception as e:
                log(f"fetch_batch_results failed for video sheet: {e}",
                    level="warning", category="uploads")

        self.progress_updated.emit(item.path, 1, 1, 100, "Screenshot sheet uploaded")

        # Build results dict in the same shape as _run_upload_engine returns
        meta = item.video_metadata or {}
        try:
            upload_time = (time.time() - float(item.start_time)) if item.start_time else 0
        except (TypeError, ValueError):
            upload_time = 0
        try:
            started_at = (
                datetime.fromtimestamp(float(item.start_time)).strftime('%Y-%m-%d %H:%M:%S')
                if item.start_time else None
            )
        except (TypeError, ValueError, OverflowError, OSError):
            started_at = None

        # The sheet is a real uploaded image: its record carries size in pixels,
        # file size and upload time like any other image's
        sheet_image = {
            'original_filename': os.path.basename(sheet_path),
            'image_url': data.get('image_url', ''),
            'thumb_url': data.get('thumb_url', ''),
            'bbcode': data.get('bbcode', ''),
        }
        complete_image_record(sheet_image, sheet_path, stamp_upload_time=True)

        results = {
            'successful_count': 1,
            'failed_count': 0,
            'total_images': 1,
            'gallery_id': data.get('gallery_id', ''),
            'gallery_name': item.name,
            'gallery_url': data.get('gallery_url', ''),
            'images': [sheet_image],
            'screenshot_sheet_path': sheet_path,
            'media_type': 'video',
            'video_details_template': video_settings.get('video_details_template', ''),
            'video_metadata': meta,
            'upload_time': upload_time,
            'total_size': meta.get('filesize', 0),
            'avg_width': meta.get('width', 0),
            'avg_height': meta.get('height', 0),
            'max_width': meta.get('width', 0),
            'max_height': meta.get('height', 0),
            'min_width': meta.get('width', 0),
            'min_height': meta.get('height', 0),
            'thumbnail_size': thumbnail_size,
            'thumbnail_format': thumbnail_format,
            'started_at': started_at,
        }

        # Track uploaded bytes
        try:
            sheet_size = os.path.getsize(sheet_path)
            item.uploaded_bytes = (item.uploaded_bytes or 0) + sheet_size
            results['uploaded_size'] = sheet_size
        except OSError:
            pass

        return results

    def _get_video_settings(self) -> dict:
        """Read video processing settings from QSettings."""
        settings = QSettings("BBDropUploader", "BBDropGUI")
        settings.beginGroup("Video")
        result = {
            'rows': settings.value("grid_rows", 5, int),
            'cols': settings.value("grid_cols", 4, int),
            'thumb_width': settings.value("thumb_width", 320, int),
            'border_spacing': settings.value("border_spacing", 4, int),
            'show_timestamps': settings.value("show_timestamps", True, bool),
            'show_ms': settings.value("show_ms", False, bool),
            'show_frame_number': settings.value("show_frame_number", False, bool),
            'ts_font_size': settings.value("ts_font_size", 12, int),
            'header_font_size': settings.value("header_font_size", 14, int),
            'font_family': settings.value("font_family", "monospace"),
            'font_color': settings.value("font_color", "#ffffff"),
            'bg_color': settings.value("bg_color", "#000000"),
            'output_format': settings.value("output_format", "PNG"),
            'image_overlay_template': settings.value("image_overlay_template", ""),
            'video_details_template': settings.value("video_details_template", ""),
        }
        settings.endGroup()
        return result

    def _upload_cover(self, item: GalleryQueueItem, gallery_id: str = "") -> Optional[list]:
        """Upload detected cover photo(s) using the configured host and settings.

        Returns a list of per-cover result dicts:
            [{status: 'success', bbcode, image_url, thumb_url, source_path}, ...]
            [{status: 'failed', error, source_path}, ...]
        Returns None if no covers to upload.

        For an IMX gallery with IMX covers the engine has already uploaded the ones that
        were known when the gallery pass started; this uploads only the rest (a cover set
        by the started hook or by "Set cover" while the gallery was uploading).
        """
        # The started hook may still be setting the cover path; settle it before reading
        self._join_started_hook()

        if not item.cover_source_path:
            return None

        paths = [p for p in item.cover_source_path.split(';') if p.strip()]
        if not paths:
            return None

        try:
            settings = QSettings("BBDropUploader", "BBDropGUI")
            cover_host_id = resolve_cover_host(item, settings.value('cover/host_id', '', type=str))

            cover_gallery_setting = get_image_host_setting(cover_host_id, 'cover_gallery', 'str') or ""
            if cover_gallery_setting:
                cover_gallery_id = cover_gallery_setting
            elif cover_host_id == item.image_host_id:
                cover_gallery_id = gallery_id
            else:
                cover_gallery_id = ""
            cover_thumbnail_format = get_image_host_setting(cover_host_id, 'cover_thumbnail_format', 'int') or 2
            cover_thumbnail_size = get_image_host_setting(cover_host_id, 'cover_thumbnail_size', 'int') or 600

            if (item.image_host_id == "imx" and cover_host_id == "imx"
                    and getattr(item, 'media_type', 'image') != 'video'):
                # The engine handled every cover known at the start of the gallery pass
                # (video items never go through the engine, so they fall through)
                return self._upload_late_imx_covers(item, cover_gallery_id, cover_thumbnail_format)

            item.cover_status = "uploading"
            results = []

            if cover_host_id == "imx":
                # IMX cover on a gallery hosted elsewhere: IMX API, 600 px size
                cover_client = create_image_host_client(cover_host_id)
                for path in paths:
                    try:
                        results.append(self._imx_cover_via_api(
                            cover_client, path, cover_gallery_id, cover_thumbnail_format))
                    except Exception as e:
                        results.append({'status': 'failed', 'error': str(e), 'source_path': path})

            elif cover_host_id == "pixhost":
                # Pixhost: dual-image composite for first 2, then individual for extras
                cover_client = create_image_host_client(cover_host_id)
                try:
                    if len(paths) >= 2:
                        res = cover_client.upload_cover(paths[0], gallery_id=cover_gallery_id, image_path_right=paths[1])
                    else:
                        res = cover_client.upload_cover(paths[0], gallery_id=cover_gallery_id)
                    if res:
                        results.append({**res, 'source_path': paths[0]})
                    else:
                        results.append({'status': 'failed', 'error': 'Upload returned None', 'source_path': paths[0]})
                except Exception as e:
                    results.append({'status': 'failed', 'error': str(e), 'source_path': paths[0]})
                # Upload any extras (3rd, 4th, etc.) individually
                for path in paths[2:]:
                    try:
                        res = cover_client.upload_cover(path, gallery_id=cover_gallery_id)
                        if res:
                            results.append({**res, 'source_path': path})
                        else:
                            results.append({'status': 'failed', 'error': 'Upload returned None', 'source_path': path})
                    except Exception as e:
                        results.append({'status': 'failed', 'error': str(e), 'source_path': path})

            else:
                # Generic host: use upload_cover if available, else upload_image
                cover_client = create_image_host_client(cover_host_id)

                for path in paths:
                    try:
                        if hasattr(cover_client, 'upload_cover'):
                            res = cover_client.upload_cover(path, gallery_id=cover_gallery_id)
                            if res:
                                results.append({**res, 'source_path': path})
                            else:
                                results.append({'status': 'failed', 'error': 'Upload returned None', 'source_path': path})
                        else:
                            normalized = cover_client.upload_image(
                                path,
                                gallery_id=cover_gallery_id if cover_gallery_id else None,
                                thumbnail_size=cover_thumbnail_size,
                            )
                            if normalized and normalized.get('status') == 'success':
                                data = normalized.get('data', {})
                                bbcode = data.get('bbcode') or ''
                                image_url = data.get('image_url') or ''
                                thumb_url = data.get('thumb_url') or ''

                                # Hosts like Turbo return no URLs per-image;
                                # the real data comes from fetch_batch_results().
                                if not bbcode and hasattr(cover_client, 'fetch_batch_results'):
                                    try:
                                        batch = cover_client.fetch_batch_results()
                                        if batch:
                                            for img in batch.get('images', []):
                                                bbcode = img.get('bbcode', '') or bbcode
                                                image_url = img.get('image_url', '') or image_url
                                                thumb_url = img.get('thumb_url', '') or thumb_url
                                    except Exception:
                                        pass

                                results.append({
                                    'status': 'success',
                                    'bbcode': bbcode,
                                    'image_url': image_url,
                                    'thumb_url': thumb_url,
                                    'source_path': path,
                                })
                            else:
                                error = (normalized or {}).get('error', 'Upload failed')
                                results.append({'status': 'failed', 'error': error, 'source_path': path})
                    except Exception as e:
                        results.append({'status': 'failed', 'error': str(e), 'source_path': path})

            # Store results on item
            item.cover_result = results

            # Determine cover_status from results
            successes = sum(1 for r in results if r.get('status') == 'success')
            item.cover_status = cover_status_from_results(results)
            if not results:
                log(f"Cover photo upload failed for {item.name}: no results", level="warning", category="cover")
            elif item.cover_status == "completed":
                log(f"Cover photo(s) uploaded for {item.name} ({successes} images)", level="info", category="cover")
            elif item.cover_status == "partial":
                log(f"Cover photo(s) partially uploaded for {item.name} ({successes}/{len(results)})", level="warning", category="cover")
            else:
                log(f"All cover photo uploads failed for {item.name}", level="error", category="cover")

            return results if results else None

        except Exception as e:
            log(f"Cover upload error for {item.name}: {e}", level="error", category="cover")
            item.cover_status = "failed"
            return None

    def _join_started_hook(self) -> None:
        """Wait (bounded) for the started-hook thread so ext fields and the cover path are settled."""
        t = getattr(self, '_started_hook_thread', None)
        if t is not None and t.is_alive():
            t.join(timeout=30)  # Bounded timeout prevents hung hook from deadlocking worker

    def _upload_late_imx_covers(self, item: GalleryQueueItem, cover_gallery_id: str,
                                thumbnail_format: int) -> Optional[list]:
        """Upload IMX covers the engine never saw; return all of the item's cover results, or None.

        A cover the engine already tried (uploaded, failed, or skipped by a stop) is left
        alone: failures are retried on the next run, not straight after the engine gave up.
        """
        attempted = {_norm_cover_path(r['source_path']) for r in current_cover_results(item)}
        paths, _ = imx_cover_plan(item, 'imx', '')
        todo = [p for p in paths if _norm_cover_path(p) not in attempted]
        if not todo:
            return None
        log(f"Uploading {len(todo)} cover(s) added during the upload of {item.name}",
            level="info", category="cover")
        client = create_image_host_client('imx')
        new = []
        for path in todo:
            try:
                new.append(self._imx_cover_via_api(client, path, cover_gallery_id, thumbnail_format))
            except Exception as e:
                new.append({'status': 'failed', 'error': str(e), 'source_path': path})
        self._store_cover_results(item, new, persist=True)
        return item.cover_result

    @staticmethod
    def _imx_cover_via_api(client, path: str, gallery_id: str, thumbnail_format: int) -> Dict[str, Any]:
        """Upload one cover to IMX through its API at the 600 px size (ID 5).

        Used for galleries hosted elsewhere; IMX galleries get their covers from the engine.
        """
        return cover_result_from_response(
            client.upload_image(
                path,
                gallery_id=gallery_id or None,
                thumbnail_size=COVER_THUMBNAIL_SIZE,
                thumbnail_format=thumbnail_format,
            ),
            path,
        )

    def _process_upload_results(self, item: GalleryQueueItem, results: Optional[Dict[str, Any]]):
        """Process upload results and update item status"""
        if not results:
            # Handle failed upload
            if self._soft_stop_requested_for == item.path:
                self.queue_manager.update_item_status(item.path, "incomplete")
                item.status = "incomplete"
                log(f"Marked incomplete: {item.name}", level="info", category="uploads")
            elif item.status == QUEUE_STATE_UPLOAD_FAILED:
                # Already failed, logged and reported with its real reason
                # (e.g. the video path); don't overwrite it or report it twice
                pass
            else:
                self._log_gallery_failed(item, getattr(item, 'image_host_id', None), "upload failed")
                self.queue_manager.mark_upload_failed(item.path, "Upload failed")
                self.gallery_failed.emit(item.path, "Upload failed")

            self._emit_queue_stats(force=True)
            return

        # Update item with results
        item.end_time = time.time()
        item.gallery_url = results.get('gallery_url', '')
        item.gallery_id = results.get('gallery_id', '')

        # Record metrics for successful upload with dynamic host name
        from src.utils.metrics_store import get_metrics_store
        metrics_store = get_metrics_store()
        if metrics_store and item.start_time:
            _host_id = getattr(item, 'image_host_id', 'imx') or 'imx'
            transfer_time = item.end_time - item.start_time
            metrics_store.record_transfer(
                host_name=_host_id,
                bytes_uploaded=item.uploaded_bytes or 0,
                transfer_time=transfer_time,
                success=True,
                observed_peak_kbps=getattr(item, 'observed_peak_kbps', None),
                files_count=results.get('successful_count', 1)
            )

        # Check for incomplete upload due to soft stop
        if (self._soft_stop_requested_for == item.path and
            results.get('successful_count', 0) < (item.total_images or 0)):
            self.queue_manager.update_item_status(item.path, "incomplete")
            item.status = "incomplete"
            log(f"Marked incomplete: {item.name}", level="info", category="uploads")
            return

        # Upload cover photo if configured (after gallery exists)
        cover_res = self._upload_cover(item, gallery_id=results.get('gallery_id', ''))
        
        # Inject cover result into results dict for BBCode/Artifacts
        if cover_res:
            results['cover_result'] = cover_res

        # Save artifacts (always save even on partial failure to allow partial BBCode)
        artifact_paths = self._save_artifacts_for_result(item, results)

        # Determine final status
        failed_count = results.get('failed_count', 0)
        successful_count = results.get('successful_count', 0)
        total_images = results.get('total_images', 0)

        if failed_count and successful_count > 0:
            # Partial failure - some images uploaded successfully but others failed
            failed_files = results.get('failed_details', [])
            self.queue_manager.mark_upload_failed(item.path, f"Partial upload failure: {failed_count} images failed", failed_files)
        elif successful_count < total_images and not failed_count:
            # Incomplete (e.g. stopped)
            self.queue_manager.update_item_status(item.path, "incomplete")
        elif successful_count == 0 and total_images > 0:
             # Total failure
             self.queue_manager.mark_upload_failed(item.path, "Upload failed")
        else:
            # Complete success (including cover)
            self.queue_manager.update_item_status(item.path, "completed")

        # Execute "completed" hook in background (if any successes)
        if results.get('successful_count', 0) > 0:
            def run_completed_hook():
                try:
                    # Get artifact paths
                    json_path = ''
                    bbcode_path = ''
                    if artifact_paths:
                        # Try uploaded location first, then central
                        if 'uploaded' in artifact_paths:
                            json_path = artifact_paths['uploaded'].get('json', '')
                            bbcode_path = artifact_paths['uploaded'].get('bbcode', '')
                        elif 'central' in artifact_paths:
                            json_path = artifact_paths['central'].get('json', '')
                            bbcode_path = artifact_paths['central'].get('bbcode', '')

                    ext_fields = execute_gallery_hooks(
                        event_type='completed',
                        gallery_path=item.path,
                        gallery_name=item.name,
                        tab_name=item.tab_name,
                        image_count=results.get('successful_count', 0),
                        gallery_id=results.get('gallery_id', ''),
                        json_path=json_path,
                        bbcode_path=bbcode_path,
                        zip_path='',  # ZIP support not implemented yet
                        cover_path=item.cover_source_path or '',
                        cover_url=next(
                            (r.get('image_url', '') for r in (item.cover_result or []) if r.get('status') == 'success'),
                            ''
                        ),
                    )
                    # Update ext fields if hook returned any
                    if ext_fields:
                        # Handle cover from hook output before generic field update
                        self._apply_cover_from_hook(item, ext_fields)
                        # Set ext1-4 fields on item (skip cover keys)
                        for key, value in ext_fields.items():
                            if key not in ('cover_path', 'cover_url'):
                                setattr(item, key, value)
                        self.queue_manager._schedule_debounced_save([item.path])
                        log(f"Updated ext fields from completed hook: {ext_fields}", level="info", category="hooks")
                        # Emit signal to update GUI
                        self.ext_fields_updated.emit(item.path, ext_fields)
                except Exception as e:
                    log(f"Error executing completed hook: {e}", level="error", category="hooks")

            threading.Thread(target=run_completed_hook, daemon=True).start()

        # Notify GUI
        self.gallery_completed.emit(item.path, results)
        # Forum-posting hub: lets ForumController auto-post or stale-mark
        if item.db_id is not None:
            try:
                from src.utils.forum_signals import bbcode_regenerated_signal_hub
                bbcode_regenerated_signal_hub.bbcode_regenerated.emit(
                    item.db_id, "upload",
                )
            except Exception as e:
                log(
                    f"forum: bbcode_regenerated emit failed: {e}",
                    level="warning", category="forum",
                )
        self._emit_queue_stats(force=True)

    def _save_artifacts_for_result(self, item: GalleryQueueItem, results: dict):
        """Save gallery artifacts (BBCode, JSON) in worker thread. Returns artifact paths dict."""
        try:
            # Join the started-hook thread if it exists and is still running
            # This ensures ext1-4 are settled before we read them below
            self._join_started_hook()

            # Build custom fields dict including ext1-4
            custom_fields = {
                'custom1': item.custom1,
                'custom2': item.custom2,
                'custom3': item.custom3,
                'custom4': item.custom4,
                'ext1': item.ext1,
                'ext2': item.ext2,
                'ext3': item.ext3,
                'ext4': item.ext4,
            }
            written = save_gallery_artifacts(
                folder_path=item.path,
                results=results,
                template_name=item.template_name or "default",
                custom_fields=custom_fields,
                cover_bbcode="\n".join(
                    r['bbcode'] for r in (item.cover_result or [])
                    if r.get('status') == 'success' and r.get('bbcode')
                ),
                image_host_id=item.image_host_id or '',
            )
            # Artifact save successful, no need to log details here
            return written
        except Exception as e:
            log(f"Artifact save error: {e}", level="error", category="fileio")
            return {}

    def _emit_queue_stats(self, force: bool = False):
        """Emit queue statistics if needed"""
        now = time.time()
        if force or (now - self._stats_last_emit) > 1.0:
            try:
                stats = self.queue_manager.get_queue_stats()
                self.queue_stats.emit(stats)
                self._stats_last_emit = now
            except Exception:
                pass

    def _emit_current_bandwidth(self):
        """Calculate and emit current bandwidth from byte counter deltas"""
        try:
            current_time = time.time()
            current_bytes = self.global_byte_counter.get()

            # Throttle emissions to every 200ms minimum
            if (current_time - self._bw_last_emit) < 0.2:
                return

            # Calculate instantaneous bandwidth
            time_diff = current_time - self._bw_last_time
            if time_diff > 0:
                bytes_diff = current_bytes - self._bw_last_bytes
                if bytes_diff > 0:
                    instant_kbps = (bytes_diff / time_diff) / 1024.0
                    self.bandwidth_updated.emit(instant_kbps)
                    self._bw_last_emit = current_time

            # Update tracking
            self._bw_last_bytes = current_bytes
            self._bw_last_time = current_time
        except Exception:
            pass

    def _restore_resume_state(self, item: GalleryQueueItem) -> None:
        """Reload already-uploaded images from the DB when resuming after a restart.

        The gallery loaders leave uploaded_files empty (for speed) but restore
        gallery_id, so without this a resumed gallery re-uploads every image
        into the existing host gallery.

        Deliberately does NOT consult item.uploaded_images: UploadWorker.run
        emits gallery_started before this runs, and the GUI's
        on_gallery_started handler resets uploaded_images to 0 on this same
        shared item in response to that signal. Gating on it races the GUI
        thread and usually loses, skipping the restore. The DB rows (and
        gallery_id) are the source of truth instead; a full reset clears both.
        """
        if item.uploaded_files or not item.gallery_id:
            return
        try:
            rows = self.queue_manager.store.get_uploaded_images(item.path)
        except Exception as e:
            log(f"Could not load resume state for {item.path}: {e}",
                level="warning", category="uploads")
            return
        if not rows:
            return
        item.uploaded_files = {fname for fname, _ in rows}
        item.uploaded_images_data = list(rows)
        log(f"Resuming '{item.name}': {len(rows)} image(s) already uploaded",
            level="info", category="uploads")

    def _run_upload_engine(self, item: GalleryQueueItem, thumbnail_size: int,
                           thumbnail_format: int, max_retries: int,
                           parallel_batch_size: int) -> dict:
        """Run UploadEngine directly with any ImageHostClient.

        Replaces the previous uploader.upload_folder() call so that hosts
        without their own upload_folder (e.g. TurboImageHostClient) work
        through the same pipeline.
        """
        folder_path = item.path

        # Resume support
        self._restore_resume_state(item)
        already_uploaded = set(getattr(item, 'uploaded_files', set()))
        existing_gallery_id = (
            item.gallery_id
            if hasattr(item, 'gallery_id') and item.gallery_id
            else None
        )

        # Create engine
        engine = UploadEngine(
            self.uploader,
            self.rename_worker,
            global_byte_counter=self.global_byte_counter,
            gallery_byte_counter=self.current_gallery_counter,
            worker_thread=self,
        )

        # -- callbacks ---------------------------------------------------------
        def on_progress(completed: int, total: int, percent: int, current_image: str):
            self.progress_updated.emit(folder_path, completed, total, percent, current_image)
            try:
                self._emit_current_bandwidth()
            except Exception:
                pass

        def should_soft_stop() -> bool:
            if self.current_item and self.current_item.path == folder_path:
                return getattr(self, '_soft_stop_requested_for', None) == folder_path
            return False

        def on_image_uploaded(fname: str, data: dict, size_bytes: int):
            if self.current_item and self.current_item.path == folder_path:
                try:
                    self.current_item.uploaded_files.add(fname)
                    self.current_item.uploaded_images_data.append((fname, data))
                    self.current_item.uploaded_bytes += int(size_bytes or 0)
                except Exception as e:
                    log(f"Failed to track uploaded image {fname}: {e}",
                        level="error", category="uploads")

        # -- cover exclusion ---------------------------------------------------
        # When cover files are set and "also upload as gallery image" is off,
        # exclude them from the normal gallery upload.
        exclude_covers = []
        if item.cover_source_path:
            settings = QSettings("BBDropUploader", "BBDropGUI")
            exclude_from_gallery = settings.value(
                'cover/exclude_from_gallery', False, type=bool)
            if exclude_from_gallery:
                exclude_covers = [os.path.basename(p) for p in item.cover_source_path.split(';') if p.strip()]

        def on_cover_uploaded(res: dict):
            # Store each cover as it lands: a kill during the images must not
            # make the next start upload the same covers again.
            self._store_cover_results(item, [res], persist=True)

        # -- IMX covers --------------------------------------------------------
        # The engine uploads them first, inside the gallery pass. imx_cover_plan is the
        # only host gate: Turbo/Pixhost galleries and non-IMX cover hosts get nothing.
        imx_covers: List[str] = []
        imx_cover_gallery: Optional[str] = None
        cover_thumbnail_format = 2
        imx_cover_host = False
        if item.cover_source_path:
            cover_host = resolve_cover_host(
                item, QSettings("BBDropUploader", "BBDropGUI").value('cover/host_id', '', type=str))
            imx_cover_host = item.image_host_id == 'imx' and cover_host == 'imx'
            if imx_cover_host:
                # Drop results for covers that were replaced since the last run
                item.cover_result = current_cover_results(item) or None
                imx_covers, imx_cover_gallery = imx_cover_plan(
                    item, cover_host, get_image_host_setting('imx', 'cover_gallery', 'str') or "")
                cover_thumbnail_format = get_image_host_setting('imx', 'cover_thumbnail_format', 'int') or 2

        # -- run ---------------------------------------------------------------
        results = engine.run(
            folder_path=folder_path,
            gallery_name=item.name,
            gallery_number=item.db_id,
            thumbnail_size=thumbnail_size,
            thumbnail_format=thumbnail_format,
            max_retries=max_retries,
            parallel_batch_size=parallel_batch_size,
            template_name=item.template_name,
            already_uploaded=already_uploaded,
            existing_gallery_id=existing_gallery_id,
            precalculated_dimensions=item,
            exclude_cover_files=exclude_covers if exclude_covers else None,
            cover_files=imx_covers or None,
            cover_thumbnail_format=cover_thumbnail_format,
            cover_gallery_id=imx_cover_gallery,
            on_progress=on_progress,
            should_soft_stop=should_soft_stop,
            on_image_uploaded=on_image_uploaded,
            on_cover_uploaded=on_cover_uploaded,
        )

        # Keep the stored cover results: this run's, merged with earlier successes.
        # Idempotent: the callback already merged each one as it arrived.
        if 'cover_result' in results:
            self._store_cover_results(item, results['cover_result'], persist=False)

        # Merge results from this run with previously uploaded images (resume)
        results = self._merge_resume_results(item, results, folder_path)

        # A resumed gallery whose covers all succeeded earlier asks the engine for none;
        # its results must still carry them or the BBCode loses #cover#.
        if imx_cover_host and item.cover_result:
            results = dict(results)
            results['cover_result'] = item.cover_result
        return results

    def _store_cover_results(self, item: GalleryQueueItem, new: list, persist: bool) -> None:
        """Merge ``new`` cover results into the item and refresh its cover status.

        With ``persist`` the two cover columns are written straight to the database. The
        queue's normal save skips items in the transient uploading state, and a gallery
        row mid-upload is not worth a full upsert, so this is a targeted update.
        """
        item.cover_result = merge_cover_results(
            current_cover_results(item), new,
            order=[p for p in (item.cover_source_path or '').split(';') if p.strip()])
        item.cover_status = cover_status_from_results(item.cover_result)
        if persist:
            try:
                self.queue_manager.store.set_cover_result(item.path, item.cover_status, item.cover_result)
            except Exception as e:
                log(f"Could not save cover result for {item.path}: {e}", level="warning", category="cover")

    def _merge_resume_results(self, item: GalleryQueueItem,
                              results: dict, folder_path: str) -> dict:
        """Combine images from the current run with previous partial runs.

        Needed for resume support: when a gallery was partially uploaded,
        paused, then resumed, this merges all images into the correct
        (Explorer-sorted) order.
        """
        try:
            if not (self.current_item and self.current_item.path == folder_path):
                return results

            image_extensions = ('.jpg', '.jpeg', '.png', '.gif')

            all_image_files = explorer_sort([
                f for f in os.listdir(folder_path)
                if f.lower().endswith(image_extensions)
                and os.path.isfile(os.path.join(folder_path, f))
            ])
            file_position = {fname: idx for idx, fname in enumerate(all_image_files)}

            # Collect enriched image data from accumulated uploads across runs
            combined_by_name = {}
            measured_sizes: Dict[str, Tuple[int, int, int]] = {}
            for fname, data in getattr(item, 'uploaded_images_data', []):
                try:
                    base, ext = os.path.splitext(fname)
                    fname_norm = base + ext.lower()
                except Exception:
                    fname_norm = fname
                enriched = dict(data)
                enriched.setdefault('original_filename', fname_norm)
                # Best-effort thumb_url via host-agnostic method
                image_url = enriched.get('image_url')
                if not enriched.get('thumb_url') and image_url:
                    try:
                        if hasattr(self.uploader, 'get_thumbnail_url'):
                            # Extract image ID from last URL path segment (host-agnostic)
                            url_path = image_url.rstrip('/').rsplit('/', 1)[-1]
                            img_id = os.path.splitext(url_path)[0] if url_path else ''
                            if img_id:
                                _, ext2 = os.path.splitext(fname_norm)
                                ext_use = (ext2.lower() or '.jpg') if ext2 else '.jpg'
                                enriched['thumb_url'] = self.uploader.get_thumbnail_url(
                                    img_id, ext_use)
                    except Exception:
                        pass
                # Rows restored from the DB can carry a 0 size in pixels; the
                # file header has the real one while the folder exists. Their
                # uploaded_ts stays as recorded: a time is never invented.
                complete_image_record(enriched, os.path.join(folder_path, fname))
                # Write what was measured back into the item's own entry too, so
                # the next save and the DB agree with the record file
                for key in ('width', 'height', 'size_bytes'):
                    if not data.get(key) and enriched.get(key):
                        data[key] = enriched[key]
                        measured_sizes[fname] = (
                            int(enriched.get('width') or 0),
                            int(enriched.get('height') or 0),
                            int(enriched.get('size_bytes') or 0))
                combined_by_name[fname] = enriched

            ordered = sorted(combined_by_name.items(),
                             key=lambda kv: file_position.get(kv[0], 10**9))
            merged_images = [data for _fname, data in ordered]

            if merged_images:
                results = dict(results)
                results['images'] = merged_images
                results['successful_count'] = len(merged_images)
                try:
                    results['uploaded_size'] = sum(
                        int(img.get('size_bytes') or 0) for img in merged_images)
                except Exception:
                    pass
                results['total_images'] = len(all_image_files)
            self._persist_measured_sizes(item, measured_sizes)
        except Exception:
            pass

        return results

    def _persist_measured_sizes(self, item: GalleryQueueItem,
                                sizes: Dict[str, Tuple[int, int, int]]) -> None:
        """Write sizes measured at resume into the DB rows that still hold 0.

        The rows are INSERT OR IGNORE'd by every save, so without this the DB
        would keep the 0s while the record file carries the real sizes.
        """
        if not sizes:
            return
        try:
            self.queue_manager.store.fill_missing_image_sizes(item.path, sizes)
        except Exception as e:
            log(f"Could not save measured image sizes for {item.path}: {e}",
                level="warning", category="uploads")


class CompletionWorker(QThread):
    """Worker thread for handling gallery completion tasks"""

    # Signals for GUI communication
    bbcode_generated = pyqtSignal(str, str)  # path, bbcode
    log_message = pyqtSignal(str)
    artifact_written = pyqtSignal(str, dict)  # path, written_files

    def __init__(self):
        """Initialize completion worker"""
        super().__init__()
        self.queue = []
        self.running = True
        self._mutex = QMutex()

    def add_completion_task(self, item: GalleryQueueItem, results: dict):
        """Add a completion task to the queue"""
        try:
            self._mutex.lock()
            self.queue.append((item, results))
        finally:
            self._mutex.unlock()

    def stop(self):
        """Stop the worker thread"""
        self.running = False
        self.wait()

    def run(self):
        """Main worker loop for processing completion tasks"""
        while self.running:
            task = None

            # Get next task from queue
            try:
                self._mutex.lock()
                if self.queue:
                    task = self.queue.pop(0)
            finally:
                self._mutex.unlock()

            if task:
                item, results = task
                self._process_completion(item, results)
            else:
                time.sleep(0.1)

    def _process_completion(self, item: GalleryQueueItem, results: dict):
        """Process a single completion task"""
        try:
            # Use module-level function (allows test patching)
            # Will be generate_bbcode_from_results stub (patchable) or real import
            global generate_bbcode_from_results
            if generate_bbcode_from_results is None:
                # Not patched, use real function
                from src.utils.templates import generate_bbcode_from_template
                _gen_func = generate_bbcode_from_template
            else:
                # Patched by test or set to real function
                _gen_func = generate_bbcode_from_results

            # Generate BBCode (with correct argument order for real function)
            bbcode = _gen_func(
                item.template_name or "default",
                results
            )

            if bbcode:
                self.bbcode_generated.emit(item.path, bbcode)

            # Log artifact locations if available
            self._log_artifact_locations(results)

        except Exception as e:
            log(f"Completion processing error: {e}", level="error", category="uploads")

    def _log_artifact_locations(self, results: dict):
        """Log artifact save locations from results"""
        try:
            written = results.get('written_artifacts', {})
            if not written:
                return

            parts = []
            if written.get('central'):
                central_dir = os.path.dirname(list(written['central'].values())[0])
                parts.append(f"central: {central_dir}")
            if written.get('uploaded'):
                uploaded_dir = os.path.dirname(list(written['uploaded'].values())[0])
                parts.append(f"folder: {uploaded_dir}")

            if parts:
                log(f"Saved to {', '.join(parts)}", level="debug", category="fileio")

        except Exception:
            pass


class BandwidthTracker(QThread):
    """Background thread for tracking upload bandwidth"""

    bandwidth_updated = pyqtSignal(float)  # KB/s

    def __init__(self, upload_worker: Optional[UploadWorker] = None):
        """Initialize bandwidth tracker"""
        super().__init__()
        self.upload_worker = upload_worker
        self.running = True
        self._last_bytes = 0
        self._last_time = time.time()

    def stop(self):
        """Stop the bandwidth tracker"""
        self.running = False
        self.wait()

    def run(self):
        """Main loop for tracking bandwidth"""
        while self.running:
            try:
                if self.upload_worker and self.upload_worker.uploader:
                    current_bytes = getattr(self.upload_worker.uploader, 'total_bytes_uploaded', 0)
                    current_time = time.time()

                    if self._last_bytes > 0:
                        time_diff = current_time - self._last_time
                        bytes_diff = current_bytes - self._last_bytes

                        if time_diff > 0:
                            kb_per_sec = (bytes_diff / 1024) / time_diff
                            self.bandwidth_updated.emit(kb_per_sec)

                    self._last_bytes = current_bytes
                    self._last_time = current_time

                time.sleep(1.0)  # Update every second

            except Exception:
                pass
