# SPDX-License-Identifier: MIT
import unittest
from unittest.mock import patch

from platform_core.sdk.genui import components


class ComponentSchemaTest(unittest.TestCase):
	def setUp(self):
		self.doc = object()
		self.title = {"type": "text", "field": "title"}
		self.schema = self.enterContext(patch("platform_core.sdk.genui.schema"))
		# The pending AI job store needs a Frappe cache. test_ai_12 covers it.
		self.pending = self.enterContext(patch("platform_core.sdk.genui.ai_pending"))
		self.schema.return_value = [{"field":"title", "editable":True, "mode":"suggest"}]

	def test_valid_component(self):
		self.assertEqual(components(self.doc, [self.title]), [dict(self.title, editable=True, mode="suggest")])
		self.schema.assert_called_once_with(self.doc)

	def test_forbidden_type_and_extra_properties(self):
		for extra in ({"type":"script"}, {"value":"payload"}, {"editable":False}):
			with self.assertRaises(ValueError):
				components(self.doc, [dict(self.title, **extra)])

	def test_permission_is_atomic(self):
		with self.assertRaises(PermissionError):
			components(self.doc, [self.title, dict(self.title, field="private")])

	def test_duplicate_and_malformed(self):
		for response in ([self.title, self.title], "raw", [{}], [None], [{"field":[], "type":"text"}]):
			with self.assertRaises(ValueError):
				components(self.doc, response)

	def test_fallback_uses_safe_order(self):
		self.schema.return_value.append({"field":"count", "editable":False, "mode":"manual"})
		self.assertEqual(components(self.doc), [
			{"field":"title", "type":"field", "editable":True, "mode":"manual"},
			{"field":"count", "type":"field", "editable":False, "mode":"manual"},
		])

	def test_no_permissions(self):
		self.schema.return_value = []
		self.assertEqual(components(self.doc), [])

	def test_no_model_text_for_manual_field(self):
		self.schema.return_value[0]["mode"] = "manual"
		with self.assertRaises(PermissionError):
			components(self.doc, [self.title])

	def test_timeout_and_minimum_context(self):
		from unittest.mock import Mock
		from platform_core.sdk.genui import generate

		provider = Mock(side_effect=TimeoutError)
		self.schema.return_value.append({"field":"fixed", "editable":False, "mode":"manual"})
		self.assertEqual([n["mode"] for n in generate(self.doc, provider)], ["manual", "manual"])
		provider.assert_called_once_with(("title",))

	def test_no_model_call_without_permission(self):
		from unittest.mock import Mock
		from platform_core.sdk.genui import generate

		self.schema.return_value = []
		provider = Mock()
		self.assertEqual(generate(self.doc, provider), [])
		provider.assert_not_called()

	def test_access_revoked_during_generation(self):
		from platform_core.sdk.genui import generate

		self.schema.side_effect = [self.schema.return_value, []]
		with self.assertRaises(PermissionError):
			generate(self.doc, lambda names: [self.title])
