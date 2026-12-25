# SPDX-License-Identifier: MIT
"""A field translation keeps every variable of the text. A translation that loses one is refused."""

import json
import sys
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_107 import CC107Sandbox, FakeField, FakeMeta


class CC122Trial:
	"""One isolated trial: its own site, user, record and model answer."""

	def __init__(self, label, text, answer, capabilities=("read", "translate")):
		self.text = text
		meta = FakeMeta(f"CC122 {label}", [FakeField("message", "Small Text")])
		self.sandbox = CC107Sandbox(
			site=f"cc-122-{label}.localhost",
			user=f"cc122-{label}@example.test",
			meta=meta,
			site_config={
				"ai_translation_route": "cc-122",
				"ai_field_policies": {meta.name: {"message": list(capabilities)}},
			},
			records=[{"name": "sample", "message": text}],
		)
		self.meta = meta
		self.answer = answer

	def run(self, complete):
		complete.return_value = {"text": self.answer, "tool_calls": []}
		return self.sandbox.call_mcp_tool(
			"plt_translate_field",
			{"doctype": self.meta.name, "name": "sample", "fieldname": "message", "target_language": "en"},
		)


class TestFieldTranslation(unittest.TestCase):
	def setUp(self):
		self.complete = self.enterContext(
			patch.object(sys.modules["platform_core.model_gateway.api"], "complete", create=True)
		)

	def check_record_untouched(self, trial):
		self.assertEqual(trial.sandbox.documents["sample"].get("message"), trial.text)
		self.assertFalse(trial.sandbox.proposals)
		self.assertNotIn(trial.text, json.dumps(trial.sandbox.action_logs, ensure_ascii=False))

	def test_cc_122_a_translation_keeps_the_name_variable(self):
		trial = CC122Trial("a", "Merhaba {name}, kargo yolda.", "Hello {name}, the parcel is on its way.")
		response = trial.run(self.complete)

		self.assertFalse(response["isError"], response)
		translated = response["structuredContent"]
		self.assertEqual(translated["translation"], "Hello {name}, the parcel is on its way.")
		self.assertEqual(translated["placeholders"], ["{name}"])
		self.assertEqual(translated["target_language"], "en")
		self.assertEqual(response["_meta"]["content_role"], "data")
		route, messages = self.complete.call_args.args
		self.assertEqual(route, "cc-122")
		self.assertNotIn(trial.text, messages[0]["content"])
		self.assertEqual(
			json.loads(messages[1]["content"]),
			{"content_role": "data", "text": trial.text, "placeholders": ["{name}"]},
		)
		self.assertEqual(self.complete.call_args.kwargs["tools"], [])
		self.check_record_untouched(trial)

	def test_cc_122_b_translation_missing_a_variable_is_refused(self):
		trial = CC122Trial("b", "Merhaba {name}, {0} ürün kargoda.", "Hello, {0} items are shipped.")
		response = trial.run(self.complete)

		self.assertTrue(response["isError"], response)
		self.assertEqual(response["structuredContent"]["error"]["code"], "placeholder_mismatch")
		self.assertNotIn("Hello", json.dumps(response, ensure_ascii=False))
		self.complete.assert_called_once()
		self.check_record_untouched(trial)
		self.assertNotIn("Hello", json.dumps(trial.sandbox.action_logs, ensure_ascii=False))

	def test_added_or_changed_variable_is_refused(self):
		for answer in ("Hello {name} {user}.", "Hello {ad}.", "Hello {name} and {name}."):
			with self.subTest(answer=answer):
				trial = CC122Trial("c", "Merhaba {name}.", answer)
				response = trial.run(self.complete)
				self.assertEqual(response["structuredContent"]["error"]["code"], "placeholder_mismatch")
				self.check_record_untouched(trial)

	def test_other_variable_styles_are_marked(self):
		text = "Sevgili %(full_name)s, {{ order.id }} için %s TL ödeme {1} gün içinde."
		answer = "Dear %(full_name)s, payment of %s TL for {{ order.id }} within {1} days."
		trial = CC122Trial("d", text, answer)
		response = trial.run(self.complete)
		self.assertFalse(response["isError"], response)
		self.assertEqual(
			response["structuredContent"]["placeholders"], ["%(full_name)s", "{{ order.id }}", "%s", "{1}"]
		)

	def test_read_permission_alone_cannot_send_text(self):
		trial = CC122Trial("e", "Merhaba {name}.", "Hello {name}.", ("read",))
		response = trial.run(self.complete)
		self.assertTrue(response["isError"])
		self.assertEqual(response["structuredContent"]["error"]["code"], "field_not_permitted")
		self.complete.assert_not_called()


if __name__ == "__main__":
	unittest.main()
