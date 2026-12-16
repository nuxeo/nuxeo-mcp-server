#!/usr/bin/env python3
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
Nuxeo MCP Server implementation.

This server provides tools, resources, and prompt templates for interacting with
a Nuxeo Content Repository Server.
"""

import argparse
import logging
import os
import sys
from typing import Any, Dict, Optional, Type

from fastmcp import FastMCP
from nuxeo.client import Nuxeo
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

# Import authentication modules
from .config import (
    AuthMethod,
    AuthMode,
    MCPAuthConfig,
    NuxeoServerConfig,
    OAuth2Config,
    allowed_hosts_from_env,
    experimental_from_env,
    read_only_from_env,
    upload_dir_from_env,
)
from .file_access import FilePathPolicy
from .middleware import AuthenticationManager, HTTPHostOriginMiddleware
from .prompts import register_prompts
from .resources import register_resources

# Import the tools, resources, and templates modules
from .tools import register_tools

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("nuxeo_mcp")

# Seconds to wait for Nuxeo when checking the credentials at startup
STARTUP_CHECK_TIMEOUT = 10


class NuxeoMCPServer:
    """MCP Server for Nuxeo Content Repository."""

    def __init__(
        self,
        nuxeo_url: str = "http://localhost:8080/nuxeo",
        username: Optional[str] = None,
        password: Optional[str] = None,
        fastmcp_class: Optional[Type[FastMCP]] = None,
        use_oauth2: bool = False,
        auth_config: Optional[MCPAuthConfig] = None,
        auth_mode: AuthMode = AuthMode.LOCAL,
        open_browser: bool = True,
        file_path_policy: Optional[FilePathPolicy] = None,
        read_only: bool = False,
        experimental: bool = False,
    ):
        """
        Initialize the Nuxeo MCP Server.

        Args:
            nuxeo_url: URL of the Nuxeo server
            username: Nuxeo username (required for basic auth, no default)
            password: Nuxeo password (required for basic auth, no default)
            fastmcp_class: FastMCP class to use (for testing)
            use_oauth2: Whether to use OAuth2 authentication
            auth_config: Authentication configuration
            auth_mode: Whose identity the server uses when calling Nuxeo
            open_browser: For OAuth2, open the sign-in page in a browser; when
                False the URL is only printed, on stderr
            file_path_policy: Which local files the upload tools may read;
                None disables file_path
            read_only: Register only the read-only tools
            experimental: Expose the experimental features
        """
        self.nuxeo_url = nuxeo_url
        self.username = username
        self.password = password
        self.use_oauth2 = use_oauth2
        self.auth_mode = auth_mode
        self.file_path_policy = file_path_policy or FilePathPolicy()
        self.read_only = read_only
        self.experimental = experimental
        self.auth_manager = AuthenticationManager()
        self.nuxeo = None

        # For basic auth, use simple direct connection (temporary fix)
        if not use_oauth2:
            # Never fall back to a default identity: a misconfigured deployment
            # must fail here rather than run as an administrator.
            if not username or not password:
                raise ValueError(
                    "Basic authentication requires NUXEO_USERNAME and "
                    "NUXEO_PASSWORD; there is no default identity"
                )
            logger.info(f"Using basic auth with URL: {nuxeo_url}, username: {username}")
            # Direct basic auth connection
            self.nuxeo = Nuxeo(
                host=nuxeo_url,
                auth=(username, password),
            )
            # Test the connection. Nuxeo refusing the credentials stops the
            # server, as no restart can fix them; a Nuxeo that cannot be
            # reached does not, as it may still be starting.
            status = None
            try:
                # Use requests directly for the auth test
                import requests

                test_response = requests.get(
                    f"{nuxeo_url}/api/v1/me",
                    auth=(username, password),
                    timeout=STARTUP_CHECK_TIMEOUT,
                )
                status = test_response.status_code
                if status == 200:
                    user_data = test_response.json()
                    logger.info(
                        f"Successfully authenticated as: {user_data.get('id', 'unknown')}"
                    )
                elif status not in (401, 403):
                    logger.error(f"Authentication failed with status: {status}")
            except Exception as e:
                logger.error(f"Failed to verify authentication: {e}")
            if status in (401, 403):
                raise ValueError(
                    f"Nuxeo rejected the credentials for user {username} "
                    f"(HTTP {status})"
                )
        else:
            # Setup OAuth2 authentication
            if auth_config:
                self.auth_config = auth_config
            else:
                # Create config from environment or parameters
                self.auth_config = MCPAuthConfig.load(auth_method=AuthMethod.OAUTH2)

            # Get server configuration; only an OAuth2 one will do here, or
            # the server would run as another identity while reporting oauth2
            server_config = self.auth_config.get_server_config()
            if not server_config or server_config.auth_method != AuthMethod.OAUTH2:
                # Create OAuth2 server config
                oauth2_config = OAuth2Config.from_env()
                if not oauth2_config:
                    raise ValueError(
                        "OAuth2 configuration required when use_oauth2=True"
                    )
                server_config = NuxeoServerConfig(
                    url=nuxeo_url,
                    auth_method=AuthMethod.OAUTH2,
                    oauth2_config=oauth2_config,
                )
                self.auth_config.add_server("default", server_config)

            # Setup authentication manager for OAuth2
            if not self.auth_manager.setup(server_config):
                logger.error("Failed to setup OAuth2 authentication")
                raise ValueError("OAuth2 setup failed")
            else:
                # Authenticate and get Nuxeo client
                if self.auth_manager.authenticate(open_browser=open_browser):
                    self.nuxeo = self.auth_manager.get_nuxeo_client()
                    # Report the signed-in user, as basic auth reports its own
                    self.username = self.auth_manager.get_username()
                else:
                    logger.warning("Initial OAuth2 authentication failed")
                    raise ValueError("OAuth2 authentication failed")

        # Initialize the MCP server
        FastMCPClass = fastmcp_class or FastMCP
        self.mcp = FastMCPClass(
            name="nuxeo-mcp-server",
        )

        # Add healthcheck with server configuration info
        server_info: Dict[str, Any] = {
            "nuxeo_url": self.nuxeo_url,
            "username": self.username,
            "auth_method": "oauth2" if use_oauth2 else "basic",
            "auth_mode": auth_mode.value,
            "file_path": self.file_path_policy.mode,
            "read_only": read_only,
            "experimental": experimental,
        }
        add_healthcheck(self.mcp, server_info)

        # Register tools and resources without authentication wrapper for basic auth
        # (The Nuxeo client already has the auth configured)
        register_tools(
            self.mcp,
            self.nuxeo,
            self.file_path_policy,
            read_only=read_only,
            experimental=experimental,
        )

        # Register MCP resources.
        register_resources(self.mcp, self.nuxeo)
        # Register MCP prompts.
        register_prompts(self.mcp, self.nuxeo)

    def run(self) -> None:
        """Run the MCP server."""
        self.mcp.run()


def add_healthcheck(mcp: Any, server_info: Optional[Dict[str, Any]] = None) -> None:
    """Add health check endpoint with server configuration info."""

    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(request: Request) -> JSONResponse:

        health_data: Dict[str, Any] = {
            "status": "OK",
            "server": "Nuxeo MCP Server",
        }

        # Add server configuration info if available
        if server_info:
            health_data.update(server_info)

        return JSONResponse(health_data)


def main() -> None:
    """Run the Nuxeo MCP server."""
    # Parse command-line arguments
    parser = argparse.ArgumentParser(description="Nuxeo MCP Server")
    parser.add_argument(
        "--http",
        action="store_true",
        help="Serve streamable HTTP at /mcp instead of stdio",
    )
    # The image has no shell to expand these, so the CLI reads them itself.
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="HTTP port (default: $MCP_PORT, or 8080)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=os.environ.get("MCP_HOST") or "0.0.0.0",
        help="HTTP host (default: $MCP_HOST, or 0.0.0.0)",
    )
    parser.add_argument(
        "--oauth2", action="store_true", help="Use OAuth2 authentication"
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Don't open browser for OAuth2 authentication",
    )
    args = parser.parse_args()
    # Read only in HTTP mode: Kubernetes sets MCP_PORT=tcp://... for a
    # service named mcp, which must not stop a stdio server, nor an explicit
    # --port. A different numeric --port is refused: the image's health
    # check probes MCP_PORT.
    env_port = os.environ.get("MCP_PORT", "").strip() if args.http else ""
    if env_port.isdecimal():
        if args.port is not None and args.port != int(env_port):
            parser.error(
                f"--port {args.port} conflicts with MCP_PORT={env_port}; "
                "set MCP_PORT to change the port"
            )
        args.port = int(env_port)
    elif env_port and args.port is None:
        parser.error(f"MCP_PORT: invalid port {env_port!r}")
    if args.port is None:
        args.port = 8080

    # SSE was removed: fail loudly rather than serve /mcp to SSE clients.
    mcp_mode = os.environ.get("MCP_MODE", "")
    if args.http and mcp_mode and mcp_mode != "http":
        logger.error(
            f"MCP_MODE={mcp_mode} is no longer supported: "
            "the server serves streamable HTTP at /mcp"
        )
        sys.exit(1)

    # Get configuration from environment variables. Credentials have no
    # default: basic auth refuses to start without them.
    nuxeo_url = os.environ.get("NUXEO_URL", "http://localhost:8080/nuxeo")
    username = os.environ.get("NUXEO_USERNAME")
    password = os.environ.get("NUXEO_PASSWORD")
    # Empty counts as unset, as for NUXEO_MCP_AUTH_MODE: a templated
    # "NUXEO_AUTH_METHOD=" means the default, not an unknown method.
    auth_method = os.environ.get("NUXEO_AUTH_METHOD", "").strip().lower() or "basic"

    if auth_method not in ("basic", "oauth2"):
        logger.error(
            f"Unsupported NUXEO_AUTH_METHOD {auth_method!r}; supported: basic, oauth2"
        )
        sys.exit(1)
    try:
        auth_mode = AuthMode.from_env()
        upload_dir = upload_dir_from_env()
        read_only = read_only_from_env()
        experimental = experimental_from_env()
        allowed_hosts = allowed_hosts_from_env() if args.http else []
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)

    # Check if OAuth2 should be used
    use_oauth2 = args.oauth2 or auth_method == "oauth2"
    mode_source = (
        "NUXEO_MCP_AUTH_MODE"
        if os.environ.get("NUXEO_MCP_AUTH_MODE", "").strip()
        else "default"
    )

    logger.info("Starting Nuxeo MCP Server")
    logger.info(f"  NUXEO_URL from env: {os.environ.get('NUXEO_URL', 'NOT SET')}")
    logger.info(f"  Using URL: {nuxeo_url}")
    logger.info(f"  Auth method: {'oauth2' if use_oauth2 else 'basic'}")
    logger.info(
        f"  Auth mode: {auth_mode.value} ({mode_source}); every caller acts as "
        "the same Nuxeo identity"
    )
    file_path_policy = FilePathPolicy.for_transport(upload_dir, stdio=not args.http)
    file_path_logs = {
        "upload_dir": f"only inside {upload_dir}",
        "any": "any local file (stdio)",
        "disabled": "disabled (HTTP without NUXEO_MCP_UPLOAD_DIR)",
    }
    logger.info(f"  file_path uploads: {file_path_logs[file_path_policy.mode]}")
    logger.info(
        "  Read-only: "
        + (
            "yes; write tools are not registered"
            if read_only
            else "no; write tools are registered"
        )
    )
    logger.info(
        "  Experimental: "
        + (
            "yes; semantic search mode is exposed"
            if experimental
            else "no; experimental features are hidden"
        )
    )

    # Create the server
    try:
        server = NuxeoMCPServer(
            nuxeo_url=nuxeo_url,
            username=username,
            password=password,
            use_oauth2=use_oauth2,
            auth_mode=auth_mode,
            file_path_policy=file_path_policy,
            read_only=read_only,
            experimental=experimental,
            # The OAuth2 sign-in runs while the server is created, so the flag
            # has to reach it here, not after.
            open_browser=not args.no_browser,
        )
    except Exception as e:
        logger.error(f"Failed to create server: {e}")
        sys.exit(1)

    # Run the server in the appropriate mode
    if args.http:
        logger.info(f"Starting MCP server in HTTP mode on {args.host}:{args.port}")
        try:
            # Run the server with streamable-http transport
            server.mcp.run(
                transport="streamable-http",
                host=args.host,
                port=args.port,
                host_origin_protection=False,
                middleware=[
                    Middleware(
                        HTTPHostOriginMiddleware,
                        port=args.port,
                        allowed_hosts=allowed_hosts,
                    )
                ],
            )
        except Exception as e:
            logger.error(f"Error starting HTTP server: {e}")
            logger.error(
                "Please check the FastMCP documentation for HTTP mode instructions."
            )
            sys.exit(1)

    else:
        logger.info("Starting MCP server in stdio mode")
        server.run()


if __name__ == "__main__":
    main()
