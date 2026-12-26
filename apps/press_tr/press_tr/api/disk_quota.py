# SPDX-License-Identifier: AGPL-3.0
"""CC-P252: HTTP method for the disk quota check. An operator starts it by hand."""

import frappe
from frappe.utils import getdate, now_datetime
from press.press.doctype.communication_info.communication_info import get_communication_info

from press_tr.disk_quota import (
	OPERATOR_ROLE,
	OVERAGE,
	DiskQuotaCheck,
	DiskQuotaWarningMail,
	FrappeDiskQuotaStore,
)


def _site_recipients(site: str) -> list[str]:
	# Press's own lookup: the site contacts, otherwise the team contacts, otherwise the team owner.
	return get_communication_info("Email", "Site Activity", "Site", site)


def _log_failed_warning(site: str) -> None:
	frappe.log_error(title=frappe._("Disk quota warning was not sent", context="press_tr"), message=site)


@frappe.whitelist(methods=["POST"])
def check_disk_quota() -> dict:
	"""Warn the team of each site over its disk quota once and report the overages. No site stops."""
	frappe.only_for(OPERATOR_ROLE)
	# The check opens, changes and closes overage records, so the caller needs these rights.
	if not frappe.has_permission(OVERAGE, "write"):
		frappe.throw(
			frappe._("You cannot run the disk quota check.", context="press_tr"), frappe.PermissionError
		)
	return DiskQuotaCheck(
		FrappeDiskQuotaStore(frappe),
		DiskQuotaWarningMail(frappe, _site_recipients),
		today=getdate(),
		now=now_datetime(),
		log_error=_log_failed_warning,
	).run()
