#!/usr/bin/env python3
"""
pytest-qt tests for the gallery Properties window and its controller, and for
every way into it: table double-click, "Properties..." / Manage Files, and the
File Hosts column icons.

Nothing here reads the real database, uploads, checks a link or logs in: the
snapshot loader is a fake, the main window's collaborators are spec'd mocks with
real Qt signals where the controller listens, and the link checker is a fake
with the real method signatures. Every test force-closes its windows, so no
window, scanner thread or pool task outlives it.
"""

import io
import os
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec, patch

import pytest
from PyQt6.QtCore import QEvent, QObject, QRect, QSettings, Qt, pyqtSignal
from PyQt6.QtGui import QScreen
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QMainWindow, QMessageBox, QPushButton, QScrollArea,
    QTableWidgetItem,
)

from src.gui import gallery_properties_controller as controller_module
from src.gui.dialogs import gallery_properties_window as window_module
from src.gui.dialogs.gallery_properties_window import GalleryPropertiesWindow
from src.gui.file_host_controller import FileHostController
from src.gui.forum_controller import ForumController
from src.gui.gallery_details.snapshot import GallerySnapshot, HostRow, SourceListing, list_source
from src.gui.gallery_events import get_gallery_events
from src.gui.gallery_properties_controller import open_gallery_properties
from src.gui.gallery_table_controller import GalleryTableController
from src.gui.progress_tracker import ProgressTracker
from src.gui.widgets import gallery_files_panel, gallery_journey
from src.gui.widgets.context_menu_helper import GalleryContextMenuHelper
from src.gui.widgets.gallery_widgets import shown_text
from src.gui.widgets.gallery_table import GalleryTableWidget
from src.processing.file_host_worker_manager import FileHostWorkerManager
from src.processing.file_host_workers import FileHostWorker
from src.storage.database import QueueStore
from src.storage.queue_manager import GalleryQueueItem, QueueManager
from src.utils.forum_signals import get_signal_hub
from src.utils.format_utils import format_binary_size

LOCKED_REASON = "Files can't change while the gallery is uploading"


def _write_jpeg(path, size=(32, 24)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, color='red').save(buf, format='JPEG')
    path.write_bytes(buf.getvalue())
    return path


class _Signals(QObject):
    """Real signals standing in for the ones the controller connects to."""
    galleries_removed = pyqtSignal(list)
    gallery_path_changed = pyqtSignal(str, str)
    upload_started = pyqtSignal(int, str, str)
    upload_progress = pyqtSignal(int, str, object, object, float, str)
    upload_completed = pyqtSignal(int, str, dict, str)
    upload_failed = pyqtSignal(int, str, str, str)
    forum_post_changed = pyqtSignal(int)
    aboutToQuit = pyqtSignal()
    file_host_status_message = pyqtSignal(str, str)


class FakeChecker(QObject):
    """SingleLinkChecker's public surface, with its real signatures and signals."""
    busy_changed = pyqtSignal(bool)
    refused = pyqtSignal(str, str, str)
    finished = pyqtSignal(str, dict)

    def is_busy(self):
        return False

    def can_check_image(self, host_id):
        return True

    def check(self, gallery_fk, gallery_path, host_type, host_id):
        return 'started'


class FakeMainWindow(QMainWindow):
    """A real QMainWindow (so the table finds it as its window) whose collaborators are spec'd."""

    def __init__(self, sig):
        super().__init__()
        self.sig = sig
        self.items = {}
        self.queue_manager = Mock(spec=QueueManager)
        self.queue_manager.get_item.side_effect = lambda p: self.items.get(os.path.normpath(p))
        self.queue_manager.galleries_removed = sig.galleries_removed
        self.queue_manager.gallery_path_changed = sig.gallery_path_changed
        self.queue_manager.store = Mock(spec=QueueStore)

        self.file_host_manager = Mock(spec=FileHostWorkerManager)
        for name in ('upload_started', 'upload_progress', 'upload_completed', 'upload_failed'):
            setattr(self.file_host_manager, name, getattr(sig, name))
        self.workers = {}
        self.file_host_manager.get_worker.side_effect = lambda host_id: self.workers.get(host_id)

        self.file_host_controller = create_autospec(FileHostController, instance=True)
        self.file_host_controller._queue_file_host_upload.return_value = True
        # the controller's real signal, which an autospec'd attribute doesn't carry
        self.file_host_controller.status_message = sig.file_host_status_message
        self.context_menu_helper = Mock(spec=GalleryContextMenuHelper)
        self._forum_controller = Mock(spec=ForumController)
        self._forum_controller.forum_post_changed = sig.forum_post_changed

        # The properties panel reads column visibility from the main window's gallery table
        self.gallery_table = Mock(spec=GalleryTableWidget)
        self.gallery_table.isColumnHidden.return_value = False
        self.gallery_table_controller = Mock(spec=GalleryTableController)
        self.progress_tracker = Mock(spec=ProgressTracker)
        self.progress_tracker.display_status.side_effect = lambda item: item.status
        self.set_image_host_for_galleries = create_autospec(
            GalleryTableController, instance=True).set_image_host_for_galleries

        # What the journey calls (left unspec'd here: the journey's own tests pin them)
        self.start_single_item = Mock()
        self.copy_bbcode_to_clipboard = Mock()
        self.regenerate_bbcode_for_gallery = Mock()
        self.view_bbcode_files = Mock()
        self.update_forum_post_from_ui = Mock()
        self.open_forum_composer = Mock()
        self.refresh_filter = Mock()

        self.table = GalleryTableWidget()
        self.setCentralWidget(self.table)

    def add_item(self, item):
        self.items[os.path.normpath(item.path)] = item
        return item

    def add_worker(self, host_id):
        worker = Mock(spec=FileHostWorker)
        worker.current_db_id = None
        self.workers[host_id] = worker
        return worker

    def add_table_row(self, item):
        row = self.table.rowCount()
        self.table.insertRow(row)
        name = QTableWidgetItem(item.name)
        name.setData(Qt.ItemDataRole.UserRole, item.path)
        self.table.setItem(row, GalleryTableWidget.COL_NAME, name)
        return row


class FakeLoader:
    """Stands in for load_gallery_snapshot: records each call's gallery_fk, can hold a call back."""

    def __init__(self):
        self.calls = []
        self.snapshots = {}       # gallery_fk -> snapshot
        self.per_call = {}        # call number -> snapshot (overrides)
        self.gates = {}           # call number -> threading.Event to wait on
        self._lock = threading.Lock()

    def __call__(self, store, gallery_fk, *args, **kwargs):
        with self._lock:
            number = len(self.calls)
            self.calls.append(gallery_fk)
            gate = self.gates.get(number)
        if gate is not None:
            gate.wait(5)
        if number in self.per_call:
            return self.per_call[number]
        return self.snapshots[gallery_fk]


def make_row(host_id, display_name, state, **kw):
    values = dict(host_id=host_id, display_name=display_name, state=state, sent_ts=1100,
                  checked_ts=1200, download_url=f'https://{host_id}.example/file/abc', error='',
                  progress=None, file_size=None, part_count=1)
    values.update(kw)
    return HostRow(**values)


def make_snapshot(item, rows=(), **kw):
    """A snapshot of the item; what is on disk is read as the real loader reads it (list_source)."""
    values = dict(path=item.path, gallery_fk=item.db_id, host_rows=list(rows), image_scan=None,
                  images=[], forum_posts=[], destinations=[],
                  source=list_source(item.path, getattr(item, 'media_type', None) or 'image'))
    values.update(kw)
    return GallerySnapshot(**values)


def row_names(panel):
    return [panel.file_list.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
            for i in range(panel.file_list.topLevelItemCount())]


@contextmanager
def gui_thread_file_calls():
    """Record every folder or file read made on the GUI thread (other threads read freely)."""
    calls = []
    main = threading.main_thread()

    def watch(real, name):
        def call(*args, **kwargs):
            if threading.current_thread() is main:
                calls.append((name, args))
            return real(*args, **kwargs)
        return call

    with patch.object(os, 'listdir', watch(os.listdir, 'listdir')), \
            patch.object(os, 'scandir', watch(os.scandir, 'scandir')), \
            patch.object(os.path, 'isdir', watch(os.path.isdir, 'isdir')), \
            patch.object(os.path, 'isfile', watch(os.path.isfile, 'isfile')), \
            patch.object(os.path, 'exists', watch(os.path.exists, 'exists')), \
            patch.object(os.path, 'getsize', watch(os.path.getsize, 'getsize')):
        yield calls

