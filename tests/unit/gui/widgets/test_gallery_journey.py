#!/usr/bin/env python3
"""
pytest-qt tests for GalleryJourney (the Properties window's Overview right column)
and run_fix (the one place an attention fix becomes an action).

Nothing here uploads, checks a link or logs in: the main window's collaborators
are spec'd mocks and the link checker is a fake with the real method signatures.
"""

import math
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
from src.utils.format_utils import format_binary_size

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
        self.start_single_item = Mock()
        self.copy_bbcode_to_clipboard = Mock()
        self.regenerate_bbcode_for_gallery = Mock()
        self.view_bbcode_files = Mock()
        self.update_forum_post_from_ui = Mock()
        self.open_forum_composer = Mock()
        self.status = Mock()  # what the journey's status_message signal reaches (the window shows it)
        self.status_bar = Mock()  # the shared controller's own messages (file_host_controller)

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
            assert 'hostState' in text


class TestHostRows:
    @pytest.mark.parametrize("state, expected", [
        ('not_sent', ["Upload"]),
        ('failed', ["Retry"]),
        ('offline', ["Reupload"]),
        ('online', []),
        ('uploading', []),
        ('done_unchecked', []),
        ('pending', []),
    ])
    def test_one_labelled_button_per_host_state(self, make_journey, mw, state, expected):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state=state, progress=(1, 2) if state == 'uploading' else None)])
        assert j.host_row('k2s').labelled_buttons() == expected

    @pytest.mark.parametrize("state, label", [
        ('not_sent', "Upload"), ('failed', "Retry"), ('offline', "Reupload")])
    def test_button_calls_existing_queue_path(self, make_journey, mw, item, state, label):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state=state)])
        j.host_row('k2s').button(label).click()
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'k2s', 'Keep2Share', quiet=True)
        mw.status.assert_called_once_with("Queued upload to Keep2Share.")

    def test_reupload_calls_existing_path(self, make_journey, mw, item):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Reupload').trigger()
        mw.file_host_controller._queue_file_host_upload.assert_called_once_with(
            item.path, 'k2s', 'Keep2Share', quiet=True)
        mw.status.assert_called_once_with("Queued upload to Keep2Share.")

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

    def test_full_download_url_shown(self, make_journey):
        urls = "https://k2s.example/file/a\nhttps://k2s.example/file/b\nhttps://k2s.example/file/c"
        j = make_journey(rows=[make_row(download_url=urls, part_count=3)])
        assert j.host_row('k2s').link_label.value() == urls

    def test_offline_link_struck_through(self, make_journey):
        j = make_journey(rows=[make_row(state='offline')])
        assert j.host_row('k2s').link_label.font().strikeOut()

    def test_online_link_not_struck_through(self, make_journey):
        j = make_journey(rows=[make_row(state='online')])
        assert not j.host_row('k2s').link_label.font().strikeOut()

    def test_failed_row_shows_the_whole_reason(self, make_journey):
        reason = "Upload failed: server answered 503 for part 2 of 3, giving up after 3 tries"
        j = make_journey(rows=[make_row(state='failed', error=reason)])
        assert j.host_row('k2s').status_label.value().endswith(f" · {reason}")

    def test_copy_link_copies_every_part(self, make_journey, qtbot):
        urls = "https://k2s.example/file/a\nhttps://k2s.example/file/b"
        j = make_journey(rows=[make_row(download_url=urls, part_count=2)])
        with patch.object(gallery_journey, 'QApplication') as app:
            j.host_row('k2s').copy_button.click()
        app.clipboard.return_value.setText.assert_called_once_with(urls)

    def test_open_link_opens_the_first_part(self, make_journey):
        urls = "https://k2s.example/file/a\nhttps://k2s.example/file/b"
        j = make_journey(rows=[make_row(download_url=urls, part_count=2)])
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            j.host_row('k2s').action('Open link').trigger()
        assert desktop.openUrl.call_args[0][0].toString() == "https://k2s.example/file/a"

    def test_menu_holds_the_rest(self, make_journey):
        j = make_journey(rows=[make_row(state='online')])
        row = j.host_row('k2s')
        for name in ("Check now", "Reupload", "Copy link", "Open link"):
            assert row.action(name).isVisible() is True
        assert row.action("Show error").isVisible() is False
        assert row.action("Reupload").isVisible() is True

    def test_offline_menu_does_not_repeat_the_button(self, make_journey):
        j = make_journey(rows=[make_row(state='offline')])
        assert j.host_row('k2s').action("Reupload").isVisible() is False

    def test_show_error_opens_the_whole_text(self, make_journey):
        reason = "A long reason " * 20
        j = make_journey(rows=[make_row(state='failed', error=reason)])
        with patch.object(gallery_journey, 'QMessageBox') as box:
            j.host_row('k2s').action('Show error').trigger()
        box.return_value.setText.assert_called_with(reason)

    def test_status_word_uses_status_colours(self, make_journey):
        from src.gui.theme_manager import get_online_status_colors
        colors = get_online_status_colors()
        j = make_journey(rows=[make_row('k2s', 'online'), make_row('filejoker', 'offline')])
        assert colors['online'].name() in j.host_row('k2s').status_label.text()
        assert colors['offline'].name() in j.host_row('filejoker').status_label.text()

    def test_progress_ticks_read_no_theme_setting(self, make_journey):
        """The status colours are read once per refresh, not at each render: a live progress tick
        asks the settings nothing."""
        from src.gui import theme_manager
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(1, 10))])
        with patch.object(theme_manager, 'is_dark_mode', side_effect=AssertionError("read")) as reads:
            for done in range(2, 6):
                j.set_host_progress('k2s', done, 10, 1024.0)
        reads.assert_not_called()
        assert "Uploading 50%" in j.host_row('k2s').status_label.value()

    def test_a_theme_switch_shows_at_the_next_refresh(self, make_journey, item):
        from src.gui import theme_manager
        rows = [make_row('k2s', 'online')]
        j = make_journey(rows=rows)
        dark = theme_manager.get_online_status_colors(True)['online'].name()
        light = theme_manager.get_online_status_colors(False)['online'].name()
        with patch.object(theme_manager, 'is_dark_mode', return_value=True):
            j.refresh(item, make_snapshot(item, rows))
        assert dark in j.host_row('k2s').status_label.text()
        assert j.step_widget("File hosts").circle.color().name() == dark
        with patch.object(theme_manager, 'is_dark_mode', return_value=False):
            j.refresh(item, make_snapshot(item, rows))
        assert light in j.host_row('k2s').status_label.text()
        assert j.step_widget("File hosts").circle.color().name() == light

    def test_times_shown_in_full(self, make_journey):
        from src.utils.format_utils import format_day_time, format_time_ago
        j = make_journey(rows=[make_row(sent_ts=1_700_000_000, checked_ts=1_700_003_600)])
        text = j.host_row('k2s').status_label.value()
        assert f"sent {format_day_time(1_700_000_000)}" in text
        assert f"checked {format_time_ago(1_700_003_600)}" in text

    def test_never_checked_since_the_upload_says_so(self, make_journey):
        j = make_journey(rows=[make_row(state='done_unchecked', sent_ts=1_700_000_000, checked_ts=None)])
        assert "● Sent" in j.host_row('k2s').status_label.text()
        assert j.host_row('k2s').status_label.value().endswith(" · not checked yet")

    def test_unknown_check_after_the_upload_says_checked_result_unknown(self, make_journey):
        from src.utils.format_utils import format_day_time, format_time_ago
        j = make_journey(rows=[make_row(state='done_unchecked', sent_ts=1_700_000_000,
                                        checked_ts=1_700_003_600, check_unknown=True)])
        row = j.host_row('k2s')
        assert "● Sent" in row.status_label.text()
        assert row.status_label.value() == (f"● Sent · sent {format_day_time(1_700_000_000)}"
                                            f" · checked {format_time_ago(1_700_003_600)}, result unknown")

    def test_rows_follow_the_snapshot(self, make_journey, item):
        j = make_journey(rows=[make_row('k2s'), make_row('filejoker')])
        assert set(j.host_ids()) == {'k2s', 'filejoker'}
        j.refresh(item, make_snapshot(item, [make_row('k2s')]))
        assert j.host_ids() == ['k2s']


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
        j.host_row('k2s').action('Check now').trigger()
        assert checker.calls == [(item.db_id, item.path, 'file', 'k2s')]

    def test_check_disabled_while_checker_busy(self, make_journey, checker):
        j = make_journey(rows=[make_row(state='online')])
        row = j.host_row('k2s')
        assert row.action('Check now').isEnabled()
        checker.busy = True
        checker.busy_changed.emit(True)
        assert not row.action('Check now').isEnabled()
        assert not j.image_check_button.isEnabled()
        checker.busy = False
        checker.busy_changed.emit(False)
        assert row.action('Check now').isEnabled()

    def test_check_not_offered_before_the_upload_finishes(self, make_journey):
        j = make_journey(rows=[make_row(state='uploading', progress=(1, 2))])
        assert not j.host_row('k2s').action('Check now').isVisible()

    def test_image_check_starts_an_image_check(self, make_journey, checker, item):
        j = make_journey()
        j.image_check_button.click()
        assert checker.calls == [(item.db_id, item.path, 'image', 'imx')]

    def test_image_check_disabled_without_imx_login(self, make_journey, checker):
        checker.imx_login = False
        j = make_journey()
        assert not j.image_check_button.isEnabled()
        assert "login" in j.image_check_button.toolTip()
        j.image_check_button.click()
        assert checker.calls == []

    def test_refused_check_gives_feedback_for_own_check_only(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        # A check somebody else started: no message
        checker.refused.emit(item.path, 'k2s', 'nothing')
        mw.status.assert_not_called()
        # Ours
        j.host_row('k2s').action('Check now').trigger()
        checker.refused.emit(item.path, 'k2s', 'nothing')
        mw.status.assert_called_once_with("Nothing to check for Keep2Share yet.")

    def test_unfinished_check_says_it_could_not_be_checked(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check now').trigger()
        checker.finished.emit(item.path, {'total_hosts': 0, 'total_galleries': 0, 'elapsed': 0})
        mw.status.assert_called_once_with("Keep2Share couldn't be checked.")

    def test_finished_check_with_results_stays_quiet(self, make_journey, mw, checker, item):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check now').trigger()
        checker.finished.emit(item.path, {'total_hosts': 1, 'total_galleries': 1, 'elapsed': 3})
        mw.status.assert_not_called()

    def test_busy_refusal_says_so(self, make_journey, mw, checker):
        checker.result = 'busy'
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check now').trigger()
        mw.status.assert_called_once_with("A link check is already running.")

    def test_another_gallerys_result_is_ignored(self, make_journey, mw, checker):
        j = make_journey(rows=[make_row(state='online')])
        j.host_row('k2s').action('Check now').trigger()
        checker.finished.emit(os.path.join(os.sep, 'galleries', 'other'),
                              {'total_hosts': 0, 'total_galleries': 0, 'elapsed': 0})
        mw.status.assert_not_called()


class TestProgressAndFocus:
    def test_host_progress_updates_only_that_row(self, make_journey, mw):
        for host in ('k2s', 'filejoker'):
            mw.add_worker(host)
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 1000)),
                               make_row('filejoker', 'uploading', progress=(0, 1000))])
        before = j.host_row('filejoker').progress_text()
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        assert j.host_row('k2s').progress_bar.value() == 50
        assert "● Uploading 50%" in j.host_row('k2s').status_label.text()  # the percent is in the status
        assert "2.0 KiB/s" in j.host_row('k2s').progress_text()
        assert j.host_row('filejoker').progress_bar.value() == 0
        assert j.host_row('filejoker').progress_text() == before

    def test_host_progress_for_an_unknown_host_is_ignored(self, make_journey):
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 10))])
        j.set_host_progress('nope', 1, 2, 3.0)  # must not raise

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


