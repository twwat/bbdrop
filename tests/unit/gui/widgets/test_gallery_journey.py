#!/usr/bin/env python3
"""
pytest-qt tests for GalleryJourney (the Properties window's Overview right column)
and run_fix (the one place an attention fix becomes an action).

Nothing here uploads, checks a link or logs in: the main window's collaborators
are spec'd mocks and the link checker is a fake with the real method signatures.
"""

import os
import threading
import time
from unittest.mock import Mock, create_autospec, patch

import pytest
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import QProgressBar, QPushButton, QScrollArea, QWidget

from src.gui.file_host_controller import FileHostController
from src.gui.gallery_details.snapshot import (
    AttentionItem, GallerySnapshot, HostRow,
)
from src.gui.single_link_check import SingleLinkChecker
from src.gui.widgets.context_menu_helper import GalleryContextMenuHelper
from src.gui.widgets import gallery_journey
from src.gui.widgets.gallery_journey import GalleryJourney, run_fix
from src.processing.file_host_worker_manager import FileHostWorkerManager
from src.processing.file_host_workers import FileHostWorker
from src.storage.queue_manager import GalleryQueueItem
from src.utils.format_utils import format_binary_rate, format_binary_size

THEMES = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'assets', 'styles', 'themes')


class FakeChecker(QObject):
    """SingleLinkChecker's public surface, with its real signatures and signals."""
    busy_changed = pyqtSignal(bool)
    refused = pyqtSignal(str, str, str)
    finished = pyqtSignal(str, dict)

    def __init__(self):
        super().__init__()
        self.busy = False
        self.imx_login = True
        self.result = 'started'
        self.calls = []

    def is_busy(self):
        return self.busy

    def can_check_image(self, host_id):
        return host_id != 'imx' or self.imx_login

    def check(self, gallery_fk, gallery_path, host_type, host_id):
        self.calls.append((gallery_fk, gallery_path, host_type, host_id))
        return self.result


class FakeMainWindow:
    """Only the attributes the journey uses; collaborators are spec'd."""

    def __init__(self):
        self.file_host_controller = create_autospec(FileHostController, instance=True)
        self.file_host_controller._queue_file_host_upload.return_value = True
        self.file_host_manager = Mock(spec=FileHostWorkerManager)
        self.workers = {}
        self.file_host_manager.get_worker.side_effect = lambda host_id: self.workers.get(host_id)
        self.context_menu_helper = Mock(spec=GalleryContextMenuHelper)
        self.items = {}  # path -> the queue item the fake queue holds
        self.queue_manager = Mock()
        self.queue_manager.get_item.side_effect = lambda path: self.items.get(path)
        self.start_single_item = Mock(side_effect=self._start_single_item)
        self.copy_bbcode_to_clipboard = Mock()
        self.regenerate_bbcode_for_gallery = Mock()
        self.view_bbcode_files = Mock()
        self.update_forum_post_from_ui = Mock()
        self.open_forum_composer = Mock()
        self.status = Mock()  # what the journey's status_message signal reaches (the window shows it)
        self.status_bar = Mock()  # the shared controller's own messages (file_host_controller)

    def _start_single_item(self, path):
        # the real one queues a ready, paused or incomplete gallery and refuses any other
        item = self.items.get(path)
        if item is not None and item.status in ('ready', 'paused', 'incomplete'):
            item.status = 'queued'

    def statusBar(self):
        return self.status_bar

    def add_worker(self, host_id, current_db_id=None):
        worker = Mock(spec=FileHostWorker)
        worker.current_db_id = current_db_id
        self.workers[host_id] = worker
        return worker


def make_item(**kw):
    values = dict(path=os.path.join(os.sep, 'galleries', 'summer'), name='Summer', status='completed',
                  db_id=7, total_images=87, uploaded_images=87, template_name='Default',
                  image_host_id='imx', gallery_id='7xk2Pq', gallery_url='https://imx.to/g/7xk2Pq',
                  finished_time=1000.0)
    values.update(kw)
    return GalleryQueueItem(**values)


def make_row(host_id='k2s', state='online', **kw):
    values = dict(host_id=host_id, display_name={'k2s': 'Keep2Share', 'filejoker': 'FileJoker',
                                                 'rapidgator': 'Rapidgator'}.get(host_id, host_id),
                  state=state, sent_ts=1100, checked_ts=1200,
                  download_url=f'https://{host_id}.example/file/abc', error='', progress=None,
                  file_size=398 * 1024 * 1024, part_count=1)
    values.update(kw)
    return HostRow(**values)


def make_snapshot(item, rows=(), **kw):
    values = dict(path=item.path, gallery_fk=item.db_id, host_rows=list(rows), image_scan=None,
                  images=[], forum_posts=[], destinations=[])
    values.update(kw)
    return GallerySnapshot(**values)


@pytest.fixture
def mw():
    return FakeMainWindow()


@pytest.fixture
def checker():
    return FakeChecker()


@pytest.fixture
def item():
    return make_item()


@pytest.fixture
def make_journey(qtbot, mw, checker, item):
    journeys = []

    def _make(item_=None, rows=(), snapshot=None, **snap_kw):
        it = item_ or item
        mw.items[it.path] = it
        j = GalleryJourney(mw, it.path)
        j.status_message.connect(mw.status)
        qtbot.addWidget(j)
        j.refresh(it, snapshot or make_snapshot(it, rows, **snap_kw))
        journeys.append(j)
        return j

    # The patches stay active for the whole test: the BBCode preview reads on a worker thread
    with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
            patch.object(gallery_journey, 'resolve_gallery_bbcode',
                         return_value=("[b]Summer[/b]\nline two", 'database')):
        yield _make
        for j in journeys:
            j.shutdown()


def labelled(widget):
    return [b.text() for b in widget.findChildren(QPushButton) if b.text() and not b.isHidden()]


class TestStructure:
    def test_step_order_and_names(self, make_journey):
        assert make_journey().step_names() == ["Images", "Image host", "File hosts", "BBCode", "Forum"]

    def test_theme_rules_exist_in_both_files(self):
        for name in ('light.qss', 'dark.qss'):
            with open(os.path.join(THEMES, name), encoding='utf-8') as f:
                text = f.read()
            assert '#galleryAttentionBar' in text
            assert '#galleryJourney' in text
            assert '#journeyStepCard' in text
            assert '#journeyRow' in text
            assert 'journeyRole' not in text and 'hostState' not in text


class TestCancel:
    def test_cancel_calls_worker_for_this_gallery_only(self, make_journey, mw, item):
        worker = mw.add_worker('k2s', current_db_id=item.db_id)
        j = make_journey(rows=[make_row(state='uploading', progress=(10, 100))])
        button = j.host_row('k2s').cancel_button
        assert button.isEnabled()
        button.click()
        worker.cancel_current_upload.assert_called_once_with()

    def test_cancel_disabled_when_worker_is_on_another_gallery(self, make_journey, mw, item):
        worker = mw.add_worker('k2s', current_db_id=item.db_id + 1)
        j = make_journey(rows=[make_row(state='uploading', progress=(10, 100))])
        button = j.host_row('k2s').cancel_button
        assert not button.isEnabled()
        button.click()
        worker.cancel_current_upload.assert_not_called()

    def test_cancel_checks_the_worker_again_at_click_time(self, make_journey, mw, item):
        worker = mw.add_worker('k2s', current_db_id=item.db_id)
        j = make_journey(rows=[make_row(state='uploading', progress=(10, 100))])
        worker.current_db_id = item.db_id + 1  # the worker moved on
        j.host_row('k2s')._emit_action('cancel')
        worker.cancel_current_upload.assert_not_called()

    def test_cancel_disabled_without_a_worker(self, make_journey):
        j = make_journey(rows=[make_row(state='uploading', progress=(10, 100))])
        assert not j.host_row('k2s').cancel_button.isEnabled()

    def test_cancel_only_while_uploading(self, make_journey, mw):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state='online')])
        assert j.host_row('k2s').cancel_button.isHidden()


