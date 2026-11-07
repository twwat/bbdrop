"""Tests for FileHostWorker._try_family_mirror()."""
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from src.storage.database import QueueStore
from src.processing.file_host_workers import FileHostWorker


def _np(path: str) -> str:
    """Normalize a POSIX test literal to this platform's path form so it
    matches what QueueStore.add_file_host_upload actually stores."""
    return os.path.normpath(path)


@pytest.fixture
def store():
    with tempfile.TemporaryDirectory() as d:
        yield QueueStore(str(Path(d) / "test.db"))


@pytest.fixture(autouse=True)
def patch_worker_deps():
    """Patch out external dependencies so FileHostWorker can be instantiated."""
    with patch('src.processing.file_host_workers.get_config_manager') as mock_cfg, \
         patch('src.processing.file_host_workers.get_coordinator'), \
         patch('src.processing.file_host_workers.get_archive_manager'), \
         patch('src.processing.file_host_workers.QSettings'):
        mock_config = Mock()
        mock_config.name = "FileBoom"
        mock_cfg.return_value.get_host.return_value = mock_config
        yield


@pytest.fixture
def worker(store):
    w = FileHostWorker(host_id="fileboom", queue_store=store)
    return w


@pytest.fixture
def client():
    c = MagicMock()
    c.try_create_by_hash = MagicMock(return_value={"status": "success", "url": "https://example/1"})
    return c


def _seed_primary_parts(store, gallery_path, host, part_defs):
    """Seed completed primary rows. part_defs = [(part_num, md5, file_name), ...]"""
    ids = []
    for part_num, md5, file_name in part_defs:
        uid = store.add_file_host_upload(
            gallery_path=gallery_path,
            host_name=host,
            status="completed",
            part_number=part_num,
        )
        store.update_file_host_upload(uid, md5_hash=md5, file_name=file_name)
        ids.append(uid)
    return ids


