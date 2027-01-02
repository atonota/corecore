# SPDX-License-Identifier: MIT
"""CC-P394 endpoint and permission hook of the Studio drafts, run through the real adapter module.

The endpoint refuses a guest and a user without rights before any model call or page write. The
permission hook judges the stored page, so a write cannot open a foreign draft by changing it.
A stand-in Frappe module replaces the site. No model provider and no Studio site is reached.
"""

import ast
import importlib
import json
import sqlite3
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
		site.DoesNotExistError = LookupError
		site.form_dict = {}
		site.local = SimpleNamespace(request=SimpleNamespace(path="/"))
		defaults = self.defaults = {}
		site.db = SimpleNamespace(
			set_default=lambda key, saved, parent: defaults.__setitem__((parent, key), saved),
			get_default=lambda key, parent: defaults.get((parent, key)),
			get_defaults=lambda parent: {name: grant for (scope, name), grant in defaults.items() if scope == parent},
			escape=lambda literal: "'" + literal.replace("'", "''") + "'",
		)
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
		gateway_api.Denied = type("Denied", (Exception,), {})
		self.refusal = gateway_api.Denied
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

	def test_draft_screen_title_is_unique_and_fits_a_folder_name(self):
		self.site.session.user = OWNER
		self.model.return_value = {"text": json.dumps(dict(ANSWER, title="Giriş/Çıkış \\ " + "x" * 120))}
		titles = []
		for _round in range(2):
			self.api.draft_screen("A form to ask for leave")
			written = self.site.get_doc.call_args.kwargs
			titles.append(written["page_title"])
			self.assertTrue(written["tab_title"].startswith("Giriş/Çıkış"))
			self.assertRegex(written["route"], r"^/draft-[0-9a-f]{6}$")
		self.assertNotEqual(titles[0], titles[1])
		for title in titles:
			self.assertTrue(title.startswith("Giriş Çıkış"), title)
			self.assertNotRegex(title, r"[/\\\\]")
			self.assertLessEqual(len(title), 140)

	def test_draft_screen_gateway_refusal_is_a_plain_error_and_writes_nothing(self):
		self.site.session.user = OWNER
		self.model.side_effect = self.refusal("quota")
		with self.assertRaisesRegex(PermissionError, "refused the draft"):
			self.api.draft_screen("A form to ask for leave")
		self.site.get_doc.assert_not_called()


class StudioAppRenameHookTests(StudioDraftsApiCase):
	"""Frappe moves every page of a renamed app without the page hook. The drafts would open."""

	def rename(self, name, new, merge=False):
		# `rename` can run on a document that the caller built, so `name` is the caller's spelling.
		return self.api.keep_app_name(SimpleNamespace(name=name), "before_rename", name, new, merge)

	def test_the_corecore_app_keeps_its_name(self):
		for name, new, merge in (
			("corecore", "x", False),
			("Corecore", "x", False),
			("corecore ", "sales", True),
			("sales", "corecore", True),
			("sales", "CoreCore ", True),
		):
			with self.subTest(name=name, new=new), self.assertRaises(PermissionError):
				self.rename(name, new, merge)

	def test_the_saved_record_decides_and_not_the_spelling_of_the_caller(self):
		# The database ignores accents and invisible characters when it compares two names.
		for spelling in ("córecore", "core​core", "ｃorecore"):
			self.stored[spelling] = {"name": "corecore"}
			for name, new, merge in ((spelling, "x", False), ("sales", spelling, True)):
				with self.subTest(name=ascii(name), new=ascii(new)), self.assertRaises(PermissionError):
					self.rename(name, new, merge)

	def test_another_app_may_be_renamed(self):
		self.stored["sales"] = {"name": "sales"}
		self.assertIsNone(self.rename("sales", "shop"))

	def test_hooks_file_connects_every_hook(self):
		tree = ast.parse((APP / "platform_core/hooks.py").read_text(encoding="utf-8"))
		wanted = {"doc_events", "has_permission", "permission_query_conditions"}
		hooks = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and node.targets[0].id in wanted
		}
		self.assertEqual(hooks["doc_events"]["Studio App"], {"before_rename": [f"{MODULE}.keep_app_name"]})
		self.assertEqual(hooks["has_permission"]["Studio Page"], f"{MODULE}.has_permission")
		self.assertEqual(hooks["permission_query_conditions"]["Studio Page"], f"{MODULE}.query_conditions")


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

	def test_only_another_app_keeps_the_original_published_rule(self):
		self.stored["page-1"] = dict(self.DRAFT, published=1)
		self.assertFalse(self.allowed(OTHER, "read", published=0))
		self.stored["page-1"] = dict(self.DRAFT, studio_app="sales")
		self.assertTrue(self.allowed(OTHER, published=0))

	def test_new_page_has_no_stored_draft_to_protect(self):
		self.assertTrue(self.allowed(OTHER, "create", name=None, owner=OTHER))
		self.assertTrue(self.allowed(OTHER, "create", name="page-2", owner=OTHER))


