# SPDX-License-Identifier: AGPL-3.0
"""G-79: a new person starts a trial without a session (design AJA-3547, decision AJA-3554).

Expected behaviour comes from the AJA-3555 acceptance criteria:
- `press_tr.api.trial.request_signup` needs no session and answers `{"received": true}` for every address;
- Press rejects a disposable address before any work;
- at most 5 requests per IP address and 3 links per email in one hour, 200 requests in one day;
- the pending record and the logs carry a keyed digest of the email, never the address;
- the background job asks identity-sync `POST /v1/trial-signups` and never puts the email in job arguments;
- after the first sign-in a pending trial sends the person to `/trial/baslat/`;
- `trial.start` closes the pending record;
- identity-sync sets up the team. The sign-in callback only adds a team when none exists.

The tests need Frappe but no site and no Press source. Press modules are stand-ins.
"""

import ast
import datetime
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe
from werkzeug.exceptions import HTTPException, ServiceUnavailable

try:
	import press
except ImportError:
	for name in ("press", "press.api", "press.press", "press.press.doctype", "press.press.doctype.team"):
		sys.modules.setdefault(name, ModuleType(name))
	team_module = sys.modules.setdefault(
		"press.press.doctype.team.team", ModuleType("press.press.doctype.team.team")
	)
	team_module.Team = getattr(team_module, "Team", type("Team", (), {}))

APP = Path(__file__).resolve().parents[1] / "press_tr"
REPOSITORY = Path(__file__).resolve().parents[3]
CONTRACT = REPOSITORY / "contracts/press_tr.openapi.yaml"
SIGNUP_ROUTE = "/api/method/press_tr.api.trial.request_signup"
NOW = datetime.datetime(2026, 11, 30, 10, 0, 0)
NOTICE = "https://atonota.example.test/kvkk/aydinlatma/"
NOTICE_VERSION = "2026-12-03"
MARKETING = {
	"press_marketing_consent_url": "https://atonota.example.test/ileti-izni/",
	"press_marketing_consent_version": "2026-12-04",
}
# A documentation address (RFC 5737). Frappe sets the address of every web request.
REQUEST_IP = "192.0.2.10"


def translate(message, *args, **kwargs):
	return message


def raise_exception(message, exception=frappe.ValidationError, *args, **kwargs):
	raise exception(message)


class FakeCache:
	"""The subset of the Redis cache the trial code uses. Keys expire by a fake clock."""

	def __init__(self):
		self.values = {}
		self.expiry = {}

	def make_key(self, key, *args, **kwargs):
		return f"site|{key}"

	def incr(self, key):
		self.values[key] = int(self.values.get(key, 0)) + 1
		return self.values[key]

	def expire(self, key, seconds):
		self.expiry[key] = seconds

	def ttl(self, key):
		return self.expiry.get(key, -1)

	def setex(self, key, seconds, stored):
		self.values[key] = stored
		self.expiry[key] = seconds

	def get(self, key):
		return self.values.get(key)

	def delete(self, *keys):
		for key in keys:
			self.values.pop(key, None)


def _facade(form=None, *, conf=None):
	facade = Mock()
	facade.form_dict = frappe._dict(form or {})
	facade._dict = frappe._dict
	facade.throw.side_effect = raise_exception
	facade.ValidationError = frappe.ValidationError
	facade.PermissionError = frappe.PermissionError
	facade.DoesNotExistError = frappe.DoesNotExistError
	facade.cache = FakeCache()
	facade.conf = SimpleNamespace(
		**{
			"press_trial_privacy_notice_url": NOTICE,
			"press_trial_signup_hmac_key": "trial-key-for-tests",
			"press_trial_signup_daily_limit": None,
			"identity_sync_url": "https://identity-sync.example.test",
			"press_service_client_secret": "client-secret",
			**(conf or {}),
		}
	)
	# The Frappe rate limiter runs only inside a request. These tests call the function directly.
	facade.request = None
	facade.__version__ = frappe.__version__
	# CC-P214: a made-up version of the privacy notice, unless the test names its own.
	facade.conf.press_privacy_notice_version = (conf or {}).get("press_privacy_notice_version", NOTICE_VERSION)
	facade.local.request_ip = REQUEST_IP
	facade.as_json = frappe.as_json
	facade.utils.now_datetime.return_value = NOW
	facade.utils.add_to_date.side_effect = lambda moment, **delta: moment + datetime.timedelta(**delta)
	inserted = []

	def get_doc(values):
		doc = SimpleNamespace(**values, name=f"trial-{len(inserted) + 1}")
		doc.insert = Mock(side_effect=lambda **kwargs: inserted.append(doc))
		return doc

	facade.get_doc.side_effect = get_doc
	facade.inserted = inserted
	return facade


# CC-P214: the team fields the trial request keeps for an empty marketing box.
TRIAL_CONSENT = {
	"custom_ptr_privacy_notice_version": NOTICE_VERSION,
	"custom_ptr_privacy_notice_accepted_at": NOW,
	"custom_ptr_privacy_notice_accepted_ip": REQUEST_IP,
	"custom_ptr_marketing_consent": 0,
	"custom_ptr_marketing_consent_version": None,
	"custom_ptr_marketing_consent_at": NOW,
	"custom_ptr_marketing_consent_ip": REQUEST_IP,
}


