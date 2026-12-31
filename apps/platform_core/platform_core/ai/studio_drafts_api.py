# SPDX-License-Identifier: MIT
"""Site adapters, endpoint and permission hooks of the Studio drafts (CC-P394-A).

The service is `platform_core.ai.studio_drafts`. Studio is part of Frappe; no Frappe file changes.
"""

import frappe
from frappe import _

from platform_core.ai import access
from platform_core.ai import studio_drafts as drafts
from platform_core.ai.errors import CONTEXT

PAGE_DOCTYPE = "Studio Page"
APP_DOCTYPE = "Studio App"
# Site setting that names the PLT AI Route of the Studio drafts. Without it only the AI step waits.
ROUTE_SETTING = "studio_drafts_route"


class SitePages:
	"""Studio Page records in the Corecore Studio App. Frappe checks the caller's create right."""

	def create_draft(self, title, draft_blocks):
		if not frappe.db.exists(APP_DOCTYPE, drafts.STUDIO_APP):
			# The app record only groups the drafts. Studio gives the same roles create rights on both.
			frappe.get_doc(
				doctype=APP_DOCTYPE, app_name=drafts.STUDIO_APP, app_title="Corecore", route=drafts.STUDIO_APP
			).insert()
		page = frappe.get_doc(
			doctype=PAGE_DOCTYPE,
			page_title=title,
			studio_app=drafts.STUDIO_APP,
			draft_blocks=draft_blocks,
			blocks="[]",
			published=0,
		).insert()
		return page.name


def gateway_model(route):
	if not route:
		return None
	from platform_core.model_gateway import api

	def complete(messages, schema):
		return api.complete(route, messages, schema=schema, limit=2048)

	return complete


@frappe.whitelist(methods=["POST"])
def draft_screen(description):
	"""Draft an unpublished Studio screen from a description. Only the owner and publishers see it."""
	access.require_human("studio_draft")
	if not frappe.has_permission(PAGE_DOCTYPE, "create"):
		frappe.throw(_("You cannot create screens.", context=CONTEXT), frappe.PermissionError)
	service = drafts.StudioDraftService(pages=SitePages(), model=gateway_model(frappe.conf.get(ROUTE_SETTING)))
	try:
		return service.draft_screen(description)
	except drafts.ModelUnavailableError:
		frappe.throw(
			_("The screen assistant is waiting for a model. Build the screen in Studio by hand.", context=CONTEXT),
			frappe.PermissionError,
		)
	except drafts.InvalidDraftError:
		frappe.throw(_("The screen draft is not valid.", context=CONTEXT), frappe.ValidationError)


def has_permission(doc, ptype=None, user=None, debug=False):
	"""Frappe `has_permission` hook on `Studio Page`."""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return drafts.can_see_page(doc.as_dict(), user, roles=frappe.get_roles(user))


def query_conditions(user=None, doctype=None):
	"""Frappe list hook on `Studio Page`. Frappe `get_list` never calls `has_permission`."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return drafts.list_condition(user, roles=frappe.get_roles(user), quote=frappe.db.escape)
