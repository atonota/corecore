# SPDX-License-Identifier: MIT
"""Site adapters, endpoints and permission hooks of the Studio drafts (CC-P394-A and -B).

The service is `platform_core.ai.studio_drafts`. Studio is part of Frappe; no Frappe file changes.
"""

import json
from uuid import uuid4

import frappe
from frappe import _

from platform_core.ai import access, store
from platform_core.ai import studio_drafts as drafts
from platform_core.ai.errors import CONTEXT

PAGE_DOCTYPE = "Studio Page"
APP_DOCTYPE = "Studio App"
# The saved fields that decide who may open a page.
PAGE_FIELDS = ["studio_app", "published", "owner", "modified"]
# Site setting that names the PLT AI Route of the Studio drafts. Without it only the AI step waits.
ROUTE_SETTING = "studio_drafts_route"
# Default Value parent that keeps the viewer roles of each published screen. Only publish_screen writes it.
AUDIENCE_PARENT = "platform_core.studio_audience"
# Studio methods that serve a page or an app to its viewers, with or without a `/v2` prefix.
VIEW_METHODS = {
	"frappe.studio.doctype.studio_page.studio_page.get_page": "page",
	"frappe.studio.api.get_island_app": "app",
}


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


class SiteAudiences:
	"""The roles that may view a published screen, as a Default Value outside every user's defaults."""

	def save(self, name, roles):
		page = store.stored_fields(PAGE_DOCTYPE, name, PAGE_FIELDS)
		if not page or not page.get("modified") or not page.get("published"):
			raise drafts.PublishRefusedError()
		grant = {"modified": str(page["modified"]), "roles": roles}
		frappe.db.set_default(name, json.dumps(grant), parent=AUDIENCE_PARENT)

	@staticmethod
	def _grant(saved):
		try:
			grant = json.loads(saved)
		except (ValueError, TypeError):
			return None, ()
		if not isinstance(grant, dict) or not isinstance(grant.get("modified"), str):
			return None, ()
		roles = grant.get("roles")
		if not isinstance(roles, list) or not all(isinstance(role, str) and role not in drafts.OPEN_ROLES for role in roles):
			return None, ()
		return grant["modified"], roles

	def get(self, name, page):
		stamp, roles = self._grant(frappe.db.get_defaults(parent=AUDIENCE_PARENT).get(name))
		return roles if stamp and stamp == str(page.get("modified")) else ()

	def visible_revisions(self, roles):
		for name, saved in frappe.db.get_defaults(parent=AUDIENCE_PARENT).items():
			stamp, audience = self._grant(saved)
			if stamp and roles.intersection(audience):
				yield name, stamp


class PublishPages:
	def get(self, name):
		return store.stored_fields(PAGE_DOCTYPE, name, PAGE_FIELDS)

	def publish(self, name):
		# Studio's own publish: draft blocks become the page blocks. The save checks the write right.
		frappe.get_doc(PAGE_DOCTYPE, name).publish()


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


@frappe.whitelist(methods=["POST"])
def publish_screen(page, roles, confirm=None):
	"""Publish a Corecore draft on a publisher's explicit request. Only the given roles view it."""
	access.require_human("studio_publish")
	denied = _("You cannot publish this page.", context=CONTEXT)
	if not isinstance(page, str) or not page:
		frappe.throw(denied, frappe.PermissionError)
	if not frappe.has_permission(PAGE_DOCTYPE, "write", page):
		frappe.throw(denied, frappe.PermissionError)
	service = drafts.StudioPublishService(
		pages=PublishPages(),
		audiences=SiteAudiences(),
		role_exists=lambda role: store.document_exists("Role", role),
	)
	try:
		if isinstance(roles, str):
			roles = json.loads(roles)
		return service.publish_screen(
			page, roles, confirm=confirm is True or confirm == "true", user_roles=frappe.get_roles(frappe.session.user)
		)
	except drafts.PublishRefusedError:
		frappe.throw(denied, frappe.PermissionError)
	except (drafts.InvalidDraftError, ValueError):
		frappe.throw(_("Choose the roles that may view the screen.", context=CONTEXT), frappe.ValidationError)


def guard_screen_views():
	"""before_request: Studio serves every published page to any signed-in user. A Corecore screen
	opens only to the roles saved by publish_screen. Other users get Studio's own "not found"."""
	request = getattr(frappe.local, "request", None)
	path = request.path if request is not None else ""
	form = frappe.form_dict or {}
	prefixes = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
	route = next((path[len(prefix):] for prefix in prefixes if path.startswith(prefix)), "")
	cmd = form.get("cmd")
	kind = (VIEW_METHODS.get(cmd) if isinstance(cmd, str) else None) or VIEW_METHODS.get(route)
	user = frappe.session.user
	if kind is None or user == "Administrator":
		return
	roles = frappe.get_roles(user)
	if kind == "app":
		app = str(form.get("app_name") or "")
		saved = store.stored_fields(APP_DOCTYPE, app, ["name"]) if app else None
		# The island lists every published page of the app, so only publishers open the Corecore one.
		if (saved["name"] if saved else app.strip().casefold()) == drafts.STUDIO_APP and not (
			drafts.PUBLISH_ROLES & set(roles)
		):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		return
	name = form.get("page_name")
	page = store.stored_fields(PAGE_DOCTYPE, name, PAGE_FIELDS) if isinstance(name, str) and name else None
	if page and not drafts.can_view_screen(page, user, roles=roles, audience=SiteAudiences().get(name, page)):
		frappe.throw(_("Page not found"), frappe.DoesNotExistError)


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
	roles = frappe.get_roles(user)
	if saved is None or drafts.can_see_page(saved, user, roles=roles):
		return True
	return ptype == "read" and drafts.can_view_screen(
		saved, user, roles=roles, audience=SiteAudiences().get(name, saved)
	)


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
	roles = set(frappe.get_roles(user))
	return drafts.list_condition(
		user, roles=roles, quote=frappe.db.escape, revisions=SiteAudiences().visible_revisions(roles)
	)
