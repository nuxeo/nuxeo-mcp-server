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
Configuration management for Nuxeo MCP authentication.

This module handles authentication configuration including OAuth2 settings,
credential management, and multiple Nuxeo instance support.
"""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from ipaddress import IPv6Address
from pathlib import Path
from typing import Any, Dict, Literal, Optional

logger = logging.getLogger(__name__)


class AuthMethod(Enum):
    """Supported authentication methods."""

    OAUTH2 = "oauth2"
    BASIC = "basic"
    JWT = "jwt"


class AuthMode(Enum):
    """Whose identity the server uses when it calls Nuxeo.

    ``local`` is the only mode: one Nuxeo identity, fixed at startup from the
    configured credentials, shared by every caller of the server whatever the
    transport.
    """

    LOCAL = "local"

    @classmethod
    def from_env(cls) -> "AuthMode":
        """Read NUXEO_MCP_AUTH_MODE, defaulting to ``local`` when unset."""
        value = os.environ.get("NUXEO_MCP_AUTH_MODE", "")
        try:
            return cls(value.strip().lower() or cls.LOCAL.value)
        except ValueError:
            supported = ", ".join(mode.value for mode in cls)
            raise ValueError(
                f"Unsupported NUXEO_MCP_AUTH_MODE {value!r}; supported: {supported}"
            ) from None


def upload_dir_from_env() -> Optional[str]:
    """Read NUXEO_MCP_UPLOAD_DIR as a real path, or None when unset.

    A folder that does not exist stops startup: a typo must not silently
    leave file_path disabled, or enabled anywhere over stdio.
    """
    value = os.environ.get("NUXEO_MCP_UPLOAD_DIR", "").strip()
    if not value:
        return None
    real = os.path.realpath(os.path.expanduser(value))
    if not os.path.isdir(real):
        raise ValueError(f"NUXEO_MCP_UPLOAD_DIR {value!r} is not a directory")
    return real


_TRUE = ("true", "1", "yes", "on")
_FALSE = ("false", "0", "no", "off", "")


def _flag_from_env(name: str) -> bool:
    """Read a true/false variable, False when unset; anything else raises."""
    value = os.environ.get(name, "")
    normalized = value.strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    raise ValueError(f"Unsupported {name} {value!r}; supported: true, false")


def read_only_from_env() -> bool:
    """Read NUXEO_MCP_READ_ONLY, defaulting to False when unset.

    An unrecognized value raises rather than defaulting: a typo must not
    silently expose the write tools.
    """
    return _flag_from_env("NUXEO_MCP_READ_ONLY")


def experimental_from_env() -> bool:
    """Read NUXEO_MCP_EXPERIMENTAL, defaulting to False when unset.

    Experimental features depend on Nuxeo features no release ships yet: off by
    default, agents never see them on servers that lack them.
    """
    return _flag_from_env("NUXEO_MCP_EXPERIMENTAL")


def allowed_hosts_from_env() -> list[str]:
    """Read extra HTTP host[:port] authorities from NUXEO_MCP_ALLOWED_HOSTS.

    Only literal hostnames, IPv4 and bracketed IPv6 are accepted, not URLs or
    wildcard patterns. An empty setting adds no hosts; empty list items fail.
    """
    value = os.environ.get("NUXEO_MCP_ALLOWED_HOSTS", "").strip()
    if not value:
        return []
    hosts = []
    for item in value.split(","):
        host = item.strip().lower()
        match = re.fullmatch(r"(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::([0-9]+))?", host)
        try:
            if match is None:
                raise ValueError
            name, port = match.groups()
            if name.startswith("["):
                IPv6Address(name[1:-1])
            elif len(name) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in name.split(".")
            ):
                raise ValueError
            if port is not None and not 1 <= int(port) <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError(
                f"Invalid NUXEO_MCP_ALLOWED_HOSTS entry {item!r}; "
                "expected host[:port] (bracket IPv6 addresses), no URLs or wildcards"
            ) from None
        hosts.append(host)
    return hosts


@dataclass
class OAuth2Config:
    """OAuth2 configuration settings."""

    client_id: str
    client_secret: str
    redirect_port: Optional[int] = None
    authorization_endpoint: Optional[str] = None
    token_endpoint: Optional[str] = None
    openid_configuration_url: Optional[str] = None
    scope: str = "openid profile email"

    @classmethod
    def from_env(cls) -> Optional["OAuth2Config"]:
        """Create OAuth2Config from environment variables."""
        client_id = os.environ.get("NUXEO_OAUTH_CLIENT_ID")
        client_secret = os.environ.get("NUXEO_OAUTH_CLIENT_SECRET")

        if not client_id or not client_secret:
            return None

        return cls(
            client_id=client_id,
            client_secret=client_secret,
            redirect_port=int(os.environ.get("NUXEO_OAUTH_REDIRECT_PORT", "0")),
            authorization_endpoint=os.environ.get("NUXEO_OAUTH_AUTH_ENDPOINT"),
            token_endpoint=os.environ.get("NUXEO_OAUTH_TOKEN_ENDPOINT"),
            openid_configuration_url=os.environ.get("NUXEO_OAUTH_OPENID_URL"),
            scope=os.environ.get("NUXEO_OAUTH_SCOPE", "openid profile email"),
        )


@dataclass
class NuxeoServerConfig:
    """Configuration for a Nuxeo server instance."""

    url: str
    auth_method: AuthMethod = AuthMethod.BASIC
    username: Optional[str] = None
    password: Optional[str] = None
    oauth2_config: Optional[OAuth2Config] = None
    jwt_secret: Optional[str] = None

    def __post_init__(self) -> None:
        """Validate configuration after initialization."""
        if self.auth_method == AuthMethod.OAUTH2 and not self.oauth2_config:
            raise ValueError("OAuth2 configuration required when auth_method is OAUTH2")
        if self.auth_method == AuthMethod.BASIC and (
            not self.username or not self.password
        ):
            raise ValueError("Username and password required when auth_method is BASIC")
        if self.auth_method == AuthMethod.JWT and not self.jwt_secret:
            raise ValueError("JWT secret required when auth_method is JWT")


@dataclass
class MCPAuthConfig:
    """Main authentication configuration for MCP server."""

    servers: Dict[str, NuxeoServerConfig] = field(default_factory=dict)
    default_server: Optional[str] = None
    enable_browser_auth: bool = True
    token_storage_backend: Literal["keyring", "encrypted_file"] = "keyring"
    config_file_path: Optional[Path] = None

    def __post_init__(self) -> None:
        """Set default config file path if not provided."""
        if not self.config_file_path:
            self.config_file_path = self._get_default_config_path()

    @staticmethod
    def _get_default_config_path() -> Path:
        """Get the default configuration file path based on the OS."""
        if os.name == "nt":  # Windows
            base_path = Path(
                os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")
            )
        elif os.name == "posix":
            if "Darwin" in os.uname().sysname:  # macOS
                base_path = Path.home() / "Library" / "Application Support"
            else:  # Linux
                base_path = Path(
                    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
                )
        else:
            base_path = Path.home() / ".config"

        # No mkdir here: loading must not touch the disk. save() creates the
        # directory when it actually writes the file.
        return base_path / "nuxeo-mcp" / "auth_config.json"

    def save(self) -> None:
        """Save configuration to file."""
        if not self.config_file_path:
            return

        servers: Dict[str, Dict[str, Any]] = {}
        for name, server in self.servers.items():
            oauth2 = asdict(server.oauth2_config) if server.oauth2_config else None
            # Never written to disk: passwords are not saved at all, secrets masked.
            if oauth2 and oauth2.get("client_secret"):
                oauth2["client_secret"] = "***"
            servers[name] = {
                "url": server.url,
                "auth_method": server.auth_method.value,
                "username": server.username,
                "oauth2_config": oauth2,
            }
        config_data = {
            "servers": servers,
            "default_server": self.default_server,
            "enable_browser_auth": self.enable_browser_auth,
            "token_storage_backend": self.token_storage_backend,
        }

        self.config_file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_file_path, "w") as f:
            json.dump(config_data, f, indent=2)

        logger.info(f"Configuration saved to {self.config_file_path}")

    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        auth_method: Optional[AuthMethod] = None,
    ) -> "MCPAuthConfig":
        """Load configuration from file and environment.

        ``auth_method`` overrides NUXEO_AUTH_METHOD for the default server.
        """
        config = cls()

        # Load from file if it exists
        file_path = config_path or config._get_default_config_path()
        if file_path.exists():
            try:
                with open(file_path, "r") as f:
                    data = json.load(f)

                config.default_server = data.get("default_server")
                config.enable_browser_auth = data.get("enable_browser_auth", True)
                config.token_storage_backend = data.get(
                    "token_storage_backend", "keyring"
                )

                # Load server configurations
                for name, server_data in data.get("servers", {}).items():
                    # Not auth_method: that is the caller's override, applied to
                    # the env-defined default server below.
                    server_auth_method = AuthMethod(
                        server_data.get("auth_method", "basic")
                    )
                    oauth2_config = None

                    if server_auth_method == AuthMethod.OAUTH2 and server_data.get(
                        "oauth2_config"
                    ):
                        oauth2_data = server_data["oauth2_config"]
                        # Try to get client_secret from environment if masked
                        if oauth2_data.get("client_secret") == "***":
                            oauth2_data["client_secret"] = os.environ.get(
                                f"NUXEO_OAUTH_CLIENT_SECRET_{name.upper()}",
                                os.environ.get("NUXEO_OAUTH_CLIENT_SECRET", ""),
                            )
                        oauth2_config = OAuth2Config(**oauth2_data)

                    config.servers[name] = NuxeoServerConfig(
                        url=server_data["url"],
                        auth_method=server_auth_method,
                        username=server_data.get("username"),
                        oauth2_config=oauth2_config,
                    )

            except Exception as e:
                logger.warning(f"Failed to load config from {file_path}: {e}")

        # Override with environment variables for default server
        config._load_env_config(auth_method)

        return config

    def _load_env_config(self, auth_method: Optional[AuthMethod] = None) -> None:
        """Load configuration from environment variables.

        An explicit ``auth_method`` wins over NUXEO_AUTH_METHOD, so that
        ``--oauth2`` means OAuth2 even when the variable is unset.
        """
        nuxeo_url = os.environ.get("NUXEO_URL")
        if not nuxeo_url:
            return

        if auth_method is None:
            auth_method_str = (
                os.environ.get("NUXEO_AUTH_METHOD", "").strip().lower() or "basic"
            )
            try:
                auth_method = AuthMethod(auth_method_str)
            except ValueError:
                logger.warning(
                    f"Invalid auth method: {auth_method_str}, falling back to basic"
                )
                auth_method = AuthMethod.BASIC

        oauth2_config = (
            OAuth2Config.from_env() if auth_method == AuthMethod.OAUTH2 else None
        )

        # Create or update the "default" server configuration
        self.servers["default"] = NuxeoServerConfig(
            url=nuxeo_url,
            auth_method=auth_method,
            username=os.environ.get("NUXEO_USERNAME"),
            password=os.environ.get("NUXEO_PASSWORD"),
            oauth2_config=oauth2_config,
            jwt_secret=os.environ.get("NUXEO_JWT_SECRET"),
        )

        if not self.default_server:
            self.default_server = "default"

    def get_server_config(
        self, server_name: Optional[str] = None
    ) -> Optional[NuxeoServerConfig]:
        """Get configuration for a specific server or the default."""
        name = server_name or self.default_server
        if not name:
            return None
        return self.servers.get(name)

    def add_server(self, name: str, config: NuxeoServerConfig) -> None:
        """Add or update a server configuration."""
        self.servers[name] = config
        if not self.default_server:
            self.default_server = name
