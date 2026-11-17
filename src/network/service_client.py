"""Build FileHostClient instances outside an upload worker.

File managers, link scans and credential tests need a client for a host
without that host's upload worker running. This builds one the same way the
worker does (host config, keyring credentials, the host's proxy), and counts
bandwidth into one process-wide counter so the app's totals include it.
"""

from typing import Callable, Optional

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig, get_config_manager
from src.network.file_host_client import FileHostClient
from src.proxy.models import ProxyContext, ProxyEntry
from src.proxy.resolver import ProxyResolver
from src.utils.credentials import decrypt_password, get_credential
from src.utils.logger import log

_service_bandwidth_counter = AtomicCounter()


def get_service_bandwidth_counter() -> AtomicCounter:
    """Return the one counter shared by every service client."""
    return _service_bandwidth_counter


def resolve_file_host_proxy(host_id: str) -> Optional[ProxyEntry]:
    """Return the proxy a file host's API traffic goes through (None = direct).

    A failure to resolve raises; callers must not fall back to a direct
    connection. Note that None also covers "no proxy configured", while the OS
    system proxy comes back as a ProxyEntry.
    """
    return ProxyResolver().resolve(
        ProxyContext(category="file_hosts", service_id=host_id, operation="api")
    )


# Shown in place of the DNS/TCP/TLS diagnostics when a host has a proxy.
NETWORK_CHECK_SKIPPED = "Network check skipped — connects through the host's proxy"


def network_check_skip_reason(host_id: str) -> Optional[str]:
    """Return NETWORK_CHECK_SKIPPED when the host's traffic goes through a proxy.

    The direct DNS/TCP/TLS diagnostic bypasses every proxy (the OS proxy too),
    so it must not run for such a host: it would show the user's IP, DNS lookup
    and SNI to the host. Returns None when the host is contacted directly.
    Raises whatever the proxy resolver raises.
    """
    return NETWORK_CHECK_SKIPPED if resolve_file_host_proxy(host_id) is not None else None


def build_service_client(
    host_id: str,
    *,
    credentials: Optional[str] = None,
    host_config: Optional[HostConfig] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    require_credentials: bool = True,
) -> FileHostClient:
    """Build a FileHostClient for ``host_id`` that goes through the host's proxy.

    Args:
        host_id: Host identifier (e.g. "katfile").
        credentials: Plain-text credentials. Read from the keyring when omitted.
        host_config: Host configuration. Looked up by ``host_id`` when omitted.
        log_callback: Optional ``(message, level)`` logger. Defaults to the
            "file_hosts" log category.
        require_credentials: When False, a host that needs credentials but has
            none still gets a client (its ``auth_token`` is None), for sign-up
            and other calls made before there is a key.

    Raises:
        ValueError: No host config, or the host needs credentials and has none.
        Exception: Whatever the proxy resolver raises. A proxy that fails to
            resolve fails the client; it never falls back to a direct connection.
    """
    config = host_config or get_config_manager().get_host(host_id)
    if not config:
        raise ValueError(f"No host config for {host_id}")

    if credentials is None:
        encrypted = get_credential(f"file_host_{host_id}_credentials")
        if encrypted:
            credentials = decrypt_password(encrypted) or None
    if not credentials and config.requires_auth and require_credentials:
        raise ValueError(f"No credentials available for {host_id}")

    proxy = resolve_file_host_proxy(host_id)

    if log_callback is None:
        def log_callback(message: str, level: str = "info") -> None:
            log(f"{host_id}: {message}", level=level, category="file_hosts")

    return FileHostClient(
        config,
        get_service_bandwidth_counter(),
        credentials=credentials,
        host_id=host_id,
        log_callback=log_callback,
        proxy=proxy,
    )
