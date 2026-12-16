# (C) Copyright 2026 Hyland (https://hyland.com/) and others.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Unit tests for the Nuxeo MCP Server.

These tests verify the functionality of the MCP server using mocks,
without requiring a connection to a real Nuxeo server.
"""

import sys
import unittest.mock as mock
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest
import requests
from starlette.testclient import TestClient

from nuxeo_mcp.server import STARTUP_CHECK_TIMEOUT, NuxeoMCPServer
from tests.helpers import MockFastMCP


@pytest.fixture(autouse=True)
def _no_live_credential_check() -> Any:
    """Keep the startup credential check off the network.

    It calls the real /api/v1/me. Under --integration a Nuxeo listens on
    localhost:8080 and rejects these tests' placeholder credentials, which now
    stops the server. Tests that exercise the check patch requests.get
    themselves, which overrides this.
    """
    with mock.patch(
        "requests.get", side_effect=requests.ConnectionError("not under test")
    ):
        yield


@pytest.mark.unit
def test_mcp_server_initialization() -> None:
    """Test that the MCP server can be initialized."""
    # Mock the Nuxeo client to avoid actual connection
    with mock.patch("nuxeo_mcp.server.Nuxeo"):
        server = NuxeoMCPServer(
            nuxeo_url="http://localhost:8080/nuxeo",
            username="Administrator",
            password="Administrator",
            fastmcp_class=MockFastMCP,
        )

        # Check that the server was initialized correctly
        assert server.nuxeo_url == "http://localhost:8080/nuxeo"
        assert server.username == "Administrator"
        assert server.password == "Administrator"
        assert server.mcp is not None


@pytest.mark.unit
@pytest.mark.parametrize("status", [401, 403])
def test_rejected_credentials_stop_the_server(status) -> None:
    """Nuxeo refusing the credentials at startup stops the server."""
    with mock.patch("nuxeo_mcp.server.Nuxeo"), mock.patch("requests.get") as get:
        get.return_value.status_code = status
        with pytest.raises(
            ValueError, match="rejected the credentials for user jdoe"
        ) as e:
            NuxeoMCPServer(
                username="jdoe", password="s3cret-pw", fastmcp_class=MockFastMCP
            )

    assert f"HTTP {status}" in str(e.value)
    assert "s3cret-pw" not in str(e.value)
    assert get.call_args.kwargs["timeout"] == STARTUP_CHECK_TIMEOUT


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome",
    [requests.ConnectionError("refused"), requests.Timeout("too slow"), 503, 404],
)
def test_nuxeo_not_ready_does_not_stop_the_server(outcome) -> None:
    """A Nuxeo that cannot be reached, or is not ready yet, does not stop startup."""
    with mock.patch("nuxeo_mcp.server.Nuxeo"), mock.patch("requests.get") as get:
        if isinstance(outcome, int):
            get.return_value.status_code = outcome
        else:
            get.side_effect = outcome
        server = NuxeoMCPServer(
            username="jdoe", password="pass", fastmcp_class=MockFastMCP
        )

    assert server.mcp is not None


@pytest.mark.unit
def test_mcp_tools_registration() -> None:
    """Test that the MCP server registers tools correctly."""
    # Mock the Nuxeo client to avoid actual connection
    with mock.patch("nuxeo_mcp.server.Nuxeo"):
        server = NuxeoMCPServer(
            username="user", password="pass", fastmcp_class=MockFastMCP
        )

        # Get the list of tools
        tools = server.mcp.list_tools()

        # Check that the expected tools are registered
        tool_names = [tool.name for tool in tools]
        assert "nuxeo_get_repository_info" in tool_names


@pytest.mark.unit
def test_mcp_resources_registration() -> None:
    """Test that the MCP server registers resources correctly."""
    # Mock the Nuxeo client to avoid actual connection
    with mock.patch("nuxeo_mcp.server.Nuxeo"):
        server = NuxeoMCPServer(
            username="user", password="pass", fastmcp_class=MockFastMCP
        )

        # Get the list of resources
        resources = server.mcp.list_resources()

        # Check that the expected resources are registered
        resource_uris = [resource.uri for resource in resources]
        assert "nuxeo://info" in resource_uris


@pytest.mark.unit
@pytest.mark.parametrize("basic_credentials", [False, True])
def test_oauth2_flag_uses_oauth2_when_auth_method_unset(
    monkeypatch, tmp_path, basic_credentials
) -> None:
    """--oauth2 means OAuth2 even when NUXEO_AUTH_METHOD is unset."""
    from nuxeo_mcp.config import AuthMethod

    for name in ("NUXEO_AUTH_METHOD", "NUXEO_USERNAME", "NUXEO_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NUXEO_URL", "http://localhost:8080/nuxeo")
    monkeypatch.setenv("NUXEO_OAUTH_CLIENT_ID", "client")
    monkeypatch.setenv("NUXEO_OAUTH_CLIENT_SECRET", "secret")
    if basic_credentials:
        monkeypatch.setenv("NUXEO_USERNAME", "user")
        monkeypatch.setenv("NUXEO_PASSWORD", "pass")
    monkeypatch.setattr(
        "nuxeo_mcp.config.MCPAuthConfig._get_default_config_path",
        staticmethod(lambda: tmp_path / "auth_config.json"),
    )

    with patch("nuxeo_mcp.server.AuthenticationManager") as manager_class:
        manager = manager_class.return_value
        manager.setup.return_value = True
        manager.authenticate.return_value = True
        NuxeoMCPServer(use_oauth2=True, fastmcp_class=MockFastMCP)

    server_config = manager.setup.call_args.args[0]
    assert server_config.auth_method == AuthMethod.OAUTH2


@pytest.mark.unit
def test_oauth2_ignores_a_non_oauth2_default_server(monkeypatch, tmp_path) -> None:
    """A basic default server from a config file does not stand in for OAuth2."""
    from nuxeo_mcp.config import AuthMethod, MCPAuthConfig, NuxeoServerConfig

    monkeypatch.setenv("NUXEO_OAUTH_CLIENT_ID", "client")
    monkeypatch.setenv("NUXEO_OAUTH_CLIENT_SECRET", "secret")
    auth_config = MCPAuthConfig(config_file_path=tmp_path / "auth_config.json")
    auth_config.add_server(
        "default",
        NuxeoServerConfig(
            url="http://localhost:8080/nuxeo",
            auth_method=AuthMethod.BASIC,
            username="user",
            password="pass",
        ),
    )

    with patch("nuxeo_mcp.server.AuthenticationManager") as manager_class:
        manager = manager_class.return_value
        manager.setup.return_value = True
        manager.authenticate.return_value = True
        NuxeoMCPServer(
            use_oauth2=True, auth_config=auth_config, fastmcp_class=MockFastMCP
        )

    server_config = manager.setup.call_args.args[0]
    assert server_config.auth_method == AuthMethod.OAUTH2


@pytest.mark.unit
@pytest.mark.parametrize(
    "username,password",
    [(None, "s3cret-pw"), ("user", None), ("user", ""), ("", "s3cret-pw")],
)
def test_basic_auth_requires_explicit_credentials(username, password) -> None:
    """Basic auth refuses to start without both credentials, and never echoes them."""
    with mock.patch("nuxeo_mcp.server.Nuxeo") as nuxeo_class:
        with pytest.raises(ValueError, match="NUXEO_USERNAME and NUXEO_PASSWORD") as e:
            NuxeoMCPServer(
                username=username, password=password, fastmcp_class=MockFastMCP
            )

    assert "s3cret-pw" not in str(e.value)
    nuxeo_class.assert_not_called()


@pytest.mark.unit
def test_health_reports_auth_mode() -> None:
    """The /health endpoint stays public and reports the auth mode."""
    import asyncio
    import json

    with mock.patch("nuxeo_mcp.server.Nuxeo"):
        server = NuxeoMCPServer(
            username="user", password="pass", fastmcp_class=MockFastMCP
        )

    health = server.mcp.custom_routes[0]
    response = asyncio.run(health["func"](MagicMock()))
    body = json.loads(response.body)
    assert health["path"] == "/health"
    assert body["auth_mode"] == "local"
    assert body["auth_method"] == "basic"
    assert body["file_path"] == "disabled"
    assert body["read_only"] is False
    assert body["experimental"] is False


@pytest.mark.unit
def test_read_only_server_hides_write_tools_and_reports_it() -> None:
    """read_only reaches tool registration and /health."""
    import asyncio
    import json

    with mock.patch("nuxeo_mcp.server.Nuxeo"):
        server = NuxeoMCPServer(
            username="user",
            password="pass",
            fastmcp_class=MockFastMCP,
            read_only=True,
        )

    names = {t["name"] for t in server.mcp.tools}
    assert "nuxeo_get_document" in names
    assert "nuxeo_execute_operation" not in names
    assert "nuxeo_create_document" not in names
    health = server.mcp.custom_routes[0]
    body = json.loads(asyncio.run(health["func"](MagicMock())).body)
    assert body["read_only"] is True


@pytest.mark.unit
def test_experimental_server_reports_it() -> None:
    """experimental reaches /health."""
    import asyncio
    import json

    with mock.patch("nuxeo_mcp.server.Nuxeo"):
        server = NuxeoMCPServer(
            username="user",
            password="pass",
            fastmcp_class=MockFastMCP,
            experimental=True,
        )

    health = server.mcp.custom_routes[0]
    body = json.loads(asyncio.run(health["func"](MagicMock())).body)
    assert body["experimental"] is True


@pytest.mark.unit
def test_health_reports_the_oauth2_user() -> None:
    """Under OAuth2, /health names the user Nuxeo authenticated."""
    import asyncio
    import json

    from nuxeo_mcp.config import AuthMethod

    auth_config = MagicMock()
    auth_config.get_server_config.return_value.auth_method = AuthMethod.OAUTH2
    with patch("nuxeo_mcp.server.AuthenticationManager") as manager_class:
        manager = manager_class.return_value
        manager.setup.return_value = True
        manager.authenticate.return_value = True
        manager.get_username.return_value = "jdoe"
        server = NuxeoMCPServer(
            use_oauth2=True, auth_config=auth_config, fastmcp_class=MockFastMCP
        )

    health = server.mcp.custom_routes[0]
    body = json.loads(asyncio.run(health["func"](MagicMock())).body)
    assert body["username"] == "jdoe"
    assert body["auth_method"] == "oauth2"


def _prepare_main(monkeypatch, env: Dict[str, str]) -> None:
    """Give main() a clean environment and command line."""
    for name in (
        "NUXEO_URL",
        "NUXEO_USERNAME",
        "NUXEO_PASSWORD",
        "NUXEO_AUTH_METHOD",
        "NUXEO_MCP_AUTH_MODE",
        "NUXEO_MCP_UPLOAD_DIR",
        "NUXEO_MCP_READ_ONLY",
        "NUXEO_MCP_ALLOWED_HOSTS",
        "MCP_PORT",
        "MCP_HOST",
        "MCP_MODE",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp"])


@pytest.mark.unit
def test_main_refuses_to_start_without_credentials(monkeypatch, caplog) -> None:
    """With no credentials configured, main() exits instead of running as anyone."""
    from nuxeo_mcp.server import main

    _prepare_main(monkeypatch, {})
    caplog.set_level("INFO", logger="nuxeo_mcp")
    with mock.patch("nuxeo_mcp.server.Nuxeo") as nuxeo_class:
        with pytest.raises(SystemExit) as e:
            main()

    assert e.value.code == 1
    assert "NUXEO_USERNAME and NUXEO_PASSWORD" in caplog.text
    nuxeo_class.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "name,value,expected",
    [
        ("NUXEO_MCP_AUTH_MODE", "delegated", "supported: local"),
        ("NUXEO_AUTH_METHOD", "jwt", "supported: basic, oauth2"),
        ("NUXEO_MCP_UPLOAD_DIR", "/no/such/dir", "is not a directory"),
        ("NUXEO_MCP_READ_ONLY", "ture", "supported: true, false"),
    ],
)
def test_main_rejects_unsupported_settings(
    monkeypatch, caplog, name, value, expected
) -> None:
    """An unknown auth mode or auth method stops startup with a clear error."""
    from nuxeo_mcp.server import main

    _prepare_main(
        monkeypatch, {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass", name: value}
    )
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        with pytest.raises(SystemExit) as e:
            main()

    assert e.value.code == 1
    assert expected in caplog.text
    server_class.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "mode,source", [(None, "default"), ("LOCAL", "NUXEO_MCP_AUTH_MODE")]
)
def test_main_starts_in_local_mode_and_logs_it(
    monkeypatch, caplog, mode, source
) -> None:
    """main() runs in local mode by default, says so, and never logs the password."""
    from nuxeo_mcp.server import main

    env = {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "s3cret-pw"}
    if mode:
        env["NUXEO_MCP_AUTH_MODE"] = mode
    _prepare_main(monkeypatch, env)
    caplog.set_level("INFO", logger="nuxeo_mcp")
    with (
        mock.patch("nuxeo_mcp.server.Nuxeo"),
        mock.patch("requests.get"),
        mock.patch("nuxeo_mcp.server.FastMCP", MockFastMCP),
        mock.patch.object(NuxeoMCPServer, "run") as run,
    ):
        main()

    run.assert_called_once()
    assert f"Auth mode: local ({source})" in caplog.text
    assert "s3cret-pw" not in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", "  "])
def test_main_treats_an_empty_auth_method_as_basic(monkeypatch, caplog, value) -> None:
    """A templated NUXEO_AUTH_METHOD= means the default, as for the auth mode."""
    from nuxeo_mcp.server import main

    _prepare_main(
        monkeypatch,
        {
            "NUXEO_USERNAME": "user",
            "NUXEO_PASSWORD": "pass",
            "NUXEO_AUTH_METHOD": value,
        },
    )
    caplog.set_level("INFO", logger="nuxeo_mcp")
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()

    assert server_class.call_args.kwargs["use_oauth2"] is False
    assert "Auth method: basic" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize(
    "argv,upload_dir,mode",
    [
        ([], False, "any"),
        (["--http"], False, "disabled"),
        (["--http"], True, "upload_dir"),
        ([], True, "upload_dir"),
    ],
)
def test_main_sets_the_file_path_policy_from_the_transport(
    monkeypatch, caplog, tmp_path, argv, upload_dir, mode
) -> None:
    """file_path is open over stdio, off over HTTP, and confined by the folder."""
    from nuxeo_mcp.server import main

    env = {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass"}
    if upload_dir:
        env["NUXEO_MCP_UPLOAD_DIR"] = str(tmp_path)
    _prepare_main(monkeypatch, env)
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", *argv])
    caplog.set_level("INFO", logger="nuxeo_mcp")
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()

    assert server_class.call_args.kwargs["file_path_policy"].mode == mode
    assert "file_path uploads:" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("value,expected", [(None, False), ("true", True)])
def test_main_passes_read_only_and_logs_it(
    monkeypatch, caplog, value, expected
) -> None:
    """main() reads NUXEO_MCP_READ_ONLY, passes it on and logs it."""
    from nuxeo_mcp.server import main

    env = {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass"}
    if value:
        env["NUXEO_MCP_READ_ONLY"] = value
    _prepare_main(monkeypatch, env)
    caplog.set_level("INFO", logger="nuxeo_mcp")
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()

    assert server_class.call_args.kwargs["read_only"] is expected
    assert f"Read-only: {'yes' if expected else 'no'}" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize(
    "env,argv,host,port",
    [
        ({}, [], "0.0.0.0", 8080),
        ({"MCP_PORT": "8181", "MCP_HOST": "127.0.0.1"}, [], "127.0.0.1", 8181),
        ({"MCP_PORT": "", "MCP_HOST": ""}, [], "0.0.0.0", 8080),
        ({"MCP_PORT": " 8181 "}, [], "0.0.0.0", 8181),
        ({"MCP_PORT": "8181"}, ["--port", "8181", "--host", "::"], "::", 8181),
        ({}, ["--port", "9000"], "0.0.0.0", 9000),
        ({"MCP_PORT": "tcp://10.0.0.1:8181"}, ["--port", "9000"], "0.0.0.0", 9000),
    ],
)
def test_main_reads_the_http_address_from_the_environment(
    monkeypatch, env, argv, host, port
) -> None:
    """MCP_PORT and MCP_HOST set the HTTP address; the flags apply otherwise."""
    from nuxeo_mcp.server import main

    _prepare_main(monkeypatch, {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass"})
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http", *argv])
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()

    server_class.return_value.mcp.run.assert_called_once_with(
        transport="streamable-http",
        host=host,
        port=port,
        host_origin_protection=False,
        middleware=mock.ANY,
    )
    middleware = server_class.return_value.mcp.run.call_args.kwargs["middleware"][0]
    assert middleware.kwargs == {"port": port, "allowed_hosts": []}


@pytest.mark.unit
@pytest.mark.parametrize("value", ["tcp://10.0.0.1:8181", "\u00b2"])
def test_main_rejects_an_invalid_mcp_port(monkeypatch, capsys, value) -> None:
    """Over HTTP, a non-numeric MCP_PORT stops startup with a usage error."""
    from nuxeo_mcp.server import main

    _prepare_main(monkeypatch, {"MCP_PORT": value})
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http"])
    with pytest.raises(SystemExit) as e:
        main()

    assert e.value.code == 2
    assert "MCP_PORT" in capsys.readouterr().err


@pytest.mark.unit
def test_main_ignores_mcp_port_over_stdio(monkeypatch) -> None:
    """A Kubernetes service variable MCP_PORT=tcp://... does not stop stdio."""
    from nuxeo_mcp.server import main

    _prepare_main(
        monkeypatch,
        {
            "NUXEO_USERNAME": "user",
            "NUXEO_PASSWORD": "pass",
            "MCP_PORT": "tcp://10.0.0.1:8181",
        },
    )
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()

    server_class.return_value.run.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize("value", ["sse", "stdio"])
