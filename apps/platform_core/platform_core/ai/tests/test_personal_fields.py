"""G-90: the AI tools mask personal fields by their class in the shared dictionary.

The tests need no Frappe site. When Frappe is not installed, a small stand-in module
supplies only what the imported modules read at import time.
"""

import importlib.util
import json
import sys
import types
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
if not REAL_FRAPPE:
	stand_in = types.ModuleType("frappe")
	stand_in.conf = {}
	stand_in.PermissionError = PermissionError
	stand_in._ = lambda text, context=None: text
	sys.modules["frappe"] = stand_in

import frappe

from platform_core.ai import fields
from platform_core.ai.errors import ToolDenied

REDACTED = "[REDACTED]"


class Field(SimpleNamespace):
	def __init__(self, fieldname, fieldtype="Data", options=None, permlevel=0):
		super().__init__(fieldname=fieldname, fieldtype=fieldtype, options=options, permlevel=permlevel)


class Meta:
	"""The parts of a Frappe Meta that the field rules read. Every field is readable."""

	def __init__(self, name, field_list, istable=False):
		self.name = name
		self.istable = istable
		self.fields = field_list

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return [field.fieldname for field in self.fields if field.fieldtype not in ("Table",)]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return [field for field in self.fields if field.fieldtype == "Table"]


CHILD = Meta(
	"Test Bank Row",
	[Field("bank_name"), Field("iban")],
	istable=True,
)
PARENT = Meta(
	"Test Customer",
	[
		Field("title"),
		Field("tax_id"),
		Field("email_id", options="Email"),
		Field("mobile_no", options="Phone"),
		Field("amount", fieldtype="Currency"),
		Field("banks", fieldtype="Table", options=CHILD.name),
	],
)


def child_meta(doctype):
	return {CHILD.name: CHILD}[doctype]


