# SPDX-License-Identifier: MIT
"""CC-83: a form save writes only the fields that the server lists as writable.

The tests call `platform_core.api.collection.save_record`, the product entry point. The real
`save_record`, `record_edit.check_writable` and `version_check.update_with_version` code runs.
Only the Frappe services (session, database row, permission engine) are test doubles, so no site
is needed. The modules load the same way as in the CC-34 tests.

Each example has its own invented DocType, member and record. The examples share no data.
CC-83-A changes an allowed description field. CC-83-B sends the same allowed description field
together with a masked field. The member may write that level, but cannot unmask the field, so
the masked field is additionally protected. The whole save is refused and nothing changes.
"""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_cc_34 import collection_api, record_edit, version_check


class Field(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class TrialMeta:
	"""The parts of a Frappe Meta that the save reads.

	`get_masked_fields` answers like Frappe 16 `Meta.get_masked_fields`: a field with `mask`
	whose level the member cannot unmask.
	"""

	def __init__(self, doctype: str, fields: list[Field], unmask_levels: set[int]):
		self.name = doctype
		self.istable = 0
		self.fields = fields
		self.unmask_levels = unmask_levels

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return [
			field for field in self.fields if field.get("mask") and field.permlevel not in self.unmask_levels
		]


class TrialRecord:
	"""One database row. The clock moves forward on every save, as Frappe's `modified` does."""

	def __init__(self, doctype: str, name: str, values: dict):
		self.doctype = doctype
		self.name = name
		self.values = dict(values)
		self.modified = datetime(2026, 12, 25, 10, 0, 0, 250000)
		self.saves = 0

	def version(self) -> str:
		return str(self.modified)


class TrialDoc:
	def __init__(self, row: TrialRecord):
		self._row = row
		self.doctype = row.doctype
		self.name = row.name
		self.modified = row.modified
		self.__dict__.update(row.values)

	def check_permission(self, permission_type):
		if permission_type != "write":
			raise AssertionError(permission_type)

	def update(self, values: dict):
		self.__dict__.update(values)

	def save(self):
		self._row.values.update({key: getattr(self, key) for key in self._row.values})
		self._row.modified = self._row.modified + timedelta(seconds=3)
		self._row.saves += 1
		self.modified = self._row.modified


class Trial:
	"""One isolated trial: its own DocType, member, record and write permissions."""

	def __init__(self, meta: TrialMeta, user: str, row: TrialRecord, level_fields: list[str]):
		self.meta = meta
		self.user = user
		self.row = row
		self.level_fields = level_fields

	def save(self, values: dict) -> dict:
		meta, row = self.meta, self.row

		def throw(message, exception=None):
			raise (exception or Exception)(message)

		def get_doc(doctype, name, for_update=False):
			if (doctype, name, for_update) != (meta.name, row.name, True):
				raise AssertionError((doctype, name, for_update))
			return TrialDoc(row)

		def permitted(doctype, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			# Frappe lists fields by permission level only. A masked field is on this list.
			if (doctype, user, permission_type) != (meta.name, self.user, "write"):
				raise AssertionError((doctype, user, permission_type))
			return ["name", "owner", "modified", *self.level_fields]

		fake_frappe = SimpleNamespace(
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(response={}),
			form_dict={"doctype": meta.name, "name": row.name, "version": row.version(), "values": values},
			get_meta=lambda doctype: meta,
			get_doc=get_doc,
			has_permission=lambda kind, action, doc, user: (
				kind == "User" and action == "read" and doc == user
			),
			_=lambda text, context=None: text,
			throw=throw,
			clear_messages=lambda: None,
			PermissionError=PermissionError,
		)
		with (
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(record_edit, "frappe", fake_frappe),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(version_check, "frappe", fake_frappe),
			patch.object(version_check, "_", fake_frappe._),
		):
			return collection_api.save_record()


def allowed_description_trial() -> Trial:
	"""CC-83-A sample data: an allowed description field and nothing else to protect."""
	meta = TrialMeta(
		"CC83 A Note",
		[
			Field(fieldname="subject", fieldtype="Data", permlevel=0, read_only=0),
			Field(fieldname="description", fieldtype="Small Text", permlevel=0, read_only=0),
		],
		unmask_levels=set(),
	)
	row = TrialRecord("CC83 A Note", "CC83-A-0001", {"subject": "Trial A", "description": "Old text A"})
	return Trial(meta, "cc83-a-member@example.test", row, ["subject", "description"])


def protected_field_trial() -> Trial:
	"""CC-83-B sample data: an allowed description field and an additionally protected field."""
	meta = TrialMeta(
		"CC83 B Contact",
		[
			Field(fieldname="description", fieldtype="Small Text", permlevel=0, read_only=0),
			Field(fieldname="contact_phone", fieldtype="Data", permlevel=0, read_only=0, mask=1),
		],
		unmask_levels=set(),
	)
	row = TrialRecord(
		"CC83 B Contact", "CC83-B-0002", {"description": "Old text B", "contact_phone": "+90 500 000 00 02"}
	)
	return Trial(meta, "cc83-b-member@example.test", row, ["description", "contact_phone"])


class TestCC83(unittest.TestCase):
	def test_cc_83_a_allowed_description_field_text_is_updated(self):
		"""CC-83-A: the member saves new text in the allowed description field."""
		trial = allowed_description_trial()

		saved = trial.save({"description": "New text A"})

		self.assertEqual(trial.row.values, {"subject": "Trial A", "description": "New text A"})
		self.assertEqual(saved, {"name": "CC83-A-0001", "version": trial.row.version()})
		self.assertEqual(trial.row.saves, 1)

	def test_cc_83_b_additionally_protected_field_blocks_the_whole_save(self):
		"""CC-83-B: an allowed key and an additionally protected key arrive together. Nothing changes."""
		trial = protected_field_trial()
		before = dict(trial.row.values)
		version = trial.row.version()

		with self.assertRaises(PermissionError):
			trial.save({"description": "New text B", "contact_phone": "+90 500 000 00 99"})

		self.assertEqual(trial.row.values, before)
		self.assertEqual(trial.row.version(), version)
		self.assertEqual(trial.row.saves, 0)

	def test_cc_83_b_member_who_may_unmask_saves_the_field(self):
		"""The same request saves when the member may unmask the field's level."""
		trial = protected_field_trial()
		trial.meta.unmask_levels = {0}

		trial.save({"description": "New text B", "contact_phone": "+90 500 000 00 99"})

		self.assertEqual(
			trial.row.values, {"description": "New text B", "contact_phone": "+90 500 000 00 99"}
		)
		self.assertEqual(trial.row.saves, 1)


if __name__ == "__main__":
	unittest.main()
