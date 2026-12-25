# SPDX-License-Identifier: MIT
"""CC-117: summarise a multi-line field. Only the selected text goes to the model.

Expected behaviour comes from task CC-117:

- CC-117-A: a three-paragraph description is summarised. The short summary comes back in its
  own key. The original text in the record does not change.
- CC-117-B: an empty description is summarised. The provider is not called.

Each case builds its own cc-117 sandbox: its own site, DocType, record, user and provider. The
tests call the product entry point `platform_core.ai.fields.summarize_field`. When Frappe is
not installed, a small stand-in module supplies only the framework boundary. The model is a
recording stand-in. The product keeps its real adapter. The note DocType lives only here.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from types import SimpleNamespace as Obj
from unittest.mock import patch

NOTE = "CC117 Note"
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

THREE_PARAGRAPHS = (
	"Depo taşıması pazartesi başlar. Raflar sökülür ve yeni binaya taşınır.\n\n"
	"Salı günü sayım yapılır. Eksik ürünler listeye yazılır ve satın almaya gönderilir.\n\n"
	"Çarşamba günü sevkiyat yeniden açılır. Müşteriler e-posta ile bilgilendirilir."
)


class _Meta:
	def __init__(self, readable):
		self.name = NOTE
		self.istable = False
		self.fields = [
			Obj(fieldname="title", fieldtype="Data", options="", read_only=0),
			Obj(fieldname="description", fieldtype="Text Editor", options="", read_only=0),
		]
		self._readable = set(readable)

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return list(self._readable)

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return []


class _Doc(Obj):
	def get(self, key):
		return getattr(self, key, None)


class _Sandbox:
	"""One cc-117 site with its own record, user, permissions and model stand-in."""

	def __init__(self, user, description, provider_reply="Taşıma üç gün sürer."):
		self.user = user
		self.meta = _Meta({"title", "description"})
		self.doc = _Doc(
			doctype=NOTE, name=f"{user}-note", title="Taşıma", description=description,
			modified="2026-12-25 09:00:00.000000",
		)
		self.saved = []
		self.doc.save = lambda *args, **kwargs: self.saved.append(args)
		self.sent = []
		self.provider_reply = provider_reply
		self.frappe = Obj(
			session=Obj(user=user),
			conf={},
			get_meta=lambda doctype: self.meta,
			has_permission=lambda doctype, ptype="read", doc=None, **kwargs: doc is self.doc,
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
		)

	def provider(self, text):
		self.sent.append(text)
		return self.provider_reply

	def summarize(self, fieldname="description", selection=None):
		with ExitStack() as stack:
			stack.enter_context(patch.object(fields, "frappe", self.frappe))
			stack.enter_context(patch.object(fields, "_", _translate))
			stack.enter_context(self._no_logs())
			return fields.summarize_field(self.doc, fieldname, self.provider, selection)

	def _no_logs(self):
		case = unittest.TestCase()
		return case.assertNoLogs(level="DEBUG")


class CC117ThreeParagraphTest(unittest.TestCase):
	"""CC-117-A runs in its own sandbox."""

	def setUp(self):
		self.sandbox = _Sandbox("cc117a.yazar@example.test", THREE_PARAGRAPHS)

	def test_cc_117_a_three_paragraph_summary_returns_apart_from_original(self):
		summary_reply = self.sandbox.summarize()

		self.assertEqual(summary_reply["status"], "ready")
		self.assertEqual(summary_reply["field"], "description")
		self.assertEqual(summary_reply["summary"], "Taşıma üç gün sürer.")
		self.assertLess(len(summary_reply["summary"]), len(THREE_PARAGRAPHS))
		self.assertEqual(self.sandbox.doc.description, THREE_PARAGRAPHS)
		self.assertNotIn(THREE_PARAGRAPHS, summary_reply.values())
		self.assertEqual(self.sandbox.saved, [])
		self.assertEqual(self.sandbox.sent, [THREE_PARAGRAPHS])

	def test_cc_117_a_only_selected_paragraph_is_sent(self):
		second = THREE_PARAGRAPHS.split("\n\n")[1]
		start = THREE_PARAGRAPHS.index(second)

		summary_reply = self.sandbox.summarize(selection=(start, start + len(second)))

		self.assertEqual(summary_reply["status"], "ready")
		self.assertEqual(self.sandbox.sent, [second])
		self.assertNotIn("Depo", self.sandbox.sent[0])

	def test_cc_117_a_selection_outside_the_field_is_refused(self):
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.summarize(selection=(0, len(THREE_PARAGRAPHS) + 1))
		self.assertEqual(self.sandbox.sent, [])

	def test_cc_117_a_single_line_field_is_not_sent(self):
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.summarize(fieldname="title")
		self.assertEqual(self.sandbox.sent, [])

	def test_cc_117_a_field_without_read_permission_is_not_sent(self):
		self.sandbox.meta._readable = {"title"}
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.summarize()
		self.assertEqual(self.sandbox.sent, [])

	def test_cc_117_a_site_policy_without_summarize_is_not_sent(self):
		self.sandbox.frappe.conf = {"ai_field_policies": {NOTE: {"description": ["read"]}}}
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.summarize()
		self.assertEqual(self.sandbox.sent, [])

	def test_cc_117_a_personal_values_are_masked_before_sending(self):
		self.sandbox.doc.description = THREE_PARAGRAPHS + "\n\nİletişim: ali@example.test"

		self.sandbox.summarize()

		self.assertNotIn("ali@example.test", self.sandbox.sent[0])

	def test_cc_117_a_summary_longer_than_the_text_is_refused(self):
		self.sandbox.provider_reply = THREE_PARAGRAPHS + " Ek metin."
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.summarize()
		self.assertEqual(self.sandbox.doc.description, THREE_PARAGRAPHS)


class CC117EmptyDescriptionTest(unittest.TestCase):
	"""CC-117-B runs in its own sandbox, apart from CC-117-A."""

	def setUp(self):
		self.sandbox = _Sandbox("cc117b.yazar@example.test", "")

	def test_cc_117_b_empty_description_does_not_call_provider(self):
		summary_reply = self.sandbox.summarize()

		self.assertEqual(summary_reply["status"], "empty")
		self.assertIsNone(summary_reply["summary"])
		self.assertEqual(self.sandbox.sent, [])
		self.assertEqual(self.sandbox.saved, [])

	def test_cc_117_b_blank_selection_does_not_call_provider(self):
		self.sandbox.doc.description = "\n\n   \n"

		self.assertEqual(self.sandbox.summarize(selection=(0, 3))["status"], "empty")
		self.assertEqual(self.sandbox.sent, [])

	def test_cc_117_b_guest_is_refused_before_the_empty_check(self):
		self.sandbox.frappe.session.user = "Guest"
		with self.assertRaises(fields.ToolDenied):
			self.sandbox.summarize()
		self.assertEqual(self.sandbox.sent, [])


if __name__ == "__main__":
	unittest.main()
