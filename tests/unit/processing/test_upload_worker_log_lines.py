"""Upload worker lines: ↑ when a gallery starts, one ✗ line for every way it can fail."""
from unittest.mock import MagicMock, Mock, patch

import pytest

from src.storage.queue_manager import GalleryQueueItem
from src.utils.log_entry import one_line, split_entry

pytestmark = pytest.mark.unit


def _worker():
    from src.processing.upload_workers import UploadWorker
    with patch('src.processing.upload_workers.RenameWorker'):
        worker = UploadWorker(Mock())
    worker.uploader = Mock()
    worker.uploader.config.name = "IMX.to"
    worker.uploader._has_credentials = True
    worker._current_host_id = "imx"
    worker.gallery_failed = MagicMock()
    worker.gallery_started = MagicMock()
    worker._emit_queue_stats = Mock()
    return worker


def _lines(mock_log):
    return [(c.kwargs.get("level"), split_entry(one_line(c.args[0]))) for c in mock_log.call_args_list]


def _upload(worker, item, engine_error=None):
    with patch('src.processing.upload_workers.log') as mock_log, \
            patch('src.processing.upload_workers.is_image_host_enabled', return_value=True), \
            patch('src.processing.upload_workers.execute_gallery_hooks', return_value={}), \
            patch('src.processing.upload_workers.get_image_host_setting', return_value=1), \
            patch.object(worker, '_run_upload_engine', side_effect=engine_error or (lambda *a, **k: None)), \
            patch.object(worker, '_process_upload_results'):
        worker.upload_gallery(item)
    return _lines(mock_log)


def test_start_line():
    item = GalleryQueueItem(path="/tmp/G", name="G", db_id=7, image_host_id="imx", total_images=3)
    lines = _upload(_worker(), item)
    starts = [(first, det) for _, (first, det) in lines if first.startswith("IMX.to: ↑")]
    assert starts == [("IMX.to: ↑ #7 G", ["Images: 3"])]


def test_folder_missing_line():
    item = GalleryQueueItem(path="/tmp/G", name="G", db_id=7, image_host_id="imx")
    lines = _upload(_worker(), item, engine_error=FileNotFoundError("gone"))
    fails = [(lvl, first, det) for lvl, (first, det) in lines if "✗" in first]
    assert len(fails) == 1
    lvl, first, details = fails[0]
    assert (lvl, first) == ("error", "IMX.to: ✗ #7 G — folder not found")
    assert "Folder: /tmp/G" in details


def test_missing_credentials_logs_failure():
    worker = _worker()
    worker.uploader._has_credentials = False
    item = GalleryQueueItem(path="/tmp/G", name="G", db_id=7, image_host_id="imx")
    cfg = Mock(requires_auth=True)
    cfg.name = "IMX.to"
    # Load the host registry's real names before the config manager is patched,
    # so the patch doesn't end up cached in the registry
    from src.core.host_registry import get_display_name
    get_display_name("imx")
    with patch('src.core.image_host_config.get_image_host_config_manager') as mgr:
        mgr.return_value.get_host.return_value = cfg
        lines = _upload(worker, item)
    fails = [first for _, (first, _) in lines if "✗" in first]
    assert fails == ["IMX.to: ✗ #7 G — no credentials set"]


def test_failed_video_gallery_logs_one_line():
    worker = _worker()
    item = GalleryQueueItem(path="/tmp/G", name="G", db_id=7, image_host_id="imx", status="upload_failed")
    worker._soft_stop_requested_for = None
    with patch('src.processing.upload_workers.log') as mock_log:
        worker._process_upload_results(item, {})
    assert not any("✗" in c.args[0] for c in mock_log.call_args_list)


def _skip_setup(current_status):
    worker = _worker()
    item = GalleryQueueItem(path="/tmp/G", name="G", db_id=7, image_host_id="imx", status="queued")
    qm = worker.queue_manager
    qm.update_item_status.return_value = False
    qm.get_item.return_value = Mock(status=current_status)
    worker.upload_started = MagicMock() if hasattr(worker, "upload_started") else None
    return worker, item, qm


def test_worker_skips_gallery_reset_to_ready():
    worker, item, qm = _skip_setup("ready")
    with patch('src.processing.upload_workers.log') as mock_log, \
            patch('src.processing.upload_workers.is_image_host_enabled', return_value=True), \
            patch('src.processing.upload_workers.execute_gallery_hooks', return_value={}), \
            patch('src.processing.upload_workers.get_image_host_setting', return_value=1), \
            patch.object(worker, '_run_upload_engine') as engine, \
            patch.object(worker, '_process_upload_results') as results:
        worker.upload_gallery(item)
    qm.update_item_status.assert_called_once_with("/tmp/G", "uploading", only_if="queued")
    engine.assert_not_called()
    results.assert_not_called()
    worker.gallery_started.emit.assert_not_called()
    worker.gallery_failed.emit.assert_not_called()
    qm.mark_upload_failed.assert_not_called()
    firsts = [split_entry(one_line(c.args[0]))[0] for c in mock_log.call_args_list]
    assert "Queue: ⚠ #7 G — skipped — set back to Ready before it started" in firsts \
        or any("skipped — set back to Ready before it started" in f and f.startswith("Queue:") for f in firsts)
    assert not any("↑" in f and f.startswith("IMX.to") for f in firsts)


def test_worker_resumes_gallery_already_uploading():
    worker, item, qm = _skip_setup("uploading")
    lines = _upload(worker, item)
    firsts = [first for _, (first, _) in lines]
    assert any(f.startswith("IMX.to: ↑") for f in firsts)
    assert not any("skipped" in f for f in firsts)
    worker.gallery_started.emit.assert_called()


def _skipped_lines(worker, item):
    return [first for _, (first, _) in _upload(worker, item) if first.startswith("Queue:")]


def test_skip_says_the_real_status():
    worker, item, qm = _skip_setup("paused")
    assert _skipped_lines(worker, item) == ["Queue: ⚠ #7 G — skipped — set back to Paused before it started"]


def test_skip_says_removed_when_item_is_gone():
    worker, item, qm = _skip_setup("ready")
    qm.get_item.return_value = None
    assert _skipped_lines(worker, item) == ["Queue: ⚠ #7 G — skipped — removed from the queue before it started"]


def test_reset_gallery_is_not_failed_by_credential_check():
    worker, item, qm = _skip_setup("ready")
    worker.uploader._has_credentials = False
    cfg = Mock(requires_auth=True)
    cfg.name = "IMX.to"
    with patch('src.core.image_host_config.get_image_host_config_manager') as mgr:
        mgr.return_value.get_host.return_value = cfg
        _upload(worker, item)
    qm.mark_upload_failed.assert_not_called()
    worker.gallery_failed.emit.assert_not_called()
