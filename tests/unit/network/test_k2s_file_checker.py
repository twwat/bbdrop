"""Tests for K2SFileChecker — file availability via getFilesInfo API."""

import json
import pathlib

import pytest
from unittest.mock import patch, Mock, create_autospec

from src.network.file_host_client import FileHostClient
from src.network.k2s_file_checker import K2SFileChecker

pytestmark = pytest.mark.unit


def _fake_fhc(answer=None, status=200, raw=None, token='test-token-123'):
    """A FileHostClient fake whose request() keeps the real signature."""
    fake = create_autospec(FileHostClient, instance=True)
    fake.auth_token = token
    body = raw if raw is not None else json.dumps(answer or {}).encode()
    fake.request.return_value = (status, {}, body)
    return fake


@pytest.fixture
def checker():
    return K2SFileChecker(
        api_base='https://k2s.cc/api/v2',
        file_host_client=_fake_fhc(),
    )


class TestK2SFileCheckerBasic:
    @patch.object(K2SFileChecker, '_api_call')
    def test_all_available(self, mock_api, checker):
        mock_api.return_value = {
            "files": [
                {"id": "abc123", "is_available": True, "name": "archive.zip"},
                {"id": "def456", "is_available": True, "name": "archive2.zip"},
            ]
        }
        result = checker.check_files(["abc123", "def456"])
        assert result['abc123'] == True
        assert result['def456'] == True

    def test_empty_file_ids_returns_empty(self, checker):
        result = checker.check_files([])
        assert result == {}

    def test_api_base_normalization(self):
        c = K2SFileChecker(api_base='https://k2s.cc/api/v2/', file_host_client=_fake_fhc())
        assert not c.api_base.endswith('/')


class TestK2SFileCheckerBatching:
    def test_batch_size_default(self, checker):
        assert checker.batch_size == 10000

    @patch.object(K2SFileChecker, '_api_call')
    def test_single_batch_under_limit(self, mock_api, checker):
        mock_api.return_value = {
            "files": [{"id": f"id{i}", "is_available": True} for i in range(50)]
        }
        checker.check_files([f"id{i}" for i in range(50)])
        assert mock_api.call_count == 1

    @patch.object(K2SFileChecker, '_api_call')
    def test_multiple_batches_over_limit(self, mock_api, checker):
        checker.batch_size = 10
        mock_api.return_value = {
            "files": [{"id": f"id{i}", "is_available": True} for i in range(10)]
        }
        file_ids = [f"id{i}" for i in range(25)]
        checker.check_files(file_ids)
        assert mock_api.call_count == 3


class TestK2SFileCheckerErrorHandling:
    @patch.object(K2SFileChecker, '_api_call')
    def test_api_error_returns_none_values(self, mock_api, checker):
        mock_api.side_effect = Exception("API down")
        result = checker.check_files(["abc123"])
        assert result['abc123'] is None

    @patch.object(K2SFileChecker, '_api_call')
    def test_missing_file_in_response(self, mock_api, checker):
        mock_api.return_value = {
            "files": [{"id": "abc123", "is_available": True}]
        }
        result = checker.check_files(["abc123", "missing999"])
        assert result['abc123'] == True
        assert result['missing999'] is None


class TestK2SFileCheckerGalleryCheck:
    @patch.object(K2SFileChecker, 'check_files')
    def test_check_gallery_aggregates(self, mock_check, checker):
        mock_check.return_value = {'f1': True, 'f2': True, 'f3': False}
        result = checker.check_gallery({'f1': 'http://k2s.cc/file/f1', 'f2': 'http://k2s.cc/file/f2', 'f3': 'http://k2s.cc/file/f3'})
        assert result['online'] == 2
        assert result['offline'] == 1
        assert result['total'] == 3
        assert result['status'] == 'partial'

    @patch.object(K2SFileChecker, 'check_files')
    def test_check_gallery_all_online(self, mock_check, checker):
        mock_check.return_value = {'f1': True}
        result = checker.check_gallery({'f1': 'http://k2s.cc/file/f1'})
        assert result['status'] == 'online'


