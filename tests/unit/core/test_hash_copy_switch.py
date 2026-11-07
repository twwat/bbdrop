"""Per-host K2S family hash copy switches ([Advanced] k2s_family/hash_copy_to_*)."""
import pytest

from src.core.constants import HASH_COPY_TO_DEFAULTS
from src.core.file_host_config import hash_copy_setting_key, is_hash_copy_enabled
from src.utils.paths import get_config_path, read_advanced_setting


def _write_ini(text: str) -> None:
    with open(get_config_path(), "w", encoding="utf-8") as f:
        f.write(text)


@pytest.fixture(autouse=True)
def _clean_ini():
    import os
    path = get_config_path()
    if os.path.exists(path):
        os.remove(path)
    yield
    if os.path.exists(path):
        os.remove(path)


def test_defaults_when_unset():
    assert is_hash_copy_enabled("keep2share") is False
    assert is_hash_copy_enabled("fileboom") is False
    assert is_hash_copy_enabled("tezfiles") is True


def test_non_family_host_is_false():
    assert is_hash_copy_enabled("rapidgator") is False


def test_reads_advanced_tab_values():
    _write_ini(
        "[Advanced]\n"
        "k2s_family/hash_copy_to_fileboom = True\n"
        "k2s_family/hash_copy_to_tezfiles = False\n"
    )
    assert is_hash_copy_enabled("fileboom") is True
    assert is_hash_copy_enabled("tezfiles") is False
    assert is_hash_copy_enabled("keep2share") is False


def test_garbage_uses_default():
    _write_ini("[Advanced]\nk2s_family/hash_copy_to_tezfiles = maybe\n")
    assert is_hash_copy_enabled("tezfiles") is True


def test_master_off_overrides_host_on(monkeypatch):
    import src.core.file_host_config as fhc
    _write_ini("[Advanced]\nk2s_family/hash_copy_to_tezfiles = True\n")
    monkeypatch.setattr(fhc, "is_family_dedup_enabled", lambda: False)
    assert is_hash_copy_enabled("tezfiles") is False


def test_setting_key_format():
    assert hash_copy_setting_key("fileboom") == "k2s_family/hash_copy_to_fileboom"


def test_read_advanced_setting_missing_file_and_key():
    assert read_advanced_setting("k2s_family/hash_copy_to_fileboom") is None
    _write_ini("[Advanced]\nother = 1\n")
    assert read_advanced_setting("k2s_family/hash_copy_to_fileboom") is None
    assert read_advanced_setting("other") == "1"


def test_read_advanced_setting_broken_ini_is_none():
    _write_ini("this is not an ini file\n[[[\n")
    assert read_advanced_setting("other") is None


def test_advanced_rows_match_defaults():
    from src.gui.settings.advanced_tab import ADVANCED_SETTINGS
    rows = {s["key"]: s for s in ADVANCED_SETTINGS}
    for host, default in HASH_COPY_TO_DEFAULTS.items():
        row = rows[hash_copy_setting_key(host)]
        assert (row["type"], row["default"]) == ("bool", default)
        assert "backend" not in row
