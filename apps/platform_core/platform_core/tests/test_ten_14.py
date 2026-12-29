# SPDX-License-Identifier: MIT
"""TEN-14: one company's quota use never lowers another company's quota.

Expected behaviour comes from task TEN-14:

- TEN-14-A: two companies use the same app and metric. When one company uses its whole quota,
  the other company still has its full quota.
- TEN-14-B: a member of the same company with the write right uses the quota successfully.
- A user without the write role is refused and uses no quota.

The requests go through `subscription.consume_quota`, the call that product code uses, and the
counter code of `platform_core.quota_counter` runs unchanged. As the hardest case, both companies
share one counter table and one cache, so only the counter key keeps them apart. The table and the
cache are the local stand-ins of the CC-P179 tests. All sites and users are invented for ten_14.
"""

import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p179 import (
	APP,
	METRIC,
	CcP179Sandbox,
	PermissionDeniedError,
	SiteCache,
	SiteDatabase,
	SiteRuntime,
	subscription,
)

SITE_A = "ten-14-company-a.example.test"
SITE_B = "ten-14-company-b.example.test"
LIMIT = 2


class RoleRuntime(SiteRuntime):
	"""Company site runtime whose user holds the write right only with `may_write`."""

	def __init__(self, site: str, limit: int, *, may_write: bool) -> None:
		super().__init__(site, limit)
		self.may_write = may_write

	def has_record_permission(self, doctype, *, permission_type="read", record=None) -> bool:
		if permission_type != "read" and not self.may_write:
			return False
		return super().has_record_permission(doctype, permission_type=permission_type, record=record)


class Ten14Company(CcP179Sandbox):
	"""One company site that shares the counter table and cache given to it."""

	def __init__(self, site: str, db: SiteDatabase, cache: SiteCache, *, may_write: bool = True):
		super().__init__(site, limit=LIMIT)
		self.db = db
		self.cache = cache
		self.frappe.cache = cache
		self.may_write = may_write

	def _patches(self):
		stack = super()._patches()
		stack.enter_context(
			patch.object(
				subscription,
				"FrappeSubscriptionRuntime",
				lambda: RoleRuntime(self.site, self.limit, may_write=self.may_write),
			)
		)
		return stack


class TestTen14QuotaIsolation(unittest.TestCase):
	def setUp(self):
		self.db = SiteDatabase()
		self.cache = SiteCache()
		self.company_a = Ten14Company(SITE_A, self.db, self.cache)
		self.company_b = Ten14Company(SITE_B, self.db, self.cache)

	def test_ten_14_a_one_company_use_does_not_lower_another_quota(self):
		for _attempt in range(LIMIT):
			self.company_a.consume()
		with self.assertRaises(subscription.QuotaExceededError):
			self.company_a.consume()

		self.assertEqual(self.company_b.used(), 0)
		quota_b = self.company_b.consume()
		self.assertEqual((quota_b["site"], quota_b["used"], quota_b["remaining"]), (SITE_B, 1, LIMIT - 1))
		self.assertEqual(self.company_a.used(), LIMIT)
		# Each company has its own counter row in the shared table.
		self.assertEqual(len(self.db.rows), 2)
		self.assertEqual(self.db.used_total(), LIMIT + 1)

	def test_ten_14_b_same_company_member_uses_quota(self):
		quota_a = self.company_a.consume()

		self.assertEqual(
			quota_a,
			{"site": SITE_A, "app": APP, "metric": METRIC, "limit": LIMIT, "used": 1, "remaining": 1},
		)
		self.assertEqual(self.company_a.used(), 1)
		self.assertEqual(self.company_b.used(), 0)

	def test_ten_14_user_without_write_role_is_refused(self):
		reader = Ten14Company(SITE_A, self.db, self.cache, may_write=False)

		with self.assertRaises(PermissionDeniedError):
			reader.consume()
		# The refused request reserves nothing on either company.
		self.assertEqual(reader.used(), 0)
		self.assertEqual(self.company_b.used(), 0)
		self.assertEqual(self.db.rows, {})


if __name__ == "__main__":
	unittest.main()
