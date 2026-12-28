# SPDX-License-Identifier: MIT
"""The bootstrap names every readable record type, so the panel never shows a raw English name in Turkish."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.translate import get_all_translations

from platform_core.shell.bootstrap import compact_bootstrap, doctype_names, get_bootstrap
from platform_core.shell.cache import bump_permission_version

PRODUCT_PREFIXES = ("Flow ", "Studio ")
# Turkish uses the same word.
SAME_IN_TURKISH = {"DocType", "Domain", "Video"}


class TestBootstrapDoctypeNames(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		bump_permission_version()
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		frappe.local.lang = "tr"

	def test_every_record_type_of_the_site_has_a_turkish_name(self):
		translations = get_all_translations("tr")
		missing = [
			name
			for name in frappe.get_all("DocType", filters={"istable": 0, "custom": 0}, pluck="name")
			if not name.startswith(PRODUCT_PREFIXES)
			and name not in SAME_IN_TURKISH
			and translations.get(name, name) in ("", name)
		]
		self.assertEqual(sorted(missing), [])

	def test_a_record_type_outside_the_menu_is_named(self):
		payload = get_bootstrap(frappe.session.user)
		names = payload["doctype_names"]
		self.assertEqual(names["Notification Type"], "Bildirim Türü")
		links = [link for sidebar in payload["sidebars"] for link in sidebar["data"]["items"]]
		in_menu = {link["link_to"] for link in links if link.get("link_type") == "DocType"}
		self.assertFalse(in_menu & set(names))
		self.assertNotIn("doctype_names", compact_bootstrap(payload))

	def test_unreadable_types_and_child_tables_are_left_out(self):
		self.assertEqual(doctype_names([], [], []), {})
		self.assertEqual(
			doctype_names([], ["Notification Type", "DocField"], ["Employee"]),
			{"Notification Type": "Bildirim Türü"},
		)

	def test_a_permission_administrator_gets_the_types_they_cannot_read(self):
		names = doctype_names([], [], ["Tenant Admin"])
		self.assertEqual(names["Notification Type"], "Bildirim Türü")
		self.assertEqual(names["DocType"], "DocType")
		self.assertNotIn("DocField", names)

	def test_no_turkish_name_is_the_source_name_of_another_type(self):
		names = doctype_names([], [], ["System Manager"])
		clash = [(name, label) for name, label in names.items() if label != name and label in names]
		self.assertEqual(clash, [])
