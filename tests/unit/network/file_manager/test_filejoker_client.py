"""FilejokerFileManagerClient: FileJoker's web file panel on the shared XFS-web code.

Fixtures are live pages captured 2026-11-13 (scrubbed). Request shapes below
were each verified against the live site the same day:
- create folder: POST / op=files fld_id create_new_folder
- rename: POST /a/file_edit/file_code=X (op=file_edit) and /a/fld_edit/fld_id=N (op=fld_edit)
- move: POST / op=files fld_id file_id... op_spec=move to_folder move_copy_action=1
- delete: GET /?op=files&del_code=X and GET /a/files/fld_id=0&del_folder=N
"""

from __future__ import annotations

import pathlib
import time
from typing import Dict, List, Tuple
from urllib.parse import parse_qsl

import pytest

from src.network.file_manager.client import FileManagerCapabilities
from src.network.file_manager.filejoker_client import (
    FILEJOKER_CAPABILITIES,
    FilejokerFileManagerClient,
)

FIXTURE_DIR = pathlib.Path(__file__).parent / "fixtures"


def page(name: str) -> bytes:
    return (FIXTURE_DIR / f"filejoker_{name}.htm").read_bytes()


class FakeFileHostClient:
    """Answers GETs by URL prefix; records every request. No network.

    An answer is bytes, (status, bytes), or a list of those served in order
    (the last one repeats): a folder page before and after an action."""

    def __init__(self, responses: Dict[str, bytes], user_info=None):
        self.responses = responses
        self.calls: List[Tuple[str, str, bytes]] = []
        self._user_info = user_info

    def request(self, method, url, *, headers=None, body=None, follow_redirects=True,
                count_bandwidth=True, timeout=60):
        self.calls.append((method, url, body))
        for prefix, resp in self.responses.items():
            if url.startswith(prefix):
                if isinstance(resp, list):
                    resp = resp.pop(0) if len(resp) > 1 else resp[0]
                if isinstance(resp, tuple):
                    return resp[0], {}, resp[1]
                return 200, {}, resp
        return 200, {}, b"<html></html>"

    def get_user_info(self):
        if isinstance(self._user_info, Exception):
            raise self._user_info
        return self._user_info


ROOT = "https://filejoker.net/a/files/fld_id=0&"
FOLDER = "https://filejoker.net/a/files/fld_id=74003&"


@pytest.fixture
def http():
    return FakeFileHostClient({ROOT: page("files_root"), FOLDER: page("files_folder")})


@pytest.fixture
def client(http):
    c = FilejokerFileManagerClient(file_host_client=http)
    c.list_files("/")  # learn folder ids and numeric file ids, as the dialog does
    http.calls.clear()
    return c


def posted(call) -> Dict[str, str]:
    return dict(parse_qsl(call[2].decode()))