class TestTryFamilyMirror:
    def test_single_part_success(self, worker, store, client):
        path = _np("/tmp/mg1")
        _seed_primary_parts(store, path, "keep2share", [(0, "m0", "gallery.zip")])
        secondary_id = store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is True
        client.try_create_by_hash.assert_called_once_with("m0", "gallery.zip")

        final = store.get_file_host_uploads(path)
        fb_row = next(r for r in final if r["host_name"] == "fileboom")
        assert fb_row["status"] == "completed"
        assert fb_row["deduped"] == 1

    def test_split_archive_creates_mirror_part_rows(self, worker, store, client):
        path = _np("/tmp/mg2")
        _seed_primary_parts(
            store, path, "keep2share",
            [(0, "m0", "g.part0.zip"), (1, "m1", "g.part1.zip"), (2, "m2", "g.part2.zip")],
        )
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is True
        # Three dedup calls — one per primary part
        assert client.try_create_by_hash.call_count == 3

        fb_rows = [r for r in store.get_file_host_uploads(path) if r["host_name"] == "fileboom"]
        # Three fileboom rows (part 0, 1, 2)
        assert len(fb_rows) == 3
        for r in fb_rows:
            assert r["status"] == "completed"
            assert r["deduped"] == 1
        # Parts 1 and 2 should carry dedup_only=1; part 0 (original head row) may be either
        part1 = next(r for r in fb_rows if r["part_number"] == 1)
        part2 = next(r for r in fb_rows if r["part_number"] == 2)
        assert part1["dedup_only"] == 1
        assert part2["dedup_only"] == 1

    def test_dedup_miss_on_any_part_aborts(self, worker, store):
        path = _np("/tmp/mg3")
        _seed_primary_parts(
            store, path, "keep2share",
            [(0, "m0", "g.part0.zip"), (1, "m1", "g.part1.zip")],
        )
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        client = MagicMock()
        # First part matches, second does not
        client.try_create_by_hash.side_effect = [
            {"status": "success", "url": "https://example/0"},
            None,
        ]

        ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is False

    def test_empty_primary_set_returns_false(self, worker, store, client):
        path = _np("/tmp/mg4")
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is False
        client.try_create_by_hash.assert_not_called()

    def test_non_family_host_returns_false(self, worker, store, client):
        # Worker for a non-family host shouldn't mirror anything
        non_family_worker = FileHostWorker(host_id="rapidgator", queue_store=store)
        path = _np("/tmp/mg5")
        store.add_file_host_upload(path, "rapidgator", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="rapidgator")[0]

        ok = non_family_worker._try_family_mirror(row, client, family=None)
        assert ok is False

    def test_partial_mirror_failure_leaves_head_row_pending(self, worker, store):
        """When dedup succeeds for part 0 but fails for part 1, the head row
        must remain `pending` so the caller can fall through to full upload."""
        path = _np("/tmp/mg_partial")
        _seed_primary_parts(
            store, path, "keep2share",
            [(0, "m0", "g.part0.zip"), (1, "m1", "g.part1.zip")],
        )
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        client = MagicMock()
        client.try_create_by_hash.side_effect = [
            {"status": "success", "url": "https://x/0"},
            None,  # part 1 misses
        ]

        ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is False

        # Head row must still be pending — nothing committed yet.
        fb_rows = [r for r in store.get_file_host_uploads(path) if r["host_name"] == "fileboom"]
        assert len(fb_rows) == 1, "No secondary rows should have been created"
        assert fb_rows[0]["status"] == "pending"
        assert not fb_rows[0]["deduped"]

    def test_mirror_excludes_own_host_from_sibling_parts(self, worker, store, client):
        """If the worker's own host has a prior completed row, it should NOT
        be treated as a sibling part for mirroring purposes."""
        path = _np("/tmp/mg_self")
        # Fileboom has a prior completed row (e.g., from a previous run)
        _seed_primary_parts(store, path, "fileboom", [(0, "m_fb", "g.zip")])
        # A new pending fileboom row is being processed now
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        ok = worker._try_family_mirror(row, client, family="k2s")
        # No sibling parts (only self), so mirror returns False
        assert ok is False
        client.try_create_by_hash.assert_not_called()

    @staticmethod
    def _seed_md5less_k2s(store, path, download_url="https://k2s.cc/file/abc123/g.zip",
                          file_id="user123"):
        uid = store.add_file_host_upload(
            path, "keep2share", status="completed", part_number=0
        )
        store.update_file_host_upload(
            uid, file_name="g.zip", download_url=download_url, file_id=file_id
        )  # md5_hash stays NULL: never fetched
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        return uid, store.get_pending_file_host_uploads(host_name="fileboom")[0]

    @staticmethod
    def _md5_of(store, path, host):
        return next(r for r in store.get_file_host_uploads(path)
                    if r["host_name"] == host)["md5_hash"]

    def test_missing_md5_is_fetched_then_copied(self, worker, store, client):
        path = _np("/tmp/mg_fetch")
        _, row = self._seed_md5less_k2s(store, path)
        with patch("src.processing.file_host_workers.FileHostClient.fetch_md5_for_host",
                   return_value="m1") as fetch:
            ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is True
        fetch.assert_called_once()
        assert fetch.call_args.args[:2] == ("keep2share", "abc123")
        client.try_create_by_hash.assert_called_once_with("m1", "g.zip")
        assert self._md5_of(store, path, "keep2share") == "m1"

    def test_md5_fetch_none_falls_back(self, worker, store, client):
        path = _np("/tmp/mg_none")
        _, row = self._seed_md5less_k2s(store, path)
        with patch("src.processing.file_host_workers.FileHostClient.fetch_md5_for_host",
                   return_value=None):
            ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is False
        client.try_create_by_hash.assert_not_called()
        assert self._md5_of(store, path, "keep2share") is None

    def test_md5_fetch_exception_falls_back(self, worker, store, client):
        path = _np("/tmp/mg_raise")
        _, row = self._seed_md5less_k2s(store, path)
        with patch("src.processing.file_host_workers.FileHostClient.fetch_md5_for_host",
                   side_effect=RuntimeError("api down")):
            ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is False
        client.try_create_by_hash.assert_not_called()
        assert self._md5_of(store, path, "keep2share") is None

    def test_missing_md5_without_any_id_falls_back(self, worker, store, client):
        """No download_url: the user-facing file_id is NOT a getFilesInfo id."""
        path = _np("/tmp/mg_noid")
        _, row = self._seed_md5less_k2s(store, path, download_url=None)
        with patch("src.processing.file_host_workers.FileHostClient.fetch_md5_for_host",
                   return_value="m1") as fetch:
            ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is False
        fetch.assert_not_called()
        client.try_create_by_hash.assert_not_called()

    def test_md5_present_is_not_refetched(self, worker, store, client):
        path = _np("/tmp/mg_have")
        _seed_primary_parts(store, path, "keep2share", [(0, "m0", "g.zip")])
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]
        with patch("src.processing.file_host_workers.FileHostClient.fetch_md5_for_host",
                   return_value="other") as fetch:
            ok = worker._try_family_mirror(row, client, family="k2s")
        assert ok is True
        fetch.assert_not_called()
        client.try_create_by_hash.assert_called_once_with("m0", "g.zip")


