"""
Gallery Properties Controller
Opens the gallery Properties window (one per gallery) and keeps every open
window live: it listens once to the signals the gallery table already uses for
its row updates and passes each one to the window it concerns.

Windows are keyed on the gallery's path, as the table is; the gallery's
database id is recorded when a window opens, so signals that carry the id
(file-host uploads, BBCode regeneration, removal) find it too.
"""

import os
from typing import Dict, List, Optional

from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QApplication, QWidget

from src.gui.dialogs.gallery_properties_window import GalleryPropertiesWindow, TAB_OVERVIEW
from src.gui.gallery_events import get_gallery_events
from src.utils.forum_signals import get_signal_hub
from src.utils.logger import log


def _key(path: str) -> str:
    return os.path.normpath(path) if path else ''


def open_gallery_properties(main_window, path: str, tab: str = TAB_OVERVIEW,
                            host_id: Optional[str] = None) -> Optional[GalleryPropertiesWindow]:
    """Open (or bring to the front) the Properties window of the gallery at ``path``.

    Returns None when the path isn't in the queue.
    """
    controller = getattr(main_window, '_gallery_properties_controller', None)
    if controller is None:
        controller = GalleryPropertiesController(main_window)
        main_window._gallery_properties_controller = controller
    return controller.open(path, tab, host_id)


class GalleryPropertiesController(QObject):
    """Tracks one Properties window per gallery and routes live updates to it."""

    def __init__(self, main_window):
        super().__init__(main_window if isinstance(main_window, QObject) else None)
        self._mw = main_window
        self._windows: Dict[str, GalleryPropertiesWindow] = {}
        self._connections: list = []
        self._shut_down = False
        self._connect_sources()

    # ---------------------------------------------------------------- windows

    def open(self, path: str, tab: str = TAB_OVERVIEW,
             host_id: Optional[str] = None) -> Optional[GalleryPropertiesWindow]:
        """Open the gallery's window, or raise the open one, at ``tab`` (and ``host_id``'s row)."""
        if self._shut_down:
            return None
        window = self.window_for(path)
        if window is None:
            item = self._mw.queue_manager.get_item(path)
            if item is None:
                log(f"No gallery window: {path} isn't in the queue", level="debug", category="ui")
                return None
            parent = self._mw if isinstance(self._mw, QWidget) else None
            window = GalleryPropertiesWindow(self._mw, item.path, parent)
            window.closed.connect(self._forget)
            others = self.windows()
            self._windows[_key(item.path)] = window
            window.show()
            window.step_clear_of(others)  # every window restores the same saved geometry
        window.select_tab(tab)
        if host_id:
            window.focus_host(host_id)
        if window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()
        return window

    def window_for(self, path: str) -> Optional[GalleryPropertiesWindow]:
        return self._windows.get(_key(path))

    def windows(self) -> List[GalleryPropertiesWindow]:
        return list(self._windows.values())

    def _forget(self, window) -> None:
        for key in [k for k, w in self._windows.items() if w is window]:
            del self._windows[key]

    def _matching(self, path: str = '', db_id: Optional[int] = None) -> List[GalleryPropertiesWindow]:
        key = _key(path)
        return [w for k, w in list(self._windows.items())
                if (key and k == key) or (db_id is not None and w.db_id == db_id)]

    def shutdown(self) -> None:
        """Close every window without asking and stop listening (the app is quitting)."""
        self._shut_down = True
        for window in self.windows():
            window.force_close()
        self._windows.clear()
        for signal, slot in self._connections:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass  # already gone with its sender
        self._connections.clear()

    # ---------------------------------------------------------------- signals

    def _link(self, signal, slot) -> None:
        if signal is None:
            return
        signal.connect(slot)
        self._connections.append((signal, slot))

    def _connect_sources(self) -> None:
        mw = self._mw
        qm = mw.queue_manager
        self._link(getattr(qm, 'galleries_removed', None), self._on_galleries_removed)
        self._link(getattr(qm, 'gallery_path_changed', None), self._on_gallery_path_changed)

        manager = getattr(mw, 'file_host_manager', None)
        if manager is not None:
            self._link(manager.upload_started, self._on_host_upload_started)
            self._link(manager.upload_progress, self._on_host_upload_progress)
            self._link(manager.upload_completed, self._on_host_upload_completed)
            self._link(manager.upload_failed, self._on_host_upload_failed)

        events = get_gallery_events()
        self._link(events.gallery_changed, self._on_gallery_changed)
        self._link(events.gallery_progress, self._on_gallery_progress)
        self._link(events.scan_results_changed, self._on_scan_results_changed)

        self._link(get_signal_hub().bbcode_regenerated, self._on_bbcode_regenerated)

        forum = getattr(mw, '_forum_controller', None)
        if forum is not None:
            self._link(forum.forum_post_changed, self._reload_all)

        app = QApplication.instance()
        if app is not None:
            self._link(app.aboutToQuit, self.shutdown)

    def _on_galleries_removed(self, db_ids: list) -> None:
        removed = set(db_ids)
        for window in self.windows():
            if window.db_id in removed:
                window.force_close()

    def _on_gallery_path_changed(self, old_path: str, new_path: str) -> None:
        window = self.window_for(old_path)
        if window is None:
            return
        if self._mw.queue_manager.get_item(new_path) is not None:
            self._forget(window)
            self._windows[_key(new_path)] = window
            window.set_gallery_path(_key(new_path))
        else:
            window.reload_snapshot()  # its reads go by database id, which survives the move

    def _on_host_upload_started(self, db_id: int, _host_id: str, gallery_path: str) -> None:
        self._reload(gallery_path, db_id)

    def _on_host_upload_progress(self, db_id: int, host_id: str, uploaded, total,
                                 speed_bps: float, gallery_path: str) -> None:
        for window in self._matching(gallery_path, db_id):
            window.journey.set_host_progress(host_id, int(uploaded or 0), int(total or 0), speed_bps)

    def _on_host_upload_completed(self, db_id: int, _host_id: str, _result: dict, gallery_path: str) -> None:
        self._reload(gallery_path, db_id)

    def _on_host_upload_failed(self, db_id: int, _host_id: str, _error: str, gallery_path: str) -> None:
        self._reload(gallery_path, db_id)

    def _on_gallery_changed(self, path: str) -> None:
        for window in self._matching(path):
            window.on_gallery_changed()

    def _on_gallery_progress(self, path: str, completed: int, total: int) -> None:
        for window in self._matching(path):
            window.journey.set_progress(completed, total)

    def _on_scan_results_changed(self, path: str) -> None:
        if path:
            self._reload(path)
        else:
            self._reload_all()

    def _on_bbcode_regenerated(self, gallery_id: int, _cause: str) -> None:
        self._reload('', gallery_id)

    def _reload(self, path: str = '', db_id: Optional[int] = None) -> None:
        for window in self._matching(path, db_id):
            window.reload_snapshot()

    def _reload_all(self, *_args) -> None:
        for window in self.windows():
            window.reload_snapshot()
