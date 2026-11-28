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
from PyQt6.QtWidgets import QPushButton, QScrollArea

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
    return [b.text() for b in widget.findChildren(QPushButton) if not b.isHidden()]


class TestStructure:
    def test_step_order_and_names(self, make_journey):
        assert make_journey().step_names() == ["Images", "Image host", "File hosts", "BBCode", "Forum"]

    def test_theme_rules_exist_in_both_files(self):
        for name in ('light.qss', 'dark.qss'):
            with open(os.path.join(THEMES, name), encoding='utf-8') as f:
                text = f.read()
            assert '#galleryAttentionBar' in text
            assert '#galleryJourney' in text
            assert 'stepCard' in text
            assert 'journeyRole="circle"' in text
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
        assert dark in j.step_widget("File hosts").circle.styleSheet()
        with patch.object(theme_manager, 'is_dark_mode', return_value=False):
            j.refresh(item, make_snapshot(item, rows))
        assert light in j.host_row('k2s').status_label.text()
        assert light in j.step_widget("File hosts").circle.styleSheet()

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
        # The header is the mockup's: good of sent, then the archive
        assert j._steps["File hosts"].summary.text() == (
            "1 of 1 good · one archive, " + format_binary_size(398 * 1024 * 1024, 1))

    def test_header_counts_good_rows_and_shows_size(self, make_journey):
        rows = [make_row('k2s', 'online'), make_row('filejoker', 'offline'),
                make_row('rapidgator', 'done_unchecked')]
        j = make_journey(rows=rows)
        assert j._steps["File hosts"].summary.text() == (
            "2 of 3 good · one archive, " + format_binary_size(398 * 1024 * 1024, 1))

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
        assert "Rescan" in labelled(j.step_widget("Images"))
        j.step_button("Images", "Rescan").click()
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'rescan_additive_via_menu', [it.path])
        assert "Could not read folder" in j.step_text("Images")
        assert j.step_state("Images") == 'attention'

    def test_upload_failed_offers_retry(self, make_journey, mw):
        it = make_item(status='upload_failed', uploaded_images=10, error_message="Connection reset")
        j = make_journey(it)
        j.step_button("Images", "Retry").click()
        mw.context_menu_helper._delegate_to_main_window.assert_called_once_with(
            'retry_selected_via_menu', [it.path])

    def test_shows_uploaded_count_and_done_state(self, make_journey):
        j = make_journey()
        assert "87 of 87 uploaded" in j.step_text("Images")
        assert j.step_state("Images") == 'done'

    def test_set_progress_updates_count_during_upload(self, make_journey):
        it = make_item(status='uploading', uploaded_images=3, finished_time=None)
        j = make_journey(it)
        assert j.step_state("Images") == 'active'
        j.set_progress(40, 87)
        assert "40 of 87 uploaded" in j.step_text("Images")

    def test_see_files_emits(self, make_journey, qtbot):
        j = make_journey()
        with qtbot.waitSignal(j.show_files_requested):
            qtbot.mouseClick(j.see_files_link, Qt.MouseButton.LeftButton)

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
    def test_step_before_completion_says_after_upload(self, make_journey):
        it = make_item(status='uploading', finished_time=None)
        j = make_journey(it)
        assert "once the upload finishes" in j.step_text("BBCode")
        assert j.step_state("BBCode") == 'todo'
        assert labelled(j.step_widget("BBCode")) == []

    def test_completed_shows_template_and_preview_text(self, make_journey, qtbot):
        j = make_journey()
        assert "Default" in j.step_text("BBCode")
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
        j.step_button("BBCode", "Copy").click()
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
        from src.utils.format_utils import format_day_time
        dest = [{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9', 'kind': 'thread',
                 'target_name': 'Releases'}]
        j = make_journey(forum_posts=[self._post()], destinations=dest)
        text = j.step_text("Forum")
        assert "ExampleBoard › Releases" in text
        assert f"posted {format_day_time(1_700_000_000)}" in text
        assert j.step_state("Forum") == 'done'

    def test_stale_post_offers_update(self, make_journey, mw):
        j = make_journey(forum_posts=[self._post(status='stale')])
        assert "Update post" in labelled(j.step_widget("Forum"))
        j.step_button("Forum", "Update post").click()
        mw.update_forum_post_from_ui.assert_called_once_with(11)
        assert j.step_state("Forum") == 'attention'

    def test_open_post_opens_the_url(self, make_journey):
        j = make_journey(forum_posts=[self._post()])
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            j.forum_open_buttons()[0].click()
        assert desktop.openUrl.call_args[0][0].toString() == 'https://forum.example/t/9'

    def test_post_somewhere_else_opens_the_composer(self, make_journey, mw, item):
        j = make_journey(forum_posts=[self._post()])
        j.post_elsewhere_link.linkActivated.emit(j.post_elsewhere_link.text())
        mw.open_forum_composer.assert_called_once_with([item.db_id])

    def test_no_posts_shows_destinations_and_a_post_button(self, make_journey, mw, item):
        dest = [{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9', 'kind': 'thread',
                 'target_name': 'Releases'}]
        j = make_journey(destinations=dest)
        assert "ExampleBoard" in j.step_text("Forum")
        j.step_button("Forum", "Post").click()
        mw.open_forum_composer.assert_called_once_with([item.db_id])
        assert j.step_state("Forum") == 'todo'

    def test_post_not_offered_before_completion(self, make_journey):
        it = make_item(status='uploading', finished_time=None)
        j = make_journey(it)
        assert "Post" not in labelled(j.step_widget("Forum"))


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
        run_fix(mw, item, None, self._fix('gallery_failed', None, 'Retry upload'), True)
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

    def test_steps_say_loading(self, fresh):
        for name in fresh.step_names():
            assert "Loading" in fresh.step_text(name)
            assert "…" not in fresh.step_text(name)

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
        assert j.see_files_link.isVisibleTo(j)
        assert "Loading" not in j.step_text("Images")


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
        """Only the fixed parts set the minimum width: the text wraps instead of widening the window.

        The fixed parts are the mockup's: the 26 px timeline, the card's 1 px border and 11 px
        padding, the 118 px logo column, the two 10 px gaps and the row's buttons.
        """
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
        actions = host.action_button.parentWidget()
        fixed = 26 + 2 * (1 + 11) + 118 + 2 * 10 + actions.minimumSizeHint().width()
        assert j.minimumSizeHint().width() <= max(fixed, 320)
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
        cards = [f for f in j.findChildren(QFrame) if f.property('journeyRole') == 'stepCard']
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

    def test_circle_kinds_match_mockup(self, qtbot, mw, checker, mockup):
        from src.gui.theme_manager import get_online_status_colors
        item, snapshot = mockup
        with patch.object(gallery_journey, 'get_single_link_checker', return_value=checker), \
                patch.object(gallery_journey, 'resolve_gallery_bbcode', return_value=("", None)):
            j = GalleryJourney(mw, item.path)
            qtbot.addWidget(j)
            j.refresh(item, snapshot)
        kinds = [j.step_widget(n).circle_kind for n in j.step_names()]
        assert kinds == ['done', 'done', 'attention', 'done', 'posted']
        glyphs = [j.step_widget(n).circle.text() for n in j.step_names()]
        assert glyphs == ["✓", "✓", "!", "✓", "✓"]
        colors = get_online_status_colors()
        assert colors['online'].name() in j.step_widget("Images").circle.styleSheet()
        assert colors['partial'].name() in j.step_widget("File hosts").circle.styleSheet()
        j.shutdown()

    @pytest.mark.parametrize("kind, number, glyph, token", [
        ('todo', 3, "3", 'border.default'),
        ('active', 2, "2", 'progress.uploading'),
        ('posted', 5, "✓", 'accent.primary'),
    ])
    def test_circle_token_kinds(self, make_journey, kind, number, glyph, token):
        from src.gui.theme_manager import get_color_token
        step = make_journey().step_widget("Images")
        step.set_circle(kind, number)
        assert step.circle.text() == glyph
        assert get_color_token(token).name() in step.circle.styleSheet()

    def test_failed_circle_is_offline_red(self, make_journey):
        from src.gui.theme_manager import get_online_status_colors
        step = make_journey().step_widget("Images")
        step.set_circle('failed', 1)
        assert step.circle.text() == "!"
        assert get_online_status_colors()['offline'].name() in step.circle.styleSheet()

    def test_header_actions_sit_in_the_header(self, make_journey):
        from PyQt6.QtWidgets import QHBoxLayout
        j = make_journey()
        step = j.step_widget("Images")
        assert isinstance(step.header_actions(), QHBoxLayout)
        assert step.actions_host.isAncestorOf(j.folder_button)
        assert step.actions_host.isAncestorOf(j.see_files_link)


