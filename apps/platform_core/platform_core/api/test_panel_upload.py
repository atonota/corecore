# SPDX-License-Identifier: MIT
"""Request-path authorization tests for `platform_core.api.panel_upload` (CC-P354).

A refused upload must stop before the quarantine and before the virus scanner.
The behaviour tests of the scan itself are in `platform_core.tests.test_cc_p354`.
"""

import io
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

import frappe
from frappe.tests.test_api import make_request

from platform_core.access import upload_scan
from platform_core.access.tests.base import DOCTYPE, EMPLOYEE_1, AccessRuleTestCase

METHOD = "/api/method/platform_core.api.panel_upload.upload_scanned_file"


class RecordingScanner:
	"""Counts scan calls. A refused upload must never reach the scanner."""

	calls: ClassVar[list[Path]] = []

	def scan(self, path: Path) -> upload_scan.ScanResult:
		RecordingScanner.calls.append(path)
		return upload_scan.ScanResult(upload_scan.ScanOutcome.CLEAN)


class TestPanelUploadEndpoint(AccessRuleTestCase):
	"""Verify guest denial and foreign-record denial on the Frappe route."""

	def setUp(self):
		super().setUp()
		RecordingScanner.calls = []
		self.quarantine = Path(frappe.get_site_path("private", upload_scan.QUARANTINE_FOLDER)).resolve()
		self.held_before = self._held_files()

	def tearDown(self):
		frappe.set_user("Administrator")
		for saved_name in frappe.get_all("File", filters={"attached_to_doctype": DOCTYPE}, pluck="name"):
			frappe.delete_doc("File", saved_name, force=True)
		# Committed on purpose: request threads read committed rows.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDown()

	def _held_files(self) -> set[Path]:
		return set(self.quarantine.iterdir()) if self.quarantine.is_dir() else set()

	def _upload(self, client, file_name: str, form: dict):
		form_fields = {"file": (io.BytesIO(b"panel report"), file_name), "is_private": "1", **form}
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			with patch.object(upload_scan, "configured_scanner", RecordingScanner):
				return make_request(
					client.open,
					args=(),
					kwargs={
						"path": METHOD,
						"method": "POST",
						"headers": {"Accept": "application/json"},
						"base_url": f"http://{self.site}",
						"data": form_fields,
						"content_type": "multipart/form-data",
					},
					site=self.site,
				)
		finally:
			frappe.db.rollback()

	def _assert_nothing_kept(self, file_name: str):
		self.assertFalse(frappe.db.exists("File", {"file_name": file_name}))
		self.assertEqual(RecordingScanner.calls, [])
		self.assertEqual(self._held_files(), self.held_before)

	def test_upload_scanned_file_guest_denied(self):
		file_name = f"cc-p354-guest-{frappe.generate_hash(length=8)}.txt"
		response = self._upload(self.anonymous(), file_name, {})
		self.assertEqual(response.status_code, 403, response.get_data(as_text=True)[:300])
		self._assert_nothing_kept(file_name)

	def test_upload_scanned_file_foreign_data_denied(self):
		foreign_record = next(
			record_name for owner_email, record_name in self.records.items() if owner_email != EMPLOYEE_1
		)
		file_name = f"cc-p354-foreign-{frappe.generate_hash(length=8)}.txt"
		response = self._upload(
			self.login(EMPLOYEE_1),
			file_name,
			{"attached_to_doctype": DOCTYPE, "attached_to_name": foreign_record},
		)
		self.assertEqual(response.status_code, 403, response.get_data(as_text=True)[:300])
		self._assert_nothing_kept(file_name)
