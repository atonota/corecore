"""G-90 trace storage contract, with a local clock and an isolated index."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from platform_core.model_gateway import trace_storage as storage


class TraceStorageTests(unittest.TestCase):
	def setUp(self):
		self.callbacks = []
		self.clock = 0
		self.fields = {}
		self.digest = "a" * 64
		self.kind = "PLT AI Usage Log"
		self.site = SimpleNamespace(site="fixture", conf={"ai_trace_redis_url": "redis://fixture"})
		self.site.db = MagicMock()
		self.site.db.after_commit.add.side_effect = self.callbacks.append
		self.enterContext(patch.object(storage, "_site", return_value=self.site))
		self.database = MagicMock()
		self.connect = self.enterContext(patch.object(storage, "connect_agent_database"))
		self.connect.return_value.__enter__.return_value = self.database
		batch = self.database.pipeline.return_value.__enter__.return_value
		batch.hexpire.side_effect = lambda key, seconds, ref: self.fields.update({(key, ref): self.clock + seconds})
		self.database.hkeys.side_effect = lambda key: [
			ref for (index, ref), deadline in self.fields.items() if index == key and self.clock < deadline
		]
		self.batch = batch

	def stage(self):
		ref = storage.store_reference(self.digest)
		storage.register_event(self.digest, ref, self.kind, "fixture-record")
		return ref

	def publish(self):
		ref = self.stage()
		self.callbacks.pop()()
		return ref

	def test_only_reference_is_indexed(self):
		ref = self.publish()
		key, field, marker = self.batch.hset.call_args.args
		self.assertIn(self.digest, key)
		self.assertEqual((field, marker), (ref, "1"))

	def test_missing_or_blank_configuration_fails_before_writing(self):
		for conf in ({}, {"ai_trace_redis_url": "   ", "developer_mode": 1}):
			self.site.conf = conf
			with self.assertRaises(ValueError):
				self.stage()
		self.connect.assert_not_called()

	def test_each_index_field_expires_after_its_own_ninety_days(self):
		first = self.publish()
		self.clock = 1
		second = self.publish()
		self.assertNotEqual(first, second)
		self.clock = 90 * 86400
		self.assertEqual(storage.audit_references(self.digest, self.kind), [second])
		self.clock += 1
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])

	def test_rollback_leaves_no_external_write(self):
		self.stage()
		self.callbacks.clear()
		self.connect.assert_not_called()

	def test_savepoint_rollback_skips_missing_record(self):
		self.site.db.exists.return_value = False
		self.publish()
		self.connect.assert_not_called()

	def test_read_uses_only_the_matching_index(self):
		self.publish()
		self.assertEqual(storage.audit_references("b" * 64, self.kind), [])
		self.database.hkeys.assert_called_once_with("ai-trace:fixture:" + "b" * 64 + ":" + self.kind)

	def test_empty_index_does_not_return_legacy_digest(self):
		self.assertEqual(storage.audit_references(self.digest, self.kind), [])
		self.assertEqual([call[0] for call in self.database.method_calls], ["hkeys"])
