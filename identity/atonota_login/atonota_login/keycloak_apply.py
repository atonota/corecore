# SPDX-License-Identifier: MIT
"""Apply the platform registry to a running Keycloak through its Admin API (G-159).

Keycloak's realm import cannot open a platform only when its secret exists. This command does
that step and can run again:

- A platform whose secrets are all set opens and shows on the login page.
- A platform with a missing secret, or with ``"active": false``, is closed and hidden. Its stored
  secrets are cleared.
- Identity providers that are not in the registry stay as they are. Corporate providers of an
  organization are such providers. The command does not change them, but it checks them (G-160):
  ``trustEmail`` must be off, the broker flows must be the fixed ones, and the provider must require
  the ``email_verified`` claim. A provider without the claim needs a valid exception record from
  the exceptions file. Otherwise the command stops with an error. It does not close the provider.
- With a membership roles file, the command gives the ``enterprise-sso-required`` realm role to
  the users the file names (G-160). Users are found by their Keycloak user id only. The file may
  carry no other role. One realm serves every tenant site, so the file also names its source
  organisations by their Keycloak organisation id (AJA-391). The operator passes the expected
  organisation ids from the Press team; a file that names another organisation is refused. The
  command gives the role only to members of those organisations. It takes the role back only from
  holders who are members of those organisations and of no other organisation. A file without
  source organisations stops the command before any write.
- Nothing is deleted. No secret is printed.

By default only a local development Keycloak is accepted. A remote Keycloak needs https and an
explicit expected host, so the command cannot reach a wrong environment by mistake.
"""

from __future__ import annotations

import hashlib
import importlib.util
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

from atonota_login import platforms
from atonota_login.platforms import Platform, RegistryError

ADMIN_PATH = f"/admin/realms/{platforms.REALM}"
BACKEND_DIR = Path(__file__).resolve().parents[3]
# The single source of the corporate provider rules (G-160). The command loads the file by path and
# does not import the platform_core package.
RULES_PATH = BACKEND_DIR / "apps" / "platform_core" / "platform_core" / "identity" / "enterprise_rules.py"
# Generic provider types. Every other type in the registry is a social platform type.
GENERIC_PROVIDER_IDS = frozenset({"oidc", "keycloak-oidc", "saml"})
EXCEPTION_ACTION = "not-in-registry-exception"
# Realm roles that the membership file may give or take (G-160). Every other role stays as it is.
MANAGED_REALM_ROLES = frozenset({platforms.ENTERPRISE_SSO_ROLE})
ROLE_ENTRY_FIELDS = frozenset({"subject", "realm_roles"})
ROLES_FILE_FIELDS = frozenset({"organizations", "entries"})
ROLE_PAGE = 100


class ApplyError(RuntimeError):
    """The apply step cannot continue safely. The message never holds a secret.

    ``rule`` names the broken rule when the error comes from a corporate provider check.
    """

    def __init__(self, message: str, rule: str | None = None):
        super().__init__(message)
        self.rule = rule


def _refused(alias: str, rule: str) -> ApplyError:
    return ApplyError(f"Corporate provider {alias} refused: {rule}.", rule)


