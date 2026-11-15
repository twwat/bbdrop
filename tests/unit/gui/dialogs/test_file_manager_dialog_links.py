"""File manager 'Open in browser' follows a host's live domain."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.gui.dialogs.file_manager_dialog import FileManagerDialog
from src.network import file_host_client


def dialog_for(host_id):
    return SimpleNamespace(
        _host_combo=SimpleNamespace(currentData=lambda: host_id),
        _FILE_URL_BUILDERS=FileManagerDialog._FILE_URL_BUILDERS,
        _MYFILES_URLS=FileManagerDialog._MYFILES_URLS,
    )


@pytest.fixture
def filedot_moved(monkeypatch):
    monkeypatch.setitem(file_host_client._live_hosts, "filedot.to", "filedot.sc")


@pytest.mark.unit
def test_open_in_browser_uses_live_domain(filedot_moved):
    selected = [SimpleNamespace(id="abc123", is_folder=False)]
    with patch("webbrowser.open") as opened:
        FileManagerDialog.open_in_browser(dialog_for("filedot"), selected)
    opened.assert_called_once_with("https://filedot.sc/abc123")


@pytest.mark.unit
def test_open_my_files_uses_live_domain(filedot_moved):
    with patch("webbrowser.open") as opened:
        FileManagerDialog.open_in_browser(dialog_for("filedot"), None)
    opened.assert_called_once_with("https://filedot.sc/?op=my_files")


@pytest.mark.unit
def test_open_in_browser_1fichier_file_and_panel(qtbot):
    selected = [SimpleNamespace(id="abcde12345", is_folder=False)]
    with patch("webbrowser.open") as opened:
        FileManagerDialog.open_in_browser(dialog_for("1fichier"), selected)
    opened.assert_called_once_with("https://1fichier.com/?abcde12345")

    with patch("webbrowser.open") as opened:
        FileManagerDialog.open_in_browser(dialog_for("1fichier"), None)
    opened.assert_called_once_with("https://1fichier.com/console/index.pl")
