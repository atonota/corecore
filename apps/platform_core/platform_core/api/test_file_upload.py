# SPDX-License-Identifier: MIT
"""Request-path authorization and resumption tests for `platform_core.api.file_upload` (CC-195)."""

import base64
import hashlib

import frappe

from platform_core.access.tests.base import DOCTYPE, EMPLOYEE_1, HR, AccessRuleTestCase

ENDPOINT_PREFIX = "/api/method/platform_core.api.file_upload."


class TestResumableFileUploadEndpoints(AccessRuleTestCase):
	"""Verify guest denial, foreign-record denial and three-part resumption on the Frappe route."""

	def tearDown(self):
		frappe.set_user("Administrator")
		for saved_name in frappe.get_all(
			"File",
			filters={"attached_to_doctype": DOCTYPE},
			pluck="name",
		):
			frappe.delete_doc("File", saved_name, force=True)
		# Committed on purpose: request threads read committed rows.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDown()

	def _upload_rpc(self, client, method_name: str, *, http_method: str = "POST", query=None, body=None):
		return self.send(
			client,
			http_method,
			f"{ENDPOINT_PREFIX}{method_name}",
			query=query,
			body=body,
		)

	def _open_for_hr_record(self) -> str:
		owner_client = self.login(HR)
		foreign_record = next(
			record_name
			for owner_email, record_name in self.records.items()
			if owner_email != EMPLOYEE_1
		)
		started = self._upload_rpc(
			owner_client,
			"start_file_upload",
			body={
				"file_name": "hr-notu.txt",
				"chunk_count": 2,
				"total_size": 12,
				"is_private": 1,
				"attached_to_doctype": DOCTYPE,
				"attached_to_name": foreign_record,
			},
		)
		self.assertEqual(started.status_code, 200)
		return started.json["message"]["upload_id"]

	def test_start_file_upload_guest_denied(self):
		response = self._upload_rpc(
			self.anonymous(),
			"start_file_upload",
			body={"file_name": "guest.txt", "chunk_count": 1, "total_size": 5, "is_private": 1},
		)
		self.assertEqual(response.status_code, 403)

	def test_start_file_upload_foreign_data_denied(self):
		foreign_record = next(
			record_name
			for owner_email, record_name in self.records.items()
			if owner_email != EMPLOYEE_1
		)
		response = self._upload_rpc(
			self.login(EMPLOYEE_1),
			"start_file_upload",
			body={
				"file_name": "yabanci.txt",
				"chunk_count": 2,
				"total_size": 10,
				"is_private": 1,
				"attached_to_doctype": DOCTYPE,
				"attached_to_name": foreign_record,
			},
		)
		self.assertEqual(response.status_code, 403)

	def test_upload_file_chunk_guest_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(
			self.anonymous(),
			"upload_file_chunk",
			body={
				"upload_id": upload_id,
				"chunk_index": 0,
				"content": base64.b64encode(b"123456").decode("ascii"),
			},
		)
		self.assertEqual(response.status_code, 403)

	def test_upload_file_chunk_foreign_data_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(
			self.login(EMPLOYEE_1),
			"upload_file_chunk",
			body={
				"upload_id": upload_id,
				"chunk_index": 0,
				"content": base64.b64encode(b"123456").decode("ascii"),
			},
		)
		self.assertEqual(response.status_code, 403)

	def test_get_file_upload_status_guest_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(
			self.anonymous(),
			"get_file_upload_status",
			http_method="GET",
			query={"upload_id": upload_id},
		)
		self.assertEqual(response.status_code, 403)

	def test_get_file_upload_status_foreign_data_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(
			self.login(EMPLOYEE_1),
			"get_file_upload_status",
			http_method="GET",
			query={"upload_id": upload_id},
		)
		self.assertEqual(response.status_code, 403)

	def test_complete_file_upload_guest_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(
			self.anonymous(),
			"complete_file_upload",
			body={"upload_id": upload_id},
		)
		self.assertEqual(response.status_code, 403)

	def test_complete_file_upload_foreign_data_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(
			self.login(EMPLOYEE_1),
			"complete_file_upload",
			body={"upload_id": upload_id},
		)
		self.assertEqual(response.status_code, 403)

	def test_purge_expired_file_uploads_guest_denied(self):
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(self.anonymous(), "purge_expired_file_uploads", body={})
		self.assertEqual(response.status_code, 403)
		owner_status = self._upload_rpc(
			self.login(HR),
			"get_file_upload_status",
			http_method="GET",
			query={"upload_id": upload_id},
		)
		self.assertEqual(owner_status.status_code, 200)

	def test_purge_expired_file_uploads_foreign_data_denied(self):
		"""CC-P222: a member without the System Manager role cannot remove uploads of others."""
		upload_id = self._open_for_hr_record()
		response = self._upload_rpc(self.login(EMPLOYEE_1), "purge_expired_file_uploads", body={})
		self.assertEqual(response.status_code, 403)
		owner_status = self._upload_rpc(
			self.login(HR),
			"get_file_upload_status",
			http_method="GET",
			query={"upload_id": upload_id},
		)
		self.assertEqual(owner_status.status_code, 200)

	def test_interrupted_three_part_upload_resumes_over_http(self):
		client = self.login(EMPLOYEE_1)
		own_record = self.records[EMPLOYEE_1]
		parts = (b"birinci-", b"ikinci-", b"ucuncu")
		expected_content = b"".join(parts)
		started = self._upload_rpc(
			client,
			"start_file_upload",
			body={
				"file_name": "cc195-http.txt",
				"chunk_count": 3,
				"total_size": len(expected_content),
				"is_private": 1,
				"attached_to_doctype": DOCTYPE,
				"attached_to_name": own_record,
			},
		)
		self.assertEqual(started.status_code, 200)
		upload_id = started.json["message"]["upload_id"]

		for sent_index in (0, 2):
			stored = self._upload_rpc(
				client,
				"upload_file_chunk",
				body={
					"upload_id": upload_id,
					"chunk_index": sent_index,
					"content": base64.b64encode(parts[sent_index]).decode("ascii"),
				},
			)
			self.assertEqual(stored.status_code, 200)

		status = self._upload_rpc(
			client,
			"get_file_upload_status",
			http_method="GET",
			query={"upload_id": upload_id},
		)
		self.assertEqual(status.status_code, 200)
		self.assertEqual(status.json["message"]["missing_chunks"], [1])

		resumed = self._upload_rpc(
			client,
			"upload_file_chunk",
			body={
				"upload_id": upload_id,
				"chunk_index": 1,
				"content": base64.b64encode(parts[1]).decode("ascii"),
			},
		)
		self.assertEqual(resumed.status_code, 200)
		self.assertTrue(resumed.json["message"]["complete"])

		completed = self._upload_rpc(
			client,
			"complete_file_upload",
			body={"upload_id": upload_id},
		)
		self.assertEqual(completed.status_code, 200)
		self.assertEqual(
			completed.json["message"]["content_hash"],
			hashlib.sha256(expected_content).hexdigest(),
		)
