# SPDX-License-Identifier: MIT
"""Report or retire one closed language on the current company site."""

import re
from typing import Any

import frappe

from platform_core import notification_email
from platform_core.audit_history import AuditEvent, append_audit_event


class LanguageRetirement:
	def __init__(self, runtime: Any, audit: Any):
		self.runtime = runtime
		self.audit = audit

	def run(self, language: str, *, confirm: bool) -> dict:
		if not isinstance(language, str) or not re.fullmatch("[a-z]{2,3}", language):
			self.runtime.throw(self.runtime._("Enter a lowercase language code."))
		db = self.runtime.db
		target = notification_email.choose_locale(None, db.get_single_value("System Settings", "language"))
		report = {"language": language, "target": target, "count": 0, "moved": 0}
		if notification_email.normalize_locale(language):
			return report

		# User.language may contain a regional variant such as de-AT or de_DE.
		users = self.runtime.get_all(
			"User",
			fields=["name", "language"],
			filters={"language": ["like", language + "%"]},
			order_by="name asc",
		)
		for user in users:
			source = user["language"]
			if not source or source.lower().replace("_", "-").partition("-")[0] != language:
				continue
			report["count"] += 1
			if not confirm:
				continue
			name = user["name"]
			if db.get_value("User", name, "language", for_update=True) != source:
				continue
			if not self.runtime.has_permission("User", "write", doc=name):
				raise self.runtime.PermissionError
			db.set_value("User", name, "language", target)
			self.audit(
				AuditEvent(
					subject="Closed language migration",
					reference_doctype="User",
					reference_name=name,
					content=f"{source} -> {target}",
				)
			)
			report["moved"] += 1
		return report


@frappe.whitelist(methods=["POST"])
def retire_language(language: str, confirm: object = False) -> dict:
	"""Report by default. Only an explicit JSON true approves writes."""
	frappe.only_for("System Manager")
	if not frappe.has_permission("User", "read"):
		frappe.throw(frappe._("No permission to read user records."), frappe.PermissionError)
	return LanguageRetirement(frappe, append_audit_event).run(language, confirm=confirm is True)
