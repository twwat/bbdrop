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
