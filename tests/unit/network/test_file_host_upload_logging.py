"""Log line emitted by FileHostClient.upload_file before transfer."""

from unittest.mock import Mock

import pytest

from src.network.file_host_client import FileHostClient


def _bare_client(messages):
    """FileHostClient without __init__ — upload_file's logging path only needs
    _log_callback, config.upload_init_url and _with_token_retry."""
    client = FileHostClient.__new__(FileHostClient)
    client._log_callback = lambda msg, level: messages.append((msg, level))
    client.config = Mock(upload_init_url=None)
    client._with_token_retry = Mock(return_value={'status': 'success'})
    return client


@pytest.mark.unit
def test_client_no_longer_logs_the_uploading_line(tmp_path):
    """The worker writes the ↑ line (it knows the gallery); the client doesn't repeat it."""
    archive = tmp_path / "bbdrop_2328_Nubiles 2026-09-05 Nika One.zip"
    archive.write_bytes(b"x" * 5000)
    messages = []

    _bare_client(messages).upload_file(archive, md5_hash="abc123")

    assert not any("Uploading" in m for m, _ in messages)