class TestImageHostStep:
    def test_before_upload_says_not_uploaded_yet(self, make_journey):
        it = make_item(status='ready', uploaded_images=0, gallery_url='', gallery_id='')
        j = make_journey(it)
        assert "● not uploaded yet" in j.image_host_row.status_label.text()
        assert j.step_state("Image host") == 'todo'

    def test_shows_online_count_gallery_id_and_check_time(self, make_journey):
        images = [(f"{i}.jpg", {'image_url': f"https://i/{i}", 'thumb_url': f"https://t/{i}"})
                  for i in range(4)]
        scan = {'checked_ts': int(time.time()) - 3 * 86400 - 60, 'status': 'online', 'online_count': 4,
                'total_count': 4}
        it = make_item(finished_time=1_600_000_000.0)
        j = make_journey(it, images=images, image_scan=scan)
        row = j.image_host_row
        assert "● 4/4 online" in row.status_label.text()
        assert row.status_label.value() == "● 4/4 online · gallery 7xk2Pq · checked 3 d ago"
        assert j.step_state("Image host") == 'done'

    def test_offline_images_need_attention(self, make_journey):
        images = [("a.jpg", {'image_url': "https://i/a", 'thumb_url': "https://t/a"}),
                  ("b.jpg", {'image_url': "https://i/b", 'thumb_url': "https://t/b"})]
        scan = {'checked_ts': 1_700_000_000, 'status': 'partial', 'online_count': 1, 'total_count': 2,
                'offline_urls': ["https://i/b"]}
        j = make_journey(make_item(finished_time=1_600_000_000.0), images=images, image_scan=scan)
        assert "● 1/2 offline" in j.image_host_row.status_label.text()
        assert j.step_state("Image host") == 'attention'

    def test_unchecked_images_are_not_called_online(self, make_journey):
        images = [("a.jpg", {'image_url': "https://i/a", 'thumb_url': "https://t/a"})]
        j = make_journey(images=images, image_scan=None)
        text = j.step_text("Image host")
        assert "online" not in text.lower().replace("not checked", "")
        assert "not checked" in text.lower()

    def test_open_gallery_uses_the_menu_target(self, make_journey, mw, item):
        j = make_journey()
        j.open_gallery_button.click()
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'open_gallery_links_via_menu', [item.path])

    def test_copy_gallery_link(self, make_journey, item):
        j = make_journey()
        with patch.object(gallery_journey, 'QApplication') as app:
            j.copy_gallery_button.click()
        app.clipboard.return_value.setText.assert_called_once_with(item.gallery_url)

    def test_logo_comes_from_the_icon_manager(self, qtbot, mw, checker, item):
        from PyQt6.QtWidgets import QLabel
        icons = Mock()
        icons.make_image_host_logo_label.return_value = QLabel("LOGO")
        icons.make_file_host_logo_label.return_value = QLabel("FLOGO")
        with patch.object(gallery_journey, 'get_icon_manager', return_value=icons), \
                patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, make_snapshot(item, [make_row('k2s')]))
        icons.make_image_host_logo_label.assert_called()
        icons.make_file_host_logo_label.assert_called()
        j.shutdown()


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
            qtbot.waitUntil(lambda: "could not be read" in j.preview_label.value(), timeout=3000)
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
                       fresh.open_gallery_button, fresh.copy_gallery_button, fresh.image_check_button,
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


