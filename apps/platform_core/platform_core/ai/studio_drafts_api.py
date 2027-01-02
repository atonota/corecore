# SPDX-License-Identifier: MIT
"""Site adapters, endpoint and permission hooks of the Studio drafts (CC-P394-A).

The service is `platform_core.ai.studio_drafts`. Studio is part of Frappe; no Frappe file changes.
"""

from uuid import uuid4

import frappe
from frappe import _

from platform_core.ai import access, store
from platform_core.ai import studio_drafts as drafts
from platform_core.ai.errors import CONTEXT

PAGE_DOCTYPE = "Studio Page"
APP_DOCTYPE = "Studio App"
# The saved fields that decide who may open a page.
PAGE_FIELDS = ["studio_app", "published", "owner"]
# Site setting that names the PLT AI Route of the Studio drafts. Without it only the AI step waits.
ROUTE_SETTING = "studio_drafts_route"


class SitePages:
	"""Studio Page records in the Corecore Studio App. Frappe checks the caller's create right."""

	def create_draft(self, title, draft_blocks):
		if not store.document_exists(APP_DOCTYPE, drafts.STUDIO_APP):
			# The app record only groups the drafts. Studio gives the same roles create rights on both.
			frappe.get_doc(
				doctype=APP_DOCTYPE, app_name=drafts.STUDIO_APP, app_title="Corecore", route=drafts.STUDIO_APP
			).insert()
		suffix = uuid4().hex[:6]
		page = frappe.get_doc(
			doctype=PAGE_DOCTYPE,
			page_title=drafts.page_title(title, suffix),
			tab_title=title,
			# Studio would build the address from the title. A colon in it breaks the page router.
			route=f"/draft-{suffix}",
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
		try:
			return api.complete(route, messages, schema=schema, limit=2048)
		except api.Denied:
			raise drafts.ModelRefusedError() from None

	return complete


@frappe.whitelist(methods=["POST"])
def draft_screen(description):
	"""Draft an unpublished Studio screen from a description. Only the owner and publishers see it."""
	access.require_human("studio_draft")
	if not frappe.has_permission(PAGE_DOCTYPE, "create"):
		frappe.throw(_("You cannot create screens.", context=CONTEXT), frappe.PermissionError)
	service = drafts.StudioDraftService(
		pages=SitePages(), model=gateway_model(frappe.conf.get(ROUTE_SETTING))
	)
	try:
		return service.draft_screen(description)
	except drafts.ModelUnavailableError:
		frappe.throw(
			_(
				"The screen assistant is waiting for a model. Build the screen in Studio by hand.",
				context=CONTEXT,
			),
			frappe.PermissionError,
		)
	except drafts.ModelRefusedError:
		frappe.throw(
			_(
				"The model gateway refused the draft. Build the screen in Studio by hand or try again later.",
				context=CONTEXT,
			),
			frappe.PermissionError,
		)
	except drafts.InvalidDraftError:
		frappe.throw(_("The screen draft is not valid.", context=CONTEXT), frappe.ValidationError)


def has_permission(doc, ptype=None, user=None, debug=False):
	"""Frappe `has_permission` hook on `Studio Page`.

	Frappe passes the document as the caller changed it. The saved page decides here. Otherwise a
	write that sets `published` or another app would open a foreign draft to its writer.
	"""
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	name = doc.get("name")
	saved = store.stored_fields(PAGE_DOCTYPE, name, PAGE_FIELDS) if name else None
	# A page that is not saved yet has no draft to protect. Frappe checks the create right itself.
	return saved is None or drafts.can_see_page(saved, user, roles=frappe.get_roles(user))


def keep_app_name(doc, method=None, old=None, new=None, merge=False):
	"""`before_rename` hook on `Studio App`: the app of the drafts keeps its name, and no app takes it.

	Frappe writes the new name straight into every page of the app and does not call the page hook.
	The drafts would then belong to another app and open to every Studio user.
	"""
	# Every name comes from the caller, `doc.name` too. The database ignores case and accents,
	# so the saved record decides for both names.
	for name in (doc.name, new):
		saved = store.stored_fields(APP_DOCTYPE, name, ["name"]) if name else None
		if drafts.STUDIO_APP not in (saved and saved["name"], str(name).strip().casefold()):
			continue
		frappe.throw(_("You cannot rename this app.", context=CONTEXT), frappe.PermissionError)


def query_conditions(user=None, doctype=None):
	"""Frappe list hook on `Studio Page`. Frappe `get_list` never calls `has_permission`."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	return drafts.list_condition(user, roles=frappe.get_roles(user), quote=frappe.db.escape)
