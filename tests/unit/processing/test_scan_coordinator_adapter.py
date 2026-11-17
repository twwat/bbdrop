"""ScanCoordinator checks 1fichier galleries against one hourly file list."""

from unittest.mock import MagicMock, patch

import pytest

from src.network.file_manager.client import FileInfo
from src.network.hosts.onefichier import ListingNotAllowedYet, OneFichierAdapter
from src.processing.scan_coordinator import (
    HostScanJob,
    ScanCoordinator,
    _load_file_host_credentials,
)

pytestmark = pytest.mark.unit


def _job():
    return HostScanJob(host_type="file", host_id="1fichier", galleries=[
        {"db_id": 1, "file_ids": {"aaaaa11111": "https://1fichier.com/?aaaaa11111"}},
        {"db_id": 2, "file_ids": {"bbbbb22222": "https://1fichier.com/?bbbbb22222"}},
    ])


def _coord(client=None, progress=None):
    coord = ScanCoordinator(store=MagicMock(), connection_limiter=MagicMock(),
                            progress_callback=progress)
    if client is not None:
        coord._api_clients["1fichier"] = client
    return coord


def _file(fid):
    return FileInfo(id=fid, name=fid, is_folder=False)


def test_1fichier_job_checks_galleries_against_inventory():
    progress = MagicMock()
    coord = _coord(client=object(), progress=progress)
    with patch.object(OneFichierAdapter, "get_inventory",
                      return_value=({"aaaaa11111": _file("aaaaa11111")}, 0)):
        results = coord._run_job(_job())
    assert [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in results] == [
        (1, "file", "1fichier", "online", 1, 1),
        (2, "file", "1fichier", "offline", 0, 1),
    ]
    assert results[1][7] == '{"offline_urls": ["https://1fichier.com/?bbbbb22222"]}'
    assert progress.call_args_list[-1].args == ("file", "1fichier", 2, 2, 1, 2)


def test_not_allowed_yet_marks_nothing():
    coord = _coord(client=object())
    with patch.object(OneFichierAdapter, "get_inventory",
                      side_effect=ListingNotAllowedYet(1_800_003_600.0)), \
         patch("src.processing.scan_coordinator.log") as log:
        assert coord._run_job(_job()) == []
    assert any("next scan possible at" in str(c.args[0]) and c.kwargs["level"] == "info"
               for c in log.call_args_list)


def test_listing_failure_marks_nothing():
    coord = _coord(client=object())
    with patch.object(OneFichierAdapter, "get_inventory", side_effect=RuntimeError("boom")), \
         patch("src.processing.scan_coordinator.log") as log:
        assert coord._run_job(_job()) == []
    assert any("File list failed: boom" in str(c.args[0]) and c.kwargs["level"] == "error"
               for c in log.call_args_list)


def test_no_client_is_skipped_without_a_listing():
    coord = _coord()
    with patch.object(OneFichierAdapter, "get_inventory") as get_inv, \
         patch("src.processing.scan_coordinator.log") as log:
        assert coord._run_job(_job()) == []
    get_inv.assert_not_called()
    assert any("No credentials — skipping" in str(c.args[0]) and c.kwargs["level"] == "warning"
               for c in log.call_args_list)


def test_loader_builds_client_for_adapter_host():
    client = MagicMock(auth_token="KEY")
    with patch("src.processing.scan_coordinator.build_service_client",
               return_value=client) as build:
        api_clients, xfs = _load_file_host_credentials({"1fichier"})
    build.assert_called_once_with("1fichier")
    assert api_clients == {"1fichier": client} and xfs == {}


def test_k2s_and_xfs_jobs_unchanged():
    coord = _coord()
    with patch.object(ScanCoordinator, "_run_k2s_job", return_value=["k"]) as k2s, \
         patch.object(ScanCoordinator, "_run_xfs_web_job", return_value=["x"]) as xfs:
        assert coord._run_job(HostScanJob("file", "keep2share", [])) == ["k"]
        assert coord._run_job(HostScanJob("file", "filedot", [])) == ["x"]
    k2s.assert_called_once()
    xfs.assert_called_once()


def test_capped_listing_marks_nothing_and_says_why(tmp_path):
    import json

    from tests.unit.network.hosts.fake_client import FakeClient, onefichier_isolated

    answer = (200, {}, json.dumps({"status": "OK", "count": 3, "items": [
        {"url": "https://1fichier.com/?aaaaa11111", "filename": "a"}]}).encode())
    with onefichier_isolated(tmp_path):
        client = FakeClient([answer])
        coord = _coord(client=client)
        with patch("src.processing.scan_coordinator.log") as log:
            assert coord._run_job(_job()) == []
    assert any("1fichier returned 1 of 3 files — not marking anything offline" in str(c.args[0])
               and c.kwargs["level"] == "error" for c in log.call_args_list)
    assert len(client.calls) == 1


def test_scan_needs_premium_is_info_not_error():
    from src.network.hosts.base import NeedsPremium

    coord = _coord(client=object())
    with patch.object(OneFichierAdapter, "get_inventory",
                      side_effect=NeedsPremium("Needs Gofile Premium")), \
         patch("src.processing.scan_coordinator._host_label", return_value="Gofile"), \
         patch("src.processing.scan_coordinator.log") as log:
        assert coord._run_job(_job()) == []
    messages = [(c.args[0], c.kwargs["level"]) for c in log.call_args_list]
    assert ("Gofile: Needs Gofile Premium — link scan skipped", "info") in messages
    assert not any("File list failed" in m or lvl == "error" for m, lvl in messages)
