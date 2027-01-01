# SPDX-License-Identifier: MIT
"""TEN-08: the AI context of one company never reaches another company.

- TEN-08-A: two companies ask the same question in a conversation with the same id. Company B gets
  no cached answer, no file job chunks and no conversation history of company A.
- TEN-08-B: the same user of company A gets their own cached answer, file job chunks and history.
- A member of company A without an AI manager role cannot read the file job of another member.

The product calls run unchanged: `response_cache.Slot` (cache of `gateway.complete`),
`large_file.job_status` (`file_job_status` endpoint) and `trace_storage` (conversation history).
Each company is a ten_08 sample site with its own database. As the hardest case, both share one
Redis without site key prefix. Without a bench, Frappe, Redis and pypdf are stand-ins.
"""

import importlib
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

SITE_A = "a.ten-08.localhost"
SITE_B = "b.ten-08.localhost"
USER_A = "user@a.ten-08.example.invalid"
MEMBER_A = "member@a.ten-08.example.invalid"
USER_B = "user@b.ten-08.example.invalid"
QUESTION = [{"role": "user", "content": "Summarize the ten_08 harbor note."}]
DIGEST = "8" * 64
ROUTE = SimpleNamespace(
	name="ten08-route", enabled=1, required_role="TEN08 Reader", data_policy="masked", modified="v1"
)
REQUEST = SimpleNamespace(messages=QUESTION, tools=None, schema=None, limit=64)
JOB = "ten08-job"
USAGE_LOG = "PLT AI Usage Log"


def _module(name, **attributes):
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _load(names):
	"""Import the product modules. Without a bench, missing libraries are stand-ins during import."""
	try:
		return [importlib.import_module(name) for name in names]
	except ImportError:
		pass
	error = _module("redis.exceptions", RedisError=OSError, LockError=OSError)
	stand_ins = {
		"frappe": _module("frappe", PermissionError=PermissionError, DoesNotExistError=LookupError),
		"frappe.utils": _module("frappe.utils", add_to_date=None, now_datetime=None),
		"redis": _module("redis", Redis=None, exceptions=error),
		"redis.exceptions": error,
		"pypdf": _module("pypdf", PdfReader=None),
		"platform_core.model_gateway.gateway": _module(
			"platform_core.model_gateway.gateway",
			_valid_name=lambda name: isinstance(name, str) and 0 < len(name) <= 140,
		),
		"platform_core.model_gateway.ledger": _module("platform_core.model_gateway.ledger"),
	}
	with patch.dict(sys.modules, stand_ins):
		for name in names:
			sys.modules.pop(name, None)
		return [importlib.import_module(name) for name in names]


response_cache, trace_storage, large_file, policy = _load(
	[
		f"platform_core.model_gateway.{name}"
		for name in ("response_cache", "trace_storage", "large_file", "policy")
	]
)


class SharedRedis:
	"""One cache and agent database for both sites. Keys are stored without a site prefix."""

	def __init__(self):
		self.entries = {}

	def __enter__(self):
		return self

	def __exit__(self, *_exc):
		return False

	def get_value(self, key, use_local_cache=True):
		return self.entries.get(key)

	def set_value(self, key, entry, expires_in_sec=None):
		self.entries[key] = entry

	def delete_keys(self, prefix):
		for key in [key for key in self.entries if key.startswith(prefix)]:
			del self.entries[key]

	pipeline = __enter__

	def execute(self):
		return []

	def hset(self, key, field, content):
		self.entries.setdefault(key, {})[field] = content

	def hexpireat(self, key, deadline, field):
		return 1

	def hdel(self, key, field):
		self.entries.get(key, {}).pop(field, None)

	def hgetall(self, key):
		return dict(self.entries.get(key, {}))

	def hkeys(self, key):
		return list(self.entries.get(key, {}))


class SiteDatabase:
	"""The database of one company site: users, file jobs and usage logs."""

	def __init__(self, users):
		self.users = users
		self.jobs = {}
		self.usage = set()
		self.after_commit = set()
		self.after_rollback = set()

	def get_value(self, doctype, name, field):
		return 1 if doctype == "User" and name in self.users else None

	def exists(self, doctype, filters, cache=False):
		return doctype == USAGE_LOG and (filters["name"], filters["session_id"]) in self.usage

	def commit(self):
		for callback in list(self.after_commit):
			callback()
		self.after_commit.clear()


