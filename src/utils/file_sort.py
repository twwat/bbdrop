"""File-name ordering shared by the uploader and the gallery Properties window."""

import ctypes
import re
import sys
from functools import cmp_to_key
from typing import Callable, List

from src.utils.logger import log


def natural_sort_key(name: str):
    """Case-insensitive key that compares digit runs as numbers (img2 < img10)."""
    parts = re.split(r"(\d+)", name)
    key = []
    for p in parts:
        if p.isdigit():
            try:
                key.append(int(p))
            except Exception as e:
                log(f"Natural sort key parse failed: {e}", level="debug", category="engine")
                key.append(p)
        else:
            key.append(p.lower())
    return tuple(key)


def explorer_sort_key() -> Callable[[str], object]:
    """A sort key giving Windows Explorer's (StrCmpLogicalW) order; natural sort on non-Windows."""
    if sys.platform != "win32":
        return natural_sort_key
    try:
        _cmp = ctypes.windll.shlwapi.StrCmpLogicalW
        _cmp.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        _cmp.restype = ctypes.c_int
        return cmp_to_key(lambda a, b: _cmp(a, b))
    except Exception as e:
        log(f"Explorer sort failed, using natural sort: {e}", level="debug", category="engine")
        return natural_sort_key


def explorer_sort(names: List[str]) -> List[str]:
    """Windows Explorer (StrCmpLogicalW) ordering; fallback to natural sort on non-Windows."""
    try:
        return sorted(names, key=explorer_sort_key())
    except Exception as e:
        log(f"Explorer sort failed, using natural sort: {e}", level="debug", category="engine")
        return sorted(names, key=natural_sort_key)