class TestLongLinks:
    def test_long_url_wraps_and_is_shown_in_full(self, make_journey, qtbot):
        url = "https://files.example/" + "a1b2c3d4e5" * 20  # 200+ characters, no spaces
        j = make_journey(rows=[make_row(download_url=url)])
        j.resize(360, 500)
        j.show()
        qtbot.waitExposed(j)
        row = j.host_row('k2s')
        assert row.link_label.value() == url
        assert row.link_label.toPlainText() == url
        qtbot.wait(100)  # let the layout settle after the first show
        assert row.link_label.height() > 40  # wrapped onto several lines
        assert row.width() <= j.width()
        assert row.link_label.width() <= j.width()

    def test_long_error_wraps_too(self, make_journey, qtbot):
        reason = "x" * 300
        j = make_journey(rows=[make_row(state='failed', error=reason)])
        j.resize(340, 500)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(100)
        status = j.host_row('k2s').status_label
        assert status.toPlainText().endswith(f" · {reason}")
        assert status.height() > 40  # wrapped onto several lines
        assert j.host_row('k2s').width() <= j.width()


class TestProgressSurvivesRefresh:
    def test_refresh_keeps_the_live_speed(self, make_journey, mw, item):
        mw.add_worker('k2s', current_db_id=item.db_id)
        row = make_row('k2s', 'uploading', progress=(0, 1000))
        j = make_journey(rows=[row])
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        j.refresh(item, make_snapshot(item, [row]))
        text = j.host_row('k2s').progress_text()
        assert "2.0 KiB/s" in text
        assert j.host_row('k2s').progress_bar.value() == 50

    def test_leaving_uploading_forgets_the_live_progress(self, make_journey, mw, item):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 1000))])
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        j.refresh(item, make_snapshot(item, [make_row('k2s', 'online')]))
        j.refresh(item, make_snapshot(item, [make_row('k2s', 'uploading', progress=(0, 1000))]))
        assert "KiB/s" not in j.host_row('k2s').progress_text()


class TestQueueOutcome:
    def test_status_says_queued_only_when_the_controller_queued(self, make_journey, mw, item):
        mw.add_worker('k2s')
        mw.file_host_controller._queue_file_host_upload.return_value = False
        j = make_journey(rows=[make_row(state='not_sent')])
        j.host_row('k2s').button("Upload").click()
        mw.status.assert_called_once_with("Couldn't queue an upload to Keep2Share.")

    def test_status_says_queued_when_it_queued(self, make_journey, mw):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row(state='not_sent')])
        j.host_row('k2s').button("Upload").click()
        mw.status.assert_called_once_with("Queued upload to Keep2Share.")


