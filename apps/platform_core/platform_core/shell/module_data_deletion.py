# SPDX-License-Identifier: MIT
"""CC-P475: removing a module and deleting its records are two separate steps.

Frappe's `remove_app` deletes every doctype and record of the app. Closing a module keeps them.
The removal preview names the records a removal would delete. A removal runs only after the site
owner approved that deletion for the exact record count in a separate call. The
`before_app_uninstall` hook refuses any other removal before Frappe deletes a doctype.
"""

import frappe
from frappe import _
from frappe.installer import update_site_config
from frappe.utils.synchronization import filelock

from platform_core.shell.app_modules import ALWAYS_OPEN, SiteModuleRecords

# site_config.json key: {app: record count the owner approved for deletion}. One approval, one removal.
DELETION_KEY = "app_module_data_deletion"


def _approvals() -> dict:
	approvals = frappe.get_site_config(cached=False).get(DELETION_KEY)
	return dict(approvals) if isinstance(approvals, dict) else {}


def _store(app: str, record_count: int | None) -> None:
	"""Add or drop the approval of one module. The lock keeps a parallel change of another module."""
	with filelock(DELETION_KEY):
		approvals = _approvals()
		if record_count is None:
			approvals.pop(app, None)
		else:
			approvals[app] = record_count
		update_site_config(DELETION_KEY, approvals, validate=False)


def data_loss_notice(preview: dict) -> dict:
	"""Add what a removal would delete to a removal preview. Reads only."""
	records = preview["record_count"]
	return preview | {
		"data_loss": {
			"records": records,
			"deletion_approved": _approvals().get(preview["module"]) == records,
			"message": _(
				"Removing this module deletes its {0} records. Close the module instead to keep them."
			).format(records),
		}
	}


def approve_data_deletion(preview: dict, confirm_records) -> dict:
	"""Approve the deletion of exactly the records the owner saw in the preview."""
	records = preview["record_count"]
	if isinstance(confirm_records, bool) or str(confirm_records).strip() != str(records):
		frappe.throw(
			_("Confirm the record count from the removal preview to approve the deletion."),
			frappe.ValidationError,
		)
	_store(preview["module"], records)
	return {"module": preview["module"], "data_deletion_approved": True, "record_count": records}


def refuse_unapproved_removal(app_name: str) -> None:
	"""`before_app_uninstall` hook. Frappe calls it before it deletes the app's doctypes and records."""
	if app_name in ALWAYS_OPEN:
		return
	records = SiteModuleRecords()
	record_count = sum(int(records.count(doctype)) for doctype in records.doctypes(app_name))
	approved = _approvals().get(app_name)
	if record_count and approved != record_count:
		frappe.throw(
			_(
				"Removing {0} would delete {1} records. Approve the data deletion after the removal preview first."
			).format(app_name, record_count),
			frappe.ValidationError,
		)
	if approved is not None:
		_store(app_name, None)
