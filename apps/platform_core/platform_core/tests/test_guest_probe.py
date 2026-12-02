"""White label: a guest who comes through the edge gets no answer from the built-in probe (AJA-5427).

The application framework answers its probe method to everyone. The answer is known for this
framework, so a visitor could learn what the site runs on. Expected values come from task AJA-5427:
the public answer is 404 without framework text, the health check keeps working, and a signed-in
caller keeps the answer.

The edge proxy always writes `X-Forwarded-For` (`deploy/tests/test_client_address.py`). The
container health check calls the app server directly, so its request has no such header.
HTTP requests run through the test client in a separate thread, like `test_desk_policy.py`.

The removed names are not written here. Only SHA-256 digests of the lowercase names are kept.
"""

import hashlib
import re

import frappe as framework
from frappe.core.doctype.user.user import generate_keys
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

from platform_core import hooks
from platform_core.tests.test_desk_policy import _sid, _user

ROOT = framework.__name__
PROBE = framework.ping.__name__
HANDLER = framework.handler.__name__
EDGE = {"X-Forwarded-For": "203.0.113.7"}
SIGNED_IN = "guest-probe-user@example.test"
HOOK = "platform_core.config.guest_probe.after_auth"
CREDENTIAL_HOOKS = (
	"platform_core.identity.service_token.validate",
	"platform_core.ai.agent_token.authenticate_request",
	"platform_core.ai.oauth.authenticate_request",
	"platform_core.identity.support_session.check_request",
)
# Every address that reaches the same probe function. The app server runs a "cmd" field first.
PROBE_PATHS = (
	f"/api/method/{PROBE}",
	f"/api/method/{PROBE}/",
	f"/api/method/{PROBE}/extra",
	f"/api/v1/method/{PROBE}",
	# The second API version has its own rule for the short name. It calls the function directly.
	f"/api/v2/method/{PROBE}",
	f"/api/v2/method/{PROBE}/",
	f"/api/method/{ROOT}.{PROBE}",
	f"/api/v1/method/{ROOT}.{PROBE}",
	f"/api/v2/method/{ROOT}.{PROBE}",
	f"/api/method/{HANDLER}.{PROBE}",
	f"/api/v2/method/{HANDLER}.{PROBE}",
	f"/?cmd={PROBE}",
	f"/panel?cmd={ROOT}.{PROBE}",
	f"/api/method/platform_core.api.auth.get_csrf_token?cmd={HANDLER}.{PROBE}",
)
# SHA-256 of the lowercase removed names: the framework, the ERP product, two server libraries.
REMOVED_NAME_DIGESTS = frozenset(
	{
		"88ccab686a7b6a5c5615cf91f96036853635b6a7c3bc29521dd1622f882af9e0",
		"9ad0884adda0b06bda82ab0f9519489d989ea43c02ae442f955fe0df8ff1924e",
		"dcbb4c34bbc7c46f93dc877e4a15143523daba0a5194fc182d2d1204d8cf8d6d",
		"18f5d48482daa90e044bcb33fcb39ce85c57b81f40d79edd78fdd72f6d287f31",
	}
)


def _removed_names(text):
	words = set(re.findall(r"[a-z0-9]+", text.lower()))
	return sorted(word for word in words if hashlib.sha256(word.encode()).hexdigest() in REMOVED_NAME_DIGESTS)