class TestLiveProgressOnlyWhileUploading:
    def test_progress_for_a_row_that_is_not_uploading_is_not_kept(self, make_journey, mw, item):
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row('k2s', 'online')])
        j.set_host_progress('k2s', 900, 1000, 4096.0)  # a late signal from an earlier upload
        j.refresh(item, make_snapshot(item, [make_row('k2s', 'uploading', progress=(0, 1000))]))
        row = j.host_row('k2s')
        assert row.progress_bar.value() == 0
        assert "KiB/s" not in row.progress_text()

    def test_progress_while_uploading_is_still_kept(self, make_journey, mw, item):
        mw.add_worker('k2s')
        row = make_row('k2s', 'uploading', progress=(0, 1000))
        j = make_journey(rows=[row])
        j.set_host_progress('k2s', 500, 1000, 2048.0)
        j.refresh(item, make_snapshot(item, [row]))
        assert "2.0" + chr(160) + "KiB/s" in j.host_row('k2s').progress_text()


class TestRowFitsNarrowColumn:
    @pytest.mark.parametrize("state", ['not_sent', 'pending', 'uploading', 'online', 'offline', 'failed',
                                       'done_unchecked'])
    def test_every_state_fits_a_narrow_column_with_nothing_clipped(self, make_journey, mw, item, qtbot,
                                                                   state):
        """The text wraps instead of widening the window: at the journey's own minimum width (set by the
        widest step's buttons; a narrower window scrolls sideways) nothing in the row is clipped."""
        from PyQt6.QtWidgets import QAbstractButton
        mw.add_worker('k2s', current_db_id=item.db_id)
        url = "https://files.example/" + "a1b2c3d4e5" * 12
        row = make_row('k2s', state, download_url=url if state != 'not_sent' else '',
                       error="Server answered 503 for part 2 of 3" if state == 'failed' else '',
                       progress=(100, 400) if state == 'uploading' else None)
        j = make_journey(rows=[row])
        j.resize(340, 700)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(100)
        host = j.host_row('k2s')
        if j.minimumSizeHint().width() > j.width():
            j.resize(j.minimumSizeHint().width(), 700)
            qtbot.wait(50)
        assert host.width() <= j.width()
        buttons = [b for b in host.findChildren(QAbstractButton) if b.isVisibleTo(j)]
        assert buttons
        for b in buttons:
            right = b.mapTo(j, b.rect().bottomRight()).x()
            assert right <= j.width(), f"{b.text()!r} is clipped ({right} > {j.width()})"


# ------------------------------------------------------------ the mockup's frame

MIB = 1024 * 1024


def visible_tool_buttons(widget, ancestor):
    from PyQt6.QtWidgets import QToolButton
    return [(b.text(), b.toolTip()) for b in widget.findChildren(QToolButton) if b.isVisibleTo(ancestor)]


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
        assert states == ['done', 'done', 'attention', 'todo', 'attention']
        glyphs = [j.step_widget(n).circle.glyph for n in j.step_names()]
        assert glyphs == ["✓", "✓", "!", "4", "!"]
        colors = get_online_status_colors()
        assert j.step_widget("Images").circle.color().name() == colors['online'].name()
        assert j.step_widget("File hosts").circle.color().name() == colors['partial'].name()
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


class TestImageHostRow:
    def test_image_host_row_mockup(self, qtbot, mw, checker, mockup):
        from PyQt6.QtWidgets import QLabel
        from src.gui.theme_manager import get_online_status_colors
        item, snapshot = mockup
        icons = Mock()
        icons.make_image_host_logo_label.side_effect = lambda *a, **k: QLabel()
        icons.make_file_host_logo_label.side_effect = lambda *a, **k: QLabel()
        with patch.object(gallery_journey, 'get_icon_manager', return_value=icons), \
                patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, snapshot)
        icons.make_image_host_logo_label.assert_called_with('imx', 17)
        row = j.image_host_row
        assert "● 87/87 online" in row.status_label.text()
        assert get_online_status_colors()['online'].name() in row.status_label.text()
        assert row.status_label.value() == "● 87/87 online · gallery 7xk2Pq · checked 2 h ago"
        assert "Renamed" not in j.step_text("Image host")
        assert visible_tool_buttons(row, j) == [
            ("↗", "Open gallery"), ("⧉", "Copy link"), ("⟳", "Check now")]
        assert row.labelled_buttons() == []
        assert not row.link_label.isVisibleTo(j)
        j.shutdown()

    def test_image_host_row_offline_and_unchecked(self, make_journey):
        from src.gui.theme_manager import get_online_status_colors
        images = [(f"{i}.jpg", {'image_url': f"https://i/{i}", 'thumb_url': f"https://t/{i}"})
                  for i in range(87)]
        scan = {'checked_ts': int(time.time()) - 600, 'status': 'partial', 'online_count': 84,
                'total_count': 87, 'offline_urls': ["https://i/1", "https://i/2", "https://i/3"]}
        j = make_journey(make_item(finished_time=1_600_000_000.0), images=images, image_scan=scan)
        text = j.image_host_row.status_label.text()
        assert "● 3/87 offline" in text
        assert get_online_status_colors()['offline'].name() in text
        assert j.image_host_row.status_label.value() == "● 3/87 offline · gallery 7xk2Pq · checked 10 min ago"

        j2 = make_journey(images=images, image_scan=None)
        text = j2.image_host_row.status_label.text()
        assert "● not checked" in text
        assert "color" not in text  # text.secondary: the label's own colour, from the theme QSS

    @pytest.mark.parametrize("status, kind", [('uploading', 'active'), ('upload_failed', 'todo'),
                                              ('paused', 'todo')])
    def test_image_host_circle_part_way(self, make_journey, status, kind):
        """Some images are up: in progress while uploading, not while the upload has stopped."""
        j = make_journey(make_item(status=status, uploaded_images=41, finished_time=None))
        assert j.step_widget("Image host").state == kind

    def test_image_host_row_is_a_host_row(self, make_journey):
        """The Image host step reuses the file hosts' row: the same class, without the ⋯ menu."""
        from src.gui.widgets.gallery_journey import _HostRow
        j = make_journey()
        assert isinstance(j.image_host_row, _HostRow)
        assert j.image_host_row.more_button.isHidden()
        assert j.image_check_button is j.image_host_row.check_button
        assert j.open_gallery_button is j.image_host_row.open_button
        assert j.copy_gallery_button is j.image_host_row.copy_button


