"""Base class for hosts whose jobs are done by Python code instead of JSON config.

A host with an adapter hands its upload, delete, account-info and
credential-test jobs to the adapter; FileHostClient does nothing else for it.
Hosts without an adapter keep running on their JSON config.

File-manager types are imported under TYPE_CHECKING only: importing
src.network.file_manager loads file_host_client, which imports this package.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient
    from src.network.file_manager.client import FileInfo, FileManagerClient


class NeedsPremium(ValueError):
    """The account's tier lacks the feature. ``str(e)`` is the user-facing
    text, for example "Needs Gofile Premium"."""


class FileHostAdapter(ABC):
    """Code that does a host's jobs for FileHostClient."""

    host_id: str = ""
    # URL the "network check" in the settings dialogs resolves and connects to.
    api_url: str = ""
    # The host's "my files" page.
    panel_url: str = ""
    has_user_info: bool = True
    can_delete: bool = True
    has_file_manager: bool = False
    has_inventory_scan: bool = False
    # Sign-up from the credentials dialog. Hosts that allow it set can_sign_up
    # and implement start_sign_up / finish_sign_up.
    can_sign_up: bool = False
    # Page-2 text of the sign-up dialog; {email} is replaced with the address.
    sign_up_check_email: str = ""

    @abstractmethod
    def upload(self, client: "FileHostClient", file_path: Path) -> Dict[str, Any]:
        """Upload a file. Returns the worker's dict:
        status, url, upload_id, file_id, raw_response."""

    @abstractmethod
    def delete(self, client: "FileHostClient", file_id: str) -> Dict[str, Any]:
        """Delete a file. Returns status, file_id, message, raw_response."""

    @abstractmethod
    def get_user_info(self, client: "FileHostClient") -> Dict[str, Any]:
        """Account info: storage_used, optional storage_total / storage_left,
        is_premium, tier, raw_response."""

    @abstractmethod
    def test_credentials(self, client: "FileHostClient") -> Dict[str, Any]:
        """Check the credentials: success, message, plus user_info or error."""

    def file_url(self, file_id: str) -> str:
        """The download link for a file id."""
        raise NotImplementedError(f"{self.host_id} cannot build a file link")

    def create_file_manager(self, client: "FileHostClient") -> Optional["FileManagerClient"]:
        """A file-manager client for this host, or None when it has none."""
        return None

    def get_inventory(self, client: "FileHostClient") -> Tuple[Dict[str, "FileInfo"], float]:
        """Every file on the account (by file id) and the age of that list in seconds."""
        raise NotImplementedError(f"{self.host_id} has no inventory scan")

    def on_credentials_saved(self) -> None:
        """Called after the user saves this host's credentials in the settings.
        Does nothing unless the host keeps state about its credentials."""

    def start_sign_up(self, client: "FileHostClient", email: str) -> Optional[str]:
        """Start a sign-up for ``email``. Returns a verified token when the
        host hands one back at once, or None when the user must finish from
        an email."""
        raise NotImplementedError(f"{self.host_id} has no sign-up")

    def finish_sign_up(self, client: "FileHostClient", pasted: str) -> str:
        """Finish a sign-up from what the user pasted. Returns a verified
        token, or raises ValueError with a user-facing message."""
        raise NotImplementedError(f"{self.host_id} has no sign-up")
