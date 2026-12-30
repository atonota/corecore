# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the two closure periods replace the 30 day retention setting.

Closures recorded under the old setting may have a deletion date only 30 days after closure. The
published contract promises at least six calendar months. Move every earlier date to that floor.
A later date stays as it is. An old retention longer than the two default periods together is
kept: the backup erasure period gets the remaining days and a comment on Press Settings records it.
The old setting field is removed.
"""

import frappe

from press_tr.press_identity.closure_periods import (
	BACKUP_ERASURE_DAYS,
	CONTRACT_MONTHS,
	DEFAULT_BACKUP_ERASURE_DAYS,
	DEFAULT_WITHDRAWAL_DAYS,
	WITHDRAWAL_DAYS,
	add_calendar_months,
)
from press_tr.press_identity.tenant_erasure import CLOSURE_DOCTYPE, as_date, pages

SETTINGS = "Press Settings"
OLD_FIELDNAME = "custom_ptr_closure_retention_days"
OLD_FIELD = f"{SETTINGS}-{OLD_FIELDNAME}"


def keep_long_retention() -> None:
	# The custom fields sync after this patch, so read the raw stored values.
	stored = frappe.db.get_singles_dict(SETTINGS)
	old = int(stored.get(OLD_FIELDNAME) or 0)
	if old <= DEFAULT_WITHDRAWAL_DAYS + DEFAULT_BACKUP_ERASURE_DAYS:
		return
	withdrawal = int(stored.get(WITHDRAWAL_DAYS) or DEFAULT_WITHDRAWAL_DAYS)
	frappe.db.set_single_value(SETTINGS, BACKUP_ERASURE_DAYS, old - withdrawal)
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": SETTINGS,
			"reference_name": SETTINGS,
			"content": f"CC-P761: the old closure retention of {old} days is kept. "
			f"Withdrawal period {withdrawal} days, backup erasure period {old - withdrawal} days.",
		}
	).insert()


def execute():
	keep_long_retention()
	for row in pages(CLOSURE_DOCTYPE, {}, ["name", "closed_at", "delete_on"]):
		closed = as_date(row["closed_at"])
		if closed is None:
			continue
		floor = add_calendar_months(closed, CONTRACT_MONTHS)
		delete_on = as_date(row["delete_on"])
		if delete_on is None or delete_on < floor:
			frappe.db.set_value(CLOSURE_DOCTYPE, row["name"], "delete_on", floor)
	frappe.delete_doc_if_exists("Custom Field", OLD_FIELD)