def load_enterprise_rules(path: Path | None = None) -> ModuleType:
    """Load enterprise_rules.py by its path. A missing file stops the command."""
    path = RULES_PATH if path is None else path
    if not path.is_file():
        raise ApplyError("The corporate provider rules file is missing: rules_missing.", "rules_missing")
    spec = importlib.util.spec_from_file_location("atonota_enterprise_rules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_exceptions(path: Path) -> list[dict]:
    """Read the exceptions file that the sync step writes. One record per provider alias."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApplyError("The exceptions file cannot be read as JSON.", "invalid_exceptions_file") from None
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ApplyError("The exceptions file must hold a list of records.", "invalid_exceptions_file")
    aliases = [item.get("provider_alias") for item in value]
    for alias in aliases:
        if not isinstance(alias, str) or aliases.count(alias) > 1:
            raise ApplyError("The exceptions file must name each provider once: duplicate_provider.",
                             "duplicate_provider")
    return value


def checked_roles_file(roles_document: object) -> dict:
    """Check the form of a membership roles file and return it (G-160, AJA-391).

    The file is ``{"organizations": [...], "entries": [...]}``. ``organizations`` names the source
    organisations of one tenant site by their Keycloak organisation id. ``entries`` names users only
    by the Keycloak user id (the token's ``sub``). The file holds no e-mail. A file without source
    organisations, the old list form included, is refused: it would take the role back realm-wide.
    """
    if not isinstance(roles_document, dict) or not roles_document.get("organizations"):
        raise ApplyError("The realm roles file names no source organisation: organizations_missing.",
                         "organizations_missing")
    if set(roles_document) != ROLES_FILE_FIELDS:
        raise ApplyError("The realm roles file holds only organizations and entries.", "invalid_roles_file")
    organizations = roles_document["organizations"]
    if (not isinstance(organizations, list)
            or not all(isinstance(organization_id, str) and organization_id
                       for organization_id in organizations)
            or len(set(organizations)) != len(organizations)):
        raise ApplyError("The source organisations are a list of distinct Keycloak organisation ids.",
                         "invalid_roles_file")
    entries = roles_document["entries"]
    if not isinstance(entries, list):
        raise ApplyError("The realm roles file must hold a list of entries.", "invalid_roles_file")
    seen = set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != ROLE_ENTRY_FIELDS
                or not isinstance(entry["subject"], str) or not entry["subject"]
                or not isinstance(entry["realm_roles"], list)
                or not all(isinstance(role, str) for role in entry["realm_roles"])):
            raise ApplyError("Each realm roles entry holds only a subject and a list of roles.", "invalid_roles_file")
        if entry["subject"] in seen:
            raise ApplyError("The realm roles file must name each user once: duplicate_user.", "duplicate_user")
        seen.add(entry["subject"])
    return roles_document


def read_realm_roles(path: Path) -> dict:
    """Read the membership roles file that the sync step writes. See ``checked_roles_file``."""
    try:
        roles_document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApplyError("The realm roles file cannot be read as JSON.", "invalid_roles_file") from None
    return checked_roles_file(roles_document)


def _user_ids(call: Callable, path: str, what: str) -> set[str]:
    """The ids of a paged Keycloak user list, such as role holders or organisation members."""
    found: set[str] = set()
    first = 0
    while True:
        status, page = call("GET", f"{path}?first={first}&max={ROLE_PAGE}")
        if status != 200 or not isinstance(page, list):
            raise ApplyError(f"Reading the {what} failed. HTTP {status}.")
        found.update(_row_id(row, what) for row in page)
        if len(page) < ROLE_PAGE:
            return found
        first += ROLE_PAGE


def _row_id(row: object, what: str) -> str:
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
        raise ApplyError(f"Reading the {what} failed: a row has no id.")
    return row["id"]


def _member_organizations(call: Callable, subject: str) -> set[str]:
    what = "organisations of a role holder"
    status, rows = call("GET", f"/organizations/members/{_quoted(subject)}/organizations")
    if status != 200 or not isinstance(rows, list):
        raise ApplyError(f"Reading the {what} failed. HTTP {status}.")
    return {_row_id(row, what) for row in rows}


def apply_realm_roles(call: Callable, document: Mapping, allowed_organizations: Sequence[str]) -> list[dict]:
    """Give every managed realm role to the users the file names; take it back inside the tenant.

    ``allowed_organizations`` comes from the operator, not from the file: the Keycloak organisation
    ids of the tenant's Press team. The tenant writes its own organisation records, so a file that
    names any other organisation is refused (AJA-391). A user named in the file must be a member of
    a source organisation; then the user gets the role. A holder who is no longer named loses it only when the
    holder is a member of a source organisation of the file and of no other organisation. A member
    of another tenant keeps the role (AJA-368, AJA-391). Membership is read from the Keycloak
    organisation members list. Users are found by their Keycloak user id only, never by e-mail, so
    a second account with the same e-mail gets nothing. Every check runs before the first write.
    Returns one report line per role with counts; no user id is printed.
    """
    checked = checked_roles_file(document)
    sources = set(checked["organizations"])
    allowed = {organization_id for organization_id in allowed_organizations or ()
               if isinstance(organization_id, str) and organization_id}
    if not allowed:
        raise ApplyError("No expected organisation was given: organizations_missing.", "organizations_missing")
    if not sources <= allowed:
        raise ApplyError("The realm roles file names an organisation of another tenant: organization_not_allowed.",
                         "organization_not_allowed")
    wanted: dict[str, set[str]] = {role: set() for role in sorted(MANAGED_REALM_ROLES)}
    for entry in checked["entries"]:
        for role in entry["realm_roles"]:
            if role not in MANAGED_REALM_ROLES:
                raise ApplyError("The realm roles file names a role that membership does not own.",
                                 "role_not_managed")
            wanted[role].add(entry["subject"])
    representations = {}
    for role in wanted:
        status, representation = call("GET", f"/roles/{_quoted(role)}")
        if status != 200 or not representation:
            raise ApplyError(f"The realm role {role} is missing: role_missing.", "role_missing")
        representations[role] = representation
    for organization in sorted(sources):
        status, _ = call("GET", f"/organizations/{_quoted(organization)}")
        if status != 200:
            raise ApplyError(f"A source organisation is not in Keycloak. HTTP {status}.", "unknown_organization")
    for subject in sorted(set().union(*wanted.values())):
        status, _ = call("GET", f"/users/{_quoted(subject)}")
        if status != 200:
            raise ApplyError(f"A user in the realm roles file is not in Keycloak. HTTP {status}.", "unknown_user")
    members: set[str] = set()
    for organization in sorted(sources):
        members |= _user_ids(call, f"/organizations/{_quoted(organization)}/members", "organisation members")
    # A tenant file may not give the role to a user of another tenant.
    if not set().union(*wanted.values()) <= members:
        raise ApplyError("A user in the realm roles file is not a member of its organisations: subject_not_member.",
                         "subject_not_member")
    plans = []
    for role, subjects in wanted.items():
        holders = _user_ids(call, f"/roles/{_quoted(role)}/users", f"holders of role {role}")
        # Only a holder inside the tenant may lose the role. A holder who is also a member of an
        # organisation outside the file keeps it: that organisation may still require it.
        removable = sorted(
            subject for subject in (holders - subjects) & members
            if _member_organizations(call, subject) <= sources
        )
        plans.append((role, sorted(subjects - holders), removable, len(subjects & holders)))
    report = []
    for role, added, removed, kept in plans:
        for method, users in (("POST", added), ("DELETE", removed)):
            for subject in users:
                status, _ = call(method, f"/users/{_quoted(subject)}/role-mappings/realm", [representations[role]])
                if status not in (200, 204):
                    raise ApplyError(f"Writing role {role} failed. HTTP {status}.")
        report.append({"role": role, "added": len(added), "removed": len(removed), "kept": kept})
    return report


MEMBER_FIELDS = frozenset({"organization", "subject", "membership"})
MEMBERSHIPS_FILE_FIELDS = frozenset({"organizations", "members"})
MEMBERSHIP_SOURCE_OF_TRUTH = "idpass"
MEMBERSHIP_WRITER = "identity-sync"
APPROVAL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
PROPOSAL_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def read_only_caller(call: Callable) -> Callable:
    """Wrap ``call`` so that only GET reaches Keycloak. Any other method stops the command."""

    def guarded(method, path, payload=None):
        if method != "GET":
            raise ApplyError("The comparison only reads Keycloak: read_only.", "read_only")
        return call(method, path, payload)

    return guarded


def checked_memberships_file(document: object) -> dict:
    """Check the membership file of one tenant site and return it (CC-P183).

    The file is ``{"organizations": [...], "members": [...]}``, the answer of the Frappe endpoint
    ``platform_core.identity.enterprise_sync.active_memberships``. The endpoint wraps it in
    ``{"message": ...}``; that form is accepted too. Each member holds only the organisation, the
    Keycloak user id (``subject``, null without an identity link) and the membership record name.
    """
    if isinstance(document, dict) and set(document) == {"message"}:
        document = document["message"]
    invalid = ApplyError("The memberships file is not the Frappe membership list: invalid_memberships_file.",
                         "invalid_memberships_file")
    if not isinstance(document, dict) or set(document) != MEMBERSHIPS_FILE_FIELDS:
        raise invalid
    organizations, members = document["organizations"], document["members"]
    if (not isinstance(organizations, list) or not organizations
            or not all(isinstance(organization_id, str) and organization_id for organization_id in organizations)
            or len(set(organizations)) != len(organizations) or not isinstance(members, list)):
        raise invalid
    seen = set()
    for entry in members:
        if (not isinstance(entry, dict) or set(entry) != MEMBER_FIELDS
                or entry["organization"] not in organizations
                or not (entry["subject"] is None or (isinstance(entry["subject"], str) and entry["subject"]))
                or not isinstance(entry["membership"], str) or not entry["membership"]):
            raise invalid
        # One active membership per user and organisation (AJA-368). A repeat would hide a record.
        key = (entry["organization"], entry["subject"] or entry["membership"])
        if key in seen:
            raise ApplyError("The memberships file names a user twice in one organisation: duplicate_user.",
                             "duplicate_user")
        seen.add(key)
    return document


def read_memberships(path: Path) -> dict:
    """Read the file of ``bench export-organization-memberships``. See ``checked_memberships_file``."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApplyError("The memberships file cannot be read as JSON: invalid_memberships_file.",
                         "invalid_memberships_file") from None
    return checked_memberships_file(document)


def _checked_approval_arguments(approval_id: str | None, expected_digest: str | None) -> tuple[str | None, str | None]:
    if approval_id is None and expected_digest is None:
        return None, None
    if not approval_id or not expected_digest:
        raise ApplyError(
            "Approving a membership remediation proposal needs both --approval-id and --proposal-digest: "
            "invalid_approval.",
            "invalid_approval",
        )
    if not APPROVAL_ID_PATTERN.fullmatch(approval_id) or not PROPOSAL_DIGEST_PATTERN.fullmatch(expected_digest):
        raise ApplyError(
            "The approval id or proposal digest format is not valid: invalid_approval.",
            "invalid_approval",
        )
    return approval_id, expected_digest


class MembershipComparisonService:
    """Compare Frappe memberships against idpass (Keycloak) and build an approval-gated remediation proposal."""

    def __init__(self, keycloak_caller: Callable) -> None:
        self._read = read_only_caller(keycloak_caller)

    def compare(
        self,
        document: Mapping,
        allowed_organizations: Sequence[str],
        *,
        approval_id: str | None = None,
        expected_digest: str | None = None,
    ) -> dict:
        checked_approval, checked_digest = _checked_approval_arguments(approval_id, expected_digest)
        checked = checked_memberships_file(document)
        allowed = {
            organization_id
            for organization_id in allowed_organizations or ()
            if isinstance(organization_id, str) and organization_id
        }
        if not allowed:
            raise ApplyError("No expected organisation was given: organizations_missing.", "organizations_missing")
        if not set(checked["organizations"]) <= allowed:
            raise ApplyError(
                "The memberships file names an organisation of another tenant: organization_not_allowed.",
                "organization_not_allowed",
            )
        report: dict[str, object] = {
            "not_in_keycloak": [],
            "not_in_frappe": [],
            "no_keycloak_account": [],
            "missing_organizations": [],
        }
        for organization in sorted(checked["organizations"]):
            rows = [entry for entry in checked["members"] if entry["organization"] == organization]
            for entry in sorted(rows, key=lambda row: row["membership"]):
                if entry["subject"] is None:
                    report["no_keycloak_account"].append(
                        {"organization": organization, "membership": entry["membership"]}
                    )
            linked = {entry["subject"]: entry["membership"] for entry in rows if entry["subject"]}
            status, _ = self._read("GET", f"/organizations/{_quoted(organization)}")
            if status == 404:
                report["missing_organizations"].append(organization)
                continue
            if status != 200:
                raise ApplyError(f"Reading a Keycloak organisation failed. HTTP {status}.")
            members = _user_ids(self._read, f"/organizations/{_quoted(organization)}/members", "organisation members")
            for subject in sorted(set(linked) - members):
                report["not_in_keycloak"].append(
                    {"organization": organization, "subject": subject, "membership": linked[subject]}
                )
            for subject in sorted(members - set(linked)):
                report["not_in_frappe"].append({"organization": organization, "subject": subject})
        report["remediation"] = self._build_remediation(
            report,
            organizations=sorted(checked["organizations"]),
            approval_id=checked_approval,
            expected_digest=checked_digest,
        )
        return report

    @staticmethod
    def _build_remediation(
        report: Mapping,
        *,
        organizations: list[str],
        approval_id: str | None,
        expected_digest: str | None,
    ) -> dict:
        actions: list[dict[str, object]] = []
        for organization in report["missing_organizations"]:
            actions.append(
                {
                    "operation": "end_missing_organization_memberships_and_revoke_roles",
                    "target": "frappe",
                    "via": MEMBERSHIP_WRITER,
                    "organization": organization,
                    "subject": None,
                    "membership": None,
                    "destructive": True,
                    "requires_approval": True,
                    "summary": (
                        f"End active Frappe memberships of missing organization {organization} "
                        f"and revoke corporate roles via {MEMBERSHIP_WRITER}."
                    ),
                }
            )
        for row in report["not_in_keycloak"]:
            actions.append(
                {
                    "operation": "end_frappe_membership_and_revoke_roles",
                    "target": "frappe",
                    "via": MEMBERSHIP_WRITER,
                    "organization": row["organization"],
                    "subject": row["subject"],
                    "membership": row["membership"],
                    "destructive": True,
                    "requires_approval": True,
                    "summary": (
                        f"End Frappe membership {row['membership']} and revoke corporate roles for "
                        f"{row['subject']} in organization {row['organization']} via {MEMBERSHIP_WRITER}."
                    ),
                }
            )
        for row in report["not_in_frappe"]:
            actions.append(
                {
                    "operation": "provision_frappe_membership",
                    "target": "frappe",
                    "via": MEMBERSHIP_WRITER,
                    "organization": row["organization"],
                    "subject": row["subject"],
                    "membership": None,
                    "destructive": False,
                    "requires_approval": True,
                    "summary": (
                        f"Provision active Frappe membership for {row['subject']} in organization "
                        f"{row['organization']} from {MEMBERSHIP_SOURCE_OF_TRUTH} via {MEMBERSHIP_WRITER}."
                    ),
                }
            )
        for row in report["no_keycloak_account"]:
            actions.append(
                {
                    "operation": "end_unlinked_frappe_membership_and_revoke_roles",
                    "target": "frappe",
                    "via": MEMBERSHIP_WRITER,
                    "organization": row["organization"],
                    "subject": None,
                    "membership": row["membership"],
                    "destructive": True,
                    "requires_approval": True,
                    "summary": (
                        f"End unlinked Frappe membership {row['membership']} in organization "
                        f"{row['organization']} and revoke corporate roles via {MEMBERSHIP_WRITER}."
                    ),
                }
            )
        if not actions:
            if expected_digest is not None:
                raise ApplyError(
                    "The membership remediation proposal changed after review: proposal_changed.",
                    "proposal_changed",
                )
            return {
                "source_of_truth": MEMBERSHIP_SOURCE_OF_TRUTH,
                "writer": MEMBERSHIP_WRITER,
                "requires_approval": False,
                "status": "in_sync",
                "proposal_digest": None,
                "actions": [],
            }
        canonical = json.dumps(
            {
                "source_of_truth": MEMBERSHIP_SOURCE_OF_TRUTH,
                "writer": MEMBERSHIP_WRITER,
                "organizations": organizations,
                "actions": actions,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        proposal_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if expected_digest is not None:
            if expected_digest != proposal_digest:
                raise ApplyError(
                    "The membership remediation proposal changed after review: proposal_changed.",
                    "proposal_changed",
                )
            return {
                "source_of_truth": MEMBERSHIP_SOURCE_OF_TRUTH,
                "writer": MEMBERSHIP_WRITER,
                "requires_approval": True,
                "status": "approved",
                "approval_id": approval_id,
                "proposal_digest": proposal_digest,
                "actions": actions,
            }
        return {
            "source_of_truth": MEMBERSHIP_SOURCE_OF_TRUTH,
            "writer": MEMBERSHIP_WRITER,
            "requires_approval": True,
            "status": "pending_approval",
            "proposal_digest": proposal_digest,
            "actions": actions,
        }


def compare_memberships(
    call: Callable,
    document: Mapping,
    allowed_organizations: Sequence[str],
    *,
    approval_id: str | None = None,
    expected_digest: str | None = None,
) -> dict:
    """Compare the Frappe membership list with the Keycloak organisation members (CC-P183, CC-P346).

    ``allowed_organizations`` comes from the operator, not from the file: the Keycloak organisation
    ids of the tenant's Press team. A file naming any other organisation is refused before Keycloak
    is read (AJA-391).

    idpass (whose underlying service is Keycloak) is the single source of truth, and Frappe records
    are derived solely by ``identity-sync`` (CC-P346). The command stays read-only on Keycloak and
    produces a ``remediation`` proposal bound to ``proposal_digest`` requiring human approval.
    """
    return MembershipComparisonService(call).compare(
        document,
        allowed_organizations,
        approval_id=approval_id,
        expected_digest=expected_digest,
    )


def difference_lines(report: Mapping) -> list[str]:
    """One printable line per difference of ``compare_memberships``."""
    lines = [f"organization {organization}: not in Keycloak" for organization in report["missing_organizations"]]
    lines += [f"organization {row['organization']}: not in Keycloak: {row['subject']} "
              f"(membership {row['membership']})" for row in report["not_in_keycloak"]]
    lines += [f"organization {row['organization']}: not in Frappe: {row['subject']}"
              for row in report["not_in_frappe"]]
    lines += [f"organization {row['organization']}: no Keycloak account: membership {row['membership']}"
              for row in report["no_keycloak_account"]]
    return lines


def remediation_lines(report: Mapping) -> list[str]:
    """Printable remediation proposal lines for differences found by ``compare_memberships`` (CC-P346)."""
    remediation = report.get("remediation")
    if not isinstance(remediation, Mapping) or not remediation.get("actions"):
        return []
    status = remediation.get("status", "pending_approval")
    if status == "approved":
        state_label = f"approved {remediation.get('approval_id')}"
    else:
        state_label = "approval required"
    lines = [
        f"proposal ({state_label}, source {remediation['source_of_truth']}, via {remediation['writer']}): "
        f"{action['summary']}"
        for action in remediation["actions"]
    ]
    lines.append(f"proposal digest: {remediation['proposal_digest']} ({state_label})")
    return lines


def social_names(registry: Sequence[Platform], rules: ModuleType | None = None) -> tuple[set[str], set[str]]:
    """Aliases and provider types of the social platforms. They never take an exception.

    The names come from the registry, the product's platforms folder and the rules module.
    """
    found = list(registry)
    if platforms.REGISTRY_DIR.is_dir():
        found += platforms.load_platforms(platforms.REGISTRY_DIR)
    aliases = {platform.alias for platform in found}
    provider_ids = {platform.provider_id for platform in found} - GENERIC_PROVIDER_IDS
    if rules is not None:
        aliases |= set(rules.SOCIAL_PROVIDER_ALIASES)
        provider_ids |= set(rules.SOCIAL_PROVIDER_IDS)
    return aliases, provider_ids


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _resolves_to_loopback(host: str) -> bool:
    try:
        found = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(entry[4][0]).is_loopback for entry in found)


def checked_keycloak_url(url: str, expected_remote_host: str | None = None) -> str:
    parts = urllib.parse.urlsplit(url.rstrip("/"))
    host = parts.hostname or ""
    if parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ApplyError("The Keycloak address must be scheme, host and port only.")
    if platforms.LOCAL_HOST.fullmatch(host) and parts.scheme in ("http", "https"):
        # The admin password goes over plain http only to this machine.
        if not _resolves_to_loopback(host):
            raise ApplyError("The local Keycloak name does not resolve to this machine.")
        return f"{parts.scheme}://{parts.netloc}"
    if expected_remote_host is None:
        raise ApplyError("Only a local Keycloak is accepted. Pass --remote-host for an approved remote change.")
    if parts.scheme != "https" or host != expected_remote_host or parts.port not in (None, 443):
        raise ApplyError("A remote Keycloak must use https and match --remote-host exactly.")
    return f"https://{host}"


def admin_caller(keycloak_url: str, username: str, password: str) -> Callable:
    """Return call(method, path, payload) -> (status, json or None) for the platform realm."""
    opener = urllib.request.build_opener(_NoRedirect())

    def send(method, url, data, headers):
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, response.read(8 << 20)
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            return status, b""

    form = urllib.parse.urlencode(
        {"grant_type": "password", "client_id": "admin-cli", "username": username, "password": password}
    ).encode()
    status, body = send(
        "POST", f"{keycloak_url}/realms/master/protocol/openid-connect/token", form,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    if status != 200:
        raise ApplyError(f"Keycloak admin sign-in failed. HTTP {status}.")
    token = json.loads(body)["access_token"]

    def call(method, path, payload=None):
        status, body = send(
            method, f"{keycloak_url}{ADMIN_PATH}{path}",
            json.dumps(payload).encode() if payload is not None else None,
            {"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        return status, (json.loads(body) if body else None)

    return call


def _quoted(alias: str) -> str:
    return urllib.parse.quote(alias, safe="")


def apply_registry(
    call: Callable,
    registry: list[Platform],
    environment: Mapping[str, str],
    *,
    exceptions: Sequence[Mapping] = (),
    rules: ModuleType | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """Bring every registry platform to its desired state, then check the other providers.

    Returns one report line per provider. ``exceptions`` comes from read_exceptions and ``rules``
    from load_enterprise_rules. ``now`` is the clock for the expiry check; tests pass a fixed one.
    """
    report = []
    for platform in registry:
        state = platforms.desired_state(platform, environment)
        path = f"/identity-provider/instances/{_quoted(platform.alias)}"
        status, current = call("GET", path)
        if status == 404:
            status, _ = call("POST", "/identity-provider/instances", state)
            action = "created"
        elif status == 200:
            kept = {k: v for k, v in (current.get("config") or {}).items() if k not in platform.secrets}
            merged = {**current, **state, "config": {**kept, **state["config"]}}
            status, _ = call("PUT", path, merged)
            action = "updated"
        else:
            raise ApplyError(f"Reading platform {platform.alias} failed. HTTP {status}.")
        if status not in (200, 201, 204):
            raise ApplyError(f"Writing platform {platform.alias} failed. HTTP {status}.")
        report.append({"alias": platform.alias, "action": action, "enabled": state["enabled"]})
    status, existing = call("GET", "/identity-provider/instances")
    if status != 200:
        raise ApplyError(f"Listing identity providers failed. HTTP {status}.")
    known = {platform.alias for platform in registry}
    by_alias = {item.get("provider_alias"): item for item in exceptions}
    social = None
    for provider in existing or []:
        if provider["alias"] not in known:
            if social is None:
                social = social_names(registry, rules)
            report.append(_check_corporate(provider, by_alias, social, rules, now))
    return report


def _is_on(value: object) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _check_corporate(provider: Mapping, by_alias: Mapping, social: tuple, rules, now) -> dict:
    """Check one provider outside the registry in the order of the design (AJA-238, section 5).

    The provider is not changed. Every break raises ApplyError and stops the command.
    """
    alias = provider["alias"]
    # Keycloak may return "config": null (review 2, finding 1).
    config = provider.get("config") or {}
    line = {"alias": alias, "action": "not-in-registry", "enabled": provider.get("enabled")}
    # 1. trustEmail comes before the exception: no exception allows it.
    if _is_on(provider.get("trustEmail")) or _is_on(config.get("trustEmail")):
        raise _refused(alias, "trust_email")
    # 2. A provider with the email_verified rule needs no exception.
    if not all(config.get(k) == v for k, v in platforms.VERIFIED_EMAIL_CLAIM.items()):
        # 3. Without the rule a valid exception record is required. A warning is not enough.
        record = by_alias.get(alias)
        if record is None:
            raise _refused(alias, "missing_exception")
        # 4. Social platforms never take the exception.
        social_aliases, social_provider_ids = social
        if alias in social_aliases or provider.get("providerId") in social_provider_ids:
            raise _refused(alias, "social_platform")
        if rules is None:
            raise _refused(alias, "rules_missing")
        # 5. Every rule of the record.
        try:
            checked = rules.check_record(record, social_aliases=social_aliases)
        except rules.EnterpriseRuleError as error:
            raise _refused(alias, error.rule) from None
        if checked["kind"] != "grant":
            raise _refused(alias, "revoked")
        # 6. The record is for this provider's issuer.
        if config.get("issuer") != checked["issuer"]:
            raise _refused(alias, "issuer_mismatch")
        # 7. The expiry date, against the given clock.
        moment = now if now is not None else datetime.now(timezone.utc)
        if rules.is_expired(record, moment):
            raise _refused(alias, "expired")
        line.update({"action": EXCEPTION_ACTION, "exception": checked["name"]})
    # 8. The shared broker flows keep the linking rule and the enterprise-sso-required check.
    if (provider.get("firstBrokerLoginFlowAlias") != platforms.FIRST_BROKER_FLOW
            or provider.get("postBrokerLoginFlowAlias") != platforms.POST_BROKER_FLOW):
        raise _refused(alias, "broker_flow")
    # 9. One report line per provider.
    return line


__all__ = [
    "ApplyError",
    "RegistryError",
    "admin_caller",
    "apply_realm_roles",
    "apply_registry",
    "checked_keycloak_url",
    "checked_roles_file",
    "load_enterprise_rules",
    "read_exceptions",
    "read_realm_roles",
]
