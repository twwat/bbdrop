"""Link check for one gallery on one host.

Reuses ``ScanCoordinator`` (the engine behind the Link Scanner dashboard)
with inputs limited to a single gallery and host. One ``SingleLinkChecker``
is created lazily per main window and keeps one coordinator, so host logins
survive between checks; the coordinator forgets account listings before each
check so a recent upload is not judged against an old listing.

The scan itself runs on the coordinator's own thread. Reading the inputs
from the database runs on a ``QThreadPool``, never the GUI thread.
"""

from typing import Any, Dict, Optional, Tuple

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import QApplication

from src.gui.gallery_events import get_gallery_events
from src.network.connection_limiter import ConnectionLimiter
from src.processing.scan_coordinator import ScanCoordinator
from src.utils.logger import log

# Seconds to wait for a running scan to stop when the app quits (as the
# Link Scanner dashboard does when it closes).
_QUIT_WAIT_SECONDS = 5.0

# What check() refusing to start says, wherever a check is started from
BUSY_TEXT = "A link check is already running."
NO_IMX_LOGIN_TEXT = "IMX link checks need the IMX login."


def check_outcome_message(label: str, refused: Optional[str] = None,
                          summary: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """The status-bar line for a started check's outcome, or None when there is nothing to say.

    ``refused`` is the reason from the ``refused`` signal, ``summary`` the
    ``finished`` signal's summary (no galleries in it: the check never ran).
    """
    if refused is not None:
        return f"Nothing to check for {label} yet." if refused == 'nothing' else None
    if summary is not None and not summary.get('total_galleries'):
        return f"{label} couldn't be checked."
    return None


class _InputsRunnable(QRunnable):
    """Reads one gallery's scan inputs off the GUI thread."""

    def __init__(self, read, deliver):
        super().__init__()
        self._read = read
        self._deliver = deliver

    def run(self) -> None:
        try:
            inputs = self._read()
        except Exception as e:
            log(f"Could not read link-check inputs: {e}", level="error", category="scanner")
            inputs = None  # failure marker: not the same as "nothing to check"
        try:
            self._deliver(inputs)
        except RuntimeError:
            # The checker was deleted while the read was running.
            pass


class SingleLinkChecker(QObject):
    """Checks one gallery on one host through a shared ScanCoordinator."""

    busy_changed = pyqtSignal(bool)
    # path, host_id, reason ('nothing': the gallery has nothing to check there)
    refused = pyqtSignal(str, str, str)
    # path, the coordinator's summary
    finished = pyqtSignal(str, dict)

    # Private: carry results from worker threads onto the GUI thread.
    _inputs_ready = pyqtSignal(object)
    _scan_done = pyqtSignal(dict)

    def __init__(self, main_window: Any):
        super().__init__()
        self._mw = main_window
        self._coord = ScanCoordinator(
            store=main_window.queue_manager.store,
            connection_limiter=ConnectionLimiter(),
            rename_worker=None,
        )
        self._coord._completion_callback = self._scan_done.emit
        self._pool = QThreadPool()
        self._busy = False
        self._quitting = False
        # (path, host_type, host_id) of the check in progress
        self._current: Optional[Tuple[str, str, str]] = None

        self._inputs_ready.connect(self._on_inputs_ready)
        self._scan_done.connect(self._on_scan_done)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_about_to_quit)

    # -- state -------------------------------------------------------------

    def is_busy(self) -> bool:
        return self._busy

    def _set_busy(self, busy: bool) -> None:
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    def _imx_rename_worker(self) -> Any:
        worker = getattr(self._mw, 'worker', None)
        return getattr(worker, 'rename_worker', None) if worker else None

    def can_check_image(self, host_id: str) -> bool:
        """False only for IMX when there is no logged-in rename worker."""
        if host_id != 'imx':
            return True
        rw = self._imx_rename_worker()
        return bool(rw is not None and getattr(rw, 'login_successful', False))

    # -- start -------------------------------------------------------------

    def check(self, gallery_fk: int, gallery_path: str, host_type: str, host_id: str) -> str:
        """Start a check. Returns 'started', 'busy' or 'no_imx_login'."""
        if self._busy:
            return 'busy'
        if host_type == 'image' and not self.can_check_image(host_id):
            return 'no_imx_login'

        self._current = (gallery_path, host_type, host_id)
        self._set_busy(True)
        store = self._mw.queue_manager.store
        self._pool.start(_InputsRunnable(
            lambda: store.get_scan_inputs_for_gallery(gallery_fk, host_id),
            self._inputs_ready.emit,
        ))
        return 'started'

    def _on_inputs_ready(self, inputs: Optional[Dict[str, list]]) -> None:
        """GUI thread: the inputs are read (None: the read failed); start the scan or give up."""
        path, host_type, host_id = self._current
        if self._quitting or inputs is None:
            if inputs is None:
                log(f"Link check for {path} could not read its inputs",
                    level="error", category="scanner")
            self._fail(path)
            return
        images = inputs.get('image_galleries', [])
        files = inputs.get('file_uploads', [])
        if not images and not files:
            self._current = None
            self._set_busy(False)
            self.refused.emit(path, host_id, 'nothing')
            return
        try:
            self._coord.forget_inventories()
            if host_type == 'image' and host_id == 'imx':
                self._coord.set_rename_worker(self._imx_rename_worker())
            self._coord.start_scan(images, files)
        except Exception as e:
            log(f"Could not start link check for {path}: {e}", level="error", category="scanner")
            self._fail(path)

    def _fail(self, path: str) -> None:
        """Go idle and report a check that never ran (nothing was measured)."""
        self._current = None
        self._set_busy(False)
        self.finished.emit(path, {'total_hosts': 0, 'total_galleries': 0, 'elapsed': 0})

    # -- completion --------------------------------------------------------

    def _on_scan_done(self, summary: Dict[str, Any]) -> None:
        """GUI thread: the scan finished."""
        path = self._current[0] if self._current else ''
        self._current = None
        self._busy = False
        try:
            try:
                self._mw._refresh_scan_status_cache()
            except Exception as e:
                log(f"Could not refresh scan status cache: {e}", level="error", category="scanner")
            get_gallery_events().scan_results_changed.emit(path)
            self.finished.emit(path, summary)
        finally:
            self.busy_changed.emit(False)

    # -- shutdown ----------------------------------------------------------

    def _on_about_to_quit(self) -> None:
        """Stop a running scan, as the Link Scanner dashboard does on close.

        Also stops a check still reading its inputs: no scan starts after
        quit, and the pool is drained so no task outlives the app.
        """
        self._quitting = True
        try:
            self._pool.waitForDone(int(_QUIT_WAIT_SECONDS * 1000))
            if self._coord.is_scanning:
                self._coord.cancel()
                if not self._coord.wait(timeout=_QUIT_WAIT_SECONDS):
                    log("Link check did not stop within 5s on quit",
                        level="warning", category="scanner")
        except Exception as e:
            log(f"Error stopping link check on quit: {e}", level="warning", category="scanner")


def get_single_link_checker(main_window: Any) -> SingleLinkChecker:
    """The main window's shared checker, created on first use."""
    existing = getattr(main_window, '_single_link_checker', None)
    if isinstance(existing, SingleLinkChecker):
        return existing
    checker = SingleLinkChecker(main_window)
    main_window._single_link_checker = checker
    return checker
