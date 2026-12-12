"""G-90: register a usage event after the successful insert and before its commit."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from platform_core.model_gateway import ledger


class UsageTraceWriterTests(unittest.TestCase):
	def test_retry_registers_only_the_successful_reservation(self):
		digest = "a" * 64
		record = SimpleNamespace(name="fixture", cost_currency="USD")
		events = []
		doc = MagicMock()
		doc.name = "retry-row"
		doc.db_insert.side_effect = [ValueError("insert failed"), None]

		def make_doc(fields):
			doc.session_id = fields["session_id"]
			return doc

		with (
			patch.object(ledger, "frappe") as framework,
			patch.object(ledger, "now_datetime"),
			patch.object(ledger, "store_reference", side_effect=["ref-first", "ref-retry"]),
			patch.object(ledger, "register_event", side_effect=lambda *args: events.append(args)),
		):
			framework.get_doc.side_effect = make_doc
			framework.db.commit.side_effect = lambda: events.append("commit")
			options = {"cost": None, "tokens": 1, "session_id": digest}
			with self.assertRaisesRegex(ValueError, "insert failed"):
				ledger.begin("route", record, record, record, record, **options)
			self.assertEqual(events, [])
			ledger.begin("route", record, record, record, record, **options)
			self.assertEqual(events, [(digest, "ref-retry", "usage", doc.name), "commit"])
