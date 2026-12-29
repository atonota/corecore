# SPDX-License-Identifier: MIT
"""Model gateway HTTP checks for large file jobs."""


from io import BytesIO
from uuid import uuid4

import frappe
from pypdf import PdfWriter


class ModelHTTPFileJobCases:
	"""Mixin for `platform_core.api.test_model.TestModelHTTP`."""

	def _blank_pdf(self):
		writer = PdfWriter()
		writer.add_blank_page(width=72, height=72)
		stream = BytesIO()
		writer.write(stream)
		return stream.getvalue()

	def _file_job(self, owner, status="planned"):
		"""Insert a planned large file job owned by one fixture user. No provider is called."""
		source = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"fixture-{uuid4().hex[:8]}.pdf",
				"content": self._blank_pdf(),
				"is_private": 1,
			}
		).insert()
		job = frappe.get_doc(
			{
				"doctype": "PLT AI File Job",
				"route": self.fixture["role_route"],
				"source_file": source.name,
				"instruction": "Summarize the fixture file.",
				"output_limit": 12,
				"status": status,
				"chunk_count": 1,
				"chunks": [
					{"chunk_index": 0, "first_page": 1, "last_page": 1, "byte_count": 8, "status": "failed"}
				],
			}
		).insert()
		frappe.db.set_value("PLT AI File Job", job.name, "owner", owner, update_modified=False)
		frappe.db.commit()
		self.addCleanup(self._delete_file_job, job.name, source.name)
		return job.name, source.name

	def _delete_file_job(self, job, source):
		frappe.delete_doc("PLT AI File Job", job, force=True)
		frappe.delete_doc("File", source, force=True)
		frappe.db.commit()

	def _file_job_request(self, actor, endpoint, payload):
		return self._maintenance(actor, endpoint, payload)

	def test_d6_file_job_status_and_plan(self):
		job, _source = self._file_job(self.fixture["users"]["manager"])
		self._assert_d6_access(
			"file_job_status",
			lambda actor: self._file_job_request(actor, "file_job_status", {"file_job": job}),
		)
		plan = self._file_job_request("manager", "file_job_status", {"file_job": job}).json()["message"]
		self.assertEqual((plan["status"], plan["chunk_count"]), ("planned", 1))

	def _assert_file_job_denied(self, actors, endpoint, payload):
		for actor in actors:
			with self.subTest(actor=actor, endpoint=endpoint):
				response = self._file_job_request(actor, endpoint, payload)
				self.assertEqual(response.status_code, 403)
				self.assertEqual(response.json().get("exc_type"), "PermissionError")
				self.assertNotIn("Summarize the fixture file.", response.text)
		frappe.db.rollback()

	def _assert_job_unchanged(self, job):
		self.assertEqual(frappe.db.get_value("PLT AI File Job", job, "status"), "planned")
		self.assertEqual(frappe.db.get_value("PLT AI File Chunk", {"parent": job}, "status"), "failed")

	def _create_payload(self, source):
		return {"route": self.fixture["role_route"], "file": source, "instruction": "Summarize.", "limit": 12}

	def test_file_job_start_and_retry_report_the_job_state(self):
		job, _source = self._file_job(self.fixture["users"]["manager"], status="preparing")
		response = self._file_job_request("manager", "start_file_job", {"file_job": job})
		self.assertEqual(
			(response.status_code, response.json()["message"]), (409, {"error": "job_not_planned"})
		)
		response = self._file_job_request("manager", "retry_file_chunk", {"file_job": job, "chunk_index": 5})
		self.assertEqual(
			(response.status_code, response.json()["message"]), (404, {"error": "chunk_not_found"})
		)