class TestHostRowLayout:
    def test_columns_padding_and_bar(self, make_journey, mw, item, qtbot):
        mw.add_worker('k2s', current_db_id=item.db_id)
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(100, 400))])
        j.resize(600, 900)
        j.show()
        qtbot.waitExposed(j)
        row = j.host_row('k2s')
        layout = row.layout()
        assert layout.spacing() == 10
        margins = layout.contentsMargins()
        assert (margins.top(), margins.bottom(), margins.left(), margins.right()) == (5, 5, 0, 0)
        assert row.logo_column.width() == 118
        assert row.progress_bar.isVisibleTo(j)
        assert type(row.progress_bar) is QProgressBar and row.progress_bar.width() == 230  # the theme's bar

    def test_host_row_text_never_wraps_per_word(self, make_journey, mw, qtbot):
        """The status and details wrap as one sentence across the text column, not a word a line.

        The test platform has no fonts (its stand-in is about twice Segoe UI's width), so the
        two-line limit at the mockup's sizes is checked in the render; here the column takes the
        row's free width and the sentence wraps only where the width runs out.
        """
        mw.add_worker('filejoker')
        mw.add_worker('k2s')
        j = make_journey(rows=[
            make_row('filejoker', 'failed', error="Login captcha not answered", download_url='',
                     sent_ts=None),
            make_row('k2s', 'online'),
        ])
        j.resize(600, 900)  # the right column's width in the mockup's window
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(50)
        for host in ('filejoker', 'k2s'):
            label = j.host_row(host).status_label
            assert label.width() > 250, host  # the text column takes the row's free width
            text = label.toPlainText()
            assert text.startswith("● ") and " · " in text  # status and details: one sentence
            lines = label.document().firstBlock().layout().lineCount()
            one_line = label.fontMetrics().horizontalAdvance(text)
            assert lines <= math.ceil(one_line / label.width()) + 1, (host, lines)
            assert lines < len(text.split()) // 2, (host, lines)

    def test_error_goes_into_the_details_line(self, make_journey):
        j = make_journey(rows=[make_row('filejoker', 'failed', error="Login captcha not answered",
                                        download_url='')])
        row = j.host_row('filejoker')
        assert row.status_label.value().endswith(" · Login captcha not answered")
        assert row.status_label.isVisibleTo(j)

    def test_link_is_the_second_line(self, make_journey):
        j = make_journey(rows=[make_row('k2s', 'online')])
        row = j.host_row('k2s')
        column = row.status_label.parentWidget()
        assert row.link_label.parentWidget() is column
        assert column.layout().indexOf(row.link_label) == column.layout().indexOf(row.status_label) + 1


class TestIconButtons:
    def test_icon_button_has_an_accessible_name(self):
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button("⧉", "Copy link").accessibleName() == "Copy link"

    @pytest.mark.parametrize("glyph, font", [("⋯", 'math'), ("✕", 'symbol'), ("⧉", 'math'),
                                             ("⟳", 'math'), ("↻", 'math'), ("⤢", 'math'), ("↗", None)])
    def test_glyphs_use_the_mockups_font(self, glyph, font):
        """The mockup's browser draws these from Segoe UI Symbol or Cambria Math: its ⋯ has 2 x 2 dots."""
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button(glyph, "x").property('glyphFont') == font

    def test_glyph_font_rules_exist_in_both_themes(self):
        for name in ('light.qss', 'dark.qss'):
            with open(os.path.join(THEMES, name), encoding='utf-8') as f:
                text = f.read()
            assert '[glyphFont="symbol"]' in text and 'Segoe UI Symbol' in text
            assert '[glyphFont="math"]' in text and 'Cambria Math' in text

    def test_journey_uses_the_shared_icon_button(self, make_journey):
        from PyQt6.QtWidgets import QToolButton
        assert not hasattr(gallery_journey, '_tool_button')
        j = make_journey(rows=[make_row('k2s', 'online')], forum_posts=[
            dict(id=11, forum_fk=3, kind='thread', target_id='9', status='posted',
                 posted_url='https://forum.example/t/9', posted_ts=1_700_000_000, last_error=None)])
        for button in j.findChildren(QToolButton):
            assert button.property('galleryStyle') == 'ic', button.text()
            assert button.accessibleName(), button.text()


