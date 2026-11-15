"""1fichier file manager.

Every request goes through the adapter's guarded api_call (folder_listing and
remove_files wrap it), so 1fichier's rate and ban rules hold here too. Folder
listings are cached for 30 seconds in onefichier.py, shared by every client,
and this client edits the cached listing after each of its own actions so the
next listing shows the change without asking 1fichier again.

Ids: a folder is "/" (the root, 1fichier's folder 0) or its number as text; a
file is its link id (the part after "?" in its link, the same on every link
domain). file/info.cgi is never called: 1fichier bans for it.
"""

from __future__ import annotations

import copy
from datetime import datetime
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
from src.network.hosts.onefichier import (
    DELETE_REFUSED,
    TRASH_NOTE,
    OneFichierError,
    OneFichierGone,
    _as_int,
    _client_folder_id,
    _file_info_from_item,
    _log,
    _scrub,
    api_call,
    cache_edit,
    check_file_id,
    drop_file,
    drop_folder,
    folder_listing,
    gone_message,
    link_id,
    link_ids,
    listed_file_id,
    listed_folder_id,
    mark_gone,
    paris_time,
    remove_files,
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
    can_get_download_link=False,
    list_files_includes_folders=True,
)

NO_COPY_FOLDERS = "1fichier can't copy folders"


def _folder_number(folder_id: str) -> int:
    """1fichier's folder number for a file manager folder id."""
    if folder_id in ("/", "", "0"):
        return 0
    if not str(folder_id).isdigit():
        raise OneFichierError(f"Not a 1fichier folder: {_scrub(str(folder_id))}")
    return int(folder_id)


def _link(file_id: str) -> str:
    """The link 1fichier's API takes for a file; a malformed id raises."""
    return f"https://1fichier.com/?{check_file_id(file_id)}"


def _refusal(answer: Dict[str, Any], default: str) -> str:
    return _scrub(str(answer.get("message") or "")) or default


def _ok(answer: Dict[str, Any]) -> bool:
    return str(answer.get("status", "")).upper() == "OK"


# -- edits of the cached listings (all inside cache_edit) -----------------------

def _find_file(listings: Dict[int, Dict], file_id: str) -> Optional[Dict]:
    for answer in listings.values():
        for item in answer.get("items") or []:
            if listed_file_id(item) == file_id:
                return copy.deepcopy(item)
    return None


def _find_folder(listings: Dict[int, Dict], number: int) -> Optional[Dict]:
    for answer in listings.values():
        for sub in answer.get("sub_folders") or []:
            if listed_folder_id(sub) == number:
                return copy.deepcopy(sub)
    return None


def _add_file(listings: Dict[int, Dict], dest: int, item: Dict) -> None:
    answer = listings.get(dest)
    if answer is None:
        return
    items = answer.setdefault("items", [])
    if not any(listed_file_id(i) == listed_file_id(item) for i in items):
        items.append(item)


def _add_folder(listings: Dict[int, Dict], dest: int, sub: Dict) -> None:
    answer = listings.get(dest)
    if answer is None:
        return
    subs = answer.setdefault("sub_folders", [])
    if not any(listed_folder_id(s) == listed_folder_id(sub) for s in subs):
        subs.append(sub)