class TestToolFieldMasking(unittest.TestCase):
	"""An AI tool returns a personal field only as a masked value (G-90, field class)."""

	def setUp(self):
		# The denial text is translated. Without a site, keep the English text.
		translation = patch.object(fields, "_", lambda text, context=None: text)
		translation.start()
		self.addCleanup(translation.stop)

	def test_document_masks_personal_fields_and_keeps_the_rest(self):
		record = {
			"name": "CUST-1",
			"title": "Ornek",
			"tax_id": "4840847211",
			"email_id": "ayse.yilmaz@example.com",
			"mobile_no": "0532 000 00 02",
			"amount": 10,
			"banks": [{"name": "row-1", "bank_name": "Banka", "iban": "TR330006100519786457841326"}],
		}
		with patch.object(frappe, "get_meta", child_meta, create=True):
			cleaned = fields.clean(record, PARENT)
		self.assertEqual(cleaned["title"], "Ornek")
		self.assertEqual(cleaned["amount"], 10)
		self.assertEqual(cleaned["tax_id"], REDACTED)
		self.assertEqual(cleaned["email_id"], REDACTED)
		self.assertEqual(cleaned["mobile_no"], REDACTED)
		self.assertEqual(cleaned["banks"][0]["bank_name"], "Banka")
		self.assertEqual(cleaned["banks"][0]["iban"], REDACTED)

	def test_record_strings_mask_identifiers_without_losing_other_text(self):
		email = "owner@example.test"
		row = {"owner": email, "modified_by": email, "title": f"Contact {email}"}
		expected = {"owner": REDACTED, "modified_by": REDACTED, "title": f"Contact {REDACTED}"}
		self.assertEqual(fields.clean(row, PARENT), expected)
		self.assertEqual(fields.mask_row(row, PARENT), expected)
		with patch.object(frappe, "get_meta", child_meta, create=True):
			child = fields.clean({"banks": [{"owner": email, "parent": email}]}, PARENT)
		self.assertEqual(child["banks"], [{"owner": REDACTED, "parent": REDACTED}])

	def test_nested_personal_keys_and_identifier_keys(self):
		meta = Meta("Test Record", [Field("details", "JSON")])
		details = {"passport_number": "sample-passport", "unlisted@example.test": "sample", "count": 3}
		for clean_row in (fields.clean, fields.mask_row):
			with self.subTest(clean_row=clean_row.__name__):
				cleaned_details = clean_row({"details": [details]}, meta)["details"][0]
				self.assertEqual(cleaned_details["passport_number"], REDACTED)
				self.assertNotIn("unlisted@example.test", cleaned_details)
				self.assertEqual(cleaned_details["count"], 3)

	def test_nested_field_classes_in_tool_responses(self):
		for fieldname in (
			"tckn", "tc_kimlik_no", "identity_number", "national_id", "tax_id", "vkn",
			"passport_number", "iban", "bank_account_no", "card_number", "salary", "gross_pay", "net_pay",
		):
			meta = Meta("Sample", [Field(fieldname), Field("details", "JSON")])
			for sample in ("sample", 17, 17.5):
				personal = {fieldname: sample}
				masked = {fieldname: REDACTED}
				nested = {**personal, "api_secret": "private", "count": 23}
				safe = {**masked, "count": 23}
				for record, expected in (
					(personal, masked),
					({"details": nested}, {"details": safe}),
					({"details": [nested]}, {"details": [safe]}),
					({"details": json.dumps(nested)}, {"details": json.dumps(safe)}),
				):
					for clean_row in (fields.clean, fields.mask_row):
						with self.subTest(record=record, cleaner=clean_row.__name__):
							self.assertEqual(clean_row(record, meta), expected)

	def test_json_number_checked_before_float_rounding(self):
		meta = Meta("Sample", [Field("details", "JSON")])
		for clean_row in (fields.clean, fields.mask_row):
			record = {"details": '[1234567890123456785.0, 17.5]'}
			decoded = json.loads(clean_row(record, meta)["details"])
			self.assertEqual(decoded, [REDACTED, 17.5])

	def test_json_field_keeps_exact_decimal_measurement(self):
		meta = Meta("Sample", [Field("details", "JSON")])
		record = {"details": '{"measurement": 0.10000000000000001, "salary": 42}'}
		for clean_row in (fields.clean, fields.mask_row):
			result = json.loads(clean_row(record, meta)["details"], parse_float=Decimal)
			self.assertEqual(result, {"measurement": Decimal("0.10000000000000001"), "salary": REDACTED})

	def test_serialized_containers_nested_inside_json(self):
		meta = Meta("Sample", [Field("details", "JSON"), Field("title")])
		embedded = json.dumps([{"passport_number": "sample", "api_secret": "hidden", "count": 2}])
		plain_text = "[Draft] Example"
		for clean_row in (fields.clean, fields.mask_row):
			record = {
				"details": {"payload": embedded, "broken": '{"a":', "label": "Sample"},
				"title": plain_text,
			}
			masked = clean_row(record, meta)
			self.assertEqual(
				json.loads(masked["details"]["payload"]), [{"passport_number": REDACTED, "count": 2}]
			)
			self.assertEqual(masked["details"]["broken"], REDACTED)
			self.assertEqual(masked["details"]["label"], "Sample")
			self.assertEqual(masked["title"], plain_text)

	def test_serialized_records_in_readable_text_columns(self):
		for fieldtype in ("Data", "Text", "Long Text"):
			meta = Meta("Sample", [Field("notes", fieldtype)])
			for clean_row in (fields.clean, fields.mask_row):
				for submitted_notes in ({"salary": 17}, [{"salary": 17}]):
					with self.subTest(fieldtype=fieldtype, cleaner=clean_row.__name__, submitted_notes=submitted_notes):
						cleaned_row = clean_row({"notes": json.dumps(submitted_notes)}, meta)
						expected = {"salary": REDACTED}
						expected_notes = [expected] if isinstance(submitted_notes, list) else expected
						self.assertEqual(json.loads(cleaned_row["notes"]), expected_notes)
				self.assertEqual(clean_row({"notes": "[Draft] Example"}, meta)["notes"], "[Draft] Example")

	def test_child_row_keeps_its_field_types(self):
		child = Meta(CHILD.name, [Field("payload", "JSON"), Field("title")], istable=True)
		record = {"banks": [{"payload": '{"salary": 17}', "title": "[Draft] Example"}]}
		with patch.object(frappe, "get_meta", return_value=child, create=True):
			cleaned = fields.clean(record, PARENT)["banks"][0]
		self.assertEqual(json.loads(cleaned["payload"]), {"salary": REDACTED})
		self.assertEqual(cleaned["title"], "[Draft] Example")

	def test_malformed_json_fails_closed(self):
		meta = Meta("Sample", [Field("details", "JSON")])
		for clean_row in (fields.clean, fields.mask_row):
			for malformed in ('{"passport_number": "sample"', "unparseable"):
				self.assertEqual(clean_row({"details": malformed}, meta)["details"], REDACTED)

	def test_numeric_identifiers_and_ordinary_numbers(self):
		identifiers = (4840847211, 12345678901, 4111111111111111, 1234567890.0, Decimal("4.84084721E+9"))
		for clean_row in (fields.clean, fields.mask_row):
			for identifier in identifiers:
				with self.subTest(clean_row=clean_row.__name__, identifier=identifier):
					row = {"amount": identifier, "title": [identifier, 23, 4.25, True]}
					masked_row = clean_row(row, PARENT)
					self.assertEqual(masked_row["amount"], REDACTED)
					self.assertEqual(masked_row["title"], [REDACTED, 23, 4.25, True])
					self.assertIs(type(masked_row["title"][1]), int)
					self.assertIs(type(masked_row["title"][2]), float)
					self.assertIs(masked_row["title"][-1], True)

	def test_only_readable_fields_reach_the_model(self):
		meta = Meta("Test Record", [Field("passport_number"), Field("private_note", permlevel=1)])
		record = {
			"name": "SAMPLE-1",
			"passport_number": "sample-passport",
			"private_note": "sample restricted text",
			"extra_note": "sample unmapped text",
		}
		with patch.object(meta, "get_permitted_fieldnames", return_value=["passport_number"]):
			self.assertEqual(fields.clean(record, meta), {"name": "SAMPLE-1", "passport_number": REDACTED})

	def test_empty_personal_field_stays_empty(self):
		with patch.object(frappe, "get_meta", child_meta, create=True):
			cleaned = fields.clean({"name": "CUST-1", "tax_id": None}, PARENT)
		self.assertIsNone(cleaned["tax_id"])

	def test_list_row_masks_personal_fields(self):
		row = {"name": "CUST-1", "title": "Ornek", "tax_id": "4840847211"}
		self.assertEqual(
			fields.mask_row(row, PARENT), {"name": "CUST-1", "title": "Ornek", "tax_id": REDACTED}
		)

	def test_personal_field_cannot_filter_or_sort(self):
		# A filter on a masked field would tell the client the raw value one guess at a time.
		with self.assertRaises(ToolDenied) as failure:
			fields.check_filterable(PARENT, "tax_id")
		self.assertEqual(failure.exception.code, "field_not_permitted")
		fields.check_filterable(PARENT, "title")

	def test_masked_display_round_trips_and_ambiguous_edits_are_denied(self):
		for stored, shown in (
			("Contact example@example.test", "Contact [REDACTED]"),
			('{"passport_number":"SAMPLE","count":3}', '{"passport_number": "[REDACTED]", "count": 3}'),
			({"salary": 17, "count": 3}, {"salary": REDACTED, "count": 3}),
			('{"password":"sample","count":3}', '{"count": 3}'),
		):
			with self.subTest(stored=stored):
				field = PARENT.get_field("title")
				self.assertEqual(fields.restore_value(field, shown, stored), stored)
				self.assertEqual(fields.restore_value(field, "New text", stored), "New text")
				with self.assertRaises(ToolDenied) as failure:
					fields.restore_value(field, "Changed [REDACTED]", stored)
				self.assertEqual(failure.exception.code, "invalid_arguments")

	def test_changed_visible_json_member_keeps_hidden_siblings(self):
		stored = {"note": {"password": "sample", "salary": 42, "count": 1}}
		edited = {"note": {"salary": REDACTED, "count": 2}}
		expected = {"note": {"password": "sample", "salary": 42, "count": 2}}
		field = PARENT.get_field("title")
		self.assertEqual(fields.restore_value(field, edited, stored), expected)
		restored = fields.restore_value(field, json.dumps(edited), json.dumps(stored))
		self.assertEqual(json.loads(restored), expected)

	def test_edit_from_marker_free_json_display_keeps_omitted_password(self):
		field = Field("details", "JSON")
		for encode in (dict, json.dumps):
			stored = encode({"password": "sample", "count": 1})
			display = fields.mask_field("details", stored, field)
			self.assertEqual(display, encode({"count": 1}))
			restored = fields.restore_value(field, encode({"count": 2}), stored)
			result = json.loads(restored) if isinstance(restored, str) else restored
			self.assertEqual(result, {"password": "sample", "count": 2})

	def test_visible_boolean_can_be_replaced_with_number(self):
		stored = {"password": "sample", "flag": True}
		result = fields.restore_value(Field("details", "JSON"), {"flag": 1}, stored)
		self.assertIs(type(result["flag"]), int)
		self.assertEqual(result["password"], "sample")

	def test_json_formatting_alone_does_not_restrict_replacement(self):
		field = Field("details", "JSON")
		self.assertEqual(fields.restore_value(field, "null", '{"count":1}'), "null")

	def test_nested_serialized_edit_preserves_hidden_decimal(self):
		field = PARENT.get_field("title")
		stored = {"value": '{"token":0.1234567890123456789,"count":1}'}
		submitted = {"value": '{"count":2}'}
		actual = fields.restore_value(field, submitted, stored)
		self.assertEqual(json.loads(actual["value"], parse_float=Decimal), {
			"token": Decimal("0.1234567890123456789"), "count": 2,
		})

	def test_ambiguous_json_shape_and_embedded_edits_are_refused(self):
		for stored, submitted in (
			('{"password":"sample","count":1}', {"count": 2}),
			({"password": "sample", "count": 1}, '{"count":2}'),
			('Memo {"password":"sample","count":1}', 'Memo {"count":2}'),
		):
			with self.subTest(stored=stored), self.assertRaises(ToolDenied):
				fields.restore_value(PARENT.get_field("title"), submitted, stored)

	def test_ambiguous_edit_of_filtered_array_is_refused(self):
		stored = [{"password": "sample", "count": 1}, {"count": 2}]
		with self.assertRaises(ToolDenied):
			fields.restore_value(PARENT.get_field("title"), [{"count": 2}], stored)

	def test_masked_marker_is_not_written_back(self):
		# A client that read the masked value must not store the marker over the real value.
		with self.assertRaises(ToolDenied) as failure:
			fields.check_not_masked(PARENT.get_field("tax_id"), REDACTED)
		self.assertEqual(failure.exception.code, "invalid_arguments")
		fields.check_not_masked(PARENT.get_field("tax_id"), "4840847211")
		fields.check_not_masked(PARENT.get_field("title"), REDACTED)


