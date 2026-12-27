"""G-138 help endpoints over the real HTTP path, with a field at permission level 1."""

import json
import os
from urllib.parse import quote, urlencode

import frappe
from frappe.defaults import get_defaults_for, set_user_default

from platform_core.shell.test_panel import PanelMetadata
from platform_core.tests.shell_http_fixture import DESK, DOCTYPE, READER, ShellHTTPFixture

FIELD_HELP = "/api/method/platform_core.api.help.get_field_help"
COVERAGE = "/api/method/platform_core.api.help.get_help_coverage"
COMPONENT_HELP = "/api/method/platform_core.api.help.get_component_help"
ROUTE_HELP = "/api/method/platform_core.api.help.get_route_help"
RELEASE_NOTES = "/api/method/platform_core.api.help.get_release_notes"
REPORT_TRANSLATION = "/api/method/platform_core.api.help.report_translation"
REVIEW_TRANSLATION = "/api/method/platform_core.api.help.review_translation_report"
TRANSLATION_QUALITY = "/api/method/platform_core.api.help.get_translation_quality"
TRANSLATION_REPORT = "PLT Translation Report"
REPORTED_TEXT = "Shell translation report sample"
COMPONENT_ID = "test-private-component"
PRIVATE_ROUTE = "/app/test-private-route/:name"
PRIVATE_HELP = "Tenant help for the private note."
RELEASE_VERSION_TR = "99.1.0"
RELEASE_VERSION_FALLBACK = "99.2.0"
RELEASE_NOTE_TR = "Turkish release note for 99.1.0."
RELEASE_NOTE_EN = "British English release note for 99.2.0."


def publish_topic(values):
	"""Insert a topic and publish it. A topic is published only after its review (AJA-6425)."""
	record = frappe.get_doc({**values, "status": "In Review"}).insert()
	record.status = "Published"
	return record.save()


