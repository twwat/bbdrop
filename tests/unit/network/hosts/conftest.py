"""Every 1fichier test starts with empty module state, its own INI and a fake clock."""

import pytest

from tests.unit.network.hosts.fake_client import FakeClock, clear_state, onefichier_isolated  # noqa: F401

# test_onefichier_account.py imports the old name
_clear_state = clear_state


@pytest.fixture(autouse=True)
def onefichier_isolation(tmp_path):
    with onefichier_isolated(tmp_path) as clock:
        yield clock


@pytest.fixture
def clock(onefichier_isolation):
    return onefichier_isolation
