"""Real HTTP checks run by the disposable model gateway fixture.

The cases live in responsibility mixins in the `test_model_*.py` files beside this one.
The endpoint guard checks stay here, because `dev/security/endpoints.py` reads this file.
The retention check stays here, because its Bandit exception names this file.
"""

import unittest

import frappe
from frappe.utils import add_days, now_datetime

from platform_core.api.test_model_access import ModelHTTPAccessCases
from platform_core.api.test_model_connection import ModelHTTPConnectionCases
from platform_core.api.test_model_file_job import ModelHTTPFileJobCases
from platform_core.api.test_model_support import STEP_UP_ENDPOINTS, TOKEN_ACTORS, ModelHTTPSupport
from platform_core.api.test_model_usage import ModelHTTPUsageCases

__all__ = ["STEP_UP_ENDPOINTS", "TOKEN_ACTORS", "TestModelHTTP"]


class TestModelHTTP(
	ModelHTTPSupport,
	ModelHTTPAccessCases,
	ModelHTTPUsageCases,
	ModelHTTPConnectionCases,
	ModelHTTPFileJobCases,
	unittest.TestCase,
):
	fixture = None
	D6_ACTORS = ("guest", "desk_no_gateway_role", "regular", "manager", "system_manager")

	def test_retention_preserves_old_unknown_attempts(self):
		closed, unknown = self._probe_log(), self._probe_log()
		baseline = self._maintenance("system_manager", "purge_usage", {"dry_run": True})
		self.assertEqual(baseline.status_code, 200, baseline.json().get("exc_type"))
		eligible = baseline.json()["message"]["eligible"]
		old = add_days(now_datetime(), -366)
		frappe.db.set_value("PLT AI Usage Log", closed, {"attempted_at": old, "result": "success"})
		frappe.db.set_value("PLT AI Usage Log", unknown, {"attempted_at": old, "result": "unknown"})
		frappe.db.commit()
		response = self._maintenance("system_manager", "purge_usage", {"dry_run": True})
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		preview = response.json()["message"]
		self.assertEqual(
			preview,
			{
				"eligible": eligible + 1,
				"deleted": 0,
				"dry_run": True,
				"targets": [closed],
				"preview_token": preview["preview_token"],
			},
		)
		frappe.db.rollback()
		self.assertTrue(frappe.db.exists("PLT AI Usage Log", closed))
		self.assertTrue(frappe.db.exists("PLT AI Usage Log", unknown))
		self.assertEqual(eligible, 0, "The isolated fixture must own every record eligible for deletion")
		audit_filters = {
			"reference_doctype": "PLT AI Usage Log",
			"subject": "Model gateway usage logs purged",
			"user": self.fixture["users"]["system_manager"],
		}
		self.assertFalse(frappe.db.exists("Activity Log", audit_filters))
		without_preview = self._maintenance("system_manager", "purge_usage", {"dry_run": False})
		self.assertEqual(without_preview.status_code, 400)
		self.assertEqual(without_preview.json()["message"]["error"], "preview_required")
		response = self._maintenance(
			"system_manager", "purge_usage", {"dry_run": False, "preview_token": preview["preview_token"]}
		)
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		self.assertEqual(
			response.json()["message"],
			{"eligible": 1, "deleted": 1, "dry_run": False, "targets": [closed], "preview_token": None},
		)
		frappe.db.rollback()
		self.assertFalse(frappe.db.exists("PLT AI Usage Log", closed))
		audit = frappe.db.exists("Activity Log", audit_filters)
		self.assertTrue(audit)
		self.addCleanup(self._delete_activity_log, audit)
		self.assertTrue(frappe.db.exists("PLT AI Usage Log", unknown))

	def test_complete_guest_denied(self):
		self.assertEqual(self.complete("guest").status_code, 403)

	def test_usage_summary_guest_denied(self):
		response = self._maintenance("guest", "usage_summary", {})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("team", response.json())

	def test_usage_summary_foreign_data_denied(self):
		response = self._maintenance("regular", "usage_summary", {})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("team", response.json())

	def test_plan_quota_status_guest_denied(self):
		response = self._maintenance("guest", "plan_quota_status", {})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("used_messages", response.json())

	def test_plan_quota_status_foreign_data_denied(self):
		response = self._maintenance("regular", "plan_quota_status", {})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("used_messages", response.json())

	def test_complete_foreign_data_denied(self):
		self.assertEqual(self.complete("regular").status_code, 403)

	def _responses(self, actor):
		# CC-P372: the Responses endpoint that Flow calls with its base address.
		return self.request(
			actor,
			"POST",
			"/api/method/platform_core.api.model.responses",
			json={
				"model": self.fixture["route"],
				"input": "fixture message for Flow",
				"max_output_tokens": 12,
			},
		)

	def test_responses_guest_denied(self):
		response = self._responses("guest")
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("output", response.json())

	def test_responses_foreign_data_denied(self):
		# The regular user has no role for the fixture route, so no model answer is returned.
		response = self._responses("regular")
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("output", response.json())

	def test_test_api_guest_denied(self):
		self.assertEqual(self._test_api_request("guest").status_code, 403)

	def test_test_api_foreign_data_denied(self):
		self.assertEqual(self._test_api_request("regular").status_code, 403)

	def test_provider_catalog_guest_denied(self):
		self.assertEqual(self._maintenance("guest", "provider_catalog", {}).status_code, 403)

	def test_provider_catalog_foreign_data_denied(self):
		response = self._maintenance("regular", "provider_catalog", {})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("api_key", response.text)

	def test_save_connection_guest_denied(self):
		self.assertEqual(self._save_connection("guest").status_code, 403)

	def test_save_connection_foreign_data_denied(self):
		existing = {**self._connection_payload(), "account": self.fixture["second_account"]}
		existing.pop("account_name")
		for actor in ("regular", "desk_no_gateway_role"):
			with self.subTest(actor=actor):
				self.assertEqual(self._save_connection(actor, existing).status_code, 403)

	def test_check_connection_guest_denied(self):
		response = self._maintenance("guest", "check_connection", {"api": self.fixture["second_api"]})
		self.assertEqual(response.status_code, 403)

	def test_check_connection_foreign_data_denied(self):
		requests_before = len(self.fixture["list_requests"])
		response = self._maintenance("regular", "check_connection", {"api": self.fixture["credential_api"]})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn(self.fixture["credential"], response.text)
		self.assertEqual(len(self.fixture["list_requests"]), requests_before)

	def test_resolve_usage_guest_denied(self):
		response = self._maintenance(
			"guest", "resolve_usage", {"log": "missing", "cost": "0", "currency": "USD"}
		)
		self.assertEqual(response.status_code, 403)

	def test_resolve_usage_foreign_data_denied(self):
		response = self._maintenance(
			"regular", "resolve_usage", {"log": "missing", "cost": "0", "currency": "USD"}
		)
		self.assertEqual(response.status_code, 403)

	def test_purge_usage_guest_denied(self):
		response = self._maintenance("guest", "purge_usage", {"dry_run": True})
		self.assertEqual(response.status_code, 403)

	def test_reconcile_stale_pending_guest_denied(self):
		response = self._maintenance("guest", "reconcile_stale_pending", {})
		self.assertEqual(response.status_code, 403)

	def test_reconcile_stale_pending_foreign_data_denied(self):
		for actor in ("regular", "authorized"):
			with self.subTest(actor=actor):
				response = self._maintenance(actor, "reconcile_stale_pending", {})
				self.assertEqual(response.status_code, 403)
				self.assertEqual(response.json().get("exc_type"), "PermissionError")

	def test_purge_usage_foreign_data_denied(self):
		response = self._maintenance("regular", "purge_usage", {"dry_run": True})
		self.assertEqual(response.status_code, 403)

	def test_clear_api_credential_guest_denied(self):
		response = self._maintenance("guest", "clear_api_credential", {"api": self.fixture["credential_api"]})
		self.assertEqual(response.status_code, 403)

	def test_clear_api_credential_foreign_data_denied(self):
		response = self._maintenance(
			"regular", "clear_api_credential", {"api": self.fixture["credential_api"]}
		)
		self.assertEqual(response.status_code, 403)

	def test_create_file_job_guest_denied(self):
		_job, source = self._file_job(self.fixture["users"]["manager"])
		self._assert_file_job_denied(("guest",), "create_file_job", self._create_payload(source))
		self.assertEqual(frappe.db.count("PLT AI File Job", {"source_file": source}), 1)

	def test_create_file_job_foreign_data_denied(self):
		_job, source = self._file_job(self.fixture["users"]["manager"])
		# The regular user lacks the route role. The authorized caller holds the role
		# but cannot read the private file of another user.
		self._assert_file_job_denied(
			("regular", "desk_no_gateway_role", "authorized"), "create_file_job", self._create_payload(source)
		)
		self.assertEqual(frappe.db.count("PLT AI File Job", {"source_file": source}), 1)

	def test_file_job_status_guest_denied(self):
		job, _source = self._file_job(self.fixture["users"]["authorized"])
		self._assert_file_job_denied(("guest",), "file_job_status", {"file_job": job})

	def test_file_job_status_foreign_data_denied(self):
		job, _source = self._file_job(self.fixture["users"]["authorized"])
		self.assertEqual(
			self._file_job_request("authorized", "file_job_status", {"file_job": job}).status_code, 200
		)
		self._assert_file_job_denied(
			("regular", "desk_no_gateway_role"), "file_job_status", {"file_job": job}
		)

	def test_start_file_job_guest_denied(self):
		job, _source = self._file_job(self.fixture["users"]["authorized"])
		self._assert_file_job_denied(("guest",), "start_file_job", {"file_job": job})
		self._assert_job_unchanged(job)

	def test_start_file_job_foreign_data_denied(self):
		job, _source = self._file_job(self.fixture["users"]["authorized"])
		self._assert_file_job_denied(("regular", "desk_no_gateway_role"), "start_file_job", {"file_job": job})
		self._assert_job_unchanged(job)

	def test_retry_file_chunk_guest_denied(self):
		job, _source = self._file_job(self.fixture["users"]["authorized"])
		self._assert_file_job_denied(("guest",), "retry_file_chunk", {"file_job": job, "chunk_index": 0})
		self._assert_job_unchanged(job)

	def test_retry_file_chunk_foreign_data_denied(self):
		job, _source = self._file_job(self.fixture["users"]["authorized"])
		self._assert_file_job_denied(
			("regular", "desk_no_gateway_role"), "retry_file_chunk", {"file_job": job, "chunk_index": 0}
		)
		self._assert_job_unchanged(job)
