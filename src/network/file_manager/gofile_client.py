"""Gofile file manager.

Every request goes through the adapter's guarded api_call, so Gofile's rate
and ban rules hold here too: one request at a time, a second apart, and a
cool-down after a rate-limit answer.

Listing a folder is Premium-only on Gofile. A free account gets
NeedsPremium("Needs Gofile Premium") from list_files, list_folders and
get_info (the folder tree shows it as an error row, so the window is never
empty without a reason). Creating folders, renaming and deleting work on any
account; move and copy are Premium-only and Gofile says so itself.

Ids: a folder or file is its UUID, and "/" is the account's root folder. Any
other id is refused before a request is made. The breadcrumb comes from the
(name, parent) pairs that listings have shown (gofile._known_folders).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from src.network.file_manager.client import (
    BatchResult,
    FileInfo,
    FileListResult,
    FileManagerCapabilities,
    FileManagerClient,
    FolderListResult,
    OperationResult,
)
from src.network.hosts.base import NeedsPremium
from src.network.hosts.gofile import (
    INVENTORY_MAX_PAGES,
    LISTING_PAGE_SIZE,
    TOO_MANY_PAGES,
    UNREADABLE_LISTING,
    GofileAdapter,
    GofileError,
    GofileNotFound,
    _state_lock,
    _token,
    _UUID_RE,
    _known_folders,
    account,
    api_call,
    check_id,
    forget,
    key_digest,
    node_info,
    reparent,
    require_premium,
)

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient

CAPABILITIES = FileManagerCapabilities(
    can_rename=True,
    can_move=True,
    can_delete=True,
    can_copy=True,
    can_create_folder=True,
    can_trash=False,
    can_remote_upload=False,
    can_change_access=False,
    list_files_includes_folders=True,
    max_items_per_page=LISTING_PAGE_SIZE,
)

_ROOT = "/"
_SORT_FIELDS = {"name": "name", "size": "size", "created": "createTime"}
_STOPPING = (GofileError, NeedsPremium)


def _is_root(folder_id: str) -> bool:
    return folder_id in (_ROOT, "")


class GofileFileManagerClient(FileManagerClient):
    """File manager for Gofile, on its REST API."""

    def __init__(self, file_host_client: "FileHostClient"):
        self._client = file_host_client

    # -- ids and bookkeeping ---------------------------------------------------------

    def _digest(self) -> str:
        return key_digest(_token(self._client))

    def _folder_uuid(self, folder_id: str) -> Optional[str]:
        """The folder's UUID, None for the root; anything else raises before a request."""
        return None if _is_root(folder_id) else check_id(folder_id)

    def _real(self, uuid: Optional[str]) -> str:
        """The UUID of a folder, the account's root folder when ``uuid`` is None."""
        return uuid if uuid is not None else account(self._client)["root_folder"]

    @staticmethod
    def _shown(real: str, root: Optional[str]) -> str:
        """The file manager's id for a folder UUID ("/" for the root)."""
        return _ROOT if real == root else real

    def _remember(self, shown: str, name: Any, folders: List[FileInfo]) -> None:
        """Note the names and parents a listing shows, for the breadcrumb."""
        digest = self._digest()
        with _state_lock:
            known = _known_folders.setdefault(digest, {})
            if shown != _ROOT and isinstance(name, str):
                known[shown] = (name, known.get(shown, (name, None))[1])
            for folder in folders:
                known[folder.id] = (folder.name, shown)

    def _forget_known(self, ids: List[str]) -> None:
        """Drop folders, and every folder inside them, from the breadcrumb names."""
        with _state_lock:
            known = _known_folders.get(self._digest())
            if not known:
                return
            removed = set(ids)
            grew = True
            while grew:
                inside = {i for i, (_n, parent) in known.items()
                          if parent in removed and i not in removed}
                grew = bool(inside)
                removed |= inside
            for ident in removed:
                known.pop(ident, None)

    # -- reading ---------------------------------------------------------------------

    def _read_folder(self, uuid: Optional[str], query: Dict[str, Any]) -> Tuple[
            str, Dict[str, Any], Dict[str, Any], List[FileInfo]]:
        """One page of a folder: (the file manager's id of the folder, its
        data, the page's metadata, its children as FileInfo)."""
        info = require_premium(self._client)
        root = info["root_folder"]
        real = uuid if uuid is not None else root
        shown = self._shown(real, root)
        meta: Dict[str, Any] = {}
        data = api_call(self._client, "GET", f"contents/{real}", query=query, meta=meta)
        children = data.get("children")
        if children is None and data.get("childrenCount") == 0:
            children = {}
        if not isinstance(children, dict):
            # Never read a bad answer as "an empty folder"
            raise GofileError(UNREADABLE_LISTING)
        entries: List[FileInfo] = []
        for key, node in children.items():
            if not isinstance(node, dict):
                raise GofileError(UNREADABLE_LISTING)
            entries.append(node_info(node, key, shown))
        return shown, data, meta, entries

    def list_files(self, folder_id: str = "/", page: int = 1, per_page: int = 100,
                   sort_by: str = "name", sort_dir: str = "asc") -> FileListResult:
        uuid = self._folder_uuid(folder_id)
        per_page = max(1, min(per_page, LISTING_PAGE_SIZE))
        page = max(1, page)
        shown, data, meta, entries = self._read_folder(uuid, {
            "page": page, "pageSize": per_page,
            "sortField": _SORT_FIELDS.get(sort_by, "name"),
            "sortDirection": -1 if sort_dir == "desc" else 1})
        self._remember(shown, data.get("name"), [e for e in entries if e.is_folder])
        total = meta.get("totalCount")
        if not isinstance(total, int) or isinstance(total, bool):
            total = len(entries)
        return FileListResult(files=entries, total=total, page=page, per_page=per_page)

    def list_folders(self, parent_id: str = "/") -> FolderListResult:
        uuid = self._folder_uuid(parent_id)
        folders: List[FileInfo] = []
        name: Any = None
        shown = _ROOT
        for number in range(1, INVENTORY_MAX_PAGES + 1):
            shown, data, meta, entries = self._read_folder(uuid, {
                "page": number, "pageSize": LISTING_PAGE_SIZE,
                "sortField": "name", "sortDirection": 1})
            name = data.get("name")
            folders += [e for e in entries if e.is_folder]
            if meta.get("hasNextPage") is not True:
                break
        else:
            raise GofileError(TOO_MANY_PAGES)
        self._remember(shown, name, folders)

        breadcrumb: List[Tuple[str, str]] = [(_ROOT, "Root")]
        if shown != _ROOT:
            with _state_lock:
                known = _known_folders.get(self._digest(), {})
                chain: List[Tuple[str, str]] = []
                current: Optional[str] = shown
                while current and current != _ROOT and current in known and len(chain) < 100:
                    label, parent = known[current]
                    chain.append((current, label))
                    current = parent
            breadcrumb += reversed(chain)
        return FolderListResult(folders=folders, breadcrumb=breadcrumb)

    def get_info(self, item_ids: List[str]) -> List[FileInfo]:
        ids = [None if _is_root(i) else check_id(i) for i in item_ids]
        require_premium(self._client)
        out: List[FileInfo] = []
        for asked, uuid in zip(item_ids, ids):
            real = self._real(uuid)
            try:
                data = api_call(self._client, "GET", f"contents/{real}")
            except GofileNotFound:
                out.append(FileInfo(id=asked, name="", is_folder=False, is_available=False))
                continue
            info = node_info(data, asked)
            info.id = asked
            parent = data.get("parentFolder")
            if isinstance(parent, str) and _UUID_RE.fullmatch(parent):
                info.parent_id = parent
            out.append(info)
        return out

    # -- changing --------------------------------------------------------------------
    #
    # Needs no tier check: create and rename work on free accounts, delete too,
    # and Gofile answers move and copy for a free account with "needs Premium",
    # which is shown as it is.

    def create_folder(self, name: str, parent_id: str = "/",
                      access: str = "public") -> OperationResult:
        uuid = self._folder_uuid(parent_id)
        try:
            real = self._real(uuid)
            data = api_call(self._client, "POST", "contents/createFolder",
                            body={"parentFolderId": real, "folderName": name})
        except _STOPPING as e:
            return OperationResult(False, str(e))
        new_id = data.get("id")
        if not isinstance(new_id, str) or not _UUID_RE.fullmatch(new_id):
            return OperationResult(True, "Folder created")
        shown_parent = parent_id if uuid is not None else _ROOT
        with _state_lock:
            _known_folders.setdefault(self._digest(), {})[new_id] = (
                str(data.get("name") or name), shown_parent)
        return OperationResult(True, "Folder created", data={"id": new_id})

    def rename(self, item_id: str, new_name: str) -> OperationResult:
        item = check_id(item_id)
        try:
            api_call(self._client, "PUT", f"contents/{item}/update",
                     body={"attribute": "name", "attributeValue": new_name})
        except _STOPPING as e:
            return OperationResult(False, str(e))
        with _state_lock:
            known = _known_folders.get(self._digest(), {})
            if item in known:
                known[item] = (new_name, known[item][1])
        return OperationResult(True, "Renamed")

    def _batch(self, method: str, path: str, ids: List[str],
               body: Dict[str, Any]) -> BatchResult:
        """One request for every id: all of them succeed, or all of them fail."""
        if not ids:
            return BatchResult(succeeded=[])
        try:
            api_call(self._client, method, path, body=body)
        except _STOPPING as e:
            return BatchResult(succeeded=[], failed=[(i, str(e)) for i in ids])
        return BatchResult(succeeded=list(ids))

    def move(self, item_ids: List[str], dest_folder_id: str) -> BatchResult:
        ids = [check_id(i) for i in item_ids]
        dest_uuid = self._folder_uuid(dest_folder_id)
        try:
            dest = self._real(dest_uuid)
        except _STOPPING as e:
            return BatchResult(succeeded=[], failed=[(i, str(e)) for i in ids])
        result = self._batch("PUT", "contents/move", ids,
                             {"contentsId": ",".join(ids), "folderId": dest})
        if result.succeeded:
            shown = _ROOT if dest_uuid is None else dest
            with _state_lock:
                known = _known_folders.get(self._digest(), {})
                for ident in result.succeeded:
                    if ident in known:
                        known[ident] = (known[ident][0], shown)
            # A move keeps ids, so the scan still sees them; only their place changes
            reparent(self._client, result.succeeded, dest)
        return result

    def copy(self, item_ids: List[str], dest_folder_id: str) -> BatchResult:
        ids = [check_id(i) for i in item_ids]
        dest_uuid = self._folder_uuid(dest_folder_id)
        try:
            dest = self._real(dest_uuid)
        except _STOPPING as e:
            return BatchResult(succeeded=[], failed=[(i, str(e)) for i in ids])
        return self._batch("POST", "contents/copy", ids,
                           {"contentsId": ",".join(ids), "folderId": dest})

    def delete(self, item_ids: List[str]) -> BatchResult:
        ids = [check_id(i) for i in item_ids]
        result = self._batch("DELETE", "contents", ids, {"contentsId": ",".join(ids)})
        if result.succeeded:
            forget(self._client, result.succeeded)
            self._forget_known(result.succeeded)
        return result

    def get_capabilities(self) -> FileManagerCapabilities:
        return CAPABILITIES

    def get_account_info(self) -> dict:
        """The account as the adapter reads it. A free account is returned too,
        so the dialog's account line says "Free"."""
        return GofileAdapter().get_user_info(self._client)