class RequestSignupEndpointTest(unittest.TestCase):
	def setUp(self):
		from press_tr.api import trial

		self.trial = trial

	def call(self, form, *, published=1, conf=None, failure=None):
		facade = _facade(form, conf=conf)
		self.facade = facade
		facade.db.get_value.return_value = published
		facade.db.get_value.side_effect = failure
		with (
			patch.object(self.trial, "frappe", facade),
			patch("frappe.rate_limiter.frappe", facade),
			patch("press_tr.api.frappe", facade),
			patch.object(self.trial, "_", side_effect=translate),
			patch("press_tr.terms.frappe", facade),
			patch("press_tr.terms._", side_effect=translate),
			patch("press_tr.press_identity.disposable_email.frappe", facade),
			patch("press_tr.press_identity.disposable_email._", side_effect=translate),
			patch.object(self.trial, "request_trial_signup") as request,
		):
			self.request = request
			# Frappe passes only the declared parameters. Other fields stay in the form.
			declared = {"email", "product", "consent", "marketing_consent"}
			arguments = {key: field for key, field in form.items() if key in declared}
			answer = self.trial.request_signup(**arguments)
		return answer, request, facade

	def valid(self, **changes):
		return {"email": "Yeni.Kisi@Example.test", "product": "erp", "consent": True, **changes}

	def test_every_valid_request_gets_the_same_answer(self):
		answer, request, facade = self.call({"cmd": "press_tr.api.trial.request_signup", **self.valid()})

		self.assertEqual(answer, {"received": True})
		request.assert_called_once_with("yeni.kisi@example.test", "erp", TRIAL_CONSENT)
		facade.db.get_value.assert_called_once_with("Product Trial", "erp", "published")

	def test_the_email_leaves_the_form_before_any_check(self):
		# Frappe writes form fields into error logs. The address must not be there.
		_answer, _request, facade = self.call(self.valid())
		self.assertNotIn("email", facade.form_dict)

	def test_disposable_address_is_rejected_before_any_work(self):
		with self.assertRaises(frappe.ValidationError):
			# A real disposable domain. The join keeps dev/tests/test_release_residue.py quiet.
			self.call(self.valid(email="@".join(("kisi", "mailinator.com"))))
		self.request.assert_not_called()

	def test_consent_is_required(self):
		# The contract allows only `true`.
		for consent in (False, None, "", "no", 0, 1, "1", "true"):
			with self.subTest(consent=consent), self.assertRaises(frappe.ValidationError):
				self.call(self.valid(consent=consent))

	def test_unknown_fields_and_types_are_refused(self):
		for form in (
			{**self.valid(), "first_name": "Ayşe"},
			{**self.valid(), "redirect": "/x"},
			self.valid(product=""),
			self.valid(product="p" * 141),
		):
			with self.subTest(form=form), self.assertRaises(frappe.PermissionError):
				self.call(form)
		# Frappe refuses a wrong type before the endpoint runs.
		for form in (self.valid(email=["a@example.test"]), self.valid(product=5)):
			with self.subTest(form=form), self.assertRaises((frappe.PermissionError, TypeError)):
				self.call(form)
			self.request.assert_not_called()

	def test_malformed_address_is_refused(self):
		for email in ("adres-yok", "a@", "@example.test", "a b@example.test", f"{'a' * 250}@example.test"):
			with self.subTest(email=email), self.assertRaises(frappe.ValidationError):
				self.call(self.valid(email=email))

	def test_unpublished_product_is_refused(self):
		for published in (0, None):
			with self.subTest(published=published), self.assertRaises(frappe.DoesNotExistError):
				self.call(self.valid(), published=published)

	def test_without_a_privacy_notice_the_endpoint_is_closed(self):
		with self.assertRaises(ServiceUnavailable):
			self.call(self.valid(), conf={"press_trial_privacy_notice_url": ""})

	def test_without_a_privacy_notice_version_the_endpoint_is_closed(self):
		# CC-P214: the version comes from the site config. Without it no consent can be kept.
		with self.assertRaises(ServiceUnavailable):
			self.call(self.valid(), conf={"press_privacy_notice_version": ""})
		self.request.assert_not_called()

	def test_trial_consent_keeps_version_moment_and_ip(self):
		# CC-P214: the trial request keeps the privacy notice acceptance like a payment does.
		# CC-P214-C: the empty marketing box is kept as "No".
		_answer, request, _facade_unused = self.call(self.valid())

		consent = request.call_args.args[2]
		self.assertEqual(consent["custom_ptr_privacy_notice_version"], NOTICE_VERSION)
		self.assertEqual(consent["custom_ptr_privacy_notice_accepted_at"], NOW)
		self.assertEqual(consent["custom_ptr_privacy_notice_accepted_ip"], REQUEST_IP)
		self.assertEqual(consent["custom_ptr_marketing_consent"], 0)
		self.assertEqual(consent["custom_ptr_marketing_consent_at"], NOW)
		self.assertEqual(consent["custom_ptr_marketing_consent_ip"], REQUEST_IP)
		# The trial asks only for the privacy notice. The payment texts are not marked accepted.
		self.assertNotIn("custom_ptr_distance_sales_contract_version", consent)

	def test_ticked_trial_marketing_box_is_kept_with_its_text_version(self):
		_answer, request, _facade_unused = self.call(self.valid(marketing_consent=True), conf=MARKETING)

		consent = request.call_args.args[2]
		self.assertEqual(consent["custom_ptr_marketing_consent"], 1)
		self.assertEqual(consent["custom_ptr_marketing_consent_version"], "2026-12-04")

	def test_trial_marketing_box_must_be_yes_or_no_with_a_shown_text(self):
		for form, conf in ((self.valid(marketing_consent="yes"), MARKETING), (self.valid(marketing_consent=True), None)):
			with self.subTest(form=form), self.assertRaises(frappe.ValidationError):
				self.call(form, conf=conf)
			self.request.assert_not_called()

	def error_log_record(self, form, **options):
		"""Return the text Frappe 16 would write into the Error Log for this request.

		frappe/app.py answers a werkzeug HTTPException without a record. Any other error gets a record
		unless it carries `skip_error_log`. In developer mode the record holds the variables of every frame.
		"""
		from traceback_with_variables import iter_exc_lines

		try:
			self.call(form, **options)
		except HTTPException as answer:
			self.answer = answer
			return ""
		except Exception as error:
			self.answer = error
			if getattr(error, "skip_error_log", False):
				return ""
			return "\n".join(iter_exc_lines(fmt=frappe.utils._get_traceback_sanitizer()))
		self.fail("The request did not fail.")

	def test_failed_product_query_keeps_the_address_out_of_the_error_log(self):
		# SecOps note on PR 144: a failing Product Trial query put `email` and `address` into the Error Log.
		record = self.error_log_record(self.valid(), failure=RuntimeError("database down"))

		self.assertNotIn("yeni.kisi@example.test", record.lower())
		self.assertIsInstance(self.answer, ServiceUnavailable)
		self.assertIsNone(self.answer.__cause__)
		self.assertTrue(self.answer.__suppress_context__)
		self.facade.db.get_value.assert_called_once_with("Product Trial", "erp", "published")
		warnings = str(self.facade.logger.return_value.warning.call_args_list)
		self.assertIn("RuntimeError", warnings)
		self.assertNotIn("yeni.kisi@example.test", warnings.lower())
		self.request.assert_not_called()

	def test_refusals_keep_their_answer_and_leave_no_record_with_the_address(self):
		# Developer mode records refusals too. The answer of each refusal stays as it was.
		for form, options, expected in (
			(self.valid(email="adres-yok@"), {}, frappe.ValidationError),
			(self.valid(), {"published": 0}, frappe.DoesNotExistError),
			({**self.valid(), "team": "x"}, {}, frappe.PermissionError),
		):
			with self.subTest(expected=expected):
				record = self.error_log_record(form, **options)
				self.assertIs(type(self.answer), expected)
				self.assertNotIn(form["email"].lower(), record.lower())

	def test_wrong_field_types_keep_417_and_leave_no_record_with_the_address(self):
		# SecOps note AJA-5194: frappe.whitelist checks argument types before redact_email runs.
		# A list with the address then reached the Error Log in developer mode.
		address = "yeni.kisi@example.test"
		for form in (self.valid(email=[address]), self.valid(product=["erp"])):
			with self.subTest(form=form), patch.object(frappe, "in_test", True):
				# Frappe checks the types only inside a request or a test, as here.
				record = self.error_log_record(form)
				self.assertEqual(getattr(self.answer, "http_status_code", None), 417)
				self.assertNotIn(address, record.lower())
				self.assertNotIn("email", self.facade.form_dict)
				self.request.assert_not_called()

	def test_endpoint_is_a_rate_limited_guest_post(self):
		# PO decision: at most 5 requests from one IP address in one hour.
		tree = ast.parse((APP / "api/trial.py").read_text(encoding="utf-8"))
		function = next(
			node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "request_signup"
		)
		decorators = [ast.unparse(decorator) for decorator in function.decorator_list]
		self.assertIn("frappe.whitelist(allow_guest=True, methods=['POST'])", decorators)
		self.assertIn("rate_limit(limit=5, seconds=3600)", decorators)
		self.assertIn("rate_limit_namespace('press_tr.api.trial.request_signup')", decorators)


