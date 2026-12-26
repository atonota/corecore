# SPDX-License-Identifier: MIT
"""Exercise the POST handler with an isolated site and a recording HTTPS transport."""

import runpy
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from platform_core import audit_history
from platform_core.access import audit_delivery

URL = "https://cc-187.example.test/events"


def event(name):
	return dict(name=name, creation="2026-01-01 12:00:00.000001", for_doctype="Role", status="Updated")


def chained_event(row, *, sequence, previous_digest):
	payload = {
		"doctype": "Permission Log",
		"name": row["name"],
		"creation": row["creation"],
		"for_doctype": row["for_doctype"],
		"status": row["status"],
		"sequence": sequence,
		"previous_digest": previous_digest,
	}
	payload["digest"] = audit_delivery.compute_event_digest(payload)
	return payload


class TestAuditDelivery(unittest.TestCase):
	def setUp(self):
		directory = self.enterContext(TemporaryDirectory(dir=Path.cwd()))
		self.rows = []
		self.site = Mock()
		self.site.conf = {"audit_delivery_url": URL}
		self.site.get_site_path.side_effect = lambda *parts: str(Path(directory) / parts[-1])
		self.site.get_list.side_effect = self.get_list
		self.site.whitelist = self.site.rate_limit = lambda **kwargs: lambda fn: fn
		self.transport = Mock()
		self.transport.request.return_value.status_code = 204
		self.transport.FetchError = ConnectionError
		modules = dict.fromkeys(["frappe", "frappe.rate_limiter", "frappe.permissions"], self.site)
		modules["frappe.utils.synchronization"] = Mock(filelock=lambda key: nullcontext())
		modules["platform_core.identity"] = Mock()
		modules["platform_core.net"] = Mock(safe_fetch=self.transport)
		modules["platform_core.access"] = Mock(audit_delivery=audit_delivery)
		self.enterContext(patch.dict(sys.modules, modules))
		self.send = runpy.run_path(str(Path(__file__).parents[1] / "api/access.py"))["deliver_audit_events"]

	def get_list(self, doctype, *, fields, filters, order_by, limit):
		self.assertIn(doctype, audit_history.CORE_AUDIT_DOCTYPES)
		self.assertEqual(order_by, "creation asc, name asc")
		self.assertEqual(set(fields), set(audit_delivery.DOCTYPE_FIELDS[doctype]))
		if doctype != "Permission Log":
			return []
		rows = sorted(self.rows, key=lambda row: (row["creation"], row["name"]))
		for field, (op, boundary) in filters.items():
			self.assertIn(op, ("=", ">"))
			rows = [r for r in rows if (r[field] == boundary if op == "=" else r[field] > boundary)]
		return rows[:limit]

	def test_delivers_in_order_and_resumes(self):
		self.rows = [event("b"), event("a")]
		self.assertEqual(self.send()["delivered"], 2)
		self.assertEqual(self.send()["delivered"], 0)
		first = chained_event(event("a"), sequence=1, previous_digest=audit_delivery.GENESIS_DIGEST)
		second = chained_event(event("b"), sequence=2, previous_digest=first["digest"])
		self.assertEqual(
			[c.kwargs["json"] for c in self.transport.request.call_args_list], [first, second]
		)

	def test_third_event_excludes_sensitive_fields(self):
		self.rows = [event("a"), event("b")]
		self.send()
		second_digest = self.transport.request.call_args_list[-1].kwargs["json"]["digest"]
		self.transport.request.reset_mock()
		self.rows.append(
			dict(
				event("c"),
				changes={"email": "private@example.test"},
				changed_by="private",
				for_document="private",
			)
		)
		self.assertEqual(self.send()["delivered"], 1)
		self.transport.request.assert_called_once()
		call = self.transport.request.call_args
		self.assertEqual(call.args, ("POST", URL))
		self.assertEqual(
			call.kwargs["json"],
			chained_event(event("c"), sequence=3, previous_digest=second_digest),
		)
		self.assertNotIn("private", repr(call))

	def test_retries_from_first_unconfirmed_event(self):
		self.rows = [event("a"), event("b"), event("c")]
		self.transport.request.side_effect = [Mock(status_code=204), Mock(status_code=503)]
		self.assertEqual(self.send(), {"delivered": 1, "failed": True})
		self.transport.request.side_effect = None
		self.assertEqual(self.send()["delivered"], 2)
		self.assertEqual(
			[c.kwargs["json"]["name"] for c in self.transport.request.call_args_list], ["a", "b", "b", "c"]
		)

	def test_denied_read_never_contacts_receiver(self):
		self.site.has_permission.return_value = False
		self.site.throw.side_effect = PermissionError
		with self.assertRaises(PermissionError):
			self.send()
		self.site.only_for.assert_called_once_with("System Manager")
		self.site.get_list.assert_not_called()
		self.transport.request.assert_not_called()

	def test_unreachable_receiver_keeps_checkpoint(self):
		self.rows = [event("b")]
		self.send()
		first_digest = self.transport.request.call_args.kwargs["json"]["digest"]
		later = dict(event("a"), creation="2026-01-01 12:00:01.000001")
		self.rows.append(later)
		self.transport.request.side_effect = ConnectionError
		self.assertEqual(self.send(), {"delivered": 0, "failed": True})
		self.transport.request.side_effect = None
		self.assertEqual(self.send()["delivered"], 1)
		self.assertEqual(
			self.transport.request.call_args.kwargs["json"],
			chained_event(later, sequence=2, previous_digest=first_digest),
		)
