# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe import _

from press_tr import public_seo, terms

no_cache = 1


def get_context(context):
	# G-79: a new person asks for a trial here. The page needs no session.
	context.no_cache = 1
	context.title = _("Start a free trial", context="press_tr")
	# CC-P313: canonical, hreflang and structured data of the page language.
	public_seo.fill(context, "/trial")
	# CC-P214: the address and the version come from the site config. A text without both is not shown.
	notice = terms.text(terms.PRIVACY_NOTICE)
	context.privacy_notice_url = notice["url"] if notice else ""
	# The marketing box is separate and optional. Without its text the page offers no box.
	marketing = terms.text(terms.MARKETING)
	context.marketing_consent_url = marketing["url"] if marketing else ""
	# list-limit: the trial page shows every published product. The product table is small.
	context.products = frappe.get_all(
		"Product Trial", filters={"published": 1}, fields=["name", "title"], order_by="title asc"
	)
