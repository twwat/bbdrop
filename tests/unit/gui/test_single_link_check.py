"""SingleLinkChecker: one gallery, one host, through the shared ScanCoordinator.

The coordinator is always faked: no network, no host logins.
"""

import threading
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QMutex

from src.gui.file_host_controller import FileHostController
from src.gui.gallery_events import get_gallery_events
from src.gui.single_link_check import SingleLinkChecker, get_single_link_checker
from src.storage.database import QueueStore
from src.storage.queue_manager import QueueManager

pytestmark = pytest.mark.unit

PATH = "C:/galleries/one"


class FakeCoordinator:
    """Records calls; completion is fired by the test."""

    instances = []

    def __init__(self, store=None, connection_limiter=None, rename_worker=None, **kw):
        self.store = store
        self.rename_worker = rename_worker
        self.calls = []
        self._progress_callback = None
        self._completion_callback = None
        self.scanning = False
        self.cancelled = False
        self.waited = None
        FakeCoordinator.instances.append(self)

    def forget_inventories(self):
        self.calls.append(("forget",))

    def set_rename_worker(self, rw):
        self.rename_worker = rw
        self.calls.append(("rename_worker", rw))

    def start_scan(self, images, files):
        self.calls.append(("start", images, files))
        self.scanning = True

    @property
    def is_scanning(self):
        return self.scanning

    def cancel(self):
        self.cancelled = True

    def wait(self, timeout=None):
        self.waited = timeout
        return True


def _mw(inputs=None, rename_worker="default"):
    mw = Mock()
    mw.queue_manager = Mock(spec=QueueManager)
    mw.queue_manager.store = Mock(spec=QueueStore)
    mw.queue_manager.store.get_scan_inputs_for_gallery.return_value = (
        inputs if inputs is not None else {"image_galleries": [], "file_uploads": [{"x": 1}]})
    if rename_worker == "default":
        rename_worker = Mock(login_successful=True)
    mw.worker = Mock(rename_worker=rename_worker) if rename_worker is not False else None
    mw._refresh_scan_status_cache = Mock()
    return mw


@pytest.fixture
def make_checker(qtbot):
    FakeCoordinator.instances = []
    made = []

    def _make(mw):
        with patch("src.gui.single_link_check.ScanCoordinator", FakeCoordinator), \
             patch("src.gui.single_link_check.ConnectionLimiter", Mock()):
            checker = SingleLinkChecker(mw)
        made.append(checker)
        return checker

    yield _make
    for c in made:
        c._pool.waitForDone(5000)


def _start(qtbot, checker, *args):
    assert checker.check(*args) == "started"
    qtbot.waitUntil(lambda: bool(checker._coord.calls) or not checker.is_busy(), timeout=5000)


def _complete(qtbot, checker, summary):
    checker._coord._completion_callback(summary)
    qtbot.waitUntil(lambda: not checker.is_busy(), timeout=5000)


def test_file_check_scans_only_that_upload(qtbot, make_checker):
    mw = _mw()
    checker = make_checker(mw)
    _start(qtbot, checker, 7, PATH, "file", "rapidgator")
    mw.queue_manager.store.get_scan_inputs_for_gallery.assert_called_once_with(7, "rapidgator")
    assert checker._coord.calls == [("forget",), ("start", [], [{"x": 1}])]
    assert checker.is_busy()


def test_second_check_while_busy_returns_busy(qtbot, make_checker):
    checker = make_checker(_mw())
    _start(qtbot, checker, 7, PATH, "file", "rapidgator")
    assert checker.check(8, "other", "file", "rapidgator") == "busy"
    assert len(checker._coord.calls) == 2


def test_busy_is_true_at_once_and_signals(qtbot, make_checker):
    checker = make_checker(_mw())
    seen = []
    checker.busy_changed.connect(seen.append)
    assert checker.check(7, PATH, "file", "rapidgator") == "started"
    assert checker.is_busy() and seen == [True]
    qtbot.waitUntil(lambda: bool(checker._coord.calls), timeout=5000)
    _complete(qtbot, checker, {"total_galleries": 1})
    assert seen == [True, False]


def test_nothing_to_check_emits_refused(qtbot, make_checker):
    mw = _mw(inputs={"image_galleries": [], "file_uploads": []})
    checker = make_checker(mw)
    with qtbot.waitSignal(checker.refused, timeout=5000) as sig:
        assert checker.check(7, PATH, "file", "rapidgator") == "started"
    assert sig.args == [PATH, "rapidgator", "nothing"]
    assert not checker.is_busy()
    assert checker._coord.calls == []


