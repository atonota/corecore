# SPDX-License-Identifier: MIT
"""Simultaneous impersonation consents on a real site: every grant must stay revocable.

Each request runs in its own thread with its own Frappe context and the site's real Redis.
Run on a disposable site only: PLT_SHELL_TEST_SITE names it.
"""

import os
import secrets
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

SITE = os.environ.get("PLT_SHELL_TEST_SITE", "").strip()
REQUESTS = 8
ROUNDS = 15


@unittest.skipUnless(SITE, "PLT_SHELL_TEST_SITE is not set")
class SimultaneousConsentTest(unittest.TestCase):
	def setUp(self):
		from platform_core.identity import impersonation

		self.module = impersonation
		self.users: list[str] = []
		self.addCleanup(self._delete_keys)

	def _delete_keys(self):
		import frappe

		for user in self.users:
			frappe.cache.delete_keys(f"{self.module.CONSENT_USER_SET_PREFIX}{SITE}:{user}")
			frappe.cache.delete_keys(f"{self.module.CONSENT_PAIR_PREFIX}{SITE}:race-{user}:{user}")
			frappe.cache.delete_keys(f"{self.module.CONSENT_KEY_PREFIX}IMP-{user}")

	def _user(self) -> str:
		user = f"race-{secrets.token_hex(6)}@example.test"
		self.users.append(user)
		return user

	def _consent(self, user: str, index: int):
		now = time.time()
		return self.module.ImpersonationConsent(
			consent_id=f"IMP-{user}-{index}",
			site=SITE,
			support_session=f"race-{user}",
			target_user=user,
			consented_at=now,
			expires_at=now + 60,
			status=self.module.ACTIVE_STATUS,
		)

	def _at_once(self, requests):
		"""Run every request at the same moment, each one in its own Frappe context."""
		import frappe

		gate = threading.Barrier(len(requests))

		def run(request):
			frappe.init(SITE, force=True)
			try:
				gate.wait(timeout=20)
				return request(self.module.FrappeImpersonationConsentStore())
			finally:
				frappe.destroy()

		with ThreadPoolExecutor(len(requests)) as pool:
			return [reply.result() for reply in [pool.submit(run, request) for request in requests]]

	def _listed(self, user: str) -> set[str]:
		store = self.module.FrappeImpersonationConsentStore()
		return {consent.consent_id for consent in store.list_for_user(SITE, user)}

	def test_every_grant_of_the_same_moment_is_listed_for_the_revoke(self):
		for _round in range(ROUNDS):
			user, other = self._user(), self._user()
			granted = [self._consent(user, index) for index in range(REQUESTS)]
			foreign = self._consent(other, 0)
			self._at_once(
				[lambda store, consent=consent: store.save(consent, now=time.time()) for consent in [*granted, foreign]]
			)
			self.assertEqual(self._listed(user), {consent.consent_id for consent in granted})
			self.assertEqual(self._listed(other), {foreign.consent_id})

	def test_a_revoke_of_the_same_moment_keeps_the_new_grants(self):
		from dataclasses import replace

		for _round in range(ROUNDS):
			user = self._user()
			first = self._consent(user, 0)
			store = self.module.FrappeImpersonationConsentStore()
			store.save(first, now=time.time())
			revoked = replace(first, status=self.module.REVOKED_STATUS, revoked_at=time.time(), revoked_by=user)
			late = [self._consent(user, index) for index in range(1, REQUESTS)]
			self._at_once(
				[
					lambda store: store.update(revoked, now=time.time()),
					*(lambda store, consent=consent: store.save(consent, now=time.time()) for consent in late),
				]
			)
			self.assertEqual(self._listed(user), {consent.consent_id for consent in [first, *late]})
			paired = store.get_for_pair(SITE, first.support_session, user)
			self.assertIn(paired.consent_id, {consent.consent_id for consent in late})
			self.assertTrue(paired.is_active_at(time.time()))
			self.assertEqual(store.get_by_id(first.consent_id).status, self.module.REVOKED_STATUS)