class TestLinkChecks:
    def test_check_now_starts_a_file_check(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check Online Status').trigger()
        assert checker.calls == [(item.db_id, item.path, 'file', 'k2s')]

    def test_check_disabled_while_checker_busy(self, make_journey, checker):
        j = make_journey(rows=[make_row(state='online')])
        row = j.host_row('k2s')
        assert row.action('Check Online Status').isEnabled()
        checker.busy = True
        checker.busy_changed.emit(True)
        assert not row.action('Check Online Status').isEnabled()
        assert not j.image_host_row.action('Check Online Status').isEnabled()
        checker.busy = False
        checker.busy_changed.emit(False)
        assert row.action('Check Online Status').isEnabled()

    def test_check_not_offered_before_the_upload_finishes(self, make_journey):
        j = make_journey(rows=[make_row(state='uploading', progress=(1, 2))])
        assert not j.host_row('k2s').action('Check Online Status').isVisible()

    def test_refused_check_gives_feedback_for_own_check_only(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        # A check somebody else started: no message
        checker.refused.emit(item.path, 'k2s', 'nothing')
        mw.status.assert_not_called()
        # Ours
        j.host_row('k2s').action('Check Online Status').trigger()
        checker.refused.emit(item.path, 'k2s', 'nothing')
        mw.status.assert_called_once_with("Nothing to check for Keep2Share yet.")

    def test_unfinished_check_says_it_could_not_be_checked(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check Online Status').trigger()
        checker.finished.emit(item.path, {'total_hosts': 0, 'total_galleries': 0, 'elapsed': 0})
        mw.status.assert_called_once_with("Keep2Share couldn't be checked.")

    def test_finished_check_with_results_stays_quiet(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check Online Status').trigger()
        checker.finished.emit(item.path, {'total_hosts': 1, 'total_galleries': 1, 'elapsed': 3})
        mw.status.assert_not_called()

    def test_busy_refusal_says_so(self, make_journey, mw, checker):
        checker.result = 'busy'
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check Online Status').trigger()
        mw.status.assert_called_once_with("A link check is already running.")

    def test_another_gallerys_result_is_ignored(self, make_journey, mw, checker):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check Online Status').trigger()
        checker.finished.emit(os.path.join(os.sep, 'galleries', 'other'),
                              {'total_hosts': 0, 'total_galleries': 0, 'elapsed': 0})
        mw.status.assert_not_called()


class TestProgressAndFocus:
    def test_focus_host_scrolls_and_highlights(self, make_journey, qtbot, mw):
        """The journey has no scroll area of its own: it scrolls the one it is given."""
        rows = [make_row(f'host{i}', 'online', download_url="https://x.example/" + "a" * 60) for i in range(12)]
        j = make_journey(rows=rows)
        area = QScrollArea()
        qtbot.addWidget(area)
        area.setWidgetResizable(True)
        area.setWidget(j)
        j.set_scroll_area(area)
        area.resize(420, 260)
        area.show()
        qtbot.waitExposed(area)
        j.focus_host('host11')
        qtbot.waitUntil(lambda: j.scroll_bar_value() > 0, timeout=2000)
        assert j.scroll_bar_value() == area.verticalScrollBar().value()
        row = j.host_row('host11')
        assert row.property('focused') == 'true'
        assert j.host_row('host0').property('focused') != 'true'
        qtbot.waitUntil(lambda: row.property('focused') != 'true', timeout=3000)

    def test_focus_step_scrolls_and_highlights_the_card(self, make_journey, qtbot):
        rows = [make_row(f'host{i}', 'online', download_url="https://x.example/" + "a" * 60) for i in range(12)]
        j = make_journey(rows=rows)
        area = QScrollArea()
        qtbot.addWidget(area)
        area.setWidgetResizable(True)
        area.setWidget(j)
        j.set_scroll_area(area)
        area.resize(420, 260)
        area.show()
        qtbot.waitExposed(area)
        j.focus_step("Forum")
        qtbot.waitUntil(lambda: j.scroll_bar_value() > 0, timeout=2000)
        card = j.step_widget("Forum").card
        assert card.property('focused') == 'true'
        assert j.step_widget("Images").card.property('focused') != 'true'
        # a later focus moves the highlight; it ends after FOCUS_MS
        j.focus_step("Images")
        assert card.property('focused') != 'true'
        assert j.step_widget("Images").card.property('focused') == 'true'
        qtbot.waitUntil(lambda: j.step_widget("Images").card.property('focused') != 'true',
                        timeout=gallery_journey.FOCUS_MS + 2000)

    def test_focus_step_without_a_scroll_area_still_highlights(self, make_journey):
        j = make_journey(rows=[make_row('k2s')])
        j.focus_step("Images")
        assert j.step_widget("Images").card.property('focused') == 'true'

    def test_focus_before_the_rows_exist_applies_on_refresh(self, qtbot, mw, checker, item):
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.focus_host('k2s')
            j.refresh(item, make_snapshot(item, [make_row('k2s')]))
        assert j.host_row('k2s').property('focused') == 'true'
        j.shutdown()

    def test_focus_without_a_scroll_area_still_highlights(self, make_journey):
        j = make_journey(rows=[make_row('k2s')])
        j.focus_host('k2s')  # nothing to scroll: must not raise
        assert j.host_row('k2s').property('focused') == 'true'
        assert j.scroll_bar_value() == 0

    def test_journey_has_no_scroll_area_of_its_own(self, make_journey):
        assert make_journey().findChildren(QScrollArea) == []


class TestImagesStep:
    def test_not_started_gallery_offers_start(self, make_journey, mw):
        it = make_item(status='ready', uploaded_images=0)
        j = make_journey(it)
        assert "Start" in labelled(j.step_widget("Images"))
        j.step_button("Images", "Start").click()
        mw.start_single_item.assert_called_once_with(it.path)
        assert j.step_state("Images") == 'todo'

    def test_start_asks_the_start_guard_first(self, make_journey, mw):
        it = make_item(status='ready', uploaded_images=0)
        j = make_journey(it)
        answers = [False, True]
        guard = Mock(side_effect=lambda: answers.pop(0))
        j.set_start_guard(guard)

        j.step_button("Images", "Start").click()
        mw.start_single_item.assert_not_called()

        j.step_button("Images", "Start").click()
        mw.start_single_item.assert_called_once_with(it.path)
        assert guard.call_count == 2

    def test_scan_failed_offers_rescan(self, make_journey, mw):
        it = make_item(status='scan_failed', uploaded_images=0, error_message="Could not read folder")
        j = make_journey(it)
        assert "Rescan for New Images" in labelled(j.step_widget("Images"))
        j.step_button("Images", "Rescan for New Images").click()
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'rescan_additive_via_menu', [it.path])
        assert "Error: Could not read folder" in j.step_text("Images")
        assert j.step_state("Images") == 'failed'

    def test_upload_failed_offers_retry(self, make_journey, mw):
        it = make_item(status='upload_failed', uploaded_images=10, error_message="Connection reset")
        j = make_journey(it)
        j.step_button("Images", "Retry Upload").click()
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'retry_selected_via_menu', [it.path])

    def test_shows_uploaded_count_and_done_state(self, make_journey):
        j = make_journey()
        assert j.images_uploaded.text() == "87/87"
        assert j.step_state("Images") == 'done'

    def test_set_progress_updates_count_during_upload(self, make_journey):
        it = make_item(status='uploading', uploaded_images=3, finished_time=None)
        j = make_journey(it)
        assert j.step_state("Images") == 'active'
        j.set_progress(40, 87)
        assert j.images_uploaded.text() == "40/87"

    def test_open_folder_uses_the_menu_target(self, make_journey, mw, item):
        j = make_journey()
        j.folder_button.click()
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'open_folders_via_menu', [item.path])


class TestBBCodeStep:
    def test_completed_shows_the_preview_text_and_ticks(self, make_journey, qtbot):
        j = make_journey()
        qtbot.waitUntil(lambda: "line two" in j.preview_label.value(), timeout=3000)
        assert j.step_state("BBCode") == 'done'

    def test_preview_is_read_off_the_gui_thread(self, qtbot, mw, checker, item):
        threads = []

        def fake_resolve(**kw):
            threads.append(threading.current_thread())
            return "[b]x[/b]", 'database'

        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', side_effect=fake_resolve):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, make_snapshot(item))
            qtbot.waitUntil(lambda: bool(threads), timeout=3000)
            qtbot.waitUntil(lambda: "[b]x[/b]" in j.preview_label.value(), timeout=3000)
        assert threads[0] is not threading.main_thread()
        assert threads[0] is not threading.current_thread()
        j.shutdown()

    def test_preview_is_not_reread_when_nothing_changed(self, qtbot, mw, checker, item):
        resolve = Mock(return_value=("[b]x[/b]", 'database'))
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', resolve):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            snap = make_snapshot(item, [make_row('k2s')])
            j.refresh(item, snap)
            qtbot.waitUntil(lambda: "[b]x[/b]" in j.preview_label.value(), timeout=3000)
            j.refresh(item, snap)
            j.refresh(item, snap)
            time.sleep(0.05)
        assert resolve.call_count == 1
        j.shutdown()

    def test_buttons_call_the_main_window(self, make_journey, mw, item):
        j = make_journey()
        j.step_button("BBCode", "Copy BBCode").click()
        mw.copy_bbcode_to_clipboard.assert_called_once_with(item.path)
        j.regenerate_button.click()
        mw.regenerate_bbcode_for_gallery.assert_called_once_with(item.path)
        j.full_view_button.click()
        mw.view_bbcode_files.assert_called_once_with(item.path)


class TestForumStep:
    def _post(self, **kw):
        values = dict(id=11, forum_fk=3, kind='thread', target_id='9', status='posted',
                      posted_url='https://forum.example/t/9', posted_ts=1_700_000_000, last_error=None)
        values.update(kw)
        return values

    def test_posts_are_listed_with_destination_time_and_status(self, make_journey):
        from src.gui.table_row_manager import format_timestamp_for_display
        dest = [{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9', 'kind': 'thread',
                 'target_name': 'Releases'}]
        j = make_journey(forum_posts=[self._post()], destinations=dest)
        text = j.step_text("Forum")
        assert "ExampleBoard › Releases" in text
        assert format_timestamp_for_display(1_700_000_000)[0] in text
        assert "Posted" in text
        assert j.step_state("Forum") == 'done'

    def test_stale_post_offers_update(self, make_journey, mw):
        j = make_journey(forum_posts=[self._post(status='stale')])
        assert "Update Stale Post" in labelled(j.step_widget("Forum"))
        j.step_button("Forum", "Update Stale Post").click()
        mw.update_forum_post_from_ui.assert_called_once_with(11)
        assert j.step_state("Forum") == 'attention'

    def test_open_post_opens_the_url(self, make_journey):
        j = make_journey(forum_posts=[self._post()])
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            j.forum_open_buttons()[0].click()
        assert desktop.openUrl.call_args[0][0].toString() == 'https://forum.example/t/9'

    def test_no_posts_shows_destinations_and_a_post_button(self, make_journey, mw, item):
        dest = [{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9', 'kind': 'thread',
                 'target_name': 'Releases'}]
        j = make_journey(destinations=dest)
        assert "ExampleBoard" in j.step_text("Forum")
        j.step_button("Forum", "Post to Forum…").click()
        mw.open_forum_composer.assert_called_once_with([item.db_id])
        assert j.step_state("Forum") == 'todo'

    def test_post_not_offered_before_completion(self, make_journey):
        it = make_item(status='uploading', finished_time=None)
        j = make_journey(it)
        assert not j.post_to_forum_button.isEnabled()


class TestRunFix:
    def _fix(self, kind, host_id=None, label=None):
        return AttentionItem(kind, host_id, "text", label)

    def test_run_fix_quiet_passes_quiet(self, mw, item):
        mw.add_worker('k2s')
        row = make_row('k2s', 'offline')
        ok = run_fix(mw, item, row, self._fix('host_offline', 'k2s', 'Reupload to Keep2Share'), True)
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'k2s', 'Keep2Share', quiet=True)
        assert ok is True

    def test_run_fix_not_quiet(self, mw, item):
        mw.add_worker('filejoker')
        row = make_row('filejoker', 'failed')
        run_fix(mw, item, row, self._fix('host_failed', 'filejoker', 'Retry FileJoker'), False)
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'filejoker', 'FileJoker', quiet=False)

    def test_run_fix_reports_an_upload_that_was_not_queued(self, mw, item):
        """The controller can bail out (folder missing, host not configured): the fix didn't run."""
        mw.add_worker('k2s')
        mw.file_host_controller._queue_file_host_upload.return_value = False
        row = make_row('k2s', 'offline')
        ok = run_fix(mw, item, row, self._fix('host_offline', 'k2s', 'Reupload to Keep2Share'), True)
        assert ok is False

    def test_run_fix_skips_a_host_that_is_not_running(self, mw, item):
        row = make_row('k2s', 'offline')
        ok = run_fix(mw, item, row, self._fix('host_offline', 'k2s', 'Reupload to Keep2Share'), True)
        mw.file_host_controller._queue_file_host_upload.assert_not_called()
        assert ok is False

    def test_run_fix_without_a_worker_manager_returns_false(self, mw, item):
        mw.file_host_manager = None
        row = make_row('k2s', 'offline')
        ok = run_fix(mw, item, row, self._fix('host_offline', 'k2s', 'Reupload to Keep2Share'), True)
        mw.file_host_controller._queue_file_host_upload.assert_not_called()
        assert ok is False

    def test_run_fix_without_a_row_uses_the_registry_name(self, mw, item):
        mw.add_worker('k2s')
        with patch.object(gallery_journey, 'get_display_name', return_value='Keep2Share'):
            run_fix(mw, item, None, self._fix('host_offline', 'k2s', 'Reupload to Keep2Share'), True)
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'k2s', 'Keep2Share', quiet=True)

    def test_run_fix_retry_gallery(self, mw):
        item = make_item(status='upload_failed')
        run_fix(mw, item, None, self._fix('gallery_failed', None, 'Retry Upload'), True)
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'retry_selected_via_menu', [item.path])

    def test_run_fix_rescan_gallery(self, mw):
        item = make_item(status='scan_failed')
        run_fix(mw, item, None, self._fix('gallery_failed', None, None), True)
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'rescan_additive_via_menu', [item.path])

    def test_run_fix_has_no_stale_post_fix(self, mw, item):
        """A stale forum post is not an attention item; its row's own button updates it."""
        ok = run_fix(mw, item, None, self._fix('post_stale', None, 'Update post'), True)
        assert ok is False
        mw.update_forum_post_from_ui.assert_not_called()

    def test_run_fix_ignores_offline_images(self, mw, item):
        ok = run_fix(mw, item, None, self._fix('images_offline'), True)
        assert ok is False
        mw.file_host_controller._queue_file_host_upload.assert_not_called()
        mw.context_menu_helper._delegate_to_main_window.assert_not_called()


class TestPreviewFailure:
    def test_unreadable_bbcode_says_so_and_retries_next_refresh(self, qtbot, mw, checker, item):
        resolve = Mock(side_effect=OSError("disk gone"))
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', resolve):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            snap = make_snapshot(item)
            j.refresh(item, snap)
            qtbot.waitUntil(lambda: "couldn't be read" in j.preview_label.value(), timeout=3000)
            resolve.side_effect = None
            resolve.return_value = ("[b]back[/b]", 'database')
            j.refresh(item, snap)
            qtbot.waitUntil(lambda: "[b]back[/b]" in j.preview_label.value(), timeout=3000)
            j.shutdown()


