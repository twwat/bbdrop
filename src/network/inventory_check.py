"""Match a gallery's files against a host's file list.

Shared by the XFS-web hosts (Filedot, Filespace, FileJoker) and 1fichier: the
scan lists the account once and every gallery is checked against that list.
"""

from __future__ import annotations

from typing import Any, Dict, List

from src.network.file_manager.client import FileInfo


def check_gallery_from_inventory(
    file_code_to_url: Dict[str, str],
    inventory: Dict[str, FileInfo],
) -> Dict[str, Any]:
    """Match a gallery's file_codes against a pre-walked inventory.

    Returns dict with keys: status, online, offline, errors, total,
    offline_urls. status is 'online'/'offline'/'partial'/'unknown'.
    """
    if not file_code_to_url:
        return {
            "status": "unknown", "online": 0, "offline": 0,
            "errors": 0, "total": 0, "offline_urls": [],
        }

    online = 0
    offline = 0
    offline_urls: List[str] = []

    for code, url in file_code_to_url.items():
        info = inventory.get(code)
        if info is not None and info.is_available:
            online += 1
        else:
            offline += 1
            offline_urls.append(url)

    total = len(file_code_to_url)
    if offline == 0:
        status = "online"
    elif online == 0:
        status = "offline"
    else:
        status = "partial"

    return {
        "status": status,
        "online": online,
        "offline": offline,
        "errors": 0,
        "total": total,
        "offline_urls": offline_urls,
    }