@pytest.fixture
def env(qtbot, tmp_path):
    sig = _Signals()
    mw = FakeMainWindow(sig)
    qtbot.addWidget(mw)
    loader = FakeLoader()
    fake_app = SimpleNamespace(instance=lambda: SimpleNamespace(aboutToQuit=sig.aboutToQuit))

    def add_gallery(name='Summer', db_id=7, status='completed', rows=(), files=0, **kw):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        for i in range(files):
            _write_jpeg(folder / f"img{i}.jpg")
        item = GalleryQueueItem(path=os.path.normpath(str(folder)), name=name, status=status,
                                db_id=db_id, total_images=files, uploaded_images=files,
                                image_host_id='imx', gallery_id='', finished_time=1000.0, **kw)
        mw.add_item(item)
        loader.snapshots[db_id] = make_snapshot(item, rows)
        return item

    def add_video(name='clip.mp4', db_id=9, exists=True):
        video = tmp_path / name
        if exists:
            video.write_bytes(b'x' * 10)
        item = GalleryQueueItem(path=os.path.normpath(str(video)), name=name, status='completed',
                                db_id=db_id, media_type='video', image_host_id='imx', gallery_id='',
                                finished_time=1000.0)
        mw.add_item(item)
        loader.snapshots[db_id] = make_snapshot(item)
        return item

    def wait_loaded(window):
        qtbot.waitUntil(lambda: window.snapshot is not None, timeout=5000)

    def wait_scanned(panel):
        qtbot.waitUntil(lambda: not panel.is_scanning(), timeout=5000)

    with patch.object(window_module, 'load_gallery_snapshot', loader), \
            patch.object(controller_module, 'QApplication', fake_app), \
            patch.object(gallery_journey, 'get_single_link_checker', return_value=FakeChecker()), \
            patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("[b]x[/b]", 'database')):
        yield SimpleNamespace(mw=mw, sig=sig, loader=loader, add_gallery=add_gallery, add_video=add_video,
                              wait_loaded=wait_loaded, tmp_path=tmp_path, wait_scanned=wait_scanned)
        for gate in loader.gates.values():
            gate.set()
        controller = getattr(mw, '_gallery_properties_controller', None)
        if controller is not None:
            controller.shutdown()


@pytest.fixture
def restore_app_style():
    """Put the application's stylesheet and palette back after a test that applies a theme."""
    app = QApplication.instance()
    sheet, palette = app.styleSheet(), app.palette()
    yield
    app.setStyleSheet(sheet)
    app.setPalette(palette)


@pytest.fixture
def real_theme(restore_app_style):
    """The dark theme and the app's icons, as the app starts: the host rows' widths depend on the theme's
    button paddings, on the icon buttons having icons and on the font. Puts the icon manager and font back."""
    from PyQt6.QtGui import QFont, QFontDatabase
    from src.gui import icon_manager as icons
    from src.gui.theme_manager import ThemeManager, get_assets_dir
    # The test platform has no fonts (every glyph is a box, 12 px wide): text widths need a real one
    segoe = r"C:\Windows\Fonts\segoeui.ttf"
    if not os.path.exists(segoe) or QFontDatabase.addApplicationFont(segoe) < 0:
        pytest.skip("needs Segoe UI: the widths of the host rows depend on the text")
    app_font = QApplication.font()
    QApplication.setFont(QFont("Segoe UI", 9))
    previous = icons._icon_manager
    ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                 refresh_all_status_icons=lambda: None)).apply_theme('dark')
    icons.init_icon_manager(get_assets_dir())
    QApplication.processEvents()
    yield
    icons._icon_manager = previous
    QApplication.setFont(app_font)


def controller_of(env):
    return env.mw._gallery_properties_controller


def open_windows(env):
    controller = getattr(env.mw, '_gallery_properties_controller', None)
    return [] if controller is None else controller.windows()


def double_click_cell(qtbot, table, row, column):
    """What the platform delivers for a double-click: click, press, then the double-click event."""
    from PyQt6.QtCore import QPointF
    from PyQt6.QtGui import QMouseEvent
    index = table.model().index(row, column)
    table.scrollTo(index)
    pos = table.visualRect(index).center()
    viewport = table.viewport()
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mousePress(viewport, Qt.MouseButton.LeftButton, pos=pos)
    event = QMouseEvent(QMouseEvent.Type.MouseButtonDblClick, QPointF(pos),
                        QPointF(viewport.mapToGlobal(pos)), Qt.MouseButton.LeftButton,
                        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(viewport, event)
    qtbot.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=pos)


# ------------------------------------------------------------------ entry points

class TestDoubleClick:
    @pytest.mark.parametrize("status", ['ready', 'completed', 'failed', 'uploading'])
    def test_double_click_opens_window_for_any_status(self, qtbot, env, status):
        item = env.add_gallery(status=status)
        row = env.mw.add_table_row(item)
        env.mw.show()

        double_click_cell(qtbot, env.mw.table, row, GalleryTableWidget.COL_NAME)

        window = controller_of(env).window_for(item.path)
        assert isinstance(window, GalleryPropertiesWindow)
        assert window.isVisible()
        assert window.windowTitle() == item.name
        # Double-click no longer starts an upload or opens the BBCode viewer
        env.mw.start_single_item.assert_not_called()
        env.mw.view_bbcode_files.assert_not_called()

    def test_double_click_custom_cell_edits_not_opens(self, qtbot, env):
        item = env.add_gallery()
        row = env.mw.add_table_row(item)
        table = env.mw.table
        table.setColumnHidden(GalleryTableWidget.COL_CUSTOM1, False)
        table.setItem(row, GalleryTableWidget.COL_CUSTOM1, QTableWidgetItem("note"))
        env.mw.show()

        double_click_cell(qtbot, table, row, GalleryTableWidget.COL_CUSTOM1)

        assert open_windows(env) == []
        assert table.state() == QAbstractItemView.State.EditingState

    def test_manage_gallery_files_alias_opens_files_tab(self, env):
        item = env.add_gallery(status='failed')
        env.mw.add_table_row(item)

        env.mw.table.manage_gallery_files(item.path)

        window = controller_of(env).window_for(item.path)
        assert window is not None
        assert window.current_tab() == 'files'

    def test_properties_menu_target_exists_on_the_table(self, env):
        """The menu's "Properties..." delegates 'open_gallery_properties' (path) to the table."""
        item = env.add_gallery()
        env.mw.table.open_gallery_properties(item.path)
        window = controller_of(env).window_for(item.path)
        assert window is not None and window.current_tab() == 'overview'

    def test_unknown_path_opens_nothing(self, env):
        assert open_gallery_properties(env.mw, os.path.join(str(env.tmp_path), 'nope')) is None


class TestHostIcons:
    def test_host_icon_click_opens_window_at_host(self, env):
        item = env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'online')])
        fhc = FileHostController(env.mw)

        with patch.object(QDialog, 'exec') as dialog_exec, \
                patch.object(GalleryPropertiesWindow, 'focus_host', autospec=True) as focus:
            fhc._on_file_host_icon_clicked(item.path, 'keep2share')

        window = controller_of(env).window_for(item.path)
        focus.assert_called_once_with(window, 'keep2share')
        dialog_exec.assert_not_called()
        dialogs = [w for w in QApplication.topLevelWidgets() if isinstance(w, QDialog) and w.isVisible()]
        assert dialogs == [window]

    def test_host_icon_double_click_same_as_click(self, qtbot, env):
        item = env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'offline')])
        env.mw.add_table_row(item)
        fhc = FileHostController(env.mw)

        with patch.object(fhc, '_queue_file_host_upload') as queue:
            # What Qt delivers for a double-click on an icon: the click, the
            # table's double-click, then the delegate's double-click.
            fhc._on_file_host_icon_clicked(item.path, 'keep2share')
            env.mw.table.open_gallery_properties(item.path)
            fhc._on_file_host_icon_double_clicked(item.path, 'keep2share')

            window = controller_of(env).window_for(item.path)
            env.wait_loaded(window)
            qtbot.waitUntil(
                lambda: window.journey.host_row('keep2share').property('focused') == 'true', timeout=3000)
        queue.assert_not_called()
        assert window.current_tab() == 'overview'
        assert len(open_windows(env)) == 1


# ------------------------------------------------------------- one per gallery

class TestOnePerGallery:
    def test_same_gallery_brings_existing_window_to_front(self, env):
        item = env.add_gallery()
        first = open_gallery_properties(env.mw, item.path)
        second = open_gallery_properties(env.mw, item.path, 'files')
        assert first is second
        assert open_windows(env) == [first]
        assert second.current_tab() == 'files'

    def test_two_galleries_two_windows(self, env):
        a = env.add_gallery('A', db_id=7)
        b = env.add_gallery('B', db_id=8)
        wa = open_gallery_properties(env.mw, a.path)
        wb = open_gallery_properties(env.mw, b.path)
        assert wa is not wb
        assert sorted(w.windowTitle() for w in open_windows(env)) == ['A', 'B']

    def test_second_window_does_not_cover_the_first(self, env):
        wa = open_gallery_properties(env.mw, env.add_gallery('A', db_id=7).path)
        wb = open_gallery_properties(env.mw, env.add_gallery('B', db_id=8).path)
        assert wb.pos() != wa.pos()
        avail = wb.screen().availableGeometry()
        assert avail.contains(wb.pos())  # its title bar stays reachable

    def test_third_window_does_not_cover_either(self, env):
        windows = [open_gallery_properties(env.mw, env.add_gallery(n, db_id=i).path)
                   for i, n in enumerate(('A', 'B', 'C'), start=7)]
        positions = [(w.pos().x(), w.pos().y()) for w in windows]
        assert len(set(positions)) == 3

    def test_window_is_non_modal_and_deletes_on_close(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        assert not window.isModal()
        assert window.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)