class PublishScreenEndpointTests(StudioDraftsApiCase):
	"""CC-P394-B through the endpoint and the before_request guard of the Studio view methods."""

	GET_PAGE = "/api/method/frappe.studio.doctype.studio_page.studio_page.get_page"

	def setUp(self):
		super().setUp()
		self.stored["page-1"] = {"studio_app": "corecore", "published": 0, "owner": OWNER}
		self.roles.update({"hr@example.test": ["HR User"], OTHER: ["Studio User", "Sales User"]})
		self.page = self.site.get_doc.return_value
		self.page.publish.side_effect = lambda: self.stored["page-1"].update(published=1, modified="2027-01-02 10:00:00")

	def publish(self, user, roles='["HR User"]', confirm="true"):
		self.site.session.user = user
		return self.api.publish_screen("page-1", roles, confirm)

	def view(self, user, path=GET_PAGE, **form):
		self.site.session.user = user
		self.site.local.request.path = path
		self.site.form_dict = form or {"app_name": "corecore", "page_name": "page-1"}
		self.api.guard_screen_views()

	def test_publish_then_only_the_allowed_role_views_the_screen(self):
		self.assertEqual(self.publish("boss@example.test")["roles"], ["HR User"])
		self.site.get_doc.assert_called_once_with("Studio Page", "page-1")
		self.page.publish.assert_called_once_with()
		self.site.has_permission.assert_called_once_with("Studio Page", "write", "page-1")
		self.view("hr@example.test")
		self.view("hr@example.test", self.GET_PAGE.replace("/api/", "/api/v2/"))
		for user in (OTHER, "Guest"):
			with self.subTest(user=user), self.assertRaises(LookupError):
				self.view(user)
		with self.assertRaises(PermissionError):
			self.view(OTHER, "/api/method/frappe.studio.api.get_island_app", app_name="corecore")
		self.view(OTHER, "/api/method/frappe.client.get_list", doctype="ToDo")

	def assert_nothing_published(self):
		self.page.publish.assert_not_called()
		self.assertEqual((self.stored["page-1"]["published"], self.defaults), (0, {}))

	def test_numeric_confirmation_is_refused_before_writing(self):
		for confirm in (1, 1.0):
			with self.subTest(confirm=confirm), self.assertRaises(PermissionError):
				self.publish("boss@example.test", confirm=confirm)
		self.assert_nothing_published()

	def test_view_permission_applies_to_each_method_route(self):
		self.publish("boss@example.test")
		for path in (self.GET_PAGE, self.GET_PAGE.replace("/api/", "/api/v1/"), self.GET_PAGE.replace("/api/", "/api/v2/")):
			with self.subTest(path=path), self.assertRaises(LookupError):
				self.view(OTHER, path)
		with self.assertRaises(LookupError):
			self.view(OTHER, "/", cmd=self.GET_PAGE.removeprefix("/api/method/"), page_name="page-1")

	def check_read_and_list(self, user, expected):
		doc = Page(name="page-1")
		self.assertEqual(self.api.has_permission(doc, ptype="read", user=user), expected)
		where = self.api.query_conditions(user)
		db = sqlite3.connect(":memory:")
		self.addCleanup(db.close)
		db.execute("CREATE TABLE `tabStudio Page` (name, owner, studio_app, published, modified)")
		db.execute("INSERT INTO `tabStudio Page` VALUES ('page-1', :owner, :studio_app, :published, :modified)", self.stored["page-1"])
		self.assertEqual(bool(db.execute("SELECT name FROM `tabStudio Page` WHERE " + where).fetchall()), expected)

	def test_record_list_and_direct_view_require_the_same_approved_revision(self):
		self.publish("boss@example.test")
		self.check_read_and_list(OTHER, False)
		self.check_read_and_list("hr@example.test", True)
		self.assertFalse(self.api.has_permission(Page(name="page-1"), ptype="write", user="hr@example.test"))
		self.stored["page-1"]["modified"] = "2027-01-02 11:00:00"
		self.check_read_and_list("hr@example.test", False)
		with self.assertRaises(LookupError):
			self.view("hr@example.test")
		self.view(OWNER)
		self.defaults.clear()
		self.check_read_and_list("hr@example.test", False)

	def test_publish_screen_guest_denied(self):
		with self.assertRaises(PermissionError):
			self.publish("Guest")
		self.assert_nothing_published()

	def test_publish_screen_foreign_data_denied(self):
		self.site.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.publish(OTHER)
		self.site.has_permission.assert_called_once_with("Studio Page", "write", "page-1")
		self.assert_nothing_published()

	def test_publish_by_studio_user_or_without_explicit_request_is_refused(self):
		for user, confirm in ((OWNER, "true"), ("boss@example.test", None)):
			with self.subTest(user=user, confirm=confirm), self.assertRaises(PermissionError):
				self.publish(user, confirm=confirm)
		with self.assertRaises(ValueError):
			self.publish("boss@example.test", roles="HR User")
		self.site.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self.publish("boss@example.test")
		self.assert_nothing_published()
		with self.assertRaises(LookupError):
			self.view("hr@example.test")

	def test_hooks_file_guards_the_studio_view_methods(self):
		tree = ast.parse((APP / "platform_core/hooks.py").read_text(encoding="utf-8"))
		hooks = [node for node in tree.body if isinstance(node, ast.Assign) and node.targets[0].id == "before_request"]
		self.assertIn(f"{MODULE}.guard_screen_views", ast.literal_eval(hooks[0].value))


if __name__ == "__main__":
	unittest.main()