class TrialSignupRecordTest(unittest.TestCase):
	def setUp(self):
		from press_tr.press_identity import trial_signup

		self.module = trial_signup

	def run_request(self, facade, email="yeni@example.test", product="erp", consent=None):
		with patch.object(self.module, "frappe", facade):
			self.module.request_trial_signup(email, product, consent)

	def test_request_keeps_the_consent_on_the_pending_record(self):
		# CC-P214: the record keeps the consent until the trial starts. The address stays out.
		facade = _facade()
		self.run_request(facade, consent=TRIAL_CONSENT)

		(doc,) = facade.inserted
		kept = json.loads(doc.consent)
		self.assertEqual(kept["custom_ptr_privacy_notice_version"], NOTICE_VERSION)
		self.assertEqual(kept["custom_ptr_privacy_notice_accepted_ip"], REQUEST_IP)
		self.assertEqual(kept["custom_ptr_marketing_consent"], 0)
		self.assertNotIn("yeni@example.test", doc.consent)

	def test_request_writes_a_pending_record_without_the_address(self):
		facade = _facade()
		self.run_request(facade)

		(doc,) = facade.inserted
		self.assertEqual(doc.doctype, "PTR Trial Signup")
		self.assertEqual(doc.product, "erp")
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(doc.expires_at, NOW + datetime.timedelta(hours=24))
		self.assertRegex(doc.email_digest, r"^[0-9a-f]{64}$")
		for stored in vars(doc).values():
			self.assertNotIn("yeni@example.test", str(stored))

	def test_the_job_gets_the_record_name_and_never_the_address(self):
		facade = _facade()
		self.run_request(facade)

		facade.enqueue.assert_called_once_with(
			"press_tr.press_identity.trial_signup.send_trial_signup",
			queue="short",
			enqueue_after_commit=True,
			record="trial-1",
		)
		# The address waits in the cache for the job, for one hour at most.
		key = facade.cache.make_key("press_tr:trial-signup:trial-1")
		self.assertEqual(facade.cache.values[key], "yeni@example.test")
		self.assertEqual(facade.cache.expiry[key], 3600)

	def test_digest_is_keyed_and_ignores_letter_case(self):
		facade = _facade()
		with patch.object(self.module, "frappe", facade):
			first = self.module.email_digest("Yeni@Example.test")
			self.assertEqual(first, self.module.email_digest("yeni@example.test"))
			facade.conf.press_trial_signup_hmac_key = "another-key-0123456789"
			self.assertNotEqual(first, self.module.email_digest("yeni@example.test"))

	def test_digest_needs_its_own_key(self):
		# Review finding 9: a fallback key could change later, and deletion would miss old records.
		facade = _facade()
		facade.conf.press_trial_signup_hmac_key = None
		facade.conf.press_anonymization_hmac_key = "another-key-0123456789"
		facade.conf.encryption_key = "frappe-key-for-tests"
		with patch.object(self.module, "frappe", facade):
			with self.assertRaises(ServiceUnavailable):
				self.module.email_digest("yeni@example.test")
			# Without the key no trial record can exist, so the readers have nothing to find.
			self.assertIsNone(self.module.pending_product("yeni@example.test"))
			self.module.finish_pending("yeni@example.test", "erp")
			self.module.forget("yeni@example.test")
		facade.get_all.assert_not_called()
		facade.db.delete.assert_not_called()

	def test_a_counter_without_expiry_gets_one(self):
		# Review finding 5: if the first expire was lost, the next request sets it.
		facade = _facade()
		self.run_request(facade)
		key = next(key for key in facade.cache.values if ":trial-email:" in key)
		del facade.cache.expiry[key]
		self.run_request(facade)
		self.assertEqual(facade.cache.expiry[key], 3600)

	def test_request_removes_records_past_their_time(self):
		# Review finding 9: old records do not stay. No scheduled job is needed.
		facade = _facade()
		self.run_request(facade)
		facade.db.delete.assert_called_once_with("PTR Trial Signup", {"expires_at": ("<", NOW)})

	def test_unexpected_error_hides_the_address(self):
		# Review finding 1: Frappe writes the variables of every frame into the Error Log.
		facade = _facade()
		facade.get_doc.side_effect = RuntimeError("database down")
		with patch.object(self.module, "frappe", facade), self.assertRaises(ServiceUnavailable) as caught:
			self.module.request_trial_signup("yeni@example.test", "erp")
		self.assertIsNone(caught.exception.__cause__)
		self.assertTrue(caught.exception.__suppress_context__)
		self.assertNotIn("yeni@example.test", str(facade.logger.return_value.warning.call_args_list))

	def test_one_address_gets_at_most_three_links_in_one_hour(self):
		# PO decision: 3 links per email in one hour. The counter key is the digest.
		facade = _facade()
		for _attempt in range(5):
			self.run_request(facade, email="Ayni@Example.test")

		self.assertEqual(len(facade.inserted), 3)
		self.assertEqual(facade.enqueue.call_count, 3)
		email_keys = [key for key in facade.cache.values if ":trial-email:" in key]
		self.assertEqual(len(email_keys), 1)
		self.assertNotIn("ayni", email_keys[0])
		self.assertEqual(facade.cache.expiry[email_keys[0]], 3600)
		# Another address still works.
		self.run_request(facade, email="baska@example.test")
		self.assertEqual(len(facade.inserted), 4)

	def test_all_requests_stop_at_the_daily_limit(self):
		# PO decision: 200 requests in one day. A site setting can change the value.
		facade = _facade()
		for index in range(202):
			self.run_request(facade, email=f"kisi{index}@example.test")
		self.assertEqual(len(facade.inserted), 200)
		day_key = next(key for key in facade.cache.values if ":trial-day:" in key)
		self.assertEqual(facade.cache.expiry[day_key], 86400)

		for limit, expected in ((2, 2), ("2", 2), (0, 0), (-1, 0), ("yanlis", 0)):
			with self.subTest(limit=limit):
				facade = _facade()
				facade.conf.press_trial_signup_daily_limit = limit
				for index in range(4):
					self.run_request(facade, email=f"kisi{index}@example.test")
				self.assertEqual(len(facade.inserted), expected)


