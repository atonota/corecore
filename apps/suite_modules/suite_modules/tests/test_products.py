# SPDX-License-Identifier: AGPL-3.0
import unittest
from dataclasses import FrozenInstanceError, replace

from suite_modules import hooks
from suite_modules.products import (
	PRODUCTS,
	closed_with_dependants,
	is_file_sync,
	is_suite_page,
	is_suite_sign_in,
	product_of,
)


class TestProducts(unittest.TestCase):
	def test_product_definitions_are_immutable_values(self):
		product = PRODUCTS[0]
		self.assertEqual(product, replace(product))
		self.assertNotEqual(product, replace(product, path="/other"))
		with self.assertRaises(FrozenInstanceError):
			product.path = "/other"

	def test_the_declared_screens_are_the_products(self):
		screens = [{"id": product.id, "title": product.title} for product in PRODUCTS]
		self.assertEqual(hooks.app_module_screens, screens)

	def test_each_address_belongs_to_one_product(self):
		pages = [page for product in PRODUCTS for page in product.pages]
		self.assertEqual(len(pages), len(set(pages)))

	def test_request_is_matched_by_page_address_and_method(self):
		for path, methods, expected in (
			("/mail/inbox", (), "mail"),
			("/api/suite/drive/nodes", (), "drive"),
			("/api/v2/method/suite.calendar.http.routes.x", (), "calendar"),
			("/api/method/suite.meet.api.meeting.create", (), "meet"),
			("/", ("suite.sheets.http.routes.x",), "sheets"),
			("/panel/mail", (), None),
			("/mailbox", (), None),
			("/api/method/platform_core.api.shell.get_bootstrap", (), None),
			("/api/suite/account", (), None),
		):
			with self.subTest(path=path, methods=methods):
				self.assertEqual(product_of(path, methods), expected)

	def test_closing_drive_closes_the_documents_but_not_mail(self):
		self.assertEqual(closed_with_dependants(["drive"]), {"drive", "writer", "sheets", "slides", "draw"})
		self.assertEqual(closed_with_dependants(["meet", "unknown", 3]), {"meet"})

	def test_suite_sign_in_is_recognised(self):
		self.assertTrue(is_suite_sign_in("/api/v2/method/suite.api.routes.security_login_password"))
		self.assertTrue(is_suite_sign_in("/", ("suite.api.routes.security_login_password",)))
		self.assertTrue(is_suite_sign_in("/api/suite/security/login/password"))
		self.assertTrue(is_suite_sign_in("/api/method/suite.composition.access.login_via_key"))
		# The core refuses this one itself, and it counts the tries.
		self.assertFalse(is_suite_sign_in("/api/method/frappe.www.login.login_via_key"))
		self.assertFalse(is_suite_sign_in("/api/v2/method/suite.api.routes.security_status_get"))
		self.assertFalse(is_suite_sign_in("/api/suite/security/status"))

	def test_suite_pages_are_recognised(self):
		self.assertTrue(all(is_suite_page(path) for path in ("/home", "/d/abc/x", "/mail/inbox")))
		self.assertFalse(any(is_suite_page(path) for path in ("/", "/panel", "/login", "/api/suite/x")))

	def test_file_sync_address_is_recognised(self):
		self.assertTrue(is_file_sync("/dav") and is_file_sync("/dav/Home/a.txt"))
		self.assertFalse(is_file_sync("/davet"))


if __name__ == "__main__":
	unittest.main()