class TestGetAllFiles:
    """Test get_all_files folder walk method."""

    def _make_checker(self):
        return K2SFileChecker(api_base="https://k2s.cc/api/v2", file_host_client=_fake_fhc())

    def test_empty_account(self):
        """No folders, no files."""
        checker = self._make_checker()
        with patch.object(checker, '_api_post') as mock_post:
            # getFoldersList returns empty
            mock_post.return_value = {'status': 'success', 'foldersList': [], 'foldersIds': []}
            files = checker.get_all_files()
        assert files == []

    def test_root_walk_failure_propagates(self):
        """API error on root walk must raise so the coordinator skips the host."""
        checker = self._make_checker()
        with patch.object(checker, '_api_post', side_effect=Exception("HTTP 403: Cloudflare")):
            with pytest.raises(Exception):
                checker.get_all_files()

    def test_single_folder_with_files(self):
        """One folder with two files."""
        checker = self._make_checker()
        calls = []
        def mock_post(endpoint, body):
            calls.append(endpoint)
            if endpoint == 'getFoldersList' and not body.get('parent_id'):
                return {'status': 'success', 'foldersList': ['/test'], 'foldersIds': ['abc123']}
            elif endpoint == 'getFoldersList':
                return {'status': 'success', 'foldersList': [], 'foldersIds': []}
            elif endpoint == 'getFilesList':
                return {'status': 'success', 'files': [
                    {'id': 'f1', 'name': 'a.zip', 'size': 1000, 'is_available': True,
                     'extended_info': {'storage_object': 'available'}},
                    {'id': 'f2', 'name': 'b.zip', 'size': 2000, 'is_available': False,
                     'extended_info': {'storage_object': 'removed'}},
                ]}
            return {'status': 'success'}

        with patch.object(checker, '_api_post', side_effect=mock_post):
            files = checker.get_all_files()

        assert len(files) == 2
        assert files[0]['id'] == 'f1'
        assert files[0]['size'] == 1000
        assert files[1]['is_available'] is False

    def test_nested_folders_recursed(self):
        """Subfolders are recursed. Uses parent_id (not parent) for getFoldersList.

        The live K2S API silently ignores the 'parent' param and returns the
        root listing, causing infinite recursion. The walker must use
        'parent_id' for subfolder lookups.
        """
        checker = self._make_checker()
        def mock_post(endpoint, body):
            if endpoint == 'getFoldersList':
                parent_id = body.get('parent_id')
                # Reject wrong param name — the real API would return root.
                assert 'parent' not in body, "must use parent_id, not parent"
                if parent_id is None:
                    return {'status': 'success', 'foldersList': ['/top'], 'foldersIds': ['top1']}
                elif parent_id == 'top1':
                    return {'status': 'success', 'foldersList': ['/top/sub'], 'foldersIds': ['sub1']}
                return {'status': 'success', 'foldersList': [], 'foldersIds': []}
            elif endpoint == 'getFilesList':
                folder_id = body.get('parent', '/')
                if folder_id == 'top1':
                    return {'status': 'success', 'files': [
                        {'id': 'f1', 'name': 'a.zip', 'size': 100, 'is_available': True,
                         'extended_info': {'storage_object': 'available'}}
                    ]}
                elif folder_id == 'sub1':
                    return {'status': 'success', 'files': [
                        {'id': 'f2', 'name': 'b.zip', 'size': 200, 'is_available': True,
                         'extended_info': {'storage_object': 'available'}}
                    ]}
                return {'status': 'success', 'files': []}
            return {'status': 'success'}

        with patch.object(checker, '_api_post', side_effect=mock_post):
            files = checker.get_all_files()

        assert len(files) == 2
        ids = {f['id'] for f in files}
        assert ids == {'f1', 'f2'}


class TestCalcStorageUsed:
    """Test calc_storage_used helper."""

    def test_sums_available_files(self):
        checker = K2SFileChecker(api_base="https://k2s.cc/api/v2", file_host_client=_fake_fhc())
        files = [
            {'id': 'f1', 'size': 1000, 'is_available': True,
             'extended_info': {'storage_object': 'available'}},
            {'id': 'f2', 'size': 2000, 'is_available': False,
             'extended_info': {'storage_object': 'removed'}},
            {'id': 'f3', 'size': 3000, 'is_available': True,
             'extended_info': {'storage_object': 'available'}},
        ]
        assert checker.calc_storage_used(files) == 4000

    def test_empty_list(self):
        checker = K2SFileChecker(api_base="https://k2s.cc/api/v2", file_host_client=_fake_fhc())
        assert checker.calc_storage_used([]) == 0