class TestFixRound1:
    def test_row_details_follow_a_theme_switch(self, make_journey, qtbot):
        """The details carry no colour of their own: the label's QSS colour (text.secondary) shows."""
        from PyQt6.QtGui import QPalette
        from src.gui.theme_manager import get_online_status_colors
        j = make_journey(rows=[make_row('k2s', 'online')])
        j.show()
        qtbot.waitExposed(j)
        label = j.host_row('k2s').status_label
        assert label.text().count('color:') == 1  # only "● Online", in the online colour
        assert get_online_status_colors()['online'].name() in label.text()
        fragments = []
        it = label.document().firstBlock().begin()
        while not it.atEnd():
            fragments.append(it.fragment())
            it += 1
        details = [f for f in fragments if 'sent' in f.text()]
        assert details and all(f.charFormat().foreground().style() == Qt.BrushStyle.NoBrush for f in details)
        for colour in ('#123456', '#654321'):  # one theme, then another
            j.setStyleSheet(f'QTextEdit[journeyRole="status"] {{ color: {colour}; }}')
            label.ensurePolished()
            assert label.palette().color(QPalette.ColorRole.Text).name() == colour

    def test_theme_gives_the_row_text_its_secondary_colour(self):
        for name in ('light', 'dark'):
            with open(os.path.join(THEMES, f'{name}.qss'), encoding='utf-8') as f:
                text = f.read()
            assert (f'QTextEdit[journeyRole="status"] {{ color: $colors.{name}.text.secondary;' in text)

    def test_step_text_has_no_hidden_copies(self, make_journey):
        j = make_journey(rows=[make_row('filejoker', 'failed', error="Login captcha not answered",
                                        download_url='')])
        assert j.step_text("File hosts").count("Login captcha not answered") == 1

    @pytest.mark.parametrize("glyph, nudge", [("⧉", 'copy'), ("↗", None), ("⋯", None)])
    def test_off_centre_glyphs_are_nudged(self, glyph, nudge):
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button(glyph, "x").property('glyphNudge') == nudge

    def test_image_host_arrow_is_nudged(self, make_journey):
        """The mockup sets the Image host's ↗ left of centre and 2 px up."""
        j = make_journey()
        assert j.open_gallery_button.property('glyphNudge') == 'arrow'

    def test_nudge_rules_exist_in_both_themes(self):
        for name in ('light.qss', 'dark.qss'):
            with open(os.path.join(THEMES, name), encoding='utf-8') as f:
                text = f.read()
            assert '[glyphNudge="arrow"]' in text and '[glyphNudge="copy"]' in text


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
    from PyQt6.QtWidgets import QLabel
    item, snapshot = mockup
    icons = Mock()
    icons.make_image_host_logo_label.side_effect = lambda *a, **k: QLabel()
    icons.make_file_host_logo_label.side_effect = lambda *a, **k: QLabel()
    with patch.object(gallery_journey, 'get_icon_manager', return_value=icons), \
            patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
            patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
        j = GalleryJourney(mw, item.path)
        qtbot.addWidget(j)
        j.refresh(item, snapshot)
    return j


def status_span(word, key):
    from src.gui.theme_manager import get_online_status_colors
    return f'<span style="color:{get_online_status_colors()[key].name()}">● {word}</span>'


def line_count(label):
    block = label.document().firstBlock()
    count = 0
    while block.isValid():
        count += block.layout().lineCount()
        block = block.next()
    return count