@pytest.mark.unit
class TestListing:

    def test_root_lists_folders_and_files(self, http, caplog):
        result = FilejokerFileManagerClient(file_host_client=http).list_files("/")

        folders = [f for f in result.files if f.is_folder]
        files = [f for f in result.files if not f.is_folder]
        assert [(f.id, f.name) for f in folders] == [("74003", "bbdrop-fixture"), ("60001", "test")]
        assert [(f.id, f.name, f.size) for f in files] == [
            ("foirrwtug31o", "bbdrop-fixture-b.txt", 1024),
            ("kpgo12qzh1xc", "bbdrop-fixture-a.txt", 1024),
        ]
        assert http.calls[0] == ("GET", "https://filejoker.net/a/files/fld_id=0&per_page=1000&page=1", None)
        assert "could not read" not in caplog.text

    def test_folder_listing_skips_the_parent_link(self, http):
        result = FilejokerFileManagerClient(file_host_client=http).list_files("74003")

        assert [(f.id, f.is_folder, f.parent_id) for f in result.files] == [("foirrwtug31o", False, "74003")]

    def test_empty_account_lists_its_folder_and_no_files(self, caplog):
        http = FakeFileHostClient({ROOT: page("files_empty")})
        result = FilejokerFileManagerClient(file_host_client=http).list_files("/")

        assert [(f.id, f.is_folder) for f in result.files] == [("60001", True)]
        assert "could not read" not in caplog.text

    def test_numeric_ids_come_from_the_checkboxes(self, client):
        assert client._file_code_to_numeric == {"foirrwtug31o": "118967906", "kpgo12qzh1xc": "118967904"}

    def test_paged_walk_uses_the_largest_page(self, http):
        FilejokerFileManagerClient(file_host_client=http)._scrape_page("0", 2, per_page=1000)
        assert http.calls[-1][1] == "https://filejoker.net/a/files/fld_id=0&per_page=1000&page=2"
        assert FilejokerFileManagerClient.PER_PAGE_MAX == 1000

    def test_folder_with_more_than_50_files_lists_them_all(self, http):
        """The dialog shows one page, so the listing asks for the largest one."""
        root = page("files_root").decode("utf-8")
        start = root.index('<input type="checkbox" name="file_id"')
        end = root.index('<input type="checkbox" name="file_id"', start + 10)
        row = root[start:end]
        rows = "".join(row.replace("118967906", str(500 + i)).replace("foirrwtug31o", f"f{i:011d}")
                       for i in range(60))
        big = FakeFileHostClient({ROOT: (root[:start] + rows + root[end:]).encode()})

        result = FilejokerFileManagerClient(file_host_client=big).list_files("/", per_page=100)

        assert big.calls[0][1] == "https://filejoker.net/a/files/fld_id=0&per_page=1000&page=1"
        assert len([f for f in result.files if not f.is_folder]) == 61  # 60 copies + file a

    def test_no_row_regex_backtracking(self):
        junk = '<input type="checkbox" name="file_id" value="1"><div>' * 2000
        http = FakeFileHostClient({ROOT: junk.encode()})
        start = time.perf_counter()
        FilejokerFileManagerClient(file_host_client=http).list_files("/")
        assert time.perf_counter() - start < 1.0


@pytest.mark.unit
class TestActions:

    def test_create_folder(self, client, http):
        assert client.create_folder("new one", "/").success
        method, url, _ = http.calls[-1]
        assert (method, url) == ("POST", "https://filejoker.net/")
        assert posted(http.calls[-1]).items() >= {
            "op": "files", "fld_id": "0", "create_new_folder": "new one"}.items()

    def test_rename_file(self, client, http):
        assert client.rename("kpgo12qzh1xc", "renamed.txt").success
        method, url, _ = http.calls[-1]
        assert (method, url) == ("POST", "https://filejoker.net/a/file_edit/file_code=kpgo12qzh1xc")
        assert posted(http.calls[-1]).items() >= {
            "op": "file_edit", "file_code": "kpgo12qzh1xc", "file_name": "renamed.txt"}.items()

    def test_rename_folder(self, client, http):
        assert client.rename("74003", "renamed").success
        method, url, _ = http.calls[-1]
        assert (method, url) == ("POST", "https://filejoker.net/a/fld_edit/fld_id=74003")
        assert posted(http.calls[-1]).items() >= {
            "op": "fld_edit", "fld_id": "74003", "fld_name": "renamed"}.items()

    def test_move(self, client, http):
        http.responses[ROOT] = page("files_root").replace(b"kpgo12qzh1xc", b"xxxxxxxxxxxx")

        result = client.move(["kpgo12qzh1xc"], "74003")

        assert result.succeeded == ["kpgo12qzh1xc"]
        method, url, body = [c for c in http.calls if c[0] == "POST"][-1]
        assert (method, url) == ("POST", "https://filejoker.net/")
        assert sorted(parse_qsl(body.decode())) == sorted([
            ("op", "files"), ("fld_id", "0"), ("to_folder", "74003"),
            ("op_spec", "move"), ("move_copy_action", "1"), ("file_id", "118967904")])

    def test_delete_file(self, client, http):
        http.responses[ROOT] = page("files_root").replace(b"kpgo12qzh1xc", b"xxxxxxxxxxxx")
        assert client.delete(["kpgo12qzh1xc"]).succeeded == ["kpgo12qzh1xc"]
        assert ("GET", "https://filejoker.net/?op=files&del_code=kpgo12qzh1xc") in [c[:2] for c in http.calls]

    def test_delete_folder(self, client, http):
        http.responses[ROOT] = page("files_root").replace(b'/files/74003"', b'/files/74999"')
        assert client.delete(["74003"]).succeeded == ["74003"]
        assert ("GET", "https://filejoker.net/a/files/fld_id=0&del_folder=74003") in [c[:2] for c in http.calls]

    def test_download_link(self, client):
        assert client.get_download_link("kpgo12qzh1xc") == "https://filejoker.net/kpgo12qzh1xc"