class TestImagesStepMockup:
    def test_images_step_header_mockup(self, make_journey):
        j = make_journey()
        step = j.step_widget("Images")
        assert step.title_label.text() == "Images"
        assert step.summary.text() == "87 of 87 uploaded"
        assert j.folder_button.text() == "📂"
        assert j.folder_button.toolTip() == "Open folder"
        assert j.folder_button.property('galleryStyle') == 'ic'
        assert j.see_files_link.text() == "See files"
        assert j.see_files_link.property('galleryStyle') == 'link'
        assert labelled(step) == []  # nothing else when it's done
        assert not j.images_bar.isVisibleTo(j)
        assert not j.images_error.isVisibleTo(j)

    def test_images_step_uploading(self, make_journey):
        from src.utils.format_utils import format_binary_rate
        it = make_item(status='uploading', uploaded_images=40, finished_time=None)
        j = make_journey(it)
        j.set_progress(41, 87, 6.1 * MIB)
        step = j.step_widget("Images")
        assert step.summary.text() == "41 of 87 uploaded · " + format_binary_rate(6.1 * 1024)
        assert j.images_bar.isVisibleTo(j)
        assert j.images_bar.value() == 47
        assert j.images_bar.maximumHeight() == 5
        assert step.circle_kind == 'active'

    def test_images_step_uploading_without_a_speed(self, make_journey):
        it = make_item(status='uploading', uploaded_images=40, finished_time=None)
        j = make_journey(it)
        j.set_progress(41, 87)
        assert j.step_widget("Images").summary.text() == "41 of 87 uploaded"

    def test_images_step_not_started(self, make_journey):
        j = make_journey(make_item(status='ready', uploaded_images=0))
        assert j.step_widget("Images").summary.text() == "not started"
        start = j.step_button("Images", "Start")
        assert start is not None and start.property('galleryStyle') == 'bPrimary'
        assert j.step_widget("Images").circle_kind == 'todo'
        assert j.step_widget("Images").circle.text() == "1"

    @pytest.mark.parametrize("status, label", [('upload_failed', "Retry"), ('failed', "Retry"),
                                               ('scan_failed', "Rescan")])
    def test_images_step_failed(self, make_journey, status, label):
        it = make_item(status=status, uploaded_images=10, error_message="Connection reset by the server")
        j = make_journey(it)
        assert j.images_error.isVisibleTo(j)
        assert j.images_error.value() == "Connection reset by the server"
        assert j.images_error.property('statusColor') == 'offline'
        button = j.step_button("Images", label)
        assert button is not None and button.property('galleryStyle') == 'bPrimary'
        assert labelled(j.step_widget("Images")) == [label]
        assert j.step_widget("Images").circle_kind == 'failed'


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
        assert j.step_widget("Image host").summary.text() == ""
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
        assert j.step_widget("Image host").circle_kind == kind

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
        assert (row.progress_bar.width(), row.progress_bar.height()) == (230, 5)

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

    def test_bar_is_painted_with_round_ends(self, make_journey, mw, item, qtbot):
        from PyQt6.QtGui import QColor, QImage
        from src.gui.theme_manager import get_color_token
        mw.add_worker('k2s', current_db_id=item.db_id)
        j = make_journey(rows=[make_row('k2s', 'uploading', progress=(42, 100))])
        j.resize(600, 900)
        j.show()
        qtbot.waitExposed(j)
        bar = j.host_row('k2s').progress_bar
        assert (bar.width(), bar.height()) == (230, 5) and bar.value() == 42
        image = QImage(bar.size(), QImage.Format.Format_ARGB32)
        image.fill(QColor('white'))
        bar.render(image)
        track, fill = get_color_token('border.light'), get_color_token('progress.uploading')
        pixel = lambda x, y: image.pixelColor(x, y).name()  # noqa: E731
        assert pixel(0, 0) not in (track.name(), fill.name())      # the left end is rounded
        assert pixel(229, 0) not in (track.name(), fill.name())    # so is the right
        assert pixel(50, 0) == fill.name() and pixel(200, 2) == track.name()
        end = int(230 * 0.42)
        assert pixel(end - 2, 2) == fill.name() and pixel(end + 1, 2) == track.name()  # a square leading edge

    def test_step_text_has_no_hidden_copies(self, make_journey):
        j = make_journey(rows=[make_row('filejoker', 'failed', error="Login captcha not answered",
                                        download_url='')])
        assert j.step_text("File hosts").count("Login captcha not answered") == 1

    @pytest.mark.parametrize("glyph, nudge", [("⧉", 'copy'), ("↗", None), ("⋯", None)])
    def test_off_centre_glyphs_are_nudged(self, glyph, nudge):
        from src.gui.widgets.gallery_style import icon_button
        assert icon_button(glyph, "x").property('glyphNudge') == nudge

    def test_image_host_arrow_is_nudged_but_not_the_forums(self, make_journey):
        """The mockup sets the Image host's ↗ left of centre and 2 px up; the Forum's is centred across
        and only 2 px up (Task 9 fix round 1: measured +15..+21 below the row line, Qt drew +17..+23)."""
        j = make_journey(forum_posts=[dict(id=11, forum_fk=3, kind='thread', target_id='9', status='posted',
                                           posted_url='https://forum.example/t/9', posted_ts=1_700_000_000,
                                           last_error=None)])
        assert j.open_gallery_button.property('glyphNudge') == 'arrow'
        assert j.forum_open_buttons()[0].property('glyphNudge') == 'arrowUp'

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
    def test_header_summary_mockup(self, qtbot, mw, checker, mockup, configured_hosts):
        j = mockup_journey(qtbot, mw, checker, mockup)
        assert j.step_widget("File hosts").summary.text() == (
            "3 of 5 good · one archive, " + format_binary_size(int(398.1 * MIB), 1))
        assert j.send_link.text() == "+ Send to another host"
        assert j.send_link.property('galleryStyle') == 'link'
        assert j.step_widget("File hosts").actions_host.isAncestorOf(j.send_link)
        j.shutdown()

    def test_header_summary_split_archive(self, make_journey):
        size = 3 * 1024 * MIB
        j = make_journey(rows=[make_row('rapidgator', 'online', file_size=size, part_count=3),
                               make_row('k2s', 'failed', file_size=None)])
        assert j.step_widget("File hosts").summary.text() == (
            "1 of 2 good · 3 parts, " + format_binary_size(size, 1))

    def test_header_summary_before_any_upload(self, make_journey):
        j = make_journey(rows=[make_row('k2s', 'not_sent', sent_ts=None, checked_ts=None, download_url='',
                                        file_size=None)])
        assert j.step_widget("File hosts").summary.text() == "not sent yet"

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
        assert (go.progress_bar.maximumWidth(), go.progress_bar.maximumHeight()) == (230, 5)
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
        assert make_journey(rows=rows).step_widget("File hosts").circle_kind == kind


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