class TestBeforeFirstRefresh:
    @pytest.fixture
    def fresh(self, qtbot, mw, checker):
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker):
            j = GalleryJourney(mw, os.path.join(os.sep, 'galleries', 'summer'))
            qtbot.addWidget(j)
            yield j
            j.shutdown()

    def test_no_action_button_is_visible(self, fresh):
        from PyQt6.QtWidgets import QAbstractButton
        fresh.show()
        shown = [b.text() for b in fresh.findChildren(QAbstractButton) if b.isVisibleTo(fresh)]
        assert shown == []

    def test_steps_show_only_their_names(self, fresh):
        for name in fresh.step_names():
            assert fresh.step_text(name) == name

    def test_every_handler_is_safe_before_refresh(self, fresh, mw, checker):
        for button in (fresh.start_button, fresh.retry_button, fresh.rescan_button, fresh.folder_button,
                       fresh.open_gallery_button, fresh.copy_gallery_button,
                       fresh.bbcode_copy_button, fresh.regenerate_button, fresh.full_view_button):
            button.click()  # must not raise
        fresh._on_host_action('k2s', 'upload')
        fresh._apply_enablement()
        fresh.set_progress(1, 2)
        fresh.set_host_progress('k2s', 1, 2, 3.0)
        mw.start_single_item.assert_not_called()
        mw.context_menu_helper._delegate_to_main_window.assert_not_called()
        assert checker.calls == []

    def test_first_refresh_shows_the_steps(self, make_journey):
        j = make_journey()
        j.show()
        assert j.folder_button.isVisibleTo(j)
        assert "Uploaded:" in j.step_text("Images")


# ------------------------------------------------------------ the mockup's frame

MIB = 1024 * 1024


@pytest.fixture(scope='module')
def mockup_folder(tmp_path_factory):
    """The approved mockup's folder (R1: made by make_mockup_folder), once per module: 87 JPEGs."""
    from tests.visual.gallery_window_mockup_data import make_mockup_folder
    return make_mockup_folder(str(tmp_path_factory.mktemp('mockup')))


@pytest.fixture
def mockup(mockup_folder):
    """The approved mockup's gallery: its queue item and snapshot."""
    from tests.visual.gallery_window_mockup_data import mockup_item, mockup_snapshot
    return mockup_item(mockup_folder), mockup_snapshot(mockup_folder, now=time.time())


class TestJourneyFrame:
    def test_steps_are_cards_on_a_timeline(self, make_journey, qtbot):
        from PyQt6.QtCore import QPoint
        from PyQt6.QtWidgets import QFrame
        j = make_journey()
        j.resize(600, 900)
        j.show()
        qtbot.waitExposed(j)
        cards = [f for f in j.findChildren(QFrame) if f.objectName() == 'journeyStepCard']
        assert len(cards) == 5
        tops = []
        for name in j.step_names():
            step = j.step_widget(name)
            card_pos = step.card.mapTo(j, QPoint(0, 0))
            circle_pos = step.circle.mapTo(j, QPoint(0, 0))
            assert card_pos.x() == 26  # the cards sit 26 px in
            assert (step.circle.width(), step.circle.height()) == (20, 20)
            # On the 2 px line at x = 9-10, where the mockup draws it: left -26 px from the card's padding box
            assert circle_pos.x() == 1
            assert circle_pos.y() == card_pos.y() + 9  # top 8 px, inside the 1 px border
            tops.append(card_pos.y())
        # 8 px between cards
        for name, nxt in zip(j.step_names(), j.step_names()[1:]):
            card = j.step_widget(name).card
            bottom = card.mapTo(j, QPoint(0, card.height())).y()
            assert j.step_widget(nxt).card.mapTo(j, QPoint(0, 0)).y() - bottom == 8
        # The line: 2 px at x = 9, from 10 px below the first card's top to 10 px above the timeline's end
        last = j.step_widget("Forum").card
        line = j.timeline_rect()
        assert (line.x(), line.width()) == (9, 2)
        assert line.top() == tops[0] + 10
        assert line.bottom() + 1 == last.mapTo(j, QPoint(0, last.height())).y() + 8 - 10

    def test_circle_states_match_the_mockup_data(self, qtbot, mw, checker, mockup):
        from src.gui.theme_manager import get_online_status_colors
        item, snapshot = mockup
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, snapshot)
        states = [j.step_widget(n).circle.kind for n in j.step_names()]
        # The BBCode read hasn't returned (and finds nothing): its number. The mockup's post is stale.
        assert states == ['done', 'done', 'failed', 'todo', 'attention']
        glyphs = [j.step_widget(n).circle.glyph for n in j.step_names()]
        assert glyphs == ["✓", "✓", "!", "4", "!"]
        colors = get_online_status_colors()
        assert j.step_widget("Images").circle.color().name() == colors['online'].name()
        assert j.step_widget("File hosts").circle.color().name() == colors['offline'].name()
        j.shutdown()

    def test_buttons_sit_in_the_button_row(self, make_journey):
        from PyQt6.QtWidgets import QHBoxLayout
        j = make_journey()
        step = j.step_widget("Images")
        assert isinstance(step.button_row, QHBoxLayout)
        assert step.button_row.indexOf(j.folder_button) >= 0


class TestImagesStepStates:
    def test_images_step_not_started(self, make_journey):
        j = make_journey(make_item(status='ready', uploaded_images=0))
        assert j.images_uploaded.text() == "0/87"
        start = j.step_button("Images", "Start")
        assert start is not None and start.property('galleryStyle') is None  # the theme's own button
        assert j.step_widget("Images").state == 'todo'
        assert j.step_widget("Images").circle.glyph == "1"

    @pytest.mark.parametrize("status, label", [('upload_failed', "Retry Upload"), ('failed', "Retry Upload"),
                                               ('scan_failed', "Rescan for New Images")])
    def test_images_step_failed(self, make_journey, status, label):
        it = make_item(status=status, uploaded_images=10, error_message="Connection reset by the server")
        j = make_journey(it)
        assert j.images_error.isVisibleTo(j)
        assert j.images_error.value() == "Error: Connection reset by the server"
        assert labelled(j.step_widget("Images")) == [label]
        assert j.step_widget("Images").state == 'failed'

    def test_no_error_line_without_a_message(self, make_journey):
        j = make_journey(make_item(status='upload_failed', uploaded_images=10, error_message=""))
        assert not j.images_error.isVisibleTo(j)


# ------------------------------------------------------------ Task 8: the File hosts step

class FakeWorkerManager(QObject):
    """FileHostWorkerManager's surface the journey uses, with its real spinup_complete signal."""
    spinup_complete = pyqtSignal(str, str)

    def __init__(self, workers):
        super().__init__()
        self.workers = workers
        self.enable_host = Mock()

    def get_worker(self, host_id):
        return self.workers.get(host_id)


CONFIGURED_HOSTS = ['rapidgator', 'keep2share', 'filejoker', 'gofile', 'filedot', 'katfile', 'tezfiles',
                    '1fichier']


@pytest.fixture
def configured_hosts():
    """The hosts that have a config (FileHostConfigManager.get_all_host_ids), without reading assets."""
    manager = Mock()
    manager.get_all_host_ids.return_value = list(CONFIGURED_HOSTS)
    with patch.object(gallery_journey, 'get_config_manager', return_value=manager):
        yield manager


def mockup_journey(qtbot, mw, checker, mockup):
    item, snapshot = mockup
    with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
            patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
        j = GalleryJourney(mw, item.path)
        qtbot.addWidget(j)
        j.refresh(item, snapshot)
    return j


def line_count(label):
    block = label.document().firstBlock()
    count = 0
    while block.isValid():
        count += block.layout().lineCount()
        block = block.next()
    return count


class TestSendToAnotherHost:
    @pytest.fixture
    def manager(self, mw):
        """The real FileHostController holds the pending sends (it outlives the window); only its
        queue path is mocked."""
        manager = FakeWorkerManager(mw.workers)
        mw.file_host_manager = manager
        controller = FileHostController(mw)
        controller._queue_file_host_upload = Mock(return_value=True)
        mw.file_host_controller = controller
        return manager

    def test_send_to_another_host_flow(self, make_journey, mw, item, manager, configured_hosts):
        from PyQt6.QtWidgets import QMessageBox
        j = make_journey(rows=[make_row('rapidgator', 'online'), make_row('filejoker', 'not_sent')],
                         enabled_host_ids=['rapidgator', 'filejoker', 'keep2share', 'gofile', 'filedot'])
        # Switched off, in the File Hosts column's order
        assert j.send_to_another_host_hosts() == ['1fichier', 'katfile', 'tezfiles']
        assert j.send_button.isVisibleTo(j)
        menu = j.send_menu()
        assert [a.text() for a in menu.actions()] == ["1fichier", "Katfile", "TezFiles"]

        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.Yes) as ask:
            next(a for a in menu.actions() if a.text() == "Katfile").trigger()
        assert ask.call_args[0][2] == "Switch on Katfile and upload this gallery to it?"
        manager.enable_host.assert_called_once_with('katfile', persist=True)
        mw.file_host_controller._queue_file_host_upload.assert_not_called()  # not before it has started

        manager.spinup_complete.emit('tezfiles', '')  # another host's start-up: not ours
        mw.file_host_controller._queue_file_host_upload.assert_not_called()
        manager.spinup_complete.emit('katfile', '')
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'katfile', 'Katfile', quiet=True)
        # the shared controller (it outlives the window) says this one, in the main window
        mw.status_bar.showMessage.assert_called_with("Queued upload to Katfile.", 5000)
        manager.spinup_complete.emit('katfile', '')  # once only
        assert mw.file_host_controller._queue_file_host_upload.call_count == 1

    def test_no_does_nothing(self, make_journey, mw, manager, configured_hosts):
        from PyQt6.QtWidgets import QMessageBox
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.No):
            j.send_menu().actions()[0].trigger()
        manager.enable_host.assert_not_called()
        manager.spinup_complete.emit('1fichier', '')
        mw.file_host_controller._queue_file_host_upload.assert_not_called()
        assert mw.file_host_controller.pending_sends_for(j.gallery_path) == []

    def test_send_spinup_failure_queues_nothing(self, make_journey, mw, manager, configured_hosts):
        from PyQt6.QtWidgets import QMessageBox
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.Yes):
            j.send_to_host('katfile')
        manager.spinup_complete.emit('katfile', "no credentials")
        mw.file_host_controller._queue_file_host_upload.assert_not_called()
        mw.status_bar.showMessage.assert_called_with("Katfile couldn't start: no credentials", 5000)
        manager.spinup_complete.emit('katfile', '')  # a later start-up (from Settings) is not ours
        mw.file_host_controller._queue_file_host_upload.assert_not_called()

    def test_send_only_the_asking_window_reacts(self, make_journey, mw, item, manager, configured_hosts):
        from PyQt6.QtWidgets import QMessageBox
        asking = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        other_item = make_item(path=os.path.join(os.sep, 'galleries', 'winter'), db_id=8)
        other = make_journey(other_item, rows=[make_row('rapidgator', 'online')],
                             enabled_host_ids=['rapidgator'])
        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.Yes):
            asking.send_to_host('katfile')
            other.send_to_host('tezfiles')
        pending = mw.file_host_controller.pending_sends_for
        assert pending(item.path) == ['katfile'] and pending(other_item.path) == ['tezfiles']
        manager.spinup_complete.emit('katfile', '')
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'katfile', 'Katfile', quiet=True)
        assert pending(item.path) == []
        assert pending(other_item.path) == ['tezfiles']  # still waiting for its own host
        manager.spinup_complete.emit('tezfiles', '')
        mw.file_host_controller._queue_file_host_upload.assert_called_with(
            other_item.path, 'tezfiles', 'TezFiles', quiet=True)
        assert mw.file_host_controller._queue_file_host_upload.call_count == 2

    def test_send_to_a_host_already_running_queues_at_once(self, make_journey, mw, item, manager,
                                                           configured_hosts):
        """Switched on in Settings since the snapshot was read: its worker runs, no start-up will come."""
        from PyQt6.QtWidgets import QMessageBox
        mw.add_worker('katfile')
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.Yes):
            j.send_to_host('katfile')
        manager.enable_host.assert_not_called()
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'katfile', 'Katfile', quiet=True)

    def test_a_confirmed_send_survives_closing_the_window(self, make_journey, mw, item, manager,
                                                         configured_hosts):
        """The host is switched on for good and the status bar promised the upload: closing the
        window during the start-up must not drop it."""
        from PyQt6.QtWidgets import QMessageBox
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.Yes):
            j.send_to_host('katfile')
        j.shutdown()
        j.deleteLater()
        manager.spinup_complete.emit('katfile', '')
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'katfile', 'Katfile', quiet=True)

    def test_send_to_another_host_button(self, make_journey, manager, configured_hosts):
        from PyQt6.QtWidgets import QMessageBox
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        assert type(j.send_button) is QPushButton
        assert j.send_button.text() == "Send to Another Host ▾"
        assert j.send_button.isVisibleTo(j)
        assert j.step_widget("File hosts").button_row.indexOf(j.send_button) >= 0
        with patch.object(gallery_journey.QMessageBox, 'question',
                          return_value=QMessageBox.StandardButton.No) as ask:
            j.send_to_host('katfile')
        assert ask.call_args[0][1] == "Send to Another Host"

    def test_send_button_hidden_when_all_on(self, make_journey, manager, configured_hosts):
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=list(CONFIGURED_HOSTS))
        assert j.send_to_another_host_hosts() == []
        assert not j.send_button.isVisibleTo(j)

    def test_send_button_hidden_while_the_enabled_hosts_are_unknown(self, make_journey, manager,
                                                                  configured_hosts):
        j = make_journey(rows=[make_row('rapidgator', 'online')])  # enabled_host_ids None
        assert j.send_to_another_host_hosts() == []
        assert not j.send_button.isVisibleTo(j)

    def test_send_button_hidden_without_a_worker_manager(self, make_journey, mw, configured_hosts):
        mw.file_host_manager = None
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        assert not j.send_button.isVisibleTo(j)

    def test_send_button_opens_the_menu(self, make_journey, manager, configured_hosts):
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        with patch.object(GalleryJourney, 'send_menu') as send_menu:
            j.send_button.click()
        send_menu.return_value.exec.assert_called_once()


