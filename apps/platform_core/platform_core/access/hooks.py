"""Functions bound to the permission hooks of Frappe.

The `hooks.py` file binds these functions to all document types with the `"*"` key.
In Frappe 16, access is denied if the `has_permission` hook returns `None`
(`frappe/permissions.py:497`). So the function always returns `True` or `False`.
"""

import frappe
from pypika.terms import Criterion

from platform_core.access import (
	assistant_core_records,
	data_package,
	engine,
	files,
	insights_access,
	raven_access,
	reports,
	rules,
)
from platform_core.identity.api import (
	is_support_operator,
	support_allowed_record_names,
	support_record_allowed,
)


def has_permission(doc, ptype: str | None = None, user: str | None = None, debug: bool = False) -> bool:
	"""The single record hook. The engine only narrows: `True` does not grant permission, the role permission is checked separately."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	if assistant_core_records.record_closed(doc.doctype, user):
		# CC-P400: no record of Frappe Assistant Core opens, from any entry.
		return False
	if raven_access.record_closed(doc.doctype, user):
		# CC-P439: without an active membership no Raven channel or message opens, from any entry.
		return False
	if insights_access.record_closed(doc.doctype, user):
		# CC-P434: without an active membership, and for a guest, no Insights record opens.
		return False
	if is_support_operator(user) and not support_record_allowed(doc, ptype, user):
		return False
	if doc.doctype in {
		"PLT Tenant Settings",
		"PLT Tenant Branding",
	} and "Tenant Admin" not in frappe.get_roles(user):
		return False
	if doc.doctype == reports.PREPARED_REPORT:
		# Prepared Report is switched off for reports that touch governed data.
		return not reports.touches_governed(doc.report_name)
	if doc.doctype == "File" and doc.get("attached_to_doctype") == reports.PREPARED_REPORT:
		return not reports.prepared_report_closed(doc.get("attached_to_name"))
	if (
		doc.doctype == files.FILE
		and rules.operation_of(ptype) == "read"
		and not (data_package.requester_allows_read(doc, user) and files.record_allows_read(doc, user))
	):
		# The file form, its preview and its content need read access on the record (CC-35).
		# A data package opens only for the admin who asked for it (CC-46).
		return False
	if not rules.is_governed(doc.doctype):
		return True
	return engine.decide(doc, ptype, user)


def query_conditions(user: str | None = None, doctype: str | None = None):
	"""The list hook. Adds no condition for a document type that is not governed."""
	user = user or frappe.session.user
	if user == "Administrator" or not doctype:
		return None
	if (
		assistant_core_records.record_closed(doctype, user)
		or raven_access.record_closed(doctype, user)
		or insights_access.record_closed(doctype, user)
	):
		return engine.never()
	support_condition = None
	if is_support_operator(user):
		approved_names = support_allowed_record_names(doctype, user)
		if not approved_names:
			return engine.never()
		support_condition = engine.table_column(doctype)("name").isin(list(approved_names))
	if doctype == files.FILE:
		# An attachment of a governed record is listed only if the record passes the list rule (G-121).
		# A rule written on the File type applies too: both conditions must pass (AJA-565).
		parts = (support_condition, engine.list_criterion(doctype, user), files.list_criterion(user))
		conditions = [part for part in parts if part is not None]
		return Criterion.all(conditions) if conditions else None
	rule_condition = engine.list_criterion(doctype, user)
	if support_condition is not None and rule_condition is not None:
		return Criterion.all([support_condition, rule_condition])
	return support_condition if support_condition is not None else rule_condition
