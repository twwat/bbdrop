"""HostSignUpDialog and the "Create account…" button of the file host settings."""

import threading
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QDialog, QMessageBox, QPushButton

from src.core.file_host_config import HostConfig
from src.gui.dialogs import file_host_config_dialog as config_module
from src.gui.dialogs.file_host_config_dialog import FileHostConfigDialog
from src.gui.dialogs.host_signup_dialog import REPLACE_TOKEN, HostSignUpDialog
from src.network.hosts.gofile import CHECK_EMAIL, GofileError

# Fixtures the file host settings tests already define
from tests.unit.gui.dialogs.test_file_host_config_dialog import (  # noqa: F401
    dialog_patches,
    mock_main_widgets,
    mock_qsettings,
    mock_worker,
    mock_worker_manager,
)

pytestmark = pytest.mark.unit

TOKEN = "tok_ABCdef0123456789xyz"
EMAIL = "me@example.com"


class FakeAdapter:
    """What the dialog needs from an adapter; scripted answers, calls recorded."""

    can_sign_up = True
    sign_up_check_email = "Check {email} for the link."

    def __init__(self, start=None, finish=TOKEN):
        self.start = start
        self.finish = finish
        self.calls = []
        self.threads = []

    def _answer(self, value):
        if isinstance(value, BaseException):
            raise value
        return value

    def start_sign_up(self, client, email):
        self.calls.append(("start", client, email))
        self.threads.append(threading.current_thread())
        return self._answer(self.start)

    def finish_sign_up(self, client, pasted):
        self.calls.append(("finish", client, pasted))
        self.threads.append(threading.current_thread())
        return self._answer(self.finish)


def _dialog(qtbot, adapter):
    client = object()
    dialog = HostSignUpDialog(None, "fakehost", adapter, lambda: client, host_name="FakeHost")
    qtbot.addWidget(dialog)
    dialog.client = client
    return dialog


def _wait_idle(qtbot, dialog):
    qtbot.waitUntil(lambda: dialog.create_button.isEnabled(), timeout=5000)


def test_dialog_goes_to_paste_page_then_accepts(qtbot):
    adapter = FakeAdapter(start=None, finish=TOKEN)
    dialog = _dialog(qtbot, adapter)
    assert dialog.pages.currentIndex() == 0

    dialog.email_edit.setText(f"  {EMAIL} ")
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    assert dialog.check_label.text() == f"Check {EMAIL} for the link."
    assert adapter.calls == [("start", dialog.client, EMAIL)]
    assert dialog.token is None

    dialog.link_edit.setText(f"https://gofile.io/login/{TOKEN}")
    dialog.done_button.click()
    qtbot.waitUntil(lambda: dialog.result() == QDialog.DialogCode.Accepted, timeout=5000)
    assert dialog.token == TOKEN
    assert adapter.calls[1] == ("finish", dialog.client, f"https://gofile.io/login/{TOKEN}")


def test_dialog_calls_run_off_the_gui_thread(qtbot):
    adapter = FakeAdapter(start=None)
    dialog = _dialog(qtbot, adapter)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    assert adapter.threads and adapter.threads[0] is not threading.main_thread()


def test_token_from_start_accepts_at_once(qtbot):
    adapter = FakeAdapter(start=TOKEN)
    dialog = _dialog(qtbot, adapter)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.result() == QDialog.DialogCode.Accepted, timeout=5000)
    assert dialog.token == TOKEN
    assert dialog.pages.currentIndex() == 0
    assert [c[0] for c in adapter.calls] == ["start"]


def test_dialog_shows_error_and_reenables(qtbot):
    adapter = FakeAdapter(start=ValueError("x"))
    dialog = _dialog(qtbot, adapter)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.status_label.text() == "x", timeout=5000)
    assert dialog.create_button.isEnabled()
    assert dialog.email_edit.isEnabled()
    assert dialog.status_label.property("class") == "status-error"
    assert dialog.pages.currentIndex() == 0
    assert dialog.token is None
    assert len(adapter.calls) == 1          # never retried by itself


