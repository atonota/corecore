"""HTTP entry point for the application module manifest."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.ai.registry import app_tool_references
from platform_core.sdk import Registry
from platform_core.shell.app_modules import AppManifestService, SystemClock
from platform_core.shell.http import require_session


def manifest_service() -> AppManifestService:
	"""Build the production manifest service with the real system clock."""
	return AppManifestService(SystemClock())


# require_session authenticates the site's session cookie. No record selector is accepted.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_manifest() -> dict:
	"""Return public module metadata for the current site and user's visible tools."""
	require_session()
	manifest = manifest_service().read(app_tool_references())
	generated_at = manifest.pop("generated_at")
	headers = getattr(frappe.local, "response_headers", None)
	if headers is not None:
		headers["X-Manifest-Generated-At"] = generated_at
	return manifest


# require_session authenticates the session. The module class checks user and record permissions.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def call_action(module: str, action: str):
	"""Run one public action of an enabled module on the current site."""
	require_session()
	if not isinstance(module, str) or not isinstance(action, str):
		raise frappe.PermissionError
	try:
		registry = Registry.current()
		method = registry.check_permission(module, action)
		return method()
	except PermissionError as error:
		raise frappe.PermissionError from error
