"""
Queue Manager for BBDrop application.
Manages the gallery upload queue with persistence and state tracking.
"""

import concurrent.futures
import os
import time
import threading
import queue
from queue import Queue
from typing import Any, Callable, Dict, List, Optional
from dataclasses import dataclass, field
from contextlib import contextmanager

from PyQt6.QtCore import QCoreApplication, QObject, pyqtSignal, pyqtSlot, QMutex, QMutexLocker, QSettings, QTimer, Qt

from src.storage.database import QueueStore
from src.storage.dimension_backfill import backfill_missing_dimensions
from src.utils.paths import load_user_defaults
from src.utils.logger import log
from src.utils.log_entry import DONE, FAIL, entry, gallery_ref, short_reason
from src.utils.format_utils import format_binary_size
from src.core.constants import (
    QUEUE_STATE_READY, QUEUE_STATE_QUEUED, QUEUE_STATE_UPLOADING,
    QUEUE_STATE_COMPLETED, QUEUE_STATE_FAILED, QUEUE_STATE_SCAN_FAILED,
    QUEUE_STATE_UPLOAD_FAILED, QUEUE_STATE_PAUSED, QUEUE_STATE_INCOMPLETE,
    QUEUE_STATE_SCANNING, QUEUE_STATE_VALIDATING,
    IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, DEFAULT_COVER_PATTERNS
)


def _normalize_path(path: str) -> str:
    """Normalize a filesystem path to a canonical form.

    Strips trailing slashes and resolves '.' / '..' segments so that
    different string representations of the same directory are treated
    as equal by the dict-based duplicate check in QueueManager.
    """
    return os.path.normpath(path)


@dataclass
class AddResult:
    """What add_items did: the paths it added, and why it added none if the database failed."""
    added: List[str]
    error: Optional[str]


def queue_file_host_uploads_for_gallery(
    store,
    gallery_path: str,
    host_ids: list,
    hash_copy_to: Optional[Callable[[str], bool]] = None,
) -> dict:
    """Queue file host uploads for a gallery, applying family hash copy rules.

    For each host_id in `host_ids`, create a file_host_uploads row. Hosts in
    the same backend family are split by `hash_copy_to(host)` ("try a hash
    copy when uploading to this host"):

    - No ON hosts: every member is plain `pending`.
    - Some OFF hosts: every OFF host is `pending` (it uploads anyway); every
      ON host is `blocked` on the highest-priority OFF host.
    - Only ON hosts: one is plain `pending`; with two or more, the
      highest-priority one is `pending` and the others are `blocked` on it.

    Args:
        store: QueueStore instance.
        gallery_path: Gallery folder path.
        host_ids: List of host_ids to queue for this gallery.
        hash_copy_to: Per-host switch; None means
            src.core.file_host_config.is_hash_copy_enabled (which is False for
            every host when the family master switch is off).

    Returns:
        Dict mapping host_id to upload_id for each row created.
    """
    from src.core.file_host_config import (
        get_host_family, is_hash_copy_enabled, select_primary,
    )

    if hash_copy_to is None:
        hash_copy_to = is_hash_copy_enabled

    result: dict = {}

    def _add(host_id, status="pending", blocked_by=None):
        upload_id = store.queue_file_host_upload(
            gallery_path=gallery_path,
            host_name=host_id,
            status=status,
            blocked_by_upload_id=blocked_by,
        )
        if upload_id:
            result[host_id] = upload_id
        return upload_id

    def _add_all_plain_pending(host_id_list):
        for host_id in host_id_list:
            _add(host_id)

    # Group host_ids by family. Non-family hosts get an empty-string key.
    by_family: dict = {}
    for host_id in host_ids:
        key = get_host_family(host_id) or ""
        by_family.setdefault(key, []).append(host_id)

    for family_key, members in by_family.items():
        on = [h for h in members if family_key and hash_copy_to(h)]
        off = [h for h in members if h not in on]
        if not on or (not off and len(on) < 2):
            # Non-family hosts, no host wants a hash copy, or a lone ON host.
            _add_all_plain_pending(members)
            continue

        # The source uploads for real: the highest-priority OFF host, or the
        # highest-priority ON host when every member is ON.
        source = select_primary(family_key, set(off or on))
        if source is None:
            _add_all_plain_pending(members)  # Defensive
            continue

        source_id = _add(source)
        if not source_id:
            # Source insertion failed. Fall back to plain pending for all members
            # rather than leaving rows blocked with a None blocked_by pointer.
            _add_all_plain_pending(members)
            continue

        for host_id in members:
            if host_id == source:
                continue
            if host_id in off:
                _add(host_id)
            else:
                _add(host_id, status="blocked", blocked_by=source_id)

    return result


@dataclass
class GalleryQueueItem:
    """Represents a gallery in the upload queue"""
    path: str
    name: Optional[str] = None
    status: str = QUEUE_STATE_READY
    progress: int = 0
    total_images: int = 0
    uploaded_images: int = 0
    current_image: str = ""
    gallery_url: str = ""
    gallery_id: str = ""
    db_id: Optional[int] = None  # Database primary key ID
    error_message: str = ""
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    insertion_order: int = 0
    added_time: Optional[float] = None
    finished_time: Optional[float] = None
    template_name: str = "default"
    
    # Pre-scan metadata
    total_size: int = 0
    avg_width: float = 0.0
    avg_height: float = 0.0
    max_width: float = 0.0
    max_height: float = 0.0
    min_width: float = 0.0
    min_height: float = 0.0
    scan_complete: bool = False
    
    # Failed validation details
    failed_files: list = field(default_factory=list)
    
    # Resume support
    uploaded_files: set = field(default_factory=set)
    uploaded_images_data: list = field(default_factory=list)
    uploaded_bytes: int = 0
    
    # Runtime transfer metrics
    current_kibps: float = 0.0
    final_kibps: float = 0.0
    
    
    # Tab organization
    tab_name: str = "Main"
    tab_id: int = 1

    # Custom fields
    custom1: str = ""
    custom2: str = ""
    custom3: str = ""
    custom4: str = ""

    # External program result fields
    ext1: str = ""
    ext2: str = ""
    ext3: str = ""
    ext4: str = ""

    # Archive support
    source_archive_path: Optional[str] = None
    is_from_archive: bool = False

    # IMX status fields
    imx_status: str = ""
    imx_status_checked: Optional[int] = None

    # Multi-host support
    image_host_id: str = "imx"  # Default to IMX for backward compatibility

    # Media type: "image" or "video"
    media_type: str = "image"

    # Video metadata from VideoScanner (resolution, duration, streams, etc.)
    video_metadata: dict = field(default_factory=dict)

    # Path to pre-generated screenshot sheet image
    screenshot_sheet_path: str = ""

    # Manual download links for video items
    download_links: str = ""

    # Per-file metadata from scanning: {filename: (width, height)}
    file_dimensions: dict = field(default_factory=dict)

    # Cover photo support
    cover_source_path: Optional[str] = None   # Absolute path(s) to cover image files (semicolon-delimited)
    cover_host_id: Optional[str] = None        # Which host uploads the cover
    cover_status: str = "none"                 # "none" | "pending" | "uploading" | "completed" | "partial" | "failed"
    cover_result: Optional[list] = None        # [{status, bbcode, image_url, thumb_url, source_path, error}, ...]


