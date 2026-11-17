#!/usr/bin/env python3
"""Create an account on a file host from inside BBDrop.

Page 1 asks for an email address. The host's adapter starts the sign-up; if the
host hands back a token at once the dialog is done, otherwise the host emails a
sign-in link and page 2 waits for the user to paste it. The adapter checks the
pasted link, and on success ``dialog.token`` holds the verified token.

The dialog knows nothing about any one host: the adapter says whether the
sign-up needs an email (``sign_up_check_email`` is page 2's text) and does the
work (``start_sign_up`` / ``finish_sign_up``).

Every call to the host runs on its own thread and comes back as
``(result, error)`` through a queued signal. Nothing is retried automatically.
"""

import threading
from typing import Any, Callable, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

# {host} is the host's display name
REPLACE_TOKEN = ("{host} already has a saved token. A new account replaces it, and galleries "
                 "uploaded with the old account can no longer be deleted or scanned from BBDrop. "
                 "Create a new account anyway?")

_PAGE_EMAIL = 0
_PAGE_LINK = 1


class HostSignUpDialog(QDialog):
    """Two-step sign-up. After ``exec()`` returns Accepted, ``token`` is the verified token."""

    # (result, error) from the worker thread; connected with a QueuedConnection
    _call_finished = pyqtSignal(object, object)

    def __init__(self, parent, host_id: str, adapter: Any,
                 client_factory: Callable[[], Any], host_name: Optional[str] = None):
        super().__init__(parent)
        self.host_id = host_id
        self.adapter = adapter
        self.client_factory = client_factory
        self.host_name = host_name or host_id.capitalize()
        self.token: Optional[str] = None
        self._email = ""
        self._stage = _PAGE_EMAIL
        self._busy = False
        self._closed = False

        self.setWindowTitle(f"Create {self.host_name} account")
        self.setModal(True)
        self.setMinimumWidth(460)

        self._call_finished.connect(self._on_call_finished, Qt.ConnectionType.QueuedConnection)

        layout = QVBoxLayout(self)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_email_page())
        self.pages.addWidget(self._build_link_page())
        layout.addWidget(self.pages)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

    # ------------------------------------------------------------------ pages

    def _build_email_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        intro = QLabel(f"Enter the email address for your new {self.host_name} account.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        row = QHBoxLayout()
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("Email address")
        self.email_edit.returnPressed.connect(self._on_create_clicked)
        row.addWidget(self.email_edit, 1)
        self.create_button = QPushButton("Create account")
        self.create_button.setDefault(True)
        self.create_button.clicked.connect(self._on_create_clicked)
        row.addWidget(self.create_button)
        layout.addLayout(row)
        return page

    def _build_link_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.check_label = QLabel()
        self.check_label.setWordWrap(True)
        self.check_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.check_label)

        row = QHBoxLayout()
        self.link_edit = QLineEdit()
        self.link_edit.setPlaceholderText("Paste the sign-in link here")
        self.link_edit.returnPressed.connect(self._on_done_clicked)
        row.addWidget(self.link_edit, 1)
        self.done_button = QPushButton("Done")
        self.done_button.setDefault(True)
        self.done_button.clicked.connect(self._on_done_clicked)
        row.addWidget(self.done_button)
        layout.addLayout(row)
        return page

    # ------------------------------------------------------------------ status

    def _set_status(self, text: str, error: bool = False) -> None:
        self.status_label.setText(text)
        # Theme-aware styling through the QSS class, like the other dialogs
        self.status_label.setProperty("class", "status-error" if error else "")
        style = self.status_label.style()
        style.unpolish(self.status_label)
        style.polish(self.status_label)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.create_button.setEnabled(not busy)
        self.done_button.setEnabled(not busy)
        self.email_edit.setEnabled(not busy)
        self.link_edit.setEnabled(not busy)
        if busy:
            self._set_status(f"Contacting {self.host_name}…")

    # ------------------------------------------------------------------ calls

    def _on_create_clicked(self) -> None:
        if self._busy:
            return
        self._email = self.email_edit.text().strip()
        self._stage = _PAGE_EMAIL
        self._start_call(lambda client: self.adapter.start_sign_up(client, self._email))

    def _on_done_clicked(self) -> None:
        if self._busy:
            return
        pasted = self.link_edit.text()
        self._stage = _PAGE_LINK
        self._start_call(lambda client: self.adapter.finish_sign_up(client, pasted))

    def _start_call(self, call: Callable[[Any], Optional[str]]) -> None:
        """Run ``call(client)`` on a thread; the answer arrives in _on_call_finished."""
        self._set_busy(True)

        def work() -> None:
            result: Optional[str] = None
            error: Optional[Exception] = None
            try:
                result = call(self.client_factory())
            except Exception as e:  # reported to the user, never lost
                error = e
            try:
                self._call_finished.emit(result, error)
            except RuntimeError:
                pass  # the dialog was deleted while the call ran

        threading.Thread(target=work, name=f"{self.host_id}-sign-up", daemon=True).start()

    def _on_call_finished(self, result: Optional[str], error: Optional[Exception]) -> None:
        if self._closed:
            return
        self._set_busy(False)
        if error is not None:
            if isinstance(error, ValueError):  # includes the host's own error classes
                text = str(error)
            else:
                text = f"Couldn't contact {self.host_name}: {error}"
            self._set_status(text, error=True)
            return

        self._set_status("")
        if result:
            self.token = result
            self.accept()
        elif self._stage == _PAGE_EMAIL:
            self.check_label.setText(self.adapter.sign_up_check_email.format(email=self._email))
            self.pages.setCurrentIndex(_PAGE_LINK)
            self.link_edit.setFocus()
        else:
            # A finish that returns no token is a host bug; never accept without one
            self._set_status(f"{self.host_name} gave no token — try again", error=True)

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)
