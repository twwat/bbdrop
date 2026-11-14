"""FileJoker host: upload form scraped from the logged-in home page.

Shapes below are the live site's, captured 2026-11-13:
- the logged-in home page carries the upload form, whose action picks the
  upload server (https://fsNN.filejoker.net/upload/NNN) and whose hidden
  inputs (srv_id, srv_tmp_url, upload_type, sess_id) must go with the file;
- the upload answers with a tiny auto-submit form holding the file code;
- a POST to / with op=files + del_code + sess_id deletes a file (op only in
  the query string is ignored).
"""

import json
import re
from unittest.mock import MagicMock, patch

import pycurl
import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.file_host_client import FileHostClient, SessionExpiredError

HOME_PAGE = """
<div id="file_upload">
<form name="file" id="ff_file" enctype="multipart/form-data" action="https://fs80.filejoker.net/upload/240" method="post" onsubmit="return goUpload(this);">
<input type="hidden" name="upload_type" value="file">
<input type="hidden" name="srv_id" value="240">
<input type="hidden" name="sess_id" value="ugjkyujdkzjpav4e">
<input type="hidden" name="srv_tmp_url" value="https://fs80.filejoker.net">
<input type="file" class="custom-file-input" name="file_1" id="ff1" multiple>
<input class="form-check-input" type="checkbox" name="tos" value="1" id="tosAgree" checked>
<button name="submit_btn" class="btn btn-primary mt-1">Upload</button>
</form>
<form name="url" enctype="multipart/form-data" action="https://fs56.filejoker.net/cgi-bin/upload_url.cgi" method="post">
<input type="hidden" name="srv_id" value="188">
<input type="hidden" name="sess_id" value="ugjkyujdkzjpav4e">
<input type="hidden" name="upload_type" value="url">
</form>
</div>
"""

UPLOAD_OK = (
    "<HTML><BODY><Form name='F1' action='https://filejoker.net/' target='_parent' method='POST'>"
    "<input type='hidden' name='op' value='upload_result'><input type='text' name='fn' value='w560fbvz3t4g'>"
    "<input type='text' name='st' value='OK'></Form><Script>document.F1.submit();</Script></BODY></HTML>"
)


@pytest.fixture
def config(project_root):
    data = json.loads((project_root / "assets" / "hosts" / "filejoker.json").read_text(encoding="utf-8"))
    return HostConfig.from_dict(data)


def make_handle(status=200, body="", effective_url="https://filejoker.net/"):
    curl = MagicMock()

    def _getinfo(option):
        return {pycurl.RESPONSE_CODE: status, pycurl.EFFECTIVE_URL: effective_url}.get(option)

    def _perform():
        for call_item in curl.setopt.call_args_list:
            if call_item[0][0] == pycurl.WRITEDATA:
                call_item[0][1].write(body.encode())

    curl.getinfo.side_effect = _getinfo
    curl.perform.side_effect = _perform
    return curl


def opt(handle, option):
    return next(c[0][1] for c in handle.setopt.call_args_list if c[0][0] == option)


def build_client(config):
    client = FileHostClient(host_config=config, bandwidth_counter=AtomicCounter())
    client.cookie_jar = {"xfss": "ugjkyujdkzjpav4e", "email": "x"}
    return client


@pytest.mark.unit
class TestFileJokerConfig:

    def test_loads_new_fields(self, config):
        assert config.upload_form_regex
        assert config.delete_fields == {"op": "files"}
        assert config.file_field == "file_1"
        assert config.login_fields["email"] == "{username}"

    def test_link_regex_reads_file_code(self, config):
        result = build_client(config)._parse_response(UPLOAD_OK, 200)
        assert result["status"] == "success"
        assert result["url"] == "https://filejoker.net/w560fbvz3t4g"
        assert result["file_id"] == "w560fbvz3t4g"

    def test_rejected_upload_is_an_error_not_a_blank_link(self, config):
        rejected = UPLOAD_OK.replace("value='w560fbvz3t4g'", "value=''").replace(
            "value='OK'", "value='Upload failed'")
        result = build_client(config)._parse_response(rejected, 200)
        assert result["status"] == "error"
        assert "url" not in result


