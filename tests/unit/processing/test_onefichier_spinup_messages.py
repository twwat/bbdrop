"""1fichier's error messages must never send the worker's spin-up into its retry loop.

A retried account check after a rejection or a rate limit is exactly what
gets the account locked.
"""

from unittest.mock import Mock

import pytest

from src.network.hosts.onefichier import (
    ACCOUNT_REFUSED,
    KEY_REJECTED,
    KEY_REJECTED_TEST,
    NO_KEY,
    RATE_LIMITED,
    RATE_LIMITED_ACCOUNT,
    STOPPED_STATUS,
)
from src.processing.file_host_workers import FileHostWorker

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("msg", [KEY_REJECTED_TEST, KEY_REJECTED, RATE_LIMITED_ACCOUNT, RATE_LIMITED, NO_KEY,
                                 STOPPED_STATUS.format(status=404),
                                 ACCOUNT_REFUSED.format(message="Account locked")])
def test_1fichier_messages_never_retry_spinup(msg):
    assert FileHostWorker._is_spinup_network_error(Mock(), None, msg) is False