def test_completion_refreshes_cache_and_emits(qtbot, make_checker):
    mw = _mw()
    checker = make_checker(mw)
    order = []
    mw._refresh_scan_status_cache.side_effect = lambda: order.append("refresh")
    events = get_gallery_events()
    events.scan_results_changed.connect(lambda p: order.append(("changed", p)))
    checker.finished.connect(lambda p, s: order.append(("finished", p, s)))
    _start(qtbot, checker, 7, PATH, "file", "rapidgator")
    summary = {"total_galleries": 1, "total_hosts": 1, "elapsed": 0.1}
    # fired from another thread, as the scan thread does
    t = threading.Thread(target=checker._coord._completion_callback, args=(summary,))
    t.start()
    t.join()
    qtbot.waitUntil(lambda: not checker.is_busy(), timeout=5000)
    mw._refresh_scan_status_cache.assert_called_once()
    assert order == ["refresh", ("changed", PATH), ("finished", PATH, summary)]


def test_read_failure_is_not_reported_as_nothing(qtbot, make_checker):
    mw = _mw()
    mw.queue_manager.store.get_scan_inputs_for_gallery.side_effect = Exception("db locked")
    checker = make_checker(mw)
    refused = []
    checker.refused.connect(lambda *a: refused.append(a))
    with qtbot.waitSignal(checker.finished, timeout=5000) as sig:
        assert checker.check(7, PATH, "file", "rapidgator") == "started"
    assert sig.args[0] == PATH and sig.args[1]["total_galleries"] == 0
    assert refused == []
    assert not checker.is_busy()
    assert checker._coord.calls == []


@pytest.mark.parametrize("failing", ["forget_inventories", "start_scan"])
def test_start_failure_clears_busy_and_finishes_with_zero(qtbot, make_checker, failing):
    checker = make_checker(_mw())
    setattr(checker._coord, failing, Mock(side_effect=RuntimeError("boom")))
    seen = []
    checker.busy_changed.connect(seen.append)
    with qtbot.waitSignal(checker.finished, timeout=5000) as sig:
        assert checker.check(7, PATH, "file", "rapidgator") == "started"
    assert sig.args[0] == PATH and sig.args[1]["total_galleries"] == 0
    assert not checker.is_busy()
    assert seen == [True, False]


def test_quit_while_reading_inputs_starts_no_scan(qtbot, make_checker):
    import time
    mw = _mw()
    release = threading.Event()

    def slow_read(fk, host_id):
        release.wait(5)
        return {"image_galleries": [], "file_uploads": [{"x": 1}]}

    mw.queue_manager.store.get_scan_inputs_for_gallery.side_effect = slow_read
    checker = make_checker(mw)
    assert checker.check(7, PATH, "file", "rapidgator") == "started"
    threading.Timer(0.2, release.set).start()
    from PyQt6.QtWidgets import QApplication
    QApplication.instance().aboutToQuit.emit()  # the real connection, not the slot
    assert checker._pool.waitForDone(10)  # drained by the quit handler
    qtbot.waitUntil(lambda: not checker.is_busy(), timeout=5000)
    assert checker._coord.calls == []
    assert checker._pool.activeThreadCount() == 0


def test_imx_check_without_login_returns_no_imx_login(qtbot, make_checker):
    for rw in (False, None, Mock(login_successful=False)):
        checker = make_checker(_mw(rename_worker=rw))
        assert checker.can_check_image("imx") is False
        assert checker.check(7, PATH, "image", "imx") == "no_imx_login"
        assert not checker.is_busy()


def test_turbo_check_needs_no_rename_worker(qtbot, make_checker):
    mw = _mw(inputs={"image_galleries": [{"db_id": 7}], "file_uploads": []}, rename_worker=False)
    checker = make_checker(mw)
    assert checker.can_check_image("turbo") is True
    _start(qtbot, checker, 7, PATH, "image", "turbo")
    assert checker._coord.calls == [("forget",), ("start", [{"db_id": 7}], [])]


def test_rename_worker_read_at_check_time(qtbot, make_checker):
    inputs = {"image_galleries": [{"db_id": 7}], "file_uploads": []}
    mw = _mw(inputs=inputs)
    first = mw.worker.rename_worker
    checker = make_checker(mw)
    _start(qtbot, checker, 7, PATH, "image", "imx")
    assert ("rename_worker", first) in checker._coord.calls
    _complete(qtbot, checker, {"total_galleries": 1})

    second = Mock(login_successful=True)
    mw.worker = Mock(rename_worker=second)
    checker._coord.calls.clear()
    _start(qtbot, checker, 7, PATH, "image", "imx")
    assert ("rename_worker", second) in checker._coord.calls
    assert checker._coord.rename_worker is second


def test_coordinator_reused_across_checks(qtbot, make_checker):
    checker = make_checker(_mw())
    _start(qtbot, checker, 7, PATH, "file", "rapidgator")
    _complete(qtbot, checker, {"total_galleries": 1})
    _start(qtbot, checker, 7, PATH, "file", "rapidgator")
    assert len(FakeCoordinator.instances) == 1


