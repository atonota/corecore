import frappe
from frappe import _
from frappe.sessions import get_csrf_token

from press_tr.press_identity.deletion import deletion_status, fresh_reauthentication, human_identity

no_cache = 1
sitemap = 0


def get_context(context):
	human_identity()
	context.lang = getattr(frappe.local, "lang", None) or "en"
	context.title = _("Delete your account", context="press_tr")
	context.deletion_status = deletion_status()
	context.deletion_csrf_token = get_csrf_token()
	context.reauthenticated = fresh_reauthentication() is not None