def test_main_rejects_a_removed_mcp_mode(monkeypatch, caplog, value) -> None:
    """MCP_MODE other than http fails loudly instead of serving /mcp to SSE clients."""
    from nuxeo_mcp.server import main

    _prepare_main(
        monkeypatch,
        {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass", "MCP_MODE": value},
    )
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http"])
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        with pytest.raises(SystemExit) as e:
            main()

    assert e.value.code == 1
    assert f"MCP_MODE={value} is no longer supported" in caplog.text
    server_class.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("value", ["http", ""])
def test_main_accepts_mcp_mode_http(monkeypatch, value) -> None:
    """MCP_MODE=http, or empty, is what the image serves: startup goes on."""
    from nuxeo_mcp.server import main

    _prepare_main(
        monkeypatch,
        {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass", "MCP_MODE": value},
    )
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http"])
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()

    server_class.return_value.mcp.run.assert_called_once()


@pytest.mark.unit
def test_main_rejects_a_port_conflicting_with_mcp_port(monkeypatch, capsys) -> None:
    """--port cannot differ from MCP_PORT, which the image's health check probes."""
    from nuxeo_mcp.server import main

    _prepare_main(monkeypatch, {"MCP_PORT": "8181"})
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http", "--port", "9000"])
    with pytest.raises(SystemExit) as e:
        main()

    assert e.value.code == 2
    assert "conflicts with MCP_PORT=8181" in capsys.readouterr().err


@pytest.fixture
def http_client(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Exercise the HTTP app built by the CLI without opening a socket."""
    from nuxeo_mcp.server import main

    def create(env: Dict[str, str]) -> TestClient:
        _prepare_main(
            monkeypatch,
            {"NUXEO_USERNAME": "user", "NUXEO_PASSWORD": "pass", **env},
        )
        port = env.get("MCP_PORT", "8181")
        monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http", "--port", port])
        apps = []

        async def serve(server: Any) -> None:
            apps.append(server.config.app)

        with (
            mock.patch("nuxeo_mcp.server.Nuxeo"),
            mock.patch("uvicorn.Server.serve", serve),
        ):
            main()
        return TestClient(apps[0], base_url=f"http://localhost:{port}")

    return create


@pytest.mark.parametrize(
    "host,origin,extra,status",
    [
        ("foreign.example:8181", None, "", 421),
        ("localhost:8181", "https://foreign.example", "", 403),
        ("localhost:8181", None, "", 200),
        ("127.0.0.1:8181", None, "", 200),
        ("[::1]:8181", None, "", 200),
        ("localhost:8181", "http://localhost:8181", "", 200),
        ("127.0.0.1:8181", "https://[::1]:8181", "", 200),
        ("localhost:9000", None, "", 421),
        ("localhost", None, "", 421),
        ("localhost:8181", "http://localhost:9000", "", 403),
        ("localhost:8181", "null", "", 403),
        ("localhost:8181", "", "", 403),
        ("mcp.example:8443", "https://mcp.example:8443", "mcp.example:8443", 200),
        ("mcp.example:8443", "http://mcp.example:8443", "mcp.example:8443", 200),
        ("mcp.example:443", "https://mcp.example", "mcp.example:443", 200),
        ("mcp.example:443", "http://mcp.example", "mcp.example:443", 403),
        ("mcp.example:80", "http://mcp.example", "mcp.example:80", 200),
        ("mcp.example:80", "https://mcp.example", "mcp.example:80", 403),
        ("mcp.example:8443", "https://mcp.example", "mcp.example:8443", 403),
        ("mcp.example:8080", "http://mcp.example", "mcp.example:8080", 403),
        ("mcp.example", "https://mcp.example", "mcp.example:443", 421),
        ("mcp.example", "http://mcp.example", "mcp.example:80", 421),
        ("[::1]:443", "https://[::1]", "[::1]:443", 200),
        ("[::1]:80", "http://[::1]", "[::1]:80", 200),
        ("mcp.example", "https://mcp.example", "mcp.example", 200),
        ("MCP.EXAMPLE", None, "mcp.example", 200),
        ("mcp.example:9000", None, "mcp.example:8443", 421),
        ("mcp.example:8443", "https://other.example", "mcp.example:8443", 403),
        ("foreign.example:8181", "https://foreign.example", "mcp.example", 421),
    ],
)
def test_http_host_and_origin(
    http_client: Any, host: str, origin: str | None, extra: str, status: int
) -> None:
    """Only allowed authorities and origins may initialize an MCP session."""
    headers = {
        "Host": host,
        "Accept": "application/json, text/event-stream",
    }
    if origin is not None:
        headers["Origin"] = origin
    with http_client({"NUXEO_MCP_ALLOWED_HOSTS": extra}) as client:
        response = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )
        assert response.status_code == status
        if status == 200:
            assert "serverInfo" in response.text
        else:
            assert "mcp-session-id" not in response.headers


def test_http_health_allows_probe_headers(http_client: Any) -> None:
    """Health probes work without a trusted authority or origin."""
    with http_client({}) as client:
        response = client.get(
            "/health",
            headers={"Host": "10.0.0.2:8181", "Origin": "https://other.example"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "OK"


@pytest.mark.parametrize("method", ["get", "delete", "options"])
def test_http_checks_headers_for_every_method(http_client: Any, method: str) -> None:
    """Header validation is not limited to session initialization."""
    with http_client({}) as client:
        response = getattr(client, method)(
            "/mcp", headers={"Host": "foreign.example:8181"}
        )
        assert response.status_code == 421
        response = getattr(client, method)(
            "/mcp", headers={"Origin": "https://foreign.example"}
        )
        assert response.status_code == 403


def test_http_rejects_repeated_headers(http_client: Any) -> None:
    """An ambiguous header list is not an allowed authority or origin."""
    with http_client({}) as client:
        response = client.get(
            "/mcp", headers=[("host", "localhost:8181"), ("host", "other.example")]
        )
        assert response.status_code == 421
        response = client.get(
            "/mcp",
            headers=[
                ("origin", "http://localhost:8181"),
                ("origin", "https://other.example"),
            ],
        )
        assert response.status_code == 403


def test_http_rejects_empty_host(http_client: Any) -> None:
    """An empty authority is not trusted."""
    with http_client({}) as client:
        response = client.get("/mcp", headers={"Host": ""})
        assert response.status_code == 421


def test_http_default_port(http_client: Any) -> None:
    """Port 80 permits its implicit HTTP authority, not a different origin port."""
    with http_client({"MCP_PORT": "80"}) as client:
        response = client.get(
            "/mcp", headers={"Host": "localhost", "Origin": "http://localhost"}
        )
        assert response.status_code == 400
        assert response.json()["error"]["message"] == "Bad Request: Missing session ID"
        response = client.get(
            "/mcp", headers={"Host": "localhost", "Origin": "https://localhost"}
        )
        assert response.status_code == 403


def test_main_rejects_invalid_allowed_hosts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An invalid HTTP allowlist stops startup before connecting to Nuxeo."""
    from nuxeo_mcp.server import main

    _prepare_main(monkeypatch, {"NUXEO_MCP_ALLOWED_HOSTS": "https://mcp.example"})
    monkeypatch.setattr(sys, "argv", ["nuxeo-mcp", "--http"])
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        with pytest.raises(SystemExit) as exc:
            main()
    assert exc.value.code == 1
    assert "NUXEO_MCP_ALLOWED_HOSTS" in caplog.text
    server_class.assert_not_called()


def test_main_ignores_allowed_hosts_over_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP-only configuration does not change stdio startup or run arguments."""
    from nuxeo_mcp.server import main

    _prepare_main(
        monkeypatch,
        {
            "NUXEO_MCP_ALLOWED_HOSTS": "not a host",
            "NUXEO_USERNAME": "user",
            "NUXEO_PASSWORD": "pass",
        },
    )
    with mock.patch("nuxeo_mcp.server.NuxeoMCPServer") as server_class:
        main()
    server_class.return_value.run.assert_called_once_with()
    server_class.return_value.mcp.run.assert_not_called()