def header_widgets(step):
    """The header's right-hand widgets, in order, that would show."""
    layout = step.header_actions()
    widgets = [layout.itemAt(i).widget() for i in range(layout.count())]
    return [w for w in widgets if w is not None and not w.isHidden()]


def theme_text(name):
    with open(os.path.join(THEMES, f'{name}.qss'), encoding='utf-8') as f:
        return f.read()


def forum_post(**kw):
    values = dict(id=11, forum_fk=3, kind='thread', target_id='9', status='posted',
                  posted_url='https://forum.example/t/9', posted_ts=1_700_000_000, last_error=None)
    values.update(kw)
    return values


def step_body_top_gap(j):
    """Pixels between the BBCode header's bottom and the box's top."""
    from PyQt6.QtCore import QPoint
    step = j.step_widget("BBCode")
    header_bottom = step.actions_host.mapTo(step.card, QPoint(0, step.actions_host.height())).y()
    return j.preview_label.mapTo(step.card, QPoint(0, 0)).y() - header_bottom


class TestBBCodeMockup:
    def test_bbcode_header_mockup(self, qtbot, mw, checker, mockup):
        j = mockup_journey(qtbot, mw, checker, mockup)
        step = j.step_widget("BBCode")
        assert step.summary.text() == "built from the links above · template Default"
        shown = header_widgets(step)
        assert [w.text() for w in shown] == ["Copy", "↻", "⤢"]
        assert shown[0] is j.bbcode_copy_button and shown[0].property('galleryStyle') == 'b'
        assert [w.toolTip() for w in shown[1:]] == ["Regenerate", "Open full"]
        assert [w.property('galleryStyle') for w in shown[1:]] == ['ic', 'ic']
        # A header with buttons is the mockup's 24 px line box, as the Images header
        assert step.actions_host.minimumHeight() == 24
        j.shutdown()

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
        assert box.property('journeyRole') == 'preview'
        # Three lines of the mockup's 16 px (11 px x 1.45); the box clips the rest of each line
        j.setStyleSheet('QTextEdit[journeyRole="preview"] { border: 1px solid #404040; padding: 4px 8px 8px; }')
        j.resize(400, 900)
        j.show()
        qtbot.waitExposed(j)
        assert box.height() == 3 * 16 + 4 + 8 + 2 * 1  # the mockup's 62: 6 px above and below the lines
        block = box.document().firstBlock()
        while block.isValid():
            assert block.layout().lineCount() == 1  # never wrapped
            block = block.next()
        assert box.minimumSizeHint().width() < 100  # a long line doesn't widen the window
        assert step_body_top_gap(j) == 6  # the box's margin-top
        j.shutdown()

    def test_bbcode_box_style_in_both_themes(self):
        # Padding 6 x 8 in the mockup; Qt sets a fixed line's text at its foot, 2 px below where the
        # browser centres it, so 2 px of the top padding go below the lines: the box and text land as the mockup's
        for name in ('light', 'dark'):
            assert (f'QTextEdit[journeyRole="preview"] {{ background-color: $colors.{name}.background.tertiary; '
                    f'border: 1px solid $colors.{name}.border.light; border-radius: 4px; padding: 4px 8px 8px; '
                    f'color: $colors.{name}.text.primary; font-family: Consolas; font-size: 8.25pt; }}'
                    ) in theme_text(name)

    def test_bbcode_header_boxes_are_the_mockups(self, qtbot, mw, checker, mockup):
        """The mockup's .ic is 22 px plus a 1 px border each side (24 px). The header's glyphs are bold,
        and bold ink sits 1 px left of the regular ink in its box, so the 22 px boxes go 1 px right of
        centre: Copy | 4 | ↻ | 4 | ⤢, flush with the card's inner edge (measured, fix round 1)."""
        j = mockup_journey(qtbot, mw, checker, mockup)
        j.resize(666, 900)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(20)
        copy, regen, full = j.bbcode_copy_button, j.regenerate_button, j.full_view_button
        assert regen.geometry().left() - copy.geometry().right() - 1 == 4
        assert full.geometry().left() - regen.geometry().right() - 1 == 4
        host = j.step_widget("BBCode").actions_host
        assert host.width() - full.geometry().right() - 1 == 0
        assert copy.geometry().top() == 0  # the button at the top of the 24 px line box, as the host rows'
        j.shutdown()

    def test_bbcode_before_completion(self, make_journey):
        it = make_item(status='uploading', finished_time=None)
        j = make_journey(it)
        step = j.step_widget("BBCode")
        assert step.summary.text() == "made once the upload finishes"
        assert not j.preview_label.isVisibleTo(step)
        assert not step.body_host.isVisibleTo(step)  # no box, and no gap where it would be
        assert header_widgets(step) == []
        assert step.actions_host.minimumHeight() == 0  # a text-only header: 16 px, not 24