class QueueManager(QObject):
    """Manages the gallery upload queue with persistence"""
    
    # Signals
    status_changed = pyqtSignal(str, str, str)  # path, old_status, new_status
    scan_status_changed = pyqtSignal(int, int)  # queue_size, items_pending
    queue_loaded = pyqtSignal()
    # Database numbers of galleries just removed: anything held in memory
    # under them must be forgotten, so a reused number can't pick it up
    galleries_removed = pyqtSignal(list)
    # A gallery's folder was relocated: (old path, new path). Emitted after the
    # database row moved; the queue may still know the gallery by the old path.
    gallery_path_changed = pyqtSignal(str, str)
    log_message = pyqtSignal(str)
    # Internal: carries (callable, delay_ms) to the GUI thread. See _call_on_main.
    _main_thread_call = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        # Queued, so the slot always runs on this object's (GUI) thread and
        # never inline — callers may be holding self.mutex.
        self._main_thread_call.connect(
            self._run_main_thread_call, Qt.ConnectionType.QueuedConnection)
        self.items: Dict[str, GalleryQueueItem] = {}
        self.queue = Queue()
        self.mutex = QMutex()
        self.settings = QSettings("BBDropUploader", "QueueManager")
        self.store = QueueStore()
        self._next_order = 0
        self._version = 0
        
        # Batch mode for deferred database saves
        self._batch_mode = False
        self._batched_changes = set()
        
        # Guard against overlapping saves
        self._pending_save_timer = None
        
        # Status counters for efficient updates
        self._status_counts = {
            QUEUE_STATE_READY: 0,
            QUEUE_STATE_PAUSED: 0,
            QUEUE_STATE_INCOMPLETE: 0,
            QUEUE_STATE_SCANNING: 0,
            QUEUE_STATE_UPLOADING: 0,
            QUEUE_STATE_QUEUED: 0,
            QUEUE_STATE_COMPLETED: 0,
            QUEUE_STATE_FAILED: 0,
            QUEUE_STATE_VALIDATING: 0
        }
        
        # Sequential scan worker
        self._scan_worker = None
        self._scan_queue = Queue()
        self._scan_worker_running = False
        
        # Migration and initialization
        try:
            self.store.migrate_from_qsettings_if_needed(self.settings)
        except Exception:
            pass
        self.load_persistent_queue()
        self._start_scan_worker()

        # One-time background jobs start from start_background_jobs(), never here
        self._backfill_stop = threading.Event()
        self._background_thread: Optional[threading.Thread] = None

    def start_background_jobs(self, regenerate=None):
        """Start the one-time background jobs. Called once, from the GUI start-up
        in bbdrop.py; a constructor must stay free of side effects.

        regenerate(path) queues a gallery's regeneration; the dimension backfill
        hands it each gallery whose sizes it filled in the database."""
        if self._background_thread is not None:
            return
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._backfill_stop.set)
        self._background_thread = threading.Thread(
            target=self._run_dimension_backfill, args=(regenerate,),
            name="dimension-backfill", daemon=True)
        self._background_thread.start()

    def _run_dimension_backfill(self, regenerate=None):
        try:
            backfill_missing_dimensions(self.store, regenerate, self._backfill_stop.is_set)
        except Exception as e:
            log(f"Dimension backfill failed: {e}", level="warning", category="database")

    def _start_scan_worker(self):
        """Start the sequential scan worker thread"""
        #log(f" _start_scan_worker called, running={self._scan_worker_running}")
        if not self._scan_worker_running:
            self._scan_worker_running = True
            self._scan_worker = threading.Thread(
                target=self._sequential_scan_worker,
                daemon=True
            )
            self._scan_worker.start()
    
    def _sequential_scan_worker(self):
        """Worker that processes galleries sequentially"""
        #log(f" Scan worker starting")
        while self._scan_worker_running:
            try:
                path = self._scan_queue.get(timeout=1.0)
                if path is None:  # Shutdown signal
                    break
                self._comprehensive_scan_item(path)
                #log(f" Scan completed for {path}")
                log(f"Scan Worker: Scan completed for {path}", category="scan", level="debug")
                self._scan_queue.task_done()
                
            except queue.Empty:
                continue
            except Exception as e:
                # Already logged above with log()
                log(f"Scan Worker: Error scanning {path}: {e}", level="error", category="scan")
                try:
                    self._scan_queue.task_done()
                except ValueError:
                    pass
    
    def _comprehensive_scan_item(self, path: str):
        """Scan and validate a gallery item"""
        try:
            # Validation: path must exist and be either a directory or a file
            if not os.path.exists(path):
                self._mark_item_failed(path, "Path does not exist")
                log(f"Scan Worker: Path does not exist: {path}", level="warning", category="scan")
                return

            is_dir = os.path.isdir(path)
            is_file = os.path.isfile(path)
            if not is_dir and not is_file:
                self._mark_item_failed(path, "Path is not a file or directory")
                log(f"Scan Worker: Path is not a file or directory: {path}", level="warning", category="scan")
                return

            # Detect media type early
            media_type = self._detect_media_type(path)

            # --- Video / Mixed path ---
            if media_type in ("video", "mixed"):
                video_files = (
                    [os.path.basename(path)] if is_file
                    else self._get_video_files(path)
                )

                if not video_files:
                    # No videos found despite detection -- fall through to image scan
                    media_type = "image"
                else:
                    self._scan_video_item(path, video_files, is_dir)
                    return

            # --- Image path (original behaviour) ---
            if not is_dir:
                self._mark_item_failed(path, "Path is not a directory")
                log(f"Scan Worker: Path is not a directory: {path}", level="warning", category="scan")
                return

            # Find images
            files = self._get_image_files(path)
            if not files:
                self.mark_scan_failed(path, "No images found")
                log(f"Scan Worker: No images found: {path}", level="debug", category="scan")
                return

            # Check for existing gallery
            with QMutexLocker(self.mutex):
                if path not in self.items:
                    return
                item = self.items[path]

                # Duplicate checking now handled at GUI level with user dialogs
                # No longer silently failing duplicates here

                item.total_images = len(files)
                old_status = item.status
                item.status = QUEUE_STATE_SCANNING
                self._update_status_count(old_status, QUEUE_STATE_SCANNING)

            self._emit_scan_status()

            # Scan images
            scan_result = self._scan_images(path, files)
            
            if scan_result['failed_files']:
                self._mark_item_failed(
                    path,
                    f"Validation failed: {len(scan_result['failed_files'])}/{len(files)} images invalid",
                    scan_result['failed_files']
                )
                log(f"Scan Worker: Validation failed: {len(scan_result['failed_files'])}/{len(files)} images invalid", level="debug", category="scan")
                return
            
            # Update item with scan results
            with QMutexLocker(self.mutex):
                if path in self.items:
                    item = self.items[path]
                    item.total_size = scan_result['total_size']
                    item.avg_width = scan_result['avg_width']
                    item.avg_height = scan_result['avg_height']
                    item.max_width = scan_result['max_width']
                    item.max_height = scan_result['max_height']
                    item.min_width = scan_result['min_width']
                    item.min_height = scan_result['min_height']
                    item.scan_complete = True
                    item.file_dimensions = scan_result.get('file_dimensions', {})

                    # Detect cover photo
                    cover_config = self._get_cover_detection_config()
                    gallery_name = os.path.basename(path)
                    if not cover_config:
                        log(f"Scan Worker: Cover detection disabled for '{gallery_name}'", level="debug", category="scan")
                    if cover_config:
                        from src.core.cover_detector import (
                            detect_covers_by_filename, detect_cover_by_dimensions,
                            detect_cover_by_file_size, deduplicate_covers,
                            apply_max_covers,
                        )

                        log(f"Scan Worker: Cover detection running for '{gallery_name}' ({len(files)} files)", level="info", category="scan")
                        
                        rule_logic = cover_config.get('rule_logic', 'any')
                        enabled_rule_results = [] # List of sets of filenames

                        # Filename-based detection
                        if cover_config.get('filename_enabled', True) and cover_config.get('patterns'):
                            fn_matches = detect_covers_by_filename(files, patterns=cover_config['patterns'])
                            log(f"Scan Worker: Filename detection: pattern='{cover_config['patterns']}', matched={fn_matches}", level="debug", category="scan")
                            enabled_rule_results.append(set(fn_matches))
                        elif cover_config.get('filename_enabled', True):
                            log("Scan Worker: Filename detection enabled but no patterns configured", level="debug", category="scan")

                        # Dimension-based detection
                        if cover_config.get('dimension_enabled', False):
                            file_dimensions = scan_result.get('file_dimensions', {})
                            if file_dimensions:
                                dim_kwargs: dict = {}
                                if cover_config.get('dimension_differs_enabled', False):
                                    dim_kwargs['differs_percent'] = cover_config.get('dimension_differs_percent', 30)
                                if cover_config.get('dimension_min_enabled', False):
                                    min_w = cover_config.get('dimension_min_width', 0)
                                    min_h = cover_config.get('dimension_min_height', 0)
                                    dim_kwargs['min_shortest_side'] = min(min_w, min_h) if min_w and min_h else (min_w or min_h)
                                if cover_config.get('dimension_max_enabled', False):
                                    max_w = cover_config.get('dimension_max_width', 0)
                                    max_h = cover_config.get('dimension_max_height', 0)
                                    dim_kwargs['max_longest_side'] = max(max_w, max_h)
                                if dim_kwargs:
                                    dim_matches = detect_cover_by_dimensions(file_dimensions, **dim_kwargs)
                                    enabled_rule_results.append(set(dim_matches))

                        # Filesize-based detection
                        if cover_config.get('filesize_enabled', False):
                            file_sizes = scan_result.get('file_sizes', {})
                            if file_sizes:
                                size_kwargs: dict = {}
                                if cover_config.get('filesize_min_enabled', False):
                                    size_kwargs['min_kb'] = cover_config.get('filesize_min_kb', 0)
                                if cover_config.get('filesize_max_enabled', False):
                                    size_kwargs['max_kb'] = cover_config.get('filesize_max_kb', 0)
                                if size_kwargs:
                                    size_matches = detect_cover_by_file_size(file_sizes, **size_kwargs)
                                    enabled_rule_results.append(set(size_matches))

                        # Combine results based on logic
                        candidates: list[str] = []
                        if not enabled_rule_results:
                            candidates = []
                        elif rule_logic == 'all':
                            # Intersection: must match ALL enabled rules
                            final_set = enabled_rule_results[0]
                            for s in enabled_rule_results[1:]:
                                final_set = final_set.intersection(s)
                            # Preserve original order (explorer sort)
                            candidates = [f for f in files if f in final_set]
                        else:
                            # Union: must match ANY enabled rule (existing behavior)
                            final_set = set()
                            for s in enabled_rule_results:
                                final_set = final_set.union(s)
                            # Preserve original order (explorer sort)
                            candidates = [f for f in files if f in final_set]

                        # Deduplication (requires file_sizes)
                        if cover_config.get('skip_duplicates', True) and candidates:
                            file_sizes = scan_result.get('file_sizes', {})
                            if file_sizes:
                                candidates = deduplicate_covers(candidates, file_sizes)

                        # Apply max covers limit
                        max_covers = cover_config.get('max_per_gallery', 1)
                        if max_covers > 0:
                            candidates = apply_max_covers(candidates, max_covers)

                        # Use detected candidates as covers
                        if candidates:
                            # Store multiple covers as a semicolon-separated string for compatibility
                            cover_paths = [os.path.join(path, f) for f in candidates]
                            item.cover_source_path = ";".join(cover_paths)
                            item.cover_status = "pending"

                            item.cover_host_id = cover_config.get('host_id') or None
                            also_upload = cover_config.get('also_upload', False)
                            
                            cover_desc = f"{len(candidates)} covers" if len(candidates) > 1 else f"cover '{candidates[0]}'"
                            log(f"Scan Worker: {cover_desc} detected for '{gallery_name}' (also_upload={also_upload})", level="info", category="scan")
                            
                            if not also_upload:
                                # Cover-only: exclude from gallery image count
                                item.total_images = max(0, item.total_images - len(candidates))
                        else:
                            log(f"Scan Worker: No cover candidates found for '{gallery_name}'", level="info", category="scan")

                    if item.status == QUEUE_STATE_SCANNING:
                        old_status = item.status
                        item.status = QUEUE_STATE_READY
                        self._update_status_count(old_status, QUEUE_STATE_READY)
                        log(f"Scan complete for {path}: {old_status} -> {QUEUE_STATE_READY}", level="debug", category="scan")

                        # Check if auto-start uploads is enabled
                        defaults = load_user_defaults()
                        if defaults.get('auto_start_upload', False):
                            log(f"Auto-start enabled: queuing {path} for upload", level="info", category="queue")

                            # Auto-start the upload by changing status to queued and adding to queue
                            self._update_status_count(QUEUE_STATE_READY, QUEUE_STATE_QUEUED)
                            item.status = QUEUE_STATE_QUEUED
                            self.queue.put(item)  # CRITICAL: Add to queue so worker picks it up
                            log(f"Auto-queued {path} for immediate upload", level="debug", category="queue")

                        # Emit signal directly (we're already in mutex lock)
                        self.status_changed.emit(path, old_status, item.status)

            self._emit_scan_status()

            # Save to database immediately now that scan is complete and status is "ready"
            # Capture the path in a closure-safe way
            saved_path = path
            # Save and then refresh the filter to show the item in the correct tab
            def save_and_refresh():
                self.save_persistent_queue([saved_path])
                # Emit a signal to refresh the tab filter after save
                QTimer.singleShot(50, lambda: self.status_changed.emit(saved_path, "save_complete", "refresh_filter"))
            self._call_on_main(save_and_refresh)
            self._inc_version()
            
        except Exception as e:
            self.mark_scan_failed(path, f"Scan error: {e}")
            log(f"Scan Worker: Scan error: {e}", level="error", category="scan")
    
    def _get_image_files(self, path: str) -> List[str]:
        """Get list of image files in directory"""
        files = []
        for f in os.listdir(path):
            if f.lower().endswith(IMAGE_EXTENSIONS):
                fp = os.path.join(path, f)
                if os.path.isfile(fp):
                    files.append(f)
        return files

    def _get_video_files(self, path: str) -> List[str]:
        """Return list of video filenames in directory."""
        files = []
        for f in os.listdir(path):
            if f.lower().endswith(VIDEO_EXTENSIONS):
                fp = os.path.join(path, f)
                if os.path.isfile(fp):
                    files.append(f)
        return files

    def _detect_media_type(self, path: str) -> str:
        """Detect whether path contains images, videos, or both."""
        if os.path.isfile(path):
            ext = os.path.splitext(path)[1].lower()
            if ext in VIDEO_EXTENSIONS:
                return "video"
            if ext in IMAGE_EXTENSIONS:
                return "image"
            return "image"  # fallback

        has_images = bool(self._get_image_files(path))
        has_videos = bool(self._get_video_files(path))

        if has_images and has_videos:
            return "mixed"
        elif has_videos:
            return "video"
        return "image"

    def _scan_video_item(self, path: str, video_files: List[str], is_dir: bool):
        """Scan a video item and populate metadata on the queue item.

        Args:
            path: Gallery path (directory or single file).
            video_files: List of video filenames (basenames).
            is_dir: True when *path* is a directory, False for a single file.
        """
        from src.processing.video_scanner import VideoScanner

        video_path = os.path.join(path, video_files[0]) if is_dir else path

        with QMutexLocker(self.mutex):
            if path not in self.items:
                return
            item = self.items[path]
            old_status = item.status
            item.status = QUEUE_STATE_SCANNING
            item.media_type = "video"
            self._update_status_count(old_status, QUEUE_STATE_SCANNING)

        self._emit_scan_status()

        scanner = VideoScanner()
        meta = scanner.scan(video_path)

        if not meta:
            self.mark_scan_failed(path, "Failed to read video metadata")
            log(f"Scan Worker: Video scan failed for {video_path}", level="warning", category="scan")
            return

        # Generate screenshot sheet during scan — saved to ~/.bbdrop/sheets/
        sheet_path = ""
        try:
            from src.processing.screenshot_sheet import ScreenshotSheetGenerator
            from src.utils.paths import get_base_path
            from PyQt6.QtCore import QSettings
            import hashlib

            settings = QSettings("BBDropUploader", "BBDropGUI")
            settings.beginGroup("Video")
            sheet_settings = {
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
            }
            settings.endGroup()

            generator = ScreenshotSheetGenerator()
            header_template = sheet_settings.get('image_overlay_template', '')
            sheet_img = generator.generate(video_path, meta, sheet_settings, header_template)
            if sheet_img:
                fmt = sheet_settings.get('output_format', 'PNG')
                suffix = '.png' if fmt == 'PNG' else '.jpg'
                sheets_dir = os.path.join(get_base_path(), 'sheets')
                os.makedirs(sheets_dir, exist_ok=True)
                path_hash = hashlib.md5(path.encode()).hexdigest()[:12]
                sheet_path = os.path.join(sheets_dir, f"{path_hash}{suffix}")
                save_kwargs = {}
                if fmt == 'JPG':
                    save_kwargs['quality'] = settings.value("jpg_quality", 85, int)
                sheet_img.save(sheet_path, **save_kwargs)
                log(f"Screenshot sheet generated at scan time: {sheet_path}", level="info", category="scan")
        except Exception as e:
            log(f"Screenshot sheet generation failed during scan: {e}", level="warning", category="scan")

        with QMutexLocker(self.mutex):
            if path not in self.items:
                return
            item = self.items[path]
            item.total_size = meta['filesize']
            item.total_images = len(video_files) if is_dir else 1
            item.avg_width = float(meta['width'])
            item.avg_height = float(meta['height'])
            item.max_width = float(meta['width'])
            item.max_height = float(meta['height'])
            item.min_width = float(meta['width'])
            item.min_height = float(meta['height'])
            item.video_metadata = meta
            item.screenshot_sheet_path = sheet_path
            item.scan_complete = True

            if item.status == QUEUE_STATE_SCANNING:
                old_status = item.status
                item.status = QUEUE_STATE_READY
                self._update_status_count(old_status, QUEUE_STATE_READY)
                log(f"Video scan complete for {path}: {old_status} -> {QUEUE_STATE_READY}", level="debug", category="scan")

                # Check if auto-start uploads is enabled
                defaults = load_user_defaults()
                if defaults.get('auto_start_upload', False):
                    log(f"Auto-start enabled: queuing {path} for upload", level="info", category="queue")
                    self._update_status_count(QUEUE_STATE_READY, QUEUE_STATE_QUEUED)
                    item.status = QUEUE_STATE_QUEUED
                    self.queue.put(item)
                    log(f"Auto-queued {path} for immediate upload", level="debug", category="queue")

                self.status_changed.emit(path, old_status, item.status)

        self._emit_scan_status()

        # Persist and refresh (same pattern as image scan)
        saved_path = path
        def save_and_refresh():
            self.save_persistent_queue([saved_path])
            QTimer.singleShot(50, lambda: self.status_changed.emit(saved_path, "save_complete", "refresh_filter"))
        self._call_on_main(save_and_refresh)
        self._inc_version()

    def _scan_images(self, path: str, files: List[str]) -> dict:
        """Scan images for validation and metadata"""
        gallery_name = os.path.basename(path)

        result: dict[str, Any] = {
            'total_size': 0,
            'failed_files': [],
            'avg_width': 0.0,
            'avg_height': 0.0,
            'max_width': 0.0,
            'max_height': 0.0,
            'min_width': 0.0,
            'min_height': 0.0,
            'file_sizes': {},        # {filename: size_bytes}
            'file_dimensions': {},   # {filename: (width, height)}
        }

        # Get scan configuration
        config = self._get_scanning_config()
        use_fast = config.get('fast_scan', True)
        sampling = config.get('pil_sampling', 2)

        log(
            f"Scan Worker: Starting scan of {len(files)} files for"
            f" '{gallery_name}' (fast_scan={use_fast},"
            f" sampling={sampling})",
            level="debug", category="scan"
        )
        
        # Scan files
        if use_fast:
            from PIL import Image

            for i, f in enumerate(files):
                fp = os.path.join(path, f)
                try:
                    file_size = os.path.getsize(fp)
                    result['total_size'] += file_size
                    result['file_sizes'][f] = file_size

                    try:
                        with Image.open(fp) as pil_img:
                            pil_img.verify()
                    except Exception as pil_error:
                        result['failed_files'].append((f, f"Invalid image: {str(pil_error)}"))

                except Exception as e:
                    result['failed_files'].append((f, str(e)))

                if i % 10 == 0:
                    time.sleep(0.001)  # Yield

        # Calculate dimensions with sampling
        if not result['failed_files']:
            dims = self._calculate_dimensions(path, files, sampling)
            if dims:
                # Use the outlier exclusion utility if configured
                from src.utils.sampling_utils import calculate_dimensions_with_outlier_exclusion
                settings = QSettings("BBDropUploader", "BBDropGUI")
                exclude_outliers = settings.value('scanning/stats_exclude_outliers', False, type=bool)
                use_median = settings.value('scanning/use_median', True, type=bool)

                stats = calculate_dimensions_with_outlier_exclusion(dims, exclude_outliers, use_median)
                result['dims_method'] = 'median' if use_median else 'average'
                result['avg_width'] = stats['avg_width']
                result['avg_height'] = stats['avg_height']
                result['max_width'] = stats['max_width']
                result['max_height'] = stats['max_height']
                result['min_width'] = stats['min_width']
                result['min_height'] = stats['min_height']

            # Collect per-file dimensions for cover detection
            # PIL Image.open().size only reads the header — very fast
            try:
                from PIL import Image
                for f in files:
                    fp = os.path.join(path, f)
                    try:
                        with Image.open(fp) as img:
                            result['file_dimensions'][f] = img.size
                    except (OSError, IOError):
                        pass  # Skip files PIL can't read
            except ImportError:
                pass

        self._log_scan_result(path, files, result)
        return result

    def _log_scan_result(self, path: str, files: List[str], result: dict) -> None:
        """One Scan line: ✓ with files, size and dimensions, or ✗ with each bad file."""
        # A single dict read; no lock, so a log line can never wait on (or deadlock with) the queue
        item = self.items.get(path)
        number = getattr(item, 'db_id', None)
        name = getattr(item, 'name', None) or os.path.basename(path)
        ref = gallery_ref(number, name)
        failed = result['failed_files']
        if failed:
            log(entry(FAIL, ref, who="Scan", note=f"{len(failed)} of {len(files)} files invalid",
                      details=[("", f"{f}: {reason}") for f, reason in failed]),
                level="warning", category="scan")
            return
        dims = None
        if result.get('avg_width') and result.get('avg_height'):
            dims = f"{result['avg_width']:.0f}×{result['avg_height']:.0f}"
            if result.get('dims_method') in ('median', 'average'):
                dims += f" {result['dims_method']}"
        log(entry(DONE, ref, who="Scan", details=[
                ("Files", len(files)),
                ("Size", format_binary_size(result['total_size'], precision=2)),
                ("Dimensions", dims)]),
            level="info", category="scan")

    def _calculate_dimensions(self, path: str, files: List[str], sampling: int) -> List[tuple]:
        """Calculate image dimensions with sampling"""
        gallery_name = os.path.basename(path)
        dims = []

        try:
            from PIL import Image

            # Use new sampling utility
            from src.utils.sampling_utils import get_sample_indices

            # Get enhanced config from settings (use same location as main GUI)
            settings = QSettings("BBDropUploader", "BBDropGUI")
            enhanced_config = {
                'sampling_method': settings.value('scanning/sampling_method', 0, type=int),
                'sampling_fixed_count': settings.value('scanning/sampling_fixed_count', 25, type=int),
                'sampling_percentage': settings.value('scanning/sampling_percentage', 10, type=int),
                'exclude_first': settings.value('scanning/exclude_first', False, type=bool),
                'exclude_last': settings.value('scanning/exclude_last', False, type=bool),
                'exclude_small_images': settings.value('scanning/exclude_small_images', False, type=bool),
                'exclude_small_threshold': settings.value('scanning/exclude_small_threshold', 50, type=int),
                'exclude_patterns': settings.value('scanning/exclude_patterns', False, type=bool),
                'exclude_patterns_text': settings.value('scanning/exclude_patterns_text', '', type=str),
            }

            # Get sample indices using new logic
            sample_indices = get_sample_indices(files, enhanced_config, path)
            samples = [files[i] for i in sample_indices]

            log(
                f"Scan Worker: Dimension sampling"
                f" {len(samples)}/{len(files)} files for"
                f" '{gallery_name}'"
                f" (method={enhanced_config['sampling_method']},"
                f" fixed={enhanced_config['sampling_fixed_count']},"
                f" pct={enhanced_config['sampling_percentage']}%)",
                level="debug", category="scan"
            )

            # Process samples
            for f in samples:
                fp = os.path.join(path, f)
                try:
                    with Image.open(fp) as img:
                        dims.append(img.size)
                except (OSError, IOError):
                    continue

            log(
                f"Scan Worker: Successfully read dimensions from"
                f" {len(dims)}/{len(samples)} sampled files"
                f" for '{gallery_name}'",
                level="debug", category="scan"
            )

        except ImportError as e:
            log(f"Scan Worker: Import error in dimension calculation for '{gallery_name}': {e}", level="error", category="scan")
        except Exception as e:
            log(f"Scan Worker: Error calculating dimensions for '{gallery_name}': {e}", level="error", category="scan")

        return dims
    
    def _mark_item_failed(self, path: str, error: str, failed_files: list | None = None):
        """Mark an item as failed (generic)"""
        with QMutexLocker(self.mutex):
            if path in self.items:
                item = self.items[path]
                old_status = item.status
                item.status = QUEUE_STATE_FAILED
                self._update_status_count(old_status, QUEUE_STATE_FAILED)
                item.error_message = error
                item.scan_complete = True
                if failed_files:
                    item.failed_files = failed_files

        self._schedule_debounced_save([path])
        self._inc_version()
        self._emit_scan_status()

    def mark_scan_failed(self, path: str, error: str):
        """Mark an item as scan failed (folder issues, no images, permissions)"""
        with QMutexLocker(self.mutex):
            if path in self.items:
                item = self.items[path]
                old_status = item.status
                item.status = QUEUE_STATE_SCAN_FAILED
                self._update_status_count(old_status, QUEUE_STATE_SCAN_FAILED)
                item.error_message = error
                item.scan_complete = True

                # Log scan failure
                log(entry(FAIL, gallery_ref(item.db_id, item.name or os.path.basename(path)), who="Scan",
                          note=short_reason(error), details=[("Error", error)]),
                    level="warning", category="scan")


        self._schedule_debounced_save([path])
        self._inc_version()
        self._emit_scan_status()

    def mark_upload_failed(self, path: str, error: str, failed_files: list | None = None):
        """Mark an item as upload failed (network issues, API problems, server errors)"""
        with QMutexLocker(self.mutex):
            if path in self.items:
                item = self.items[path]
                item.status = QUEUE_STATE_UPLOAD_FAILED
                item.error_message = error
                item.scan_complete = True
                if failed_files:
                    item.failed_files = failed_files
                
                # Note: logging is handled by on_gallery_failed in main_window
                # to avoid duplicate log entries
        
        self._schedule_debounced_save([path])
        self._inc_version()
    
    def retry_failed_upload(self, path: str):
        """Retry a failed upload, preserving successful uploads for partial failures"""
        with QMutexLocker(self.mutex):
            if path in self.items:
                item = self.items[path]
                if item.status in [QUEUE_STATE_UPLOAD_FAILED, QUEUE_STATE_FAILED]:
                    old_status = item.status
                    
                    # Check if this was a partial failure with some successful uploads
                    has_successful_uploads = (
                        hasattr(item, 'gallery_id') and item.gallery_id and
                        hasattr(item, 'uploaded_images') and item.uploaded_images > 0
                    )
                    
                    if has_successful_uploads:
                        # Partial failure - mark as incomplete to preserve successful uploads
                        item.status = QUEUE_STATE_INCOMPLETE
                        # Keep gallery_id and gallery_url
                        # Keep uploaded_images count
                        # Only clear error message and failed_files for retry
                        item.error_message = ""
                        len(item.failed_files) if hasattr(item, 'failed_files') and item.failed_files else 0
                        remaining_images = (item.total_images or 0) - (item.uploaded_images or 0)
                        
                        name = item.name or os.path.basename(path)
                        log(
                            f"Retrying {name}:"
                            f" {remaining_images} images"
                            f" ({item.uploaded_images}"
                            f" already uploaded)",
                            category="queue"
                        )
                        
                        # Clear failed files list so they can be retried
                        item.failed_files = []
                    else:
                        # Complete failure - reset everything
                        item.status = QUEUE_STATE_READY
                        item.error_message = ""
                        item.failed_files = []
                        # Reset upload progress
                        item.uploaded_images = 0
                        item.progress = 0
                        
                        log(f"Full retry for {item.name or os.path.basename(path)}", level="debug", category="queue")
                    
                    # Emit status change signal
                    if hasattr(self, 'status_changed'):
                        self._call_on_main(lambda: self.status_changed.emit(path, old_status, item.status))
        
        self._schedule_debounced_save([path])
        self._inc_version()
    
    def rescan_gallery_additive(self, path: str):
        """Smart rescan - only detect new images, preserve existing uploads"""
        with QMutexLocker(self.mutex):
            if path in self.items:
                item = self.items[path]
                old_status = item.status
                
                try:
                    # Get current images in folder
                    current_files = set(self._get_image_files(path))
                    current_count = len(current_files)
                    previous_count = item.total_images or 0
                    
                    if current_count > previous_count:
                        # New images detected
                        new_images = current_count - previous_count
                        item.total_images = current_count
                        
                        # Update status appropriately
                        if item.status == QUEUE_STATE_COMPLETED:
                            item.status = QUEUE_STATE_INCOMPLETE
                        elif item.status in [QUEUE_STATE_SCAN_FAILED, QUEUE_STATE_UPLOAD_FAILED, QUEUE_STATE_FAILED]:
                            item.status = QUEUE_STATE_INCOMPLETE if (item.uploaded_images or 0) > 0 else QUEUE_STATE_READY
                        
                        # Update progress
                        if item.total_images > 0:
                            item.progress = int((item.uploaded_images or 0) / item.total_images * 100)
                        
                        item.scan_complete = True
                        item.error_message = ""
                        
                        uploaded = item.uploaded_images or 0
                        name = item.name or os.path.basename(path)
                        remaining = current_count - uploaded
                        log(
                            f"Rescan of {name}: Found"
                            f" {new_images} new images"
                            f" ({uploaded} uploaded,"
                            f" {remaining} remaining)",
                            category="scan"
                        )
                        
                    elif current_count < previous_count:
                        # Images were removed
                        removed = previous_count - current_count
                        item.total_images = current_count
                        
                        # Adjust uploaded count if necessary
                        if (item.uploaded_images or 0) > current_count:
                            item.uploaded_images = current_count
                        
                        # Recalculate progress
                        if item.total_images > 0:
                            item.progress = int((item.uploaded_images or 0) / item.total_images * 100)
                        
                        log(f"{item.name or os.path.basename(path)}: {removed} images removed, {current_count} total", category="scan")
                    else:
                        # Same count - just clear error if any, but preserve completed status
                        if item.status in [QUEUE_STATE_SCAN_FAILED, QUEUE_STATE_FAILED]:
                            item.status = QUEUE_STATE_INCOMPLETE if (item.uploaded_images or 0) > 0 else QUEUE_STATE_READY
                        # Keep completed galleries as completed if no changes
                        elif item.status == QUEUE_STATE_COMPLETED:
                            pass  # Don't change completed status when no files changed
                        item.error_message = ""
                        
                        log(f"{item.name or os.path.basename(path)}: No changes detected, cleared errors", category="scan")
                    
                    # Emit status change if changed
                    if hasattr(self, 'status_changed') and item.status != old_status:
                        self._call_on_main(lambda: self.status_changed.emit(path, old_status, item.status))
                    
                except Exception as e:
                    self.mark_scan_failed(path, f"Additive rescan error: {e}")
                    log(f"Additive rescan error: {e}", level="error", category="scan")
        
        self._schedule_debounced_save([path])
        self._inc_version()
    
    def reset_gallery_complete(self, path: str):
        """Complete gallery reset - clear everything and rescan from scratch"""
        was_reset = False
        with QMutexLocker(self.mutex):
            if path in self.items:
                was_reset = True
                item = self.items[path]
                old_status = item.status
                
                # Nuclear reset - clear everything
                item.status = QUEUE_STATE_SCANNING
                item.gallery_id = ""
                item.gallery_url = ""
                item.uploaded_images = 0
                item.total_images = 0
                item.progress = 0
                item.error_message = ""
                item.failed_files = []
                item.scan_complete = False
                item.start_time = None
                item.end_time = None
                item.uploaded_files = set()  # CRITICAL: Clear the set of uploaded filenames
                item.uploaded_images_data = []  # Clear uploaded image metadata
                item.uploaded_bytes = 0  # Clear uploaded bytes counter
                # The new gallery needs its covers again; stale results would mark them done
                item.cover_result = None
                item.cover_status = "pending" if item.cover_source_path else "none"
                
                log(f"{item.name or os.path.basename(path)}: Complete reset, starting fresh scan", category="scan")
                
                # Emit status change signal
                if hasattr(self, 'status_changed'):
                    self._call_on_main(lambda: self.status_changed.emit(path, old_status, QUEUE_STATE_SCANNING))
                
                # Trigger full rescan
                self._call_on_main(lambda: self._initiate_scan(path), delay_ms=100)

        if was_reset:
            # Otherwise the old host gallery's image rows would count as
            # "already uploaded" when a later upload of this gallery resumes.
            try:
                self.store.clear_uploaded_images(path)
            except Exception as e:
                log(f"Could not clear uploaded images for {path}: {e}",
                    level="warning", category="database")
            # The rescan saves the item again, but clear the stored cover results now so
            # an interruption before then cannot bring the old gallery's covers back.
            try:
                self.store.set_cover_result(path, self.items[path].cover_status, None)
            except Exception as e:
                log(f"Could not clear cover results for {path}: {e}",
                    level="warning", category="database")

        self._inc_version()

    def rescan_failed_folder(self, path: str):
        """Legacy method - redirect to additive rescan for scan failures"""
        # For backwards compatibility, redirect scan failures to additive rescan
        with QMutexLocker(self.mutex):
            if path in self.items:
                item = self.items[path]
                if item.status in [QUEUE_STATE_SCAN_FAILED, QUEUE_STATE_FAILED]:
                    # For pure scan failures with no uploads, do complete reset
                    if not (hasattr(item, 'uploaded_images') and item.uploaded_images):
                        self.reset_gallery_complete(path)
                        return
        
        # Otherwise do additive rescan
        self.rescan_gallery_additive(path)
    
    def _initiate_scan(self, path: str):
        """Initiate background scan for a path using existing scan infrastructure"""
        # Use existing scan queue system if available
        if hasattr(self, 'request_folder_scan') and callable(self.request_folder_scan):
            self.request_folder_scan(path)
        else:
            # Fallback: add to scan queue directly
            self._call_on_main(lambda: self._add_to_scan_queue(path))
    
    def _add_to_scan_queue(self, path: str):
        """Add path to existing scan queue without duplicating logic"""
        try:
            # Use the existing scanning infrastructure
            if hasattr(self, 'scan_queue') and hasattr(self, 'scan_queue'):
                self.scan_queue.put(path)
            else:
                # If no scan queue system, just mark as ready and let existing validation catch issues
                with QMutexLocker(self.mutex):
                    if path in self.items:
                        item = self.items[path]
                        item.status = QUEUE_STATE_READY
                        item.scan_complete = True
                        log(f"{item.name or os.path.basename(path)}: Marked ready for validation", level="debug", category="scan")
                
                self._schedule_debounced_save([path])
                self._inc_version()
        except Exception as e:
            self.mark_scan_failed(path, f"Rescan queue error: {e}")
    
    def _get_scanning_config(self) -> dict:
        """Get scanning configuration"""
        try:
            settings = QSettings("BBDropUploader", "BBDropGUI")
            return {
                'fast_scan': settings.value('scanning/fast_scan', True, type=bool),
                'pil_sampling': settings.value('scanning/pil_sampling', 2, type=int)
            }
        except Exception:
            return {'fast_scan': True, 'pil_sampling': 2}

    def _get_cover_detection_config(self) -> dict:
        """Get cover photo detection configuration from settings."""
        try:
            settings = QSettings("BBDropUploader", "BBDropGUI")
            if not settings.value('cover/enabled', False, type=bool):
                return {}

            return {
                'filename_enabled': settings.value('cover/filename_enabled', True, type=bool),
                'patterns': settings.value('cover/filename_patterns', DEFAULT_COVER_PATTERNS, type=str),
                'dimension_enabled': settings.value('cover/dimension_enabled', False, type=bool),
                'dimension_differs_enabled': settings.value('cover/dimension_differs_enabled', False, type=bool),
                'dimension_differs_percent': settings.value('cover/dimension_differs_percent', 30, type=int),
                'dimension_min_enabled': settings.value('cover/dimension_min_enabled', False, type=bool),
                'dimension_min_width': settings.value('cover/dimension_min_width', 0, type=int),
                'dimension_min_height': settings.value('cover/dimension_min_height', 0, type=int),
                'dimension_max_enabled': settings.value('cover/dimension_max_enabled', False, type=bool),
                'dimension_max_width': settings.value('cover/dimension_max_width', 0, type=int),
                'dimension_max_height': settings.value('cover/dimension_max_height', 0, type=int),
                'filesize_enabled': settings.value('cover/filesize_enabled', False, type=bool),
                'filesize_min_enabled': settings.value('cover/filesize_min_enabled', False, type=bool),
                'filesize_min_kb': settings.value('cover/filesize_min_kb', 0, type=int),
                'filesize_max_enabled': settings.value('cover/filesize_max_enabled', False, type=bool),
                'filesize_max_kb': settings.value('cover/filesize_max_kb', 0, type=int),
                'max_per_gallery': settings.value('cover/max_per_gallery', 1, type=int),
                'skip_duplicates': settings.value('cover/skip_duplicates', True, type=bool),
                'rule_logic': settings.value('cover/rule_logic', 'any', type=str),
                'also_upload': not settings.value('cover/exclude_from_gallery', False, type=bool),
                'host_id': settings.value('cover/host_id', '', type=str),
            }
        except Exception:
            return {}

    def _inc_version(self):
        """Increment version for change tracking"""
        self._version += 1

    def _emit_scan_status(self):
        """Emit current scan pipeline status for UI display."""
        queue_size = self._scan_queue.qsize()
        pending = (self._status_counts.get(QUEUE_STATE_SCANNING, 0) +
                   self._status_counts.get(QUEUE_STATE_VALIDATING, 0))
        self.scan_status_changed.emit(queue_size, pending)
    
    def _call_on_main(self, fn, delay_ms: int = 0) -> None:
        """Run fn on the GUI thread, asynchronously, from any thread.

        Don't use QTimer.singleShot for this: called from a worker thread
        (threading.Thread or QThread.run) it never fires, because the timer
        belongs to a thread with no event loop. A queued signal to this
        GUI-thread object works everywhere, and from the GUI thread it
        defers just like singleShot(0).
        """
        self._main_thread_call.emit((fn, delay_ms))

    @pyqtSlot(object)
    def _run_main_thread_call(self, payload) -> None:
        fn, delay_ms = payload
        if delay_ms > 0:
            QTimer.singleShot(delay_ms, fn)  # fine here: we're on the GUI thread
        else:
            fn()

    def _schedule_debounced_save(self, paths: List[str]):
        """Schedule a debounced save to prevent overlapping database operations"""
        from PyQt6.QtCore import QThread, QCoreApplication

        # Check if we're on the main thread
        app = QCoreApplication.instance()
        if app and QThread.currentThread() != app.thread():
            # We're not on the main thread, defer to main thread
            self._call_on_main(lambda: self._schedule_debounced_save(paths))
            return

        # Cancel any pending save
        if self._pending_save_timer:
            self._pending_save_timer.stop()
            self._pending_save_timer.deleteLater()
            self._pending_save_timer = None

        # Create new timer for debounced save (only on main thread)
        self._pending_save_timer = QTimer()
        self._pending_save_timer.setSingleShot(True)
        self._pending_save_timer.timeout.connect(lambda: self.save_persistent_queue(paths))
        self._pending_save_timer.start(100)  # 100ms debounce
    
    def get_version(self) -> int:
        """Get current version"""
        with QMutexLocker(self.mutex):
            return self._version
    
    @contextmanager
    def batch_updates(self):
        """Context manager for batching updates"""
        old_batch = self._batch_mode
        self._batch_mode = True
        self._batched_changes.clear()
        try:
            yield
        finally:
            self._batch_mode = old_batch
            if self._batched_changes:
                self.save_persistent_queue(list(self._batched_changes))
            self._batched_changes.clear()
    
    def _save_single_item(self, item):
        """Save a single item without iterating through all items"""
        try:
            item_data = {
                'path': item.path,
                'name': item.name,
                'status': item.status,
                'gallery_url': item.gallery_url,
                'gallery_id': item.gallery_id,
                'progress': item.progress,
                'uploaded_images': item.uploaded_images,
                'total_images': item.total_images,
                'template_name': item.template_name,
                'insertion_order': item.insertion_order,
                'added_time': item.added_time,
                'finished_time': item.finished_time,
                'tab_name': getattr(item, 'tab_name', ''),  # Include tab assignment
                'total_size': int(getattr(item, 'total_size', 0) or 0),
                'avg_width': float(getattr(item, 'avg_width', 0.0) or 0.0),
                'avg_height': float(getattr(item, 'avg_height', 0.0) or 0.0),
                'max_width': float(getattr(item, 'max_width', 0.0) or 0.0),
                'max_height': float(getattr(item, 'max_height', 0.0) or 0.0),
                'min_width': float(getattr(item, 'min_width', 0.0) or 0.0),
                'min_height': float(getattr(item, 'min_height', 0.0) or 0.0),
                'scan_complete': bool(getattr(item, 'scan_complete', False)),
                'uploaded_bytes': int(getattr(item, 'uploaded_bytes', 0) or 0),
                'final_kibps': float(getattr(item, 'final_kibps', 0.0) or 0.0),
                'failed_files': getattr(item, 'failed_files', []),
                'error_message': getattr(item, 'error_message', ''),
                'ext1': getattr(item, 'ext1', ''),
                'ext2': getattr(item, 'ext2', ''),
                'ext3': getattr(item, 'ext3', ''),
                'ext4': getattr(item, 'ext4', ''),
                'image_host_id': getattr(item, 'image_host_id', 'imx'),
                'cover_source_path': getattr(item, 'cover_source_path', None),
                'cover_host_id': getattr(item, 'cover_host_id', None),
                'cover_status': getattr(item, 'cover_status', 'none'),
                'cover_result': getattr(item, 'cover_result', None),
            }

            self.store.bulk_upsert_async([item_data])
            log(f"_save_single_item saved: {item.path}", level="debug", category="queue")
        except Exception as e:
            log(f"Save failed for {item.path}: {e}", level="error", category="database")

    # Statuses worth persisting (transient uploading/validating states are not)
    _PERSISTED_STATES = (
        QUEUE_STATE_READY, QUEUE_STATE_QUEUED, QUEUE_STATE_PAUSED,
        QUEUE_STATE_COMPLETED, QUEUE_STATE_INCOMPLETE, QUEUE_STATE_FAILED,
        QUEUE_STATE_SCANNING, QUEUE_STATE_SCAN_FAILED, QUEUE_STATE_UPLOAD_FAILED,
        # New galleries sit in VALIDATING until the scan worker picks them up;
        # without it a shutdown in that window drops them from the queue.
        QUEUE_STATE_VALIDATING,
    )

    def _collect_items_for_save(self, specific_paths: List[str] | None = None) -> List[dict]:
        """Snapshot persistable items as dicts. Caller must hold self.mutex."""
        if specific_paths:
            items = [self.items[p] for p in specific_paths if p in self.items]
        else:
            items = list(self.items.values())
        return [self._item_to_dict(item) for item in items
                if item.status in self._PERSISTED_STATES]

    def save_persistent_queue(self, specific_paths: List[str] | None = None):
        """Save queue state to database"""
        if self._batch_mode and specific_paths:
            self._batched_changes.update(specific_paths)
            return

        # Snapshot and submit under one mutex hold so executor order matches
        # snapshot order.
        with QMutexLocker(self.mutex):
            queue_data = self._collect_items_for_save(specific_paths)
            try:
                self.store.bulk_upsert_async(queue_data)
            except Exception as e:
                log(f"Database save failed: {e}", level="error", category="database")
    
    def _item_to_dict(self, item: GalleryQueueItem) -> dict:
        """Convert item to dictionary for storage"""
        #log(f"_item_to_dict converting {item.path} with tab_name='{item.tab_name}'", level="debug")
        return {
            'path': item.path,
            'name': item.name,
            'status': item.status,
            'gallery_url': item.gallery_url,
            'gallery_id': item.gallery_id,
            'db_id': item.db_id,
            'progress': item.progress,
            'uploaded_images': item.uploaded_images,
            'total_images': item.total_images,
            'template_name': item.template_name,
            'insertion_order': item.insertion_order,
            'added_time': item.added_time,
            'finished_time': item.finished_time,
            'tab_name': item.tab_name,
            'tab_id': getattr(item, 'tab_id', 1),
            'total_size': item.total_size,
            'avg_width': item.avg_width,
            'avg_height': item.avg_height,
            'max_width': item.max_width,
            'max_height': item.max_height,
            'min_width': item.min_width,
            'min_height': item.min_height,
            'scan_complete': item.scan_complete,
            'uploaded_bytes': item.uploaded_bytes,
            'final_kibps': item.final_kibps,
            'failed_files': item.failed_files,
            'error_message': item.error_message,
            'uploaded_files': list(item.uploaded_files),
            'uploaded_images_data': item.uploaded_images_data,
            'custom1': item.custom1,
            'custom2': item.custom2,
            'custom3': item.custom3,
            'custom4': item.custom4,
            'ext1': item.ext1,
            'ext2': item.ext2,
            'ext3': item.ext3,
            'ext4': item.ext4,
            'source_archive_path': item.source_archive_path,
            'is_from_archive': item.is_from_archive,
            'imx_status': item.imx_status,
            'imx_status_checked': item.imx_status_checked,
            'image_host_id': item.image_host_id,
            'media_type': item.media_type,
            'video_metadata': item.video_metadata,
            'download_links': item.download_links,
            'file_dimensions': item.file_dimensions,
            'cover_source_path': item.cover_source_path,
            'cover_host_id': item.cover_host_id,
            'cover_status': item.cover_status,
            'cover_result': item.cover_result,
        }
    
    def load_persistent_queue(self):
        """Load queue from database"""
        try:
            queue_data = self.store.load_all_items()
        except Exception:
            queue_data = []
        

        for data in queue_data:
            path = _normalize_path(data.get('path', ''))
            status = data.get('status', QUEUE_STATE_READY)
            
            # Skip invalid paths unless completed
            if status != QUEUE_STATE_COMPLETED:
                if not os.path.exists(path) or not os.path.isdir(path):
                    continue
            
            # Create item from data
            item = self._dict_to_item(data)
            self._next_order = max(self._next_order, item.insertion_order + 1)
            self.items[path] = item
        
        self._rebuild_status_counts()
        self.queue_loaded.emit()
    
    def _dict_to_item(self, data: dict) -> GalleryQueueItem:
        """Create item from dictionary"""
        status = data.get('status', QUEUE_STATE_READY)
        if status in [QUEUE_STATE_QUEUED, QUEUE_STATE_UPLOADING,
                      QUEUE_STATE_SCANNING, QUEUE_STATE_VALIDATING]:
            status = QUEUE_STATE_READY
        
        # Ensure completed items have 100% progress
        progress = data.get('progress', 0)
        uploaded_images = data.get('uploaded_images', 0)
        total_images = data.get('total_images', 0)
        if status == 'completed':
            progress = 100
        elif status in [QUEUE_STATE_INCOMPLETE, QUEUE_STATE_FAILED, QUEUE_STATE_UPLOAD_FAILED]:
            # Recalculate progress from uploaded/total images
            if total_images > 0 and uploaded_images > 0:
                progress = int((uploaded_images / total_images) * 100)
            else:
                progress = 0
        
        item = GalleryQueueItem(
            path=data.get('path', ''),
            name=data.get('name'),
            status=status,
            gallery_url=data.get('gallery_url', ''),
            gallery_id=data.get('gallery_id', ''),
            db_id=data.get('db_id'),  # Load database ID from persisted data
            progress=progress,
            uploaded_images=data.get('uploaded_images', 0),
            total_images=data.get('total_images', 0),
            template_name=data.get('template_name', 'default'),
            insertion_order=data.get('insertion_order', self._next_order),
            added_time=data.get('added_time'),
            finished_time=data.get('finished_time'),
            tab_name=data.get('tab_name', 'Main'),
            custom1=data.get('custom1', ''),
            custom2=data.get('custom2', ''),
            custom3=data.get('custom3', ''),
            custom4=data.get('custom4', ''),
            ext1=data.get('ext1', ''),
            ext2=data.get('ext2', ''),
            ext3=data.get('ext3', ''),
            ext4=data.get('ext4', '')
        )

        # Restore optional fields
        for field in ['total_size', 'avg_width', 'avg_height', 'max_width',
                     'max_height', 'min_width', 'min_height', 'scan_complete',
                     'uploaded_bytes', 'final_kibps', 'error_message',
                     'source_archive_path', 'is_from_archive',
                     'imx_status', 'imx_status_checked', 'tab_id', 'image_host_id',
                     'media_type', 'video_metadata', 'download_links', 'file_dimensions',
                     'cover_source_path', 'cover_host_id', 'cover_status', 'cover_result']:
            if field in data:
                setattr(item, field, data[field])

        if 'uploaded_files' in data:
            item.uploaded_files = set(data['uploaded_files'])
        if 'uploaded_images_data' in data:
            item.uploaded_images_data = data['uploaded_images_data']
        if 'failed_files' in data:
            item.failed_files = data['failed_files']
        
        return item
    
    def add_item(self, path: str, name: str | None = None, template_name: str = "default", tab_name: str = "Main", image_host_id: str = "imx") -> bool:
        """Add one gallery to the queue. See add_items."""
        return bool(self.add_items([path], name=name, template_name=template_name,
                                   tab_name=tab_name, image_host_id=image_host_id).added)

    def add_items(self, paths: List[str], name: str | None = None, template_name: str = "default",
                  tab_name: str = "Main", image_host_id: str = "imx") -> "AddResult":
        """Add galleries to the queue; the database assigns their numbers.

        All rows are created in one database call, so adding many folders
        costs one wait, and if the database can't do it the whole batch fails
        once (``AddResult.error``) instead of once per folder. Folders already
        in the queue are skipped. ``name`` applies only to a single path.
        """
        normalized: List[str] = []
        for p in paths:
            p = _normalize_path(p)
            if p not in normalized:
                normalized.append(p)
        log(f"DEBUG: QueueManager.add_items called with {len(normalized)} path(s), tab_name={tab_name}, image_host_id={image_host_id}", level="debug", category="queue")

        # A tab's default template OVERRIDES whatever the caller chose — that
        # is the feature ("the tab default wins with no exceptions"), so it
        # beats the quick-settings combo and the Video tab default alike.
        # None/NULL means "None (Current selection)": leave the caller's value
        # alone. Read outside the mutex — it's a DB round trip.
        tab_default = self.store.get_tab_default_template(tab_name)
        if tab_default:
            log(f"Tab '{tab_name}' default template overrides '{template_name}' with '{tab_default}'",
                level="debug", category="queue")
            template_name = tab_default

        with QMutexLocker(self.mutex):
            todo = [p for p in normalized if p not in self.items]
            orders = {}
            for p in todo:
                orders[p] = self._next_order
                self._next_order += 1
        if not todo:
            return AddResult([], None)

        names = {p: (name if name and len(normalized) == 1 else os.path.basename(p)) for p in todo}

        # The database assigns each gallery's number; BBDrop never guesses it.
        # Outside the mutex: the write waits its turn on the store's save queue.
        rows = [(p, names[p], QUEUE_STATE_VALIDATING, tab_name, orders[p], template_name, image_host_id)
                for p in todo]
        try:
            db_ids = self.store.create_gallery_rows(rows)
        except Exception as e:
            reason = ("no answer from the database within 10 s"
                      if isinstance(e, concurrent.futures.TimeoutError) else (str(e) or type(e).__name__))
            what = f"'{todo[0]}'" if len(todo) == 1 else f"{len(todo)} galleries (first: '{todo[0]}')"
            log(f"Could not add {what}: the database didn't create the row ({reason})",
                level="error", category="queue")
            return AddResult([], reason)

        added: List[str] = []
        with QMutexLocker(self.mutex):
            for p, db_id in zip(todo, db_ids):
                if p in self.items:          # added by another caller meanwhile
                    continue
                self.items[p] = GalleryQueueItem(
                    path=p,
                    name=names[p],
                    status=QUEUE_STATE_VALIDATING,
                    insertion_order=orders[p],
                    db_id=db_id,
                    added_time=time.time(),
                    template_name=template_name,
                    tab_name=tab_name,
                    image_host_id=image_host_id
                )
                self._update_status_count("", QUEUE_STATE_VALIDATING)
                added.append(p)
            if added:
                # Use QTimer to defer database save to prevent blocking GUI thread
                self._schedule_debounced_save(added)
                self._inc_version()

        for p in added:
            self._scan_queue.put(p)
        if added:
            self._emit_scan_status()
        for p in added:
            self._after_add(p, names[p], tab_name)
        return AddResult(added, None)

    def _after_add(self, path: str, gallery_name: str, tab_name: str) -> None:
        """The 'added' hook and file-host 'added' triggers for one new gallery."""
        # Execute "added" hook in background
        from src.processing.hooks_executor import execute_gallery_hooks
        import threading
        def run_added_hook():
            try:
                ext_fields = execute_gallery_hooks(
                    event_type='added',
                    gallery_path=path,
                    gallery_name=gallery_name,
                    tab_name=tab_name,
                    image_count=0  # Not scanned yet
                )
                # Update ext fields if hook returned any
                if ext_fields:
                    with QMutexLocker(self.mutex):
                        if path in self.items:
                            for key, value in ext_fields.items():
                                setattr(self.items[path], key, value)
                            self._schedule_debounced_save([path])
                    log(f"Updated fields from 'gallery added' hook: {ext_fields}", level="info", category="hooks")
                    # Emit signal through parent if available
                    if hasattr(self, 'parent') and self.parent and hasattr(self.parent, 'on_ext_fields_updated'):
                        self.parent.on_ext_fields_updated(path, ext_fields)
            except Exception as e:
                log(f"Error executing added hook: {e}", level="warning", category="hooks")

        threading.Thread(target=run_added_hook, daemon=True).start()

        # Check for file host auto-upload triggers (on_added)
        try:
            from src.core.file_host_config import get_config_manager
            config_manager = get_config_manager()
            triggered_hosts = config_manager.get_hosts_by_trigger('added')

            if triggered_hosts:
                log(f"Added trigger: queuing {list(triggered_hosts.keys())}",
                    level="debug", category="file_hosts")

                upload_ids = queue_file_host_uploads_for_gallery(
                    self.store,
                    gallery_path=path,
                    host_ids=list(triggered_hosts.keys()),
                )
                for host_id, host_config in triggered_hosts.items():
                    upload_id = upload_ids.get(host_id)
                    if not upload_id:
                        log(
                            f"Failed to queue file host upload for {path} to {host_config.name}",
                            level="warning", category="file_hosts",
                        )
        except Exception as e:
            log(f"Error checking file host triggers on gallery added: {e}", level="error", category="file_hosts")


    def start_item(self, path: str) -> bool:
        """Queue an item for upload"""
        with QMutexLocker(self.mutex):
            if path not in self.items:
                return False
            
            item = self.items[path]
            if item.status not in [QUEUE_STATE_READY, QUEUE_STATE_PAUSED, QUEUE_STATE_INCOMPLETE]:
                return False
            
            old_status = item.status
            item.status = QUEUE_STATE_QUEUED
            self._update_status_count(old_status, QUEUE_STATE_QUEUED)
            self.queue.put(item)
            self._schedule_debounced_save([path])
            self._inc_version()
            return True
    
    def get_next_item(self) -> Optional[GalleryQueueItem]:
        """Get next queued item"""
        try:
            item = self.queue.get_nowait()
            if item.path in self.items:
                if self.items[item.path].status in [QUEUE_STATE_QUEUED, QUEUE_STATE_UPLOADING]:
                    return item
            return self.get_next_item()  # Try next
        except queue.Empty:
            return None
    
    def update_custom_field(self, path: str, field_name: str, value: str):
        """Update a custom field for an item"""
        with QMutexLocker(self.mutex):
            if path in self.items and field_name in ['custom1', 'custom2', 'custom3', 'custom4']:
                # Update in-memory item
                getattr(self.items[path], field_name, '')
                setattr(self.items[path], field_name, value)

                # Update in database
                self.store.update_item_custom_field(path, field_name, value)

                self._inc_version()

                return True
        return False

    def update_item_status(self, path: str, status: str,
                           only_if: Optional[str] = None) -> bool:
        """Update item status.

        With only_if, the status changes only when the current status equals
        it (checked under the same lock as the write). Returns True when the
        status was written, False when the path is missing or only_if differs.
        """
        path = _normalize_path(path)
        with QMutexLocker(self.mutex):
            if path in self.items:
                if only_if is not None and self.items[path].status != only_if:
                    return False
                old_status = self.items[path].status
                self.items[path].status = status

                # When marking as completed, ensure progress is 100%
                if status == "completed":
                    self.items[path].progress = 100

                self._update_status_count(old_status, status)

                # Critical transitions get immediate synchronous save
                # to prevent data loss on crash/close
                critical_statuses = {
                    QUEUE_STATE_COMPLETED, QUEUE_STATE_FAILED,
                    QUEUE_STATE_UPLOAD_FAILED,
                }
                if status in critical_statuses:
                    item_data = self._item_to_dict(self.items[path])
                    try:
                        self.store.bulk_upsert([item_data])
                    except Exception as e:
                        log(f"Critical save failed for {path}: {e}",
                            level="error", category="database")
                elif not self._batch_mode:
                    self._schedule_debounced_save([path])
                else:
                    # In batch mode, just add to batched changes
                    self._batched_changes.add(path)

                self._inc_version()

                if old_status != status:
                    # Emit signal asynchronously to avoid timer conflicts
                    self._call_on_main(lambda: self.status_changed.emit(path, old_status, status))
                return True
        return False

    def remove_item(self, path: str) -> bool:
        """Remove item from queue"""
        return bool(self.remove_items([path]))

    def remove_items(self, paths: List[str]) -> List[str]:
        """Take galleries out of the queue and queue their database delete at once.

        The one place galleries are removed. Uploading galleries are skipped.
        The delete is queued immediately, so a re-add of the same folder always
        lands after it. Emits galleries_removed with the removed numbers.
        Returns the removed (normalised) paths.
        """
        removed: List[str] = []
        removed_ids: List[int] = []
        with QMutexLocker(self.mutex):
            for path in paths:
                path = _normalize_path(path)
                item = self.items.get(path)
                if item is None or item.status == QUEUE_STATE_UPLOADING:
                    continue
                self._update_status_count(item.status, "")
                del self.items[path]
                removed.append(path)
                if item.db_id:
                    removed_ids.append(item.db_id)
            if removed:
                self._renumber_items()
                self._inc_version()

        if removed:
            try:
                self.store._executor.submit(self.store.delete_by_paths, removed)
            except (RuntimeError, AttributeError):
                pass
            if removed_ids:
                self.galleries_removed.emit(removed_ids)
        return removed
    
    def get_all_items(self) -> List[GalleryQueueItem]:
        """Get all items sorted by order"""
        with QMutexLocker(self.mutex):
            return sorted(self.items.values(), key=lambda x: x.insertion_order)
    
    def get_item(self, path: str) -> Optional[GalleryQueueItem]:
        """Get specific item"""
        path = _normalize_path(path)
        with QMutexLocker(self.mutex):
            return self.items.get(path)

    def update_gallery_name(self, path: str, new_name: str) -> bool:
        """Update gallery display name"""
        with QMutexLocker(self.mutex):
            if path not in self.items:
                return False

            self.items[path].name
            self.items[path].name = new_name
            self._schedule_debounced_save([path])

            self._inc_version()

            return True

    def _rebuild_status_counts(self):
        """Rebuild status counters"""
        self._status_counts.clear()
        for item in self.items.values():
            status = item.status
            self._status_counts[status] = self._status_counts.get(status, 0) + 1
    
    def _update_status_count(self, old: str, new: str):
        """Update status counters"""
        if old:
            self._status_counts[old] = max(0, self._status_counts.get(old, 0) - 1)
        if new:
            self._status_counts[new] = self._status_counts.get(new, 0) + 1
    
    def _renumber_items(self):
        """Renumber insertion orders"""
        sorted_items = sorted(self.items.values(), key=lambda x: x.insertion_order)
        for i, item in enumerate(sorted_items, 1):
            item.insertion_order = i
        self._next_order = len(self.items) + 1
    
    
    def shutdown(self):
        """Shutdown queue manager.

        Ends with one blocking save of every item. A pending debounced save
        can't be relied on: this runs on ShutdownWorker's thread (the GUI
        thread's timer can't be stopped or awaited from here), and a save
        requested from a worker thread may not have reached the GUI thread
        yet. The snapshot is taken and submitted to the store's executor
        under the mutex (so submission order matches snapshot order and an
        older queued async save can't overwrite this one), then we wait for
        it to finish outside the mutex.
        """
        try:
            with QMutexLocker(self.mutex):
                queue_data = self._collect_items_for_save()
                future = self.store.submit_upsert_ordered(queue_data)
            if future is None:
                self.store.bulk_upsert(queue_data)  # executor gone: nothing queued to overtake
            else:
                future.result(timeout=30)
        except Exception as e:
            log(f"Final queue save failed or timed out: {e}", level="error", category="database")

        self._scan_worker_running = False
        try:
            self._scan_queue.put(None, timeout=1.0)
        except (queue.Full, AttributeError):
            pass
        if self._scan_worker and self._scan_worker.is_alive():
            self._scan_worker.join(timeout=2.0)