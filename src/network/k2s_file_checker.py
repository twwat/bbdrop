"""K2S file availability checker using getFilesInfo API.

Works for Keep2Share, FileBoom, and TezFiles (same API, different domains).
Supports batch checking up to 10,000 file IDs per call.
"""

import json
from typing import TYPE_CHECKING, Dict, List, Optional, Any

from src.utils.logger import log

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient


class K2SFileChecker:
    """Checks file availability on K2S-family hosts via getFilesInfo API."""

    def __init__(self, api_base: str, file_host_client: "FileHostClient",
                 batch_size: int = 10000, timeout: int = 30):
        """Create the checker.

        Args:
            api_base: The host's API base URL.
            file_host_client: The host's shared client. Every request goes
                through it (the host's proxy, the app's bandwidth counter,
                same-site redirects) and its ``auth_token`` is the API key.
            batch_size: File IDs per getFilesInfo call.
            timeout: Per-request timeout in seconds.
        """
        self.api_base = api_base.rstrip('/')
        self._http = file_host_client
        self.batch_size = batch_size
        self.timeout = timeout

    def _api_post(self, endpoint: str, body: dict) -> dict:
        """POST to a K2S API endpoint with access_token injected automatically.

        Args:
            endpoint: API endpoint name (e.g. 'getFoldersList', 'getFilesList').
            body: Request body dict. 'access_token' is added automatically.

        Returns:
            Parsed JSON response dict.

        Raises:
            Exception: On HTTP errors or connection failures.
        """
        url = f"{self.api_base}/{endpoint}"
        payload = dict(body)
        payload['access_token'] = self._http.auth_token

        status_code, _headers, resp_body = self._http.request(
            "POST",
            url,
            headers={"Content-Type": "application/json"},
            body=json.dumps(payload).encode("utf-8"),
            timeout=self.timeout,
            reauth=False,
        )

        if status_code != 200:
            body_preview = resp_body.decode('utf-8', errors='replace')[:500]
            raise Exception(f"API returned HTTP {status_code}: {body_preview!r}")

        return json.loads(resp_body.decode('utf-8'))

    def get_all_files(self) -> list[dict]:
        """Walk all folders recursively and return a flat list of all file dicts.

        Uses getFoldersList to enumerate folders and getFilesList to enumerate
        files within each folder. Starts from the root ('/') and recurses into
        every subfolder.

        Returns:
            Flat list of file dicts as returned by getFilesList, each containing
            at minimum: id, name, size, is_available, extended_info.
        """
        all_files: list[dict] = []
        self._walk_folder('/', all_files)
        return all_files

    def _walk_folder(self, folder_id: str, all_files: list[dict]) -> None:
        """Recursively collect files from folder_id and all its subfolders.

        Args:
            folder_id: Folder ID to walk ('/') for root.
            all_files: Accumulator list to append file dicts into.
        """
        # Enumerate subfolders. The API expects 'parent_id' here (NOT 'parent' —
        # that gets silently ignored and returns the root listing, which causes
        # infinite recursion). Root is expressed as an empty body.
        # Errors propagate: a partial walk would mark un-walked files as offline,
        # so the scan_coordinator treats any walk failure as a host-skip signal.
        body = {} if folder_id == '/' else {'parent_id': folder_id}
        resp = self._api_post('getFoldersList', body)
        subfolder_ids: list[str] = resp.get('foldersIds', [])

        # Enumerate files in this folder (skip root — root has no files directly).
        # Paginate with the API's max page size (1000); API rejects larger limits
        # with HTTP 406 "Params limit must be between 1 and 1000".
        if folder_id != '/':
            page_size = 1000
            offset = 0
            while True:
                fresp = self._api_post('getFilesList', {
                    'parent': folder_id,
                    'limit': page_size,
                    'offset': offset,
                    'extended_info': True,
                })
                page = fresp.get('files', [])
                all_files.extend(page)
                if len(page) < page_size:
                    break
                offset += page_size

        # Recurse into subfolders
        for subfolder_id in subfolder_ids:
            self._walk_folder(subfolder_id, all_files)

    def calc_storage_used(self, files: list[dict]) -> int:
        """Sum sizes of files where extended_info.storage_object == 'available'.

        Args:
            files: List of file dicts as returned by get_all_files().

        Returns:
            Total bytes used by available files.
        """
        total = 0
        for f in files:
            ext = f.get('extended_info', {}) or {}
            if ext.get('storage_object') == 'available':
                total += f.get('size', 0)
        return total

    def check_gallery_from_inventory(
        self,
        file_id_to_url: dict[str, str],
        inventory: dict[str, dict],
    ) -> dict[str, Any]:
        """Check gallery availability from a pre-fetched inventory dict.

        Avoids making any API calls — uses the inventory built by get_all_files().

        Args:
            file_id_to_url: Dict mapping file_id to its download URL.
            inventory: Dict mapping file_id to file dict (keyed by 'id').
                       Build from get_all_files() via {f['id']: f for f in files}.

        Returns:
            Same shape as check_gallery():
            {status, online, offline, errors, total, offline_urls}.
            status is one of: 'online', 'offline', 'partial', 'unknown'.
        """
        if not file_id_to_url:
            return {'status': 'unknown', 'online': 0, 'offline': 0, 'errors': 0, 'total': 0, 'offline_urls': []}

        online = offline = 0
        errors = 0  # kept for shape compat with check_gallery(); always 0 here
        offline_urls: list[str] = []

        for fid, url in file_id_to_url.items():
            file_info = inventory.get(fid)
            if file_info is None:
                # File not found in account — treat as offline
                offline += 1
                offline_urls.append(url)
            else:
                ext = file_info.get('extended_info', {}) or {}
                if ext.get('storage_object') == 'available':
                    online += 1
                else:
                    offline += 1
                    offline_urls.append(url)

        total = len(file_id_to_url)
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

    # ---------------------------------------------------------------------------
    # DEPRECATED — kept for rollback only. Do not use in new code.
    # ---------------------------------------------------------------------------

    def _api_call(self, file_ids: List[str]) -> Dict[str, Any]:
        """Call getFilesInfo API endpoint with a batch of file IDs.

        Args:
            file_ids: List of file IDs to check (max batch_size per call).

        Returns:
            Parsed JSON response dict with 'files' list.

        Raises:
            Exception: On HTTP errors or connection failures.
        """
        url = f"{self.api_base}/getFilesInfo"
        body = json.dumps({"ids": file_ids, "access_token": self._http.auth_token})

        status_code, _headers, resp_body = self._http.request(
            "POST",
            url,
            headers={"Content-Type": "application/json"},
            body=body.encode("utf-8"),
            timeout=self.timeout,
            reauth=False,
        )

        if status_code != 200:
            raise Exception(f"API returned HTTP {status_code}")

        return json.loads(resp_body.decode('utf-8'))

    def check_files(self, file_ids: List[str]) -> Dict[str, Optional[bool]]:
        """Check availability of files by their IDs.

        Splits into batches of batch_size and calls the API for each batch.
        Files that fail to check (API error, missing from response) get None.

        .. deprecated::
            Use get_all_files() + check_gallery_from_inventory() instead.
            Kept for rollback compatibility.

        Args:
            file_ids: List of K2S file IDs to check.

        Returns:
            Dict mapping file_id to True (available), False (unavailable), or None (error).
        """
        if not file_ids:
            return {}

        result: Dict[str, Optional[bool]] = {fid: None for fid in file_ids}

        for i in range(0, len(file_ids), self.batch_size):
            batch = file_ids[i:i + self.batch_size]
            try:
                response = self._api_call(batch)
                files_list = response.get('files', [])
                for file_info in files_list:
                    fid = file_info.get('id')
                    if fid and fid in result:
                        result[fid] = file_info.get('is_available', False)
            except Exception as e:
                log(f"K2S getFilesInfo batch failed: {e}", level="error", category="scanner")

        return result

    def check_gallery(self, file_id_to_url: Dict[str, str]) -> Dict[str, Any]:
        """Check availability of all files in a gallery.

        .. deprecated::
            Use get_all_files() + check_gallery_from_inventory() instead.
            Kept for rollback compatibility.

        Args:
            file_id_to_url: Dict mapping file_id to its download URL.

        Returns:
            Dict with keys: status, online, offline, errors, total, offline_urls.
            status is one of: 'online', 'offline', 'partial', 'unknown'.
        """
        if not file_id_to_url:
            return {'status': 'unknown', 'online': 0, 'offline': 0, 'errors': 0, 'total': 0, 'offline_urls': []}

        file_ids = list(file_id_to_url.keys())
        availability = self.check_files(file_ids)

        online = offline = errors = 0
        offline_urls: List[str] = []

        for fid, is_available in availability.items():
            if is_available is True:
                online += 1
            elif is_available is False:
                offline += 1
                if fid in file_id_to_url:
                    offline_urls.append(file_id_to_url[fid])
            else:
                errors += 1

        total = len(file_ids)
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
