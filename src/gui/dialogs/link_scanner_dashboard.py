"""Link Scanner Dashboard

Non-modal dashboard for multi-host link scanning. Fixed-left / stretching-right
layout with host table, gallery results table, scan controls with radio buttons,
and an overall progress bar.
"""

from typing import Optional, Dict, Any, List

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar,
    QDialogButtonBox, QApplication, QSizePolicy,
)
from PyQt6.QtCore import QTimer, pyqtSignal, QObject, QRunnable, QThreadPool, Qt
from PyQt6.QtGui import QCloseEvent

from src.gui.widgets.scanner_widgets import (
    HostTableWidget,
    ScanControlsWidget,
    GalleryResultsTable,
)
from src.core.host_registry import get_display_name
from src.gui.gallery_events import get_gallery_events
from src.gui.theme_manager import get_online_status_colors
from src.utils.logger import log


class _GalleryLoadSignals(QObject):
    """Signal carrier for async gallery table loads."""
    loaded = pyqtSignal(int, str, list)  # (generation, host_id, rows)


class LinkScannerDashboard(QDialog):
    """Non-modal dashboard for multi-host link status scanning.

    Layout:
        1. Header text (muted description)
        2. Overall progress bar (hidden when idle)
        3. ScanControlsWidget (radio buttons, dropdowns, start/stop)
        4. QHBoxLayout: HostTableWidget (fixed) | GalleryResultsTable (stretch)
        5. Close button
    """

    _progress_signal = pyqtSignal(str, str, int, int, int, int)  # (host_type, host_id, checked, total, online_count, total_items)
    _complete_signal = pyqtSignal(dict)

    def __init__(self, parent=None, queue_manager=None, coordinator=None):
        super().__init__(parent)
        self.queue_manager = queue_manager
        self._coordinator = coordinator
        self._scan_checked: Dict[str, int] = {}
        self._scan_totals: Dict[str, int] = {}
        self._host_data: Dict[str, dict] = {}  # host_id -> {label, gallery_count, ...}

        # Async gallery table load infrastructure
        self._gallery_load_gen = 0
        self._gallery_load_signals = _GalleryLoadSignals()

        self.setWindowTitle("Link Scanner")
        self.setModal(False)
        self.setMinimumSize(850, 550)
        self.resize(1050, 650)
        self._center_on_parent()

        self._progress_signal.connect(self._on_scan_progress)
        self._complete_signal.connect(self._on_scan_complete)
        self._gallery_load_signals.loaded.connect(
            self._on_gallery_data_loaded, Qt.ConnectionType.QueuedConnection
        )

        self._setup_ui()
        self._load_initial_data()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Cancel any running scan and wait for the worker to stop before the
        dialog is destroyed, so the coordinator can't emit into a deleted object.

        Fixes BUG A: prevents RuntimeError when dashboard closes with active scan.
        """
        try:
            if self._coordinator and self._coordinator.is_scanning:
                self._coordinator.cancel()
                if not self._coordinator.wait(timeout=5.0):
                    log("Scan coordinator did not stop within 5s on dialog close",
                        level="warning", category="scanner")
        except Exception as e:
            log(f"Error stopping scan on dialog close: {e}", level="warning", category="scanner")
        super().closeEvent(event)

    def _center_on_parent(self) -> None:
        parent_widget = self.parent()
        if parent_widget and hasattr(parent_widget, 'geometry'):
            pg = parent_widget.geometry()
            dg = self.frameGeometry()
            self.move(
                pg.x() + (pg.width() - dg.width()) // 2,
                pg.y() + (pg.height() - dg.height()) // 2,
            )
        else:
            screen = QApplication.primaryScreen()
            if screen:
                sg = screen.geometry()
                dg = self.frameGeometry()
                self.move(
                    (sg.width() - dg.width()) // 2,
                    (sg.height() - dg.height()) // 2,
                )

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # Header text
        self._header_label = QLabel(
            "Scan gallery links across all hosts to check which content is still online. "
            "Offline content will be flagged for re-upload in a future update."
        )
        self._header_label.setWordWrap(True)
        self._header_label.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(self._header_label)

        # Overall progress bar (hidden when idle)
        self._overall_bar = QProgressBar()
        self._overall_bar.setValue(0)
        colors = get_online_status_colors()
        self._overall_bar.setStyleSheet(
            f'QProgressBar::chunk {{ background-color: {colors["online"].name()}; }}'
        )
        self._overall_bar.hide()
        layout.addWidget(self._overall_bar)

        # Controls
        self._controls = ScanControlsWidget()
        self._controls.scan_requested.connect(self._on_scan_requested)
        self._controls.stop_requested.connect(self._on_stop_requested)
        layout.addWidget(self._controls)

        content_layout = QHBoxLayout()
        content_layout.setSpacing(8)

        self._host_table = HostTableWidget()
        self._host_table.host_selected.connect(self._on_host_selected)
        self._host_table.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        content_layout.addWidget(self._host_table)

        self._gallery_table = GalleryResultsTable()
        content_layout.addWidget(self._gallery_table, stretch=1)

        layout.addLayout(content_layout, stretch=1)

        # Close button
        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        button_box.rejected.connect(self.close)
        layout.addWidget(button_box)

        # Sync host dropdown changes back to host table
        self._controls._host_combo.currentIndexChanged.connect(self._on_host_dropdown_changed)

    def _load_initial_data(self) -> None:
        if not self.queue_manager:
            return

        store = self.queue_manager.store

        try:
            hosts_with_uploads = store.get_hosts_with_uploads()
        except Exception as e:
            log(f"Failed to load hosts: {e}", level="error", category="scanner")
            return

        if not hosts_with_uploads:
            return

        try:
            scan_stats = store.get_scan_stats_by_host()
        except Exception as e:
            log(f"Failed to load initial scanner data: {e}", level="error", category="scanner")
            scan_stats = {}

        # Build host data dict for the host table
        hosts_dict = {}
        for (host_type, host_id), counts in hosts_with_uploads.items():
            label = get_display_name(host_id)
            stats = scan_stats.get((host_type, host_id))
            online = stats.get('total_online', 0) if stats else 0
            total = stats.get('total_items', 0) if stats else 0

            hosts_dict[host_id] = {
                'label': label,
                'gallery_count': counts['gallery_count'],
                'image_count': counts['image_count'],
                'online_items': online,
                'total_items': total,
            }

        self._host_data = hosts_dict
        self._host_table.set_hosts(hosts_dict)
        self._controls.set_hosts(list(hosts_dict.keys()))

    def _on_host_selected(self, host_id: str) -> None:
        """Host table row clicked — sync dropdown and reload gallery table."""
        self._controls.select_host(host_id)
        self._reload_gallery_table(host_id)

    def _on_host_dropdown_changed(self) -> None:
        """Host dropdown changed — sync host table selection."""
        host_id = self._controls.get_host_filter()
        if host_id:  # Not "All Hosts"
            self._host_table.select_host(host_id)

    def _reload_gallery_table(self, host_id: str) -> None:
        """Reload the gallery table for the given host (asynchronously, off the GUI thread)."""
        self._gallery_table.clear_rows()
        if not self.queue_manager:
            return

        # Increment generation and capture it for this load
        self._gallery_load_gen += 1
        gen = self._gallery_load_gen
        store = self.queue_manager.store
        signals = self._gallery_load_signals

        class _LoadGalleryTask(QRunnable):
            """Worker task to load gallery data off the GUI thread."""
            def run(task_self):
                try:
                    rows = store.get_galleries_for_dashboard() or []
                except Exception as e:
                    log(f"Failed to load gallery table for host {host_id}: {e}",
                        level="error", category="scanner")
                    rows = []
                signals.loaded.emit(gen, host_id, rows)

        QThreadPool.globalInstance().start(_LoadGalleryTask())

    def _on_scan_requested(self, age_days: int, host_filter: str, scan_type: str, age_mode: str) -> None:
        self._overall_bar.setValue(0)
        self._overall_bar.show()
        self._controls.set_scanning(True)
        self._scan_checked.clear()
        self._scan_totals.clear()

        log(f"Scan requested: type={scan_type}, age={age_days}, host={host_filter or 'all'}, mode={age_mode}",
            level="info", category="scanner")

        if self._coordinator:
            try:
                gallery_data = self._gather_scan_data(age_days, host_filter, scan_type, age_mode)
                self._coordinator.start_scan(
                    gallery_data.get('image_galleries', []),
                    gallery_data.get('file_uploads', []),
                )
            except Exception as e:
                log(f"Failed to start scan: {e}", level="error", category="scanner")
                self._overall_bar.hide()
                self._controls.set_scanning(False)

    def _gather_scan_data(self, age_days: int, host_filter: str, scan_type: str, age_mode: str) -> Dict[str, Any]:
        if not self.queue_manager:
            return {'image_galleries': [], 'file_uploads': []}
        try:
            return self.queue_manager.store.get_galleries_for_scan(
                age_days, host_filter, scan_type, age_mode=age_mode
            )
        except Exception as e:
            log(f"Error gathering scan data: {e}", level="error", category="scanner")
            return {'image_galleries': [], 'file_uploads': []}

    def _on_stop_requested(self) -> None:
        if self._coordinator:
            self._coordinator.cancel()

    def _on_scan_progress(self, host_type: str, host_id: str, checked: int, total: int,
                          online_count: int, total_items: int) -> None:
        """Handle scan progress (always called on GUI thread via signal)."""
        self._host_table.update_scan_progress(host_id, checked, total, online_count, total_items)

        self._scan_checked[host_id] = checked
        self._scan_totals[host_id] = total

        overall_checked = sum(self._scan_checked.values())
        overall_total = sum(self._scan_totals.values())
        self._overall_bar.setMaximum(max(overall_total, 1))
        self._overall_bar.setValue(overall_checked)

    def _on_scan_complete(self, summary: Dict[str, Any]) -> None:
        """Handle scan completion (always called on GUI thread via signal)."""
        elapsed = summary.get('elapsed', 0)
        total = summary.get('total_galleries', 0)
        log(f"Scan complete: {total} galleries in {elapsed:.1f}s", level="info", category="scanner")
        get_gallery_events().scan_results_changed.emit('')

        self._overall_bar.hide()
        self._controls.set_scanning(False)

        # Save K2S storage if the scan discovered it, then notify all open bars
        k2s_used = summary.get('k2s_storage_used')
        if k2s_used is not None:
            try:
                from src.core.file_host_config import (
                    save_k2s_family_storage,
                    get_k2s_family_storage,
                    get_family_members,
                )
                save_k2s_family_storage(k2s_used)
                used, total_quota = get_k2s_family_storage()
                left = total_quota - used
                main_win = self.parent()
                if main_win is not None:
                    mgr = getattr(main_win, 'file_host_manager', None)
                    if mgr is not None:
                        for host_id in get_family_members('k2s'):
                            mgr.storage_updated.emit(host_id, total_quota, left)
            except Exception as e:
                log(f"Failed to save K2S storage from scan: {e}", level="error", category="scanner")

        # Revert host bars to health and refresh data
        QTimer.singleShot(100, self._refresh_after_scan)

    def _on_gallery_data_loaded(self, gen: int, host_id: str, rows: list) -> None:
        """Handle async gallery data load (called on GUI thread via queued signal).

        Drops stale results using generation counter.
        """
        if gen != self._gallery_load_gen:
            # Newer load already started; ignore stale result
            return

        # Filter rows by host_id and populate table
        filtered = [r for r in rows if r.get('host_id') == host_id]
        self._gallery_table.load_results(filtered)

    def _refresh_after_scan(self) -> None:
        """Reload all data after scan completion."""
        self._gallery_table.clear_rows()
        self._host_data.clear()
        self._load_initial_data()
