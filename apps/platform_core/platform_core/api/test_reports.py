# SPDX-License-Identifier: MIT
"""Guest and foreign data refusals of the panel report endpoints (CC-P246, G-143 endpoint tests).

The sandbox of `platform_core.tests.test_cc_p246` stands in only the Frappe boundary. Every call
goes through the endpoint functions in `platform_core.api.reports`. All data is synthetic.
"""

import unittest

from platform_core.tests.test_cc_p246 import (
	ACCOUNTANT_A,
	HEAVY_REPORT,
	RECORD_A,
	RECORD_DOCTYPE,
	SALES_REPORT,
	VIEWER_B,
	CCP246Sandbox,
	StandInPermissionError,
)

GUEST = "Guest"


class TestPanelReportEndpoints(unittest.TestCase):
	def test_run_report_guest_denied(self):
		sandbox = CCP246Sandbox()
		with self.assertRaises(StandInPermissionError) as refused:
			sandbox.call(GUEST, "run_report", report_name=SALES_REPORT)
		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertEqual(sandbox.guard_calls, [])

	def test_run_report_foreign_data_denied(self):
		sandbox = CCP246Sandbox()
		# Company B's user gets none of company A's rows from the same report.
		answer = sandbox.call(VIEWER_B, "run_report", report_name=SALES_REPORT)
		self.assertEqual([row["order"] for row in answer["result"]], ["ORD-B-0001"])
		# Company B's user cannot read the queued result of company A's user.
		queued = sandbox.call(ACCOUNTANT_A, "run_report", report_name=HEAVY_REPORT)
		with self.assertRaises(StandInPermissionError):
			sandbox.call(VIEWER_B, "run_report", job_id=queued["job_id"])

	def test_download_pdf_guest_denied(self):
		sandbox = CCP246Sandbox()
		with self.assertRaises(StandInPermissionError) as refused:
			sandbox.call(GUEST, "download_pdf", doctype=RECORD_DOCTYPE, name=RECORD_A)
		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertEqual(sandbox.rendered, [])

	def test_download_pdf_foreign_data_denied(self):
		sandbox = CCP246Sandbox()
		with self.assertRaises(StandInPermissionError) as refused:
			sandbox.call(VIEWER_B, "download_pdf", doctype=RECORD_DOCTYPE, name=RECORD_A)
		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertEqual(sandbox.rendered, [])


if __name__ == "__main__":
	unittest.main()
