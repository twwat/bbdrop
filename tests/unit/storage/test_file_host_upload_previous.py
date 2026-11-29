"""A reupload keeps the host's previous link until the new upload succeeds."""
import os
import sqlite3

import pytest

from src.storage.database import QueueStore


@pytest.fixture
def store(tmp_path):
    return QueueStore(db_path=str(tmp_path / "t.db"))


@pytest.fixture
def gallery(tmp_path):
    g = str(tmp_path / "g1")
    os.makedirs(g)
    return g


OLD_URL = "https://host.example/file/old"


def _completed(store, gallery, host="rapidgator", part=0, url=OLD_URL):
    upload_id = store.add_file_host_upload(gallery, host, status="pending", part_number=part)
    store.update_file_host_upload(
        upload_id, status="completed", finished_ts=1000 + part,
        download_url=url, file_id=f"id{part}", file_name=f"g1.part{part}.zip",
        md5_hash=f"md5-{part}",
    )
    return upload_id


def _rows(store, gallery, host="rapidgator"):
    return sorted(
        (r for r in store.get_file_host_uploads(gallery) if r["host_name"] == host),
        key=lambda r: r["part_number"],
    )


def _saved_count(store):
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM file_host_upload_previous").fetchone()[0]
    finally:
        conn.close()


def test_requeue_completed_keeps_previous_until_success(store, gallery):
    _completed(store, gallery)

    new_id = store.queue_file_host_upload(gallery, "rapidgator", status="pending")

    rows = _rows(store, gallery)
    assert len(rows) == 1
    assert rows[0]["id"] == new_id
    assert rows[0]["status"] == "pending"
    assert not rows[0]["download_url"]
    assert _saved_count(store) == 1


@pytest.mark.parametrize("end_status", ["failed", "cancelled"])
def test_failed_reupload_restores_previous_links(store, gallery, end_status):
    _completed(store, gallery)
    new_id = store.queue_file_host_upload(gallery, "rapidgator")
    store.update_file_host_upload(new_id, status="uploading", started_ts=2000)

    store.update_file_host_upload(
        new_id, status=end_status, finished_ts=2001, error_message="Host said no"
    )

    rows = _rows(store, gallery)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "completed"
    assert row["download_url"] == OLD_URL
    assert row["file_id"] == "id0"
    assert row["md5_hash"] == "md5-0"
    assert row["finished_ts"] == 1000
    assert row["error_message"] == "Reupload failed: Host said no"
    assert _saved_count(store) == 0


def test_successful_reupload_drops_previous(store, gallery):
    _completed(store, gallery)
    new_id = store.queue_file_host_upload(gallery, "rapidgator")

    store.update_file_host_upload(
        new_id, status="completed", finished_ts=3000, download_url="https://host.example/new"
    )

    assert _saved_count(store) == 0
    assert _rows(store, gallery)[0]["download_url"] == "https://host.example/new"


def test_requeue_drops_old_extra_parts_and_failure_restores_them(store, gallery):
    _completed(store, gallery, part=0)
    _completed(store, gallery, part=1, url="https://host.example/file/old-part1")

    new_id = store.queue_file_host_upload(gallery, "rapidgator")

    assert [r["part_number"] for r in _rows(store, gallery)] == [0]

    store.update_file_host_upload(new_id, status="failed", error_message="boom")

    rows = _rows(store, gallery)
    assert [r["part_number"] for r in rows] == [0, 1]
    assert rows[0]["id"] == new_id  # the worker's upload id stays valid
    assert rows[1]["download_url"] == "https://host.example/file/old-part1"
    assert all(r["status"] == "completed" for r in rows)


def test_requeue_of_failed_row_saves_nothing(store, gallery):
    upload_id = store.add_file_host_upload(gallery, "rapidgator")
    store.update_file_host_upload(upload_id, status="failed", error_message="first try")

    new_id = store.queue_file_host_upload(gallery, "rapidgator")
    assert _saved_count(store) == 0

    store.update_file_host_upload(new_id, status="failed", error_message="second try")
    row = _rows(store, gallery)[0]
    assert row["status"] == "failed"
    assert row["error_message"] == "second try"


def test_worker_part_rows_unaffected(store, gallery):
    _completed(store, gallery)
    store.queue_file_host_upload(gallery, "rapidgator")

    store.add_file_host_upload(gallery, "rapidgator", status="uploading", part_number=2)

    assert _saved_count(store) == 1
    assert [r["part_number"] for r in _rows(store, gallery)] == [0, 2]


def test_other_hosts_untouched(store, gallery):
    _completed(store, gallery, host="rapidgator")
    _completed(store, gallery, host="keep2share", url="https://k2s.example/x")

    new_id = store.queue_file_host_upload(gallery, "rapidgator")
    store.update_file_host_upload(new_id, status="failed", error_message="x")

    k2s = _rows(store, gallery, host="keep2share")
    assert k2s[0]["download_url"] == "https://k2s.example/x"
    assert k2s[0]["error_message"] is None


def test_deleting_the_upload_drops_its_saved_links(store, gallery):
    _completed(store, gallery)
    new_id = store.queue_file_host_upload(gallery, "rapidgator")

    store.delete_file_host_upload(new_id)
    assert _saved_count(store) == 0

    later_id = store.queue_file_host_upload(gallery, "rapidgator")
    store.update_file_host_upload(later_id, status="failed", error_message="x")
    row = _rows(store, gallery)[0]
    assert row["status"] == "failed"
    assert not row["download_url"]
