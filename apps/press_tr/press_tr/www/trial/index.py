# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe import _

no_cache = 1


def get_context(context):
	# G-79: a new person asks for a trial here. The page needs no session.
	context.no_cache = 1
	context.title = _("Start a free trial", context="press_tr")
	context.privacy_notice_url = frappe.conf.press_trial_privacy_notice_url or ""
	# list-limit: the trial page shows every published product. The product table is small.
	context.products = frappe.get_all(
		"Product Trial", filters={"published": 1}, fields=["name", "title"], order_by="title asc"
	)
