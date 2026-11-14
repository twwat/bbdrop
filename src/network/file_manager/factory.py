"""Factory for creating file manager clients.

Routes host_id to the appropriate FileManagerClient subclass.
Handles credential loading from the OS keyring.
"""

from __future__ import annotations

from typing import Optional

from src.network.file_manager.client import FileManagerClient
from src.network.file_manager.k2s_client import K2S_API_BASES
from src.utils.logger import log

# Host IDs that support file management
K2S_FAMILY = set(K2S_API_BASES.keys())
# Session-based hosts: their file managers ride the upload worker's login.
# The one list — the controller, worker and scan import it.
SESSION_HOSTS = {"filespace", "filedot", "filejoker"}

SUPPORTED_HOSTS = K2S_FAMILY | {"rapidgator", "katfile"} | SESSION_HOSTS


def create_file_manager_client(
    host_id: str,
    auth_token: Optional[str] = None,
    *,
    file_host_client: Optional["FileHostClient"] = None,
) -> FileManagerClient:
    """Create a file manager client for the given host.

    Args:
        host_id: Host identifier (e.g. 'keep2share', 'rapidgator').
        auth_token: Pre-decrypted auth token/API key. If None, loads from keyring.
        file_host_client: Required for filedot and filespace — the running
            upload worker's FileHostClient. The file manager client delegates
            all HTTP to it so proxy, bandwidth counter, session reuse, and
            reauth flow through the same pipeline as uploads.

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
        from src.core.file_host_config import get_config_manager
        host_config = get_config_manager().get_host(host_id)
        pretty = host_config.name if host_config else host_id
        raise ValueError(
            f"Enable {pretty} in File Hosts settings — the file "
            "manager uses the upload worker's session."
        )

    # Load credentials for hosts that still use the keyring-based path
    # (k2s family, rapidgator, katfile). Session-based hosts short-
    # circuited above via the SESSION_HOSTS guard.
    if not auth_token and host_id not in SESSION_HOSTS:
        auth_token = load_auth_token(host_id)
    if not auth_token and host_id not in SESSION_HOSTS:
        raise ValueError(f"No credentials available for {host_id}")

    if host_id in K2S_FAMILY:
        from src.network.file_manager.k2s_client import K2SFileManagerClient
        return K2SFileManagerClient(host_id=host_id, access_token=auth_token)

    if host_id == "rapidgator":
        from src.network.file_manager.rapidgator_client import RapidgatorFileManagerClient
        return RapidgatorFileManagerClient(
            token=auth_token,
            refresh_token=_refresh_rapidgator_token,
        )

    if host_id == "katfile":
        from src.network.file_manager.xfs_client import XFSFileManagerClient
        return XFSFileManagerClient(host_id="katfile", api_key=auth_token)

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
    """Load and decrypt auth token from OS keyring.

    For K2S-family and Katfile (api_key auth), the decrypted credential IS the token.
    For RapidGator (token_login), tries token cache first, then logs in.
    """
    if host_id == "rapidgator":
        return _load_rapidgator_token()

    try:
        from src.utils.credentials import get_credential, decrypt_password

        encrypted = get_credential(f"file_host_{host_id}_credentials")
        if encrypted:
            return decrypt_password(encrypted)
    except Exception as e:
        from src.core.host_registry import get_display_name
        log(f"{get_display_name(host_id)}: Failed to load credentials: {e}",
            level="warning", category="file_manager")

    return None


def _load_rapidgator_token() -> Optional[str]:
    """Load RapidGator token — cache first, then login with stored credentials."""
    try:
        from src.network.token_cache import get_token_cache
        cached = get_token_cache().get_token("rapidgator")
        if cached:
            return cached
    except Exception:
        pass

    # Fall back to login
    try:
        from src.utils.credentials import get_credential, decrypt_password
        encrypted = get_credential("file_host_rapidgator_credentials")
        if not encrypted:
            return None

        decrypted = decrypt_password(encrypted)
        if not decrypted:
            return None

        from src.core.file_host_config import get_config_manager
        config_mgr = get_config_manager()
        rg_config = config_mgr.get_host("rapidgator")
        if not rg_config:
            return None

        from src.network.file_host_client import FileHostClient
        from src.core.engine import AtomicCounter
        client = FileHostClient(rg_config, AtomicCounter(),
                                credentials=decrypted, host_id="rapidgator")
        if client.auth_token:
            return client.auth_token
    except Exception as e:
        log(f"Rapidgator: Failed to get token: {e}",
            level="warning", category="file_manager")

    return None


def _refresh_rapidgator_token() -> Optional[str]:
    """Clear the cached RG token and re-login via stored credentials.

    Passed to RapidgatorFileManagerClient as the refresh callback: the
    client invokes it when a request fails with "Session doesn't exist"
    / HTTP 401, then retries the request with the returned token.
    """
    try:
        from src.network.token_cache import get_token_cache
        get_token_cache().clear_token("rapidgator")
    except Exception:
        pass
    return _load_rapidgator_token()


def get_supported_hosts() -> list[str]:
    """Return list of host IDs that support file management."""
    return sorted(SUPPORTED_HOSTS)


def is_host_supported(host_id: str) -> bool:
    """Check if a host supports file management."""
    return host_id in SUPPORTED_HOSTS
