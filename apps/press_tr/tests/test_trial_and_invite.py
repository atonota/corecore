# SPDX-License-Identifier: AGPL-3.0
"""G-79: the trial start, the team invitation and the disposable email rule.

Expected behaviour comes from AJA-2287 and the G-79 requirement:
- self sign-up opens only through `press_tr.api.trial.start`, Keycloak registration is closed;
- a disposable email address is rejected in Press and in Keycloak;
- `press_tr.api.team.invite` asks identity-sync for an invitation preview. Only the approval
  layer executes an invitation (contracts/identity_sync.openapi.yaml, `/v1/invitations`).

The tests need Frappe but no site and no Press source. Press modules are stand-ins.
"""

import sys
import unittest
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import frappe
import requests
import yaml
from werkzeug.exceptions import BadGateway, ServiceUnavailable

try:
	import_module("press")
except ImportError:
	# A fast run without the Press bench. press_tr imports the Team class when it loads.
	for name in ("press", "press.api", "press.press", "press.press.doctype", "press.press.doctype.team"):
		sys.modules.setdefault(name, ModuleType(name))
	team_module = sys.modules.setdefault(
		"press.press.doctype.team.team", ModuleType("press.press.doctype.team.team")
	)
	team_module.Team = getattr(team_module, "Team", type("Team", (), {}))

APP = Path(__file__).resolve().parents[1] / "press_tr"
REPOSITORY = Path(__file__).resolve().parents[3]
DOMAIN_FILE = APP / "press_identity/disposable_email_domains.txt"
CONTRACT = REPOSITORY / "contracts/press_tr.openapi.yaml"
if not CONTRACT.exists():
	# tests/run.sh copies the contract next to the tests inside the bench.
	CONTRACT = Path(__file__).resolve().parent / "press_tr.openapi.yaml"
TRIAL_ROUTE = "/api/method/press_tr.api.trial.start"
INVITE_ROUTE = "/api/method/press_tr.api.team.invite"
INVITE_FIELDS = {"email", "first_name", "last_name"}


def translate(message, *args, **kwargs):
	return message


def sample_address(local_part, domain):
	"""Join a sample address. The tested rule names real public domains (dev/tests/test_release_residue.py)."""
	return f"{local_part}@{domain}"


def raise_exception(message, exception=frappe.ValidationError, *args, **kwargs):
	raise exception(message)


class _Counters:
	"""An in-memory stand-in for the Redis counters of `frappe.cache`.

	Each public call is one Redis step. A pipeline runs as one step, as MULTI and EXEC do.
	INCRBY on a missing key makes a key without a lifetime, as Redis does.
	`between` runs once after the first step. A test puts a second request or an expiry there.
	"""

	def __init__(self, between=None):
		self.values = {}
		self.lifetimes = {}
		self.between = between

	def _step(self, answer):
		between, self.between = self.between, None
		if between:
			between()
		return answer

	def _incrby(self, key, amount):
		self.values[key] = self.values.get(key, 0) + amount
		return self.values[key]

	def _expire(self, key, seconds, nx=False):
		if key not in self.values or (nx and key in self.lifetimes):
			return False
		self.lifetimes[key] = seconds
		return True

	def make_key(self, key):
		return key

	def get(self, key):
		return self._step(self.values.get(key))

	def setex(self, key, seconds, stored):
		self.values[key] = stored
		self.lifetimes[key] = seconds
		return self._step(True)

	def incrby(self, key, amount):
		return self._step(self._incrby(key, amount))

	def expire(self, key, seconds, nx=False):
		return self._step(self._expire(key, seconds, nx))

	def pipeline(self, transaction=True):
		return _Pipeline(self)

	def run_out(self, key):
		"""The lifetime of `key` ends now."""
		self.values.pop(key, None)
		self.lifetimes.pop(key, None)


