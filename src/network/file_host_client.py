"""
File host upload client using pycurl for bandwidth tracking and progress callbacks.
"""

import os
import pycurl
import certifi
import json
import hashlib
import time
import re
import base64
import zipfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Dict, Any, Optional, Callable, List, Sequence, Tuple, Union
from io import BytesIO
from urllib.parse import quote, urljoin, urlparse

from src.core.file_host_config import HostConfig
from src.core.engine import AtomicCounter
from src.proxy.pycurl_adapter import PyCurlProxyAdapter
from src.proxy.models import ProxyEntry
from src.core.constants import CHROME_UA as _CHROME_UA
from src.utils.format_utils import parse_size
from src.utils.log_entry import WARN, entry
from src.utils.paths import read_advanced_setting
from src.network.hosts import get_adapter, supports_delete, supports_user_info
from src.network.captcha.xcaptcha import count_sides, parse_challenge, solve

if TYPE_CHECKING:
    from src.network.hosts.base import FileHostAdapter


_K2S_ACCESS_VALUES = ("public", "premium", "private")

# Some sites rotate their domain (filedot.to -> filedot.sc -> filedot.st ...)
# and answer the old one with a redirect. Login follows that redirect only to
# the same name on another TLD and records the live domain here, keyed by the
# configured host, so every later request in this process -- including clients
# that reuse an injected session and never log in -- goes straight to it.
_live_hosts: Dict[str, str] = {}
_live_hosts_lock = threading.Lock()

_REDIRECT_CODES = (301, 302, 303, 307, 308)
_MAX_REDIRECTS = 5


def _is_domain_move(configured_host: str, target_host: str) -> bool:
    """True when target_host is configured_host's name on another TLD.

    'filedot.to' -> 'filedot.sc' is a move; 'filedot.to' -> 'evil.com' or
    'filedot.evil.com' is not.
    """
    configured_host = configured_host.lower()
    target_host = target_host.lower()
    parts = configured_host.split(".")
    if len(parts) != 2 or target_host == configured_host:
        return False
    return re.fullmatch(re.escape(parts[0]) + r"\.[a-z]{2,}", target_host) is not None


def _url_site(url: str) -> str:
    """scheme://host[:port] of url, for error messages: a full URL can carry
    an API key, token or userinfo, and errors reach the log and the DB."""
    parsed = urlparse(url or "")
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}" if parsed.scheme else "an invalid location"


def _site_url(url: str) -> str:
    """Point url at its site's live domain if login found the site has moved."""
    if not url:
        return url
    parsed = urlparse(url)
    with _live_hosts_lock:
        live_host = _live_hosts.get(parsed.netloc.lower())
    if not live_host:
        return url
    return parsed._replace(netloc=live_host).geturl()


def _hidden_inputs(html: str) -> Dict[str, str]:
    """Name -> value of every <input type="hidden"> in an HTML fragment."""
    fields: Dict[str, str] = {}
    for tag in re.findall(r'<input[^>]+type=["\']hidden["\'][^>]*>', html):
        name_match = re.search(r'name=["\']([^"\']+)["\']', tag)
        value_match = re.search(r'value=["\']([^"\']*)["\']', tag)
        if name_match:
            fields[name_match.group(1)] = value_match.group(1) if value_match else ''
    return fields


def get_clean_filename(filename: str) -> str:
    """Extract clean filename without internal ID prefix.

    Removes 'bbdrop_{id}_' prefix from archive filenames. Local temp
    archives carry the prefix to stay unique; hosts (and anything
    user-visible, like the stored file_name / #fileName# placeholder)
    get the clean name.

    Examples:
        'bbdrop_1555_Test70e.zip' → 'Test70e.zip'
        'bbdrop_999_My_Gallery-2024.zip' → 'My_Gallery-2024.zip'
        'normal_file.zip' → 'normal_file.zip' (unchanged)
        'bbdrop_gallery_1555.zip' → 'bbdrop_gallery_1555.zip' (fallback pattern, unchanged)

    Args:
        filename: Original filename (possibly with bbdrop prefix)

    Returns:
        Cleaned filename suitable for external hosts
    """
    # Match "bbdrop_<numbers>_<rest>" and extract <rest>
    match = re.match(r'^bbdrop_\d+_(.+)$', filename)
    if match:
        return match.group(1)

    # No prefix found, return as-is (safe fallback)
    return filename


def _k2s_default_upload_access() -> str:
    """Return the access level to apply to new K2S-family uploads.

    Without an explicit ``access`` field, ``getUploadFormData`` and
    ``createFileByHash`` fall back to the account's server-side default —
    which is typically "premium" and produces links that free-tier
    forum readers can't fetch. We override to "public" unless the user
    sets ``[Advanced] k2s_family/upload_access`` to something else.
    Values other than public/premium/private are ignored (return public).
    """
    raw = read_advanced_setting("k2s_family/upload_access")
    if raw is None:
        return "public"
    value = raw.strip().lower()
    return value if value in _K2S_ACCESS_VALUES else "public"


# createFileByHash answers 202 Accepted and builds the copy asynchronously.
# Live probes (2026-10) showed the copy filling in within ~1-15s where it
# works, and staying an empty stub forever where it doesn't (Keep2Share
# always, FileBoom some of the time). How long to wait before giving up is
# [Advanced] k2s_family/hash_copy_wait_seconds; this is how often to check.
HASH_COPY_POLL_INTERVAL_SEC = 3
HASH_COPY_WAIT_DEFAULT_SEC = 60
HASH_COPY_WAIT_MIN_SEC = HASH_COPY_POLL_INTERVAL_SEC
HASH_COPY_WAIT_MAX_SEC = 600


def _k2s_hash_copy_wait_seconds() -> int:
    """Return how long to wait for a createFileByHash copy to appear.

    Reads ``[Advanced] k2s_family/hash_copy_wait_seconds``, clamped to
    HASH_COPY_WAIT_MIN_SEC..HASH_COPY_WAIT_MAX_SEC. Missing or unparseable
    values give HASH_COPY_WAIT_DEFAULT_SEC.
    """
    raw = read_advanced_setting("k2s_family/hash_copy_wait_seconds")
    try:
        value = int(raw) if raw is not None else HASH_COPY_WAIT_DEFAULT_SEC
    except ValueError:
        return HASH_COPY_WAIT_DEFAULT_SEC
    return max(HASH_COPY_WAIT_MIN_SEC, min(HASH_COPY_WAIT_MAX_SEC, value))


def _k2s_delete_empty_hash_copies() -> bool:
    """Return whether to delete a hash copy that never materialized.

    Reads ``[Advanced] k2s_family/delete_empty_hash_copies``. Only an
    explicit false value turns it off; missing or unparseable means on.
    """
    raw = read_advanced_setting("k2s_family/delete_empty_hash_copies")
    return (raw or "").strip().lower() not in ("false", "0", "no", "off")


def canonical_file_id_from_url(download_url: Optional[str]) -> Optional[str]:
    """Extract the canonical file id from a K2S-family download URL.

    K2S-family URLs have the form `https://<host>/file/{id}/{filename}`.
    `getFilesInfo` expects that `{id}` segment — NOT the user-facing file_id
    returned in the upload response (which, for K2S, is `user_file_id`).
    """
    if not download_url:
        return None
    try:
        path_segments = urlparse(download_url).path.strip('/').split('/')
    except Exception:
        return None
    for i, segment in enumerate(path_segments):
        if segment == 'file' and i + 1 < len(path_segments):
            return path_segments[i + 1] or None
    return None


def _k2s_get_file_info(
    api_base: str,
    auth_token: str,
    file_id: str,
    configure_curl: Callable[[Any], None],
    timeout: int = 15,
) -> Optional[Dict[str, Any]]:
    """POST getFilesInfo for one file and return its entry (None if absent).

    `configure_curl` applies SSL, proxy and user agent to the handle.
    Raises pycurl.error / json.JSONDecodeError on transport or parse failure.
    """
    body = json.dumps({
        "access_token": auth_token,
        "ids": [file_id],
        "extended_info": True,
    })
    curl = pycurl.Curl()
    buf = BytesIO()
    try:
        configure_curl(curl)
        curl.setopt(pycurl.URL, f"{api_base}/getFilesInfo")
        curl.setopt(pycurl.POST, 1)
        curl.setopt(pycurl.POSTFIELDS, body)
        curl.setopt(pycurl.HTTPHEADER, ["Content-Type: application/json"])
        curl.setopt(pycurl.WRITEDATA, buf)
        curl.setopt(pycurl.TIMEOUT, timeout)
        curl.perform()
        data = json.loads(buf.getvalue().decode('utf-8', errors='replace'))
    finally:
        curl.close()
    files = data.get("files") or []
    return files[0] if files else None


def _hash_copy_is_real(info: Optional[Dict[str, Any]]) -> bool:
    """True once a createFileByHash copy has actually materialized.

    A stub that never completes reports no name/md5 and is_available false.
    """
    return bool(info and info.get("is_available") and (info.get("md5") or info.get("name")))


@dataclass
class _Response:
    """The final answer of ``FileHostClient._perform_following``.

    ``body`` is the last hop's body; ``header_text`` is every hop's headers
    joined, so a Set-Cookie on a redirect is not lost; ``effective_url`` is
    where the last hop landed.
    """
    status: int
    body: bytes
    header_text: str
    effective_url: str


class SessionExpiredError(ValueError):
    """Raised when a session-auth host's session cannot be established.

    Subclasses ValueError deliberately, for two reasons:

    1. `_with_token_retry` already catches ValueError, so this flows into the
       existing refresh-and-retry-once machinery.
    2. `FileHostWorker._is_retryable_error` lists ValueError as non-retryable,
       so once the client has re-logged-in and retried once, the worker fails
       fast instead of re-uploading the payload again.
    """


class UploadRejectedError(ValueError):
    """Raised when the host rejects an upload for a reason that is NOT the
    session — e.g. the account genuinely lacks upload permission.

    Deliberately distinct from SessionExpiredError: `_with_token_retry` does
    not treat this as stale, so it never re-uploads the payload. Also a
    ValueError, so the worker's `_is_retryable_error` fails it immediately
    rather than re-uploading from its own retry loop.
    """


