"""Scan lines: one per gallery, naming its number and name, size in MiB."""
import os
from unittest.mock import patch

import pytest
from PIL import Image

from src.storage.queue_manager import GalleryQueueItem
from src.utils.format_utils import format_binary_size
from src.utils.log_entry import one_line, split_entry
from tests.unit.storage.test_queue_manager import mock_store, queue_manager, temp_dir  # noqa: F401

pytestmark = pytest.mark.unit


def _folder(root, name, good=2, bad=0):
    path = os.path.join(root, name)
    os.makedirs(path)
    for i in range(good):
        Image.new("RGB", (8, 6), "red").save(os.path.join(path, f"img{i}.png"))
    for i in range(bad):
        with open(os.path.join(path, f"bad{i}.png"), "wb") as f:
            f.write(b"not an image")
    return path


def _scan(qm, path, number, name):
    qm.items[path] = GalleryQueueItem(path=path, name=name, db_id=number)
    files = sorted(os.listdir(path))
    with patch('src.storage.queue_manager.log') as mock_log:
        qm._scan_images(path, files)
    return [(c.kwargs.get("level"), split_entry(one_line(c.args[0])))
            for c in mock_log.call_args_list
            if c.kwargs.get("level") != "debug" and c.args[0].startswith("Scan: ")], files


def test_valid_scan_line(queue_manager, temp_dir):
    path = _folder(temp_dir, "n")
    lines, files = _scan(queue_manager, path, 2497, "n")
    total = sum(os.path.getsize(os.path.join(path, f)) for f in files)
    assert len(lines) == 1
    level, (first, details) = lines[0]
    assert (level, first) == ("info", "Scan: ✓ #2497 n")
    assert details[:2] == ["Files: 2", f"Size: {format_binary_size(total, precision=2)}"]


def test_invalid_files_line(queue_manager, temp_dir):
    path = _folder(temp_dir, "n", good=1, bad=1)
    lines, _ = _scan(queue_manager, path, 2497, "n")
    assert len(lines) == 1
    level, (first, details) = lines[0]
    assert (level, first) == ("warning", "Scan: ✗ #2497 n — 1 of 2 files invalid")
    assert details[0].startswith("bad0.png: ")


def test_scan_line_uses_item_name(queue_manager, temp_dir):
    path = _folder(temp_dir, "n")
    lines, _ = _scan(queue_manager, path, 2497, "Nice Name")
    assert lines[0][1][0] == "Scan: ✓ #2497 Nice Name"


def test_dimension_label_names_the_method(queue_manager, temp_dir):
    path = _folder(temp_dir, "n")
    queue_manager.items[path] = GalleryQueueItem(path=path, name="n", db_id=1)
    with patch('src.storage.queue_manager.log') as mock_log:
        queue_manager._log_scan_result(path, ["a"], {
            'failed_files': [], 'total_size': 1, 'avg_width': 8.0, 'avg_height': 6.0,
            'dims_method': 'median'})
    first, details = split_entry(one_line(mock_log.call_args.args[0]))
    assert "Dimensions: 8×6 median" in details
