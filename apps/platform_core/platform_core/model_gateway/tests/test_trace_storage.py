"""G-90: the configured agent database links tenant records without message content."""

import json
import unittest
from contextlib import nullcontext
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
		self.staged = {}
		site = SimpleNamespace(
			conf={"ai_trace_redis_url": "redis://agent.example.test"},
			site="fixture",
			db=SimpleNamespace(transaction_writes=0, after_commit=SimpleNamespace(add=self.callbacks.append), get_values=self.get_values),
		)
		self.enterContext(patch.object(trace_storage, "_site", return_value=site))
		self.enterContext(patch.object(trace_storage, "connect_agent_database", return_value=self.database))
		self.enterContext(patch.object(trace_storage, "_record_time", side_effect=self.record_time))
		self.database.pexpiretime.side_effect = lambda key: self.records[key][1] * 1000
		self.database.set.side_effect = self.set_value
		self.database.get.side_effect = self.get_value
		self.database.scan_iter.side_effect = AssertionError("whole database scan")
		self.database.mget.side_effect = lambda keys: [self.get_value(k) for k in keys]

		self.indexes = {}
		self.database.pipeline.side_effect = self.pipeline
		self.database.hsetnx.side_effect = lambda key, field, value: self.indexes.setdefault(key, {}).setdefault(field, None)
		self.database.hset.side_effect = self.database.hsetnx.side_effect
		self.database.hscan.side_effect = self.scan_fields
		self.database.hpexpireat.side_effect = self.expire_field
		self.database.hkeys.side_effect = self.live_fields

	def expire_field(self, key, deadline, field, *, nx=False, gt=False):
		old = self.indexes[key][field]
		if (not nx and not gt) or (nx and old is None) or (gt and old is not None and deadline > old):
			self.indexes[key][field] = deadline

	def scan_fields(self, key, cursor, count):
		fields = self.live_fields(key)
		end = cursor + count
		return end if end < len(fields) else 0, dict.fromkeys(fields[cursor:end], "1")

	def live_fields(self, key):
		return [field for field, deadline in self.indexes.get(key, {}).items() if deadline > self.now * 1000]

	def pipeline(self, transaction=True):
		batch = MagicMock()
		batch.execute.side_effect = lambda: [
			getattr(self.database, name)(*args, **kwargs)
			for name, args, kwargs in batch.method_calls
			if name != "execute"
		]
		return nullcontext(batch)

	def resolved(self, digest):
		with trace_storage.audit_references(digest) as (legacy, pages):
			if isinstance(legacy, str):
				return legacy
			refs = [ref for kind in trace_storage.EVENT_TYPES for page, _ in pages(kind, 3) for ref in page]
			return ["in", [*legacy[1], *refs]]

	def test_one_conversation_uses_bounded_chronological_reference_pages(self):
		for _ in range(7):
			ref = self.stage("action")
			self.committed["action", ref] = "record"
			self.callbacks.pop()()
		with trace_storage.audit_references(self.digest) as (legacy, pages):
			self.assertIn(self.digest, legacy[1])
			result = [refs for refs, _ in pages("action", 3)]
			self.assertEqual([len(page) for page in result], [3, 3, 1])
			self.assertEqual(len(set(ref for page in result for ref in page)), 7)
			self.assertEqual(list(pages("usage", 3)), [])
		self.database.scan_iter.assert_not_called()

	def get_values(self, doctype, filters, fields):
		kind = next(kind for kind, table in trace_storage.EVENT_TYPES.items() if table == doctype)
		return [(ref, datetime(2026, 1, 1)) for ref in filters["session_id"][1] if (kind, ref) in self.committed]

	def record_time(self, kind, reference, name=None):
		if (kind, reference) in self.staged:
			return datetime(2026, 1, 1)
		record = self.committed.get((kind, reference))
		if record is not None and (name is None or name == record):
			return datetime(2026, 1, 1)

	def get_value(self, key):
		stored_event, deadline = self.records.get(key, (None, 0))
		return stored_event if deadline > self.now else None

	def set_value(self, key, stored_event, *, ex=None, pxat=None, nx=False, xx=False, keepttl=False):
		if (nx and self.get_value(key)) or (xx and not self.get_value(key)):
			return False
		deadline = self.records[key][1] if keepttl else (pxat / 1000 if pxat else self.now + ex)
		self.records[key] = (stored_event, deadline)
		return True

	def stage(self, kind):
		ref = trace_storage.store_reference(self.digest)
		self.staged[kind, ref] = "record"
		trace_storage.register_event(self.digest, ref, kind, "record")
		del self.staged[kind, ref]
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
					resolved = self.resolved(self.digest)[1]
					self.assertIn(ref, resolved, msg=f"Audit read {read_number + 1}")
					self.assertNotIn(aborted, resolved)
					self.assertEqual(len(self.events()), before + 1)

	def test_later_write_does_not_extend_first_event_or_its_digest_link(self):
		first = self.stage("action")
		self.committed["action", first] = "record"
		self.callbacks.pop()()
		self.now = 86340
		with patch.object(trace_storage, "_record_time", return_value=datetime(2026, 1, 1, 23, 59)):
			second = self.stage("action")
			self.committed["action", second] = "record"
			self.callbacks.pop()()
		# Build a second-only namespace with the very same reference and timestamp.
		primary = self.digest
		control = "b" * 64
		self.digest = control
		with (
			patch.object(trace_storage, "_record_time", return_value=datetime(2026, 1, 1, 23, 59)),
			patch.object(trace_storage, "uuid4", return_value=SimpleNamespace(hex=second.removeprefix("ref-"))),
		):
			self.assertEqual(self.stage("action"), second)
			self.callbacks.pop()()
		self.digest = primary

		def contents(digest):
			prefix = f"ai-trace:fixture:{digest}:"
			values = {
				key.removeprefix(prefix): value for key in self.records
				if key.startswith(prefix) and (value := self.get_value(key)) is not None
			}
			values.update({
				key.removeprefix(prefix): sorted(fields) for key in self.indexes
				if key.startswith(prefix) and (fields := self.live_fields(key))
			})
			return values

		self.assertNotEqual(contents(primary), contents(control))
		self.now = 60 + 90 * 86400
		# Inspect the complete namespace before any audit read.
		self.assertEqual(contents(primary), contents(control))
		self.assertEqual({event["at"] for event in self.events()}, {"2026-01-01T23:59:00"})
		self.assertFalse(any(first in k and self.get_value(k) for k in self.records))
		self.assertFalse(any(self.get_value(k) == first for k in self.records))
		self.assertEqual(self.resolved(self.digest), ["in", [self.digest, second]])
		self.now = 86340 + 90 * 86400
		self.assertFalse(any(self.live_fields(key) for key in self.indexes))

	def test_registration_order_can_differ_from_tenant_timestamps(self):
		events = []
		for hour in (19, 1, 8, 8):
			at = datetime(2026, 1, 1, hour)
			with patch.object(trace_storage, "_record_time", return_value=at):
				ref = self.stage("usage")
				self.committed["usage", ref] = "record"
				self.callbacks.pop()()
			events.append((at, ref))
		with trace_storage.audit_references(self.digest) as (_, pages):
			result = list(pages("usage", 1))
		self.assertEqual([at for _, at in result], sorted(at for at, _ in events))
		self.assertCountEqual([(at, refs[0]) for refs, at in result], events)

	def test_dirty_reader_cannot_publish_its_own_pending_row(self):
		ref = self.stage("action")
		self.committed["action", ref] = "record"  # Visible to the current transaction.
		trace_storage._site().db.transaction_writes = 1
		self.assertEqual(self.resolved(self.digest), ["in", [self.digest]])
		self.assertEqual(self.events(), [])

	def test_legacy_references_and_site_isolation(self):
		key = f"ai-trace:fixture:{self.digest}:{trace_storage._day()}"
		self.set_value(key, "ref-old", ex=3600)
		self.assertEqual(self.resolved(self.digest), ["in", [self.digest, "ref-old"]])
		trace_storage._site().site = "other"
		self.assertEqual(self.resolved(self.digest), ["in", [self.digest]])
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
				self.assertEqual(self.resolved("b" * 64), "b" * 64)
				connect.assert_not_called()

	def test_unconfigured_site_preserves_existing_records(self):
		with patch.object(trace_storage, "_site", return_value=SimpleNamespace(conf={"allow_tests": 1})):
			self.assertEqual(trace_storage.store_reference("a" * 64), "a" * 64)
			self.assertEqual(self.resolved("a" * 64), "a" * 64)

	def test_production_rejects_new_traces_when_the_store_is_missing(self):
		for conf in ({}, {"ai_trace_redis_url": " "}, {"developer_mode": "0", "allow_tests": 0}):
			with (
				self.subTest(conf=conf),
				patch.object(trace_storage, "_site", return_value=SimpleNamespace(conf=conf)),
			):
				with self.assertRaises(ValueError):
					trace_storage.store_reference("b" * 64)
				self.assertEqual(self.resolved("b" * 64), "b" * 64)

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