class TestFileHostsMockup:
    def test_send_link_sits_in_the_button_row(self, qtbot, mw, checker, mockup, configured_hosts):
        j = mockup_journey(qtbot, mw, checker, mockup)
        step = j.step_widget("File hosts")
        assert not hasattr(step, 'summary')
        assert j.send_link.text() == "+ Send to another host"
        assert j.send_link.property('galleryStyle') == 'link'
        assert step.button_row.indexOf(j.send_link) >= 0
        j.shutdown()

    def test_row_texts_match_mockup(self, qtbot, mw, checker, mockup, configured_hosts):
        from src.utils.format_utils import format_binary_rate
        mw.add_worker('gofile', current_db_id=mockup[0].db_id)
        j = mockup_journey(qtbot, mw, checker, mockup)
        j.set_host_progress('gofile', int(167.2 * MIB), int(398.1 * MIB), 6.1 * MIB)
        assert j.host_ids() == ['rapidgator', 'keep2share', 'filejoker', 'gofile', 'filedot']

        rg = j.host_row('rapidgator')
        assert rg.status_label.text().startswith(status_span("Online", 'online'))
        assert rg.status_label.value() == "● Online · sent 20 Nov 14:09 · checked 2 h ago"
        assert rg.link_label.value() == "https://rapidgator.net/file/3f9c2a7e1b0d4e55"
        assert rg.link_label.isVisibleTo(j) and not rg.link_label.font().strikeOut()
        assert visible_tool_buttons(rg, j) == [("⧉", "Copy link"), ("⋯", "More")]
        assert rg.labelled_buttons() == []

        k2s = j.host_row('keep2share')
        assert k2s.status_label.text().startswith(status_span("Offline", 'offline'))
        assert k2s.status_label.value() == "● Offline · sent 20 Nov 14:10 · found offline 23 Nov 09:11"
        assert k2s.link_label.value() == "https://k2s.cc/file/a81d93c0e2f47"
        assert k2s.link_label.font().strikeOut()
        assert k2s.property('hostState') == 'offline'  # the QSS draws its link in text.muted
        assert k2s.labelled_buttons() == ["Reupload"]
        assert k2s.action_button.property('galleryStyle') == 'bPrimary'
        assert visible_tool_buttons(k2s, j) == [("⋯", "More")]

        fj = j.host_row('filejoker')
        assert fj.status_label.text().startswith(status_span("Failed", 'offline'))
        assert fj.status_label.value() == "● Failed · 20 Nov 14:12 · Login captcha not answered"
        assert not fj.link_label.isVisibleTo(j)
        assert fj.labelled_buttons() == ["Retry"]
        assert fj.action_button.property('galleryStyle') == 'bPrimary'
        assert visible_tool_buttons(fj, j) == [("⋯", "More")]

        go = j.host_row('gofile')
        assert go.status_label.text().startswith(status_span("Uploading 42%", 'partial'))
        # R4: one unit when both sizes share it
        # The shown sentence (its no-break spaces read back as spaces)
        assert go.status_label.value() == ("● Uploading 42% · 167.2 of 398.1 MiB · "
                                           + format_binary_rate(6.1 * 1024, 1)).replace(" ", " ")
        assert go.progress_bar.isVisibleTo(j) and go.progress_bar.value() == 42
        assert go.progress_bar.maximumWidth() == 230
        assert visible_tool_buttons(go, j) == [("✕", "Cancel this upload")]
        assert go.labelled_buttons() == []

        fd = j.host_row('filedot')
        assert fd.status_label.value() == "● Online · sent 20 Nov 14:11 · checked 2 h ago"
        assert visible_tool_buttons(fd, j) == [("⧉", "Copy link"), ("⋯", "More")]
        j.shutdown()

    def test_link_rules_in_both_themes(self):
        for name in ('light', 'dark'):
            with open(os.path.join(THEMES, f'{name}.qss'), encoding='utf-8') as f:
                text = f.read()
            assert (f'QTextEdit[journeyRole="link"] {{ color: $colors.{name}.accent.primary; '
                    f'font-family: Consolas;') in text
            assert (f'QFrame[journeyRole="hostRow"][hostState="offline"] QTextEdit[journeyRole="link"] '
                    f'{{ color: $colors.{name}.text.muted; }}') in text

    def test_uploading_sizes_keep_both_units_when_they_differ(self, make_journey, mw, item):
        mw.add_worker('k2s', current_db_id=item.db_id)
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(0, 0))])
        j.set_host_progress('k2s', 512 * 1024, 2 * 1024 * MIB, 0)
        row = j.host_row('k2s')
        assert row.status_label.value() == ("● Uploading 0% · " + format_binary_size(512 * 1024, 1) + " of "
                                            + format_binary_size(2 * 1024 * MIB, 1)).replace(" ", " ")
        assert status_span("Uploading 0%", 'partial') in row.status_label.text()

    def test_sent_not_checked_row(self, make_journey):
        from src.utils.format_utils import format_day_time
        j = make_journey(rows=[make_row('k2s', 'done_unchecked', sent_ts=1_700_000_000, checked_ts=None)])
        row = j.host_row('k2s')
        text = row.status_label.text()
        assert text.startswith("● Sent") and "color" not in text  # text.secondary, from the QSS
        assert row.status_label.value() == f"● Sent · sent {format_day_time(1_700_000_000)} · not checked yet"
        assert row.link_label.isVisibleTo(j)
        assert visible_tool_buttons(row, j) == [("⧉", "Copy link"), ("⋯", "More")]

    def test_not_sent_row_is_compact_with_upload(self, make_journey, mw, qtbot):
        mw.add_worker('k2s')
        mw.add_worker('filejoker')
        mw.add_worker('rapidgator')
        j = make_journey(rows=[
            make_row('k2s', 'not_sent', sent_ts=None, checked_ts=None, download_url='', file_size=None),
            make_row('filejoker', 'failed', error="Login captcha not answered", download_url=''),
            make_row('rapidgator', 'online'),
        ])
        j.resize(666, 900)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(50)
        row = j.host_row('k2s')
        text = row.status_label.text()
        assert text == "● Not sent" and "color" not in text
        assert row.status_label.value() == "● Not sent"  # no details
        assert row.labelled_buttons() == ["Upload"]
        assert row.action_button.property('galleryStyle') == 'bPrimary'
        assert visible_tool_buttons(row, j) == []
        assert not row.link_label.isVisibleTo(j) and not row.progress_bar.isVisibleTo(j)
        assert line_count(row.status_label) == 1
        # One line: the row is its padding and the buttons' 24 px line box, shorter than a row with a link
        assert row.height() == 2 * 5 + 24
        assert row.height() < j.host_row('rapidgator').height()

    def test_queued_row_has_no_cancel(self, make_journey, mw, item):
        mw.add_worker('k2s', current_db_id=item.db_id)
        j = make_journey(rows=[make_row('k2s', 'pending', sent_ts=None, checked_ts=None, download_url='')])
        row = j.host_row('k2s')
        text = row.status_label.text()
        assert text.startswith("● Queued") and "color" not in text
        assert row.cancel_button.isHidden()
        assert row.labelled_buttons() == []
        assert not row.progress_bar.isVisibleTo(j)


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
        assert j.send_link.isVisibleTo(j)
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

    def test_send_link_hidden_when_all_on(self, make_journey, manager, configured_hosts):
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=list(CONFIGURED_HOSTS))
        assert j.send_to_another_host_hosts() == []
        assert not j.send_link.isVisibleTo(j)

    def test_send_link_hidden_while_the_enabled_hosts_are_unknown(self, make_journey, manager,
                                                                  configured_hosts):
        j = make_journey(rows=[make_row('rapidgator', 'online')])  # enabled_host_ids None
        assert j.send_to_another_host_hosts() == []
        assert not j.send_link.isVisibleTo(j)

    def test_send_link_hidden_without_a_worker_manager(self, make_journey, mw, configured_hosts):
        mw.file_host_manager = None
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        assert not j.send_link.isVisibleTo(j)

    def test_send_link_opens_the_menu(self, make_journey, manager, configured_hosts):
        j = make_journey(rows=[make_row('rapidgator', 'online')], enabled_host_ids=['rapidgator'])
        with patch.object(GalleryJourney, 'send_menu') as send_menu:
            j.send_link.linkActivated.emit(j.send_link.text())
        send_menu.return_value.exec.assert_called_once()


class TestFileHostsReviewFocus:
    def test_ten_hosts_rows_stay_short(self, qtbot, mw, checker, item):
        """10 enabled hosts at the 980 px window: each row is at most two lines; BBCode and Forum scroll into view.

        The test platform's font is wider than Segoe UI, so each line is checked against what its own
        font needs: a line that fits the column takes one line, and the row is no taller than its lines.
        """
        hosts = ['1fichier', 'fileboom', 'filedot', 'filejoker', 'filespace', 'gofile', 'katfile',
                 'keep2share', 'rapidgator', 'tezfiles']
        rows = [make_row(h, 'online', sent_ts=1_700_000_000, checked_ts=int(time.time()) - 7200,
                         download_url=f"https://{h}.example/file/9kq2m4tz")
                for h in hosts]
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(j)
            j.set_scroll_area(area)
            qtbot.addWidget(area)
            j.refresh(item, make_snapshot(item, rows))
            area.resize(666 + 20, 690)  # the right column of the 980 x 760 window, and a scroll bar
            area.show()
            qtbot.waitExposed(area)
            qtbot.wait(50)
            for h in hosts:
                row = j.host_row(h)
                lines = 0
                for label in (row.status_label, row.link_label):
                    needed = label.fontMetrics().horizontalAdvance(label.toPlainText())
                    count = line_count(label)
                    if needed < label.width():
                        assert count == 1, (h, label.toPlainText(), count)
                    lines += count
                assert row.height() <= 2 * 5 + max(lines * 15, 24) + 1, (h, row.height())
            assert area.verticalScrollBar().maximum() > 0
            for name in ("BBCode", "Forum"):
                step = j.step_widget(name)
                area.ensureWidgetVisible(step)
                qtbot.wait(10)
                top = step.mapTo(area.viewport(), step.rect().topLeft()).y()
                assert 0 <= top < area.viewport().height(), name
            j.shutdown()

    def test_long_split_link_wraps(self, make_journey, qtbot):
        part = "https://rapidgator.net/file/" + "3f9c2a7e1b0d4e55" * 7 + "/bbdrop_2496_Set_2.part{}.rar.html"
        urls = "\n".join(part.format(n) for n in (1, 2, 3))
        assert len(part.format(1)) >= 160
        j = make_journey(rows=[make_row('rapidgator', 'online', download_url=urls, part_count=3)])
        j.resize(666, 900)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(100)
        row = j.host_row('rapidgator')
        assert row.link_label.toPlainText() == urls  # every part, in full: nothing cut
        assert "…" not in row.link_label.toPlainText()
        assert line_count(row.link_label) > 3  # each 160-character link wraps
        assert row.link_label.height() >= line_count(row.link_label) * 15  # every line shown
        assert row.link_label.width() <= row.width() <= j.width()
        assert j.minimumSizeHint().width() <= j.width()  # the window doesn't grow wider


