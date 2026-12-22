import json
import secrets
from unittest.mock import patch

import frappe
from frappe.auth import get_logged_user
from frappe.core.doctype.role.role import Role
from frappe.core.doctype.user.user import User
from frappe.desk.form.load import getdoctype
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password
from werkzeug.wrappers import Request

from platform_core import hooks
from platform_core.shell.metadata import visible_schema
from platform_core.shell.metadata_policy import MetadataPolicy
from platform_core.shell.native_metadata import (
	guard_native_metadata,
	resolve_method,
	resolve_request_target,
	website_method_allowed,
)

WEBSITE_ROLE = "Website RPC Test Role"
EMPTY_ROLE = "Website RPC Empty Role"
DESK_ROLE = "Website RPC Desk Role"
WEBSITE_USER = "rpc-website-user@example.test"
LIMITED_WEBSITE_USER = "rpc-website-limited@example.test"
SYSTEM_USER = "rpc-system-user@example.test"
TARGET_USER = "rpc-website-target@example.test"
USER_CONTROLLER_METHOD = "frappe.core.doctype.user.user.User.populate_role_profile_roles"


class TestWebsiteRPC(IntegrationTestCase):
	def test_denial_message_has_turkish_translation(self):
		request = Request.from_values(path="/api/method/shell_test_method")
		with (
			patch.object(frappe.local, "request", request, create=True),
			patch.object(frappe.local, "form_dict", frappe._dict()),
			patch.object(frappe.local, "lang", "tr"),
			patch.dict(frappe.session, {"user": "website-user@example.test"}),
			patch("platform_core.shell.native_metadata.is_system_user", return_value=False),
			patch("platform_core.shell.native_metadata.resolve_request_target", return_value=object()),
		):
			with self.assertRaises(frappe.PermissionError) as denied:
				guard_native_metadata()
		self.assertEqual(str(denied.exception), "Bu yöntemi çağ\u0131rma izniniz yok.")

	def test_invalid_allowlist_entry_does_not_change_valid_entries(self):
		with patch.object(
			frappe,
			"get_hooks",
			return_value=[None, "frappe.auth.missing_test_method", "frappe.auth.get_logged_user"],
		):
			self.assertTrue(website_method_allowed(get_logged_user))
			self.assertFalse(website_method_allowed(getdoctype))

	def test_visible_schema_rejects_a_different_session_user(self):
		meta = frappe.get_meta("ToDo")
		with self.assertRaises(frappe.PermissionError):
			visible_schema(meta, meta.as_dict(), "Guest", MetadataPolicy())

	def test_form_rpc_targets_and_aliases(self):
		method = "frappe.desk.form.load.getdoctype"
		alias = "frappe.tests.test_form_load.getdoctype"
		for path, command in (
			(f"/api/method/{method}", None),
			(f"/api/v1/method/{method}", None),
			(f"/api/v2/method/{method}", None),
			("/", method),
			(f"/api/method/{alias}", None),
			(f"/api/v2/method/{alias}", None),
			("/", alias),
			(f"/api/method/{alias}", method),
		):
			with self.subTest(path=path, command=command):
				self.assertIs(resolve_request_target(Request.from_values(path=path), command), getdoctype)

	def test_desktop_does_not_resolve_or_filter_rpc(self):
		self.assertEqual(frappe.session.user, "Administrator")
		request = Request.from_values(path="/api/method/xyz")
		with (
			patch.object(frappe.local, "request", request, create=True),
			patch.object(frappe.local, "form_dict", frappe._dict()),
			patch("platform_core.shell.native_metadata.resolve_request_target") as resolve,
		):
			guard_native_metadata()
		resolve.assert_not_called()

	def test_unresolved_rpc_uses_validation_error(self):
		for path, command in (("/api/method/xyz", None), ("/", "xyz")):
			with self.subTest(path=path), self.assertRaises(frappe.ValidationError):
				resolve_request_target(Request.from_values(path=path), command)

	def test_unresolved_rpc_message_has_turkish_translation(self):
		request = Request.from_values(path="/api/method/xyz")
		with patch.object(frappe.local, "lang", "tr"):
			with self.assertRaises(frappe.ValidationError) as unresolved:
				resolve_request_target(request, None)
		self.assertEqual(str(unresolved.exception), "\u0130stenen yöntem bulunamad\u0131.")

	def test_unexpected_rpc_lookup_failure_is_not_a_validation_error(self):
		for target, doctype in (
			("platform_core.shell.native_metadata.load_doctype_module", "ToDo"),
			("frappe.get_attr", None),
		):
			with (
				self.subTest(target=target),
				patch(target, side_effect=RuntimeError("Unexpected lookup failure")),
				self.assertRaisesRegex(RuntimeError, "Unexpected lookup failure"),
			):
				resolve_method("frappe.auth.get_logged_user", doctype=doctype)

	def test_installed_allowlist_compares_callables(self):
		self.assertTrue(website_method_allowed(get_logged_user))
		self.assertFalse(website_method_allowed(getdoctype))

	def test_request_override_is_compared_to_the_allowed_function(self):
		path = "/api/v2/method/platform_core.api.shell.get_bootstrap"
		with patch.object(
			frappe, "override_whitelisted_method", return_value="frappe.desk.form.load.getdoctype"
		):
			target = resolve_request_target(Request.from_values(path=path), None)
		self.assertIs(target, getdoctype)
		self.assertFalse(website_method_allowed(target))

	def test_document_method_targets_resolve_controller_callable(self):
		expected = User.populate_role_profile_roles
		for http_method, path, form_dict in (
			("GET", "/api/resource/User/Administrator", {"run_method": "populate_role_profile_roles"}),
			("GET", "/api/v1/resource/User/Administrator", {"run_method": "populate_role_profile_roles"}),
			("POST", "/api/resource/User/Administrator", {"run_method": "populate_role_profile_roles"}),
			("POST", "/api/v1/resource/User/Administrator", {"run_method": "populate_role_profile_roles"}),
			("GET", "/api/v2/document/User/Administrator/method/populate_role_profile_roles", {}),
			("POST", "/api/v2/document/User/Administrator/method/populate_role_profile_roles", {}),
			(
				"POST",
				"/api/resource/User/team/member@example.test",
				{"run_method": "populate_role_profile_roles"},
			),
			("GET", "/api/v2/document/User/team/member@example.test/method/populate_role_profile_roles", {}),
		):
			request = Request.from_values(path=path, method=http_method)
			with (
				self.subTest(http_method=http_method, path=path),
				patch.object(frappe.local, "form_dict", frappe._dict(form_dict)),
			):
				self.assertIs(resolve_request_target(request, None), expected)

	def test_plain_document_rest_routes_are_not_filtered_as_rpc(self):
		for http_method, path, form_dict in (
			("GET", "/api/resource/User/Administrator", {}),
			("PUT", "/api/resource/User/Administrator", {}),
			("DELETE", "/api/resource/User/Administrator", {}),
			("GET", "/api/v2/document/User/Administrator", {}),
			("PUT", "/api/v2/document/User/Administrator", {}),
			("DELETE", "/api/v2/document/User/Administrator", {}),
		):
			request = Request.from_values(path=path, method=http_method)
			with (
				self.subTest(http_method=http_method, path=path),
				patch.object(frappe.local, "form_dict", frappe._dict(form_dict)),
			):
				self.assertIsNone(resolve_request_target(request, None))

	def test_unresolvable_document_method_is_refused_for_website_user(self):
		for http_method, path, form_dict in (
			("POST", "/api/resource/User/Administrator", {}),
			("GET", "/api/resource/User/Administrator", {"run_method": ""}),
			("GET", "/api/resource/User/Administrator", {"run_method": "missing_controller_method"}),
			("GET", "/api/resource/User/Administrator", {"run_method": "_validate_links"}),
			("GET", "/api/v2/document/Missing Test DocType/rec-1/method/populate_role_profile_roles", {}),
			("GET", "/api/v2/document/User/Administrator/method/missing_controller_method", {}),
		):
			request = Request.from_values(path=path, method=http_method)
			with (
				self.subTest(http_method=http_method, path=path, form_dict=form_dict),
				patch.object(frappe.local, "form_dict", frappe._dict(form_dict)),
			):
				target = resolve_request_target(request, None)
				self.assertIsNotNone(target)
				self.assertFalse(website_method_allowed(target))

	def test_allowlist_accepts_controller_method_entries(self):
		with patch.object(
			frappe,
			"get_hooks",
			return_value=[USER_CONTROLLER_METHOD],
		):
			self.assertTrue(website_method_allowed(User.populate_role_profile_roles))
			self.assertFalse(website_method_allowed(Role.replicate_role))
			self.assertFalse(website_method_allowed(getdoctype))

	def test_unexpected_document_controller_failure_propagates(self):
		request = Request.from_values(
			path="/api/v2/document/User/Administrator/method/populate_role_profile_roles",
			method="GET",
		)
		with (
			patch.object(frappe.local, "form_dict", frappe._dict()),
			patch(
				"frappe.model.document.get_controller",
				side_effect=RuntimeError("Unexpected controller failure"),
			),
			self.assertRaisesRegex(RuntimeError, "Unexpected controller failure"),
		):
			resolve_request_target(request, None)


