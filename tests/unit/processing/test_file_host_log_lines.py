"""File host log lines: one per event, naming the gallery, keeping the host's answer."""
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.processing.file_host_workers import FileHostWorker
from src.utils.format_utils import format_binary_rate, format_binary_size
from src.utils.log_entry import split_entry

pytestmark = pytest.mark.unit

MIB = 1024 * 1024


@pytest.fixture
def worker():
    with patch('src.processing.file_host_workers.get_config_manager') as cm, \
            patch('src.processing.file_host_workers.get_coordinator'), \
            patch('src.processing.file_host_workers.get_archive_manager'), \
            patch('src.processing.file_host_workers.QSettings'):
        names = {"katfile": "Katfile", "keep2share": "Keep2Share"}
        def host(h):
            cfg = Mock()
            cfg.name = names.get(h, h)
            return cfg
        cm.return_value.get_host.side_effect = host
        store = Mock()
        store.get_file_host_uploads.return_value = [{"id": 1, "retry_count": 0}]
        store.add_file_host_upload.return_value = 2
        store.get_family_completed_parts.return_value = []
        w = FileHostWorker("katfile", store)
        w.lines = []
        w.log_message[str, str].connect(lambda level, msg: w.lines.append((level, split_entry(msg))))
        yield w


@pytest.fixture
def gallery(tmp_path):
    folder = tmp_path / "Nubiles X"
    folder.mkdir()
    (folder / "a.jpg").write_bytes(b"x")
    return folder


def _archive(tmp_path, name, size):
    p = tmp_path / name
    with open(p, "wb") as f:
        f.truncate(size)
    return p


def _run(worker, gallery, parts, result=None, error=None, settings=None, defaults=None, db_id=1555,
         family=None):
    client = Mock()
    client.get_session_state.return_value = {'cookies': None, 'token': None, 'timestamp': 0}
    clock = {"t": 100.0}
    outcome = result or {
        'status': 'success', 'url': 'https://katfile.com/g10cyvcf13ni', 'file_id': 'g10cyvcf13ni'}

    def upload(*a, **k):
        clock["t"] += 7.71          # the transfer takes 7.71 s
        if error is not None:
            raise error
        return outcome
    client.upload_file.side_effect = upload
    settings = settings or {}
    host_config = Mock(require_file_hash=False)
    host_config.name = "Katfile"
    with patch.object(worker, '_get_or_create_archive', return_value=parts), \
            patch.object(worker, '_create_client', return_value=client), \
            patch('src.processing.file_host_workers.get_file_host_setting',
                  side_effect=lambda h, k, t=None: settings.get(k, 0)), \
            patch('src.utils.paths.load_user_defaults', return_value=defaults or {}), \
            patch('src.utils.metrics_store.get_metrics_store', return_value=Mock()), \
            patch('src.processing.file_host_workers.get_host_family', return_value=family), \
            patch('src.processing.file_host_workers.is_hash_copy_enabled', return_value=bool(family)), \
            patch('src.processing.file_host_workers.time.time', side_effect=lambda: clock["t"]):
        worker._process_upload(upload_id=1, db_id=db_id, gallery_path=str(gallery),
                               gallery_name="Nubiles X", host_name="katfile", host_config=host_config)
    return client


def _firsts(worker):
    return [first for _, (first, _) in worker.lines]


def test_start_and_success_lines(worker, gallery, tmp_path):
    size = int(165.2 * MIB)
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1555_Nubiles X.zip", size)])
    (lvl1, (first1, det1)), (lvl2, (first2, det2)) = worker.lines
    assert (first1, det1) == ("↑ #1555 Nubiles X",
                              ["File: Nubiles X.zip", f"Size: {format_binary_size(size, precision=2)}"])
    assert first2 == "✓ #1555 Nubiles X"
    assert "Link: https://katfile.com/g10cyvcf13ni" in det2
    speed = format_binary_rate(size / 7.71 / 1024, precision=2)
    assert any(d.startswith("Uploaded: ") and d.endswith(f"in 7.71 s ({speed})") for d in det2)


def test_deduplicated_success(worker, gallery, tmp_path):
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 1000)],
         result={'status': 'success', 'url': 'u', 'deduplication': True})
    _, (_, details) = worker.lines[-1]
    assert "Deduplicated: nothing sent" in details
    assert not any(d.startswith("Uploaded:") for d in details)


