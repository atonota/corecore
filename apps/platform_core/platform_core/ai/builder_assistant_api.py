# SPDX-License-Identifier: MIT
"""Site adapters and endpoints of the Builder assistant (CC-P395).

The service is `platform_core.ai.builder_assistant`. Frappe Builder is optional: this module
reads its DocTypes and calls its own methods only when it is installed. No Builder file changes.
"""

import frappe
from frappe import _
from frappe.utils import get_url, now

from platform_core.ai import access, store
from platform_core.ai import builder_assistant as assistant
from platform_core.ai.errors import CONTEXT

BOB_SWITCH_KEY = "platform_core_builder_bob_enabled"
PAGE_DOCTYPE = "Builder Page"
AI_SETTINGS = "PLT AI Settings"
# Site setting that names the PLT AI Route of the assistant. Without it only the AI step waits.
ROUTE_SETTING = "builder_assistant_route"
# Key of the page release rows in Frappe "Version" data (CC-P438).
RELEASE_KEY = "platform_core_builder_release"
LINKS_SAVEPOINT = "builder_language_links"


class SitePages:
	"""Builder Page records. Frappe checks the caller's own create and write rights."""

	def create_draft(self, route, title, language, draft_blocks):
		page = frappe.get_doc(
			{
				"doctype": PAGE_DOCTYPE,
				"page_title": title,
				"route": route,
				"language": language,
				"draft_blocks": draft_blocks,
				"blocks": "[]",
				"published": 0,
				"staging": 0,
			}
		).insert()
		return page.name

	def get(self, name):
		if not isinstance(name, str) or not name:
			return None
		try:
			return frappe.get_doc(PAGE_DOCTYPE, name)
		except frappe.DoesNotExistError:
			return None

	def publish(self, name):
		page = frappe.get_doc(PAGE_DOCTYPE, name)
		page.check_permission("write")
		# Builder's own method moves the draft blocks live and records the publish time.
		return page.publish()

	def versions(self, name):
		"""Pages with the same "<language>/<slug>" slug are the language versions of one page."""
		slug = assistant.slug_of(frappe.get_doc(PAGE_DOCTYPE, name).route)
		if slug is None:
			return []
		# list-limit: one row per language of one page; a partial list would drop hreflang links.
		rows = frappe.get_list(
			PAGE_DOCTYPE,
			filters={"route": ["like", f"%/{slug}"]},
			fields=["name", "route", "published"],
		)
		return [row for row in rows if assistant.slug_of(row["route"]) == slug]

	def live_blocks(self, name):
		return frappe.get_doc(PAGE_DOCTYPE, name).blocks

	def set_live_blocks(self, name, blocks):
		page = frappe.get_doc(PAGE_DOCTYPE, name)
		# The same fields as Builder's own publish, which would put the draft blocks live instead.
		page.blocks, page.published, page.staging, page.published_at = blocks, 1, 0, now()
		page.save()
		return page.route

	def set_language_links(self, name, links):
		"""Renew the links of one page. A page that cannot be saved keeps its old links.

		The user may have no write right on another language page, or someone may have just saved it.
		That must not undo the approved publish, so the error is logged and the publish goes on.
		"""
		messages = list(getattr(frappe.local, "message_log", None) or [])
		frappe.db.savepoint(LINKS_SAVEPOINT)
		queued = len(frappe.db.after_commit)
		try:
			self._save_language_links(name, links)
		except frappe.QueryDeadlockError:
			# MariaDB already dropped the transaction, and the publish with it.
			raise
		except Exception as failure:
			# A rollback to a savepoint keeps the queued notices of the failed save.
			frappe.db.after_commit.truncate(queued)
			frappe.db.rollback(save_point=LINKS_SAVEPOINT)
			frappe.local.message_log = messages
			frappe.log_error(
				title=_("The language links of a page could not be renewed.", context=CONTEXT),
				message=type(failure).__name__,
				reference_doctype=PAGE_DOCTYPE,
				reference_name=name,
			)
		frappe.db.release_savepoint(LINKS_SAVEPOINT)

	def _save_language_links(self, name, links):
		page = frappe.get_doc(PAGE_DOCTYPE, name)
		if not page.meta.has_field("head_html"):
			return
		head = assistant.with_language_links(page.head_html, links, get_url())
		if head != (page.head_html or ""):
			page.head_html = head
			page.save()


class SiteHistory:
	"""Publish and restore rows of a page, kept as Frappe "Version" rows of the Builder Page."""

	def append(self, page, entry):
		return store.insert_page_release(PAGE_DOCTYPE, page, RELEASE_KEY, entry)

	def entries(self, page):
		return store.page_releases(PAGE_DOCTYPE, page, RELEASE_KEY)


