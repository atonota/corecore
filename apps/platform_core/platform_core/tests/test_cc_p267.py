# SPDX-License-Identifier: MIT
"""Field translations use the source document's permissions and current value."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from platform_core import locale_chain
from platform_core.api import meta


def read_translation(doctype, name, fieldname):
	params = dict(doctype=doctype, name=name, fieldname=fieldname)
	with patch.object(frappe.local, "form_dict", frappe._dict(params)):
		return meta.read_translation(**params)


def write_translation(doctype, name, fieldname, language, translated_value):
	params = dict(
		doctype=doctype, name=name, fieldname=fieldname, language=language, translated_value=translated_value
	)
	with patch.object(frappe.local, "form_dict", frappe._dict(params)):
		meta.write_translation(**params)


class TestContentTranslation(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.enterContext(patch.object(meta, "require_session", side_effect=lambda: frappe.session.user))
		self.addCleanup(frappe.set_user, frappe.session.user)
		# German and French are closed for users. The tests open them to keep the translation rules checked.
		self.enterContext(patch.object(locale_chain, "OPEN_LANGUAGES", ("en", "tr", "de", "fr")))
		self.note = frappe.get_doc(doctype="Note", title="Desk", public=0).insert()
		self.key = ("Note", self.note.name, "title")
		write_translation(*self.key, "tr", "Masa")
		write_translation(*self.key, "de", "Schreibtisch")

	def select_language(self, language):
		frappe.db.set_value("User", frappe.session.user, "language", language)

	def test_german_user_gets_german_value(self):
		self.select_language("de-DE")
		self.assertEqual(read_translation(*self.key), {"value": "Schreibtisch", "stale": False})

	def test_french_user_gets_source(self):
		self.select_language("fr")
		frappe.db.set_single_value("System Settings", "language", "tr")
		self.assertEqual(read_translation(*self.key), {"value": "Desk", "stale": False})

	def test_source_change_marks_translation_stale_until_updated(self):
		self.select_language("de")
		self.note.db_set("title", "Standing desk")
		self.assertEqual(read_translation(*self.key), {"value": "Schreibtisch", "stale": True})
		write_translation(*self.key, "de", "Stehpult")
		self.assertEqual(read_translation(*self.key), {"value": "Stehpult", "stale": False})

	def test_regional_value_is_specific_to_one_record(self):
		self.select_language("de-AT")
		write_translation(*self.key, "de_AT", "Arbeitstisch")
		self.assertEqual(read_translation(*self.key)["value"], "Arbeitstisch")
		other = frappe.get_doc(doctype="Note", title="Another desk", public=0).insert()
		other.db_set("title", "Desk")
		self.assertEqual(read_translation("Note", other.name, "title")["value"], "Desk")
		self.assertEqual(read_translation("Note", self.note.name, "content")["value"], self.note.content)

	def test_private_source_denies_read_and_write(self):
		user = frappe.get_doc(
			doctype="User",
			email="translation-reader@example.test",
			first_name="Reader",
			send_welcome_email=0,
			roles=[{"role": "System Manager"}],
		).insert()
		frappe.set_user(user.name)
		self.assertFalse(frappe.has_permission("PLT Content Translation", "read"))
		self.assertFalse(frappe.has_permission("PLT Content Translation", "create"))
		with self.assertRaises(frappe.PermissionError):
			read_translation(*self.key)
		with self.assertRaises(frappe.PermissionError):
			write_translation(*self.key, "de", "Tisch")
		frappe.set_user("Administrator")
		self.note.db_set("public", 1)
		frappe.set_user(user.name)
		self.select_language("de")
		self.assertEqual(read_translation(*self.key)["value"], "Schreibtisch")
		write_translation(*self.key, "de", "Tisch")
		self.assertEqual(read_translation(*self.key)["value"], "Tisch")