class TestWorkerUploadLoopFamilyBranch:
    """Test the wiring of _try_family_mirror into the worker's main upload flow.

    We call _process_single_pending_row directly with a mock client so we can
    control try_create_by_hash responses without running the full QThread loop.
    """

    @pytest.fixture(autouse=True)
    def _hash_copies_on(self, monkeypatch):
        """These tests cover hosts that try hash copies (the old all-on rule)."""
        monkeypatch.setattr(
            "src.processing.file_host_workers.is_hash_copy_enabled", lambda host: True
        )

    def test_pre_upload_branch_short_circuits_on_mirror_success(
        self, worker, store, client, monkeypatch
    ):
        path = _np("/tmp/lp1")
        _seed_primary_parts(store, path, "keep2share", [(0, "m0", "g.zip")])
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        archive_mgr_called = []
        monkeypatch.setattr(
            worker, "_get_or_create_archive",
            lambda *a, **kw: archive_mgr_called.append(True),
            raising=False,
        )

        settled_events = []
        worker.host_gallery_settled.connect(
            lambda gid, host, success: settled_events.append((gid, host, success))
        )
        # Call the per-row helper directly with a mock client
        worker._process_single_pending_row(row, client)

        assert archive_mgr_called == []  # never asked for archive
        assert settled_events == [(row["gallery_fk"], "fileboom", True)]
        final = next(
            r for r in store.get_file_host_uploads(path) if r["host_name"] == "fileboom"
        )
        assert final["status"] == "completed"
        assert final["deduped"] == 1

    def test_mirror_miss_is_not_retried_by_the_full_upload(
        self, worker, store, monkeypatch
    ):
        """A hash the mirror already tried must not be tried again before uploading.

        Each try waits ~60s for a copy that FileBoom never fills in, so a second
        try doubled the wasted time (2026-10-24).
        """
        path = _np("/tmp/lp_once")
        _seed_primary_parts(store, path, "keep2share", [(0, "m0", "g.zip")])
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        client = MagicMock()
        client.try_create_by_hash = MagicMock(return_value=None)  # miss
        upload_kwargs = {}
        monkeypatch.setattr(worker, "_process_upload",
                            lambda **kw: upload_kwargs.update(kw))

        worker._process_single_pending_row(row, client)

        client.try_create_by_hash.assert_called_once_with("m0", "g.zip")
        assert upload_kwargs["skip_hash_md5s"] == {"m0"}
        assert worker._sibling_md5s_by_part(
            row["gallery_fk"], "fileboom", "k2s", skip=upload_kwargs["skip_hash_md5s"]
        ) == {}

    def test_sibling_md5s_kept_when_mirror_never_tried_them(self, worker, store):
        path = _np("/tmp/lp_untried")
        _seed_primary_parts(store, path, "keep2share", [(0, "m0", "g.zip")])
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        assert worker._sibling_md5s_by_part(
            row["gallery_fk"], "fileboom", "k2s", skip=set()
        ) == {0: "m0"}

    def test_dedup_only_row_fails_terminally_on_mirror_miss(
        self, worker, store, monkeypatch
    ):
        path = _np("/tmp/lp2")
        # No primary rows exist — mirror will miss
        store.add_file_host_upload(
            path, "fileboom", status="pending", part_number=0, dedup_only=1
        )
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        archive_mgr_called = []
        monkeypatch.setattr(
            worker, "_get_or_create_archive",
            lambda *a, **kw: archive_mgr_called.append(True),
            raising=False,
        )

        client = MagicMock()
        client.try_create_by_hash = MagicMock(return_value=None)  # miss

        settled_events = []
        worker.host_gallery_settled.connect(
            lambda gid, host, success: settled_events.append((gid, host, success))
        )
        failed_events = []

        def on_failed(gid, host, error, gallery_path):
            status = next(r for r in store.get_file_host_uploads(path)
                          if r["host_name"] == "fileboom")["status"]
            failed_events.append((gid, host, gallery_path, status, bool(error)))

        worker.upload_failed.connect(on_failed)
        worker._process_single_pending_row(row, client)

        assert archive_mgr_called == []
        assert settled_events == [(row["gallery_fk"], "fileboom", False)]
        # Reported as a failure, after the row is written, so the GUI's
        # gallery completion check sees it as final.
        assert failed_events == [(row["gallery_fk"], "fileboom", path, "failed", True)]
        final = next(
            r for r in store.get_file_host_uploads(path) if r["host_name"] == "fileboom"
        )
        assert final["status"] == "failed"

    def test_aggregate_signal_emitted_even_if_process_upload_raises(
        self, worker, store, monkeypatch
    ):
        """host_gallery_settled must fire from finally block, even on exception."""
        path = _np("/tmp/lp_exc")
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        # Non-family context: disable feature, so we skip the mirror branch
        # and go straight to the full-upload path (where we'll raise).
        import src.processing.file_host_workers as fhw
        monkeypatch.setattr(fhw, "is_hash_copy_enabled", lambda host: False)

        def boom(*a, **kw):
            raise RuntimeError("simulated upload crash")
        monkeypatch.setattr(worker, "_process_upload", boom)

        settled = []
        worker.host_gallery_settled.connect(
            lambda gid, host, success: settled.append((gid, host, success))
        )
        with pytest.raises(RuntimeError):
            worker._process_single_pending_row(row, client=None, host_config=MagicMock())

        assert settled == [(row["gallery_fk"], "fileboom", False)]


