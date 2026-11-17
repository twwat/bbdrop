"""Image host gallery lines: the host and gallery number, failed images rolled up."""
import os
from unittest.mock import patch

import pytest

from src.core.engine import UploadEngine
from src.utils.log_entry import one_line, split_entry
from tests.unit.core.test_engine_host_agnostic import MockImageHostClient

pytestmark = pytest.mark.unit


class FailingClient(MockImageHostClient):
    """Fails one named image on every attempt."""

    def __init__(self, bad):
        super().__init__(name="IMX.to")
        self.bad = bad

    def upload_image(self, image_path, **kwargs):
        if os.path.basename(image_path) == self.bad:
            raise RuntimeError("boom")
        return super().upload_image(image_path, **kwargs)


@pytest.fixture
def img_folder(tmp_path):
    for i in range(3):
        (tmp_path / f"img{i}.jpg").write_bytes(b'\xff\xd8' + b'x' * 512)
    return str(tmp_path)


def _run(client, folder, number=1555, retries=1):
    with patch('src.core.engine.log') as mock_log:
        UploadEngine(client).run(
            folder_path=folder, gallery_name="G", thumbnail_size=3, thumbnail_format=2,
            max_retries=retries, parallel_batch_size=2, template_name="default",
            gallery_number=number)
    return [(c.kwargs.get("level"), c.kwargs.get("category"), split_entry(one_line(c.args[0])))
            for c in mock_log.call_args_list]


def test_done_line(img_folder):
    client = MockImageHostClient(name="IMX.to")
    client.config.gallery_url_template = "https://imx.to/g/{gallery_id}"
    lines = _run(client, img_folder)
    done = [(lvl, first, det) for lvl, cat, (first, det) in lines if cat == "uploads:gallery"]
    assert len(done) == 1
    lvl, first, details = done[0]
    assert (lvl, first) == ("info", "IMX.to: ✓ #1555 G")
    assert "Link: https://imx.to/g/mock_gal_1" in details
    assert "Images: 3" in details


def test_failures_roll_up(img_folder):
    lines = _run(FailingClient("img1.jpg"), img_folder)
    warnings = [(cat, first, det) for lvl, cat, (first, det) in lines if lvl == "warning"]
    assert len(warnings) == 1
    cat, first, details = warnings[0]
    assert cat == "uploads"
    assert first == "IMX.to: ⚠ #1555 G — 1 of 3 images failed"
    assert any(d.startswith("img1.jpg: ") and "boom" in d for d in details)


def test_no_number(img_folder):
    lines = _run(MockImageHostClient(name="IMX.to"), img_folder, number=None)
    firsts = [first for _, cat, (first, _) in lines if cat == "uploads:gallery"]
    assert firsts == ["IMX.to: ✓ G"]