def test_split_upload_details(worker, gallery, tmp_path):
    parts = [_archive(tmp_path, "bbdrop_1_g.zip.001", 3000), _archive(tmp_path, "bbdrop_1_g.zip.002", 1000)]
    _run(worker, gallery, parts, defaults={'archive_split_enabled': True, 'archive_split_size_mb': 1})
    starts = [d for _, (f, d) in worker.lines if f.startswith("↑")]
    assert "Part: 1 of 2" in starts[0] and "Part: 2 of 2" in starts[1]
    assert any(d.startswith("Split: 2 parts (over your") for d in starts[0])
    assert not any(d.startswith("Split:") for d in starts[1])


def test_retry_line(worker, gallery, tmp_path):
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)],
         error=Exception("Forbidden: Access denied (403)"),
         settings={"auto_retry": True, "max_retries": 3})
    failures = [(lvl, f, d) for lvl, (f, d) in worker.lines if lvl != "debug" and not f.startswith("↑")]
    assert len(failures) == 1
    lvl, first, details = failures[0]
    assert first == "↻ #1555 Nubiles X — 403 Forbidden, retry 1 of 3"
    assert "Host said: Forbidden: Access denied (403)" in details
    assert not any("Upload failed for gallery" in f for f in _firsts(worker))


def test_final_failure_line(worker, gallery, tmp_path):
    worker.queue_store.get_file_host_uploads.return_value = [{"id": 1, "retry_count": 3}]
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)],
         error=Exception("Forbidden: Access denied (403)"),
         settings={"auto_retry": True, "max_retries": 3})
    failures = [(lvl, f, d) for lvl, (f, d) in worker.lines if lvl != "debug" and not f.startswith("↑")]
    assert len(failures) == 1
    lvl, first, details = failures[0]
    assert (lvl, first) == ("error", "✗ #1555 Nubiles X — 403 Forbidden")
    assert "Attempt: 4 of 4" in details


def test_html_error_stays_one_entry(worker, gallery, tmp_path):
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)],
         error=Exception("<html>\n<body>bad</body>\n</html>"))
    failures = [d for _, (f, d) in worker.lines if f.startswith("✗")]
    assert len(failures) == 1
    assert failures[0][:3] == ["Host said: <html>", "<body>bad</body>", "</html>"]


def test_hash_copy_success_note(worker, gallery, tmp_path):
    worker.queue_store.get_family_completed_parts.return_value = [
        {"host_name": "keep2share", "md5_hash": "abc", "part_number": 0}]
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)],
         result={'status': 'success', 'url': 'u', 'deduplication': True, 'hash_copy': True},
         family="k2s")
    assert _firsts(worker)[-1] == "✓ #1555 Nubiles X — copied from Keep2Share"


def test_no_number_when_db_id_none(worker, gallery, tmp_path):
    _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)], db_id=None)
    assert _firsts(worker)[0] == "↑ Nubiles X"


def test_dedup_only_miss_logs_failure(worker):
    row = {"id": 7, "gallery_fk": 1555, "gallery_path": "/x/Nubiles X", "host_name": "katfile",
           "gallery_name": "Nubiles X", "dedup_only": 1}
    with patch('src.processing.file_host_workers.get_host_family', return_value=None), \
            patch('src.processing.file_host_workers.is_hash_copy_enabled', return_value=False):
        worker._process_single_pending_row(row, host_config=Mock(name="cfg"))
    failures = [(lvl, f) for lvl, (f, _) in worker.lines if f.startswith("✗")]
    assert len(failures) == 1 and failures[0][1].startswith("✗ #1555 Nubiles X — ")


def test_non_retryable_failure_counts_one_attempt(worker, gallery, tmp_path):
    with patch.object(worker, '_is_retryable_error', return_value=False):
        _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)],
             error=Exception("Permission denied"), settings={"auto_retry": True, "max_retries": 3})
    fails = [d for _, (f, d) in worker.lines if f.startswith("✗")]
    assert len(fails) == 1 and "Attempt: 1 of 1" in fails[0]


def test_failure_logged_even_if_retry_lookup_fails(worker, gallery, tmp_path):
    worker.queue_store.get_file_host_uploads.side_effect = RuntimeError("database is locked")
    try:
        _run(worker, gallery, [_archive(tmp_path, "bbdrop_1_g.zip", 10)], error=Exception("boom"))
    except RuntimeError:
        pass
    assert any(f.startswith("✗ #1555 Nubiles X — boom") for _, (f, _) in worker.lines)


def test_cancel_with_nothing_uploading_has_no_none(worker):
    worker.current_db_id = None
    worker.current_host = None
    with patch('src.processing.file_host_workers.log') as mock_log:
        worker.cancel_current_upload()
    assert not any("#None" in c.args[0] for c in mock_log.call_args_list)