@pytest.mark.unit
def test_capabilities_match_what_the_panel_offers():
    """The panel has Move / Export / Delete and a rename-only edit page:
    no copy, no flags, no properties."""
    assert FILEJOKER_CAPABILITIES == FileManagerCapabilities(
        can_rename=True, can_move=True, can_delete=True, can_copy=False,
        can_change_access=False, can_edit_properties=False, can_set_file_flags=False,
        can_create_folder=True, can_remote_upload=False, can_trash=False,
        can_get_download_link=True, has_batch_operations=False,
        list_files_includes_folders=True, max_items_per_page=1000,
        sortable_columns=["name", "size", "created"],
    )
    assert FilejokerFileManagerClient(file_host_client=None).get_capabilities() is FILEJOKER_CAPABILITIES


STORAGE = {"storage_total": 50 * 1024**3, "storage_used": 0, "storage_left": 50 * 1024**3}


@pytest.mark.unit
def test_get_account_info_uses_host_user_info():
    http = FakeFileHostClient({}, user_info={**STORAGE, "raw_response": "HTML response (not logged)"})
    assert FilejokerFileManagerClient(file_host_client=http).get_account_info() == STORAGE


@pytest.mark.unit
def test_get_account_info_failure_is_empty():
    http = FakeFileHostClient({}, user_info=ValueError("session expired"))
    assert FilejokerFileManagerClient(file_host_client=http).get_account_info() == {}


@pytest.mark.unit
@pytest.mark.parametrize("module,cls", [
    ("src.network.file_manager.filedot_client", "FiledotFileManagerClient"),
    ("src.network.file_manager.filespace_client", "FilespaceFileManagerClient"),
])
def test_filedot_and_filespace_account_info_from_user_info(module, cls):
    """One storage path for every XFS-web host: the host's own user-info."""
    import importlib
    klass = getattr(importlib.import_module(module), cls)
    http = FakeFileHostClient({}, user_info=dict(STORAGE))
    assert klass(file_host_client=http).get_account_info() == STORAGE


@pytest.mark.unit
def test_row_gap_default_unchanged():
    from src.network.file_manager.xfs_web_client import ROW_GAP, row_gap
    assert ROW_GAP == r'(?:(?!</tr>).)*?'
    assert row_gap("</tr>") == ROW_GAP


# ---------------------------------------------------------------------------
# delete / move read-back, in the user's folder, with a fresh client
# (production builds a new client per operation: nothing is scraped yet)
# ---------------------------------------------------------------------------

DEL_FILE = "https://filejoker.net/?op=files&del_code="
DEL_FOLDER = "https://filejoker.net/a/files/fld_id=0&del_folder="
POST_ROOT = "https://filejoker.net/"
NO_FILES_IN_FOLDER = page("files_folder").replace(b"foirrwtug31o", b"xxxxxxxxxxxx")