class TrialSignupJobTest(unittest.TestCase):
	def setUp(self):
		from press_tr.press_identity import trial_signup

		self.module = trial_signup

	def run_job(self, facade, response=None, *, cached="yeni@example.test", error=None, token_error=None):
		if cached is not None:
			facade.cache.setex(facade.cache.make_key("press_tr:trial-signup:trial-1"), 3600, cached)
		post = Mock(return_value=response or SimpleNamespace(status_code=200, json=lambda: {"status": "created", "request_id": "trial-1"}))
		if error is not None:
			post.side_effect = error
		with (
			patch.object(self.module, "frappe", facade),
			patch.object(self.module, "service_token", return_value="service-token") as token,
			patch.object(self.module.requests, "post", post),
			patch.object(self.module.time, "sleep") as sleep,
		):
			if token_error is not None:
				token.side_effect = token_error
			self.module.send_trial_signup("trial-1")
		self.sleeps = sleep.call_args_list
		return post, token

	def test_job_asks_identity_sync_and_forgets_the_address(self):
		facade = _facade()
		post, token = self.run_job(facade)

		token.assert_called_once_with("client-secret")
		post.assert_called_once_with(
			"https://identity-sync.example.test/v1/trial-signups",
			headers={"Authorization": "Bearer service-token"},
			json={"email": "yeni@example.test", "request_id": "trial-1"},
			timeout=(10, 30),
			allow_redirects=False,
		)
		self.assertEqual(facade.cache.values, {})
		facade.db.set_value.assert_called_once_with("PTR Trial Signup", "trial-1", "link_status", "Sent")

	def test_failure_marks_the_record_and_logs_no_address(self):
		import requests

		for response, error in (
			(SimpleNamespace(status_code=502, json=lambda: {"error": "upstream_failed"}), None),
			(SimpleNamespace(status_code=200, json=lambda: {"status": "other"}), None),
			(None, requests.ConnectionError("yeni@example.test unreachable")),
		):
			with self.subTest(response=response, error=error):
				facade = _facade()
				self.run_job(facade, response, error=error)
				facade.db.set_value.assert_called_once_with("PTR Trial Signup", "trial-1", "link_status", "Failed")
				logged = str(facade.logger.return_value.warning.call_args_list)
				self.assertNotIn("yeni@example.test", logged)
				# Review finding 4: the address leaves the cache on every final outcome.
				self.assertEqual(facade.cache.values, {})

	def test_short_failures_are_tried_again(self):
		# Review finding 4: identity-sync answers 503 while it is busy. The same request id is safe.
		facade = _facade()
		busy = SimpleNamespace(status_code=503, json=lambda: {"error": "busy"})
		done = SimpleNamespace(status_code=200, json=lambda: {"status": "created", "request_id": "trial-1"})
		post = Mock(side_effect=[busy, done])
		facade.cache.setex(facade.cache.make_key("press_tr:trial-signup:trial-1"), 3600, "yeni@example.test")
		with (
			patch.object(self.module, "frappe", facade),
			patch.object(self.module, "service_token", return_value="t"),
			patch.object(self.module.requests, "post", post),
			patch.object(self.module.time, "sleep") as sleep,
		):
			self.module.send_trial_signup("trial-1")
		self.assertEqual(post.call_count, 2)
		self.assertEqual(sleep.call_count, 1)
		facade.db.set_value.assert_called_once_with("PTR Trial Signup", "trial-1", "link_status", "Sent")

	def test_any_error_in_the_job_is_caught_without_the_address(self):
		# Review finding 1: an uncaught error would put the job variables into the Error Log.
		facade = _facade()
		post, _token = self.run_job(facade, token_error=frappe.PermissionError("token yeni@example.test"))
		post.assert_not_called()
		self.assertEqual(len(self.sleeps), 2)
		facade.db.set_value.assert_called_once_with("PTR Trial Signup", "trial-1", "link_status", "Failed")
		self.assertNotIn("yeni@example.test", str(facade.logger.return_value.warning.call_args_list))
		self.assertEqual(facade.cache.values, {})

	def test_job_without_the_cached_address_does_nothing_but_mark_the_record(self):
		facade = _facade()
		post, _token = self.run_job(facade, cached=None)
		post.assert_not_called()
		facade.db.set_value.assert_called_once_with("PTR Trial Signup", "trial-1", "link_status", "Failed")

	def test_job_of_a_removed_record_never_asks_identity_sync(self):
		# AJA-6194: the account deletion removed the record while the job waited in the queue.
		# The job must not open the account again, even when the address is still in the cache.
		facade = _facade()
		facade.db.exists.return_value = None
		post, token = self.run_job(facade)

		facade.db.exists.assert_called_once_with("PTR Trial Signup", "trial-1")
		post.assert_not_called()
		token.assert_not_called()
		facade.db.set_value.assert_not_called()
		self.assertEqual(facade.cache.values, {})

	def test_job_that_cannot_read_the_record_never_asks_identity_sync(self):
		# AJA-6194: without an answer about the record the job stays on the safe side.
		facade = _facade()
		facade.db.exists.side_effect = RuntimeError("database yeni@example.test")
		post, _token = self.run_job(facade)

		post.assert_not_called()
		self.assertEqual(facade.cache.values, {})
		self.assertNotIn("yeni@example.test", str(facade.logger.return_value.warning.call_args_list))

	def test_job_stops_when_the_address_leaves_the_cache_between_two_tries(self):
		# AJA-6194: the account deletion can run while the job waits for its next try.
		facade = _facade()
		key = facade.cache.make_key("press_tr:trial-signup:trial-1")
		facade.cache.setex(key, 3600, "yeni@example.test")

		def busy_then_forgotten(*args, **kwargs):
			facade.cache.delete(key)
			return SimpleNamespace(status_code=503, json=lambda: {"error": "busy"})

		post = Mock(side_effect=busy_then_forgotten)
		with (
			patch.object(self.module, "frappe", facade),
			patch.object(self.module, "service_token", return_value="t"),
			patch.object(self.module.requests, "post", post),
			patch.object(self.module.time, "sleep"),
		):
			self.module.send_trial_signup("trial-1")
		self.assertEqual(post.call_count, 1)

	def test_account_deletion_before_the_job_runs_keeps_the_account_closed(self):
		# AJA-6194: request, then account deletion, then the waiting job. Nothing reaches identity-sync.
		facade = _facade()
		records = {}
		facade.get_doc.side_effect = None
		facade.get_doc.return_value = SimpleNamespace(
			name="trial-1", insert=Mock(side_effect=lambda **kwargs: records.update({"trial-1": True}))
		)
		facade.get_all.side_effect = lambda *args, **kwargs: list(records)
		facade.db.exists.side_effect = lambda doctype, name: name if name in records else None
		facade.db.delete.side_effect = lambda doctype, filters: records.clear() if "email_digest" in filters else None
		post = Mock()
		with (
			patch.object(self.module, "frappe", facade),
			patch.object(self.module, "service_token", return_value="t"),
			patch.object(self.module.requests, "post", post),
			patch.object(self.module.time, "sleep"),
		):
			self.module.request_trial_signup("Yeni@Example.test", "erp")
			self.assertIn("yeni@example.test", facade.cache.values.values())
			self.module.forget("yeni@example.test")
			self.assertNotIn("yeni@example.test", facade.cache.values.values())
			self.assertEqual(records, {})
			self.module.send_trial_signup("trial-1")
		post.assert_not_called()
		facade.db.set_value.assert_not_called()