class TestRowButtonBoxes:
    """The mockup's .b.pr: semibold 12 px, laid out as the browser does (fractional advances), so
    Retry is 51 x 22 and Reupload 73 x 22 (the parked Task 7 finding: bold drew Retry 54 wide)."""

    def test_buttons_use_unhinted_advances(self, qapp):
        from PyQt6.QtGui import QFont
        from src.gui.widgets.gallery_style import styled_button
        for primary in (True, False):
            font = styled_button("Retry", primary=primary).font()
            assert font.hintingPreference() == QFont.HintingPreference.PreferVerticalHinting

    def test_primary_buttons_are_semibold_in_both_themes(self):
        for name in ('light', 'dark'):
            with open(os.path.join(THEMES, f'{name}.qss'), encoding='utf-8') as f:
                rule = next(line for line in f if 'QPushButton[galleryStyle="bPrimary"] {' in line)
            assert 'font-weight: 600;' in rule and 'padding: 2px 10px;' in rule

    def test_labelled_button_sits_at_the_top_of_its_line_box(self, make_journey, mw):
        """As the mockup's inline .b on the actions' baseline: 0..22 of the 24 px line box."""
        mw.add_worker('k2s')
        j = make_journey(rows=[make_row('k2s', 'failed', download_url='')])
        row = j.host_row('k2s')
        layout = row.action_button.parentWidget().layout()
        item = layout.itemAt(layout.indexOf(row.action_button))
        assert item.alignment() & Qt.AlignmentFlag.AlignTop

    def test_labelled_button_keeps_4_px_from_the_menu(self, make_journey, mw, qtbot):
        """The mockup draws Retry and Reupload 4 px from ⋯ (the icons are 2 px apart): right edge at card - 38."""
        mw.add_worker('k2s')
        mw.add_worker('filejoker')
        j = make_journey(rows=[make_row('k2s', 'offline'), make_row('filejoker', 'online')])
        j.resize(666, 900)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(20)
        row = j.host_row('k2s')
        assert row.more_button.geometry().left() - row.action_button.geometry().right() - 1 == 4
        # Without the button the actions are only the icons: no gap left over
        online = j.host_row('filejoker')
        actions = online.more_button.parentWidget()
        icons = [b for b in (online.copy_button, online.more_button) if b.isVisibleTo(j)]
        assert actions.sizeHint().width() == sum(b.width() for b in icons) + 2 * (len(icons) - 1)


class TestFileHostsCircle:
    """Every enabled host has a row now; one never sent to doesn't hold the step back (as the header's good of sent)."""

    @pytest.mark.parametrize("states, kind", [
        (('online', 'not_sent'), 'done'),
        (('done_unchecked', 'not_sent'), 'done'),
        (('offline', 'not_sent'), 'attention'),
        (('uploading', 'not_sent'), 'active'),
        (('pending', 'online'), 'active'),
        (('not_sent', 'not_sent'), 'todo'),
    ])
    def test_circle_counts_the_hosts_sent_to(self, make_journey, states, kind):
        rows = [make_row(f'host{i}', s, progress=(1, 2) if s == 'uploading' else None)
                for i, s in enumerate(states)]
        assert make_journey(rows=rows).step_widget("File hosts").state == kind


class TestSwitchedOffTooltip:
    def test_disabled_button_of_a_switched_off_host_points_to_send(self, make_journey, mw):
        j = make_journey(rows=[make_row('k2s', 'failed', download_url=''),
                               make_row('filejoker', 'offline'), make_row('rapidgator', 'not_sent')],
                         enabled_host_ids=['rapidgator'])
        for host, label in (('k2s', "Retry"), ('filejoker', "Reupload")):
            button = j.host_row(host).button(label)
            assert not button.isEnabled()
            name = j.host_row(host).data.display_name
            assert button.toolTip() == f"{name} is switched off: use “+ Send to another host”"
        # Switched on but not running: the old reason
        assert j.host_row('rapidgator').button("Upload").toolTip() == "Rapidgator isn't running"

    def test_the_tooltip_follows_the_worker_coming_up(self, make_journey, mw):
        j = make_journey(rows=[make_row('k2s', 'failed', download_url='')], enabled_host_ids=['rapidgator'])
        mw.add_worker('k2s')
        j._apply_enablement()
        button = j.host_row('k2s').button("Retry")
        assert button.isEnabled() and button.toolTip() == ""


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
        mw.status.assert_called_with("Upload started")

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


class TestWindowStillBuilds:
    def test_window_still_builds(self, qtbot, mw, checker, mockup, configured_hosts):
        j = mockup_journey(qtbot, mw, checker, mockup)
        item, snapshot = mockup
        j.refresh(item, snapshot)  # again: no error
        assert j.host_ids()
        for host_id in j.host_ids():
            assert j.host_row(host_id).status_label.value().startswith("●")  # old-style rows until Task 7
        assert j.send_link is not None
        assert j.step_widget("File hosts").button_row.indexOf(j.send_link) >= 0
        j.shutdown()
