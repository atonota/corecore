"""G-90: the configured agent database links tenant records without message content."""

import fnmatch
import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from platform_core.model_gateway import trace_storage


class TraceStorageTests(unittest.TestCase):
	def setUp(self):
		self.digest = "a" * 64
		self.database = MagicMock()
		self.database.__enter__.return_value = self.database
		self.now = 60
		self.records = {}
		self.committed = {}
		self.callbacks = []
		site = SimpleNamespace(
			conf={"ai_trace_redis_url": "redis://agent.example.test"},
			site="fixture",
			db=SimpleNamespace(transaction_writes=0, after_commit=SimpleNamespace(add=self.callbacks.append)),
		)
		self.enterContext(patch.object(trace_storage, "_site", return_value=site))
		self.enterContext(patch.object(trace_storage, "connect_agent_database", return_value=self.database))
		self.enterContext(patch.object(trace_storage, "_record_time", side_effect=self.record_time))
		self.database.set.side_effect = self.set_value
		self.database.get.side_effect = self.get_value
		self.database.scan_iter.side_effect = self.live_keys
		self.database.mget.side_effect = lambda keys: [self.get_value(k) for k in keys]

	def live_keys(self, match):
		return [key for key in self.records if fnmatch.fnmatchcase(key, match) and self.get_value(key)]

	def record_time(self, kind, reference, name=None):
		record = self.committed.get((kind, reference))
		if record is not None and (name is None or name == record):
			return datetime(2026, 1, 1)

	def get_value(self, key):
		stored_event, deadline = self.records.get(key, (None, 0))
		return stored_event if deadline > self.now else None

	def set_value(self, key, stored_event, *, ex=None, nx=False, xx=False, keepttl=False):
		if (nx and self.get_value(key)) or (xx and not self.get_value(key)):
			return False
		deadline = self.records[key][1] if keepttl else self.now + ex
		self.records[key] = (stored_event, deadline)
		return True

	def stage(self, kind):
		ref = trace_storage.store_reference(self.digest)
		trace_storage.register_event(self.digest, ref, kind, "record")
		return ref

	def events(self):
		return [
			json.loads(stored_event)
			for key in self.records
			if (stored_event := self.get_value(key)) and stored_event.startswith("{")
		]

	def test_rolled_back_record_and_failed_publication_do_not_duplicate_events(self):
		for kind in ("action", "proposal", "usage"):
			with self.subTest(kind=kind):
				before = len(self.events())
				aborted = self.stage(kind)
				self.callbacks.pop()()  # Even a surviving savepoint callback must verify its row.
				ref = self.stage(kind)
				self.committed[kind, ref] = "record"
				with patch.object(self.database, "set", side_effect=ConnectionError):
					self.callbacks.pop()()
				self.assertEqual(len(self.events()), before)
				for read_number in range(2):
					resolved = trace_storage.session_filter(self.digest)[1]
					self.assertIn(ref, resolved, msg=f"Audit read {read_number + 1}")
					self.assertNotIn(aborted, resolved)
					self.assertEqual(len(self.events()), before + 1)

	def test_later_write_does_not_extend_first_event_or_its_digest_link(self):
		first = self.stage("action")
		self.committed["action", first] = "record"
		self.callbacks.pop()()
		self.now = 86340
		second = self.stage("proposal")
		self.committed["proposal", second] = "record"
		self.callbacks.pop()()
		self.assertEqual(len(self.events()), 2)
		self.now = 60 + 90 * 86400
		self.assertEqual([event["kind"] for event in self.events()], ["proposal"])
		self.assertEqual(trace_storage.session_filter(self.digest), ["in", [self.digest, second]])
		self.assertFalse(any(first in k and self.get_value(k) for k in self.records))

	def test_dirty_reader_cannot_publish_its_own_pending_row(self):
		ref = self.stage("action")
		self.committed["action", ref] = "record"  # Visible to the current transaction.
		trace_storage._site().db.transaction_writes = 1
		self.assertEqual(trace_storage.session_filter(self.digest), ["in", [self.digest]])
		self.assertEqual(self.events(), [])

	def test_legacy_references_and_site_isolation(self):
		key = f"ai-trace:fixture:{self.digest}:{trace_storage._day()}"
		self.set_value(key, "ref-old", ex=3600)
		self.assertEqual(trace_storage.session_filter(self.digest), ["in", [self.digest, "ref-old"]])
		trace_storage._site().site = "other"
		self.assertEqual(trace_storage.session_filter(self.digest), ["in", [self.digest]])
		self.assertEqual(self.records[key][1], self.now + 3600)

	def test_blank_urls_select_local_storage(self):
		for url in ("", "  "):
			site = SimpleNamespace(conf={"developer_mode": 1, "ai_trace_redis_url": url})
			with (
				self.subTest(url=url),
				patch.object(trace_storage, "_site", return_value=site),
				patch.object(trace_storage, "connect_agent_database") as connect,
			):
				self.assertEqual(trace_storage.store_reference("b" * 64), "b" * 64)
				self.assertEqual(trace_storage.session_filter("b" * 64), "b" * 64)
				connect.assert_not_called()

	def test_unconfigured_site_preserves_existing_records(self):
		with patch.object(trace_storage, "_site", return_value=SimpleNamespace(conf={"allow_tests": 1})):
			self.assertEqual(trace_storage.store_reference("a" * 64), "a" * 64)
			self.assertEqual(trace_storage.session_filter("a" * 64), "a" * 64)

	def test_production_rejects_new_traces_when_the_store_is_missing(self):
		for conf in ({}, {"ai_trace_redis_url": " "}, {"developer_mode": "0", "allow_tests": 0}):
			with (
				self.subTest(conf=conf),
				patch.object(trace_storage, "_site", return_value=SimpleNamespace(conf=conf)),
			):
				with self.assertRaises(ValueError):
					trace_storage.store_reference("b" * 64)
				self.assertEqual(trace_storage.session_filter("b" * 64), "b" * 64)

	def test_configured_database_failure_propagates_before_a_local_write(self):
		with (
			patch.object(
				trace_storage,
				"_site",
				return_value=SimpleNamespace(site="fixture", conf={"ai_trace_redis_url": "invalid"}),
			),
			patch.object(trace_storage, "connect_agent_database", side_effect=ConnectionError),
			self.assertRaises(ConnectionError),
		):
			trace_storage.store_reference("b" * 64)
