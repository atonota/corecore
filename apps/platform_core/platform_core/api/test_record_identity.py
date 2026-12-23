# SPDX-License-Identifier: MIT
"""G-132: the read endpoint that resolves a surrogate ID to a record name (AJA-109).

Each request goes through the WSGI application of Frappe (D-6). So the session, the request
hooks, the HTTP method check and the permission system run on the real path.
The expected status codes, field names and parameter names come from the contract
(`contracts/platform_core-record-identity.openapi.yaml`) (D-1). Every record is synthetic.
The tests were written before the endpoint.
"""

import inspect
import json
import re
import secrets
from pathlib import Path
from unittest import mock

import frappe
import yaml
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password
from jsonschema import Draft202012Validator

CONTRACT_FILE = "platform_core-record-identity.openapi.yaml"
METHOD = "platform_core.api.record_identity.resolve_record"
CONTRACT_PATH = "/" + METHOD
FIELD = "custom_plt_surrogate_id"
DOCTYPES = ("User", "Contact", "Employee")
COMPANY = "G132 Synthetic Company"
READER = "g132-reader@example.test"
OUTSIDER = "g132-outsider@example.test"
# A user whose role gives the read permission. No record is shared with this user.
MANAGER = "g132-manager@example.test"
# Headers that differ between any two replies, whatever the request asks for.
# `Server-Timing` holds the measured duration of each request (G-149), so it differs like `Date`.
COOKIE_EXPIRY = re.compile(r"Expires=[^;]*")
VOLATILE_HEADERS = {"date", "server-timing"}
# Shapes of personal data that must never appear in a reply that refuses the caller.
PERSONAL_PATTERNS = {
	"email": r"[^\s/@\"]+@[^\s/@\"]+\.[^\s/@\"]+",
	"telephone": r"\+?\d[\d ().-]{8,}\d",
	"national_id": r"(?<!\d)[1-9]\d{10}(?!\d)",
	"tax_id": r"(?<!\d)\d{10}(?!\d)",
}
LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


def letters() -> str:
	"""A random token without a digit, so a synthetic name cannot look like a number."""
	return secrets.token_hex(8).translate(LETTERS)


def load_contract() -> dict:
	checkout = Path(__file__).resolve().parents[4] / "contracts"
	installed = Path(frappe.get_app_path("platform_core")).resolve().parents[2] / "contracts"
	for folder in (checkout, installed, Path("/workspace/contracts")):
		if (folder / CONTRACT_FILE).is_file():
			return yaml.safe_load((folder / CONTRACT_FILE).read_text())
	raise AssertionError(f"Record identity contract not found: expected {CONTRACT_FILE} in {checkout}.")


