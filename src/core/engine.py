"""
Core upload engine shared by CLI and GUI.

This module centralizes the upload loop, retries, and statistics aggregation,
so both the CLI (`bbdrop.py`) and GUI (`bbdrop_gui.py`) can use the same logic
without duplication.
"""

from __future__ import annotations

import os
import time
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import threading
from typing import Callable, Optional, Tuple, List, Dict, Any, Set

from src.utils.file_sort import explorer_sort
from src.utils.format_utils import format_binary_size, format_binary_rate
from src.utils.logger import log
from src.utils.sampling_utils import read_image_size
from src.utils.log_entry import DONE, RETRY, WARN, entry, gallery_ref
from src.network.image_host_client import ImageHostClient

# IMX thumbnail size ID for 600 px; covers always use it (see the IMX API update design, section 4)
COVER_THUMBNAIL_SIZE = 5


def cover_result_from_response(response: Optional[Dict[str, Any]], path: str) -> Dict[str, Any]:
    """Turn a normalized ``upload_image`` response into a per-cover result dict.

    Success gives ``{'status': 'success', 'bbcode', 'image_url', 'thumb_url', 'source_path'}``
    (BBCode built from the two URLs when the host sent none); anything else gives
    ``{'status': 'failed', 'error', 'source_path'}``.
    """
    if not response or response.get('status') != 'success':
        if response:
            log(f"Cover upload rejected, raw response: {response}", level="debug", category="uploads")
        error = (response or {}).get('error') or 'no error message from the host'
        return {'status': 'failed', 'error': str(error), 'source_path': path}
    data = response.get('data') or {}
    image_url = data.get('image_url') or ''
    thumb_url = data.get('thumb_url') or ''
    bbcode = data.get('bbcode') or ''
    if not bbcode and image_url and thumb_url:
        bbcode = f"[URL={image_url}][IMG]{thumb_url}[/IMG][/URL]"
    return {
        'status': 'success',
        'bbcode': bbcode,
        'image_url': image_url,
        'thumb_url': thumb_url,
        'source_path': path,
    }


def complete_image_record(
    data: Dict[str, Any],
    image_path: str,
    dimensions: Optional[Dict[str, Tuple[int, int]]] = None,
    stamp_upload_time: bool = False,
) -> None:
    """Fill a per-image result dict with what the record file must describe.

    Width and height come from the scan's map when it has them, else from the
    file header (a restart loses the map, and the scan skips a folder with an
    invalid file); a 0 already in ``data`` is replaced the same way.
    ``size_bytes`` is set when missing. With ``stamp_upload_time`` the dict gets
    ``uploaded_ts``, the moment the host answered with success; it is never
    overwritten once set.
    """
    if stamp_upload_time and not data.get('uploaded_ts'):
        data['uploaded_ts'] = int(time.time())
    if not (data.get('width') and data.get('height')):
        width, height = (dimensions or {}).get(os.path.basename(image_path), (0, 0))
        if not (width and height):
            width, height = read_image_size(image_path)
        data['width'], data['height'] = int(width or 0), int(height or 0)
    if not data.get('size_bytes'):
        try:
            data['size_bytes'] = os.path.getsize(image_path)
        except OSError:
            data.setdefault('size_bytes', 0)


class AtomicCounter:
    """Thread-safe byte counter for tracking upload progress across multiple threads."""

    def __init__(self):
        self._value = 0
        self._lock = threading.Lock()

    def add(self, amount: int) -> None:
        """Add bytes to counter (thread-safe)."""
        with self._lock:
            self._value += amount

    def get(self) -> int:
        """Get current value (thread-safe)."""
        with self._lock:
            return self._value

    def reset(self) -> None:
        """Reset counter to zero (thread-safe)."""
        with self._lock:
            self._value = 0


class ByteCountingCallback:
    """Callback wrapper that tracks upload progress deltas and updates global counter."""

    def __init__(self, global_counter: Optional[AtomicCounter] = None,
                 gallery_counter: Optional[AtomicCounter] = None,
                 worker_thread: Optional[Any] = None):
        """Initialize with optional global counter.

        Args:
            global_counter: Tracks bytes across ALL galleries (used by Speed box)
            gallery_counter: Ignored (per-gallery tracking removed)
            worker_thread: Ignored (not needed)
        """
        self.global_counter = global_counter
        self.last_bytes = 0

    def __call__(self, bytes_read: int, total_size: int) -> None:
        """Called by pycurl during upload transmission."""
        delta = bytes_read - self.last_bytes
        if delta > 0 and self.global_counter:
            self.global_counter.add(delta)
            self.last_bytes = bytes_read


