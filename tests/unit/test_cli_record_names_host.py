"""The CLI's record save names the image host its uploader was built for."""
import sys
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


def test_cli_record_names_host(tmp_path, monkeypatch):
    import bbdrop

    monkeypatch.setenv("BBDROP_BASE_PATH", str(tmp_path / "appdata"))
    folder = tmp_path / "pics"
    folder.mkdir()
    monkeypatch.setattr(sys, 'argv', ['bbdrop.py', str(folder)])

    uploader = MagicMock()
    uploader.config.host_id = 'imx'
    engine = MagicMock()
    engine.run.return_value = {
        'images': [], 'upload_time': 1.0, 'total_size': 0, 'uploaded_size': 0,
        'successful_count': 0, 'failed_count': 0, 'gallery_name': 'pics',
        'gallery_url': '', 'transfer_speed': 0,
    }

    with patch.object(bbdrop, 'migrate_credentials_from_ini'), \
         patch.object(bbdrop, 'migrate_imx_credentials'), \
         patch.object(bbdrop, 'get_encryption_key'), \
         patch.object(bbdrop, 'migrate_from_imxup'), \
         patch.object(bbdrop, 'migrate_imx_thumbnail_size_ids'), \
         patch.object(bbdrop, 'ImxToUploader', return_value=uploader), \
         patch('src.core.engine.UploadEngine', return_value=engine), \
         patch('src.processing.rename_worker.RenameWorker'), \
         patch.object(bbdrop, 'save_gallery_artifacts') as save:
        bbdrop.main()

    save.assert_called_once()
    assert save.call_args.kwargs['image_host_id'] == 'imx'
    assert save.call_args.kwargs['folder_path'] == str(folder)
