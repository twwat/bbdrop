"""1fichier host config, saved check times and link domains."""

from unittest.mock import patch

import pytest

from src.core.file_host_config import (
    get_config_manager,
    get_file_host_setting,
    save_file_host_setting,
)

pytestmark = pytest.mark.unit

CHECK_KEYS = ["last_full_listing", "last_account_check"]


@pytest.fixture
def temp_ini(tmp_path):
    """Per-test INI so the suite's session INI is never touched."""
    ini_path = str(tmp_path / "bbdrop.ini")
    with patch("src.utils.paths.get_config_path", return_value=ini_path):
        yield ini_path


def test_1fichier_config_loads_without_url_sections():
    host = get_config_manager().get_host("1fichier")
    assert host.name == "1fichier" and host.auth_type == "api_key" and host.requires_auth
    assert host.upload_endpoint == "" and host.delete_url is None and host.user_info_url is None
    assert host.upload_timeout == 14400 and host.defaults["max_file_size_mb"] == 286102


def test_1fichier_config_other_fields():
    host = get_config_manager().get_host("1fichier")
    assert host.icon == "1fichier.png"
    assert host.referral_url is None
    assert host.inactivity_timeout == 300
    assert host.defaults["max_connections"] == 2
    assert host.defaults["auto_retry"] is True
    assert host.defaults["max_retries"] == 3


@pytest.mark.parametrize("key", CHECK_KEYS)
def test_check_time_defaults_to_zero(key, temp_ini):
    assert get_file_host_setting("1fichier", key, "int") == 0


@pytest.mark.parametrize("key", CHECK_KEYS)
def test_check_time_round_trips_through_ini(key, temp_ini):
    save_file_host_setting("1fichier", key, 1763200000)
    assert get_file_host_setting("1fichier", key, "int") == 1763200000


@pytest.mark.parametrize("key", CHECK_KEYS)
def test_check_time_accepts_zero(key, temp_ini):
    save_file_host_setting("1fichier", key, 5)
    save_file_host_setting("1fichier", key, 0)
    assert get_file_host_setting("1fichier", key, "int") == 0


@pytest.mark.parametrize("key", CHECK_KEYS)
@pytest.mark.parametrize("bad", [-1, True, False, 1.5, "1763200000"])
def test_check_time_rejects_negative_and_bool(key, bad, temp_ini):
    with pytest.raises(ValueError):
        save_file_host_setting("1fichier", key, bad)


# Digests of API keys, never the keys: the one 1fichier last rejected, so a
# restart doesn't try it again, and the one that made the last account check.
DIGEST = "0123456789abcdef" * 4
DIGEST_KEYS = ["rejected_key_digest", "last_account_check_key"]


@pytest.mark.parametrize("key", DIGEST_KEYS)
def test_key_digest_setting_defaults_to_empty(key, temp_ini):
    assert get_file_host_setting("1fichier", key) == ""


@pytest.mark.parametrize("key", DIGEST_KEYS)
def test_key_digest_setting_round_trips_through_ini(key, temp_ini):
    save_file_host_setting("1fichier", key, DIGEST)
    assert get_file_host_setting("1fichier", key) == DIGEST
    save_file_host_setting("1fichier", key, "")
    assert get_file_host_setting("1fichier", key) == ""


@pytest.mark.parametrize("key", DIGEST_KEYS)
@pytest.mark.parametrize("bad", [
    DIGEST[:-1],                 # too short
    DIGEST + "0",                # too long
    DIGEST.upper(),              # not lowercase
    "g" * 64,                    # not hex
    "KEY123",                    # a key, not a digest
    None, 0, True,
])
def test_key_digest_setting_rejects_anything_but_sha256_hex(key, bad, temp_ini):
    with pytest.raises(ValueError):
        save_file_host_setting("1fichier", key, bad)


@pytest.mark.parametrize("key", DIGEST_KEYS)
def test_key_digest_setting_error_does_not_echo_the_value(key, temp_ini):
    with pytest.raises(ValueError) as exc:
        save_file_host_setting("1fichier", key, "MY-SECRET-KEY")
    assert "MY-SECRET-KEY" not in str(exc.value)