# Type aliases for callbacks
ProgressCallback = Callable[[int, int, int, str], None]
SoftStopCallback = Callable[[], bool]
ImageUploadedCallback = Callable[[str, Dict[str, Any], int], None]


class UploadEngine:
    """Shared engine for uploading a folder as a gallery.

    The engine expects an `uploader` object implementing the ImageHostClient ABC.
    """

    def __init__(self, uploader: ImageHostClient, rename_worker: Any = None,
                 global_byte_counter: Optional[AtomicCounter] = None,
                 gallery_byte_counter: Optional[AtomicCounter] = None,
                 worker_thread: Optional[Any] = None):
        """Initialize upload engine with counters.

        Args:
            uploader: Uploader instance
            rename_worker: Optional rename worker
            global_byte_counter: Persistent counter tracking ALL galleries
            gallery_byte_counter: Per-gallery counter (reset after each gallery)
            worker_thread: Optional worker thread reference for bandwidth emission
        """
        self.uploader = uploader
        self.rename_worker = rename_worker
        self.global_byte_counter = global_byte_counter or AtomicCounter()
        self.gallery_byte_counter = gallery_byte_counter  # Can be None
        self.worker_thread = worker_thread

    def _is_gallery_unnamed(self, gallery_id: str) -> bool:
        """Check if gallery is in the unnamed galleries list."""
        try:
            from src.storage.gallery_management import get_unnamed_galleries
            unnamed_galleries = get_unnamed_galleries()
            return gallery_id in unnamed_galleries
        except Exception as e:
            log(f"Failed to check gallery rename status: {e}", level="error", category="engine")
            return False

    def _create_gallery_with(
        self,
        image_path: str,
        gallery_name: Optional[str],
        thumbnail_size: int,
        thumbnail_format: int,
        progress_callback: Any,
    ) -> Tuple[Dict[str, Any], bool]:
        """Upload the first image with create_gallery=True, naming the gallery in that request.

        If the host rejects the name, retry once without a name so the upload still
        succeeds and the caller can rename later. A rejection is either an error response
        or (the client raises on any non-200) an exception, in both cases with
        ``gallery_name`` in the text. Other exceptions propagate unchanged.

        Returns ``(response, named)``; ``named`` is True only when a name was sent, no
        retry happened and the API reported the gallery name back. After a retry the
        reported name is the host's default ("untitled gallery"), so it never counts.
        The caller is responsible for checking ``response['status']``.
        """
        def attempt(name: Optional[str]) -> Dict[str, Any]:
            return self.uploader.upload_image(
                image_path,
                create_gallery=True,
                thumbnail_size=thumbnail_size,
                thumbnail_format=thumbnail_format,
                progress_callback=progress_callback,
                gallery_name=name,
            )

        def rejected_name(error_text: str) -> bool:
            return gallery_name is not None and 'gallery_name' in error_text.lower()

        retried = False
        try:
            response = attempt(gallery_name)
            error_text = str(response.get('error') or '')
            if response.get('status') == 'error' and rejected_name(error_text):
                retried = True
        except Exception as e:
            if not rejected_name(str(e)):
                raise
            error_text = str(e)
            retried = True
        if retried:
            log(
                f"Host rejected gallery name '{gallery_name}' ({error_text}); retrying without a name",
                level="warning",
                category="uploads",
            )
            response = attempt(None)
        data = response.get('data') or {}
        named = bool(gallery_name) and not retried and bool(data.get('gallery_name'))
        return response, named

    def _upload_cover_file(
        self,
        image_path: str,
        gallery_id: Optional[str],
        create: bool,
        gallery_name: Optional[str],
        thumbnail_format: int,
        progress_callback: Any,
    ) -> Tuple[Dict[str, Any], bool]:
        """Upload one cover image with the 600 px size (size ID 5) and build its result dict.

        With ``create`` the cover is the first upload of a new gallery and carries the
        gallery name; otherwise it joins ``gallery_id``. Never raises: any failure comes
        back as ``{'status': 'failed', 'error', 'source_path'}``.

        Returns ``(result, named)``. On a successful create the result also carries a
        private ``gallery_id`` key for the caller to consume and remove.
        """
        try:
            if create:
                response, named = self._create_gallery_with(
                    image_path, gallery_name, COVER_THUMBNAIL_SIZE, thumbnail_format, progress_callback,
                )
            else:
                response = self.uploader.upload_image(
                    image_path,
                    gallery_id=gallery_id,
                    thumbnail_size=COVER_THUMBNAIL_SIZE,
                    thumbnail_format=thumbnail_format,
                    progress_callback=progress_callback,
                )
                named = False
        except Exception as e:
            return {'status': 'failed', 'error': f"Upload error: {e}", 'source_path': image_path}, False

        result = cover_result_from_response(response, image_path)
        if result['status'] != 'success':
            return result, False
        if create:
            result['gallery_id'] = (response.get('data') or {}).get('gallery_id')
        return result, named

    def run(
        self,
        folder_path: str,
        gallery_name: Optional[str],
        thumbnail_size: int,
        thumbnail_format: int,
        max_retries: int,
        parallel_batch_size: int,
        template_name: str,
        # Resume support from GUI; pass empty for CLI
        already_uploaded: Optional[Set[str]] = None,
        # Existing gallery ID for resume/append operations
        existing_gallery_id: Optional[str] = None,
        # Pre-calculated dimensions from scanning (optional, will calculate if not provided)
        precalculated_dimensions: Optional[Dict[str, float]] = None,
        # Cover photo exclusion: filenames (basenames) to skip from gallery upload
        exclude_cover_files: Optional[List[str]] = None,
        # Covers uploaded through the host client at size 5 (600 px), ahead of the gallery
        # images. Absolute paths are used as is; relative ones are joined to folder_path.
        cover_files: Optional[List[str]] = None,
        cover_thumbnail_format: int = 2,
        # When set, covers go into this gallery after the main pass instead of
        # creating or joining the gallery being uploaded.
        cover_gallery_id: Optional[str] = None,
        # BBDrop's gallery number (the # column), for log lines; None when unknown
        gallery_number: Optional[int] = None,
        # Callbacks (all optional)
        on_progress: Optional[ProgressCallback] = None,
        should_soft_stop: Optional[SoftStopCallback] = None,
        on_image_uploaded: Optional[ImageUploadedCallback] = None,
        # Called with each per-cover result as soon as it exists, so the caller can store it
        # before the images finish. An exception raised by it is logged and ignored.
        on_cover_uploaded: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        start_time = time.time()
        if not os.path.exists(folder_path):
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        # Gather image files
        image_extensions = ('.jpg', '.jpeg', '.png', '.gif')
        all_image_files: List[str] = explorer_sort([
            f for f in os.listdir(folder_path)
            if f.lower().endswith(image_extensions) and os.path.isfile(os.path.join(folder_path, f))
        ])

        # Exclude cover files from gallery upload (cover-only, not also-upload)
        if exclude_cover_files:
            exclude_set = set(exclude_cover_files)
            all_image_files = [f for f in all_image_files if f not in exclude_set]

        cover_paths: List[str] = [
            os.path.abspath(os.path.join(folder_path, c)) for c in (cover_files or []) if c
        ]

        if not all_image_files and not cover_paths:
            raise ValueError(f"No image files found in {folder_path}")

        # Skip files over host's max file size limit
        host_config = getattr(self.uploader, 'config', None)
        max_mb = getattr(host_config, 'max_file_size_mb', None) if host_config else None
        if max_mb:
            max_bytes = max_mb * 1024 * 1024
            oversized = set()
            for f in all_image_files:
                try:
                    if os.path.getsize(os.path.join(folder_path, f)) > max_bytes:
                        oversized.add(f)
                        log(f"Skipping {f}: exceeds {max_mb}MB limit",
                            level="warning", category="uploads")
                except OSError:
                    pass
            if oversized:
                all_image_files = [f for f in all_image_files if f not in oversized]

        # Resume: exclude already-uploaded files
        already_uploaded = already_uploaded or set()
        image_files: List[str] = [f for f in all_image_files if f not in already_uploaded]

        original_total_images = len(all_image_files)

        # Use per-file dimensions from scan if available on the item
        image_dimensions_map: Dict[str, Tuple[int, int]] = getattr(
            precalculated_dimensions, 'file_dimensions', {}
        ) or {}
        total_size = 0
        for f in all_image_files:
            fp = os.path.join(folder_path, f)
            try:
                total_size += os.path.getsize(fp)
            except OSError:
                pass

        # Determine gallery name
        if not gallery_name:
            gallery_name = os.path.basename(folder_path)
        original_name = gallery_name
        # Who and what the gallery-level log lines name
        who = getattr(getattr(self.uploader, 'config', None), 'name', None)
        if not isinstance(who, str) or not who:
            who = "Image host"
        gref = gallery_ref(gallery_number, original_name or os.path.basename(str(folder_path)))
        # Sanitize gallery name using the uploader's per-host rules
        if hasattr(self.uploader, 'sanitize_gallery_name'):
            gallery_name = self.uploader.sanitize_gallery_name(gallery_name)
            if original_name != gallery_name:
                log(f"Sanitized gallery name: '{original_name}' -> '{gallery_name}'", level="debug", category="uploads")

        # Use existing gallery or create new one
        gallery_id: Optional[str] = existing_gallery_id
        named = False
        initial_completed = 0
        initial_uploaded_size = 0
        preseed_images: List[Dict[str, Any]] = []
        files_to_upload: List[str]

        cover_results: List[Dict[str, Any]] = []

        def maybe_soft_stopping() -> bool:
            return bool(should_soft_stop and should_soft_stop())

        def record_cover(res: Dict[str, Any]) -> None:
            """Keep a cover result and hand a copy to the caller's callback."""
            cover_results.append(res)
            if on_cover_uploaded:
                try:
                    on_cover_uploaded(dict(res))
                except Exception as e:
                    log(f"on_cover_uploaded callback failed: {e}", level="warning", category="uploads")

        def upload_cover(cover_path: str, target_gallery_id: Optional[str], create: bool) -> None:
            """Upload one cover, record its result, and adopt the gallery it created."""
            nonlocal gallery_id, named
            if not create and maybe_soft_stopping():
                record_cover({'status': 'failed', 'error': 'Skipped: upload stopped', 'source_path': cover_path})
                return
            started = time.time()
            res, cover_named = self._upload_cover_file(
                cover_path,
                target_gallery_id,
                create,
                gallery_name,
                cover_thumbnail_format,
                ByteCountingCallback(self.global_byte_counter, self.gallery_byte_counter, self.worker_thread),
            )
            created_id = res.pop('gallery_id', None)
            record_cover(res)
            if res.get('status') == 'success':
                log(f"Uploaded cover (in {time.time() - started:.3f}s): {cover_path}  ({res.get('image_url', '')})", level="debug", category="uploads:file")
                if create and created_id:
                    gallery_id = created_id
                    named = cover_named
            else:
                log(f"Cover upload failed: {cover_path} - {res.get('error')}", level="warning", category="uploads")

        if gallery_id:
            # Resume/append to existing gallery - no need to create new one
            log(f"Resuming/appending to existing gallery: {gallery_id}", level="info", category="uploads")
            if not cover_gallery_id:
                for cover_path in cover_paths:
                    upload_cover(cover_path, gallery_id, False)
            files_to_upload = image_files
            # Set initial completed to the number of already-uploaded files for correct progress
            initial_completed = len(already_uploaded)
            # Keep uploaded_size at 0 since we're only tracking this session's uploads
            initial_uploaded_size = 0
        else:
            # Create new gallery via API by uploading the first image (faster, avoids web login delays)
            # CRITICAL: Clear pycurl API cookies to prevent gallery_id reuse from previous uploads
            # (Web session cookies are separate and should NOT be cleared here)
            if hasattr(self.uploader, 'clear_api_cookies'):
                self.uploader.clear_api_cookies()

            # Covers go first: the first one that succeeds creates and names the gallery,
            # the rest join it. If none succeeds, the first regular image creates it below.
            if not cover_gallery_id:
                for cover_path in cover_paths:
                    upload_cover(cover_path, gallery_id, not gallery_id)

            if gallery_id:
                # A cover created (and, when the API allows, named) the gallery; every image still needs uploading
                files_to_upload = image_files
                initial_completed = 0
                initial_uploaded_size = 0
            else:
                if not image_files:
                    raise Exception(
                        "Failed to create gallery: no cover uploaded and no gallery images to upload "
                        f"({'; '.join(str(r.get('error')) for r in cover_results) or 'no files'})"
                    )
                first_file = image_files[0]
                first_image_path = os.path.join(folder_path, first_file)
                first_upload_start = time.time()
                first_response, named = self._create_gallery_with(
                    first_image_path,
                    gallery_name,
                    thumbnail_size,
                    thumbnail_format,
                    ByteCountingCallback(self.global_byte_counter, self.gallery_byte_counter, self.worker_thread),
                )
                first_upload_duration = time.time() - first_upload_start
                if first_response.get('status') != 'success':
                    log(f"Gallery create rejected, raw response: {first_response}", level="debug", category="uploads")
                    raise Exception(f"Failed to create gallery: {first_response.get('error') or 'no error message from the host'}")
                gallery_id = first_response['data'].get('gallery_id')
                # Stamp time and size before the callback hands the dict to the DB save
                complete_image_record(first_response['data'], first_image_path,
                                      image_dimensions_map, stamp_upload_time=True)
                preseed_images = [first_response['data']]
                # Log first image success with URL
                try:
                    first_url = first_response['data'].get('image_url', '')
                    log(f"Uploaded (in {first_upload_duration:.3f}s): {first_image_path}  ({first_url})", level="debug", category="uploads:file")
                except Exception:
                    pass
                # First image uploaded - set counters and files_to_upload
                files_to_upload = image_files[1:]  # Remaining files after first
                initial_completed = 1
                try:
                    initial_uploaded_size = os.path.getsize(first_image_path)
                except Exception:
                    initial_uploaded_size = 0
                # Report the first image upload so GUI resume/merge includes it
                if on_image_uploaded:
                    try:
                        on_image_uploaded(first_file, first_response['data'], initial_uploaded_size)
                    except Exception as e:
                        log(f"on_image_uploaded callback failed: {e}", level="error", category="uploads")
        if named:
            log(f"Gallery {gallery_id} named via API: '{gallery_name}'", level="debug", category="renaming")
        # Queue gallery rename for background processing to avoid blocking uploads
        # (skipped when the API already named the gallery at creation)
        if self.uploader.supports_gallery_rename() and gallery_name and gallery_id and not named and (not existing_gallery_id or self._is_gallery_unnamed(gallery_id)):
            try:
                last_method = getattr(self.uploader, 'last_login_method', None)
            except Exception:
                last_method = None

            if self.rename_worker:
                # Always try RenameWorker first (it will fallback internally if needed)
                log(f"Queuing gallery rename via RenameWorker (login method: {last_method})", level="debug", category="renaming")
                self.rename_worker.queue_rename(gallery_id, gallery_name)
            else:
                # No rename worker; queue for later auto-rename
                try:
                    from src.storage.gallery_management import save_unnamed_gallery
                    save_unnamed_gallery(gallery_id, gallery_name)
                    log(f"Queued gallery for auto-rename: '{gallery_name}' (no RenameWorker)", level="debug", category="renaming")
                except Exception as e:
                    log(f"Failed to queue gallery for auto-rename: {e}", level="error", category="renaming")
        # Emit an initial progress update
        if on_progress:
            percent_once = int((initial_completed / max(original_total_images, 1)) * 100)
            current_file = (first_file if 'first_file' in locals() else image_files[0] if image_files else "")
            on_progress(initial_completed, original_total_images, percent_once, current_file)

        # Container for results
        results: Dict[str, Any] = {
            'images': list(preseed_images),
        }

        def upload_single_image(image_file: str) -> Tuple[str, Optional[Dict[str, Any]], Optional[str], Optional[float], str]:
            image_path = os.path.join(folder_path, image_file)
            try:
                upload_start = time.time()

                response = self.uploader.upload_image(
                    image_path,
                    gallery_id=gallery_id,
                    thumbnail_size=thumbnail_size,
                    thumbnail_format=thumbnail_format,
                    progress_callback=ByteCountingCallback(self.global_byte_counter, self.gallery_byte_counter, self.worker_thread),
                    gallery_name=gallery_name,
                )
                upload_duration = time.time() - upload_start
                if response.get('status') == 'success':
                    # On this worker thread, before the callback sees the dict
                    complete_image_record(response['data'], image_path,
                                          image_dimensions_map, stamp_upload_time=True)
                    return image_file, response['data'], None, upload_duration, image_path
                log(f"Upload of {image_file} rejected, raw response: {response}", level="debug", category="uploads")
                return image_file, None, f"API error: {response.get('error') or 'no error message from the host'}", None, image_path
            except Exception as e:
                return image_file, None, f"Upload error: {e}", None, image_path

        # Concurrency loop
        uploaded_images: List[Tuple[str, Dict[str, Any]]] = []
        failed_images: List[Tuple[str, str]] = []
        file_position = {fname: idx for idx, fname in enumerate(all_image_files)}

        # Track concurrent uploads for visibility
        active_uploads = 0
        max_concurrent_seen = 0

        with ThreadPoolExecutor(max_workers=parallel_batch_size) as executor:
            remaining: List[str] = list(files_to_upload)
            futures_map: Dict[concurrent.futures.Future, str] = {}
            # Prime pool
            for _ in range(min(parallel_batch_size, len(remaining))):
                img = remaining.pop(0)
                futures_map[executor.submit(upload_single_image, img)] = img
                active_uploads += 1

            max_concurrent_seen = len(futures_map)
            #if on_log:
            #    on_log(f"[concurrency] Primed pool with {len(futures_map)} initial uploads")

            while futures_map:
                # Log current concurrency before waiting
                current_active = len(futures_map)
                if current_active > max_concurrent_seen:
                    max_concurrent_seen = current_active
                done, _ = concurrent.futures.wait(list(futures_map.keys()), return_when=concurrent.futures.FIRST_COMPLETED)
                for fut in done:
                    img = futures_map.pop(fut)
                    active_uploads -= 1
                    image_file, image_data, error, upload_duration, image_path = fut.result()
                    if image_data:
                        uploaded_images.append((image_file, image_data))
                        # Per-image success log (categorized)
                        try:
                            img_url = image_data.get('image_url', '')
                            duration_str = f"{upload_duration:.3f}" if upload_duration is not None else "?.???"
                            url_suffix = f"  ({img_url})" if img_url else ""
                            log(f"Uploaded (in {duration_str}s): {image_path}{url_suffix}", level="debug", category="uploads:file")
                        except Exception:
                            pass
                        # Per-image callback for resume-aware consumers
                        if on_image_uploaded:
                            try:
                                size_bytes = os.path.getsize(os.path.join(folder_path, image_file))
                            except Exception:
                                size_bytes = 0
                            on_image_uploaded(image_file, image_data, size_bytes)
                    else:
                        failed_images.append((image_file, error or "unknown error"))
                        # Log the failure immediately with clear error indication
                        log(f"✗ Upload failed: {image_file} - {error or 'unknown error'}", level="debug", category="uploads:file")
                    # Progress
                    completed_count = initial_completed + len(uploaded_images)
                    if on_progress:
                        percent = int((completed_count / max(original_total_images, 1)) * 100)
                        on_progress(completed_count, original_total_images, percent, image_file)
                    # Queue next if not soft-stopping
                    if remaining and not maybe_soft_stopping():
                        nxt = remaining.pop(0)
                        futures_map[executor.submit(upload_single_image, nxt)] = nxt
                        active_uploads += 1

        # Retries
        retry_count = 0
        while failed_images and retry_count < max_retries and not maybe_soft_stopping():
            retry_count += 1
            retry_failed: List[Tuple[str, str]] = []
            log(entry(RETRY, gref, who=who,
                      note=f"retrying {len(failed_images)} images, attempt {retry_count} of {max_retries}",
                      details=[("", f"{f}: {r}") for f, r in failed_images]),
                level="info", category="uploads")
            with ThreadPoolExecutor(max_workers=parallel_batch_size) as executor:
                remaining = [img for img, _ in failed_images]
                futures_map = {executor.submit(upload_single_image, img): img for img in remaining[:parallel_batch_size]}
                remaining = remaining[parallel_batch_size:]
                while futures_map:
                    done, _ = concurrent.futures.wait(list(futures_map.keys()), return_when=concurrent.futures.FIRST_COMPLETED)
                    for fut in done:
                        img = futures_map.pop(fut)
                        image_file, image_data, error, upload_duration, image_path = fut.result()
                        if image_data:
                            uploaded_images.append((image_file, image_data))
                            if on_image_uploaded:
                                try:
                                    size_bytes = os.path.getsize(os.path.join(folder_path, image_file))
                                except Exception:
                                    size_bytes = 0
                                on_image_uploaded(image_file, image_data, size_bytes)
                            # Per-image success log (retry path)
                            try:
                                img_url = image_data.get('image_url', '')
                                duration_str = f"{upload_duration:.3f}" if upload_duration is not None else "?.???"
                                url_suffix = f"  ({img_url})" if img_url else ""
                                log(f"Retry successful (in {duration_str}s): {image_path}{url_suffix}", level="debug", category="uploads:file")
                            except Exception:
                                pass
                        else:
                            retry_failed.append((image_file, error or "unknown error"))
                            log(f"✗ Retry failed: {image_file} - {error or 'unknown error'}", level="debug", category="uploads")
                        completed_count = initial_completed + len(uploaded_images)
                        if on_progress:
                            percent = int((completed_count / max(original_total_images, 1)) * 100)
                            on_progress(completed_count, original_total_images, percent, image_file)
                        if remaining:
                            nxt = remaining.pop(0)
                            futures_map[executor.submit(upload_single_image, nxt)] = nxt
            failed_images = retry_failed

        # Dedicated cover gallery: covers cannot create it, so they follow the main pass
        if cover_gallery_id:
            for cover_path in cover_paths:
                upload_cover(cover_path, cover_gallery_id, False)

        # Log concurrency summary
        #if on_log:
        #    on_log(f"[concurrency] Upload complete - max concurrent uploads seen: {max_concurrent_seen}/{parallel_batch_size}")

        # Sort by original order
        uploaded_images.sort(key=lambda x: file_position.get(x[0], 10**9))
        for _, image_data in uploaded_images:
            results['images'].append(image_data)

        # Use dynamic gallery URL from uploader (multi-host support)
        # Calculate now after loop in case gallery_id was set during uploads
        if gallery_id:
            gallery_url = self.uploader.get_gallery_url(gallery_id, gallery_name=gallery_name)
            results['gallery_url'] = gallery_url
        else:
            gallery_url = results.get('gallery_url', '')

        # Batch result fetch: hosts like Turbo upload per-image (JSON success only)
        # then fetch the result page ONCE at the end for all BBCode/URLs/gallery_id.
        if hasattr(self.uploader, 'fetch_batch_results'):
            try:
                batch = self.uploader.fetch_batch_results()
                if batch:
                    if batch.get('gallery_id'):
                        gallery_id = batch['gallery_id']
                        gallery_url = self.uploader.get_gallery_url(gallery_id, gallery_name=gallery_name)
                        results['gallery_url'] = gallery_url
                    # Merge per-image BBCode/URLs by filename
                    batch_by_name = {
                        img['original_filename'].lower(): img
                        for img in batch.get('images', [])
                        if img.get('original_filename')
                    }
                    if batch_by_name:
                        for image_data in results['images']:
                            fname = (image_data.get('original_filename') or image_data.get('filename') or '').lower()
                            if fname in batch_by_name:
                                b = batch_by_name[fname]
                                image_data['bbcode'] = b.get('bbcode') or image_data.get('bbcode')
                                image_data['image_url'] = b.get('image_url') or image_data.get('image_url')
                                image_data['thumb_url'] = b.get('thumb_url') or image_data.get('thumb_url')
            except Exception as e:
                log(f"Failed to fetch batch results: {e}", level="error", category="uploads")

        # Stats
        end_time = time.time()
        upload_time = end_time - start_time
        try:
            uploaded_size = initial_uploaded_size + sum(
                os.path.getsize(os.path.join(folder_path, img_file)) for img_file, _ in uploaded_images
            )
        except Exception:
            uploaded_size = 0
        transfer_speed = uploaded_size / upload_time if upload_time > 0 else 0

        # Dimensions: use precalculated if available, otherwise calculate from samples
        # Use precalculated dimensions from scanning (should ALWAYS be provided)
        # Scanning happens ONCE when gallery is added, NOT during upload
        if precalculated_dimensions:
            avg_width = getattr(precalculated_dimensions, 'avg_width', 0.0) or 0.0
            avg_height = getattr(precalculated_dimensions, 'avg_height', 0.0) or 0.0
            max_width = getattr(precalculated_dimensions, 'max_width', 0.0) or 0.0
            max_height = getattr(precalculated_dimensions, 'max_height', 0.0) or 0.0
            min_width = getattr(precalculated_dimensions, 'min_width', 0.0) or 0.0
            min_height = getattr(precalculated_dimensions, 'min_height', 0.0) or 0.0
        else:
            # No precalculated dimensions - this should not happen in GUI mode
            # Dimensions should have been calculated during initial scan
            log("No precalculated dimensions provided to upload engine", level="error", category="uploads")
            avg_width = avg_height = max_width = max_height = min_width = min_height = 0

        # Attach filename and optional dims/sizes to each image entry for richer JSON (CLI parity)
        dims_by_name = image_dimensions_map
        for idx, (fname, data) in enumerate(uploaded_images):
            try:
                size_bytes = os.path.getsize(os.path.join(folder_path, fname))
            except Exception:
                size_bytes = 0
            w, h = dims_by_name.get(fname, (0, 0))
            if not (data.get('width') and data.get('height')) and not (w and h):
                w, h = read_image_size(os.path.join(folder_path, fname))
            try:
                base, ext = os.path.splitext(fname)
                fname_norm = base + ext.lower()
            except Exception:
                fname_norm = fname
            # Ensure thumb_url if missing — use uploader's get_thumbnail_url
            t = data.get('thumb_url')
            image_url = data.get('image_url')
            if not t and image_url:
                try:
                    # Extract image ID from URL path (last segment, strip extension)
                    url_path = image_url.rstrip('/').rsplit('/', 1)[-1]
                    img_id = os.path.splitext(url_path)[0] if url_path else ''
                    if img_id:
                        _, ext = os.path.splitext(fname_norm)
                        ext_use = (ext.lower() or '.jpg') if ext else '.jpg'
                        t = self.uploader.get_thumbnail_url(img_id, ext_use)
                except Exception:
                    pass
            data.setdefault('thumb_url', t)
            data.setdefault('original_filename', fname_norm)
            data.setdefault('width', w)
            data.setdefault('height', h)
            if not data['width'] or not data['height']:
                data['width'], data['height'] = w, h
            data.setdefault('size_bytes', size_bytes)
        # Also enrich the preseed (first) image if present in results
        try:
            if preseed_images:
                first_data = preseed_images[0]
                fname = first_file
                try:
                    size_bytes = os.path.getsize(os.path.join(folder_path, fname))
                except Exception:
                    size_bytes = 0
                w, h = dims_by_name.get(fname, (0, 0))
                if not (first_data.get('width') and first_data.get('height')) and not (w and h):
                    w, h = read_image_size(os.path.join(folder_path, fname))
                try:
                    base, ext = os.path.splitext(fname)
                    fname_norm = base + (ext.lower() if ext else '')
                except Exception:
                    fname_norm = fname
                t = first_data.get('thumb_url')
                first_image_url = first_data.get('image_url')
                if not t and first_image_url:
                    try:
                        url_path = first_image_url.rstrip('/').rsplit('/', 1)[-1]
                        img_id = os.path.splitext(url_path)[0] if url_path else ''
                        if img_id:
                            _, ext = os.path.splitext(fname_norm)
                            ext_use = (ext.lower() or '.jpg') if ext else '.jpg'
                            t = self.uploader.get_thumbnail_url(img_id, ext_use)
                    except Exception:
                        pass
                first_data.setdefault('thumb_url', t)
                first_data.setdefault('original_filename', fname_norm)
                first_data.setdefault('width', w)
                first_data.setdefault('height', h)
                if not first_data['width'] or not first_data['height']:
                    first_data['width'], first_data['height'] = w, h
                first_data.setdefault('size_bytes', size_bytes)
        except Exception:
            pass

        results.update({
            'gallery_id': gallery_id,
            'gallery_name': original_name,
            'upload_time': upload_time,
            'total_size': total_size,
            'uploaded_size': uploaded_size,
            'transfer_speed': transfer_speed,
            'avg_width': avg_width,
            'avg_height': avg_height,
            'max_width': max_width,
            'max_height': max_height,
            'min_width': min_width,
            'min_height': min_height,
            'successful_count': initial_completed + len(uploaded_images),
            'failed_count': len(failed_images),
            'failed_details': failed_images,
            # echo settings for artifact helper
            'thumbnail_size': thumbnail_size,
            'thumbnail_format': thumbnail_format,
            'parallel_batch_size': parallel_batch_size,
            'template_name': template_name,
            'total_images': original_total_images,
            'started_at': datetime.fromtimestamp(start_time).strftime('%Y-%m-%d %H:%M:%S'),
        })

        if cover_paths:
            results['cover_result'] = cover_results

        # One line for the gallery: ✓ when every image made it, ⚠ with each
        # failed image and its reason otherwise
        try:
            total_attempted = len(all_image_files)
            gallery_url = results.get('gallery_url', '')
            if failed_images:
                log(
                    entry(WARN, gref, who=who,
                          note=f"{len(failed_images)} of {total_attempted} images failed",
                          details=[("", f"{fname}: {reason}") for fname, reason in failed_images] + [
                              ("Link", gallery_url),
                              ("Images", f"{results['successful_count']} of {total_attempted} uploaded"),
                              ("Time", f"{upload_time:.2f} s")]),
                    level="warning",
                    category="uploads"
                )
            else:
                rate_kib_per_sec = (uploaded_size / upload_time / 1024) if upload_time > 0 else 0
                time_per_file = upload_time / results['successful_count'] if results['successful_count'] > 0 else 0
                log(
                    entry(DONE, gref, who=who, details=[
                        ("Images", results['successful_count']),
                        ("Size", format_binary_size(uploaded_size, precision=2)),
                        ("Time", f"{upload_time:.2f} s"),
                        ("Speed", format_binary_rate(rate_kib_per_sec, precision=2)),
                        ("Time per file", f"{time_per_file:.2f} s"),
                        ("Link", gallery_url)]),
                    level="info",
                    category="uploads:gallery"
                )
        except Exception:
            pass

        return results