# ------------------------------------------------------------ Task 9: the BBCode and Forum steps

FIVE_LINES = "\n".join([
    "[b]Summer Trip 2026[/b] — 87 images",
    "[url=https://imx.to/g/7xk2Pq][img]https://imx.to/u/t/2026/11/20/cover.jpg[/img][/url]",
    "Download: [url=https://rapidgator.net/file/3f9c2a7e1b0d4e55]Rapidgator[/url]",
    "line four",
    "line five",
])


def theme_text(name):
    with open(os.path.join(THEMES, f'{name}.qss'), encoding='utf-8') as f:
        return f.read()


def forum_post(**kw):
    values = dict(id=11, forum_fk=3, kind='thread', target_id='9', status='posted',
                  posted_url='https://forum.example/t/9', posted_ts=1_700_000_000, last_error=None)
    values.update(kw)
    return values


class TestBBCodePreview:
    def test_bbcode_box_three_lines_no_wrap(self, qtbot, mw, checker, item):
        from PyQt6.QtWidgets import QTextEdit
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=(FIVE_LINES, 'database')):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, make_snapshot(item))
            qtbot.waitUntil(lambda: bool(j.preview_label.value()), timeout=3000)
        box = j.preview_label
        assert box.value() == "\n".join(FIVE_LINES.splitlines()[:3])
        assert "…" not in box.value() and "more lines" not in box.value()
        assert box.isReadOnly()
        assert box.lineWrapMode() == QTextEdit.LineWrapMode.NoWrap
        assert box.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert box.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert box.property('plainLook') == 'false' and box.property('journeyRole') is None
        j.resize(400, 900)
        j.show()
        qtbot.waitExposed(j)
        # As tall as its three lines (and the box's own border and padding), none of the other two
        assert box.height() == int(box.document().size().height()) + (box.height() - box.contentsRect().height())
        assert box.height() < 5 * box.fontMetrics().lineSpacing() + (box.height() - box.contentsRect().height())
        block = box.document().firstBlock()
        while block.isValid():
            assert block.layout().lineCount() == 1  # never wrapped
            block = block.next()
        assert box.minimumSizeHint().width() < 100  # a long line doesn't widen the window
        j.shutdown()

    def test_the_preview_has_no_rule_of_its_own_in_the_theme(self):
        for name in ('light', 'dark'):
            assert 'journeyRole="preview"' not in theme_text(name)


class TestForumMockup:
    def test_forum_row_actions(self, qtbot, mw, checker, mockup):
        j = mockup_journey(qtbot, mw, checker, mockup)
        row = j.forum_rows()[0]
        assert row.status.text() == "Stale" and row.labelled_buttons() == ["Update Stale Post"]
        row.update_button.click()
        mw.update_forum_post_from_ui.assert_called_once_with(1)
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            row.open_button.click()
        assert desktop.openUrl.call_args[0][0].toString() == 'https://forum.example.invalid/threads/1'
        j.shutdown()

    def test_the_step_and_row_rules_are_in_both_themes(self):
        for name in ('light', 'dark'):
            text = theme_text(name)
            assert (f'QWidget#galleryJourney QFrame#journeyStepCard {{ border: 1px solid '
                    f'$colors.{name}.border.light; }}') in text
            assert (f'QWidget#galleryJourney QFrame#journeyRow {{ background: transparent; border: none; '
                    f'border-top: 1px solid $colors.{name}.border.light; }}') in text
            assert f'QFrame#journeyStepCard[focused="true"] {{ background-color: $colors.{name}.background.hover; }}' in text

    def test_forum_no_posts_row(self, make_journey, mw, item):
        j = make_journey(destinations=_destinations())
        rows = j.forum_rows()
        assert len(rows) == 1
        assert rows[0].destination.value() == "ExampleBoard › Galleries"
        assert rows[0].status.text() == "Not posted"
        assert rows[0].labelled_buttons() == []
        j.step_button("Forum", "Post to Forum…").click()
        mw.open_forum_composer.assert_called_once_with([item.db_id])

    def test_forum_error_colour_follows_at_the_next_refresh(self, make_journey, item):
        from PyQt6.QtGui import QColor
        post = forum_post(status='failed', last_error='HTTP 403')
        j = make_journey(forum_posts=[post])
        colours = {'online': QColor('#010101'), 'partial': QColor('#020202'), 'offline': QColor('#030303'),
                   'gray': QColor('#040404')}
        with patch.object(gallery_journey, 'get_online_status_colors', return_value=colours):
            j.refresh(item, make_snapshot(item, forum_posts=[post]))
        error = j.forum_rows()[0].error_text
        assert '#030303' in error.styleSheet()


# ------------------------------------------------ the cleanup, task 6: the steps

def _status_of(widget):
    return widget.property('online-status')


def _destinations():
    return [{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9', 'kind': 'thread',
             'target_name': 'Galleries'}]


class TestStepHeaderAndCircles:
    def test_step_header_is_name_only(self, make_journey):
        j = make_journey(rows=[make_row()], forum_posts=[forum_post()], destinations=_destinations())
        for name in j.step_names():
            step = j.step_widget(name)
            assert not hasattr(step, 'summary')
            assert step.header.count() == 1 and step.header.itemAt(0).widget() is step.title_label
            assert step.title_label.text() == name
            assert step.title_label.font().bold()

    def test_circle_glyphs_and_colours(self, make_journey):
        from src.gui.theme_manager import get_color_token, get_online_status_colors
        from src.gui.widgets.gallery_widgets import StatusDot
        step = make_journey().step_widget("Forum")
        assert isinstance(step.circle, StatusDot)
        colours = get_online_status_colors()
        expected = {
            gallery_journey.DONE: ("✓", colours['online']),
            gallery_journey.FAILED: ("!", colours['offline']),
            gallery_journey.ATTENTION: ("!", colours['partial']),
            gallery_journey.ACTIVE: ("5", get_color_token('border.default')),
            gallery_journey.TODO: ("5", get_color_token('border.default')),
        }
        for state, (glyph, colour) in expected.items():
            step.set_state(state)
            assert step.state == step.circle.kind == state
            assert step.circle.glyph == glyph
            assert step.circle.color().name() == colour.name(), state

    def test_circle_colours_follow_theme_on_refresh(self, make_journey, item):
        from src.gui.theme_manager import get_online_status_colors
        j = make_journey()
        step = j.step_widget("Images")
        assert step.state == gallery_journey.DONE
        for dark in (True, False):
            with patch.object(gallery_journey.theme_manager, 'is_dark_mode', return_value=dark):
                j.refresh(item, make_snapshot(item))
            assert step.circle.color().name() == get_online_status_colors(dark)['online'].name()


class TestImagesStepFields:
    def test_images_failed(self, make_journey):
        from src.gui.theme_manager import get_online_status_colors
        it = make_item(status='upload_failed', total_images=111, uploaded_images=0,
                       error_message='Connection reset')
        j = make_journey(it)
        step = j.step_widget("Images")
        assert step.state == gallery_journey.FAILED
        assert j.images_uploaded_label.text() == "Uploaded:"
        assert j.images_uploaded.text() == "0/111"
        assert j.images_error.isVisibleTo(j) and j.images_error.value() == "Error: Connection reset"
        offline = get_online_status_colors()['offline']
        assert offline.name() in j.images_error.styleSheet()
        assert labelled(step) == ["Retry Upload"]
        assert j.step_button("Images", "Start") is None

    def test_images_uploading(self, make_journey):
        from src.gui.table_row_manager import format_transfer_text
        it = make_item(status='uploading', uploaded_images=41, finished_time=None)
        it.current_kibps = 6246.0
        j = make_journey(it)
        step = j.step_widget("Images")
        assert j.images_uploaded.text() == "41/87"
        assert j.images_transfer_label.text() == "Transfer:"
        assert j.images_transfer.text() == format_transfer_text(it) != ""
        bar = j.images_bar
        assert type(bar) is QProgressBar
        assert bar.isVisibleTo(j) and bar.isTextVisible() and bar.value() == 47
        assert step.state == gallery_journey.ACTIVE
        j.set_progress(50, 87)
        assert j.images_uploaded.text() == "50/87"
        assert j.images_bar.value() == 57

    def test_images_transfer_and_bar_only_while_uploading(self, make_journey):
        j = make_journey()
        assert not j.images_bar.isVisibleTo(j)
        assert not j.images_transfer.isVisibleTo(j) and not j.images_transfer_label.isVisibleTo(j)
        assert j.images_uploaded.text() == "87/87"

    def test_images_buttons(self, make_journey):
        j = make_journey(make_item(status='ready', uploaded_images=0))
        assert labelled(j.step_widget("Images")) == ["Start"]
        j2 = make_journey(make_item(status='scan_failed', uploaded_images=0))
        assert labelled(j2.step_widget("Images")) == ["Rescan for New Images"]
        for journey in (j, j2):
            button = journey.folder_button
            assert isinstance(button, QPushButton)
            assert button.property('class') == 'icon-btn' and button.property('iconKey') == 'folder'
            assert button.toolTip() == "Open Folder"
            assert journey.step_widget("Images").button_row.indexOf(button) >= 0
            assert journey.step_button("Images", "See files") is None
            assert not hasattr(journey, 'see_files_link') and not hasattr(journey, 'show_files_requested')

    def test_images_button_status_lines(self, make_journey, mw):
        j = make_journey(make_item(status='upload_failed', uploaded_images=1))
        j.step_button("Images", "Retry Upload").click()
        mw.status.assert_called_with("Retry queued")
        j = make_journey(make_item(status='scan_failed', uploaded_images=0))
        j.step_button("Images", "Rescan for New Images").click()
        mw.status.assert_called_with("Rescan started")
        j = make_journey(make_item(status='ready', uploaded_images=0))
        j.step_button("Images", "Start").click()
        mw.status.assert_called_with("Upload queued")  # the queue holds it until a worker picks it up

    def test_start_says_started_once_the_gallery_is_uploading(self, make_journey, mw):
        it = make_item(status='ready', uploaded_images=0)
        j = make_journey(it)
        mw.start_single_item.side_effect = lambda path: setattr(it, 'status', 'uploading')
        j.step_button("Images", "Start").click()
        mw.status.assert_called_with("Upload started")

    def test_start_the_queue_refuses_says_nothing(self, make_journey, mw):
        # start_single_item only logs when the queue refuses: the status is unchanged
        it = make_item(status='ready', uploaded_images=0)
        j = make_journey(it)
        mw.start_single_item.side_effect = lambda path: None
        j.step_button("Images", "Start").click()
        mw.start_single_item.assert_called_once_with(it.path)
        mw.status.assert_not_called()

    def test_a_refused_start_says_nothing(self, make_journey, mw):
        j = make_journey(make_item(status='ready', uploaded_images=0))
        j.set_start_guard(lambda: False)
        j.step_button("Images", "Start").click()
        mw.status.assert_not_called()