def test_dialog_shows_a_host_error_message(qtbot):
    adapter = FakeAdapter(start=GofileError("Gofile is limiting requests"))
    dialog = _dialog(qtbot, adapter)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.status_label.text() == "Gofile is limiting requests",
                    timeout=5000)


def test_dialog_names_a_failure_that_is_not_the_hosts_message(qtbot):
    adapter = FakeAdapter(start=OSError("connection reset"))
    dialog = _dialog(qtbot, adapter)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: "connection reset" in dialog.status_label.text(), timeout=5000)
    assert dialog.status_label.text().startswith("Couldn't contact FakeHost")
    assert dialog.create_button.isEnabled()


def test_finish_error_stays_on_paste_page_and_allows_another_try(qtbot):
    adapter = FakeAdapter(start=None, finish=ValueError("bad link"))
    dialog = _dialog(qtbot, adapter)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    dialog.link_edit.setText("nonsense")
    dialog.done_button.click()
    qtbot.waitUntil(lambda: dialog.status_label.text() == "bad link", timeout=5000)
    assert dialog.pages.currentIndex() == 1
    assert dialog.done_button.isEnabled()
    adapter.finish = TOKEN
    dialog.done_button.click()
    qtbot.waitUntil(lambda: dialog.result() == QDialog.DialogCode.Accepted, timeout=5000)
    assert dialog.token == TOKEN


def test_buttons_are_disabled_and_status_says_contacting_while_a_call_runs(qtbot):
    release = threading.Event()

    class Slow(FakeAdapter):
        def start_sign_up(self, client, email):
            release.wait(5)
            return None

    dialog = _dialog(qtbot, Slow())
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    assert not dialog.create_button.isEnabled()
    assert not dialog.done_button.isEnabled()
    assert dialog.status_label.text() == "Contacting FakeHost…"
    release.set()
    qtbot.waitUntil(lambda: dialog.pages.currentIndex() == 1, timeout=5000)
    assert dialog.create_button.isEnabled() and dialog.done_button.isEnabled()
    assert dialog.status_label.text() == ""


def test_a_failing_client_factory_is_shown_not_lost(qtbot):
    def factory():
        raise ValueError("No host config for fakehost")

    dialog = HostSignUpDialog(None, "fakehost", FakeAdapter(), factory, host_name="FakeHost")
    qtbot.addWidget(dialog)
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    qtbot.waitUntil(lambda: dialog.status_label.text() == "No host config for fakehost",
                    timeout=5000)


def test_answer_after_cancel_is_ignored(qtbot):
    release = threading.Event()

    class Slow(FakeAdapter):
        def start_sign_up(self, client, email):
            release.wait(5)
            return TOKEN

    dialog = _dialog(qtbot, Slow())
    dialog.email_edit.setText(EMAIL)
    dialog.create_button.click()
    dialog.reject()
    release.set()
    qtbot.wait(200)
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert dialog.token is None


def test_dialog_text_uses_the_gofile_message():
    assert "{email}" in CHECK_EMAIL


# ---------------------------------------------------------------- settings dialog

def _config(name, auth_type="api_key"):
    config = Mock(spec=HostConfig)
    config.name = name
    config.requires_auth = True
    config.auth_type = auth_type
    config.user_info_url = None
    config.storage_left_path = None
    config.storage_regex = None
    config.referral_url = None
    config.inactivity_timeout = 300
    config.upload_timeout = None
    return config


def _settings(qtbot, host_id, name, worker_manager, main_widgets):
    dialog = FileHostConfigDialog(None, host_id, _config(name), main_widgets, worker_manager)
    qtbot.addWidget(dialog)
    return dialog


def _create_button(dialog):
    return next((b for b in dialog.findChildren(QPushButton) if b.text() == "Create account…"),
                None)


def test_config_dialog_shows_create_account_only_for_sign_up_hosts(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets):
    gofile = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    katfile = _settings(qtbot, "katfile", "Katfile", mock_worker_manager, mock_main_widgets)
    assert _create_button(gofile) is not None
    assert _create_button(katfile) is None


