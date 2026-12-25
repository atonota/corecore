# SPDX-License-Identifier: MIT
"""CC-111: one completion suggestion for free text at the cursor.

Expected behaviour comes from task CC-111:

- CC-111-A: the user stops in a half sentence. One suggestion completes the sentence.
- CC-111-B: the model suggests text that does not fit the field. The overflowing text is not
  added to the record.

Each case builds its own cc-111 sandbox: its own site settings, record, user and model
gateway stand-in. The test calls the SDK entry point `platform_core.sdk.complete` with the
production completer, so the model gateway is the only part that is represented. The record
type lives only in this test. The product gets no new data model.
"""

import importlib
import logging
import sys
import types
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

DOCTYPE = "CC111 Note"
ROUTE = "cc111-route"


def _field(name, fieldtype, length=0):
	return Obj(
		fieldname=name, fieldtype=fieldtype, options="", length=length, hidden=0, read_only=0, permlevel=0
	)


class _Meta(Obj):
	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return []


class _Sandbox:
	"""One cc-111 site: its own settings, record, permissions and model gateway."""

	def __init__(self, test, user, fields, suggestion, stored_summary=""):
		self.meta = _Meta(name=DOCTYPE, fields=fields, istable=False, custom=True, module="CC111")
		self.doc = Obj(
			doctype=DOCTYPE, name=f"{user}-note", modified="v1", summary=stored_summary, save=Mock()
		)
		self.gateway_calls = []

		def gateway_complete(route, messages, tools=None, schema=None, limit=1024):
			self.gateway_calls.append((route, messages, limit))
			return {"text": suggestion, "tool_calls": [], "usage": {"input": 1, "output": 1}}

		self.frappe = types.ModuleType("frappe")
		self.frappe.__dict__.update(
			_=lambda text, context=None: text,
			conf={"sdk_ai_fields": {DOCTYPE: ["summary"]}, "ai_text_completion_route": ROUTE},
			session=Obj(user=user),
			local=Obj(module_app={}),
			has_permission=lambda doctype, ptype="read", doc=None, **kwargs: doc is self.doc,
			get_meta=lambda doctype: self.meta,
			get_hooks=lambda *args, **kwargs: [],
			scrub=lambda text: text.lower(),
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
		)
		gateway_api = types.ModuleType("platform_core.model_gateway.api")
		gateway_api.complete = gateway_complete
		test.enterContext(
			patch.dict(
				"sys.modules",
				{
					"frappe": self.frappe,
					"platform_core.model_gateway.api": gateway_api,
				},
			)
		)
		# Each site loads the product modules again against its own framework stand-in.
		for name in ("platform_core.ai.fields", "platform_core.sdk"):
			sys.modules.pop(name, None)
		ai_package = importlib.import_module("platform_core.ai")
		test.enterContext(
			patch.object(
				ai_package, "fields", importlib.import_module("platform_core.ai.fields"), create=True
			)
		)
		self.sdk = importlib.import_module("platform_core.sdk")

	def complete(self, text, cursor):
		return self.sdk.complete(self.doc, "summary", text, cursor)


class CC111HalfSentenceTest(unittest.TestCase):
	"""CC-111-A runs on its own site with its own user and record."""

	def setUp(self):
		self.site = _Sandbox(
			self, "cc111a.yazar@example.test", [_field("summary", "Small Text")], "başlayacak."
		)

	def test_half_sentence_gets_one_completion(self):
		prefix = "Eski not. " * 40
		text = prefix + "Toplantı yarın saat onda"
		with self.assertNoLogs(level=logging.DEBUG):
			result = self.site.complete(text, len(text))

		self.assertEqual(
			result, {"type": "text-completion", "field": "summary", "suggestions": ["başlayacak."]}
		)
		self.assertEqual(len(self.site.gateway_calls), 1)
		route, messages, _limit = self.site.gateway_calls[0]
		self.assertEqual(route, ROUTE)
		sent = messages[-1]["content"]
		self.assertIn("Toplantı yarın saat onda</before>", sent)
		# Only the window around the cursor leaves the site.
		self.assertLess(len(sent), len(text))
		# The suggestion is a preview. The record stays as it was.
		self.assertEqual(self.site.doc.summary, "")
		self.site.doc.save.assert_not_called()

	def test_closed_field_sends_nothing_to_the_model(self):
		self.site.frappe.conf["sdk_ai_fields"] = {DOCTYPE: []}
		with self.assertRaises(PermissionError):
			self.site.complete("Toplantı yarın", 14)
		self.assertEqual(self.site.gateway_calls, [])


class CC111OverflowTest(unittest.TestCase):
	"""CC-111-B runs on its own site with its own user, record and a short Data field."""

	def setUp(self):
		self.site = _Sandbox(
			self,
			"cc111b.yazar@example.test",
			[_field("summary", "Data", length=40)],
			"ve ardından bütçe görüşülecek.",
			stored_summary="Kayıtlı özet",
		)

	def test_overflowing_suggestion_is_not_added(self):
		text = "Toplantı yarın saat onda başlar"  # 31 characters, 9 left in the field
		with self.assertNoLogs(level=logging.DEBUG):
			result = self.site.complete(text, len(text))

		self.assertEqual(len(self.site.gateway_calls), 1)
		self.assertEqual(result["suggestions"], [])
		self.assertEqual(self.site.doc.summary, "Kayıtlı özet")
		self.site.doc.save.assert_not_called()

	def test_suggestion_at_the_limit_is_kept(self):
		self.site.gateway_calls.clear()
		text = "Toplantı yarın saat onda başlar"
		result = self.site.sdk.complete(self.site.doc, "summary", text, len(text), lambda window: " ve biter")
		self.assertEqual(len(text) + len(" ve biter"), 40)
		self.assertEqual(result["suggestions"], [" ve biter"])
		self.assertEqual(self.site.doc.summary, "Kayıtlı özet")


if __name__ == "__main__":
	unittest.main()
