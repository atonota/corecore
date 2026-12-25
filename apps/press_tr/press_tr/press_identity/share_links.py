# SPDX-License-Identifier: AGPL-3.0
"""CC-31: a share link of a closed company shows no record.

Frappe opens a shared record through a print or PDF link that carries a ``key``
(``validate_print_permission`` in ``frappe/www/printview.py``). The key stays valid after the
company is closed. This guard runs before the request reaches Frappe. It finds the company (Press
``Team``) that the stored record belongs to. When that company is closed, the request is refused
before any record is read for the answer. Records and keys are not deleted.
"""

import json

import frappe
from frappe import _

API_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
# Frappe 16 methods that accept a share key and return the record's content.
SHARE_METHODS = frozenset(
	{
		"frappe.utils.print_format.download_pdf",
		"frappe.www.printview.get_html_and_style",
		"frappe.www.printview.get_rendered_raw_commands",
	}
)
SHARE_PAGES = frozenset({"/printview"})
SHARE_PATHS = SHARE_PAGES | {prefix + method for prefix in API_PREFIXES for method in SHARE_METHODS}


def deny() -> None:
	frappe.throw(_("This share link is no longer valid.", context="press_tr"), frappe.PermissionError)


def is_share_request(path: str) -> bool:
	if path in SHARE_PATHS:
		return True
	command = frappe.form_dict.get("cmd")
	return isinstance(command, str) and command in SHARE_METHODS


def shared_record(form) -> tuple[str, str] | None:
	"""The type and name of the record that the link asks for, as Frappe reads them."""
	doctype, name = form.get("doctype"), form.get("name")
	document = form.get("doc")
	if isinstance(document, str) and isinstance(name, str):
		# get_html_and_style(doc="Invoice", name="INV-1") loads the stored record.
		doctype = document
	elif isinstance(document, str):
		try:
			document = json.loads(document)
		except ValueError:
			return None
	if isinstance(document, dict):
		# A whole document in the body still names a stored record. The stored company decides.
		doctype, name = document.get("doctype"), document.get("name")
	if isinstance(doctype, str) and isinstance(name, str) and doctype and name:
		return doctype, name
	return None


def record_company(doctype: str, name: str) -> str | None:
	if doctype == "Team":
		return name
	try:
		bound = frappe.get_meta(doctype).has_field("team")
	except frappe.DoesNotExistError:
		return None
	if not bound:
		return None
	company = frappe.db.get_value(doctype, name, "team")
	return company if isinstance(company, str) and company else None


def company_is_closed(company: str) -> bool:
	# A missing company counts as closed, so a link to a removed company shows nothing.
	return not frappe.db.get_value("Team", company, "enabled")


def guard_share_link() -> None:
	"""before_request hook: refuse a share link whose record belongs to a closed company."""
	form = frappe.form_dict
	key = form.get("key")
	if not isinstance(key, str) or not key:
		return
	if not is_share_request(frappe.request.path.rstrip("/")):
		return
	record = shared_record(form)
	if record is None:
		return
	company = record_company(*record)
	if company is not None and company_is_closed(company):
		deny()