class FileHostClient:
    """pycurl-based file host uploader with bandwidth tracking."""

    # Code that does this host's jobs instead of its JSON config (None for most
    # hosts). A class-level default so clients built without __init__ still work.
    adapter: Optional["FileHostAdapter"] = None

    def __init__(
        self,
        host_config: HostConfig,
        bandwidth_counter: AtomicCounter,
        credentials: Optional[str] = None,
        host_id: Optional[str] = None,
        log_callback: Optional[Callable[[str, str], None]] = None,
        session_cookies: Optional[Dict[str, str]] = None,
        session_token: Optional[str] = None,
        session_timestamp: Optional[float] = None,
        proxy: Optional[ProxyEntry] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        login_status: Optional[Callable[[str], None]] = None
    ):
        """Initialize file host client.

        Args:
            host_config: Host configuration
            bandwidth_counter: Atomic counter for bandwidth tracking
            credentials: Optional credentials (username:password or api_key)
            host_id: Optional host identifier for token caching
            log_callback: Optional logging callback from worker
            session_cookies: Optional existing session cookies to reuse
            session_token: Optional existing session token (sess_id) to reuse
            session_timestamp: Optional timestamp when session was created
            proxy: Optional proxy configuration to use for requests
            should_stop: Optional cancellation check, live from the login this
                constructor runs (upload_file replaces it with its own)
            login_status: Optional callback told the login's stage:
                "solving_captcha" while a login captcha is solved and its
                answer waits, then "authenticating" when the answer is sent
        """
        self.config = host_config
        self.bandwidth_counter = bandwidth_counter
        self.credentials = credentials
        self.host_id = host_id
        self._log_callback = log_callback
        # "#N name" of the gallery being uploaded, set by the worker, so the
        # gallery events this client notices name their gallery
        self.log_gallery = ""
        self.proxy = proxy
        self.adapter = get_adapter(host_id)

        # Load timeout settings from INI (overrides JSON defaults)
        from src.core.file_host_config import _HARDCODED_DEFAULTS
        self.connect_timeout: int = _HARDCODED_DEFAULTS["connect_timeout"]
        if host_id:
            from src.core.file_host_config import get_file_host_setting
            inactivity_timeout = get_file_host_setting(host_id, "inactivity_timeout", "int")
            upload_timeout = get_file_host_setting(host_id, "upload_timeout", "int")
            connect_timeout = get_file_host_setting(host_id, "connect_timeout", "int")
            if connect_timeout:
                self.connect_timeout = connect_timeout

            # Override config values if set in INI
            if inactivity_timeout is not None:
                self.config.inactivity_timeout = inactivity_timeout
            if upload_timeout is not None:
                self.config.upload_timeout = upload_timeout
        # Progress tracking
        self.last_uploaded = 0
        self.last_time = 0.0
        self.last_uploaded_for_speed = 0  # Separate tracking for speed calculation
        self.current_speed_bps = 0.0
        self.should_stop_func: Optional[Callable[[], bool]] = should_stop
        self._login_status = login_status
        self.on_progress_func: Optional[Callable[[int, int, float], None]] = None

        # Authentication token (for token-based auth)
        self.auth_token: Optional[str] = None

        # Session cookies (for session-based auth)
        self.cookie_jar: Dict[str, str] = {}

        # Session token lifecycle tracking
        self._session_token_timestamp: Optional[float] = None  # When sess_id was extracted

        # Thread safety for token operations
        self._token_lock = threading.Lock()

        # Opportunistically cached storage from login (avoids extra API call)
        self._cached_storage_from_login: Optional[Dict[str, Any]] = None

        # Upload form scraped alongside sess_id (hosts with upload_form_regex):
        # (action URL, hidden fields other than sess_id)
        self._upload_form: Optional[Tuple[str, Dict[str, str]]] = None

        # Login if credentials provided and auth required
        if self.config.requires_auth and credentials:
            if self.config.auth_type == "api_key":
                # Use credentials directly as permanent API key (no login needed)
                self.auth_token = credentials
                pass  # API key auth needs no login
            elif self.config.auth_type == "token_login":
                # Try to use cached token first
                if host_id:
                    from src.network.token_cache import get_token_cache
                    token_cache = get_token_cache()
                    cached_token = token_cache.get_token(host_id)
                    if cached_token:
                        self.auth_token = cached_token
                    else:
                        # Login and cache the token
                        self.auth_token = self._login_token_based(credentials)
                        if self.auth_token:
                            token_cache.store_token(host_id, self.auth_token, self.config.token_ttl)
                else:
                    # No host_id provided, just login without caching
                    self.auth_token = self._login_token_based(credentials)
            elif self.config.auth_type == "session":
                # Check if session was injected (reuse existing session)
                if session_cookies:
                    # Reuse existing session (no login needed!)
                    self.cookie_jar = session_cookies.copy()
                    self.auth_token = session_token
                    self._session_token_timestamp = session_timestamp
                    pass  # Session injected from worker
                else:
                    # Fresh login (first time only)
                    self._login_session_based(credentials)


    # Maximum upload buffer size (1MB) — libcurl default is only 64KB which
    # limits throughput to ~640 KB/s at 100ms RTT.  Larger buffers let the
    # TCP stack batch more data per round-trip.
    _UPLOAD_BUFFERSIZE = 1 * 1024 * 1024  # 1 MB

    _USER_AGENT = _CHROME_UA

    def _configure_ssl(self, curl):
        """Configure SSL/TLS certificate verification for a curl handle."""
        curl.setopt(pycurl.CAINFO, certifi.where())
        curl.setopt(pycurl.SSL_VERIFYPEER, 1)
        curl.setopt(pycurl.SSL_VERIFYHOST, 2)

    def _configure_proxy(self, curl: pycurl.Curl) -> None:
        """Configure proxy settings on curl handle."""
        PyCurlProxyAdapter.configure_proxy(curl, self.proxy)

    def _configure_upload_performance(self, curl: pycurl.Curl) -> None:
        """Configure pycurl options for maximum upload throughput.

        Applies key optimisations:
        1. Increase upload buffer from 64KB default to 1MB.
        2. Suppress ``Expect: 100-continue`` header — libcurl sends it by
           default for large POST bodies, which adds a 1-second stall when
           the server doesn't reply with 100 Continue promptly.

        Note: HTTP/1.1 downgrade is applied only for K2S-family hosts
        (see ``_upload_multistep``) where HTTP/2 flow control on the
        ``filestore.app`` CDN throttles uploads to ~0.5 MB/s.
        """
        curl.setopt(pycurl.UPLOAD_BUFFERSIZE, self._UPLOAD_BUFFERSIZE)

    def _login_token_based(self, credentials: str) -> str:
        """Login to get authentication token.

        Args:
            credentials: username:password

        Returns:
            Authentication token

        Raises:
            ValueError: If login fails
        """
        if ':' not in credentials:
            raise ValueError(f"{self.config.name} requires credentials in format 'username:password'")

        username, password = credentials.split(':', 1)

        # Build login URL with parameters
        login_data = {}
        for field, template in self.config.login_fields.items():
            value = template.replace("{username}", username).replace("{password}", password)
            login_data[field] = value

        login_url = self.config.login_url
        if login_data:
            params = "&".join(f"{k}={quote(str(v))}" for k, v in login_data.items())
            login_url = f"{login_url}?{params}"

        # Perform login request
        def setup(curl, hop_url, as_get):
            curl.setopt(pycurl.TIMEOUT, 30)

        response = self._perform_following(
            login_url, setup, site_url=self.config.login_url, what="Login failed: login page")
        response_code = response.status

        if response_code != 200:
            # Check if this is a Cloudflare challenge rather than a real auth failure
            body = response.body.decode('utf-8', errors='replace')
            if 'cloudflare' in body.lower() or 'cf-browser-verification' in body.lower() or 'challenge-platform' in body.lower():
                raise ValueError(f"Login blocked by Cloudflare challenge (HTTP {response_code}) — try opening the site in a browser first")
            raise ValueError(f"Login failed with status {response_code}")

        response_text = response.body.decode('utf-8')
        data = json.loads(response_text)

        # Check API status
        api_status = data.get("status")
        if api_status and api_status != 200:
            error_msg = self._extract_from_json(data, ["response", "details"]) or \
                       self._extract_from_json(data, ["response", "msg"]) or \
                       f"API returned status {api_status}"
            raise ValueError(f"Login failed: {error_msg}")

        # Extract token
        if not self.config.token_path:
            raise ValueError("token_path not configured")

        token = self._extract_from_json(data, self.config.token_path)
        if not token:
            raise ValueError("Failed to extract token from login response")

        # Opportunistically extract storage info if present in login response
        # This avoids needing a separate /info API call
        storage_info = {}
        if self.config.storage_total_path:
            storage_total = self._extract_from_json(data, self.config.storage_total_path)
            if storage_total is not None:
                storage_info['storage_total'] = storage_total

        if self.config.storage_left_path:
            storage_left = self._extract_from_json(data, self.config.storage_left_path)
            if storage_left is not None:
                storage_info['storage_left'] = storage_left

        if self.config.storage_used_path:
            storage_used = self._extract_from_json(data, self.config.storage_used_path)
            if storage_used is not None:
                storage_info['storage_used'] = storage_used

        # Store for potential access by caller
        if storage_info:
            self._cached_storage_from_login = storage_info
        return token

    def _follow_site_redirect(self, current_url: str, location: str,
                              configured_url: str, what: str) -> str:
        """Decide whether to follow a redirect that carries credentials.

        Allowed: a redirect on the same host, or to the configured site's
        name on another TLD (filedot.to -> filedot.sc, katfile.cloud ->
        katfile.com). A move is recorded as the site's live domain for the
        rest of the process; a redirect back to the configured domain clears
        it, so a site switching back and forth is followed both ways.
        Anything else raises -- credentials (a password, an API key in the
        URL) are never sent to an unrelated site.
        """
        current = urlparse(current_url)
        target = urlparse(urljoin(current_url, location))
        target_host = target.netloc.lower()
        shown = _url_site(target.geturl())
        if target.scheme not in ("http", "https") or not target_host:
            raise ValueError(f"{what} redirected to {shown}")
        if current.scheme == "https" and target.scheme != "https":
            # Credentials go to wherever this lands -- never downgrade.
            raise ValueError(f"{what} redirected from https to {shown}")
        if target_host == current.netloc.lower():
            return target.geturl()

        configured_host = urlparse(configured_url).netloc.lower()
        if target_host == configured_host:
            with _live_hosts_lock:
                _live_hosts.pop(configured_host, None)
        elif _is_domain_move(configured_host, target_host):
            with _live_hosts_lock:
                already_known = _live_hosts.get(configured_host) == target_host
                _live_hosts[configured_host] = target_host
            # Followed automatically, nothing for the user to do: debug only,
            # once per move. The worker's log prefixes the host name.
            if self._log_callback and not already_known:
                self._log_callback(
                    f"site moved from {configured_host} to {target_host}", "debug")
        else:
            raise ValueError(
                f"{what} redirected to another site ({_url_site(target.geturl())}), not following"
            )
        return target.geturl()

    def _site_base_url(self, fallback: str) -> str:
        """The configured site a redirect is judged against: the login URL,
        else the user-info URL, else the URL being fetched."""
        return self.config.login_url or self.config.user_info_url or fallback

    def _perform_following(self, url: str,
                           setup: Callable[[pycurl.Curl, str, bool], None], *,
                           site_url: str, what: str) -> _Response:
        """Run a request, following redirects by hand by the same-site rule.

        Each hop gets a new handle: SSL, proxy and FOLLOWLOCATION False are
        set here, then ``setup(curl, hop_url, as_get)`` sets the rest (not the
        URL, the write targets or FOLLOWLOCATION). ``as_get`` is True once a
        301/302/303 has been followed; the setup must then make a plain GET
        with no body or file. A 307/308 repeats the request unchanged.
        Redirects go through ``_follow_site_redirect``, so anything but the
        same host or the same name on another TLD raises. A redirect with no
        location is returned as the final response.
        """
        hop_url = url
        as_get = False
        header_parts: List[str] = []
        for _hop in range(_MAX_REDIRECTS + 1):
            response, location = self._perform_once(hop_url, setup, as_get)
            header_parts.append(response.header_text)
            if response.status in _REDIRECT_CODES and location:
                hop_url = self._follow_site_redirect(hop_url, location, site_url, what)
                if response.status in (301, 302, 303):
                    as_get = True
                continue
            response.header_text = "".join(header_parts)
            return response
        raise ValueError(f"{what} redirected more than {_MAX_REDIRECTS} times")

    def _perform_once(self, url: str,
                      setup: Callable[[pycurl.Curl, str, bool], None],
                      as_get: bool = False) -> Tuple[_Response, Optional[str]]:
        """One hop of ``_perform_following``, redirects not followed: the
        response and the redirect target (None when there is none)."""
        curl = pycurl.Curl()
        body = BytesIO()
        headers = BytesIO()
        try:
            self._configure_ssl(curl)
            self._configure_proxy(curl)
            curl.setopt(pycurl.FOLLOWLOCATION, False)
            setup(curl, url, as_get)
            curl.setopt(pycurl.URL, url)
            curl.setopt(pycurl.WRITEDATA, body)
            curl.setopt(pycurl.HEADERFUNCTION, headers.write)
            curl.perform()
            status = curl.getinfo(pycurl.RESPONSE_CODE)
            location = curl.getinfo(pycurl.REDIRECT_URL)
            effective_url = curl.getinfo(pycurl.EFFECTIVE_URL) or url
        finally:
            curl.close()
        response = _Response(status, body.getvalue(),
                             headers.getvalue().decode('utf-8', errors='replace'), effective_url)
        return response, location

    def send_file(self, url: str, file_path: Path, *,
                  file_field: str,
                  extra_fields: Sequence[Tuple[str, str]] = (),
                  headers: Optional[List[str]] = None,
                  cookie_str: str = "",
                  put: bool = False,
                  follow_redirects: bool = True,
                  http11: bool = False,
                  what: str = "Upload") -> _Response:
        """Stream one file to ``url``: the one place an upload is set up.

        Sends a multipart POST (``file_field`` holds the file, then
        ``extra_fields``) or, with ``put``, a PUT of the file. ``headers``
        are sent along with ``Expect:`` (which stops curl's 1 s stall on
        100-continue). Progress goes through ``_xferinfo_callback``.
        ``follow_redirects`` follows same-site redirects by hand
        (``_perform_following``); without it one request is made. ``http11``
        forces HTTP/1.1 (the K2S CDN throttles HTTP/2).
        """
        header_list = [*(headers or []), "Expect:"]
        file_size = file_path.stat().st_size

        # FORM_FILE must be filesystem-encoded bytes — pycurl's str path goes
        # through PyUnicode_AsEncodedString(ascii, strict) and blows up on
        # non-ASCII paths (e.g. unicode parent dirs).
        form_fields: List[Any] = [
            (file_field, (
                pycurl.FORM_FILE, os.fsencode(str(file_path)),
                pycurl.FORM_FILENAME, self._get_clean_filename(file_path.name)
            )),
            *extra_fields,
        ]

        put_file = None

        def setup(curl, hop_url, as_get):
            self._configure_upload_performance(curl)

            if http11:
                curl.setopt(pycurl.HTTP_VERSION, pycurl.CURL_HTTP_VERSION_1_1)

            # Optional total timeout (None = unlimited)
            if self.config.upload_timeout:
                curl.setopt(pycurl.TIMEOUT, self.config.upload_timeout)

            # Inactivity timeout (abort if <1KB/s for this many seconds)
            curl.setopt(pycurl.LOW_SPEED_TIME, self.config.inactivity_timeout)
            curl.setopt(pycurl.LOW_SPEED_LIMIT, 1024)  # 1 KB/s minimum

            curl.setopt(pycurl.USERAGENT, self._USER_AGENT)

            # Set up progress callbacks
            curl.setopt(pycurl.NOPROGRESS, False)
            curl.setopt(pycurl.XFERINFOFUNCTION, self._xferinfo_callback)

            curl.setopt(pycurl.HTTPHEADER, header_list)
            if cookie_str:
                curl.setopt(pycurl.COOKIE, cookie_str)

            if as_get:
                # After a 301/302/303 the file is not sent again.
                curl.setopt(pycurl.HTTPGET, 1)
            elif put_file is not None:
                put_file.seek(0)  # a 307/308 repeats the upload from the start
                curl.setopt(pycurl.UPLOAD, 1)
                curl.setopt(pycurl.READDATA, put_file)
                curl.setopt(pycurl.INFILESIZE, file_size)
            else:
                curl.setopt(pycurl.HTTPPOST, form_fields)

        def run() -> _Response:
            if follow_redirects:
                return self._perform_following(
                    url, setup, site_url=self._site_base_url(url), what=what)
            return self._perform_once(url, setup)[0]

        if put:
            with open(file_path, 'rb') as put_file:
                return run()
        return run()

    def _login_session_based(self, credentials: str) -> None:
        """Login to establish session cookies.

        Args:
            credentials: username:password

        Raises:
            ValueError: If login fails
        """
        if ':' not in credentials:
            raise ValueError(f"{self.config.name} requires credentials in format 'username:password'")

        username, password = credentials.split(':', 1)

        # Step 1: GET login page first (establishes initial cookies, extracts CSRF tokens).
        # Redirects are followed by hand so a moved site is only followed to
        # the same name on another TLD (see _follow_site_redirect).
        def get_setup(curl, hop_url, as_get):
            curl.setopt(pycurl.TIMEOUT, 30)
            curl.setopt(pycurl.USERAGENT, _CHROME_UA)

        get_response = self._perform_following(
            _site_url(self.config.login_url), get_setup,
            site_url=self.config.login_url, what="Login failed: login page")
        login_url = get_response.effective_url

        # Extract cookies from GET request
        self._store_set_cookies(get_response.header_text)

        # Extract ALL hidden fields from login form
        page_html = get_response.body.decode('utf-8', errors='ignore')
        hidden_fields = _hidden_inputs(page_html)

        # Extract captcha if configured 
        captcha_code = None
        if self.config.captcha_regex:
            captcha_match = re.search(self.config.captcha_regex, page_html, re.DOTALL)
            if captcha_match:
                captcha_area = captcha_match.group(0)
                
                # Extract all span tags with padding-left and digit
                # Format: <span style="...padding-left:26px...">2</span> or &#50;
                digit_positions = []
                for span_match in re.finditer(r'<span[^>]*padding-left:\s*(\d+)px[^>]*>([^<]+)</span>', captcha_area):
                    position = int(span_match.group(1))
                    digit_html = span_match.group(2)
                    
                    # Decode HTML entity if present (&#50; -> '2')
                    entity_match = re.search(r'&#(\d+);', digit_html)
                    if entity_match:
                        digit = chr(int(entity_match.group(1)))
                    else:
                        digit = digit_html.strip()
                    
                    digit_positions.append((position, digit))
                
                if digit_positions:
                    # Sort by position (left to right)
                    digit_positions.sort(key=lambda x: x[0])
                    captcha_raw = ''.join(d for _, d in digit_positions)
                    
                    # Apply transformation if specified
                    if self.config.captcha_transform == "move_3rd_to_front":
                        # Move 3rd character to front: "1489" -> "8149"
                        if len(captcha_raw) >= 3:
                            captcha_code = captcha_raw[2] + captcha_raw[:2] + captcha_raw[3:]
                        else:
                            captcha_code = captcha_raw
                    elif self.config.captcha_transform == "reverse":
                        captcha_code = captcha_raw[::-1]
                    else:
                        captcha_code = captcha_raw
                    
                    if self._log_callback: self._log_callback(f"Solved CAPTCHA: {captcha_raw} -> {captcha_code}", "info")
                else:
                    if self._log_callback: self._log_callback("WARNING: Unable to solve matched CAPTCHA, upload may fail...", "warning")
            else:
                pass  # No CAPTCHA on this host

        # Step 2: Build login data, starting with hidden fields
        login_data = hidden_fields.copy()  # Start with all hidden fields (token, rand, etc.)

        # Override with configured login fields
        configured_fields = {
            field: template.replace("{username}", username).replace("{password}", password)
            for field, template in self.config.login_fields.items()
        }
        login_data.update(configured_fields)

        # Add captcha if extracted
        if captcha_code:
            login_data[self.config.captcha_field] = captcha_code

        # Step 3: POST login credentials
        post_response = self._post_login(login_url, login_data, login_url)

        # Cookies first: a host that wants a captcha sets one (FileJoker: "msg")
        # that the answer has to be sent back with.
        self._store_set_cookies(post_response.header_text)

        # A host that wants a captcha answers with its captcha page, which
        # would otherwise pass as a session. FileJoker's picture captcha is
        # answered once; anything else, or a refused answer, is a failed login.
        if self._login_wants_captcha(post_response):
            captcha_shown_at = time.monotonic()
            self._report_login_status("solving_captcha")
            answer = self._answer_xcaptcha(post_response)
            if answer is None:
                raise ValueError(self._CAPTCHA_REQUIRED.format(url=post_response.effective_url))
            self._wait_before_captcha_answer(captcha_shown_at)
            self._report_login_status("authenticating")

            # The same URL as the first POST, never a form action read from
            # the captcha page.
            captcha_page = post_response
            captcha_data = _hidden_inputs(captcha_page.body.decode('utf-8', errors='ignore'))
            captcha_data.update(configured_fields)
            captcha_data["g-recaptcha-response"] = answer
            cookies_before = dict(self.cookie_jar)
            first_post_names = set(self._set_cookies(post_response.header_text))

            post_response = self._post_login(login_url, captcha_data, captcha_page.effective_url)
            if self._login_wants_captcha(post_response):
                raise ValueError(self._CAPTCHA_REQUIRED.format(url=post_response.effective_url))
            self._store_set_cookies(post_response.header_text)
            # The cookies the first POST set (msg) are no session, even when a
            # refusal sets them again to new text: the answer has to bring a
            # new or changed cookie of another name.
            if not any(name not in first_post_names and cookies_before.get(name) != value
                       for name, value in self.cookie_jar.items()):
                raise ValueError("Login failed: No session cookies received")

        if not self.cookie_jar:
            raise ValueError("Login failed: No session cookies received")

        # Stamp the session age so _is_token_stale() can fire. Cookie-path
        # hosts (FileSpace) never scrape a sess_id, so this is their only
        # chance to record when the session began.
        with self._token_lock:
            self._session_token_timestamp = time.time()

    _CAPTCHA_REQUIRED = (
        "Login failed: the login page asks for a captcha, which BBDrop "
        "can't answer yet ({url})")

    # Seconds between the captcha page arriving and the answer being sent.
    # FileJoker 2026-11-23: answers 1-2 s and 10 s after the page got 503 "You
    # have exceeded the allowed number of login requests"; 15 s and 20 s worked.
    _CAPTCHA_ANSWER_WAIT = 15.0

    def _report_login_status(self, status: str) -> None:
        """Tell the login_status callback the login's stage; showing it never fails the login."""
        if not self._login_status:
            return
        try:
            self._login_status(status)
        except Exception as e:
            if self._log_callback:
                self._log_callback(f"Could not show login status {status!r}: {e}", "debug")

    def _wait_before_captcha_answer(self, shown_at: float) -> None:
        """Sleep until _CAPTCHA_ANSWER_WAIT seconds have passed since
        ``shown_at`` (time.monotonic), checking for a stop every half second."""
        deadline = shown_at + self._CAPTCHA_ANSWER_WAIT
        if self._log_callback and deadline > time.monotonic():
            self._log_callback(
                f"Sending the captcha answer {self._CAPTCHA_ANSWER_WAIT:.0f} s after the captcha appeared"
                " (FileJoker refuses quick answers)", "debug")
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            if self._stop_requested():
                raise ValueError("Login cancelled")
            time.sleep(min(left, 0.5))

    @staticmethod
    def _set_cookies(header_text: str) -> Dict[str, str]:
        """The name -> value of every Set-Cookie in a response's headers."""
        cookies = {}
        for line in header_text.split('\r\n'):
            if line.lower().startswith('set-cookie:'):
                cookie = line.split(':', 1)[1].strip()
                cookie_parts = cookie.split(';')[0]
                if '=' in cookie_parts:
                    name, value = cookie_parts.split('=', 1)
                    cookies[name] = value
        return cookies

    def _store_set_cookies(self, header_text: str) -> None:
        """Put every Set-Cookie of a response's headers into the cookie jar."""
        self.cookie_jar.update(self._set_cookies(header_text))

    def _post_login(self, login_url: str, login_data: Dict[str, str],
                    referer: str) -> "_Response":
        """POST the login form, following same-site redirects, with the
        jar's cookies as they are now. Raises on a status other than 200/302."""
        post_fields = "&".join(f"{k}={quote(v)}" for k, v in login_data.items())
        post_header_list = [
            "Content-Type: application/x-www-form-urlencoded",
            f"User-Agent: {_CHROME_UA}",
            f"Referer: {referer}"
        ]
        # Send cookies gathered so far
        cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())

        def post_setup(curl, hop_url, as_get):
            if as_get:
                curl.setopt(pycurl.HTTPGET, 1)
            else:
                curl.setopt(pycurl.POST, 1)
                curl.setopt(pycurl.POSTFIELDS, post_fields)
            curl.setopt(pycurl.TIMEOUT, 30)
            curl.setopt(pycurl.HTTPHEADER, post_header_list)
            if cookie_str:
                curl.setopt(pycurl.COOKIE, cookie_str)

        post_response = self._perform_following(
            login_url, post_setup, site_url=self.config.login_url, what="Login failed: login page")
        response_code = post_response.status

        if response_code not in [200, 302]:
            body = post_response.body.decode('utf-8', errors='replace')
            if 'cloudflare' in body.lower() or 'cf-browser-verification' in body.lower() or 'challenge-platform' in body.lower():
                raise ValueError(f"Login blocked by Cloudflare challenge (HTTP {response_code}) — try opening the site in a browser first")
            # XFileSharing's own refusal (FileJoker 2026-11-23, a 503)
            if 'exceeded the allowed number of login requests' in body.lower():
                raise ValueError(
                    f"Login failed with status {response_code}: too many login requests, try again later")
            raise ValueError(f"Login failed with status {response_code}")
        return post_response

    def _answer_xcaptcha(self, page: "_Response") -> Optional[str]:
        """Solve FileJoker's picture captcha on ``page``.

        Returns the ``g-recaptcha-response`` value, or None when the page has
        no such captcha, the script or pictures cannot be fetched or read, or
        no answer can be decided. Nothing but the captcha page's own scheme and
        host is ever fetched. The reason for a None goes to the debug log.
        """
        def give_up(reason: str) -> None:
            if self._log_callback:
                self._log_callback(f"Login captcha not answered: {reason}", "debug")
            return None

        if "/xcaptcha/" not in page.body.decode('utf-8', errors='ignore'):
            return give_up("no xcaptcha")

        page_url = page.effective_url
        origin = urlparse(page_url)

        def fetch(url: str) -> bytes:
            status, _headers, body = self.request(
                "GET", url, reauth=False, count_bandwidth=False, timeout=10)
            if status != 200:
                raise ValueError(f"HTTP {status}")
            return body

        try:
            script = fetch(urljoin(page_url, "/xcaptcha/api.js")).decode('utf-8', errors='ignore')
        except Exception as e:
            return give_up(f"fetch failed: {e}")
        challenge = parse_challenge(script)
        if challenge is None:
            return give_up("script not understood")

        # URL building, the fetches and the solve are all inside one try: a
        # malformed URL in the script is a refusal, not an unrelated error.
        try:
            urls = [urljoin(page_url, url)
                    for url in (challenge.example_url, *(url for url, _val in challenge.pictures))]
            for url in urls:
                parts = urlparse(url)
                if (parts.scheme, parts.netloc.lower()) != (origin.scheme, origin.netloc.lower()):
                    return give_up("foreign URL")

            example = fetch(urls[0])
            pictures = [(fetch(url), val)
                        for url, (_path, val) in zip(urls[1:], challenge.pictures)]
            vals = solve(example, pictures)
        except Exception as e:
            return give_up(f"fetch or read failed: {e}")

        if not vals:
            return give_up("could not decide")
        if self._log_callback:
            sides = count_sides(example)
            shape = "circle" if sides == 0 else f"{sides} sides"
            self._log_callback(
                f"Solved login captcha: {len(vals)} of {len(pictures)} ({shape})", "debug")
        return f"{challenge.challenge_id}_" + "-".join(vals)

    def _login_wants_captcha(self, response: "_Response") -> bool:
        """True when the login answer is a captcha: a ``captcha`` URL, or the
        login page again carrying a captcha widget."""
        url = response.effective_url.lower()
        if "captcha" in urlparse(url)._replace(scheme="", netloc="").geturl():
            return True
        page = response.body.decode('utf-8', errors='ignore')
        return self._looks_like_login_page(url) and bool(self._CAPTCHA_WIDGET.search(page))

    def _calculate_file_hash(self, file_path: Path) -> str:
        """Calculate MD5 hash of file.

        Args:
            file_path: Path to file

        Returns:
            MD5 hash as hex string
        """
        md5_hash = hashlib.md5()
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b""):
                md5_hash.update(chunk)
        return md5_hash.hexdigest()

    @staticmethod
    def fetch_md5_for_host(host_id: str, file_id: str, log_callback=None) -> Optional[str]:
        """Fetch server MD5 for a file on a specific K2S-family host.

        Standalone helper for sibling workers to re-fetch the MD5 from the
        primary host's API when it wasn't available at upload time. Builds a
        service client (host config, keyring credentials, the host's proxy).

        Args:
            host_id: Host identifier (e.g., "keep2share").
            file_id: The file ID on that host.
            log_callback: Optional (message, level) logger.

        Returns:
            MD5 hex string or None.
        """
        # Imported here: service_client imports this module.
        from src.core.file_host_config import get_config_manager
        from src.network.service_client import build_service_client

        config = get_config_manager().get_host(host_id)
        if not config or not config.upload_init_url:
            return None

        api_base = config.upload_init_url.rsplit('/', 1)[0]

        # Same client the worker would build: keyring key and the host's proxy.
        # A proxy that fails to resolve raises here; it never goes direct.
        try:
            client = build_service_client(host_id)
        except ValueError:
            return None  # no credentials (or no host config)

        def _configure(curl):
            client._configure_ssl(curl)
            client._configure_proxy(curl)
            curl.setopt(pycurl.USERAGENT, _CHROME_UA)

        try:
            info = _k2s_get_file_info(api_base, client.auth_token or "", file_id, _configure)
        except (pycurl.error, json.JSONDecodeError) as e:
            if log_callback:
                log_callback(f"getFilesInfo({host_id}) failed for {file_id}: {e}", "warning")
            return None

        if not info:
            return None
        return info.get("md5") or None

    def _get_clean_filename(self, filename: str) -> str:
        """Extract clean filename without internal ID prefix."""
        return get_clean_filename(filename)

    def _refresh_auth_token(self) -> None:
        """Refresh authentication token based on auth type.

        Automatically handles token refresh for all auth types:
        - api_key: No refresh (permanent tokens)
        - token_login: Refresh via login and update cache
        - session: Extract fresh sess_id from upload page
        """
        if self.config.auth_type == "api_key":
            # API keys are permanent, no refresh needed
            return

        elif self.config.auth_type == "token_login":
            # Token-based auth refresh (existing pattern)
            if not self.credentials:
                if self._log_callback:
                    self._log_callback("Cannot refresh token: no credentials available", "error")
                return

            from src.network.token_cache import get_token_cache
            token_cache = get_token_cache()
            if self.host_id:
                token_cache.clear_token(self.host_id)

            pass  # Refresh token

            new_token = self._login_token_based(self.credentials)

            # Thread-safe token update
            with self._token_lock:
                self.auth_token = new_token

            if new_token and self.host_id:
                token_cache.store_token(self.host_id, new_token, self.config.token_ttl)

        elif self.config.auth_type == "session":
            # Check credentials availability (same pattern as token_login)
            if not self.credentials:
                if self._log_callback:
                    self._log_callback("Cannot refresh session: no credentials available", "warning")
                return

            # The cookies are what expired — re-scraping the upload page with
            # them just re-fetches the login page. Get fresh cookies first.
            self._login_session_based(self.credentials)

            # Then reuse the same validated acquisition path the upload uses,
            # rather than a second copy of the scrape that checks nothing.
            # Sets auth_token and the timestamp on success; raises
            # SessionExpiredError if even a fresh login can't get a session.
            #
            # NOTE: upload_endpoint is passed UNEXPANDED here — for filedot it
            # is the literal "{server}/upload.cgi", because {server} is only
            # substituted inside _upload_standard. That is safe only because
            # the argument is a fallback used when upload_page_url is unset,
            # and every session host configures upload_page_url. If one ever
            # does not, _acquire_session_id raises a config ValueError rather
            # than fetching "{server}/upload".
            if self.config.session_id_regex:
                self._acquire_session_id(self.config.upload_endpoint)

            # Cookie-as-sess_id hosts (FileSpace) need nothing further: the
            # fresh cookies ARE the refresh, and _login_session_based stamped
            # the timestamp.

    def _is_token_stale(self) -> bool:
        """Check if current token is likely stale based on TTL.

        Returns:
            True if token should be refreshed proactively
        """
        # API keys don't expire
        if self.config.auth_type == "api_key":
            return False

        # Check session token TTL (thread-safe read)
        if self.config.auth_type == "session" and self.config.session_token_ttl:
            with self._token_lock:
                timestamp = self._session_token_timestamp

            if timestamp:
                age = time.time() - timestamp
                if age >= self.config.session_token_ttl:
                    if self._log_callback:
                        self._log_callback(f"Session token expired (age: {age:.0f}s, TTL: {self.config.session_token_ttl}s)", "debug")
                    return True

        # token_login TTL is handled by TokenCache.get_token()
        # If we get here with a token, it's still valid
        return False

    def _detect_stale_token_error(self, response_text: str, response_code: int) -> bool:
        """Detect if response indicates stale/expired token.

        Args:
            response_text: Response body text
            response_code: HTTP status code

        Returns:
            True if stale token detected
        """
        # HTTP status codes indicating auth failure
        if response_code in [401, 403]:
            return True

        # Pattern matching (e.g., "Anti-CSRF check failed" on HTTP 200)
        if self.config.stale_token_patterns and response_text:
            for pattern in self.config.stale_token_patterns:
                if re.search(pattern, response_text, re.IGNORECASE | re.DOTALL):
                    return True

        return False

    def _with_token_retry(self, operation_func, *args, **kwargs):
        """Execute operation with automatic token refresh on failure.

        Implements two-layer token validation:
        1. Proactive: Check TTL before operation, refresh if expired
        2. Reactive: Detect stale token errors, refresh and retry once

        Args:
            operation_func: Function to execute
            *args: Positional arguments for operation_func
            **kwargs: Keyword arguments for operation_func

        Returns:
            Result from operation_func

        Raises:
            pycurl.error: Network/upload errors
            ValueError: Invalid response or configuration
            ConnectionError: Connection failures
            Exception: Other operation-specific errors
        """
        # Check if we've already retried (prevent infinite loop)
        if kwargs.get('_retry_attempted'):
            # Already retried once, don't retry again
            return operation_func(*args, **kwargs)

        # Layer 1: Proactive TTL check
        if self._is_token_stale():
            try:
                self._refresh_auth_token()
            except (pycurl.error, ConnectionError) as e:
                # Transient network error during refresh - continue with old token
                if self._log_callback:
                    self._log_callback(f"Proactive token refresh failed (network error): {e}", "warning")
            except (ValueError, KeyError) as e:
                # Credential/configuration error - this is serious, raise it
                if self._log_callback:
                    self._log_callback(f"Proactive token refresh failed (credential error): {e}", "error")
                raise

        # Attempt operation
        try:
            return operation_func(*args, **kwargs)
        except (pycurl.error, ConnectionError, ValueError) as e:
            # Layer 2: Reactive error detection (only for network/auth errors)
            error_text = str(e)
            response_code = 0

            # Try to extract HTTP code from pycurl exception
            if isinstance(e, pycurl.error):
                # pycurl errors are tuples (error_code, error_message)
                if len(e.args) > 0 and isinstance(e.args[0], int):
                    # Map pycurl error codes to HTTP codes if possible
                    # For HTTP response codes, check if "401" or "403" is in message
                    pass

            # Fallback: extract from error message text
            if "401" in error_text or "Unauthorized" in error_text:
                response_code = 401
            elif "403" in error_text or "Forbidden" in error_text:
                response_code = 403

            # UploadRejectedError must be checked FIRST. Its message contains
            # the host's rejection text, which matches the very stale-token
            # patterns configured for that host — so without this guard the
            # pattern check below would re-upload the payload, which is the
            # exact thing the account probe was added to prevent.
            if isinstance(e, UploadRejectedError):
                raise

            # Check if this is a stale token error. SessionExpiredError is
            # unconditional — it is only raised when we already know the
            # session is dead, so it needs no pattern match.
            if isinstance(e, SessionExpiredError) or self._detect_stale_token_error(
                error_text, response_code
            ):
                if self._log_callback:
                    self._log_callback("Token expired, re-authenticating", "debug")
                # Refresh token
                try:
                    self._refresh_auth_token()
                except (pycurl.error, ConnectionError, ValueError, OSError) as refresh_error:
                    # If refresh fails (network/auth error), raise the original
                    # error carrying the refusal too: the caller reports the
                    # failure once, so the re-login's answer must not be lost
                    # in a separate log line.
                    joined = len(e.args) == 1 and isinstance(e.args[0], str)
                    if joined:
                        e.args = (f"{e.args[0]} — logging in again failed: {refresh_error}",)
                    if self._log_callback:
                        # Only the error that couldn't carry it needs its own line
                        self._log_callback(f"Token refresh failed: {refresh_error}",
                                           "debug" if joined else "warning")
                    raise e
                # Any other exception (AttributeError, TypeError, etc.) propagates immediately

                # Retry operation ONCE (mark as retried to prevent infinite loop)
                kwargs['_retry_attempted'] = True
                return operation_func(*args, **kwargs)
            else:
                # Not a token error, re-raise original exception
                raise

    def _extract_from_json(self, data: Any, path: Optional[List[Union[str, int]]]) -> Any:
        """Extract value from JSON using path (supports dict keys and array indices).

        Args:
            data: JSON data
            path: List of keys/indices to traverse (can be None)

        Returns:
            Extracted value or None
        """
        if path is None:
            return None
        result = data
        for key in path:
            if isinstance(result, dict):
                result = result.get(key)
            elif isinstance(result, list) and isinstance(key, int):
                result = result[key] if key < len(result) else None
            else:
                return None
            if result is None:
                return None
        return result

    def _build_poll_url(self, upload_id: Optional[str]) -> str:
        """Build poll URL with safe None handling for upload_id and auth_token.

        Prevents TypeError when upload_id is None (e.g., from _extract_from_json)
        or auth_token is None by converting both to strings with empty fallback.

        Args:
            upload_id: Upload ID (can be None for K2S-family hosts)

        Returns:
            Poll URL with {upload_id} and {token} placeholders replaced
        """
        return self.config.upload_poll_url.replace(
            "{upload_id}", str(upload_id or "")
        ).replace("{token}", self.auth_token or "")

    def _xferinfo_callback(self, download_total, downloaded, upload_total, uploaded):
        """pycurl progress callback.

        Args:
            download_total: Total bytes to download
            downloaded: Bytes downloaded so far
            upload_total: Total bytes to upload
            uploaded: Bytes uploaded so far

        Returns:
            0 to continue, 1 to abort
        """
        # Update bandwidth counter and calculate speed
        current_time = time.time()
        bytes_since_last = uploaded - self.last_uploaded
        if bytes_since_last > 0:
            self.bandwidth_counter.add(bytes_since_last)
            self.last_uploaded = uploaded

        # Calculate speed (bytes per second) - separate tracking to accumulate bytes correctly
        time_delta = current_time - self.last_time
        if time_delta > 0.1:  # Only update speed every 100ms minimum
            bytes_for_speed = uploaded - self.last_uploaded_for_speed
            if bytes_for_speed > 0:
                self.current_speed_bps = bytes_for_speed / time_delta
            self.last_time = current_time
            self.last_uploaded_for_speed = uploaded

        # Check for cancellation
        if self.should_stop_func and self.should_stop_func():
            return 1  # Abort transfer

        # Notify progress with speed
        if self.on_progress_func and upload_total > 0:
            self.on_progress_func(uploaded, upload_total, self.current_speed_bps)

        return 0

    def upload_file(
        self,
        file_path: Path,
        on_progress: Optional[Callable[[int, int, float], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        md5_hash: Optional[str] = None
    ) -> Dict[str, Any]:
        """Upload file to file host.

        Args:
            file_path: Path to file to upload
            on_progress: Optional progress callback (uploaded_bytes, total_bytes, speed_bps)
            should_stop: Optional cancellation check callback

        Returns:
            Dictionary with upload results

        Raises:
            Exception: If upload fails
        """
        self.on_progress_func = on_progress
        self.should_stop_func = should_stop
        self.last_uploaded = 0
        self.last_time = time.time()
        self.last_uploaded_for_speed = 0
        self.current_speed_bps = 0.0

        if self.adapter:
            return self.adapter.upload(self, file_path)

        # Handle multi-step uploads (like RapidGator) with automatic token retry
        if self.config.upload_init_url:
            return self._with_token_retry(self._upload_multistep, file_path, md5_hash=md5_hash)

        # Standard upload — routed through the same retry wrapper as every
        # other operation, so an expired session refreshes and retries once
        # instead of uploading the payload anonymously.
        return self._with_token_retry(self._upload_standard, file_path)

    # Markers that mean "this URL is a login page, not the page we asked for".
    _LOGIN_URL_MARKERS = ("op=login", "/login")
    # A captcha box on a login page: reCAPTCHA-style widgets, or FileJoker's own
    _CAPTCHA_WIDGET = re.compile(
        r'class=["\'][^"\']*\b(?:g-recaptcha|h-captcha|cf-turnstile)\b|/xcaptcha/', re.I)

    def _looks_like_login_page(self, effective_url: str) -> bool:
        """Detect that a fetch was redirected to a login page.

        Mirrors the check RenameWorker makes for IMX
        (`'login' in edit_page.url`). FileDot answers an unauthenticated
        GET /upload with `302 -> ?op=login`.
        """
        url = (effective_url or "").lower()
        return any(marker in url for marker in self._LOGIN_URL_MARKERS)

    def _raise_if_logged_out(self, effective_url: str, what: str) -> None:
        """Session hosts: a request that ended on the login page means the
        session is dead. Raise SessionExpiredError so _with_token_retry logs
        in again and retries once, instead of treating the login page as the
        page we asked for (a "successful" delete, an account page with no
        storage).
        """
        if self.config.auth_type == "session" and self._looks_like_login_page(effective_url):
            raise SessionExpiredError(
                f"{self.config.name}: {what} redirected to login ({effective_url}) — session expired")

    def _acquire_session_id(self, upload_url: str) -> Optional[str]:
        """Obtain the sess_id required to upload as a logged-in user.

        Returns None for hosts that need no sess_id. Raises
        SessionExpiredError when a session IS required but cannot be
        obtained — the caller must NOT upload in that case.
        """
        if self.config.auth_type != "session":
            return None

        # Method 1: the session cookie doubles as sess_id (FileSpace).
        if self.config.session_cookie_name:
            sess_id = (self.cookie_jar.get(self.config.session_cookie_name) or "").strip()
            if not sess_id:
                raise SessionExpiredError(
                    f"{self.config.name}: session cookie "
                    f"'{self.config.session_cookie_name}' missing or empty — session expired"
                )
            return sess_id

        # Method 2: scrape sess_id from the authenticated upload page (FileDot).
        if not self.config.session_id_regex:
            return None

        upload_page_url = _site_url(self.config.upload_page_url)
        if not upload_page_url:
            base_url = re.sub(r'/[^/]*$', '', upload_url)
            upload_page_url = f"{base_url}/upload"
            if "{" in upload_page_url:
                # upload_url can still carry an unexpanded {server} template:
                # _refresh_auth_token passes config.upload_endpoint raw, and
                # {server} is only substituted inside _upload_standard via
                # _get_upload_server(). Deriving from it yields "{server}/upload",
                # which would silently fetch a garbage URL. Fail loudly — this
                # is a config error, not an expired session, so it is a plain
                # ValueError and must not trigger a re-login retry.
                raise ValueError(
                    f"{self.config.name}: cannot derive an upload page URL from "
                    f"unexpanded template {upload_url!r} — set upload_page_url "
                    f"in the host config"
                )

        cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())

        def setup(curl, hop_url, as_get):
            curl.setopt(pycurl.TIMEOUT, 30)
            curl.setopt(pycurl.USERAGENT, _CHROME_UA)
            if cookie_str:
                curl.setopt(pycurl.COOKIE, cookie_str)

        response = self._perform_following(
            upload_page_url, setup,
            site_url=self._site_base_url(upload_page_url), what="Upload page")
        response_code = response.status
        effective_url = response.effective_url
        page_html = response.body.decode('utf-8', errors='replace')

        if response_code != 200:
            raise SessionExpiredError(
                f"{self.config.name}: upload page returned HTTP {response_code} — session expired"
            )

        if self._looks_like_login_page(effective_url):
            raise SessionExpiredError(
                f"{self.config.name}: upload page redirected to login "
                f"({effective_url}) — session expired"
            )

        match = re.search(self.config.session_id_regex, page_html)
        if not match:
            raise SessionExpiredError(
                f"{self.config.name}: no sess_id field on upload page — session expired"
            )

        sess_id = match.group(1)

        # Hosts whose upload server is chosen by the upload page (FileJoker):
        # read the form from the same page so the upload costs no extra fetch.
        if self.config.upload_form_regex:
            form = re.search(self.config.upload_form_regex, page_html, re.DOTALL)
            if not form:
                # The page proved the session (it had a sess_id), so this is the
                # site changing shape -- a plain ValueError, not a re-login.
                raise ValueError(
                    f"{self.config.name}: no upload form on {effective_url} -- "
                    f"the site's upload page has changed"
                )
            hidden = _hidden_inputs(form.group(2))
            hidden.pop('sess_id', None)  # sent separately, like every session host
            self._upload_form = (urljoin(effective_url, form.group(1)), hidden)

        with self._token_lock:
            self.auth_token = sess_id
            self._session_token_timestamp = time.time()
        return sess_id

    def _session_is_alive(self) -> bool:
        """Cheaply decide whether the current session is still valid.

        Used to disambiguate an auth-shaped rejection AFTER an upload has
        already transferred. Fetching a few KB of account page is far cheaper
        than re-uploading a multi-GB archive to find out.

        Returns True when the account page loads normally (so the session is
        fine and the host's rejection means what it says), False when it
        redirects to login or errors (so the session died mid-upload).

        Conservative when it cannot tell: no user_info_url configured means
        no probe is possible, and it reports True — i.e. treat the rejection
        as genuine and do NOT re-upload.
        """
        if not self.config.user_info_url:
            return True

        cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())

        def setup(curl, hop_url, as_get):
            curl.setopt(pycurl.TIMEOUT, 15)
            curl.setopt(pycurl.USERAGENT, _CHROME_UA)
            if cookie_str:
                curl.setopt(pycurl.COOKIE, cookie_str)

        user_info_url = _site_url(self.config.user_info_url)
        try:
            response = self._perform_following(
                user_info_url, setup,
                site_url=self._site_base_url(user_info_url), what="Account page")
        except pycurl.error:
            # Network trouble tells us nothing about the session. Report alive
            # so we fail terminally rather than re-uploading on a guess.
            return True
        response_code = response.status
        effective_url = response.effective_url

        if response_code != 200:
            return False
        return not self._looks_like_login_page(effective_url)

    def _upload_standard(self, file_path: Path, **kwargs) -> Dict[str, Any]:
        """Perform standard single-step upload.

        Args:
            file_path: Path to file

        Returns:
            Upload result dictionary
        """
        # Get upload URL
        upload_url = self.config.upload_endpoint

        # Replace filename placeholder
        if "{filename}" in upload_url:
            upload_url = upload_url.replace("{filename}", file_path.name)

        # Get server if needed
        server_sess_id = None
        if self.config.get_server:
            upload_url, server_sess_id = self._get_upload_server()

        # Acquire the session BEFORE opening the upload handle. Raises
        # SessionExpiredError if the session is dead, so no payload moves.
        sess_id = self._acquire_session_id(upload_url)

        form_hidden: Dict[str, str] = {}
        if self.config.upload_form_regex and self._upload_form:
            upload_url, form_hidden = self._upload_form

        # Prepare headers (send_file adds Expect: to avoid the 1s stall)
        headers = self._prepare_headers()
        header_list = [f"{k}: {v}" for k, v in headers.items()] if headers else []

        # Session cookies
        cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())

        extra_fields: List[Tuple[str, str]] = []
        if self.config.method != "PUT":
            extra_fields = list({**form_hidden, **self.config.extra_fields}.items())

            # Add session ID if extracted (from upload page HTML or get_server API)
            if sess_id:
                extra_fields.append(('sess_id', sess_id))
            elif server_sess_id:  # Katfile-style: sess_id from get_server API response
                extra_fields.append(('sess_id', server_sess_id))

        response = self.send_file(
            upload_url, file_path, file_field=self.config.file_field,
            extra_fields=extra_fields, headers=header_list,
            cookie_str=cookie_str, put=self.config.method == "PUT")

        response_code = response.status

        if response_code in (401, 403) and self.config.auth_type == "session":
            # Same situation as the body-based rejection below, just
            # signalled by status code. Without this it raises a bare
            # Exception, which _with_token_retry does not catch (its
            # except tuple is pycurl.error / ConnectionError / ValueError)
            # and which the worker's _is_retryable_error treats as
            # retryable — so the payload would be re-uploaded three more
            # times, which is the original bug's waste pattern exactly.
            if self._session_is_alive():
                raise UploadRejectedError(
                    f"Upload rejected with status {response_code}")
            raise SessionExpiredError(
                f"Upload rejected with status {response_code} — session expired")

        if response_code not in [200, 201]:
            raise Exception(f"Upload failed with status {response_code}")

        response_text = response.body.decode('utf-8')
        result = self._parse_response(response_text, response_code)

        # An auth-shaped rejection on an HTTP 200 is ambiguous: either the
        # session died mid-upload, or the account genuinely cannot upload.
        # Re-uploading is only correct in the first case, and the payload
        # is measured in gigabytes — so ask the account page which it is
        # instead of gambling.
        #
        # Gated on check_body_on_success — the same flag delete_file uses
        # for "inspect the body for stale patterns even on a 2xx"
        # (:1829, :1837). It defaults to False, so only hosts that opt in
        # (currently filedot) take this path.
        if (
            self.config.check_body_on_success
            and result.get("status") == "error"
            and self._detect_stale_token_error(response_text, response_code)
        ):
            if self._session_is_alive():
                # Session is fine — the host means what it says. Failing
                # here is terminal: UploadRejectedError is not treated as
                # stale, so nothing re-uploads.
                raise UploadRejectedError(result.get("error", "upload rejected"))
            raise SessionExpiredError(result.get("error", "session expired"))

        return result

    def try_create_by_hash(self, md5_hash: str, filename: str) -> Optional[Dict[str, Any]]:
        """Try to create a file by MD5 hash (K2S-family deduplication).

        Posts to the host's createFileByHash endpoint. If the hash exists
        on the server, a new file entry is created instantly without upload.

        Returns:
            Result dict with url/file_id/deduplication on success,
            None if hash not found on server (caller should upload normally)

        Raises:
            Exception: On auth errors (code 10) or quota exceeded (code 64)
        """
        if not self.config.dedupe_endpoint:
            return None

        base_url = self.config.upload_init_url
        if not base_url:
            return None
        api_base = base_url.rsplit('/', 1)[0]
        dedupe_url = f"{api_base}/{self.config.dedupe_endpoint}"

        body = json.dumps({
            "access_token": self.auth_token or "",
            "hash": md5_hash,
            "name": filename,
            # Pin access so dedup hits don't inherit the account's
            # server-side default (often "premium"). Same override as
            # the normal upload path — see _k2s_default_upload_access.
            "access": _k2s_default_upload_access(),
        }).encode('utf-8')

        curl = pycurl.Curl()
        response_buffer = BytesIO()
        try:
            self._configure_ssl(curl)
            self._configure_proxy(curl)
            curl.setopt(pycurl.URL, dedupe_url)
            curl.setopt(pycurl.USERAGENT, self._USER_AGENT)
            curl.setopt(pycurl.POST, 1)
            curl.setopt(pycurl.POSTFIELDS, body.decode('utf-8'))
            curl.setopt(pycurl.HTTPHEADER, ['Content-Type: application/json'])
            curl.setopt(pycurl.WRITEDATA, response_buffer)
            curl.setopt(pycurl.TIMEOUT, 30)
            curl.perform()

            http_code = curl.getinfo(pycurl.HTTP_CODE)
            response_text = response_buffer.getvalue().decode('utf-8', errors='replace')

            try:
                data = json.loads(response_text)
            except json.JSONDecodeError:
                if self._log_callback:
                    self._log_callback(f"createFileByHash: invalid JSON response", "warning")
                return None

            status = data.get('status', '')
            error_code = data.get('errorCode', 0)

            if status == 'success' and http_code in (200, 201, 202):
                file_id = data.get('id', '')
                link = data.get('link', '')
                # "success" only means the host accepted the request; the copy
                # is built afterwards and sometimes never appears. Don't claim
                # a file exists until getFilesInfo shows it.
                info_id = canonical_file_id_from_url(link) or file_id
                if not info_id or not self._wait_for_hash_copy(api_base, info_id):
                    if self._stop_requested():
                        self._discard_hash_stub(info_id)
                        return None
                    if self._log_callback:
                        self._log_callback(entry(
                            WARN, self.log_gallery or get_clean_filename(filename),
                            note="copy didn't appear, uploading",
                            details=[("File", get_clean_filename(filename))]), "warning")
                    self._discard_hash_stub(info_id)
                    return None
                if self._log_callback:
                    self._log_callback(
                        f"Hash match found — file created without upload: {link}", "debug")
                return {
                    "status": "success",
                    "url": link,
                    "file_id": file_id,
                    "deduplication": True,
                    "hash_copy": True,
                    "raw_response": data
                }

            if error_code == 20:
                if self._log_callback:
                    self._log_callback(f"No hash match on server", "trace")
                return None

            if error_code == 10:
                if self._log_callback:
                    self._log_callback(
                        f"createFileByHash auth error: {data.get('message', 'Unauthorized')} — will upload normally", "warning")
                return None

            if error_code == 64:
                raise Exception(f"Disk quota exceeded: {data.get('message', '')}")

            if self._log_callback:
                self._log_callback(
                    f"createFileByHash error (code {error_code}): {data.get('message', '')}", "warning")
            return None

        except pycurl.error as e:
            if self._log_callback:
                self._log_callback(f"createFileByHash network error: {e}", "warning")
            return None
        finally:
            curl.close()

    def _wait_for_hash_copy(self, api_base: str, file_id: str) -> bool:
        """Poll getFilesInfo until a createFileByHash copy materializes."""
        def _configure(curl):
            self._configure_ssl(curl)
            self._configure_proxy(curl)
            curl.setopt(pycurl.USERAGENT, self._USER_AGENT)

        attempts = -(-_k2s_hash_copy_wait_seconds() // HASH_COPY_POLL_INTERVAL_SEC)
        for _ in range(attempts):
            if self._stop_requested():
                return False
            time.sleep(HASH_COPY_POLL_INTERVAL_SEC)
            try:
                info = _k2s_get_file_info(
                    api_base, self.auth_token or "", file_id, _configure)
            except (pycurl.error, json.JSONDecodeError) as e:
                if self._log_callback:
                    self._log_callback(f"getFilesInfo failed for {file_id}: {e}", "debug")
                continue
            if _hash_copy_is_real(info):
                return True
        return False

    def _stop_requested(self) -> bool:
        return bool(self.should_stop_func and self.should_stop_func())

    def _discard_hash_stub(self, file_id: str) -> None:
        """Best-effort delete of a hash copy that never materialized."""
        if not file_id:
            return
        if not _k2s_delete_empty_hash_copies():
            if self._log_callback:
                self._log_callback(
                    f"Empty hash copy {file_id} kept on {self.config.name} "
                    f"(deleting is off in Advanced settings)", "info")
            return
        try:
            self.delete_file(file_id)
        except Exception as e:
            if self._log_callback:
                self._log_callback(
                    f"Could not delete empty hash stub {file_id}: {e}", "debug")

    def _upload_multistep(self, file_path: Path, md5_hash: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        """Perform multi-step upload (init → upload → poll).

        Args:
            file_path: Path to file
            md5_hash: Pre-computed MD5 hash (avoids recomputation)
            **kwargs: Additional arguments (including _retry_attempted flag)

        Returns:
            Upload result dictionary
        """
        file_size = file_path.stat().st_size

        # Step 1: Ensure we have a file hash for hosts that embed it in the init
        # request (e.g. RapidGator). K2S-family hosts rewrite the file server-side,
        # so any local hash we compute here is never what the backend indexes —
        # for those, the caller passes a sibling's server-side md5 (populated by
        # HostFamilyCoordinator's post-upload poller), and we use it to probe
        # createFileByHash before doing any real upload work.
        file_hash = md5_hash
        if not file_hash and self.config.require_file_hash:
            file_hash = self._calculate_file_hash(file_path)
            if self._log_callback:
                self._log_callback(f"Calculated file hash for {file_path.name}: {file_hash}", "debug")

        # Try hash-based deduplication (K2S-family). Uses whatever md5 the caller
        # passed — for sibling hosts in a backend family that's the primary's
        # server-side md5 read from the DB.
        if md5_hash and self.config.dedupe_endpoint:
            clean_name = self._get_clean_filename(file_path.name)
            if self._log_callback:
                self._log_callback(
                    f"Attempting {self.config.dedupe_endpoint} with md5={md5_hash} for {clean_name}",
                    "debug",
                )
            dedup_result = self.try_create_by_hash(md5_hash, clean_name)
            if dedup_result:
                if self._log_callback:
                    self._log_callback(
                        f"Hash dedup hit for {clean_name} — skipping upload",
                        "debug",
                    )
                return dedup_result

        # Step 2: Initialize upload
        init_url = self.config.upload_init_url
        if not init_url:
            raise ValueError("upload_init_url not configured for multi-step upload")

        curl = pycurl.Curl()
        self._configure_ssl(curl)

        self._configure_proxy(curl)
        response_buffer = BytesIO()

        try:
            # Check if we need POST with JSON body (K2S-style) or GET with query params (RapidGator-style)
            if self.config.init_method == "POST" and self.config.init_body_json:
                # POST with JSON body (K2S-style).
                # Pass access explicitly so uploads don't inherit the
                # account's server-side default (often "premium", which
                # yields links free-tier forum readers can't fetch).
                body = {
                    "access_token": self.auth_token or "",
                    "parent_id": "/",  # Default to root folder
                    "access": _k2s_default_upload_access(),
                }
                body_json = json.dumps(body)

                curl.setopt(pycurl.URL, init_url)
                curl.setopt(pycurl.USERAGENT, self._USER_AGENT)
                curl.setopt(pycurl.POST, 1)
                curl.setopt(pycurl.POSTFIELDS, body_json)
                curl.setopt(pycurl.HTTPHEADER, ["Content-Type: application/json"])
                curl.setopt(pycurl.WRITEDATA, response_buffer)
                curl.setopt(pycurl.TIMEOUT, 30)
                curl.perform()
            else:
                # GET with URL template replacement (RapidGator-style)
                replacements = {
                    "filename": self._get_clean_filename(file_path.name),
                    "size": str(file_size),
                    "token": self.auth_token or "",
                    "hash": file_hash or ""
                }

                for key, value in replacements.items():
                    init_url = init_url.replace(f"{{{key}}}", quote(str(value), safe=''))

                curl.setopt(pycurl.URL, init_url)
                curl.setopt(pycurl.USERAGENT, self._USER_AGENT)
                curl.setopt(pycurl.WRITEDATA, response_buffer)
                curl.setopt(pycurl.TIMEOUT, 30)
                curl.perform()

            response_code = curl.getinfo(pycurl.RESPONSE_CODE)

            # Always try to parse response body for detailed error messages
            response_text = response_buffer.getvalue().decode('utf-8')
            try:
                init_data = json.loads(response_text)
            except json.JSONDecodeError:
                init_data = {}

            if response_code != 200:
                # Try to extract detailed error from API response
                api_status = init_data.get("status")
                error_details = self._extract_from_json(init_data, ["response", "details"]) or \
                               self._extract_from_json(init_data, ["response", "msg"]) or \
                               self._extract_from_json(init_data, ["error"]) or \
                               response_text[:200]  # First 200 chars of response

                raise ValueError(f"Upload init failed for {file_path.name} (HTTP {response_code}, API status {api_status}): {error_details}")

            # Check API status even if HTTP was 200 (support both integer 200 and string "success")
            api_status = init_data.get("status")
            if api_status and api_status not in [200, "success"]:
                error_msg = self._extract_from_json(init_data, ["response", "details"]) or \
                           self._extract_from_json(init_data, ["response", "msg"]) or \
                           f"API returned status {api_status}"
                raise ValueError(f"Upload initialization failed for {file_path.name}: {error_msg}")

            # Extract upload URL and ID
            upload_url = self._extract_from_json(init_data, self.config.upload_url_path)
            upload_id = self._extract_from_json(init_data, self.config.upload_id_path)
            upload_state = self._extract_from_json(init_data, ["response", "upload", "state"])

            # Extract dynamic file field (K2S-specific)
            file_field = self.config.file_field  # Default from config
            if self.config.file_field_path:
                dynamic_field = self._extract_from_json(init_data, self.config.file_field_path)
                if dynamic_field:
                    file_field = dynamic_field

            # Extract form data (K2S-specific: ajax, params, signature)
            form_data: Dict[str, Any] = {}
            if self.config.form_data_path:
                extracted_form_data = self._extract_from_json(init_data, self.config.form_data_path)
                if isinstance(extracted_form_data, dict):
                    form_data = extracted_form_data

            # Check for deduplication (file already exists)
            if upload_state == 2 or (upload_url is None and upload_state is not None):
                existing_url = self._extract_from_json(init_data, ["response", "upload", "file", "url"])
                if existing_url:
                    if self._log_callback: self._log_callback("File already exists on server (deduplication)", "warning")
                    # Extract file_id from dedup response
                    file_id = self._extract_from_json(init_data, self.config.file_id_path) or upload_id
                    return {
                        "status": "success",
                        "url": existing_url,
                        "upload_id": upload_id,
                        "file_id": file_id,
                        "deduplication": True,
                        "raw_response": init_data
                    }

            if not upload_url:
                raise Exception(f"Failed to get upload URL from initialization response for {file_path.name}")

            # upload_id is optional (K2S returns it in upload response, not init response)
            if upload_id and self._log_callback:
                self._log_callback(f"Got upload ID for {file_path.name}: {upload_id}", "debug")

        finally:
            curl.close()

        # Step 3: Upload file

        # Form fields after the file: form_data (K2S: ajax, params, signature).
        # K2S family (Keep2Share, TezFiles, FileBoom) uploads go to the
        # filestore.app CDN which throttles HTTP/2 via flow control to
        # ~0.5 MB/s, so HTTP/1.1 is forced for them.
        response = self.send_file(
            upload_url, file_path, file_field=file_field,
            extra_fields=[(k, str(v)) for k, v in form_data.items()],
            http11=bool(self.config.init_body_json))

        response_code = response.status
        if response_code not in [200, 201]:
            raise Exception(f"File upload for {file_path.name} failed with status {response_code}")

        # Parse upload response (K2S returns URL directly here)
        upload_response_text = response.body.decode('utf-8')
        try:
            upload_data = json.loads(upload_response_text)
        except json.JSONDecodeError:
            upload_data = {}

        # Step 4: Poll for completion
        if self.config.upload_poll_url:
            time.sleep(self.config.upload_poll_delay)

            poll_url = self._build_poll_url(upload_id)

            for attempt in range(self.config.upload_poll_retries):
                curl = pycurl.Curl()
                self._configure_ssl(curl)

                self._configure_proxy(curl)
                response_buffer = BytesIO()

                try:
                    curl.setopt(pycurl.URL, poll_url)
                    curl.setopt(pycurl.WRITEDATA, response_buffer)
                    curl.setopt(pycurl.TIMEOUT, 120)
                    curl.perform()

                    poll_data = json.loads(response_buffer.getvalue().decode('utf-8'))

                    # Check for final URL
                    final_url = self._extract_from_json(poll_data, self.config.link_path)
                    if final_url:
                        # Extract file_id from poll response
                        file_id = self._extract_from_json(poll_data, self.config.file_id_path) or upload_id
                        return {
                            "status": "success",
                            "url": final_url,
                            "upload_id": upload_id,
                            "file_id": file_id,
                            "raw_response": poll_data
                        }

                    # Check for upload state to see if it's still processing
                    state = self._extract_from_json(poll_data, ["response", "upload", "state"])
                    if state == 2:
                        # State 2 means upload is complete - try alternate URL path
                        alternate_url = self._extract_from_json(poll_data, ["response", "file", "url"])
                        if not alternate_url:
                            # Try another path
                            alternate_url = self._extract_from_json(poll_data, ["response", "upload", "file_url"])

                        if alternate_url:
                            if self._log_callback: self._log_callback(f"{file_path.name}: Upload complete (state 2, alternate path)!", "debug")
                            return {
                                "status": "success",
                                "url": alternate_url,
                                "upload_id": upload_id,
                                "file_id": upload_id,
                                "raw_response": poll_data
                            }

                    # Not ready yet, wait and retry
                    if attempt < self.config.upload_poll_retries - 1:
                        time.sleep(self.config.upload_poll_delay)

                finally:
                    curl.close()

            # If we got here, polling timed out - log the last response
            if self._log_callback:
                last = (
                    json.dumps(poll_data)
                    if 'poll_data' in locals()
                    else 'No response'
                )
                self._log_callback(
                    f"{file_path.name}: Upload polling timeout."
                    f" Last response: {last}",
                    "warning",
                )
            raise Exception(f"{file_path.name}: Upload processing timeout - file may still be uploading (got upload_id: {upload_id})")

        # No polling configured - parse upload response directly (K2S-style)
        # Extract URL from upload response
        url = self._extract_from_json(upload_data, self.config.link_path) or ""

        # Extract file_id from upload response using configured path
        file_id = self._extract_from_json(upload_data, self.config.file_id_path) or upload_id

        # K2S-family hosts rewrite uploaded files server-side (MP4 metadata atoms),
        # so the md5 their `createFileByHash` endpoint indexes is only available
        # after backend propagation — typically ~12s. The worker does NOT poll for
        # it here; HostFamilyCoordinator spawns a background poller when the row
        # settles and writes the md5 to the DB before unblocking siblings.
        return {
            "status": "success",
            "url": url,
            "upload_id": upload_id,
            "file_id": file_id,
            "raw_response": upload_data
        }

    def _get_upload_server(self) -> tuple[str, Optional[str]]:
        """Get upload server URL and optional session ID.

        Returns:
            Tuple of (server_url, sess_id):
            - server_url: Upload server URL (may contain replaced placeholders)
            - sess_id: Single-use session ID from get_server API (Katfile-style), 
                       or None if not configured
        """
        if not self.config.get_server:
            return (self.config.upload_endpoint, None)

        # Replace {token} placeholder with API key
        get_server_url = _site_url(self.config.get_server)
        if "{token}" in get_server_url and self.auth_token:
            get_server_url = get_server_url.replace("{token}", self.auth_token)

        def setup(curl, hop_url, as_get):
            # A small JSON answer, but hosts can be slow to give it; a short
            # fixed limit turned brief stalls into permanent upload failures.
            curl.setopt(pycurl.TIMEOUT, self.connect_timeout)
            curl.setopt(pycurl.USERAGENT, _CHROME_UA)

            # Add auth headers if needed
            headers = self._prepare_headers()
            if headers:
                curl.setopt(pycurl.HTTPHEADER, [f"{k}: {v}" for k, v in headers.items()])

        # The lookup carries the API key, so a redirect is followed only to
        # the same site on another TLD (katfile.cloud <-> katfile.com).
        response = self._perform_following(
            get_server_url, setup, site_url=self.config.get_server, what="Upload server lookup")
        status, body = response.status, response.body
        if status in _REDIRECT_CODES:
            raise ValueError(f"Upload server lookup: {status} redirect without a location")

        try:
            data = json.loads(body.decode('utf-8'))
        except ValueError:
            raise ValueError(
                f"Upload server lookup answered {status} with non-JSON: {body[:200]!r}")

        # Extract server URL using configured path
        server_url = self.config.upload_endpoint
        if self.config.server_response_path:
            extracted_url = self._extract_from_json(data, self.config.server_response_path)
            if extracted_url:
                server_url = self.config.upload_endpoint.replace("{server}", extracted_url)
            else:
                raise ValueError(f"Failed to extract server URL from get_server response (path: {self.config.server_response_path})")

        # Extract sess_id if configured (Katfile-style single-use session IDs)
        sess_id = None
        if self.config.server_session_id_path:
            sess_id = self._extract_from_json(data, self.config.server_session_id_path)
            if sess_id:
                if self._log_callback:
                    sess_id_preview = sess_id[:20] if len(sess_id) > 20 else sess_id
                    self._log_callback(f"Extracted single-use sess_id from get_server: {sess_id_preview}...", "debug")
            else:
                # Extraction failed but was expected
                if self._log_callback:
                    self._log_callback(
                        f"ERROR: server_session_id_path configured but extraction failed. Response: {json.dumps(data)[:200]}",
                        "error"
                    )
                raise ValueError(f"Failed to extract required sess_id from get_server API (path: {self.config.server_session_id_path})")

        return (server_url, sess_id)

    def _prepare_headers(self) -> Dict[str, str]:
        """Prepare HTTP headers.

        Returns:
            Dictionary of headers
        """
        headers = {}

        if self.auth_token and self.config.auth_type:
            if self.config.auth_type == "bearer":
                headers["Authorization"] = f"Bearer {self.auth_token}"
            elif self.config.auth_type == "basic":
                auth_string = base64.b64encode(f":{self.auth_token}".encode()).decode()
                headers["Authorization"] = f"Basic {auth_string}"

        return headers

    def _parse_response(self, response_text: str, response_code: int) -> Dict[str, Any]:
        """Parse upload response and extract download link.

        Args:
            response_text: Response body
            response_code: HTTP status code

        Returns:
            Result dictionary with status and URL
        """
        result = {
            "status": "success",
            "timestamp": time.time()
        }

        if self.config.response_type == "json":
            data = json.loads(response_text)
            result["raw_response"] = data

            # Handle array responses
            if isinstance(data, list) and len(data) > 0:
                data = data[0]

            # Extract link using JSON path
            if self.config.link_path:
                link = self._extract_from_json(data, self.config.link_path)
                # XFS-style hosts (filedot, filespace) return the literal
                # string 'undef' as the file code when the upload POST is
                # rejected (stale/invalid session). Treat sentinel values as
                # a failed upload so the worker's retry logic kicks in
                # instead of persisting links like https://host/undef.
                link_str = str(link).strip() if link else ""
                if link_str.lower() in ("", "undef", "error", "null", "none", "false"):
                    result["status"] = "error"
                    result["error"] = (
                        f"Upload rejected by server: invalid file code "
                        f"{link_str!r} in response {json.dumps(data)[:200]}"
                    )
                    return result
                result["url"] = _site_url(self.config.link_prefix) + link_str + self.config.link_suffix

                # Apply regex transformation
                if self.config.link_regex:
                    url_str = result["url"]
                    if isinstance(url_str, str):
                        match = re.search(self.config.link_regex, url_str)
                        if match and match.groups():
                            result["url"] = _site_url(self.config.link_prefix) + match.group(1) + self.config.link_suffix

            # Extract file_id for delete operations
            if self.config.file_id_path:
                file_id = self._extract_from_json(data, self.config.file_id_path)
                if file_id and str(file_id).strip().lower() not in (
                    "undef", "error", "null", "none", "false"
                ):
                    result["file_id"] = str(file_id)

        elif self.config.response_type == "text":
            result["raw_response"] = response_text

            if self.config.link_regex:
                match = re.search(self.config.link_regex, response_text)
                if match:
                    extracted = match.group(1) if match.groups() else match.group(0)
                    result["url"] = _site_url(self.config.link_prefix) + extracted + self.config.link_suffix
                    # For text responses with regex, use the extracted value as file_id
                    # This allows delete operations to work with session-based hosts
                    result["file_id"] = extracted
                else:
                    # No link means no upload: never report success with an
                    # empty URL (the worker would store a blank link).
                    result["status"] = "error"
                    result["error"] = (
                        f"Upload response has no file link: {response_text[:200]!r}"
                    )
            else:
                result["url"] = response_text.strip()

        elif self.config.response_type == "redirect":
            # URL should be in Location header (redirects are followed by
            # _perform_following, so it is not read here)
            result["url"] = ""

        return result

    def _is_same_origin(self, url1: str, url2: str) -> bool:
        """Check if two URLs have the same origin (scheme + domain).

        Used for validating redirects to prevent CSRF attacks.

        Args:
            url1: First URL
            url2: Second URL

        Returns:
            True if same origin, False otherwise
        """
        from urllib.parse import urlparse
        try:
            parsed1 = urlparse(url1)
            parsed2 = urlparse(url2)
            return (parsed1.scheme == parsed2.scheme and
                    parsed1.netloc == parsed2.netloc)
        except Exception:
            # If URL parsing fails, assume different origin for safety
            return False

    def delete_file(self, file_id: str) -> Dict[str, Any]:
        """Delete a file from the host.

        Automatically refreshes stale tokens and retries on auth failures.

        Args:
            file_id: File ID to delete

        Returns:
            Result dictionary

        Raises:
            Exception: If delete fails or not supported
        """
        if self.adapter:
            return self.adapter.delete(self, file_id)

        if not self.config.delete_url:
            raise ValueError(f"{self.config.name} does not support file deletion")

        if self._log_callback:
            self._log_callback(f"Deleting file {file_id} from {self.config.name}...", "debug")

        def _delete_impl(**kwargs) -> Dict[str, Any]:
            """Core delete implementation (wrapped for retry)."""
            # Initialize delete_url (needed for redirect validation)
            delete_url = _site_url(self.config.delete_url or "")

            post_body: Optional[str] = None
            http_header: Optional[List[str]] = None
            custom_request: Optional[str] = None

            # Check if we need POST with JSON body (K2S-style)
            if self.config.delete_body_json:
                body = {
                    "ids": [file_id],
                    "access_token": self.auth_token or ""
                }
                post_body = json.dumps(body)
                http_header = ["Content-Type: application/json"]
            else:
                # Traditional GET/DELETE/POST with URL template replacement
                replacements = {
                    "file_id": file_id,
                    "token": self.auth_token or ""
                }

                # Check if we need POST with form parameters
                if self.config.delete_method == "POST" and self.config.delete_params:
                    # POST with form data (for hosts that need sess_id as POST param)
                    from urllib.parse import urlencode

                    known_params = {"del_code", "sess_id", "file_id"}
                    form_data = dict(self.config.delete_fields)
                    for param in self.config.delete_params:
                        if param not in known_params:
                            if self._log_callback:
                                self._log_callback(f"Unknown delete parameter '{param}' in config - skipping", "warning")
                            continue

                        if param == "del_code":
                            form_data["del_code"] = file_id
                        elif param == "sess_id":
                            form_data["sess_id"] = self.auth_token or ""
                        elif param == "file_id":
                            form_data["file_id"] = file_id

                    post_body = urlencode(form_data)
                else:
                    # GET/DELETE with URL template replacement
                    for key, value in replacements.items():
                        delete_url = delete_url.replace(f"{{{key}}}", value)

                    if self.config.delete_method == "DELETE":
                        custom_request = "DELETE"

            # Send session cookies for session-based auth
            cookie_str = ""
            if self.config.auth_type == "session" and self.cookie_jar:
                cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())

            def setup(curl, hop_url, as_get):
                curl.setopt(pycurl.USERAGENT, _CHROME_UA)
                curl.setopt(pycurl.TIMEOUT, 30)
                if http_header:
                    curl.setopt(pycurl.HTTPHEADER, http_header)
                if as_get:
                    curl.setopt(pycurl.HTTPGET, 1)
                elif post_body is not None:
                    curl.setopt(pycurl.POST, 1)
                    curl.setopt(pycurl.POSTFIELDS, post_body)
                elif custom_request:
                    curl.setopt(pycurl.CUSTOMREQUEST, custom_request)
                if cookie_str:
                    curl.setopt(pycurl.COOKIE, cookie_str)

            response = self._perform_following(
                delete_url, setup, site_url=self._site_base_url(delete_url), what="Delete")

            response_code = response.status
            response_text = response.body.decode('utf-8')
            self._raise_if_logged_out(response.effective_url, "delete")

            # Check for stale token errors based on HTTP status and config
            if response_code in [200, 204]:
                # Direct success - check for stale token patterns if configured
                if self.config.check_body_on_success and self._detect_stale_token_error(response_text, response_code):
                    raise ValueError(f"Stale token error: {response_text[:200]}")
            elif response_code in [301, 302]:
                # Redirect - validate it's same-origin to prevent CSRF attacks
                final_url = response.effective_url
                if not self._is_same_origin(delete_url, final_url):
                    raise ValueError(f"Delete redirected to different origin: {_url_site(final_url)}")
                # Check for stale token patterns even on redirect
                if self.config.check_body_on_success and self._detect_stale_token_error(response_text, response_code):
                    raise ValueError(f"Stale token error: {response_text[:200]}")
            else:
                # Non-success status - always check for stale token errors
                if self._detect_stale_token_error(response_text, response_code):
                    raise ValueError(f"Stale token error: {response_text[:200]}")
                raise ValueError(f"Delete failed with status {response_code}")

            if self._log_callback:
                self._log_callback(f"Successfully deleted file {file_id} from {self.config.name}", "info")

            return {
                "status": "success",
                "file_id": file_id,
                "raw_response": response_text
            }

        # Wrap delete operation with automatic token refresh/retry
        return self._with_token_retry(_delete_impl)

    def get_user_info(self) -> Dict[str, Any]:
        """Get user info including storage and premium status.

        Automatically refreshes stale tokens and retries on auth failures.

        Returns:
            Dictionary with user info

        Raises:
            ValueError: If user info retrieval fails or not supported
        """
        if self.adapter:
            return self.adapter.get_user_info(self)

        if not self.config.user_info_url:
            raise ValueError(f"{self.config.name} does not support user info retrieval")

        pass  # Retrieve user info

        def _get_user_info_impl(**kwargs) -> Dict[str, Any]:
            """Core user info implementation (wrapped for retry)."""
            # user_info_url is guaranteed to exist by the check at the start of get_user_info()
            user_info_url = _site_url(self.config.user_info_url)
            if not user_info_url:
                raise ValueError("user_info_url not configured")

            # Check authentication based on auth type (must be inside for token refresh)
            if self.config.auth_type == "api_key":
                if not self.auth_token:
                    raise ValueError("API key required for user info")
                info_url = user_info_url.replace("{token}", self.auth_token)
            elif self.config.auth_type == "token_login":
                # Thread-safe token read
                with self._token_lock:
                    token = self.auth_token
                if not token:
                    raise ValueError("Authentication token required for user info")
                # Build user info URL with token (must use fresh token after refresh)
                info_url = user_info_url.replace("{token}", token)
            elif self.config.auth_type == "session":
                if not self.cookie_jar:
                    raise ValueError("Session cookies required for user info")
                # Use URL as-is (no token placeholder)
                info_url = user_info_url
            else:
                raise ValueError(f"Unsupported auth type for user info: {self.config.auth_type}")

            body_json: Optional[str] = None
            cookie_str = ""
            # Check if we need POST with JSON body (K2S-style)
            if self.config.user_info_method == "POST" and self.config.user_info_body_json:
                with self._token_lock:
                    token = self.auth_token
                body = {"access_token": token}
                body_json = json.dumps(body)
            elif self.config.auth_type == "session" and self.cookie_jar:
                # Send session cookies for session-based auth
                cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())

            def setup(curl, hop_url, as_get):
                curl.setopt(pycurl.TIMEOUT, 30)
                curl.setopt(pycurl.USERAGENT, _CHROME_UA)
                if body_json is not None:
                    if as_get:
                        curl.setopt(pycurl.HTTPGET, 1)
                    else:
                        curl.setopt(pycurl.POST, 1)
                        curl.setopt(pycurl.POSTFIELDS, body_json)
                    curl.setopt(pycurl.HTTPHEADER, ["Content-Type: application/json"])
                elif cookie_str:
                    curl.setopt(pycurl.COOKIE, cookie_str)

            response = self._perform_following(
                info_url, setup, site_url=self._site_base_url(user_info_url), what="Account page")

            response_code = response.status
            self._raise_if_logged_out(response.effective_url, "account page")

            # Raise ValueError on auth errors (caught by _with_token_retry)
            if response_code == 401:
                raise ValueError("Unauthorized: Authentication failed (401)")
            elif response_code == 403:
                raise ValueError("Forbidden: Access denied (403)")
            elif response_code != 200:
                raise ValueError(f"User info retrieval failed with status {response_code}")

            response_text = response.body.decode('utf-8')

            # For JSON responses, check API status field (K2S-style)
            if not self.config.storage_regex:
                try:
                    data = json.loads(response_text)
                    api_status = data.get("status")
                    if api_status:
                        # Accept common success indicators
                        success_values = ["success", "ok", "OK", "200", 200, "true", True]
                        if api_status not in success_values:
                            error_msg = data.get("message", "Unknown API error")
                            raise ValueError(f"API returned status '{api_status}': {error_msg}")
                except json.JSONDecodeError:
                    pass  # Not JSON, will be handled below

            # Check if we need HTML parsing (storage_regex) or JSON parsing
            if self.config.storage_regex:
                # HTML response - extract storage using regex
                result: Dict[str, Any] = {"raw_response": "HTML response (not logged)"}

                pass  # Parse HTML for storage

                match = re.search(self.config.storage_regex, response_text, re.DOTALL)
                if match:
                    if "used_unit" in match.re.groupindex:
                        # Named groups carry their own units:
                        # "0.0 MB of 50 GB" -> used/used_unit, total/total_unit
                        used_bytes = parse_size(f"{match.group('used')} {match.group('used_unit')}")
                        total_bytes = parse_size(f"{match.group('total')} {match.group('total_unit')}")
                    else:
                        # Plain groups: (used, total) in GB
                        # Example: "566.87 of 10240 GB" -> groups (566.87, 10240)
                        used_bytes = int(float(match.group(1)) * 1024 * 1024 * 1024)
                        total_bytes = int(float(match.group(2)) * 1024 * 1024 * 1024)
                    left_bytes = total_bytes - used_bytes

                    result['storage_total'] = total_bytes
                    result['storage_used'] = used_bytes
                    result['storage_left'] = left_bytes

                    pass  # Storage extracted from HTML
                else:
                    # Regex didn't match - log the entire HTML response in the details
                    if self._log_callback: self._log_callback(
                        f"Storage regex did not match HTML response (full response)\n{response_text}",
                        "warning"
                    )
            else:
                # JSON response - extract using JSON paths
                data = json.loads(response_text)
                result = {"raw_response": data}

                if self.config.storage_total_path:
                    result['storage_total'] = self._extract_from_json(data, self.config.storage_total_path)

                if self.config.storage_left_path:
                    result['storage_left'] = self._extract_from_json(data, self.config.storage_left_path)

                if self.config.storage_used_path:
                    result['storage_used'] = self._extract_from_json(data, self.config.storage_used_path)

                # Fallback: calculate storage_total from storage_left + storage_used if missing
                if result.get('storage_total') is None:
                    storage_left = result.get('storage_left')
                    storage_used = result.get('storage_used')
                    if storage_left is not None and storage_used is not None:
                        try:
                            result['storage_total'] = int(storage_left) + int(storage_used)
                        except (ValueError, TypeError):
                            pass

                if self.config.premium_status_path:
                    result['is_premium'] = self._extract_from_json(data, self.config.premium_status_path)

            pass  # User info retrieved

            return result

        # Wrap user info operation with automatic token refresh/retry
        return self._with_token_retry(_get_user_info_impl)

    def get_session_state(self) -> Dict[str, Any]:
        """Extract current session state for persistence by worker.

        Returns:
            Dictionary with cookies, token, timestamp for worker to persist
        """
        return {
            'cookies': self.cookie_jar.copy(),
            'token': self.auth_token,
            'timestamp': self._session_token_timestamp
        }

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[bytes] = None,
        follow_redirects: bool = True,
        count_bandwidth: bool = True,
        timeout: int = 60,
        reauth: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        """General-purpose HTTP request through this client's session.

        Wraps pycurl with the class's existing proxy, SSL, cookie jar, and
        bandwidth counter plumbing. With ``reauth`` it runs inside
        _with_token_retry so a stale session triggers the same reauth path
        used by uploads and user-info calls.

        Args:
            method: HTTP method ("GET", "POST", etc.)
            url: Target URL.
            headers: Optional extra request headers (name -> value).
            body: Optional request body as bytes (for POST/PUT).
            follow_redirects: Whether to follow 3xx redirects. They are
                followed by hand, only to the same site (see
                _follow_site_redirect); False makes a single request.
            count_bandwidth: If True, response body bytes are added to
                self.bandwidth_counter so file-manager activity shows up in
                the worker's bandwidth tracking.
            timeout: Total request timeout in seconds.
            reauth: If True, a 401/403 raises so _with_token_retry logs in
                again and retries once. If False, the request is made once
                and a 401/403 is returned as the status.

        Returns:
            Tuple of (status_code, response_headers_dict, response_body_bytes).
            response_headers_dict has lowercase header names; multi-valued
            headers (Set-Cookie) are parsed into self.cookie_jar directly.

        Raises:
            ValueError: On 401/403 (with ``reauth``) so _with_token_retry can
                trigger reauth, and on a redirect to another site. Messages
                name only the site, never the full URL.
        """
        def _request_impl(**kwargs) -> Tuple[int, Dict[str, str], bytes]:
            method_upper = method.upper()
            # Session cookies from the jar (reuses the upload session)
            cookie_str = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())
            # Caller-supplied headers
            header_list = [f"{name}: {value}" for name, value in (headers or {}).items()]

            def setup(curl, hop_url, as_get):
                curl.setopt(pycurl.TIMEOUT, timeout)
                curl.setopt(pycurl.USERAGENT, _CHROME_UA)

                if as_get or method_upper == "GET":
                    curl.setopt(pycurl.HTTPGET, 1)
                elif method_upper == "POST":
                    curl.setopt(pycurl.POST, 1)
                    if body is not None:
                        curl.setopt(pycurl.POSTFIELDS, body)
                else:
                    curl.setopt(pycurl.CUSTOMREQUEST, method_upper)
                    if body is not None:
                        curl.setopt(pycurl.POSTFIELDS, body)

                if cookie_str:
                    curl.setopt(pycurl.COOKIE, cookie_str)
                if header_list:
                    curl.setopt(pycurl.HTTPHEADER, header_list)

            if follow_redirects:
                response = self._perform_following(
                    _site_url(url), setup, site_url=self._site_base_url(url), what="Request")
            else:
                response, _location = self._perform_once(_site_url(url), setup)
            status = response.status

            # Surface auth failures so _with_token_retry reauths
            if reauth:
                if status == 401:
                    raise ValueError(f"Unauthorized (401) for {_url_site(url)}")
                if status == 403:
                    raise ValueError(f"Forbidden (403) for {_url_site(url)}")
            # A session host that bounced us to its login page: the
            # session is dead, not the folder empty or the action done.
            if follow_redirects:
                self._raise_if_logged_out(response.effective_url, "page")

            # Parse response headers and capture Set-Cookie rotations
            response_headers: Dict[str, str] = {}
            header_text = response.header_text
            for line in header_text.split("\r\n"):
                if ":" not in line:
                    continue
                name, _, value = line.partition(":")
                name_lower = name.strip().lower()
                value = value.strip()
                if name_lower == "set-cookie":
                    cookie_pair = value.split(";", 1)[0]
                    if "=" in cookie_pair:
                        ck_name, ck_value = cookie_pair.split("=", 1)
                        self.cookie_jar[ck_name.strip()] = ck_value.strip()
                response_headers[name_lower] = value

            response_body = response.body
            if count_bandwidth and response_body:
                self.bandwidth_counter.add(len(response_body))

            return status, response_headers, response_body

        if not reauth:
            return _request_impl()
        return self._with_token_retry(_request_impl)

    def test_credentials(self) -> Dict[str, Any]:
        """Test if credentials are valid.

        Returns:
            Dictionary with test results: {success: bool, message: str, user_info: dict}
        """
        if self.adapter:
            return self.adapter.test_credentials(self)

        try:
            if self.config.requires_auth:
                # Check authentication based on auth type
                if self.config.auth_type == "token_login":
                    if not self.auth_token:
                        return {
                            "success": False,
                            "message": "No authentication token available",
                            "error": "Not logged in"
                        }
                elif self.config.auth_type == "session":
                    if not self.cookie_jar:
                        return {
                            "success": False,
                            "message": "No session cookies available",
                            "error": "Not logged in"
                        }

                # Test using user info endpoint if available
                if self.config.user_info_url:
                    user_info = self.get_user_info()
                    return {
                        "success": True,
                        "message": "Successfully validated credentials",
                        "user_info": user_info
                    }
                else:
                    # No way to test, assume valid if we have a token
                    return {
                        "success": True,
                        "message": "Token exists (unable to verify)",
                        "warning": "No validation endpoint available"
                    }
            else:
                # No auth required
                return {
                    "success": True,
                    "message": "No authentication required"
                }

        except Exception as e:
            return {
                "success": False,
                "message": f"Credential validation failed: {str(e)}",
                "error": str(e)
            }

    def test_upload(self, cleanup: bool = True) -> Dict[str, Any]:
        """Test upload by uploading a small dummy file.

        Args:
            cleanup: If True, delete the test file after upload

        Returns:
            Dictionary with test results: {success: bool, message: str, file_id: str, url: str}
        """
        import tempfile

        try:
            # Create a small test ZIP file
            test_zip_path = Path(tempfile.gettempdir()) / "test_bbdrop.zip"

            with zipfile.ZipFile(test_zip_path, 'w', zipfile.ZIP_STORED) as zf:
                # Add a tiny text file to the ZIP
                zf.writestr("test.txt", "bbdrop test file - safe to delete")

            if self._log_callback: self._log_callback(f"Created test file: {test_zip_path} ({test_zip_path.stat().st_size} bytes)", "debug")

            # Attempt upload
            result = self.upload_file(test_zip_path)

            if result.get('status') == 'success':
                # Use proper file_id extraction (consistent with upload flow)
                file_id = result.get('file_id') or result.get('upload_id')
                download_url = result.get('url', '')

                # Cleanup: delete the test file if requested and delete is supported
                if cleanup and self.supports_delete() and file_id:
                    try:
                        delete_result = self.delete_file(file_id)
                        delete_note = (delete_result or {}).get('message')
                        cleanup_msg = (f" (test file {delete_note})" if delete_note
                                       else " (test file deleted)")
                    except Exception as e:
                        cleanup_msg = f" (cleanup failed: {e})"
                else:
                    cleanup_msg = " (test file not deleted)"

                # Delete local test ZIP
                test_zip_path.unlink(missing_ok=True)

                return {
                    "success": True,
                    "message": f"Upload test successful{cleanup_msg}",
                    "file_id": file_id,
                    "url": download_url
                }
            else:
                # Delete local test ZIP
                test_zip_path.unlink(missing_ok=True)

                return {
                    "success": False,
                    "message": "Upload test failed",
                    "error": result.get('error', 'Unknown error')
                }

        except Exception as e:
            # Clean up test file on error
            if 'test_zip_path' in locals():
                Path(test_zip_path).unlink(missing_ok=True)

            return {
                "success": False,
                "message": f"Upload test failed: {str(e)}",
                "error": str(e)
            }

    def supports_user_info(self) -> bool:
        """Whether this host can report account info (adapter, else config)."""
        return supports_user_info(self.host_id, self.config)

    def supports_delete(self) -> bool:
        """Whether this host can delete files (adapter, else config)."""
        return supports_delete(self.host_id, self.config)

    def get_cached_storage_from_login(self) -> Optional[Dict[str, Any]]:
        """Get storage data that was opportunistically cached during login.

        This allows callers to get storage info without making a separate /info API call,
        since many APIs return storage data as part of the login response.

        Returns:
            Dictionary with storage_total, storage_left, storage_used if available,
            or None if no storage data was cached during login
        """
        return self._cached_storage_from_login