class TestHelpHTTP(ShellHTTPFixture):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		frappe.db.delete("PLT Help Topic", {"document_type": DOCTYPE})
		previous_language = get_defaults_for("Administrator").get("language")
		set_user_default("language", "tr", user="Administrator")
		frappe.local.new_doc_templates.pop("PLT Help Topic", None)
		try:
			publish_topic(
				{
					"doctype": "PLT Help Topic",
					"title": "Private note",
					"layer": "Tenant",
					"target_type": "Field",
					"document_type": DOCTYPE,
					"fieldname": "private_note",
					"status": "Published",
					"content": PRIVATE_HELP,
				}
			)
		finally:
			set_user_default("language", previous_language, user="Administrator")
			frappe.local.new_doc_templates.pop("PLT Help Topic", None)
		publish_topic(
			{
				"doctype": "PLT Help Topic",
				"title": "Private component",
				"layer": "Tenant",
				"target_type": "Component",
				"component_id": COMPONENT_ID,
				"status": "Published",
				"target_roles": [{"role": "Shell Test Desk"}],
				"content": PRIVATE_HELP,
				"tour_url": "/test-tour",
				"doc_url": "https://docs.example.test/private",
				"support_url": "/test-support",
			}
		)
		publish_topic(
			{
				"doctype": "PLT Help Topic",
				"title": "Private page",
				"layer": "Tenant",
				"target_type": "Route",
				"route_pattern": PRIVATE_ROUTE,
				"status": "Published",
				"target_roles": [{"role": "Shell Test Desk"}],
				"content": PRIVATE_HELP,
				"doc_url": "https://docs.example.test/private-page",
			}
		)
		frappe.db.delete(
			"PLT Release Note",
			{"version": ["in", [RELEASE_VERSION_TR, RELEASE_VERSION_FALLBACK]]},
		)
		for version, language, content in (
			(RELEASE_VERSION_TR, "tr", RELEASE_NOTE_TR),
			(RELEASE_VERSION_TR, "en-GB", "British English release note for 99.1.0."),
			(RELEASE_VERSION_FALLBACK, "en-GB", RELEASE_NOTE_EN),
		):
			frappe.get_doc(
				{
					"doctype": "PLT Release Note",
					"version": version,
					"language": language,
					"content": content,
				}
			).insert()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete(TRANSLATION_REPORT, {"source_text": REPORTED_TEXT})
		frappe.db.delete("PLT Help Topic", {"document_type": DOCTYPE})
		frappe.db.delete("PLT Help Topic", {"component_id": COMPONENT_ID})
		frappe.db.delete("PLT Help Topic", {"route_pattern": PRIVATE_ROUTE})
		frappe.db.delete(
			"PLT Release Note",
			{"version": ["in", [RELEASE_VERSION_TR, RELEASE_VERSION_FALLBACK]]},
		)
		frappe.db.commit()
		super().tearDownClass()

	def field_help(self, sid, fieldname):
		return self.request(FIELD_HELP + "?" + urlencode({"doctype": DOCTYPE, "fieldname": fieldname}), sid)

	def test_get_field_help_guest_denied(self):
		status, _unused_headers, body = self.field_help(None, "private_note")
		self.assertEqual(status, 403)
		self.assertNotIn(PRIVATE_HELP, body.decode())

	def test_get_field_help_foreign_data_denied(self):
		# The desk user reads level 1, so the topic is shown.
		status, _unused_headers, body = self.field_help(self.desk_sid, "private_note")
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(body)["message"]["source"], "tenant")
		# The reader cannot read level 1, so neither the topic nor the description is shown.
		status, _unused_headers, body = self.field_help(self.reader_sid, "private_note")
		self.assertEqual(status, 200)
		message = json.loads(body)["message"]
		self.assertEqual(message["source"], "unavailable")
		self.assertIsNone(message["content"])
		self.assertNotIn(PRIVATE_HELP, body.decode())
		self.assertNotIn("Restricted note.", body.decode())

	def test_readable_field_falls_back_to_its_description_over_http(self):
		status, _unused_headers, body = self.field_help(self.reader_sid, "title")
		self.assertEqual(status, 200)
		message = json.loads(body)["message"]
		self.assertEqual((message["source"], message["content"]), ("description", "Public title."))

	def test_language_neutral_topic_is_returned_for_another_language(self):
		for language in ("en", "tr"):
			with self.subTest(language=language):
				status, _unused_headers, body = self.request(
					FIELD_HELP
					+ "?"
					+ urlencode({"doctype": DOCTYPE, "fieldname": "private_note", "language": language}),
					self.desk_sid,
				)
				self.assertEqual(status, 200)
				message = json.loads(body)["message"]
				self.assertEqual((message["source"], message["content"]), ("tenant", PRIVATE_HELP))

	def test_unknown_parameters_are_rejected(self):
		status, _unused_headers, _unused_body = self.request(
			FIELD_HELP + "?" + urlencode({"doctype": DOCTYPE, "fieldname": "title", "extra": "1"}),
			self.reader_sid,
		)
		self.assertEqual(status, 417)

	def test_get_help_coverage_guest_denied(self):
		status, _unused_headers, _unused_body = self.request(COVERAGE + "?app=platform_core")
		self.assertEqual(status, 403)

	def test_get_help_coverage_foreign_data_denied(self):
		# A desk user without the System Manager role cannot read the site-wide report.
		status, _unused_headers, body = self.request(COVERAGE + "?app=platform_core", self.desk_sid)
		self.assertEqual(status, 403)
		self.assertNotIn("missing", body.decode())

	def test_get_component_help_guest_denied(self):
		status, _headers, body = self.request(COMPONENT_HELP + "?component_id=" + COMPONENT_ID)
		self.assertEqual(status, 403)
		self.assertNotIn(PRIVATE_HELP, body.decode())

	def test_get_component_help_foreign_data_denied(self):
		path = COMPONENT_HELP + "?component_id=" + COMPONENT_ID
		status, _headers, body = self.request(path, self.desk_sid)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(body)["message"]["doc_url"], "https://docs.example.test/private")
		status, _headers, body = self.request(path, self.reader_sid)
		self.assertEqual(status, 200)
		self.assertIsNone(json.loads(body)["message"])
		self.assertNotIn(PRIVATE_HELP, body.decode())
		# A request cannot select a different tenant or impersonate another user.
		for parameter in ("tenant", "site", "user"):
			status, _headers, body = self.request(path + "&" + parameter + "=other", self.reader_sid)
			self.assertEqual(status, 417)
			self.assertNotIn(PRIVATE_HELP, body.decode())

	def test_get_route_help_guest_denied(self):
		status, _headers, _body = self.request(ROUTE_HELP + "?" + urlencode({"route": "/app/todo"}))
		self.assertEqual(status, 403)

	def test_get_route_help_foreign_data_denied(self):
		path = ROUTE_HELP + "?" + urlencode({"route": "/app/test-private-route/R-1"})
		status, _headers, body = self.request(path, self.desk_sid)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(body)["message"]["doc_url"], "https://docs.example.test/private-page")
		# A reader without the topic's role gets the generic answer, not the private page help.
		status, _headers, body = self.request(path, self.reader_sid)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(body)["message"]["source"], "none")
		self.assertNotIn(PRIVATE_HELP, body.decode())
		# A request cannot select a different tenant, user or support link.
		for parameter in ("tenant", "site", "user", "support_url"):
			status, _headers, body = self.request(path + "&" + parameter + "=other", self.reader_sid)
			self.assertEqual(status, 417)
			self.assertNotIn(PRIVATE_HELP, body.decode())

	def test_get_release_notes_guest_denied(self):
		status, _headers, body = self.request(RELEASE_NOTES)
		self.assertEqual(status, 403)
		self.assertNotIn(RELEASE_NOTE_TR, body.decode())
		self.assertNotIn(RELEASE_NOTE_EN, body.decode())

	def test_get_release_notes_foreign_data_denied(self):
		path = RELEASE_NOTES + "?" + urlencode({"language": "tr", "limit": 50})
		status, _headers, body = self.request(path, self.reader_sid)
		self.assertEqual(status, 200)
		notes_by_version = {
			note["version"]: note for note in json.loads(body)["message"]["notes"]
		}
		self.assertEqual(
			(notes_by_version[RELEASE_VERSION_TR]["language"], notes_by_version[RELEASE_VERSION_TR]["content"], notes_by_version[RELEASE_VERSION_TR]["fallback"]),
			("tr", RELEASE_NOTE_TR, False),
		)
		self.assertEqual(
			(notes_by_version[RELEASE_VERSION_FALLBACK]["language"], notes_by_version[RELEASE_VERSION_FALLBACK]["content"], notes_by_version[RELEASE_VERSION_FALLBACK]["fallback"]),
			("en-GB", RELEASE_NOTE_EN, True),
		)
		# Direct table access stays closed to non-admin users.
		for sid in (self.reader_sid, self.desk_sid):
			direct_status, _headers, _body = self.request(
				"/api/resource/" + quote("PLT Release Note"), sid
			)
			self.assertEqual(direct_status, 403)
		# A request cannot select a different tenant, site or user.
		for parameter in ("tenant", "site", "user"):
			refused_status, _headers, refused_body = self.request(
				path + "&" + parameter + "=other", self.reader_sid
			)
			self.assertEqual(refused_status, 417)
			self.assertNotIn(RELEASE_NOTE_TR, refused_body.decode())
			self.assertNotIn(RELEASE_NOTE_EN, refused_body.decode())

	def csrf_token(self, sid):
		status, _headers, body = self.request("/panel", sid)
		self.assertEqual(status, 200)
		return PanelMetadata(body).token

	def post(self, path, sid, form_values):
		headers = {"X-Frappe-CSRF-Token": self.csrf_token(sid)} if sid else {}
		return self.request(path, sid, method="POST", data=form_values, headers=headers)

	def report_sample(self, sid, **extra):
		values = {"source_text": REPORTED_TEXT, "language": "tr", "suggestion": "Ornek oneri", **extra}
		return self.post(REPORT_TRANSLATION, sid, values)

	def clear_reports(self):
		frappe.db.delete(TRANSLATION_REPORT, {"source_text": REPORTED_TEXT})
		frappe.db.commit()

	def test_report_translation_guest_denied(self):
		self.clear_reports()
		status, _headers, _body = self.report_sample(None)
		self.assertEqual(status, 403)
		self.assertFalse(frappe.db.exists(TRANSLATION_REPORT, {"source_text": REPORTED_TEXT}))

	def test_report_translation_foreign_data_denied(self):
		self.clear_reports()
		status, _headers, body = self.report_sample(self.reader_sid)
		self.assertEqual(status, 200)
		first = json.loads(body)["message"]
		self.assertEqual((first["status"], first["created"]), ("Open", True))
		self.assertEqual(frappe.db.get_value(TRANSLATION_REPORT, first["name"], "reported_by"), READER)
		# The same reader gets the same report back.
		status, _headers, body = self.report_sample(self.reader_sid)
		self.assertEqual(json.loads(body)["message"], {**first, "created": False})
		# Another account opens its own report. It never reaches the reader's report.
		status, _headers, body = self.report_sample(self.desk_sid)
		self.assertEqual(status, 200)
		other = json.loads(body)["message"]
		self.assertTrue(other["created"])
		self.assertNotEqual(other["name"], first["name"])
		self.assertEqual(frappe.db.get_value(TRANSLATION_REPORT, other["name"], "reported_by"), DESK)
		# A request cannot name another reporter or set the status.
		for parameter in ("reported_by", "status", "user"):
			status, _headers, _body = self.report_sample(self.reader_sid, **{parameter: DESK})
			self.assertEqual(status, 417)
		self.assertEqual(frappe.db.count(TRANSLATION_REPORT, {"source_text": REPORTED_TEXT}), 2)

	def test_review_translation_report_guest_denied(self):
		self.clear_reports()
		status, _headers, body = self.report_sample(self.reader_sid)
		name = json.loads(body)["message"]["name"]
		errors = json.dumps([{"error_type": "Accuracy", "severity": "Major"}])
		status, _headers, _body = self.post(REVIEW_TRANSLATION, None, {"report": name, "errors": errors})
		self.assertEqual(status, 403)
		self.assertEqual(frappe.db.get_value(TRANSLATION_REPORT, name, "status"), "Open")

	def test_review_translation_report_foreign_data_denied(self):
		self.clear_reports()
		status, _headers, body = self.report_sample(self.desk_sid)
		name = json.loads(body)["message"]["name"]
		errors = json.dumps([{"error_type": "Accuracy", "severity": "Critical"}])
		# Neither the reporter nor another panel account may score a report.
		for sid in (self.reader_sid, self.desk_sid):
			status, _headers, _body = self.post(REVIEW_TRANSLATION, sid, {"report": name, "errors": errors})
			self.assertEqual(status, 403)
		self.assertEqual(frappe.db.get_value(TRANSLATION_REPORT, name, "status"), "Open")

	def test_get_translation_quality_guest_denied(self):
		status, _headers, _body = self.request(TRANSLATION_QUALITY + "?language=tr")
		self.assertEqual(status, 403)

	def test_get_translation_quality_foreign_data_denied(self):
		self.clear_reports()
		self.report_sample(self.reader_sid)
		# Panel accounts cannot read the score, so they cannot learn about other people's reports.
		for sid in (self.reader_sid, self.desk_sid):
			status, _headers, body = self.request(TRANSLATION_QUALITY + "?language=tr", sid)
			self.assertEqual(status, 403)
			self.assertNotIn(READER, body.decode())

	def test_missing_component_returns_empty_help(self):
		status, _headers, body = self.request(
			COMPONENT_HELP + "?component_id=no-such-component", self.reader_sid
		)
		self.assertEqual(status, 200)
		self.assertIsNone(json.loads(body)["message"])

	def test_component_session_cannot_read_another_tenant_site(self):
		foreign_site = os.environ.get("PLT_HELP_FOREIGN_TEST_SITE")
		if not foreign_site:
			self.skipTest("Set PLT_HELP_FOREIGN_TEST_SITE to run the two-site session check.")
		self.assertEqual(foreign_site, "test-help-foreign.localhost")
		status, _headers, body = self.request(
			COMPONENT_HELP + "?component_id=" + COMPONENT_ID,
			self.desk_sid,
			headers={"Host": foreign_site},
		)
		self.assertIn(status, (401, 403))
		self.assertNotIn(PRIVATE_HELP, body.decode())
		self.assertNotIn("https://docs.example.test/private", body.decode())

	def test_same_component_identifier_keeps_each_tenants_content_separate(self):
		foreign_site = os.environ.get("PLT_HELP_FOREIGN_TEST_SITE")
		if not foreign_site:
			self.skipTest("Set PLT_HELP_FOREIGN_TEST_SITE to run the two-site content check.")
		self.assertEqual(foreign_site, "test-help-foreign.localhost")
		primary_site = self.site
		foreign_user = "foreign-help-reader@example.test"
		foreign_content = "Component help from the other tenant."
		try:
			frappe.destroy()
			frappe.init(site=foreign_site, sites_path=os.getcwd())
			frappe.connect()
			self.assertTrue(frappe.conf.allow_tests)
			frappe.set_user("Administrator")
			if not frappe.db.exists("User", foreign_user):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": foreign_user,
						"first_name": "Foreign help reader",
						"send_welcome_email": 0,
						"new_password": self.password,
						"roles": [{"role": "Desk User"}],
					}
				).insert()
			else:
				from frappe.utils.password import update_password

				update_password(foreign_user, self.password)
			frappe.db.delete("PLT Help Topic", {"component_id": COMPONENT_ID})
			publish_topic(
				{
					"doctype": "PLT Help Topic",
					"title": "Foreign component",
					"layer": "Tenant",
					"target_type": "Component",
					"component_id": COMPONENT_ID,
					"status": "Published",
					"content": foreign_content,
					"doc_url": "/foreign-docs",
				}
			)
			frappe.db.commit()
			type(self).site = foreign_site
			foreign_sid = self.login(foreign_user)
			path = COMPONENT_HELP + "?component_id=" + COMPONENT_ID
			status, _headers, body = self.request(path, foreign_sid)
			self.assertEqual(status, 200)
			self.assertEqual(json.loads(body)["message"]["content"], foreign_content)
			self.assertEqual(json.loads(body)["message"]["doc_url"], "/foreign-docs")
			self.assertNotIn(PRIVATE_HELP, body.decode())
			type(self).site = primary_site
			status, _headers, body = self.request(path, self.desk_sid)
			self.assertEqual(status, 200)
			self.assertEqual(json.loads(body)["message"]["content"], PRIVATE_HELP)
			self.assertNotIn(foreign_content, body.decode())
			self.assertNotIn("/foreign-docs", body.decode())
		finally:
			type(self).site = primary_site
			if frappe.local.site == foreign_site:
				frappe.set_user("Administrator")
				frappe.db.delete("PLT Help Topic", {"component_id": COMPONENT_ID})
				frappe.db.commit()
			frappe.destroy()
			frappe.init(site=primary_site, sites_path=os.getcwd())
			frappe.connect()
			frappe.set_user("Administrator")

	def test_component_input_is_validated(self):
		for query in (
			"",
			"?component_id=",
			"?component_id=" + "x" * 141,
			"?component_id=ok&language=" + "x" * 21,
		):
			status, _headers, _body = self.request(COMPONENT_HELP + query, self.reader_sid)
			self.assertEqual(status, 417)
