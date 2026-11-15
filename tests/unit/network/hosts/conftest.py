"""Every 1fichier test starts with empty module state, its own INI and a fake clock."""

import threading
import time as real_time
from unittest.mock import patch

import pytest

import src.network.hosts.onefichier as onefichier


class FakeClock:
    """Stands in for the time module inside onefichier.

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


def _clear_state():
    onefichier._last_call = 0.0
    onefichier._rejected.clear()
    onefichier._cooldown_until.clear()
    onefichier._account_cache.clear()
    onefichier._account_locks.clear()
    onefichier._listing_locks.clear()
    onefichier._inventory.clear()
    onefichier._session_uploads.clear()


@pytest.fixture(autouse=True)
def onefichier_isolation(tmp_path):
    _clear_state()
    clock = FakeClock()
    with patch("src.utils.paths.get_config_path", return_value=str(tmp_path / "bbdrop.ini")), \
         patch.object(onefichier, "time", clock):
        yield clock
    _clear_state()


@pytest.fixture
def clock(onefichier_isolation):
    return onefichier_isolation
