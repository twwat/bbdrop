"""RapidGator file availability checker using check_link API.

Accepts up to 25 comma-separated URLs per API call.
Uses token-based authentication (same token from FileHostClient login).
"""

import json
from typing import TYPE_CHECKING, Dict, List, Optional, Any
from urllib.parse import quote

from src.utils.logger import log

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient


class RapidgatorFileChecker:
    """Checks file availability on RapidGator via the check_link API."""

    API_BASE = 'https://rapidgator.net/api/v2'
    BATCH_SIZE = 25

    def __init__(self, file_host_client: "FileHostClient", timeout: int = 30):
        """Create the checker.

        Args:
            file_host_client: RapidGator's shared client. Every request goes
                through it (the host's proxy, the app's bandwidth counter,
                same-site redirects) and its ``auth_token`` is the API token.
            timeout: Per-request timeout in seconds.
        """
        self._http = file_host_client
        self.timeout = timeout

    def _api_call(self, urls: List[str]) -> Dict[str, Any]:
        """Call the check_link API with a batch of URLs.

        Args:
            urls: List of URLs to check (max BATCH_SIZE).

        Returns:
            Parsed JSON response from the API.

        Raises:
            Exception: On HTTP errors or connection failures.
        """
        url_csv = ','.join(urls)
        api_url = f"{self.API_BASE}/file/check_link?token={self._http.auth_token}&url={quote(url_csv)}"

        status_code, _headers, resp_body = self._http.request(
            "GET", api_url, timeout=self.timeout, reauth=False,
        )

        if status_code != 200:
            raise Exception(f"API returned HTTP {status_code}")

        return json.loads(resp_body.decode('utf-8'))

    def check_urls(self, urls: List[str]) -> Dict[str, Optional[bool]]:
        """Check availability of multiple URLs, batching into groups of 25.

        Args:
            urls: List of RapidGator file URLs to check.

        Returns:
            Dict mapping each URL to True (available), False (unavailable),
            or None (error/unknown).
        """
        if not urls:
            return {}

        result: Dict[str, Optional[bool]] = {url: None for url in urls}

        for i in range(0, len(urls), self.BATCH_SIZE):
            batch = urls[i:i + self.BATCH_SIZE]
            try:
                response = self._api_call(batch)
                # API returns {"response": [{"url": ..., "status": "ACCESS"|"NO ACCESS"|...}],
                # "status": 200}. A missing URL simply won't appear in the list.
                links = response.get('response') or []
                if not isinstance(links, list):
                    links = []
                for link_info in links:
                    if not isinstance(link_info, dict):
                        continue
                    link_url = link_info.get('url', '')
                    link_status = link_info.get('status', '')
                    if link_url in result:
                        result[link_url] = (str(link_status).upper() == 'ACCESS')
            except Exception as e:
                log(f"RapidGator check_link batch failed: {e}", level="error", category="scanner")

        return result

    def check_gallery(self, download_urls: List[str]) -> Dict[str, Any]:
        """Check availability of all files in a gallery.

        Args:
            download_urls: List of RapidGator download URLs for the gallery.

        Returns:
            Dict with keys: status, online, offline, errors, total, offline_urls
        """
        if not download_urls:
            return {'status': 'unknown', 'online': 0, 'offline': 0, 'errors': 0, 'total': 0, 'offline_urls': []}

        availability = self.check_urls(download_urls)

        online = offline = errors = 0
        offline_urls = []

        for url, is_available in availability.items():
            if is_available is True:
                online += 1
            elif is_available is False:
                offline += 1
                offline_urls.append(url)
            else:
                errors += 1

        total = len(download_urls)
        if total == 0:
            status = 'unknown'
        elif offline == 0 and errors == 0:
            status = 'online'
        elif online == 0 and errors == 0:
            status = 'offline'
        else:
            status = 'partial'

        return {
            'status': status,
            'online': online,
            'offline': offline,
            'errors': errors,
            'total': total,
            'offline_urls': offline_urls,
        }