def _ensure_test_user(email: str, roles: list[str], password: str) -> None:
	if frappe.db.exists("User", email):
		doc = frappe.get_doc("User", email)
		doc.set("roles", [{"role": role} for role in roles])
		doc.save()
	else:
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Sample",
				"last_name": "Tester",
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		).insert()
	update_password(email, password)


class TestWebsiteRunMethodOverHTTP(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		cls.password = secrets.token_urlsafe(24)
		frappe.set_user("Administrator")
		cls._clean_fixtures()
		for role_name, desk_access in ((WEBSITE_ROLE, 0), (EMPTY_ROLE, 0), (DESK_ROLE, 1)):
			if not frappe.db.exists("Role", role_name):
				frappe.get_doc(
					{"doctype": "Role", "role_name": role_name, "desk_access": desk_access}
				).insert()
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": "User",
				"parenttype": "DocType",
				"parentfield": "permissions",
				"role": WEBSITE_ROLE,
				"permlevel": 0,
				"read": 1,
				"write": 1,
			}
		).insert()
		_ensure_test_user(WEBSITE_USER, [WEBSITE_ROLE], cls.password)
		_ensure_test_user(LIMITED_WEBSITE_USER, [EMPTY_ROLE], cls.password)
		_ensure_test_user(SYSTEM_USER, [DESK_ROLE, WEBSITE_ROLE], cls.password)
		_ensure_test_user(TARGET_USER, [EMPTY_ROLE], cls.password)
		frappe.clear_cache(doctype="User")
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		cls._clean_fixtures()
		# Committed on purpose: other connections must see this.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDownClass()

	@staticmethod
	def _clean_fixtures() -> None:
		for email in (WEBSITE_USER, LIMITED_WEBSITE_USER, SYSTEM_USER, TARGET_USER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.delete("Custom DocPerm", {"parent": "User", "role": WEBSITE_ROLE})
		for role_name in (WEBSITE_ROLE, EMPTY_ROLE, DESK_ROLE):
			if frappe.db.exists("Role", role_name):
				frappe.delete_doc("Role", role_name, force=True)
		frappe.clear_cache(doctype="User")

	def send(self, client, method: str, path: str, *, body=None, query=None, form=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		elif form is not None:
			kwargs["data"] = form
		if query:
			kwargs["query_string"] = query
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, email: str):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", body={"usr": email, "pwd": self.password})
		self.assertEqual(response.status_code, 200)
		return client

	def test_fixture_user_types_are_accurate(self):
		self.assertEqual(frappe.db.get_value("User", WEBSITE_USER, "user_type"), "Website User")
		self.assertEqual(frappe.db.get_value("User", LIMITED_WEBSITE_USER, "user_type"), "Website User")
		self.assertEqual(frappe.db.get_value("User", SYSTEM_USER, "user_type"), "System User")

	def test_website_user_gets_403_for_unlisted_record_method_on_every_route(self):
		client = self.login(WEBSITE_USER)
		calls = (
			(
				"GET",
				f"/api/resource/User/{TARGET_USER}",
				{"query": {"run_method": "populate_role_profile_roles"}},
			),
			(
				"POST",
				f"/api/resource/User/{TARGET_USER}",
				{"body": {"run_method": "populate_role_profile_roles"}},
			),
			(
				"POST",
				f"/api/resource/User/{TARGET_USER}",
				{"form": {"run_method": "populate_role_profile_roles"}},
			),
			(
				"GET",
				f"/api/v1/resource/User/{TARGET_USER}",
				{"query": {"run_method": "populate_role_profile_roles"}},
			),
			(
				"POST",
				f"/api/v1/resource/User/{TARGET_USER}",
				{"body": {"run_method": "populate_role_profile_roles"}},
			),
			("GET", f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles", {}),
			("POST", f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles", {}),
			(
				"POST",
				"/api/method/run_doc_method",
				{"body": {"dt": "User", "dn": TARGET_USER, "method": "populate_role_profile_roles"}},
			),
			(
				"POST",
				"/api/v2/method/run_doc_method",
				{
					"body": {
						"document": {"doctype": "User", "name": TARGET_USER},
						"method": "populate_role_profile_roles",
					}
				},
			),
		)
		for http_method, path, options in calls:
			with self.subTest(http_method=http_method, path=path, options=sorted(options)):
				response = self.send(client, http_method, path, **options)
				self.assertEqual(response.status_code, 403, path)

	def test_allowed_methods_and_rest_reads_continue_to_work(self):
		client = self.login(WEBSITE_USER)
		limited_client = self.login(LIMITED_WEBSITE_USER)

		logged_user = self.send(client, "GET", "/api/method/frappe.auth.get_logged_user")
		self.assertEqual(logged_user.status_code, 200)
		self.assertEqual(logged_user.json["message"], WEBSITE_USER)

		v1_read = self.send(client, "GET", f"/api/resource/User/{TARGET_USER}")
		self.assertEqual(v1_read.status_code, 200)
		self.assertEqual(v1_read.json["data"]["name"], TARGET_USER)

		v2_read = self.send(client, "GET", f"/api/v2/document/User/{TARGET_USER}")
		self.assertEqual(v2_read.status_code, 200)
		self.assertEqual(v2_read.json["data"]["name"], TARGET_USER)

		allowed_list = [*hooks.website_user_allowed_methods, USER_CONTROLLER_METHOD]
		original_get_hooks = frappe.get_hooks

		def hooks_with_user_method(hook=None, default="_KEEP_DEFAULT", app_name=None):
			if hook == "website_user_allowed_methods" and app_name is None:
				return allowed_list
			if default == "_KEEP_DEFAULT":
				return original_get_hooks(hook=hook, app_name=app_name)
			return original_get_hooks(hook=hook, default=default, app_name=app_name)

		with patch.object(frappe, "get_hooks", side_effect=hooks_with_user_method):
			for http_method, path, options in (
				(
					"GET",
					f"/api/resource/User/{TARGET_USER}",
					{"query": {"run_method": "populate_role_profile_roles"}},
				),
				(
					"POST",
					f"/api/resource/User/{TARGET_USER}",
					{"body": {"run_method": "populate_role_profile_roles"}},
				),
				(
					"GET",
					f"/api/v1/resource/User/{TARGET_USER}",
					{"query": {"run_method": "populate_role_profile_roles"}},
				),
				(
					"POST",
					f"/api/v1/resource/User/{TARGET_USER}",
					{"body": {"run_method": "populate_role_profile_roles"}},
				),
				("GET", f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles", {}),
				("POST", f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles", {}),
			):
				with self.subTest(http_method=http_method, path=path):
					response = self.send(client, http_method, path, **options)
					self.assertEqual(response.status_code, 200, path)

			# Frappe still enforces record permissions when the method itself is on the allowlist.
			no_record_permission = self.send(
				limited_client,
				"GET",
				f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles",
			)
			self.assertEqual(no_record_permission.status_code, 403)

	def test_system_user_can_still_call_unlisted_record_methods(self):
		client = self.login(SYSTEM_USER)
		for http_method, path, options in (
			(
				"GET",
				f"/api/resource/User/{TARGET_USER}",
				{"query": {"run_method": "populate_role_profile_roles"}},
			),
			(
				"POST",
				f"/api/resource/User/{TARGET_USER}",
				{"body": {"run_method": "populate_role_profile_roles"}},
			),
			("GET", f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles", {}),
			("POST", f"/api/v2/document/User/{TARGET_USER}/method/populate_role_profile_roles", {}),
		):
			with self.subTest(http_method=http_method, path=path):
				response = self.send(client, http_method, path, **options)
				self.assertEqual(response.status_code, 200, path)
