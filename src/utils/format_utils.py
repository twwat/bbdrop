#!/usr/bin/env python3
"""
Formatting utilities for bbdrop
Handles binary size formatting, timestamps, and string sanitization
"""

import time
from datetime import datetime


def timestamp() -> str:
    """Return current timestamp for logging
    
    Returns:
        Current time formatted as HH:MM:SS
    """
    return datetime.now().strftime("%H:%M:%S")


_SIZE_MULTIPLIERS = {
    "B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4,
}


def parse_size(size_str: str) -> int:
    """Parse a host's size text ('2.4 GB', '890 MB', '1.0 Kb') to bytes.

    1024-based, case-insensitive. Unparseable text gives 0.
    """
    size_str = (size_str or "").strip().upper()
    for suffix, mult in sorted(
        _SIZE_MULTIPLIERS.items(), key=lambda x: -len(x[0])
    ):
        if size_str.endswith(suffix):
            try:
                return int(float(size_str[:-len(suffix)].strip()) * mult)
            except ValueError:
                return 0
    return 0


def format_binary_size(num_bytes: int | float, precision: int = 1) -> str:
    """Format a byte count using binary prefixes (B, KiB, MiB, GiB, TiB).

    Uses 1024 as the step size
    Shows no decimals for bytes; otherwise uses the given precision

    Args:
        num_bytes: Number of bytes to format
        precision: Number of decimal places for non-byte units

    Returns:
        Formatted string with appropriate unit
    """
    try:
        value = float(num_bytes or 0)
    except Exception:
        value = 0.0

    # Handle negative values
    if value < 0:
        return "0\u00A0B"

    units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]
    unit_index = 0

    while value >= 1024.0 and unit_index < len(units) - 1:
        value /= 1024.0
        unit_index += 1

    if units[unit_index] == "B":
        return f"{int(value)}\u00A0B"

    return f"{value:.{precision}f}\u00A0{units[unit_index]}"


def format_k2s_family_size(num_bytes: int | float, precision: int = 1) -> str:
    """K2S family storage display: binary prefixes, 1000-step rollover at TiB.

    K2S's site shows total quota as "10000 GB" which users read as 10 TiB.
    To match, this rolls over at 1000 GiB -> 1 TiB so 10000 GiB stored
    renders as "10 TiB". Below 1000 GiB, delegates to format_binary_size.
    """
    GiB = 1024 ** 3
    TiB_threshold = 1000 * GiB
    try:
        value = float(num_bytes or 0)
    except Exception:
        value = 0.0
    if value < 0:
        value = 0.0
    if value >= TiB_threshold:
        return f"{value / TiB_threshold:.{precision}f}\u00A0TiB"
    return format_binary_size(value, precision)


def format_host_storage_size(host_id: str, num_bytes: int | float, precision: int = 1) -> str:
    """Single dispatcher for host-aware storage size formatting.

    K2S family hosts use 1000-step TiB rollover (matches their site's wording);
    all other hosts use standard binary formatting. Call this from every
    storage-bar display so the rules live in one place.
    """
    from src.core.file_host_config import get_host_family
    if host_id and get_host_family(host_id) == 'k2s':
        return format_k2s_family_size(num_bytes, precision)
    return format_binary_size(num_bytes, precision)


