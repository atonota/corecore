# SPDX-License-Identifier: MIT
import frappe
from frappe import _

from platform_core.ai.errors import CONTEXT


def require_enabled() -> None:
	if frappe.db.get_singles_dict("PLT AI Settings").get("disable_ai") in (1, "1"):
		raise frappe.PermissionError(_("AI is disabled on this site.", context=CONTEXT))