class TestCheckGalleryFromInventory:
    """Test check_gallery_from_inventory with pre-built inventory."""

    def _make_checker(self):
        return K2SFileChecker(api_base="https://k2s.cc/api/v2", file_host_client=_fake_fhc())

    def test_empty_input(self):
        checker = self._make_checker()
        result = checker.check_gallery_from_inventory({}, {})
        assert result['status'] == 'unknown'
        assert result['total'] == 0

    def test_all_online(self):
        checker = self._make_checker()
        inventory = {
            'f1': {'id': 'f1', 'is_available': True,
                   'extended_info': {'storage_object': 'available'}},
            'f2': {'id': 'f2', 'is_available': True,
                   'extended_info': {'storage_object': 'available'}},
        }
        result = checker.check_gallery_from_inventory(
            {'f1': 'http://k2s.cc/f1', 'f2': 'http://k2s.cc/f2'}, inventory)
        assert result['status'] == 'online'
        assert result['online'] == 2
        assert result['offline'] == 0

    def test_all_missing_from_inventory(self):
        checker = self._make_checker()
        result = checker.check_gallery_from_inventory(
            {'f1': 'http://k2s.cc/f1', 'f2': 'http://k2s.cc/f2'}, {})
        assert result['status'] == 'offline'
        assert result['offline'] == 2
        assert result['online'] == 0
        assert 'http://k2s.cc/f1' in result['offline_urls']
        assert 'http://k2s.cc/f2' in result['offline_urls']

    def test_mixed_available_and_removed(self):
        checker = self._make_checker()
        inventory = {
            'f1': {'id': 'f1', 'extended_info': {'storage_object': 'available'}},
            'f2': {'id': 'f2', 'extended_info': {'storage_object': 'removed'}},
        }
        result = checker.check_gallery_from_inventory(
            {'f1': 'http://k2s.cc/f1', 'f2': 'http://k2s.cc/f2'}, inventory)
        assert result['status'] == 'partial'
        assert result['online'] == 1
        assert result['offline'] == 1
        assert result['offline_urls'] == ['http://k2s.cc/f2']

    def test_file_in_inventory_but_missing_extended_info(self):
        checker = self._make_checker()
        inventory = {'f1': {'id': 'f1'}}
        result = checker.check_gallery_from_inventory(
            {'f1': 'http://k2s.cc/f1'}, inventory)
        assert result['status'] == 'offline'
        assert result['offline'] == 1


class TestSharedClient:
    """The checker's HTTP goes through the host's shared FileHostClient."""

    def test_k2s_checker_posts_through_shared_client(self):
        fake = _fake_fhc({"status": "success", "foldersIds": []}, token="KEY")
        checker = K2SFileChecker("https://k2s.cc/api/v2", fake)

        result = checker._api_post("getFilesList", {"parent": "/"})

        assert result == {"status": "success", "foldersIds": []}
        fake.request.assert_called_once()
        args, kwargs = fake.request.call_args
        assert args == ("POST", "https://k2s.cc/api/v2/getFilesList")
        assert kwargs["headers"] == {"Content-Type": "application/json"}
        assert json.loads(kwargs["body"]) == {"parent": "/", "access_token": "KEY"}
        assert kwargs["timeout"] == 30
        assert kwargs["reauth"] is False
        assert set(kwargs) == {"headers", "body", "timeout", "reauth"}

    def test_k2s_checker_non_200_still_raises(self):
        fake = _fake_fhc(status=500, raw=b'{"message":"boom"}')
        checker = K2SFileChecker("https://k2s.cc/api/v2", fake)
        with pytest.raises(Exception) as exc_info:
            checker._api_post("getFilesList", {})
        assert str(exc_info.value).startswith("API returned HTTP 500: ")
        assert "boom" in str(exc_info.value)

    def test_deprecated_api_call_posts_through_shared_client(self):
        fake = _fake_fhc({"files": []}, token="KEY")
        checker = K2SFileChecker("https://k2s.cc/api/v2", fake)

        assert checker._api_call(["a", "b"]) == {"files": []}

        args, kwargs = fake.request.call_args
        assert args == ("POST", "https://k2s.cc/api/v2/getFilesInfo")
        assert kwargs["headers"] == {"Content-Type": "application/json"}
        assert json.loads(kwargs["body"]) == {"ids": ["a", "b"], "access_token": "KEY"}
        assert kwargs["timeout"] == 30
        assert kwargs["reauth"] is False

    def test_deprecated_api_call_non_200_raises(self):
        fake = _fake_fhc(status=500, raw=b'{}')
        checker = K2SFileChecker("https://k2s.cc/api/v2", fake)
        with pytest.raises(Exception) as exc_info:
            checker._api_call(["a"])
        assert str(exc_info.value) == "API returned HTTP 500"

    def test_checker_opens_no_connection_of_its_own(self):
        import src.network.k2s_file_checker as module
        source = pathlib.Path(module.__file__).read_text(encoding="utf-8")
        assert "import pycurl" not in source
