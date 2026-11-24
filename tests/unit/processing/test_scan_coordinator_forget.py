"""ScanCoordinator.forget_inventories / set_rename_worker for the shared single-gallery checker."""

from unittest.mock import MagicMock

import pytest

from src.processing.scan_coordinator import ScanCoordinator

pytestmark = pytest.mark.unit


def _coord():
    return ScanCoordinator(store=MagicMock(), connection_limiter=MagicMock())


def test_forget_inventories_keeps_logins():
    coord = _coord()
    api_client, xfs_client = object(), object()
    coord._api_clients["rapidgator"] = api_client
    coord._xfs_clients["filedot"] = xfs_client
    coord._credential_hosts_loaded.update({"rapidgator", "filedot"})
    coord._k2s_inventory_by_host["keep2share"] = {"a": {}}
    coord._k2s_storage_by_host["keep2share"] = 10
    coord._xfs_inventory_by_host["filedot"] = {"b": object()}
    coord._xfs_storage_by_host["filedot"] = 20

    coord.forget_inventories()

    assert coord._k2s_inventory_by_host == {}
    assert coord._k2s_storage_by_host == {}
    assert coord._xfs_inventory_by_host == {}
    assert coord._xfs_storage_by_host == {}
    assert coord._api_clients == {"rapidgator": api_client}
    assert coord._xfs_clients == {"filedot": xfs_client}
    assert coord._credential_hosts_loaded == {"rapidgator", "filedot"}


def test_set_rename_worker_replaces_worker():
    coord = _coord()
    worker = MagicMock()
    coord.set_rename_worker(worker)
    assert coord._rename_worker is worker
    coord.set_rename_worker(None)
    assert coord._rename_worker is None