class SiteLedger:
	"""The signed-in user's row count in the gateway usage log. Every gateway attempt commits one row.

	Another user's call during the probe must not look like Bob's call, so only own rows count.
	"""

	def count(self):
		# A new transaction also reads the rows that the gateway committed in this request.
		access.commit_own_writes()
		return store.count_usage_logs(frappe.session.user)


class SiteBobSwitch:
	"""Bob is closed until a probe shows its call in the gateway ledger."""

	def is_enabled(self):
		return frappe.db.get_default(BOB_SWITCH_KEY) == "1"

	def set_enabled(self, enabled):
		frappe.db.set_default(BOB_SWITCH_KEY, "1" if enabled else "0")


def gateway_model(route):
	from platform_core.model_gateway import api

	def complete(messages, schema):
		return api.complete(route, messages, schema=schema, limit=2048)

	return complete


def site_bob_call(messages):
	"""One plain completion through Bob's own model adapter and Builder's default model."""
	from builder.ai import llm

	model = frappe.db.get_single_value("Builder Settings", "default_ai_model")
	return llm.complete(model, messages, {}, stream=False)


def service(route=None):
	return assistant.BuilderAssistant(
		pages=SitePages(),
		model=gateway_model(route),
		ledger=SiteLedger(),
		switch=SiteBobSwitch(),
		history=SiteHistory(),
		clock=now,
	)


def guard_bob_requests():
	"""before_request: refuse Bob's methods while Bob is closed. Manual editing still runs."""
	request = getattr(frappe.local, "request", None)
	path = request.path if request is not None else ""
	if assistant.is_bob_request(path, dict(frappe.form_dict or {})) and not SiteBobSwitch().is_enabled():
		frappe.throw(
			_("The Builder assistant is closed on this site. Edit the page by hand.", context=CONTEXT),
			frappe.PermissionError,
		)


@frappe.whitelist(methods=["POST"])
def draft_page(description, language, slug):
	"""Draft a Builder page for one language from a description. Visitors cannot see the draft."""
	access.require_human("builder_draft")
	if not frappe.has_permission(PAGE_DOCTYPE, "create"):
		frappe.throw(_("You cannot create pages.", context=CONTEXT), frappe.PermissionError)
	route = frappe.conf.get(ROUTE_SETTING)
	try:
		if not route:
			raise assistant.AssistantDisabledError()
		return service(route).draft_page(description, language=language, slug=slug)
	except assistant.AssistantDisabledError:
		frappe.throw(
			_("The Builder assistant is closed on this site. Edit the page by hand.", context=CONTEXT),
			frappe.PermissionError,
		)
	except assistant.InvalidDraftError:
		frappe.throw(_("The page draft is not valid.", context=CONTEXT), frappe.ValidationError)


@frappe.whitelist(methods=["POST"])
def probe_bob():
	"""Let Bob make one call. Bob stays open only if the call shows in the gateway ledger."""
	frappe.only_for("System Manager")
	# Opening or closing Bob changes an AI setting of the site.
	if not frappe.has_permission(AI_SETTINGS, "write"):
		frappe.throw(_("You cannot change the AI settings.", context=CONTEXT), frappe.PermissionError)
	access.require_human("builder_probe")
	access.require_clean_transaction()
	return service().probe_bob(site_bob_call)


@frappe.whitelist(methods=["POST"])
def publish_page(page):
	"""Publish one language page after a human approves it. Works while Bob is closed."""
	access.require_human("builder_publish")
	found = SitePages().get(page)
	if found is None:
		frappe.throw(_("You cannot publish this page.", context=CONTEXT), frappe.PermissionError)
	found.check_permission("write")
	return service().publish(found.name, approved_by_human=True, can_publish=True, actor=frappe.session.user)


@frappe.whitelist(methods=["POST"])
def restore_page(page, version):
	"""Bring an earlier published version of one language page back live. The restore is recorded."""
	access.require_human("builder_restore")
	found = SitePages().get(page)
	if found is None:
		frappe.throw(_("You cannot publish this page.", context=CONTEXT), frappe.PermissionError)
	found.check_permission("write")
	try:
		return service().restore(
			found.name, version, approved_by_human=True, can_publish=True, actor=frappe.session.user
		)
	except assistant.InvalidDraftError:
		frappe.throw(_("This page has no such published version.", context=CONTEXT), frappe.ValidationError)
