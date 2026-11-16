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