def test_create_account_asks_before_replacing_saved_token(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    dialog.saved_credentials = "old_token_value_0123456789"
    asked = []

    def question(parent, title, text, buttons=None, default=None):
        asked.append((text, default))
        return QMessageBox.StandardButton.No

    constructed = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    monkeypatch.setattr(config_module, "HostSignUpDialog",
                        lambda *a, **k: constructed.append(a) or Mock())
    _create_button(dialog).click()
    assert asked == [(REPLACE_TOKEN.format(host="Gofile"), QMessageBox.StandardButton.No)]
    assert constructed == []


def test_create_account_without_a_saved_token_does_not_ask(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    assert not dialog.saved_credentials
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: pytest.fail("asked with no saved token")))
    fake = Mock()
    fake.exec.return_value = QDialog.DialogCode.Rejected
    monkeypatch.setattr(config_module, "HostSignUpDialog", lambda *a, **k: fake)
    _create_button(dialog).click()
    fake.exec.assert_called_once()


def test_accepted_sign_up_fills_the_key_and_saves_it(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    fake = Mock()
    fake.exec.return_value = QDialog.DialogCode.Accepted
    fake.token = TOKEN
    built = []
    monkeypatch.setattr(config_module, "HostSignUpDialog",
                        lambda *a, **k: built.append((a, k)) or fake)
    saved = []
    monkeypatch.setattr(dialog, "_on_apply_clicked",
                        lambda: saved.append(dialog.creds_api_key_input.text()))
    _create_button(dialog).click()
    assert saved == [TOKEN]
    parent, host_id, adapter = built[0][0][:3]
    assert (parent, host_id) == (dialog, "gofile")
    assert adapter.can_sign_up is True


def test_sign_up_dialog_is_deleted_after_its_token_is_read(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    events = []

    class Fake:
        def exec(self):
            return QDialog.DialogCode.Accepted

        @property
        def token(self):
            events.append("token")
            return TOKEN

        def deleteLater(self):
            events.append("deleteLater")

    monkeypatch.setattr(config_module, "HostSignUpDialog", lambda *a, **k: Fake())
    monkeypatch.setattr(dialog, "_on_apply_clicked", lambda: None)
    _create_button(dialog).click()
    assert events and events[-1] == "deleteLater" and "token" in events


def test_cancelled_sign_up_dialog_is_deleted_too(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    fake = Mock()
    fake.exec.return_value = QDialog.DialogCode.Rejected
    monkeypatch.setattr(config_module, "HostSignUpDialog", lambda *a, **k: fake)
    _create_button(dialog).click()
    fake.deleteLater.assert_called_once()


def test_cancelled_sign_up_changes_nothing(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    fake = Mock()
    fake.exec.return_value = QDialog.DialogCode.Rejected
    fake.token = None
    monkeypatch.setattr(config_module, "HostSignUpDialog", lambda *a, **k: fake)
    saved = []
    monkeypatch.setattr(dialog, "_on_apply_clicked", lambda: saved.append(1))
    _create_button(dialog).click()
    assert saved == [] and dialog.creds_api_key_input.text() == ""


def test_sign_up_client_factory_ignores_the_saved_token(
        qtbot, dialog_patches, mock_worker_manager, mock_main_widgets, monkeypatch):
    dialog = _settings(qtbot, "gofile", "Gofile", mock_worker_manager, mock_main_widgets)
    fake = Mock()
    fake.exec.return_value = QDialog.DialogCode.Rejected
    built = []
    monkeypatch.setattr(config_module, "HostSignUpDialog",
                        lambda *a, **k: built.append(a) or fake)
    calls = []
    import src.network.service_client as service_client
    monkeypatch.setattr(service_client, "build_service_client",
                        lambda *a, **k: calls.append((a, k)) or "client")
    _create_button(dialog).click()
    factory = built[0][3]
    assert factory() == "client"
    args, kwargs = calls[0]
    assert args == ("gofile",)
    assert kwargs == {"credentials": "", "require_credentials": False}
