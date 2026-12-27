# SPDX-License-Identifier: MIT
"""Render a record's activity using the current Frappe request language."""

import json

import frappe

from platform_core.audit_history import ACTIVITY_DOCTYPE, ACTIVITY_MESSAGES, FrappeAuditSiteContext


@frappe.whitelist(methods=["GET"])
def list_events(reference_doctype: str, reference_name: str, start: int = 0) -> list[dict]:
	FrappeAuditSiteContext(frappe).current()
	target = frappe.get_doc(reference_doctype, reference_name)
	target.check_permission("read")
	# Events are internal rows. Only the authorized record's messages may leave this site.
	rows = frappe.get_all(
		ACTIVITY_DOCTYPE,
		filters={"reference_doctype": reference_doctype, "reference_name": reference_name},
		fields=["event_code", "parameters", "recorded_at"],
		start=max(0, start),
		page_length=100,
		order_by="recorded_at desc, name desc",
	)
	events = []
	for row in rows:
		code = row["event_code"]
		source = ACTIVITY_MESSAGES[code][1]
		template = frappe._(source, context="platform_core.activity")
		message = template.format(*json.loads(row["parameters"]))
		events.append({"event_code": code, "message": message, "recorded_at": row["recorded_at"]})
	return events