class Row(dict):
	"""A stored child row. Frappe rows answer both `row.name` and `row.get(key)`."""

	@property
	def name(self):
		return self["name"]

	def as_dict(self):
		return dict(self)


class Doc:
	def __init__(self, values):
		self.values = values

	def get(self, key):
		return self.values.get(key)


STORED = Doc(
	{
		"tax_id": "4840847211",
		"banks": [Row(name="row-1", bank_name="Banka", iban="TR330006100519786457841326")],
	}
)


@unittest.skipUnless(REAL_FRAPPE, "The write, report and revert tools import Frappe itself")
class TestToolPathsWithFrappe(unittest.TestCase):
	"""The write, report and revert paths keep personal values away from the model."""

	def setUp(self):
		for target in ("platform_core.ai.fields._", "platform_core.ai.tools.write._"):
			translation = patch(target, lambda text, context=None: text)
			translation.start()
			self.addCleanup(translation.stop)
		meta = patch.object(frappe, "get_meta", child_meta)
		meta.start()
		self.addCleanup(meta.stop)

	def test_existing_row_keeps_its_masked_personal_value(self):
		from platform_core.ai.tools import write

		# The client read the row as masked. It sends the marker back or leaves the field out.
		for row in (
			{"name": "row-1", "bank_name": "Yeni", "iban": REDACTED},
			{"name": "row-1", "bank_name": "Yeni"},
		):
			with self.subTest(row=row):
				submitted = {"banks": [row]}
				write.check_data(PARENT, submitted, doc=STORED)
				kept = write.restore_masked(PARENT, STORED, submitted)
				self.assertEqual(kept["banks"][0]["iban"], "TR330006100519786457841326")
				self.assertEqual(kept["banks"][0]["bank_name"], "Yeni")
				self.assertNotIn("TR33", json.dumps(submitted))

	def test_named_row_preserves_hidden_json_members(self):
		from platform_core.ai.tools import write

		child = Meta(CHILD.name, [Field("notes", "JSON"), Field("settings", "JSON")], istable=True)
		row = Row(name="row-1", notes={"token": "sample", "amount": 1}, settings={"password": "sample"})
		doc = Doc({"banks": [row]})
		submitted = {"banks": [{"name": "row-1", "notes": {"amount": 2}}]}
		with patch.object(frappe, "get_meta", return_value=child):
			write.check_data(PARENT, submitted, doc=doc)
			restored = write.restore_masked(PARENT, doc, submitted)
		self.assertEqual(restored["banks"], [dict(row, notes={"token": "sample", "amount": 2})])

	def test_new_row_cannot_carry_the_marker(self):
		from platform_core.ai.tools import write

		with self.assertRaises(ToolDenied) as failure:
			write.check_data(PARENT, {"banks": [{"bank_name": "Yeni", "iban": REDACTED}]}, doc=STORED)
		self.assertEqual(failure.exception.code, "invalid_arguments")

	def test_update_preview_shows_personal_values_masked(self):
		from platform_core.ai.tools import write

		restored = write.restore_masked(PARENT, STORED, {"banks": [{"name": "row-1", "bank_name": "Yeni"}]})
		shown = write.shown_value(PARENT, "banks", restored["banks"])
		self.assertEqual(shown, [{"name": "row-1", "bank_name": "Yeni", "iban": REDACTED}])
		self.assertEqual(write.shown_value(PARENT, "tax_id", "1234567890"), REDACTED)
		self.assertEqual(write.shown_value(PARENT, "title", "Yeni"), "Yeni")

	def test_report_and_preview_mask_embedded_records(self):
		from platform_core.ai.tools import read, write

		notes = json.dumps([{"passport_number": "sample-passport", "count": 3}])
		expected = [{"passport_number": REDACTED, "count": 3}]
		for rendered in (
			read._cell(notes, False),
			write.shown_value(PARENT, "title", notes),
			write._old_value(PARENT, Doc({"title": notes}), "title"),
		):
			self.assertEqual(json.loads(rendered), expected)

	def test_report_masks_personal_columns(self):
		from platform_core.ai.tools import read

		self.assertTrue(read.personal_column(PARENT, "tax_id", "Data"))
		self.assertTrue(read.personal_column(PARENT, "mobile_no", ""))
		# A report column that is not a field of the source DocType is judged by its own name and type.
		self.assertTrue(read.personal_column(PARENT, "iban", "Data"))
		self.assertTrue(read.personal_column(PARENT, "contact_phone", "Phone"))
		self.assertFalse(read.personal_column(PARENT, "title", "Data"))

	def test_old_revert_data_with_a_personal_field_is_refused(self):
		from platform_core.ai import revert

		source = SimpleNamespace(
			status="consumed",
			result="succeeded",
			tool="plt_update_document",
			revert_json=json.dumps({"tax_id": "4840847211"}),
			applied_version="v1",
			target_doctype=PARENT.name,
			target_name="CUST-1",
		)
		with patch.object(frappe, "get_meta", lambda doctype: PARENT):
			self.assertEqual(revert._refusal(source), "not_revertable")


if __name__ == "__main__":
	unittest.main()
