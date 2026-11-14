"""Factory for creating file manager clients.

Routes host_id to the appropriate FileManagerClient subclass.
API-key hosts get a shared service client (keyring credentials, the host's proxy).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from src.network.file_manager.client import FileManagerClient
from src.network.file_manager.k2s_client import K2S_API_BASES
from src.network.service_client import build_service_client
from src.utils.logger import log

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient

# Host IDs that support file management
K2S_FAMILY = set(K2S_API_BASES.keys())
# Session-based hosts: their file managers ride the upload worker's login.
# The one list — the controller, worker and scan import it.
SESSION_HOSTS = {"filespace", "filedot", "filejoker"}

SUPPORTED_HOSTS = K2S_FAMILY | {"rapidgator", "katfile"} | SESSION_HOSTS


def create_file_manager_client(
    host_id: str,
    *,
    file_host_client: Optional["FileHostClient"] = None,
) -> FileManagerClient:
    """Create a file manager client for the given host.

    Args:
        host_id: Host identifier (e.g. 'keep2share', 'rapidgator').
        file_host_client: Required for filedot, filespace and filejoker — the
            running upload worker's FileHostClient. The file manager client
            delegates all HTTP to it so proxy, bandwidth counter, session
            reuse, and reauth flow through the same pipeline as uploads. For
            the API hosts (K2S family, RapidGator, Katfile) it is optional:
            without it a service client is built from the keyring, with the
            host's proxy and the app's bandwidth counter.

    Returns:
        A FileManagerClient instance.

    Raises:
        ValueError: If host is unsupported, credentials missing, or a
            session-based host was requested without a live FileHostClient.
    """
    if host_id not in SUPPORTED_HOSTS:
        raise ValueError(f"File manager not supported for host: {host_id}")

    # Session hosts require a live FileHostClient from the running upload
    # worker — without it, we have no authenticated session and would hit
    # a login page.
    if host_id in SESSION_HOSTS and file_host_client is None:
        from src.core.host_registry import get_display_name
        pretty = get_display_name(host_id)
        raise ValueError(
            f"Enable {pretty} in File Hosts settings — the file "
            "manager uses the upload worker's session."
        )

    # API hosts (k2s family, rapidgator, katfile) don't need a worker: build
    # the host's client from the keyring (raises ValueError without credentials).
    if host_id not in SESSION_HOSTS:
        fhc = file_host_client or build_service_client(host_id)

        if host_id in K2S_FAMILY:
            from src.network.file_manager.k2s_client import K2SFileManagerClient
            return K2SFileManagerClient(host_id=host_id, file_host_client=fhc)

        if host_id == "rapidgator":
            from src.network.file_manager.rapidgator_client import RapidgatorFileManagerClient

            def _refresh_token() -> Optional[str]:
                # Clears the cached token, logs in again, stores the new one.
                fhc._refresh_auth_token()
                return fhc.auth_token

            return RapidgatorFileManagerClient(fhc, refresh_token=_refresh_token)

        if host_id == "katfile":
            from src.network.file_manager.xfs_client import XFSFileManagerClient
            return XFSFileManagerClient(host_id="katfile", file_host_client=fhc)

    if host_id == "filespace":
        from src.network.file_manager.filespace_client import FilespaceFileManagerClient
        # file_host_client is guaranteed non-None by the early-return above
        assert file_host_client is not None
        return FilespaceFileManagerClient(file_host_client=file_host_client)

    if host_id == "filedot":
        from src.network.file_manager.filedot_client import FiledotFileManagerClient
        # file_host_client is guaranteed non-None by the early-return above
        assert file_host_client is not None
        return FiledotFileManagerClient(file_host_client=file_host_client)

    if host_id == "filejoker":
        from src.network.file_manager.filejoker_client import FilejokerFileManagerClient
        assert file_host_client is not None
        return FilejokerFileManagerClient(file_host_client=file_host_client)

    raise ValueError(f"No file manager client for host: {host_id}")


def load_auth_token(host_id: str) -> Optional[str]:
    """Return the host's API key / token, or None when it can't be built.

    Temporary: link scans still call this until they take a service client
    themselves. It builds the same client the file manager now uses, so the
    token comes from one place (keyring, token cache, then login).
    """
    try:
        return build_service_client(host_id).auth_token
    except Exception as e:
        from src.core.host_registry import get_display_name
        log(f"{get_display_name(host_id)}: Failed to load credentials: {e}",
            level="warning", category="file_manager")
    return None


def get_supported_hosts() -> list[str]:
    """Return list of host IDs that support file management."""
    return sorted(SUPPORTED_HOSTS)


def is_host_supported(host_id: str) -> bool:
    """Check if a host supports file management."""
    return host_id in SUPPORTED_HOSTS
