# SPDX-License-Identifier: MIT
"""“Identity” section of the panel (decision 0046). The business code is in `platform_core.identity.console`.

Contract: `contracts/platform_core-identity-console.openapi.json`.

“System Manager” and “Tenant Admin” only. The person comes from the session. The identity service decides
which organizations that person may see. Every reply is `no-store`.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.identity import console, step_up
from platform_core.identity.safe_errors import safe_errors
from platform_core.shell.http import require_session


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def list_organizations() -> dict:
	"""The person's own organizations in the identity service."""
	require_session()
	return console.call("list_organizations")


@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def create_organization(organization_name: str | None = None) -> dict:
	"""Opens an organization owned by the person."""
	require_session()
	return console.call("create_organization", organization_name=organization_name)


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def list_applications(organization: str | None = None) -> dict:
	"""The applications of one of the person's organizations."""
	require_session()
	return console.call("list_applications", organization=organization)


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def get_application(client_id: str | None = None) -> dict:
	"""One application with its return addresses."""
	require_session()
	return console.call("get_application", client_id=client_id)


@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def register_application(
	organization: str | None = None, application_name: str | None = None, environment: str | None = None
) -> dict:
	"""Adds an application to an organization."""
	require_session()
	return console.call(
		"register_application",
		organization=organization,
		application_name=application_name,
		environment=environment,
	)


@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def add_return_address(client_id: str | None = None, redirect_uri: str | None = None) -> dict:
	"""Adds one exact return address to an application."""
	step_up.require("platform_core.api.identity_console.add_return_address")
	require_session()
	return console.call("add_return_address", client_id=client_id, redirect_uri=redirect_uri)


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def list_invitations(client_id: str | None = None) -> dict:
	"""The team invitations of one application."""
	require_session()
	return console.call("list_invitations", client_id=client_id)


@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def invite_member(client_id: str | None = None, email: str | None = None) -> dict:
	"""Invites a person to the connection settings of one application."""
	step_up.require("platform_core.api.identity_console.invite_member")
	require_session()
	return console.call("invite_member", client_id=client_id, email=email)


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=console.RATE_LIMIT, seconds=60, user_based=True)
@safe_errors
def get_usage(organization: str | None = None) -> dict:
	"""This month's sign-in usage of one organization."""
	require_session()
	return console.call("get_usage", organization=organization)
