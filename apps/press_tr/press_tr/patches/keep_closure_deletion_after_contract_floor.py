# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the two closure periods replace the 30 day retention setting.

Closures recorded under the old setting may have a deletion date only 30 days after closure. The
published contract promises at least six calendar months. Move every earlier date to that floor.
A later date stays as it is. The old setting field is removed.
"""

import frappe

from press_tr.press_identity.closure_periods import CONTRACT_MONTHS, add_calendar_months
from press_tr.press_identity.tenant_erasure import CLOSURE_DOCTYPE, as_date, pages

OLD_FIELD = "Press Settings-custom_ptr_closure_retention_days"


def execute():
	for row in pages(CLOSURE_DOCTYPE, {}, ["name", "closed_at", "delete_on"]):
		closed = as_date(row["closed_at"])
		if closed is None:
			continue
		floor = add_calendar_months(closed, CONTRACT_MONTHS)
		delete_on = as_date(row["delete_on"])
		if delete_on is None or delete_on < floor:
			frappe.db.set_value(CLOSURE_DOCTYPE, row["name"], "delete_on", floor)
	frappe.delete_doc_if_exists("Custom Field", OLD_FIELD)