class TestRecordIdentityHTTP(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.contract = load_contract()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(24) + "-G132"
		for email in (READER, OUTSIDER):
			if not frappe.db.exists("User", email):
				# A Website User without a role, as the users of the panel are.
				cls.new_user(email=email)
			update_password(email, cls.password)
		if not frappe.db.exists("User", MANAGER):
			cls.new_user(email=MANAGER, user_type="System User", roles=[{"role": "System Manager"}])
		update_password(MANAGER, cls.password)
		cls.shared = {doctype: cls.new_record(doctype) for doctype in DOCTYPES}
		cls.private = cls.new_record("Contact")
		for doc in cls.shared.values():
			# The reader may read these records and no other. The outsider may read none.
			frappe.share.add(doc.doctype, doc.name, READER, read=1)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		for doc in (*cls.shared.values(), cls.private):
			frappe.db.delete("DocShare", {"share_doctype": doc.doctype, "share_name": doc.name})
			frappe.delete_doc(doc.doctype, doc.name, force=True)
		# Committed on purpose: other connections must see this.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDownClass()

	@classmethod
	def new_user(cls, **fields):
		return frappe.get_doc(
			{
				"doctype": "User",
				"email": f"g132-{letters()}@example.test",
				"first_name": "Synthetic",
				"last_name": "Example",
				"send_welcome_email": 0,
				"user_type": "Website User",
				"language": "en",
				**fields,
			}
		).insert()

	@classmethod
	def new_record(cls, doctype):
		if doctype == "User":
			return cls.new_user()
		if doctype == "Contact":
			return frappe.get_doc(
				{"doctype": "Contact", "first_name": "Synthetic " + letters(), "last_name": "Example"}
			).insert()
		if not frappe.db.exists("Gender", "Other"):
			frappe.get_doc(doctype="Gender", gender="Other").insert()
		if not frappe.db.exists("Company", COMPANY):
			# Written directly: the company setup of ERPNext is not the subject of this test.
			company = frappe.get_doc(
				doctype="Company",
				company_name=COMPANY,
				abbr="G132",
				default_currency="TRY",
				country="Türkiye",
			)
			company.name = COMPANY
			company.db_insert()
		return frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Synthetic " + letters(),
				"last_name": "Example",
				"company": COMPANY,
				"status": "Active",
				"gender": "Other",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"create_user_permission": 0,
			}
		).insert()

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		super().tearDown()

	# --- contract helpers ---

	@property
	def operation(self) -> dict:
		return self.contract["paths"][CONTRACT_PATH]["get"]

	def parameter_names(self) -> list[str]:
		return [parameter["name"] for parameter in self.operation["parameters"]]

	def assert_matches_contract(self, response, status: int):
		"""The reply has the status code and the body the contract gives for that code."""
		self.assertEqual(response.status_code, status, "Unexpected status")
		self.assertIn(str(status), self.operation["responses"])
		self.assertEqual(response.mimetype, "application/json")
		pointer = "/".join(
			(
				"#/paths",
				CONTRACT_PATH.replace("/", "~1"),
				"get/responses",
				str(status),
				"content/application~1json/schema",
			)
		)
		Draft202012Validator({"$ref": pointer, **self.contract}).validate(response.json)
		expected_cache = self.operation["responses"][str(status)]["headers"]["Cache-Control"]["schema"][
			"const"
		]
		self.assertEqual(response.headers.get("Cache-Control"), expected_cache)

	def assert_not_found(self, response, *forbidden: str, guest: bool = False):
		"""The one refusal of the contract. It names no record and holds no personal data.

		A caller without a signed-in user gets the shorter guest body of the platform (AJA-5431).
		"""
		self.assert_matches_contract(response, 404)
		text = response.get_data(as_text=True)
		examples = self.operation["responses"]["404"]["content"]["application/json"]["examples"]
		if guest:
			self.assertNotIn("message", response.json)
			self.assertEqual(response.json["error"], examples["guest"]["value"]["error"])
		else:
			expected = examples["signedIn"]["value"]["message"]["error"]["code"]
			self.assertEqual(response.json["message"]["error"]["code"], expected)
		for kind, pattern in PERSONAL_PATTERNS.items():
			with self.subTest(pattern=kind):
				self.assertEqual(re.findall(pattern, text), [])
		for candidate in (*forbidden, FIELD, "Traceback", "exc_type", "_server_messages"):
			self.assertNotIn(candidate, text)

	# --- request helpers ---

	def send(self, client, method: str, path: str, *, query=None, headers=None, body=None):
		kwargs = {
			"path": path,
			"method": method,
			"headers": {"Accept": "application/json", **(headers or {})},
		}
		if query is not None:
			kwargs["query_string"] = query
		if body is not None:
			kwargs["headers"]["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, user: str):
		client = get_test_client(use_cookies=True)
		kwargs = {
			"path": "/api/method/login",
			"method": "POST",
			"headers": {"Accept": "application/json", "Content-Type": "application/json"},
			"data": json.dumps({"usr": user, "pwd": self.password}),
		}
		# Committed on purpose: the login request uses another connection and must not wait for this one.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		response = make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		self.assertEqual(response.status_code, 200, "Login failed")
		return client

	@staticmethod
	def delete_committed(doctype, name):
		frappe.delete_doc(doctype, name, force=True)
		# Committed on purpose: an open delete would make the next request wait.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def anonymous(self):
		return get_test_client(use_cookies=False)

	def resolve(self, client, doctype, surrogate_id, *, method="GET"):
		doctype_name, surrogate_name = self.parameter_names()
		return self.send(
			client,
			method,
			"/api/method/" + METHOD,
			query={doctype_name: doctype, surrogate_name: surrogate_id},
		)

	def surrogate(self, doc) -> str:
		candidate = frappe.db.get_value(doc.doctype, doc.name, FIELD)
		self.assertRegex(candidate or "", r"\Arid_[a-p]{32}\Z")
		return candidate

	def unused_surrogate(self) -> str:
		"""A well-formed surrogate ID that no record carries."""
		while True:
			candidate = "rid_" + secrets.token_bytes(16).hex().translate(LETTERS)
			if not any(frappe.db.exists(doctype, {FIELD: candidate}) for doctype in DOCTYPES):
				return candidate

	@staticmethod
	def fingerprint(response):
		# The session cookie is renewed on each request. Its expiry time moves with the clock,
		# so two replies a second apart would differ only in that time.
		headers = sorted(
			(name.lower(), COOKIE_EXPIRY.sub("Expires=<time>", candidate))
			for name, candidate in response.headers.items()
			if name.lower() not in VOLATILE_HEADERS
		)
		return response.status_code, headers, response.get_data()

	# --- acceptance 10: the contract describes the endpoint ---

	def test_contract_describes_the_endpoint(self):
		from platform_core.api import record_identity as endpoint

		self.assertEqual(self.contract["x-implementation-status"], "implemented")
		self.assertEqual(list(self.contract["paths"]), [CONTRACT_PATH])
		self.assertEqual(list(self.contract["paths"][CONTRACT_PATH]), ["get"])
		signature = inspect.signature(endpoint.resolve_record)
		self.assertEqual(list(signature.parameters), self.parameter_names())
		self.assertEqual(sorted(self.operation["responses"]), ["200", "401", "403", "404", "429"])
		self.assertEqual(self.parameter_names(), ["doctype", "surrogate_id"])
		schema = self.operation["parameters"][0]["schema"]
		self.assertEqual(sorted(schema["enum"]), sorted(DOCTYPES))
		self.assertEqual(self.contract["components"]["schemas"]["SurrogateId"]["pattern"], r"^rid_[a-p]{32}$")
		self.assertIn(METHOD, frappe.get_hooks("website_user_allowed_methods"))
		self.assertEqual(frappe.get_hooks("website_user_allowed_methods").count(METHOD), 1)

	# --- acceptance 1, 2 and 9: a permitted user gets the record name ---

	def test_resolve_record_returns_the_name_to_a_permitted_reader(self):
		client = self.login(READER)
		self.assertEqual(frappe.db.get_value("User", READER, "user_type"), "Website User")
		for doctype, doc in self.shared.items():
			with self.subTest(doctype=doctype):
				surrogate_id = self.surrogate(doc)
				response = self.resolve(client, doctype, surrogate_id)
				self.assert_matches_contract(response, 200)
				self.assertEqual(
					response.json,
					{"message": {"doctype": doctype, "name": doc.name, "surrogate_id": surrogate_id}},
				)
				# Nothing of the record but its name is in the reply.
				remainder = response.get_data(as_text=True).replace(doc.name, "")
				for kind, pattern in PERSONAL_PATTERNS.items():
					self.assertEqual(re.findall(pattern, remainder), [], kind)

	def test_permission_comes_from_the_frappe_permission_system(self):
		"""Taking the share away refuses the same user; giving it back permits the user again."""
		doc = self.shared["Contact"]
		surrogate_id = self.surrogate(doc)
		client = self.login(READER)
		self.assert_matches_contract(self.resolve(client, "Contact", surrogate_id), 200)
		share = frappe.db.get_value(
			"DocShare", {"share_doctype": "Contact", "share_name": doc.name, "user": READER}
		)
		frappe.db.set_value("DocShare", share, "read", 0)
		try:
			self.assertFalse(frappe.has_permission("Contact", "read", doc=doc.name, user=READER))
			self.assert_not_found(self.resolve(client, "Contact", surrogate_id), doc.name, surrogate_id)
		finally:
			frappe.db.set_value("DocShare", share, "read", 1)
			frappe.db.commit()  # nosemgrep: frappe-request-commit
		self.assertTrue(frappe.has_permission("Contact", "read", doc=doc.name, user=READER))
		self.assert_matches_contract(self.resolve(client, "Contact", surrogate_id), 200)

	def test_role_permission_without_a_share_resolves_the_record(self):
		"""The check is the permission system as a whole, not a look at the shares."""
		doc = self.private
		self.assertFalse(frappe.db.exists("DocShare", {"share_doctype": "Contact", "share_name": doc.name}))
		self.assertTrue(frappe.has_permission("Contact", "read", doc=doc.name, user=MANAGER))
		surrogate_id = self.surrogate(doc)
		response = self.resolve(self.login(MANAGER), "Contact", surrogate_id)
		self.assert_matches_contract(response, 200)
		self.assertEqual(response.json["message"]["name"], doc.name)

	# --- acceptance 3, 8 and 9: a user without the permission gets "not found" ---

	def test_resolve_record_foreign_data_denied(self):
		outsider = self.login(OUTSIDER)
		for doctype, doc in self.shared.items():
			with self.subTest(doctype=doctype, user=OUTSIDER):
				self.assertFalse(frappe.has_permission(doctype, "read", doc=doc.name, user=OUTSIDER))
				surrogate_id = self.surrogate(doc)
				self.assert_not_found(self.resolve(outsider, doctype, surrogate_id), doc.name, surrogate_id)
		# The reader can read the shared contact, and still not another contact.
		reader = self.login(READER)
		surrogate_id = self.surrogate(self.private)
		self.assert_not_found(self.resolve(reader, "Contact", surrogate_id), self.private.name, surrogate_id)

	# --- acceptance 4: a denied record and a missing record look the same (G-130) ---

	def test_denied_and_missing_replies_are_identical(self):
		client = self.login(OUTSIDER)
		for doctype, doc in self.shared.items():
			with self.subTest(doctype=doctype):
				denied = self.resolve(client, doctype, self.surrogate(doc))
				missing = self.resolve(client, doctype, self.unused_surrogate())
				self.assert_not_found(denied, doc.name)
				status, headers, body = self.fingerprint(denied)
				missing_status, missing_headers, missing_body = self.fingerprint(missing)
				self.assertEqual(status, missing_status)
				self.assertEqual(body, missing_body)
				self.assertEqual(headers, missing_headers)

	# --- acceptance 5 and 9: a request without a session finds nothing ---

	def test_resolve_record_guest_denied(self):
		for doctype, doc in self.shared.items():
			with self.subTest(doctype=doctype):
				surrogate_id = self.surrogate(doc)
				existing = self.resolve(self.anonymous(), doctype, surrogate_id)
				missing = self.resolve(self.anonymous(), doctype, self.unused_surrogate())
				self.assert_not_found(existing, doc.name, surrogate_id, guest=True)
				self.assertEqual(self.fingerprint(existing), self.fingerprint(missing))

	def test_expired_session_does_not_reach_the_record(self):
		"""Frappe treats an unknown session cookie as no session and marks the reply."""
		doc = self.shared["Contact"]
		headers = {"Cookie": "sid=g132-" + letters()}
		replies = [
			self.send(
				self.anonymous(),
				"GET",
				"/api/method/" + METHOD,
				query=dict(zip(self.parameter_names(), ("Contact", candidate), strict=True)),
				headers=headers,
			)
			for candidate in (self.surrogate(doc), self.unused_surrogate())
		]
		for response in replies:
			self.assert_not_found(response, doc.name, guest=True)
			self.assertEqual(response.json["session_expired"], 1)
		self.assertEqual(self.fingerprint(replies[0]), self.fingerprint(replies[1]))

	# --- acceptance 6: a document type outside the scope ---

	def test_out_of_scope_document_type_is_not_found(self):
		todo = frappe.get_doc(doctype="ToDo", description="Synthetic task").insert()
		self.addCleanup(self.delete_committed, "ToDo", todo.name)
		surrogate_id = self.surrogate(self.shared["Contact"])
		reader = self.login(READER)
		expected = self.fingerprint(self.resolve(reader, "Contact", self.unused_surrogate()))
		for doctype in ("ToDo", "DocType", "Custom Field", "G132 Absent Document Type", "contact", ""):
			for candidate in (surrogate_id, todo.name):
				with self.subTest(doctype=doctype, candidate=candidate):
					response = self.resolve(reader, doctype, candidate)
					self.assert_not_found(response, todo.name, surrogate_id)
					self.assertEqual(self.fingerprint(response), expected)

	def test_malformed_surrogate_is_not_found(self):
		doc = self.shared["Contact"]
		surrogate_id = self.surrogate(doc)
		reader = self.login(READER)
		expected = self.fingerprint(self.resolve(reader, "Contact", self.unused_surrogate()))
		values = (
			"",
			doc.name,
			READER,
			surrogate_id.upper(),
			surrogate_id + "a",
			surrogate_id[:-1],
			surrogate_id + "\n",
			" " + surrogate_id,
			surrogate_id[4:],
			"rid_%",
			"rid_" + "_" * 32,
			'["like", "rid_%"]',
			'{"name": "' + doc.name + '"}',
			"rid_" + "a" * 4000,
		)
		for candidate in values:
			with self.subTest(candidate=candidate[:40]):
				response = self.resolve(reader, "Contact", candidate)
				self.assert_not_found(response, doc.name)
				self.assertEqual(self.fingerprint(response), expected)

	def test_missing_parameters_are_not_found(self):
		reader = self.login(READER)
		surrogate_name = self.parameter_names()[1]
		surrogate_id = self.surrogate(self.shared["Contact"])
		for query in ({}, {surrogate_name: surrogate_id}):
			with self.subTest(query=sorted(query)):
				response = self.send(reader, "GET", "/api/method/" + METHOD, query=query)
				self.assert_not_found(response, self.shared["Contact"].name)

	def test_non_text_parameters_are_not_found(self):
		doc = self.shared["Contact"]
		surrogate_id = self.surrogate(doc)
		reader = self.login(READER)
		expected = self.fingerprint(self.resolve(reader, "Contact", self.unused_surrogate()))
		doctype_name, surrogate_name = self.parameter_names()
		bodies = (
			{doctype_name: ["Contact"], surrogate_name: surrogate_id},
			{doctype_name: "Contact", surrogate_name: [surrogate_id]},
			{doctype_name: "Contact", surrogate_name: {"like": "rid_%"}},
			{doctype_name: "Contact", surrogate_name: 1},
			{doctype_name: None, surrogate_name: None},
			{doctype_name: {"name": "Contact"}, surrogate_name: True},
		)
		for body in bodies:
			with self.subTest(body=json.dumps(body)[:60]):
				response = self.send(reader, "GET", "/api/method/" + METHOD, body=body)
				self.assert_not_found(response, doc.name)
				self.assertEqual(self.fingerprint(response), expected)

	def test_record_removed_during_the_check_is_not_found(self):
		"""Another request can delete or rename the record between the lookup and the check."""
		from platform_core.api import record_identity as endpoint

		doc = self.shared["User"]
		reader = self.login(READER)
		expected = self.fingerprint(self.resolve(reader, "User", self.unused_surrogate()))
		gone = frappe.DoesNotExistError(f"User {doc.name} not found")
		with mock.patch.object(endpoint.frappe, "has_permission", side_effect=gone) as check:
			response = self.resolve(reader, "User", self.surrogate(doc))
		check.assert_called_once()
		self.assert_not_found(response, doc.name)
		self.assertEqual(self.fingerprint(response), expected)

	def test_replies_of_frappe_itself_do_not_name_the_record(self):
		"""Frappe answers these requests before the endpoint runs. The contract lists the codes."""
		doc = self.shared["Contact"]
		surrogate_id = self.surrogate(doc)
		query = dict(zip(self.parameter_names(), ("Contact", surrogate_id), strict=True))
		path = "/api/method/" + METHOD
		cases = {
			"401": self.send(
				self.anonymous(), "GET", path, query=query, headers={"Authorization": "token g132:g132"}
			),
			"403": self.send(self.login(READER), "POST", path, query=query),
		}
		for status, response in cases.items():
			with self.subTest(status=status):
				self.assertEqual(str(response.status_code), status)
				self.assertIn(status, self.operation["responses"])
				text = response.get_data(as_text=True)
				self.assertNotIn(doc.name, text)
				self.assertNotIn(surrogate_id, text)

	# --- acceptance 7: the endpoint only reads ---

	def test_endpoint_changes_no_record(self):
		reader = self.login(READER)
		outsider = self.login(OUTSIDER)
		fields = ["modified", "modified_by", FIELD]

		def snapshot():
			rows = {
				doctype: frappe.db.get_value(doctype, doc.name, fields)
				for doctype, doc in self.shared.items()
			}
			counts = {doctype: frappe.db.count(doctype) for doctype in (*DOCTYPES, "Version", "DocShare")}
			return rows, counts

		before = snapshot()
		for doctype, doc in self.shared.items():
			surrogate_id = self.surrogate(doc)
			self.assert_matches_contract(self.resolve(reader, doctype, surrogate_id), 200)
			self.assert_not_found(self.resolve(outsider, doctype, surrogate_id), doc.name)
			for method in ("POST", "PUT", "DELETE"):
				with self.subTest(doctype=doctype, method=method):
					refused = self.resolve(reader, doctype, surrogate_id, method=method)
					self.assertNotEqual(refused.status_code, 200)
					self.assertNotIn(doc.name, refused.get_data(as_text=True))
		self.assertEqual(snapshot(), before)