class TestHashCopySwitchedOff:
    """A host whose hash copy switch is off uploads normally."""

    @pytest.fixture(autouse=True)
    def _fileboom_off(self, monkeypatch):
        monkeypatch.setattr(
            "src.processing.file_host_workers.is_hash_copy_enabled",
            lambda host: host != "fileboom",
        )

    def test_off_host_skips_mirror(self, worker, store, client, monkeypatch):
        path = _np("/tmp/off1")
        _seed_primary_parts(store, path, "keep2share", [(0, "m0", "g.zip")])
        store.add_file_host_upload(path, "fileboom", status="pending", part_number=0)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        mirror = MagicMock(return_value=True)
        monkeypatch.setattr(worker, "_try_family_mirror", mirror)
        upload_kwargs = {}
        monkeypatch.setattr(worker, "_process_upload",
                            lambda **kw: upload_kwargs.update(kw))

        worker._process_single_pending_row(row, client)

        mirror.assert_not_called()
        client.try_create_by_hash.assert_not_called()
        assert upload_kwargs["skip_hash_md5s"] == set()

    def test_off_host_unblocked_row_uploads_without_hash(
        self, worker, store, client, tmp_path
    ):
        """Review Focus 1: queued blocked while ON, unblocked after being switched OFF."""
        gallery = tmp_path / "off2"
        gallery.mkdir()
        (gallery / "a.jpg").write_bytes(b"img")
        path = str(gallery)
        k2s_ids = _seed_primary_parts(store, path, "keep2share", [(0, "m0", "g.zip")])
        fb_id = store.add_file_host_upload(
            path, "fileboom", status="blocked", part_number=0,
            blocked_by_upload_id=k2s_ids[0],
        )
        store.update_file_host_upload(fb_id, status="pending", blocked_by_upload_id=None)
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        archive = tmp_path / "g.zip"
        archive.write_bytes(b"zip")
        worker._create_client = MagicMock(return_value=client)
        worker._get_or_create_archive = MagicMock(return_value=[archive])
        client.upload_file = MagicMock(return_value={
            "status": "success", "url": "https://fileboom.me/file/x/g.zip",
            "upload_id": "x", "file_id": "x",
        })

        host_config = MagicMock()
        host_config.require_file_hash = False  # K2S family: md5 only from siblings
        worker._process_single_pending_row(row, client=None, host_config=host_config)

        client.try_create_by_hash.assert_not_called()
        assert client.upload_file.called
        for call in client.upload_file.call_args_list:
            assert not call.kwargs.get("md5_hash")

    def test_off_host_leftover_dedup_only_fails_with_clear_message(
        self, worker, store, client
    ):
        path = _np("/tmp/off3")
        _seed_primary_parts(store, path, "tezfiles", [(0, "m0", "g.zip")])
        store.add_file_host_upload(
            path, "fileboom", status="pending", part_number=0, dedup_only=1
        )
        row = store.get_pending_file_host_uploads(host_name="fileboom")[0]

        settled, failed = [], []
        worker.host_gallery_settled.connect(lambda g, h, ok: settled.append(ok))
        worker.upload_failed.connect(lambda g, h, err, p: failed.append(err))
        host_config = MagicMock()
        host_config.name = "FileBoom"

        worker._process_single_pending_row(row, client, host_config=host_config)

        client.try_create_by_hash.assert_not_called()
        final = next(r for r in store.get_file_host_uploads(path)
                     if r["host_name"] == "fileboom")
        assert final["status"] == "failed"
        assert final["error_message"] == "Hash copies to FileBoom are off"
        assert failed == ["Hash copies to FileBoom are off"]
        assert settled == [False]
