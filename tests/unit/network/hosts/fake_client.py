"""A scripted stand-in for FileHostClient, for adapter tests.

No network: every request pops the next scripted (status, headers, body)
answer. An entry may also be a callable taking the Call and returning the
answer (or raising), for tests that need to block or fail a request.
"""

import threading
import time as real_time
from collections import namedtuple
from contextlib import contextmanager
from unittest.mock import patch

import src.network.hosts.gofile as gofile
import src.network.hosts.onefichier as onefichier

Call = namedtuple("Call", "method url headers body follow_redirects reauth")

# What FileHostClient.send_file returns (the fields of its _Response).
Sent = namedtuple("Sent", "status body header_text effective_url", defaults=(b"", "", ""))


class FakeClient:
    def __init__(self, responses=None, key="KEY123", clock=None, send_results=None,
                 host_id="1fichier"):
        self.responses = list(responses or [])
        self.auth_token = key
        self.host_id = host_id
        self.calls = []
        self.times = []      # clock.monotonic() at each request, when a clock is given
        self.logs = []
        self.sent = []
        self.send_results = list(send_results or [])
        self.clock = clock

    def _log_callback(self, msg, level="info"):
        self.logs.append((level, msg))

    def request(self, method, url, *, headers=None, body=None, follow_redirects=True,
                count_bandwidth=True, timeout=60, reauth=True):
        call = Call(method, url, dict(headers or {}), body, follow_redirects, reauth)
        self.calls.append(call)
        if self.clock is not None:
            self.times.append(self.clock.monotonic())
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        answer = self.responses.pop(0)
        if callable(answer):
            answer = answer(call)
        return answer

    def send_file(self, url, file_path, **kwargs):
        kwargs = {"url": url, "file_path": file_path, **kwargs}
        self.sent.append(kwargs)
        if not self.send_results:
            raise AssertionError("unexpected send_file")
        result = self.send_results.pop(0)
        if callable(result):
            result = result(kwargs)
        if isinstance(result, BaseException):
            raise result
        return result


class FakeClock:
    """Stands in for the time module inside onefichier and gofile.

    sleep() advances the clock instead of waiting; strftime and localtime are
    the real ones.
    """

    def __init__(self, start=1_800_000_000.0):
        self._lock = threading.Lock()
        self.now = start
        self.mono = 1000.0
        self.sleeps = []

    def time(self):
        with self._lock:
            return self.now

    def monotonic(self):
        with self._lock:
            return self.mono

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
            if seconds > 0:
                self.now += seconds
                self.mono += seconds

    def advance(self, seconds):
        self.sleep(seconds)

    strftime = staticmethod(real_time.strftime)
    localtime = staticmethod(real_time.localtime)


def clear_state():
    """Empty every piece of module state onefichier keeps."""
    onefichier._spacer.reset()
    onefichier._rejected.clear()
    onefichier._cooldown_until.clear()
    onefichier._account_cache.clear()
    onefichier._account_locks.clear()
    onefichier._listing_locks.clear()
    onefichier._inventory.clear()
    onefichier._session_uploads.clear()
    onefichier._folder_cache.clear()
    onefichier._known_folders.clear()
    onefichier._folder_locks.clear()
    onefichier._gone.clear()
    onefichier._gone_paths.clear()


def clear_gofile_state():
    """Empty every piece of module state gofile keeps."""
    gofile.clear_state()


@contextmanager
def onefichier_isolated(tmp_path):
    """Empty module state, a per-test INI and a fake clock; yields the clock.

    Both tests/unit/network/hosts/conftest.py and the file-manager tests use it.
    """
    clear_state()
    clear_gofile_state()
    clock = FakeClock()
    with patch("src.utils.paths.get_config_path", return_value=str(tmp_path / "bbdrop.ini")), \
            patch.object(onefichier, "time", clock), patch.object(gofile, "time", clock):
        yield clock
    clear_state()
    clear_gofile_state()
