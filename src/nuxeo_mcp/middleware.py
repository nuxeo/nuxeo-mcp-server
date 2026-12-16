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
Authentication and HTTP transport middleware for Nuxeo MCP.

Handles authentication, token refresh, and HTTP Host/Origin validation.
"""

import logging
from datetime import datetime
from typing import Any, Optional

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.status import HTTP_403_FORBIDDEN, HTTP_421_MISDIRECTED_REQUEST
from starlette.types import ASGIApp, Receive, Scope, Send

from .auth import BasicAuthHandler, OAuth2AuthHandler
from .config import AuthMethod

logger = logging.getLogger(__name__)


class HTTPHostOriginMiddleware:
    """Restrict HTTP authorities and origins, leaving health probes public."""

    def __init__(self, app: ASGIApp, port: int, allowed_hosts: list[str]) -> None:
        """Allow loopback on the listening port plus configured authorities."""
        self.app = app
        self.allowed_hosts = {
            f"{host}:{port}" for host in ("localhost", "127.0.0.1", "[::1]")
        } | set(allowed_hosts)
        self.allowed_origins = {
            f"{scheme}://{host}"
            for host in self.allowed_hosts
            for scheme in ("http", "https")
        }
        for authority in self.allowed_hosts:
            host, _, authority_port = authority.rpartition(":")
            if authority_port == "443":
                self.allowed_origins.add(f"https://{host}")
            elif authority_port == "80":
                self.allowed_origins.add(f"http://{host}")
        if port == 80:
            for host in ("localhost", "127.0.0.1", "[::1]"):
                self.allowed_hosts.add(host)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Reject untrusted headers before the MCP transport handles a request."""
        if scope["type"] == "http" and scope["path"] != "/health":
            headers = Headers(scope=scope)
            hosts = headers.getlist("host")
            origins = headers.getlist("origin")
            response = None
            if len(hosts) != 1 or hosts[0].lower() not in self.allowed_hosts:
                response = Response(
                    "Invalid Host header", status_code=HTTP_421_MISDIRECTED_REQUEST
                )
            elif origins and (
                len(origins) != 1 or origins[0].lower() not in self.allowed_origins
            ):
                response = Response(
                    "Invalid Origin header", status_code=HTTP_403_FORBIDDEN
                )
            if response is not None:
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class AuthMiddleware:
    """Middleware for handling authentication in MCP requests."""

    def __init__(self, auth_handler: Any):
        """
        Initialize authentication middleware.

        Args:
            auth_handler: OAuth2AuthHandler or BasicAuthHandler instance
        """
        self.auth_handler = auth_handler
        self._authenticated = False
        self._last_auth_check: Optional[datetime] = None

    def ensure_authenticated(self, open_browser: bool = True) -> bool:
        """
        Ensure the user is authenticated.

        Args:
            open_browser: For OAuth2, open the sign-in page in a browser

        Returns:
            True if authenticated, False otherwise
        """
        if self._authenticated and not self._should_recheck_auth():
            return True

        logger.info("Attempting authentication...")

        # Try to authenticate
        if self.auth_handler.authenticate(open_browser=open_browser):
            self._authenticated = True
            self._last_auth_check = datetime.now()
            return True

        # Authentication failed
        self._authenticated = False
        return False

    def _should_recheck_auth(self) -> bool:
        """
        Check if we should re-verify authentication.

        Returns:
            True if we should recheck, False otherwise
        """
        if not self._last_auth_check:
            return True

        # Re-check every 30 minutes
        elapsed = (datetime.now() - self._last_auth_check).total_seconds()
        return elapsed > 1800  # 30 minutes

    def get_nuxeo_client(self) -> Any:
        """
        Get authenticated Nuxeo client.

        Returns:
            Authenticated Nuxeo client or None
        """
        if self.ensure_authenticated():
            return self.auth_handler.get_nuxeo_client()
        return None

    def logout(self) -> None:
        """Logout and clear authentication state."""
        if hasattr(self.auth_handler, "logout"):
            self.auth_handler.logout()
        self._authenticated = False
        self._last_auth_check = None
        logger.info("Logged out successfully")


class AuthenticationManager:
    """Manages authentication for the MCP server."""

    def __init__(self) -> None:
        """Initialize authentication manager."""
        self.middleware: Optional[AuthMiddleware] = None
        self.auth_handler: Optional[Any] = None

    def setup(self, server_config: Any) -> bool:
        """
        Setup authentication based on server configuration.

        Args:
            server_config: NuxeoServerConfig instance

        Returns:
            True if setup successful, False otherwise
        """
        try:
            # Create appropriate auth handler
            if server_config.auth_method == AuthMethod.OAUTH2:
                self.auth_handler = OAuth2AuthHandler(server_config)
            elif server_config.auth_method == AuthMethod.BASIC:
                self.auth_handler = BasicAuthHandler(server_config)
            else:
                logger.error(f"Unsupported auth method: {server_config.auth_method}")
                return False

            # Create middleware
            self.middleware = AuthMiddleware(self.auth_handler)

            return True

        except Exception as e:
            logger.error(f"Failed to setup authentication: {e}")
            return False

    def authenticate(self, open_browser: bool = True) -> bool:
        """
        Perform authentication.

        Args:
            open_browser: For OAuth2, open the sign-in page in a browser

        Returns:
            True if authenticated, False otherwise
        """
        if not self.middleware:
            logger.error("Authentication not setup")
            return False

        return self.middleware.ensure_authenticated(open_browser=open_browser)

    def get_username(self) -> Optional[str]:
        """Return the Nuxeo user the handler authenticated as, if known."""
        return getattr(self.auth_handler, "username", None)

    def get_nuxeo_client(self) -> Any:
        """
        Get authenticated Nuxeo client.

        Returns:
            Nuxeo client or None
        """
        if not self.middleware:
            return None

        return self.middleware.get_nuxeo_client()
