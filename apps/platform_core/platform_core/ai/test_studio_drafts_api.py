# SPDX-License-Identifier: MIT
"""CC-P394 endpoint and permission hook of the Studio drafts, run through the real adapter module.

The endpoint refuses a guest and a user without rights before any model call or page write. The
permission hook judges the stored page, so a write cannot open a foreign draft by changing it.
A stand-in Frappe module replaces the site. No model provider and no Studio site is reached.
"""

import importlib
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

MODULE = "platform_core.ai.studio_drafts_api"
OWNER = "owner@example.test"
OTHER = "other@example.test"
ANSWER = {"title": "Leave request", "components": [{"type": "Button", "props": {"label": "Send"}}]}


class Page(dict):
	"""The parts of a Frappe document that the hook may read."""

	def as_dict(self):
		return dict(self)


class StudioDraftsApiCase(unittest.TestCase):
	def setUp(self):
		site = ModuleType("frappe")
		site.whitelist = lambda **options: lambda fn: fn
		site._ = lambda text, context=None: text
		site.PermissionError = PermissionError
		site.ValidationError = ValueError
		site.session = SimpleNamespace(user="Guest")
		site.conf = {"studio_drafts_route": "studio-route"}
		site.get_doc = Mock()
		site.get_doc.return_value.insert.return_value.name = "page-1"
		site.has_permission = Mock(return_value=True)
		site.get_roles = lambda user: self.roles.get(user, ["Studio User"])

		def throw(message, exc=ValueError):
			raise exc(message)

		site.throw = throw
		self.site = site
		self.roles = {"boss@example.test": ["System Manager"]}
		self.stored = {}
		access = ModuleType("platform_core.ai.access")

		def require_human(stage, **options):
			# Like the real check: a guest has no human session.
			if site.session.user == "Guest":
				raise PermissionError("not_human_session")

		access.require_human = Mock(side_effect=require_human)
		errors = ModuleType("platform_core.ai.errors")
		errors.CONTEXT = "platform_core.ai"
		store = ModuleType("platform_core.ai.store")
		store.document_exists = Mock(return_value=True)
		store.stored_fields = Mock(side_effect=lambda doctype, name, fields: self.stored.get(name))
		self.store = store
		self.model = Mock(return_value={"text": json.dumps(ANSWER)})
		gateway_api = ModuleType("platform_core.model_gateway.api")
		gateway_api.complete = self.model
		modules = patch.dict(
			sys.modules,
			{
				"frappe": site,
				"platform_core.ai.access": access,
				"platform_core.ai.errors": errors,
				"platform_core.ai.store": store,
				"platform_core.model_gateway.api": gateway_api,
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		sys.modules.pop(MODULE, None)
		self.addCleanup(sys.modules.pop, MODULE, None)
		# `from package import module` would return the copy of an earlier test.
		self.api = importlib.import_module(MODULE)


class DraftScreenEndpointTests(StudioDraftsApiCase):
	def assert_nothing_sent_or_written(self):
		self.model.assert_not_called()
		self.site.get_doc.assert_not_called()

	def test_draft_screen_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.api.draft_screen("A form to ask for leave")
		self.assert_nothing_sent_or_written()

	def test_draft_screen_foreign_data_denied(self):
		self.site.session.user = OTHER
		self.site.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.api.draft_screen("A form to ask for leave")
		self.site.has_permission.assert_called_once_with("Studio Page", "create")
		self.assert_nothing_sent_or_written()

	def test_draft_screen_writes_one_unpublished_page(self):
		self.site.session.user = OWNER
		answer = self.api.draft_screen("A form to ask for leave")
		self.assertEqual(answer, {"page": "page-1", "status": "draft", "published": 0})
		self.store.document_exists.assert_called_once_with("Studio App", "corecore")
		self.site.get_doc.assert_called_once()
		written = self.site.get_doc.call_args.kwargs
		self.assertEqual(
			(written["doctype"], written["studio_app"], written["published"], written["blocks"]),
			("Studio Page", "corecore", 0, "[]"),
		)


class DraftPermissionHookTests(StudioDraftsApiCase):
	"""Frappe passes the changed document to the hook on save. Only the stored page counts."""

	DRAFT = {"studio_app": "corecore", "published": 0, "owner": OWNER}

	def allowed(self, user, ptype="write", name="page-1", **changes):
		doc = Page({"name": name, **self.DRAFT, **changes})
		return self.api.has_permission(doc, ptype=ptype, user=user)

	def test_foreign_draft_cannot_be_opened_by_the_write_itself(self):
		self.stored["page-1"] = dict(self.DRAFT)
		for changes in (
			{},
			{"published": 1},
			{"studio_app": "sales"},
			{"studio_app": None},
			{"owner": OTHER},
		):
			for ptype in ("read", "write", "delete"):
				with self.subTest(changes=changes, ptype=ptype):
					self.assertFalse(self.allowed(OTHER, ptype, **changes))

	def test_owner_publisher_and_administrator_keep_the_draft(self):
		self.stored["page-1"] = dict(self.DRAFT)
		for user in (OWNER, "boss@example.test", "Administrator"):
			with self.subTest(user=user):
				self.assertTrue(self.allowed(user, published=1))

	def test_published_and_other_app_pages_keep_studio_rules(self):
		for stored in (dict(self.DRAFT, published=1), dict(self.DRAFT, studio_app="sales")):
			self.stored["page-1"] = stored
			with self.subTest(stored=stored):
				self.assertTrue(self.allowed(OTHER, published=0))

	def test_new_page_has_no_stored_draft_to_protect(self):
		self.assertTrue(self.allowed(OTHER, "create", name=None, owner=OTHER))
		self.assertTrue(self.allowed(OTHER, "create", name="page-2", owner=OTHER))


if __name__ == "__main__":
	unittest.main()