# ---------------------------------------------------------------- live updates

class TestRouting:
    def test_enabled_hosts_are_read_off_the_gui_thread(self, qtbot, env):
        """The INI is parsed per host on every read: that happens on the pool, not the GUI thread."""
        gui_thread = threading.current_thread()
        threads = []
        real = window_module._enabled_file_hosts

        def spy():
            threads.append(threading.current_thread())
            return real()

        item = env.add_gallery()
        with patch.object(window_module, '_enabled_file_hosts', side_effect=spy):
            window = open_gallery_properties(env.mw, item.path)
            env.wait_loaded(window)
        assert threads and all(t is not gui_thread for t in threads)

    def test_progress_for_other_gallery_ignored(self, env):
        item = env.add_gallery()
        other = os.path.join(str(env.tmp_path), 'Other')
        window = open_gallery_properties(env.mw, item.path)

        with patch.object(window.journey, 'set_progress') as progress, \
                patch.object(window.journey, 'set_host_progress') as host_progress:
            get_gallery_events().gallery_progress.emit(other, 3, 10)
            env.sig.upload_progress.emit(99, 'keep2share', 1, 2, 3.0, other)
            progress.assert_not_called()
            host_progress.assert_not_called()

            get_gallery_events().gallery_progress.emit(item.path, 3, 10)
            env.sig.upload_progress.emit(item.db_id, 'keep2share', 1, 2, 3.0, '')
        progress.assert_called_once_with(3, 10)
        host_progress.assert_called_once_with('keep2share', 1, 2, 3.0)

    def test_host_upload_events_reload_by_db_id_or_path(self, qtbot, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        before = len(env.loader.calls)
        env.sig.upload_completed.emit(item.db_id, 'keep2share', {}, '')
        qtbot.waitUntil(lambda: len(env.loader.calls) == before + 1, timeout=3000)
        env.sig.upload_failed.emit(0, 'keep2share', 'boom', item.path)
        qtbot.waitUntil(lambda: len(env.loader.calls) == before + 2, timeout=3000)

    def test_removed_gallery_closes_window(self, qtbot, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        with qtbot.waitSignal(window.closed, timeout=3000):
            env.sig.galleries_removed.emit([item.db_id])
        assert controller_of(env).window_for(item.path) is None

    def test_removed_other_gallery_keeps_window(self, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.sig.galleries_removed.emit([item.db_id + 100])
        assert controller_of(env).window_for(item.path) is window
        assert window.isVisible()

    def test_removed_gallery_with_pending_changes_discards_and_writes_nothing(self, qtbot, env):
        item = env.add_gallery(status='ready', files=2)
        outside = _write_jpeg(env.tmp_path / 'new.jpg')
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        window.select_tab('files')
        panel = window.files_panel
        panel.add_paths([str(outside)])
        assert panel.has_pending_changes()
        before = sorted(os.listdir(item.path))

        with patch.object(gallery_files_panel, 'copy_files_into_gallery') as copy, \
                patch.object(gallery_files_panel.QFile, 'moveToTrash') as trash, \
                patch.object(QMessageBox, 'question') as question, \
                qtbot.waitSignal(window.closed, timeout=3000):
            env.sig.galleries_removed.emit([item.db_id])

        copy.assert_not_called()
        trash.assert_not_called()
        question.assert_not_called()
        env.mw.queue_manager.rescan_gallery_additive.assert_not_called()
        assert sorted(os.listdir(item.path)) == before
        assert controller_of(env).window_for(item.path) is None

    def test_relocated_gallery_reloads_and_keeps_working(self, qtbot, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        env.loader.calls.clear()
        new_path = os.path.join(str(env.tmp_path), 'Moved')

        env.sig.gallery_path_changed.emit(item.path, new_path)

        qtbot.waitUntil(lambda: env.loader.calls == [item.db_id], timeout=3000)
        # The queue doesn't know the gallery by its new path, so the key stays
        assert controller_of(env).window_for(item.path) is window
        assert window.isVisible()

    def test_relocated_gallery_rekeys_when_the_queue_knows_the_new_path(self, qtbot, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        new_path = os.path.normpath(os.path.join(str(env.tmp_path), 'Moved'))
        moved = GalleryQueueItem(path=new_path, name=item.name, status=item.status, db_id=item.db_id)
        env.mw.add_item(moved)

        env.sig.gallery_path_changed.emit(item.path, new_path)

        assert controller_of(env).window_for(new_path) is window
        assert window.gallery_path == new_path

    def test_bbcode_regenerated_reloads_matching_window(self, qtbot, env):
        a = env.add_gallery('A', db_id=7)
        b = env.add_gallery('B', db_id=8)
        wa = open_gallery_properties(env.mw, a.path)
        wb = open_gallery_properties(env.mw, b.path)
        env.wait_loaded(wa)
        env.wait_loaded(wb)
        env.loader.calls.clear()

        get_signal_hub().bbcode_regenerated.emit(7, 'template_edit')

        qtbot.waitUntil(lambda: env.loader.calls == [7], timeout=3000)
        qtbot.wait(300)
        assert env.loader.calls == [7]

    def test_forum_post_changed_reloads_every_window(self, qtbot, env):
        wa = open_gallery_properties(env.mw, env.add_gallery('A', db_id=7).path)
        wb = open_gallery_properties(env.mw, env.add_gallery('B', db_id=8).path)
        env.wait_loaded(wa)
        env.wait_loaded(wb)
        env.loader.calls.clear()
        env.sig.forum_post_changed.emit(3)
        qtbot.waitUntil(lambda: sorted(env.loader.calls) == [7, 8], timeout=3000)

    def test_scan_results_for_everyone_reload_every_window(self, qtbot, env):
        wa = open_gallery_properties(env.mw, env.add_gallery('A', db_id=7).path)
        wb = open_gallery_properties(env.mw, env.add_gallery('B', db_id=8).path)
        env.wait_loaded(wa)
        env.wait_loaded(wb)
        env.loader.calls.clear()
        get_gallery_events().scan_results_changed.emit('')
        qtbot.waitUntil(lambda: sorted(env.loader.calls) == [7, 8], timeout=3000)

    def test_reloads_are_debounced(self, qtbot, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        env.loader.calls.clear()
        for _ in range(5):
            get_gallery_events().gallery_changed.emit(item.path)
        qtbot.waitUntil(lambda: env.loader.calls == [item.db_id], timeout=3000)
        qtbot.wait(300)
        assert env.loader.calls == [item.db_id]

    def test_stale_snapshot_dropped(self, qtbot, env):
        item = env.add_gallery()
        older = make_snapshot(item, [make_row('keep2share', 'Keep2Share', 'offline')])
        newer = make_snapshot(item, [make_row('keep2share', 'Keep2Share', 'online')])
        env.loader.per_call = {1: older, 2: newer}
        env.loader.gates[1] = threading.Event()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)

        window.reload_snapshot()
        qtbot.waitUntil(lambda: len(env.loader.calls) == 2, timeout=3000)  # the older one is held
        window.reload_snapshot()
        qtbot.waitUntil(lambda: window.snapshot is newer, timeout=3000)

        env.loader.gates[1].set()  # the older load finishes last
        qtbot.waitUntil(lambda: window.pending_loads() == 0, timeout=3000)
        qtbot.wait(50)
        assert window.snapshot is newer

    def test_failed_read_says_so_and_the_next_reload_clears_it(self, qtbot, env):
        item = env.add_gallery()
        snapshot = env.loader.snapshots.pop(item.db_id)  # the read raises
        window = open_gallery_properties(env.mw, item.path)
        qtbot.waitUntil(lambda: len(env.loader.calls) == 1 and window.pending_loads() == 0, timeout=3000)

        assert window.load_error_label.isVisibleTo(window)
        assert window.load_error_label.text() == "Couldn't read this gallery's details."
        assert window.snapshot is None

        env.loader.snapshots[item.db_id] = snapshot
        window.reload_snapshot()
        env.wait_loaded(window)
        assert not window.load_error_label.isVisibleTo(window)

    def test_app_quit_force_closes_windows(self, qtbot, env):
        a = env.add_gallery('A', db_id=7, status='ready', files=1)
        wa = open_gallery_properties(env.mw, a.path)
        wb = open_gallery_properties(env.mw, env.add_gallery('B', db_id=8).path)
        wa.select_tab('files')
        wa.files_panel.add_paths([str(_write_jpeg(env.tmp_path / 'extra.jpg'))])

        with patch.object(QMessageBox, 'question') as question, \
                qtbot.waitSignals([wa.closed, wb.closed], timeout=3000):
            env.sig.aboutToQuit.emit()
        question.assert_not_called()
        assert open_windows(env) == []


# ------------------------------------------------------------------- the window

class TestWindow:
    def test_tabs(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        assert window.tab_names() == ["Overview", "Files"]

    def test_default_size_and_key(self, env):
        assert window_module.GEOMETRY_KEY == "GalleryPropertiesWindow/geometry3"
        assert window_module.DEFAULT_SIZE == (1100, 820)
        # A size an earlier layout saved doesn't carry over; the new key is cleared first, since
        # QSettings outlive a test and a window an earlier test closed saved its size there
        QSettings("BBDropUploader", "BBDropGUI").remove("GalleryPropertiesWindow/geometry3")
        path = env.add_gallery().path
        with patch.object(QScreen, 'availableGeometry', return_value=QRect(0, 0, 1920, 1040)):
            window = open_gallery_properties(env.mw, path)
        assert (window.width(), window.height()) == (1100, 820)

    def test_default_size_is_clamped_to_a_small_screen(self, env):
        QSettings("BBDropUploader", "BBDropGUI").remove("GalleryPropertiesWindow/geometry3")
        path = env.add_gallery().path
        with patch.object(QScreen, 'availableGeometry', return_value=QRect(0, 0, 1366, 728)):
            window = open_gallery_properties(env.mw, path)
        assert window.height() <= int(728 * 0.95) == 691
        assert window.width() == 1100

    def test_body_scrolls_sideways_when_narrow(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        assert window.body_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded

    def test_window_title_is_gallery_name(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery('Summer Trip 2026').path)
        assert window.windowTitle() == "Summer Trip 2026"
        other = open_gallery_properties(env.mw, env.add_gallery('X', db_id=8, tab_name='Main').path)
        assert other.windowTitle() == "X"

    def test_files_tab_reads_count(self, qtbot, env):
        item = env.add_gallery()
        snap = env.loader.snapshots[item.db_id]
        snap.source.files = [os.path.join(item.path, f"img{i}.jpg") for i in range(6)]
        snap.images = [(f"rec{i}.jpg", {}) for i in range(74)]
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        assert window.tab_names() == ["Overview", "Files (6)"]
        assert not hasattr(window, 'files_badge')
        assert not window._files_loaded  # set from the snapshot, before the Files tab loads

        # A new count shows too
        snap.source.files = snap.source.files[:3]
        window.reload_snapshot()
        qtbot.waitUntil(lambda: window.tab_names()[1] == "Files (3)", timeout=3000)

    def test_files_tab_counts_recorded_images_when_the_folder_is_missing(self, qtbot, env):
        item = env.add_gallery()
        snap = env.loader.snapshots[item.db_id]
        snap.images = [(f"rec{i}.jpg", {}) for i in range(74)]
        snap.source.exists = False
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        assert window.tab_names() == ["Overview", "Files (74)"]

    def test_files_count_makes_no_filesystem_call(self, env):
        """The snapshot says whether the folder exists (read on the pool): a stat on a slow
        mapped drive must never block the window."""
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        empty_folder = make_snapshot(item, images=[("a.jpg", {})], source=SourceListing(item.path, exists=True))
        missing = make_snapshot(item, images=[("a.jpg", {})], source=SourceListing(item.path, exists=False))
        with patch.object(window_module.os.path, 'isdir', side_effect=AssertionError("stat")) as isdir,                 patch.object(window_module.os.path, 'exists', side_effect=AssertionError("stat")) as exists:
            window._set_files_count(empty_folder)
            assert window.tab_names()[1] == "Files (0)"  # the folder is there, with no images in it
            window._set_files_count(missing)
            assert window.tab_names()[1] == "Files (1)"
        isdir.assert_not_called()
        exists.assert_not_called()

    def test_files_tab_counts_a_video_file(self, env):
        """A video gallery's path is its file: the tab counts the one row the Files tab lists."""
        item = env.add_video()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        assert window.tab_names()[1] == "Files (1)"
        with gui_thread_file_calls() as calls:
            window.select_tab('files')
        panel = window.files_panel
        assert panel.file_list.topLevelItemCount() == 1
        assert panel.file_list.topLevelItem(0).text(2) == format_binary_size(10, precision=2)
        assert not panel.notice_label.isVisibleTo(panel)
        assert calls == []

    def test_a_missing_video_says_file_missing(self, env):
        item = env.add_video(exists=False)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        assert window.tab_names()[1] == "Files (0)"
        window.select_tab('files')
        panel = window.files_panel
        assert panel.folder_missing()
        assert panel.notice_label.text() == f"File missing: {os.path.normpath(item.path)}"
        assert not panel.add_btn.isVisibleTo(window) and not panel.remove_btn.isVisibleTo(window)

    def test_files_tab_lists_without_reading_the_folder_on_the_gui_thread(self, env):
        """The Files tab is listed from the snapshot, read on the pool thread."""
        item = env.add_gallery(status='ready', files=2)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        with gui_thread_file_calls() as calls:
            window.select_tab('files')
        assert window.files_panel.file_list.topLevelItemCount() == 2
        assert calls == []
        env.wait_scanned(window.files_panel)

    def test_files_tab_waits_for_the_first_snapshot(self, qtbot, env):
        item = env.add_gallery(status='ready', files=2)
        env.loader.gates[0] = gate = threading.Event()
        window = open_gallery_properties(env.mw, item.path)
        window.select_tab('files')
        assert window.files_panel.file_list.topLevelItemCount() == 0
        gate.set()
        qtbot.waitUntil(lambda: window.files_panel.file_list.topLevelItemCount() == 2, timeout=3000)
        env.wait_scanned(window.files_panel)

    def test_files_tab_follows_a_folder_that_goes_and_comes_back(self, qtbot, env):
        item = env.add_gallery(status='ready', files=2)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        window.select_tab('files')
        panel = window.files_panel
        env.wait_scanned(panel)
        assert not panel.folder_missing() and panel.add_btn.isEnabled()
        on_disk = env.loader.snapshots[item.db_id]

        # Gone while the tab is open: the recorded images, read-only, as a missing folder shows
        env.loader.snapshots[item.db_id] = make_snapshot(
            item, images=[('img0.jpg', {'image_url': 'https://imx.to/i/a'})],
            source=SourceListing(item.path, exists=False))
        window.reload_snapshot()
        qtbot.waitUntil(panel.folder_missing, timeout=3000)
        assert row_names(panel) == ['img0.jpg']
        assert panel.notice_label.text() == f"Folder missing: {os.path.normpath(item.path)}"
        panel.select_file('img0.jpg')
        assert not panel.add_btn.isEnabled() and not panel.remove_btn.isEnabled()

        # Back: listed from disk again, editable
        env.loader.snapshots[item.db_id] = on_disk
        window.reload_snapshot()
        qtbot.waitUntil(lambda: not panel.folder_missing(), timeout=3000)
        assert row_names(panel) == ['img0.jpg', 'img1.jpg']
        panel.select_file('img1.jpg')
        assert panel.add_btn.isEnabled() and panel.remove_btn.isEnabled()
        env.wait_scanned(panel)

    def test_a_folder_that_comes_back_keeps_pending_changes_until_they_go(self, qtbot, env, tmp_path):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        window.select_tab('files')
        panel = window.files_panel
        env.wait_scanned(panel)
        extra = _write_jpeg(tmp_path / 'extra.jpg')
        panel.add_paths([str(extra)])
        env.wait_scanned(panel)
        assert panel.has_pending_changes()
        on_disk = env.loader.snapshots[item.db_id]
        env.loader.snapshots[item.db_id] = make_snapshot(item, source=SourceListing(item.path, exists=False))
        window.reload_snapshot()
        qtbot.waitUntil(panel.folder_missing, timeout=3000)
        assert panel.has_pending_changes()  # kept: Discard drops them

        env.loader.snapshots[item.db_id] = on_disk
        calls = len(env.loader.calls)
        window.reload_snapshot()
        qtbot.waitUntil(lambda: len(env.loader.calls) > calls and window.pending_loads() == 0, timeout=3000)
        QApplication.processEvents()
        assert panel.folder_missing() and panel.has_pending_changes()  # still pending: not listed again

        panel.discard_changes()  # nothing pending: the window reads the gallery again and lists it
        qtbot.waitUntil(lambda: not panel.folder_missing(), timeout=3000)
        assert row_names(panel) == ['img0.jpg']
        env.wait_scanned(panel)

    @pytest.mark.parametrize("width", [980, 1400])
    def test_left_column_is_270_wide(self, qtbot, env, width):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        env.wait_loaded(window)
        window.resize(width, 760)
        qtbot.waitUntil(lambda: window.width() >= width, timeout=2000)
        QApplication.processEvents()
        assert window.left_column.width() == 270
        assert window.right_column.width() > 0
        # 14 px padding, then the 270 px column, a 16 px gap and the right column
        assert window.left_column.x() == 14
        assert window.right_column.x() == 14 + 270 + 16
        assert window.left_column.parentWidget() is window.body_scroll.widget()
        assert window.right_column.parentWidget() is window.body_scroll.widget()

    def test_body_has_one_scroll(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        assert isinstance(window.body_scroll, QScrollArea)
        assert window.journey.findChildren(QScrollArea) == []
        assert window.properties_panel.findChildren(QScrollArea) == []
        assert window.body_scroll.isAncestorOf(window.journey)
        assert window.body_scroll.isAncestorOf(window.properties_panel)

    def test_focus_host_scrolls_body(self, qtbot, env):
        rows = [make_row(f'host{i}', f'Host {i}', 'online') for i in range(12)]
        item = env.add_gallery(rows=rows)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        window.resize(980, 500)
        qtbot.waitExposed(window)
        assert window.body_scroll.verticalScrollBar().value() == 0
        window.focus_host('host11')
        qtbot.waitUntil(lambda: window.body_scroll.verticalScrollBar().value() > 0, timeout=2000)
        assert window.journey.scroll_bar_value() == window.body_scroll.verticalScrollBar().value()

    @pytest.mark.parametrize("theme", ['dark', 'light'])
    def test_status_labels_keep_their_colours(self, qtbot, env, restore_app_style, theme):
        """The window's own label colour must not override the app's QLabel[class=...] colours,
        inside the window or in a dialog parented to it."""
        from PyQt6.QtWidgets import QLabel
        from src.gui.theme_manager import ThemeManager, get_color_token
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme(theme)
        child = QDialog(window)
        child_label = QLabel("warning", child)
        child_label.setProperty("class", "status-warning")
        QApplication.processEvents()

        def colour(label):
            label.ensurePolished()
            return label.palette().color(label.foregroundRole()).name()

        warning = get_color_token('status.warning', is_dark=theme == 'dark').name()
        assert colour(window.load_error_label) == warning
        assert colour(window.files_panel.notice_label) == warning
        # the scan row's label is a plain label: the window's own text colour, in the theme's size
        assert colour(window.files_panel.scan_label) == get_color_token('text.primary', is_dark=theme == 'dark').name()
        assert colour(child_label) == warning
        # A label with no class still gets the window's text colour
        plain = window.apply_bar.findChildren(QLabel)[0]
        assert colour(plain) == get_color_token('text.primary', is_dark=theme == 'dark').name()
        assert plain.font().pointSizeF() == 9.0  # the window's body font
        child.deleteLater()

    @pytest.mark.parametrize("theme", ['dark', 'light'])
    def test_step_status_words_and_errors_take_the_status_colours(self, qtbot, env, restore_app_style, theme):
        """With the real theme on: a forum post's status word has the app's online-status colour, and an
        Error: line is in the offline colour (the window's own text colour must not win)."""
        from src.gui.theme_manager import ThemeManager, get_online_status_colors
        item = env.add_gallery(status='upload_failed', error_message='Connection reset')
        env.loader.snapshots[item.db_id].forum_posts = [
            dict(id=1, forum_fk=3, kind='thread', target_id='9', status='posted', posted_url='https://x/1',
                 posted_ts=1_700_000_000, last_error=None),
            dict(id=2, forum_fk=3, kind='thread', target_id='9', status='stale', posted_url='https://x/2',
                 posted_ts=1_700_000_000, last_error=None),
            dict(id=3, forum_fk=3, kind='thread', target_id='9', status='failed', posted_url=None,
                 posted_ts=None, last_error='HTTP 403')]
        with patch.object(gallery_journey.theme_manager, 'is_dark_mode', return_value=theme == 'dark'):
            window = open_gallery_properties(env.mw, item.path)
            env.wait_loaded(window)
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme(theme)
        window.resize(1100, 820)
        window.show()
        qtbot.waitExposed(window)
        QApplication.processEvents()
        colours = get_online_status_colors(theme == 'dark')

        def colour(widget):
            widget.ensurePolished()
            return widget.palette().color(widget.foregroundRole()).name()

        posted, stale, failed = window.journey.forum_rows()
        assert colour(posted.status) == colours['online'].name()
        assert colour(stale.status) == colours['partial'].name()
        assert colour(failed.status) == colours['offline'].name()
        assert colour(failed.error_text.viewport()) == colours['offline'].name()
        assert colour(window.journey.images_error.viewport()) == colours['offline'].name()

    @pytest.mark.parametrize("theme", ['dark', 'light'])
    def test_value_text_is_plain(self, qtbot, env, restore_app_style, theme):
        """A read-only value has no box: every pixel matches the background behind it."""
        from src.gui.theme_manager import ThemeManager
        from src.gui.widgets.gallery_widgets import ValueText
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme(theme)
        window.resize(1100, 820)
        window.show()
        qtbot.waitExposed(window)
        QApplication.processEvents()
        folder = window.properties_panel.value_widgets['FOLDER']
        assert isinstance(folder, ValueText) and folder.property('plainLook') == 'true'
        folder.set_value("")  # no text: any pixel that differs from the column behind it is the box
        QApplication.processEvents()
        image = window.grab().toImage()
        top_left = folder.mapTo(window, folder.rect().topLeft())
        behind = image.pixelColor(top_left.x() - 2, top_left.y() + folder.height() // 2)
        assert behind.alpha() == 255
        for y in range(folder.height()):
            for x in range(folder.width()):
                assert image.pixelColor(top_left.x() + x, top_left.y() + y) == behind, (x, y)

        # the BBCode preview is the exception: it keeps the theme's own box
        preview = [w for w in window.journey.findChildren(ValueText) if w.property('plainLook') == 'false']
        assert len(preview) == 1


    def test_theme_switch_repolishes(self, qtbot, env, restore_app_style):
        from src.gui.theme_manager import ThemeManager
        item = env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'offline')])
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        bar = window.attention_bar
        assert bar.isVisibleTo(window)
        themes = ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None,
                                              _refresh_button_icons=lambda: None,
                                              refresh_all_status_icons=lambda: None))

        def background():
            QApplication.processEvents()
            return bar.grab().toImage().pixelColor(2, 2).name()

        themes.apply_theme('dark')
        assert background() == "#3a2f17"
        themes.apply_theme('light')
        assert background() == "#fdf1e3"

    @pytest.mark.parametrize("event_type", [QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange])
    def test_a_theme_switch_with_the_window_open_recolours_it(self, qtbot, env, event_type):
        """Icons, status words, the attention dot and the step circles are read from the theme at refresh:
        a switch while the window is open makes the window refresh, with no change to the gallery."""
        from src.gui import icon_manager as icons
        from src.gui import theme_manager
        from src.gui.theme_manager import get_assets_dir, get_online_status_colors
        previous = icons._icon_manager
        icons.init_icon_manager(get_assets_dir())
        dark = Mock(return_value=True)
        try:
            with patch.object(theme_manager, 'is_dark_mode', dark):
                item = env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'offline')])
                window = open_gallery_properties(env.mw, item.path)
                env.wait_loaded(window)

                def look():
                    row = window.journey.host_row('keep2share')
                    return (row.copy_button.icon().cacheKey(), row.status.styleSheet(),
                            window.attention_bar.dot.color().name(),
                            window.journey.step_widget("File hosts").circle.color().name())

                before = look()
                assert before[1] == f"color: {get_online_status_colors(True)['offline'].name()};"
                dark.return_value = False
                QApplication.sendEvent(window, QEvent(event_type))
                qtbot.waitUntil(lambda: look()[1] == f"color: {get_online_status_colors(False)['offline'].name()};",
                                timeout=3000)
                after = look()
                assert all(a != b for a, b in zip(after, before)), (before, after)
                assert after[2] == get_online_status_colors(False)['partial'].name()  # an offline link is a warning
        finally:
            icons._icon_manager = previous

    def test_the_apps_own_theme_switch_reaches_the_open_window(self, qtbot, env, restore_app_style):
        """The real ThemeManager.apply_theme, as set_theme_mode calls it after storing the new mode."""
        from src.gui import theme_manager
        dark = Mock(return_value=True)
        with patch.object(theme_manager, 'is_dark_mode', dark):
            theme_manager.ThemeManager(SimpleNamespace(
                setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                refresh_all_status_icons=lambda: None)).apply_theme('dark')
            window = open_gallery_properties(env.mw, env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'offline')]).path)
            env.wait_loaded(window)
            row = window.journey.host_row('keep2share')
            before = row.status.styleSheet()
            dark.return_value = False
            theme_manager.ThemeManager(SimpleNamespace(
                setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                refresh_all_status_icons=lambda: None)).apply_theme('light')
            qtbot.waitUntil(lambda: window.journey.host_row('keep2share').status.styleSheet() != before, timeout=3000)

    def test_a_palette_event_without_a_theme_change_reads_nothing_again(self, qtbot, env):
        from src.gui import theme_manager
        with patch.object(theme_manager, 'is_dark_mode', return_value=True):
            window = open_gallery_properties(env.mw, env.add_gallery().path)
            env.wait_loaded(window)
            loads = len(env.loader.calls)
            QApplication.sendEvent(window, QEvent(QEvent.Type.PaletteChange))
            qtbot.wait(window_module.RELOAD_DEBOUNCE_MS * 3)
            assert window.pending_loads() == 0 and len(env.loader.calls) == loads

    def test_files_tab_loads_lazily(self, qtbot, env):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        panel = window.files_panel
        assert panel.scanner is None
        assert panel.file_list.topLevelItemCount() == 0

        window.select_tab('files')

        assert panel.file_list.topLevelItemCount() == 1
        assert panel.scanner is not None

    def test_files_tab_loads_when_its_tab_is_clicked(self, env):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        window.tabs.setCurrentIndex(1)
        assert window.files_panel.file_list.topLevelItemCount() == 1

    def test_files_tab_names_the_image_host(self, env):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        header = window.files_panel.file_list.headerItem()
        assert header.text(5) == "On IMX.to"
        assert window.files_panel.select_offline_btn.text() == "Select Offline (0)"

    def test_files_page_insets(self, qtbot, env, restore_app_style):
        """No outer margin on the page: the toolbar spans the page (which sits inside the theme's tab
        pane), its buttons 14 px in; the list starts at the page's left edge and the 290 px details pane
        ends at its right."""
        from PyQt6.QtCore import QPoint
        from src.gui.theme_manager import ThemeManager
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme('light')
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        window.resize(980, 760)
        window.select_tab('files')
        window.show()
        qtbot.waitExposed(window)
        panel = window.files_panel
        env.wait_scanned(panel)  # the scan's progress row sits between the toolbar and the list meanwhile
        page = window.tabs.widget(1)
        origin = lambda w: w.mapTo(page, QPoint(0, 0))  # noqa: E731
        # Hiding the progress row lays the page out again at the next event loop pass, not at once
        qtbot.waitUntil(lambda: origin(panel.file_list).y() == origin(panel.toolbar).y() + panel.toolbar.height(),
                        timeout=3000)
        assert origin(panel.toolbar).x() == 0
        assert panel.toolbar.width() == page.width()
        assert origin(panel.add_btn).x() == 14
        assert origin(panel.file_list).x() == 0
        assert origin(panel.details_pane).x() + panel.details_pane.width() == page.width()
        assert panel.details_pane.width() == 290
        assert origin(panel.file_list).y() == origin(panel.toolbar).y() + panel.toolbar.height()

    def test_files_tab_fonts_follow_the_theme(self, qtbot, env, restore_app_style):
        from PyQt6.QtGui import QFont
        from src.gui.theme_manager import ThemeManager
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme('light')
        window.select_tab('files')
        panel = window.files_panel
        panel.select_file('img0.jpg')
        QApplication.processEvents()
        plain = QPushButton("x")  # the theme's own button, outside the window
        for widget in (panel.name_label, panel.add_btn, panel.remove_btn, panel.cover_btn, plain):
            widget.ensurePolished()
        # a heading is bold at the text's own size; the buttons and the list are the theme's
        assert panel.name_label.font().weight() == QFont.Weight.Bold
        assert panel.name_label.font().pointSizeF() == panel.file_list.font().pointSizeF() == 9.0
        for button in (panel.add_btn, panel.remove_btn, panel.cover_btn):
            assert button.font().pointSizeF() == plain.font().pointSizeF()
            assert button.font().weight() == plain.font().weight()

    def test_show_files_requests_open_the_files_tab(self, env):
        item = env.add_gallery(status='ready', files=3)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        names = sorted(os.listdir(item.path))
        window.properties_panel.show_files_requested.emit(names[0])
        assert window.files_panel._selected_names() == [names[0]]
        window.select_tab('overview')
        window.properties_panel.show_files_requested.emit('')  # "+N": nothing selected
        assert window.current_tab() == 'files'
        assert window.files_panel._selected_names() == []

    def test_thumbnail_click_selects_its_file(self, env):
        item = env.add_gallery(status='ready', files=3)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        names = sorted(os.listdir(item.path))
        window.properties_panel.show_files_requested.emit(names[1])
        assert window.current_tab() == 'files'
        assert window.files_panel._selected_names() == [names[1]]
        assert window.files_panel.select_file('not-there.jpg') is False

    def test_offline_images_link_selects_them_in_files(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        with patch.object(window.files_panel, 'select_offline') as select_offline:
            window.attention_bar.show_offline_images_requested.emit()
        assert window.current_tab() == 'files'
        select_offline.assert_called_once_with()

    def test_files_panel_signals_reach_the_existing_paths(self, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        cover = os.path.join(item.path, 'img0.jpg')
        window.files_panel.cover_requested.emit(cover)
        env.mw.context_menu_helper.apply_cover.assert_called_once_with(item.path, cover)
        window.files_panel.preview_sheet_requested.emit()
        env.mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'preview_screenshot_sheet', item.path)

    def test_snapshot_reaches_every_part(self, env):
        item = env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'offline')])
        snap = env.loader.snapshots[item.db_id]
        snap.renamed = True
        snap.source.files = [os.path.join(item.path, 'a.jpg')]
        window = open_gallery_properties(env.mw, item.path)
        with patch.object(window.properties_panel, 'set_renamed') as panel_renamed, \
                patch.object(window.properties_panel, 'set_thumbnail_sources') as sources:
            env.wait_loaded(window)
        panel_renamed.assert_called_with(True)  # Properties shows it; the journey doesn't (the mockup)
        sources.assert_called_with(snap.source.files, folder_exists=snap.source.exists)
        assert window.journey.host_ids() == ['keep2share']
        assert window.attention_bar.isVisibleTo(window)
        assert [label.text() for label in window.attention_bar.item_labels] == [
            '<a href="item:0">Keep2Share link is offline</a>']
        assert window.attention_bar.fix_button.isHidden()  # one fix: the row's own button does it

    def test_window_still_builds(self, env):
        """The steps' rebuild leaves the window working: it loads, and the File hosts step shows its rows."""
        item = env.add_gallery(rows=[make_row('keep2share', 'Keep2Share', 'online')])
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        step = window.journey.step_widget("File hosts")
        assert window.journey.host_ids() == ['keep2share']
        assert window.journey.host_row('keep2share').isVisibleTo(step)
        assert [window.journey.step_widget(n).title for n in window.journey.step_names()] == [
            "Images", "Image host", "File hosts", "BBCode", "Forum"]

    def test_row_actions_inside_card_at_default_size(self, qtbot, env, tmp_path, real_theme):
        """At the window's default size every host row's last action sits inside its card, and the body
        doesn't scroll sideways, though one row's link and another's error are 300 characters with no spaces."""
        import dataclasses
        from tests.visual.gallery_window_mockup_data import make_mockup_folder, mockup_snapshot
        rows = list(mockup_snapshot(make_mockup_folder(str(tmp_path / 'mockup')), now=1_800_000_000).host_rows)
        rows[0] = dataclasses.replace(rows[0], download_url="https://x.example/" + "a" * 300)
        rows[2] = dataclasses.replace(rows[2], error="e" * 300)
        for host_id in ('rapidgator', 'keep2share', 'filejoker', 'gofile', 'filedot'):
            env.mw.add_worker(host_id)
        item = env.add_gallery(rows=rows)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        window.resize(*window_module.DEFAULT_SIZE)
        window.show()
        qtbot.waitExposed(window)
        QApplication.processEvents()
        qtbot.wait(100)
        card = window.journey.step_widget("File hosts").card
        assert window.journey.host_ids() == [r.host_id for r in rows]
        for host_id in window.journey.host_ids():
            row = window.journey.host_row(host_id)
            buttons = [b for b in row.findChildren(QPushButton) if b.isVisibleTo(row)]
            assert buttons, host_id
            last = max(buttons, key=lambda b: b.mapTo(card, b.rect().topLeft()).x())
            rect = QRect(last.mapTo(card, last.rect().topLeft()), last.size())
            assert card.contentsRect().contains(rect), (host_id, rect, card.contentsRect())
        assert window.body_scroll.horizontalScrollBar().maximum() == 0

    @pytest.mark.parametrize("width", [1000, 1040, 1060])
    def test_a_narrower_window_scrolls_sideways_instead_of_squeezing_the_links(self, qtbot, env, tmp_path, real_theme, width):
        """Below the width the host rows need, the body scrolls sideways and every link keeps a readable width
        (at about 1000 px the Link column used to shrink to a few pixels beside Reupload)."""
        from tests.visual.gallery_window_mockup_data import make_mockup_folder, mockup_snapshot
        rows = list(mockup_snapshot(make_mockup_folder(str(tmp_path / 'mockup')), now=1_800_000_000).host_rows)
        for host_id in ('rapidgator', 'keep2share', 'filejoker', 'gofile', 'filedot'):
            env.mw.add_worker(host_id)
        item = env.add_gallery(rows=rows)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        window.resize(width, window_module.DEFAULT_SIZE[1])
        window.show()
        qtbot.waitExposed(window)
        QApplication.processEvents()
        qtbot.wait(100)
        links = [window.journey.host_row(h).link for h in window.journey.host_ids()]
        assert links
        for link in links:
            assert link.isVisibleTo(window)
            assert link.width() >= gallery_journey.LINK_MIN_WIDTH, (width, link.width())
        # What the rows need (the columns, a readable link and the actions) is wider than the window gives
        # the body, so the body scrolls sideways to the whole of it
        scroll = window.body_scroll
        needed = scroll.widget().minimumSizeHint().width()
        assert needed > scroll.viewport().width()
        assert scroll.horizontalScrollBar().maximum() == needed - scroll.viewport().width()

    @pytest.mark.parametrize("status", ['uploading', 'queued'])
    def test_files_locked_while_uploading(self, env, status):
        item = env.add_gallery(status=status, files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        window.select_tab('files')
        assert not window.files_panel.add_btn.isEnabled()
        assert window.files_panel.add_btn.toolTip() == LOCKED_REASON

        item.status = 'ready'
        get_gallery_events().gallery_changed.emit(item.path)
        assert window.files_panel.add_btn.isEnabled()

    def test_actions_button_opens_gallery_menu(self, env):
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        assert isinstance(window.actions_button, QPushButton)
        assert window.actions_button.text() == "Actions ▾"
        menu = env.mw.context_menu_helper.create_context_menu.return_value
        menu.exec.return_value = None
        window.actions_button.click()
        env.mw.context_menu_helper.create_context_menu.assert_called_once_with(
            None, [item.path], for_window=True, before_start=window._settle_files_before_start)
        button = window.actions_button
        menu.exec.assert_called_once_with(button.mapToGlobal(button.rect().bottomLeft()))
        assert window.status_line.currentMessage() == ""

    def test_menu_action_writes_status(self, env):
        assert window_module.MENU_STATUS == {
            "Copy BBCode": "BBCode copied", "Retry Upload": "Retry queued",
            "Rescan for New Images": "Rescan started", "Rescan All Items": "Rescan started",
            "Regenerate BBCode": "Regenerating BBCode"}
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        menu = env.mw.context_menu_helper.create_context_menu.return_value
        menu.exec.return_value = Mock(**{'text.return_value': "Copy BBCode"})
        window.actions_button.click()
        assert window.status_line.currentMessage() == "BBCode copied"

        # An action the map doesn't hold (Start Selected can be cancelled by a guard) writes nothing
        window.status_line.clearMessage()
        menu.exec.return_value = Mock(**{'text.return_value': "Start Selected"})
        window.actions_button.click()
        assert window.status_line.currentMessage() == ""

    def test_status_line_shows_window_messages(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        with patch.object(env.mw, 'statusBar') as main_status:
            window.show_status("Queued 2 fixes.")
            assert window.status_line.currentMessage() == "Queued 2 fixes"
            window.show_status("Rescan started")
            assert window.status_line.currentMessage() == "Rescan started"
        main_status.assert_not_called()

    def test_icons_are_set_again_after_every_snapshot_load(self, qtbot, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        env.wait_loaded(window)
        with patch.object(window_module, 'refresh_icons') as refresh:
            window.reload_snapshot()
            qtbot.waitUntil(lambda: refresh.called, timeout=3000)
        refresh.assert_called_with(window)

    def test_file_host_controller_status_reaches_its_own_gallery_only(self, env):
        hub = env.mw.file_host_controller
        item = env.add_gallery()
        other = env.add_gallery('Other', db_id=8)
        window = open_gallery_properties(env.mw, item.path)
        other_window = open_gallery_properties(env.mw, other.path)
        hub.status_message.emit(os.path.join(item.path, '..', os.path.basename(item.path)),
                                "Queued upload to Katfile.")  # the same gallery, spelled differently
        assert window.status_line.currentMessage() == "Queued upload to Katfile"
        assert other_window.status_line.currentMessage() == ""
        hub.status_message.emit(other.path, "Starting Katfile; the upload is queued once it is running.")
        assert window.status_line.currentMessage() == "Queued upload to Katfile"
        assert other_window.status_line.currentMessage() ==             "Starting Katfile; the upload is queued once it is running"

    def test_journey_status_goes_to_window(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        window.journey.status_message.emit("x")
        assert window.status_line.currentMessage() == "x"

    def test_files_status_goes_to_window(self, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        window.files_panel.status_message.emit("Cover set")
        assert window.status_line.currentMessage() == "Cover set"

    def test_geometry_is_saved_on_close(self, qtbot, env):
        from PyQt6.QtCore import QSettings
        item = env.add_gallery()
        window = open_gallery_properties(env.mw, item.path)
        least = window.minimumSizeHint()
        # Restoring clamps to the screen, and the offscreen screen is small: change the height
        wanted = (least.width(), least.height() + 140)
        assert wanted[1] != 820
        window.resize(*wanted)
        with qtbot.waitSignal(window.closed, timeout=3000):
            window.close()
        assert QSettings("BBDropUploader", "BBDropGUI").value("GalleryPropertiesWindow/geometry3") is not None

        again = open_gallery_properties(env.mw, item.path)
        assert (again.width(), again.height()) == wanted


class TestClosing:
    def _pending(self, env):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)  # the Files tab is listed from the snapshot
        window.select_tab('files')
        window.files_panel.add_paths([str(_write_jpeg(env.tmp_path / 'extra.jpg'))])
        env.wait_scanned(window.files_panel)  # a scan holds each file open: a rename then fails on Windows
        assert window.files_panel.has_pending_changes()
        return item, window

    def test_close_with_pending_changes_cancel_keeps_open(self, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as q:
            assert window.close() is False
        assert "Apply changes to the files before closing?" in q.call_args.args[2]
        assert window.isVisible()
        assert window.files_panel.has_pending_changes()
        assert controller_of(env).window_for(item.path) is window

    def test_escape_with_pending_changes_asks_too(self, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as q:
            window.reject()
        q.assert_called_once()
        assert window.isVisible()

    def test_close_with_pending_changes_discard_closes_without_writing(self, qtbot, env):
        item, window = self._pending(env)
        before = sorted(os.listdir(item.path))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Discard), \
                patch.object(window.files_panel, 'shutdown', wraps=window.files_panel.shutdown) as shutdown, \
                qtbot.waitSignal(window.closed, timeout=3000):
            window.close()
        shutdown.assert_called()
        assert sorted(os.listdir(item.path)) == before
        env.mw.queue_manager.rescan_gallery_additive.assert_not_called()

    def test_close_with_pending_changes_apply_applies(self, qtbot, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Apply), \
                qtbot.waitSignal(window.closed, timeout=3000):
            window.close()
        assert 'extra.jpg' in os.listdir(item.path)
        env.mw.queue_manager.rescan_gallery_additive.assert_called_once_with(item.path)

    def test_close_without_changes_does_not_ask(self, qtbot, env):
        window = open_gallery_properties(env.mw, env.add_gallery().path)
        with patch.object(QMessageBox, 'question') as q, qtbot.waitSignal(window.closed, timeout=3000):
            window.close()
        q.assert_not_called()

    def test_apply_on_close_after_the_gallery_started_uploading_explains(self, env):
        item, window = self._pending(env)
        item.status = 'uploading'  # just started: no gallery_changed has arrived yet
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Apply), \
                patch.object(QMessageBox, 'information') as info, \
                patch.object(gallery_files_panel, 'copy_files_into_gallery') as copy:
            assert window.close() is False
        assert LOCKED_REASON in info.call_args.args[2]
        copy.assert_not_called()
        assert window.isVisible()
        assert window.files_panel.has_pending_changes()

    def test_apply_on_close_with_the_folder_missing_shows_the_files_tab(self, env):
        item, window = self._pending(env)
        window.select_tab('overview')
        os.rename(item.path, item.path + '_moved')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Apply):
            assert window.close() is False
        assert window.isVisible()
        assert window.current_tab() == 'files'
        assert window.files_panel.folder_missing()
        assert window.files_panel.notice_label.text().startswith("Folder missing: ")
        assert window.files_panel.has_pending_changes()

    def test_apply_button_while_uploading_explains(self, env):
        item, window = self._pending(env)
        item.status = 'queued'
        with patch.object(QMessageBox, 'information') as info:
            window.apply_button.click()
        assert LOCKED_REASON in info.call_args.args[2]
        assert window.files_panel.has_pending_changes()

    def test_apply_bar_follows_pending_changes(self, env):
        item, window = self._pending(env)
        assert window.apply_bar.isVisibleTo(window)
        window.discard_button.click()
        assert not window.files_panel.has_pending_changes()
        assert not window.apply_bar.isVisibleTo(window)

    def test_pending_strip_plain_buttons(self, env):
        item, window = self._pending(env)
        for button in (window.apply_button, window.discard_button):
            assert isinstance(button, QPushButton)
            assert button.property('galleryStyle') is None
        assert (window.apply_button.text(), window.discard_button.text()) == ("Apply", "Discard")

    def test_dialog_titles_title_case(self, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as q:
            window.close()
        assert q.call_args.args[1] == "Pending Changes"
        item.status = 'uploading'
        with patch.object(QMessageBox, 'information') as info:
            window.apply_button.click()
        assert info.call_args.args[1] == "Files Can't Change Now"

    def test_pending_strip_text(self, env):
        """The Apply bar is the pending strip under the Files toolbar: text, Apply (primary), Discard."""
        item, window = self._pending(env)
        panel = window.files_panel
        layout = panel.layout()
        assert layout.indexOf(window.apply_bar) == layout.indexOf(panel.toolbar) + 1
        assert window.apply_bar.objectName() == "galleryPendingStrip"
        assert window.pending_label.text() == "1 file to add. Nothing changes on disk until you apply."
        panel.add_paths([str(_write_jpeg(env.tmp_path / 'more.jpg'))])
        panel.select_file('img0.jpg')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            panel.remove_selected()
        assert window.pending_label.text() == panel.pending_text() == \
            "2 files to add, 1 to remove. Nothing changes on disk until you apply."
        bar = window.apply_bar.layout()
        widgets = [bar.itemAt(i).widget() for i in range(bar.count()) if bar.itemAt(i).widget() is not None]
        assert widgets == [window.pending_label, window.apply_button, window.discard_button]
        # The window's Apply still refuses while the gallery uploads
        item.status = 'uploading'
        with patch.object(QMessageBox, 'information') as info, \
                patch.object(gallery_files_panel, 'copy_files_into_gallery') as copy:
            window.apply_button.click()
        assert LOCKED_REASON in info.call_args.args[2]
        copy.assert_not_called()
        assert panel.has_pending_changes()


class TestStartWithPendingFiles:
    """Starting from the window while the Files tab holds changes asks about them first."""

    START_QUESTION = "Apply the file changes first?"

    def _pending(self, env):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        window.select_tab('files')
        window.files_panel.add_paths([str(_write_jpeg(env.tmp_path / 'extra.jpg'))])
        env.wait_scanned(window.files_panel)
        assert window.files_panel.has_pending_changes()
        return item, window

    def _start(self, window):
        window.journey.step_button("Images", "Start").click()

    def test_cancel_starts_nothing(self, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as q:
            self._start(window)
        assert q.call_args.args[2] == self.START_QUESTION
        env.mw.start_single_item.assert_not_called()
        assert window.files_panel.has_pending_changes()

    def test_discard_then_starts(self, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Discard):
            self._start(window)
        assert not window.files_panel.has_pending_changes()
        assert 'extra.jpg' not in os.listdir(item.path)
        env.mw.start_single_item.assert_called_once_with(item.path)

    def test_apply_then_starts(self, env):
        item, window = self._pending(env)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Apply):
            self._start(window)
        assert 'extra.jpg' in os.listdir(item.path)
        env.mw.start_single_item.assert_called_once_with(item.path)

    def test_apply_that_cannot_apply_does_not_start(self, env):
        item, window = self._pending(env)
        os.rename(item.path, item.path + '_moved')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Apply):
            self._start(window)
        env.mw.start_single_item.assert_not_called()
        assert window.files_panel.has_pending_changes()
        assert window.current_tab() == 'files'

    def test_no_pending_changes_starts_without_asking(self, env):
        item = env.add_gallery(status='ready', files=1)
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        with patch.object(QMessageBox, 'question') as q:
            self._start(window)
        q.assert_not_called()
        env.mw.start_single_item.assert_called_once_with(item.path)

    def test_menu_start_asks_the_same_question(self, env):
        item, window = self._pending(env)
        window.actions_button.click()
        before_start = env.mw.context_menu_helper.create_context_menu.call_args.kwargs['before_start']
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as q:
            assert before_start() is False
        assert q.call_args.args[2] == self.START_QUESTION
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Discard):
            assert before_start() is True
        assert not window.files_panel.has_pending_changes()


# ------------------------------------------------------------------------ fixes

class TestFixes:
    def _two_problems(self, env):
        rows = [make_row('keep2share', 'Keep2Share', 'offline', file_size=417_438_106),
                make_row('filejoker', 'FileJoker', 'failed', error='timeout')]
        item = env.add_gallery(rows=rows)
        env.mw.add_worker('keep2share')
        env.mw.add_worker('filejoker')
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        return item, window

    def test_fix_all_runs_without_asking(self, env):
        item, window = self._two_problems(env)
        assert window.attention_bar.fix_button.text() == "Fix All (2)"
        fixes = window.attention_bar._fixable
        with patch.object(QMessageBox, 'question', side_effect=AssertionError("asked")), \
                patch.object(window_module, 'run_fix', return_value=True) as run:
            window._on_fix_all(fixes)
        assert [c.args[3].kind for c in run.call_args_list] == ['host_offline', 'host_failed']
        assert all(c.kwargs['quiet'] is True for c in run.call_args_list)
        assert window.status_line.currentMessage() == "Queued 2 fixes"

    def test_fix_all_button_queues_both_uploads(self, env):
        item, window = self._two_problems(env)
        queue = env.mw.file_host_controller._queue_file_host_upload
        with patch.object(QMessageBox, 'question', side_effect=AssertionError("asked")):
            window.attention_bar.fix_button.click()
        assert sorted(c.args[1] for c in queue.call_args_list) == ['filejoker', 'keep2share']
        assert all(c.kwargs['quiet'] is True for c in queue.call_args_list)
        assert window.status_line.currentMessage() == "Queued 2 fixes"

    def test_fix_all_reports_what_could_not_run(self, env):
        item, window = self._two_problems(env)
        queue = env.mw.file_host_controller._queue_file_host_upload
        queue.side_effect = lambda path, host, name, quiet=False: host == 'keep2share'
        with patch.object(QMessageBox, 'question', side_effect=AssertionError("asked")):
            window.attention_bar.fix_button.click()
        assert window.status_line.currentMessage() == "Queued 1 fix. Couldn't run: Retry FileJoker"

    def test_no_fix_question_is_left(self):
        assert not hasattr(window_module, 'FIX_QUESTION_TITLE')
        assert not hasattr(window_module.GalleryPropertiesWindow, '_fix_text')

    def test_item_link_focuses_row(self, env):
        item, window = self._two_problems(env)
        bar = window.attention_bar
        with patch.object(window.journey, 'focus_host') as focus_host:
            bar.item_labels[0].linkActivated.emit("item:0")
            bar.item_labels[1].linkActivated.emit("item:1")
        assert [c.args for c in focus_host.call_args_list] == [('keep2share',), ('filejoker',)]

    def test_failed_gallery_link_focuses_the_images_step(self, env):
        item = env.add_gallery(status='failed')
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        with patch.object(window.journey, 'focus_step') as focus_step:
            window.attention_bar.item_labels[0].linkActivated.emit("item:0")
        focus_step.assert_called_once_with("Images")

    def test_missing_folder_link_opens_the_files_tab(self, env):
        item = env.add_gallery()
        os.rmdir(item.path)
        env.loader.snapshots[item.db_id] = make_snapshot(item)  # read again: the folder is gone
        window = open_gallery_properties(env.mw, item.path)
        env.wait_loaded(window)
        [label] = window.attention_bar.item_labels
        assert f"Folder missing: {item.path}" in shown_text(label.text())  # the path has break marks
        assert window.current_tab() == 'overview'
        with patch.object(window, 'select_tab', wraps=window.select_tab) as select_tab:
            label.linkActivated.emit("item:0")
        select_tab.assert_called_once_with('files')
        assert window.current_tab() == 'files'
