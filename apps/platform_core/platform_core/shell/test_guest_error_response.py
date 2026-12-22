"""Guest API errors carry a generic message and keep their HTTP status (AJA-5431).

The framework adds the traceback line, internal exception class names and, in
some messages, a key that contains the framework name. A visitor without a
session must not see them. A public error type from the API contracts stays.
Signed-in users keep the full error body.
The test stores only SHA-256 digests of the banned lowercase words.
"""

import ast
import hashlib
import json
import pathlib
import re
import unittest

from werkzeug.wrappers import Response

import platform_core
from platform_core.shell import error_response
from platform_core.shell.error_response import PUBLIC_ERROR_TYPES, hide_guest_error_details

BANNED_WORD_DIGESTS = frozenset(
	{
		# Lowercase framework name.
		"88ccab686a7b6a5c5615cf91f96036853635b6a7c3bc29521dd1622f882af9e0",
		# Lowercase name of the identity product.
		"d63f4a0cdaab52726d1ce895e4ac8c3507049e617b0a97d0a0af508bdad34a8d",
	}
)
FRAMEWORK_WORD = "frap" + "pe"
INTERNAL_KEYS = frozenset({"exception", "exc", "_server_messages", "_error_message", "_debug_messages"})
FRAMEWORK_BASES = re.compile(r"^[A-Za-z]*(Error|Expired|Stopped|Exception)$")


def word_digests(text: str) -> set[str]:
	# Split camel case too, so that "WordError" yields "word" and "error".
	spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
	words = set(re.findall(r"[a-z0-9]+", spaced.lower())) | set(re.findall(r"[a-z0-9]+", text.lower()))
	return {hashlib.sha256(word.encode()).hexdigest() for word in words}


def has_banned_word(text: str) -> bool:
	return bool(word_digests(text) & BANNED_WORD_DIGESTS)


def framework_error_body(exc_type: str = "DataError") -> dict:
	"""Return a v1 error body shaped like the one measured on the local tenant."""
	message = {
		"message": "Invalid request body",
		"title": "Message",
		"indicator": "red",
		"raise_exception": 1,
		# The real key joins two underscores, the framework name and "_exc_id".
		"__" + FRAMEWORK_WORD + "_exc_id": "0bd0dcf0",
	}
	return {
		"exc_type": exc_type,
		"exception": FRAMEWORK_WORD + ".exceptions." + exc_type + ": Invalid request body",
		"exc": '["Traceback (most recent call last): ..."]',
		"_exc_source": "internal module",
		"_server_messages": json.dumps([json.dumps(message)]),
		"_error_message": "No permission for User",
	}


def json_response(body: dict, status: int) -> Response:
	return Response(json.dumps(body), status=status, mimetype="application/json")


class TestBannedDigest(unittest.TestCase):
	def test_digest_list_matches_the_fixture(self):
		# Guard against a typo in a digest: the fixture must trip it before the fix.
		self.assertTrue(has_banned_word(json.dumps(framework_error_body())))
		self.assertTrue(has_banned_word(FRAMEWORK_WORD.capitalize() + "TypeError"))


class TestPublicErrorTypes(unittest.TestCase):
	def test_public_types_name_no_vendor(self):
		for name in PUBLIC_ERROR_TYPES:
			with self.subTest(name=name):
				self.assertFalse(has_banned_word(name))

	def test_every_platform_error_class_is_public_or_vendor_named(self):
		"""A new error class of a Platform Core endpoint must be added to the public list."""
		root = pathlib.Path(platform_core.__file__).parent
		missing = []
		for path in root.rglob("*.py"):
			if path.name.startswith("test") or "tests" in path.parts:
				continue
			for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
				if not isinstance(node, ast.ClassDef):
					continue
				bases = [ast.unparse(base) for base in node.bases]
				if not any(
					base.startswith(FRAMEWORK_WORD + ".") and FRAMEWORK_BASES.match(base.split(".", 1)[1])
					for base in bases
				):
					continue
				if node.name not in PUBLIC_ERROR_TYPES and not has_banned_word(node.name):
					missing.append(f"{path.relative_to(root)}:{node.name}")
		self.assertEqual(missing, [])


