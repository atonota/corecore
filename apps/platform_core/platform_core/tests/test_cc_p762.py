# SPDX-License-Identifier: MIT
"""CC-P762: a closing company can withdraw for 32 days, then it is closed permanently.

identity-sync sends `closed` with the end of the withdrawal period from Press through
`provisioning.set_company_status`. Access stops at once, but the company stays suspended with that
end. Only an explicit withdrawal in the period opens it and removes the end. On day 33 the request is
refused and the company stays closed. Token identities stay out too. All sites are invented.
"""

import ast
import itertools
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from platform_core.tests import test_cc_75 as base

company_status = base.company_status
session_policy = base.session_policy
CompanyClosed = base.CompanyClosed
SITE = "ccp762-kapanan-a.example.test"
CLOSED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
# Press computes the end from its single withdrawal setting (32 days) and sends it in UTC.
UNTIL = (CLOSED_AT + timedelta(days=32)).isoformat()
SERVICE_USER = "ccp762-servis@example.test"


class WithdrawalPeriodTest(base._CompanySiteCase):
	STATUSES: ClassVar[dict[str, str]] = {SITE: company_status.ACTIVE}

	def setUp(self):
		super().setUp()
		self.now = CLOSED_AT
		patcher = patch("platform_core.identity.company_status.utc_now", lambda: self.now)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.closing = self.identity_sync(SITE, "closed", withdraw_until=UNTIL)

	def on_day(self, day: int):
		self.now = CLOSED_AT + timedelta(days=day)

	def withdraw(self) -> dict:
		return self.identity_sync(SITE, "active", withdraw=True)

	def token_request(self, user: str):
		"""A ServiceKey, mobile or API key identity: the token hook named the user, no cookie session."""
		base.frappe.local.site = SITE
		base.frappe.local.session = base.frappe._dict(sid=user, user=user, data=base.frappe._dict())
		session_policy.refuse_token_of_inactive_company()

	def test_b_closing_stops_access_and_keeps_the_company_suspended_with_the_press_end(self):
		self.assertFalse(self.closing["members_can_request_access"])
		self.assertEqual(self.sites.statuses[SITE], company_status.SUSPENDED)
		self.assertEqual(self.sites.withdraw_until[SITE], UNTIL)
		stored = self.sign_in(SITE, "p762a" + "a" * 27)
		with self.assertRaises(base.frappe.SessionExpired):
			self.request(SITE, "p762a" + "a" * 27, stored)
		# A repeated closing event on day 5 keeps the first end.
		self.on_day(5)
		self.identity_sync(SITE, "closed", withdraw_until=(self.now + timedelta(days=32)).isoformat())
		self.assertEqual(self.sites.withdraw_until[SITE], UNTIL)
		self.now = CLOSED_AT + timedelta(days=32, seconds=-1)
		self.assertEqual(company_status.service().status(SITE), company_status.SUSPENDED)

	def test_b1_withdrawal_on_day_10_reopens_the_company_and_removes_the_end_last(self):
		self.on_day(10)
		writes = len(self.sites.writes)

		reopened = self.withdraw()

		self.assertEqual(reopened, {"site": SITE, "status": "active", "members_can_request_access": True})
		self.assertEqual(
			self.sites.writes[writes:],
			[(SITE, company_status.ACTIVE), (SITE, "closing=False"), (SITE, "withdraw_until=None")],
		)
		stored = self.sign_in(SITE, "p762b" + "b" * 27)
		self.assertEqual(self.request(SITE, "p762b" + "b" * 27, stored)["site"], SITE)
		# The end is gone, so day 40 does not close the reopened company.
		self.on_day(40)
		self.assertEqual(company_status.service().status(SITE), company_status.ACTIVE)

	def test_b7_withdrawal_on_day_33_is_refused_and_the_company_stays_closed(self):
		self.on_day(33)
		writes = list(self.sites.writes)

		for wanted, fields in (("active", {"withdraw": True}), ("active", {}), ("suspended", {})):
			with self.subTest(wanted=wanted, fields=fields), self.assertRaises(CompanyClosed):
				self.identity_sync(SITE, wanted, **fields)

		self.assertEqual(self.sites.writes, writes)
		self.assertEqual(company_status.service().status(SITE), company_status.CLOSED)
		self.assertEqual(self.identity_sync(SITE, "closed")["status"], "closed")
		self.assertFalse(company_status.service().access_open(SITE))

	def test_active_after_a_payment_does_not_cancel_the_closing(self):
		self.on_day(3)
		writes = list(self.sites.writes)
		for withdraw in (None, False):
			with self.subTest(withdraw=withdraw), self.assertRaises(CompanyClosed):
				self.identity_sync(SITE, "active", withdraw=withdraw)
		with self.assertRaises(base.InvalidInput):
			self.identity_sync(SITE, "active", withdraw="true")
		self.assertEqual(self.sites.writes, writes)
		self.assertEqual(self.sites.withdraw_until[SITE], UNTIL)

	def test_numeric_withdrawal_is_invalid_even_without_a_pending_closure(self):
		for index, number in enumerate((0, 1, 0.0, 1.0)):
			site = f"ccp762-number-{index}.example.test"
			self.sites.statuses[site] = company_status.SUSPENDED
			writes = list(self.sites.writes)
			with self.subTest(number=number):
				with self.assertRaises(base.InvalidInput):
					self.identity_sync(site, "active", withdraw=number)
				self.assertEqual(self.sites.writes, writes)
				self.assertFalse(company_status.service().access_open(site))

	def test_interrupted_closing_restores_the_original_status_after_retry_and_withdrawal(self):
		methods = ("write_keep_suspended", "write_closing", "write", "write_withdraw_until")
		for before, method in itertools.product((company_status.ACTIVE, company_status.SUSPENDED), methods):
			if before == company_status.SUSPENDED and method == "write":
				continue  # An already suspended company does not need another status write.
			site = f"ccp762-{before}-{method}.example.test"
			self.sites.statuses[site] = before
			# A previous withdrawal may have failed to clear its old suspension marker.
			self.sites.keep_suspended[site] = (
				before == company_status.ACTIVE and method == "write_keep_suspended"
			)
			with self.subTest(before=before, method=method):
				with patch.object(self.sites, method, side_effect=OSError), self.assertRaises(OSError):
					self.identity_sync(site, "closed", withdraw_until=UNTIL)
				if method in ("write", "write_withdraw_until") or before == company_status.SUSPENDED:
					self.assertFalse(company_status.service().access_open(site))
				self.identity_sync(site, "closed", withdraw_until=UNTIL)
				self.assertEqual(self.sites.statuses[site], company_status.SUSPENDED)
				self.assertEqual(self.sites.withdraw_until[site], UNTIL)
				self.assertFalse(company_status.service().access_open(site))
				reopened = self.identity_sync(site, "active", withdraw=True)
				self.assertEqual(reopened["status"], before)
				self.assertEqual(company_status.service().status(site), before)

	def test_interrupted_withdrawal_keeps_access_blocked_and_can_be_retried(self):
		for index, method in enumerate(("write", "write_closing", "write_withdraw_until")):
			site = f"ccp762-interrupted-{index}.example.test"
			self.identity_sync(site, "closed", withdraw_until=UNTIL)
			with self.subTest(method=method):
				with patch.object(self.sites, method, side_effect=OSError), self.assertRaises(OSError):
					self.identity_sync(site, "active", withdraw=True)
				self.assertFalse(company_status.service().access_open(site))
				self.assertEqual(self.sites.withdraw_until[site], UNTIL)
				with self.assertRaises(CompanyClosed):
					self.identity_sync(site, "active")
				retried = self.identity_sync(site, "active", withdraw=True)
				self.assertTrue(retried["members_can_request_access"])
				self.assertTrue(company_status.service().access_open(site))
				self.assertFalse(self.sites.closing[site])
				self.assertIsNone(self.sites.withdraw_until[site])

	def test_wrong_end_is_refused_and_access_stays_closed(self):
		# A time without a zone is refused too: Press and the site may keep different system times.
		wrong_ends = ("32", "tomorrow", CLOSED_AT.isoformat(), "2026-11-30T09:00:00+00:00", 32, None)
		wrong_ends += (UNTIL[:19],)
		for index, wrong in enumerate(wrong_ends):
			site = f"ccp762-yanlis-{index}.example.test"
			with self.subTest(wrong=wrong):
				with self.assertRaises(base.InvalidInput):
					self.identity_sync(site, "closed", withdraw_until=wrong)
				self.assertEqual(self.sites.statuses[site], company_status.SUSPENDED)
				self.assertNotIn(site, self.sites.withdraw_until)
				self.assertFalse(company_status.service().access_open(site))
		# A broken stored end fails closed.
		self.sites.withdraw_until[SITE] = "bozuk"
		self.assertEqual(company_status.service().status(SITE), company_status.CLOSED)

	def test_closing_with_a_broken_end_opens_only_with_a_withdrawal(self):
		# Press sends no end when its period setting is broken. The closing is still kept.
		site = "ccp762-bozuk-sure.example.test"
		self.sites.statuses[site] = company_status.ACTIVE
		with self.assertRaises(base.InvalidInput):
			self.identity_sync(site, "closed", withdraw_until=None)
		self.assertNotIn(site, self.sites.withdraw_until)
		self.assertTrue(self.sites.closing[site])
		self.on_day(3)
		for wanted, fields in (("active", {}), ("active", {"withdraw": False})):
			with self.subTest(fields=fields), self.assertRaises(CompanyClosed):
				self.identity_sync(site, wanted, **fields)
		self.assertFalse(company_status.service().access_open(site))
		reopened = self.identity_sync(site, "active", withdraw=True)
		self.assertTrue(reopened["members_can_request_access"])
		self.assertFalse(self.sites.closing[site])
		# After the withdrawal an ordinary suspension and opening work again.
		self.identity_sync(site, "suspended")
		self.assertEqual(self.identity_sync(site, "active")["status"], "active")

	def test_withdrawal_table_keeps_a_suspension_from_before_the_closing(self):
		for before, day in itertools.product(
			(company_status.ACTIVE, company_status.SUSPENDED), (0, 21, 32, 33, 40)
		):
			site = f"ccp762-{before}-{day}.example.test"
			with self.subTest(before=before, day=day):
				self.now = CLOSED_AT
				self.sites.statuses[site] = before
				self.identity_sync(site, "closed", withdraw_until=UNTIL)
				# Day N runs from N - 1 to N days after the closing.
				self.now = CLOSED_AT + timedelta(days=max(day - 1, 0), hours=12 if day else 0)
				if day > 32:
					with self.assertRaises(CompanyClosed):
						self.identity_sync(site, "active", withdraw=True)
					self.assertEqual(company_status.service().status(site), company_status.CLOSED)
					continue
				reopened = self.identity_sync(site, "active", withdraw=True)
				self.assertEqual(reopened["status"], before)
				self.assertEqual(company_status.service().status(site), before)
				self.assertFalse(self.sites.closing[site])
				self.assertFalse(self.sites.keep_suspended.get(site, False))
				# A retry after a lost response must not undo a separate suspension.
				self.assertEqual(self.identity_sync(site, "active", withdraw=True), reopened)
				self.assertEqual(company_status.service().status(site), before)
				# The withdrawn company follows the ordinary rules again.
				self.assertEqual(self.identity_sync(site, "active")["status"], "active")

	def test_a_late_withdrawal_retry_does_not_clear_a_new_suspension(self):
		self.on_day(10)
		self.assertEqual(self.withdraw()["status"], "active")
		self.identity_sync(SITE, "suspended")
		writes = len(self.sites.writes)
		retried = self.withdraw()
		self.assertEqual(retried, {"site": SITE, "status": "suspended", "members_can_request_access": False})
		self.assertEqual(len(self.sites.writes), writes)
		self.assertFalse(company_status.service().access_open(SITE))
		self.assertEqual(self.identity_sync(SITE, "active")["status"], "active")

	def test_suspension_in_the_period_stays_after_a_withdrawal(self):
		self.on_day(5)
		self.assertEqual(self.identity_sync(SITE, "suspended")["status"], "suspended")
		self.assertTrue(self.sites.keep_suspended[SITE])
		self.on_day(10)
		withdrawn = self.withdraw()
		self.assertEqual(withdrawn["status"], "suspended")
		self.assertEqual(self.withdraw(), withdrawn)
		self.assertFalse(company_status.service().access_open(SITE))
		self.assertNotIn(SITE, {s for s, until in self.sites.withdraw_until.items() if until})

	def test_marked_closing_takes_a_past_end_and_is_closed(self):
		# Press sent no end, then its period setting was repaired after day 32.
		site = "ccp762-gec-onarim.example.test"
		self.sites.statuses[site] = company_status.ACTIVE
		with self.assertRaises(base.InvalidInput):
			self.identity_sync(site, "closed", withdraw_until=None)
		self.on_day(40)
		self.assertEqual(self.identity_sync(site, "closed", withdraw_until=UNTIL)["status"], "closed")
		self.assertEqual(self.sites.withdraw_until[site], UNTIL)
		self.assertEqual(company_status.service().status(site), company_status.CLOSED)
		with self.assertRaises(CompanyClosed):
			self.identity_sync(site, "active", withdraw=True)

	def test_tokens_of_a_closing_company_are_refused_but_identity_sync_reopens_it(self):
		for user in (SERVICE_USER, base.MEMBER):
			with self.subTest(user=user), self.assertRaises(base.frappe.AuthenticationError):
				self.token_request(user)
		# identity-sync acts as Administrator with its service token and withdraws the closure.
		self.token_request("Administrator")
		self.on_day(10)
		self.withdraw()
		self.token_request(SERVICE_USER)
		self.assertEqual(base.frappe.local.session.user, SERVICE_USER)

	def test_token_hook_runs_after_every_credential_hook(self):
		tree = ast.parse((base.PACKAGE / "hooks.py").read_text(encoding="utf-8"))
		[hooks] = [
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "auth_hooks"
		]
		index = hooks.index("platform_core.identity.session_policy.refuse_token_of_inactive_company")
		for credential in (
			"platform_core.access.service_keys.authenticate_request",
			"platform_core.identity.service_token.validate",
			"platform_core.ai.agent_token.authenticate_request",
			"platform_core.ai.oauth.authenticate_request",
		):
			self.assertLess(hooks.index(credential), index)