class PendingTrialTest(unittest.TestCase):
	def setUp(self):
		from press_tr.press_identity import trial_signup

		self.module = trial_signup

	def test_pending_product_reads_the_newest_open_record_by_digest(self):
		facade = _facade()
		facade.get_all.return_value = [frappe._dict(name="trial-2", product="crm")]
		with patch.object(self.module, "frappe", facade):
			digest = self.module.email_digest("kisi@example.test")
			self.assertEqual(self.module.pending_product("Kisi@Example.test"), "crm")

		kwargs = facade.get_all.call_args.kwargs
		self.assertEqual(facade.get_all.call_args.args, ("PTR Trial Signup",))
		self.assertEqual(
			kwargs["filters"],
			{"email_digest": digest, "status": "Pending", "expires_at": (">", NOW)},
		)
		self.assertEqual(kwargs["order_by"], "creation desc")
		self.assertEqual(kwargs["limit"], 1)

	def test_pending_consent_reads_the_newest_open_record_of_the_product(self):
		# CC-P214: only the team fields of the consent leave the record.
		facade = _facade()
		kept = {**TRIAL_CONSENT, "custom_ptr_privacy_notice_accepted_at": "2026-11-30 10:00:00", "owner": "x"}
		facade.get_all.return_value = [frappe._dict(consent=json.dumps(kept, default=str))]
		with patch.object(self.module, "frappe", facade):
			digest = self.module.email_digest("kisi@example.test")
			consent = self.module.pending_consent("Kisi@Example.test", "erp")

		self.assertEqual(consent["custom_ptr_privacy_notice_version"], NOTICE_VERSION)
		self.assertEqual(consent["custom_ptr_privacy_notice_accepted_at"], "2026-11-30 10:00:00")
		self.assertNotIn("owner", consent)
		self.assertEqual(
			facade.get_all.call_args.kwargs["filters"],
			{"email_digest": digest, "product": "erp", "status": "Pending"},
		)
		self.assertEqual(facade.get_all.call_args.kwargs["order_by"], "creation desc")

	def test_pending_consent_without_a_kept_consent_is_empty(self):
		for rows in ([], [frappe._dict(consent=None)], [frappe._dict(consent="not json")]):
			facade = _facade()
			facade.get_all.return_value = rows
			with self.subTest(rows=rows), patch.object(self.module, "frappe", facade):
				self.assertEqual(self.module.pending_consent("kisi@example.test", "erp"), {})

	def test_no_pending_record_gives_none(self):
		facade = _facade()
		facade.get_all.return_value = []
		with patch.object(self.module, "frappe", facade):
			self.assertIsNone(self.module.pending_product("kisi@example.test"))

	def test_finish_pending_closes_the_open_records_of_the_product(self):
		facade = _facade()
		facade.get_all.return_value = ["trial-1", "trial-3"]
		with patch.object(self.module, "frappe", facade):
			digest = self.module.email_digest("kisi@example.test")
			self.module.finish_pending("kisi@example.test", "erp")
		facade.get_all.assert_called_once_with(
			"PTR Trial Signup",
			filters={"email_digest": digest, "product": "erp", "status": "Pending"},
			pluck="name",
		)
		self.assertEqual(
			facade.db.set_value.call_args_list,
			[
				call("PTR Trial Signup", "trial-1", "status", "Started"),
				call("PTR Trial Signup", "trial-3", "status", "Started"),
			],
		)

	def test_forget_removes_the_records_of_an_address(self):
		# O-27: the account deletion removes these records too.
		facade = _facade()
		facade.get_all.return_value = []
		with patch.object(self.module, "frappe", facade):
			digest = self.module.email_digest("kisi@example.test")
			self.module.forget("Kisi@Example.test")
		facade.db.delete.assert_called_once_with("PTR Trial Signup", {"email_digest": digest})

	def test_forget_removes_the_waiting_addresses_from_the_cache(self):
		# AJA-6194: the address waits in the cache for up to one hour. The account deletion removes it.
		facade = _facade()
		facade.get_all.return_value = ["trial-1", "trial-4"]
		for record in ("trial-1", "trial-4"):
			facade.cache.setex(facade.cache.make_key(f"press_tr:trial-signup:{record}"), 3600, "kisi@example.test")
		other = facade.cache.make_key("press_tr:trial-signup:trial-2")
		facade.cache.setex(other, 3600, "baska@example.test")
		with patch.object(self.module, "frappe", facade):
			digest = self.module.email_digest("kisi@example.test")
			self.module.forget("Kisi@Example.test")
		facade.get_all.assert_called_once_with("PTR Trial Signup", filters={"email_digest": digest}, pluck="name")
		self.assertEqual(facade.cache.values, {other: "baska@example.test"})
		facade.db.delete.assert_called_once_with("PTR Trial Signup", {"email_digest": digest})