class TestBBCodeStepLabelled:
    def test_bbcode_buttons_labelled(self, make_journey, mw, item):
        j = make_journey()
        step = j.step_widget("BBCode")
        assert labelled(step) == ["Copy BBCode", "Regenerate BBCode", "View BBCode"]
        for button in (j.bbcode_copy_button, j.regenerate_button, j.full_view_button):
            assert step.button_row.indexOf(button) >= 0
        j.step_button("BBCode", "Copy BBCode").click()
        mw.copy_bbcode_to_clipboard.assert_called_once_with(item.path)
        mw.status.assert_called_with("BBCode copied")
        j.step_button("BBCode", "Regenerate BBCode").click()
        mw.regenerate_bbcode_for_gallery.assert_called_once_with(item.path)
        mw.status.assert_called_with("Regenerating BBCode")
        j.step_button("BBCode", "View BBCode").click()
        mw.view_bbcode_files.assert_called_once_with(item.path)

    @pytest.mark.parametrize("text, state, glyph", [
        ("[b]x[/b]", 'done', "✓"), ("", 'todo', "4")])
    def test_bbcode_tick_when_text_resolves(self, qtbot, mw, checker, item, text, state, glyph):
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=(text, 'database')):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, make_snapshot(item))
            assert j.step_state("BBCode") == gallery_journey.TODO  # the number, until the read returns
            qtbot.waitUntil(lambda: bool(j.preview_label.value()), timeout=3000)
            assert j.step_state("BBCode") == state
            assert j.step_widget("BBCode").circle.glyph == glyph
            j.shutdown()

    def test_bbcode_not_completed(self, make_journey):
        j = make_journey(make_item(status='uploading', finished_time=None))
        step = j.step_widget("BBCode")
        assert step.state == gallery_journey.TODO
        assert "Not made yet" in j.step_text("BBCode")
        assert labelled(step) == []
        assert not j.preview_label.isVisibleTo(j)

    def test_preview_monospace_only_here(self, make_journey):
        j = make_journey(rows=[make_row()], forum_posts=[forum_post()], destinations=_destinations())
        j.show()
        fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        assert j.preview_label.font().family() == fixed
        others = [w for w in j.findChildren(QWidget)
                  if w is not j.preview_label and not j.preview_label.isAncestorOf(w)
                  and w.font().family() == fixed]
        assert others == []
        assert j.preview_label.property('plainLook') == 'false'
        assert gallery_journey._CodeText.__mro__[1] is gallery_journey.ValueText


class TestForumColumns:
    @staticmethod
    def _all_states(make_journey):
        posts = [
            forum_post(id=1, status='posted'),
            forum_post(id=2, status='stale', posted_url='https://forum.example/t/10'),
            forum_post(id=3, status='failed', posted_url=None, last_error='HTTP 403'),
            forum_post(id=4, status='queued', posted_url=None, posted_ts=None),
            forum_post(id=5, status='posting', posted_url=None, posted_ts=None),
        ]
        return make_journey(forum_posts=posts, destinations=_destinations())

    def test_forum_rows_columns(self, make_journey, mw):
        from src.gui.table_row_manager import format_timestamp_for_display
        j = self._all_states(make_journey)
        assert j.forum_header() == ["Destination", "Status", "Posted", "Link"]
        rows = j.forum_rows()
        assert [r.status.text() for r in rows] == ["Posted", "Stale", "Failed", "Queued", "Posting"]
        for row in rows:
            assert row.destination.value() == "ExampleBoard › Galleries"
        stamp = format_timestamp_for_display(1_700_000_000)
        assert rows[0].posted.text() == stamp[0] and rows[0].posted.toolTip() == stamp[1]
        assert rows[3].posted.text() == ""
        assert rows[0].link.value() == 'https://forum.example/t/9'
        assert rows[2].link.value() == ""
        assert [_status_of(r.status) for r in rows] == ['online', 'partial', 'offline', None, None]
        assert rows[2].error_text.value() == "Error: HTTP 403"
        assert rows[2].error_text.isVisibleTo(j)
        assert all(r.error_text is None or not r.error_text.isVisibleTo(j) for r in rows if r is not rows[2])
        assert rows[1].labelled_buttons() == ["Update Stale Post"]
        assert all(r.labelled_buttons() == [] for r in (rows[0], rows[2], rows[3], rows[4]))
        rows[1].update_button.click()
        mw.update_forum_post_from_ui.assert_called_once_with(2)
        for row in (rows[0], rows[1]):
            assert row.open_button.toolTip() == "Open Link"
            assert row.open_button.property('iconKey') == 'open_in_new'
        assert rows[2].open_button is None
        assert j.step_state("Forum") == gallery_journey.FAILED

    def test_forum_rows_are_column_rows(self, make_journey):
        j = self._all_states(make_journey)
        for row in j.forum_rows():
            assert isinstance(row, gallery_journey._ColumnRow)
            assert row.objectName() == 'journeyRow' and row.property('focused') == 'false'

    def test_column_rows_line_up(self, qtbot):
        a, b = gallery_journey._ColumnRow(), gallery_journey._ColumnRow()
        assert gallery_journey.ROW_COLUMNS == {'name': 120, 'status': 100, 'sent': 105, 'checked': 105}
        for row in (a, b):
            qtbot.addWidget(row)
            for column in ('name', 'status', 'sent', 'checked', 'link', 'actions'):
                row.cell(column)
            row.resize(700, 40)
            row.show()
        qtbot.wait(20)
        for column, width in gallery_journey.ROW_COLUMNS.items():
            assert a.cell(column).width() == width
            assert a.cell(column).geometry().left() == b.cell(column).geometry().left()
        assert a.cell('link').width() > 0

    def test_forum_states(self, make_journey):
        from src.gui.theme_manager import get_online_status_colors
        done = make_journey(forum_posts=[forum_post(id=1), forum_post(id=2)], destinations=_destinations())
        assert done.step_state("Forum") == gallery_journey.DONE
        assert done.step_widget("Forum").circle.color().name() == get_online_status_colors()['online'].name()
        stale = make_journey(forum_posts=[forum_post(id=1), forum_post(id=2, status='stale')])
        assert stale.step_state("Forum") == gallery_journey.ATTENTION
        none = make_journey(destinations=_destinations())
        assert none.step_state("Forum") == gallery_journey.TODO
        rows = none.forum_rows()
        assert len(rows) == 1 and rows[0].status.text() == "Not posted"
        assert rows[0].destination.value() == "ExampleBoard › Galleries"
        active = make_journey(forum_posts=[forum_post(id=1), forum_post(id=2, status='queued')])
        assert active.step_state("Forum") == gallery_journey.ACTIVE

    def test_forum_no_destination(self, make_journey, mw, item):
        j = make_journey()
        assert "No destination set for this tab" in j.step_text("Forum")
        button = j.step_button("Forum", "Post to Forum…")
        assert button is not None and button.isEnabled()
        button.click()
        mw.open_forum_composer.assert_called_once_with([item.db_id])
        before = make_journey(make_item(status='uploading', finished_time=None))
        button = before.step_button("Forum", "Post to Forum…")
        assert not button.isEnabled()
        assert button.toolTip() == "Available once the upload has completed"

    def test_post_to_forum_single_button(self, make_journey):
        for kwargs in ({}, {'forum_posts': [forum_post()], 'destinations': _destinations()},
                       {'forum_posts': [forum_post(status='stale')]}):
            j = make_journey(**kwargs)
            texts = [b.text() for b in j.step_widget("Forum").findChildren(QPushButton)]
            assert texts.count("Post to Forum…") == 1
            assert "Post" not in texts and "+ Post somewhere else" not in j.step_text("Forum")
            assert j.step_widget("Forum").button_row.indexOf(j.post_to_forum_button) >= 0


# ------------------------------------------------ the cleanup, task 7: the host rows

@pytest.fixture(autouse=True)
def real_icons(qapp):
    """The icon manager the app starts with: the rows ask it for their host icons."""
    from src.gui import icon_manager as icons
    previous = icons._icon_manager
    icons.init_icon_manager(os.path.join(THEMES, '..', '..'))
    yield icons._icon_manager
    icons._icon_manager = previous


@pytest.fixture
def restore_app_style():
    """Put the application's stylesheet and palette back after a test that applies a theme."""
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    sheet, palette = app.styleSheet(), app.palette()
    yield
    app.setStyleSheet(sheet)
    app.setPalette(palette)


def icon_buttons(widget, ancestor):
    """(icon key, name) of each icon button showing below widget."""
    return [(b.property('iconKey'), b.accessibleName()) for b in widget.findChildren(QPushButton)
            if b.property('iconKey') and b.isVisibleTo(ancestor)]


def menu_names(row):
    """The More menu's actions that show."""
    return [a.text() for a in row.menu.actions() if a.isVisible()]


def painted(label, key):
    """The label carries the status colour for ``key`` (the app's rules for it aren't in the theme)."""
    from src.gui.theme_manager import get_online_status_colors
    return f"color: {get_online_status_colors()[key].name()}" in label.styleSheet()


def same_icon(a, b):
    return a.pixmap(16, 16).toImage() == b.pixmap(16, 16).toImage()


def scanned_images(n, uploaded=1_700_000_000):
    return [(f"{i}.jpg", {'image_url': f"https://i/{i}", 'thumb_url': f"https://t/{i}",
                          'uploaded_ts': uploaded + i}) for i in range(n)]