class ServiceTokenHookTest(base._CompanySiteCase):
	"""identity-sync reaches set_company_status through the service token hook, not as a given user."""

	STATUSES: ClassVar[dict[str, str]] = {SITE: company_status.ACTIVE}
	PATH = "/api/method/platform_core.api.identity.set_company_status"

	def through_hook(self, token: str, status: str, **fields) -> dict:
		from oidc_verify import TokenError

		from platform_core.identity import service_token

		def verify(raw, **kwargs):
			if raw != "ccp762-valid-token":
				raise TokenError("invalid_signature")
			return {"azp": "identity-sync"}

		request = base._Request()
		request.path, request.method, request.cookies = self.PATH, "POST", {}
		request.headers = {"Authorization": f"Bearer {token}"}
		base.frappe.local.request, base.frappe.local.site = request, SITE
		base.frappe.local.session = base.frappe._dict(user="Guest", data=base.frappe._dict())
		self.addCleanup(setattr, base.frappe.local, service_token.CLAIMS_ATTR, None)
		settings = SimpleNamespace(
			other_provider=False, issuer="https://idpass.example.test/realms/a", client_id="corecore"
		)
		settings.service_azp = ("identity-sync",)
		with (
			patch("oidc_verify.verify_access_token", verify),
			patch("platform_core.identity.site_settings.get", lambda: settings, create=True),
			patch(
				"platform_core.identity.oidc_endpoints.jwks_url", lambda s: "https://idpass.example.test/k"
			),
			patch("platform_core.identity.jwks.jwks_cache", lambda url: None),
			patch("frappe.set_user", lambda user: setattr(base.frappe.local.session, "user", user)),
		):
			service_token.validate()
		service_token.require_service("identity-sync")
		return self.identity_sync(SITE, status, **fields)

	def test_valid_service_token_closes_and_withdraws_through_the_hook(self):
		with patch("platform_core.identity.company_status.utc_now", lambda: CLOSED_AT):
			closing = self.through_hook("ccp762-valid-token", "closed", withdraw_until=UNTIL)
			self.assertEqual(base.frappe.session.user, "Administrator")
			self.assertFalse(closing["members_can_request_access"])
			reopened = self.through_hook("ccp762-valid-token", "active", withdraw=True)
		self.assertTrue(reopened["members_can_request_access"])
		self.assertNotIn(SITE, {s for s, until in self.sites.withdraw_until.items() if until})

	def test_invalid_service_token_is_refused_by_the_hook(self):
		from platform_core.identity.exceptions import ServiceTokenRejected

		with self.assertRaises(ServiceTokenRejected):
			self.through_hook("ccp762-forged-token", "closed", withdraw_until=UNTIL)
		self.assertEqual(self.sites.writes, [])
		self.assertEqual(self.sites.statuses[SITE], company_status.ACTIVE)
