"""The log entry builder: one short line, details underneath."""
import pytest

from src.utils import log_entry as le

pytestmark = pytest.mark.unit


def test_gallery_ref():
    assert le.gallery_ref(1555, "Nubiles 2026-11-05 Nixie Vale") == "#1555 Nubiles 2026-11-05 Nixie Vale"
    assert le.gallery_ref(None, "n") == "n"
    assert le.gallery_ref(0, "n") == "n"
    assert le.gallery_ref(7, None) == "#7"


def test_entry_shape_and_details():
    t = le.entry(le.DONE, "#2497 n", who="Scan", details=[("Files", 6), ("Size", "10.80 MiB"), ("MD5", None)])
    assert t == "Scan: ✓ #2497 n\nFiles: 6\nSize: 10.80 MiB"


def test_entry_note_and_multiline_value():
    t = le.entry(le.FAIL, "#7 x", note="403 Forbidden", details=[("Host said", "<html>\n<b>no</b>\n</html>")])
    assert t == "✗ #7 x — 403 Forbidden\nHost said: <html>\n<b>no</b>\n</html>"


def test_entry_plain_detail_line():
    assert le.entry(le.DONE, "3 galleries removed", who="Queue",
                    details=[("", "#1 a")]) == "Queue: ✓ 3 galleries removed\n#1 a"


def test_one_line_round_trip_keeps_windows_paths():
    raw = "Queue: ✓ #2499 n — added\nFolder: G:\\EC\\ferrett\\n"
    flat = le.one_line(raw)
    assert "\n" not in flat and flat.count(le.SEP) == 1
    assert le.split_entry(flat) == ("Queue: ✓ #2499 n — added", ["Folder: G:\\EC\\ferrett\\n"])
    assert le.as_text(flat) == raw


def test_one_line_covers_all_splitlines_boundaries():
    flat = le.one_line("a\u2028b\x0cc\r\nd")
    assert flat.splitlines() == [flat]
    assert le.split_entry(flat) == ("a", ["b", "c", "d"])


def test_split_entry_without_details():
    assert le.split_entry("16:06:52 old line G:\\x\\n") == ("16:06:52 old line G:\\x\\n", [])


def test_short_reason():
    assert le.short_reason("Forbidden: Access denied (403)") == "403 Forbidden"
    assert le.short_reason("HTTP 503 from host") == "503 Service Unavailable"
    assert le.short_reason("\nconnection reset by peer\nmore") == "connection reset by peer"
    assert le.short_reason("") == "unknown error"
    assert le.short_reason("Login failed: the login page asks for a captcha") == "captcha required"
    assert le.short_reason("Login failed with status 503: the page asks for a captcha") == "503 Service Unavailable"
    assert le.short_reason("Upload failed: captcha_pics.zip") == "Upload failed: captcha_pics.zip"


def test_short_reason_ignores_success_codes_in_names():
    assert le.short_reason("Set (x200) (200) failed") == "Set (x200) (200) failed"


def test_short_reason_ignores_bracketed_numbers_inside_paths():
    msg = "[Errno 2] No such file or directory: 'G:/Sets/Pack (500)/a.jpg'"
    assert le.short_reason(msg) == msg
    assert le.short_reason("Forbidden: Access denied (403)") == "403 Forbidden"


def test_item_ref():
    from types import SimpleNamespace
    assert le.item_ref(SimpleNamespace(db_id=7, name="G", path="/x/G")) == "#7 G"
    assert le.item_ref(SimpleNamespace(db_id=None, name="", path="/x/folder")) == "folder"
    assert le.item_ref(object()) == ""
