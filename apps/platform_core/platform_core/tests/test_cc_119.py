# SPDX-License-Identifier: MIT
"""CC-119: check the write permission again when the user approves a change.

Expected behaviour comes from task CC-119:

- The write permission is queried at the moment of approval.
- The normal record validation runs. The approval flow never skips it.
- CC-119-A ("approval by an authorized member"): only the approved field is updated.
- CC-119-B ("permission removed before approval"): the suggestion is not applied to the record.
- Out of scope guardrails: raw values are never logged, and a model suggestion alone never
  changes a record.

Each case builds its own cc-119 sandbox: its own site, DocType, stored record, user and grants.
The tests call the product entry points `platform_core.ai.fields.offer_field_changes` and
`platform_core.ai.fields.decide_field_changes`. The product keeps its real record writer. When
Frappe is not installed, a small stand-in module supplies only the framework boundary. The
stand-in `save` runs the DocType validation but, unlike Frappe, does not check permissions, so a
write that reaches it proves the product itself did not refuse the change.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from types import SimpleNamespace as Obj
from unittest.mock import patch

TICKET = "CC119 Ticket"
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

ORIGINAL = {"subject": "Printer fault", "status": "Open", "hours": 2}
SUGGESTIONS = {"subject": "Printer paper jam", "status": "Closed"}


class _ValidationError(Exception):
	pass


class _Meta:
	def __init__(self):
		self.name = TICKET
		self.istable = False
		self.module = "CC119 Arena"
		self.custom = True
		self.fields = [
			Obj(fieldname="subject", fieldtype="Data", options="", read_only=0, hidden=0, permlevel=0),
			Obj(
				fieldname="status",
				fieldtype="Select",
				options="Open\nClosed",
				read_only=0,
				hidden=0,
				permlevel=0,
			),
			Obj(fieldname="hours", fieldtype="Int", options="", read_only=0, hidden=0, permlevel=0),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return []


class _Record(Obj):
	def get(self, key):
		return getattr(self, key, None)

	def update(self, changes):
		for key, change in changes.items():
			setattr(self, key, change)


class _Sandbox:
	"""One cc-119 site with its own stored record, user, grants and validation."""

	def __init__(self, user):
		self.user = user
		self.meta = _Meta()
		self.grants = {"read", "write"}
		self.revoke_on_lock = False
		self.read_only_on_lock = None
		self.validation_error = None
		self.stored = dict(ORIGINAL, modified="2026-12-25 10:00:00.000000")
		self.name = f"{user}-ticket"
		self.doc = self._record()
		self.permission_checks = []
		self.saves = []
		# CC-129 writes one audit row per decided field. The rows are kept here, apart from the record.
		self.audited = []
		self.frappe = Obj(
			session=Obj(user=user),
			conf={},
			get_meta=lambda doctype: self.meta,
			get_doc=self._get_doc,
			get_hooks=lambda hook: [],
			has_permission=self._has_permission,
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
		)

	def _record(self):
		record = _Record(doctype=TICKET, name=self.name, **self.stored)
		record.save = lambda *args, **kwargs: self._save(record, args, kwargs)
		return record

	def _has_permission(self, doctype, ptype="read", doc=None, **kwargs):
		self.permission_checks.append((ptype, doc))
		return doctype == TICKET and getattr(doc, "name", None) == self.name and ptype in self.grants

	def _get_doc(self, doctype, name, for_update=False):
		if self.revoke_on_lock:
			self.grants.discard("write")
		if self.read_only_on_lock:
			self.make_read_only(self.read_only_on_lock)
		return self._record()

	def _save(self, record, args, kwargs):
		self.saves.append(kwargs)
		if self.validation_error:
			raise _ValidationError(self.validation_error)
		self.stored.update({key: getattr(record, key) for key in ORIGINAL})
		self.stored["modified"] = record.modified = "2026-12-25 10:05:00.000000"

	def _audit(self, entry):
		self.audited.append(entry)
		return f"cc119-log-{len(self.audited)}"

	def _run(self, call):
		with ExitStack() as stack:
			stack.enter_context(patch.object(fields, "frappe", self.frappe))
			stack.enter_context(patch.dict(sys.modules, {"frappe": self.frappe}))
			stack.enter_context(patch.object(fields, "_", _translate))
			stack.enter_context(patch.object(fields, "record_field_decision", self._audit))
			stack.enter_context(unittest.TestCase().assertNoLogs(level="DEBUG"))
			return call()

	def offer(self):
		return self._run(lambda: fields.offer_field_changes(self.doc, dict(SUGGESTIONS)))

	def decide(self, offer, accepted=(), rejected=()):
		return self._run(
			lambda: fields.decide_field_changes(self.doc, offer, accepted=accepted, rejected=rejected)
		)

	def make_read_only(self, fieldname):
		self.meta.get_field(fieldname).read_only = 1

	def stored_values(self):
		return {key: self.stored[key] for key in ORIGINAL}


class CC119AuthorizedApprovalTest(unittest.TestCase):
	"""CC-119-A runs in its own sandbox."""

	def setUp(self):
		self.sandbox = _Sandbox("cc119a.yetkili@example.test")

	def test_cc_119_a_authorized_member_approval_updates_only_approved_field(self):
		offer = self.sandbox.offer()
		self.assertEqual(self.sandbox.stored_values(), ORIGINAL)
		self.sandbox.permission_checks.clear()

		decision = self.sandbox.decide(offer, accepted=["status"])

		self.assertEqual(self.sandbox.stored_values(), dict(ORIGINAL, status="Closed"))
		self.assertEqual(
			{change["field"]: change["status"] for change in decision["changes"]},
			{"subject": "pending", "status": "accepted"},
		)
		write_checks = [doc for ptype, doc in self.sandbox.permission_checks if ptype == "write"]
		self.assertIn(self.sandbox.doc, write_checks)
		locked = [doc for doc in write_checks if doc is not self.sandbox.doc]
		self.assertEqual(len(locked), 1, "write permission must be queried on the locked record")
		self.assertEqual(self.sandbox.saves, [{}], "normal save without ignore flags")

	def test_cc_119_a_normal_record_validation_stops_the_approval(self):
		offer = self.sandbox.offer()
		self.sandbox.validation_error = "Status cannot be closed yet."

		with self.assertRaises(_ValidationError):
			self.sandbox.decide(offer, accepted=["status"])

		self.assertEqual(self.sandbox.saves, [{}])
		self.assertEqual(self.sandbox.stored_values(), ORIGINAL)


class CC119PermissionRemovedTest(unittest.TestCase):
	"""CC-119-B runs in its own sandbox, apart from CC-119-A."""

	def setUp(self):
		self.sandbox = _Sandbox("cc119b.eskiyetkili@example.test")

	def test_cc_119_b_permission_removed_before_approval_is_not_applied(self):
		offer = self.sandbox.offer()
		self.sandbox.grants.discard("write")

		with self.assertRaises(fields.ToolDenied) as raised:
			self.sandbox.decide(offer, accepted=["subject", "status"])

		self.assertEqual(raised.exception.code, "permission")
		self.assertEqual(self.sandbox.saves, [])
		self.assertEqual(self.sandbox.stored_values(), ORIGINAL)

	def test_cc_119_b_permission_removed_while_waiting_for_lock_is_not_applied(self):
		offer = self.sandbox.offer()
		self.sandbox.revoke_on_lock = True

		with self.assertRaises(fields.ToolDenied) as raised:
			self.sandbox.decide(offer, accepted=["status"])

		self.assertEqual(raised.exception.code, "permission")
		self.assertEqual(self.sandbox.saves, [])
		self.assertEqual(self.sandbox.stored_values(), ORIGINAL)


class CCP479ReadOnlyDuringApprovalTest(unittest.TestCase):
	"""CC-P479 (AI-04): a field that turns read-only after the suggestion is never written.

	Each case uses its own ai_04 sandbox with made-up data.
	"""

	def setUp(self):
		self.sandbox = _Sandbox("ai04.onayci@example.test")

	def _assert_refused(self, raised):
		self.assertEqual(raised.exception.code, "field_not_permitted")
		self.assertEqual(self.sandbox.saves, [])
		self.assertEqual(self.sandbox.stored_values(), ORIGINAL)

	def test_cc_p479_read_only_field_at_start_gets_no_suggestion(self):
		self.sandbox.make_read_only("status")

		with self.assertRaises(fields.ToolDenied) as raised:
			self.sandbox.offer()

		self._assert_refused(raised)

	def test_cc_p479_field_read_only_after_suggestion_is_not_applied(self):
		offer = self.sandbox.offer()
		self.sandbox.make_read_only("status")

		with self.assertRaises(fields.ToolDenied) as raised:
			self.sandbox.decide(offer, accepted=["subject", "status"])

		self._assert_refused(raised)

	def test_cc_p479_field_read_only_while_waiting_for_lock_is_not_applied(self):
		offer = self.sandbox.offer()
		self.sandbox.read_only_on_lock = "status"

		with self.assertRaises(fields.ToolDenied) as raised:
			self.sandbox.decide(offer, accepted=["subject", "status"])

		self._assert_refused(raised)

	def test_cc_p479_permitted_suggestion_is_saved_only_after_human_approval(self):
		offer = self.sandbox.offer()
		self.assertEqual(self.sandbox.saves, [])
		self.assertEqual(self.sandbox.stored_values(), ORIGINAL)

		self.sandbox.decide(offer, accepted=["subject"])

		self.assertEqual(self.sandbox.saves, [{}])
		self.assertEqual(self.sandbox.stored_values(), dict(ORIGINAL, subject="Printer paper jam"))


if __name__ == "__main__":
	unittest.main()
