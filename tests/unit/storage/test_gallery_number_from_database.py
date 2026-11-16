"""A gallery's number comes from the database when it's added."""

import concurrent.futures
import os
import sqlite3
import threading
import time

import pytest

from src.storage.database import QueueStore


# ---------------------------------------------------------------- helpers

def _dir(tmp_path, name):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    return str(d)


def _q(store, sql, args=()):
    c = sqlite3.connect(store.db_path)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def _row_id(store, p):
    rows = _q(store, "SELECT id FROM galleries WHERE path = ?", (os.path.normpath(p),))
    return rows[0][0] if rows else None


def _row_count(store):
    return _q(store, "SELECT COUNT(*) FROM galleries")[0][0]


def _row(store, p, cols):
    return _q(store, f"SELECT {cols} FROM galleries WHERE path = ?", (os.path.normpath(p),))[0]


def _fk_for(store, host):
    return _q(store, "SELECT gallery_fk FROM file_host_uploads WHERE host_name = ?", (host,))[0][0]


def _block(store):
    started, release = threading.Event(), threading.Event()

    def job():
        started.set()
        release.wait(10)

    store._executor.submit(job)
    assert started.wait(5)
    return release


def _wait_until(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.01)
    pytest.fail("condition not met in time")


@pytest.fixture
def store(tmp_path):
    s = QueueStore(db_path=str(tmp_path / "t.db"))
    yield s
    s._executor.shutdown(wait=True)


# ------------------------------------------------- QueueStore.create_gallery_row