class TestHostRows:
    def test_host_row_columns(self, make_journey, real_icons):
        from src.gui.table_row_manager import format_timestamp_for_display
        url = "https://rapidgator.net/file/3f9c2a7e1b0d4e55"
        j = make_journey(rows=[make_row('rapidgator', 'online', sent_ts=1_700_000_000,
                                        checked_ts=1_700_003_600, download_url=url)])
        for step in ("Image host", "File hosts"):
            assert j.host_header(step) == ["Host", "Status", "Sent", "Checked", "Link"]
        row = j.host_row('rapidgator')
        assert same_icon(row.host_icon, real_icons.get_file_host_icon('rapidgator'))
        assert row.icon_label.isVisibleTo(j) and not row.icon_label.pixmap().isNull()
        assert row.name.value() == "Rapidgator"
        assert row.status.text() == "Online" and _status_of(row.status) == 'online'
        assert painted(row.status, 'online')
        assert row.sent.text() == format_timestamp_for_display(1_700_000_000)[0]
        assert row.sent.toolTip() == format_timestamp_for_display(1_700_000_000)[1]
        assert row.checked.text() == format_timestamp_for_display(1_700_003_600)[0]
        assert row.checked.toolTip() == format_timestamp_for_display(1_700_003_600)[1]
        assert row.link.value() == url
        assert icon_buttons(row, j) == [('copy', "Copy Link"), ('more', "More")]
        assert row.labelled_buttons() == []

    @pytest.mark.parametrize("state, label", [('not_sent', "Upload"), ('failed', "Retry"),
                                              ('offline', "Reupload")])
    def test_row_buttons_by_state(self, make_journey, mw, item, state, label):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state=state)])
        row = j.host_row('k2s')
        assert row.labelled_buttons() == [label]
        row.button(label).click()
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'k2s', 'Keep2Share', quiet=True)

    def test_row_buttons_uploading_online_and_the_rest(self, make_journey, mw):
        mw.add_worker('k2s')
        up = make_journey(rows=[make_row(state='uploading', progress=(1, 2))]).host_row('k2s')
        assert up.labelled_buttons() == []
        assert ('close', "Cancel Upload") in icon_buttons(up, up)
        for state in ('online', 'done_unchecked', 'pending'):
            row = make_journey(rows=[make_row(state=state)]).host_row('k2s')
            assert row.labelled_buttons() == [], state
            assert row.cancel_button.isHidden(), state  # only while uploading

    @pytest.mark.parametrize("state", ['not_sent', 'pending', 'uploading', 'online', 'offline', 'failed',
                                       'done_unchecked'])
    def test_a_row_action_is_never_also_in_more(self, make_journey, state):
        row = make_journey(rows=[make_row(state=state, progress=(1, 2) if state == 'uploading' else None)]
                           ).host_row('k2s')
        if row.labelled_buttons():
            assert "Reupload" not in menu_names(row)  # Upload, Retry and Reupload all queue the upload
        assert ("Reupload" in menu_names(row)) == (state in ('online', 'done_unchecked'))
        assert "Copy Link" not in [a.text() for a in row.menu.actions()]  # the row's own button

    def test_more_menu_names(self, make_journey):
        j = make_journey(rows=[make_row(state='online')])
        assert [a.text() for a in j.host_row('k2s').menu.actions()] == [
            "Check Online Status", "Reupload", "Open Link"]
        assert [a.text() for a in j.image_host_row.menu.actions()] == ["Check Online Status"]

    def test_copy_link_shows_on_every_row_with_a_link(self, make_journey):
        j = make_journey(rows=[make_row('a', 'offline'), make_row('b', 'failed'),
                               make_row('c', 'not_sent', download_url='')])
        assert not j.host_row('a').copy_button.isHidden()
        assert not j.host_row('b').copy_button.isHidden()
        assert j.host_row('c').copy_button.isHidden()

    def test_upload_disabled_when_host_not_running(self, make_journey, mw):
        j = make_journey(rows=[make_row(state='not_sent')])  # no worker
        button = j.host_row('k2s').button("Upload")
        assert not button.isEnabled()
        assert button.toolTip() == "Keep2Share isn't running"
        button.click()
        mw.file_host_controller._queue_file_host_upload.assert_not_called()

    def test_no_worker_manager_means_no_worker(self, make_journey, mw, item):
        """main_window.file_host_manager is None when the manager failed to start."""
        mw.file_host_manager = None
        j = make_journey(rows=[make_row(state='not_sent'),
                               make_row('filejoker', 'uploading', progress=(10, 100))])
        upload = j.host_row('k2s').button("Upload")
        assert not upload.isEnabled()
        assert upload.toolTip() == "Keep2Share isn't running"
        cancel = j.host_row('filejoker').cancel_button
        assert not cancel.isEnabled()
        cancel.click()  # nothing to cancel, and nothing raises
        j._on_host_action('filejoker', 'cancel')
        j._apply_enablement()
        assert not upload.isEnabled()

    def test_reupload_and_retry_also_disabled_when_host_not_running(self, make_journey):
        j = make_journey(rows=[make_row('k2s', 'offline'), make_row('filejoker', 'failed')])
        assert not j.host_row('k2s').button("Reupload").isEnabled()
        assert not j.host_row('filejoker').button("Retry").isEnabled()

    def test_reupload_calls_existing_path(self, make_journey, mw, item):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Reupload').trigger()
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'k2s', 'Keep2Share', quiet=True)

    def test_full_download_url_shown(self, make_journey):
        urls = "https://k2s.example/file/a\nhttps://k2s.example/file/b\nhttps://k2s.example/file/c"
        j = make_journey(rows=[make_row(download_url=urls, part_count=3)])
        assert j.host_row('k2s').link.value() == urls

    def test_offline_link_struck_through(self, make_journey):
        assert make_journey(rows=[make_row(state='offline')]).host_row('k2s').link.font().strikeOut()
        assert not make_journey(rows=[make_row(state='online')]).host_row('k2s').link.font().strikeOut()

    def test_copy_link_copies_every_part(self, make_journey, mw):
        urls = "https://k2s.example/file/a\nhttps://k2s.example/file/b"
        j = make_journey(rows=[make_row(download_url=urls, part_count=2)])
        with patch.object(gallery_journey, 'QApplication') as app:
            j.host_row('k2s').copy_button.click()
        app.clipboard.return_value.setText.assert_called_once_with(urls)

    def test_open_link_opens_the_first_part(self, make_journey):
        urls = "https://k2s.example/file/a\nhttps://k2s.example/file/b"
        j = make_journey(rows=[make_row(download_url=urls, part_count=2)])
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            j.host_row('k2s').action('Open Link').trigger()
        assert desktop.openUrl.call_args[0][0].toString() == "https://k2s.example/file/a"

    def test_error_line_not_modal(self, make_journey):
        from src.gui.table_row_manager import format_timestamp_for_display
        with patch.object(gallery_journey, 'QMessageBox') as box:
            j = make_journey(rows=[make_row('filejoker', 'failed', error="Login captcha not answered",
                                            download_url='', failed_ts=1_700_000_000)])
            row = j.host_row('filejoker')
            assert row.error_text.value() == "Error: Login captcha not answered"
            assert row.error_text.isVisibleTo(j)
            assert row.error_text.toolTip() == "Failed at " + format_timestamp_for_display(1_700_000_000)[1]
            assert painted(row.error_text, 'offline')
            assert "Show Error" not in [a.text() for a in row.menu.actions()]
            box.assert_not_called()
        # the error goes with the failure
        j.refresh(j._item, make_snapshot(j._item, [make_row('filejoker', 'online')]))
        assert not row.error_text.isVisibleTo(j)

    def test_step_text_has_no_hidden_copies(self, make_journey):
        j = make_journey(rows=[make_row('filejoker', 'failed', error="Login captcha not answered",
                                        download_url='')])
        assert j.step_text("File hosts").count("Login captcha not answered") == 1

    def test_status_words(self, make_journey, mw):
        from src.gui.table_row_manager import format_timestamp_for_display
        mw.add_worker('k2s', current_db_id=7)
        j = make_journey(rows=[
            make_row('pend', 'pending', sent_ts=None, checked_ts=None, download_url=''),
            make_row('none', 'not_sent', sent_ts=None, checked_ts=None, download_url=''),
            make_row('done', 'done_unchecked', sent_ts=1_700_000_000, checked_ts=None),
            make_row('unknown', 'done_unchecked', sent_ts=1_700_000_000, checked_ts=1_700_003_600,
                     check_unknown=True),
            make_row('k2s', 'uploading', progress=(0, 0)),
        ])
        assert j.host_row('pend').status.text() == "Queued"
        assert j.host_row('none').status.text() == "Not sent"
        for host in ('pend', 'none', 'done'):
            assert _status_of(j.host_row(host).status) is None
        done = j.host_row('done')
        assert done.status.text() == "Sent" and done.checked.text() == "" and done.status.toolTip() == ""
        unknown = j.host_row('unknown')
        assert unknown.status.text() == "Sent"
        assert unknown.checked.text() == format_timestamp_for_display(1_700_003_600)[0]
        assert unknown.status.toolTip() == "The last check couldn't tell whether this link is online"
        # the sent date is for a row that was sent
        assert j.host_row('pend').sent.text() == "" and j.host_row('none').sent.text() == ""

        u, t = 42 * MIB, 100 * MIB
        j.set_host_progress('k2s', u, t, 6.1 * MIB)
        row = j.host_row('k2s')
        assert row.status.text() == "Uploading 42%"
        assert _status_of(row.status) == 'partial' and painted(row.status, 'partial')
        assert row.progress_bar.toolTip() == (f"{format_binary_size(u, 2)} of {format_binary_size(t, 2)}"
                                              f" at {format_binary_rate(6.1 * 1024, 2)}")

    def test_online_and_offline_checked_columns(self, make_journey):
        j = make_journey(rows=[make_row('on', 'online', checked_ts=1_700_003_600),
                               make_row('off', 'offline', checked_ts=1_700_007_200),
                               make_row('fail', 'failed', error='x', checked_ts=1_700_007_200)])
        assert j.host_row('on').checked.text() != "" and j.host_row('off').checked.text() != ""
        assert j.host_row('fail').checked.text() == "" and j.host_row('fail').sent.text() == ""
        assert _status_of(j.host_row('off').status) == 'offline' and painted(j.host_row('off').status, 'offline')
        assert _status_of(j.host_row('fail').status) == 'offline'

    def test_rows_follow_the_snapshot(self, make_journey, item):
        j = make_journey(rows=[make_row('k2s'), make_row('filejoker')])
        assert set(j.host_ids()) == {'k2s', 'filejoker'}
        j.refresh(item, make_snapshot(item, [make_row('k2s')]))
        assert j.host_ids() == ['k2s']

    def test_status_colours_follow_a_theme_switch_at_the_next_refresh(self, make_journey, item):
        from src.gui import theme_manager
        rows = [make_row('k2s', 'online')]
        j = make_journey(rows=rows)
        for dark in (True, False):
            with patch.object(theme_manager, 'is_dark_mode', return_value=dark):
                j.refresh(item, make_snapshot(item, rows))
            assert theme_manager.get_online_status_colors(dark)['online'].name() in \
                j.host_row('k2s').status.styleSheet()

    def test_progress_ticks_read_no_theme_setting(self, make_journey):
        """The status colours are read once per refresh: a live progress tick asks the settings nothing."""
        from src.gui import theme_manager
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(1, 10))])
        with patch.object(theme_manager, 'is_dark_mode', side_effect=AssertionError("read")) as reads:
            for done in range(2, 6):
                j.set_host_progress('k2s', done, 10, 1024.0)
        reads.assert_not_called()
        assert j.host_row('k2s').status.text() == "Uploading 50%"

    def test_host_progress_updates_only_that_row(self, make_journey, mw):
        for host in ('k2s', 'filejoker'):
            mw.add_worker(host)
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 1000)),
                               make_row('filejoker', 'uploading', progress=(0, 1000))])
        before = j.host_row('filejoker').progress_bar.toolTip()
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        assert j.host_row('k2s').progress_bar.value() == 50
        assert j.host_row('k2s').status.text() == "Uploading 50%"
        assert format_binary_rate(2.0, 2) in j.host_row('k2s').progress_bar.toolTip()
        assert not j.host_row('k2s').progress_bar.isTextVisible()  # the percentage is in Status
        assert j.host_row('filejoker').progress_bar.value() == 0
        assert j.host_row('filejoker').progress_bar.toolTip() == before

    def test_host_progress_for_an_unknown_host_is_ignored(self, make_journey):
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 10))])
        j.set_host_progress('nope', 1, 2, 3.0)  # must not raise

    def test_refresh_keeps_the_live_speed(self, make_journey, mw, item):
        mw.add_worker('k2s', current_db_id=item.db_id)
        row = make_row('k2s', 'uploading', progress=(0, 1000))
        j = make_journey(rows=[row])
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        j.refresh(item, make_snapshot(item, [row]))
        assert format_binary_rate(2.0, 2) in j.host_row('k2s').progress_bar.toolTip()
        assert j.host_row('k2s').progress_bar.value() == 50

    def test_leaving_uploading_forgets_the_live_progress(self, make_journey, mw, item):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 1000))])
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        j.refresh(item, make_snapshot(item, [make_row('k2s', 'online')]))
        j.refresh(item, make_snapshot(item, [make_row('k2s', 'uploading', progress=(0, 1000))]))
        assert "/s" not in j.host_row('k2s').progress_bar.toolTip()

    def test_progress_for_a_row_that_is_not_uploading_is_not_kept(self, make_journey, mw, item):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row('k2s', 'online')])
        j.set_host_progress('k2s', 900, 1000, 4096.0)  # a late signal from an earlier upload
        j.refresh(item, make_snapshot(item, [make_row('k2s', 'uploading', progress=(0, 1000))]))
        row = j.host_row('k2s')
        assert row.progress_bar.value() == 0 and "/s" not in row.progress_bar.toolTip()

    def test_host_row_status_lines(self, make_journey, mw):
        mw.add_worker('rapidgator')
        j = make_journey(rows=[make_row('rapidgator', 'not_sent', download_url='')])
        j.host_row('rapidgator').button("Upload").click()
        mw.status.assert_called_with("Queued upload to Rapidgator")
        mw.file_host_controller._queue_file_host_upload.return_value = False
        j.host_row('rapidgator').button("Upload").click()
        mw.status.assert_called_with("Couldn't queue an upload to Rapidgator")
        j2 = make_journey(rows=[make_row('rapidgator', 'online')])
        with patch.object(gallery_journey, 'QApplication'):
            j2.host_row('rapidgator').copy_button.click()
        mw.status.assert_called_with("Link copied")

    @pytest.mark.parametrize("theme", ['dark', 'light'])
    def test_host_progress_bar_is_filled_by_the_theme(self, qtbot, mw, checker, item, restore_app_style,
                                                      theme):
        """A bare QProgressBar draws no chunk in the theme: the bar carries the status the theme fills."""
        from types import SimpleNamespace
        from src.gui.theme_manager import ThemeManager, get_color_token
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme(theme)
        mw.add_worker('k2s', current_db_id=item.db_id)
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, make_snapshot(item, [make_row('k2s', 'uploading', progress=(100, 100))]))
            j.resize(900, 700)
            j.show()
            qtbot.waitExposed(j)
            qtbot.wait(30)
            bar = j.host_row('k2s').progress_bar
            assert bar.isVisibleTo(j) and bar.property('status') == 'uploading' and bar.value() == 100
            image = bar.grab().toImage()
            centre = image.pixelColor(image.width() // 2, image.height() // 2)
            assert centre.name() == get_color_token('progress.uploading', theme == 'dark').name()
            j.shutdown()

    @pytest.mark.parametrize("theme", ['dark', 'light'])
    def test_images_bar_is_filled_by_the_theme(self, qtbot, mw, checker, restore_app_style, theme):
        """Same as the host row's bar, with its percentage text kept: the fill shows left of the text."""
        from types import SimpleNamespace
        from src.gui.theme_manager import ThemeManager, get_color_token
        ThemeManager(SimpleNamespace(setUpdatesEnabled=lambda on: None, _refresh_button_icons=lambda: None,
                                     refresh_all_status_icons=lambda: None)).apply_theme(theme)
        it = make_item(status='uploading', uploaded_images=41, finished_time=None)
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker),                 patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, it.path)
            qtbot.addWidget(j)
            j.refresh(it, make_snapshot(it))
            j.resize(900, 700)
            j.show()
            qtbot.waitExposed(j)
            qtbot.wait(30)
            bar = j.images_bar
            assert bar.isVisibleTo(j) and bar.isTextVisible() and bar.value() == 47
            assert bar.property('status') == 'uploading'
            image = bar.grab().toImage()
            fill = image.pixelColor(image.width() // 10, image.height() // 2)  # inside the 47%, away from the text
            assert fill.name() == get_color_token('progress.uploading', theme == 'dark').name()
            j.shutdown()


class TestHostRowAlignment:
    def test_columns_align_across_steps(self, make_journey, qtbot):
        from PyQt6.QtCore import QPoint
        j = make_journey(rows=[make_row('rapidgator', 'online'), make_row('k2s', 'offline')])
        j.resize(900, 900)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(30)
        for column in ('name', 'status', 'sent', 'checked', 'link'):
            xs = {j.image_host_row.cell(column).mapTo(j, QPoint(0, 0)).x(),
                  j.host_row('rapidgator').cell(column).mapTo(j, QPoint(0, 0)).x(),
                  j.host_row('k2s').cell(column).mapTo(j, QPoint(0, 0)).x()}
            assert len(xs) == 1, column
        header = j._file_hosts_header
        assert header.cell('status').mapTo(j, QPoint(0, 0)).x() == \
            j.host_row('k2s').cell('status').mapTo(j, QPoint(0, 0)).x()

    def test_host_rows_are_column_rows(self, make_journey):
        j = make_journey(rows=[make_row()])
        for row in (j.image_host_row, j.host_row('k2s')):
            assert isinstance(row, gallery_journey._ColumnRow)
            assert row.objectName() == 'journeyRow' and row.property('focused') == 'false'

    def test_long_url_wraps_and_is_shown_in_full(self, make_journey, qtbot):
        url = "https://files.example/" + "a1b2c3d4e5" * 20  # 200+ characters, no spaces
        j = make_journey(rows=[make_row(download_url=url)])
        j.resize(900, 700)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(100)
        row = j.host_row('k2s')
        assert row.link.value() == url and row.link.toPlainText() == url
        assert row.link.height() > 40  # wrapped onto several lines
        assert row.width() <= j.width()

    def test_long_error_wraps_too(self, make_journey, qtbot):
        reason = "x" * 300
        j = make_journey(rows=[make_row(state='failed', error=reason)])
        j.resize(900, 700)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(100)
        line = j.host_row('k2s').error_text
        assert line.toPlainText() == f"Error: {reason}"
        assert line.height() > 30  # wrapped onto several lines
        assert j.host_row('k2s').width() <= j.width()


class TestImageHostRowCleanup:
    def test_image_host_row(self, make_journey, checker, real_icons):
        from src.gui.table_row_manager import format_timestamp_for_display
        from src.gui.gallery_details.snapshot import latest_image_upload_ts
        images = scanned_images(74)
        scan = {'checked_ts': 1_700_100_000, 'status': 'online', 'online_count': 74, 'total_count': 74}
        it = make_item(total_images=74, uploaded_images=74, finished_time=1_650_000_000.0)
        j = make_journey(it, images=images, image_scan=scan)
        row = j.image_host_row
        assert same_icon(row.host_icon, real_icons.get_image_host_icon('imx'))
        assert row.name.value() == "IMX.to"
        assert row.status.text() == "74/74 online"
        assert _status_of(row.status) == 'online' and painted(row.status, 'online')
        assert row.sent.text() == format_timestamp_for_display(latest_image_upload_ts(images))[0]
        assert row.sent.toolTip() == format_timestamp_for_display(latest_image_upload_ts(images))[1]
        # finished_time is another day's: a later file host send moves it, and the row never shows it
        assert format_timestamp_for_display(1_650_000_000)[0] not in j.step_text("Image host")
        assert row.checked.text() == format_timestamp_for_display(1_700_100_000)[0]
        assert row.link.value() == it.gallery_url
        assert icon_buttons(row, j) == [('open_in_new', "Open Gallery Link"), ('copy', "Copy Link"),
                                        ('more', "More")]
        assert menu_names(row) == ["Check Online Status"]
        assert row.labelled_buttons() == []
        assert j.step_state("Image host") == gallery_journey.DONE

    def test_image_host_check_keeps_its_enablement_and_tooltips(self, make_journey, checker, item):
        j = make_journey()
        check = j.image_host_row.action("Check Online Status")
        assert check.isEnabled() and check.toolTip() == "Check Online Status"  # a QAction's own: its text
        checker.busy = True
        checker.busy_changed.emit(True)
        assert not check.isEnabled() and check.toolTip() == gallery_journey.BUSY_TOOLTIP
        checker.busy = False
        checker.busy_changed.emit(False)
        checker.imx_login = False
        checker.busy_changed.emit(False)
        assert not check.isEnabled() and "login" in check.toolTip()
        check.trigger()
        assert checker.calls == []

    def test_image_check_starts_an_image_check(self, make_journey, checker, item):
        j = make_journey()
        j.image_host_row.action("Check Online Status").trigger()
        assert checker.calls == [(item.db_id, item.path, 'image', 'imx')]

    @pytest.mark.parametrize('status', ['completed', 'uploading', 'upload_failed', 'failed', 'incomplete'])
    def test_open_gallery_link_opens_the_link_whatever_the_status(self, make_journey, mw, status):
        # The table's open_gallery_links_via_menu skips a gallery that isn't completed: Open goes straight to the URL
        it = make_item(status=status)
        j = make_journey(it)
        assert j.open_gallery_button.isVisibleTo(j)
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            j.open_gallery_button.click()
        assert desktop.openUrl.call_args[0][0].toString() == it.gallery_url
        mw.context_menu_helper._delegate_to_main_window.assert_not_called()

    def test_image_host_buttons(self, make_journey, mw, item):
        j = make_journey()
        with patch.object(gallery_journey, 'QApplication') as app:
            j.copy_gallery_button.click()
        app.clipboard.return_value.setText.assert_called_once_with(item.gallery_url)
        mw.status.assert_called_with("Link copied")

    def test_image_host_tick_only_when_every_image_online(self, make_journey):
        images = scanned_images(74)
        listed = [i['image_url'] for _n, i in images[:3]]
        full = {'checked_ts': 1_700_100_000, 'status': 'online', 'online_count': 74, 'total_count': 74}
        it = make_item(total_images=74, uploaded_images=74, finished_time=1_650_000_000.0)
        j = make_journey(it, images=images, image_scan=full)
        assert (j.image_host_row.status.text(), j.step_state("Image host")) == ("74/74 online", gallery_journey.DONE)

        # 70 images listed and online, 4 the snapshot doesn't list: not every image is known online
        short = {'checked_ts': 1_700_100_000, 'status': 'online', 'online_count': 70, 'total_count': 70}
        j = make_journey(it, images=images[:70], image_scan=short)
        row = j.image_host_row
        assert (row.status.text(), j.step_state("Image host")) == ("70/74 online", gallery_journey.TODO)
        assert _status_of(row.status) == 'partial'

        j = make_journey(it, images=images, image_scan=None)
        assert (j.image_host_row.status.text(), j.step_state("Image host")) == ("Not checked", gallery_journey.TODO)
        assert _status_of(j.image_host_row.status) is None and j.image_host_row.checked.text() == ""

        partial = {'checked_ts': 1_700_100_000, 'status': 'partial', 'online_count': 71, 'total_count': 74,
                   'offline_urls': listed}
        j = make_journey(it, images=images, image_scan=partial)
        row = j.image_host_row
        assert (row.status.text(), j.step_state("Image host")) == ("3/74 offline", gallery_journey.ATTENTION)
        assert _status_of(row.status) == 'offline' and painted(row.status, 'offline')

    def test_image_host_failed_gallery(self, make_journey):
        it = make_item(status='upload_failed', total_images=111, uploaded_images=0, gallery_id='1o94m',
                       gallery_url='', finished_time=None, error_message='Connection reset')
        j = make_journey(it)
        row = j.image_host_row
        assert (row.status.text(), j.step_state("Image host")) == ("0/111 uploaded", gallery_journey.TODO)
        assert row.link.value() == ""
        assert not row.open_button.isVisibleTo(j) and not row.copy_button.isVisibleTo(j)
        with_url = make_item(status='upload_failed', total_images=111, uploaded_images=0, gallery_id='1o94m',
                             gallery_url='https://imx.to/g/1o94m', finished_time=None)
        assert make_journey(with_url).image_host_row.link.value() == 'https://imx.to/g/1o94m'

    def test_image_host_not_started(self, make_journey):
        it = make_item(status='ready', uploaded_images=0, gallery_url='', gallery_id='', finished_time=None)
        j = make_journey(it)
        assert j.image_host_row.status.text() == "Not uploaded"
        assert j.step_state("Image host") == gallery_journey.TODO
        assert j.image_host_row.sent.text() == "" and j.image_host_row.checked.text() == ""

    @pytest.mark.parametrize("status, kind", [('uploading', 'active'), ('upload_failed', 'todo'),
                                              ('paused', 'todo')])
    def test_image_host_circle_part_way(self, make_journey, status, kind):
        j = make_journey(make_item(status=status, uploaded_images=41, finished_time=None))
        assert j.step_widget("Image host").state == kind
        assert j.image_host_row.status.text() == "41/87 uploaded"

    def test_image_host_row_is_a_host_row(self, make_journey):
        from src.gui.widgets.gallery_journey import _HostRow
        j = make_journey()
        assert isinstance(j.image_host_row, _HostRow)
        assert j.open_gallery_button is j.image_host_row.open_button
        assert j.copy_gallery_button is j.image_host_row.copy_button
        assert not hasattr(j, 'image_check_button')


class TestFileHostsStep:
    @pytest.mark.parametrize("states, kind", [
        (('online', 'done_unchecked'), gallery_journey.TODO),
        (('online', 'online'), gallery_journey.DONE),
        (('online', 'not_sent'), gallery_journey.DONE),
        (('done_unchecked', 'not_sent'), gallery_journey.TODO),
        (('online', 'failed'), gallery_journey.FAILED),
        (('offline', 'failed'), gallery_journey.FAILED),
        (('offline', 'online'), gallery_journey.ATTENTION),
        (('offline', 'not_sent'), gallery_journey.ATTENTION),
        (('uploading', 'online'), gallery_journey.ACTIVE),
        (('pending', 'online'), gallery_journey.ACTIVE),
        (('not_sent', 'not_sent'), gallery_journey.TODO),
    ])
    def test_file_hosts_tick_only_when_every_sent_host_checked(self, make_journey, states, kind):
        rows = [make_row(f'host{i}', s, progress=(1, 2) if s == 'uploading' else None)
                for i, s in enumerate(states)]
        j = make_journey(rows=rows)
        assert j.step_state("File hosts") == kind
        assert "good" not in j.step_text("File hosts").lower()

    def test_file_hosts_fields(self, make_journey):
        j = make_journey(rows=[
            make_row('a', 'online', file_size=100 * MIB, part_count=2),
            make_row('b', 'offline', file_size=398 * MIB, part_count=3),
            make_row('c', 'not_sent', download_url='', file_size=None, sent_ts=None, checked_ts=None)])
        assert j.archive_size_label.text() == "Archive size:" and j.parts_label.text() == "Parts:"
        assert j.archive_size.text() == format_binary_size(398 * MIB, 2)
        assert j.parts.text() == "3"
        assert j.archive_size.isVisibleTo(j) and j.parts.isVisibleTo(j)
        assert "Archive size:" in j.step_text("File hosts") and "Parts:" in j.step_text("File hosts")

    def test_file_hosts_fields_hidden_when_nothing_was_sent(self, make_journey):
        j = make_journey(rows=[make_row('c', 'not_sent', download_url='', file_size=None, sent_ts=None,
                                        checked_ts=None)])
        for widget in (j.archive_size_label, j.archive_size, j.parts_label, j.parts):
            assert not widget.isVisibleTo(j)
        assert "Archive size:" not in j.step_text("File hosts")

    def test_the_step_header_is_the_name(self, make_journey):
        j = make_journey(rows=[make_row('a', 'online', file_size=100 * MIB)])
        assert j.step_widget("File hosts").title_label.text() == "File hosts"

    def test_no_row_uses_eye_fallback(self, make_journey, real_icons):
        from src.core.file_host_config import get_config_manager
        from src.core.host_registry import get_display_name
        fallback = real_icons.get_icon('action_view')
        ids = get_config_manager().get_all_host_ids()
        assert ids
        j = make_journey(rows=[make_row(h, 'online', display_name=get_display_name(h)) for h in ids])
        for host_id in ids:
            row = j.host_row(host_id)
            assert row.name.value() == get_display_name(host_id)
            assert row.host_icon is None or row.host_icon.cacheKey() != fallback.cacheKey(), host_id
            has_file = os.path.exists(os.path.join(THEMES, '..', '..', 'hosts', 'logo', f'{host_id}-icon.png'))
            assert (row.host_icon is not None) == has_file, host_id
            assert row.icon_label.isVisibleTo(j) == has_file

    def test_a_host_without_an_icon_shows_its_name_alone(self, make_journey):
        j = make_journey(rows=[make_row('nosuchhost', 'online', display_name='NoSuchHost')])
        row = j.host_row('nosuchhost')
        assert row.host_icon is None and not row.icon_label.isVisibleTo(j)
        assert row.name.value() == "NoSuchHost"

    def test_filejoker_has_an_icon(self, make_journey):
        j = make_journey(rows=[make_row('filejoker', 'online')])
        assert j.host_row('filejoker').host_icon is not None


class TestHostRowFit:
    def test_a_narrow_column_scrolls_sideways_and_nothing_is_clipped_or_squeezed(self, make_journey, mw, item, qtbot):
        """In a column too narrow for the rows, the journey keeps its minimum width (the scroll area
        behind it scrolls sideways) and in every state each row's link keeps LINK_MIN_WIDTH and each
        button stays inside the journey."""
        from PyQt6.QtWidgets import QAbstractButton
        mw.add_worker('k2s', current_db_id=item.db_id)
        url = "https://files.example/" + "a1b2c3d4e5" * 12
        rows = [make_row(f'h{i}', state, download_url=url if state != 'not_sent' else '',
                         error="Server answered 503 for part 2 of 3" if state == 'failed' else '',
                         progress=(100, 400) if state == 'uploading' else None)
                for i, state in enumerate(('not_sent', 'pending', 'uploading', 'online', 'offline', 'failed',
                                           'done_unchecked'))]
        j = make_journey(rows=rows, forum_posts=[forum_post()], destinations=_destinations())
        scroll = QScrollArea()
        qtbot.addWidget(scroll)
        scroll.setWidgetResizable(True)
        scroll.setWidget(j)
        scroll.resize(340, 900)
        scroll.show()
        qtbot.waitExposed(scroll)
        qtbot.wait(100)
        needed = j.minimumSizeHint().width()
        assert needed > scroll.viewport().width()  # the rows don't fit 340 px
        assert j.width() == needed  # the journey doesn't shrink below it ...
        assert scroll.horizontalScrollBar().maximum() == needed - scroll.viewport().width()  # ... the body scrolls
        for row in list(j._rows.values()) + [j.image_host_row]:
            assert row.width() <= j.width()
            assert row.link.width() >= gallery_journey.LINK_MIN_WIDTH, row.host_id
            for b in [b for b in row.findChildren(QAbstractButton) if b.isVisibleTo(j)]:
                right = b.mapTo(j, b.rect().bottomRight()).x()
                assert right <= j.width(), f"{b.accessibleName() or b.text()!r} is clipped ({right} > {j.width()})"
        posts = j.step_widget("Forum").findChildren(gallery_journey._PostRow)
        assert posts
        for post in posts:
            assert post.link.width() >= gallery_journey.LINK_MIN_WIDTH
            assert post.width() <= j.width()
        scroll.takeWidget()  # the journey outlives the scroll area: the fixture shuts it down


class TestHostRowsOnTheMockupData:
    def test_row_texts_match_the_mockup_data(self, qtbot, mw, checker, mockup, configured_hosts):
        from src.gui.table_row_manager import format_timestamp_for_display
        item, snapshot = mockup
        mw.add_worker('gofile', current_db_id=item.db_id)
        j = mockup_journey(qtbot, mw, checker, mockup)
        j.set_host_progress('gofile', int(167.2 * MIB), int(398.1 * MIB), 6.1 * MIB)
        assert j.host_ids() == ['rapidgator', 'keep2share', 'filejoker', 'gofile', 'filedot']
        words = {h: j.host_row(h).status.text() for h in j.host_ids()}
        assert words == {'rapidgator': "Online", 'keep2share': "Offline", 'filejoker': "Failed",
                         'gofile': "Uploading 42%", 'filedot': "Online"}
        rg = j.host_row('rapidgator')
        assert rg.link.value() == "https://rapidgator.net/file/3f9c2a7e1b0d4e55"
        assert rg.sent.text() == format_timestamp_for_display(snapshot.host_rows[0].sent_ts)[0]
        assert icon_buttons(rg, j) == [('copy', "Copy Link"), ('more', "More")]
        k2s = j.host_row('keep2share')
        assert k2s.labelled_buttons() == ["Reupload"] and k2s.link.font().strikeOut()
        assert icon_buttons(k2s, j) == [('copy', "Copy Link"), ('more', "More")]
        fj = j.host_row('filejoker')
        assert fj.labelled_buttons() == ["Retry"]
        assert fj.error_text.value() == "Error: Login captcha not answered"
        go = j.host_row('gofile')
        assert icon_buttons(go, j) == [('close', "Cancel Upload")]
        assert go.progress_bar.value() == 42
        assert j.step_state("File hosts") == gallery_journey.FAILED
        j.shutdown()


class TestSwitchedOffTooltip:
    def test_disabled_button_of_a_switched_off_host_points_to_send(self, make_journey, mw):
        j = make_journey(rows=[make_row('k2s', 'failed', download_url=''),
                               make_row('filejoker', 'offline'), make_row('rapidgator', 'not_sent')],
                         enabled_host_ids=['rapidgator'])
        for host, label in (('k2s', "Retry"), ('filejoker', "Reupload")):
            button = j.host_row(host).button(label)
            assert not button.isEnabled()
            name = j.host_row(host).data.display_name
            assert button.toolTip() == f"{name} is switched off: use “Send to Another Host”"
        # Switched on but not running: the old reason
        assert j.host_row('rapidgator').button("Upload").toolTip() == "Rapidgator isn't running"

    def test_the_tooltip_follows_the_worker_coming_up(self, make_journey, mw):
        j = make_journey(rows=[make_row('k2s', 'failed', download_url='')], enabled_host_ids=['rapidgator'])
        mw.add_worker('k2s')
        j._apply_enablement()
        button = j.host_row('k2s').button("Retry")
        assert button.isEnabled() and button.toolTip() == ""


class TestWindowStillBuilds:
    def test_window_still_builds(self, qtbot, mw, checker, mockup, configured_hosts):
        j = mockup_journey(qtbot, mw, checker, mockup)
        item, snapshot = mockup
        j.refresh(item, snapshot)  # again: no error
        assert j.host_ids()
        for host_id in j.host_ids():
            assert j.host_row(host_id).status.text() != ""
        assert j.send_button is not None
        assert j.step_widget("File hosts").button_row.indexOf(j.send_button) >= 0
        j.shutdown()