class CompanySite:
	"""One company site. `user` is the signed-in user of the next call."""

	def __init__(self, site, users, redis):
		self.db = SiteDatabase(users)
		self.redis = redis
		self.local = SimpleNamespace(
			site=site, conf={"ai_trace_redis_url": "redis://agent.ten-08.invalid"}, db=self.db
		)
		self.user = next(iter(users))

	def _frappe(self):
		return SimpleNamespace(
			local=self.local,
			conf={response_cache.SETTING: 600},
			session=SimpleNamespace(user=self.user),
			cache=self.redis,
			db=self.db,
			defaults=SimpleNamespace(get_user_default=lambda key, user: self.db.users[user]["company"]),
			get_roles=lambda user=None: list(self.db.users[user or self.user]["roles"]),
			get_doc=self._get_doc,
			PermissionError=large_file.frappe.PermissionError,
			DoesNotExistError=large_file.frappe.DoesNotExistError,
		)

	def _get_doc(self, doctype, name):
		if doctype != large_file.JOB or name not in self.db.jobs:
			raise large_file.frappe.DoesNotExistError(name)
		return self.db.jobs[name]

	@contextmanager
	def signed_in(self, user):
		self.user = user
		fake = self._frappe()
		with ExitStack() as stack:
			for module in (response_cache, large_file, policy):
				stack.enter_context(patch.object(module, "frappe", fake))
			agent_database = {"_site": lambda: self.local, "connect_agent_database": lambda url: self.redis}
			stack.enter_context(patch.multiple(trace_storage, **agent_database))
			stack.enter_context(patch.object(large_file, "_expire_stale", lambda: None))
			yield

	def ask(self, user, answer=None):
		"""Read the cached answer of the question, or store `answer` like the gateway does."""
		with self.signed_in(user):
			slot = response_cache.Slot(ROUTE, REQUEST)
			cached = slot.read()
			if cached is None and answer is not None:
				slot.write(answer)
			return cached

	def add_file_job(self, owner):
		chunk = SimpleNamespace(
			chunk_index=0, first_page=1, last_page=2, byte_count=40, status="done", failure_code=None
		)
		job = {"name": JOB, "owner": owner, "status": "done", "chunk_count": 1, "estimate_known": 0}
		self.db.jobs[JOB] = SimpleNamespace(**job, failure_code=None, chunks=[chunk])

	def file_job_status(self, user):
		with self.signed_in(user):
			return large_file.job_status(JOB)

	def log_turn(self, user, record_name):
		"""Write one usage log of the conversation and commit it, as the ledger does."""
		with self.signed_in(user):
			reference = trace_storage.store_reference(DIGEST)
			trace_storage.register_event(DIGEST, reference, USAGE_LOG, record_name)
			self.db.usage.add((record_name, reference))
			self.db.commit()
			return reference

	def history(self, user):
		with self.signed_in(user):
			return trace_storage.audit_references(DIGEST, USAGE_LOG)


class TestTen08AiContextIsolation(unittest.TestCase):
	def setUp(self):
		redis = SharedRedis()
		reader = {"company": "TEN-08 Alpha", "roles": {"TEN08 Reader"}}
		self.company_a = CompanySite(SITE_A, {USER_A: reader, MEMBER_A: reader}, redis)
		self.company_b = CompanySite(SITE_B, {USER_B: {**reader, "company": "TEN-08 Beta"}}, redis)
		self.company_a.add_file_job(USER_A)

	def test_ten_08_a_other_company_gets_no_cache_chunks_or_history(self):
		self.assertIsNone(self.company_a.ask(USER_A, {"text": "Alpha answer"}))
		self.company_a.log_turn(USER_A, "usage-a-1")

		self.assertIsNone(self.company_b.ask(USER_B))
		with self.assertRaises(large_file.frappe.PermissionError):
			self.company_b.file_job_status(USER_B)
		self.assertEqual(self.company_b.history(USER_B), [])

	def test_ten_08_b_same_company_user_gets_own_context(self):
		self.company_a.ask(USER_A, {"text": "Alpha answer"})
		reference = self.company_a.log_turn(USER_A, "usage-a-1")

		self.assertEqual(self.company_a.ask(USER_A), {"text": "Alpha answer"})
		status = self.company_a.file_job_status(USER_A)
		self.assertEqual((status["name"], [chunk["index"] for chunk in status["chunks"]]), (JOB, [0]))
		self.assertEqual(self.company_a.history(USER_A), [reference])

	def test_ten_08_member_without_manager_role_is_refused(self):
		self.company_a.ask(USER_A, {"text": "Alpha answer"})

		with self.assertRaises(large_file.frappe.PermissionError):
			self.company_a.file_job_status(MEMBER_A)
		# The answer of one member is not reused for another member of the same company.
		self.assertIsNone(self.company_a.ask(MEMBER_A))


if __name__ == "__main__":
	unittest.main()
