"""HTTP entry points for the application modules: the manifest, module calls and module state."""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import sbool

from platform_core.ai.registry import app_tool_references
from platform_core.shell.app_modules import call_action, read_manifest, set_state
from platform_core.shell.http import require_session


# require_session authenticates the site's session cookie. No record selector is accepted.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_manifest() -> dict:
	"""Return public module metadata for the current site and user's visible tools."""
	require_session()
	return read_manifest(app_tool_references())


def _params(params: dict | str | None) -> dict:
	if params in (None, ""):
		return {}
	parsed = frappe.parse_json(params) if isinstance(params, str) else params
	if not isinstance(parsed, dict) or not all(isinstance(key, str) for key in parsed):
		frappe.throw(_("Module parameters must be an object."), frappe.ValidationError)
	return parsed


def _flag(enabled: bool | int | str) -> bool:
	if isinstance(enabled, str):
		enabled = sbool(enabled)
	if isinstance(enabled, int) and enabled in (0, 1):
		return bool(enabled)
	frappe.throw(_("The enabled value must be true or false."), frappe.ValidationError)


# CC-53: every module call passes this entry. A closed module is refused before its code runs.
# The module's own handler checks the session user against its records.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def call(module: str, action: str, params: dict | str | None = None):
	"""Run an action of an open module on the current site."""
	require_session()
	return call_action(module, action, _params(params))


# frappe.only_for limits this to the System Manager. It changes site config, not a document.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def set_module_state(module: str, enabled: bool | int | str) -> dict:
	"""Close or open a module on the current site. The module's records stay. System Manager only."""
	require_session()
	frappe.only_for("System Manager")
	return set_state(module, _flag(enabled))