def folder_gets(http, prefix):
    return [c[1] for c in http.calls if c[0] == "GET" and c[1].startswith(prefix)]


@pytest.mark.unit
class TestReadBack:

    def test_delete_in_subfolder_scrapes_that_folder_before_and_after(self):
        http = FakeFileHostClient({
            FOLDER: [page("files_folder"), NO_FILES_IN_FOLDER], DEL_FILE: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(
            ["foirrwtug31o"], folder_id="74003")

        assert result.succeeded == ["foirrwtug31o"]
        urls = [c[1] for c in http.calls]
        assert [u.startswith(FOLDER) for u in urls] == [True, False, True]
        assert not folder_gets(http, ROOT)

    def test_delete_reports_items_still_listed_as_failed(self):
        http = FakeFileHostClient({FOLDER: page("files_folder"), DEL_FILE: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(
            ["foirrwtug31o"], folder_id="74003")

        assert result.succeeded == []
        assert result.failed == [("foirrwtug31o", "still listed on FileJoker after delete")]

    def test_delete_folder_uses_del_folder_with_fresh_client(self):
        gone = page("files_root").replace(b'/files/74003"', b'/files/74999"')
        http = FakeFileHostClient({ROOT: [page("files_root"), gone], DEL_FOLDER: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(["74003"], folder_id="/")

        assert result.succeeded == ["74003"]
        assert any(c[1] == DEL_FOLDER + "74003" for c in http.calls)
        assert not any("del_code=74003" in c[1] for c in http.calls)

    def test_delete_folder_still_listed_fails(self):
        http = FakeFileHostClient({ROOT: page("files_root"), DEL_FOLDER: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(["74003"], folder_id="/")

        assert result.failed == [("74003", "still listed on FileJoker after delete")]

    def test_delete_readback_signed_out_page_fails_unchecked(self):
        http = FakeFileHostClient({
            FOLDER: [page("files_folder"), page("files_logged_out")], DEL_FILE: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(
            ["foirrwtug31o"], folder_id="74003")

        assert result.succeeded == []
        assert result.failed == [(
            "foirrwtug31o",
            "deleted, but couldn't check: the folder page didn't load (signed out?)")]

    def test_delete_readback_http_error_fails_unchecked(self):
        http = FakeFileHostClient({
            FOLDER: [page("files_folder"), (503, b"<html></html>")], DEL_FILE: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(
            ["foirrwtug31o"], folder_id="74003")

        assert result.failed == [("foirrwtug31o", "deleted, but couldn't check: HTTP 503")]

    def test_empty_account_page_counts_as_a_file_list(self):
        """The marker is on a page with no file rows, so an emptied folder reads as gone."""
        http = FakeFileHostClient({
            ROOT: [page("files_root"), page("files_empty")], DEL_FILE: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).delete(
            ["kpgo12qzh1xc"], folder_id="/")

        assert result.succeeded == ["kpgo12qzh1xc"]

    def test_move_reports_items_still_in_source_as_failed(self):
        after = page("files_folder")  # still has foirrwtug31o
        http = FakeFileHostClient({FOLDER: [page("files_folder"), after], POST_ROOT: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).move(
            ["foirrwtug31o"], "60001", folder_id="74003")

        assert result.succeeded == []
        assert result.failed == [(
            "foirrwtug31o", "still listed in this folder on FileJoker after move")]
        post = [c for c in http.calls if c[0] == "POST"][0]
        assert ("fld_id", "74003") in parse_qsl(post[2].decode())

    def test_move_succeeds_when_the_source_no_longer_lists_it(self):
        http = FakeFileHostClient({
            FOLDER: [page("files_folder"), NO_FILES_IN_FOLDER], POST_ROOT: b"ok"})

        result = FilejokerFileManagerClient(file_host_client=http).move(
            ["foirrwtug31o"], "60001", folder_id="74003")

        assert result.succeeded == ["foirrwtug31o"]