class OneFichierFileManagerClient(FileManagerClient):
    """File manager for 1fichier, on its REST API."""

    def __init__(self, file_host_client: "FileHostClient"):
        self._client = file_host_client

    # -- reading ------------------------------------------------------------------

    @staticmethod
    def _entries(answer: Dict[str, Any], number: int) -> Tuple[List[FileInfo], List[FileInfo]]:
        """(folders, files) of a listing answer."""
        parent = _client_folder_id(number)
        folders: List[FileInfo] = []
        for sub in answer.get("sub_folders") or []:
            sub_id = listed_folder_id(sub)
            if sub_id is None:
                continue
            folders.append(FileInfo(
                id=str(sub_id), name=str(sub.get("name") or ""), is_folder=True,
                created=paris_time(sub.get("create_date")), parent_id=parent))
        files: List[FileInfo] = []
        for item in answer.get("items") or []:
            entry = _file_info_from_item(item)
            if entry is None:
                continue
            info = entry[1]
            info.content_type = item.get("content-type") or None
            info.parent_id = parent
            files.append(info)
        return folders, files

    @staticmethod
    def _sort(infos: List[FileInfo], sort_by: str, sort_dir: str) -> List[FileInfo]:
        desc = sort_dir == "desc"
        infos = sorted(infos, key=lambda f: f.name.lower())     # ties keep name order
        if sort_by == "created":
            return sorted(infos, key=lambda f: f.created or datetime.min, reverse=desc)
        if sort_by == "size":
            return sorted(infos, key=lambda f: f.size, reverse=desc)
        return sorted(infos, key=lambda f: f.name.lower(), reverse=desc)

    def list_files(self, folder_id: str = "/", page: int = 1, per_page: int = 100,
                   sort_by: str = "name", sort_dir: str = "asc") -> FileListResult:
        number = _folder_number(folder_id)
        folders, files = self._entries(folder_listing(self._client, number), number)
        everything = self._sort(folders, sort_by, sort_dir) + self._sort(files, sort_by, sort_dir)
        per_page = max(1, per_page)
        start = (max(1, page) - 1) * per_page
        return FileListResult(files=everything[start:start + per_page], total=len(everything),
                              page=page, per_page=per_page)

    def list_folders(self, parent_id: str = "/") -> FolderListResult:
        number = _folder_number(parent_id)
        folders, _files = self._entries(folder_listing(self._client, number), number)
        breadcrumb = [("/", "Root")]
        if number != 0:
            with cache_edit(self._client) as (_listings, known):
                chain: List[Tuple[str, str]] = []
                current: Optional[str] = str(number)
                while current and current != "/" and current in known and len(chain) < 100:
                    name, parent = known[current]
                    chain.append((current, name))
                    current = parent
            breadcrumb += reversed(chain)
        return FolderListResult(folders=folders, breadcrumb=breadcrumb)

    def _is_folder(self, item_id: str) -> bool:
        """A folder id is a number; a file id is a link id, which can be all
        digits, so what the cached listings show decides first."""
        if self._gone("file", item_id) is not None:   # a gone file leaves the listings
            return False
        with cache_edit(self._client) as (listings, known):
            if item_id in known:
                return True
            if _find_file(listings, item_id) is not None:
                return False
        return item_id.isdigit()

    def _split(self, item_ids: List[str]) -> Tuple[List[str], List[str]]:
        """(file ids, folder ids), each in the order given."""
        files: List[str] = []
        folders: List[str] = []
        for item_id in item_ids:
            (folders if self._is_folder(item_id) else files).append(item_id)
        return files, folders

    # -- changing -----------------------------------------------------------------
    #
    # 1fichier bans for repeated 404/410, so an action stops at the first
    # OneFichierError (a 404/410, a rejected key, a rate limit): the items not
    # yet sent fail with its message and nothing more is requested. Ids that
    # got a 404/410 are remembered as gone (mark_gone) and fail locally.

    def _gone(self, kind: str, ident: str) -> Optional[str]:
        return gone_message(self._client, kind, ident)

    def _stopped(self, error: OneFichierError, kind: str, ids: List[str]) -> str:
        """Remember ids a 404/410 was about; return the message to fail them with."""
        if isinstance(error, OneFichierGone):
            mark_gone(self._client, kind, ids, str(error))
        return str(error)

    def _not_gone(self, kind: str, ids: List[str], failed: List[Tuple[str, str]]) -> List[str]:
        """The ids that may be sent: not known to be gone and, for files, valid
        link ids. The others are added to ``failed`` without a request."""
        live: List[str] = []
        for ident in ids:
            if kind == "file":
                try:
                    check_file_id(ident)
                except OneFichierError as e:
                    failed.append((ident, str(e)))
                    continue
            gone = self._gone(kind, ident)
            if gone is None:
                live.append(ident)
            else:
                failed.append((ident, gone))
        return live

    def create_folder(self, name: str, parent_id: str = "/",
                      access: str = "public") -> OperationResult:
        parent = _folder_number(parent_id)
        gone = self._gone("folder", str(parent))
        if gone is not None:
            return OperationResult(False, gone)
        try:
            answer = api_call(self._client, "folder/mkdir.cgi",
                              {"name": name, "folder_id": parent})
        except OneFichierGone as e:
            return OperationResult(False, self._stopped(e, "folder", [str(parent)]))
        if not _ok(answer):
            return OperationResult(False, _refusal(answer, "1fichier did not create the folder"))
        new_id = _as_int(answer.get("folder_id"), None)
        if new_id is None:
            return OperationResult(True, "Folder created")
        shown = str(answer.get("name") or name)
        with cache_edit(self._client) as (listings, known):
            _add_folder(listings, parent, {"id": new_id, "name": shown, "create_date": None})
            known[str(new_id)] = (shown, _client_folder_id(parent))
        return OperationResult(True, "Folder created", data={"id": str(new_id)})

    def rename(self, item_id: str, new_name: str) -> OperationResult:
        kind = "folder" if self._is_folder(item_id) else "file"
        gone = self._gone(kind, item_id)
        if gone is not None:
            return OperationResult(False, gone)
        if kind == "folder":
            number = int(item_id)
            try:
                answer = api_call(self._client, "folder/mv.cgi",
                                  {"folder_id": number, "rename": new_name})
            except OneFichierGone as e:
                return OperationResult(False, self._stopped(e, kind, [item_id]))
            if not _ok(answer):
                return OperationResult(False, _refusal(answer, "1fichier did not rename the folder"))
            with cache_edit(self._client) as (listings, known):
                for listing_number, listing in listings.items():
                    for sub in listing.get("sub_folders") or []:
                        if listed_folder_id(sub) == number:
                            sub["name"] = new_name
                    if listing_number == number:
                        listing["name"] = new_name
                if item_id in known:
                    known[item_id] = (new_name, known[item_id][1])
            return OperationResult(True, "Renamed")

        try:
            check_file_id(item_id)
        except OneFichierError as e:
            return OperationResult(False, str(e))
        try:
            answer = api_call(self._client, "file/rename.cgi", {
                "urls": [{"url": _link(item_id), "filename": new_name}]})
        except OneFichierGone as e:
            return OperationResult(False, self._stopped(e, kind, [item_id]))
        if item_id not in link_ids(answer.get("urls")):
            return OperationResult(False, _refusal(answer, "1fichier did not rename the file"))
        with cache_edit(self._client) as (listings, _known):
            for listing in listings.values():
                for item in listing.get("items") or []:
                    if listed_file_id(item) == item_id:
                        item["filename"] = new_name
        return OperationResult(True, "Renamed")

    def move(self, item_ids: List[str], dest_folder_id: str) -> BatchResult:
        dest = _folder_number(dest_folder_id)
        files, folders = self._split(item_ids)
        succeeded: List[str] = []
        failed: List[Tuple[str, str]] = []
        # Set by the first stopping error; everything after it fails without a request.
        halted = self._gone("folder", str(dest))
        if halted is not None:
            return BatchResult(succeeded=[], failed=[(i, halted) for i in files + folders])
        files = self._not_gone("file", files, failed)
        folders = self._not_gone("folder", folders, failed)

        if files:
            try:
                answer = api_call(self._client, "file/mv.cgi", {
                    "urls": [_link(i) for i in files], "destination_folder_id": dest})
            except OneFichierError as e:
                halted = self._stopped(e, "file", files)
                failed += [(i, halted) for i in files]
            except Exception as e:
                failed += [(i, str(e)) for i in files]
            else:
                moved = link_ids(answer.get("urls"))
                reason = _refusal(answer, "1fichier did not move the file")
                with cache_edit(self._client) as (listings, _known):
                    for file_id in files:
                        if file_id not in moved:
                            failed.append((file_id, reason))
                            continue
                        succeeded.append(file_id)
                        item = _find_file(listings, file_id)
                        drop_file(listings, file_id)
                        if item is not None:
                            _add_file(listings, dest, item)

        for folder in folders:
            if halted is not None:
                failed.append((folder, halted))
                continue
            number = int(folder)
            try:
                answer = api_call(self._client, "folder/mv.cgi", {
                    "folder_id": number, "destination_folder_id": dest})
            except OneFichierError as e:
                halted = self._stopped(e, "folder", [folder])
                failed.append((folder, halted))
                continue
            except Exception as e:
                failed.append((folder, str(e)))
                continue
            if not _ok(answer):
                failed.append((folder, _refusal(answer, "1fichier did not move the folder")))
                continue
            succeeded.append(folder)
            with cache_edit(self._client) as (listings, known):
                sub = _find_folder(listings, number)
                drop_folder(listings, number)
                if sub is not None:
                    _add_folder(listings, dest, sub)
                if folder in known:
                    known[folder] = (known[folder][0], _client_folder_id(dest))
        return BatchResult(succeeded=succeeded, failed=failed)

    def copy(self, item_ids: List[str], dest_folder_id: str) -> BatchResult:
        dest = _folder_number(dest_folder_id)
        files, folders = self._split(item_ids)
        failed: List[Tuple[str, str]] = [(i, NO_COPY_FOLDERS) for i in folders]
        succeeded: List[str] = []
        halted = self._gone("folder", str(dest))
        if halted is not None:
            return BatchResult(succeeded=[], failed=failed + [(i, halted) for i in files])
        files = self._not_gone("file", files, failed)
        if files:
            try:
                answer = api_call(self._client, "file/cp.cgi", {
                    "urls": [_link(i) for i in files], "folder_id": dest})
            except OneFichierError as e:
                message = self._stopped(e, "file", files)
                failed += [(i, message) for i in files]
            except Exception as e:
                failed += [(i, str(e)) for i in files]
            else:
                copies = {}
                for entry in answer.get("urls") if isinstance(answer.get("urls"), list) else []:
                    if isinstance(entry, dict):
                        source = link_id(entry.get("from_url"))
                        if source is not None:
                            copies[source] = link_id(entry.get("to_url"))
                reason = _refusal(answer, "1fichier did not copy the file")
                with cache_edit(self._client) as (listings, _known):
                    for file_id in files:
                        if file_id not in copies:
                            failed.append((file_id, reason))
                            continue
                        succeeded.append(file_id)
                        item = _find_file(listings, file_id)
                        if item is not None and copies[file_id] is not None:
                            item["url"] = _link(copies[file_id])
                            _add_file(listings, dest, item)
        return BatchResult(succeeded=succeeded, failed=failed)

    def delete(self, item_ids: List[str]) -> BatchResult:
        files, folders = self._split(item_ids)
        succeeded: List[str] = []
        failed: List[Tuple[str, str]] = []
        message = ""
        halted: Optional[str] = None
        files = self._not_gone("file", files, failed)
        folders = self._not_gone("folder", folders, failed)

        if files:
            try:
                removed, answer = remove_files(self._client, files)
            except OneFichierError as e:
                halted = self._stopped(e, "file", files)
                failed += [(i, halted) for i in files]
            except Exception as e:
                failed += [(i, str(e)) for i in files]
            else:
                reason = DELETE_REFUSED.format(message=_scrub(str(answer.get("message") or "")))
                with cache_edit(self._client) as (listings, _known):
                    for file_id in files:
                        if file_id in removed:
                            succeeded.append(file_id)
                            drop_file(listings, file_id)
                        else:
                            failed.append((file_id, reason))
                if removed:
                    message = TRASH_NOTE
                    _log(self._client, f"{len(removed)} file(s) {TRASH_NOTE}", "info")

        for folder in folders:
            if halted is not None:
                failed.append((folder, halted))
                continue
            number = int(folder)
            try:
                answer = api_call(self._client, "folder/rm.cgi", {"folder_id": number})
            except OneFichierError as e:
                halted = self._stopped(e, "folder", [folder])
                failed.append((folder, halted))
                continue
            except Exception as e:
                failed.append((folder, str(e)))
                continue
            if not _ok(answer):
                failed.append((folder, _refusal(answer, "1fichier did not delete the folder")))
                continue
            succeeded.append(folder)
            with cache_edit(self._client) as (listings, known):
                drop_folder(listings, number)
                known.pop(folder, None)
        return BatchResult(succeeded=succeeded, failed=failed, message=message)

    def get_info(self, item_ids: List[str]) -> List[FileInfo]:
        """What the cached listings hold for these ids. Never asks 1fichier:
        file/info.cgi is off limits."""
        wanted = set(item_ids)
        found: Dict[str, FileInfo] = {}
        with cache_edit(self._client) as (listings, _known):
            snapshot = copy.deepcopy(listings)
        for number, answer in snapshot.items():
            folders, files = self._entries(answer, number)
            for info in folders + files:
                if info.id in wanted:
                    found.setdefault(info.id, info)
        return [found[i] for i in item_ids if i in found]

    def get_capabilities(self) -> FileManagerCapabilities:
        return CAPABILITIES

    def get_account_info(self) -> dict:
        # The host client's guarded user/info.cgi (5-minute cache)
        return self._client.get_user_info()
