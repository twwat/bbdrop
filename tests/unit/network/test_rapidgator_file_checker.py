"""Tests for RapidgatorFileChecker — file availability via check_link API."""

import pytest
import json
import pathlib
from unittest.mock import patch, MagicMock, create_autospec
from urllib.parse import quote

from src.network.file_host_client import FileHostClient
from src.network.rapidgator_file_checker import RapidgatorFileChecker

pytestmark = pytest.mark.unit


def _fake_fhc(answer=None, status=200, raw=None, token='test-token'):
    """A FileHostClient fake whose request() keeps the real signature."""
    fake = create_autospec(FileHostClient, instance=True)
    fake.auth_token = token
    body = raw if raw is not None else json.dumps(answer or {}).encode()
    fake.request.return_value = (status, {}, body)
    return fake


@pytest.fixture
def checker():
    return RapidgatorFileChecker(_fake_fhc())


class TestRapidgatorFileCheckerBasic:
    @patch.object(RapidgatorFileChecker, '_api_call')
    def test_all_available(self, mock_api, checker):
        mock_api.return_value = {
            "response": [
                {"url": "https://rapidgator.net/file/abc/a.zip", "filename": "a.zip", "status": "ACCESS", "size": 1000},
                {"url": "https://rapidgator.net/file/def/b.zip", "filename": "b.zip", "status": "ACCESS", "size": 2000},
            ],
            "status": 200,
        }
        urls = ["https://rapidgator.net/file/abc/a.zip", "https://rapidgator.net/file/def/b.zip"]
        result = checker.check_urls(urls)
        assert result["https://rapidgator.net/file/abc/a.zip"] == True
        assert result["https://rapidgator.net/file/def/b.zip"] == True

    @patch.object(RapidgatorFileChecker, '_api_call')
    def test_unavailable_file(self, mock_api, checker):
        mock_api.return_value = {
            "response": [
                {"url": "https://rapidgator.net/file/abc/a.zip", "status": "NO ACCESS"},
            ],
            "status": 200,
        }
        result = checker.check_urls(["https://rapidgator.net/file/abc/a.zip"])
        assert result["https://rapidgator.net/file/abc/a.zip"] == False

    def test_empty_urls_returns_empty(self, checker):
        result = checker.check_urls([])
        assert result == {}


class TestRapidgatorFileCheckerBatching:
    @patch.object(RapidgatorFileChecker, '_api_call')
    def test_batch_splits_at_25(self, mock_api, checker):
        mock_api.return_value = {
            "response": [{"url": f"https://rg.to/file/{i}", "status": "ACCESS"} for i in range(25)],
            "status": 200,
        }
        urls = [f"https://rg.to/file/{i}" for i in range(60)]
        checker.check_urls(urls)
        assert mock_api.call_count == 3  # 25 + 25 + 10

    @patch.object(RapidgatorFileChecker, '_api_call')
    def test_under_25_single_call(self, mock_api, checker):
        mock_api.return_value = {
            "response": [{"url": "u", "status": "ACCESS"}],
            "status": 200,
        }
        checker.check_urls(["https://rg.to/file/1"])
        assert mock_api.call_count == 1


class TestRapidgatorFileCheckerErrorHandling:
    @patch.object(RapidgatorFileChecker, '_api_call')
    def test_api_error_returns_none(self, mock_api, checker):
        mock_api.side_effect = Exception("timeout")
        result = checker.check_urls(["https://rg.to/file/abc"])
        assert result["https://rg.to/file/abc"] is None


class TestRapidgatorGalleryCheck:
    @patch.object(RapidgatorFileChecker, 'check_urls')
    def test_aggregates_results(self, mock_check, checker):
        mock_check.return_value = {
            'https://rg.to/file/1': True,
            'https://rg.to/file/2': False,
        }
        result = checker.check_gallery(['https://rg.to/file/1', 'https://rg.to/file/2'])
        assert result['status'] == 'partial'
        assert result['online'] == 1
        assert result['offline'] == 1
        assert result['total'] == 2


class TestSharedClient:
    def test_rg_checker_gets_through_shared_client(self):
        fake = _fake_fhc({"response": [], "status": 200}, token="TOK")
        checker = RapidgatorFileChecker(fake)
        urls = ["https://rapidgator.net/file/abc/a.zip",
                "https://rapidgator.net/file/def/b.zip"]

        assert checker._api_call(urls) == {"response": [], "status": 200}

        fake.request.assert_called_once()
        args, kwargs = fake.request.call_args
        assert args == (
            "GET",
            "https://rapidgator.net/api/v2/file/check_link?token=TOK&url="
            + quote(",".join(urls)),
        )
        assert kwargs["timeout"] == 30
        assert kwargs["reauth"] is False
        assert set(kwargs) == {"timeout", "reauth"}

    def test_rg_checker_non_200_raises(self):
        checker = RapidgatorFileChecker(_fake_fhc(status=500, raw=b'{}'))
        with pytest.raises(Exception) as exc_info:
            checker._api_call(["https://rapidgator.net/file/abc/a.zip"])
        assert str(exc_info.value) == "API returned HTTP 500"

    def test_checker_opens_no_connection_of_its_own(self):
        import src.network.rapidgator_file_checker as module
        source = pathlib.Path(module.__file__).read_text(encoding="utf-8")
        assert "import pycurl" not in source
