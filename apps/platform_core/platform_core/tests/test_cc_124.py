# SPDX-License-Identifier: MIT
"""CC-124: offer selective approval for changes to several fields.

Expected behaviour comes from task CC-124:

- The changes are kept apart by field id. Only the selected change goes to the record.
- CC-124-A ("accept one of three suggestions"): one field changes and two stay pending.
- CC-124-B ("reject all"): no record update request is made.
- Out of scope guardrails: raw values are never logged, and a model suggestion alone never
  changes a record.

Each case builds its own cc-124 sandbox: its own site, DocType, record, user and writer. The tests
call the product entry points `platform_core.ai.fields.offer_field_changes` and
`platform_core.ai.fields.decide_field_changes`. When Frappe is not installed, a small stand-in
module supplies only the framework boundary. The product keeps its real record writer. The
order DocType lives only here.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from types import SimpleNamespace as Obj
from unittest.mock import patch

ORDER = "CC124 Order"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _translate(text, *args, **kwargs):
	return text


def _load_fields():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.ai.fields")
	stand_in = types.ModuleType("frappe")
	stand_in._ = _translate
	with patch.dict(sys.modules, {"frappe": stand_in}):
		return importlib.import_module("platform_core.ai.fields")


fields = _load_fields()

SUGGESTIONS = {"title": "Yıllık bakım siparişi", "priority": "Yüksek", "quantity": 12}


class _Meta:
	def __init__(self):
		self.name = ORDER
		self.istable = False
		self.module = "CC124 Arena"
		self.custom = True
		self.fields = [
			Obj(fieldname="title", fieldtype="Data", options="", read_only=0, hidden=0, permlevel=0),
			Obj(
				fieldname="priority",
				fieldtype="Select",
				options="Düşük\nYüksek",
				read_only=0,
				hidden=0,
				permlevel=0,
			),
			Obj(fieldname="quantity", fieldtype="Int", options="", read_only=0, hidden=0, permlevel=0),
			Obj(fieldname="notes", fieldtype="Small Text", options="", read_only=1, hidden=0, permlevel=0),
			Obj(
				fieldname="lines", fieldtype="Table", options="CC124 Line", read_only=0, hidden=0, permlevel=0
			),
		]
		self.writable = {"title", "priority", "quantity", "notes", "lines"}

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		if permission_type == "write":
			return list(self.writable)
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return []


class _Doc(Obj):
	def get(self, key):
		return getattr(self, key, None)

	def update(self, changes):
		for key, change in changes.items():
			setattr(self, key, change)


class _Sandbox:
	"""One cc-124 site with its own record, user, permissions and record store."""

	def __init__(self, user):
		self.user = user
		self.meta = _Meta()
		self.doc = _Doc(
			doctype=ORDER,
			name=f"{user}-order",
			title="Bakım",
			priority="Düşük",
			quantity=3,
			notes="",
			lines=[],
			modified="2026-12-25 09:00:00.000000",
		)
		self.saved = []
		self.loaded = []
		# CC-129 writes one audit row per decided field. The rows are kept here, apart from the record.
		self.audited = []
		self.doc.save = self._save
		self.frappe = Obj(
			session=Obj(user=user),
			conf={},
			get_meta=lambda doctype: self.meta,
			get_doc=self._get_doc,
			get_hooks=lambda hook: [],
			has_permission=lambda doctype, ptype="read", doc=None, **kwargs: doc is self.doc,
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
		)

	def _get_doc(self, doctype, name, for_update=False):
		self.loaded.append((doctype, name, for_update))
		return self.doc

	def _save(self, *args, **kwargs):
		self.saved.append({key: getattr(self.doc, key) for key in SUGGESTIONS})
		self.doc.modified = "2026-12-25 09:05:00.000000"

	def _audit(self, entry):
		self.audited.append(entry)
		return f"cc124-log-{len(self.audited)}"

	def _run(self, call):
		with ExitStack() as stack:
			stack.enter_context(patch.object(fields, "frappe", self.frappe))
			stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe}))
			stack.enter_context(patch.object(fields, "_", _translate))
			stack.enter_context(patch.object(fields, "record_field_decision", self._audit))
			stack.enter_context(unittest.TestCase().assertNoLogs(level="DEBUG"))
			return call()

	def offer(self, suggestions=None):
		return self._run(lambda: fields.offer_field_changes(self.doc, dict(suggestions or SUGGESTIONS)))

	def decide(self, offer, accepted=(), rejected=()):
		return self._run(
			lambda: fields.decide_field_changes(self.doc, offer, accepted=accepted, rejected=rejected)
		)


def _statuses(decision):
	return {change["field"]: change["status"] for change in decision["changes"]}


class CC124AcceptOneOfThreeTest(unittest.TestCase):
	"""CC-124-A runs in its own sandbox."""

	def setUp(self):
		self.sandbox = _Sandbox("cc124a.onayci@example.test")

	def test_cc_124_a_accept_one_of_three_changes_one_field(self):
		offer = self.sandbox.offer()
		self.assertEqual([change["field"] for change in offer["changes"]], ["title", "priority", "quantity"])
		self.assertEqual(set(_statuses(offer).values()), {"pending"})
		self.assertEqual(self.sandbox.saved, [])

		decision = self.sandbox.decide(offer, accepted=["priority"])

		self.assertEqual(
			_statuses(decision), {"title": "pending", "priority": "accepted", "quantity": "pending"}
		)
		self.assertEqual(self.sandbox.saved, [{"title": "Bakım", "priority": "Yüksek", "quantity": 3}])
		self.assertEqual(self.sandbox.loaded, [(ORDER, self.sandbox.doc.name, True)])
		self.assertEqual(decision["version"], "2026-12-25 09:05:00.000000")

	def test_cc_124_a_pending_changes_can_be_decided_later(self):
		first = self.sandbox.decide(self.sandbox.offer(), accepted=["priority"])
		pending = {
			"version": first["version"],
			"changes": [c for c in first["changes"] if c["status"] == "pending"],
		}

		second = self.sandbox.decide(pending, accepted=["quantity"], rejected=["title"])

		self.assertEqual(_statuses(second), {"title": "rejected", "quantity": "accepted"})
		self.assertEqual(self.sandbox.doc.title, "Bakım")
		self.assertEqual(self.sandbox.doc.quantity, 12)

	def test_cc_124_a_offer_alone_does_not_change_the_record(self):
		self.sandbox.offer()
		self.assertEqual(
			(self.sandbox.doc.title, self.sandbox.doc.priority, self.sandbox.doc.quantity),
			("Bakım", "Düşük", 3),
		)
		self.assertEqual(self.sandbox.loaded, [])

	def test_cc_124_a_unknown_or_tampered_field_is_refused(self):
		offer = self.sandbox.offer()
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, accepted=["notes"])
		tampered = {
			"version": offer["version"],
			"changes": offer["changes"] + [{"field": "notes", "proposed": "x", "status": "pending"}],
		}
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(tampered, accepted=["notes"])
		duplicate = {"version": offer["version"], "changes": offer["changes"] + [offer["changes"][0]]}
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(duplicate, accepted=["title"])
		self.assertEqual(self.sandbox.saved, [])

	def test_cc_124_a_closed_fields_are_not_offered(self):
		for closed in ({"notes": "yeni"}, {"lines": []}, {"missing": "x"}):
			with self.subTest(closed=closed), self.assertRaises(fields.ToolDenied):
				self.sandbox.offer(closed)
		self.sandbox.meta.writable = {"title"}
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.offer()

	def test_cc_124_a_same_field_cannot_be_accepted_and_rejected(self):
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(self.sandbox.offer(), accepted=["title"], rejected=["title"])
		self.assertEqual(self.sandbox.saved, [])

	def test_cc_124_a_changed_record_is_refused(self):
		offer = self.sandbox.offer()
		self.sandbox.doc.modified = "2026-12-25 09:01:00.000000"
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, accepted=["priority"])
		self.assertEqual(self.sandbox.saved, [])

	def test_cc_124_a_lost_write_permission_blocks_the_save(self):
		offer = self.sandbox.offer()
		self.sandbox.meta.writable = {"title"}
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, accepted=["priority"])
		self.assertEqual(self.sandbox.saved, [])


class CC124RejectAllTest(unittest.TestCase):
	"""CC-124-B runs in its own sandbox, apart from CC-124-A."""

	def setUp(self):
		self.sandbox = _Sandbox("cc124b.onayci@example.test")

	def test_cc_124_b_reject_all_makes_no_update_request(self):
		offer = self.sandbox.offer()

		decision = self.sandbox.decide(offer, rejected=["title", "priority", "quantity"])

		self.assertEqual(set(_statuses(decision).values()), {"rejected"})
		self.assertEqual(self.sandbox.saved, [])
		self.assertEqual(self.sandbox.loaded, [])
		self.assertEqual(decision["version"], offer["version"])
		self.assertEqual(
			(self.sandbox.doc.title, self.sandbox.doc.priority, self.sandbox.doc.quantity),
			("Bakım", "Düşük", 3),
		)

	def test_cc_124_b_guest_is_refused(self):
		offer = self.sandbox.offer()
		self.sandbox.frappe.session.user = "Guest"
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.decide(offer, rejected=["title"])
		self.assertEqual(self.sandbox.loaded, [])


if __name__ == "__main__":
	unittest.main()
