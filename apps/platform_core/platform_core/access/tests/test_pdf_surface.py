"""PDF download: a hidden record is not printed on any PDF path (G-121).

The print view and the print HTML are tested in `test_surface_matrix.py` (`TestPrint`).

Every path below checks the record through `validate_print_permission`
(`frappe/www/printview.py:544`) or `check_permission=True` (`printview.py:426`). The record hook
of the engine answers that check. The refusal comes before any PDF is made, so the tests do not
need a PDF engine.
"""

import json

from platform_core.access.tests.base import DOCTYPE, EMPLOYEE_1, MANAGER_1, AccessRuleTestCase

PRINT_FORMAT = "/api/method/frappe.utils.print_format."


class TestPdfSurface(AccessRuleTestCase):
	def setUp(self):
		super().setUp()
		self.client = self.login(EMPLOYEE_1)
		self.other = self.records[MANAGER_1]

	def test_single_pdf_of_a_hidden_record_is_refused(self):
		response = self.send(
			self.client, "GET", PRINT_FORMAT + "download_pdf", query={"doctype": DOCTYPE, "name": self.other}
		)

		self.assertEqual(response.status_code, 403)

	def test_multi_pdf_with_a_hidden_record_is_refused(self):
		response = self.send(
			self.client,
			"POST",
			PRINT_FORMAT + "download_multi_pdf",
			body={"doctype": DOCTYPE, "name": json.dumps([self.other])},
		)

		self.assertEqual(response.status_code, 403)
		self.assertNotEqual(response.headers.get("Content-Type"), "application/pdf")

	def test_multi_pdf_by_document_type_map_with_a_hidden_record_is_refused(self):
		response = self.send(
			self.client,
			"POST",
			PRINT_FORMAT + "download_multi_pdf",
			body={"doctype": {DOCTYPE: [self.other]}, "name": "g121"},
		)

		self.assertEqual(response.status_code, 403)