class TestForumMockup:
    def test_forum_row_mockup(self, qtbot, mw, checker, mockup):
        from src.gui.theme_manager import get_color_token, get_online_status_colors
        j = mockup_journey(qtbot, mw, checker, mockup)
        step = j.step_widget("Forum")
        rows = j.forum_rows()
        assert len(rows) == 1
        row = rows[0]
        secondary = get_color_token('text.secondary').name()
        partial = get_online_status_colors()['partial'].name()
        assert row.text_label.text() == (
            '<b>ExampleBoard › Galleries</b>'
            f'<span style="color:{secondary}"> · posted 20 Nov 14:20</span>'
            ' · '
            f'<span style="color:{partial}">out of date</span>')
        assert row.text_label.value() == "ExampleBoard › Galleries · posted 20 Nov 14:20 · out of date"
        assert row.labelled_buttons() == ["Update post"]
        assert row.update_button.property('galleryStyle') == 'b'
        assert visible_tool_buttons(row, j) == [("↗", "Open the post")]
        # The header: the title, no summary, and the link
        assert step.summary.text() == ""
        assert header_widgets(step) == [j.post_elsewhere_link]
        assert j.post_elsewhere_link.text() == "+ Post somewhere else"
        assert j.post_elsewhere_link.property('galleryStyle') == 'link'
        # The host rows' line above
        assert row.property('journeyRole') == 'postRow'
        j.shutdown()

    def test_forum_row_actions(self, qtbot, mw, checker, mockup):
        j = mockup_journey(qtbot, mw, checker, mockup)
        row = j.forum_rows()[0]
        row.update_button.click()
        mw.update_forum_post_from_ui.assert_called_once_with(1)
        with patch.object(gallery_journey, 'QDesktopServices') as desktop:
            row.open_button.click()
        assert desktop.openUrl.call_args[0][0].toString() == 'https://forum.example.invalid/threads/1'
        j.shutdown()

    def test_forum_row_divider_is_the_host_rows(self):
        for name in ('light', 'dark'):
            assert ('QWidget#galleryJourney QFrame[journeyRole="hostRow"], '
                    'QWidget#galleryJourney QFrame[journeyRole="postRow"] { background: transparent; '
                    f'border: none; border-top: 1px solid $colors.{name}.border.light; }}') in theme_text(name)

    def test_forum_row_layout(self, qtbot, mw, checker, mockup):
        j = mockup_journey(qtbot, mw, checker, mockup)
        j.resize(666, 900)
        j.show()
        qtbot.waitExposed(j)
        qtbot.wait(20)
        row = j.forum_rows()[0]
        margins = row.layout().contentsMargins()
        assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (0, 5, 0, 5)
        assert row.layout().spacing() == 10
        assert row.actions.minimumHeight() == 24
        # Update post | 3 | ↗ | 1: the 22 px ↗ centred in the mockup's 24 px .ic box
        update, arrow = row.update_button.geometry(), row.open_button.geometry()
        assert arrow.left() - update.right() - 1 == 3
        assert row.actions.width() - arrow.right() - 1 == 1
        assert update.top() == 0
        j.shutdown()

    def test_forum_row_with_only_post_has_no_icon_margin(self, make_journey):
        j = make_journey(destinations=[{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9',
                                        'kind': 'thread', 'target_name': 'Releases'}])
        row = j.forum_rows()[0]
        assert row.actions.layout().contentsMargins().right() == 0

    def test_posted_post_has_no_update_and_no_out_of_date(self, make_journey):
        j = make_journey(forum_posts=[forum_post()])
        row = j.forum_rows()[0]
        assert row.labelled_buttons() == []
        assert "out of date" not in row.text_label.value()
        assert visible_tool_buttons(row, j) == [("↗", "Open the post")]

    def test_failed_post_says_failed_and_why(self, make_journey):
        from src.gui.theme_manager import get_online_status_colors
        j = make_journey(forum_posts=[forum_post(status='failed', posted_url=None, posted_ts=None,
                                                 last_error="Login refused")])
        row = j.forum_rows()[0]
        offline = get_online_status_colors()['offline'].name()
        assert f'<span style="color:{offline}">failed</span>' in row.text_label.text()
        assert row.text_label.value().endswith(" · failed · Login refused")
        assert visible_tool_buttons(row, j) == []

    def test_forum_no_posts_row(self, make_journey, mw, item):
        dest = [{'forum_fk': 3, 'forum_name': 'ExampleBoard', 'target_id': '9', 'kind': 'thread',
                 'target_name': 'Releases'}]
        j = make_journey(destinations=dest)
        rows = j.forum_rows()
        assert len(rows) == 1
        assert rows[0].text_label.value() == "Not posted · ExampleBoard › Releases"
        assert rows[0].labelled_buttons() == ["Post"]
        button = j.step_button("Forum", "Post")
        assert button.property('galleryStyle') == 'b'
        button.click()
        mw.open_forum_composer.assert_called_once_with([item.db_id])
        assert header_widgets(j.step_widget("Forum")) == []  # Post is the one way to post here

    def test_forum_no_destination(self, make_journey):
        j = make_journey()
        assert j.forum_rows()[0].text_label.value() == (
            "Not posted · no forum destination is set for this gallery's tab")

    def test_forum_muted_text_follows_a_theme_switch(self, make_journey, qtbot):
        j = make_journey(forum_posts=[forum_post()])
        label = j.forum_rows()[0].text_label
        for colour in ('#123456', '#654321'):  # one theme, then another: no refresh needed
            j.setStyleSheet(f'QTextEdit[journeyRole="post"] {{ qproperty-mutedColor: {colour}; }}')
            label.ensurePolished()
            assert f'<span style="color:{colour}"> · posted ' in label.text()

    def test_forum_muted_colour_rule_in_both_themes(self):
        for name in ('light', 'dark'):
            assert (f'QTextEdit[journeyRole="post"] {{ font-size: 8.5pt; '
                    f'qproperty-mutedColor: $colors.{name}.text.secondary; }}') in theme_text(name)

    def test_forum_status_colour_follows_at_the_next_refresh(self, make_journey, item):
        from PyQt6.QtGui import QColor
        post = forum_post(status='stale')
        j = make_journey(forum_posts=[post])
        colours = {'online': QColor('#010101'), 'partial': QColor('#020202'), 'offline': QColor('#030303'),
                   'gray': QColor('#040404')}
        with patch.object(gallery_journey, 'get_online_status_colors', return_value=colours):
            j.refresh(item, make_snapshot(item, forum_posts=[post]))
        assert '<span style="color:#020202">out of date</span>' in j.forum_rows()[0].text_label.text()