def format_quota_compact(host_id: str, num_bytes: int | float, precision: int = 1) -> str:
    """Short-form host-aware byte formatter for in-cell storage/traffic labels.

    Single-letter suffix (B/K/M/G/T/P), one decimal, trailing .0 dropped.
    K2S family hosts use the 1000-step TiB rollover (so 10000 GiB renders as
    "10 T"); all other hosts use strict binary.
    """
    from src.core.file_host_config import get_host_family
    try:
        value = float(num_bytes or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value < 0:
        value = 0.0

    use_k2s_rollover = bool(host_id) and get_host_family(host_id) == "k2s"
    if use_k2s_rollover and value >= 1000 * 1024 ** 3:
        tib_value = value / (1000 * 1024 ** 3)
        text = f"{tib_value:.{precision}f}".rstrip("0").rstrip(".")
        return f"{text or '0'}\u00A0T"

    units = ["B", "K", "M", "G", "T", "P"]
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1

    if units[idx] == "B":
        return f"{int(value)}\u00A0B"

    text = f"{value:.{precision}f}".rstrip("0").rstrip(".")
    return f"{text or '0'}\u00A0{units[idx]}"


def format_binary_rate(kib_per_s: float | int, precision: int = 1) -> str:
    """Format a transfer rate given in KiB/s using binary prefixes.
    
    Input is expected to be in KiB/s
    Scales to MiB/s, GiB/s, etc. as appropriate
    
    Args:
        kib_per_s: Transfer rate in KiB/s
        precision: Number of decimal places
        
    Returns:
        Formatted rate string with appropriate unit
    """
    try:
        rate = float(kib_per_s or 0)
    except Exception:
        rate = 0.0
    
    units = ["KiB/s", "MiB/s", "GiB/s", "TiB/s"]
    unit_index = 0

    while rate >= 1024.0 and unit_index < len(units) - 1:
        rate /= 1024.0
        unit_index += 1

    return f"{rate:.{precision}f}\u00A0{units[unit_index]}"


def format_time_ago(ts: float | int | None, now: float | None = None) -> str:
    """How long ago a Unix time was: "N min ago" under an hour, "N h ago" under a day, else "N d ago".

    Rounded down; a time in the future reads "0 min ago". No time gives "".
    """
    if not ts:
        return ""
    if now is None:
        now = time.time()
    age = max(0, int(now - ts))
    if age < 3600:
        return f"{age // 60} min ago"
    if age < 86400:
        return f"{age // 3600} h ago"
    return f"{age // 86400} d ago"


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def format_day_time(ts: float | int | None) -> str:
    """A Unix time as local "D Mon HH:MM" ("20 Nov 14:09"), in English whatever the locale. No time gives ""."""
    if not ts:
        return ""
    t = time.localtime(ts)
    return f"{t.tm_mday} {_MONTHS[t.tm_mon - 1]} {t.tm_hour:02d}:{t.tm_min:02d}"


def format_duration(seconds: float | int) -> str:
    """Format a duration in seconds to a human-readable string.

    Args:
        seconds: Duration in seconds (float or int)

    Returns:
        Formatted duration string (e.g., "2d 5h 30m" or "1h 15m 30s")
    """
    if seconds < 0:
        return "0s"

    seconds = int(seconds)
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)

    parts = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    if secs > 0 or not parts:
        parts.append(f"{secs}s")

    return " ".join(parts)


def sanitize_gallery_name(name: str) -> str:
    """Sanitize gallery name to remove characters not accepted in gallery name by imx.to

    Replaces characters <>:"/\\|?* with _

    Args:
        name: Original gallery name

    Returns:
        Sanitized name safe for use as filename
    """
    if name is None:
        return "untitled gallery"

    if not name:
        return "untitled"

    # Replace invalid characters
    invalid_chars = '<>:"/\\|?*'
    for char in invalid_chars:
        name = name.replace(char, '_')

    # Remove control characters
    name = ''.join(char for char in name if ord(char) >= 32)

    # Trim whitespace and dots
    name = name.strip('. ')

    # Ensure name is not empty or only underscores
    if not name or name.replace('_', '').strip() == '':
        name = "untitled"

    # Limit length
    if len(name) > 200:
        name = name[:200]

    return name


def truncate_string(text: str, max_length: int, suffix: str = "...") -> str:
    """Truncate a string to a maximum length with suffix
    
    Args:
        text: Text to truncate
        max_length: Maximum length including suffix
        suffix: Suffix to append when truncating
        
    Returns:
        Truncated string
    """
    if len(text) <= max_length:
        return text
    
    if max_length <= len(suffix):
        return suffix[:max_length]
    
    return text[:max_length - len(suffix)] + suffix


def format_percentage(value: float, precision: int = 1) -> str:
    """Format a float as a percentage string
    
    Args:
        value: Value between 0 and 1
        precision: Number of decimal places
        
    Returns:
        Formatted percentage string
    """
    percentage = value * 100
    return f"{percentage:.{precision}f}%"