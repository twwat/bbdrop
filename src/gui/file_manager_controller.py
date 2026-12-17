"""Controller for the file manager dialog.

Bridges the GUI widgets with the background worker. Handles navigation
state, caching, and operation dispatch. All business logic lives here —
the dialog is a pure layout shell.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from PyQt6.QtCore import QObject, QTimer, Qt
from PyQt6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox

from src.network.file_manager.client import (
    BatchResult,
    FileInfo,
    FileListResult,
    FileManagerCapabilities,
    FolderListResult,
    OperationResult,
)
from src.core.file_host_config import get_config_manager
from src.core.host_registry import get_display_name
from src.network.file_manager.factory import SESSION_HOSTS, get_supported_hosts, is_host_supported
from src.processing.file_manager_worker import FileManagerWorker
from src.utils.log_entry import FAIL, entry
from src.utils.logger import log

if TYPE_CHECKING:
    from src.gui.dialogs.file_manager_dialog import FileManagerDialog
    from src.network.file_host_client import FileHostClient
    from src.processing.file_host_workers import FileHostWorker

# Default cache TTL in seconds; overridable via
# [Advanced] -> file_manager/cache_ttl_seconds. Max size caps the
# in-memory cache (LRU eviction when exceeded).
_DEFAULT_CACHE_TTL = 60.0
_CACHE_MAX_ENTRIES = 256


def _load_cache_ttl() -> float:
    """Read cache TTL from the [Advanced] INI section.

    Returns the default if the key is missing or malformed. A value of 0
    disables the cache (every lookup falls through to a fresh fetch).
    """
    import configparser
    import os
    from src.utils.paths import get_config_path

    cfg = configparser.ConfigParser()
    config_file = get_config_path()
    if not os.path.exists(config_file):
        return _DEFAULT_CACHE_TTL
    try:
        cfg.read(config_file, encoding="utf-8")
        raw = cfg.get("Advanced", "file_manager/cache_ttl_seconds", fallback=None)
        if raw is None:
            return _DEFAULT_CACHE_TTL
        value = float(raw)
        return max(0.0, value)
    except (ValueError, configparser.Error):
        return _DEFAULT_CACHE_TTL

# Hosts whose file managers route through the running FileHostWorker's
# session instead of loading credentials themselves: the factory's list.
_SESSION_BASED_HOSTS = SESSION_HOSTS


class FileManagerController(QObject):
    """Orchestrates file manager operations between GUI and worker."""

    _TRASH_KEY = "__trash__"  # sentinel folder-id for trash view

    def __init__(self, dialog: 'FileManagerDialog'):
        super().__init__(dialog)
        self._dialog = dialog

        # Cache TTL is read once at construction — changes to the setting
        # take effect the next time the file manager is opened.
        self._cache_ttl: float = _load_cache_ttl()

        # State per host
        self._current_host: Optional[str] = None
        self._current_folder: str = "/"
        self._current_page: int = 1
        self._sort_by: str = "name"
        self._sort_dir: str = "asc"
        self._per_page: int = 100

        # Navigation history (per host)
        self._history: Dict[str, List[str]] = {}      # host_id -> [folder_ids]
        self._host_folder: Dict[str, str] = {}         # host_id -> last folder
        self._capabilities: Dict[str, FileManagerCapabilities] = {}

        # Cache: (host_id, folder_id, page) -> (FileListResult, timestamp).
        # Page is part of the key because hosts paginate; without it, clicking
        # > or < would hit the cached page-1 entry and silently render stale
        # data (or skip the fetch entirely under a fresh TTL).
        self._file_cache: "OrderedDict[Tuple[str, str, int], Tuple[FileListResult, float]]" = OrderedDict()
        # Folder tree cache: (host_id, parent_id) -> (List[FileInfo], timestamp)
        self._folder_cache: "OrderedDict[Tuple[str, str], Tuple[List[FileInfo], float]]" = OrderedDict()

        # Breadcrumb: current path as [(id, name), ...]
        self._breadcrumb: List[Tuple[str, str]] = []
        self._in_trash: bool = False

        # Worker
        self._worker = FileManagerWorker()
        self._worker.files_loaded.connect(self._on_files_loaded)
        self._worker.folders_loaded.connect(self._on_folders_loaded)
        self._worker.file_info_loaded.connect(self._on_file_info_loaded)
        self._worker.operation_complete.connect(self._on_operation_complete)
        self._worker.account_info_loaded.connect(self._on_account_info)
        self._worker.error.connect(self._on_error)
        self._worker.loading.connect(self._on_loading)
        self._worker.start()

        # Pending operation tracking
        self._pending_ops: Dict[str, str] = {}  # op_id -> action name
        self._pending_op_hosts: Dict[str, Optional[str]] = {}  # op_id -> submitting host
        self._pending_folder_parents: Dict[str, Tuple[str, str]] = {}  # op_id -> (host_id, parent_id)
        self._pending_file_folders: Dict[str, Tuple[str, str, int]] = {}   # op_id -> (host_id, folder_id, page)
        # op_id -> FileInfo of the file whose Properties dialog should
        # open once read_file_properties returns.
        self._pending_read_props: Dict[str, FileInfo] = {}

        # Session refs per session-based host (filedot, filespace, ...). Each
        # host keeps its own slot because their FileHostWorkers run
        # concurrently — switching hosts in the dialog must not clobber or
        # clear the previously-probed host's session.
        self._session_clients: Dict[str, "FileHostClient"] = {}
        self._session_workers: Dict[str, "FileHostWorker"] = {}

        # The manager owns worker lifecycle — when a host is disabled, the
        # cached client/worker references above go stale. Subscribe to its
        # signal so the controller doesn't learn this the hard way by
        # submitting ops against a dead session.
        fhm = self._resolve_worker_manager()
        if fhm is not None:
            fhm.enabled_workers_changed.connect(self._on_enabled_workers_changed)

        # Error popup dedup/throttle
        self._last_error_key: Optional[Tuple[str, str]] = None
        self._last_error_time: float = 0.0

    def shutdown(self):
        """Stop the worker thread."""
        self._worker.stop()
        self._worker.wait(3000)

    # ------------------------------------------------------------------
    # Worker-manager plumbing
    # ------------------------------------------------------------------

    def _resolve_worker_manager(self):
        """Return the FileHostWorkerManager, or None if unreachable.

        The controller needs the manager to look up session-host workers
        and to subscribe to lifecycle signals. The dialog is parented to
        the main window which exposes the manager as ``file_host_manager``.
        Returns None in test/standalone contexts where the parent chain
        doesn't include the main window.
        """
        main_window = self._dialog.parent() if self._dialog is not None else None
        if main_window is None:
            return None
        return getattr(main_window, "file_host_manager", None)

    def _on_enabled_workers_changed(self, enabled_host_ids: list) -> None:
        """Invalidate cached session refs for hosts that have been disabled.

        Fires whenever a FileHostWorker is spun up or torn down. We only
        care about teardown: any session host we had cached but that's no
        longer in the enabled list must have its client/worker/capabilities
        dropped so the next probe re-validates from scratch. If the user
        happens to be looking at that host right now, fall back to the
        same neutral empty state set_host uses on probe failure so the
        dialog doesn't try to submit ops against a dead session.
        """
        active = set(enabled_host_ids)
        stale = [h for h in _SESSION_BASED_HOSTS if
                 h in self._session_workers and h not in active]
        if not stale:
            return

        for host_id in stale:
            self._session_clients.pop(host_id, None)
            self._session_workers.pop(host_id, None)
            self._capabilities.pop(host_id, None)
            log(f"File manager: evicted stale session refs for {host_id} "
                "(worker was disabled)",
                level="debug", category="file_manager")

        if self._current_host in stale:
            host_id = self._current_host
            self._current_host = None
            self._current_folder = "/"
            self._current_page = 1
            self._breadcrumb = [("/", "/")]
            self._in_trash = False
            self._pending_ops.clear()
            self._pending_op_hosts.clear()
            self._pending_folder_parents.clear()
            self._pending_file_folders.clear()
            self._pending_read_props.clear()
            self._dialog.file_list.clear()
            self._dialog.folder_tree.set_root()
            self._dialog.update_account_info({})
            self._update_nav_state()
            self._dialog.toolbar.update_capabilities(FileManagerCapabilities())
            self._dialog.show_status(
                f"{get_display_name(host_id)} was disabled — enable it in "
                "File Hosts settings to resume.",
                error=True,
            )

    # ------------------------------------------------------------------
    # Host switching
    # ------------------------------------------------------------------

    def set_host(self, host_id: str):
        """Switch to a different host."""
        if host_id == self._current_host:
            return

        # Probe BEFORE touching UI state — in particular before calling
        # set_root() on the tree, which auto-expands "/" and synchronously
        # fires children_requested. If the host isn't usable, that expand
        # would queue a worker op with no session_client and blow up with
        # a scary ValueError traceback.
        caps, error = self._probe_host(host_id)

        self._pending_ops.clear()
        self._pending_op_hosts.clear()
        self._pending_folder_parents.clear()
        self._pending_file_folders.clear()
        self._pending_read_props.clear()

        # Clear display regardless of probe result so stale data from the
        # previous host doesn't linger.
        self._dialog.file_list.clear()
        self._dialog.folder_tree.set_root()
        self._dialog.update_account_info({})

        if error is not None:
            # Park in a neutral state — no current host means tree clicks,
            # refresh, etc. all no-op via their `if not self._current_host`
            # guards. The toolbar is disabled and the status bar carries
            # the friendly "Enable X in File Hosts settings…" message.
            self._current_host = None
            self._breadcrumb = [("/", "/")]
            self._in_trash = False
            self._update_nav_state()
            self._dialog.toolbar.update_capabilities(FileManagerCapabilities())
            self._dialog.show_status(error, error=True)
            return

        # Probe succeeded — now commit to the new host and load data.
        self._current_host = host_id
        self._current_folder = self._host_folder.get(host_id, "/")
        self._current_page = 1
        self._breadcrumb = [("/", "/")]
        self._in_trash = False
        self._update_nav_state()

        if caps is not None:
            self._capabilities[host_id] = caps
            self._dialog.toolbar.update_capabilities(caps)

        # Warm in-memory cache from persistent storage so the first render
        # happens immediately instead of waiting on the background fetch.
        from src.gui import file_manager_cache_store
        try:
            persisted = file_manager_cache_store.load_all(host_id)
            # Persistent cache only stores page 1 (that's what users see
            # first on a fresh open), so warm in-memory keys at page=1.
            for folder_id, entry in persisted.items():
                self._cache_put(self._file_cache, (host_id, folder_id, 1), entry)
        except Exception as e:  # defensive — cache errors must not block host switch
            log(f"File manager: cache warm failed for {host_id}: {e}",
                level="warning", category="file_manager")

        # Client is ready — load data
        self._load_folder_tree("/")
        self._load_files()
        self._load_account_info()

    def _probe_host(self, host_id: str) -> Tuple[Optional[FileManagerCapabilities], Optional[str]]:
        """Try to create a client for the host and return (caps, error_message).

        Returns (caps, None) on success, (None, message) on failure. The
        message is suitable for display in the dialog status bar.
        """
        # Session-based hosts route through the running FileHostWorker's
        # session. Cache the worker + a derived FileHostClient per-host so
        # switching between session hosts doesn't clobber the slot; stale
        # entries are evicted by _on_enabled_workers_changed when the
        # underlying worker is torn down.
        if host_id in _SESSION_BASED_HOSTS and host_id not in self._session_workers:
            fhm = self._resolve_worker_manager()
            worker = fhm.get_worker(host_id) if fhm is not None else None
            if worker is None:
                return (
                    None,
                    f"Enable {get_display_name(host_id)} in File Hosts settings — the file manager uses the upload worker's session.",
                )
            # Without a session, building the client would log in here on the
            # GUI thread, alongside the worker's own login (FileJoker's can
            # wait 15 s on a captcha, and it refuses logins that come too fast).
            if not worker.has_session():
                return None, f"{get_display_name(host_id)} is still signing in. Try again in a moment."
            host_config = get_config_manager().get_host(host_id)
            self._session_clients[host_id] = worker._create_client(host_config)
            self._session_workers[host_id] = worker

        # Reuse cached capabilities if we've successfully probed this host before.
        if host_id in self._capabilities:
            return self._capabilities[host_id], None

        file_host_client = self._session_clients.get(host_id)

        try:
            from src.network.file_manager.factory import create_file_manager_client
            if file_host_client is not None:
                client = create_file_manager_client(host_id, file_host_client=file_host_client)
            else:
                client = create_file_manager_client(host_id)
            return client.get_capabilities(), None
        except ValueError as e:
            msg = str(e)
            if "credentials" in msg.lower() or "api key" in msg.lower() or "session cookie" in msg.lower():
                return None, f"No credentials configured for {host_id}. Open Settings → File Hosts to add them."
            return None, f"Cannot access {host_id}: {msg}"
        except Exception as e:
            log(f"File manager: failed to probe {host_id}: {e}",
                level="error", category="file_manager")
            return None, f"Cannot access {host_id}: {e}"

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------

    def _host_list_files_includes_folders(self) -> bool:
        """Return True if the current host's list_files result includes folder entries."""
        caps = self._capabilities.get(self._current_host)
        return bool(caps and caps.list_files_includes_folders)

    def load_children(self, folder_id: str, _folder_name: str = ""):
        """Load children for a folder in the tree without navigating.

        The second arg matches the children_requested signal signature but
        is not used — the tree widget already knows the folder's name.
        """
        if not self._current_host:
            return
        if not self._host_list_files_includes_folders():
            if self._dialog.folder_tree.needs_children(folder_id):
                self._load_folder_tree(folder_id)

    def navigate_to(self, folder_id: str, folder_name: str = ""):
        """Navigate into a folder."""
        if not self._current_host:
            return

        # Push to history (only if actually moving to a different folder)
        if folder_id != self._current_folder:
            history = self._history.setdefault(self._current_host, [])
            history.append(self._current_folder)

        self._current_folder = folder_id
        self._current_page = 1
        self._host_folder[self._current_host] = folder_id

        # Build breadcrumb from tree hierarchy (handles siblings correctly)
        if folder_id == "/":
            self._breadcrumb = [("/", "/")]
        else:
            tree_path = self._dialog.folder_tree.get_item_path(folder_id)
            if tree_path:
                self._breadcrumb = tree_path
            else:
                # Fallback for folders not in tree (e.g. file list double-click)
                self._breadcrumb.append((folder_id, folder_name or folder_id))

        self._update_nav_state()
        self._load_files()

        # Load folder tree children if needed — skip for hosts where
        # list_files already returns folder entries inline.
        if not self._host_list_files_includes_folders():
            if self._dialog.folder_tree.needs_children(folder_id):
                self._load_folder_tree(folder_id)

        self._dialog.folder_tree.select_folder(folder_id)

    def go_back(self):
        """Navigate to previous folder in history."""
        if not self._current_host:
            return
        history = self._history.get(self._current_host, [])
        if history:
            prev = history.pop()
            self._current_folder = prev
            self._current_page = 1
            self._host_folder[self._current_host] = prev

            # Rebuild breadcrumb from tree hierarchy
            tree_path = self._dialog.folder_tree.get_item_path(prev)
            self._breadcrumb = tree_path if tree_path else [("/", "/")]

            self._update_nav_state()
            self._load_files()
            self._dialog.folder_tree.select_folder(prev)

    def go_up(self):
        """Navigate to parent folder."""
        if self._current_folder == "/":
            return
        # Use breadcrumb to find parent
        if len(self._breadcrumb) > 1:
            parent_id = self._breadcrumb[-2][0]
            history = self._history.setdefault(self._current_host, [])
            history.append(self._current_folder)
            self._current_folder = parent_id
            self._current_page = 1
            self._host_folder[self._current_host] = parent_id
            tree_path = self._dialog.folder_tree.get_item_path(parent_id)
            self._breadcrumb = tree_path if tree_path else [("/", "/")]
            self._update_nav_state()
            self._load_files()
            self._dialog.folder_tree.select_folder(parent_id)
        else:
            self.navigate_to("/", "/")

    def go_root(self):
        """Navigate to root folder."""
        self.navigate_to("/", "/")

    def refresh(self):
        """Reload current folder (bypass cache)."""
        self._invalidate_cache(self._current_folder)
        if self._in_trash:
            self._load_trash()
        else:
            self._load_files()
            if not self._host_list_files_includes_folders():
                self._load_folder_tree(self._current_folder)

    def _update_nav_state(self):
        history = self._history.get(self._current_host, [])
        self._dialog.toolbar.set_navigation_enabled(
            can_back=len(history) > 0,
            can_up=self._current_folder != "/",
        )
        self._dialog.toolbar.set_breadcrumb(self._breadcrumb)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _apply_file_list(self, host_id: str, result: FileListResult) -> None:
        """Render a file listing in the current view, populating the
        Gallery column from the file_host_uploads cross-reference.

        Used by all three paths that hand a FileListResult to the widget:
        the fresh-fetch response, the warm cached-navigation path, and
        the trash view. Keeping them all in one helper guarantees the
        Gallery column is never blank on cached renders.
        """
        from src.gui import file_manager_cache_store
        file_ids = [fi.id for fi in result.files if not fi.is_folder and fi.id]
        try:
            gallery_map = file_manager_cache_store.lookup_galleries(host_id, file_ids)
        except Exception as e:
            log(f"File manager: gallery lookup failed for {host_id}: {e}",
                level="warning", category="file_manager")
            gallery_map = {}
        self._dialog.file_list.set_gallery_map(gallery_map)
        self._dialog.file_list.set_files(result)
        self._dialog.reapply_filter()

    def _load_files(self):
        """Request file listing for current folder.

        Shows cached data immediately for instant navigation. Only
        refreshes in the background when the cache is older than TTL,
        so repeated navigation to recently-visited folders is free.
        """
        if not self._current_host:
            return

        # Show cached data immediately if available
        cache_key = (self._current_host, self._current_folder, self._current_page)
        cached = self._file_cache.get(cache_key)
        if cached:
            self._apply_file_list(self._current_host, cached[0])
            # Skip background fetch if cache is still fresh
            if self._cache_ttl > 0 and (time.time() - cached[1]) < self._cache_ttl:
                return

        # Fetch fresh data
        self._submit("list_files", {
            "folder_id": self._current_folder,
            "page": self._current_page,
            "per_page": self._per_page,
            "sort_by": self._sort_by,
            "sort_dir": self._sort_dir,
        }, file_folder=(self._current_host, self._current_folder, self._current_page))

    def _load_folder_tree(self, parent_id: str):
        """Request folder listing for tree.

        Shows cached data immediately. Only refreshes from the API when
        the cache is older than TTL, so expanding recently-loaded folders
        is free and doesn't disturb already-expanded subtree state.
        """
        if not self._current_host:
            return

        # Show cached data immediately if available
        cache_key = (self._current_host, parent_id)
        cached = self._folder_cache.get(cache_key)
        if cached:
            self._dialog.folder_tree.populate_children(parent_id, cached[0])
            # Skip background fetch if cache is still fresh
            if self._cache_ttl > 0 and (time.time() - cached[1]) < self._cache_ttl:
                return

        self._submit("list_folders", {"parent_id": parent_id},
                     folder_parent=(self._current_host, parent_id))

    def _load_account_info(self):
        """Request account info for current host."""
        if not self._current_host:
            return
        self._submit("account_info", {})

    # ------------------------------------------------------------------
    # Operation dispatch
    # ------------------------------------------------------------------

    def _submit(self, action: str, params: dict,
                file_folder: Optional[Tuple[str, str, int]] = None,
                folder_parent: Optional[Tuple[str, str]] = None) -> str:
        """Submit an operation to the worker.

        Pending map assignment must happen BEFORE the worker enqueue to
        avoid a race where the worker processes the op and emits the
        response signal before the main thread gets to record the mapping.

        Args:
            action: Worker action name.
            params: Action-specific params.
            file_folder: If this is a file-list request, (host_id, folder_id, page)
                to track for display gating and caching.
            folder_parent: If this is a folder-list request, (host_id, parent_id)
                to track for the same reasons.
        """
        op_id = str(uuid.uuid4())[:8]
        self._pending_ops[op_id] = action
        self._pending_op_hosts[op_id] = self._current_host
        if file_folder is not None:
            self._pending_file_folders[op_id] = file_folder
        if folder_parent is not None:
            self._pending_folder_parents[op_id] = folder_parent
        op_dict = {
            "op_id": op_id,
            "action": action,
            "host_id": self._current_host,
            **params,
        }
        if self._current_host in _SESSION_BASED_HOSTS:
            # Pass the worker's FileHostClient through so the worker thread
            # uses the same session the upload worker maintains.
            session_client = self._session_clients.get(self._current_host)
            session_worker = self._session_workers.get(self._current_host)
            if session_client is not None:
                op_dict["file_host_client"] = session_client
            if session_worker is not None:
                op_dict["file_host_worker"] = session_worker
        self._worker.submit(op_dict)
        return op_id

    # ------------------------------------------------------------------
    # User actions
    # ------------------------------------------------------------------

    def on_file_double_clicked(self, fi: FileInfo):
        """Handle double-click on file/folder."""
        if fi.is_folder:
            self.navigate_to(fi.id, fi.name)
        else:
            self.show_file_details([fi])

    def on_page_requested(self, page: int):
        if page < 1:
            return
        self._current_page = page
        # Respect the current view mode — paging in trash must stay in
        # trash, not silently drop the user back to the folder listing.
        if self._in_trash:
            self._load_trash()
        else:
            self._load_files()

    def on_selection_changed(self, selected: list):
        has_files = any(not fi.is_folder for fi in selected)
        self._dialog.toolbar.update_selection(len(selected), has_files)

    def on_files_dropped(self, dest_folder_id: str):
        """Handle files dropped onto a folder in the tree."""
        selected = self._dialog.file_list.get_selected_files()
        if not selected:
            return
        ids = [fi.id for fi in selected]
        self._submit("move", {
            "item_ids": ids,
            "dest_folder_id": dest_folder_id,
            "folder_id": self._current_folder,
        })

    def create_folder(self):
        """Prompt user and create a new folder."""
        name, ok = QInputDialog.getText(
            self._dialog, "New Folder", "Folder name:"
        )
        if ok and name.strip():
            self._submit("create_folder", {
                "name": name.strip(),
                "parent_id": self._current_folder,
            })

    def rename_selected(self):
        """Rename the single selected item."""
        selected = self._dialog.file_list.get_selected_files()
        if len(selected) != 1:
            return

        fi = selected[0]
        new_name, ok = QInputDialog.getText(
            self._dialog, "Rename", "New name:", text=fi.name
        )
        if ok and new_name.strip() and new_name.strip() != fi.name:
            self._submit("rename", {
                "item_id": fi.id,
                "new_name": new_name.strip(),
            })

    def delete_selected(self):
        """Delete selected items after confirmation."""
        selected = self._dialog.file_list.get_selected_files()
        if not selected:
            return

        names = [fi.name for fi in selected[:5]]
        if len(selected) > 5:
            names.append(f"... and {len(selected) - 5} more")

        reply = QMessageBox.question(
            self._dialog,
            "Delete",
            f"Delete {len(selected)} item(s)?\n\n" + "\n".join(names),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            ids = [fi.id for fi in selected]
            self._submit("delete", {"item_ids": ids, "folder_id": self._current_folder})

    def move_selected(self):
        """Move selected items — prompt for destination folder."""
        selected = self._dialog.file_list.get_selected_files()
        if not selected:
            return

        dest, ok = QInputDialog.getText(
            self._dialog, "Move To", "Destination folder ID (or '/' for root):",
            text="/",
        )
        if ok and dest.strip():
            ids = [fi.id for fi in selected]
            self._submit("move", {
                "item_ids": ids,
                "dest_folder_id": dest.strip(),
                "folder_id": self._current_folder,
            })

    def copy_link(self):
        """Copy download link for selected file."""
        selected = self._dialog.file_list.get_selected_files()
        if len(selected) != 1 or selected[0].is_folder:
            return
        self._submit("get_download_link", {"file_id": selected[0].id})

    def change_access(self):
        """Change access level for selected items."""
        selected = self._dialog.file_list.get_selected_files()
        if not selected:
            return

        access, ok = QInputDialog.getItem(
            self._dialog, "Change Access", "Access level:",
            ["public", "premium", "private"], 0, False,
        )
        if ok:
            ids = [fi.id for fi in selected]
            self._submit("change_access", {
                "item_ids": ids,
                "access": access,
            })

    def copy_selected(self):
        """Copy selected items to a destination folder."""
        selected = self._dialog.file_list.get_selected_files()
        if not selected:
            return

        dest, ok = QInputDialog.getText(
            self._dialog, "Copy To", "Destination folder ID (or '/' for root):",
            text="/",
        )
        if ok and dest.strip():
            ids = [fi.id for fi in selected]
            self._submit("copy", {
                "item_ids": ids,
                "dest_folder_id": dest.strip(),
            })

    # ------------------------------------------------------------------
    # Filedot-style flag toggles and per-file properties
    # ------------------------------------------------------------------

    def set_public_selected(self, value: bool):
        """Toggle the public flag on the currently selected files."""
        selected = self._dialog.file_list.get_selected_files()
        file_codes = [fi.id for fi in selected if not fi.is_folder]
        if not file_codes:
            return
        self._submit("set_file_public", {
            "item_ids": file_codes,
            "value": value,
        })

    def set_premium_selected(self, value: bool):
        """Toggle the premium-only flag on the currently selected files."""
        selected = self._dialog.file_list.get_selected_files()
        file_codes = [fi.id for fi in selected if not fi.is_folder]
        if not file_codes:
            return
        self._submit("set_file_premium", {
            "item_ids": file_codes,
            "value": value,
        })

    def edit_properties_selected(self):
        """Open the Properties dialog for selected files.

        Single file: worker-fetch current properties via read_file_properties,
        then open the dialog pre-populated (via _on_operation_complete).
        Multi-file: open the dialog immediately with blank defaults and
        post a diff-only update on accept.
        """
        selected = self._dialog.file_list.get_selected_files()
        file_items = [fi for fi in selected if not fi.is_folder]
        if not file_items:
            return

        if len(file_items) == 1:
            fi = file_items[0]
            op_id = self._submit(
                "read_file_properties", {"file_code": fi.id},
            )
            self._pending_read_props[op_id] = fi
            return

        # Multi-file — open dialog immediately, no round-trip
        from src.gui.dialogs.filedot_properties_dialog import (
            FiledotPropertiesDialog,
        )
        dlg = FiledotPropertiesDialog(multi=True, parent=self._dialog)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        diff = dlg.get_changed_fields()
        if not diff:
            self._dialog.show_status("No changes to apply")
            return

        self._submit("update_file_properties", {
            "file_codes": [fi.id for fi in file_items],
            "fields": diff,
            "round_trip": False,
        })

    def _open_properties_dialog_single(
        self, fi: Optional[FileInfo], initial: Dict[str, str],
    ):
        """Open the Properties dialog for a single file, pre-populated."""
        from src.gui.dialogs.filedot_properties_dialog import (
            FiledotPropertiesDialog,
        )
        dlg = FiledotPropertiesDialog(
            initial=initial, multi=False, parent=self._dialog,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or fi is None:
            return

        diff = dlg.get_changed_fields()
        if not diff:
            self._dialog.show_status("No changes to apply")
            return

        self._submit("update_file_properties", {
            "file_codes": [fi.id],
            "fields": diff,
            "round_trip": True,
        })

    # ------------------------------------------------------------------
    # Trash operations
    # ------------------------------------------------------------------

    def toggle_trash(self, show_trash: bool):
        """Toggle between normal view and trash view."""
        self._in_trash = show_trash
        if show_trash:
            self._load_trash()
        else:
            self._load_files()

    def _load_trash(self):
        """Load trash contents.

        Shows cached trash data immediately, then refreshes in background.
        """
        if not self._current_host:
            return

        # Show cached trash if available
        cache_key = (self._current_host, self._TRASH_KEY, self._current_page)
        cached = self._file_cache.get(cache_key)
        if cached:
            self._apply_file_list(self._current_host, cached[0])
            if self._cache_ttl > 0 and (time.time() - cached[1]) < self._cache_ttl:
                return

        self._submit("trash_list", {
            "page": self._current_page,
            "per_page": self._per_page,
        }, file_folder=(self._current_host, self._TRASH_KEY, self._current_page))

    def trash_restore(self):
        """Restore selected items from trash."""
        selected = self._dialog.file_list.get_selected_files()
        if not selected:
            return
        ids = [fi.id for fi in selected]
        self._submit("trash_restore", {"file_ids": ids})

    def trash_empty(self):
        """Permanently delete all items in trash."""
        reply = QMessageBox.question(
            self._dialog,
            "Empty Trash",
            "Permanently delete ALL items in trash?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._submit("trash_empty", {})

    def show_file_details(self, files: list):
        """Show file details dialog."""
        if not files:
            return
        from src.gui.dialogs.file_details_dialog import FileDetailsDialog
        dlg = FileDetailsDialog(files, parent=self._dialog)
        dlg.exec()

    # ------------------------------------------------------------------
    # Worker signal handlers
    # ------------------------------------------------------------------

    def _on_files_loaded(self, op_id: str, result: FileListResult):
        self._pending_ops.pop(op_id, None)
        self._pending_op_hosts.pop(op_id, None)
        request = self._pending_file_folders.pop(op_id, None)

        # Always cache the response under the host/folder/page it was
        # actually for, so future navigation/pagination is instant.
        if request:
            request_host, request_folder, request_page = request
            now = time.time()
            self._cache_put(
                self._file_cache,
                (request_host, request_folder, request_page),
                (result, now),
            )

            # Persist only page 1 — the persistent cache warms first-open
            # views. Caching deeper pages across restarts would bloat the
            # DB for negligible gain (users rarely deep-link to page N).
            if request_page == 1:
                from src.gui import file_manager_cache_store
                try:
                    file_manager_cache_store.save(request_host, request_folder, result, now)
                except Exception as e:  # defensive
                    log(f"File manager: cache save failed for {request_host}/{request_folder}: {e}",
                        level="warning", category="file_manager")

            # Only update the display if we're still looking at that view
            # AND at that page. A late response for a page the user has
            # since clicked past must not clobber what they're seeing.
            current_view_folder = self._TRASH_KEY if self._in_trash else self._current_folder
            if (request_host == self._current_host
                    and request_folder == current_view_folder
                    and request_page == self._current_page):
                self._apply_file_list(request_host, result)

            # For hosts where list_files includes folder entries inline,
            # push those folders to the tree so list_folders is never called.
            # Only do this for page 1 — deeper pages on these hosts are
            # file-only and would add nothing to the tree.
            if (request_page == 1
                    and self._host_list_files_includes_folders()
                    and request_host == self._current_host):
                folders = [fi for fi in result.files if fi.is_folder]
                self._dialog.folder_tree.populate_children(request_folder, folders)

    def _on_folders_loaded(self, op_id: str, result: FolderListResult):
        self._pending_ops.pop(op_id, None)
        self._pending_op_hosts.pop(op_id, None)
        request = self._pending_folder_parents.pop(op_id, None)

        if not request:
            # No pending mapping — we can't know host/parent for sure.
            # Don't cache or display anything to avoid polluting state.
            return

        request_host, parent_id = request

        # Always cache (so browsing is instant next time)
        self._cache_put(self._folder_cache, (request_host, parent_id), (result.folders, time.time()))

        # Only update the tree if we're still on that host
        if request_host == self._current_host:
            self._dialog.folder_tree.populate_children(parent_id, result.folders)

    def _on_file_info_loaded(self, op_id: str, files: list):
        self._pending_ops.pop(op_id, None)
        self._pending_op_hosts.pop(op_id, None)
        if files:
            self.show_file_details(files)

    def _on_operation_complete(self, op_id: str, result):
        action = self._pending_ops.pop(op_id, "")
        op_host = self._pending_op_hosts.pop(op_id, self._current_host)

        if isinstance(result, OperationResult):
            if result.success:
                # Copy link to clipboard
                if action == "get_download_link" and result.message:
                    clipboard = QApplication.clipboard()
                    if clipboard:
                        clipboard.setText(result.message)
                        self._dialog.show_status("Link copied to clipboard")
                    return

                # read_file_properties returns the scraped form values —
                # open the Properties dialog pre-populated with them.
                if action == "read_file_properties":
                    fi = self._pending_read_props.pop(op_id, None)
                    initial = dict(result.data or {})
                    initial.pop("_file_code", None)
                    self._open_properties_dialog_single(fi, initial)
                    return

                self._dialog.show_status(result.message or "Done")
                # Refresh after mutations
                if action in ("create_folder", "rename"):
                    self.refresh()
            else:
                self._dialog.show_status(f"Error: {result.message}", error=True)
                if action == "read_file_properties":
                    self._pending_read_props.pop(op_id, None)

        elif isinstance(result, BatchResult):
            if result.all_succeeded:
                status = f"{len(result.succeeded)} item(s) {action}d"
                if result.message:
                    status += f" — {result.message}"
                self._dialog.show_status(status)
            else:
                failed_count = len(result.failed)
                total = len(result.succeeded) + failed_count
                status = f"{len(result.succeeded)} succeeded, {failed_count} failed"
                if result.failed:
                    status += f" \u2014 {result.failed[0][1]}"
                self._dialog.show_status(status, error=True)
                log(entry(FAIL, f"{failed_count} of {total} not done",
                          note=action,
                          details=[(item_id, reason) for item_id, reason in result.failed],
                          who=get_display_name(op_host) if op_host else None),
                    level="warning", category="file_manager")
            # Refresh after batch mutations
            self.refresh()

    def _on_account_info(self, op_id: str, info: dict):
        self._pending_ops.pop(op_id, None)
        self._pending_op_hosts.pop(op_id, None)
        self._dialog.update_account_info(info)

    def _on_error(self, op_id: str, message: str):
        action = self._pending_ops.pop(op_id, "unknown")
        self._pending_op_hosts.pop(op_id, None)
        folder_request = self._pending_folder_parents.pop(op_id, None)
        self._pending_file_folders.pop(op_id, None)
        log(f"File manager error [{action}]: {message}",
            level="error", category="file_manager")
        self._dialog.show_status(f"Error: {message}", error=True)

        # Failed folder-tree fetch: convert the Loading… placeholder on
        # the expanded parent into a visible error row. Collapse+re-expand
        # will retry. Ignore responses for hosts we've since switched away
        # from — leaving a stale error row on a no-longer-visible host is
        # pointless.
        if action == "list_folders" and folder_request:
            request_host, parent_id = folder_request
            if request_host == self._current_host:
                self._dialog.folder_tree.show_error(parent_id, message)

        # Throttle popups: suppress identical errors within 3 seconds
        now = time.time()
        key = (action, message)
        if key == self._last_error_key and (now - self._last_error_time) < 3.0:
            return
        self._last_error_key = key
        self._last_error_time = now
        QMessageBox.warning(
            self._dialog,
            "File Manager Error",
            f"Operation '{action}' failed:\n\n{message}",
        )

    def _on_loading(self, is_loading: bool):
        self._dialog.file_list.set_loading(is_loading)

    # ------------------------------------------------------------------
    # Cache management
    # ------------------------------------------------------------------

    def _cache_put(self, cache: OrderedDict, key, value):
        """Insert a cache entry with LRU eviction."""
        if key in cache:
            cache.move_to_end(key)
        cache[key] = value
        while len(cache) > _CACHE_MAX_ENTRIES:
            cache.popitem(last=False)

    def _invalidate_cache(self, folder_id: str):
        """Remove cached data for a folder across all pages."""
        if not self._current_host:
            return
        # File cache is keyed by (host, folder, page) — drop every page
        # entry for this host+folder so a subsequent refresh really does
        # hit the wire.
        stale_file_keys = [
            k for k in self._file_cache
            if k[0] == self._current_host and k[1] == folder_id
        ]
        for k in stale_file_keys:
            self._file_cache.pop(k, None)
        self._folder_cache.pop((self._current_host, folder_id), None)

