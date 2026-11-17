"""Gofile host config: data-only JSON, the adapter owns every URL."""

import pytest

from src.core.file_host_config import get_config_manager

pytestmark = pytest.mark.unit


def test_gofile_config_loads():
    cfg = get_config_manager().get_host("gofile")
    assert cfg.name == "Gofile"
    assert cfg.requires_auth is True and cfg.auth_type == "api_key"
    assert cfg.referral_url is None
    assert cfg.defaults.get("max_file_size_mb") is None  # Gofile publishes no per-file limit
    assert not getattr(cfg, "upload_endpoint", None)  # the adapter owns every URL


def test_gofile_config_other_fields():
    cfg = get_config_manager().get_host("gofile")
    assert cfg.icon is None  # no icon file: the host name shows as text
    assert cfg.inactivity_timeout == 300
    assert cfg.upload_timeout == 14400
    assert cfg.defaults["max_connections"] == 2
    assert cfg.defaults["auto_retry"] is True
    assert cfg.defaults["max_retries"] == 3