class TestGuestProbe(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		framework.set_user("Administrator")
		_user(SIGNED_IN, ["System Manager"])
		framework.db.commit()
		cls.sid = _sid(SIGNED_IN)
		keys = generate_keys(SIGNED_IN)
		cls.api_key = {"Authorization": f"token {keys['api_key']}:{keys['api_secret']}"}
		framework.db.commit()

	def call(self, path, *, headers=None, sid=None, post=None):
		client = get_test_client()
		if sid:
			client.set_cookie("sid", sid)
		kwargs = {"headers": headers or {}}
		if post is not None:
			return make_request(target=client.post, args=(path,), kwargs={**kwargs, "data": post})
		return make_request(target=client.get, args=(path,), kwargs=kwargs)

	def assert_closed(self, response, label):
		self.assertEqual(response.status_code, 404, label)
		self.assertEqual(response.get_data(), b"", label)
		headers = "\n".join(f"{name}: {content}" for name, content in response.headers)
		self.assertEqual(_removed_names(headers), [], label)
		self.assertNotIn("Set-Cookie", response.headers, label)

	def assert_answered(self, response, label, key="message"):
		self.assertEqual(response.status_code, 200, label)
		self.assertEqual(response.json, {key: "pong"}, label)

	# --- Guest through the edge -----------------------------------------------------------------

	def test_guest_through_the_edge_gets_a_plain_404(self):
		for path in PROBE_PATHS:
			with self.subTest(path=path):
				self.assert_closed(self.call(path, headers=EDGE), path)

	def test_guest_post_through_the_edge_gets_a_plain_404(self):
		for path, body in (
			(f"/api/method/{PROBE}", {}),
			(f"/api/v2/method/{PROBE}", {}),
			("/", {"cmd": PROBE}),
			("/api/method/logout", {"cmd": f"{ROOT}.{PROBE}"}),
		):
			with self.subTest(path=path, body=body):
				self.assert_closed(self.call(path, headers=EDGE, post=body), path)

	def test_standard_forwarded_header_also_marks_the_edge(self):
		response = self.call(f"/api/method/{PROBE}", headers={"Forwarded": "for=203.0.113.7"})
		self.assert_closed(response, "Forwarded")

	def test_wrong_credentials_do_not_open_the_probe(self):
		headers = {**EDGE, "Authorization": "token wrong:wrong"}
		response = self.call(f"/api/method/{PROBE}", headers=headers)
		self.assertIn(response.status_code, (401, 404))
		self.assertNotIn(b"pong", response.get_data())

	# --- Health check ---------------------------------------------------------------------------

	def test_direct_health_check_still_gets_the_answer(self):
		"""`deploy/compose/stack.yaml` calls 127.0.0.1:8000 in the container, without the edge."""
		self.assert_answered(self.call(f"/api/method/{PROBE}"), "direct")

	# --- Signed-in callers ----------------------------------------------------------------------

	def test_signed_in_user_keeps_the_answer_through_the_edge(self):
		# The second API version names its answer field "data".
		for path, key in (
			(f"/api/method/{PROBE}", "message"),
			(f"/api/v2/method/{ROOT}.{PROBE}", "data"),
			(f"/api/v2/method/{PROBE}", "data"),
		):
			with self.subTest(path=path):
				self.assert_answered(self.call(path, headers=EDGE, sid=self.sid), path, key)

	def test_api_key_caller_keeps_the_answer_through_the_edge(self):
		for path, key in ((f"/api/method/{PROBE}", "message"), (f"/api/v2/method/{PROBE}", "data")):
			with self.subTest(path=path):
				self.assert_answered(self.call(path, headers={**EDGE, **self.api_key}), path, key)

	# --- Other requests -------------------------------------------------------------------------

	def test_other_guest_requests_through_the_edge_are_not_closed(self):
		self.assertEqual(self.call("/login", headers=EDGE).status_code, 200)
		# The session check of a signed-out caller is another method. It keeps its own answer.
		session_check = self.call(f"/api/method/{ROOT}.auth.get_logged_user", headers=EDGE)
		self.assertNotEqual(session_check.status_code, 404)

	def test_similar_method_names_are_not_treated_as_the_probe(self):
		from platform_core.config import guest_probe

		for name in (f"{PROBE}x", f"{ROOT}.{PROBE}x", f"{ROOT}.auth.get_logged_user", "", ".", f".{PROBE}"):
			with self.subTest(name=name):
				self.assertFalse(guest_probe.is_probe(name))
		for name in (PROBE, f"{ROOT}.{PROBE}", f"{HANDLER}.{PROBE}"):
			with self.subTest(name=name):
				self.assertTrue(guest_probe.is_probe(name))

	# --- Hook order -----------------------------------------------------------------------------

	def test_hook_runs_after_the_credential_hooks(self):
		self.assertEqual(hooks.auth_hooks.count(HOOK), 1)
		for name in CREDENTIAL_HOOKS:
			with self.subTest(hook=name):
				self.assertLess(hooks.auth_hooks.index(name), hooks.auth_hooks.index(HOOK))
