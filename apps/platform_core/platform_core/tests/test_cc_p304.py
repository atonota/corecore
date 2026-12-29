# SPDX-License-Identifier: MIT
"""CC-P304: a tenant writes its own words for the product's terms.

- CC-P304-A: a "Tenant Admin" writes a term. The next bootstrap carries it without a build.
- CC-P304-B: a tenant member calls the same endpoint. The endpoint returns 403.
- CC-P304-C: the manager tries to replace a critical message. The endpoint returns 422 and writes
  no record.
- CC-P304-D: two tenants write the same term differently. Each tenant sees only its own text.

A, B and C call the HTTP endpoints of this site with a real session, as the panel does. Each
tenant is its own Frappe site, so D runs two sites on one worker with local stand-ins for their
databases, the way `test_cc_196` does. No test reaches a real service.
"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.core.doctype.translation.translation import clear_user_translation_cache
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import tenant_admin, term_overrides
from platform_core.access.tests.base import PASSWORD
from platform_core.shell import cache
from platform_core.shell import term_overrides as shell_terms

API = "/api/method/platform_core.api.customization."
BOOTSTRAP = "/api/method/platform_core.api.shell.get_bootstrap"
ADMIN = "cc-p304.admin@example.test"
MEMBER = "cc-p304.member@example.test"
ASSISTANT = "cc-p304.assistant@example.test"
LANGUAGE = "tr"
SOURCE = "Customer"
TERM = "Hasta"
# A backend place of contracts/critical_messages.json (auth.session_expired).
CRITICAL = "Log in to access this resource."


def ensure_user(email: str, roles: list[str]) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			doctype="User",
			email=email,
			first_name=email.split("@")[0],
			send_welcome_email=0,
			language=LANGUAGE,
		).insert()
	user = frappe.get_doc("User", email)
	user.language = LANGUAGE
	user.set("roles", [{"role": role} for role in roles])
	user.save()
	update_password(email, PASSWORD)


class TestTermOverrideEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		tenant_admin.ensure_permissions()
		frappe.db.set_value("Language", LANGUAGE, "enabled", 1)
		ensure_user(ADMIN, [tenant_admin.ROLE])
		ensure_user(MEMBER, [])
		ensure_user(ASSISTANT, ["Tenant Admin Assistant"])
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def setUp(self):
		super().setUp()
		# `origin/main` defines `session_locale.user_region` twice (CC-P275 and CC-P276). The second
		# definition replaces the first, so `get_locale` stops every bootstrap with a TypeError.
		# This task does not own that module. The locale is a fixed stand-in here; the terms are real.
		locale = patch("platform_core.shell.bootstrap.get_locale", return_value={"language_tag": "tr-TR"})
		locale.start()
		self.addCleanup(locale.stop)
		frappe.set_user("Administrator")
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDown()

	@staticmethod
	def clean():
		frappe.db.delete("Translation", {"source_text": ["in", [SOURCE, SOURCE.lower(), CRITICAL]]})
		# A direct delete skips the record hooks. The next bootstrap must not serve old terms.
		cache.bump_permission_version()
		clear_user_translation_cache(LANGUAGE)

	# --- request helpers ---

	def send(self, client, method: str, path: str, **params):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers, "base_url": f"http://{self.site}"}
		if method == "GET":
			kwargs["query_string"] = params
		else:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(params)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, user: str):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", usr=user, pwd=PASSWORD)
		self.assertEqual(response.status_code, 200, response.data[:300])
		return client

	def bootstrap_terms(self, client) -> dict:
		response = self.send(client, "GET", BOOTSTRAP)
		self.assertEqual(response.status_code, 200, response.data[:300])
		return response.json["message"]["terms"]

	def records(self, source: str) -> list:
		return frappe.get_all(
			"Translation", filters={"source_text": source}, fields=["language", "translated_text"]
		)

	# --- CC-P304-A ---

	def test_a_admin_term_reaches_the_next_bootstrap(self):
		client = self.login(ADMIN)
		before = self.bootstrap_terms(client)
		self.assertEqual(before["language"], LANGUAGE)
		self.assertNotIn(SOURCE, [row["source_text"] for row in before["overrides"]])

		response = self.send(
			client,
			"POST",
			API + "set_term_override",
			source_text=SOURCE,
			translated_text=TERM,
			language=LANGUAGE,
		)
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(
			response.json["message"],
			{"language": LANGUAGE, "source_text": SOURCE, "translated_text": TERM, "context": None},
		)
		self.assertEqual(self.records(SOURCE), [{"language": LANGUAGE, "translated_text": TERM}])

		after = self.bootstrap_terms(client)
		self.assertIn({"source_text": SOURCE, "context": None, "translated_text": TERM}, after["overrides"])
		self.assertNotEqual(after["version"], before["version"])

		listed = self.send(client, "GET", API + "list_term_overrides", language=LANGUAGE)
		self.assertEqual(listed.status_code, 200, listed.data[:300])
		self.assertIn(SOURCE, [row["source_text"] for row in listed.json["message"]["terms"]])

		# A changed text gives a new version too.
		response = self.send(
			client,
			"POST",
			API + "set_term_override",
			source_text=SOURCE,
			translated_text="Kişi",
			language=LANGUAGE,
		)
		self.assertEqual(response.status_code, 200, response.data[:300])
		changed = self.bootstrap_terms(client)
		self.assertIn(
			{"source_text": SOURCE, "context": None, "translated_text": "Kişi"}, changed["overrides"]
		)
		self.assertNotEqual(changed["version"], after["version"])
		self.assertEqual(len(self.records(SOURCE)), 1)

		removed = self.send(
			client, "POST", API + "remove_term_override", source_text=SOURCE, language=LANGUAGE
		)
		self.assertEqual(removed.status_code, 200, removed.data[:300])
		gone = self.bootstrap_terms(client)
		self.assertNotIn(SOURCE, [row["source_text"] for row in gone["overrides"]])
		self.assertNotEqual(gone["version"], changed["version"])
		self.assertEqual(self.records(SOURCE), [])

	def test_a_term_key_is_the_exact_source_text(self):
		# The database compares text without case. Frappe's key is the exact text.
		client = self.login(ADMIN)
		for source, text in ((SOURCE, TERM), (SOURCE.lower(), "Kişi")):
			response = self.send(
				client,
				"POST",
				API + "set_term_override",
				source_text=source,
				translated_text=text,
				language=LANGUAGE,
			)
			self.assertEqual(response.status_code, 200, response.data[:300])
		stored = {
			row.source_text: row.translated_text
			for row in frappe.get_all(
				"Translation",
				filters={"source_text": ["in", [SOURCE, SOURCE.lower()]], "language": LANGUAGE},
				fields=["source_text", "translated_text"],
			)
		}
		self.assertEqual(stored, {SOURCE: TERM, SOURCE.lower(): "Kişi"})

	# --- CC-P304-B ---

	def test_b_member_gets_403_and_writes_nothing(self):
		for user in (MEMBER, ASSISTANT):
			with self.subTest(user=user):
				client = self.login(user)
				for method, endpoint, body in (
					(
						"POST",
						"set_term_override",
						{"source_text": SOURCE, "translated_text": TERM, "language": LANGUAGE},
					),
					("POST", "remove_term_override", {"source_text": SOURCE, "language": LANGUAGE}),
					("GET", "list_term_overrides", {"language": LANGUAGE}),
				):
					response = self.send(client, method, API + endpoint, **body)
					self.assertEqual(response.status_code, 403, (endpoint, response.data[:300]))
				self.assertEqual(self.records(SOURCE), [])

	def test_b_guest_gets_403(self):
		response = self.send(
			get_test_client(use_cookies=True),
			"POST",
			API + "set_term_override",
			source_text=SOURCE,
			translated_text=TERM,
			language=LANGUAGE,
		)
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(self.records(SOURCE), [])

	# --- CC-P304-C ---

	def test_c_critical_message_gets_422_and_no_record(self):
		self.assertIn(CRITICAL, term_overrides.critical_sources())
		client = self.login(ADMIN)
		for source in (CRITICAL, f"  {CRITICAL} "):
			with self.subTest(source=source):
				response = self.send(
					client,
					"POST",
					API + "set_term_override",
					source_text=source,
					translated_text="Tekrar girin.",
					language=LANGUAGE,
				)
				self.assertEqual(response.status_code, 422, response.data[:300])
				self.assertEqual(response.json["exc_type"], "TermOverrideRefused")
				self.assertEqual(self.records(CRITICAL), [])

	def test_markup_in_a_term_gets_422_and_no_record(self):
		# Frappe puts a translated text into HTML. A term carries plain text only.
		client = self.login(ADMIN)
		for text in ('<img src=x onerror="alert(1)">', "Hasta &amp; Veli", "a > b"):
			with self.subTest(text=text):
				response = self.send(
					client,
					"POST",
					API + "set_term_override",
					source_text=SOURCE,
					translated_text=text,
					language=LANGUAGE,
				)
				self.assertEqual(response.status_code, 422, response.data[:300])
				self.assertEqual(self.records(SOURCE), [])

	def test_c_other_paths_cannot_replace_a_critical_message(self):
		# The Desk and the REST API save the same record type. The guard refuses there too.
		doc = frappe.get_doc(
			doctype="Translation", language=LANGUAGE, source_text=CRITICAL, translated_text="Tekrar girin."
		)
		with self.assertRaises(term_overrides.TermOverrideRefused):
			doc.insert()
		self.assertEqual(self.records(CRITICAL), [])

	def test_critical_list_is_the_backend_places_of_the_contract(self):
		contract = json.loads(term_overrides._contract_path("critical_messages.json").read_text("utf-8"))
		expected = {
			place["source"]
			for message in contract["messages"]
			for place in message["used_in"]
			if place["surface"] == "backend"
		}
		self.assertTrue(expected)
		self.assertEqual(term_overrides.critical_sources(), frozenset(expected))


class SiteDatabase:
	"""The Translation records of one company."""

	def __init__(self, rows: list[dict]):
		self.rows = rows

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit=None):
		if doctype != "Translation":
			raise LookupError(doctype)
		found = [frappe._dict(row) for row in self.rows if row["language"] == filters["language"]]
		return sorted(found, key=lambda row: (row.source_text, row.name))[:limit]


class TestTwoTenants(unittest.TestCase):
	"""CC-P304-D: company A and company B on one worker, one Redis and one site cache."""

	def setUp(self):
		self.databases = {
			"a.example.test": SiteDatabase(
				[
					{
						"name": "a1",
						"language": LANGUAGE,
						"source_text": SOURCE,
						"context": None,
						"translated_text": "Hasta",
						"modified": "2026-12-26 10:00:00.000001",
					}
				]
			),
			"b.example.test": SiteDatabase(
				[
					{
						"name": "b1",
						"language": LANGUAGE,
						"source_text": SOURCE,
						"context": None,
						"translated_text": "Üye",
						"modified": "2026-12-26 10:00:00.000001",
					}
				]
			),
		}
		self.versions = {"a.example.test": "va1", "b.example.test": "vb1"}
		self.site = None
		self.cache = cache.SiteCache(
			version_of=lambda: self.versions[self.site],
			site_of=lambda: self.site,
			changed_in_request=lambda: False,
		)
		patches = (
			patch.object(shell_terms, "site_cache", self.cache),
			patch.object(shell_terms, "get_parent_language", return_value=None),
			patch.object(frappe, "get_all", side_effect=self.get_all),
		)
		for active in patches:
			active.start()
			self.addCleanup(active.stop)

	def get_all(self, *args, **kwargs):
		return self.databases[self.site].get_all(*args, **kwargs)

	def terms_of(self, site: str) -> dict:
		self.site = site
		return shell_terms.site_terms(LANGUAGE)

	def test_d_each_tenant_sees_only_its_own_term(self):
		a = self.terms_of("a.example.test")
		b = self.terms_of("b.example.test")
		self.assertEqual(
			a["overrides"], [{"source_text": SOURCE, "context": None, "translated_text": "Hasta"}]
		)
		self.assertEqual(b["overrides"], [{"source_text": SOURCE, "context": None, "translated_text": "Üye"}])
		self.assertNotEqual(a["version"], b["version"])

		# Company A changes its term. A sees the new text. B keeps its own.
		self.databases["a.example.test"].rows[0].update(
			translated_text="Kişi", modified="2026-12-26 11:00:00.000001"
		)
		self.versions["a.example.test"] = "va2"
		changed = self.terms_of("a.example.test")
		self.assertEqual(changed["overrides"][0]["translated_text"], "Kişi")
		self.assertNotEqual(changed["version"], a["version"])
		self.assertEqual(self.terms_of("b.example.test"), b)

	def test_d_caller_cannot_change_the_cached_copy(self):
		first = self.terms_of("a.example.test")
		first["overrides"][0]["translated_text"] = "changed by the caller"
		self.assertEqual(self.terms_of("a.example.test")["overrides"][0]["translated_text"], "Hasta")


class TestTermOverrideGuard(unittest.TestCase):
	"""The guard of the record type refuses a critical source text with 422."""

	def test_guard_refuses_a_critical_source(self):
		self.assertEqual(term_overrides.TermOverrideRefused.http_status_code, 422)
		with self.assertRaises(term_overrides.TermOverrideRefused):
			term_overrides.guard_translation(SimpleNamespace(source_text=CRITICAL))

	def test_guard_lets_a_product_term_pass(self):
		self.assertIsNone(term_overrides.guard_translation(SimpleNamespace(source_text=SOURCE)))