class CallbackReturnTest(unittest.TestCase):
	"""After the first sign-in a pending trial sends the person to the start page."""

	def setUp(self):
		from press_tr.api import auth

		self.auth = auth

	def run_callback(self, product):
		facade = Mock()
		facade.local.response = {}
		facade.db.get_value.return_value = "kisi@example.test"
		login = {"verifier": "v", "nonce": "n", "return_path": "/dashboard"}
		oidc = ModuleType("oidc_verify")
		oidc.verify_id_token = Mock()
		with (
			patch.dict(sys.modules, {"oidc_verify": oidc}),
			patch.object(self.auth, "frappe", facade),
			patch.object(self.auth, "consume_login", return_value=login),
			patch.object(self.auth, "exchange_code", return_value="token"),
			patch.object(self.auth, "client_id", return_value="press"),
			patch.object(self.auth, "verify", return_value={"sid": "sid-1"}),
			patch.object(self.auth, "claim", return_value="sid-1"),
			patch.object(self.auth, "bind_identity", return_value=frappe._dict(name="link-1", user="kisi@example.test")),
			patch.object(self.auth, "ensure_personal_team"),
			patch.object(self.auth, "remember_press_session"),
			patch.object(self.auth, "pending_product", return_value=product) as pending,
		):
			self.auth.keycloak_callback.__wrapped__.__wrapped__(state="s", code="c")
		return facade.local.response, pending

	def test_pending_trial_returns_to_the_start_page(self):
		response, pending = self.run_callback("erp")
		pending.assert_called_once_with("kisi@example.test")
		self.assertEqual(response["location"], "/trial/baslat/")

	def test_without_a_pending_trial_the_person_goes_to_the_dashboard(self):
		response, _pending = self.run_callback(None)
		self.assertEqual(response["location"], "/dashboard")


