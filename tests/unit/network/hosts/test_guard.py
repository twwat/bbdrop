"""The request spacer and key digest shared by the adapters."""

import hashlib

import pytest

from src.network.hosts import guard, onefichier
from tests.unit.network.hosts.fake_client import FakeClock

pytestmark = pytest.mark.unit


def test_spacer_spaces_entries():
    clock = FakeClock()
    spacer = guard.RequestSpacer(0.5, lambda: clock)
    with spacer.slot():
        first = clock.monotonic()
    with spacer.slot():
        second = clock.monotonic()
    assert second - first >= 0.5
    assert clock.sleeps and sum(clock.sleeps) == pytest.approx(0.5)


def test_spacer_does_not_sleep_when_the_gap_has_passed():
    clock = FakeClock()
    spacer = guard.RequestSpacer(0.5, lambda: clock)
    with spacer.slot():
        pass
    clock.advance(10)
    clock.sleeps.clear()
    with spacer.slot():
        pass
    assert clock.sleeps == []


def test_spacer_reads_clock_each_time():
    first, second = FakeClock(), FakeClock()
    current = [first]
    spacer = guard.RequestSpacer(1.0, lambda: current[0])
    with spacer.slot():
        pass
    current[0] = second
    with spacer.slot():
        pass
    # Both clocks start at the same instant, so the gap is still owed, and the
    # sleep goes to the clock clock() returns now, not the one used before.
    assert first.sleeps == []
    assert second.sleeps == [pytest.approx(1.0)]


def test_spacer_reset_forgets_the_last_entry():
    clock = FakeClock()
    spacer = guard.RequestSpacer(0.5, lambda: clock)
    with spacer.slot():
        pass
    spacer.reset()
    clock.sleeps.clear()
    with spacer.slot():
        pass
    assert clock.sleeps == []


def test_key_digest_reexported():
    assert onefichier.key_digest is guard.key_digest
    assert guard.key_digest("abc") == hashlib.sha256(b"abc").hexdigest()
