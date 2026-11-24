"""Module-level Qt signal hub for live gallery changes.

Open gallery windows subscribe to these signals so they hear about changes
made elsewhere (table updates, upload progress, scan results). Emitters
call ``get_gallery_events()`` and emit; subscribers connect to the signals
on the object it returns.

The hub is exposed through ``get_gallery_events()`` because PyQt may delete
the underlying C++ QObject when a QApplication is destroyed (common in test
runs that recreate apps); the getter rebuilds it transparently. Same pattern
as ``src.utils.forum_signals.get_signal_hub``.
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal


class GalleryEvents(QObject):
    # A gallery's stored data or display state changed. Carries the path.
    gallery_changed = pyqtSignal(str)
    # Upload progress: path, completed images, total images.
    gallery_progress = pyqtSignal(str, int, int)
    # Scan results changed. Carries the path, or '' meaning "every gallery".
    scan_results_changed = pyqtSignal(str)


_events: GalleryEvents | None = None


def get_gallery_events() -> GalleryEvents:
    global _events
    if _events is None:
        _events = GalleryEvents()
        return _events
    try:
        # Poke a no-op attr to detect a deleted C++ object.
        _events.objectName()
        return _events
    except RuntimeError:
        _events = GalleryEvents()
        return _events
