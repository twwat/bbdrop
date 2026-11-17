"""Tests for the service client factory: clients built outside upload workers."""

from unittest.mock import Mock, patch

import pytest

from src.core.engine import AtomicCounter
from src.core.file_host_config import HostConfig
from src.network.service_client import build_service_client, get_service_bandwidth_counter
from src.proxy.models import ProxyContext

pytestmark = pytest.mark.unit

# Names are patched where service_client looks them up (it imports them at
# module top), not at their source modules.
_NS = "src.network.service_client"


def _config(requires_auth=True):
    config = Mock(spec=HostConfig)
    config.requires_auth = requires_auth
    return config


@pytest.fixture
def env():
    """Patch every collaborator; yields a namespace of the mocks."""
    with patch(f"{_NS}.get_credential") as get_credential, \
         patch(f"{_NS}.decrypt_password") as decrypt_password, \
         patch(f"{_NS}.get_config_manager") as get_config_manager, \
         patch(f"{_NS}.ProxyResolver") as resolver_cls, \
         patch(f"{_NS}.FileHostClient", autospec=True) as client_cls:
        get_credential.return_value = "encrypted"
        decrypt_password.return_value = "api-key"
        config = _config()
        get_config_manager.return_value.get_host.return_value = config
        resolver_cls.return_value.resolve.return_value = Mock(name="proxy")
        yield Mock(
            get_credential=get_credential,
            decrypt_password=decrypt_password,
            get_config_manager=get_config_manager,
            resolver_cls=resolver_cls,
            client_cls=client_cls,
            config=config,
            proxy=resolver_cls.return_value.resolve.return_value,
        )


def test_builds_client_with_proxy_and_shared_counter(env):
    client = build_service_client("katfile")

    assert client is env.client_cls.return_value
    args, kwargs = env.client_cls.call_args
    assert args[0] is env.config
    assert args[1] is get_service_bandwidth_counter()
    assert kwargs["proxy"] is env.proxy
    assert kwargs["host_id"] == "katfile"
    assert kwargs["credentials"] == "api-key"
    env.get_credential.assert_called_once_with("file_host_katfile_credentials")
    env.decrypt_password.assert_called_once_with("encrypted")


def test_counter_is_one_process_wide_instance():
    assert isinstance(get_service_bandwidth_counter(), AtomicCounter)
    assert get_service_bandwidth_counter() is get_service_bandwidth_counter()


def test_resolve_file_host_proxy_uses_api_context(env):
    from src.network.service_client import resolve_file_host_proxy

    result = resolve_file_host_proxy("katfile")

    assert result is env.proxy
    env.resolver_cls.return_value.resolve.assert_called_once_with(
        ProxyContext(category="file_hosts", service_id="katfile", operation="api")
    )


def test_resolve_file_host_proxy_lets_failures_raise(env):
    from src.network.service_client import resolve_file_host_proxy

    env.resolver_cls.return_value.resolve.side_effect = RuntimeError("pool broken")

    with pytest.raises(RuntimeError, match="pool broken"):
        resolve_file_host_proxy("katfile")


def test_network_check_skip_reason_is_set_only_when_a_proxy_is_in_effect():
    from src.network.service_client import NETWORK_CHECK_SKIPPED, network_check_skip_reason

    with patch(f"{_NS}.resolve_file_host_proxy", return_value=Mock(name="proxy")):
        assert network_check_skip_reason("katfile") == NETWORK_CHECK_SKIPPED
    with patch(f"{_NS}.resolve_file_host_proxy", return_value=None):
        assert network_check_skip_reason("katfile") is None
    with patch(f"{_NS}.resolve_file_host_proxy", side_effect=RuntimeError("bad")):
        with pytest.raises(RuntimeError, match="bad"):
            network_check_skip_reason("katfile")


def test_proxy_context_names_the_host(env):
    build_service_client("katfile")

    env.resolver_cls.return_value.resolve.assert_called_once_with(
        ProxyContext(category="file_hosts", service_id="katfile", operation="api")
    )


def test_given_credentials_skip_the_keyring(env):
    build_service_client("katfile", credentials="given-key")

    env.get_credential.assert_not_called()
    env.decrypt_password.assert_not_called()
    assert env.client_cls.call_args.kwargs["credentials"] == "given-key"


def test_given_host_config_skips_the_config_manager(env):
    other = _config()

    build_service_client("katfile", host_config=other)

    env.get_config_manager.assert_not_called()
    assert env.client_cls.call_args.args[0] is other


def test_missing_credentials_raise(env):
    env.get_credential.return_value = None

    with pytest.raises(ValueError, match="No credentials available for katfile"):
        build_service_client("katfile")
    env.client_cls.assert_not_called()


def test_anonymous_host_builds_without_credentials(env):
    env.get_credential.return_value = None
    env.config.requires_auth = False

    build_service_client("katfile")

    assert env.client_cls.call_args.kwargs["credentials"] is None


