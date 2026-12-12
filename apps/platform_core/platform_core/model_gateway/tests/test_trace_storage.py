"""G-90 trace storage contract, with a local clock and an isolated index."""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ReadOnlyError

from platform_core.model_gateway import trace_storage as storage


class FakeAgentDatabase:
	"""Hash fields with per-field deadlines, read against a test clock."""

	def __init__(self, clock):
		self.clock = clock
		self.fields = {}
		self.calls = []
		self.down = False

	def _live(self, key):
		return {
			ref: (marker, deadline)
			for (index, ref), (marker, deadline) in self.fields.items()
			if index == key and (deadline is None or self.clock() < deadline)
		}

	def hset(self, key, ref, marker):
		self.calls.append("hset")
		self.fields[(key, ref)] = (marker, None)

	def hexpireat(self, key, when, ref):
		self.calls.append("hexpireat")
		marker, _deadline = self.fields[(key, ref)]
		self.fields[(key, ref)] = (marker, when)

	def hdel(self, key, ref):
		if self.down:
			raise RedisConnectionError("agent database unavailable")
		self.calls.append("hdel")
		self.fields.pop((key, ref), None)

	def hkeys(self, key):
		self.calls.append("hkeys")
		return list(self._live(key))

	def hgetall(self, key):
		self.calls.append("hgetall")
		return {ref: marker for ref, (marker, _deadline) in self._live(key).items()}

	@contextmanager
	def pipeline(self):
		if self.down:
			raise RedisConnectionError("agent database unavailable")
		yield self

	def execute(self):
		return None


