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
from unittest.mock import MagicMock, patch

import pycurl
import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.file_host_client import FileHostClient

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
        fields = dict((k, v) for k, v in opt(upload, pycurl.HTTPPOST) if k != "file_1")
        assert fields == {"upload_type": "file", "srv_id": "240",
                          "srv_tmp_url": "https://fs80.filejoker.net",
                          "tos": "1", "sess_id": "ugjkyujdkzjpav4e"}
        assert any(k == "file_1" for k, _ in opt(upload, pycurl.HTTPPOST))


@pytest.mark.unit
class TestCredentialTest:
    """FileJoker has no account page; the logged-in upload page is the proof."""

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_in_upload_page_validates(self, mock_curl, config):
        mock_curl.return_value = make_handle(body=HOME_PAGE)

        result = build_client(config).test_credentials()

        assert result["success"] is True
        assert "unable to verify" not in result["message"]

    @patch("src.network.file_host_client.pycurl.Curl")
    def test_logged_out_page_fails(self, mock_curl, config):
        """Logged out, the home page has no sess_id and no upload form."""
        mock_curl.return_value = make_handle(body="<html>Login | Sign up</html>")

        result = build_client(config).test_credentials()

        assert result["success"] is False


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
