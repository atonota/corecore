# SPDX-License-Identifier: MIT
"""Settings of the account API.

The API reaches the identity server (Keycloak) only on the inner network. It uses its own narrow
service client. A public address or a shared client is refused when the service starts.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEVICE_TYPES = frozenset({"web", "mobile", "desktop"})
# Loopback and the private ranges (RFC 1918, RFC 4193). Documentation ranges are not inner networks.
_INTERNAL_NETWORKS = tuple(
    ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
# Host name endings that only resolve on the inner network.
_INTERNAL_SUFFIXES = (".internal", ".local", ".localhost")
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# Clients that already exist for other work. The account API must not borrow one of them.
_SHARED_CLIENTS = frozenset({"identity-sync", "admin-cli", "realm-management", "account", "account-console", "broker"})


class ConfigError(ValueError):
    """A setting is missing or unsafe."""


def is_internal_url(url: str) -> bool:
    """True when the URL points to a loopback or private address, or to an inner-network host name."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or parts.username or parts.password:
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return address.is_loopback or any(address in network for network in _INTERNAL_NETWORKS)
    if host == "localhost":
        return True
    if "." not in host:
        return bool(_LABEL.fullmatch(host))
    return host.endswith(_INTERNAL_SUFFIXES) and all(_LABEL.fullmatch(label) for label in host.split("."))


def _required(env: Mapping[str, str], name: str) -> str:
    setting = env.get(name, "").strip()
    if not setting:
        raise ConfigError(f"{name} is required")
    return setting


def _device_types(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for part in filter(None, (pair.strip() for pair in raw.split(","))):
        client, _, kind = part.partition("=")
        if not client.strip() or kind.strip() not in DEVICE_TYPES:
            raise ConfigError("ACCOUNT_API_DEVICE_TYPES takes client=web|mobile|desktop pairs")
        mapping[client.strip()] = kind.strip()
    return mapping


@dataclass(frozen=True)
class Settings:
    issuer: str
    jwks_url: str
    audience: str
    panel_azp: frozenset[str]
    keycloak_url: str
    realm: str
    client_id: str
    client_secret: str = field(repr=False)
    device_types: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not is_internal_url(self.keycloak_url):
            raise ConfigError("the identity server must be reached on the inner network")
        if not self.panel_azp:
            raise ConfigError("at least one panel client is required")
        client = self.client_id
        if client in self.panel_azp or client in _SHARED_CLIENTS or client.startswith("site-"):
            raise ConfigError("the account API needs its own narrow service client")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        keycloak_url = _required(env, "ACCOUNT_API_KEYCLOAK_URL").rstrip("/")
        realm = _required(env, "ACCOUNT_API_REALM")
        panels = frozenset(filter(None, (name.strip() for name in _required(env, "ACCOUNT_API_PANEL_CLIENTS").split(","))))
        return cls(
            issuer=_required(env, "ACCOUNT_API_ISSUER"),
            # The signing keys are read on the inner network too.
            jwks_url=f"{keycloak_url}/realms/{realm}/protocol/openid-connect/certs",
            audience=_required(env, "ACCOUNT_API_AUDIENCE"),
            panel_azp=panels,
            keycloak_url=keycloak_url,
            realm=realm,
            client_id=_required(env, "ACCOUNT_API_CLIENT_ID"),
            client_secret=_required(env, "ACCOUNT_API_CLIENT_SECRET"),
            device_types=_device_types(env.get("ACCOUNT_API_DEVICE_TYPES", "")),
        )
