"""G-90: the configured agent database links tenant records without message content."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from platform_core.model_gateway import trace_storage


class TraceStorageTests(unittest.TestCase):
	def test_agent_database_holds_the_digest_for_ninety_days(self):
		digest = "a" * 64
		url = "redis://agent.example.test/3"
		database = MagicMock()
		database.__enter__.return_value = database
		pipe = database.pipeline.return_value.__enter__.return_value
		records = {}

		def execute():
			key, reference = pipe.set.call_args.args
			records.setdefault(key, reference)
			return [True, records[key]]

		pipe.execute.side_effect = execute
		database.mget.side_effect = lambda keys: [records.get(key) for key in keys]
		with (
			patch.object(
				trace_storage,
				"_site",
				return_value=SimpleNamespace(conf={"ai_trace_redis_url": url}, site="tenant.example.test"),
			),
			patch.object(trace_storage, "connect_agent_database", return_value=database) as connect,
		):
			reference = trace_storage.store_reference(digest)
			self.assertNotEqual(reference, digest)
			self.assertEqual(trace_storage.store_reference(digest), reference)
			self.assertEqual(trace_storage.session_filter(digest), ["in", [digest, reference]])
			with patch.object(
				trace_storage,
				"_site",
				return_value=SimpleNamespace(conf={"ai_trace_redis_url": url}, site="other.example.test"),
			):
				self.assertEqual(trace_storage.session_filter(digest), ["in", [digest]])
		self.assertEqual(connect.call_args.args, (url,))
		key, reference = pipe.set.call_args.args
		self.assertIn(digest, key)
		self.assertNotIn(digest, reference)
		self.assertTrue(pipe.set.call_args.kwargs["nx"])
		pipe.getex.assert_called_with(key, ex=90 * 86400)
		self.assertEqual(list(records), [key])

	def test_unconfigured_site_preserves_existing_records(self):
		with patch.object(trace_storage, "_site", return_value=SimpleNamespace(conf={})):
			self.assertEqual(trace_storage.store_reference("a" * 64), "a" * 64)
			self.assertEqual(trace_storage.session_filter("a" * 64), "a" * 64)

	def test_configured_database_failure_propagates_before_a_local_write(self):
		with (
			patch.object(
				trace_storage, "_site", return_value=SimpleNamespace(conf={"ai_trace_redis_url": "invalid"})
			),
			patch.object(trace_storage, "connect_agent_database", side_effect=ConnectionError),
			self.assertRaises(ConnectionError),
		):
			trace_storage.store_reference("b" * 64)
