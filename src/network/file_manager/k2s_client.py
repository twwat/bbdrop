"""K2S-family file manager client (Keep2Share, TezFiles, FileBoom).

All three hosts share the same API v2 — just different base URLs.
Auth is via permanent API key passed as access_token in JSON POST bodies.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from src.network.file_manager.client import (
    BatchResult,
    FileInfo,
    FileListResult,
    FileManagerCapabilities,
    FileManagerClient,
    FolderListResult,
    OperationResult,
    RemoteJobStatus,
)
from src.core.host_registry import get_display_name
from src.utils.logger import log

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient

# API base URLs per host
K2S_API_BASES = {
    "keep2share": "https://k2s.cc/api/v2",
    "fileboom": "https://fboom.me/api/v2",
    "tezfiles": "https://tezfiles.com/api/v2",
}

# Public file-page domains per host — used to build Copy-Link / Open-in-
# Browser URLs. The API client is shared across the family but the three
# sites live on distinct domains, so the link must come from host_id.
K2S_FILE_DOMAINS = {
    "keep2share": "https://k2s.cc",
    "fileboom": "https://fboom.me",
    "tezfiles": "https://tezfiles.com",
}

K2S_CAPABILITIES = FileManagerCapabilities(
    can_rename=True,
    can_move=True,
    can_delete=True,
    can_copy=False,
    can_change_access=True,
    can_create_folder=True,
    can_remote_upload=True,
    can_trash=False,
    can_get_download_link=True,
    has_batch_operations=True,
    max_items_per_page=10000,
    sortable_columns=["name", "date_created"],
)


class K2SFileManagerClient(FileManagerClient):
    """File manager for Keep2Share, TezFiles, and FileBoom via API v2."""

    def __init__(self, host_id: str, file_host_client: "FileHostClient", timeout: int = 30):
        """Create the client.

        Args:
            host_id: One of the K2S-family host ids.
            file_host_client: The host's shared client. All HTTP goes through
                it (the host's proxy, the app's bandwidth counter, same-site
                redirects) and its ``auth_token`` is the API key.
            timeout: Per-request timeout in seconds.
        """
        self.host_id = host_id
        self._http = file_host_client
        self.timeout = timeout
        self.api_base = K2S_API_BASES.get(host_id, "").rstrip("/")
        if not self.api_base:
            raise ValueError(f"Unknown K2S-family host: {host_id}")

    # ------------------------------------------------------------------
    # Low-level API call
    # ------------------------------------------------------------------

    def _api_call(self, endpoint: str, body: Optional[dict] = None) -> Dict[str, Any]:
        """POST JSON to a K2S API endpoint.

        Args:
            endpoint: API endpoint name (e.g. 'getFilesList').
            body: Request body dict (access_token is added automatically).

        Returns:
            Parsed JSON response.

        Raises:
            RuntimeError: On HTTP or API-level errors.
        """
        url = f"{self.api_base}/{endpoint}"
        payload = dict(body or {})
        payload["access_token"] = self._http.auth_token

        status, _headers, resp_body = self._http.request(
            "POST",
            url,
            headers={"Content-Type": "application/json"},
            body=json.dumps(payload).encode("utf-8"),
            timeout=self.timeout,
            reauth=False,
        )

        raw = resp_body.decode("utf-8")

        if status not in (200, 201, 202):
            # Include response body for diagnostics
            msg = raw[:200]
            try:
                err = json.loads(raw)
                if isinstance(err, dict):
                    msg = err.get("message") or err.get("errorCode") or raw[:200]
            except json.JSONDecodeError:
                pass
            raise RuntimeError(f"K2S API {endpoint} returned HTTP {status}: {msg}")

        data = json.loads(raw)

        # K2S uses 'code' for error signaling (200/201/202 = ok)
        code = data.get("code")
        if code and int(code) not in (200, 201, 202):
            raise RuntimeError(
                f"K2S API {endpoint} error {code}: {data.get('message', raw)}"
            )

        return data

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_file_info(item: dict) -> FileInfo:
        """Convert a K2S API file/folder dict to FileInfo."""
        created = None
        date_str = item.get("date_created")
        if date_str:
            try:
                created = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                pass

        # K2S getFilesList puts access/content_type inside extended_info;
        # getFilesInfo has them at the top level.
        extended = item.get("extended_info") or {}
        access = item.get("access") or extended.get("access", "public")
        content_type = item.get("content_type") or extended.get("content_type")

        return FileInfo(
            id=item.get("id", ""),
            name=item.get("name", ""),
            is_folder=bool(item.get("is_folder", False)),
            size=int(item.get("size", 0)),
            created=created,
            access=access,
            is_available=bool(item.get("is_available", True)),
            md5=item.get("md5"),
            content_type=content_type,
            parent_id=item.get("parent_id"),
            metadata=copy.deepcopy(item),
        )

    # ------------------------------------------------------------------
    # Abstract method implementations
    # ------------------------------------------------------------------

    def list_files(
        self,
        folder_id: str = "/",
        page: int = 1,
        per_page: int = 100,
        sort_by: str = "name",
        sort_dir: str = "asc",
    ) -> FileListResult:
        sort_val = 1 if sort_dir == "asc" else -1
        body: Dict[str, Any] = {
            "limit": per_page,
            "offset": (page - 1) * per_page,
            "sort": {sort_by: sort_val},
            "extended_info": True,
        }
        if folder_id and folder_id != "/":
            body["parent"] = folder_id

        data = self._api_call("getFilesList", body)
        files_raw = data.get("files", [])
        parsed = [self._parse_file_info(f) for f in files_raw]

        # K2S may return folders mixed with files in getFilesList (is_folder=true).
        # If it doesn't, fall back to getFoldersList — but only when we got no
        # folders at all in the file listing.
        has_folders_in_list = any(fi.is_folder for fi in parsed)
        if page == 1 and not has_folders_in_list:
            try:
                folder_body: Dict[str, Any] = {}
                if folder_id and folder_id != "/":
                    folder_body["parent_id"] = folder_id
                folder_data = self._api_call("getFoldersList", folder_body)
                folder_names = folder_data.get("foldersList", [])
                folder_ids = folder_data.get("foldersIds", [])
                # K2S getFoldersList only returns names + ids (no access/date).
                # The tree view gets full metadata from getFilesList when
                # folders are listed there.
                synthetic_folders = [
                    FileInfo(id=fid, name=(folder_names[i] if i < len(folder_names) else fid), is_folder=True)
                    for i, fid in enumerate(folder_ids)
                ]
                parsed = synthetic_folders + parsed
            except RuntimeError as exc:
                log(f"K2S getFoldersList fallback failed: {exc}",
                    level="warning", category="file_manager")

        total = int(data.get("total", len(parsed)))
        return FileListResult(files=parsed, total=total, page=page, per_page=per_page)

    def list_folders(self, parent_id: str = "/") -> FolderListResult:
        body = {}
        if parent_id and parent_id != "/":
            body["parent_id"] = parent_id

        data = self._api_call("getFoldersList", body)

        folder_names = data.get("foldersList", [])
        folder_ids = data.get("foldersIds", [])
        parent_names = data.get("parentFoldersList", [])
        parent_ids = data.get("parentFoldersIds", [])

        folders = []
        for i, fid in enumerate(folder_ids):
            name = folder_names[i] if i < len(folder_names) else fid
            folders.append(FileInfo(id=fid, name=name, is_folder=True))

        breadcrumb = []
        for i, pid in enumerate(parent_ids):
            pname = parent_names[i] if i < len(parent_names) else pid
            breadcrumb.append((pid, pname))

        return FolderListResult(folders=folders, breadcrumb=breadcrumb)

    def create_folder(
        self, name: str, parent_id: str = "/", access: str = "public"
    ) -> OperationResult:
        data = self._api_call("createFolder", {
            "name": name,
            "parent": parent_id,
            "access": access,
        })
        folder_id = data.get("id", "")
        return OperationResult(success=True, message=f"Folder created", data={"id": folder_id})

    def rename(self, item_id: str, new_name: str) -> OperationResult:
        self._api_call("updateFile", {"id": item_id, "new_name": new_name})
        return OperationResult(success=True, message="Renamed")

    def _batch_update_result(self, data: dict, item_ids: List[str]) -> BatchResult:
        """Turn an updateFiles answer into a BatchResult.

        Only ids the host listed count; unlisted ids fail as unconfirmed.
        """
        succeeded: List[str] = []
        failed: List[Tuple[str, str]] = []
        seen = set()
        for result in data.get("files", []):
            fid = result.get("id", "")
            seen.add(fid)
            if result.get("status") == "success":
                succeeded.append(fid)
            else:
                errors = result.get("errors", ["Unknown error"])
                failed.append((fid, str(errors[0]) if errors else "Unknown error"))

        host = get_display_name(self.host_id)
        for fid in item_ids:
            if fid not in seen:
                failed.append((fid, f"{host} didn't confirm it"))
        return BatchResult(succeeded=succeeded, failed=failed)

    def move(self, item_ids: List[str], dest_folder_id: str) -> BatchResult:
        if len(item_ids) == 1:
            self._api_call("updateFile", {
                "id": item_ids[0],
                "new_parent": dest_folder_id,
            })
            return BatchResult(succeeded=item_ids)

        # Batch move
        data = self._api_call("updateFiles", {
            "ids": item_ids,
            "new_parent": dest_folder_id,
        })

        return self._batch_update_result(data, item_ids)

    def delete(self, item_ids: List[str]) -> BatchResult:
        data = self._api_call("deleteFiles", {"ids": item_ids})
        deleted = data.get("deleted", 0)
        if deleted == len(item_ids):
            return BatchResult(succeeded=list(item_ids))

        # deleteFiles gives only a count; read back to learn which ids are still there.
        host = get_display_name(self.host_id)
        try:
            infos = self.get_info(item_ids)
        except Exception as e:
            reason = f"{host} deleted {deleted} of {len(item_ids)}; couldn't check which: {e}"
            return BatchResult(succeeded=[], failed=[(i, reason) for i in item_ids])

        still_there = set()
        for fi in infos:
            storage = ((fi.metadata or {}).get("extended_info") or {}).get("storage_object")
            if fi.is_available and storage not in ("removed", "deleted"):
                still_there.add(fi.id)
        return BatchResult(
            succeeded=[i for i in item_ids if i not in still_there],
            failed=[(i, f"{host} didn't delete it") for i in item_ids if i in still_there],
        )

    def get_info(self, item_ids: List[str]) -> List[FileInfo]:
        data = self._api_call("getFilesInfo", {
            "ids": item_ids,
            "extended_info": True,
        })
        return [self._parse_file_info(f) for f in data.get("files", [])]

    def get_capabilities(self) -> FileManagerCapabilities:
        return K2S_CAPABILITIES

    # ------------------------------------------------------------------
    # Optional operations
    # ------------------------------------------------------------------

    def change_access(self, item_ids: List[str], access: str) -> BatchResult:
        if len(item_ids) == 1:
            self._api_call("updateFile", {
                "id": item_ids[0],
                "new_access": access,
            })
            return BatchResult(succeeded=item_ids)

        data = self._api_call("updateFiles", {
            "ids": item_ids,
            "new_access": access,
        })

        return self._batch_update_result(data, item_ids)

    def get_download_link(self, file_id: str) -> str:
        info = self.get_info([file_id])
        if not info:
            return ""
        domain = K2S_FILE_DOMAINS.get(self.host_id)
        if not domain:
            return ""
        return f"{domain}/file/{file_id}"

    def remote_upload_add(
        self, urls: List[str], folder_id: str = "/"
    ) -> OperationResult:
        data = self._api_call("remoteUploadAdd", {"urls": urls})
        accepted = data.get("acceptedUrls", [])
        rejected = data.get("rejectedUrls", [])
        return OperationResult(
            success=len(accepted) > 0,
            message=f"{len(accepted)} accepted, {len(rejected)} rejected",
            data={"accepted": accepted, "rejected": rejected},
        )

    def remote_upload_status(
        self, job_ids: Optional[List[str]] = None
    ) -> List[RemoteJobStatus]:
        body = {}
        if job_ids:
            body["ids"] = job_ids
        data = self._api_call("remoteUploadStatus", body)

        jobs = []
        for job in data.get("jobs", []):
            jobs.append(RemoteJobStatus(
                job_id=job.get("id", ""),
                status=job.get("status", "unknown"),
                progress=int(job.get("progress", 0)),
                file_id=job.get("file_id"),
            ))
        return jobs

    def get_account_info(self) -> dict:
        return self._api_call("accountInfo")
