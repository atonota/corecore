"""G-138: field help on a real site, with Frappe's own field permission levels."""

import frappe
from frappe.defaults import get_defaults_for, set_user_default
from frappe.tests import IntegrationTestCase

from platform_core.shell.help import SUPPORT_URL_KEY, get_field_help, get_help_coverage, get_route_help

DOCTYPE = "ToDo"
USER = "help-reader@example.com"
OPEN_FIELD = "custom_help_open"
CLOSED_FIELD = "custom_help_closed"


class TestFieldHelp(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		for fieldname, permlevel in ((OPEN_FIELD, 0), (CLOSED_FIELD, 1)):
			if not frappe.db.exists("Custom Field", {"dt": DOCTYPE, "fieldname": fieldname}):
				frappe.get_doc(
					{
						"doctype": "Custom Field",
						"dt": DOCTYPE,
						"fieldname": fieldname,
						"label": fieldname,
						"fieldtype": "Data",
						"permlevel": permlevel,
						"description": f"Description of {fieldname}.",
						"insert_after": "description",
					}
				).insert()
		if not frappe.db.exists("User", USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": USER,
					"first_name": "Help Reader",
					"send_welcome_email": 0,
					"roles": [{"role": "Desk User"}],
				}
			).insert()
		frappe.clear_cache(doctype=DOCTYPE)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("PLT Help Topic", {"document_type": DOCTYPE})
		frappe.db.delete("PLT Help Topic", {"route_pattern": ["like", "/app/todo%"]})
		previous = frappe.local.conf.get(SUPPORT_URL_KEY)
		self.addCleanup(frappe.local.conf.__setitem__, SUPPORT_URL_KEY, previous)
		frappe.local.conf[SUPPORT_URL_KEY] = None

	def tearDown(self):
		frappe.set_user("Administrator")

	def add_topic(self, fieldname, status="Published", **values):
		# A topic is published only after its review, so a published topic is saved twice.
		record = frappe.get_doc(
			{
				"doctype": "PLT Help Topic",
				"title": f"Help for {fieldname}",
				"layer": "Tenant",
				"target_type": "Field",
				"document_type": DOCTYPE,
				"fieldname": fieldname,
				"status": "In Review" if status == "Published" else status,
				"content": f"Tenant help for {fieldname}.",
				**values,
			}
		).insert()
		if status == "Published":
			record.status = status
			record.save()
		return record

	def new_topic(self, status):
		return frappe.get_doc(
			{
				"doctype": "PLT Help Topic",
				"title": "Review flow",
				"layer": "Tenant",
				"target_type": "Field",
				"document_type": DOCTYPE,
				"fieldname": OPEN_FIELD,
				"status": status,
				"content": "Tenant help for the review flow.",
			}
		)

	def test_new_topic_cannot_start_as_published(self):
		with self.assertRaises(frappe.ValidationError):
			self.new_topic("Published").insert()
		self.assertFalse(frappe.db.exists("PLT Help Topic", {"title": "Review flow"}))

	def test_draft_topic_cannot_be_published_without_a_review(self):
		record = self.new_topic("Draft").insert()
		record.status = "Published"
		with self.assertRaises(frappe.ValidationError):
			record.save()
		self.assertEqual(frappe.db.get_value("PLT Help Topic", record.name, "status"), "Draft")
		frappe.set_user(USER)
		self.assertEqual(get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")["source"], "description")

	def test_reviewed_topic_is_published_and_stays_published_when_edited(self):
		record = self.new_topic("Draft").insert()
		record.status = "In Review"
		record.save()
		record.status = "Published"
		record.save()
		record.content = "Edited after publishing."
		record.save()
		self.assertEqual(frappe.db.get_value("PLT Help Topic", record.name, "status"), "Published")

	def test_archived_topic_needs_a_new_review_before_it_is_published_again(self):
		record = self.add_topic(OPEN_FIELD)
		record.status = "Archived"
		record.save()
		record.status = "Published"
		with self.assertRaises(frappe.ValidationError):
			record.save()
		# The refused save changed the record in memory. The stored record is read again.
		record.reload()
		self.assertEqual(record.status, "Archived")
		record.status = "In Review"
		record.save()
		record.status = "Published"
		record.save()

	def test_topic_fills_the_application_of_its_document_type(self):
		record = self.add_topic(OPEN_FIELD)
		self.assertEqual(record.app, "frappe")

	def test_topic_on_a_missing_field_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self.add_topic("no_such_field")

	def test_unsafe_help_links_cannot_be_saved(self):
		for fieldname in ("tour_url", "doc_url", "support_url"):
			for value in ("javascript:alert(1)", "//example.test", "/\\example.test", "http://example.test"):
				with self.subTest(fieldname=fieldname, value=value):
					record = self.add_topic(OPEN_FIELD)
					record.set(fieldname, value)
					with self.assertRaises(frappe.ValidationError):
						record.save()

	def test_blank_help_links_are_normalized_and_safe_links_are_saved(self):
		record = self.add_topic(OPEN_FIELD)
		record.update(
			{"tour_url": "  ", "doc_url": "https://docs.example.test/guide", "support_url": "/support"}
		)
		record.save()
		record.reload()
		self.assertFalse(record.tour_url)
		frappe.set_user(USER)
		answer = get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")
		self.assertIsNone(answer["tour_url"])
		self.assertEqual(answer["doc_url"], "https://docs.example.test/guide")
		self.assertEqual(answer["support_url"], "/support")

	def test_readable_field_returns_the_tenant_topic(self):
		record = self.add_topic(OPEN_FIELD)
		frappe.set_user(USER)
		answer = get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")
		self.assertEqual(answer["source"], "tenant")
		self.assertEqual(answer["topic"], record.name)
		self.assertEqual(answer["content"], f"Tenant help for {OPEN_FIELD}.")

	def test_empty_language_does_not_inherit_a_default(self):
		# The help contract defines an empty language as applying to every language.
		previous_language = get_defaults_for("Administrator").get("language")
		self.addCleanup(set_user_default, "language", previous_language, user="Administrator")
		set_user_default("language", "tr", user="Administrator")
		frappe.local.new_doc_templates.pop("PLT Help Topic", None)
		self.addCleanup(frappe.local.new_doc_templates.pop, "PLT Help Topic", None)
		for values in ({}, {"language": None}, {"language": ""}):
			with self.subTest(values=values):
				record = self.add_topic(OPEN_FIELD, **values)
				record.reload()
				self.assertFalse(record.language)
				frappe.set_user(USER)
				try:
					for language in ("en", "tr"):
						answer = get_field_help(DOCTYPE, OPEN_FIELD, USER, language)
						self.assertEqual(answer["source"], "tenant")
				finally:
					frappe.set_user("Administrator")

	def test_explicit_language_keeps_its_selection(self):
		record = self.add_topic(OPEN_FIELD, language="en")
		record.reload()
		self.assertEqual(record.language, "en")
		frappe.set_user(USER)
		self.assertEqual(get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")["source"], "tenant")
		self.assertEqual(get_field_help(DOCTYPE, OPEN_FIELD, USER, "tr")["source"], "description")

	def test_readable_field_falls_back_to_its_description(self):
		frappe.set_user(USER)
		answer = get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")
		self.assertEqual(answer["source"], "description")
		self.assertEqual(answer["content"], f"Description of {OPEN_FIELD}.")

	def test_field_at_an_unreadable_level_returns_no_help(self):
		self.add_topic(CLOSED_FIELD)
		frappe.set_user(USER)
		answer = get_field_help(DOCTYPE, CLOSED_FIELD, USER, "en")
		self.assertEqual(answer["source"], "unavailable")
		self.assertIsNone(answer["content"])

	def test_unknown_field_looks_like_an_unreadable_field(self):
		frappe.set_user(USER)
		answer = get_field_help(DOCTYPE, "no_such_field", USER, "en")
		self.assertEqual(answer["source"], "unavailable")

	def test_field_without_topic_takes_the_tenant_support_link(self):
		frappe.local.conf[SUPPORT_URL_KEY] = "/support/new"
		frappe.set_user(USER)
		self.assertEqual(get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")["support_url"], "/support/new")

	def test_blank_tenant_setting_returns_no_support_link(self):
		for setting in (None, "", "javascript:alert(1)"):
			with self.subTest(setting=setting):
				frappe.local.conf[SUPPORT_URL_KEY] = setting
				frappe.set_user(USER)
				self.assertIsNone(get_route_help("/app/todo", USER, "en")["support_url"])
				self.assertIsNone(get_field_help(DOCTYPE, OPEN_FIELD, USER, "en")["support_url"])
				frappe.set_user("Administrator")

	def test_route_topic_returns_text_and_three_links(self):
		record = frappe.get_doc(
			{
				"doctype": "PLT Help Topic",
				"title": "To do list",
				"layer": "Tenant",
				"target_type": "Route",
				"route_pattern": "/app/todo/:name",
				"status": "In Review",
				"content": "Open a task to edit it.",
				"tour_url": "/tours/todo",
				"doc_url": "https://docs.example.test/todo",
				"support_url": "/support/todo",
			}
		).insert()
		record.status = "Published"
		record.save()
		frappe.local.conf[SUPPORT_URL_KEY] = "/support/new"
		frappe.set_user(USER)
		answer = get_route_help("/app/todo/TD-0001", USER, "en")
		self.assertEqual(answer["topic"], record.name)
		self.assertEqual(answer["content"], "Open a task to edit it.")
		self.assertEqual(answer["tour_url"], "/tours/todo")
		self.assertEqual(answer["doc_url"], "https://docs.example.test/todo")
		self.assertEqual(answer["support_url"], "/support/todo")
		missing = get_route_help("/app/todo", USER, "en")
		self.assertEqual(missing["source"], "none")
		self.assertEqual(missing["support_url"], "/support/new")

	def test_invalid_route_is_rejected(self):
		for route in ("", "app/todo", "/app/to do", "/" + "a" * 600, None):
			with self.subTest(route=route), self.assertRaises(frappe.ValidationError):
				get_route_help(route, USER, "en")

	def test_coverage_report_is_for_the_system_manager(self):
		frappe.set_user(USER)
		with self.assertRaises(frappe.PermissionError):
			get_help_coverage("frappe")

	def test_coverage_report_counts_the_custom_fields(self):
		self.add_topic(OPEN_FIELD)
		report = get_help_coverage("frappe")
		self.assertGreater(report["total"], 0)
		self.assertNotIn({"doctype": DOCTYPE, "fieldname": OPEN_FIELD, "is_custom": True}, report["missing"])


class TestHelpHooks(IntegrationTestCase):
	def test_website_users_reach_field_help_but_not_the_coverage_report(self):
		allowed = frappe.get_hooks("website_user_allowed_methods")
		self.assertIn("platform_core.api.help.get_field_help", allowed)
		self.assertIn("platform_core.api.help.get_component_help", allowed)
		self.assertIn("platform_core.api.help.get_route_help", allowed)
		self.assertIn("platform_core.api.help.get_release_notes", allowed)
		self.assertNotIn("platform_core.api.help.get_help_coverage", allowed)
		for name in (
			"get_field_help",
			"get_component_help",
			"get_route_help",
			"get_release_notes",
			"get_help_coverage",
		):
			self.assertIn(frappe.get_attr(f"platform_core.api.help.{name}"), frappe.whitelisted, name)
