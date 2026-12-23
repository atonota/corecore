"""Loads the configuration file and validates the authority limits.

The configuration is written by a human; MCP tools cannot change it. Sections are optional:
without `press` the Press tools, and without `workspace` the app tools, return `not_configured`.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from urllib.parse import urlsplit

from . import credentials as _credentials
from .errors import ConfigError

PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONTRACTS_DIR = os.path.join(PACKAGE_ROOT, "contracts")
DEFAULT_STATE_DIR = "~/.local/state/press-ai"
_TEAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._@-]{0,139}")
IDENTITIES = ("own_user", "service_account", "delegated")
_TOP_KEYS = {"press", "workspace", "approval", "references", "contracts_dir"}


def _repo_root() -> str:
    """Repository root that contains the package (tools/press-ai → two directories up); the package itself if not a repository.

    Secrets and approval state cannot be written under this root. The root is accepted only with a repository marker,
    so that a broad parent directory (e.g. the home directory) is not wrongly treated as forbidden when the package is
    copied elsewhere."""
    candidate = os.path.dirname(os.path.dirname(PACKAGE_ROOT))
    if os.path.exists(os.path.join(candidate, ".git")):
        return candidate
    return PACKAGE_ROOT


def _inside(path: str, root: str) -> bool:
    try:
        real_root = os.path.realpath(root)
        return os.path.commonpath([os.path.realpath(path), real_root]) == real_root
    except ValueError:
        return False


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class PressConfig:
    def __init__(self, settings: dict):
        allowed = {"base_url", "principal", "identity", "team", "credentials", "timeout_seconds",
                   "enabled_mutations", "allow_insecure_loopback"}
        unknown = set(settings) - allowed
        if unknown:
            raise ConfigError("unknown press keys: " + ", ".join(sorted(unknown)))
        base = settings.get("base_url")
        if not isinstance(base, str):
            raise ConfigError("press.base_url is required")
        parts = urlsplit(base)
        insecure_ok = settings.get("allow_insecure_loopback") is True
        if parts.scheme == "http":
            if not (insecure_ok and parts.hostname and _loopback(parts.hostname)):
                raise ConfigError("press.base_url must use https (plain http only for loopback tests)")
        elif parts.scheme != "https":
            raise ConfigError("press.base_url must use https")
        if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
            raise ConfigError("press.base_url must be scheme://host[:port] without credentials or path")
        if not parts.hostname:
            raise ConfigError("press.base_url has no host")
        self.base_url = "{}://{}".format(parts.scheme, parts.netloc)
        self.host = parts.hostname
        principal = settings.get("principal")
        if principal not in ("team", "operator"):
            raise ConfigError("press.principal must be team or operator")
        self.principal = principal
        team = settings.get("team")
        if team is not None and (not isinstance(team, str) or not _TEAM.fullmatch(team)):
            raise ConfigError("press.team has an invalid format")
        if principal == "team" and not team:
            raise ConfigError("press.team is required for the team principal")
        self.team = team
        self.credentials_spec = _credentials.validate_spec(settings.get("credentials"))
        self.identity = self._identity(settings.get("identity", "own_user"), principal, self.credentials_spec)
        timeout = settings.get("timeout_seconds", 30)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 120:
            raise ConfigError("press.timeout_seconds must be between 1 and 120")
        self.timeout = float(timeout)
        enabled = settings.get("enabled_mutations", [])
        if not isinstance(enabled, list) or not all(isinstance(x, str) for x in enabled):
            raise ConfigError("press.enabled_mutations must be a list of operation ids")
        self.enabled_mutations = list(dict.fromkeys(enabled))
        if principal == "operator" and self.enabled_mutations and not team:
            # System User bypasses @protected; ownership preconditions only make sense relative to a team.
            raise ConfigError("press.team is required when the operator principal has enabled mutations")

    @staticmethod
    def _identity(identity, principal, spec) -> str:
        """Whose authority the agent uses (G-27, G-28; docs/handoff/ai-identity.md)."""
        if identity not in IDENTITIES:
            raise ConfigError("press.identity must be own_user, service_account or delegated")
        if identity == "service_account" and principal != "operator":
            raise ConfigError("The service account serves only the operator (operations) tools",
                              code="service_account_operations_only")
        if identity == "delegated" and principal != "team":
            raise ConfigError("A delegated user grant serves only the team (user) tools",
                              code="delegated_user_tools_only")
        if (identity == "delegated") != (spec["source"] == "delegated_grant"):
            raise ConfigError("press.identity delegated needs credentials source delegated_grant, and only it")
        return identity

    def summary(self) -> dict:
        return {"base_host": self.host, "principal": self.principal, "identity": self.identity, "team": self.team,
                "credentials_source": self.credentials_spec["source"], "timeout_seconds": self.timeout,
                "enabled_mutations": self.enabled_mutations}


class WorkspaceConfig:
    def __init__(self, settings: dict):
        unknown = set(settings) - {"root", "allow_writes"}
        if unknown:
            raise ConfigError("unknown workspace keys: " + ", ".join(sorted(unknown)))
        root = settings.get("root")
        if not isinstance(root, str):
            raise ConfigError("workspace.root is required")
        root = os.path.expanduser(root)
        if not os.path.isabs(root) or not os.path.isdir(root) or os.path.islink(root):
            raise ConfigError("workspace.root must be an existing absolute directory (not a symlink)")
        real = os.path.realpath(root)
        home = os.path.realpath(os.path.expanduser("~"))
        if real in ("/", home) or os.path.dirname(real) == real:
            raise ConfigError("workspace.root is too broad; point it at a bench apps directory or one app")
        self.root = real
        self.allow_writes = settings.get("allow_writes", False) is True

    def summary(self) -> dict:
        return {"root": self.root, "allow_writes": self.allow_writes}


class ApprovalConfig:
    def __init__(self, settings: dict, forbidden_roots):
        unknown = set(settings) - {"state_dir", "approver_uid", "approval_ttl_seconds", "proposal_ttl_seconds"}
        if unknown:
            raise ConfigError("unknown approval keys: " + ", ".join(sorted(unknown)))
        state = os.path.expanduser(settings.get("state_dir", DEFAULT_STATE_DIR))
        if not os.path.isabs(state):
            raise ConfigError("approval.state_dir must be absolute")
        for root in forbidden_roots:
            if root and _inside(state, root):
                raise ConfigError("approval.state_dir must live outside the repository and workspace")
        self.state_dir = state
        if settings.get("approver_uid") is not None:
            # Approval from a separate OS account is not implemented or tested in this version. A half boundary is not offered.
            raise ConfigError("approval.approver_uid is not supported: approvals run as the same OS user as the "
                              "server (a speed bump, not a security boundary)")
        self.approval_ttl = self._ttl(settings, "approval_ttl_seconds", 900)
        self.proposal_ttl = self._ttl(settings, "proposal_ttl_seconds", 3600)

    @staticmethod
    def _ttl(settings, key, default):
        ttl_seconds = settings.get(key, default)
        if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not 60 <= ttl_seconds <= 86400:
            raise ConfigError("approval." + key + " must be between 60 and 86400 seconds")
        return ttl_seconds

    mode = "same_os_account"

    def summary(self) -> dict:
        limitation = ("Approval runs as the same OS user as this server. It stops the model from approving "
                      "through MCP, but any process with this user's shell can run the approve CLI or edit the "
                      "state directory. It is a speed bump, not an OS or cryptographic boundary. A separate "
                      "approver account is not supported.")
        return {"mode": self.mode, "state_dir": self.state_dir, "approval_ttl_seconds": self.approval_ttl,
                "proposal_ttl_seconds": self.proposal_ttl, "limitation": limitation}


class Config:
    def __init__(self, settings: dict, path: str | None = None):
        if not isinstance(settings, dict):
            raise ConfigError("configuration must be a JSON object")
        unknown = set(settings) - _TOP_KEYS
        if unknown:
            raise ConfigError("unknown configuration keys: " + ", ".join(sorted(unknown)))
        self.path = path
        self.press = PressConfig(settings["press"]) if settings.get("press") is not None else None
        self.workspace = WorkspaceConfig(settings["workspace"]) if settings.get("workspace") is not None else None
        self.forbidden_roots = [_repo_root()]
        if self.workspace:
            self.forbidden_roots.append(self.workspace.root)
        self.approval = ApprovalConfig(settings.get("approval") or {}, self.forbidden_roots)
        refs = settings.get("references") or {}
        if set(refs) - {"pressguide_sitemap"}:
            raise ConfigError("unknown references keys")
        sitemap = refs.get("pressguide_sitemap")
        if sitemap is not None:
            sitemap = os.path.expanduser(sitemap)
            if not os.path.isabs(sitemap):
                raise ConfigError("references.pressguide_sitemap must be absolute")
        self.sitemap_path = sitemap
        contracts = settings.get("contracts_dir")
        self.contracts_dir = os.path.expanduser(contracts) if contracts else DEFAULT_CONTRACTS_DIR

    @classmethod
    def load(cls, path: str) -> "Config":
        path = os.path.abspath(os.path.expanduser(path))
        try:
            with open(path, "rb") as handle:
                raw = handle.read(65537)
        except OSError as error:
            raise ConfigError("cannot read configuration: " + error.strerror) from None
        if len(raw) > 65536:
            raise ConfigError("configuration file is too large")
        try:
            settings = json.loads(raw)
        except ValueError:
            raise ConfigError("configuration is not valid JSON") from None
        return cls(settings, path)

    @classmethod
    def empty(cls) -> "Config":
        return cls({})
