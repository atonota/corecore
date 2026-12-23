"""HTTP entry point for the application module manifest."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.ai.registry import app_tool_references
from platform_core.sdk import Registry
from platform_core.shell.app_modules import read_manifest
from platform_core.shell.http import require_session


# require_session authenticates the site's session cookie. No record selector is accepted.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_manifest() -> dict:
	"""Return public module metadata for the current site and user's visible tools."""
	require_session()
	return read_manifest(app_tool_references())


# require_session authenticates the session. The module class checks user and record permissions.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def call_action(module: str, action: str):
	"""Run one public action of an enabled module on the current site."""
	require_session()
	if not isinstance(module, str) or not isinstance(action, str):
		raise frappe.PermissionError
	try:
		return Registry.current().invoke(module, action, lambda key, name: True)
	except PermissionError as error:
		raise frappe.PermissionError from error
