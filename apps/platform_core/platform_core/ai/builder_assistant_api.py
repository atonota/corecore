# SPDX-License-Identifier: MIT
"""Site adapters and endpoints of the Builder assistant (CC-P395).

The service is `platform_core.ai.builder_assistant`. Frappe Builder is optional: this module
reads its DocTypes and calls its own methods only when it is installed. No Builder file changes.
"""

import frappe
from frappe import _

from platform_core.ai import access
from platform_core.ai import builder_assistant as assistant
from platform_core.ai.errors import CONTEXT

BOB_SWITCH_KEY = "platform_core_builder_bob_enabled"
PAGE_DOCTYPE = "Builder Page"
USAGE_LOG = "PLT AI Usage Log"
AI_SETTINGS = "PLT AI Settings"
# Site setting that names the PLT AI Route of the assistant. Without it only the AI step waits.
ROUTE_SETTING = "builder_assistant_route"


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


class SiteLedger:
	"""The signed-in user's row count in the gateway usage log. Every gateway attempt commits one row.

	Another user's call during the probe must not look like Bob's call, so only own rows count.
	"""

	def count(self):
		frappe.db.commit()  # nosemgrep: read rows that the gateway committed in this request
		return frappe.db.count(USAGE_LOG, {"user": frappe.session.user})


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
		pages=SitePages(), model=gateway_model(route), ledger=SiteLedger(), switch=SiteBobSwitch()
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
	return {"route": service().publish(found.name, approved_by_human=True, can_publish=True)}
