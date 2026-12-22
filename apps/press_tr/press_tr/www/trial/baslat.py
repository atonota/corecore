# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe import _
from frappe.sessions import get_csrf_token

from press_tr.press_identity.deletion import human_identity
from press_tr.press_identity.trial_signup import pending_product

no_cache = 1


def get_context(context):
	# G-79: after the first sign-in the callback sends a person with a pending trial here.
	context.no_cache = 1
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/trial/devam/"
		raise frappe.Redirect(302)
	human_identity()
	context.title = _("Start your trial", context="press_tr")
	context.product = pending_product(frappe.session.user)
	context.product_title = (
		frappe.db.get_value("Product Trial", context.product, "title") if context.product else None
	)
	context.start_csrf_token = get_csrf_token()