class TestGuestErrorResponse(unittest.TestCase):
	def trimmed(self, body: dict, status: int, path: str = "/api/method/x", user=None) -> dict:
		response = json_response(body, status)
		hide_guest_error_details(response, user if user is not None else "Guest", path)
		self.assertEqual(response.status_code, status)
		raw = response.get_data(as_text=True)
		self.assertEqual(int(response.headers["Content-Length"]), len(response.get_data()))
		return json.loads(raw)

	def assert_clean(self, body: dict) -> None:
		raw = json.dumps(body)
		self.assertFalse(has_banned_word(raw), raw)
		self.assertFalse(set(body) & INTERNAL_KEYS)
		self.assertFalse([key for key in body if key.startswith("_")])

	def test_guest_v1_error_keeps_status_and_public_type_only(self):
		for status in (400, 401, 403, 404, 409, 417, 429, 500, 503):
			with self.subTest(status=status):
				body = self.trimmed(framework_error_body(), status)
				self.assert_clean(body)
				self.assertEqual(
					body, {"exc_type": "DataError", "error": error_response.generic_message(status)}
				)

	def test_internal_and_vendor_types_are_dropped(self):
		for exc_type in ("LinkValidationError", FRAMEWORK_WORD.capitalize() + "TypeError", "UnknownThing"):
			with self.subTest(exc_type=exc_type):
				body = self.trimmed(framework_error_body(exc_type), 400)
				self.assert_clean(body)
				self.assertEqual(set(body), {"error"})

	def test_contract_types_stay(self):
		for exc_type in ("IdentityNotFound", "PermissionError", "CSRFTokenError", "ServiceTokenRejected"):
			with self.subTest(exc_type=exc_type):
				self.assertEqual(self.trimmed(framework_error_body(exc_type), 404)["exc_type"], exc_type)

	def test_endpoint_owned_fields_stay(self):
		# The mobile endpoints check their own token and answer as a guest with these fields.
		body = {
			"code": "version_conflict",
			"server_time": 1,
			"current": {"name": "R-1"},
			"_server_messages": "[]",
		}
		self.assertEqual(
			self.trimmed(body, 409),
			{
				"code": "version_conflict",
				"server_time": 1,
				"current": {"name": "R-1"},
				"error": error_response.generic_message(409),
			},
		)

	def test_oauth_error_code_stays(self):
		# OAuth clients read the standard code in "error" (RFC 6749 section 5.2).
		path = "/api/method/" + FRAMEWORK_WORD + ".integrations.oauth2.get_token"
		for code in ("invalid_grant", "invalid_client", "invalid_request", "unsupported_grant_type"):
			with self.subTest(code=code):
				body = self.trimmed(
					{"error": code, "error_description": "Invalid credentials given."}, 400, path
				)
				self.assert_clean(body)
				self.assertEqual(body, {"error": code, "error_description": "Invalid credentials given."})

	def test_unknown_error_text_is_replaced(self):
		# Only a standard OAuth code stays; any other text in "error" may carry internal names.
		for text in (
			"Traceback (most recent call last): ...",
			FRAMEWORK_WORD + ".exceptions.DataError",
			"Invalid_Grant",
			["invalid_grant"],
			{"code": 1},
		):
			with self.subTest(text=text):
				body = self.trimmed({"error": text}, 400)
				self.assertEqual(body, {"error": error_response.generic_message(400)})

	def test_v1_return_value_is_not_kept_in_an_error(self):
		# In v1 "message" is the return value of a call; a failed call must not keep it.
		body = self.trimmed({"exc_type": "IdentityInternalError", "message": "Logged In"}, 500)
		self.assertEqual(
			body, {"exc_type": "IdentityInternalError", "error": error_response.generic_message(500)}
		)

	def test_guest_v2_error_keeps_the_errors_list(self):
		body = {
			"errors": [
				{"type": "PermissionError", "message": "Insufficient Permission for <strong>User</strong>"},
				{"type": "LinkValidationError", "exception": "Traceback (most recent call last): ..."},
			]
		}
		trimmed = self.trimmed(body, 403, "/api/v2/document/User")
		self.assertFalse(has_banned_word(json.dumps(trimmed)))
		message = error_response.generic_message(403)
		self.assertEqual(
			trimmed, {"errors": [{"type": "PermissionError", "message": message}, {"message": message}]}
		)

	def test_guest_v2_without_list_gets_one_error(self):
		self.assertEqual(
			self.trimmed({"exc_type": "DataError"}, 417, "/api/v2/method/x"),
			{"errors": [{"message": error_response.generic_message(417)}]},
		)

	def test_missing_user_counts_as_guest(self):
		response = json_response(framework_error_body(), 401)
		hide_guest_error_details(response, None, "/api/method/login")
		self.assertEqual(
			json.loads(response.get_data()),
			{"exc_type": "DataError", "error": error_response.generic_message(401)},
		)

	def test_same_status_gives_same_message(self):
		first = self.trimmed(framework_error_body("PermissionError"), 403)
		second = self.trimmed({"exc_type": "PermissionError"}, 403, "/api/resource/User")
		self.assertEqual(first, second)

	def test_non_object_json_gets_a_generic_body(self):
		response = Response("[1, 2]", status=400, mimetype="application/json")
		hide_guest_error_details(response, "Guest", "/api/method/x")
		self.assertEqual(json.loads(response.get_data()), {"error": error_response.generic_message(400)})

	def test_signed_in_user_error_is_unchanged(self):
		body = framework_error_body()
		response = json_response(body, 403)
		hide_guest_error_details(response, "reader@example.test", "/api/method/x")
		self.assertEqual(json.loads(response.get_data()), body)

	def test_guest_success_and_non_json_are_unchanged(self):
		success = json_response({"message": "ok"}, 200)
		hide_guest_error_details(success, "Guest", "/api/method/x")
		self.assertEqual(json.loads(success.get_data()), {"message": "ok"})
		page = Response("<html>Not Permitted</html>", status=403, mimetype="text/html")
		hide_guest_error_details(page, "Guest", "/panel")
		self.assertEqual(page.get_data(as_text=True), "<html>Not Permitted</html>")

	def test_streamed_response_is_left_alone(self):
		response = Response(iter([b'{"exc_type": "DataError"}']), status=417, mimetype="application/json")
		hide_guest_error_details(response, "Guest", "/api/method/x")
		self.assertTrue(response.is_streamed)
		self.assertEqual(response.status_code, 417)

	def test_none_response_is_ignored(self):
		hide_guest_error_details(None, "Guest", "/api/method/x")


class TestAfterRequestHook(unittest.TestCase):
	"""The existing after_request hook applies the guest rule to real responses."""

	def run_hook(self, user: str | None) -> Response:
		import frappe
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		from platform_core.shell.headers import add_security_headers

		saved = {name: getattr(frappe.local, name, None) for name in ("response_headers", "session", "path")}
		frappe.local.response_headers = {}
		frappe.local.session = frappe._dict(user=user) if user is not None else None
		frappe.local.path = None
		self.addCleanup(
			lambda: [setattr(frappe.local, name, saved_value) for name, saved_value in saved.items()]
		)
		response = json_response(framework_error_body(), 403)
		request = Request(EnvironBuilder(path="/api/resource/User").get_environ())
		add_security_headers(response, request)
		return response

	def test_hook_hides_guest_details(self):
		for user in ("Guest", None):
			with self.subTest(user=user):
				response = self.run_hook(user)
				self.assertEqual(
					json.loads(response.get_data()),
					{"exc_type": "DataError", "error": error_response.generic_message(403)},
				)
				self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

	def test_hook_keeps_signed_in_details(self):
		response = self.run_hook("reader@example.test")
		self.assertEqual(json.loads(response.get_data()), framework_error_body())


if __name__ == "__main__":
	unittest.main()
