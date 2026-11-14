"""Storage regexes may capture size units, so 'X MB of Y GB' pages parse right.

Patterns with named groups used/used_unit/total/total_unit get their units
read; patterns without them keep the original meaning (both numbers in GB).
"""

import json
from unittest.mock import MagicMock, patch

import pycurl
import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.file_host_client import FileHostClient

UNIT_RE = (r"Usage:\s*(?P<used>[\d.]+)\s*(?P<used_unit>[KMGT]?B)\s+of\s+"
           r"(?P<total>[\d.]+)\s*(?P<total_unit>[KMGT]?B)")


def make_handle(body, status=200, effective_url="https://example.test/account"):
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


def html_host(storage_regex, url="https://example.test/account"):
    return HostConfig.from_dict({
        "name": "Example", "requires_auth": True, "auth_type": "session",
        "upload": {"endpoint": "https://example.test/upload", "file_field": "file"},
        "response": {"type": "json"},
        "user_info": {"url": url, "storage_regex": storage_regex},
    })


def user_info(config, page):
    client = FileHostClient(host_config=config, bandwidth_counter=AtomicCounter())
    client.cookie_jar = {"xfss": "SESSID000000000"}
    with patch("src.network.file_host_client.pycurl.Curl", return_value=make_handle(page)):
        return client.get_user_info()


@pytest.mark.unit
@pytest.mark.parametrize("page,used,total", [
    ("Usage: 0.0 MB of 50 GB", 0, 50 * 1024**3),
    ("Usage: 812.4 MB of 50 GB", int(812.4 * 1024**2), 50 * 1024**3),
    ("Usage: 1.1 TB of 2 TB", int(1.1 * 1024**4), 2 * 1024**4),
])
def test_unit_groups(page, used, total):
    info = user_info(html_host(UNIT_RE), page)
    assert info["storage_used"] == used
    assert info["storage_total"] == total
    assert info["storage_left"] == total - used


@pytest.mark.unit
def test_filedot_gb_regex_unchanged(project_root):
    data = json.loads((project_root / "assets" / "hosts" / "filedot.json").read_text(encoding="utf-8"))
    config = html_host(data["user_info"]["storage_regex"])
    info = user_info(config, "<td>Used space:</td><td><b>566.87 of 10240 GB</b></td>")
    assert info["storage_total"] == int(10240 * 1024**3)
    assert info["storage_used"] == int(566.87 * 1024**3)
