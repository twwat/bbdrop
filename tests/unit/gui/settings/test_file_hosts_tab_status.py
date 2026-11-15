"""The Hosts tab's status text: a key whose last test couldn't be re-checked
(1fichier's one account check per 5 minutes) still counts as entered."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.gui.settings.file_hosts_tab import FileHostsSettingsWidget

pytestmark = pytest.mark.unit

CONFIG = SimpleNamespace(requires_auth=True)


def _status(results, enabled, trigger="disabled"):
    tab = Mock()
    tab.host_widgets = {}
    tab._load_test_results_from_settings.return_value = results
    settings = {"enabled": enabled, "trigger": trigger}
    with patch("src.core.file_host_config.get_file_host_setting",
               side_effect=lambda host_id, key, value_type="str": settings[key]):
        return FileHostsSettingsWidget._get_status_text(tab, "1fichier", CONFIG)


def _results(**flags):
    return {"timestamp": 1, "credentials_valid": False, "user_info_valid": False,
            "upload_success": False, "delete_success": False, "error_message": "", **flags}


@pytest.mark.parametrize("enabled,expected", [(True, "Ready (Manual)"), (False, "Disabled")])
def test_unverified_result_counts_as_credentials_entered(enabled, expected):
    assert _status(_results(unverified=True), enabled) == expected


@pytest.mark.parametrize("enabled", [True, False])
def test_result_with_neither_flag_still_needs_credentials(enabled):
    assert _status(_results(), enabled) == "Credentials Required"


@pytest.mark.parametrize("enabled,expected", [(True, "Ready (Manual)"), (False, "Disabled")])
def test_checked_result_is_unchanged(enabled, expected):
    assert _status(_results(credentials_valid=True), enabled) == expected


def test_no_saved_result_still_needs_credentials():
    assert _status(None, True) == "Credentials Required"


class _Settings:
    def __init__(self, data):
        self.data = data

    def value(self, key, default=None, type=None):
        return self.data.get(key, default)


def test_saved_results_include_the_unverified_flag():
    prefix = "FileHosts/TestResults/1fichier"
    tab = SimpleNamespace(settings=_Settings({f"{prefix}/timestamp": 5,
                                              f"{prefix}/unverified": True}))
    loaded = FileHostsSettingsWidget._load_test_results_from_settings(tab, "1fichier")
    assert loaded["unverified"] is True and loaded["credentials_valid"] is False


def test_saved_results_without_the_flag_read_as_not_unverified():
    tab = SimpleNamespace(settings=_Settings({"FileHosts/TestResults/k2s/timestamp": 5}))
    loaded = FileHostsSettingsWidget._load_test_results_from_settings(tab, "k2s")
    assert loaded["unverified"] is False
