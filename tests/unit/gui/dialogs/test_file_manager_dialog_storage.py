"""File manager storage bar for XFS-web hosts (Filedot, FileSpace, FileJoker).

Their file-manager clients now return the host's own user-info storage
(total, used, left). Before, Filedot's client returned used + left only, so
the bar was hidden.
"""

from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QLabel, QProgressBar

from src.gui.dialogs.file_manager_dialog import FileManagerDialog
from src.network.file_manager.filedot_client import FiledotFileManagerClient

GiB = 1024**3


class _UserInfoOnly:
    def get_user_info(self):
        # what FileHostClient.get_user_info returns for filedot.json's storage_regex
        return {"storage_total": 10240 * GiB, "storage_used": 566 * GiB,
                "storage_left": (10240 - 566) * GiB, "raw_response": "HTML response (not logged)"}


@pytest.mark.unit
def test_filedot_storage_bar_is_shown(qtbot):
    bar, label = QProgressBar(), QLabel()
    qtbot.addWidget(bar)
    qtbot.addWidget(label)
    dialog = SimpleNamespace(
        _storage_bar=bar, _account_label=label,
        _format_storage_compact=lambda left, total: FileManagerDialog._format_storage_compact(
            dialog, left, total),
    )
    info = FiledotFileManagerClient(file_host_client=_UserInfoOnly()).get_account_info()

    FileManagerDialog.update_account_info(dialog, info)

    assert not bar.isHidden()
    assert bar.value() == 100 - int(566 / 10240 * 100)