def test_missing_config_raises(env):
    env.get_config_manager.return_value.get_host.return_value = None

    with pytest.raises(ValueError, match="No host config for katfile"):
        build_service_client("katfile")
    env.client_cls.assert_not_called()


def test_proxy_failure_raises_instead_of_going_direct(env):
    env.resolver_cls.return_value.resolve.side_effect = RuntimeError("proxy down")

    with pytest.raises(RuntimeError, match="proxy down"):
        build_service_client("katfile")
    env.client_cls.assert_not_called()


def test_given_log_callback_is_passed_through(env):
    callback = Mock()

    build_service_client("katfile", log_callback=callback)

    assert env.client_cls.call_args.kwargs["log_callback"] is callback


def test_default_log_callback_logs_to_file_hosts_category(env):
    build_service_client("katfile")
    callback = env.client_cls.call_args.kwargs["log_callback"]

    with patch(f"{_NS}.log") as log:
        callback("hello", "warning")

    log.assert_called_once_with("katfile: hello", level="warning", category="file_hosts")


# --- fetch_md5_for_host and the "no direct construction" guard ---------------

from pathlib import Path  # noqa: E402

from src.network.file_host_client import FileHostClient  # noqa: E402


def _md5_env(get_host_result):
    """Patch the config lookup used by fetch_md5_for_host."""
    manager = Mock()
    manager.get_host.return_value = get_host_result
    return patch("src.core.file_host_config.get_config_manager", return_value=manager)


def _md5_config():
    config = Mock(spec=HostConfig)
    config.upload_init_url = "https://k2s.example/api/v2/getUploadParams"
    return config


def test_fetch_md5_uses_service_client():
    client = Mock()
    client.auth_token = "KEY"
    with _md5_env(_md5_config()), \
         patch("src.network.service_client.build_service_client", return_value=client) as build, \
         patch("src.network.file_host_client._k2s_get_file_info",
               return_value={"md5": "abc"}) as get_info:
        result = FileHostClient.fetch_md5_for_host("keep2share", "file-1")

    assert result == "abc"
    build.assert_called_once_with("keep2share")
    args = get_info.call_args.args
    assert args[0] == "https://k2s.example/api/v2"
    assert args[1] == "KEY"
    assert args[2] == "file-1"


def test_fetch_md5_configures_curl_through_the_client():
    client = Mock()
    client.auth_token = "KEY"
    curl = Mock()
    captured = {}

    def fake_info(api_base, token, file_id, configure):
        configure(curl)
        captured["done"] = True
        return {"md5": "abc"}

    with _md5_env(_md5_config()), \
         patch("src.network.service_client.build_service_client", return_value=client), \
         patch("src.network.file_host_client._k2s_get_file_info", side_effect=fake_info):
        FileHostClient.fetch_md5_for_host("keep2share", "file-1")

    assert captured["done"]
    client._configure_ssl.assert_called_once_with(curl)
    client._configure_proxy.assert_called_once_with(curl)


def test_fetch_md5_without_credentials_returns_none():
    with _md5_env(_md5_config()), \
         patch("src.network.service_client.build_service_client",
               side_effect=ValueError("No credentials available for keep2share")), \
         patch("src.network.file_host_client._k2s_get_file_info") as get_info:
        assert FileHostClient.fetch_md5_for_host("keep2share", "file-1") is None

    get_info.assert_not_called()


def test_fetch_md5_proxy_failure_makes_no_request():
    with _md5_env(_md5_config()), \
         patch("src.network.service_client.build_service_client",
               side_effect=RuntimeError("proxy down")), \
         patch("src.network.file_host_client._k2s_get_file_info") as get_info:
        with pytest.raises(RuntimeError, match="proxy down"):
            FileHostClient.fetch_md5_for_host("keep2share", "file-1")

    get_info.assert_not_called()


def test_no_direct_file_host_client_construction_outside_workers():
    """Only the worker and the service client may construct a FileHostClient."""
    src_root = Path(__file__).resolve().parents[3] / "src"
    allowed = {
        Path("processing") / "file_host_workers.py",
        Path("network") / "service_client.py",
    }
    offenders = []
    for path in src_root.rglob("*.py"):
        rel = path.relative_to(src_root)
        if rel in allowed:
            continue
        if "FileHostClient(" in path.read_text(encoding="utf-8", errors="replace"):
            offenders.append(str(rel))

    assert offenders == []


def test_service_client_without_credentials():
    """require_credentials=False builds a real client with no key; the default still raises."""
    with patch(f"{_NS}.get_credential", return_value=None), \
         patch(f"{_NS}.ProxyResolver") as resolver_cls:
        resolver_cls.return_value.resolve.return_value = None
        client = build_service_client("gofile", require_credentials=False)
        assert client.auth_token is None
        with pytest.raises(ValueError):
            build_service_client("gofile")