def test_quit_stops_a_running_scan(qtbot, make_checker):
    checker = make_checker(_mw())
    _start(qtbot, checker, 7, PATH, "file", "rapidgator")
    checker._on_about_to_quit()
    assert checker._coord.cancelled and checker._coord.waited == 5.0


def test_get_single_link_checker_is_lazy_and_cached(qtbot):
    mw = _mw()
    with patch("src.gui.single_link_check.ScanCoordinator", FakeCoordinator), \
         patch("src.gui.single_link_check.ConnectionLimiter", Mock()):
        first = get_single_link_checker(mw)
        assert get_single_link_checker(mw) is first
    assert mw._single_link_checker is first


class TestLiveCheckStubReplaced:
    @pytest.fixture
    def setup(self, qtbot):
        mw = Mock()
        mw.queue_manager = Mock(spec=QueueManager)
        mw.queue_manager.mutex = QMutex()
        mw.queue_manager.get_item.return_value = Mock(db_id=42)
        checker = Mock(spec=SingleLinkChecker)
        checker.check.return_value = "started"
        return mw, checker

    def _live_check(self, mw, checker):
        # Mock(spec=...) can't be wired to real signals; patch the wiring helper.
        ctrl = FileHostController(mw)
        with patch("src.gui.file_host_controller.get_single_link_checker", return_value=checker), \
             patch.object(ctrl, "_wire_link_checker"):
            ctrl._live_check_file_host(PATH, "rapidgator", "Rapidgator")
        return ctrl

    def test_live_check_stub_replaced(self, setup):
        mw, checker = setup
        with patch("PyQt6.QtWidgets.QMessageBox.information") as box:
            self._live_check(mw, checker)
        checker.check.assert_called_once_with(42, PATH, "file", "rapidgator")
        box.assert_not_called()

    def test_gone_item_does_nothing(self, setup):
        mw, checker = setup
        mw.queue_manager.get_item.return_value = None
        self._live_check(mw, checker)
        checker.check.assert_not_called()

    @pytest.mark.parametrize("result,message", [
        ("busy", "A link check is already running."),
        ("no_imx_login", "IMX link checks need the IMX login."),
    ])
    def test_refusals_show_status_message(self, setup, result, message):
        mw, checker = setup
        checker.check.return_value = result
        self._live_check(mw, checker)
        mw.statusBar.return_value.showMessage.assert_called_with(message, 5000)

    def test_signals_show_status_messages(self, qtbot):
        mw = _mw()
        mw.queue_manager.get_item.return_value = Mock(db_id=42)
        with patch("src.gui.single_link_check.ScanCoordinator", FakeCoordinator), \
             patch("src.gui.single_link_check.ConnectionLimiter", Mock()):
            checker = get_single_link_checker(mw)
        ctrl = FileHostController(mw)
        with patch.object(checker, "check", return_value="started"):
            ctrl._live_check_file_host(PATH, "rapidgator", "Rapidgator")
        show = mw.statusBar.return_value.showMessage
        checker.refused.emit(PATH, "rapidgator", "nothing")
        show.assert_called_with("Nothing to check for Rapidgator yet.", 5000)
        with patch.object(checker, "check", return_value="started"):
            ctrl._live_check_file_host(PATH, "rapidgator", "Rapidgator")
        checker.finished.emit(PATH, {"total_galleries": 0})
        show.assert_called_with("Rapidgator couldn't be checked.", 5000)
        show.reset_mock()
        with patch.object(checker, "check", return_value="started"):
            ctrl._live_check_file_host(PATH, "rapidgator", "Rapidgator")
        checker.finished.emit(PATH, {"total_galleries": 1})
        show.assert_not_called()
        checker._pool.waitForDone(5000)


class TestOutcomeMessage:
    """One wording for a check's outcome, used by the File Hosts column and the gallery window."""

    def test_nothing_to_check(self):
        from src.gui.single_link_check import check_outcome_message
        assert check_outcome_message("Rapidgator", refused='nothing') == "Nothing to check for Rapidgator yet."

    def test_other_refusals_say_nothing(self):
        from src.gui.single_link_check import check_outcome_message
        assert check_outcome_message("Rapidgator", refused='other') is None

    def test_check_that_never_ran(self):
        from src.gui.single_link_check import check_outcome_message
        assert check_outcome_message("Rapidgator", summary={'total_galleries': 0}) ==             "Rapidgator couldn't be checked."

    def test_check_with_results_says_nothing(self):
        from src.gui.single_link_check import check_outcome_message
        assert check_outcome_message("Rapidgator", summary={'total_galleries': 1}) is None

    @pytest.mark.parametrize("module", ["src.gui.file_host_controller", "src.gui.widgets.gallery_journey"])
    def test_both_callers_use_it(self, module):
        import importlib
        assert importlib.import_module(module).check_outcome_message is             importlib.import_module("src.gui.single_link_check").check_outcome_message