class TestTask9FixRound1:
    def test_header_buttons_are_bold_in_both_themes(self):
        """Copy, ↻ and ⤢ sit in the mockup's bold h5 (theme-check's .b sets no weight), as the header links."""
        for name in ('light', 'dark'):
            assert ('QWidget#galleryJourney QWidget[journeyRole="headerActions"] QPushButton[galleryStyle="b"], '
                    'QWidget#galleryJourney QWidget[journeyRole="headerActions"] QToolButton[galleryStyle="ic"] '
                    '{ font-weight: bold; }') in theme_text(name)

    def test_header_bold_outranks_the_buttons_normal_weight(self, make_journey, qtbot):
        """The window's .b rule says font-weight: normal; the header's rule wins, and row buttons stay normal."""
        from PyQt6.QtGui import QFont
        j = make_journey(forum_posts=[forum_post(status='stale')])
        j.setStyleSheet(
            'QPushButton[galleryStyle="b"] { font-weight: normal; } '
            'QToolButton[galleryStyle="ic"] { font-weight: normal; } '
            'QWidget#galleryJourney QWidget[journeyRole="headerActions"] QPushButton[galleryStyle="b"], '
            'QWidget#galleryJourney QWidget[journeyRole="headerActions"] QToolButton[galleryStyle="ic"] '
            '{ font-weight: bold; }')
        j.show()
        qtbot.waitExposed(j)
        for button in (j.bbcode_copy_button, j.regenerate_button, j.full_view_button):
            assert button.font().weight() == QFont.Weight.Bold, button.text()
        row = j.forum_rows()[0]
        assert row.update_button.font().weight() == QFont.Weight.Normal
        assert row.open_button.font().weight() == QFont.Weight.Normal

    def test_forum_arrow_up_rule_in_both_themes(self):
        for name in ('light', 'dark'):
            assert ('QDialog#galleryPropertiesWindow QToolButton[galleryStyle="ic"][glyphNudge="arrowUp"] '
                    '{ padding: 0px 0px 4px 0px; }') in theme_text(name)

    def test_post_text_has_its_state_before_the_base_init(self):
        """_render may run as soon as the widget exists: its colour and parts are set first."""
        text = gallery_journey._PostText()
        assert text.text() == "" and text.mutedColor.isValid()
        text._render()  # no AttributeError
