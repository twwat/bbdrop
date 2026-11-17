"""Registry of file host adapters.

Each loader holds a literal import so PyInstaller can see the module. Nothing
here runs at import time: an adapter module is imported on first get_adapter().
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Callable, Dict, FrozenSet, Optional, Type

if TYPE_CHECKING:
    from src.core.file_host_config import HostConfig
    from src.network.hosts.base import FileHostAdapter

# host_id -> function returning the adapter class (literal import inside).
_LOADERS: Dict[str, Callable[[], Type["FileHostAdapter"]]] = {}


def _load_onefichier() -> Type["FileHostAdapter"]:
    from src.network.hosts.onefichier import OneFichierAdapter
    return OneFichierAdapter


_LOADERS["1fichier"] = _load_onefichier


def _load_gofile() -> Type["FileHostAdapter"]:
    from src.network.hosts.gofile import GofileAdapter
    return GofileAdapter


_LOADERS["gofile"] = _load_gofile

_instances: Dict[str, "FileHostAdapter"] = {}
_lock = threading.Lock()


def get_adapter(host_id: Optional[str]) -> Optional["FileHostAdapter"]:
    """The adapter for a host id, or None when the host has none.

    One instance per id, created on first call. An import error in the loader
    propagates.
    """
    if not host_id or host_id not in _LOADERS:
        return None
    with _lock:
        adapter = _instances.get(host_id)
        if adapter is None:
            adapter = _LOADERS[host_id]()()
            _instances[host_id] = adapter
        return adapter


def adapter_host_ids() -> FrozenSet[str]:
    """Ids of hosts that have an adapter (imports nothing)."""
    return frozenset(_LOADERS)


def supports_user_info(host_id: Optional[str], config: "HostConfig") -> bool:
    adapter = get_adapter(host_id)
    if adapter is not None:
        return adapter.has_user_info
    return bool(getattr(config, "user_info_url", None))


def supports_delete(host_id: Optional[str], config: "HostConfig") -> bool:
    adapter = get_adapter(host_id)
    if adapter is not None:
        return adapter.can_delete
    return bool(getattr(config, "delete_url", None))


def supports_storage(host_id: Optional[str], config: "HostConfig") -> bool:
    adapter = get_adapter(host_id)
    if adapter is not None:
        return adapter.has_user_info
    return bool(
        getattr(config, "user_info_url", None)
        and (getattr(config, "storage_left_path", None) or getattr(config, "storage_regex", None))
    )


def network_check_url(host_id: Optional[str], config: "HostConfig") -> str:
    adapter = get_adapter(host_id)
    if adapter is not None:
        return adapter.api_url
    return (
        getattr(config, "user_info_url", None)
        or getattr(config, "login_url", None)
        or getattr(config, "upload_endpoint", None)
        or ""
    )
