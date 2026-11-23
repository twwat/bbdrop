"""Pure data and formatters for the worker status table.

Kept separate from worker_status_widget.py so unit tests can exercise the
formatting logic without importing the heavy Qt widget module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication


def _is_dark_palette() -> bool:
    app = QApplication.instance()
    if app is None:
        return False
    return app.palette().color(QPalette.ColorRole.Window).lightness() < 128


@dataclass
class WorkerStatus:
    """Data structure for worker status information."""
    worker_id: str
    worker_type: str  # 'imagehost' or 'filehost'
    hostname: str
    display_name: str
    host_id: Optional[str] = None  # Canonical host identifier for config/logo/dedup lookups
    speed_bps: float = 0.0
    status: str = "idle"  # idle, uploading, paused, error
    gallery_id: Optional[int] = None
    progress_bytes: int = 0
    total_bytes: int = 0
    error_message: Optional[str] = None
    last_update: float = 0.0
    files_remaining: int = 0
    bytes_remaining: int = 0
    storage_used_bytes: int = 0
    storage_total_bytes: int = 0


def format_status_speed_cell(
    worker: WorkerStatus,
) -> tuple[str, "QColor | None", str, bool, bool]:
    """Format the combined status/speed cell for one worker.

    Returns:
        (text, color, tooltip, italic, bold) — color is None when the
        caller should fall back to the default text colour. italic=True
        means the caller should set an italic font (used for disabled
        workers); bold=True a bold font (active transfer speed).
    """
    status = worker.status or "idle"
    speed_bps = worker.speed_bps or 0.0

    base_status = status
    detail = ""
    if ":" in status:
        base_status, _, detail = status.partition(":")

    text = base_status.capitalize()
    tooltip = f"Status: {text}"
    color: QColor | None = None
    italic = False
    bold = False

    if base_status == "uploading":
        color = QColor("#66BB6A") if _is_dark_palette() else QColor("darkgreen")
        if speed_bps > 0:
            # A live transfer rate already says "uploading" — show just the
            # speed, bolded, so it reads at a glance and fits the column.
            speed_text = _format_speed_value(speed_bps)
            text = speed_text
            bold = True
            tooltip = f"Status: Uploading\nCurrent Speed: {speed_text}"
    elif base_status == "retry_pending":
        color = QColor("#DAA520")
        if detail:
            text = f"Retrying in {detail}s"
            tooltip = f"Retry pending - will retry in {detail} seconds"
        else:
            text = "Retrying..."
            tooltip = "Retry pending"
    elif base_status in ("failed", "error"):
        color = QColor("#FF6B6B")
        text = "Failed"
        if detail:
            tooltip = f"Failed: {detail}"
        elif worker.error_message:
            tooltip = f"Failed: {worker.error_message}"
        else:
            tooltip = "Upload failed"
    elif base_status == "network_error":
        color = QColor("#DAA520")
        text = "Network Error"
        if detail:
            tooltip = f"Network Error: {detail}"
        else:
            tooltip = "Network error occurred"
    elif base_status == "paused":
        color = QColor("#B8860B")
    elif base_status == "waiting_md5":
        color = QColor("#5C8FBF") if _is_dark_palette() else QColor("#3A6F9F")
        text = "Waiting for MD5..."
        tooltip = "Waiting for sibling host MD5 before dedup upload"
    elif base_status == "creating_from_hash":
        color = QColor("#5C8FBF") if _is_dark_palette() else QColor("#3A6F9F")
        text = "Creating from MD5..."
        tooltip = "Sending createFileByHash to create file without upload"
    elif base_status == "hash_created":
        color = QColor("#66BB6A") if _is_dark_palette() else QColor("darkgreen")
        text = "File created without upload"
        tooltip = "File created via hash dedup — no bytes transferred"
    elif base_status == "solving_captcha":
        text = "Solving captcha"
        tooltip = "Solving the host's login captcha before signing in"
    elif base_status == "disabled":
        italic = True

    return text, color, tooltip, italic, bold


# Intentionally independent of WorkerStatusWidget._format_speed so this
# module stays pure and importable without the Qt widget module.
def _format_speed_value(speed_bps: float) -> str:
    """Format a bytes/sec value as 'N.NN M/s' (zero/None → '— M/s')."""
    if speed_bps is None or speed_bps <= 0:
        return "— M/s"
    return f"{speed_bps / (1024.0 * 1024.0):.2f} M/s"