class TraceStorageTests(unittest.TestCase):
	def setUp(self):
		self.callbacks = []
		self.clock = 1_000_000
		self.digest = "a" * 64
		self.kind = "PLT AI Usage Log"
		self.site = SimpleNamespace(site="fixture", conf={"ai_trace_redis_url": "redis://fixture"})
		self.site.db = MagicMock()
		self.site.db.after_commit.add.side_effect = self.callbacks.append
		self.enterContext(patch.object(storage, "_site", return_value=self.site))
		self.enterContext(patch.object(storage, "_now", side_effect=lambda: self.clock))
		self.database = FakeAgentDatabase(lambda: self.clock)
		self.connect = self.enterContext(patch.object(storage, "connect_agent_database"))
		self.connect.return_value.__enter__.return_value = self.database

	def stage(self):
		ref = storage.store_reference(self.digest)
		storage.register_event(self.digest, ref, self.kind, "fixture-record")
		return ref

	def publish(self):
		ref = self.stage()
		self.callbacks.pop()()
		return ref

	def index_fields(self):
		key = f"ai-trace:fixture:{self.digest}:{self.kind}"
		return {ref for (index, ref) in self.database.fields if index == key}

	def test_only_reference_is_indexed(self):
		ref = self.publish()
		self.assertEqual(self.index_fields(), {ref})
		key = f"ai-trace:fixture:{self.digest}:{self.kind}"
		self.assertEqual(self.database.fields[(key, ref)][0], "1")

	def test_missing_or_blank_configuration_fails_before_writing(self):
		for conf in ({}, {"ai_trace_redis_url": "   ", "developer_mode": 1}):
			self.site.conf = conf
			with self.assertRaises(ValueError):
				self.stage()
		self.connect.assert_not_called()

	def test_each_index_field_expires_after_its_own_ninety_days(self):
		start = self.clock
		first = self.publish()
		self.clock += 1
		second = self.publish()
		self.assertNotEqual(first, second)
		self.clock = start + 90 * 86400
		self.assertEqual(storage.audit_references(self.digest, self.kind), [second])
		self.clock += 1
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])

	def test_rollback_leaves_nothing_readable(self):
		key = f"ai-trace:fixture:{self.digest}:{self.kind}"
		# Another transaction has already staged its own field in this hash.
		other = "ref-other"
		self.database.hset(key + ":pending", other, '["other-record", 9000000]')
		ref = self.stage()
		self.assertIn(ref, self.database.hkeys(key + ":pending"))
		self.site.db.after_rollback.add.call_args.args[0]()
		self.callbacks.clear()
		self.site.db.exists.return_value = False
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])
		self.assertEqual(self.database.hkeys(key), [])
		self.assertEqual(self.database.hkeys(key + ":pending"), [other])

	def test_rollback_after_lost_staging_reply_removes_pending_field(self):
		with patch.object(self.database, "execute", side_effect=RedisConnectionError):
			with self.assertRaises(RedisConnectionError):
				self.stage()
		self.site.db.after_rollback.add.call_args.args[0]()
		self.assertEqual(self.database.fields, {})

	def test_outage_through_rollback_lets_rollback_finish(self):
		self.database.down = True
		with self.assertRaises(RedisConnectionError):
			self.stage()
		with self.assertLogs(storage.__name__, level="WARNING"):
			self.site.db.after_rollback.add.call_args.args[0]()

	def test_outage_after_lost_staging_reply_leaves_field_unreadable(self):
		key = f"ai-trace:fixture:{self.digest}:{self.kind}"
		start = self.clock
		with patch.object(self.database, "execute", side_effect=RedisConnectionError):
			with self.assertRaises(RedisConnectionError):
				self.stage()
		self.database.down = True
		with self.assertLogs(storage.__name__, level="WARNING"):
			self.site.db.after_rollback.add.call_args.args[0]()
		self.database.down = False
		self.callbacks.clear()
		self.site.db.exists.return_value = False
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])
		self.clock = start + 90 * 86400
		self.assertEqual(self.database.hkeys(key + ":pending"), [])

	def test_savepoint_rollback_skips_missing_record(self):
		self.site.db.exists.return_value = False
		self.publish()
		self.assertEqual(self.database.fields, {})

	def test_unavailable_agent_database_fails_before_tenant_commit(self):
		self.database.down = True
		with self.assertRaises(RedisConnectionError):
			self.stage()
		self.assertEqual(self.callbacks, [])

	def test_failed_publication_is_recovered_with_its_original_deadline(self):
		start = self.clock
		ref = self.stage()
		self.database.down = True
		self.site.db.commit.side_effect = self.callbacks.pop()
		with self.assertLogs(storage.__name__, level="WARNING"):
			self.site.db.commit()
		self.database.down = False
		self.clock = start + 10
		self.site.db.exists.reset_mock()
		self.assertEqual(storage.audit_references(self.digest, self.kind), [ref])
		self.site.db.exists.assert_called_once_with(
			self.kind, {"name": "fixture-record", "session_id": ref}, cache=False
		)
		self.clock = start + 90 * 86400
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])

	def test_read_uses_only_the_matching_index(self):
		self.publish()
		self.assertEqual(storage.audit_references("b" * 64, self.kind), [])
		self.assertEqual(self.database.calls[-2:], ["hgetall", "hkeys"])

	def test_empty_index_does_not_return_legacy_digest(self):
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])
		self.assertEqual(self.database.calls, ["hgetall", "hkeys"])

	def test_read_only_agent_database_defers_publication(self):
		ref = self.stage()
		self.assertIn(ref, self.database.hkeys(f"ai-trace:fixture:{self.digest}:{self.kind}:pending"))
		with patch.object(self.database, "execute", side_effect=ReadOnlyError):
			with self.assertLogs(storage.__name__, level="WARNING"):
				self.callbacks.pop()()
		with patch.object(self.database, "hdel", side_effect=ReadOnlyError):
			with self.assertLogs(storage.__name__, level="WARNING"):
				self.site.db.after_rollback.add.call_args.args[0]()

	def test_read_before_rollback_skips_reference_of_this_request(self):
		self.stage()
		self.stage()
		self.site.db.exists.return_value = True
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])
		for callback in self.site.db.after_rollback.add.call_args_list:
			callback.args[0]()
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])

	def test_read_after_commit_with_deferred_publication_finds_reference(self):
		ref = self.stage()
		self.site.db.exists.return_value = True
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])
		self.database.down = True
		with self.assertLogs(storage.__name__, level="WARNING"):
			self.callbacks.pop()()
		self.database.down = False
		self.assertEqual(storage.audit_references(self.digest, self.kind), [ref])