@pytest.mark.unit
class TestUploadForm:

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_session_page_yields_upload_form(self, mock_curl, config):
        mock_curl.return_value = make_handle(body=HOME_PAGE)
        client = build_client(config)

        sess_id = client._acquire_session_id("")

        assert sess_id == "ugjkyujdkzjpav4e"
        assert opt(mock_curl.return_value, pycurl.URL) == "https://filejoker.net/"
        action, hidden = client._upload_form
        assert action == "https://fs80.filejoker.net/upload/240"  # the file form, not the URL form
        assert hidden == {"upload_type": "file", "srv_id": "240",
                          "srv_tmp_url": "https://fs80.filejoker.net"}

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_page_without_form_is_a_site_change_not_a_relogin(self, mock_curl, config):
        page = '<input type="hidden" name="sess_id" value="ugjkyujdkzjpav4e">'
        mock_curl.return_value = make_handle(body=page)

        with pytest.raises(ValueError, match="upload page has changed"):
            build_client(config)._acquire_session_id("")

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_upload_posts_to_form_action_with_its_fields(self, mock_curl, config, tmp_path):
        page = make_handle(body=HOME_PAGE)
        upload = make_handle(body=UPLOAD_OK, effective_url="https://fs80.filejoker.net/upload/240")
        mock_curl.side_effect = [page, upload]
        archive = tmp_path / "gallery.zip"
        archive.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

        result = build_client(config)._upload_standard(archive)

        assert result["url"] == "https://filejoker.net/w560fbvz3t4g"
        assert opt(upload, pycurl.URL) == "https://fs80.filejoker.net/upload/240"
        # A list, not a dict: a dict would hide a field sent twice
        fields = sorted((k, v) for k, v in opt(upload, pycurl.HTTPPOST) if k != "file_1")
        assert fields == sorted([("upload_type", "file"), ("srv_id", "240"),
                                 ("srv_tmp_url", "https://fs80.filejoker.net"),
                                 ("tos", "1"), ("sess_id", "ugjkyujdkzjpav4e")])
        assert any(k == "file_1" for k, _ in opt(upload, pycurl.HTTPPOST))


def fixture(project_root, name):
    """A captured FileJoker page and the URL it was served at (first-line comment)."""
    text = (project_root / "tests" / "unit" / "network" / "file_manager" / "fixtures"
            / f"filejoker_{name}.htm").read_text(encoding="utf-8")
    m = re.search(r"effective_url=(\S+)", text.splitlines()[0])
    return text, (m.group(1) if m else "https://filejoker.net/files")