class _Pipeline:
	def __init__(self, counters):
		self.counters = counters
		self.commands = []

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False

	def incrby(self, key, amount):
		self.commands.append((self.counters._incrby, (key, amount), {}))
		return self

	def expire(self, key, seconds, nx=False):
		self.commands.append((self.counters._expire, (key, seconds), {"nx": nx}))
		return self

	def execute(self):
		return self.counters._step([command(*args, **options) for command, args, options in self.commands])


PREVIEW_SETTING = "press_invite_preview_client_secret"
PREVIEW_CLIENT_VALUE = "preview-fixture-value"


def _facade(form, *, user="owner@example.test", csrf="token-1"):
	facade = Mock()
	facade.cache = _Counters()
	facade.RateLimitExceededError = frappe.RateLimitExceededError
	facade.form_dict = dict(form)
	facade.session = SimpleNamespace(user=user, data={"csrf_token": "token-1"}, sid="sid-1")
	facade.get_request_header.side_effect = lambda name, default=None: (
		csrf if name == "X-Frappe-CSRF-Token" else default
	)
	facade.local.team.return_value = SimpleNamespace(name="team-a", custom_ptr_keycloak_org_id="org-1")
	facade.throw.side_effect = raise_exception
	facade.ValidationError = frappe.ValidationError
	facade.PermissionError = frappe.PermissionError
	facade.DoesNotExistError = frappe.DoesNotExistError
	facade.conf = SimpleNamespace(
		identity_sync_url="https://identity-sync.example.test", press_service_client_secret="client-secret"
	)
	# CC-48: the invitation e-mail links to the panel.
	facade.conf.platform_panel_url = "https://panel.example.test"
	# AJA-4834: the invitation preview has its own client and its own site config key.
	setattr(facade.conf, PREVIEW_SETTING, PREVIEW_CLIENT_VALUE)
	return facade


def _press_modules(*, owner=True, admin=False, request=None):
	"""Stand-ins for the pinned Press functions that the endpoints call."""
	press_utils = ModuleType("press.utils")
	press_utils.is_team_owner = Mock(return_value=owner)
	press_utils.is_admin_user = Mock(return_value=admin)
	product_trial = ModuleType("press.api.product_trial")
	product_trial._get_or_create_site_request = Mock(
		return_value=request
		or SimpleNamespace(name="ptr-1", site=None, status="Pending", product_trial="erp")
	)
	modules = {
		"press.utils": press_utils,
		"press.api.product_trial": product_trial,
	}
	return modules, press_utils, product_trial


