# SPDX-License-Identifier: AGPL-3.0
"""Request checks that keep the core in charge of a site that also has Suite."""

import frappe
from frappe import _
from platform_core.identity import site_settings

from suite_modules.person import ensure_page_token
from suite_modules.products import (
	BY_ID,
	PRODUCTS,
	closed_with_dependants,
	is_file_sync,
	is_suite_page,
	is_suite_sign_in,
	product_of,
)

CLOSED_KEY = "closed_suite_products"


def _configured_closed(configured: object) -> set[str]:
	"""Keep explicit choices separate from dependent products. Invalid settings fail closed."""
	if configured is None:
		return set()
	if not isinstance(configured, list) or any(
		not isinstance(product_id, str) or product_id not in BY_ID for product_id in configured
	):
		return set(BY_ID)
	return set(configured)


def closed_products() -> frozenset[str]:
	return closed_with_dependants(_configured_closed(frappe.conf.get(CLOSED_KEY)))


def before_install() -> None:
	"""The order decides which app answers first, so a wrong order must not pass silently."""
	if "suite" in frappe.get_installed_apps():
		frappe.throw(_("Install this app before Suite."), frappe.ValidationError)


def before_request() -> None:
	request = getattr(frappe.local, "request", None)
	if request is None:
		return
	# If Suite runs first, it rewrites `/api/suite/...` and keeps the first address here.
	paths = {request.path, request.environ.get("suite.original_path") or request.path}
	cmd = frappe.form_dict.get("cmd")
	methods = [cmd, frappe.override_whitelisted_method(cmd)] if isinstance(cmd, str) and cmd else []
	if site_settings.keycloak_only() and (
		any(is_suite_sign_in(path, methods) for path in paths) or _is_password_file_sync(request)
	):
		frappe.throw(
			_("Local sign-in is disabled. Sign in with the identity provider."), frappe.PermissionError
		)
	closed = closed_products()
	if closed and any(product_of(path, methods) in closed for path in paths):
		frappe.throw(_("This module is closed on this site."), frappe.PermissionError)
	if request.method == "GET" and frappe.session.user != "Guest" and is_suite_page(request.path):
		ensure_page_token()


def _is_password_file_sync(request) -> bool:
	"""File sync stays open with an API key. A user name with a password is a local sign-in."""
	if not is_file_sync(request.path) or request.authorization is None:
		return False
	return not frappe.db.exists("User", {"api_key": request.authorization.username or "", "enabled": 1})


def home_page(user: str) -> str:
	"""Suite sets its own first page. The core's panel stays the first page."""
	return "panel"


@frappe.whitelist(methods=["GET", "POST"])
def list_products() -> list[dict]:
	"""Return the open Suite products for the panel menu. Only people with a Suite role get them."""
	if "suite" not in frappe.get_installed_apps():
		return []
	if not {"Suite User", "Suite Admin", "Suite Guest"}.intersection(frappe.get_roles()):
		return []
	frappe.get_doc("User", frappe.session.user).check_permission("read")
	closed = closed_products()
	return [{"id": p.id, "title": _(p.title), "path": p.path} for p in PRODUCTS if p.id not in closed]


@frappe.whitelist(methods=["POST"])
def set_product_state(product: str, enabled: bool) -> list[str]:
	"""Open or close one product on this site. The product keeps its data."""
	frappe.only_for("System Manager")
	if not frappe.has_permission("System Settings", "write"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if product not in BY_ID:
		frappe.throw(_("Unknown module."), frappe.ValidationError)
	from frappe.installer import update_site_config
	from frappe.utils.synchronization import filelock

	with filelock("suite_products", timeout=10):
		stored = frappe.get_site_config(cached=False).get(CLOSED_KEY)
		closed = _configured_closed(stored)
		(closed.discard if frappe.utils.sbool(enabled) else closed.add)(product)
		update_site_config(CLOSED_KEY, sorted(closed))
	frappe.conf[CLOSED_KEY] = sorted(closed)
	return sorted(closed_products())
