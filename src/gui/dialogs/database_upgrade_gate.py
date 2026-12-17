"""Start-up database upgrade.

Runs the one-time galleries upgrade before the main window is created, when
nothing else is using the database. A failure never stops BBDrop: the database
is left exactly as it was, the user gets one warning with the reason, and the
upgrade is tried again at the next start.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from PyQt6.QtWidgets import QMessageBox

from src.storage.database import _get_db_path, get_upgrade_problems
from src.storage.db_upgrade import UpgradeError, upgrade_galleries_autoincrement
from src.utils.logger import log


def _has_migration_problem(problems: List[str]) -> bool:
    """A migration step's problem (its text starts with "Migration"): its other steps may have run."""
    return any(p.startswith("Migration") for p in problems)


def _warn_upgrade_failed(problems: List[str], backup_path: Optional[Path]) -> None:
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("BBDrop – database upgrade")
    unchanged = "" if _has_migration_problem(problems) else " Nothing was changed."
    text = (f"Database upgrade didn't complete: {'; '.join(problems)}.{unchanged} "
            "BBDrop works as before and will try again next time it starts.")
    if backup_path:
        text += f"\nBackup: {backup_path}"
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()


def run_database_upgrade_gate(db_path: Optional[str] = None,
                              warn: Optional[Callable[[List[str], Optional[Path]], None]] = None,
                              splash=None) -> None:
    """Upgrade the database if needed; warn on failure. Never raises, never blocks start-up."""
    path = db_path or _get_db_path()
    failure: Optional[str] = None
    backup_path: Optional[Path] = None
    try:
        upgrade_galleries_autoincrement(path)
    except UpgradeError as e:
        failure = str(e)
        backup_path = e.backup_path
    except Exception as e:
        failure = str(e) or type(e).__name__

    try:
        earlier = get_upgrade_problems(path)
    except Exception:
        earlier = []
    # If the earlier CHECK fix failed, the AUTOINCREMENT upgrade only reports
    # that it was skipped; the earlier problem is the one worth showing.
    problems = list(earlier) if earlier else ([failure] if failure else [])
    if not problems:
        return

    unchanged = "" if _has_migration_problem(problems) else " (database unchanged)"
    for problem in problems:
        log(f"Database upgrade didn't complete{unchanged}: {problem}",
            level="error", category="database")
    if splash is not None:
        splash.hide()
    try:
        (warn or _warn_upgrade_failed)(problems, backup_path)
    except Exception as e:
        log(f"Couldn't show the database upgrade warning: {e}", level="error", category="database")
    finally:
        if splash is not None:
            splash.show()
