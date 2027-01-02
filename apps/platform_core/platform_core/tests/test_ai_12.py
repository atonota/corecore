# SPDX-License-Identifier: MIT
"""AI-12 (CC-P487): during a model outage only the AI job waits, and it waits once.

Expected behaviour comes from the task:

- A: under a fake outage the record keeps its normal, editable schema. Only the AI job is
  held, and the hold is visible to a user who may read the record.
- B: a second timeout creates no second job. A model answer releases the held job.
- Another company and a role without read permission cannot see the held job.

Each case uses its own ai_12 sandbox: a stand-in Frappe boundary with a cache, a record and a
user. The tests call the product entry point `platform_core.sdk.genui.generate`. The fixture
provider stands in for the model network. No request reaches a real provider.
"""

import sys
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from platform_core.sdk import ai_pending, genui

SAMPLE = "AI12 Sample"
SCHEMA = [
	{"field": "title", "editable": True, "mode": "suggest"},
	{"field": "status", "editable": True, "mode": "manual"},
]
BASE_SCHEMA = [
	{"field": "title", "editable": True, "mode": "manual", "type": "field"},
	{"field": "status", "editable": True, "mode": "manual", "type": "field"},
]


class _Cache:
	"""Stands in for the site's Redis hash store."""

	def __init__(self):
		self.hashes = {}

	def hget(self, name, key):
		return self.hashes.get(name, {}).get(key)

	def hset(self, name, key, entry):
		self.hashes.setdefault(name, {})[key] = entry

	def hdel(self, name, key):
		self.hashes.get(name, {}).pop(key, None)


# Company members who may read the sample records. The guest has a role without read access.
MEMBERS = {"ai12a.user@example.test": "a", "ai12b.user@example.test": "b"}


class _Sandbox:
	"""One ai_12 site with a record of one company and a user of that company."""

	def __init__(self, company):
		self.cache = _Cache()
		self.doc = Obj(doctype=SAMPLE, name=f"AI12-{company}-0001", company=company)
		self.frappe = Obj(
			session=Obj(user=f"ai12{company}.user@example.test"),
			cache=self.cache,
			has_permission=self._has_permission,
			PermissionError=PermissionError,
		)

	def _has_permission(self, doctype, ptype="read", doc=None, **kwargs):
		return ptype == "read" and MEMBERS.get(self.frappe.session.user) == getattr(doc, "company", None)

	def run(self, call, *args):
		with patch.dict(sys.modules, {"frappe": self.frappe}), patch.object(genui, "schema", return_value=SCHEMA):
			return call(*args)

	def generate(self, provider):
		return self.run(genui.generate, self.doc, provider)

	def pending_job(self, user=None):
		if user:
			self.frappe.session.user = user
		return self.run(ai_pending.pending_job, self.doc)

	def jobs(self):
		return list(self.cache.hashes.get(ai_pending.CACHE_NAME, {}).values())


class AI12OutageHoldsOnlyTheAiJobTest(unittest.TestCase):
	"""Case A: the record goes on, the AI job waits and is visible."""

	def setUp(self):
		self.sandbox = _Sandbox("a")

	def test_ai_12_a_outage_keeps_record_editable_and_holds_ai_job(self):
		provider = Mock(side_effect=TimeoutError)

		nodes = self.sandbox.generate(provider)

		provider.assert_called_once_with(("title",))
		self.assertEqual(nodes, BASE_SCHEMA)
		expected = {
			"status": "waiting_for_model",
			"doctype": SAMPLE,
			"name": "AI12-a-0001",
			"fields": ["title"],
			"reason": "timeout",
		}
		self.assertEqual(self.sandbox.pending_job(), expected)

	def test_ai_12_a_gateway_code_is_the_reason(self):
		gateway_error = type("GatewayError", (Exception,), {})
		adapters = Obj(GatewayError=gateway_error)
		error = gateway_error("connect_failed")
		error.code = "connect_failed"
		with patch.dict(sys.modules, {"platform_core.model_gateway.adapters": adapters}):
			self.assertEqual(self.sandbox.generate(Mock(side_effect=error)), BASE_SCHEMA)
		self.assertEqual(self.sandbox.pending_job()["reason"], "connect_failed")

	def test_ai_12_a_other_failures_hold_nothing(self):
		with self.assertRaises(ValueError):
			self.sandbox.generate(Mock(side_effect=ValueError("bad reply")))
		self.assertEqual(self.sandbox.jobs(), [])


class AI12TimeoutMakesNoSecondJobTest(unittest.TestCase):
	"""Case B: repeated timeouts keep one job. An answer releases it."""

	def setUp(self):
		self.sandbox = _Sandbox("b")

	def test_ai_12_b_second_timeout_creates_no_second_job(self):
		self.sandbox.generate(Mock(side_effect=TimeoutError))
		first = self.sandbox.pending_job()

		self.assertEqual(self.sandbox.generate(Mock(side_effect=ConnectionResetError())), BASE_SCHEMA)

		self.assertEqual(self.sandbox.jobs(), [first])
		self.assertEqual(self.sandbox.pending_job()["reason"], "timeout")

	def test_ai_12_b_model_answer_releases_the_job(self):
		self.sandbox.generate(Mock(side_effect=TimeoutError))

		nodes = self.sandbox.generate(Mock(return_value=[{"field": "title", "type": "text"}]))

		self.assertEqual(nodes, [{"field": "title", "editable": True, "mode": "suggest", "type": "text"}])
		self.assertIsNone(self.sandbox.pending_job())


class AI12PendingJobAccessTest(unittest.TestCase):
	"""Two companies and a role without read permission."""

	def test_ai_12_other_company_and_unpermitted_role_cannot_see_the_job(self):
		sandbox = _Sandbox("a")
		sandbox.generate(Mock(side_effect=TimeoutError))

		for user in ("ai12b.user@example.test", "ai12a.guest@example.test"):
			with self.subTest(user=user), self.assertRaises(PermissionError):
				sandbox.pending_job(user=user)
		self.assertEqual(sandbox.pending_job(user="ai12a.user@example.test")["name"], "AI12-a-0001")


if __name__ == "__main__":
	unittest.main()