class DisposableEmailTest(unittest.TestCase):
	def setUp(self):
		from press_tr.press_identity import disposable_email

		self.rule = disposable_email

	def test_domain_file_is_sorted_lowercase_and_unique(self):
		lines = [
			line for line in DOMAIN_FILE.read_text(encoding="utf-8").splitlines() if not line.startswith("#")
		]
		self.assertTrue(lines)
		self.assertEqual(lines, sorted(set(lines)))
		for domain in lines:
			with self.subTest(domain=domain):
				self.assertEqual(domain, domain.strip().lower())
				self.assertRegex(domain, r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
		self.assertEqual(self.rule.DOMAINS, frozenset(lines))

	def test_listed_domain_and_its_subdomain_are_disposable(self):
		for address in (
			sample_address("person", "mailinator.com"),
			sample_address("Person", "MAILINATOR.COM"),
			"  " + sample_address("person", "yopmail.com") + " ",
			sample_address("person", "inbox.mailinator.com"),
			sample_address("person", "mailinator.com."),
		):
			with self.subTest(address=address):
				self.assertTrue(self.rule.is_disposable(address))

	def test_permanent_and_lookalike_domains_are_not_disposable(self):
		for address in (
			"person@example.test",
			sample_address("person", "gmail.com"),
			sample_address("person", "notmailinator.com"),
			sample_address("person", "mailinator.com.tr"),
			"mailinator.com@example.test",
		):
			with self.subTest(address=address):
				self.assertFalse(self.rule.is_disposable(address))

	def test_reject_raises_a_translated_validation_error(self):
		facade = _facade({})
		with patch.object(self.rule, "frappe", facade), patch.object(self.rule, "_", side_effect=translate):
			with self.assertRaises(frappe.ValidationError):
				self.rule.reject_disposable(sample_address("person", "mailinator.com"))
			self.rule.reject_disposable("person@example.test")


class TrialStartTest(unittest.TestCase):
	def setUp(self):
		from press_tr.api import trial
		from press_tr.press_identity import customer

		self.trial = trial
		self.customer = customer

	def call(
		self, form, *, owner=True, admin=False, user="owner@example.test", csrf="token-1", product=None, consent=None
	):
		facade = _facade(form, user=user, csrf=csrf)
		facade.db.get_value.return_value = product if product is not None else 1
		modules, _utils, product_trial = _press_modules(owner=owner, admin=admin)
		with (
			patch.dict(sys.modules, modules),
			patch.object(self.trial, "frappe", facade),
			patch.object(self.trial, "finish_pending"),
			patch.object(self.trial, "pending_consent", return_value=consent or {}) as pending,
			patch("press_tr.terms.frappe", facade),
			patch.object(self.customer, "frappe", facade),
			patch.object(self.trial, "_", side_effect=translate),
			patch.object(self.customer, "_", side_effect=translate),
			patch.object(self.customer, "human_identity", return_value=SimpleNamespace(name="link-1")),
			patch("press_tr.press_identity.disposable_email.frappe", facade),
			patch("press_tr.press_identity.disposable_email._", side_effect=translate),
		):
			response_body = self.trial.start(**{k: v for k, v in form.items() if k == "product"})
		self.pending = pending
		return response_body, facade, product_trial

	def test_start_copies_the_trial_consent_to_the_team(self):
		# CC-P214: the consent of the trial request is kept on the team record like a payment acceptance.
		consent = {
			"custom_ptr_privacy_notice_version": "2026-12-03",
			"custom_ptr_privacy_notice_accepted_at": "2026-11-30 10:00:00",
			"custom_ptr_privacy_notice_accepted_ip": "192.0.2.10",
			"custom_ptr_marketing_consent": 0,
		}
		_body, facade, _module = self.call({"product": "erp"}, consent=consent)

		self.pending.assert_called_once_with("owner@example.test", "erp")
		facade.db.set_value.assert_called_once_with("Team", "team-a", consent)

	def test_start_without_a_kept_consent_writes_nothing_to_the_team(self):
		_body, facade, _module = self.call({"product": "erp"})
		facade.db.set_value.assert_not_called()

	def test_owner_gets_the_trial_request_of_the_own_team(self):
		response_body, facade, product_trial = self.call(
			{"cmd": "press_tr.api.trial.start", "product": "erp"}
		)
		product_trial._get_or_create_site_request.assert_called_once_with("erp", "team-a", None)
		self.assertEqual(
			response_body, {"name": "ptr-1", "site": None, "status": "Pending", "product_trial": "erp"}
		)
		facade.db.get_value.assert_called_once_with("Product Trial", "erp", "published")

	def test_admin_member_can_start_a_trial(self):
		response_body, _facade_unused, _module = self.call({"product": "erp"}, owner=False, admin=True)
		self.assertEqual(response_body["name"], "ptr-1")

	def test_member_without_admin_access_is_denied(self):
		with self.assertRaises(frappe.PermissionError):
			self.call({"product": "erp"}, owner=False, admin=False)

	def test_disposable_session_email_is_rejected_before_any_write(self):
		with self.assertRaises(frappe.ValidationError):
			self.call({"product": "erp"}, user=sample_address("person", "mailinator.com"))

	def test_unpublished_or_unknown_product_is_rejected(self):
		for published in (0, None):
			with self.subTest(published=published), self.assertRaises(frappe.DoesNotExistError):
				facade = _facade({"product": "erp"})
				facade.db.get_value.return_value = published
				modules, _utils, product_trial = _press_modules()
				with (
					patch.dict(sys.modules, modules),
					patch.object(self.trial, "frappe", facade),
					patch.object(self.trial, "finish_pending"),
			patch.object(self.trial, "finish_pending"),
					patch.object(self.customer, "frappe", facade),
					patch.object(self.trial, "_", side_effect=translate),
					patch.object(self.customer, "human_identity", return_value=SimpleNamespace(name="l")),
					patch("press_tr.press_identity.disposable_email.frappe", facade),
				):
					try:
						self.trial.start(product="erp")
					finally:
						product_trial._get_or_create_site_request.assert_not_called()

	def test_missing_csrf_token_is_denied(self):
		with self.assertRaises(frappe.PermissionError):
			self.call({"product": "erp"}, csrf="")

	def test_extra_field_is_denied(self):
		with self.assertRaises(frappe.PermissionError):
			self.call({"product": "erp", "team": "team-b"})

	def test_product_must_be_short_text(self):
		for product in ("", 5, "x" * 141):
			with self.subTest(product=product), self.assertRaises(frappe.PermissionError):
				self.call({"product": product})


class TeamInviteTest(unittest.TestCase):
	def setUp(self):
		from press_tr.api import team
		from press_tr.press_identity import customer, invitation_email, invitations

		self.team = team
		self.customer = customer
		self.invitations = invitations
		self.invitation_email = invitation_email

	def response(self, status=200, body=None):
		response = Mock(status_code=status)
		response.json.return_value = (
			body
			if body is not None
			else {
				"subject": None,
				"previews": [{"operation": "keycloak.create_user"}],
				"preview_digest": "d" * 64,
			}
		)
		return response

	def call(
		self,
		form,
		*,
		owner=True,
		admin=False,
		response=None,
		org_id="org-1",
		post=None,
		user="owner@example.test",
		counters=None,
		request_ip="203.0.113.7",
		service_token=None,
		conf=None,
	):
		facade = _facade(form, user=user)
		for setting, configured in (conf or {}).items():
			setattr(facade.conf, setting, configured)
		service_token = service_token or Mock(return_value="service-token")
		facade.cache = counters or facade.cache
		facade.local.request_ip = request_ip
		facade.local.team.return_value = SimpleNamespace(name="team-a", custom_ptr_keycloak_org_id=org_id)
		modules, _utils, _trial = _press_modules(owner=owner, admin=admin)
		post = post or Mock(return_value=response or self.response())
		with (
			patch.dict(sys.modules, modules),
			patch.object(self.team, "frappe", facade),
			patch.object(self.customer, "frappe", facade),
			patch.object(self.invitations, "frappe", facade),
			patch.object(self.invitation_email, "frappe", facade),
			patch.object(self.team, "_", side_effect=translate),
			patch.object(self.customer, "_", side_effect=translate),
			patch.object(self.invitations, "_", side_effect=translate),
			patch.object(self.customer, "human_identity", return_value=SimpleNamespace(name="link-1")),
			patch.object(self.invitations, "service_token", service_token),
			patch.object(self.invitations.requests, "post", post),
			patch("press_tr.press_identity.disposable_email.frappe", facade),
			patch("press_tr.press_identity.disposable_email._", side_effect=translate),
		):
			response_body = self.team.invite(**{k: v for k, v in form.items() if k in INVITE_FIELDS})
		return response_body, post

	def test_admin_gets_an_invitation_preview_for_the_own_organization(self):
		response_body, post = self.call(
			{"email": " New.Member@Example.test ", "first_name": "New", "last_name": "Member"},
			owner=False,
			admin=True,
		)
		post.assert_called_once()
		self.assertEqual(post.call_args.args, ("https://identity-sync.example.test/v1/invitations",))
		self.assertEqual(
			post.call_args.kwargs["json"],
			{
				"email": "new.member@example.test",
				"first_name": "New",
				"last_name": "Member",
				"organization_id": "org-1",
				"dry_run": True,
			},
		)
		self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer service-token"})
		self.assertFalse(post.call_args.kwargs["allow_redirects"])
		self.assertEqual(response_body, {"preview_digest": "d" * 64})

	def test_preview_token_comes_from_the_press_invite_preview_client(self):
		# AJA-4834: identity-sync answers press-service with 403 on /v1/invitations (AJA-3546).
		service_token = Mock(return_value="preview-token")
		_result, post = self.call({"email": "member@example.test"}, service_token=service_token)
		service_token.assert_called_once_with(PREVIEW_CLIENT_VALUE, client_id="press-invite-preview")
		self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer preview-token"})

	def test_missing_preview_client_secret_is_unavailable_without_any_service_call(self):
		for missing in (None, ""):
			service_token, post = Mock(), Mock()
			with self.subTest(missing=missing), self.assertRaises(ServiceUnavailable) as denied:
				self.call(
					{"email": "member@example.test"},
					conf={PREVIEW_SETTING: missing},
					service_token=service_token,
					post=post,
				)
			self.assertIn(PREVIEW_SETTING, denied.exception.description)
			self.assertNotIn("client-secret", denied.exception.description)
			service_token.assert_not_called()
			post.assert_not_called()

	def test_press_service_secret_alone_does_not_open_the_preview(self):
		with self.assertRaises(ServiceUnavailable):
			self.call(
				{"email": "member@example.test"},
				conf={PREVIEW_SETTING: None, "press_service_client_secret": "x" * 32},
				post=Mock(),
			)

	def test_invitation_never_asks_for_execution(self):
		_result, post = self.call({"email": "member@example.test"})
		self.assertIs(post.call_args.kwargs["json"]["dry_run"], True)
		self.assertNotIn("approval_id", post.call_args.kwargs["json"])

	def test_disposable_invitee_is_rejected_without_calling_identity_sync(self):
		post = Mock()
		with self.assertRaises(frappe.ValidationError):
			self.call({"email": sample_address("member", "sharklasers.com")}, post=post)
		post.assert_not_called()

	def test_member_without_admin_access_is_denied(self):
		post = Mock()
		with self.assertRaises(frappe.PermissionError):
			self.call({"email": "member@example.test"}, owner=False, admin=False, post=post)
		post.assert_not_called()

	def test_invalid_email_is_rejected(self):
		for email in ("", "no-at-sign", "a@b@c", "a" * 65 + "@example.test", 7):
			with self.subTest(email=email), self.assertRaises(frappe.ValidationError):
				self.call({"email": email}, post=Mock())

	def test_extra_field_is_denied(self):
		with self.assertRaises(frappe.PermissionError):
			self.call({"email": "member@example.test", "organization_id": "org-2"}, post=Mock())

	def test_team_without_keycloak_organization_is_unavailable(self):
		with self.assertRaises(ServiceUnavailable):
			self.call({"email": "member@example.test"}, org_id=None, post=Mock())

	def test_identity_sync_error_becomes_bad_gateway(self):
		for post in (
			Mock(return_value=self.response(403, {"error": "forbidden"})),
			Mock(return_value=self.response(200, {"previews": "x"})),
			Mock(side_effect=requests.ConnectionError()),
		):
			with self.subTest(post=post), self.assertRaises(BadGateway):
				self.call({"email": "member@example.test"}, post=post)

	def test_missing_or_empty_subject_becomes_bad_gateway(self):
		previews = [{"operation": "keycloak.create_user"}]
		for body in (
			{"previews": previews, "preview_digest": "d" * 64},
			{"subject": "", "previews": previews, "preview_digest": "d" * 64},
		):
			with self.subTest(body=body), self.assertRaises(BadGateway):
				self.call({"email": "member@example.test"}, post=Mock(return_value=self.response(200, body)))

	def test_empty_preview_digest_becomes_bad_gateway(self):
		body = {"subject": None, "previews": [{"operation": "keycloak.create_user"}], "preview_digest": ""}
		with self.assertRaises(BadGateway):
			self.call({"email": "member@example.test"}, post=Mock(return_value=self.response(200, body)))

	def test_preview_digest_outside_the_contract_becomes_bad_gateway(self):
		# contracts/identity_sync.openapi.yaml, `PreviewDigest`: 64 lowercase hex characters.
		previews = [{"operation": "keycloak.create_user"}]
		for digest in ("d" * 63, "d" * 65, "D" * 64, "g" * 64, "d" * 64 + "\n", " " + "d" * 64, 7, None):
			body = {"subject": None, "previews": previews, "preview_digest": digest}
			with self.subTest(digest=digest), self.assertRaises(BadGateway):
				self.call({"email": "member@example.test"}, post=Mock(return_value=self.response(200, body)))
		with self.subTest(digest="missing"), self.assertRaises(BadGateway):
			self.call(
				{"email": "member@example.test"},
				post=Mock(return_value=self.response(200, {"subject": None, "previews": previews})),
			)

	def test_null_preview_item_becomes_bad_gateway(self):
		body = {"subject": None, "previews": [None], "preview_digest": "d" * 64}
		with self.assertRaises(BadGateway):
			self.call({"email": "member@example.test"}, post=Mock(return_value=self.response(200, body)))

	def test_preview_item_that_is_not_an_object_becomes_bad_gateway(self):
		# contracts/press_tr.openapi.yaml, `previews.items`: every item is an object.
		operation = {"operation": "keycloak.create_user"}
		for wrong_preview in (7, 1.5, True, "keycloak.create_user", [operation], []):
			for previews in ([wrong_preview], [operation, wrong_preview]):
				body = {"subject": None, "previews": previews, "preview_digest": "d" * 64}
				with self.subTest(previews=previews), self.assertRaises(BadGateway):
					self.call(
						{"email": "member@example.test"}, post=Mock(return_value=self.response(200, body))
					)

	def test_empty_preview_list_is_returned(self):
		body = {"subject": None, "previews": [], "preview_digest": "d" * 64}
		response_body, _post = self.call(
			{"email": "member@example.test"}, post=Mock(return_value=self.response(200, body))
		)
		self.assertEqual(response_body, {"preview_digest": "d" * 64})

	def test_response_is_the_same_for_a_new_and_an_existing_account(self):
		# AJA-4834: the preview list of a new person has a create step. An existing person has none,
		# and its member step carries the Keycloak id. The customer gets neither list.
		new_account = {
			"subject": None,
			"previews": [
				{"operation": "keycloak.create_user", "email": "member@example.test"},
				{"operation": "keycloak.add_member", "organization_id": "org-1"},
			],
			"preview_digest": "a" * 64,
		}
		existing_account = {
			"subject": "kc-sub-1",
			"previews": [
				{"operation": "keycloak.add_member", "user_id": "kc-sub-1", "organization_id": "org-1"}
			],
			"preview_digest": "b" * 64,
		}
		replies = []
		for body in (new_account, existing_account):
			response_body, _post = self.call(
				{"email": "member@example.test"}, post=Mock(return_value=self.response(200, body))
			)
			replies.append(response_body)
		self.assertEqual(replies[0], {"preview_digest": "a" * 64})
		self.assertEqual(replies[1], {"preview_digest": "b" * 64})
		self.assertEqual(sorted(replies[0]), sorted(replies[1]))
		for reply in replies:
			self.assertNotIn("kc-sub-1", repr(reply))
			self.assertNotIn("create_user", repr(reply))

	def test_valid_preview_digest_is_returned_unchanged(self):
		digest = "0123456789abcdef" * 4
		body = {"subject": None, "previews": [], "preview_digest": digest}
		response_body, _post = self.call(
			{"email": "member@example.test"}, post=Mock(return_value=self.response(200, body))
		)
		self.assertEqual(response_body["preview_digest"], digest)

	def test_subject_is_never_returned(self):
		# AJA-4097: `subject` would tell a customer whether an address has an account.
		for subject in (None, "kc-sub-1"):
			body = {"subject": subject, "previews": [], "preview_digest": "d" * 64}
			with self.subTest(subject=subject):
				response_body, _post = self.call(
					{"email": "member@example.test"}, post=Mock(return_value=self.response(200, body))
				)
				self.assertEqual(response_body, {"preview_digest": "d" * 64})

	def fill_limit(self, counters, post, **options):
		for _attempt in range(self.team.INVITE_LIMIT):
			self.call({"email": "member@example.test"}, counters=counters, post=post, **options)

	def test_user_above_the_limit_gets_429_without_any_service_call(self):
		# AJA-4097: every preview costs one Keycloak and one identity-sync request.
		counters, post = _Counters(), Mock(return_value=self.response())
		self.fill_limit(counters, post)
		self.assertEqual(post.call_count, self.team.INVITE_LIMIT)
		with (
			patch.object(self.invitations, "service_token") as service_token,
			self.assertRaises(frappe.RateLimitExceededError) as denied,
		):
			self.call({"email": "member@example.test"}, counters=counters, post=post)
		self.assertEqual(denied.exception.http_status_code, 429)
		self.assertEqual(post.call_count, self.team.INVITE_LIMIT)
		service_token.assert_not_called()
		# CC-48: the cache also keeps the temporary invitation links. Only the limit keys count here.
		limit_lifetimes = {seconds for key, seconds in counters.lifetimes.items() if key.startswith("rl:")}
		self.assertEqual(limit_lifetimes, {self.team.INVITE_LIMIT_SECONDS})

	def test_limit_follows_the_user_and_not_the_ip_address(self):
		counters, post = _Counters(), Mock(return_value=self.response())
		self.fill_limit(counters, post)
		# The same user from another address stays limited.
		with self.assertRaises(frappe.RateLimitExceededError):
			self.call(
				{"email": "member@example.test"}, counters=counters, post=post, request_ip="198.51.100.9"
			)
		# Another user from the first address has an own count.
		self.call({"email": "member@example.test"}, counters=counters, post=post, user="admin@example.test")
		self.assertEqual(post.call_count, self.team.INVITE_LIMIT + 1)

	def test_request_without_access_is_denied_before_it_is_counted(self):
		counters = _Counters()
		with self.assertRaises(frappe.PermissionError):
			self.call({"email": "member@example.test"}, owner=False, counters=counters)
		self.assertEqual(counters.values, {})


class LimitUserRequestsTest(unittest.TestCase):
	"""AJA-6192: the request count of a user is one Redis step and always has a lifetime."""

	COMMAND = "press_tr.api.team.invite"
	SECONDS = 3600
	KEY = f"rl:{COMMAND}:owner@example.test:{SECONDS}"

	def setUp(self):
		from press_tr.press_identity import customer

		self.customer = customer

	def attempt(self, counters, limit):
		facade = _facade({})
		facade.cache = counters
		with (
			patch.object(self.customer, "frappe", facade),
			patch.object(self.customer, "_", side_effect=translate),
		):
			try:
				self.customer.limit_user_requests(self.COMMAND, limit, self.SECONDS)
			except frappe.RateLimitExceededError:
				return "429"
		return "allowed"

	def test_one_of_two_requests_at_the_same_moment_gets_429(self):
		outcomes = []
		counters = _Counters(between=lambda: outcomes.append(self.attempt(counters, 1)))
		outcomes.append(self.attempt(counters, 1))
		self.assertEqual(sorted(outcomes), ["429", "allowed"])
		self.assertEqual(counters.values[self.KEY], 2)
		self.assertEqual(counters.lifetimes[self.KEY], self.SECONDS)

	def test_key_that_runs_out_between_two_steps_leaves_no_key_without_a_lifetime(self):
		counters = _Counters(between=lambda: counters.run_out(self.KEY))
		counters.values[self.KEY] = 1
		counters.lifetimes[self.KEY] = 5
		self.assertEqual(self.attempt(counters, 5), "allowed")
		self.assertEqual(self.attempt(counters, 5), "allowed")
		self.assertEqual(set(counters.values), set(counters.lifetimes))
		self.assertEqual(counters.lifetimes[self.KEY], self.SECONDS)

	def test_key_without_a_lifetime_gets_one(self):
		# A key that an older count left without a lifetime would answer 429 forever.
		counters = _Counters()
		counters.values[self.KEY] = 3
		self.assertEqual(self.attempt(counters, 5), "allowed")
		self.assertEqual(counters.lifetimes[self.KEY], self.SECONDS)

	def test_a_new_request_does_not_extend_the_window(self):
		counters = _Counters()
		self.assertEqual(self.attempt(counters, 5), "allowed")
		counters.lifetimes[self.KEY] = 10
		self.assertEqual(self.attempt(counters, 5), "allowed")
		self.assertEqual(counters.lifetimes[self.KEY], 10)
		self.assertEqual(counters.values[self.KEY], 2)


# A sample answer of the Keycloak stand-in. No service is called.
ISSUED = "issued-by-the-stand-in"


class ServiceTokenClientTest(unittest.TestCase):
	"""AJA-4834: the token request names the client that the caller asks for."""

	def token(self, **options):
		from press_tr.press_identity import deletion

		reply = Mock(status_code=200)
		reply.json.return_value = {"access_token": ISSUED}
		post = Mock(return_value=reply)
		with (
			patch.object(deletion.requests, "post", post),
			patch.object(deletion, "server_endpoint", return_value="https://kc.example.test/token"),
			patch.object(deletion, "verify") as verify,
			patch.dict(sys.modules, {"oidc_verify": SimpleNamespace(verify_access_token=Mock())}),
		):
			token = deletion.service_token("fixture-value", **options)
		return token, post, verify

	def test_press_service_stays_the_default_client(self):
		token, post, verify = self.token()
		self.assertEqual(token, ISSUED)
		self.assertEqual(post.call_args.kwargs["auth"], ("press-service", "fixture-value"))
		self.assertEqual(verify.call_args.kwargs["allowed_azp"], {"press-service"})

	def test_invite_preview_client_is_used_and_checked(self):
		_token, post, verify = self.token(client_id="press-invite-preview")
		self.assertEqual(post.call_args.kwargs["auth"], ("press-invite-preview", "fixture-value"))
		self.assertEqual(verify.call_args.kwargs["allowed_azp"], {"press-invite-preview"})
		self.assertEqual(verify.call_args.kwargs["audience"], "identity-sync")


class ContractAndRouteTest(unittest.TestCase):
	def test_customer_routes_are_documented_for_press_allowlist(self):
		from press_tr.press_identity import request_policy

		self.assertIn("press_tr.api.trial.start", request_policy.CUSTOMER_METHODS)
		self.assertIn("press_tr.api.team.invite", request_policy.CUSTOMER_METHODS)
		self.assertNotIn("press_tr.api.trial.start", request_policy.GUEST_METHODS)
		self.assertNotIn("press_tr.api.team.invite", request_policy.GUEST_METHODS)

	def test_contract_documents_the_invite_limit_and_no_subject(self):
		text = CONTRACT.read_text(encoding="utf-8")
		invite = text.split(f"  {INVITE_ROUTE}:\n", 1)[1].split("\n  /api/method/", 1)[0]
		self.assertIn('        "429":\n', invite)
		self.assertIn("required: [preview_digest]", invite)
		self.assertNotIn("subject", invite)
		# AJA-4834: the preview list would tell whether the address has an account.
		self.assertNotIn("previews:", invite)

	def test_contract_lists_both_endpoints(self):
		paths = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["paths"]
		for route, operation in ((TRIAL_ROUTE, "startTrial"), (INVITE_ROUTE, "inviteTeamMember")):
			with self.subTest(route=route):
				self.assertEqual(paths[route]["post"]["operationId"], operation)


if __name__ == "__main__":
	unittest.main()