@pytest.mark.unit
class TestCreateGalleryRow:

    def test_create_returns_the_rows_id(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        assert store.create_gallery_row(p, "g1", "validating", "Main", 1) == _row_id(store, p)

    def test_existing_path_returns_existing_id(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        first = store.create_gallery_row(p, "g1", "validating", "Main", 1)
        assert store.create_gallery_row(p, "g1", "validating", "Main", 2) == first
        assert _row_count(store) == 1

    def test_row_gets_status_tab_and_order(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        store.create_gallery_row(p, "g1", "validating", "Main", 7)
        assert _row(store, p, "status, tab_name, insertion_order") == ("validating", "Main", 7)

    def test_unknown_tab_falls_back_to_main(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        store.create_gallery_row(p, "g1", "validating", "NoSuchTab", 1)
        assert _row(store, p, "tab_name") == ("Main",)

    def test_create_waits_behind_a_queued_delete(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        store.create_gallery_row(p, "g1", "validating", "Main", 1)
        release = _block(store)
        store._executor.submit(store.delete_by_paths, [os.path.normpath(p)])
        result = {}
        t = threading.Thread(target=lambda: result.setdefault(
            "id", store.create_gallery_row(p, "g1", "validating", "Main", 2)))
        t.start()
        _wait_until(lambda: store._executor._work_queue.qsize() == 2)   # delete and create both queued
        release.set()
        t.join(5)
        assert _row_count(store) == 1 and result["id"] == _row_id(store, p)

    def test_timeout_before_start_cancels_the_write(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        release = _block(store)
        with pytest.raises(concurrent.futures.TimeoutError):
            store.create_gallery_row(p, "g1", "validating", "Main", 1, timeout=0.2)
        release.set()
        store._executor.submit(lambda: None).result()
        assert _row_count(store) == 0

    def test_timeout_after_start_waits_and_returns_the_number(self, store, tmp_path, monkeypatch):
        real = QueueStore._ensure_gallery_row

        def slow(*a, **k):
            time.sleep(0.5)
            return real(*a, **k)

        monkeypatch.setattr(QueueStore, "_ensure_gallery_row", staticmethod(slow))
        p = _dir(tmp_path, "g1")
        assert store.create_gallery_row(p, "g1", "validating", "Main", 1, timeout=0.1) == _row_id(store, p)

    def test_create_after_shutdown_raises(self, store, tmp_path):
        store._executor.shutdown(wait=True)
        with pytest.raises(RuntimeError):
            store.create_gallery_row(_dir(tmp_path, "g1"), "g1", "validating", "Main", 1)

    def test_file_host_upload_uses_the_same_row(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        gid = store.create_gallery_row(p, "g1", "validating", "Main", 1)
        store.add_file_host_upload(gallery_path=p, host_name="katfile")
        assert _fk_for(store, "katfile") == gid and _row_count(store) == 1


# ------------------------------------------------ QueueManager.add_item

from unittest.mock import Mock, patch                            # noqa: E402

from src.core.constants import QUEUE_STATE_READY                  # noqa: E402
from src.storage.queue_manager import QueueManager               # noqa: E402


def _stop(manager):
    manager._scan_worker_running = False
    try:
        manager._scan_queue.put(None, timeout=0.1)
    except Exception:
        pass
    if manager._scan_worker and manager._scan_worker.is_alive():
        manager._scan_worker.join(timeout=3.0)


@pytest.fixture
def config():
    cfg = Mock()
    cfg.get_hosts_by_trigger.return_value = {}
    with patch("src.core.file_host_config.get_config_manager", return_value=cfg), \
            patch("src.processing.hooks_executor.execute_gallery_hooks", return_value={}):
        yield cfg


@pytest.fixture
def make_manager(store, config):
    built = []

    def make(with_save=False):
        with patch("src.storage.queue_manager.QueueStore", return_value=store), \
                patch("src.storage.queue_manager.QSettings"):
            m = QueueManager()
        if not with_save:
            m._schedule_debounced_save = lambda paths: None
        built.append(m)
        return m

    yield make
    for m in built:
        _stop(m)


@pytest.fixture
def manager(make_manager):
    return make_manager()


def _item(manager, p):
    return manager.items[os.path.normpath(p)]


@pytest.mark.unit
class TestAddItemTakesTheDatabaseNumber:

    def test_added_gallery_number_is_the_database_row_id(self, manager, store, tmp_path):
        store.create_gallery_row(_dir(tmp_path, "other"), "other", "ready", "Main", 1)
        p = _dir(tmp_path, "g1")
        assert manager.add_item(p)
        assert _item(manager, p).db_id == _row_id(store, p)

    def test_added_trigger_file_host_row_points_at_the_same_number(self, manager, store, tmp_path, config):
        host = Mock()
        host.name = "Katfile"
        config.get_hosts_by_trigger.return_value = {"katfile": host}
        store.create_gallery_row(_dir(tmp_path, "other"), "other", "ready", "Main", 1)
        p = _dir(tmp_path, "g1")
        assert manager.add_item(p)
        assert _fk_for(store, "katfile") == _item(manager, p).db_id

    def test_delayed_save_after_trigger_add_keeps_the_number(self, make_manager, store, tmp_path, config):
        manager = make_manager(with_save=True)
        host = Mock()
        host.name = "Katfile"
        config.get_hosts_by_trigger.return_value = {"katfile": host}
        store.create_gallery_row(_dir(tmp_path, "other"), "other", "ready", "Main", 1)
        p = _dir(tmp_path, "g1")
        assert manager.add_item(p)
        with patch("src.storage.database.log") as db_log:
            manager.save_persistent_queue([os.path.normpath(p)])
            store._executor.submit(lambda: None).result()
        assert not any("Upsert failed" in str(c.args[0]) for c in db_log.call_args_list)
        assert _item(manager, p).db_id == _row_id(store, p)
        assert _row_count(store) == 2

    def test_batch_of_50_numbers_match_and_are_distinct(self, manager, store, tmp_path):
        store.create_gallery_row(_dir(tmp_path, "other"), "other", "ready", "Main", 1)
        paths = [_dir(tmp_path, f"g{i}") for i in range(50)]
        assert all(manager.add_item(p) for p in paths)
        ids = [_item(manager, p).db_id for p in paths]
        assert ids == [_row_id(store, p) for p in paths] and len(set(ids)) == 50

    def test_remove_then_readd_leaves_one_matching_row(self, manager, store, tmp_path):
        p = _dir(tmp_path, "g1")
        manager.add_item(p)
        _item(manager, p).status = QUEUE_STATE_READY
        assert manager.remove_item(p) and manager.add_item(p)
        store._executor.submit(lambda: None).result()
        assert _row_count(store) == 1
        assert _item(manager, p).db_id == _row_id(store, p)

    def test_removed_number_is_not_given_to_the_next_gallery(self, manager, store, tmp_path):
        a, b = _dir(tmp_path, "a"), _dir(tmp_path, "b")
        manager.add_item(a)
        first = _item(manager, a).db_id
        _item(manager, a).status = QUEUE_STATE_READY
        manager.remove_item(a)
        store._executor.submit(lambda: None).result()
        manager.add_item(b)
        assert _item(manager, b).db_id != first

    def test_folder_with_leftover_row_gets_that_rows_number(self, make_manager, store, tmp_path):
        p = str(tmp_path / "g1")                                   # folder doesn't exist yet
        store.create_gallery_row(_dir(tmp_path, "other"), "other", "ready", "Main", 1)
        leftover = store.create_gallery_row(p, "g1", "ready", "Main", 2)
        manager = make_manager()                                   # load skips the missing folder
        os.mkdir(p)
        assert manager.add_item(p)
        assert _item(manager, p).db_id == leftover

    def test_adding_same_folder_twice_keeps_one_row(self, manager, store, tmp_path):
        p = _dir(tmp_path, "g1")
        assert manager.add_item(p) and not manager.add_item(p)
        assert _row_count(store) == 1


@pytest.mark.unit
class TestCreateGalleryRowsBatch:

    def test_rows_get_template_and_image_host(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        [gid] = store.create_gallery_rows([(p, "g1", "validating", "Main", 1, "my-template", "turbo")])
        assert gid == _row_id(store, p)
        assert _row(store, p, "template, image_host_id") == ("my-template", "turbo")

    def test_batch_returns_ids_in_order_in_one_job(self, store, tmp_path):
        paths = [_dir(tmp_path, f"g{i}") for i in range(20)]
        ids = store.create_gallery_rows([(p, os.path.basename(p), "validating", "Main", i, None, None)
                                         for i, p in enumerate(paths)])
        assert ids == [_row_id(store, p) for p in paths]

    def test_calling_from_the_save_thread_fails_loudly(self, store, tmp_path):
        p = _dir(tmp_path, "g1")
        future = store._executor.submit(lambda: store.create_gallery_row(p, "g1", "validating", "Main", 1))
        with pytest.raises(RuntimeError, match="save thread"):
            future.result(5)
