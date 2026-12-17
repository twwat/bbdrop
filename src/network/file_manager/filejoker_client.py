"""FileJoker file manager client — XFS web-panel scraping subclass.

FileJoker's panel is an XFS one with a div-based layout and no CSRF token.
Everything — listing, folder walk, rename, move, delete, create folder,
account storage — runs through XFSWebFileManagerBase; this class only gives
FileJoker's URLs, row patterns and action-form field names.

Each URL and field name below was checked against the live site on
2026-11-13 (see the fixtures in tests/unit/network/file_manager/fixtures).
The panel offers Move / Export / Delete and a rename-only edit page, so
there is no copy, no flag toggles and no properties dialog.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from src.network.file_manager.client import FileManagerCapabilities
from src.network.file_manager.xfs_web_client import XFSWebFileManagerBase, row_gap

FILEJOKER_CAPABILITIES = FileManagerCapabilities(
    can_rename=True,
    can_move=True,
    can_delete=True,
    can_copy=False,
    can_change_access=False,
    can_edit_properties=False,
    can_set_file_flags=False,
    can_create_folder=True,
    can_remote_upload=False,
    can_trash=False,
    can_get_download_link=True,
    has_batch_operations=False,
    list_files_includes_folders=True,
    max_items_per_page=1000,
    sortable_columns=["name", "size", "created"],
)

# Every file row starts at its checkbox; a row's gaps must not run into the
# next one's.
_FILE_ROW_TAG = '<input type="checkbox" name="file_id"'
_FILE_GAP = row_gap('name="file_id"')


class FilejokerFileManagerClient(XFSWebFileManagerBase):
    """File manager for FileJoker via web scraping."""

    HOST_ID = "filejoker"
    BASE_URL = "https://filejoker.net"
    LINK_PREFIX = "https://filejoker.net/"
    USES_CSRF_TOKEN = False
    PER_PAGE_MAX = 1000  # the panel's largest "files per page" choice

    # The files page's selection script, present with no file rows (empty
    # account fixture) and absent from the login page.
    _LIST_PAGE_MARKER = 'input[name="file_id"]'

    _ACTION_OP = "files"
    _MOVE_ACTION = (("op_spec", "move"), ("move_copy_action", "1"))

    _FILE_ROW_START = _FILE_ROW_TAG
    _FILE_ROW_RE = re.compile(
        re.escape(_FILE_ROW_TAG) + r'\s+value="(\d+)"'
        + _FILE_GAP + r'<a href="https?://filejoker\.net/([a-z0-9]{12})"[^>]*>'
        r'\s*(' + _FILE_GAP + r')\s*</a>'
        + _FILE_GAP + r'<div class="[^"]*\bclmn-lg-4 td">\s*([^<]+?)\s*</div>',
        re.DOTALL,
    )
    # Folder links; fld_id 0 is the ". ." parent link inside a subfolder.
    _FOLDER_ROW_RE = re.compile(r'<a href="/files/([1-9]\d*)">([^<]+)</a>')

    # ---- URL builders -----------------------------------------------------

    def _folder_url(self, folder_id: str, page: int = 1, per_page: Optional[int] = None) -> str:
        fld = folder_id if folder_id and folder_id not in ("/", "") else "0"
        # The dialog shows a folder as one page, so ask for the largest page
        # the panel offers (verified live) rather than its default of 50.
        return (f"{self.BASE_URL}/a/files/fld_id={fld}"
                f"&per_page={per_page or self.PER_PAGE_MAX}&page={page}")

    def _file_edit_url(self, file_code: str) -> str:
        return f"{self.BASE_URL}/a/file_edit/file_code={file_code}"

    def _fld_edit_url(self, fld_id: str) -> str:
        return f"{self.BASE_URL}/a/fld_edit/fld_id={fld_id}"

    def _delete_file_url(self, file_code: str) -> str:
        return f"{self.BASE_URL}/?op=files&del_code={file_code}"

    def _delete_folder_url(self, fld_id: str) -> str:
        return f"{self.BASE_URL}/a/files/fld_id=0&del_folder={fld_id}"

    def _build_flag_requests(
        self,
        numeric_ids: List[str],
        flag_name: str,
        value: bool,
    ) -> List[Tuple[str, str, Optional[bytes]]]:
        raise NotImplementedError("FileJoker has no file flags")

    def get_capabilities(self) -> FileManagerCapabilities:
        return FILEJOKER_CAPABILITIES