@pytest.mark.unit
class TestAccountInfo:
    """Storage comes from the 'Account Usage: X of Y' line on /files."""

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_account_usage_parses(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_empty")
        mock_curl.return_value = make_handle(body=page, effective_url=url)

        info = build_client(config).get_user_info()

        assert opt(mock_curl.return_value, pycurl.URL) == "https://filejoker.net/files"
        assert info["storage_total"] == 50 * 1024**3
        assert info["storage_used"] == 0
        assert info["storage_left"] == 50 * 1024**3

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_files_page_is_a_dead_session(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_logged_out")
        mock_curl.return_value = make_handle(body=page, effective_url=url)
        assert build_client(config)._session_is_alive() is False

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_in_files_page_is_alive(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_empty")
        mock_curl.return_value = make_handle(body=page, effective_url=url)
        assert build_client(config)._session_is_alive() is True

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_user_info_raises_session_expired(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_logged_out")
        mock_curl.return_value = make_handle(body=page, effective_url=url)
        client = build_client(config)
        with patch.object(client, "_refresh_auth_token"):
            with pytest.raises(SessionExpiredError):
                client.get_user_info()


@pytest.mark.unit
class TestCredentialTest:
    """FileJoker proves the login with its account storage, like other hosts."""

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_test_credentials_returns_user_info(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_empty")
        mock_curl.return_value = make_handle(body=page, effective_url=url)

        result = build_client(config).test_credentials()

        assert result["success"] is True
        assert result["message"] == "Successfully validated credentials"
        assert result["user_info"]["storage_total"] == 50 * 1024**3

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_page_fails(self, mock_curl, config, project_root):
        """Logged out, /files redirects to the login page."""
        page, url = fixture(project_root, "files_logged_out")
        mock_curl.side_effect = lambda: make_handle(body=page, effective_url=url)
        client = build_client(config)

        with patch.object(client, "_refresh_auth_token") as refresh:
            result = client.test_credentials()

        assert result["success"] is False
        assert refresh.call_count == 1

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_expired_session_recovers_after_one_relogin(self, mock_curl, config, project_root):
        dead, dead_url = fixture(project_root, "files_logged_out")
        alive, alive_url = fixture(project_root, "files_empty")
        mock_curl.side_effect = [make_handle(body=dead, effective_url=dead_url),
                                 make_handle(body=alive, effective_url=alive_url)]
        client = build_client(config)

        with patch.object(client, "_refresh_auth_token") as refresh:
            result = client.test_credentials()

        assert result["success"] is True
        assert refresh.call_count == 1


@pytest.mark.unit
class TestUploadRejection:

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_upload_403_with_dead_session_is_session_expired(self, mock_curl, config, project_root, tmp_path):
        dead, dead_url = fixture(project_root, "files_logged_out")
        mock_curl.side_effect = [
            make_handle(body=HOME_PAGE),
            make_handle(status=403, body="Forbidden", effective_url="https://fs80.filejoker.net/upload/240"),
            make_handle(body=dead, effective_url=dead_url),
        ]
        archive = tmp_path / "gallery.zip"
        archive.write_bytes(b"PK" + bytes([5, 6]) + bytes(18))

        with pytest.raises(SessionExpiredError):
            build_client(config)._upload_standard(archive)


@pytest.mark.unit
class TestDelete:

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_delete_sends_op_in_the_body(self, mock_curl, config):
        handle = make_handle(body="<html>files</html>", effective_url="https://filejoker.net/files/")
        mock_curl.return_value = handle
        client = build_client(config)
        client.auth_token = "ugjkyujdkzjpav4e"

        client.delete_file("w560fbvz3t4g")

        assert opt(handle, pycurl.URL) == "https://filejoker.net/"
        body = opt(handle, pycurl.POSTFIELDS)
        assert sorted(body.split("&")) == ["del_code=w560fbvz3t4g", "op=files", "sess_id=ugjkyujdkzjpav4e"]

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_delete_raises_session_expired(self, mock_curl, config, project_root):
        """A dead session's delete lands on the login page and deletes nothing."""
        page, url = fixture(project_root, "delete_logged_out")
        mock_curl.side_effect = lambda: make_handle(body=page, effective_url=url)
        client = build_client(config)
        client.auth_token = "SESSID000000000"

        with patch.object(client, "_refresh_auth_token") as refresh:
            with pytest.raises(SessionExpiredError):
                client.delete_file("w560fbvz3t4g")
        assert refresh.call_count == 1

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_upload_test_says_cleanup_failed_when_delete_failed(self, mock_curl, config, project_root):
        client = build_client(config)
        with patch.object(client, "upload_file", return_value={
                "status": "success", "file_id": "w560fbvz3t4g", "url": "https://filejoker.net/w560fbvz3t4g"}),              patch.object(client, "delete_file", side_effect=SessionExpiredError("session expired")):
            result = client.test_upload(cleanup=True)

        assert "test file deleted" not in result["message"]
        assert "cleanup failed" in result["message"]


@pytest.mark.unit
class TestFileManagerRequests:
    """The file manager and link scan reach FileJoker through request()."""

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_page_raises_instead_of_looking_empty(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_logged_out")
        mock_curl.side_effect = lambda: make_handle(body=page, effective_url=url)
        client = build_client(config)

        with patch.object(client, "_refresh_auth_token") as refresh:
            with pytest.raises(SessionExpiredError):
                client.request("GET", "https://filejoker.net/a/files/fld_id=0&per_page=1000&page=1")
        assert refresh.call_count == 1

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_file_manager_delete_is_not_a_success(self, mock_curl, config, project_root):
        from src.network.file_manager.filejoker_client import FilejokerFileManagerClient
        page, url = fixture(project_root, "delete_logged_out")
        mock_curl.side_effect = lambda: make_handle(body=page, effective_url=url)
        client = build_client(config)

        with patch.object(client, "_refresh_auth_token"):
            result = FilejokerFileManagerClient(file_host_client=client).delete(["w560fbvz3t4g"])

        assert result.succeeded == []
        assert [code for code, _ in result.failed] == ["w560fbvz3t4g"]

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_in_page_is_returned(self, mock_curl, config, project_root):
        page, url = fixture(project_root, "files_empty")
        mock_curl.side_effect = lambda: make_handle(body=page, effective_url=url)
        status, _h, body = build_client(config).request("GET", "https://filejoker.net/files")
        assert status == 200 and b"Account Usage" in body