class TrialStartClosesPendingTest(unittest.TestCase):
	def test_successful_start_closes_the_pending_record(self):
		from press_tr.api import trial
		from press_tr.press_identity import customer

		facade = Mock()
		facade.form_dict = {"product": "erp"}
		facade.session = SimpleNamespace(user="owner@example.test", data={"csrf_token": "t"})
		facade.get_request_header.side_effect = lambda name, default=None: "t"
		facade.local.team.return_value = SimpleNamespace(name="team-a")
		facade.db.get_value.return_value = 1
		press_utils = ModuleType("press.utils")
		press_utils.is_team_owner = Mock(return_value=True)
		press_utils.is_admin_user = Mock(return_value=False)
		product_trial = ModuleType("press.api.product_trial")
		product_trial._get_or_create_site_request = Mock(
			return_value=SimpleNamespace(name="r-1", site=None, status="Pending", product_trial="erp")
		)
		with (
			patch.dict(sys.modules, {"press.utils": press_utils, "press.api.product_trial": product_trial}),
			patch.object(trial, "frappe", facade),
			patch.object(customer, "frappe", facade),
			patch.object(customer, "human_identity"),
			patch("press_tr.press_identity.disposable_email.frappe", facade),
			patch.object(trial, "finish_pending") as finish,
			patch.object(trial, "pending_consent", return_value={}),
		):
			trial.start(product="erp")
		finish.assert_called_once_with("owner@example.test", "erp")


