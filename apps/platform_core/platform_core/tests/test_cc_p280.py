# SPDX-License-Identifier: MIT
"""Read the same site-local event in separate member sessions."""

import csv
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.audit_history import AuditEvent, append_audit_event

PACKAGE = Path(__file__).resolve().parents[1]
REQUEST = "PLT Reseller Customer Request"
RECORD = "İş-Çığ-007"


class ActivityFeedTest(unittest.TestCase):
	def setUp(self):
		self.rows = []
		self.target = Mock(status="Pending")
		self.target.name = RECORD
		self.site = ModuleType("frappe")
		self.site.local = SimpleNamespace(site="cc-p280", session=SimpleNamespace(user="writer"))
		self.site.session = self.site.local.session
		self.site.db = SimpleNamespace(exists=lambda doctype, name: doctype == REQUEST)
		self.site.ValidationError = ValueError
		self.site.get_roles = lambda: ["Platform Operator"]
		self.site.get_doc = self.get_doc
		self.site.whitelist = lambda **options: lambda fn: fn
		self.site.get_all = self.get_all
		self.site._ = self.translate

	def get_doc(self, *args, **fields):
		if args:
			self.assertEqual(args, (REQUEST, RECORD))
			return self.target
		return SimpleNamespace(db_insert=lambda: self.rows.append(fields))

	def get_all(self, doctype, *, filters, **kwargs):
		self.assertEqual(doctype, "PLT Activity Event")
		self.assertEqual(filters, {"reference_doctype": REQUEST, "reference_name": RECORD})
		self.assertEqual(kwargs["page_length"], 100)
		return [row for row in self.rows if row["doctype"] == doctype][kwargs["start"] :][:100]

	def translate(self, source, *, context):
		with (PACKAGE / "translations" / f"{self.site.local.lang}.csv").open() as stream:
			return next((tr for en, tr, ctx in csv.reader(stream) if (en, ctx) == (source, context)), source)

	def read(self, language, start=0):
		self.site.local.lang = language
		self.site.local.session.user = f"reader-{language}"
		with patch.dict(sys.modules, {"frappe": self.site}):
			from platform_core import activity_feed as activity

			with patch.object(activity, "frappe", self.site):
				return activity.list_events(REQUEST, RECORD, start)

	def write(self, code="record.approved"):
		event = AuditEvent.activity(code, REQUEST, RECORD)
		append_audit_event(event, runtime=self.site)

	def test_same_approval_in_two_sessions(self):
		frappe_utils = SimpleNamespace(now_datetime=datetime.now, validate_email_address=Mock())
		with patch.dict(sys.modules, {"frappe": self.site, "frappe.utils": frappe_utils}):
			from platform_core.reseller import customers

			with patch.object(customers, "frappe", self.site):
				customers.approve_customer_request(RECORD)
		self.target.save.assert_called_once()
		self.assertEqual(self.read("tr")[0]["message"], f"{RECORD} kaydı onaylandı.")  # noqa: RUF001 - Turkish dotless i
		self.assertEqual(self.read("de")[0]["message"], f"Datensatz {RECORD} wurde genehmigt.")
		self.assertEqual(len(self.rows), 2)
		row = self.rows[1]
		self.assertEqual(row["event_code"], "record.approved")
		self.assertEqual(json.loads(row["parameters"]), [RECORD])
		self.assertNotIn("subject", row)

	def test_missing_german_translation_returns_english(self):
		self.write("record.link_created")
		self.assertEqual(self.read("de")[0]["message"], f"Link {RECORD} was created.")

	def test_translation_reorders_parameters_without_formatting_the_number(self):
		event = AuditEvent.activity("record.approval_step", REQUEST, RECORD, approval_step=1234)
		append_audit_event(event, runtime=self.site)
		self.assertEqual(json.loads(self.rows[1]["parameters"]), [RECORD, 1234])
		self.assertEqual(self.read("tr")[0]["message"], f"{RECORD} kaydının 1234. onay adımı tamamlandı.")  # noqa: RUF001 - Turkish dotless i

	def test_next_page_starts_after_the_requested_offset(self):
		self.write()
		self.assertEqual(self.read("de", start=1), [])

	def test_denied_record_never_queries_feed(self):
		self.write()
		self.target.check_permission.side_effect = PermissionError
		self.site.get_all = Mock()
		with self.assertRaises(PermissionError):
			self.read("tr")
		self.site.get_all.assert_not_called()
