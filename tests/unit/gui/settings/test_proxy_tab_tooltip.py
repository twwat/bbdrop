"""The proxy tab's File Hosts tooltip names every configured file host."""

from unittest.mock import MagicMock, patch

import pytest

from src.core.file_host_config import get_config_manager


@pytest.mark.unit
def test_file_hosts_tooltip_lists_every_configured_host(qtbot):
    from src.gui.settings.proxy_tab import ProxySettingsWidget

    storage = MagicMock()
    storage.list_pools.return_value = []
    with patch("src.gui.settings.proxy_tab.ProxyStorage", return_value=storage), \
         patch("src.gui.widgets.simple_proxy_dropdown.ProxyStorage", return_value=storage):
        widget = ProxySettingsWidget()
    qtbot.addWidget(widget)

    tooltip = widget.file_hosts_dropdown.toolTip()
    names = [h.name for h in get_config_manager().hosts.values()]
    assert "FileJoker" in names  # the loop below covers Katfile and every other host
    for name in names:
        assert name in tooltip