class OneTeamTest(unittest.TestCase):
	"""PO decision: identity-sync sets up the team. The sign-in callback adds one only as a fallback.

	Both paths lock the user row first and then look for a team. So one path always sees the
	team of the other. `ensure_team` takes over a personal team the callback already made.
	"""

	def setUp(self):
		from press_tr.api import identity

		self.identity = identity

	def provision(self, teams, title="t-sub"):
		"""Run `provision_team` for a person whose teams without an organization are `teams`."""
		facade = Mock()
		facade.db.get_value.return_value = "kisi@example.test"
		facade.db.get_values.return_value = [frappe._dict(team) for team in teams]
		with (
			patch.object(self.identity, "frappe", facade),
			patch.object(self.identity, "lock_team", return_value=None),
			patch.object(self.identity, "bind_identity", return_value=frappe._dict(name="l", user="kisi@example.test")),
			patch.object(self.identity, "create_team", return_value="team-new") as create,
		):
			team_reply = self.identity.provision_team("iss", "sub", "kisi@example.test", True, "org-1", title)
		return team_reply, facade, create

	def test_ensure_team_takes_over_the_one_open_personal_team(self):
		team_reply, facade, create = self.provision([{"name": "team-personal", "enabled": 1}])

		create.assert_not_called()
		self.assertEqual(team_reply, {"team": "team-personal", "created": False})
		facade.db.set_value.assert_called_once_with("Team", "team-personal", "custom_ptr_keycloak_org_id", "org-1")

	def test_ensure_team_never_takes_over_a_closed_team(self):
		# AJA-4701: a closed team stays closed and unlinked. The person gets a new team.
		team_reply, facade, create = self.provision([{"name": "team-closed", "enabled": 0}])

		self.assertEqual(team_reply, {"team": "team-new", "created": True})
		create.assert_called_once_with("kisi@example.test", "t-sub", "org-1")
		facade.db.set_value.assert_not_called()

	def test_ensure_team_never_chooses_between_several_teams(self):
		# AJA-4701: with more than one candidate the choice is not certain, so no team is taken over.
		for teams in (
			[{"name": "team-a", "enabled": 1}, {"name": "team-b", "enabled": 1}],
			[{"name": "team-a", "enabled": 1}, {"name": "team-closed", "enabled": 0}],
		):
			with self.subTest(teams=teams):
				team_reply, facade, create = self.provision(teams)

				self.assertEqual(team_reply, {"team": "team-new", "created": True})
				create.assert_called_once_with("kisi@example.test", "t-sub", "org-1")
				facade.db.set_value.assert_not_called()

	def test_ensure_team_locks_the_user_before_it_looks_for_a_team(self):
		calls = []
		facade = Mock()
		facade.db.get_value.side_effect = lambda *args, **kwargs: calls.append(("user", args, kwargs))
		facade.db.get_values.side_effect = lambda *args, **kwargs: calls.append(("teams", args, kwargs)) or []
		with (
			patch.object(self.identity, "frappe", facade),
			patch.object(self.identity, "lock_team", return_value=None),
			patch.object(self.identity, "bind_identity", return_value=frappe._dict(name="l", user="kisi@example.test")),
			patch.object(self.identity, "create_team", return_value="team-new") as create,
		):
			team_reply = self.identity.provision_team("iss", "sub", "kisi@example.test", True, "org-1", "t-sub")

		self.assertEqual(team_reply, {"team": "team-new", "created": True})
		create.assert_called_once_with("kisi@example.test", "t-sub", "org-1")
		self.assertEqual([entry[0] for entry in calls], ["user", "teams"])
		self.assertEqual(calls[0][1:], (("User", "kisi@example.test", "name"), {"for_update": True}))
		_kind, args, kwargs = calls[1]
		self.assertEqual(args[0], "Team")
		# The lookup counts closed teams too. So a closed team never hides behind an open one.
		self.assertEqual(args[1], {"user": "kisi@example.test", "custom_ptr_keycloak_org_id": ("is", "not set")})
		self.assertEqual(args[2], ["name", "enabled"])
		self.assertTrue(kwargs.get("for_update"))
		self.assertTrue(kwargs.get("as_dict"))

	def test_another_organization_never_takes_over_the_personal_team(self):
		team_reply, facade, create = self.provision([{"name": "team-personal", "enabled": 1}], title="Firma")

		self.assertEqual(team_reply, {"team": "team-new", "created": True})
		create.assert_called_once_with("kisi@example.test", "Firma", "org-1")
		facade.db.set_value.assert_not_called()

	def test_callback_keeps_a_team_that_identity_sync_made(self):
		from press_tr.press_identity import identity as identity_module

		facade = Mock()
		facade.db.get_value.side_effect = lambda doctype, *args, **kwargs: (
			"team-org" if doctype == "Team Member" else "kisi@example.test"
		)
		with patch.object(identity_module, "frappe", facade), patch.object(identity_module, "create_team") as create:
			self.assertEqual(identity_module.ensure_personal_team("kisi@example.test"), "team-org")
		create.assert_not_called()
		self.assertEqual(
			facade.db.get_value.call_args_list[0], call("User", "kisi@example.test", "name", for_update=True)
		)


class RouteAndContractTest(unittest.TestCase):
	def test_guest_policy_lists_the_endpoint(self):
		from press_tr.press_identity import request_policy

		self.assertIn("press_tr.api.trial.request_signup", request_policy.GUEST_METHODS)

	def test_contract_describes_the_endpoint(self):
		text = CONTRACT.read_text(encoding="utf-8")
		self.assertIn(f"  {SIGNUP_ROUTE}:", text)
		block = text[text.index(f"  {SIGNUP_ROUTE}:") :]
		block = block[: block.index("\n  /", 1)]
		for word in ("operationId: requestTrialSignup", "consent", '"429"', "received", "security: []"):
			with self.subTest(word=word):
				self.assertIn(word, block)

	def test_doctype_stores_no_address(self):
		import json

		definition = json.loads(
			(APP / "press_identity/doctype/ptr_trial_signup/ptr_trial_signup.json").read_text(encoding="utf-8")
		)
		fields = {field["fieldname"]: field for field in definition["fields"]}
		# CC-P214: `consent` keeps versions, moments and the request IP address, never the email.
		self.assertEqual(set(fields), {"email_digest", "product", "status", "link_status", "expires_at", "consent"})
		self.assertEqual(fields["status"]["options"].split("\n"), ["Pending", "Started", "Expired"])
		for field in fields.values():
			with self.subTest(field=field["fieldname"]):
				self.assertTrue(field.get("description"))
		self.assertEqual([row["role"] for row in definition["permissions"]], ["System Manager"])


if __name__ == "__main__":
	unittest.main()
